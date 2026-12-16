"""Item Check per weapon set: the same Item Check in every weapon set of the build, one tooltip tab per set.

The engine is a stub that records the weapon-set view calls; ``evaluate`` stands in for the ordinary Item Check and
answers with the set the stub engine is in, so these tests check the orchestration: which sets are measured, that a
view is always closed, that a broken restore stops further sets and never touches the main result, and which set the
tooltip opens on.
"""

from __future__ import annotations

import os
from typing import Any

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

from exilelens.errors import CalcFailed, EvaluationInvalidBuildState, RestoreFailed
from exilelens.items.weapon_sets import (
    STATUS_EMPTY,
    STATUS_FAILED,
    STATUS_NOT_COMPATIBLE,
    STATUS_OK,
    STATUS_SKIPPED,
    STATUS_UNAVAILABLE,
    attach_weapon_set_views,
    shown_weapon_set_result,
    weapon_set_result,
)

pytestmark = pytest.mark.itemcheck

WEAPON_TEXT = "Rarity: Rare\nDoom Edge\nBastard Sword\n"


def _comparison(slot: str, verdict: str, rating: float) -> dict[str, Any]:
    return {
        "pob_slot": slot,
        "evaluation_outcome": {"verdict": verdict, "verdict_label": verdict.replace("_", " ")},
        "value": {"rating": rating},
    }


def _result(weapon_set: int, verdict: str = "SIDEGRADE", rating: float = 50.0, skill: str = "Skill") -> dict[str, Any]:
    return {
        "raw_input": {"raw_text": WEAPON_TEXT},
        "compatible_slots": [{"pob_slot": "Weapon 1", "product_slot": "Weapon 1"}],
        "slot_comparisons": [_comparison("Weapon 1", verdict, rating)],
        "build": {"weapon_set": weapon_set, "main_skill_identity": {"skill_name": skill}},
    }


def _weapon(name: str) -> dict[str, Any]:
    return {"equipped": True, "name": name}


class StubEngine:
    """The weapon-set calls Item Check makes; ``outcomes[n]`` is what Item Check says inside set ``n``."""

    def __init__(self, *, count: int = 2, active: int = 1, weapons: dict[str, Any] | None = None) -> None:
        self.count = count
        self.active = active
        self.current = active
        self.weapons = weapons if weapons is not None else {
            "Weapon 1": _weapon("Main Sword"), "Weapon 1 Swap": _weapon("Swap Bow"), "Weapon 1 Set 3": _weapon("Staff"),
        }
        self.calls: list[str] = []
        self.fits: dict[int, list[str]] = {}
        self.unavailable: set[int] = set()
        self.close_error: Exception | None = None
        self.invalidated = 0

    def get_weapon_set_context(self) -> dict[str, Any]:
        return {"weapon_set": self.active, "weapon_set_count": self.count, "physical_weapon_items": self.weapons}

    def resolve_compatible_slots(self, item_raw: str, *, weapon_set: int | None = None) -> dict[str, Any]:
        self.calls.append(f"fits:{weapon_set}")
        return {"compatible_slots": self.fits.get(int(weapon_set or 0), ["Weapon 1"])}

    def weapon_set_view(self, weapon_set: int | None) -> dict[str, Any]:
        self.calls.append(f"view:{weapon_set}")
        if weapon_set is None:
            if self.close_error is not None:
                raise self.close_error
            self.current = self.active
            return {"status": "OK", "pass": True}
        if weapon_set in self.unavailable:
            return {"status": "UNAVAILABLE", "reason": "NOT_VALID_IN_CONTEXT"}
        self.current = weapon_set
        return {"status": "OK", "activated": True, "opened": True, "weapon_set": weapon_set}

    def invalidate_build(self) -> None:
        self.invalidated += 1


def _evaluator(engine: StubEngine, outcomes: dict[int, Any]):
    def evaluate() -> dict[str, Any]:
        engine.calls.append(f"evaluate:{engine.current}")
        outcome = outcomes[engine.current]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    return evaluate


