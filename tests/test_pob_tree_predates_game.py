"""Attribute requirements while PoB has no passive tree for the current game version.

PoE2 1.0.0 reworked the passive tree. Until PoB ships its `1_0` tree, a 1.0 character is calculated on an
older tree, so the attributes PoB reports are not the character's. Two owner-reported cases:
- a glove needing 36 Dexterity read "Can't equip" at 31 Dexterity, while the game shows the requirement met;
- an amulet swap that drops +12 Intelligence read "Can't equip" because a gem needs 21 Intelligence.
An attribute shortfall on an older tree is a warning to check in game, never NOT VIABLE. And the amulet itself
can always be worn: a lost requirement of OTHER gear or gems never says "Can't equip".
"""
from __future__ import annotations

import pytest

from exilelens.items.compact_tooltip import apply_compact_tooltip
from exilelens.items.consequences import build_warnings
from exilelens.items.equipability import build_equipability
from exilelens.items.evaluation_outcome import build_evaluation_outcome
from exilelens.items.guardrails import evaluate_guardrails
from exilelens.items.pob_tree import pob_tree_predates_game
from exilelens.items.requirement_gates import attribute_requirement_warnings

pytestmark = pytest.mark.itemcheck

OLD_TREE = {"PobTreeVersion": 5.0, "BuildTreeVersion": 5.0}
CUR = {"CharacterLevel": 29.0, "Str": 86.0, "Dex": 31.0, "Int": 29.0, "ReqStr": 28.0, "ReqDex": 28.0, "ReqInt": 21.0}


def _outcome(raw_current, raw_candidate, equipability):
    comparison = {
        "pob_slot": "Gloves",
        "product_slot": "gloves",
        "baseline": {"metrics": dict(raw_current)},
        "candidate": {"metrics": dict(raw_candidate)},
        "equipability": equipability,
    }
    metric_profile = {
        "ehp": {
            "label": "EHP", "availability": "ok", "current": 1000.0, "candidate": 1082.0,
            "absolute_delta": 82.0, "percent_delta": 8.2, "direction": "up",
        },
    }
    warnings = build_warnings(metric_profile, {}, raw_current, raw_candidate, equipability=equipability)
    value = {"raw_rating": 70.0, "rating": 70.0, "contributions": {}}
    return warnings, build_evaluation_outcome(comparison, value=value, metric_profile=metric_profile, resist={}, warnings=warnings)


def _tooltip(outcome, warnings):
    items = [{"code": w["code"], "severity": w["severity"], "text": w["detail"], "metric": w["metric"]} for w in warnings]
    model = {"evaluation_outcome": outcome.to_dict(), "rows": [],
             "warning_groups": [{"severity": "warning", "title": "WARNING", "items": items}]}
    apply_compact_tooltip(model)
    return model


def test_tree_version_rule():
    assert pob_tree_predates_game({"PobTreeVersion": 5})
    assert not pob_tree_predates_game({"PobTreeVersion": 100})
    assert not pob_tree_predates_game({}, None, {"PobTreeVersion": True})


def test_own_attribute_shortfall_on_an_older_tree_is_a_warning_not_a_blocker():
    raw = {**CUR, **OLD_TREE}
    # With the glove on, PoB's Dexterity requirement is the glove's own 36: one shortfall, said once.
    cand = {**raw, "ReqDex": 36.0}
    equip = build_equipability({"level_req": 28, "req_dex": 36}, raw, cand)
    check = next(c for c in equip["checks"] if c["kind"] == "dexterity")
    assert check["status"] == "UNVERIFIED" and equip["status"] == "PARTIAL" and equip["blocking_reasons"] == []
    warnings, outcome = _outcome(raw, cand, equip)
    assert {w["code"]: w["severity"] for w in warnings} == {"EQUIP_REQUIREMENT_UNVERIFIED": "warning"}
    assert evaluate_guardrails([w["code"] for w in warnings], warnings=warnings) == []
    assert outcome.verdict != "NOT_VIABLE"
    model = _tooltip(outcome, warnings)
    assert not any(r["key"] == "cannot_equip" for r in model["impact_rows"])
    assert any(note.startswith("◐ Requires 36 Dexterity · Character has 31") and "1.0" in note for note in model["critical_notes"])
    section = next(s for s in model["more_info"]["sections"] if s["id"] == "equipability")
    assert section["title"] == "CHECK IN GAME"


def test_the_same_shortfall_on_the_current_tree_still_blocks():
    raw = {**CUR, "PobTreeVersion": 100.0}
    equip = build_equipability({"level_req": 28, "req_dex": 36}, raw, raw)
    assert equip["status"] == "NOT_EQUIPPABLE"
    _, outcome = _outcome(raw, raw, equip)
    assert outcome.verdict == "NOT_VIABLE"


