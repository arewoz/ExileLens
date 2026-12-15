"""Best replacement slot selection: hard gates, then the public verdict, then the score."""

from __future__ import annotations

from typing import Any

from exilelens.items.evaluation_outcome import VERDICT_ORDER as OUTCOME_VERDICT_ORDER

# The verdict names used before EvaluationOutcome, best first: only for comparisons stored without an outcome.
_LEGACY_VERDICT_ORDER = {
    name: position for position, name in enumerate((
        "STRONG_UPGRADE", "CLEAR_UPGRADE", "OFFENSE_UPGRADE", "DEFENSE_UPGRADE", "SIDEGRADE", "NO_CHANGE", "TRADEOFF",
        "UNRESOLVED", "DOWNGRADE", "STRONG_DOWNGRADE",
    ))
}


def _guardrail_penalty(comparison: dict[str, Any]) -> int:
    """Hard gates only: the result cannot be trusted or the build stops working. A resistance loss
    (`RES_CAP_LOST`, `RES_DEFICIT_WORSENED`) is already priced into the score and its ceiling, so it must not
    outrank the verdict here as well."""
    warnings = comparison.get("warnings") or []
    codes = {str(item.get("code")) for item in warnings}
    penalty = 0
    if "RESOURCE_FAILURE" in codes:
        penalty += 500
    if codes & {"MAIN_SKILL_INVALID", "BUILD_INVALID"}:
        penalty += 2000
    restore = comparison.get("restore") or {}
    # A deferred restore (PERF-02) reports `pass: None` -- pending, not failed.
    if restore.get("pass") is False:
        penalty += 5000
    # The candidate's numbers measured the build without passives the current jewel keeps connected
    # (items/passive_loss.py): a note, never a best slot while any other row exists.
    if comparison.get("unallocated_passives"):
        penalty += 10000
    return penalty


def _rating(comparison: dict[str, Any]) -> float:
    value = comparison.get("value") or {}
    rating = value.get("rating")
    if rating is None:
        return 50.0
    return float(rating)


def _pre_ceiling_rating(comparison: dict[str, Any]) -> float:
    raw = (comparison.get("value") or {}).get("raw_rating")
    return _rating(comparison) if raw is None else float(raw)


def _verdict_rank(comparison: dict[str, Any]) -> int:
    outcome = comparison.get("evaluation_outcome")
    if outcome:
        return OUTCOME_VERDICT_ORDER.get(str(outcome.get("verdict") or ""), 99)
    return _LEGACY_VERDICT_ORDER.get(str(comparison.get("verdict") or "UNRESOLVED"), 99)


def best_slot_sort_key(comparison: dict[str, Any]) -> tuple:
    """Lower is better. Hard gates, then the public verdict, then the final score.

    Slots held at the same ceiling tie on the final score; the pre-ceiling score, which still prices every loss,
    separates them before the plain damage/EHP sum does.
    """
    guardrail = _guardrail_penalty(comparison)
    rating = _rating(comparison)
    profile = comparison.get("metric_profile") or {}
    offense = float((profile.get("primary_offense") or {}).get("absolute_delta") or 0.0)
    ehp = float((profile.get("ehp") or {}).get("absolute_delta") or 0.0)
    return (
        guardrail,
        _verdict_rank(comparison),
        -rating,
        -_pre_ceiling_rating(comparison),
        -(offense + ehp * 0.001),
        str(comparison.get("pob_slot") or ""),
    )


def select_best_comparison(comparisons: list[dict[str, Any]]) -> dict[str, Any] | None:
    if not comparisons:
        return None
    return min(comparisons, key=best_slot_sort_key)


def replacement_label(slot: str, comparison: dict[str, Any] | None = None) -> str:
    """"Replace <slot>" in player words. A jewel socket is a raw passive-tree node id ("Jewel 55190") that means nothing to a
    player (slots.jewel_socket_display_label: raw ids are never player copy), so it is named by the jewel it replaces, or as an
    empty socket."""
    from exilelens.items.slots import is_jewel_socket_pob_slot

    if is_jewel_socket_pob_slot(slot):
        baseline = (comparison or {}).get("baseline_item") or {}
        if baseline.get("empty"):
            return "Equip to empty jewel socket"
        name = str(baseline.get("display_name") or baseline.get("name") or "").strip()
        return f"Replace {name}" if name else "Replace jewel"
    return f"Replace {slot}"


def best_slot_label(comparison: dict[str, Any] | None) -> str:
    if not comparison:
        return ""
    slot = comparison.get("pob_slot") or comparison.get("product_slot") or ""
    if not slot:
        return ""
    return replacement_label(str(slot), comparison)


def rank_comparisons_guardrail_first(comparisons: list[dict[str, Any]]) -> list[dict[str, Any]]:
    ranked = list(comparisons)
    ranked.sort(key=best_slot_sort_key)
    return ranked
