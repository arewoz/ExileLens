"""A jewel socket whose candidate frame lost passives of the build gets a note, not a verdict (no PoB).

Split Personality keeps the passives from a second class start connected; with another jewel in its socket PoB
unallocates them (88 of 155 on core04_stage_context). The row's numbers then measure that loss, so the row carries no
score, no deltas and is never the best socket. The real-PoB side is tests/integration/test_jewel_restore_remediation.py.
"""

from __future__ import annotations

from typing import Any

import pytest

from exilelens.items.best_slot import select_best_comparison
from exilelens.items.build_intel.engine import compare_slot
from exilelens.items.intelligence import enrich_fast_result
from exilelens.items.multi_profile import score_all_profiles
from exilelens.items.passive_loss import CODE, note, unallocated_passives
from exilelens.items.ranking import rank_slot_comparisons

pytestmark = pytest.mark.itemcheck

TREE = list(range(1, 156))
HALF_TREE = TREE[:67]


def _metrics(factor: float = 1.0) -> dict[str, float]:
    values = {
        "CombinedDPS": 100_000.0 * factor, "TotalDPS": 100_000.0 * factor, "TotalEHP": 20_000.0 * factor,
        "Life": 3_000.0 * factor, "EnergyShield": 0.0, "Mana": 500.0, "MovementSpeedMod": 1.25,
        "PhysicalMaximumHitTaken": 8_000.0, "FireMaximumHitTaken": 12_000.0, "ColdMaximumHitTaken": 12_000.0,
        "LightningMaximumHitTaken": 12_000.0, "ChaosMaximumHitTaken": 9_000.0, "CharacterLevel": 90.0,
    }
    for element, value in (("Fire", 75.0), ("Cold", 75.0), ("Lightning", 75.0), ("Chaos", 20.0)):
        values.update({f"{element}Resist": value, f"{element}ResistMax": 75.0, f"{element}ResistTotal": value,
                       f"{element}ResistOverCap": 0.0})
    return values


def _row(slot: str, factor: float, *, tree_after: list[int], jewel: str = "Split Personality") -> dict[str, Any]:
    """One jewel-socket comparison, built the way `evaluation.py` builds it."""
    baseline = {"metrics": _metrics(), "fingerprint": {"tree_nodes": TREE}}
    candidate = {"metrics": _metrics(factor), "fingerprint": {"tree_nodes": tree_after}}
    row = {
        "product_slot": "JEWEL", "pob_slot": slot, "baseline": baseline, "candidate": candidate,
        "restore": {"pass": True, "status": "OK"}, "baseline_primary_metric": {}, "candidate_primary_metric": {},
        "baseline_item": {"name": jewel, "display_name": jewel},
    }
    lost = unallocated_passives(slot, baseline, candidate)
    if lost is not None:
        row["unallocated_passives"] = lost
    return row


def _result(*rows: dict[str, Any]) -> dict[str, Any]:
    ranking = rank_slot_comparisons(list(rows))
    return enrich_fast_result({
        "slot_comparisons": ranking["slot_comparisons"], "recommendation": ranking["recommendation"],
        "primary_metric": {"pob_field": "CombinedDPS", "confidence": "high"}, "value_profile": "BALANCED",
        "metadata": {"name": "Spirit Shard", "base_type": "Ruby", "rarity": "RARE"},
        "pob_parse": {"item": {"type": "Jewel"}}, "raw_input": {"raw_text": ""},
    }, popup_density="STANDARD")


def _by_slot(result: dict[str, Any], slot: str) -> dict[str, Any]:
    return next(row for row in result["slot_comparisons"] if row["pob_slot"] == slot)


# --------------------------------------------------------------------------- detection


def test_lost_passives_are_counted_from_the_candidate_tree() -> None:
    baseline = {"fingerprint": {"tree_nodes": TREE}}
    assert unallocated_passives("Jewel 54127", baseline, {"fingerprint": {"tree_nodes": HALF_TREE}}) == {
        "code": CODE, "count": 88,
    }


