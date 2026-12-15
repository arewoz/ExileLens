from __future__ import annotations

import math
from dataclasses import dataclass
from enum import Enum
from typing import Any

from exilelens.items.guardrails import ELEMENTAL, GUARDRAIL_RULES, apply_score_ceilings, evaluate_guardrails
from exilelens.metrics import UNUSABLE_AVAILABILITY


class ValueProfile(str, Enum):
    BALANCED = "BALANCED"
    MAPPING = "MAPPING"
    BOSSING = "BOSSING"
    DEFENSIVE = "DEFENSIVE"


class ScoreBand(str, Enum):
    EXCEPTIONAL = "exceptional"
    STRONG = "strong"
    USEFUL = "useful"
    MARGINAL = "marginal"
    POOR = "poor"
    SEVERE = "severe"


@dataclass(frozen=True)
class ProfileWeights:
    primary_offense: float
    ehp: float
    max_hit: float
    res_cap: float
    movement: float
    chaos_res: float
    # Overcap flexibility (resistance buffer above cap). Deliberately small: it is
    # generic flexibility, never a second copy of the EHP/Max Hit defence gain.
    res_flex: float = 0.05


@dataclass(frozen=True)
class ScoreScale:
    """Candidate rating is 0–100 where 50 is equivalent to the current item.

    `useful` / `minor_upgrade` / `minor_downgrade` / `meaningful_downgrade` are the
    verdict band edges read by `evaluation_outcome.classify_score_verdict`; the other
    fields are the internal `ScoreBand` ids.
    """

    equivalent: float = 50.0
    useful: float = 60.0
    strong: float = 75.0
    exceptional: float = 90.0
    poor: float = 45.0
    severe: float = 25.0
    minor_upgrade: float = 53.0
    minor_downgrade: float = 47.0
    meaningful_downgrade: float = 40.0


SCORE_SCALE = ScoreScale()

# Contribution saturates at ±scale percent (or resistance points for chaos_res, or
# overcap utility units for res_flex — see resist_caps.overcap_utility).
CONTRIBUTION_SCALES = {
    "primary_offense": 12.0,
    "ehp": 10.0,
    "max_hit": 10.0,
    "movement": 8.0,
    "chaos_res": 25.0,
    "res_flex": 12.0,
}

# The `res_cap` axis: fire, cold and lightning resistance below cap (chaos is scored by `chaos_res` only).
# A change of this many points is a full-size change, in both directions.
RES_DEFICIT_SCALE_POINTS = 15.0
# Repairing a deficit earns up to RES_REPAIR_SIGNAL in proportion to the points removed; reaching a cap adds the
# smaller bonus once. Together 0.85, which the axis used to give for reaching a cap (and nothing below it).
RES_REPAIR_SIGNAL = 0.70
RES_CAP_REACHED_BONUS = 0.15

CONTRIBUTION_LABELS = {
    "primary_offense": "primary offense",
    "ehp": "EHP",
    "max_hit": "max hit",
    "res_cap": "resistance cap",
    "res_flex": "resistance buffer",
    "movement": "movement",
    "chaos_res": "chaos resistance",
}

PROFILE_WEIGHTS: dict[ValueProfile, ProfileWeights] = {
    ValueProfile.BALANCED: ProfileWeights(
        primary_offense=0.35, ehp=0.25, max_hit=0.10, res_cap=0.20, movement=0.05, chaos_res=0.05
    ),
    ValueProfile.MAPPING: ProfileWeights(
        primary_offense=0.45, ehp=0.15, max_hit=0.05, res_cap=0.15, movement=0.15, chaos_res=0.05
    ),
    ValueProfile.BOSSING: ProfileWeights(
        primary_offense=0.30, ehp=0.20, max_hit=0.20, res_cap=0.25, movement=0.00, chaos_res=0.05
    ),
    ValueProfile.DEFENSIVE: ProfileWeights(
        primary_offense=0.15, ehp=0.30, max_hit=0.20, res_cap=0.30, movement=0.00, chaos_res=0.05
    ),
}

