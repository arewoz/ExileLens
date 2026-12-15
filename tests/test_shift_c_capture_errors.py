"""Shift+C failures, deferred checks and rescored results on the real controller and the real overlay.

The Shift+C hotkey numbers its captures itself, Item Check numbers its requests on the PoB lane. A failed capture used
to reach the player under its capture id, which is older than the last Item Check after the first successful one, so
the message was dropped as superseded. Only the PoB engine is fake here: ids, scheduler, worker thread, signals and the
overlay's visibility state are the production ones.
"""

from __future__ import annotations

import threading
import time
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from PySide6.QtWidgets import QApplication

from exilelens.app import controller_worker
from exilelens.app.build_state import BuildState
from exilelens.app.controller_items import OWNED_CAPTURE_NOT_ITEM_MESSAGE
from exilelens.app.main import ExileLensApp
from exilelens.app.price_check_capture import CAPTURE_FAILED_MESSAGE, ELEVATION_MISMATCH_MESSAGE
from exilelens.items.language_detect import UNSUPPORTED_LANGUAGE_TITLE
from exilelens.items.raw_input import RawItemInput
from exilelens.platform.windows.mouse_hook import apply_observed_click
from exilelens.ui.overlay import OverlayWindow
from exilelens.ui.overlay_visibility import OverlayHideReason, OverlayShowReason, OverlayVisibilityState
from tests.test_shift_c_non_item_language import GERMAN_ITEM
from tests.test_stale_build_reload_controller import _item, _ready_controller, _write_build

pytestmark = pytest.mark.itemcheck


