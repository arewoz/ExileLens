"""UF-05: the slot opportunity map (no Qt).

Path of Building's trade query generator already measures each slot three ways in one pass: the build as it is, the
slot holding a mod-less item of the same base, and every tested modifier on its own. This module turns that into
words: where to look first, how much one tested stat would add next to what the whole current item adds now, what the
current item measurably costs, which gaps a new item could close, and when the build depends on the item.

The percentages are PoB's own measurements of single stats at the roll PoB tests, never a promised item: a real item
holds several stats and Item Check judges each real item. It never says an item is "worse than an empty slot".
"""

from __future__ import annotations

from typing import Any, Iterable, Mapping

from exilelens.upgrade.search_intent import fix_targets, mod_deltas

_EPS = 1e-6
ELEMENTS = ("Fire", "Cold", "Lightning", "Chaos")
#: EHP must rise at least this much with the slot empty before the current item "costs you EHP".
EHP_COST_FRACTION = 0.03
#: A resistance gap a slot can close stands out only from this many points beyond the current item.
GAP_MIN_POINTS = 5.0
#: A slot has room when one tested stat alone adds at least this much more than the whole current item does
#: (percent of the build's total with the current item equipped; damage + EHP_RANK_WEIGHT x EHP).
ROOM_MIN_SCORE = 3.0
#: Ranking weight of EHP against damage: the Stronger build ratios (search_intent.MODE_STAT_RATIOS, 1.0 / 0.5).
EHP_RANK_WEIGHT = 0.5
STAND_OUT_ROOM = "ROOM"
STAND_OUT_DEPENDS = "DEPENDS"
STAND_OUT_COST = "COST"
STAND_OUT_GAPS = "GAPS"
NOTHING = "NOTHING"
_KIND_ORDER = {STAND_OUT_ROOM: 0, STAND_OUT_COST: 1, STAND_OUT_GAPS: 2, STAND_OUT_DEPENDS: 3, NOTHING: 4}
_FIELD_WORDS = {
    "CombinedDPS": "combined damage", "FullDPS": "full damage", "TotalDPS": "hit damage", "TotalDot": "damage over time",
    "FullDotDPS": "damage over time", "AverageDamage": "average hit", "PoisonDPS": "poison damage",
    "IgniteDPS": "ignite damage", "BleedDPS": "bleed damage",
}
_ATTRIBUTE_WORDS = {"Str": "Strength", "Dex": "Dexterity", "Int": "Intelligence"}


def _f(mapping: Mapping[str, Any] | None, key: str) -> float | None:
    try:
        value = (mapping or {}).get(key)
        return None if value is None else float(value)
    except (TypeError, ValueError):
        return None


def metrics_from_axes(axes: Mapping[str, Any] | None) -> dict[str, Any]:
    """The generator's axis snapshot in the flat shape :func:`resolve_primary_metric` reads ("Minion.<field>")."""
    out: dict[str, Any] = {}
    for key, value in (axes or {}).items():
        if key.startswith("Minion") and key not in {"Minion"}:
            out[f"Minion.{key[len('Minion'):]}"] = value
        else:
            out[key] = value
    return out


def primary_fields(build_blob: Mapping[str, Any] | None, generator: Mapping[str, Any]) -> dict[str, str]:
    """The primary damage field PoB measures with the item equipped and with the slot empty."""
    from exilelens.items.primary_metric import resolve_primary_metric

    axes = generator.get("axes") or {}
    blob = dict(build_blob or {})
    base = resolve_primary_metric(blob, metrics_from_axes(axes.get("base")))
    blank = resolve_primary_metric(blob, metrics_from_axes(axes.get("blank_item")))
    return {"base_field": str(base.pob_field or ""), "blank_field": str(blank.pob_field or "")}


def _join(words: list[str]) -> str:
    if len(words) <= 1:
        return "".join(words)
    return ", ".join(words[:-1]) + " and " + words[-1]


def _thousands(value: float) -> str:
    return f"{value:,.0f}"