# Explicit guardrail ceilings — not hidden inside weights. Read-only view of the one
# table in `guardrails.GUARDRAIL_RULES`.
GUARDRAIL_RATING_CAPS = {code: rule.score_ceiling for code, rule in GUARDRAIL_RULES.items()}


def rating_band(rating: float) -> ScoreBand:
    if rating >= SCORE_SCALE.exceptional:
        return ScoreBand.EXCEPTIONAL
    if rating >= SCORE_SCALE.strong:
        return ScoreBand.STRONG
    if rating >= SCORE_SCALE.useful:
        return ScoreBand.USEFUL
    if rating >= SCORE_SCALE.poor:
        return ScoreBand.MARGINAL
    if rating >= SCORE_SCALE.severe:
        return ScoreBand.POOR
    return ScoreBand.SEVERE


def _signed_unit(value: float, scale: float) -> float:
    if scale <= 0:
        return 0.0
    return max(-1.0, min(1.0, value / scale))


def _metric_pct(metric: dict[str, Any] | None) -> float:
    if not metric or metric.get("availability") in UNUSABLE_AVAILABILITY:
        return 0.0
    pct = metric.get("percent_delta")
    if pct is not None:
        try:
            value = float(pct)
        except (TypeError, ValueError):
            return 0.0
        return value if math.isfinite(value) else 0.0
    current_raw = metric.get("current")
    candidate_raw = metric.get("candidate")
    if current_raw is None or candidate_raw is None:
        return 0.0
    try:
        current = float(current_raw)
        candidate = float(candidate_raw)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(current) or not math.isfinite(candidate):
        return 0.0
    if current == 0:
        return 0.0
    return (candidate / current - 1.0) * 100.0


def _movement_pct(metric: dict[str, Any] | None) -> float:
    if not metric:
        return 0.0
    current_raw = metric.get("current")
    candidate_raw = metric.get("candidate")
    if current_raw is None or candidate_raw is None:
        return 0.0
    try:
        current = float(current_raw)
        candidate = float(candidate_raw)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(current) or not math.isfinite(candidate):
        return 0.0
    if 0 < current <= 8 and 0 < candidate <= 8:
        return (candidate - current) * 100.0
    return _metric_pct(metric)


# Mirrors offense_coverage.NON_AUTHORITATIVE_OFFENSE_KINDS (not imported: that module imports this one).
_NON_AUTHORITATIVE_OFFENSE = frozenset({"ESTIMATED", "MISSING", "UNSUPPORTED", "UNMEASURED"})


def elemental_cap_signal(resist: dict[str, Any]) -> float:
    """Signal of the `res_cap` axis, -1 to +0.85: what the item repairs minus what it breaks.

    Both sides always count, so one more loss can only lower the signal and one more repaired point can only raise
    it, whatever the other elements do.
    """
    elements = [(resist.get("elements") or {}).get(element) or {} for element in ELEMENTAL]
    return _elemental_repair(elements) - _elemental_loss(elements)


def _elemental_repair(elements: list[dict[str, Any]]) -> float:
    points = 0.0
    reached = False
    for info in elements:
        if info.get("state") not in {"BELOW_CAP_IMPROVED", "CAP_REACHED"}:
            continue
        # Only gained resistance repairs a deficit: an item that lowers the cap itself also shrinks the gap.
        gained = float(info.get("candidate") or 0.0) - float(info.get("current") or 0.0)
        removed = min(gained, -float(info.get("deficit_delta") or 0.0))
        if removed <= 0:
            continue
        points += removed
        reached = reached or info.get("state") == "CAP_REACHED"
    return RES_REPAIR_SIGNAL * min(1.0, points / RES_DEFICIT_SCALE_POINTS) + (RES_CAP_REACHED_BONUS if reached else 0.0)


def _elemental_loss(elements: list[dict[str, Any]]) -> float:
    if any(info.get("state") == "CAP_LOST" for info in elements):
        return 1.0
    worsened = [info for info in elements if info.get("state") == "BELOW_CAP_WORSENED"]
    if not worsened:
        return 0.0
    worst_delta = max(abs(float(info.get("deficit_delta") or 0.0)) for info in worsened)
    worst_abs = max(abs(float(info.get("candidate_deficit") or 0.0)) for info in worsened)
    # Explainable: tiny 74→73 is mild; deep deficit like -33→-37 is heavier.
    unit = min(1.0, (worst_delta / RES_DEFICIT_SCALE_POINTS) + min(1.0, worst_abs / 75.0) * 0.45)
    return 0.35 + 0.45 * unit