class _Rig:
    """The controller with its fake engine, the overlay, and the app shell's Item Check wiring between them."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.controller, self.engine, self.build, _ = _ready_controller(tmp_path, monkeypatch)
        controller = self.controller
        # The shared helper stubs these two; everything here is about what they do.
        del controller._submit_evaluation_request
        del controller._begin_eval_feedback
        monkeypatch.setattr(controller_worker, "evaluate_item", self._evaluate)
        controller._configure_worker()
        self.evaluation_gate = threading.Event()
        self.evaluation_gate.set()
        self.load_gate = threading.Event()
        self.load_gate.set()
        load_build = self.engine.load_build

        def gated_load(*args: Any, **kwargs: Any) -> dict:
            assert self.load_gate.wait(15)
            return load_build(*args, **kwargs)

        self.engine.load_build = gated_load  # type: ignore[method-assign]

        self.overlay = OverlayWindow(controller.settings)
        self.painted: list[str] = []
        render = self.overlay._render_presentation

        def record_render(model: dict[str, Any], *, result: dict[str, Any] | None = None) -> None:
            self.painted.append(str((result or {}).get("value_profile")))
            render(model, result=result)

        self.overlay._render_presentation = record_render  # type: ignore[method-assign]
        shell = SimpleNamespace(settings=controller.settings, overlay=self.overlay, controller=controller)
        controller.evaluation_started.connect(partial(ExileLensApp._on_eval_started, shell))
        controller.analyzing.connect(self.overlay.show_analyzing)
        controller.evaluation_warming.connect(self.overlay.show_warming)
        controller.evaluation_timeout.connect(self.overlay.show_timeout)
        controller.evaluation_finished.connect(partial(ExileLensApp._on_eval_finished, shell))
        controller.evaluation_error.connect(partial(ExileLensApp._on_evaluation_error, shell))
        controller.evaluation_titled_error.connect(self.overlay.show_titled_error)
        controller.presentation_invalidated.connect(partial(ExileLensApp._on_presentation_invalidated, shell))
        controller.last_result_rescored.connect(partial(ExileLensApp._on_result_rescored, shell))

        self.finished: list[int] = []
        self.errors: list[tuple[int, str]] = []
        self.titled: list[tuple[int, str, str]] = []
        controller.evaluation_finished.connect(lambda request_id, _result: self.finished.append(request_id))
        controller.evaluation_error.connect(lambda request_id, message: self.errors.append((request_id, message)))
        controller.evaluation_titled_error.connect(
            lambda request_id, title, message: self.titled.append((request_id, title, message))
        )

    def _evaluate(self, text: str, _engine: Any, **kwargs: Any) -> dict[str, Any]:
        assert self.evaluation_gate.wait(15)
        return {
            "raw_input": {"raw_text": text, "content_hash": RawItemInput.from_text(text).content_hash},
            "pob_parse": {"display_name": "Reload Test Ring"},
            "slot_comparisons": [],
            "recommendation": {},
            "value_profile": kwargs.get("value_profile"),
        }

    def wait(self, condition, what: str, timeout: float = 15.0) -> None:
        app = QApplication.instance()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            app.processEvents()
            if condition():
                return
            time.sleep(0.005)
        raise AssertionError(f"timed out waiting for {what}; errors={self.errors}")

    def check_item(self, name: str = "Reload Test Ring") -> int:
        before = len(self.finished)
        request_id = self.controller.submit_clipboard_text(_item(name), copy_anchor_screen_px=(100, 200))
        assert request_id is not None
        self.wait(lambda: len(self.finished) > before, "the Item Check result")
        assert self.finished[-1] == request_id and self.errors == []
        return request_id

    def close(self) -> None:
        self.load_gate.set()
        self.evaluation_gate.set()
        self.controller.shutdown()
        self.overlay.dismiss()
        self.overlay.deleteLater()


@pytest.fixture
def rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    built = _Rig(tmp_path, monkeypatch)
    yield built
    built.close()


# ------------------------------------------------------------------------------------------- failed Shift+C captures


def test_a_failed_capture_is_shown_after_a_successful_item_check(rig: _Rig) -> None:
    rig.check_item("First Ring")
    last = rig.check_item("Second Ring")

    rig.controller.price_check_capture.capture_failed.emit(1, CAPTURE_FAILED_MESSAGE)

    [(request_id, message)] = rig.errors
    assert message == CAPTURE_FAILED_MESSAGE
    assert request_id > last, "the failure is the newest Item Check, not capture number 1"
    assert rig.controller.latest_request_id == request_id
    assert rig.overlay.requested_visible
    assert rig.overlay._latest_item_request_id == request_id
    # The next check is newer than the failure and is shown normally.
    rig.errors.clear()
    assert rig.check_item("Third Ring") > request_id


def test_a_non_item_copy_is_shown_after_a_successful_item_check(rig: _Rig) -> None:
    last = rig.check_item()
    rig.controller.price_check_capture.capture_not_item.emit(1, "hello there")
    [(request_id, message)] = rig.errors
    assert message == OWNED_CAPTURE_NOT_ITEM_MESSAGE and request_id > last


def test_the_language_notice_is_shown_after_a_successful_item_check(rig: _Rig) -> None:
    last = rig.check_item()
    rig.controller.price_check_capture.capture_not_item.emit(1, GERMAN_ITEM)
    [(request_id, title, message)] = rig.titled
    assert request_id > last and title == UNSUPPORTED_LANGUAGE_TITLE and "German" in message
    assert rig.errors == [] and rig.overlay.requested_visible


def test_the_administrator_mismatch_is_shown_after_a_successful_item_check(rig: _Rig) -> None:
    last = rig.check_item()
    capture = rig.controller.price_check_capture
    capture._foreground_match_fn = lambda: {"accepted": True, "current_hwnd": 5, "current_pid": 6}
    capture._read_sequence = lambda: 41  # the game never answers: Windows dropped the keys
    capture._send_copy = lambda: True
    capture._elevation_status_fn = lambda: SimpleNamespace(mismatch=True, app_elevated=False, poe_elevated=True)

    assert capture.begin_capture((640, 480), request_id=1) == 1
    capture._on_timeout()

    [(request_id, message)] = rig.errors
    assert message == ELEVATION_MISMATCH_MESSAGE and request_id > last
    # The error opens next to the item of the failed capture, not next to the previous one.
    assert rig.controller.copy_anchor_for_request(request_id) == (640, 480)
    # The capture's own number is not an Item Check id: request 1 keeps its anchor.
    assert rig.controller.copy_anchor_for_request(last) == (100, 200)


def test_an_empty_clipboard_press_reports_the_request_it_shows(rig: _Rig) -> None:
    rig.check_item()
    returned = rig.controller.check_copied_item("", sequence=9)
    [(request_id, _message)] = rig.errors
    assert returned == request_id == rig.controller.latest_request_id


# --------------------------------------------------------------------------------- checks deferred by a build reload


def _click(rig: _Rig) -> None:
    apply_observed_click(overlay=rig.overlay, controller=rig.controller)


def _close_button(rig: _Rig) -> None:
    rig.overlay.dismiss()


def _escape(rig: _Rig) -> None:
    rig.overlay.dismiss(reason=OverlayHideReason.ESCAPE)


def _defer_behind_reload(rig: _Rig) -> int:
    """Start a reload that cannot finish yet and press Shift+C while it runs."""
    rig.load_gate.clear()
    _write_build(rig.build, "changed-build-with-another-size")
    rig.controller.load_build_async(str(rig.build), context="MAP")
    assert rig.controller.build_info.state in {BuildState.RELOADING, BuildState.LOADING}
    request_id = rig.controller.submit_clipboard_text(_item(), copy_anchor_screen_px=(100, 200))
    assert rig.controller._deferred_evaluation is not None
    assert rig.overlay.requested_visible, "the player sees that the check is waiting"
    return request_id


@pytest.mark.parametrize("dismiss", [_click, _close_button, _escape])
def test_a_deferred_check_does_not_reopen_an_overlay_the_player_dismissed(rig: _Rig, dismiss) -> None:
    request_id = _defer_behind_reload(rig)
    dismiss(rig)
    assert not rig.overlay.requested_visible

    shown: list[bool] = []
    for signal in (rig.controller.evaluation_started, rig.controller.analyzing, rig.controller.evaluation_finished):
        signal.connect(lambda *_args: shown.append(rig.overlay.requested_visible))
    rig.load_gate.set()
    rig.wait(lambda: rig.finished == [request_id], "the deferred result")

    assert shown and not any(shown), "the overlay never opened, not even for the placeholder"
    assert not rig.overlay.requested_visible and rig.overlay.isHidden()
    assert rig.controller._last_result is not None, "the result itself is kept"
    # A new press is a new check and opens the overlay.
    rig.check_item("Next Ring")
    assert rig.overlay.requested_visible


def test_a_deferred_check_still_shows_its_result_when_it_was_not_dismissed(rig: _Rig) -> None:
    request_id = _defer_behind_reload(rig)
    rig.load_gate.set()
    rig.wait(lambda: rig.finished == [request_id], "the deferred result")
    assert rig.overlay.requested_visible and rig.painted


def test_a_reload_started_by_the_check_itself_does_not_count_as_a_dismissal(rig: _Rig) -> None:
    """The reload transaction invalidates the presentation and hides the placeholder; the player did not."""
    _write_build(rig.build, "changed-build-with-another-size")
    request_id = rig.controller.submit_clipboard_text(_item(), copy_anchor_screen_px=(100, 200))
    assert rig.controller._deferred_evaluation is not None
    rig.wait(lambda: rig.finished == [request_id], "the deferred result")
    assert rig.overlay.requested_visible and rig.painted


def test_a_dismissal_survives_the_reload_hiding_the_overlay_afterwards() -> None:
    state = OverlayVisibilityState()
    state.authorize(OverlayShowReason.EXPLICIT_ITEM_CHECK, 4)
    assert state.request_show(OverlayShowReason.EXPLICIT_ITEM_CHECK, 4)
    state.request_hide(OverlayHideReason.CLICK_THROUGH, 4)
    state.request_hide(OverlayHideReason.PRESENTATION_INVALIDATED, 4)

    state.authorize(OverlayShowReason.EXPLICIT_ITEM_CHECK, 4)
    assert not state.request_show(OverlayShowReason.EXPLICIT_ITEM_CHECK, 4)
    assert not state.request_show(OverlayShowReason.RESULT_READY, 4)

    state.authorize(OverlayShowReason.EXPLICIT_ITEM_CHECK, 5)
    assert state.request_show(OverlayShowReason.RESULT_READY, 5)


# ------------------------------------------------------------------------------------- results of an older generation


def test_a_result_of_an_invalidated_presentation_is_kept_but_not_shown(rig: _Rig) -> None:
    rig.evaluation_gate.clear()
    request_id = rig.controller.submit_clipboard_text(_item(), copy_anchor_screen_px=(100, 200))
    rig.controller.invalidate_presentation()
    generation = rig.controller.presentation_generation
    # Another surface (a price check) opened the overlay meanwhile: the dismissal latch alone does not stop the result.
    rig.overlay.authorize_show(request_id + 1, OverlayShowReason.EXPLICIT_PRICE_CHECK)
    rig.evaluation_gate.set()
    rig.wait(lambda: rig.finished == [request_id], "the result")

    assert rig.painted == [] and not rig.overlay.requested_visible
    assert rig.overlay._presentation_generation == generation, "a stale result must not turn the generation back"
    assert rig.controller._last_result is not None


# --------------------------------------------------------------------------------------------- rescoring one result


def test_consecutive_value_profile_changes_are_both_painted(rig: _Rig) -> None:
    request_id = rig.check_item()
    rig.painted.clear()

    assert rig.controller.select_value_profile("MAPPING") is not None
    assert rig.controller.select_value_profile("BOSSING") is not None
    assert rig.controller.select_value_profile("BALANCED") is not None

    assert rig.painted == ["MAPPING", "BOSSING", "BALANCED"]
    assert rig.overlay._latest_item_request_id == request_id, "a rescore is not a new request"
