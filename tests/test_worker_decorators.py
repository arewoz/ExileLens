"""``worker.decorate_*`` on answers recorded from the real bridge (``tests/bridge_recording.py``).

``restore.pass`` is what Item Check trusts before it shows a number. Its rule is tested on the recorded transaction and on the
same transaction with one thing not restored.
"""

from __future__ import annotations

from typing import Any

import pytest

from exilelens import worker
from exilelens.config import fingerprint_hash
from exilelens.errors import ItemUnsupported, RestoreFailed, SlotInvalid
from exilelens.metrics import normalize_metrics
from tests.bridge_recording import replay

SLOTS = ["Ring 1", "Ring 2"]
VERIFIED = {"status": "OK", "equipment_match": True, "fingerprint_match": True, "metrics_match": True, "pass": True}


def _assert_block(block: dict[str, Any]) -> None:
    """One measured state: the calculated parts belong to its own raw numbers and its own fingerprint."""
    assert block["normalized"] == normalize_metrics(block["metrics"])
    assert block["fingerprint_hash"] == fingerprint_hash(block["fingerprint"])


def _life(block: dict[str, Any]) -> float:
    return block["metrics"]["Life"]


def _assert_life_delta(delta: dict[str, Any], before: dict[str, Any], after: dict[str, Any]) -> None:
    assert delta["defense"]["life"]["absolute_delta"] == _life(after) - _life(before)


# --- one slot batch: evaluate_item_slots -------------------------------------------------------------------------------


def test_a_verified_batch_passes_and_every_slot_has_its_own_delta() -> None:
    result = worker.decorate_item_slot_evaluation(replay("evaluate_item_slots"))
    assert result["restore"] == VERIFIED
    _assert_block(result["baseline"])
    _assert_block(result["restored"])
    assert [entry["slot"] for entry in result["slots"]] == SLOTS
    for entry in result["slots"]:
        _assert_block(entry["candidate"])
        _assert_life_delta(entry["delta"], result["baseline"], entry["candidate"])
    hashes = {entry["candidate"]["fingerprint_hash"] for entry in result["slots"]} | {result["baseline"]["fingerprint_hash"]}
    assert len(hashes) == 3                                         # the ring in either slot is another build


def _drop_equipment(raw: dict[str, Any]) -> None:
    raw["restored"]["restore_ok"] = False


def _other_item_set(raw: dict[str, Any]) -> None:
    raw["restored"]["fingerprint"] = {**raw["restored"]["fingerprint"], "active_item_set_id": "other"}


def _unverified_metrics(raw: dict[str, Any]) -> None:
    raw["restore"] = {**raw["restore"], "metrics_match": False}


def _nothing_verified(raw: dict[str, Any]) -> None:
    raw["restore"] = {"status": "OK", "pass": True}                 # a claim without what was compared


@pytest.mark.parametrize("damage", [_drop_equipment, _other_item_set, _unverified_metrics, _nothing_verified])
@pytest.mark.parametrize(("call", "decorate"), [
    ("evaluate_item_slots", worker.decorate_item_slot_evaluation),
    ("evaluate_candidate", worker.decorate_evaluation),
    ("evaluate_slot_cleared", worker.decorate_slot_cleared),
    ("evaluate_gear_plan", worker.decorate_gear_plan_evaluation),
    ("finalize_transaction", worker.decorate_restored_block),
])
def test_every_measurement_passes_only_when_everything_came_back(call, decorate, damage) -> None:
    assert decorate(replay(call))["restore"] == VERIFIED
    raw = replay(call)
    damage(raw)
    assert decorate(raw)["restore"]["pass"] is False


@pytest.mark.parametrize(
    ("damage", "failed"), [(_drop_equipment, "equipment_match"), (_other_item_set, "fingerprint_match")],
)
def test_a_batch_that_did_not_come_back_names_what_is_missing(damage, failed) -> None:
    raw = replay("evaluate_item_slots")
    damage(raw)
    restore = worker.decorate_item_slot_evaluation(raw)["restore"]
    assert restore["pass"] is False
    assert [name for name in ("equipment_match", "fingerprint_match", "metrics_match") if not restore[name]] == [failed]


def test_metrics_that_did_not_come_back_are_reported() -> None:
    raw = replay("evaluate_item_slots")
    raw["restored"]["metrics"] = {**raw["restored"]["metrics"], "Life": _life(raw["restored"]) + 1}
    assert worker.decorate_item_slot_evaluation(raw)["restore"]["metrics_match"] is False


def test_a_deferred_batch_is_neither_passed_nor_failed() -> None:
    raw = replay("evaluate_item_slots_deferred")
    assert "restored" not in raw
    result = worker.decorate_item_slot_evaluation(raw)
    assert result["restore"] == {"status": "DEFERRED", "pass": None}
    assert [entry["slot"] for entry in result["slots"]] == SLOTS
    assert all(entry["delta"] for entry in result["slots"])


def test_an_overridden_baseline_is_measured_but_the_true_build_is_what_must_come_back() -> None:
    result = worker.decorate_item_slot_evaluation(replay("evaluate_item_slots_override"))
    true_hash = fingerprint_hash(result["true_baseline"]["fingerprint"])
    assert result["baseline"]["fingerprint_hash"] != true_hash      # the override is in the measured baseline ...
    assert result["restored"]["fingerprint_hash"] == true_hash      # ... and gone afterwards
    assert result["restore"]["pass"] is True and result["restore"]["fingerprint_match"] is True
    for entry in result["slots"]:
        _assert_life_delta(entry["delta"], result["baseline"], entry["candidate"])

    raw = replay("evaluate_item_slots_override")
    raw["restored"]["fingerprint"] = raw["baseline"]["fingerprint"]             # the override stayed in the build
    assert worker.decorate_item_slot_evaluation(raw)["restore"]["pass"] is False


