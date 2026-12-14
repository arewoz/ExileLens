"""Upgrades charts (concept N2), no Qt: the finished slot check as a radar, a ring of slots and a stat chart.

Every value comes from the slot check (:func:`exilelens.upgrade.slot_map.slot_chart_numbers`). PoB measures each slot
against the same slot holding a mod-less item of the same base, so "with" means: that slot holds the one stat instead
of your item. The radar has no absolute scale (PoB has none): damage and EHP are drawn as a change against the build
now, which sits on a fixed ring; resistances are drawn against their cap. Only measured axes are drawn.
"""

from __future__ import annotations

from typing import Any, Iterable, Mapping

from exilelens.upgrade.slot_map import (
    ELEMENTS,
    NOTHING,
    STAND_OUT_COST,
    STAND_OUT_DEPENDS,
    STAND_OUT_GAPS,
    STAND_OUT_ROOM,
    pct_text,
)

_EPS = 1e-6
#: Where "your build now" sits on the damage and EHP axes (0 = centre, 1 = edge).
NOW_RING = 0.6
RADAR_AXES = (("damage", "Damage"), ("ehp", "EHP")) + tuple((el, f"{el} res") for el in ELEMENTS)
ROOM, OTHER, NONE, LIMITED, PENDING = "room", "other", "none", "limited", "pending"
_KIND_STATE = {
    STAND_OUT_ROOM: (ROOM, "Room for one stat"),
    STAND_OUT_GAPS: (OTHER, "Can close gaps"),
    STAND_OUT_COST: (OTHER, "Item costs you"),
    STAND_OUT_DEPENDS: (OTHER, "Build depends on it"),
    NOTHING: (NONE, "Nothing stands out"),
}
RING_CAPTION = ("Size: how much one tested stat beats your item now. Hatched: couldn't check. "
                "Small and unlabelled: nothing stands out.")
RADAR_CAPTION = ("Damage and EHP: change against your build now (middle ring). Resistances: against their cap. "
                 "Path of Building gives no absolute scale, so this is not a rating.")


def _clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return max(low, min(high, value))


def gain_text(damage: float, ehp: float, closing: Mapping[str, float] | None = None, *,
              damage_word: str = "damage") -> str:
    """"+18% damage", "+4% EHP", "+12% Fire res" (resistance points), "no measured gain"."""
    if damage >= 0.05 and damage >= 0.5 * ehp:
        return f"+{pct_text(damage)}% {damage_word}"
    if ehp >= 0.05:
        return f"+{pct_text(ehp)}% EHP"
    if closing:
        element, amount = max(closing.items(), key=lambda kv: kv[1])
        return f"+{pct_text(amount)}% {element} res"
    return "no measured gain"


def _change_text(change: float) -> str:
    if abs(change) < 0.05:
        return "no change"
    return f"{'+' if change > 0 else '−'}{pct_text(change)}%"


