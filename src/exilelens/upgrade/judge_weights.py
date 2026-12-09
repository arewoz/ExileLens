"""Search weights that agree with Item Check (recommendation layer A).

PoB's TradeQueryGenerator weighs damage 1.0 and EHP 0.5, linearly and without limit. Item Check, which judges every
listing afterwards, weighs the same measurements differently: by the player's value profile, per axis up to a
saturation scale, and it also counts Max Hit, movement and chaos resistance. A search ordered by one rule and judged by
another returns "upgrades" the judge then calls downgrades (an item with +15% damage outranks one with +8% damage and
+8% EHP in the search, the judge prefers the second).

This module re-weighs the mods PoB already measured (``axes.per_mod``, one calc each, no new PoB calls) with the
judge's own slopes from :mod:`exilelens.items.value_profiles`:

    points(mod) = 67.5 * sum_axis  weight_axis / scale_axis * gain_axis(mod)

where 67.5 = 50 * 1.35 maps the judge's unit signal to score points, and ``gain_axis`` is the mod's measured change
against a mod-less item of the same base, in percent of the build with the current item (resistance points for
chaos). A mod's gain on one axis is capped at that axis's saturation scale: the judge gives nothing beyond it.

The weighted-sum minimum asks for the equipped item's own points plus the score distance to MINOR UPGRADE, so the
trade site's Sum is a linear estimate of "Item Check would call this an upgrade". It is an estimate: mods interact and
the judge saturates, so every listing is still judged by Item Check itself. Resistance caps and attribute
requirements stay hard floors (see ``search_intent.preserve_floors``): never softened into weights.
"""

from __future__ import annotations

from typing import Any, Mapping

from exilelens.items.value_profiles import CONTRIBUTION_SCALES, PROFILE_WEIGHTS, ValueProfile

#: Judge score points per unit of weighted signal (``50 * clamp(1.35 * signal)`` in value_profiles.score_profile).
POINTS_PER_UNIT = 50.0 * 1.35
#: Score distance from "no change" (50) to MINOR UPGRADE (53) in evaluation_outcome's verdict bands.
MINOR_UPGRADE_POINTS = 3.0
#: Mods worth less than this many judge points at their tested roll are left out of the search.
MIN_MOD_POINTS = 0.05
#: Trade weights and the minimum are judge points x SUM_SCALE: the trade site keeps 4 decimals of a weight, and a
#: point per 100 Life is 0.01 per Life before scaling.
SUM_SCALE = 100.0

_MAX_HIT_FIELDS = (
    "PhysicalMaximumHitTaken", "FireMaximumHitTaken", "ColdMaximumHitTaken",
    "LightningMaximumHitTaken", "ChaosMaximumHitTaken",
)
_MOVEMENT_FIELD = "EffectiveMovementSpeedMod"


def _f(axes: Mapping[str, Any] | None, key: str) -> float | None:
    try:
        value = (axes or {}).get(key)
        return None if value is None else float(value)
    except (TypeError, ValueError):
        return None


def _worst_max_hit(axes: Mapping[str, Any] | None) -> float | None:
    values = [v for v in (_f(axes, field) for field in _MAX_HIT_FIELDS) if v is not None and v > 0]
    return min(values) if values else None


def profile_of(value: Any) -> ValueProfile:
    try:
        return ValueProfile(str(value or "BALANCED").upper())
    except ValueError:
        return ValueProfile.BALANCED


def axis_gains(before: Mapping[str, Any], after: Mapping[str, Any], base: Mapping[str, Any],
               *, damage_axis: str) -> dict[str, float]:
    """Measured change ``before -> after`` per judge axis: percent of ``base`` (chaos: resistance points)."""
    gains: dict[str, float] = {}
    for key, getter in (
        ("primary_offense", lambda axes: _f(axes, damage_axis)),
        ("ehp", lambda axes: _f(axes, "TotalEHP")),
        ("max_hit", _worst_max_hit),
    ):
        b, a, total = getter(before), getter(after), getter(base)
        if b is not None and a is not None and total and total > 0:
            gains[key] = 100.0 * (a - b) / total
    b, a = _f(before, _MOVEMENT_FIELD), _f(after, _MOVEMENT_FIELD)
    if b is not None and a is not None:
        # PoB reports movement as a multiplier (1.10 = +10%), the judge reads it in percent points.
        gains["movement"] = (a - b) * 100.0 if 0 < abs(b) <= 8 and 0 < abs(a) <= 8 else 0.0
    b, a = _f(before, "ChaosResist"), _f(after, "ChaosResist")
    if b is not None and a is not None:
        gains["chaos_res"] = a - b
    return gains


def judge_points(gains: Mapping[str, float], profile: ValueProfile, *, saturate: bool) -> float:
    """Item Check score points of ``gains`` (linear part of value_profiles.score_profile, no guardrails)."""
    weights = PROFILE_WEIGHTS[profile]
    total = 0.0
    for key, weight in (
        ("primary_offense", weights.primary_offense), ("ehp", weights.ehp), ("max_hit", weights.max_hit),
        ("movement", weights.movement), ("chaos_res", weights.chaos_res),
    ):
        gain = float(gains.get(key) or 0.0)
        scale = CONTRIBUTION_SCALES["primary_offense" if key == "primary_offense" else key]
        if saturate:
            gain = max(-scale, min(scale, gain))
        total += weight * gain / scale
    return POINTS_PER_UNIT * total


