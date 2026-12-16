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


# ------------------------------------------------------------------------------------------- E3: the Summary tab

WHERE_TO_LOOK_CAPTION = ("Each slot: what your item gives now, and how much room a better one has. Path of Building "
                         "measures the room with one good stat at a time.")


def _run_rows(run: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    """Every checked slot of the slot check, in its own order: the stand-outs first, then the rest."""
    run = run or {}
    return [dict(row) for row in [*(run.get("first") or []), *(run.get("nothing") or [])] if row.get("slot")]


def where_to_look(run: Mapping[str, Any] | None, gives: Mapping[str, str] | None = None, *, limit: int = 3) -> list[dict[str, Any]]:
    """The slot check's first slots for the Summary: label, what the item gives now, the room a better one has."""
    gives = gives or {}
    rows = []
    for row in list((run or {}).get("first") or [])[:limit]:
        slot = str(row.get("slot") or "")
        if not slot:
            continue
        rows.append({"slot": slot, "label": str(row.get("label") or slot), "gives": str(gives.get(slot) or ""),
                     "room": str(row.get("title") or ""), "action": str(row.get("action") or "Search")})
    return rows


def slot_check_words(run: Mapping[str, Any] | None) -> str:
    """The slot check's state in a few words for the Summary status line; empty before it ever ran."""
    run = run or {}
    status = str(run.get("status") or "")
    if status == "RUNNING":
        return f"Slot check {int(run.get('checked') or 0)} of {int(run.get('total') or 0)}…"
    if status == "DONE":
        return "Slot check done"
    if status == "STOPPED":
        return "Slot check stopped"
    if status == "FAILED" or run.get("failure_state"):
        return "Slot check couldn't run"
    return ""


def _is_ehp(row: Mapping[str, Any]) -> bool:
    return str(row.get("title") or "").endswith("EHP from one stat")


def action_slots(action: Mapping[str, Any], run: Mapping[str, Any] | None, *, limit: int = 2) -> list[dict[str, Any]]:
    """The slots where a better item serves one action of the analysis' plan, best first.

    A resistance or attribute fix: the slots whose new item can close that gap (the slot check measured the headroom).
    An improvement: the slots with room for that axis, by their measured room. Anything else has no slot.
    """
    from exilelens.upgrade.slot_map import STAND_OUT_ROOM

    rows = _run_rows(run)
    kind = str(action.get("kind") or "")
    subject = str(action.get("subject") or "")
    if kind == "FIX" and action.get("fix_kind") == "RESISTANCE_CAP" and subject:
        word = f"{subject.split(' ')[0]} resistance".lower()
        picked = [row for row in rows if word in str(row.get("gap_key") or "").lower()]
    elif kind == "FIX" and action.get("fix_kind") == "ATTRIBUTE_REQUIREMENT" and subject:
        picked = [row for row in rows if subject.lower() in str(row.get("gap_key") or "").lower()]
    elif kind == "IMPROVE":
        ehp = str(action.get("axis") or "") in {"ehp", "max_hit"}
        picked = sorted((row for row in rows if row.get("kind") == STAND_OUT_ROOM and _is_ehp(row) == ehp),
                        key=lambda row: -float(row.get("rank") or 0.0))
    else:
        picked = []
    return [{"slot": str(row["slot"]), "label": str(row.get("label") or row["slot"])} for row in picked[:limit]]


def _names(labels: list[str]) -> str:
    return labels[0] if len(labels) == 1 else f"{', '.join(labels[:-1])} and {labels[-1]}"


def action_links(result: Mapping[str, Any] | None, run: Mapping[str, Any] | None) -> list[dict[str, Any] | None]:
    """Per action of the analysis' plan (same order as its Next actions): the sentence naming the slots and the
    first slot's id, or None when no checked slot serves it."""
    plan = ((result or {}).get("actionable") or {}).get("action_plan") or []
    links: list[dict[str, Any] | None] = []
    for action in plan:
        slots = action_slots(action, run)
        if not slots:
            links.append(None)
            continue
        labels = [slot["label"] for slot in slots]
        if action.get("kind") == "IMPROVE":
            axis = "damage" if str(action.get("axis") or "") == "damage" else "EHP"
            words = f"{_names(labels)} {'has' if len(labels) == 1 else 'have'} the most room for {axis}."
        else:
            words = f"A new item in {_names(labels)} can close it."
        links.append({"words": words, "slot": slots[0]["slot"], "label": slots[0]["label"]})
    return links