def _headroom(generator: Mapping[str, Any], element: str, deltas: list[dict[str, Any]]) -> float:
    """How much more of a resistance gap a new item here can close than the current item does.

    Measured: the gap with the current item equipped (base), what the current item covers (slot-empty gap minus
    base gap), and the best single tested modifier. Never more than the gap that is actually left.
    """
    axes = generator.get("axes") or {}
    base_missing = _f(axes.get("base"), f"Missing{element}Resist")
    blank_missing = _f(axes.get("blank_item"), f"Missing{element}Resist")
    if base_missing is None or blank_missing is None or base_missing <= _EPS:
        return 0.0
    best = max((-float(d["delta"].get(f"Missing{element}Resist", 0.0)) for d in deltas), default=0.0)
    current = max(0.0, blank_missing - base_missing)
    return max(0.0, min(best - current, base_missing))


def _closable_gaps(generator: Mapping[str, Any], priorities: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    """Gaps a new item in this slot can close beyond what the current item already does.

    With current Build Priorities, only the gaps Analyze Build lists (it knows which resistances the build pins);
    without them, the elemental resistances only. A gap counts when the measured headroom is at least
    GAP_MIN_POINTS, so a slot whose current item already covers the gap is not offered.
    """
    deltas = mod_deltas(generator)
    if priorities is not None:
        targets, _notes = fix_targets(priorities, generator)
        gaps = []
        for target in targets:
            axis = str(target["axis"])
            if axis.endswith("Resist"):
                amount = _headroom(generator, axis[: -len("Resist")], deltas)
            else:
                amount = float(target["deficit"])
            if amount >= GAP_MIN_POINTS:
                gaps.append({"axis": axis, "deficit": amount})
        return gaps
    gaps = []
    for element in ELEMENTS[:3]:
        amount = _headroom(generator, element, deltas)
        if amount >= GAP_MIN_POINTS:
            gaps.append({"axis": f"{element}Resist", "deficit": amount})
    return gaps


def damage_axis(generator: Mapping[str, Any], fields: Mapping[str, str] | None = None) -> str:
    """The axis key PoB measured damage on: the generator's own damage stat, else the resolved primary field."""
    stat = str((generator.get("damage_stat") or {}).get("stat") or "")
    if stat:
        return stat
    field = str((fields or {}).get("base_field") or "")
    if field.startswith("Minion."):
        return "Minion" + field[len("Minion."):]
    return field or "CombinedDPS"


def slot_potential(generator: Mapping[str, Any], fields: Mapping[str, str] | None = None) -> dict[str, Any]:
    """What the whole current item adds now and what the best single tested stat would add, per axis and combined.

    MEASURED by PoB in the generator pass: ``current`` is the build with the item minus the build with a mod-less item
    of the same base; a stat's gain is its single-stat delta against that mod-less item. All values are percent of the
    build's total with the current item equipped. The combined score weighs damage 1.0 and EHP EHP_RANK_WEIGHT, the
    Stronger build ratios the search itself uses, so a weapon carrying the build's damage never shows "room" for EHP.
    """
    axes = generator.get("axes") or {}
    base, blank = axes.get("base") or {}, axes.get("blank_item") or {}
    out: dict[str, Any] = {"damage_axis": damage_axis(generator, fields)}
    totals: dict[str, tuple[str, float]] = {}
    for key, axis in (("damage", out["damage_axis"]), ("ehp", "TotalEHP")):
        total, empty = _f(base, axis), _f(blank, axis)
        if total is None or empty is None or total <= _EPS:
            continue
        totals[key] = (axis, total)
        out[f"current_{key}"] = 100.0 * (total - empty) / total
    if not totals:
        return out
    best: dict[str, Any] | None = None
    for row in mod_deltas(generator):
        gains = {key: 100.0 * float(row["delta"].get(axis, 0.0)) / total for key, (axis, total) in totals.items()}
        score = gains.get("damage", 0.0) + EHP_RANK_WEIGHT * gains.get("ehp", 0.0)
        if score > _EPS and (best is None or score > best["score"]):
            best = {"score": score, "line": str(row.get("line") or ""), "damage": gains.get("damage", 0.0),
                    "ehp": gains.get("ehp", 0.0)}
    out["current_score"] = _current_share(out)
    if best and best["line"]:
        out["best"] = best
        out["room"] = best["score"] - out["current_score"]
    return out


#: Stats kept per slot for the Upgrades charts (concept N2): the strongest single tested stats, by combined score.
CHART_MAX_STATS = 8


def slot_chart_numbers(generator: Mapping[str, Any], potential: Mapping[str, Any]) -> dict[str, Any]:
    """The measured numbers behind the Upgrades charts for one slot (no words, no Qt).

    MEASURED by PoB in the generator pass, all against the slot holding a mod-less item of the same base: what the
    current item adds (percent of the build's total), each tested stat's gain on its own, and per resistance the gap
    with the current item, with the mod-less item and how much a stat closes. Nothing here is estimated.
    """
    axes = generator.get("axes") or {}
    base, blank = axes.get("base") or {}, axes.get("blank_item") or {}
    totals: dict[str, tuple[str, float]] = {}
    for key, axis in (("damage", str(potential.get("damage_axis") or "")), ("ehp", "TotalEHP")):
        total = _f(base, axis)
        if axis and total is not None and total > _EPS and _f(blank, axis) is not None:
            totals[key] = (axis, total)
    resists: dict[str, dict[str, float]] = {}
    for element in ELEMENTS:
        now, empty = _f(base, f"Missing{element}Resist"), _f(blank, f"Missing{element}Resist")
        value = _f(base, f"{element}Resist")
        if now is None or empty is None or value is None:
            continue
        resists[element] = {"value": value, "missing_now": max(0.0, now), "missing_blank": max(0.0, empty)}
    stats: list[dict[str, Any]] = []
    for row in mod_deltas(generator):
        delta = row["delta"]
        gains = {key: 100.0 * float(delta.get(axis, 0.0)) / total for key, (axis, total) in totals.items()}
        closing = {el: -float(delta.get(f"Missing{el}Resist", 0.0)) for el in resists}
        closing = {el: amount for el, amount in closing.items() if amount > _EPS}
        score = gains.get("damage", 0.0) + EHP_RANK_WEIGHT * gains.get("ehp", 0.0)
        if score <= _EPS and not closing:
            continue
        stats.append({"line": str(row.get("line") or ""), "damage": gains.get("damage", 0.0),
                      "ehp": gains.get("ehp", 0.0), "score": score, "closing": closing})
    stats = [stat for stat in stats if stat["line"]]
    stats.sort(key=lambda stat: (-stat["score"], -sum(stat["closing"].values()), stat["line"]))
    return {
        "damage_word": _damage_word(potential),
        "measured": sorted(totals),
        "current_damage": float(potential.get("current_damage") or 0.0),
        "current_ehp": float(potential.get("current_ehp") or 0.0),
        "current_score": _current_share(potential),
        "room": float(potential.get("room") or 0.0),
        "resists": resists,
        "stats": stats[:CHART_MAX_STATS],
    }


def pct_text(value: float) -> str:
    """24 -> "24", 4.63 -> "4.6", 0.48 -> "0.5"."""
    value = abs(float(value))
    return f"{value:.0f}" if value >= 10 else (f"{value:.1f}".rstrip("0").rstrip(".") or "0")


def _damage_word(potential: Mapping[str, Any]) -> str:
    return "minion damage" if str(potential.get("damage_axis") or "").startswith("Minion") else "damage"


def _current_share(potential: Mapping[str, Any]) -> float:
    damage = float(potential.get("current_damage") or 0.0)
    ehp = float(potential.get("current_ehp") or 0.0)
    return damage + EHP_RANK_WEIGHT * ehp


def _amounts(potential: Mapping[str, Any], damage: float, ehp: float) -> str:
    """"24% damage", "11% EHP", "3% damage and 12% EHP" (parts under 0.1% left out)."""
    parts = []
    if abs(damage) >= 0.05:
        parts.append(f"{pct_text(damage)}% {_damage_word(potential)}")
    if abs(ehp) >= 0.05:
        parts.append(f"{pct_text(ehp)}% EHP")
    return " and ".join(parts)


def _now_text(potential: Mapping[str, Any], item: str) -> str:
    if not item:
        return "The slot is empty now."
    damage, ehp = float(potential.get("current_damage") or 0.0), float(potential.get("current_ehp") or 0.0)
    if damage <= -0.05 and ehp < 0.05:
        return f"Your current item lowers {_damage_word(potential)} by {pct_text(damage)}% now."
    added = _amounts(potential, max(damage, 0.0), max(ehp, 0.0))
    return f"Your current item adds {added} now." if added else "Your current item adds almost nothing now."


def _nothing_detail(potential: Mapping[str, Any], item: str) -> str:
    """One line for a slot with no stand-out: what the current item adds."""
    if not item or "best" not in potential:
        return ""
    damage, ehp = float(potential.get("current_damage") or 0.0), float(potential.get("current_ehp") or 0.0)
    added = _amounts(potential, damage if damage >= 0.5 else 0.0, ehp if ehp >= 0.5 else 0.0)
    return f"Adds {added} now. No single stat beats it." if added else ""


def _gap_words(gaps: Iterable[Mapping[str, Any]]) -> list[str]:
    words = []
    for gap in gaps:
        axis = str(gap.get("axis") or "")
        amount = float(gap.get("deficit") or 0.0)
        if axis.endswith("Resist"):
            words.append(f"{axis[:-len('Resist')]} {amount:.0f}%")
        else:
            words.append(f"{_ATTRIBUTE_WORDS.get(axis, axis)} {amount:.0f}")
    return words


def _gap_long_words(gaps: Iterable[Mapping[str, Any]]) -> list[str]:
    words = []
    for gap in gaps:
        axis = str(gap.get("axis") or "")
        amount = float(gap.get("deficit") or 0.0)
        if axis.endswith("Resist"):
            words.append(f"{axis[:-len('Resist')]} resistance {amount:.0f}%")
        else:
            words.append(f"{_ATTRIBUTE_WORDS.get(axis, axis)} {amount:.0f}")
    return words


def _cost(generator: Mapping[str, Any]) -> dict[str, Any]:
    """What the current item measurably costs: EHP and resistance gaps that close with the slot empty."""
    axes = generator.get("axes") or {}
    base, blank = axes.get("base") or {}, axes.get("blank_item") or {}
    ehp_before, ehp_after = _f(base, "TotalEHP"), _f(blank, "TotalEHP")
    ehp = None
    if ehp_before and ehp_after is not None and ehp_after > ehp_before * (1 + EHP_COST_FRACTION):
        ehp = (ehp_before, ehp_after)
    closing = []
    for element in ELEMENTS:
        before, after = _f(base, f"Missing{element}Resist"), _f(blank, f"Missing{element}Resist")
        if before is not None and after is not None and before > _EPS and after < before - _EPS:
            closing.append(element)
    return {"ehp": ehp, "closing": closing}


_ESTIMATE_WORDS = {
    "MEANINGFUL_UPGRADE": "a meaningful upgrade", "MINOR_UPGRADE": "a minor upgrade", "SIDEGRADE": "a sidegrade",
    "MINOR_DOWNGRADE": "a minor downgrade", "MEANINGFUL_DOWNGRADE": "a downgrade",
}


def estimate_text(estimate: Mapping[str, Any] | None) -> str:
    """"A good rare here would likely be a minor upgrade (estimate)." Empty without an estimate."""
    if not estimate or not estimate.get("verdict"):
        return ""
    words = _ESTIMATE_WORDS.get(str(estimate["verdict"]), str(estimate["verdict"]).replace("_", " ").lower())
    if str(estimate["verdict"]).endswith("UPGRADE"):
        return f"A good rare here would likely be {words} for Item Check (estimate)."
    return f"Even a good rare here would likely be only {words} for Item Check (estimate)."


def slot_opportunity(
    generator: Mapping[str, Any],
    *,
    slot_row: Mapping[str, Any],
    fields: Mapping[str, str] | None = None,
    priorities: Mapping[str, Any] | None = None,
    profile: str | None = None,
) -> dict[str, Any]:
    """One slot-map row, in words, plus Item Check's likely verdict for a good rare here when ``profile`` is set."""
    row = _slot_row(generator, slot_row=slot_row, fields=fields, priorities=priorities, profile=profile)
    extra = estimate_text(row.get("estimate"))
    if extra and row.get("kind") in {STAND_OUT_ROOM, NOTHING}:
        row["detail"] = f"{row['detail']} {extra}".strip()
    return row


def _slot_row(
    generator: Mapping[str, Any],
    *,
    slot_row: Mapping[str, Any],
    fields: Mapping[str, str] | None = None,
    priorities: Mapping[str, Any] | None = None,
    profile: str | None = None,
) -> dict[str, Any]:
    """One slot-map row, in words. ``fields`` comes from :func:`primary_fields` (measured on the worker).

    ``profile`` (Item Check's value profile) adds ``estimate``: how Item Check would likely judge a good rare here
    against the equipped item (recommendation layer B, :func:`judge_weights.realistic_item`)."""
    label = str(slot_row.get("label") or slot_row.get("slot") or "")
    item = str(slot_row.get("item_name") or "")
    row: dict[str, Any] = {
        "slot": str(slot_row.get("slot") or ""),
        "label": label,
        "item_name": item,
        "weapon_set": int(slot_row.get("weapon_set") or 1),
        "kind": NOTHING,
        "title": "",
        "detail": "",
        "action": "Search",
        "mode": "BETTER_FOR_BUILD",
        "gap_total": 0.0,
        "gap_key": "",
        "rank": 0.0,
        "current_share": 0.0,
    }
    fields = dict(fields or {})
    potential = slot_potential(generator, fields)
    if profile is not None:
        from exilelens.upgrade.judge_weights import realistic_item

        row["estimate"] = realistic_item(generator, damage_axis=potential["damage_axis"], profile=profile)
    row["current_share"] = float(potential.get("current_score") or 0.0)
    row["chart"] = slot_chart_numbers(generator, potential)
    gaps = _closable_gaps(generator, priorities)
    row["gap_total"] = sum(float(g["deficit"]) for g in gaps)
    row["gap_key"] = ", ".join(_gap_long_words(gaps))
    base_field, blank_field = fields.get("base_field", ""), fields.get("blank_field", "")
    if item and base_field and blank_field and base_field != blank_field:
        # Decision 7: only a change of the measured damage type counts, never a large drop of the same type.
        row.update(
            kind=STAND_OUT_DEPENDS,
            title=f"Your build depends on {item}",
            detail=(
                f"Without it, Path of Building measures {_FIELD_WORDS.get(blank_field.split('.')[-1], blank_field)} "
                f"instead of {_FIELD_WORDS.get(base_field.split('.')[-1], base_field)}. Search for a replacement of "
                f"the same kind; Item Check compares each one with {item}."
            ),
            action="Search",
        )
        return row
    room = float(potential.get("room") or 0.0)
    if room >= ROOM_MIN_SCORE:
        best = potential["best"]
        lead = (f"+{pct_text(best['damage'])}% {_damage_word(potential)}"
                if best["damage"] >= EHP_RANK_WEIGHT * best["ehp"] else f"+{pct_text(best['ehp'])}% EHP")
        parts = [f"{best['line']} alone adds about {_amounts(potential, best['damage'], best['ehp'])}.",
                 _now_text(potential, item)]
        if gaps:
            parts.append(f"It can also close {_join(_gap_words(gaps))}.")
        row.update(
            kind=STAND_OUT_ROOM,
            title=f"Up to {lead} from one stat",
            detail=" ".join(parts),
            action="Search",
            mode="BETTER_FOR_BUILD",
            rank=room,
        )
        return row
    cost = _cost(generator) if item else {"ehp": None, "closing": []}
    if cost["ehp"] or cost["closing"]:
        parts = []
        what = []
        if cost["closing"]:
            what.append("resistances")
        if cost["ehp"]:
            what.append("EHP")
            parts.append(f"EHP rises from {_thousands(cost['ehp'][0])} to {_thousands(cost['ehp'][1])}")
        if cost["closing"]:
            noun = "gap closes" if len(cost["closing"]) == 1 else "gaps close"
            parts.append(f"the {_join(cost['closing'])} {noun}")
        row.update(
            kind=STAND_OUT_COST,
            title=f"{item} costs you {' and '.join(what)}",
            detail=(f"With {label} empty, {_join(parts)}. What Path of Building doesn't measure, such as item "
                    "rarity, isn't counted; keep it if you wear it for that."),
            action="Stronger build",
            mode="BETTER_FOR_BUILD",
        )
        return row
    if gaps:
        noun = "item" if label not in {"Ring 1", "Ring 2"} else "ring"
        row.update(
            kind=STAND_OUT_GAPS,
            title=f"{label} can close gaps",
            detail=f"A new {noun} here can close {_join(_gap_words(gaps))}.",
            action="Fix gaps",
            mode="FIX_MY_BUILD",
        )
        return row
    row["detail"] = _nothing_detail(potential, item)
    return row


def _collapse_shared_gaps(first: list[dict[str, Any]], nothing: list[dict[str, Any]]) -> None:
    """Slots whose only stand-out is the same gap become one row, not one identical row per slot.

    Fix gaps starts in the slot whose current item adds the least (measured), so the search costs the least to try.
    The other slots move to "Nothing stands out" and keep their own Search button.
    """
    groups: dict[str, list[dict[str, Any]]] = {}
    for entry in first:
        if entry.get("kind") == STAND_OUT_GAPS and entry.get("gap_key"):
            groups.setdefault(str(entry["gap_key"]), []).append(entry)
    for key, rows in groups.items():
        if len(rows) < 2:
            continue
        rows.sort(key=lambda r: (float(r.get("current_share") or 0.0), r["_order"]))
        pick = rows[0]
        labels = [str(r.get("label") or r.get("slot")) for r in sorted(rows, key=lambda r: r["_order"])]
        pick.update(
            shared=labels,
            title=f"Gaps to close: {key}",
            detail=(f"{len(labels)} slots can roll it: {_join(labels)}. Your {pick['label']} adds the least now, "
                    "so Fix gaps starts there."),
        )
        for other in rows[1:]:
            first.remove(other)
            other.update(kind=NOTHING, title="", detail=f"Can also close {key}.", action="Search",
                         mode="BETTER_FOR_BUILD")
            nothing.append(other)


def slot_map(rows: Iterable[Mapping[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Group checked slots: "Where to look first" (most room first, then kind and gap size) and "Nothing stands out"."""
    first, nothing = [], []
    for index, row in enumerate(rows):
        entry = {**dict(row), "_order": index}
        (nothing if entry.get("kind") == NOTHING else first).append(entry)
    _collapse_shared_gaps(first, nothing)
    first.sort(key=lambda r: (_KIND_ORDER.get(str(r.get("kind")), 9), -float(r.get("rank") or 0.0),
                              -float(r.get("gap_total") or 0.0), r["_order"]))
    nothing.sort(key=lambda r: r["_order"])
    for entry in first + nothing:
        entry.pop("_order", None)
    return {"first": first, "nothing": nothing}


def summary_line(rows: Iterable[Mapping[str, Any]]) -> str:
    """Analyze Build's one line: how many slots are worth a search, and the first one (board F 1)."""
    grouped = slot_map(rows)
    worth = [row for row in grouped["first"] if row.get("kind") != STAND_OUT_DEPENDS]
    depends = [row for row in grouped["first"] if row.get("kind") == STAND_OUT_DEPENDS]
    if not worth:
        if depends:
            return f"No slot stands out for a search. Your build depends on {depends[0]['item_name']} in {depends[0]['label']}."
        return "Nothing stands out in your equipped slots. You can still search any slot."
    top = worth[0]
    count = len(worth)
    what = str(top["title"])
    if top.get("kind") == STAND_OUT_GAPS and top.get("detail") and not top.get("shared"):
        detail = str(top["detail"]).rstrip(".")
        what = detail[:1].lower() + detail[1:]
    elif what:
        what = what[:1].lower() + what[1:] if top.get("shared") else what
    return f"{count} slot{'s' if count != 1 else ''} worth a search. {top['label']} first: {what}."


IDLE = "IDLE"
RUNNING = "RUNNING"
STOPPED = "STOPPED"
DONE = "DONE"
FAILED = "FAILED"


class SlotCheckRun:
    """A stoppable, one-slot-at-a-time check (the equipped slots, or the jewel sockets on request).

    Each slot is its own worker request, so Item Check (Shift+C) always runs between two slots.
    """

    def __init__(self, kind: str = "slots") -> None:
        self.kind = kind
        self.status = IDLE
        self.slots: list[dict[str, Any]] = []
        self.rows: dict[str, dict[str, Any]] = {}
        self.failed: dict[str, str] = {}
        self.current: str = ""
        self.request_id: int | None = None
        self.generation = 0
        self.failure_state = ""

    def start(self, slots: Iterable[Mapping[str, Any]], *, generation: int) -> None:
        self.slots = [dict(slot) for slot in slots]
        self.rows.clear()
        self.failed.clear()
        self.current = ""
        self.request_id = None
        self.generation = generation
        self.failure_state = ""
        self.status = RUNNING if self.slots else DONE

    def resume(self) -> None:
        if self.status == STOPPED and self.pending():
            self.status = RUNNING

    def pending(self) -> list[dict[str, Any]]:
        return [slot for slot in self.slots if slot["slot"] not in self.rows and slot["slot"] not in self.failed]

    def next_slot(self) -> dict[str, Any] | None:
        if self.status != RUNNING:
            return None
        pending = self.pending()
        if not pending:
            self.status = DONE
            self.current = ""
            return None
        self.current = pending[0]["slot"]
        return pending[0]

    def slot_row(self, slot: str) -> dict[str, Any]:
        return next((row for row in self.slots if row["slot"] == slot), {"slot": slot, "label": slot})

    def record(self, slot: str, row: Mapping[str, Any]) -> None:
        self.rows[slot] = dict(row)
        self.request_id = None
        self.current = ""

    def fail(self, slot: str, words: str) -> None:
        self.failed[slot] = words
        self.request_id = None
        self.current = ""

    def stop(self) -> None:
        if self.status == RUNNING:
            self.status = STOPPED
        self.request_id = None
        self.current = ""

    def abort(self, failure_state: str) -> None:
        """A failure no other slot can avoid (PoB not connected, mod list missing): stop and say why."""
        self.status = FAILED
        self.failure_state = failure_state
        self.request_id = None
        self.current = ""

    def reset(self) -> None:
        self.start([], generation=self.generation)
        self.status = IDLE

    def to_dict(self) -> dict[str, Any]:
        checked = [slot for slot in self.slots if slot["slot"] in self.rows]
        grouped = slot_map(self.rows[slot["slot"]] for slot in checked)
        return {
            "kind": self.kind,
            "status": self.status,
            "total": len(self.slots),
            "checked": len(checked),
            "current": self.current,
            "current_label": self.slot_row(self.current).get("label", "") if self.current else "",
            "checked_labels": [slot.get("label") or slot["slot"] for slot in checked],
            "pending_labels": [slot.get("label") or slot["slot"] for slot in self.pending() if slot["slot"] != self.current],
            "failed": [{"slot": slot, "label": self.slot_row(slot).get("label", slot), "words": words}
                       for slot, words in self.failed.items()],
            "failure_state": self.failure_state,
            "first": grouped["first"],
            "nothing": grouped["nothing"],
            "summary": summary_line(self.rows[slot["slot"]] for slot in checked) if self.status == DONE else "",
        }
