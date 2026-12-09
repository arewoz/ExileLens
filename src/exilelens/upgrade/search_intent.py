"""Upgrade Search Intent v2 and its trade query compiler (UF-01).

Pure functions: no engine, no network, no PoB. The input is a result of the engine's
``trade_weights`` verb, normalised by :func:`exilelens.upgrade.trade_weights.parse_trade_weights`,
plus ExileLens' own primary metric and Build Priorities.

Three kinds of data are kept apart on purpose:

* MEASURED  -- PoB outputs (the slot holding a blank item of the current base, each mod alone at a
               mid roll, the equipped item's PoB score).
* HEURISTIC -- retrieval-only choices (stat weight ratios, the Fix gaps minimum, linear
               extrapolation per roll unit, the filter budget). They only decide *what to search
               for*; they never decide whether an item is an upgrade.
* FINAL     -- the verdict of Item Check on a concrete item. Nothing in this module produces one.

Contract: ``docs/UPGRADE_SEARCH_INTENT_V2_CONTRACT.md``.
"""

from __future__ import annotations

import copy
import math
import re
from typing import Any, Iterable, Mapping

CONTRACT_VERSION = 2

#: Owner decision 5. "Best value" is not offered: it needs price evidence ExileLens does not have.
MODES = ("BETTER_FOR_BUILD", "FIX_MY_BUILD")
MODE_LABELS = {"BETTER_FOR_BUILD": "Stronger build", "FIX_MY_BUILD": "Fix gaps"}

#: PoB's TradeQueryGenerator MAX_FILTERS (PoB 0.x for PoE2).
MAX_FILTERS = 35
STATUS_OPTIONS = ("securable", "available", "onlineleague", "online", "any")

#: PoB power stats the generator accepts as damage objectives (Data.lua powerStatList).
POB_DAMAGE_STATS = frozenset(
    {"FullDPS", "CombinedDPS", "TotalDPS", "WithImpaleDPS", "AverageDamage", "TotalDot", "BleedDPS", "IgniteDPS", "PoisonDPS"}
)
ELEMENTS = ("Fire", "Cold", "Lightning", "Chaos")
ATTRIBUTES = (("Str", "strength"), ("Dex", "dexterity"), ("Int", "intelligence"))
PSEUDO_RES = {el: f"pseudo.pseudo_total_{el.lower()}_resistance" for el in ELEMENTS}
PSEUDO_ATTR = {short: f"pseudo.pseudo_total_{name}" for short, name in ATTRIBUTES}

#: HEURISTIC retrieval ratios (damage, TotalEHP). PoB Trader's own default is 1.0 / 0.5.
MODE_STAT_RATIOS = {
    "BETTER_FOR_BUILD": (1.0, 0.5),
    "FIX_MY_BUILD": (0.25, 1.0),
}
FIX_MIN_FRACTION = 0.3  # HEURISTIC: a Fix gaps search wants items closing >= 30% of the open deficit ...
FIX_MIN_CAP = 40.0      # ... but never asks one item for more than 40 deficit points.
#: PoB's weights and the equipped score are 1000 x the weighted output ratio against a mod-less item of the same base
#: (TradeQueryGenerator.WeightedRatioOutputs * 1000), so 10 points are about 1% of the weighted build output.
MARGIN_POINTS_PER_PCT = 10.0
#: "Better by at least" choices for Stronger build (percent of the weighted build output) and the page default.
MARGIN_CHOICES = (0, 5, 10, 20)
DEFAULT_MARGIN_PCT = 5
#: Filters the compiler adds outside the stat groups: category + rarity, mirrored, the weight group itself.
EXTRA_FILTERS = 3
_EPS = 1e-9


# --------------------------------------------------------------------------- objective


