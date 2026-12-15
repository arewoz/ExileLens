"""Owner decisions of 2026-12-15 on resistance and mana scoring (synthetic PoB metric dicts, no PoB).

Sections
  1. chaos        - scored on its own axis only; `res_cap`, the resistance ceilings and the trade-off rule skip it
  2. repair       - a repaired elemental deficit scores in proportion, plus a smaller bonus for reaching the cap
  3. monotonicity - more resistance never lowers the result; an added loss never raises it
  4. mana         - NOT VIABLE below 95% coverage only; a smaller new shortfall is a warning
"""

from __future__ import annotations

import itertools
from typing import Any

import pytest

from exilelens.items.build_intel.thresholds import assess_thresholds
from exilelens.items.compact_tooltip import apply_compact_tooltip
from exilelens.items.consequences import build_warnings
from exilelens.items.mana_sustain import ManaState, coverage_text, mana_state
from exilelens.items.ranking import enrich_slot_comparison
from exilelens.items.resist_caps import analyze_resistances
from exilelens.items.value_profiles import PROFILE_WEIGHTS, ValueProfile, elemental_cap_signal
from tests.test_verdict_consistency_policy import (
    _LADDER,
    _comparison,
    _damage,
    _defence,
    _metrics,
    _outcome,
    _resist,
    _result,
)

pytestmark = pytest.mark.itemcheck


def _row(before: dict[str, float], changes: dict[str, float]) -> dict[str, Any]:
    return enrich_slot_comparison(_comparison("Amulet", before, changes))


def _signal(before: dict[str, float], changes: dict[str, float]) -> float:
    return elemental_cap_signal(analyze_resistances(before, {**before, **changes}))


def _fire(before: float, after: float) -> dict[str, Any]:
    return _outcome(_metrics(**_resist("Fire", before)), _resist("Fire", after))


# =========================================================================== 1. chaos


@pytest.mark.parametrize("before, after", [
    pytest.param(75.0, 60.0, id="cap-lost"),
    pytest.param(20.0, 19.0, id="deficit-worsened"),
    pytest.param(60.0, 75.0, id="cap-reached"),
    pytest.param(20.0, 50.0, id="deficit-improved"),
])
def test_chaos_is_scored_on_its_own_axis_only(before: float, after: float) -> None:
    parts = _row(_metrics(**_resist("Chaos", before)), _resist("Chaos", after))["value"]["contributions"]
    assert parts["res_cap"] == 0.0
    assert parts["chaos_res"] != 0.0 and (parts["chaos_res"] > 0) == (after > before)


def test_one_point_of_chaos_is_not_a_downgrade_and_weighs_less_than_thirty() -> None:
    before = _metrics()  # chaos 20
    loss, gain = _outcome(before, _resist("Chaos", 19.0)), _outcome(before, _resist("Chaos", 50.0))
    assert loss["verdict"] == "SIDEGRADE"
    assert 0 < 50.0 - loss["final_score"] < gain["final_score"] - 50.0


@pytest.mark.parametrize("fire", [50.0, 68.0, 75.0])
def test_chaos_does_not_change_what_an_elemental_resistance_scores(fire: float) -> None:
    before = _metrics(**_resist("Fire", 60.0), **_resist("Chaos", 70.0))
    alone = _signal(before, _resist("Fire", fire))
    assert alone != 0.0
    for chaos in (0.0, 69.0, 75.0):
        assert _signal(before, {**_resist("Fire", fire), **_resist("Chaos", chaos)}) == alone


_CHAOS_CAP_LOST = {**_resist("Chaos", 70.0), "ChaosMaximumHitTaken": 8_000.0}
_RING = {**_damage(1.27), **_defence(1.36)}


def _capped(**overrides: float) -> dict[str, float]:
    return _metrics(**{**_resist("Chaos", 75.0), **overrides})


def _codes(outcome: dict[str, Any]) -> list[str]:
    return [row["code"] for row in outcome["guardrails_applied"]]


