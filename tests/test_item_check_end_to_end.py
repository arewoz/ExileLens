"""One Item Check from item text to the worker's terminal signal, with nothing between them replaced.

Only PoB is missing: ``FakeEngine.replaying_bridge()`` answers with what the real bridge said for this build and item
(``tests/bridge_recording.py``). The last test runs the same check through the real ``Engine`` and its worker protocol.
"""

from __future__ import annotations

from typing import Any

import pytest

from exilelens.app.controller import EvaluationRequest, _EvaluationWorker
from exilelens.config import PobConfig
from exilelens.engine import Engine
from exilelens.errors import (
    BaselineItemUnresolved,
    EvaluationInvalidBuildState,
    ItemUnsupported,
    NotPoe2Item,
    RestoreFailed,
    SlotResolutionFailed,
    WorkerUnhealthy,
)
from exilelens.items.evaluation import evaluate_item
from tests.bridge_recording import BUILD, RING_TEXT, recorded_answer, replay
from tests.fake_engine import FakeEngine
from tests.test_worker_client_protocol import started  # noqa: F401 - fixture

SLOTS = ["Ring 1", "Ring 2"]


@pytest.fixture
def engine() -> FakeEngine:
    return FakeEngine.replaying_bridge()


def _check(engine: Any, text: str = RING_TEXT, **kwargs: Any) -> dict[str, Any]:
    return evaluate_item(text, engine, build_path=str(BUILD), context="MAP", **kwargs)


def _run(engine: Any, text: str = RING_TEXT) -> tuple[int, Any, Any]:
    """What the app's PoB-lane worker emits for this text."""
    worker = _EvaluationWorker()
    worker.configure(engine, str(BUILD), "MAP")
    emissions: list[tuple[int, Any, Any]] = []
    worker.finished_eval.connect(lambda request_id, payload, error: emissions.append((request_id, payload, error)))
    worker.run_evaluation(EvaluationRequest(
        request_id=17, raw_text=text, content_hash="hash", clipboard_received_ms=1.0, copy_timestamp=2.0,
        baseline_generation=3, presentation_generation=4,
    ))
    (emission,) = emissions                                  # exactly one terminal signal, whatever happened
    return emission


# --- success -----------------------------------------------------------------------------------------------------------


def test_the_worker_emits_the_measured_comparison_of_both_ring_slots(engine) -> None:
    request_id, payload, error = _run(engine)
    assert request_id == 17 and error is None
    assert engine.finalize_calls == 1
    result, timing = payload
    assert timing.request_id == 17

    raw = replay("evaluate_item_slots_deferred")
    before = raw["baseline"]["metrics"]
    rows = {row["pob_slot"]: row for row in result["slot_comparisons"]}
    assert sorted(rows) == SLOTS
    worn = {entry["slot"]: entry for entry in replay("get_equipment")["equipment"]}
    for measured in raw["slots"]:
        row, after = rows[measured["slot"]], measured["candidate"]["metrics"]
        assert row["delta"]["defense"]["life"]["absolute_delta"] == after["Life"] - before["Life"]
        assert row["baseline_item"]["raw"].strip() == worn[measured["slot"]]["raw"].strip()
        assert row["restore"] == {"status": "DEFERRED", "pass": None}       # not "verified" before it ran
        assert row["evaluation_outcome"]["verdict"]
    recommended = result["recommendation"]
    assert recommended["pob_slot"] in SLOTS
    assert recommended["evaluation_outcome"]["verdict"] == rows[recommended["pob_slot"]]["evaluation_outcome"]["verdict"]

    assert result["raw_input"]["raw_text"] == RING_TEXT
    assert result["source_revision"] == engine.loaded_revision.token
    assert result["state_integrity"]["recovery_used"] is False
    meta = result["request_meta"]
    assert (meta["content_hash"], meta["baseline_generation"], meta["presentation_generation"]) == ("hash", 3, 4)
    assert meta["build_sha"] == engine.loaded_source.short_sha


def test_the_restore_runs_before_the_result_is_emitted(engine, monkeypatch) -> None:
    order: list[str] = []
    finalize = engine.finalize_transaction
    monkeypatch.setattr(engine, "finalize_transaction", lambda: (order.append("finalize"), finalize())[1])
    worker = _EvaluationWorker()
    worker.configure(engine, str(BUILD), "MAP")
    worker.finished_eval.connect(lambda *_args: order.append("emit"))
    worker.run_evaluation(EvaluationRequest(1, RING_TEXT, "hash", 1.0, 2.0))
    assert order == ["finalize", "emit"]