def test_a_slot_that_failed_keeps_its_error_and_gets_no_delta() -> None:
    raw = replay("evaluate_item_slots")
    error = {"code": "CALC_FAILED", "message": "boom"}
    raw["slots"][0] = {"slot": "Ring 1", "error": error}
    first, second = worker.decorate_item_slot_evaluation(raw)["slots"]
    assert first == {"slot": "Ring 1", "error": error}
    assert second["delta"]


# --- variants, single candidate, finalize ------------------------------------------------------------------------------


def test_variants_share_one_verified_transaction_without_sharing_objects() -> None:
    raw = replay("evaluate_item_variants")
    raw["perf"] = {"total_ms": 1.0}
    first, second = worker.decorate_item_variant_evaluation(raw)
    assert [v["shared_transaction"] for v in (first, second)] == [{"variants": 2, "index": 0}, {"variants": 2, "index": 1}]
    assert first["restore"]["pass"] is True and second["restore"]["pass"] is True
    assert first["perf"] == {"total_ms": 1.0} and "perf" not in second
    assert first["baseline"] == second["baseline"] and first["baseline"] is not second["baseline"]
    # The first variant has 75 more maximum Life than the second.
    for better, worse in zip(first["slots"], second["slots"], strict=True):
        assert _life(better["candidate"]) > _life(worse["candidate"])
        _assert_life_delta(worse["delta"], second["baseline"], worse["candidate"])


def test_a_single_candidate_is_compared_with_the_worn_item() -> None:
    result = worker.decorate_evaluation(replay("evaluate_candidate"))
    for name in ("baseline", "candidate", "restored"):
        _assert_block(result[name])
    _assert_life_delta(result["delta"], result["baseline"], result["candidate"])


def test_a_weapon_set_pob_will_not_activate_has_no_measurement() -> None:
    # Not recorded (this build's weapon sets all activate): the shape of bridge.lua's answer.
    raw = {"status": "UNAVAILABLE", "reason": "NOT_VALID_IN_CONTEXT", "slot": "Ring 1", "requested_weapon_set": 3,
           "restore": {"status": "OK", "pass": True}}
    assert worker.decorate_evaluation(dict(raw)) == raw


def test_a_finalized_transaction_carries_the_restored_state() -> None:
    result = worker.decorate_restored_block(replay("finalize_transaction"))
    _assert_block(result["restored"])
    baseline = worker.decorate_item_slot_evaluation(replay("evaluate_item_slots_deferred"))["baseline"]
    assert result["restored"]["fingerprint_hash"] == baseline["fingerprint_hash"]
    assert result["true_baseline"]["fingerprint_hash"] == baseline["fingerprint_hash"]
    assert worker.decorate_restored_block(replay("finalize_transaction_idle")) == {"status": "IDLE"}


# --- whole-plan and empty-slot measurements ----------------------------------------------------------------------------


def test_a_cleared_slot_is_compared_with_the_worn_item() -> None:
    result = worker.decorate_slot_cleared(replay("evaluate_slot_cleared"))
    for name in ("baseline", "cleared", "restored"):
        _assert_block(result[name])
    _assert_life_delta(result["delta"], result["baseline"], result["cleared"])


def test_a_gear_plan_is_compared_with_the_worn_items() -> None:
    result = worker.decorate_gear_plan_evaluation(replay("evaluate_gear_plan"))
    for name in ("baseline", "final", "restored"):
        _assert_block(result[name])
    _assert_life_delta(result["delta"], result["baseline"], result["final"])


# --- build, metrics, effects -------------------------------------------------------------------------------------------


def test_a_loaded_build_gets_its_fingerprint_hash_and_normalized_metrics() -> None:
    raw = replay("load_build")
    result = worker.decorate_build_result(raw)
    _assert_block(result)
    assert result["build"]["effect_catalog"]["effects"]
    assert worker.decorate_build_result({}) == {}                   # a verb that reports nothing stays as it is


def test_metrics_keep_only_the_declared_raw_fields() -> None:
    raw = replay("get_metrics")
    raw["raw"]["NotAMetric"] = 1
    result = worker.decorate_metrics(raw)
    assert result["normalized"] == normalize_metrics(result["raw"])
    assert result["fingerprint_hash"] == fingerprint_hash(result["fingerprint"])
    assert result["raw_fields"]["Life"] == result["raw"]["Life"]
    assert "NotAMetric" not in result["raw_fields"]


def test_an_effect_reference_is_normalized_also_inside_the_compared_blocks() -> None:
    result = worker.decorate_contextual_effect_result(replay("read_effect_metrics"))
    reference = result["reference"]
    nested = worker.decorate_contextual_effect_result({
        "baseline": {"reference": dict(reference)}, "candidate": {"reference": {"nonsense": 1}},
    })
    assert nested["baseline"]["reference"] == reference
    assert nested["candidate"]["reference"] == {"nonsense": 1}      # unreadable: left for the caller to refuse


# --- the recorded errors -----------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "error"),
    [
        ("parse_item_failed", ItemUnsupported),
        ("evaluate_item_slots_bad_slot", SlotInvalid),
        ("evaluate_item_slots_restore_failed", RestoreFailed),
    ],
)
def test_the_bridge_names_its_failures_with_the_codes_the_client_knows(name, error) -> None:
    with pytest.raises(error):
        replay(name)