@pytest.mark.parametrize("profile", list(ValueProfile))
def test_a_strong_ring_that_loses_only_the_chaos_cap_is_a_meaningful_upgrade(profile: ValueProfile) -> None:
    """The case behind the decision: +27% damage, +36% EHP, chaos 75 -> 70 read MINOR DOWNGRADE 47.0."""
    outcome = enrich_slot_comparison(_comparison("Ring 2", _capped(), {**_RING, **_CHAOS_CAP_LOST}), profile=profile)["evaluation_outcome"]
    assert _codes(outcome) == []
    assert outcome["item_impact"]["conflict"]["kind"] == "NONE"
    assert outcome["verdict"] == "MEANINGFUL_UPGRADE"
    assert outcome["final_score"] == outcome["raw_score"] > 75
    assert "chaos" not in outcome["verdict_reason"].lower()


def test_the_better_of_two_rings_that_lose_the_chaos_cap_does_not_get_the_lower_verdict() -> None:
    """Measured on one build: max hit +4.3% read SIDEGRADE 50.0, its weaker twin with +2.4% MINOR UPGRADE 53.9."""
    chaos = _resist("Chaos", 45.0)
    weaker = _outcome(_capped(), {**_damage(1.019), **_defence(1.012), "PhysicalMaximumHitTaken": 8_190.0, **chaos})
    better = _outcome(_capped(), {**_damage(1.021), **_defence(1.012), "PhysicalMaximumHitTaken": 8_345.0, **chaos})
    assert weaker["verdict"] == better["verdict"] == "MINOR_UPGRADE"
    assert better["final_score"] > weaker["final_score"]


@pytest.mark.parametrize("before, after", [
    pytest.param(75.0, 45.0, id="cap-lost"), pytest.param(40.0, 0.0, id="deeper-deficit"),
    pytest.param(40.0, 75.0, id="cap-reached"), pytest.param(0.0, 40.0, id="smaller-deficit"),
])
@pytest.mark.parametrize("other", [_damage(1.05), _damage(0.95), _defence(1.05), _defence(0.95)],
                         ids=["damage-up", "damage-down", "defence-up", "defence-down"])
def test_a_chaos_change_alone_is_no_side_of_a_trade_off(before: float, after: float, other: dict[str, float]) -> None:
    outcome = _outcome(_metrics(**_resist("Chaos", before)), {**other, **_resist("Chaos", after)})
    utility = outcome["item_impact"]["axes"]["UTILITY"]
    assert not utility["material_positive"] and not utility["material_negative"]
    assert outcome["item_impact"]["conflict"]["kind"] == "NONE"
    assert _codes(outcome) == []
    assert outcome["final_score"] == outcome["raw_score"]
    assert "chaos" not in outcome["verdict_reason"].lower()


def test_a_measured_loss_that_comes_with_the_chaos_loss_still_holds_the_upgrade() -> None:
    changes = {**_damage(1.3), **_defence(1.1), "ChaosMaximumHitTaken": 6_000.0, **_resist("Chaos", 60.0)}
    outcome = _outcome(_capped(), changes)
    assert (outcome["verdict"], outcome["final_score"]) == ("MINOR_UPGRADE", 59.0)
    assert "max hit -25.0%" in outcome["verdict_reason"] and "chaos" not in outcome["verdict_reason"].lower()


@pytest.mark.parametrize("chaos", [{}, _resist("Chaos", 60.0)], ids=["alone", "with-chaos"])
def test_an_elemental_loss_next_to_a_gain_is_still_held(chaos: dict[str, float]) -> None:
    """Cold 74 -> 66 has a ceiling of its own too, so the conflict is checked as well as the verdict."""
    outcome = _outcome(_capped(**_resist("Cold", 74.0)), {**_RING, **_resist("Cold", 66.0), **chaos})
    assert outcome["item_impact"]["conflict"]["kind"] == "MATERIAL"
    assert outcome["item_impact"]["conflict"]["negative_axes"] == ("UTILITY",)
    assert (outcome["verdict"], outcome["final_score"]) == ("MINOR_UPGRADE", 59.0)
    assert _codes(outcome) == ["RES_DEFICIT_WORSENED_MATERIAL"]
    assert "cold resistance" in outcome["verdict_reason"].lower()
    assert "chaos" not in outcome["verdict_reason"].lower()


