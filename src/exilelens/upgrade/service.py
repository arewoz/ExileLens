"""Upgrade Finder service: from the loaded build to one official trade search for one slot.

Two halves, split by where they run:

* :func:`measure_slot` runs on the PoB worker thread. It asks PoB's own trade query generator for the
  slot (``Engine.trade_weights``) and keeps the parsed result in :class:`UpgradeSearchCache`.
* :func:`compose_search` is pure and cheap. It turns a measured slot into a search intent, a trade
  search body and a link. The UI calls it again when the player flips the stricter-minimum switch, so
  that switch never costs a PoB run.

Nothing here contacts the trade site. The player opens the link in their own browser.
Contract: ``docs/UPGRADE_SEARCH_INTENT_V2_CONTRACT.md``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping

from exilelens.upgrade.ingame_search import ingame_search
from exilelens.upgrade.search_intent import (
    MODE_LABELS,
    MODES,
    build_intent,
    compile_trade_query,
    in_trade_filter,
    pob_damage_stat,
    stat_weights_for_mode,
)
from exilelens.upgrade.trade_link import default_form, official_search_url, sort_hint_needed
from exilelens.upgrade.trade_weights import parse_trade_weights

#: Owner order: armour and jewellery first, weapons after. Flasks and charms are not searched.
ARMOUR_SLOTS = ("Helmet", "Body Armour", "Gloves", "Boots", "Belt")
JEWELLERY_SLOTS = ("Amulet", "Ring 1", "Ring 2")
WEAPON_SLOTS = ("Weapon 1", "Weapon 2")
UPGRADE_SLOTS = ARMOUR_SLOTS + JEWELLERY_SLOTS + WEAPON_SLOTS
SLOT_LABELS = {"Body Armour": "Body armour", "Weapon 1": "Main hand", "Weapon 2": "Off hand"}
#: PoB item types held in both hands with nothing in the off hand (a bow keeps its quiver there). A quarterstaff was a "Staff"
#: until PoB 0.28.0.
TWO_HANDED_TYPES = frozenset(
    {
        "Two Hand Axe", "Two Hand Mace", "Two Hand Sword", "Staff", "Quarterstaff", "Crossbow", "Talisman", "TrapTool", "Trap",
        "Fishing Rod",
    }
)
DEFAULT_MODE = "BETTER_FOR_BUILD"
# No default trade league: a link is built only for a league the player has (Auto-detect resolved or picked).
DEFAULT_LEAGUE = ""


def slot_label(slot: str) -> str:
    if slot.startswith("Jewel "):
        return "Jewel socket"
    return SLOT_LABELS.get(slot, slot)


def slot_group(slot: str) -> str:
    if slot in ARMOUR_SLOTS:
        return "armour"
    if slot in JEWELLERY_SLOTS:
        return "jewellery"
    if slot in WEAPON_SLOTS:
        return "weapon"
    if slot.startswith("Jewel "):
        return "jewel"
    return "other"


def _equipment_map(payload: Any) -> dict[str, Mapping[str, Any]]:
    if isinstance(payload, Mapping):
        rows = payload.get("equipment") or payload.get("slots") or []
        if isinstance(payload.get("raw"), (Mapping, list)) and not rows:
            return _equipment_map(payload["raw"])
    else:
        rows = payload or []
    mapping: dict[str, Mapping[str, Any]] = {}
    for row in rows:
        if isinstance(row, Mapping) and row.get("slot"):
            mapping[str(row["slot"])] = row
    return mapping


def _slot_row(slot: str, row: Mapping[str, Any] | None) -> dict[str, Any]:
    row = row or {}
    equipped = bool(row.get("equipped", bool(row.get("name") or row.get("base_name"))))
    physical = str(row.get("physical_slot") or slot)
    name = str(row.get("name") or "") if equipped else ""
    base = str(row.get("base_name") or "") if equipped else ""
    # Item text (``raw``) is never copied: the page only needs the name.
    return {
        "slot": slot,
        "label": slot_label(slot),
        "group": slot_group(slot),
        "equipped": equipped,
        "item_name": name if name and name != "?" else base,
        "base": base,
        "rarity": str(row.get("rarity") or "") if equipped else "",
        "item_type": str(row.get("type") or "") if equipped else "",
        "physical_slot": physical,
        "weapon_set": 2 if physical.endswith(" Swap") else 1,
    }


def upgrade_slot_rows(equipment: Any) -> list[dict[str, Any]]:
    """The searchable equipped slots in owner order. Empty slots are listed too: a search can fill them.

    An empty off hand next to a two-handed weapon (not a bow) is left out: nothing can go there.
    """
    mapping = _equipment_map(equipment)
    rows = [_slot_row(slot, mapping.get(slot)) for slot in UPGRADE_SLOTS]
    main = next((row for row in rows if row["slot"] == "Weapon 1"), {})
    if main.get("item_type") in TWO_HANDED_TYPES:
        rows = [row for row in rows if not (row["slot"] == "Weapon 2" and not row["equipped"])]
    return rows


def jewel_slot_rows(equipment: Any) -> list[dict[str, Any]]:
    """Allocated jewel sockets that hold a jewel (owner decision 10: a separate, on-demand section)."""
    mapping = _equipment_map(equipment)
    rows = [_slot_row(slot, row) for slot, row in mapping.items() if slot.startswith("Jewel ")]
    return sorted((row for row in rows if row["equipped"]), key=lambda row: row["slot"])


# --------------------------------------------------------------------------- primary metric


def measure_context(engine: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    """(primary metric, PoB build blob) for the loaded build. The blob lets the slot map resolve the primary metric
    again on the generator's slot-empty snapshot ("depends on it")."""
    from exilelens.items.primary_metric import resolve_primary_metric

    metrics = engine.get_metrics() or {}
    raw = metrics.get("raw") or metrics.get("metrics") or {}
    info = engine.get_build_info() if hasattr(engine, "get_build_info") else {}
    info = info if isinstance(info, Mapping) else {}
    blob = info.get("build") if isinstance(info.get("build"), Mapping) else info
    primary = resolve_primary_metric(blob, raw)
    owner = getattr(primary.damage_owner, "value", str(primary.damage_owner))
    return {
        "pob_field": primary.pob_field,
        "damage_owner": owner,
        "confidence": getattr(primary.confidence, "value", str(primary.confidence)),
        "fingerprint_hash": str(metrics.get("fingerprint_hash") or ""),
        "character_level": _character_level(raw),
    }, dict(blob)


