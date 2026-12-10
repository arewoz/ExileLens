"""Whether a candidate's main-skill readings describe the baseline main skill.

Kept free of imports: the guardrail modules (consequences, build_intel.thresholds)
and offense_coverage all read it, and offense_coverage sits in an import cycle with them.
"""

from __future__ import annotations

from typing import Any

PRIMARY_SKILL_REGROUPED = "primary_skill_regrouped"


def main_skill_measured_across_skills(metric_profile: dict[str, Any] | None) -> bool:
    """True when the candidate's main-skill readings (damage, cost) come from another skill.

    Hard breaks read from those numbers (main skill collapse, mana sustain) would then
    compare two different skills, so they are not evidence about the baseline skill.
    """
    offense = (metric_profile or {}).get("primary_offense") or {}
    return bool(offense.get(PRIMARY_SKILL_REGROUPED))