@pytest.mark.parametrize("cold, codes", [(60.0, []), (72.0, ["RES_DEFICIT_WORSENED"])], ids=["chaos-only", "with-cold"])
def test_only_an_elemental_deficit_has_a_score_ceiling(cold: float, codes: list[str]) -> None:
    before = _metrics(**_resist("Cold", 60.0 if cold == 60.0 else 73.0))
    row = _row(before, {**_RING, **_resist("Cold", cold), **_resist("Chaos", 0.0)})
    assert "chaos_res" in [w["metric"] for w in row["warnings"] if w["code"] == "RES_DEFICIT_WORSENED"]
    outcome = row["evaluation_outcome"]
    assert _codes(outcome) == codes
    assert [g["metric"] for g in outcome["guardrails_applied"]] == ["cold_res"] * len(codes)
    assert (outcome["final_score"] == outcome["raw_score"]) is (not codes)


def test_a_lost_chaos_cap_costs_its_own_weight_and_nothing_else() -> None:
    plain, lost = _row(_capped(), _damage(1.02))["value"], _row(_capped(), {**_damage(1.02), **_resist("Chaos", 70.0)})["value"]
    assert lost["rating"] == lost["raw_rating"] < plain["rating"]
    moved = {key for key, value in lost["contributions"].items() if value != plain["contributions"][key]}
    assert moved == {"chaos_res"}


def test_a_lost_chaos_cap_is_still_shown_but_not_as_a_cap_that_limits_the_verdict() -> None:
    result = _result(_comparison("Ring 2", _capped(), {**_damage(1.02), **_CHAOS_CAP_LOST}))
    row, presentation = result["slot_comparisons"][0], result["presentation"]
    assert [w["metric"] for w in row["warnings"] if w["code"] == "RES_CAP_LOST"] == ["chaos_res"]
    assert row["build_comparison"]["product_verdict"] != "UNSAFE"
    assert [(p["code"], p["metric"], p["severity"]) for p in row["build_comparison"]["hard_problems"]] == [
        ("RES_CAP_LOST", "chaos_res", "SOFT")]
    assert [r["cap_state"] for r in presentation["rows"] if r["key"] == "chaos_res"] == ["CAP_LOST"]
    apply_compact_tooltip(presentation)
    assert "⚠ Breaks Chaos Resistance cap" in presentation["critical_notes"]
    assert "cap lost" not in row["evaluation_outcome"]["verdict_reason"]


def test_a_ring_that_loses_only_the_chaos_cap_is_not_listed_as_a_blocked_slot() -> None:
    before = _capped()
    result = _result(_comparison("Ring 1", before, {**_RING, **_CHAOS_CAP_LOST}), _comparison("Ring 2", before, _damage(0.9)))
    notes = {note["pob_slot"]: note for note in result["build_comparison"]["slot_notes"]}
    assert not notes["Ring 1"]["blocked"]
    assert result["best_slot"]["pob_slot"] == "Ring 1"


@pytest.mark.parametrize("chaos", [{}, _CHAOS_CAP_LOST], ids=["alone", "with-chaos"])
@pytest.mark.parametrize("element", ["Fire", "Cold", "Lightning"])
def test_a_lost_elemental_cap_keeps_its_ceiling(element: str, chaos: dict[str, float]) -> None:
    for max_hit, score, verdict in ((12_000.0, 52.9, "SIDEGRADE"), (11_000.0, 47.0, "MINOR_DOWNGRADE")):
        row = _row(_capped(), {**_RING, **_resist(element, 70.0), f"{element}MaximumHitTaken": max_hit, **chaos})
        outcome = row["evaluation_outcome"]
        assert _codes(outcome) == ["RES_CAP_LOST"]
        assert (outcome["verdict"], outcome["final_score"]) == (verdict, score)
        assert outcome["guardrails_applied"][0]["reason"] == f"{element} resistance cap lost."
        assert outcome["guardrails_applied"][0]["metric"] == f"{element.lower()}_res"


# =========================================================================== 2. repair


