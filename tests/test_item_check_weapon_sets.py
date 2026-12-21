"""Item Check per weapon set: the same Item Check in every weapon set of the build, one tooltip tab per set.

The engine is a stub that records the weapon-set view calls; ``evaluate`` stands in for the ordinary Item Check and
answers with the set the stub engine is in, so these tests check the orchestration: which sets are measured, that a
view is always closed, that a broken restore stops further sets and never touches the main result, that a newer Item
Check stops the measurement between steps, and that the tooltip stays on the main set and fills its tabs in later.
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
    STATUS_PENDING,
    STATUS_SKIPPED,
    STATUS_UNAVAILABLE,
    attach_weapon_set_views,
    measure_weapon_set_views,
    merge_weapon_set_views,
    plan_weapon_set_views,
    shown_weapon_set_result,
    weapon_set_hint,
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


def test_a_set_without_the_main_skill_or_a_skill_of_its_own_names_the_skill_and_the_set_shown() -> None:
    """Two weapon sets used as one pair: PoB turns the main skill off in Set II, and Set II has no skill of its own."""
    engine = StubEngine(count=3)

    def view(weapon_set: int | None) -> dict[str, Any]:
        engine.calls.append(f"view:{weapon_set}")
        if weapon_set == 2:
            return {"status": "UNAVAILABLE", "reason": "MAIN_SKILL_NOT_IN_SET", "main_skill": "Eviscerate"}
        engine.current = weapon_set or engine.active
        return {"status": "OK", "activated": True, "opened": weapon_set is not None, "weapon_set": weapon_set}

    engine.weapon_set_view = view  # type: ignore[method-assign]
    main = _result(1, "SIDEGRADE", 50, skill="Eviscerate")
    attach_weapon_set_views(main, engine, _evaluator(engine, {3: _result(3, "MINOR_UPGRADE", 60, skill="Eviscerate")}))
    tab = _tabs(main)[2]
    assert tab["status"] == STATUS_UNAVAILABLE
    assert tab["message"] == (
        "Eviscerate is turned off for Set II in Path of Building, and no other skill uses only this set, "
        "so it is not checked. Set I shows the result."
    )
    assert "evaluate:2" not in engine.calls
    assert _tabs(main)[3]["status"] == STATUS_OK
    assert main["weapon_set_views"]["recommended"] == 3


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


def test_the_shown_set_is_the_main_one_until_another_tab_is_picked() -> None:
    engine = StubEngine(count=2)
    main = _result(1, "MINOR_DOWNGRADE", 30)
    main["request_meta"] = {"request_id": 5}
    other = _result(2, "MEANINGFUL_UPGRADE", 80)
    attach_weapon_set_views(main, engine, _evaluator(engine, {2: other}))

    assert main["weapon_set_views"]["recommended"] == 2
    assert shown_weapon_set_result(main) is main               # recommended, but not switched to
    main["weapon_set_views"]["shown"] = 2
    shown = shown_weapon_set_result(main)
    assert shown["build"]["weapon_set"] == 2 and shown["request_meta"] == {"request_id": 5}
    assert "request_meta" not in other                       # the stored result is not modified
    assert weapon_set_result(main, 3) is main                # a set without a result falls back to the main one
    assert shown_weapon_set_result(_result(1)) is not None


# --- tooltip ----------------------------------------------------------------------------------------------------------


def _app():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


@pytest.fixture
def widgets():
    """Widgets a test creates; closed and deleted afterwards, so no timer of theirs fires in a later test."""
    from PySide6.QtCore import QCoreApplication, QEvent

    _app()
    made: list[Any] = []
    yield made
    for widget in made:
        if hasattr(widget, "dismiss"):
            widget.dismiss()
        widget.close()
        widget.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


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


def test_the_panel_shows_one_tab_per_set_on_the_left_and_disables_sets_without_a_result(widgets) -> None:
    from exilelens.ui.overlay_presentation import ItemOverlayPanel

    panel = ItemOverlayPanel()
    widgets.append(panel)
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


def test_one_set_gets_no_tabs(widgets) -> None:
    from exilelens.ui.overlay_presentation import ItemOverlayPanel

    panel = ItemOverlayPanel()
    widgets.append(panel)
    panel.set_weapon_set_tabs(_views()["tabs"][:1], selected=1, recommended=1)
    assert panel.weapon_set_tab_numbers == [] and panel._weapon_set_tabs.isHidden()


def _overlay(monkeypatch, widgets):
    from exilelens.app.settings import AppSettings
    from exilelens.ui.overlay import OverlayWindow

    overlay = OverlayWindow(AppSettings())
    widgets.append(overlay)
    rendered: list[dict[str, Any]] = []
    monkeypatch.setattr(overlay, "_resolve_presentation", lambda result, meta: {"for": result})
    monkeypatch.setattr(overlay, "_render_presentation", lambda model, result=None: rendered.append(result))
    monkeypatch.setattr(overlay, "_position_and_show", lambda *args, **kwargs: None)
    monkeypatch.setattr(overlay, "isVisible", lambda: True)
    return overlay, rendered


def test_the_overlay_stays_on_the_main_set_marks_the_best_one_and_a_click_shows_it(monkeypatch, widgets) -> None:
    overlay, rendered = _overlay(monkeypatch, widgets)
    main = {"build": {"weapon_set": 1}, "request_meta": {"request_id": 9}, "weapon_set_views": _views()}

    overlay.show_result(9, main)
    assert rendered[-1] is main and main["weapon_set_views"]["shown"] == 1
    panel = overlay._panel
    assert panel.weapon_set_tab_numbers == [1, 2, 3]
    assert panel._weapon_set_buttons[1].isChecked()
    assert panel._weapon_set_buttons[2].property("recommended") == "true"
    assert panel.weapon_set_hint_text == "Better in Set II: MEANINGFUL UPGRADE  ›"

    panel._weapon_set_hint.click()                           # the line shows that set
    assert rendered[-1]["build"]["weapon_set"] == 2 and rendered[-1]["request_meta"]["request_id"] == 9
    assert main["weapon_set_views"]["shown"] == 2 and panel._weapon_set_buttons[2].isChecked()
    assert panel.weapon_set_hint_text == ""                  # already on the best set

    panel._weapon_set_buttons[1].click()
    assert rendered[-1] is main and main["weapon_set_views"]["shown"] == 1

    overlay.update_result_in_place(9, main)                  # a rescore keeps the picked set
    assert rendered[-1] is main and panel._weapon_set_buttons[1].isChecked()

    overlay.show_result(10, {"build": {"weapon_set": 1}, "request_meta": {"request_id": 10}})
    assert panel.weapon_set_tab_numbers == [] and panel.weapon_set_hint_text == ""


def _pending_views() -> dict[str, Any]:
    views = _views()
    views["recommended"] = 1
    views["tabs"][1] = {**views["tabs"][1], "status": STATUS_PENDING, "verdict": "", "verdict_label": "",
                        "skill": "", "message": "Checking weapon set ii…"}
    views["results"] = {}
    views["pending"] = True
    return views


def test_the_tabs_fill_in_where_they_are_when_the_other_sets_arrive(monkeypatch, widgets) -> None:
    overlay, rendered = _overlay(monkeypatch, widgets)
    monkeypatch.setattr(overlay._visibility, "_requested_visible", True)     # _position_and_show is stubbed
    main = {"build": {"weapon_set": 1}, "request_meta": {"request_id": 9}, "weapon_set_views": _pending_views()}
    overlay.show_result(9, main)
    panel = overlay._panel
    button = panel._weapon_set_buttons[2]
    assert not button.isEnabled() and button.property("pending") == "true" and "Checking" in button.toolTip()
    assert panel.weapon_set_hint_text == ""
    renders = len(rendered)

    overlay.update_weapon_set_views(8, _views())             # an older check's sets: ignored
    assert panel._weapon_set_buttons[2].property("pending") == "true"

    overlay.update_weapon_set_views(9, _views())
    assert len(rendered) == renders                          # the main set's result is not repainted
    assert panel._weapon_set_buttons[1].isChecked() and panel._weapon_set_buttons[2].isEnabled()
    assert panel._weapon_set_buttons[2].property("recommended") == "true"
    assert panel.weapon_set_hint_text.startswith("Better in Set II")
    assert main["weapon_set_views"]["shown"] == 1 and not main["weapon_set_views"].get("pending")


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


def _run_ring_check(worker, request_id: int = 3) -> list[tuple[int, Any, Any]]:
    from exilelens.app.controller import EvaluationRequest

    emissions: list[tuple[int, Any, Any]] = []
    worker.finished_eval.connect(lambda rid, payload, error: emissions.append((rid, payload, error)))
    worker.run_evaluation(EvaluationRequest(
        request_id=request_id, raw_text=RING_TEXT_FOR_WORKER(), content_hash="hash", clipboard_received_ms=1.0,
        copy_timestamp=2.0, baseline_generation=1, presentation_generation=1,
    ))
    return emissions


def RING_TEXT_FOR_WORKER() -> str:  # noqa: N802 - a lazy constant (the recording module is test-only)
    from tests.bridge_recording import RING_TEXT

    return RING_TEXT


def test_the_worker_only_plans_the_other_sets_after_the_main_restore(monkeypatch) -> None:
    import exilelens.app.controller_worker as controller_worker
    from exilelens.app.controller import _EvaluationWorker
    from tests.bridge_recording import BUILD
    from tests.fake_engine import FakeEngine

    engine = FakeEngine.replaying_bridge()
    seen: dict[str, Any] = {}

    def spy(result, engine_arg):
        seen["finalized_before"] = engine.finalize_calls
        return {"tabs": [], "pending": True}

    monkeypatch.setattr(controller_worker, "plan_weapon_set_views", spy)
    monkeypatch.setattr(controller_worker, "measure_weapon_set_views",
                        lambda *a, **k: pytest.fail("the Item Check path never measures the other sets"))
    worker = _EvaluationWorker()
    worker.configure(engine, str(BUILD), "MAP")
    ((_, payload, error),) = _run_ring_check(worker)

    assert error is None and payload[0]["weapon_set_views"] == {"tabs": [], "pending": True}
    assert seen["finalized_before"] == 1                      # the main transaction was restored and verified first


def test_a_failure_of_the_plan_still_delivers_the_main_result(monkeypatch) -> None:
    import exilelens.app.controller_worker as controller_worker
    from exilelens.app.controller import _EvaluationWorker
    from tests.bridge_recording import BUILD
    from tests.fake_engine import FakeEngine

    def broken(result, engine_arg):
        raise RuntimeError("bug")

    monkeypatch.setattr(controller_worker, "plan_weapon_set_views", broken)
    worker = _EvaluationWorker()
    worker.configure(FakeEngine.replaying_bridge(), str(BUILD), "MAP")
    ((_, payload, error),) = _run_ring_check(worker, 4)
    assert error is None and payload[0]["slot_comparisons"] and "weapon_set_views" not in payload[0]


def _weapon_sets_request(planned: dict[str, Any], main: dict[str, Any]):
    from exilelens.app.controller_worker import WeaponSetsRequest

    return WeaponSetsRequest(
        request_id=21, parent_request_id=9, content_hash="hash", item_raw=WEAPON_TEXT, planned=planned,
        main_snapshot=main, baseline_generation=4, presentation_generation=2,
    )


def test_the_worker_measures_the_other_sets_never_deferred_and_reports_them(monkeypatch) -> None:
    import exilelens.app.controller_worker as controller_worker
    from exilelens.app.controller import _EvaluationWorker

    engine = StubEngine(count=2)
    main = _result(1, "MINOR_DOWNGRADE", 30)
    planned = plan_weapon_set_views(main, engine)
    calls: list[dict[str, Any]] = []

    def evaluate_item(raw, engine_arg, **kwargs):
        calls.append(kwargs)
        return _result(engine.current, "MEANINGFUL_UPGRADE", 80)

    monkeypatch.setattr(controller_worker, "evaluate_item", evaluate_item)
    worker = _EvaluationWorker()
    worker._engine = engine
    emissions: list[tuple[int, Any, Any]] = []
    worker.finished_weapon_sets.connect(lambda rid, payload, error: emissions.append((rid, payload, error)))
    worker.run_weapon_sets(_weapon_sets_request(planned, main))

    ((request_id, payload, error),) = emissions
    assert request_id == 21 and error is None
    assert payload["parent_request_id"] == 9 and payload["baseline_generation"] == 4
    views = payload["views"]
    assert views["recommended"] == 2 and not views["pending"] and not views["cancelled"]
    assert len(calls) == 1 and "defer_restore" not in calls[0] and calls[0]["offense_coverage"] is None
    assert planned["pending"] is True                          # the request's plan is not changed


def test_the_worker_stops_between_sets_when_a_newer_item_check_waits(monkeypatch) -> None:
    import exilelens.app.controller_worker as controller_worker
    from exilelens.app.controller import _EvaluationWorker

    engine = StubEngine(count=3)
    main = _result(1)
    monkeypatch.setattr(controller_worker, "evaluate_item", lambda raw, e, **k: _result(engine.current))
    worker = _EvaluationWorker()
    worker._engine = engine
    asked: list[int] = []
    worker.yield_probe = lambda: asked.append(1) or len(asked) > 1   # set II runs, then a new Shift+C arrives
    emissions: list[Any] = []
    worker.finished_weapon_sets.connect(lambda rid, payload, error: emissions.append(payload))
    worker.run_weapon_sets(_weapon_sets_request(plan_weapon_set_views(main, engine), main))

    views = emissions[0]["views"]
    tabs = {tab["weapon_set"]: tab for tab in views["tabs"]}
    assert views["cancelled"] is True and tabs[3]["status"] == STATUS_SKIPPED and "newer Item Check" in tabs[3]["message"]
    assert "view:3" not in engine.calls and engine.current == 1


# --- plan / measure / merge ----------------------------------------------------------------------------------------


def test_the_plan_needs_one_context_call_and_leaves_the_other_sets_pending() -> None:
    engine = StubEngine(count=3, weapons={"Weapon 1": _weapon("Main Sword"), "Weapon 1 Swap": _weapon("Swap Bow")})
    main = _result(1, "MINOR_DOWNGRADE", 30)
    planned = plan_weapon_set_views(main, engine)

    assert engine.calls == []                                  # no view, no slot check, no evaluation
    tabs = {tab["weapon_set"]: tab for tab in planned["tabs"]}
    assert tabs[1]["status"] == STATUS_OK and tabs[1]["verdict"] == "MINOR_DOWNGRADE"
    assert tabs[2]["status"] == STATUS_PENDING and tabs[3]["status"] == STATUS_EMPTY
    assert planned["recommended"] == 1 and planned["pending"] is True and planned["results"] == {}

    only_empty = plan_weapon_set_views(main, StubEngine(count=2, weapons={"Weapon 1": _weapon("Main Sword")}))
    assert only_empty["pending"] is False                    # nothing to measure later


def test_a_stop_while_a_view_is_open_closes_it_without_measuring() -> None:
    engine = StubEngine(count=2)
    main = _result(1)
    answers = iter([False, True])                            # before the set: go on; once the view is open: stop
    views = measure_weapon_set_views(
        plan_weapon_set_views(main, engine), main, engine, _evaluator(engine, {2: _result(2)}),
        should_stop=lambda: next(answers),
    )
    assert views["cancelled"] is True
    assert {tab["weapon_set"]: tab["status"] for tab in views["tabs"]}[2] == STATUS_SKIPPED
    assert engine.calls == ["fits:2", "view:2", "view:None"] and engine.current == 1


def test_merge_keeps_the_set_on_screen_and_happens_once() -> None:
    main = {"weapon_set_views": {**_pending_views(), "shown": 1}}
    complete = _views()
    assert merge_weapon_set_views(main, complete) is True
    assert main["weapon_set_views"]["shown"] == 1 and main["weapon_set_views"]["recommended"] == 2
    assert "shown" not in complete                           # the measured views are not changed
    assert merge_weapon_set_views(main, _views()) is False     # already complete
    assert merge_weapon_set_views({}, _views()) is False       # no tabs at all


def test_the_hint_names_the_best_set_only_when_another_one_is_on_screen() -> None:
    views = _views()
    assert weapon_set_hint(views, 1) == {"weapon_set": 2, "text": "Better in Set II: MEANINGFUL UPGRADE",
                                         "verdict": "MEANINGFUL_UPGRADE"}
    assert weapon_set_hint(views, 2) is None
    assert weapon_set_hint(_pending_views(), 1) is None
    assert weapon_set_hint(None, 1) is None


# --- lane and controller --------------------------------------------------------------------------------------------


def test_the_other_sets_wait_behind_an_item_check_and_yield_to_a_new_one() -> None:
    from types import SimpleNamespace

    from exilelens.app.scheduler import BoundedEvaluationScheduler

    started: list[Any] = []
    scheduler = BoundedEvaluationScheduler(started.append)
    gameplay = SimpleNamespace(request_id=1, kind="gameplay")
    sets = SimpleNamespace(request_id=2, kind="weapon_sets", priority=85)
    tree = SimpleNamespace(request_id=3, kind="tree_node")
    scheduler.submit(gameplay)
    scheduler.submit(tree)
    scheduler.submit(sets)
    assert [r.request_id for r in scheduler.queued] == [2, 3]   # before background tree work
    scheduler.complete(gameplay)
    assert scheduler.active is sets and not scheduler.yield_requested
    scheduler.submit(SimpleNamespace(request_id=4, kind="gameplay"))
    assert scheduler.yield_requested                           # the running sets stop between steps
    scheduler.submit(SimpleNamespace(request_id=5, kind="weapon_sets", priority=85))
    assert scheduler.discard_queued_kind("weapon_sets") == 1
    assert [r.request_id for r in scheduler.queued] == [4, 3]


class _Signal:
    def __init__(self) -> None:
        self.emitted: list[tuple[Any, ...]] = []

    def emit(self, *args: Any) -> None:
        self.emitted.append(args)


def _controller(last_result: dict[str, Any] | None, cached: dict[str, Any] | None = None):
    from types import SimpleNamespace

    from exilelens.app.scheduler import BoundedEvaluationScheduler
    from exilelens.items.result_cache import EvaluationResultCache

    started: list[Any] = []
    cache = EvaluationResultCache()
    if cached is not None:
        cache.put("key:hash", cached)
    ids = iter(range(100, 200))
    lane = SimpleNamespace(
        engine=object(), scheduler=BoundedEvaluationScheduler(started.append), next_request_id=lambda: next(ids),
        sync_pending_request_id=lambda: None,
    )
    return SimpleNamespace(
        lane=lane, started=started, _baseline_generation=4, _last_result=last_result, _result_cache=cache,
        _evaluation_cache_key=lambda content_hash: f"key:{content_hash}", weapon_set_views_ready=_Signal(),
    )


def _pending_result(request_id: int = 9) -> dict[str, Any]:
    main = _result(1, "MINOR_DOWNGRADE", 30)
    main["raw_input"]["content_hash"] = "hash"
    main["request_meta"] = {"request_id": request_id, "presentation_generation": 2}
    main["weapon_set_views"] = {**_pending_views(), "shown": 1}
    return main


def test_the_controller_schedules_one_copy_of_the_other_sets_after_the_result() -> None:
    from exilelens.app.controller_items import ItemCheckMixin

    main = _pending_result()
    ctl = _controller(main)
    ItemCheckMixin._maybe_schedule_weapon_sets(ctl, 9, main)
    (request,) = ctl.started
    assert request.kind == "weapon_sets" and request.parent_request_id == 9 and request.baseline_generation == 4
    assert request.planned == main["weapon_set_views"] and request.planned is not main["weapon_set_views"]
    assert request.main_snapshot["slot_comparisons"] == main["slot_comparisons"]

    ItemCheckMixin._maybe_schedule_weapon_sets(ctl, 10, _pending_result(10))   # queued behind the running one
    ItemCheckMixin._maybe_schedule_weapon_sets(ctl, 11, _pending_result(11))   # replaces the queued one
    assert [r.parent_request_id for r in ctl.lane.scheduler.queued] == [11]

    done = _result(1)
    done["weapon_set_views"] = _views()
    ItemCheckMixin._maybe_schedule_weapon_sets(ctl, 12, done)                # nothing pending: nothing to do
    assert [r.parent_request_id for r in ctl.lane.scheduler.queued] == [11]


def _finished(views: dict[str, Any], *, parent: int = 9, generation: int = 4) -> dict[str, Any]:
    return {"parent_request_id": parent, "content_hash": "hash", "views": views, "baseline_generation": generation,
            "presentation_generation": 2}


def test_the_controller_fills_the_shown_result_and_the_cache_when_the_sets_arrive() -> None:
    from exilelens.app.controller_items import ItemCheckMixin

    main = _pending_result()
    ctl = _controller(main, cached=_pending_result())
    ItemCheckMixin._on_weapon_sets_finished(ctl, 21, _finished(_views()), None)

    assert main["weapon_set_views"]["recommended"] == 2 and main["weapon_set_views"]["shown"] == 1
    ((parent, views),) = ctl.weapon_set_views_ready.emitted
    assert parent == 9 and views is main["weapon_set_views"]
    assert not ctl._result_cache.get("key:hash")["weapon_set_views"].get("pending")


@pytest.mark.parametrize("case", ["older_check", "other_build", "cancelled", "error"])
def test_late_or_partial_sets_never_reach_the_screen_or_the_cache_as_final(case) -> None:
    from exilelens.app.controller_items import ItemCheckMixin

    main = _pending_result(10)
    ctl = _controller(main, cached=_pending_result())
    views = {**_views(), "cancelled": case == "cancelled"}
    payload = _finished(views, generation=3 if case == "other_build" else 4)
    ItemCheckMixin._on_weapon_sets_finished(ctl, 21, None if case == "error" else payload,
                                             RuntimeError("x") if case == "error" else None)

    assert ctl.weapon_set_views_ready.emitted == []           # the result on screen is a newer check (10)
    assert main["weapon_set_views"]["pending"] is True
    cached_views = ctl._result_cache.get("key:hash")["weapon_set_views"]
    if case == "older_check":
        assert cached_views["recommended"] == 2                # the older item's cache entry is complete now
    else:
        assert cached_views["pending"] is True                 # measured again on a later copy of the item
