"""Issue #201: a minion build's Full DPS configuration, and item-granted skills across a swap."""
from __future__ import annotations

import pytest

from exilelens.items.native_metric_discovery import _identity
from exilelens.items.offense_coverage import apply_primary_skill_guard
from exilelens.items.primary_metric import MetricScope, resolve_primary_metric
from exilelens.upgrade.search_intent import pob_damage_stat

pytestmark = pytest.mark.itemcheck

ARSONIST = {
    "skill_name": "Skeletal Arsonist", "skill_id": "SummonSkeletalArsonistsPlayer", "damage_owner": "MINION",
    "output_table": "mainOutput.Minion", "actor_id": "RaisedSkeletonArsonist",
}
METRICS = {"FullDPS": 873.7, "CombinedDPS": 0.0, "Minion.CombinedDPS": 30.5}
GROUPS = ["Raging Spirits", "Skeletal Arsonist", "Skeletal Warrior"]


def _select(groups, metrics=METRICS, **extra):
    return resolve_primary_metric({"main_skill_identity": ARSONIST, "full_dps_skills": groups, **extra}, metrics)


def test_minion_build_with_several_included_groups_uses_pobs_full_dps():
    selected = _select(GROUPS)
    assert (selected.pob_field, selected.provenance.value) == ("FullDPS", "POB_FULL_BUILD")
    assert selected.full_dps_skill_count == 3


@pytest.mark.parametrize("groups, metrics", [
    ([], METRICS),
    (GROUPS[:1], METRICS),
    (GROUPS, {**METRICS, "FullDPS": 0.0}),
    (GROUPS, {"Minion.CombinedDPS": 30.5}),
])
def test_without_a_usable_aggregate_the_selected_minion_stays_the_reference(groups, metrics):
    assert _select(groups, metrics).pob_field == "Minion.CombinedDPS"


def test_candidate_of_an_aggregate_comparison_stays_on_the_aggregate():
    selected = _select(GROUPS[:1], offense_metric_scope=MetricScope.FULL_DPS_AGGREGATE.value)
    assert selected.pob_field == "FullDPS"


def test_upgrade_search_maps_the_minion_aggregate_to_pobs_full_dps_stat():
    assert pob_damage_stat("FullDPS", "MINION")["stat"] == "FullDPS"
    assert pob_damage_stat("Minion.CombinedDPS", "MINION")["stat"] == "MinionCombinedDPS"


def _granted(source):
    return {"skill_id": "SummonSkeletalWarriorsPlayer", "source": source, "slot": "Weapon 1", "actor_id": "RaisedSkeletonWarriors"}


def _guarded(before, after):
    comparison = {"baseline": {"primary_skill": _granted(before)}, "candidate": {"primary_skill": _granted(after)}}
    return apply_primary_skill_guard({"primary_offense": {"delta_kind": "MEASURED"}}, comparison)["primary_offense"]["delta_kind"]


def test_the_same_skill_granted_by_another_item_is_the_same_skill():
    assert _guarded("Item:8:Viper Crusher", "Item:31:Plain Crusher") == "MEASURED"
    assert _identity(_granted("Item:8:Viper Crusher")) == _identity(_granted("Item:31:Plain Crusher"))


@pytest.mark.parametrize("after", ["", "Tree:17754", "Default Attack"])
def test_a_different_kind_of_source_is_still_a_different_skill(after):
    assert _guarded("Item:8:Viper Crusher", after) == "UNMEASURED"
    assert _identity(_granted("Item:8:Viper Crusher")) != _identity(_granted(after))
