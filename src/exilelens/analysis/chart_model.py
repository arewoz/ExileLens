"""Analyze Build charts, no Qt: the finished analysis as defences, item, response, damage and passive charts.

Presentation only, like `analysis.view`: every number is one PoB already computed for this analysis (the baseline
output, the measured slot contributions and stat tests, the Tree Tools ranking). Nothing here measures, ranks or
reads a value profile. A chart that has no data says so in words; it never draws an invented value.
"""

from __future__ import annotations

import math
from typing import Any, Iterable, Mapping

from exilelens.analysis.view import all_slot_rows, short_change, slot_row_label

ELEMENTS = (("fire", "Fire"), ("cold", "Cold"), ("lightning", "Lightning"), ("chaos", "Chaos"))
DAMAGE_TYPES = (("Physical", "Physical"), ("Fire", "Fire"), ("Cold", "Cold"), ("Lightning", "Lightning"), ("Chaos", "Chaos"))
#: Hit versus damage over time: PoB's own per-second figures for the main skill.
DAMAGE_PARTS = (("TotalDPS", "Hits"), ("TotalDot", "Damage over time"), ("IgniteDPS", "Ignite"),
                ("BleedDPS", "Bleed"), ("PoisonDPS", "Poison"))
RESPONSE_AXES = (("offense", "Damage"), ("ehp", "EHP"), ("max_hit", "Max hit"), ("mobility", "Movement"))
ITEM_METRICS = (("damage", "Damage"), ("ehp", "EHP"))
#: Ring states, the same words the Upgrades ring uses (exilelens.upgrade.chart_model).
GIVES, NOTHING, NOT_MEASURED = "room", "none", "limited"
#: Equipment order around the item ring, clockwise from 12 o'clock.
_SLOT_ORDER = ("WEAPON_1", "OFFHAND_1", "WEAPON_2", "OFFHAND_2", "HELMET", "BODY_ARMOUR", "GLOVES", "BOOTS", "BELT",
               "AMULET", "RING_1", "RING_2")
_MAX_ROWS = 6
_EPS = 0.05  # a change under this many percent reads as nothing

ITEMS_CAPTION = ("Size: what the item's own mods give your build (Path of Building, the item measured without its mods). "
                 "Hatched: couldn't measure this item.")
RESPONSES_CAPTION = "Each stat tested once at the amount shown; results are not added together."
MAX_HIT_CAPTION = "The biggest hit of each damage type you survive, from Path of Building. Edge: your best type."
DAMAGE_CAPTION = "Shares of your main skill's damage in Path of Building, against the enemy you set."
PASSIVES_CAPTION = "Ranked by Tree Tools for your value profile; each passive is measured on its own."