def radar_axes(chart: Mapping[str, Any], stat: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    """Six axes, each with ``now`` and ``with`` (0..1), the words shown under the axis name and whether PoB measured it."""
    measured = set(chart.get("measured") or [])
    out: list[dict[str, Any]] = []
    for key, label in RADAR_AXES[:2]:
        entry = {"key": key, "label": label, "now": NOW_RING, "with": NOW_RING, "text": "not measured",
                 "measured": key in measured}
        if entry["measured"]:
            change = (float(stat.get(key) or 0.0) if stat else 0.0) - float(chart.get(f"current_{key}") or 0.0)
            entry["with"] = _clamp(NOW_RING * (1.0 + change / 100.0), 0.04, 1.0)
            entry["text"] = _change_text(change) if stat else "now"
            entry["change"] = change
        out.append(entry)
    resists = chart.get("resists") or {}
    for key, label in RADAR_AXES[2:]:
        entry = {"key": key, "label": label, "now": 0.0, "with": 0.0, "text": "not measured", "measured": False}
        numbers = resists.get(key)
        if numbers:
            cap = float(numbers["value"]) + float(numbers["missing_now"])
            if cap > _EPS:
                closing = float(((stat or {}).get("closing") or {}).get(key) or 0.0)
                with_missing = max(0.0, float(numbers["missing_blank"]) - closing) if stat else float(numbers["missing_now"])
                now_value, with_value = cap - float(numbers["missing_now"]), cap - with_missing
                entry.update(now=_clamp(now_value / cap), measured=True)
                entry["with"] = _clamp(with_value / cap)
                same = abs(with_value - now_value) < 0.5
                entry["text"] = f"{now_value:.0f}%" if same else f"{now_value:.0f}% → {with_value:.0f}%"
                if float(numbers["missing_now"]) <= _EPS and same:
                    entry["text"] = "at cap"
        out.append(entry)
    return out


def stat_rows(chart: Mapping[str, Any]) -> dict[str, Any]:
    """The stat chart: one mark per tested stat and the dashed line for what the current item adds now."""
    stats = list(chart.get("stats") or [])
    now = float(chart.get("current_score") or 0.0)
    scale = max([float(stat.get("score") or 0.0) for stat in stats] + [now, _EPS])
    word = str(chart.get("damage_word") or "damage")
    rows = [{
        "line": str(stat.get("line") or ""),
        "share": _clamp(float(stat.get("score") or 0.0) / scale),
        "text": gain_text(float(stat.get("damage") or 0.0), float(stat.get("ehp") or 0.0), stat.get("closing"),
                          damage_word=word),
    } for stat in stats]
    damage, ehp = float(chart.get("current_damage") or 0.0), float(chart.get("current_ehp") or 0.0)
    now_words = gain_text(damage, ehp, damage_word=word)
    return {
        "rows": rows,
        "now_share": _clamp(now / scale),
        "now_text": "Your item now adds almost nothing" if now_words == "no measured gain"
        else f"Your item now: {now_words}",
    }


def _radar_summary(label: str, axes: list[dict[str, Any]], stat: Mapping[str, Any] | None) -> str:
    if not stat:
        return f"Build profile for {label}: no tested stat to compare."
    moved = [f"{axis['label']} {axis['text']}" for axis in axes
             if axis["measured"] and (axis["key"] in {"damage", "ehp"} or "→" in axis["text"])
             and axis["text"] not in {"no change", "now", "at cap"}]
    what = "; ".join(moved) if moved else "nothing changes"
    return f"Build profile now and with {stat['line']} in {label} instead of your item: {what}."


def chart_model(run: Mapping[str, Any], order: Iterable[str] = ()) -> dict[str, Any] | None:
    """The three charts for a slot check run (``SlotCheckRun.to_dict()``), or None when nothing was measured yet.

    ``order`` is the slot order of the page's list, so the ring always runs the same way round.
    """
    rows = {str(row.get("slot")): row for row in list(run.get("first") or []) + list(run.get("nothing") or [])}
    if not any((row.get("chart") or {}).get("measured") for row in rows.values()):
        return None
    failed = {str(row.get("slot")): row for row in run.get("failed") or []}
    slots = list(dict.fromkeys([*order, *rows, *failed]))
    segments: list[dict[str, Any]] = []
    details: dict[str, dict[str, Any]] = {}
    for slot in slots:
        row = rows.get(slot)
        if row is None:
            fail = failed.get(slot)
            if fail is None:
                continue
            segments.append({"slot": slot, "label": str(fail.get("label") or slot), "state": LIMITED,
                             "word": "Couldn't check", "room": 0.0, "weight": 1.0})
            continue
        state, word = _KIND_STATE.get(str(row.get("kind")), (NONE, "Nothing stands out"))
        chart = dict(row.get("chart") or {})
        room = max(0.0, float(chart.get("room") or 0.0)) if state == ROOM else 0.0
        label = str(row.get("label") or slot)
        segments.append({"slot": slot, "label": label, "state": state, "word": word, "room": room,
                         "weight": 1.0 + room, "item": str(row.get("item_name") or "")})
        stat = (chart.get("stats") or [None])[0]
        axes = radar_axes(chart, stat)
        details[slot] = {
            "label": label,
            "item": str(row.get("item_name") or ""),
            "word": word,
            "stat_line": str(stat["line"]) if stat else "",
            "axes": axes,
            "radar_summary": _radar_summary(label, axes, stat),
            **stat_rows(chart),
        }
    roomy = sorted((seg for seg in segments if seg["state"] == ROOM), key=lambda seg: -seg["room"])
    selected = roomy[0]["slot"] if roomy else next((seg["slot"] for seg in segments if seg["slot"] in details), "")
    if roomy:
        top = roomy[0]
        rest = [seg["label"] for seg in roomy[1:4]]
        ring_summary = f"Slots sized by room. {top['label']} has the most room" + (
            f", then {', '.join(rest)}." if rest else ".")
    else:
        ring_summary = "Slots sized by room. No slot has room for one stat."
    limited = [seg["label"] for seg in segments if seg["state"] == LIMITED]
    if limited:
        ring_summary += f" Couldn't check: {', '.join(limited)}."
    return {
        "segments": segments,
        "slots": details,
        "selected": selected,
        "most_room": roomy[0]["slot"] if roomy else "",
        "ring_summary": ring_summary,
        "ring_caption": RING_CAPTION,
        "radar_caption": RADAR_CAPTION,
    }
