from __future__ import annotations

from typing import Any

from exilelens.items.best_slot import rank_comparisons_guardrail_first
from exilelens.items.consequences import build_warnings
from exilelens.items.display_thresholds import DEFAULT_DISPLAY_THRESHOLDS
from exilelens.items.evaluation_outcome import (
    authoritative_public_verdict,
    build_evaluation_outcome,
    is_upgrade,
    sync_value_with_outcome,
)
from exilelens.items.native_metric_discovery import promote_unresolved_primary_with_component
from exilelens.items.offense_coverage import (
    apply_offense_coverage_to_profile,
    apply_primary_skill_guard,
    clamp_primary_offense_noise,
    promote_pob_measured_offense_delta,
)
from exilelens.items.price import ManualPrice
from exilelens.items.resist_caps import analyze_resistances
from exilelens.items.value_profiles import ValueProfile, score_profile
from exilelens.metrics import build_metric_profile


def enrich_slot_comparison(
    comparison: dict[str, Any],
    *,
    primary_field: str = "CombinedDPS",
    primary_confidence: str = "high",
    profile: ValueProfile = ValueProfile.BALANCED,
    price: ManualPrice | None = None,
    offense_coverage: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if offense_coverage:
        comparison["offense_coverage"] = offense_coverage
    current_raw = comparison["baseline"]["metrics"]
    candidate_raw = comparison["candidate"]["metrics"]
    metric_profile = build_metric_profile(
        current_raw,
        candidate_raw,
        primary_field=primary_field,
        confidence=primary_confidence,
    )
    metric_profile = apply_offense_coverage_to_profile(metric_profile, offense_coverage, comparison=comparison)
    metric_profile = apply_primary_skill_guard(metric_profile, comparison)
    metric_profile = promote_pob_measured_offense_delta(
        metric_profile,
        comparison,
        offense_coverage,
        primary_field=primary_field,
        primary_confidence=primary_confidence,
    )
    primary_reference = comparison.get("baseline_primary_metric") or {}
    provenance = primary_reference.get("provenance")
    if provenance:
        label = (metric_profile.get("primary_offense") or {}).get("label") or "Damage"
        if provenance == "POB_FULL_BUILD":
            label = "PoB-configured Full DPS"
        elif provenance == "POB_PRIMARY_SKILL":
            skill_name = str(primary_reference.get("skill_name") or "").strip()
            label = f"{skill_name} (main skill)" if skill_name else "Selected PoB skill"
        metric_profile = dict(metric_profile)
        metric_profile["primary_offense"] = {
            **(metric_profile.get("primary_offense") or {}),
            "provenance": provenance,
            "label": label,
        }
    metric_profile, effective_primary_field, effective_primary_confidence = promote_unresolved_primary_with_component(
        metric_profile, comparison, primary_confidence=primary_confidence,
    )
    metric_profile = clamp_primary_offense_noise(metric_profile)
    resist = analyze_resistances(current_raw, candidate_raw)
    # A deferred restore (PERF-02) reports `pass: None` -- pending, not failed. Only an
    # explicit `False`, from a restore that actually ran and disagreed, is a real failure.
    restore_failed = (comparison.get("restore") or {}).get("pass") is False
    warnings = build_warnings(
        metric_profile,
        resist,
        current_raw,
        candidate_raw,
        thresholds=DEFAULT_DISPLAY_THRESHOLDS,
        restore_failed=restore_failed,
        equipability=comparison.get("equipability"),
    )
    value = score_profile(metric_profile, resist, warnings, profile)
    outcome = build_evaluation_outcome(
        comparison,
        value=value,
        metric_profile=metric_profile,
        resist=resist,
        warnings=warnings,
        primary_field=effective_primary_field,
        primary_confidence=effective_primary_confidence,
    )
    value = sync_value_with_outcome(value, outcome)
    comparison["evaluation_outcome"] = outcome.to_dict()
    comparison["damage_claim"] = dict(outcome.damage_claim)
    comparison["metric_profile"] = metric_profile
    comparison["normalized_metrics"] = metric_profile
    comparison["resist_caps"] = resist
    comparison["warnings"] = warnings
    comparison["value"] = value
    # The same verdict in the place older readers look for it (CLI, market and gear plans); there is no second one.
    comparison["verdict"] = outcome.verdict
    comparison["verdict_explanation"] = outcome.verdict_reason
    comparison["primary_metric_field"] = effective_primary_field
    if offense_coverage:
        comparison["offense_coverage"] = offense_coverage
    return comparison


def rank_slot_comparisons(
    comparisons: list[dict[str, Any]],
    *,
    profile: ValueProfile = ValueProfile.BALANCED,
    primary_field: str = "CombinedDPS",
    primary_confidence: str = "high",
    price: ManualPrice | None = None,
    skip_enrich: bool = False,
    offense_coverage: dict[str, Any] | None = None,
) -> dict[str, Any]:
    ranked = []
    for comparison in comparisons:
        if skip_enrich and comparison.get("metric_profile") and comparison.get("verdict"):
            ranked.append(comparison)
            continue
        ranked.append(
            enrich_slot_comparison(
                dict(comparison),
                primary_field=comparison.get("primary_metric_field") or primary_field,
                primary_confidence=primary_confidence,
                profile=profile,
                price=price,
                offense_coverage=offense_coverage or comparison.get("offense_coverage"),
            )
        )

    ranked = rank_comparisons_guardrail_first(ranked)
    recommendation = ranked[0] if ranked else None
    return {
        "slot_comparisons": ranked,
        "recommendation": recommendation,
        "pareto": _pareto_summary(ranked),
    }


def _pareto_summary(ranked: list[dict[str, Any]]) -> dict[str, Any]:
    if not ranked:
        return {"status": "UNRESOLVED", "reason": "no slot comparisons"}
    best = ranked[0]
    verdict = authoritative_public_verdict(best)
    if is_upgrade(verdict):
        return {"status": "DOMINATES", "verdict": verdict, "slot": best.get("product_slot")}
    if verdict in {"SIDEGRADE", "TRADEOFF"}:
        # SCORING-01b: a SIDEGRADE is a trade-off only when the outcome found a material two-sided conflict
        # (a measured-zero or near-equal item is a sidegrade without any trade-off). Outcomes that carry no
        # conflict information (legacy payloads) keep the old reading.
        conflict = (((best.get("evaluation_outcome") or {}).get("item_impact") or {}).get("conflict") or {})
        if verdict == "SIDEGRADE" and conflict.get("kind") == "NONE":
            return {"status": "NEITHER_DOMINATES", "verdict": verdict, "slot": best.get("product_slot")}
        return {"status": "TRADEOFF", "verdict": verdict, "slot": best.get("product_slot")}
    return {"status": "NEITHER_DOMINATES", "verdict": verdict, "slot": best.get("product_slot")}