def judge_weights(generator: Mapping[str, Any], *, damage_axis: str, profile: Any) -> list[dict[str, Any]]:
    """Trade weights in judge points per roll unit, strongest first. Empty when PoB measured no per-mod axes."""
    axes = generator.get("axes") or {}
    base, blank = axes.get("base") or {}, axes.get("blank_item") or {}
    if not base or not blank:
        return []
    chosen = profile_of(profile)
    texts = {str(w.get("trade_id")): w.get("text") for w in generator.get("weights") or []}
    best: dict[str, dict[str, Any]] = {}
    for mod in axes.get("per_mod") or []:
        trade_id, value = str(mod.get("trade_id") or ""), mod.get("value")
        try:
            roll = float(value)
        except (TypeError, ValueError):
            continue
        if not trade_id or roll <= 0 or not mod.get("axes"):
            continue
        gains = axis_gains(blank, mod["axes"], base, damage_axis=damage_axis)
        points = judge_points(gains, chosen, saturate=True)
        if points < MIN_MOD_POINTS:
            continue
        row = {
            "trade_id": trade_id,
            "text": texts.get(trade_id) or mod.get("line"),
            "weight": round(SUM_SCALE * points / roll, 4),
            "points": round(points, 2),
            "line": mod.get("line"),
            "roll": roll,
            "gains": {k: round(v, 2) for k, v in gains.items() if abs(v) >= 0.01},
            "provenance": "ITEM_CHECK_VALUE_PROFILE",
        }
        if trade_id not in best or row["points"] > best[trade_id]["points"]:
            best[trade_id] = row
    return sorted(best.values(), key=lambda row: -row["points"])


def equipped_points(generator: Mapping[str, Any], *, damage_axis: str, profile: Any) -> float | None:
    """What the equipped item adds now, in judge points (the whole item against a mod-less item of its base)."""
    axes = generator.get("axes") or {}
    base, blank = axes.get("base") or {}, axes.get("blank_item") or {}
    if not base or not blank:
        return None
    gains = axis_gains(blank, base, base, damage_axis=damage_axis)
    return judge_points(gains, profile_of(profile), saturate=False)


def judge_minimum(generator: Mapping[str, Any], *, damage_axis: str, profile: Any, margin_pct: float = 0.0,
                  beat_current: bool = True) -> tuple[float | None, dict[str, Any]]:
    """Weighted-sum minimum: the equipped item's points plus the distance to MINOR UPGRADE (or to the margin).

    ``margin_pct`` keeps the page's "Better by at least" meaning: percent of damage-equivalent, converted with the
    judge's own damage slope. It never asks for less than the MINOR UPGRADE distance.
    """
    current = equipped_points(generator, damage_axis=damage_axis, profile=profile)
    detail: dict[str, Any] = {"source": "ITEM_CHECK_MINOR_UPGRADE", "beat_current": bool(beat_current),
                              "margin_pct": float(margin_pct or 0.0), "equipped_points": current}
    if not beat_current or current is None:
        detail.update({"value": None, "source": "NO_MINIMUM"})
        return None, detail
    weights = PROFILE_WEIGHTS[profile_of(profile)]
    per_damage_pct = POINTS_PER_UNIT * weights.primary_offense / CONTRIBUTION_SCALES["primary_offense"]
    step = max(MINOR_UPGRADE_POINTS, float(margin_pct or 0.0) * per_damage_pct) if margin_pct else MINOR_UPGRADE_POINTS
    # A weak equipped item can score below zero; the trade Sum of positive weights never does.
    value = round(SUM_SCALE * max(current + step, MINOR_UPGRADE_POINTS / 2), 1)
    detail.update({"value": value, "step_points": round(step, 2), "sum_scale": SUM_SCALE})
    return value, detail


#: A rare holds at most this many explicit mods (3 prefixes + 3 suffixes).
RARE_AFFIXES = 6


def realistic_item(generator: Mapping[str, Any], *, damage_axis: str, profile: Any,
                   affixes: int = RARE_AFFIXES) -> dict[str, Any] | None:
    """Recommendation layer B (estimate): a good rare for this slot against the equipped item, in Item Check terms.

    The ``affixes`` strongest distinct tested mods at PoB's tested (mid) roll, their measured gains added per axis,
    then judged once against the equipped item with the judge's saturation. No new PoB calls; an ESTIMATE, because
    mods interact, prefix/suffix limits and mod groups are not known here, and resistance floors are assumed kept.
    """
    axes = generator.get("axes") or {}
    base, blank = axes.get("base") or {}, axes.get("blank_item") or {}
    if not base or not blank:
        return None
    chosen = profile_of(profile)
    best: dict[str, tuple[float, dict[str, float], str]] = {}
    for mod in axes.get("per_mod") or []:
        trade_id = str(mod.get("trade_id") or "")
        if not trade_id or not mod.get("axes"):
            continue
        gains = axis_gains(blank, mod["axes"], base, damage_axis=damage_axis)
        points = judge_points(gains, chosen, saturate=True)
        if points >= MIN_MOD_POINTS and (trade_id not in best or points > best[trade_id][0]):
            best[trade_id] = (points, gains, str(mod.get("line") or ""))
    picked = sorted(best.values(), key=lambda entry: -entry[0])[: max(1, int(affixes))]
    if not picked:
        return None
    total: dict[str, float] = {}
    for _points, gains, _line in picked:
        for key, value in gains.items():
            total[key] = total.get(key, 0.0) + value
    current = axis_gains(blank, base, base, damage_axis=damage_axis)
    delta = {key: total.get(key, 0.0) - current.get(key, 0.0) for key in set(total) | set(current)}
    points = judge_points(delta, chosen, saturate=True)
    from exilelens.items.evaluation_outcome import classify_score_verdict

    score = round(50.0 + max(-50.0, min(50.0, points)), 1)
    return {
        "lines": [line for _p, _g, line in picked],
        "score": score,
        "verdict": classify_score_verdict(score).value,
        "gains": {key: round(value, 2) for key, value in delta.items() if abs(value) >= 0.05},
        "estimate": True,
    }
