"""Item Check says one thing everywhere: headline, recommended slot, profile row, badges and titles agree.

Synthetic PoB metric dicts through the production scoring pipeline (no PoB).

Sections
  1. best slot      - a loss priced into the score (soft warning, lost cap) never outranks the verdict; hard gates do
  2. trade-off cap  - a guardrail never switches the material trade-off off; adding a loss never raises a verdict
  3. profiles       - each profile is scored from the whole comparison, so NOT VIABLE reaches all of them
  4. labels         - a downgrade is not a "build repair" and its reasons are titled as a downgrade
  5. Build Value    - the tag is the published score, and NOT VIABLE has none
"""

from __future__ import annotations

import itertools
from typing import Any

import pytest

from exilelens.items.decision import build_decision_summary
from exilelens.items.equipability import build_equipability
from exilelens.items.intelligence import enrich_fast_result
from exilelens.items.multi_profile import score_all_profiles
from exilelens.items.presentation_copy import should_show_why_not_section, why_section_title
from exilelens.items.ranking import enrich_slot_comparison, rank_slot_comparisons

pytestmark = pytest.mark.itemcheck

# Worst first.
_LADDER = (
    "NOT_VIABLE", "MEANINGFUL_DOWNGRADE", "MINOR_DOWNGRADE", "SIDEGRADE", "MINOR_UPGRADE", "MEANINGFUL_UPGRADE",
)


def _metrics(**overrides: float) -> dict[str, float]:
    values = {
        "CombinedDPS": 100_000.0, "TotalDPS": 100_000.0, "TotalEHP": 20_000.0,
        "Life": 3_000.0, "EnergyShield": 0.0, "Mana": 500.0, "LifeRegenRecovery": 60.0,
        "PhysicalMaximumHitTaken": 8_000.0, "FireMaximumHitTaken": 12_000.0, "ColdMaximumHitTaken": 12_000.0,
        "LightningMaximumHitTaken": 12_000.0, "ChaosMaximumHitTaken": 9_000.0,
        "MovementSpeedMod": 1.25, "CharacterLevel": 60.0, "Str": 100.0, "Dex": 100.0, "Int": 100.0,
        "ManaPerSecondCost": 50.0, "ManaRegenRecovery": 50.5,
    }
    for element, uncapped in (("Fire", 80.0), ("Cold", 80.0), ("Lightning", 80.0), ("Chaos", 20.0)):
        values.update(_resist(element, uncapped))
    values.update(overrides)
    return values


def _resist(element: str, uncapped: float) -> dict[str, float]:
    return {
        f"{element}Resist": min(uncapped, 75.0), f"{element}ResistMax": 75.0,
        f"{element}ResistTotal": uncapped, f"{element}ResistOverCap": max(0.0, uncapped - 75.0),
    }


def _damage(factor: float) -> dict[str, float]:
    return {"CombinedDPS": 100_000.0 * factor, "TotalDPS": 100_000.0 * factor}


def _defence(factor: float) -> dict[str, float]:
    return {"TotalEHP": 20_000.0 * factor, "Life": 3_000.0 * factor}


def _comparison(slot: str, before: dict[str, float], changes: dict[str, float], **extra: Any) -> dict[str, Any]:
    return {
        "product_slot": slot.upper().replace(" ", "_"), "pob_slot": slot,
        "baseline": {"metrics": before}, "candidate": {"metrics": {**before, **changes}},
        "restore": {"pass": True, "status": "OK"},
        "baseline_primary_metric": {}, "candidate_primary_metric": {},
        "baseline_item": {"name": f"Old {slot}", "display_name": f"Old {slot}"},
        **extra,
    }


def _outcome(before: dict[str, float], changes: dict[str, float]) -> dict[str, Any]:
    return enrich_slot_comparison(_comparison("Amulet", before, changes))["evaluation_outcome"]