def _character_level(raw: Mapping[str, Any]) -> int | None:
    """PoB's ``build.characterLevel`` (the bridge copies it into the raw metrics), or None when unknown."""
    try:
        level = int(raw.get("CharacterLevel") or 0)
    except (TypeError, ValueError):
        return None
    return level if level > 0 else None


def primary_from_engine(engine: Any) -> dict[str, Any]:
    """ExileLens' primary metric for the loaded build, in the shape :func:`build_intent` records."""
    return measure_context(engine)[0]


# --------------------------------------------------------------------------- cache


@dataclass(frozen=True)
class SearchKey:
    """Everything a measured slot depends on. PoB's affix quality is checked against each entry."""

    fingerprint: str
    pob_version: str
    slot: str
    weapon_set: int
    mode: str
    stats: tuple[tuple[str, float], ...]
    max_level: int = 0


@dataclass
class UpgradeSearchCache:
    """Measured slots of the current build. Lives on the PoB worker thread; the UI never reads it."""

    max_entries: int = 64
    _entries: dict[SearchKey, dict[str, Any]] = field(default_factory=dict)
    hits: int = 0
    misses: int = 0

    def get(self, key: SearchKey) -> dict[str, Any] | None:
        entry = self._entries.get(key)
        if entry is None:
            self.misses += 1
            return None
        self.hits += 1
        return entry

    def put(self, key: SearchKey, generator: dict[str, Any]) -> None:
        quality = (generator.get("diagnostics") or {}).get("affix_quality")
        # A different affix quality means PoB's settings changed under the same build: nothing cached is valid.
        if any((entry.get("diagnostics") or {}).get("affix_quality") != quality for entry in self._entries.values()):
            self._entries.clear()
        while len(self._entries) >= self.max_entries:
            self._entries.pop(next(iter(self._entries)))
        self._entries[key] = generator

    def retain_fingerprint(self, fingerprint: str) -> int:
        """Drop every entry measured on another build state. Returns how many were dropped."""
        stale = [key for key in self._entries if key.fingerprint != fingerprint]
        for key in stale:
            del self._entries[key]
        return len(stale)

    def clear(self) -> None:
        self._entries.clear()

    def __len__(self) -> int:
        return len(self._entries)


