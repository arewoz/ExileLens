"""Item Check (Shift+C) names an administrator mismatch when the game did not answer the copy.

Windows drops keys that a normal program sends to a program running as administrator, so a player whose game (or
Steam) runs as administrator gets "Could not read hovered item." (EL-CHK-013) for every item. The capture now checks
elevation when the clipboard never changed and says what to do.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from exilelens.app.price_check_capture import (
    CAPTURE_FAILED_MESSAGE,
    ELEVATION_MISMATCH_MESSAGE,
    ELEVATION_UNKNOWN_MESSAGE,
    PriceCheckCaptureCoordinator,
)


def _app():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def _timed_out_capture(status) -> tuple[list[tuple[int, str]], int]:
    _app()
    calls = {"elevation": 0}

    def elevation():
        calls["elevation"] += 1
        if isinstance(status, Exception):
            raise status
        return status

    coordinator = PriceCheckCaptureCoordinator(
        send_copy=lambda: True,
        read_sequence=lambda: 1,  # the game never copies: the sequence does not advance
        read_text=lambda: "",
        is_poe_foreground_fn=lambda: True,
        elevation_status_fn=elevation,
    )
    failed: list[tuple[int, str]] = []
    coordinator.capture_failed.connect(lambda request_id, message: failed.append((request_id, message)))
    assert coordinator.begin_capture((10, 20), request_id=9) == 9
    coordinator._timeout_timer.setProperty("capture_id", 9)
    coordinator._on_timeout()
    coordinator.shutdown()
    return failed, calls["elevation"]


@pytest.mark.parametrize(
    ("status", "message"),
    [
        (SimpleNamespace(mismatch=True, app_elevated=False, poe_elevated=True), ELEVATION_MISMATCH_MESSAGE),
        (SimpleNamespace(mismatch=True, app_elevated=False, poe_elevated=None), ELEVATION_UNKNOWN_MESSAGE),
        (SimpleNamespace(mismatch=False, app_elevated=False, poe_elevated=False), CAPTURE_FAILED_MESSAGE),
        (RuntimeError("no access"), CAPTURE_FAILED_MESSAGE),
    ],
    ids=["game-is-admin", "game-unreadable", "same-level", "check-fails"],
)
def test_a_copy_the_game_never_answered_names_an_admin_mismatch(status, message) -> None:
    failed, checks = _timed_out_capture(status)
    assert failed == [(9, message)]
    assert checks == 1


def test_the_hint_starts_with_the_usual_error_and_says_what_to_do() -> None:
    assert CAPTURE_FAILED_MESSAGE == "Could not read hovered item."
    for message in (ELEVATION_MISMATCH_MESSAGE, ELEVATION_UNKNOWN_MESSAGE):
        assert message.startswith(CAPTURE_FAILED_MESSAGE)
        assert "administrator" in message and "ExileLens" in message