def _result(*comparisons: dict[str, Any]) -> dict[str, Any]:
    """The payload the surfaces get, built the way `evaluation.py` builds it."""
    ranking = rank_slot_comparisons(list(comparisons))
    return enrich_fast_result({
        "slot_comparisons": ranking["slot_comparisons"], "recommendation": ranking["recommendation"],
        "primary_metric": {"pob_field": "CombinedDPS", "confidence": "high"}, "value_profile": "BALANCED",
        "metadata": {"name": "Candidate", "base_type": "Base", "rarity": "RARE"},
        "pob_parse": {"item": {"type": "Ring"}}, "raw_input": {"raw_text": ""},
    }, popup_density="STANDARD")


def _too_high_level(slot: str, before: dict[str, float], changes: dict[str, float]) -> dict[str, Any]:
    item = {"level_req": 75, "req_str": 0, "req_dex": 0, "req_int": 0}
    return _comparison(slot, before, changes, equipability=build_equipability(item, before, {**before, **changes}))


# =========================================================================== 1. best slot


@pytest.mark.parametrize("deficit", [
    pytest.param(_resist("Chaos", 19.0), id="chaos-20-to-19"),
    pytest.param(_resist("Fire", 73.0), id="fire-74-to-73"),
])
def test_a_soft_resistance_warning_does_not_hand_the_slot_to_a_downgrade(deficit: dict[str, float]) -> None:
    before = _metrics(**_resist("Fire", 74.0))
    result = _result(
        _comparison("Ring 1", before, {**_damage(1.2), **deficit}),
        _comparison("Ring 2", before, _damage(0.8)),
    )
    codes = {row["code"] for row in result["recommendation"]["warnings"]}
    assert "RES_DEFICIT_WORSENED" in codes
    assert result["best_slot"]["pob_slot"] == "Ring 1"
    assert result["presentation"]["verdict"] == "MEANINGFUL_UPGRADE"


def test_slots_held_at_the_same_ceiling_are_separated_by_what_they_lose() -> None:
    """Ring 2 has the larger plain damage/EHP sum, but pays for it with a resistance: it must not win the tie."""
    before = _metrics(**_resist("Fire", 60.0))
    trade_off = {**_defence(1.3), "LifeRegenRecovery": 20.0}
    ranking = rank_slot_comparisons([
        _comparison("Ring 1", before, {**_damage(1.30), **trade_off}),
        _comparison("Ring 2", before, {**_damage(1.31), **trade_off, **_resist("Fire", 55.0)}),
    ])
    rows = {row["pob_slot"]: row["evaluation_outcome"] for row in ranking["slot_comparisons"]}
    assert rows["Ring 1"]["final_score"] == rows["Ring 2"]["final_score"] == 59.0
    assert ranking["recommendation"]["pob_slot"] == "Ring 1"


def test_a_lost_cap_does_not_hand_the_slot_to_an_item_that_cannot_be_used() -> None:
    before = _metrics()
    result = _result(
        _comparison("Ring 1", before, {**_damage(1.3), **_resist("Lightning", 60.0)}),
        _too_high_level("Ring 2", before, _damage(1.3)),
    )
    verdicts = {row["pob_slot"]: row["evaluation_outcome"]["verdict"] for row in result["slot_comparisons"]}
    assert verdicts == {"Ring 1": "SIDEGRADE", "Ring 2": "NOT_VIABLE"}
    assert "RES_CAP_LOST" in {row["code"] for row in result["recommendation"]["warnings"]}
    assert result["best_slot"]["pob_slot"] == "Ring 1"
    assert result["presentation"]["verdict"] == "SIDEGRADE"
    assert {row["best_slot"] for row in result["multi_profile"]["profiles"].values()} == {"Ring 1"}