def _tabs(result: dict[str, Any]) -> dict[int, dict[str, Any]]:
    return {tab["weapon_set"]: tab for tab in result["weapon_set_views"]["tabs"]}


def test_a_weapon_is_checked_in_every_other_set_and_the_tooltip_opens_on_the_best_one() -> None:
    engine = StubEngine(count=2)
    main = _result(1, "MINOR_DOWNGRADE", 30, skill="Sword Skill")
    other = _result(2, "MEANINGFUL_UPGRADE", 80, skill="Bow Skill")

    out = attach_weapon_set_views(main, engine, _evaluator(engine, {2: other}))

    assert out is main
    views = main["weapon_set_views"]
    assert views["active"] == 1 and views["recommended"] == 2
    assert engine.calls == ["fits:2", "view:2", "evaluate:2", "view:None"]
    tabs = _tabs(main)
    assert tabs[1]["status"] == STATUS_OK and tabs[1]["skill"] == "Sword Skill" and tabs[1]["weapons"] == ["Main Sword"]
    assert tabs[2]["status"] == STATUS_OK and tabs[2]["skill"] == "Bow Skill"
    assert tabs[2]["verdict"] == "MEANINGFUL_UPGRADE" and tabs[2]["best_slot"] == "Weapon 1"
    assert [tab["label"] for tab in views["tabs"]] == ["Set I", "Set II"]
    assert views["results"] == {"2": other}                  # the active set's result is the result itself
    assert engine.invalidated == 0


def test_a_tie_keeps_the_set_pob_calculates_in() -> None:
    engine = StubEngine(count=2, active=2)
    main = _result(2, "MINOR_UPGRADE", 60)
    attach_weapon_set_views(main, engine, _evaluator(engine, {1: _result(1, "MINOR_UPGRADE", 60)}))
    assert main["weapon_set_views"]["recommended"] == 2


def test_the_third_set_is_measured_and_an_empty_set_is_named_not_measured() -> None:
    weapons = {"Weapon 1": _weapon("Main Sword"), "Weapon 1 Set 3": _weapon("Staff")}
    engine = StubEngine(count=3, weapons=weapons)
    main = _result(1, "SIDEGRADE", 50)
    third = _result(3, "MINOR_UPGRADE", 70)

    attach_weapon_set_views(main, engine, _evaluator(engine, {3: third}))

    tabs = _tabs(main)
    assert tabs[2]["status"] == STATUS_EMPTY and "No weapons" in tabs[2]["message"]
    assert tabs[3]["status"] == STATUS_OK and main["weapon_set_views"]["recommended"] == 3
    assert "view:2" not in engine.calls and engine.calls[-1] == "view:None"


def test_a_set_the_item_does_not_fit_is_not_opened() -> None:
    engine = StubEngine(count=2)
    engine.fits[2] = []
    main = _result(1)
    attach_weapon_set_views(main, engine, _evaluator(engine, {}))
    assert _tabs(main)[2]["status"] == STATUS_NOT_COMPATIBLE
    assert engine.calls == ["fits:2"]


def test_a_set_pob_will_not_calculate_in_is_unavailable_and_needs_no_close() -> None:
    engine = StubEngine(count=2)
    engine.unavailable.add(2)
    main = _result(1)
    attach_weapon_set_views(main, engine, _evaluator(engine, {}))
    assert _tabs(main)[2]["status"] == STATUS_UNAVAILABLE
    assert engine.calls == ["fits:2", "view:2"]
    assert main["weapon_set_views"]["recommended"] == 1


def test_an_item_check_error_in_a_set_closes_the_view_and_keeps_the_main_result() -> None:
    engine = StubEngine(count=2)
    main = _result(1, "MINOR_UPGRADE", 60)
    attach_weapon_set_views(main, engine, _evaluator(engine, {2: CalcFailed("no damage in this set")}))
    tab = _tabs(main)[2]
    assert tab["status"] == STATUS_FAILED and "no damage" in tab["message"]
    assert engine.calls[-1] == "view:None" and engine.invalidated == 0
    assert main["weapon_set_views"]["recommended"] == 1 and main["weapon_set_views"]["results"] == {}


