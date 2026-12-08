"""An item that adds or removes a small damaging ailment is still a measured damage change.

Case from a player report: a non-igniting crossbow build compared with a crossbow that adds fire
damage. PoB adds a 2.3 DPS ignite, so the resolver picks TotalDPS for the equipped crossbow and
CombinedDPS for the candidate, and the primary-skill guard called the damage unmeasured. Both sides
are now compared on CombinedDPS while the ailment stays incidental (at most 15% of CombinedDPS).
The same holds when an item removes a small ignite (the Chernobog's Pillar shield, about 2%).
A large ailment share stays unmeasured.
"""
from __future__ import annotations

import copy

import pytest

from exilelens.items.offense_coverage import (
    INCIDENTAL_AILMENT_SHARE,
    align_incidental_ailment_pair,
    apply_primary_skill_guard,
)
from exilelens.items.primary_metric import resolve_primary_metric

pytestmark = pytest.mark.itemcheck

_SKILL = {
    "skill_name": "Crossbow Shot",
    "skill_id": "MeleeCrossbowPlayer",
    "group": 1,
    "source": "gem",
    "stat_set": "Crossbow Shot",
    "stat_set_key": "MeleeCrossbowPlayer:sole-set",
    "stat_set_count": 1,
    "stat_set_resolved": True,
    "part_key": "MeleeCrossbowPlayer:whole",
    "part_resolved": True,
    "calculation_mode": "DIRECT",
    "damage_owner": "PLAYER",
    "output_table": "mainOutput",
}


def _metrics(hit: float, ignite: float = 0.0) -> dict[str, float]:
    return {
        "TotalDPS": hit,
        "CombinedDPS": hit + ignite,
        "IgniteDPS": ignite,
        "TotalDot": 0.0,
        "FullDPS": 0.0,
        "FullDotDPS": 0.0,
    }


def _comparison(before: dict[str, float], after: dict[str, float]) -> dict:
    def metric(values: dict[str, float]) -> dict:
        return resolve_primary_metric({"main_skill_identity": _SKILL}, values).to_dict()

    baseline_metric = metric(before)
    return {
        "baseline": {"metrics": before, "primary_skill": baseline_metric["primary_skill"]},
        "candidate": {"metrics": after, "primary_skill": metric(after)["primary_skill"], "item_present": True},
        "primary_metric_field": baseline_metric["pob_field"],
        "baseline_primary_metric": baseline_metric,
        "candidate_primary_metric": metric(after),
    }


def _guarded_offense(comparison: dict) -> dict:
    profile = {"primary_offense": {"delta_kind": "MEASURED", "pob_field": comparison["primary_metric_field"]}}
    return apply_primary_skill_guard(profile, comparison)["primary_offense"]


def test_reported_crossbow_adds_a_small_ignite_and_is_measured_on_combined_dps() -> None:
    comparison = _comparison(_metrics(350.6392498572), _metrics(342.66787947833, ignite=2.2887615316924))
    assert comparison["baseline_primary_metric"]["semantic_quantity"] == "HIT_DPS"
    assert comparison["candidate_primary_metric"]["semantic_quantity"] == "HIT_PLUS_AILMENT"
    assert _guarded_offense(copy.deepcopy(comparison))["coverage_state"] == "SEMANTIC_METRIC_CHANGED"

    assert align_incidental_ailment_pair(comparison) is True

    assert comparison["primary_metric_field"] == "CombinedDPS"
    assert comparison["baseline_primary_metric"]["pob_field"] == "CombinedDPS"
    assert comparison["baseline_primary_metric"]["semantic_quantity"] == "HIT_PLUS_AILMENT"
    assert comparison["baseline_primary_metric"]["skill_name"] == "Crossbow Shot"
    assert comparison["offense_metric_alignment"]["aligned_side"] == "baseline"
    assert 0 < comparison["offense_metric_alignment"]["ailment_share"] < 0.01
    assert _guarded_offense(comparison)["delta_kind"] == "MEASURED"


def test_losing_a_small_ailment_aligns_the_candidate_side() -> None:
    comparison = _comparison(_metrics(1000.0, ignite=40.0), _metrics(1010.0))

    assert align_incidental_ailment_pair(comparison) is True

    assert comparison["offense_metric_alignment"]["aligned_side"] == "candidate"
    assert comparison["candidate_primary_metric"]["pob_field"] == "CombinedDPS"
    assert _guarded_offense(comparison)["delta_kind"] == "MEASURED"


@pytest.mark.parametrize(
    ("before", "after"),
    [
        # Losing an ignite that is a large share of the damage stays unmeasured.
        (_metrics(800.0, ignite=600.0), _metrics(700.0)),
        # Gaining a large ignite stays unmeasured too.
        (_metrics(500.0), _metrics(500.0, ignite=200.0)),
    ],
)
def test_a_large_ailment_share_keeps_the_damage_unmeasured(before: dict, after: dict) -> None:
    comparison = _comparison(before, after)
    untouched = copy.deepcopy(comparison)

    assert align_incidental_ailment_pair(comparison) is False

    assert comparison == untouched
    assert _guarded_offense(comparison)["coverage_state"] == "SEMANTIC_METRIC_CHANGED"


def test_the_share_bound_is_inclusive() -> None:
    hit = 1000.0
    ignite = hit * INCIDENTAL_AILMENT_SHARE / (1 - INCIDENTAL_AILMENT_SHARE)
    assert align_incidental_ailment_pair(_comparison(_metrics(hit), _metrics(hit, ignite=ignite * 0.999))) is True
    assert align_incidental_ailment_pair(_comparison(_metrics(hit), _metrics(hit, ignite=ignite * 1.01))) is False


def test_same_field_on_both_sides_is_left_alone() -> None:
    comparison = _comparison(_metrics(400.0), _metrics(420.0))
    untouched = copy.deepcopy(comparison)

    assert align_incidental_ailment_pair(comparison) is False
    assert comparison == untouched