@pytest.mark.parametrize("no_cap_loss, best", [
    # Ring 2 scored higher before the trade-off cap, although Ring 1 has the larger plain damage/EHP sum.
    pytest.param({**_damage(1.08), **_defence(0.96)}, "Ring 2", id="cap-loser-scored-lower"),
    pytest.param({**_damage(1.04), **_defence(0.94)}, "Ring 1", id="cap-loser-scored-higher"),
])
def test_a_lost_cap_decides_a_tie_only_through_the_pre_ceiling_score(no_cap_loss: dict[str, float], best: str) -> None:
    before = _metrics()
    ranking = rank_slot_comparisons([
        _comparison("Ring 1", before, {**_damage(1.1), **_defence(0.96), **_resist("Lightning", 74.0)}),
        _comparison("Ring 2", before, no_cap_loss),
    ])
    outcomes = [row["evaluation_outcome"] for row in ranking["slot_comparisons"]]
    assert [(row["verdict"], row["final_score"]) for row in outcomes] == [("SIDEGRADE", 50.0)] * 2
    assert ranking["recommendation"]["pob_slot"] == best


@pytest.mark.parametrize("gate", [
    pytest.param({"restore": {"pass": False, "status": "FAILED"}}, id="failed-restore"),
    pytest.param({"changes": {"ManaPerSecondCost": 60.0}}, id="mana-not-sustained"),
])
def test_hard_gates_still_outrank_the_verdict(gate: dict[str, Any]) -> None:
    before = _metrics()
    gated = _comparison("Ring 1", before, {**_damage(1.3), **gate.get("changes", {})})
    if "restore" in gate:
        gated["restore"] = gate["restore"]
    ranking = rank_slot_comparisons([gated, _comparison("Ring 2", before, {})])
    assert ranking["recommendation"]["pob_slot"] == "Ring 2"


# =========================================================================== 2. trade-off cap


def test_a_non_binding_warning_does_not_lift_the_trade_off_cap() -> None:
    before = _metrics(**_resist("Fire", 74.0))
    trade_off = {**_damage(1.2), **_defence(0.96)}
    plain = _outcome(before, trade_off)
    worse = _outcome(before, {**trade_off, **_resist("Fire", 73.0)})
    assert [row["binding"] for row in worse["guardrails_applied"]] == [False]
    assert (plain["verdict"], plain["final_score"]) == ("MINOR_UPGRADE", 59.0)
    assert (worse["verdict"], worse["final_score"]) == ("MINOR_UPGRADE", 59.0)
    assert worse["verdict_reason"].startswith("Meaningful trade-off")


def test_a_binding_but_milder_ceiling_does_not_lift_the_trade_off_cap() -> None:
    """The mild-deficit ceiling (72) still allows MEANINGFUL UPGRADE, so it cannot stand in for the trade-off cap."""
    before = _metrics(**_resist("Fire", 74.0))
    trade_off = {**_damage(1.3), **_defence(1.3), "LifeRegenRecovery": 20.0}
    plain = _outcome(before, trade_off)
    worse = _outcome(before, {**trade_off, **_resist("Fire", 73.0)})
    assert plain["verdict"] == "MINOR_UPGRADE"
    assert [row["binding"] for row in worse["guardrails_applied"]] == [True]
    assert worse["verdict"] == "MINOR_UPGRADE"


def test_a_binding_ceiling_at_least_as_strict_keeps_its_own_reason() -> None:
    outcome = _outcome(_metrics(), {**_damage(1.3), **_defence(0.96), **_resist("Lightning", 60.0)})
    assert outcome["verdict"] == "SIDEGRADE"
    assert "Lightning resistance cap lost" in outcome["verdict_reason"]