def test_level_requirement_is_not_tree_derived_and_still_blocks_on_an_older_tree():
    raw = {**CUR, **OLD_TREE}
    equip = build_equipability({"level_req": 30, "req_dex": 36}, raw, raw)
    assert equip["status"] == "NOT_EQUIPPABLE"
    assert [c["status"] for c in equip["checks"] if c["kind"] in ("level", "dexterity")] == ["FAIL", "UNVERIFIED"]


def test_other_gear_or_gem_shortfall_after_swap():
    before = {**CUR, **OLD_TREE}
    after = {**before, "Int": 17.0}
    warnings = attribute_requirement_warnings(before, after)
    assert [(w["code"], w["severity"]) for w in warnings] == [("ATTRIBUTE_REQUIREMENT_UNVERIFIED", "warning")]
    assert warnings[0]["detail"].startswith("Requires 21 Intelligence — 17 with this item equipped")
    # On the current tree it is a lost requirement of OTHER gear or gems: the candidate itself can be worn.
    before, after = {**CUR, "PobTreeVersion": 100.0}, {**CUR, "PobTreeVersion": 100.0, "Int": 17.0}
    assert [w["code"] for w in attribute_requirement_warnings(before, after)] == ["ATTRIBUTE_REQUIREMENT_LOST"]
    equip = build_equipability({"level_req": 26}, before, after)
    warnings, outcome = _outcome(before, after, equip)
    assert outcome.verdict == "NOT_VIABLE"
    row = next(r for r in _tooltip(outcome, warnings)["impact_rows"] if r["key"] == "cannot_equip")
    assert row["label"] == "Breaks requirement"


def test_a_build_left_on_an_older_tree_stays_unverified_after_pob_ships_the_1_0_tree():
    # PoB has the 1.0 tree, but the build was not converted: its attributes are still from the old tree.
    raw = {**CUR, "PobTreeVersion": 100.0, "BuildTreeVersion": 5.0}
    equip = build_equipability({"level_req": 28, "req_dex": 36}, raw, {**raw, "ReqDex": 36.0})
    check = next(c for c in equip["checks"] if c["kind"] == "dexterity")
    assert check["status"] == "UNVERIFIED" and "convert it" in check["detail"]
    after = {**raw, "Int": 17.0}
    (warning,) = attribute_requirement_warnings(raw, after)
    assert warning["code"] == "ATTRIBUTE_REQUIREMENT_UNVERIFIED" and "convert it" in warning["detail"]
    # Converted build on PoB's 1.0 tree: a shortfall is real again.
    current = {**CUR, "PobTreeVersion": 100.0, "BuildTreeVersion": 100.0}
    assert build_equipability({"level_req": 28, "req_dex": 36}, current, current)["status"] == "NOT_EQUIPPABLE"


def test_passive_tree_description_for_diagnostics_and_overview():
    from exilelens.items.pob_tree import describe_passive_tree

    assert describe_passive_tree({}) == ("", "", "")
    value, status, detail = describe_passive_tree(OLD_TREE)
    assert value == "Build tree 0.5 · newest in PoB 0.5" and status == "warn" and "no PoE2 1.0 passive tree" in detail
    value, status, detail = describe_passive_tree({"PobTreeVersion": 100.0, "BuildTreeVersion": 5.0})
    assert status == "warn" and "Convert it" in detail
    assert describe_passive_tree({"PobTreeVersion": 100.0, "BuildTreeVersion": 100.0}) == ("Build tree 1.0 · newest in PoB 1.0", "ok", "")


def test_a_build_without_quest_rewards_is_named_from_act_two_on():
    # PoB 0.27.0 moved quest rewards from Config to the 1.0 tree and converts no saved build.
    from exilelens.items.pob_tree import describe_passive_tree

    current = {"PobTreeVersion": 100.0, "BuildTreeVersion": 100.0, "CharacterLevel": 90, "QuestRewardsMissing": 1}
    _value, status, detail = describe_passive_tree(current)
    assert status == "warn" and "no quest rewards" in detail and "select them there" in detail
    _value, status, detail = describe_passive_tree({**current, "BuildTreeVersion": 5.0})
    assert status == "warn" and "no quest rewards" in detail and "convert it to the 1.0 tree" in detail
    # Rewards present, a PoB without quest nodes (field absent), or a character still in Act 1: nothing to say.
    for changed in ({"QuestRewardsMissing": 0}, {"QuestRewardsMissing": None}, {"CharacterLevel": 12}):
        assert describe_passive_tree({**current, **changed})[1:] == ("ok", "")