def test_an_immediate_check_is_verified_and_agrees_with_the_deferred_one(engine) -> None:
    immediate, deferred = _check(engine), _check(engine, defer_restore=True)
    assert engine.load_calls == [engine.loaded_source.sha256]               # the unchanged build is loaded once
    for now, later in zip(immediate["slot_comparisons"], deferred["slot_comparisons"], strict=True):
        assert now["restore"]["status"] == "OK" and now["restore"]["pass"] is True
        assert now["delta"] == later["delta"]
        assert now["evaluation_outcome"]["verdict"] == later["evaluation_outcome"]["verdict"]


def test_a_slot_pob_could_not_measure_is_reported_as_failed_beside_the_measured_one(engine) -> None:
    def fail_first(raw: dict[str, Any]) -> None:
        raw["slots"][0] = {"slot": "Ring 1", "error": {"code": "CALC_FAILED", "message": "boom"}}

    engine.bridge_edits["evaluate_item_slots_deferred"] = fail_first
    _id, payload, error = _run(engine)
    assert error is None
    result = payload[0]
    assert [row["pob_slot"] for row in result["slot_comparisons"]] == ["Ring 2"]
    assert len(result["failed_slot_outcomes"]) == 1
    assert "Ring 1" in str(result["failed_slot_outcomes"][0])


# --- engine errors -----------------------------------------------------------------------------------------------------


def test_text_that_is_no_item_never_reaches_the_engine(engine) -> None:
    _id, payload, error = _run(engine, "just a chat message")
    assert payload is None and isinstance(error, NotPoe2Item)
    assert engine.load_calls == []


def test_an_item_pob_cannot_parse_is_reported_with_its_own_error(engine) -> None:
    engine.bridge_answers["parse_item"] = "parse_item_failed"
    _id, payload, error = _run(engine)
    assert payload is None and isinstance(error, ItemUnsupported)
    assert error.message == "item base type could not be resolved"


def test_a_slot_the_build_does_not_have_is_reported_as_an_unresolved_baseline(engine) -> None:
    engine.bridge_answers["evaluate_item_slots_deferred"] = "evaluate_item_slots_bad_slot"
    _id, payload, error = _run(engine)
    assert payload is None and isinstance(error, BaselineItemUnresolved)
    assert error.details == {"slots": SLOTS}


def test_a_check_with_no_measured_slot_is_an_error(engine) -> None:
    def fail_all(raw: dict[str, Any]) -> None:
        raw["slots"] = [{"slot": slot, "error": {"code": "CALC_FAILED", "message": "boom"}} for slot in SLOTS]

    engine.bridge_edits["evaluate_item_slots_deferred"] = fail_all
    _id, payload, error = _run(engine)
    assert payload is None and isinstance(error, SlotResolutionFailed)


def test_a_dead_worker_is_reported_unchanged_so_that_recovery_starts(engine) -> None:
    engine.evaluate_error = WorkerUnhealthy("PoB worker process ended unexpectedly", {"method": "evaluate_item_slots"})
    _id, payload, error = _run(engine)
    assert payload is None and error is engine.evaluate_error


# --- restore failures --------------------------------------------------------------------------------------------------


def test_a_restore_the_bridge_refuses_gives_no_result_and_forgets_the_build(engine) -> None:
    engine.bridge_answers["evaluate_item_slots"] = "evaluate_item_slots_restore_failed"
    with pytest.raises(EvaluationInvalidBuildState, match="could not restore the build") as raised:
        _check(engine)
    # The bridge's own word for the failed check, so an error report can name it.
    assert raised.value.details["reason"] == raised.value.details["details"]["reason"] != ""
    assert engine.loaded_source is None and engine.invalidate_calls >= 1
    # The next check loads the build again instead of measuring from the damaged one.
    del engine.bridge_answers["evaluate_item_slots"]
    assert _check(engine)["ok"] is True
    assert len(engine.load_calls) == 2