@pytest.mark.parametrize("error", [
    RestoreFailed("restore failed"), EvaluationInvalidBuildState("restore failed after evaluating this item"),
])
def test_a_broken_restore_inside_a_set_reloads_the_build_and_skips_the_remaining_sets(error) -> None:
    engine = StubEngine(count=3)
    main = _result(1, "MINOR_UPGRADE", 60)
    attach_weapon_set_views(main, engine, _evaluator(engine, {2: error, 3: _result(3)}))
    tabs = _tabs(main)
    assert tabs[2]["status"] == STATUS_FAILED and tabs[3]["status"] == STATUS_SKIPPED
    assert "view:None" not in engine.calls and "view:3" not in engine.calls    # nothing more on an unverified build
    assert engine.invalidated == 1
    assert tabs[1]["status"] == STATUS_OK and main["slot_comparisons"][0]["pob_slot"] == "Weapon 1"


def test_a_view_that_does_not_close_cleanly_reloads_the_build_but_keeps_the_measured_set() -> None:
    engine = StubEngine(count=3)
    engine.close_error = RestoreFailed("weapon set view did not restore the original calculation")
    main = _result(1)
    attach_weapon_set_views(main, engine, _evaluator(engine, {2: _result(2, "MINOR_UPGRADE", 70), 3: _result(3)}))
    tabs = _tabs(main)
    assert tabs[2]["status"] == STATUS_OK and tabs[3]["status"] == STATUS_SKIPPED
    assert engine.invalidated == 1 and "view:3" not in engine.calls


def test_a_build_reloaded_during_the_check_is_not_shown_as_that_set() -> None:
    engine = StubEngine(count=2)
    main = _result(1)
    attach_weapon_set_views(main, engine, _evaluator(engine, {2: _result(1, "MEANINGFUL_UPGRADE", 90)}))
    assert _tabs(main)[2]["status"] == STATUS_FAILED
    assert main["weapon_set_views"]["recommended"] == 1


@pytest.mark.parametrize("change", ["ring", "single_set"])
def test_no_tabs_for_items_outside_weapon_sets_or_builds_with_one_set(change) -> None:
    engine = StubEngine(count=1 if change == "single_set" else 2)
    main = _result(1)
    if change == "ring":
        main["compatible_slots"] = [{"pob_slot": "Ring 1"}, {"pob_slot": "Ring 2"}]
    attach_weapon_set_views(main, engine, _evaluator(engine, {}))
    assert "weapon_set_views" not in main
    assert not [call for call in engine.calls if call.startswith("view")]


def test_the_shown_set_is_the_recommended_one_until_another_tab_is_picked() -> None:
    engine = StubEngine(count=2)
    main = _result(1, "MINOR_DOWNGRADE", 30)
    main["request_meta"] = {"request_id": 5}
    other = _result(2, "MEANINGFUL_UPGRADE", 80)
    attach_weapon_set_views(main, engine, _evaluator(engine, {2: other}))

    shown = shown_weapon_set_result(main)
    assert shown["build"]["weapon_set"] == 2 and shown["request_meta"] == {"request_id": 5}
    assert "request_meta" not in other                       # the stored result is not modified
    main["weapon_set_views"]["shown"] = 1
    assert shown_weapon_set_result(main) is main
    assert weapon_set_result(main, 3) is main                # a set without a result falls back to the main one
    assert shown_weapon_set_result(_result(1)) is not None


# --- tooltip ----------------------------------------------------------------------------------------------------------


