"""Multi-profile scoring bundle — zero extra PoB recalcs."""

from __future__ import annotations

from typing import Any

from exilelens.items.evaluation_outcome import authoritative_public_verdict
from exilelens.items.ranking import rank_slot_comparisons
from exilelens.items.value_profiles import ValueProfile


def score_all_profiles(
    comparisons: list[dict[str, Any]],
    *,
    primary_field: str = "CombinedDPS",
    primary_confidence: str = "high",
    offense_coverage: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Score every profile from stored raw metrics. Does not call PoB."""
    if not comparisons:
        return {"profiles": {}, "best_by_profile": {}, "profile_order": []}

    profiles: dict[str, Any] = {}
    best_by_profile: dict[str, dict[str, Any] | None] = {}
    for profile in ValueProfile:
        # The whole stored comparison goes in and only the profile changes, so every gate behind the headline
        # (equipability, item transform, main-skill diagnostic, ...) reaches each profile's verdict too.
        ranking = rank_slot_comparisons(
            comparisons,
            profile=profile,
            primary_field=primary_field,
            primary_confidence=primary_confidence,
            offense_coverage=offense_coverage,
        )
        recommendation = ranking["recommendation"] or {}
        value = recommendation.get("value") or {}
        verdict = authoritative_public_verdict(recommendation)
        profiles[profile.value] = {
            "profile": profile.value,
            "rating": value.get("rating"),
            "score_delta": value.get("score_delta"),
            "verdict": verdict,
            "ranking_verdict": verdict,
            "best_slot": recommendation.get("pob_slot"),
            "band": value.get("band"),
        }
        best_by_profile[profile.value] = recommendation

    return {
        "profiles": profiles,
        "best_by_profile": best_by_profile,
        "profile_order": [profile.value for profile in ValueProfile],
    }