# --------------------------------------------------------------------------- worker half


def search_key(*, fingerprint: str, pob_version: str, slot: str, weapon_set: int, mode: str,
               stat_weights: Iterable[Mapping[str, Any]], max_level: int | None = None) -> SearchKey:
    stats = tuple((str(w["stat"]), round(float(w["weight"]), 6)) for w in stat_weights)
    return SearchKey(fingerprint=fingerprint, pob_version=pob_version, slot=slot, weapon_set=int(weapon_set or 1),
                     mode=mode, stats=stats, max_level=int(max_level or 0))


def measure_slot(
    engine: Any,
    *,
    slot: str,
    mode: str,
    primary: Mapping[str, Any],
    cache: UpgradeSearchCache | None = None,
    fingerprint: str = "",
    pob_version: str = "",
    weapon_set: int = 1,
) -> tuple[dict[str, Any], bool]:
    """Run (or reuse) PoB's trade query generator for one slot and mode. Returns (generator, from_cache).

    Must run on the thread that owns the engine. Raises the engine's errors unchanged.
    """
    if mode not in MODES:
        raise ValueError(f"unknown mode {mode!r}")
    damage = pob_damage_stat(primary.get("pob_field"), primary.get("damage_owner"))
    weights = stat_weights_for_mode(mode, damage["stat"])
    # Only items the character can equip now: PoB Trader's own "Max Level" (trade2 req_filters.lvl.max).
    max_level = primary.get("character_level") or None
    key = search_key(fingerprint=fingerprint, pob_version=pob_version, slot=slot, weapon_set=weapon_set,
                     mode=mode, stat_weights=weights, max_level=max_level)
    if cache is not None:
        if fingerprint:
            cache.retain_fingerprint(fingerprint)
        hit = cache.get(key)
        if hit is not None:
            return hit, True
    payload = (engine.trade_weights(slot, stat_weights=weights, max_level=int(max_level)) if max_level
               else engine.trade_weights(slot, stat_weights=weights))
    generator = parse_trade_weights(payload)
    generator["damage_stat"] = damage
    if cache is not None and fingerprint:
        cache.put(key, generator)
    return generator, False


# --------------------------------------------------------------------------- UI half


def compose_search(
    generator: Mapping[str, Any],
    *,
    mode: str,
    build: Mapping[str, Any],
    primary: Mapping[str, Any],
    priorities: Mapping[str, Any] | None = None,
    league: str = DEFAULT_LEAGUE,
    beat_current: bool = True,
    margin_pct: float = 0.0,
    form: str | None = None,
    max_weights: int | None = None,
    judge_profile: str | None = None,
    learned_weights: Mapping[str, float] | None = None,
) -> dict[str, Any]:
    """Search intent, trade body and link for a measured slot. Pure: no engine, no network.

    ``judge_profile`` (Item Check's value profile) makes Stronger build weigh mods the way Item Check judges them.
    """
    form = form or default_form()
    intent = build_intent(
        mode=mode,
        build=build,
        primary=primary,
        generator=generator,
        priorities=priorities,
        league=str(league or "").strip(),
        beat_current=beat_current,
        margin_pct=margin_pct,
        max_weights=max_weights,
        judge_profile=judge_profile,
        learned_weights=learned_weights,
    )
    view = search_view(intent, generator)
    body = compile_trade_query(intent, generator.get("query")) if intent["status"] == "READY" else None
    league = str(league or "").strip()
    url = official_search_url(league, body, form=form) if body is not None and league else None
    return {
        "intent": intent,
        "body": body,
        "url": url,
        # The search is ready but no league is known: the page asks the player to choose one instead of guessing.
        "needs_league": body is not None and not league,
        "form": form,
        "sort_hint": bool(url) and sort_hint_needed(form),
        "view": view,
        "ingame": ingame_search(view, generator),
    }