def _app():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def _views() -> dict[str, Any]:
    return {
        "active": 1, "recommended": 2,
        "tabs": [
            {"weapon_set": 1, "label": "Set I", "status": "OK", "skill": "Sword Skill", "weapons": ["Main Sword"],
             "best_slot": "Weapon 1", "verdict": "MINOR_DOWNGRADE", "verdict_label": "MINOR DOWNGRADE", "message": ""},
            {"weapon_set": 2, "label": "Set II", "status": "OK", "skill": "Bow Skill", "weapons": ["Swap Bow"],
             "best_slot": "Weapon 1", "verdict": "MEANINGFUL_UPGRADE", "verdict_label": "MEANINGFUL UPGRADE",
             "message": ""},
            {"weapon_set": 3, "label": "Set III", "status": "EMPTY", "skill": "", "weapons": [], "best_slot": "",
             "verdict": "", "verdict_label": "", "message": "No weapons in weapon set iii."},
        ],
        "results": {"2": {"build": {"weapon_set": 2}}},
    }


def test_the_panel_shows_one_tab_per_set_on_the_left_and_disables_sets_without_a_result() -> None:
    _app()
    from exilelens.ui.overlay_presentation import ItemOverlayPanel

    panel = ItemOverlayPanel()
    picked: list[int] = []
    panel.weapon_set_selected.connect(picked.append)
    views = _views()
    panel.set_weapon_set_tabs(views["tabs"], selected=2, recommended=2)

    assert panel.weapon_set_tab_numbers == [1, 2, 3]
    assert panel._outer.indexOf(panel._weapon_set_tabs) == 0          # left of the tooltip
    buttons = panel._weapon_set_buttons
    assert [buttons[n].text() for n in (1, 2, 3)] == ["I", "II", "III"]
    assert buttons[2].isChecked() and not buttons[1].isChecked()
    assert not buttons[3].isEnabled() and "No weapons" in buttons[3].toolTip()
    assert "best for this item" in buttons[2].toolTip() and "Bow Skill" in buttons[2].toolTip()
    assert buttons[2].property("verdictClass") == "upgrade" and buttons[1].property("verdictClass") == "downgrade"

    buttons[1].click()
    assert picked == [1] and buttons[1].isChecked() and not buttons[2].isChecked()

    panel.show_analyzing()                                   # a new check: no tabs until its result arrives
    assert panel.weapon_set_tab_numbers == [] and panel._weapon_set_tabs.isHidden()


def test_one_set_gets_no_tabs() -> None:
    _app()
    from exilelens.ui.overlay_presentation import ItemOverlayPanel

    panel = ItemOverlayPanel()
    panel.set_weapon_set_tabs(_views()["tabs"][:1], selected=1, recommended=1)
    assert panel.weapon_set_tab_numbers == [] and panel._weapon_set_tabs.isHidden()


def test_the_overlay_opens_on_the_recommended_set_and_a_tab_click_shows_that_set(monkeypatch) -> None:
    _app()
    from exilelens.app.settings import AppSettings
    from exilelens.ui.overlay import OverlayWindow

    overlay = OverlayWindow(AppSettings())
    rendered: list[dict[str, Any]] = []
    monkeypatch.setattr(overlay, "_resolve_presentation", lambda result, meta: {"for": result})
    monkeypatch.setattr(overlay, "_render_presentation", lambda model, result=None: rendered.append(result))
    monkeypatch.setattr(overlay, "_position_and_show", lambda *args, **kwargs: None)
    monkeypatch.setattr(overlay, "isVisible", lambda: True)
    main = {"build": {"weapon_set": 1}, "request_meta": {"request_id": 9}, "weapon_set_views": _views()}

    overlay.show_result(9, main)
    assert rendered[-1]["build"]["weapon_set"] == 2 and rendered[-1]["request_meta"]["request_id"] == 9
    assert overlay._panel.weapon_set_tab_numbers == [1, 2, 3]
    assert overlay._panel._weapon_set_buttons[2].isChecked()
    assert main["weapon_set_views"]["shown"] == 2

    overlay._panel._weapon_set_buttons[1].click()
    assert rendered[-1] is main and main["weapon_set_views"]["shown"] == 1
    assert overlay._panel._weapon_set_buttons[1].isChecked()

    overlay.update_result_in_place(9, main)                  # a rescore keeps the picked set
    assert rendered[-1] is main and overlay._panel._weapon_set_buttons[1].isChecked()

    overlay.show_result(10, {"build": {"weapon_set": 1}, "request_meta": {"request_id": 10}})
    assert overlay._panel.weapon_set_tab_numbers == []