def pob_damage_stat(primary_field: str | None, damage_owner: str | None) -> dict[str, Any]:
    """Map ExileLens' resolved primary metric onto a PoB power stat for the generator.

    PoB Trader defaults to FullDPS, which silently falls back to CombinedDPS when the build has no
    Full DPS groups. ExileLens already knows which output measures the main skill and who owns the
    damage, so the search optimises the same quantity Item Check judges later.
    """
    field = str(primary_field or "").removeprefix("Minion.")
    owner = str(damage_owner or "").upper()
    if owner == "MINION" and field:
        return {"stat": f"Minion{field}", "source": "EXILELENS_PRIMARY_METRIC", "fallback": False}
    if field in POB_DAMAGE_STATS:
        return {"stat": field, "source": "EXILELENS_PRIMARY_METRIC", "fallback": False}
    return {
        "stat": "CombinedDPS",
        "source": "FALLBACK",
        "fallback": True,
        "note": f"primary field {primary_field!r} has no PoB power stat; CombinedDPS used for retrieval only",
    }


def stat_weights_for_mode(mode: str, damage_stat: str) -> list[dict[str, Any]]:
    """The ``stat_weights`` to pass to ``Engine.trade_weights`` for a mode (HEURISTIC ratios)."""
    if mode not in MODES:
        raise ValueError(f"unknown mode {mode!r}")
    offense, ehp = MODE_STAT_RATIOS[mode]
    return [{"stat": damage_stat, "weight": offense}, {"stat": "TotalEHP", "weight": ehp}]


# --------------------------------------------------------------------------- measured helpers


def _num(mapping: Mapping[str, Any] | None, key: str) -> float:
    try:
        return float((mapping or {}).get(key) or 0.0)
    except (TypeError, ValueError):
        return 0.0


