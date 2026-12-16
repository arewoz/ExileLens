"""Build › Slots & upgrades (E2), no Qt: the last analysis joined to the Upgrades slot list.

The Upgrades page lists the searchable slots by their Path of Building slot ("Gloves", "Ring 1", "Weapon 1") and a
weapon set; the analysis lists the slots it measured with the same PoB slot name. This module matches the two, so one
slot list can say what each equipped item gives now (the analysis) next to how much room a better one has (the slot
check). Presentation only: every number is one PoB already measured for that analysis.
"""

from __future__ import annotations

from typing import Any, Iterable, Mapping

from exilelens.analysis.chart_model import ITEM_METRICS, _gives, _not_measured_reason, item_detail, items_model, signed
from exilelens.analysis.view import all_slot_rows

_EPS = 0.05
GIVES_CAPTION = ("Size: what the item's own mods give your build (Path of Building, the item measured without its mods). "
                 "Hatched: couldn't measure this item.")


def _key(pob_slot: Any, weapon_set: Any) -> str:
    return f"{pob_slot}|{int(weapon_set or 1)}"


def analysis_slots(result: Mapping[str, Any] | None) -> dict[str, int]:
    """``"<PoB slot>|<weapon set>"`` -> the slot's index in ``all_slot_rows(result)``.

    The active set's slots count as set 1, the set the Upgrades list searches; the other weapon sets keep their number.
    """
    keys: dict[str, int] = {}
    for index, slot in enumerate(all_slot_rows(result or {})):
        pob_slot = str(slot.get("pob_slot") or "")
        if not pob_slot:
            continue
        weapon_set = slot.get("weapon_set") if slot.get("weapon_set_active") is False else 1
        keys.setdefault(_key(pob_slot, weapon_set), index)
    return keys


def _index_for(result: Mapping[str, Any] | None, row: Mapping[str, Any], keys: Mapping[str, int] | None = None) -> int | None:
    keys = analysis_slots(result) if keys is None else keys
    return keys.get(_key(row.get("slot"), row.get("weapon_set")))


def gives_word(slot: Mapping[str, Any]) -> str:
    """"gives Damage +4.1% · EHP +2.2%", "gives nothing measured" or why it couldn't be measured."""
    gives = _gives(slot)
    if gives is None:
        return _not_measured_reason(slot)
    parts = [f"{label} {signed(gives[key])}" for key, label in ITEM_METRICS if abs(gives[key]) >= _EPS]
    return f"gives {' · '.join(parts)}" if parts else "gives nothing measured"


def slot_gives_words(result: Mapping[str, Any] | None, rows: Iterable[Mapping[str, Any]]) -> dict[str, str]:
    """Upgrades slot id -> what its equipped item gives, for the slots the analysis measured with an item in them."""
    if not result:
        return {}
    slots = list(all_slot_rows(result))
    keys = analysis_slots(result)
    words: dict[str, str] = {}
    for row in rows:
        if not row.get("equipped"):
            continue
        index = _index_for(result, row, keys)
        if index is not None:
            words[str(row["slot"])] = gives_word(slots[index])
    return words


def slot_detail(result: Mapping[str, Any] | None, row: Mapping[str, Any]) -> dict[str, Any] | None:
    """What the item in this Upgrades slot gives now and every stat measured on the slot, or None (not analysed)."""
    if not result or not row.get("equipped"):
        return None
    index = _index_for(result, row)
    detail = item_detail(result, index) if index is not None else None
    if detail is None:
        return None
    return {**detail, "label": str(row.get("label") or detail["label"]), "slot": str(row["slot"])}


def gives_ring(result: Mapping[str, Any] | None, rows: Iterable[Mapping[str, Any]], metric: str = "damage") -> dict[str, Any] | None:
    """The "What it gives" lens of the slot ring: the analysis item ring keyed by the Upgrades slot ids.

    Slots the Upgrades list cannot search (another weapon set) are left out. None when nothing was analysed.
    """
    if not result:
        return None
    rows = [row for row in rows if row.get("equipped")]
    keys = analysis_slots(result)
    by_index = {index: row for row in rows if (index := _index_for(result, row, keys)) is not None}
    model = items_model(result, metric)
    segments, slots = [], {}
    for seg in model["segments"]:
        row = by_index.get(int(seg["slot"]))
        if row is None:
            continue
        slot = str(row["slot"])
        segments.append({**seg, "slot": slot, "label": str(row.get("label") or seg["label"])})
        detail = slot_detail(result, row)
        if detail is not None:
            slots[slot] = detail
    if not segments:
        return None
    name = dict(ITEM_METRICS)[model["metric"]]
    top = max((seg for seg in segments if seg["state"] == "room"), key=lambda seg: seg["room"], default=None)
    summary = (f"{top['label']} gives the most {name if name == 'EHP' else name.lower()}: {top['word']}." if top
               else "No item's mods measurably change this.")
    return {
        "metric": model["metric"],
        "segments": segments,
        "slots": slots,
        "selected": top["slot"] if top else segments[0]["slot"],
        "summary": summary,
        "caption": GIVES_CAPTION,
    }