@pytest.mark.parametrize(("slot", "after"), [
    pytest.param("Jewel 54127", TREE, id="same-tree"),
    pytest.param("Jewel 54127", [*TREE, 999], id="only-gained"),
    pytest.param("Jewel 54127", None, id="no-candidate-tree"),
    pytest.param("Amulet", HALF_TREE, id="not-a-jewel-socket"),
])
def test_no_note_without_evidence_of_lost_passives(slot: str, after: list[int] | None) -> None:
    candidate = {"fingerprint": {"tree_nodes": after}} if after is not None else {"fingerprint": {}}
    assert unallocated_passives(slot, {"fingerprint": {"tree_nodes": TREE}}, candidate) is None


def test_the_note_names_the_jewel_and_the_count() -> None:
    text = note({"code": CODE, "count": 88}, "Split Personality")
    assert text.startswith("Split Personality holds 88 allocated passives; ")
    assert "not compared" in text
    assert "holds 1 allocated passive; " in note({"code": CODE, "count": 1}, "Voices")


# --------------------------------------------------------------------------- the row


def test_a_row_that_lost_passives_has_a_note_and_no_score() -> None:
    result = _result(_row("Jewel 54127", 0.7, tree_after=HALF_TREE), _row("Jewel 100", 1.02, tree_after=TREE, jewel="Ruby"))
    noted = _by_slot(result, "Jewel 54127")["evaluation_outcome"]
    assert noted["verdict"] == "UNSUPPORTED"
    assert noted["final_score"] is None
    assert noted["primary_deltas"] == [] and noted["all_deltas"] == []
    assert noted["critical_tradeoffs"] == [] and noted["resistances"] == []
    assert [reason["code"] for reason in noted["evaluation_quality_reasons"]] == [CODE]
    assert "Split Personality holds 88 allocated passives" in noted["evaluation_quality_reasons"][0]["detail"]
    assert noted["verdict_reason"].startswith("Not compared: ")
    assert _by_slot(result, "Jewel 54127")["verdict"] == "UNSUPPORTED"
    assert _by_slot(result, "Jewel 100")["evaluation_outcome"]["final_score"] is not None


@pytest.mark.parametrize("factor", [0.7, 1.5], ids=["measured-as-loss", "measured-as-gain"])
def test_a_noted_row_is_never_the_best_socket(factor: float) -> None:
    """Whatever its numbers say, the noted row ranks below every compared socket, a downgrade included."""
    noted = _row("Jewel 54127", factor, tree_after=HALF_TREE)
    worse = _row("Jewel 100", 0.9, tree_after=TREE, jewel="Ruby")
    result = _result(noted, worse)
    assert result["recommendation"]["pob_slot"] == "Jewel 100"
    assert [row["pob_slot"] for row in result["slot_comparisons"]] == ["Jewel 100", "Jewel 54127"]
    assert select_best_comparison(result["slot_comparisons"])["pob_slot"] == "Jewel 100"
    profiles = score_all_profiles(result["slot_comparisons"])
    assert {entry["best_slot"] for entry in profiles["profiles"].values()} == {"Jewel 100"}


def test_the_same_split_personality_keeps_its_ordinary_verdict() -> None:
    """A candidate that opens the same start keeps every passive: no note, an ordinary comparison."""
    result = _result(_row("Jewel 54127", 1.0, tree_after=TREE))
    row = _by_slot(result, "Jewel 54127")
    assert "unallocated_passives" not in row
    assert row["evaluation_outcome"]["verdict"] != "UNSUPPORTED"
    assert row["evaluation_outcome"]["final_score"] is not None


def test_when_only_the_noted_socket_exists_the_answer_is_the_note() -> None:
    result = _result(_row("Jewel 54127", 0.7, tree_after=HALF_TREE))
    assert result["recommendation"]["evaluation_outcome"]["verdict"] == "UNSUPPORTED"
    presentation = result["presentation"]
    assert presentation["verdict"] == "UNSUPPORTED"
    assert presentation["recommendation_tag"] == ""


def test_build_intelligence_reads_nothing_from_the_noted_row() -> None:
    result = _result(_row("Jewel 54127", 0.5, tree_after=HALF_TREE))
    intel = compare_slot(_by_slot(result, "Jewel 54127")).to_dict()
    assert intel["product_verdict"] == "UNCERTAIN"
    explanation = intel.get("explanation") or {}
    assert not explanation.get("improvements") and not explanation.get("tradeoffs")
    assert not explanation.get("hard_problems")