def mod_deltas(generator: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Per-mod measured deltas against the blank item in the slot (one PoB calc each, already done)."""
    axes = generator.get("axes") or {}
    blank = axes.get("blank_item") or {}
    rows = []
    for mod in axes.get("per_mod") or []:
        out = mod.get("axes")
        if not out:
            continue
        delta = {k: _num(out, k) - _num(blank, k) for k in set(out) | set(blank)}
        rows.append({**{k: mod.get(k) for k in ("trade_id", "group", "line", "value")}, "delta": delta})
    return rows


def preserve_floors(generator: Mapping[str, Any]) -> list[dict[str, Any]]:
    """What a replacement must provide so the build does not lose what the current item gives.

    MEASURED: the build's output against the same slot holding a mod-less item of the current base.
    Resistances: only the part of the current value the slot is responsible for.
    Attributes: the shortfall of the highest requirement once the slot is emptied.
    """
    axes = generator.get("axes") or {}
    base, blank = axes.get("base") or {}, axes.get("blank_item") or {}
    floors: list[dict[str, Any]] = []
    for el in ELEMENTS:
        need = _num(base, f"{el}Resist") - _num(blank, f"{el}Resist")
        if need > 0.5:
            floors.append({
                "id": f"PRESERVE_{el.upper()}_RES",
                "kind": "PRESERVE_RESISTANCE",
                "axis": f"{el}Resist",
                "min": math.ceil(need),
                "trade_filter": {"id": PSEUDO_RES[el], "min": math.ceil(need)},
                "evidence": "MEASURED_BLANK_SLOT",
                "enforce": "TRADE_AND_FILTER",
            })
    for short, _ in ATTRIBUTES:
        need = _num(blank, f"Req{short}") - _num(blank, short)
        if need > 0.5:
            floors.append({
                "id": f"PRESERVE_{short.upper()}",
                "kind": "ATTRIBUTE_REQUIREMENT",
                "axis": short,
                "min": math.ceil(need),
                "trade_filter": {"id": PSEUDO_ATTR[short], "min": math.ceil(need)},
                "evidence": "MEASURED_BLANK_SLOT",
                "enforce": "TRADE_AND_FILTER",
            })
    spirit_blank = _num(blank, "SpiritUnreserved")
    if spirit_blank < -0.5 and _num(base, "SpiritUnreserved") >= 0:
        floors.append({
            "id": "PRESERVE_SPIRIT",
            "kind": "SPIRIT",
            "axis": "SpiritUnreserved",
            "min": math.ceil(-spirit_blank),
            "trade_filter": None,
            "evidence": "MEASURED_BLANK_SLOT",
            "enforce": "ITEM_CHECK_ONLY",
        })
    return floors


def in_trade_filter(floor: Mapping[str, Any]) -> bool:
    """True when a floor becomes a pseudo filter in the trade search's ``and`` group."""
    return bool(floor.get("trade_filter")) and floor.get("enforce", "TRADE_AND_FILTER") == "TRADE_AND_FILTER"


_RES_TITLE = re.compile(r"^(Fire|Cold|Lightning|Chaos) Resistance$")
_INCREMENT = re.compile(r"\+?([0-9]+(?:\.[0-9]+)?)")
_ATTRIBUTE_TITLES = {"Strength": "Str", "Dexterity": "Dex", "Intelligence": "Int"}


def fix_targets(priorities: Mapping[str, Any] | None, generator: Mapping[str, Any]) -> tuple[list[dict[str, Any]], list[str]]:
    """Deficits to close, taken from Build Priorities ``fix_first`` (already aware of pinned resistances).

    Returns (targets, notes). A target no tested mod in this slot can move is dropped and reported,
    never turned into an impossible trade filter.
    """
    notes: list[str] = []
    rows = list((priorities or {}).get("fix_first") or [])
    if priorities is None:
        notes.append("Build Priorities unavailable: Fix gaps has no evidence-backed deficits")
    deltas = mod_deltas(generator)
    targets: list[dict[str, Any]] = []
    for row in rows:
        kind = row.get("kind")
        if kind not in ("RESISTANCE_CAP", "ATTRIBUTE_REQUIREMENT"):
            notes.append(f"fix_first {kind} ({row.get('title')}) is checked by Item Check only")
            continue
        amount = _INCREMENT.search(str(row.get("detail") or ""))
        if not amount:
            notes.append(f"fix_first {kind} ({row.get('title')}) has no numeric deficit; skipped")
            continue
        need = float(amount.group(1))
        if kind == "RESISTANCE_CAP":
            match = _RES_TITLE.match(str(row.get("title") or ""))
            if not match:
                continue
            axis = f"{match.group(1)}Resist"
        else:
            axis = _ATTRIBUTE_TITLES.get(str(row.get("title") or ""), "")
            if not axis:
                continue
        # The deficit a replacement must close is the one left with THIS slot emptied (measured), not
        # the whole-build deficit: the current item may cause the deficit itself (a negative-resistance
        # ring) or may already close part of it.
        slot_need = _slot_deficit(generator, kind, axis)
        deficit_source = "PRIORITIES"
        if slot_need is not None:
            deficit_source = "MEASURED_BLANK_SLOT"
            if slot_need <= _EPS:
                notes.append(f"{axis}: emptying this slot already closes the deficit (the current item causes it); no target")
                continue
            need = slot_need
        if not any(d["delta"].get(axis, 0.0) > _EPS for d in deltas):
            notes.append(f"{axis}: no mod available in this slot moves it (pinned or the slot cannot roll it)")
            continue
        targets.append({"axis": axis, "deficit": need, "kind": kind, "source": row.get("source") or "priorities",
                        "deficit_source": deficit_source})
    return targets, notes


def _slot_deficit(generator: Mapping[str, Any], kind: str, axis: str) -> float | None:
    blank = ((generator.get("axes") or {}).get("blank_item")) or {}
    if kind == "RESISTANCE_CAP":
        key = f"Missing{axis}"
        return float(blank[key]) if key in blank else None
    req, have = f"Req{axis}", axis
    if req in blank and have in blank:
        return max(float(blank[req]) - float(blank[have]), 0.0)
    return None


def deficit_weights(generator: Mapping[str, Any], targets: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Trade weights = deficit points a mod closes per roll unit (MEASURED response, linear per unit)."""
    targets = list(targets)
    rows = []
    for d in mod_deltas(generator):
        value = d.get("value")
        if not value:
            continue
        closes = {t["axis"]: min(max(d["delta"].get(t["axis"], 0.0), 0.0), t["deficit"]) for t in targets}
        points = sum(closes.values())
        if points > _EPS:
            rows.append({
                "trade_id": d["trade_id"],
                "text": d.get("line"),
                "weight": points / float(value),
                "closes": {k: v for k, v in closes.items() if v > 0},
                "provenance": "MEASURED_DEFICIT_RESPONSE",
            })
    rows.sort(key=lambda r: -r["weight"])
    return rows


def better_minimum(
    generator: Mapping[str, Any], *, beat_current: bool, margin_pct: float = 0.0
) -> tuple[float | None, dict[str, Any], list[str]]:
    """Weighted-sum minimum for Stronger build (owner decision 6).

    ``beat_current`` on: the equipped item's own PoB score plus ``margin_pct`` (10 points per percent, see
    MARGIN_POINTS_PER_PCT), so only listings that PoB's linear estimate puts that far above the current item show up.
    The trade site may list results by price, so without a margin the first listings are the cheapest items that only
    just match the current one. Off: PoB's default, half the current item's score.
    """
    pob_min = generator.get("pob_minimum")
    score = generator.get("equipped_score")
    margin = max(0.0, float(margin_pct or 0.0)) if beat_current else 0.0
    notes: list[str] = []
    if beat_current and score is not None and (score > _EPS or margin > 0):
        value = round(max(float(score), 0.0) + MARGIN_POINTS_PER_PCT * margin, 2)
        source = "EQUIPPED_ITEM_SCORE_PLUS_MARGIN" if margin > 0 else "EQUIPPED_ITEM_SCORE"
    else:
        if beat_current:
            notes.append("the equipped item has no positive PoB score, so PoB's default minimum is used")
        value, source, margin = pob_min, "POB_DEFAULT", 0.0
    detail = {"value": value, "source": source, "beat_current": bool(beat_current), "margin_pct": margin,
              "equipped_score": score, "pob_default": pob_min}
    return value, detail, notes


# --------------------------------------------------------------------------- intent


def build_intent(
    *,
    mode: str,
    build: Mapping[str, Any],
    primary: Mapping[str, Any],
    generator: Mapping[str, Any],
    priorities: Mapping[str, Any] | None = None,
    league: str = "",
    status: str = "available",
    beat_current: bool = True,
    margin_pct: float = 0.0,
    max_filters: int = MAX_FILTERS,
    max_weights: int | None = None,
    judge_profile: str | None = None,
    learned_weights: Mapping[str, float] | None = None,
) -> dict[str, Any]:
    """One Upgrade Search Intent v2 for one slot and mode. ``generator`` is a parsed ``trade_weights`` result.

    ``judge_profile`` (the player's Item Check value profile) re-weighs Stronger build with Item Check's own slopes
    (:mod:`exilelens.upgrade.judge_weights`); without it, or without per-mod measurements, PoB's weights are used.

    ``max_weights`` asks for a smaller search (the trade site said "too complex"): only the strongest weights are
    kept and the minimum is dropped, because the current item's score counts every weight of the full search.
    """
    if mode not in MODES:
        raise ValueError(f"unknown mode {mode!r}")
    if status not in STATUS_OPTIONS:
        raise ValueError(f"unknown trade status {status!r}")
    floors = preserve_floors(generator)
    notes: list[str] = []
    targets: list[dict[str, Any]] = []
    query = generator.get("query") or {}
    if mode == "FIX_MY_BUILD":
        targets, fix_notes = fix_targets(priorities, generator)
        notes += fix_notes
        weights = deficit_weights(generator, targets)
        open_points = sum(t["deficit"] for t in targets)
        min_sum = round(min(open_points * FIX_MIN_FRACTION, FIX_MIN_CAP), 1) if open_points else None
        minimum = {"value": min_sum, "source": "HEURISTIC_DEFICIT_FRACTION", "beat_current": False,
                   "equipped_score": generator.get("equipped_score"), "pob_default": generator.get("pob_minimum")}
        retrieval_source = "MEASURED_DEFICIT_RESPONSE"
        status_code = "READY" if weights else "NOTHING_TO_FIX"
    else:
        stats = (query.get("query") or {}).get("stats") or []
        group = stats[0] if stats else {}
        texts = {w["trade_id"]: w.get("text") for w in generator.get("weights") or []}
        weights = [
            {"trade_id": f["id"], "text": texts.get(f["id"]), "weight": f["value"]["weight"], "provenance": "POB_TRADE_QUERY_GENERATOR"}
            for f in group.get("filters") or []
        ]
        min_sum, minimum, min_notes = better_minimum(generator, beat_current=beat_current, margin_pct=margin_pct)
        notes += min_notes
        retrieval_source = "POB_TRADE_QUERY_GENERATOR"
        if judge_profile is not None:
            from exilelens.upgrade.judge_weights import judge_minimum, judge_weights
            from exilelens.upgrade.slot_map import damage_axis

            axis = damage_axis(generator)
            aligned = judge_weights(generator, damage_axis=axis, profile=judge_profile)
            if aligned:
                weights = aligned
                min_sum, minimum = judge_minimum(generator, damage_axis=axis, profile=judge_profile,
                                                 margin_pct=margin_pct, beat_current=beat_current)
                minimum = {**minimum, "equipped_score": generator.get("equipped_score"),
                           "pob_default": generator.get("pob_minimum")}
                retrieval_source = "ITEM_CHECK_ALIGNED"
                if learned_weights:
                    # Layer D: the same stats, re-weighed by the listings Item Check has judged in this search.
                    weights = sorted(
                        ({**w, "weight": float(learned_weights.get(w["trade_id"], w["weight"])),
                          "prior_weight": w["weight"], "provenance": "LEARNED_FROM_CHECKED_LISTINGS"} for w in weights),
                        key=lambda w: -float(w["weight"]) * float(w.get("roll") or 1.0))
                    retrieval_source = "ITEM_CHECK_LEARNED"
            else:
                notes.append("no per-mod measurements: PoB's own weights are used")
        status_code = "READY" if weights else "NO_WEIGHTS"
    and_filters = [f["trade_filter"] for f in floors if in_trade_filter(f)]
    # PoB counts its level-requirement filter as one more extra filter (TradeQueryGenerator num_extra).
    level_filter = 1 if ((query.get("query") or {}).get("filters") or {}).get("req_filters") else 0
    weight_budget = max(0, max_filters - EXTRA_FILTERS - level_filter - len(and_filters))
    full_count = min(len(weights), weight_budget)
    reduced = max_weights is not None and 0 < int(max_weights) < full_count
    if reduced:
        weights = sorted(weights, key=lambda w: -abs(float(w.get("weight") or 0.0)))
        weight_budget = int(max_weights)
        min_sum = None
        minimum = {**dict(minimum or {}), "value": None, "source": "REDUCED_SEARCH", "beat_current": False}
        notes.append(f"smaller search: {weight_budget} of {full_count} weights, no minimum")
    if len(weights) > weight_budget:
        notes.append(f"weights truncated {len(weights)} -> {weight_budget} by the filter budget")
    current = generator.get("current_item") or {}
    diagnostics = generator.get("diagnostics") or {}
    return {
        "kind": "UpgradeSearchIntent",
        "contract_version": CONTRACT_VERSION,
        "mode": mode,
        "mode_label": MODE_LABELS[mode],
        "status": status_code,
        "baseline": {k: build.get(k) for k in ("build_name", "fingerprint_hash", "context") if build.get(k) is not None},
        "objective": {
            "primary_metric": dict(primary),
            "measured_axes": ["primary_offense", "ehp", "worst_max_hit", "resistances", "attributes", "spirit"],
            "final_judge": "ITEM_CHECK_EVALUATE_ITEM",
            "global_score": None,
        },
        "slot": {
            "slot": generator.get("slot"),
            "pob_slot": generator.get("pob_slot"),
            "item_category": generator.get("item_category"),
            "trade_category": generator.get("item_category_query"),
            "current_base": current.get("base"),
            "replacement": "REPLACE_SLOT_ITEM",
        },
        "hard_constraints": floors,
        "fix_targets": targets,
        "retrieval": {
            "source": retrieval_source,
            "stat_weights": list(generator.get("stat_weights") or []),
            "weights": weights[:weight_budget],
            "min_weighted_sum": min_sum,
            "minimum": minimum,
            "filter_budget": {"max_filters": max_filters, "and_filters": len(and_filters), "weights": min(len(weights), weight_budget),
                              "full_weights": full_count, "reduced": reduced},
            "heuristic": [
                "single mod measured alone at a mid roll on a blank item of the current base",
                "weight = measured gain / roll value (linear per unit, no interactions between mods)",
                "stat ratio and minimum weighted sum only order and cut the search",
            ],
        },
        "market": {
            "league": league,
            "status": status,
            "price_evidence": "NONE",
        },
        "evidence": {
            "generator": {k: diagnostics.get(k) for k in ("calc_calls", "mods_tested", "query_seconds", "affix_quality")},
            "restore_ok": (diagnostics.get("restore") or {}).get("ok"),
        },
        "notes": notes,
        "network": False,
    }


#: Smaller searches for a "too complex" answer from the trade site, strongest weights first. The player steps down
#: by hand; ExileLens never sees the trade site's answer.
SMALLER_SEARCH_STEPS = (30, 15, 10, 7, 5, 3)
#: A step must drop at least a tenth of the stats, so 31 or 32 stats go straight to 15 (owner decision 2026-12-01).
SMALLER_SEARCH_MIN_CUT = 0.9


def next_smaller_search(current_weights: int) -> int | None:
    """The next ladder step that drops at least a tenth of ``current_weights``, or None at the bottom."""
    limit = int(current_weights) * SMALLER_SEARCH_MIN_CUT
    return next((step for step in SMALLER_SEARCH_STEPS if step <= limit), None)


# --------------------------------------------------------------------------- compiler


def compile_trade_query(intent: Mapping[str, Any], generator_query: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Intent -> trade2 search body. Starts from PoB's own query and adds to it; existing filters are kept."""
    body = copy.deepcopy(dict(generator_query or {}))
    query = body.setdefault("query", {})
    filters = query.setdefault("filters", {})
    filters.setdefault("type_filters", {"filters": {}})
    type_filters = filters["type_filters"].setdefault("filters", {})
    if intent["slot"].get("trade_category"):
        type_filters.setdefault("category", {"option": intent["slot"]["trade_category"]})
    type_filters.setdefault("rarity", {"option": "nonunique"})
    filters.setdefault("misc_filters", {"disabled": False, "filters": {"mirrored": False}})
    query["status"] = {"option": intent["market"]["status"]}
    retrieval = intent["retrieval"]
    weight_group = {
        "type": "weight",
        "value": {"min": retrieval["min_weighted_sum"]} if retrieval.get("min_weighted_sum") is not None else {},
        "filters": [{"id": w["trade_id"], "value": {"weight": round(float(w["weight"]), 4)}} for w in retrieval["weights"]],
    }
    and_group = {
        "type": "and",
        "filters": [
            {"id": c["trade_filter"]["id"], "value": {"min": c["trade_filter"]["min"]}}
            for c in intent["hard_constraints"]
            if in_trade_filter(c)
        ],
    }
    query["stats"] = [weight_group] + ([and_group] if and_group["filters"] else [])
    body["sort"] = {"statgroup.0": "desc"}
    body.pop("engine", None)
    return body


def weighted_sum(body: Mapping[str, Any], mod_values: Mapping[str, float]) -> float:
    """What the trade site computes for ``statgroup.0`` on an item with these trade mods (HEURISTIC)."""
    group = ((body.get("query") or {}).get("stats") or [{}])[0]
    return sum(float(f["value"]["weight"]) * float(mod_values.get(f["id"], 0.0)) for f in group.get("filters") or [])