def _measured_gains(generator: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """Per trade stat id: the largest measured damage and EHP gain of that stat alone, percent of the build's total.

    MEASURED by PoB in the generator pass (one calc per tested modifier at the roll PoB tests, against a mod-less item
    of the same base). Used only to order and label what the page shows; the search keeps PoB's own weights.
    """
    from exilelens.upgrade.search_intent import mod_deltas
    from exilelens.upgrade.slot_map import damage_axis

    axes = generator.get("axes") or {}
    base = axes.get("base") or {}
    damage = damage_axis(generator)
    totals = {}
    for key, axis in (("damage", damage), ("ehp", "TotalEHP")):
        try:
            totals[key] = (axis, float(base.get(axis) or 0.0))
        except (TypeError, ValueError):
            totals[key] = (axis, 0.0)
    gains: dict[str, dict[str, Any]] = {}
    for row in mod_deltas(generator):
        trade_id = str(row.get("trade_id") or "")
        if not trade_id:
            continue
        entry = gains.setdefault(trade_id, {"damage": 0.0, "ehp": 0.0, "line": ""})
        for key, (axis, total) in totals.items():
            if total <= 0:
                continue
            pct = 100.0 * float(row["delta"].get(axis, 0.0)) / total
            if pct > entry[key]:
                entry[key] = pct
                if key == "damage" or not entry["line"]:
                    entry["line"] = str(row.get("line") or "")
    return gains


def gain_text(damage_pct: float, ehp_pct: float, *, minion: bool = False) -> str:
    """"+24% damage", "+6% EHP", "+3% damage · +2% EHP"; "" when neither is measurable (under 0.1%)."""
    from exilelens.upgrade.slot_map import pct_text

    parts = []
    if damage_pct >= 0.05:
        parts.append(f"+{pct_text(damage_pct)}% {'minion damage' if minion else 'damage'}")
    if ehp_pct >= 0.05:
        parts.append(f"+{pct_text(ehp_pct)}% EHP")
    return " · ".join(parts)


def _weight_rows(intent: Mapping[str, Any], generator: Mapping[str, Any] | None = None) -> list[dict[str, Any]]:
    """What the search asks for. With measured gains: strongest first, bar = share of the largest gain."""
    from exilelens.upgrade.search_intent import MODE_STAT_RATIOS
    from exilelens.upgrade.slot_map import damage_axis

    weights = list((intent.get("retrieval") or {}).get("weights") or [])
    gains = _measured_gains(generator) if generator else {}
    ratio = MODE_STAT_RATIOS.get(str(intent.get("mode")), (1.0, 0.5))
    minion = bool(generator) and damage_axis(generator).startswith("Minion")
    top = max((abs(float(w.get("weight") or 0.0)) for w in weights), default=0.0)
    rows = []
    for index, w in enumerate(weights):
        value = float(w.get("weight") or 0.0)
        gain = gains.get(str(w.get("trade_id") or ""), {})
        damage, ehp = float(gain.get("damage") or 0.0), float(gain.get("ehp") or 0.0)
        rows.append({
            "trade_id": w.get("trade_id"),
            "text": str(w.get("text") or w.get("trade_id") or ""),
            "weight": value,
            "share": (abs(value) / top) if top > 0 else 0.0,
            "gain_damage_pct": damage,
            "gain_ehp_pct": ehp,
            "gain_text": gain_text(damage, ehp, minion=minion),
            "example": str(gain.get("line") or ""),
            # Item Check aligned weights carry their own judge points (damage, EHP, Max Hit, movement, chaos).
            "_score": float(w["points"]) if w.get("points") is not None else ratio[0] * damage + ratio[1] * ehp,
            "_order": index,
        })
    best = max((row["_score"] for row in rows), default=0.0)
    if best > 0:
        # Measured: strongest stat first; stats PoB could not measure alone (pseudo totals) keep their order after.
        rows.sort(key=lambda r: (-r["_score"], r["_order"]))
        for row in rows:
            row["share"] = max(0.0, row["_score"]) / best
    for row in rows:
        row.pop("_score", None)
        row.pop("_order", None)
    return rows


_FLOOR_TEXT = {
    "PRESERVE_RESISTANCE": "{axis} at least {min}%",
    "ATTRIBUTE_REQUIREMENT": "{axis} at least {min}",
    "SPIRIT": "Spirit at least {min} (checked by Item Check)",
}
_AXIS_WORDS = {
    "FireResist": "Fire resistance", "ColdResist": "Cold resistance", "LightningResist": "Lightning resistance",
    "ChaosResist": "Chaos resistance", "Str": "Strength", "Dex": "Dexterity", "Int": "Intelligence",
    "SpiritUnreserved": "Spirit",
}


def search_view(intent: Mapping[str, Any], generator: Mapping[str, Any]) -> dict[str, Any]:
    """Everything the slot page shows, as words and numbers. No Qt here, so it is testable as data."""
    retrieval = intent.get("retrieval") or {}
    minimum = retrieval.get("minimum") or {}
    current = generator.get("current_item") or {}
    floors = []
    for floor in intent.get("hard_constraints") or []:
        template = _FLOOR_TEXT.get(str(floor.get("kind")), "{axis} at least {min}")
        in_search = in_trade_filter(floor)
        helper = "" if in_search else "Not in the trade search"
        floors.append({
            "text": template.format(axis=_AXIS_WORDS.get(str(floor.get("axis")), floor.get("axis")), min=floor.get("min")),
            "in_search": in_search,
            "helper": helper,
        })
    targets = [
        {"text": f"{_AXIS_WORDS.get(str(t.get('axis')), t.get('axis'))}: {t.get('deficit')} missing",
         "deficit": t.get("deficit")}
        for t in intent.get("fix_targets") or []
    ]
    damage = generator.get("damage_stat") or {}
    return {
        "mode": intent.get("mode"),
        "mode_label": intent.get("mode_label") or MODE_LABELS.get(str(intent.get("mode")), ""),
        "status": intent.get("status"),
        "slot": (intent.get("slot") or {}).get("slot"),
        "current_item": str(current.get("name") or current.get("base") or ""),
        "current_base": str(current.get("base") or ""),
        "trade_category": (intent.get("slot") or {}).get("trade_category"),
        "weights": _weight_rows(intent, generator),
        "floors": floors,
        "fix_targets": targets,
        "minimum": minimum.get("value"),
        "minimum_source": minimum.get("source"),
        "search_size": {
            "weights": int((retrieval.get("filter_budget") or {}).get("weights") or 0),
            "full": int((retrieval.get("filter_budget") or {}).get("full_weights") or 0),
            "reduced": bool((retrieval.get("filter_budget") or {}).get("reduced")),
        },
        "beat_current": bool(minimum.get("beat_current")),
        "margin_pct": float(minimum.get("margin_pct") or 0.0),
        "equipped_score": minimum.get("equipped_score"),
        "damage_stat": damage.get("stat"),
        "damage_fallback": bool(damage.get("fallback")),
        "notes": list(intent.get("notes") or []),
        "league": (intent.get("market") or {}).get("league"),
    }