@pytest.mark.parametrize("before, after, score, verdict", [
    (60.0, 61.0, 50.6, "SIDEGRADE"),
    (60.0, 67.0, 54.4, "MINOR_UPGRADE"),
    (60.0, 74.0, 58.8, "MINOR_UPGRADE"),
    (60.0, 75.0, 61.5, "MEANINGFUL_UPGRADE"),
    (74.0, 75.0, 52.7, "SIDEGRADE"),
    (30.0, 60.0, 59.4, "MINOR_UPGRADE"),
])
def test_example_repairs(before: float, after: float, score: float, verdict: str) -> None:
    outcome = _fire(before, after)
    assert (outcome["final_score"], outcome["verdict"]) == (score, verdict)


def test_a_repair_is_proportional_and_reaching_the_cap_adds_only_a_smaller_bonus() -> None:
    before = _metrics(**_resist("Fire", 60.0))
    by_point = [_signal(before, _resist("Fire", 60.0 + points)) for points in range(16)]
    for points in range(15):
        assert by_point[points] == pytest.approx(points * by_point[1])
    bonus = by_point[15] - 15 * by_point[1]
    assert 0 < bonus < 14 * by_point[1]
    assert by_point[15] == pytest.approx(0.85)


def test_no_repair_is_worth_more_than_reaching_a_cap_used_to_be() -> None:
    before = _metrics(**_resist("Fire", 0.0), **_resist("Cold", 0.0), **_resist("Lightning", 0.0))
    everything = {**_resist("Fire", 75.0), **_resist("Cold", 75.0), **_resist("Lightning", 75.0)}
    assert _signal(before, everything) == pytest.approx(0.85)
    for profile in ValueProfile:
        row = enrich_slot_comparison(_comparison("Amulet", before, everything), profile=profile)
        assert row["value"]["contributions"]["res_cap"] <= 0.85 * PROFILE_WEIGHTS[profile].res_cap + 1e-9


def test_an_item_that_lowers_the_cap_repairs_nothing() -> None:
    before = _metrics(**_resist("Fire", 70.0))
    assert _signal(before, {"FireResistMax": 72.0}) == 0.0
    assert _signal(before, {"FireResistMax": 70.0}) == 0.0


def test_a_repair_and_a_loss_are_both_counted() -> None:
    before = _metrics(**_resist("Fire", 40.0), **_resist("Cold", 60.0))
    repair, loss = _resist("Fire", 55.0), _resist("Cold", 59.0)
    both = _signal(before, {**repair, **loss})
    assert _signal(before, loss) < both < _signal(before, repair)
    assert both == pytest.approx(_signal(before, repair) + _signal(before, loss))


# =========================================================================== 3. monotonicity


_OTHER_CHANGES: dict[str, dict[str, float]] = {
    "none": {}, "cold-1": _resist("Cold", 59.0), "cold-10": _resist("Cold", 50.0), "cold+6": _resist("Cold", 66.0),
    "lightning-cap-lost": _resist("Lightning", 70.0), "chaos-10": _resist("Chaos", 10.0),
    "movement": {"MovementSpeedMod": 1.31},
}


@pytest.mark.parametrize("element, other_id", [
    (element, other_id) for element in ("Fire", "Chaos") for other_id in sorted(_OTHER_CHANGES)
    if (element, other_id) != ("Chaos", "chaos-10")
])
def test_more_resistance_never_lowers_the_result(element: str, other_id: str) -> None:
    other = _OTHER_CHANGES[other_id]
    before = _metrics(**{**_resist("Cold", 60.0), **_resist(element, 40.0)})
    lowered = []
    for damage, defence, max_hit in itertools.product((0.8, 0.97, 1.0, 1.02, 1.1), (0.9, 0.97, 1.0, 1.02, 1.1), (8_000.0, 8_230.0)):
        changes = {**_damage(damage), **_defence(defence), **other, "PhysicalMaximumHitTaken": max_hit}
        # Every point around the steps (unchanged, 5-point materiality, the cap), coarser elsewhere.
        sweep = [_outcome(before, {**changes, **_resist(element, float(value))})
                 for value in (30, 34, 35, 36, 39, 40, 41, 44, 45, 46, 54, 55, 56, 65, 73, 74, 75, 76, 90)]
        for lower, higher in itertools.pairwise(sweep):
            if (higher["raw_score"] < lower["raw_score"]
                    or _LADDER.index(higher["verdict"]) < _LADDER.index(lower["verdict"])):
                lowered.append((damage, defence, max_hit, lower["verdict"], higher["verdict"]))
        repaired = [outcome["final_score"] for outcome in sweep[5:]]
        if repaired != sorted(repaired):
            lowered.append((damage, defence, max_hit, "published score", repaired))
    assert lowered == []


