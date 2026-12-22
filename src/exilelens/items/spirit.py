"""Does the build still have the Spirit its minions and persistent skills reserve after the swap? (issue 213)

PoB keeps calculating every enabled skill when Spirit runs out, so its damage and defence stay the same for a build
the game would not allow. The numbers are PoB's own ``Spirit`` (total) and ``SpiritUnreserved`` (what is left, below
zero when more is reserved than the build has). This is the one rule, read by the warnings, the score ceiling and
the detail lines:

* a shortage counts only when the item causes it: a build PoB already shows below zero is not judged by it;
* a build calculated without its quest rewards has more Spirit in game than in PoB (`pob_tree`), so a shortage is
  then something to check in game and limits nothing;
* nothing is simulated: which skill the player would turn off, or add for extra Spirit, is not guessed.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Mapping

from exilelens.items.pob_tree import quest_rewards_missing

SPIRIT_SHORTAGE = "SPIRIT_SHORTAGE"
SPIRIT_SHORTAGE_UNVERIFIED = "SPIRIT_SHORTAGE_UNVERIFIED"

_EPS = 0.05

_ASSUMPTION = "Damage assumes minions and persistent skills stay on."


@dataclass(frozen=True)
class SpiritChange:
    total_before: float
    total_after: float
    free_before: float
    free_after: float

    @property
    def total_delta(self) -> float:
        return self.total_after - self.total_before

    @property
    def free_delta(self) -> float:
        return self.free_after - self.free_before

    @property
    def changed(self) -> bool:
        return abs(self.total_delta) > _EPS or abs(self.free_delta) > _EPS

    @property
    def short_before(self) -> bool:
        return self.free_before < -_EPS

    @property
    def short_after(self) -> bool:
        return self.free_after < -_EPS

    @property
    def missing(self) -> int:
        """Whole points of Spirit missing with the item equipped; 0 when there is enough."""
        return math.ceil(-self.free_after - _EPS) if self.short_after else 0


def _number(raw: Mapping[str, Any] | None, key: str) -> float | None:
    value = (raw or {}).get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        return None
    return float(value)


def compare_spirit(raw_current: Mapping[str, Any] | None, raw_candidate: Mapping[str, Any] | None) -> SpiritChange | None:
    """None when PoB did not report all four numbers; nothing is assumed then."""
    values = [_number(raw, key) for key in ("Spirit", "SpiritUnreserved") for raw in (raw_current, raw_candidate)]
    if any(value is None for value in values):
        return None
    return SpiritChange(*values)  # type: ignore[arg-type]


def spirit_warnings(raw_current: Mapping[str, Any] | None, raw_candidate: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    """One warning when the item takes Spirit the build's enabled skills need."""
    spirit = compare_spirit(raw_current, raw_candidate)
    if spirit is None or spirit.short_before or not spirit.short_after:
        return []
    unverified = quest_rewards_missing(raw_current) or quest_rewards_missing(raw_candidate)
    if unverified:
        detail = f"Spirit may be {spirit.missing} short with this item: the build has no quest rewards in PoB, check in game"
    else:
        detail = f"Not enough Spirit: {spirit.missing} short with this item. {_ASSUMPTION}"
    return [
        {
            "code": SPIRIT_SHORTAGE_UNVERIFIED if unverified else SPIRIT_SHORTAGE,
            "severity": "warning" if unverified else "critical",
            "metric": "spirit",
            "before": spirit.free_before,
            "after": spirit.free_after,
            "detail": detail,
        }
    ]


def _free_text(value: float) -> str:
    return f"{math.ceil(-value - _EPS)} short" if value < -_EPS else f"{value:.0f} free"


def spirit_impact_row(outcome: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """The Spirit row of BUILD IMPACT: "Spirit -34 (18 short)". None when Spirit does not change."""
    outcome = outcome or {}
    spirit = compare_spirit(outcome.get("baseline_metrics"), outcome.get("candidate_metrics"))
    if spirit is None or not spirit.changed:
        return None
    total_moves = abs(spirit.total_delta) > _EPS
    delta = spirit.total_delta if total_moves else spirit.free_delta
    return {
        "key": "spirit",
        "label": "Spirit" if total_moves else "Free Spirit",
        "absolute_delta": delta,
        "percent_delta": None,
        "delta_text": f"{delta:+.0f} ({_free_text(spirit.free_after)})",
        "direction": "positive" if delta > 0 else "negative",
        "emphasis": "high" if spirit.short_after and not spirit.short_before else "medium",
        "cap_state": "",
        "cap_label": "",
        "delta_kind": "MEASURED",
    }


def spirit_detail_lines(outcome: Mapping[str, Any] | None) -> list[str]:
    """More Info: both Spirit numbers and what the comparison leaves out. Empty when Spirit does not change."""
    outcome = outcome or {}
    raw_current, raw_candidate = outcome.get("baseline_metrics"), outcome.get("candidate_metrics")
    spirit = compare_spirit(raw_current, raw_candidate)
    if spirit is None or not spirit.changed:
        return []
    lines = [
        f"Total: {spirit.total_before:.0f} → {spirit.total_after:.0f}",
        f"Unreserved: {spirit.free_before:.0f} → {spirit.free_after:.0f}",
    ]
    warnings = spirit_warnings(raw_current, raw_candidate)
    if warnings:
        lines.append(str(warnings[0]["detail"]))
        lines.append("Turn off a minion or persistent skill in Path of Building to compare a setup you can use.")
    elif spirit.short_after:
        lines.append("Your build is already short of Spirit in Path of Building.")
    elif spirit.free_delta > _EPS:
        lines.append("Extra minions or persistent skills this Spirit could pay for are not counted.")
    return lines