_LOSSES = {
    "damage": _damage(0.95), "damage-large": _damage(0.8),
    "defence-small": _defence(0.98), "defence": _defence(0.95), "defence-large": _defence(0.85),
    "max-hit": {"PhysicalMaximumHitTaken": 7_000.0},
    "recovery": {"LifeRegenRecovery": 20.0},
    "movement": {"MovementSpeedMod": 1.10},
    "chaos-mild": _resist("Chaos", 19.0), "chaos": _resist("Chaos", 5.0),
    "cold-buffer": _resist("Cold", 76.0), "cold-cap": _resist("Cold", 70.0),
    "fire-mild": _resist("Fire", 73.0), "fire": _resist("Fire", 60.0),
    "mana": {"ManaPerSecondCost": 60.0},
}
_DAMAGE_GRID = (0.8, 0.95, 0.98, 1.0, 1.02, 1.05, 1.1, 1.2, 1.4)
_DEFENCE_GRID = (0.85, 0.95, 0.98, 1.0, 1.02, 1.05, 1.1, 1.3)


@pytest.mark.parametrize("loss_id", sorted(_LOSSES))
def test_adding_a_loss_never_raises_the_verdict(loss_id: str) -> None:
    """A candidate that leaves one axis alone is compared with the same candidate that also loses on that axis."""
    loss = _LOSSES[loss_id]
    before = _metrics(**_resist("Fire", 74.0))
    others = ({}, _resist("Chaos", 18.0), _resist("Fire", 72.0), {"MovementSpeedMod": 1.10}, {"MovementSpeedMod": 1.45})
    raised, checked = [], 0
    for damage, defence, other in itertools.product(_DAMAGE_GRID, _DEFENCE_GRID, others):
        changes = {
            **(_damage(damage) if damage != 1.0 else {}), **(_defence(defence) if defence != 1.0 else {}), **other,
        }
        if set(changes) & set(loss):
            continue
        checked += 1
        plain, worse = _outcome(before, changes), _outcome(before, {**changes, **loss})
        if _LADDER.index(worse["verdict"]) > _LADDER.index(plain["verdict"]):
            raised.append((damage, defence, other, plain["verdict"], worse["verdict"]))
    assert checked >= 40
    assert raised == []


# =========================================================================== 3. profiles


def test_an_item_that_cannot_be_equipped_is_not_viable_in_every_profile() -> None:
    result = _result(_too_high_level("Helmet", _metrics(), _damage(1.3)))
    assert result["presentation"]["verdict"] == "NOT_VIABLE"
    profiles = result["multi_profile"]["profiles"]
    assert {name: row["verdict"] for name, row in profiles.items()} == dict.fromkeys(
        ("BALANCED", "MAPPING", "BOSSING", "DEFENSIVE"), "NOT_VIABLE")


@pytest.mark.parametrize("extra, verdict", [
    ({"main_skill_diagnostic": {"code": "MAIN_SKILL_NO_OFFENSE", "summary": "No damage for the main skill"}}, "UNCERTAIN"),
    ({"stonefist_baseline_note": "The equipped gloves are not exact"}, "UNCERTAIN"),
    ({"ailment_breakdown": {"hit_ailment_conflict": True, "ailment": "POISON"}}, "UNCERTAIN"),
    ({"unmodeled_item_transform": {"slot": "Gloves", "node": "Way of the Stonefist"}}, "UNSUPPORTED"),
])
def test_a_profile_never_claims_more_than_the_headline_evidence_allows(extra: dict[str, Any], verdict: str) -> None:
    row = enrich_slot_comparison(_comparison("Gloves", _metrics(), _damage(1.3), **extra))
    assert row["evaluation_outcome"]["verdict"] == verdict
    profiles = score_all_profiles([row])["profiles"]
    assert {info["verdict"] for info in profiles.values()} == {verdict}


@pytest.mark.parametrize("slots", [("Ring 1",), ("Ring 1", "Ring 2")])
def test_the_balanced_profile_is_the_balanced_headline(slots: tuple[str, ...]) -> None:
    before = _metrics()
    changes = (_damage(1.1), {**_defence(1.1), **_resist("Chaos", 40.0)})
    result = _result(*(_comparison(slot, before, change) for slot, change in zip(slots, changes)))
    headline, balanced = result["recommendation"], result["multi_profile"]["profiles"]["BALANCED"]
    assert balanced["best_slot"] == headline["pob_slot"]
    assert balanced["verdict"] == headline["evaluation_outcome"]["verdict"]
    for key in ("rating", "score_delta", "band"):
        assert balanced[key] == headline["value"][key]