_LOSSES = {
    "damage": _damage(0.95), "defence": _defence(0.95), "max-hit": {"PhysicalMaximumHitTaken": 7_000.0},
    "recovery": {"LifeRegenRecovery": 20.0}, "chaos-mild": _resist("Chaos", 19.0), "chaos": _resist("Chaos", 5.0),
    "lightning-buffer": _resist("Lightning", 76.0), "lightning-cap": _resist("Lightning", 70.0),
    "cold-mild": _resist("Cold", 59.0), "cold": _resist("Cold", 45.0),
    "mana-short": {"ManaPerSecondCost": 52.0}, "mana": {"ManaPerSecondCost": 60.0},
}


@pytest.mark.parametrize("loss_id", sorted(_LOSSES))
def test_a_loss_never_raises_the_result_of_an_item_that_repairs_a_resistance(loss_id: str) -> None:
    loss = _LOSSES[loss_id]
    before = _metrics(**_resist("Fire", 40.0), **_resist("Cold", 60.0))
    raised = []
    for fire, damage, defence in itertools.product((41.0, 44.0, 45.0, 55.0, 74.0, 75.0), (0.95, 1.0, 1.02, 1.1), (0.95, 1.0, 1.02, 1.1)):
        changes = {**_resist("Fire", fire), **(_damage(damage) if damage != 1.0 else {}), **(_defence(defence) if defence != 1.0 else {})}
        if set(changes) & set(loss):
            continue
        plain, worse = _outcome(before, changes), _outcome(before, {**changes, **loss})
        if (worse["raw_score"] > plain["raw_score"]
                or _LADDER.index(worse["verdict"]) > _LADDER.index(plain["verdict"])):
            raised.append((fire, damage, defence, plain["verdict"], worse["verdict"]))
    assert raised == []


@pytest.mark.parametrize("extra", [{}, _resist("Lightning", 70.0)], ids=["chaos-cap", "chaos-cap-after-lightning-cap"])
def test_losing_the_chaos_cap_never_raises_the_result(extra: dict[str, float]) -> None:
    before = _capped(**_resist("Fire", 60.0))
    raised = []
    for fire, damage, defence in itertools.product((55.0, 60.0, 65.0, 75.0), (0.9, 0.97, 1.0, 1.02, 1.1, 1.3), (0.9, 0.97, 1.0, 1.02, 1.1)):
        changes = {**_resist("Fire", fire), **_damage(damage), **_defence(defence), **extra}
        ladder = [_outcome(before, {**changes, **_resist("Chaos", chaos)}) for chaos in (75.0, 74.0, 70.0, 45.0)]
        for plain, worse in itertools.pairwise(ladder):
            if (worse["raw_score"] > plain["raw_score"]
                    or _LADDER.index(worse["verdict"]) > _LADDER.index(plain["verdict"])):
                raised.append((fire, damage, defence, plain["verdict"], worse["verdict"]))
    assert raised == []


def test_a_repair_that_costs_something_names_the_trade_off_and_keeps_its_score() -> None:
    before = _metrics(**_resist("Fire", 45.0))
    outcome = _outcome(before, {**_damage(0.97), **_resist("Fire", 75.0)})
    assert outcome["verdict"] == "MINOR_UPGRADE"
    assert outcome["final_score"] == outcome["raw_score"]
    assert "Trade-off: offense -3.0%" in outcome["verdict_reason"]


# =========================================================================== 4. mana


@pytest.mark.parametrize("cost, regen, state", [
    (100.0, 100.0, ManaState.SUSTAINED),
    (100.0, 99.99, ManaState.SUSTAINED),  # rounding
    (100.0, 99.9, ManaState.SHORT),
    (100.0, 95.0, ManaState.SHORT),  # exactly 95% is still usable
    (33.3, 33.3 * 0.95, ManaState.SHORT),  # ... whatever the float says
    (100.0, 94.99, ManaState.FAILING),
    (100.0, 0.0, ManaState.FAILING),
    (0.0, 0.0, ManaState.SUSTAINED),
    (0.0, -5.0, ManaState.SUSTAINED),  # a free skill cannot run out
])
def test_the_mana_rule(cost: float, regen: float, state: ManaState) -> None:
    assert mana_state(cost, regen) is state