def test_a_build_that_came_back_different_gives_no_result_and_names_what_differs(engine) -> None:
    def other_item_set(raw: dict[str, Any]) -> None:
        raw["restored"]["fingerprint"] = {**raw["restored"]["fingerprint"], "active_item_set_id": "other"}

    engine.bridge_edits["evaluate_item_slots"] = other_item_set
    with pytest.raises(EvaluationInvalidBuildState, match="restore failed after evaluating this item") as raised:
        _check(engine)
    assert list(raised.value.details["mismatched_fields"]) == ["active_item_set_id"]
    assert raised.value.details["reason"] == "RESTORE_FINGERPRINT_MISMATCH"
    assert engine.loaded_source is None


def test_a_build_that_changed_after_the_check_gives_no_result(engine) -> None:
    def other_item_set(raw: dict[str, Any]) -> None:
        raw["fingerprint"] = {**raw["fingerprint"], "active_item_set_id": "other"}

    engine.bridge_edits["get_metrics"] = other_item_set
    with pytest.raises(EvaluationInvalidBuildState, match="fingerprint changed after evaluation") as raised:
        _check(engine)
    assert raised.value.details["reason"] == "RESTORE_FINGERPRINT_MISMATCH"


def test_a_deferred_restore_that_fails_suppresses_the_finished_result(engine) -> None:
    engine.restore_error = RestoreFailed("not restored")
    _id, payload, error = _run(engine)
    assert payload is None and error is engine.restore_error
    assert engine.finalize_calls == 1 and engine.loaded_source is None


@pytest.mark.parametrize(
    ("field", "value"), [(name, ["changed"]) for name in ("active_item_set_id", "tree_nodes", "weapon_set_alloc", "jewels")],
)
def test_a_deferred_restore_that_left_another_build_gives_no_result_and_names_what_differs(engine, field, value) -> None:
    def damage(raw: dict[str, Any]) -> None:
        raw["restored"]["fingerprint"] = {**raw["restored"]["fingerprint"], field: value}

    engine.bridge_edits["finalize_transaction"] = damage
    request_id, payload, error = _run(engine)
    assert request_id == 17 and payload is None and isinstance(error, RestoreFailed)
    assert error.details["reason"] == "RESTORE_FINGERPRINT_MISMATCH"
    assert error.details["mismatched_fields"] == [field]                        # the name, never the player's build
    assert engine.loaded_source is None
    # The next check loads the build again instead of measuring from the damaged one.
    del engine.bridge_edits["finalize_transaction"]
    _id, payload, error = _run(engine)
    assert payload is not None and error is None
    assert len(engine.load_calls) == 2


def test_the_restored_build_is_compared_with_the_true_one_not_with_an_overridden_baseline(engine) -> None:
    engine.bridge_answers["evaluate_item_slots_deferred"] = "evaluate_item_slots_override"
    measured = replay("evaluate_item_slots_override")["baseline"]["fingerprint"]

    def defer_restore(raw: dict[str, Any]) -> None:                             # the recorded one restored immediately
        del raw["restored"]
        raw["restore"] = {"status": "DEFERRED"}

    engine.bridge_edits["evaluate_item_slots_deferred"] = defer_restore
    assert measured != replay("finalize_transaction")["restored"]["fingerprint"]
    _id, payload, error = _run(engine)
    assert payload is not None and error is None

    def keep_override(raw: dict[str, Any]) -> None:
        raw["restored"]["fingerprint"] = measured

    engine.bridge_edits["finalize_transaction"] = keep_override
    _id, payload, error = _run(engine)
    assert payload is None and isinstance(error, RestoreFailed)


# --- the same check over the real client -------------------------------------------------------------------------------


def _without_timings(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _without_timings(item) for key, item in value.items() if key not in ("timings", "eval_ms")}
    return [_without_timings(item) for item in value] if isinstance(value, (list, tuple)) else value


def test_the_real_engine_over_the_worker_protocol_gives_the_same_result_as_the_shared_fake(started, engine) -> None:  # noqa: F811
    answers = {"evaluate_item_slots": "evaluate_item_slots_deferred"}
    methods = ["load_build", "get_skill_report", "parse_item", "evaluate_item_slots", "finalize_transaction"]
    client = started({
        method: [["answer", recorded_answer(answers.get(method, method))["result"]]] for method in methods
    })
    real = Engine(PobConfig(BUILD.parent), use_subprocess=True)
    real._session = client
    try:
        _id, over_the_wire, error = _run(real)
        assert error is None
        _id, faked, error = _run(engine)
        assert error is None
        assert _without_timings(over_the_wire[0]) == _without_timings(faked[0])
    finally:
        real.shutdown()
