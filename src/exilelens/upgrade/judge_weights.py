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

The weighted-sum minimum is the equipped item's own Sum in the same search (:func:`sum_minimum`, owner decision
2026-12-15): the weights times the rolls of its explicit mods, exactly what the trade site adds up for a listing. The
Sum stays an estimate: mods interact, and an item's base, implicit and runes are outside it, so every listing is still
judged by Item Check itself. Resistance caps and attribute
requirements stay hard floors (see ``search_intent.preserve_floors``): never softened into weights.
"""

from __future__ import annotations

import math
from typing import Any, Iterable, Mapping

from exilelens.items.value_profiles import CONTRIBUTION_SCALES, PROFILE_WEIGHTS, ValueProfile
from exilelens.upgrade.mod_values import equipped_values

#: Judge score points per unit of weighted signal (``50 * clamp(1.35 * signal)`` in value_profiles.score_profile).
POINTS_PER_UNIT = 50.0 * 1.35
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
            "text": texts.get(trade_id) or mod.get("text") or mod.get("line"),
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


def equipped_sum(generator: Mapping[str, Any], weights: Iterable[Mapping[str, Any]]) -> float | None:
    """The trade site's Sum of the equipped item in a search with ``weights``: weight x roll over its explicit mods.

    The same numbers the site adds up for a listing, so base, implicit and rune stats are left out, and so is every mod
    the search does not name. 0.0 for an empty slot; None when PoB did not report the item's mods.
    """
    weights = list(weights)
    values = equipped_values(generator, weights)
    if values is None:
        return None
    return sum(float(w["weight"]) * values.get(str(w["trade_id"]), 0.0) for w in weights)


def sum_minimum(generator: Mapping[str, Any], weights: Iterable[Mapping[str, Any]], *, margin_pct: float = 0.0,
                beat_current: bool = True) -> tuple[float | None, dict[str, Any]]:
    """Weighted-sum minimum: the equipped item's own Sum, ``margin_pct`` percent higher ("Better by at least").

    ``weights`` are the ones the search sends (after the filter budget). An item a little better than the equipped one
    always passes. An equipped item none of whose mods count (empty slot, some uniques) sets no minimum.
    """
    current = equipped_sum(generator, weights)
    margin = max(0.0, float(margin_pct or 0.0)) if beat_current else 0.0
    detail: dict[str, Any] = {"value": None, "source": "NO_MINIMUM", "beat_current": bool(beat_current),
                              "margin_pct": margin, "equipped_sum": None if current is None else round(current, 2),
                              "equipped_points": None if current is None else current / SUM_SCALE}
    if not beat_current:
        return None, detail
    if current is None or current <= 0:
        detail["source"] = "EQUIPPED_MODS_UNKNOWN" if current is None else "NO_COUNTED_MODS"
        return None, detail
    # Rounded down: the equipped item's own Sum must never fall short of the minimum by a rounding step.
    value = math.floor(current * (1.0 + margin / 100.0) * 10.0 + 1e-6) / 10.0
    detail.update({"value": value, "source": "EQUIPPED_ITEM_SUM"})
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
