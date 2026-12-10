"""An item-granted main skill whose group PoB re-creates for the candidate item is not a broken skill.

PoB keys an item-granted skill group (and its supports) by "Item:<id>:<name>". Swapping in another
item that grants the same skill (Raise Shield from a shield, Spear Throw from a spear) re-creates
the group without the baseline's supports, so the worker cannot re-pin the baseline main skill and
the candidate's main-skill readings come from another skill. Those readings must not produce hard
breaks (main skill collapse, mana sustain), while a skill that really disappeared still does.
"""
from __future__ import annotations

import pytest

from exilelens.items.build_intel.thresholds import assess_thresholds
from exilelens.items.consequences import build_warnings
from exilelens.items.main_skill_identity import PRIMARY_SKILL_REGROUPED, main_skill_measured_across_skills
from exilelens.items.offense_coverage import apply_primary_skill_guard

pytestmark = pytest.mark.itemcheck

RAISE_SHIELD = {"skill_id": "ShieldBlockPlayer", "source": "Item:2:Shield", "slot": "Weapon 2"}
STORM_WAVE = {"skill_id": "StormWavePlayer", "source": "", "slot": ""}

RAW_CURRENT = {"CombinedDPS": 84.6, "ManaPerSecondCost": 2.0, "ManaRegenRecovery": 10.0}
RAW_CANDIDATE = {"CombinedDPS": 0.0, "ManaPerSecondCost": 30.0, "ManaRegenRecovery": 10.0}


def _profile() -> dict:
    return {"primary_offense": {"current": 84.6, "candidate": 0.0}}


def _comparison(*, changed: bool, regrouped: bool) -> dict:
    return {
        "baseline": {"primary_skill": dict(RAISE_SHIELD)},
        "candidate": {
            "primary_skill": dict(STORM_WAVE),
            "primary_skill_changed": changed,
            "primary_skill_regrouped": regrouped,
        },
    }


def _codes_from_warnings(profile: dict) -> set[str]:
    return {w["code"] for w in build_warnings(profile, {}, RAW_CURRENT, RAW_CANDIDATE)}


def _codes_from_thresholds(profile: dict) -> set[str]:
    return {e.code for e in assess_thresholds(profile, {}, RAW_CURRENT, RAW_CANDIDATE)}


def test_regrouped_main_skill_is_marked_as_measured_across_skills():
    profile = apply_primary_skill_guard(_profile(), _comparison(changed=True, regrouped=True))
    assert profile["primary_offense"]["coverage_state"] == "PRIMARY_SKILL_CHANGED"
    assert profile["primary_offense"][PRIMARY_SKILL_REGROUPED] is True
    assert main_skill_measured_across_skills(profile)


def test_lost_main_skill_is_not_marked_as_regrouped():
    profile = apply_primary_skill_guard(_profile(), _comparison(changed=True, regrouped=False))
    assert profile["primary_offense"]["coverage_state"] == "PRIMARY_SKILL_CHANGED"
    assert PRIMARY_SKILL_REGROUPED not in profile["primary_offense"]
    assert not main_skill_measured_across_skills(profile)


def test_regrouped_main_skill_raises_no_skill_hard_breaks():
    profile = apply_primary_skill_guard(_profile(), _comparison(changed=True, regrouped=True))
    assert not _codes_from_warnings(profile) & {"MAIN_SKILL_INVALID", "RESOURCE_FAILURE"}
    assert not _codes_from_thresholds(profile) & {"MAIN_SKILL_INVALID", "RESOURCE_SUSTAIN_LOST"}


def test_lost_main_skill_still_raises_skill_hard_breaks():
    profile = apply_primary_skill_guard(_profile(), _comparison(changed=True, regrouped=False))
    assert {"MAIN_SKILL_INVALID", "RESOURCE_FAILURE"} <= _codes_from_warnings(profile)
    assert {"MAIN_SKILL_INVALID", "RESOURCE_SUSTAIN_LOST"} <= _codes_from_thresholds(profile)


def test_same_main_skill_collapse_still_raises_hard_breaks():
    profile = _profile()  # no skill change: the baseline skill itself collapsed
    assert {"MAIN_SKILL_INVALID", "RESOURCE_FAILURE"} <= _codes_from_warnings(profile)
    assert {"MAIN_SKILL_INVALID", "RESOURCE_SUSTAIN_LOST"} <= _codes_from_thresholds(profile)


def test_regrouped_flag_without_a_skill_change_is_ignored():
    profile = apply_primary_skill_guard(_profile(), _comparison(changed=False, regrouped=True))
    # The skill identity still differs (STORM_WAVE vs RAISE_SHIELD), so the guard marks the
    # offense, but only the worker's own "changed + regrouped" pair counts as regrouped.
    assert not main_skill_measured_across_skills(profile)