# =========================================================================== 4. labels


def _small_repair_large_loss(**extra: float) -> dict[str, Any]:
    before = _metrics(**_resist("Fire", 60.0))
    return _comparison("Amulet", before, {**_damage(0.6), **_resist("Fire", 61.0), **extra})


@pytest.mark.parametrize("extra, verdict, headline, title", [
    ({}, "MEANINGFUL_DOWNGRADE", "Meaningful downgrade", "WHY IT'S A DOWNGRADE"),
    ({"ReqStr": 150.0, "Str": 90.0}, "NOT_VIABLE", "Not viable", "WHY IT'S NOT VIABLE"),
])
def test_one_improved_resistance_does_not_make_a_worse_item_a_build_repair(
    extra: dict[str, float], verdict: str, headline: str, title: str,
) -> None:
    result = _result(_small_repair_large_loss(**extra))
    decision, presentation = result["decision"], result["presentation"]
    assert presentation["verdict"] == verdict
    assert (decision["build_repair"], decision["headline"]) == (False, headline)
    assert "BUILD REPAIR" not in [badge["label"] for badge in presentation["badges"]]
    assert presentation["why_section_title"] == title


def test_a_usable_item_that_repairs_a_resistance_is_still_a_build_repair() -> None:
    before = _metrics(**_resist("Fire", 60.0))
    row = enrich_slot_comparison(_comparison("Amulet", before, _resist("Fire", 75.0)))
    assert build_decision_summary(row).build_repair is True
    assert why_section_title("MEANINGFUL_UPGRADE", {"build_repair": True}, {}) == "WHY THIS HELPS"


@pytest.mark.parametrize("verdict, title", [
    ("MEANINGFUL_UPGRADE", "WHY IT'S AN UPGRADE"), ("MINOR_UPGRADE", "WHY IT'S AN UPGRADE"),
    ("SIDEGRADE", "WHY NOT UPGRADE?"),
    ("MINOR_DOWNGRADE", "WHY IT'S A DOWNGRADE"), ("MEANINGFUL_DOWNGRADE", "WHY IT'S A DOWNGRADE"),
    ("NOT_VIABLE", "WHY IT'S NOT VIABLE"),
    # Payloads stored before outcomes existed still carry the ranking names.
    ("STRONG_UPGRADE", "WHY IT'S AN UPGRADE"), ("STRONG_DOWNGRADE", "WHY IT'S A DOWNGRADE"),
])
def test_the_reason_title_follows_the_public_verdict(verdict: str, title: str) -> None:
    assert why_section_title(verdict, {}, {}) == title


def test_an_upgrade_has_no_why_not_section() -> None:
    reasons = [{"explanation": "Current item protects meaningful EHP"}]
    assert should_show_why_not_section("MEANINGFUL_UPGRADE", {}, {}, reasons) is False
    assert should_show_why_not_section("MEANINGFUL_DOWNGRADE", {}, {}, reasons) is True


# =========================================================================== 5. Build Value


def test_a_not_viable_item_has_no_build_value_tag() -> None:
    result = _result(_comparison("Helmet", _metrics(), {**_damage(1.3), "ManaPerSecondCost": 60.0}))
    assert result["presentation"]["verdict"] == "NOT_VIABLE"
    assert result["presentation"]["recommendation_tag"] == ""


def test_the_build_value_tag_is_the_published_score() -> None:
    result = _result(_comparison("Amulet", _metrics(), {**_damage(1.2), **_defence(0.96)}))
    outcome = result["recommendation"]["evaluation_outcome"]
    assert outcome["raw_score"] > outcome["final_score"] == 59.0
    assert result["presentation"]["recommendation_tag"] == "Build Value +9.0"