def _num(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _leaf(node: Any) -> float | None:
    return _num(node.get("value")) if isinstance(node, Mapping) else _num(node)


def signed(value: float, digits: int = 1) -> str:
    return f"{value:+.{digits}f}%"


def amount(value: float) -> str:
    """4210 -> "4,210"; 18342 -> "18.3k"; 1250000 -> "1.25M"."""
    value = float(value)
    if abs(value) >= 1_000_000:
        return f"{value / 1_000_000:.2f}M"
    if abs(value) >= 10_000:
        return f"{value / 1000:.1f}k"
    return f"{value:,.0f}"


# ------------------------------------------------------------------------------------------------- raw inputs


def chart_inputs(raw: Mapping[str, Any]) -> dict[str, Any]:
    """The baseline values the charts read and the rest of the analysis does not keep. Absent stays absent."""

    def pick(names: Iterable[tuple[str, str]], suffix: str = "") -> dict[str, float]:
        out = {}
        for key, _label in names:
            value = _num(raw.get(f"{key}{suffix}"))
            if value is not None:
                out[key] = value
        return out

    return {
        "max_hit": pick(DAMAGE_TYPES, "MaximumHitTaken"),
        "hit_by_type": pick(DAMAGE_TYPES, "HitAverage"),
        "damage_parts": pick(DAMAGE_PARTS),
    }


# ----------------------------------------------------------------------------------------------------- defences


def _resist_row(key: str, label: str, row: Mapping[str, Any]) -> dict[str, Any] | None:
    current, cap = _leaf(row.get("current")), _leaf(row.get("cap"))
    if current is None or cap is None:
        return None
    overcap = max(0.0, _leaf(row.get("overcap")) or 0.0)
    missing = _leaf(row.get("missing"))
    missing = max(0.0, cap - current) if missing is None else max(0.0, missing)
    if missing > _EPS:
        state, text = "below", f"{current:.0f}% · {missing:.0f} short"
    elif overcap > _EPS:
        state, text = "over", f"{current:.0f}% · +{overcap:.0f} over cap"
    else:
        state, text = "capped", f"{current:.0f}% · capped"
    return {"key": key, "label": label, "current": current, "cap": cap, "overcap": overcap, "missing": missing,
            "state": state, "text": text}


def defence_model(result: Mapping[str, Any]) -> dict[str, Any]:
    defense = ((result.get("build_fingerprint") or {}).get("defense") or {})
    resistances = defense.get("resistances") or {}
    rows = [row for key, label in ELEMENTS if (row := _resist_row(key, label, resistances.get(key) or {}))]
    short = [row for row in rows if row["state"] == "below"]
    if short:
        resist_summary = "Below cap: " + ", ".join(f"{row['label']} ({row['missing']:.0f} short)" for row in short) + "."
    elif rows:
        resist_summary = "All resistances at cap."
    else:
        resist_summary = "Path of Building reported no resistances."
    hits = (result.get("chart_inputs") or {}).get("max_hit") or {}
    top = max(hits.values(), default=0.0)
    axes = []
    if top > 0:
        weakest = min(hits, key=lambda key: hits[key])
        axes = [{"key": key, "label": label, "value": hits[key], "share": max(0.0, hits[key] / top),
                 "text": amount(hits[key]), "weakest": key == weakest}
                for key, label in DAMAGE_TYPES if key in hits]
    weak = next((axis for axis in axes if axis["weakest"]), None)
    hit_summary = (f"Weakest against {weak['label'].lower()} hits: {weak['text']}." if weak and len(axes) > 1 else
                   "Path of Building reported no maximum hit." if not axes else "")
    pool = []
    for name, key in (("Life", "life"), ("Energy Shield", "energy_shield")):
        value = _leaf((defense.get(key) or {}).get("value"))
        if value:
            pool.append(f"{name} {amount(value)}")
    for name, key in (("Armour", "armour"), ("Evasion", "evasion")):
        value = _leaf(defense.get(key))
        if value:
            pool.append(f"{name} {amount(value)}")
    block = _leaf(defense.get("block_chance"))
    if block:
        pool.append(f"Block {block:.0f}%")
    return {"resists": rows, "resist_summary": resist_summary, "max_hit": axes, "max_hit_summary": hit_summary,
            "pool_line": " · ".join(pool)}


# --------------------------------------------------------------------------------------------------------- items


def _gives(slot: Mapping[str, Any]) -> dict[str, float] | None:
    """What the item's explicit mods give, as a positive change: PoB measured the slot without them."""
    contribution = slot.get("contribution") or {}
    if contribution.get("status") != "ok":
        return None
    damage, ehp = _num(contribution.get("offense_percent")), _num(contribution.get("ehp_percent"))
    if damage is None and ehp is None:
        return None
    return {"damage": -(damage or 0.0), "ehp": -(ehp or 0.0)}


def _gives_text(gives: Mapping[str, float]) -> str:
    parts = [f"{label} {signed(gives[key])}" for key, label in ITEM_METRICS if abs(gives[key]) >= _EPS]
    return " · ".join(parts) or "No measurable change"


def _not_measured_reason(slot: Mapping[str, Any]) -> str:
    contribution = slot.get("contribution") or {}
    if slot.get("analysis_limited"):
        return "couldn't measure (limited analysis)"
    if contribution.get("status") == "invalid":
        return "couldn't measure: without its mods your main skill stops working"
    return "couldn't measure this item"


def items_model(result: Mapping[str, Any], metric: str = "damage") -> dict[str, Any]:
    """The item ring: one segment per equipped item, keyed by its index in `all_slot_rows` (the page's slot list)."""
    metric = metric if metric in dict(ITEM_METRICS) else "damage"
    slots = list(all_slot_rows(result))
    order = {slot: index for index, slot in enumerate(_SLOT_ORDER)}
    indexed = sorted(enumerate(slots), key=lambda pair: (order.get(str(pair[1].get("product_slot")), 99),
                                                       int(pair[1].get("weapon_set") or 0), pair[0]))
    measured = [abs(g[metric]) for _i, slot in indexed if (g := _gives(slot))]
    total = sum(measured)
    floor = max(total * 0.04, 0.2) if total > 0 else 1.0
    segments = []
    for index, slot in indexed:
        gives = _gives(slot)
        label = slot_row_label(slot)
        if gives is None:
            state, weight, word, value = NOT_MEASURED, floor * 1.5, "not measured", None
        else:
            value = gives[metric]
            if abs(value) < _EPS:
                state, weight, word = NOTHING, floor, f"{dict(ITEM_METRICS)[metric]} ±0%"
            else:
                state, weight, word = GIVES, max(abs(value), floor), f"{dict(ITEM_METRICS)[metric]} {signed(value)}"
        segments.append({"slot": str(index), "label": label, "state": state, "weight": weight, "word": word,
                         "room": abs(value or 0.0), "value": value})
    top = max((seg for seg in segments if seg["state"] == GIVES), key=lambda seg: seg["room"], default=None)
    name = dict(ITEM_METRICS)[metric].lower() if metric == "damage" else "EHP"
    summary = (f"{top['label']} gives the most {name}: {top['word']}." if top else
               "No item's mods measurably change this." if segments else "No equipped item to show.")
    return {"metric": metric, "segments": segments, "summary": summary, "caption": ITEMS_CAPTION,
            "selected": top["slot"] if top else (segments[0]["slot"] if segments else "")}


def item_detail(result: Mapping[str, Any], index: int) -> dict[str, Any] | None:
    """One item: what its mods give and every stat measured on its slot, strongest first."""
    slots = list(all_slot_rows(result))
    if not 0 <= index < len(slots):
        return None
    slot = slots[index]
    item = slot.get("current_item") or {}
    gives = _gives(slot)
    rows = []
    for probe in slot.get("probes") or []:
        if str(probe.get("status") or "ok") != "ok":
            continue
        damage, ehp = _num(probe.get("offense_percent")) or 0.0, _num(probe.get("ehp_percent")) or 0.0
        size = max(abs(damage), abs(ehp))
        if size < _EPS:
            continue
        text = " · ".join(f"{label} {signed(value)}" for label, value in (("Damage", damage), ("EHP", ehp)) if abs(value) >= _EPS)
        rows.append({"line": short_change(probe.get("line") or probe.get("display_name") or ""), "size": size, "text": text})
    rows.sort(key=lambda row: -row["size"])
    rows = rows[:_MAX_ROWS]
    top = max((row["size"] for row in rows), default=0.0)
    for row in rows:
        row["share"] = row["size"] / top if top else 0.0
    label = slot_row_label(slot)
    return {
        "index": index,
        "label": label,
        "item_name": str(item.get("name") or item.get("base_name") or label),
        "base": str(item.get("base_name") or "") if item.get("name") else "",
        "gives_text": f"Its mods give: {_gives_text(gives)}" if gives else f"Its mods: {_not_measured_reason(slot)}",
        "rows": rows,
        "empty": "No tested stat measurably moves your build in this slot." if not rows else "",
    }


# ---------------------------------------------------------------------------------------------------- responses


def responses_model(result: Mapping[str, Any]) -> dict[str, Any]:
    priorities = result.get("build_priorities") or {}
    axes = []
    for key, label in RESPONSE_AXES:
        source = [row for row in priorities.get(key) or [] if _num(row.get("response_percent")) is not None]
        if not source:
            continue
        rows = [{"line": short_change(row.get("tested_change")), "value": float(row["response_percent"]),
                 "text": signed(float(row["response_percent"]))} for row in source[:_MAX_ROWS]]
        top = max(abs(row["value"]) for row in rows) or 1.0
        for row in rows:
            row["share"] = max(0.0, row["value"]) / top
        axes.append({"key": key, "label": label, "rows": rows})
    return {"axes": axes, "caption": RESPONSES_CAPTION,
            "empty": "" if axes else "No tested stat measurably moved this build."}


# ------------------------------------------------------------------------------------------------------- damage


def _shares(values: Mapping[str, float], names: Iterable[tuple[str, str]]) -> list[dict[str, Any]]:
    positive = {key: value for key, value in values.items() if value > 0}
    total = sum(positive.values())
    if total <= 0:
        return []
    out = [{"key": key, "label": label, "share": positive[key] / total, "text": f"{positive[key] / total * 100:.0f}%"}
           for key, label in names if key in positive]
    return sorted(out, key=lambda row: -row["share"])


def damage_model(result: Mapping[str, Any]) -> dict[str, Any]:
    offense = (result.get("build_fingerprint") or {}).get("offense") or {}
    inputs = result.get("chart_inputs") or {}
    owner = str(offense.get("owner") or "PLAYER")
    if owner != "PLAYER":
        return {"available": False, "parts": [], "types": [], "summary": "", "legend": "",
                "reason": "Your minions deal the damage; Path of Building's split covers your own skill only."}
    parts = _shares(inputs.get("damage_parts") or {}, DAMAGE_PARTS)
    types = _shares(inputs.get("hit_by_type") or {}, DAMAGE_TYPES)
    if not parts and not types:
        return {"available": False, "parts": [], "types": [], "summary": "", "legend": "",
                "reason": "Path of Building reported no damage split for your main skill."}
    lead = types[0] if types else None
    summary = (f"Hits are mostly {lead['label'].lower()} ({lead['text']})." if lead and lead["share"] >= 0.5 else
               f"Hits are mixed: {', '.join(row['label'].lower() + ' ' + row['text'] for row in types[:3])}." if types else "")
    # Small segments carry no label on the bar, so the legend names every part.
    legend = " ".join(f"{lead}{' · '.join(row['label'] + ' ' + row['text'] for row in rows)}."
                      for lead, rows in (("", parts), ("By type: ", types)) if rows)
    return {"available": True, "parts": parts, "types": types, "summary": summary, "legend": legend, "reason": "",
            "caption": DAMAGE_CAPTION}


# ------------------------------------------------------------------------------------------------------ passives


def _metric_pct(row: Mapping[str, Any], key: str) -> float | None:
    return _num(((row.get("metrics") or {}).get(key) or {}).get("percent_delta"))


def passives_model(ranked: Iterable[Mapping[str, Any]], limit: int = 5) -> dict[str, Any]:
    """The head of the Tree Tools ranking (already ranked; nothing is re-ordered here)."""
    rows = []
    for row in list(ranked)[:limit]:
        value = _num(row.get("build_value_delta"))
        cost = int(row.get("cost") or 0)
        parts = [f"{label} {signed(pct)}" for label, key in (("Damage", "primary_offense"), ("EHP", "ehp"),
                                                            ("Max hit", "worst_max_hit"))
                 if (pct := _metric_pct(row, key)) is not None and abs(pct) >= _EPS]
        name = str(row.get("name") or f"Passive {row.get('node_id')}")
        rows.append({"node_id": row.get("node_id"), "line": name if cost <= 1 else f"{name} · {cost} points",
                     "value": max(0.0, value or 0.0), "text": " · ".join(parts) or "No measurable change"})
    top = max((row["value"] for row in rows), default=0.0)
    for row in rows:
        row["share"] = row["value"] / top if top else 0.0
    return {"rows": rows, "caption": PASSIVES_CAPTION,
            "empty": "" if rows else "Not checked yet: find the best passives next to your tree."}