def test_pinning_takes_the_set_on_screen() -> None:
    from exilelens.app.controller_history import HistoryFeature

    main = _result(1)
    main["weapon_set_views"] = {"active": 1, "recommended": 2, "shown": 2, "tabs": [], "results": {"2": _result(2)}}
    pinned: list[dict[str, Any]] = []

    class Items:
        last_result = main

    class PinCompare:
        def pin(self, key, result, baseline_identity):
            pinned.append(result)
            return None

    feature = HistoryFeature.__new__(HistoryFeature)
    feature._items = Items()
    feature._pin_compare = PinCompare()
    feature._baseline_identity = lambda: "identity"
    feature.pin_last_result()
    assert pinned[0]["build"]["weapon_set"] == 2


# --- app worker -------------------------------------------------------------------------------------------------------


def test_the_worker_checks_other_sets_only_after_the_main_restore_and_never_deferred(monkeypatch) -> None:
    import exilelens.app.controller_worker as controller_worker
    from exilelens.app.controller import EvaluationRequest, _EvaluationWorker
    from tests.bridge_recording import BUILD, RING_TEXT
    from tests.fake_engine import FakeEngine

    engine = FakeEngine.replaying_bridge()
    seen: dict[str, Any] = {}

    def spy(result, engine_arg, evaluate):
        seen["finalized_before"] = engine.finalize_calls
        seen["again"] = evaluate()
        result["weapon_set_views"] = {"tabs": []}
        return result

    monkeypatch.setattr(controller_worker, "attach_weapon_set_views", spy)
    worker = _EvaluationWorker()
    worker.configure(engine, str(BUILD), "MAP")
    emissions: list[tuple[int, Any, Any]] = []
    worker.finished_eval.connect(lambda request_id, payload, error: emissions.append((request_id, payload, error)))
    worker.run_evaluation(EvaluationRequest(
        request_id=3, raw_text=RING_TEXT, content_hash="hash", clipboard_received_ms=1.0, copy_timestamp=2.0,
        baseline_generation=1, presentation_generation=1,
    ))

    ((_, payload, error),) = emissions
    assert error is None and "weapon_set_views" in payload[0]
    assert seen["finalized_before"] == 1                      # the main transaction was restored and verified first
    assert all(row["restore"]["status"] != "DEFERRED" for row in seen["again"]["slot_comparisons"])


def test_a_failure_of_the_set_tabs_still_delivers_the_main_result(monkeypatch) -> None:
    import exilelens.app.controller_worker as controller_worker
    from exilelens.app.controller import EvaluationRequest, _EvaluationWorker
    from tests.bridge_recording import BUILD, RING_TEXT
    from tests.fake_engine import FakeEngine

    def broken(result, engine_arg, evaluate):
        result["weapon_set_views"] = {"partial": True}
        raise RuntimeError("bug")

    monkeypatch.setattr(controller_worker, "attach_weapon_set_views", broken)
    worker = _EvaluationWorker()
    worker.configure(FakeEngine.replaying_bridge(), str(BUILD), "MAP")
    emissions: list[tuple[int, Any, Any]] = []
    worker.finished_eval.connect(lambda request_id, payload, error: emissions.append((request_id, payload, error)))
    worker.run_evaluation(EvaluationRequest(
        request_id=4, raw_text=RING_TEXT, content_hash="hash", clipboard_received_ms=1.0, copy_timestamp=2.0,
        baseline_generation=1, presentation_generation=1,
    ))
    ((_, payload, error),) = emissions
    assert error is None and payload[0]["slot_comparisons"] and "weapon_set_views" not in payload[0]
