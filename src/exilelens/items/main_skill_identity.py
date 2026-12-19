"""Whether a candidate's main-skill readings describe the baseline main skill.

Kept free of imports: the guardrail modules (consequences, build_intel.thresholds)
and offense_coverage all read it, and offense_coverage sits in an import cycle with them.
"""

from __future__ import annotations

from typing import Any

PRIMARY_SKILL_REGROUPED = "primary_skill_regrouped"


def skill_source_kind(source: Any) -> str:
    """Where a skill comes from, without the granting item's id and name.

    PoB's source of an item-granted skill is ``Item:<id>:<name>``. A candidate item always has another id, so comparing
    the raw text reports a different skill whenever the item that grants it is replaced by one granting the same skill.
    """
    text = str(source or "")
    return "Item" if text.startswith("Item:") else text


def main_skill_measured_across_skills(metric_profile: dict[str, Any] | None) -> bool:
    """True when the candidate's main-skill readings (damage, cost) come from another skill.

    Hard breaks read from those numbers (main skill collapse, mana sustain) would then
    compare two different skills, so they are not evidence about the baseline skill.
    """
    offense = (metric_profile or {}).get("primary_offense") or {}
    return bool(offense.get(PRIMARY_SKILL_REGROUPED))