def _mana_codes(before: tuple[float, float], after: tuple[float, float]) -> tuple[set[str], set[str]]:
    """Codes of the two consumers of the rule: (warnings, threshold events)."""
    raw_before = _metrics(ManaPerSecondCost=before[0], ManaRegenRecovery=before[1])
    raw_after = {**raw_before, "ManaPerSecondCost": after[0], "ManaRegenRecovery": after[1]}
    row = _row(raw_before, raw_after)
    resist, metrics = row["resist_caps"], row["metric_profile"]
    warnings = {w["code"] for w in build_warnings(metrics, resist, raw_before, raw_after) if w["metric"] == "mana_sustain"}
    events = {e.code for e in assess_thresholds(metrics, resist, raw_before, raw_after) if e.metric == "mana_sustain"}
    return warnings, events


_LOST = ({"RESOURCE_FAILURE"}, {"RESOURCE_SUSTAIN_LOST"})
_SHORT: tuple[set[str], set[str]] = ({"MANA_SHORTFALL"}, set())
_RESTORED: tuple[set[str], set[str]] = (set(), {"RESOURCE_SUSTAIN_REACHED"})
_NOTHING: tuple[set[str], set[str]] = (set(), set())


@pytest.mark.parametrize("before, after, expected", [
    pytest.param((50.0, 60.0), (100.0, 94.0), _LOST, id="sustained-to-failing"),
    pytest.param((50.0, 60.0), (100.0, 95.0), _SHORT, id="sustained-to-exactly-95"),
    pytest.param((50.0, 60.0), (100.0, 99.0), _SHORT, id="sustained-to-99"),
    pytest.param((100.0, 96.0), (100.0, 94.0), _LOST, id="short-but-usable-to-failing"),
    pytest.param((100.0, 98.0), (100.0, 96.0), _NOTHING, id="already-short"),
    pytest.param((100.0, 90.0), (100.0, 40.0), _NOTHING, id="already-failing"),
    pytest.param((100.0, 90.0), (100.0, 96.0), _RESTORED, id="failing-to-usable"),
    pytest.param((100.0, 90.0), (0.0, 0.0), _RESTORED, id="failing-to-free"),
    pytest.param((0.0, 0.0), (0.0, -5.0), _NOTHING, id="free-skill"),
])
def test_warnings_and_thresholds_apply_one_mana_rule(
    before: tuple[float, float], after: tuple[float, float], expected: tuple[set[str], set[str]],
) -> None:
    assert _mana_codes(before, after) == expected


def test_a_small_new_shortfall_is_shown_beside_an_unchanged_verdict() -> None:
    before = _metrics()  # cost 50.0, regeneration 50.5
    plain = _outcome(before, _damage(1.12))
    result = _result(_comparison("Amulet", before, {**_damage(1.12), "ManaPerSecondCost": 51.0}))
    outcome = result["recommendation"]["evaluation_outcome"]
    assert plain["verdict"] == "MEANINGFUL_UPGRADE"
    assert (outcome["verdict"], outcome["final_score"]) == (plain["verdict"], plain["final_score"])
    text = "Mana regeneration covers only 99.0% of the main skill's cost"
    warnings = [item["text"] for group in result["presentation"]["warning_groups"] for item in group["items"]]
    assert text in warnings
    apply_compact_tooltip(result["presentation"])
    assert f"⚠ {text}" in result["presentation"]["critical_notes"]


def test_a_failing_skill_is_not_viable_and_says_why() -> None:
    outcome = _outcome(_metrics(), {**_damage(1.12), "ManaPerSecondCost": 54.0})
    assert outcome["verdict"] == "NOT_VIABLE"
    assert "95%" in outcome["verdict_reason"]


def test_a_shortfall_never_reads_as_full_coverage() -> None:
    assert coverage_text(0.9999) == "99.9%"
    assert coverage_text(0.98) == "98.0%"
