"""Can mana regeneration keep up with the main skill? The one rule for warnings, thresholds and NOT VIABLE.

PoB's `ManaPerSecondCost` assumes uninterrupted use at full speed and `ManaRegenRecovery` is passive regeneration
alone (no leech, no flasks), so a shortfall of a few percent is not a broken build. The skill counts as failing only
when regeneration covers less than `MIN_COVERAGE` of its cost. The current build is judged by the same rule, so an
item is blamed only for a state it introduces.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import Enum
from typing import Any

# Regeneration covering exactly this share of the cost is still usable.
MIN_COVERAGE = 0.95
# Shortfalls up to this many mana per second are rounding, not a shortfall.
SHORTFALL_EPSILON = 0.01


class ManaState(str, Enum):
    SUSTAINED = "SUSTAINED"
    SHORT = "SHORT"  # a shortfall, but regeneration still covers at least MIN_COVERAGE of the cost
    FAILING = "FAILING"


class ManaChange(str, Enum):
    NONE = "NONE"
    SHORTFALL = "SHORTFALL"  # SUSTAINED before, SHORT now: a warning, never a verdict
    LOST = "LOST"  # usable before, FAILING now: NOT VIABLE
    RESTORED = "RESTORED"  # FAILING before, usable now


@dataclass(frozen=True)
class ManaSustain:
    change: ManaChange
    # Regeneration minus cost, mana per second.
    before: float
    after: float
    # Share of the candidate's cost that regeneration covers; 1.0 when the skill costs no mana.
    coverage: float


def mana_state(cost: float, regen: float) -> ManaState:
    if cost <= 0 or cost <= regen + SHORTFALL_EPSILON:
        return ManaState.SUSTAINED
    needed = cost * MIN_COVERAGE
    covered = regen >= needed or math.isclose(regen, needed, rel_tol=1e-9)
    return ManaState.SHORT if covered else ManaState.FAILING


def _number(raw: dict[str, Any], field: str) -> float | None:
    value = raw.get(field)
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def compare_mana_sustain(raw_current: dict[str, Any], raw_candidate: dict[str, Any]) -> ManaSustain | None:
    """What the item does to mana sustain, or None when PoB did not report cost and regeneration on both sides."""
    cost_before, regen_before = _number(raw_current, "ManaPerSecondCost"), _number(raw_current, "ManaRegenRecovery")
    cost_after, regen_after = _number(raw_candidate, "ManaPerSecondCost"), _number(raw_candidate, "ManaRegenRecovery")
    if cost_before is None or regen_before is None or cost_after is None or regen_after is None:
        return None
    before, after = mana_state(cost_before, regen_before), mana_state(cost_after, regen_after)
    if after is ManaState.FAILING and before is not ManaState.FAILING:
        change = ManaChange.LOST
    elif before is ManaState.FAILING and after is not ManaState.FAILING:
        change = ManaChange.RESTORED
    elif before is ManaState.SUSTAINED and after is ManaState.SHORT:
        change = ManaChange.SHORTFALL
    else:
        change = ManaChange.NONE
    return ManaSustain(
        change=change,
        before=regen_before - cost_before,
        after=regen_after - cost_after,
        coverage=regen_after / cost_after if cost_after > 0 else 1.0,
    )


def coverage_text(coverage: float) -> str:
    """`98.0%`, rounded down so a real shortfall never reads as 100%."""
    return f"{math.floor(max(0.0, coverage) * 1000 + 1e-6) / 10:.1f}%"
