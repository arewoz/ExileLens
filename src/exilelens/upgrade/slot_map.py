"""UF-05: the slot opportunity map (no Qt).

Path of Building's trade query generator already measures each slot three ways in one pass: the build as it is, the
slot empty, and every tested modifier on its own. This module turns that into words: where to look first, what the
current item measurably costs, which gaps a new item could close, and when the build depends on the item.

It never estimates an upgrade, never shows a score, percentage or headroom, and never says an item is "worse than an
empty slot". Item Check judges each real item.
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
STAND_OUT_DEPENDS = "DEPENDS"
STAND_OUT_COST = "COST"
STAND_OUT_GAPS = "GAPS"
NOTHING = "NOTHING"
_KIND_ORDER = {STAND_OUT_DEPENDS: 0, STAND_OUT_COST: 1, STAND_OUT_GAPS: 2, NOTHING: 3}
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


def slot_opportunity(
    generator: Mapping[str, Any],
    *,
    slot_row: Mapping[str, Any],
    fields: Mapping[str, str] | None = None,
    priorities: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """One slot-map row, in words. ``fields`` comes from :func:`primary_fields` (measured on the worker)."""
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
    }
    fields = dict(fields or {})
    base_field, blank_field = fields.get("base_field", ""), fields.get("blank_field", "")
    if item and base_field and blank_field and base_field != blank_field:
        # Decision 7: only a change of the measured damage type counts, never a large drop of the same type.
        row.update(
            kind=STAND_OUT_DEPENDS,
            title=f"Your build depends on {item}",
            detail=(
                f"With {label} empty, Path of Building measures {_FIELD_WORDS.get(blank_field.split('.')[-1], blank_field)} "
                f"instead of {_FIELD_WORDS.get(base_field.split('.')[-1], base_field)}, so Item Check can compare only "
                "defense in this slot. Upgrades doesn't search this slot."
            ),
            action="Search anyway",
        )
        return row
    gaps = _closable_gaps(generator, priorities)
    row["gap_total"] = sum(float(g["deficit"]) for g in gaps)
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
    return row


def slot_map(rows: Iterable[Mapping[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Group checked slots: "Where to look first" (ordered by kind, then gap size) and "Nothing stands out"."""
    first, nothing = [], []
    for index, row in enumerate(rows):
        entry = {**dict(row), "_order": index}
        (nothing if entry.get("kind") == NOTHING else first).append(entry)
    first.sort(key=lambda r: (_KIND_ORDER.get(str(r.get("kind")), 9), -float(r.get("gap_total") or 0.0), r["_order"]))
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
    if top.get("kind") == STAND_OUT_GAPS and top.get("detail"):
        detail = str(top["detail"]).rstrip(".")
        what = detail[:1].lower() + detail[1:]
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