def score_profile(
    metrics: dict[str, Any],
    resist: dict[str, Any],
    warnings: list[dict[str, Any]],
    profile: ValueProfile,
) -> dict[str, Any]:
    weights = PROFILE_WEIGHTS[profile]
    offense_entry = metrics.get("primary_offense") or {}
    delta_kind = str(offense_entry.get("delta_kind") or "MEASURED")
    if delta_kind in _NON_AUTHORITATIVE_OFFENSE:
        offense = 0.0
    elif delta_kind == "MEASURED_ZERO":
        offense = 0.0
    else:
        offense = _metric_pct(offense_entry)
    ehp = _metric_pct(metrics.get("ehp"))
    max_hit = _metric_pct(metrics.get("worst_max_hit"))
    movement = _movement_pct(metrics.get("movement_speed"))
    chaos_abs = float((metrics.get("chaos_res") or {}).get("absolute_delta") or 0.0)

    # Buffer-above-cap only (diminishing, saturating). Independent of EHP/Max Hit,
    # which keep every downstream effect of uncapped resistance at full weight.
    flex = float(resist.get("flexibility_delta") or 0.0)

    parts = {
        "primary_offense": weights.primary_offense * _signed_unit(offense, CONTRIBUTION_SCALES["primary_offense"]),
        "ehp": weights.ehp * _signed_unit(ehp, CONTRIBUTION_SCALES["ehp"]),
        "max_hit": weights.max_hit * _signed_unit(max_hit, CONTRIBUTION_SCALES["max_hit"]),
        "res_cap": weights.res_cap * elemental_cap_signal(resist),
        "res_flex": weights.res_flex * _signed_unit(flex, CONTRIBUTION_SCALES["res_flex"]),
        "movement": weights.movement * _signed_unit(movement, CONTRIBUTION_SCALES["movement"]),
        "chaos_res": weights.chaos_res * _signed_unit(chaos_abs, CONTRIBUTION_SCALES["chaos_res"]),
    }
    weighted = sum(parts.values())
    # Map combined unit-weighted signal onto ±50 around the 50 baseline.
    raw_delta = round(50.0 * max(-1.0, min(1.0, weighted * 1.35)), 1)
    raw_rating = round(SCORE_SCALE.equivalent + raw_delta, 1)

    guardrails = evaluate_guardrails(
        (warning["code"] for warning in warnings), resist, warnings=warnings, metrics=metrics
    )
    applied_guardrails = [guardrail.code for guardrail in guardrails]
    rating = apply_score_ceilings(raw_rating, guardrails)
    score_delta = round(rating - SCORE_SCALE.equivalent, 1)

    drivers: list[dict[str, Any]] = []
    labels = CONTRIBUTION_LABELS
    for key, contribution in sorted(parts.items(), key=lambda item: abs(item[1]), reverse=True):
        if abs(contribution) < 0.01 and key != "res_cap":
            continue
        if key == "primary_offense" and delta_kind in _NON_AUTHORITATIVE_OFFENSE:
            continue
        if contribution > 0:
            sign = "+"
        elif contribution < 0:
            sign = "-"
        else:
            continue
        drivers.append(
            {
                "sign": sign,
                "key": key,
                "label": labels[key],
                "contribution": round(contribution, 4),
            }
        )
        if len(drivers) >= 5:
            break
    for code in applied_guardrails:
        drivers.append({"sign": "!", "key": code, "label": code.replace("_", " ").lower(), "contribution": 0.0})

    return {
        "profile": profile.value,
        # Pre-guardrail number: diagnostics only, never shown as the item's score.
        "raw_rating": raw_rating,
        "rating": rating,
        "score_delta": score_delta,
        "band": rating_band(rating).value,
        "drivers": drivers,
        "guardrails": applied_guardrails,
        "contributions": {key: round(value, 4) for key, value in parts.items()},
        "heuristic": True,
    }
