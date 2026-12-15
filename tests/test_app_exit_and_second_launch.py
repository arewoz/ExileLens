"""APP-12: quitting is bounded on every path, and a launch during the shutdown waits instead of offering to kill it."""

from __future__ import annotations

import os
import threading
import time
from types import SimpleNamespace

import pytest

import exilelens.app.instance_ipc as instance_ipc
import exilelens.app.main as main_module
from exilelens.app.main import ExileLensApp
from exilelens.app.single_instance import InstanceLock


# --- the exit watchdog ----------------------------------------------------------------------------------------------------


def _app(shutdown_primary) -> SimpleNamespace:  # noqa: ANN001
    app = SimpleNamespace(_shutdown_done=False, _primary_instance=True, _exit_watchdog=None)
    app._arm_exit_watchdog = lambda: ExileLensApp._arm_exit_watchdog(app)
    app._shutdown_primary = shutdown_primary
    return app


def test_a_shutdown_that_hangs_outside_about_to_quit_is_still_ended(monkeypatch) -> None:
    """A quit over IPC and the update restart run shutdown() before Qt quits: the watchdog must already run then."""
    forced = threading.Event()
    monkeypatch.setattr(main_module, "_force_exit", forced.set)
    monkeypatch.setattr(main_module, "_EXIT_WATCHDOG_S", 0.05)
    app = _app(lambda: forced.wait(5.0))      # a teardown step that never returns by itself

    ExileLensApp.shutdown(app)
    assert forced.is_set()


def test_a_finished_shutdown_disarms_its_own_watchdog(monkeypatch) -> None:
    forced: list[int] = []
    monkeypatch.setattr(main_module, "_force_exit", lambda: forced.append(1))
    seen: list[object] = []
    app = _app(lambda: seen.append(app._exit_watchdog))

    ExileLensApp.shutdown(app)
    assert seen and seen[0] is not None, "armed while teardown ran"
    assert app._exit_watchdog is None
    assert not seen[0].is_alive() or seen[0].finished.is_set()
    assert forced == []


def test_the_about_to_quit_watchdog_outlives_shutdown(monkeypatch) -> None:
    """On aboutToQuit the watchdog also covers the interpreter's exit after shutdown(): shutdown must not cancel it."""
    monkeypatch.setattr(main_module, "_force_exit", lambda: None)
    app = _app(lambda: None)
    app.shutdown = lambda: ExileLensApp.shutdown(app)
    ExileLensApp._on_about_to_quit(app)
    try:
        assert app._exit_watchdog is not None and app._exit_watchdog.is_alive()
    finally:
        app._exit_watchdog.cancel()


# --- a launch while the running copy shuts down ----------------------------------------------------------------------------


def test_a_closing_copy_marks_its_record(tmp_path) -> None:
    record = tmp_path / "instance.json"
    instance_ipc.write_instance_record(record)
    assert instance_ipc.read_instance_record(record).closing is False
    instance_ipc.mark_instance_closing(record)
    marked = instance_ipc.read_instance_record(record)
    assert marked.closing is True and marked.pid == os.getpid()


def test_a_record_of_another_process_is_never_marked(tmp_path) -> None:
    record = tmp_path / "instance.json"
    record.write_text('{"pid": 4, "exe": "other.exe", "started_at": 1}', encoding="utf-8")
    instance_ipc.mark_instance_closing(record)
    assert instance_ipc.read_instance_record(record).closing is False


def _second_launch(monkeypatch, *, record, locks):  # noqa: ANN001
    monkeypatch.setattr(main_module.sys, "argv", ["ExileLens.exe"])
    monkeypatch.setattr(main_module, "allow_foreground_activation", lambda: None)
    monkeypatch.setattr(main_module, "send_command", lambda *_args, **_kwargs: False)   # it answers nothing now
    monkeypatch.setattr(main_module, "read_instance_record", lambda: record)
    monkeypatch.setattr(main_module, "acquire_single_instance_lock", lambda: locks.pop(0))
    monkeypatch.setattr(instance_ipc, "CLOSING_INSTANCE_POLL_S", 0.0)

    class NoDialog:
        Icon = SimpleNamespace(Warning=0)

        def __init__(self, *_args, **_kwargs) -> None:
            raise AssertionError("offered to end a copy that is only closing")

    monkeypatch.setattr(main_module, "QMessageBox", NoDialog)
    return SimpleNamespace()


def test_a_launch_during_shutdown_waits_and_starts_as_the_instance(monkeypatch) -> None:
    closing = instance_ipc.InstanceRecord(pid=4242, exe="ExileLens.exe", started_at=1.0, closing=True)
    acquired = InstanceLock(True, "acquired")
    locks = [InstanceLock(False, "held"), InstanceLock(False, "held"), acquired]
    app = _second_launch(monkeypatch, record=closing, locks=locks)

    assert ExileLensApp._handle_second_instance(app) is None
    assert app._instance_lock is acquired and locks == []


def test_a_closing_copy_that_never_exits_still_gets_the_offer(monkeypatch) -> None:
    closing = instance_ipc.InstanceRecord(pid=4242, exe="ExileLens.exe", started_at=1.0, closing=True)
    held = InstanceLock(False, "held")
    app = _second_launch(monkeypatch, record=closing, locks=[held] * 1000)
    monkeypatch.setattr(instance_ipc, "CLOSING_INSTANCE_WAIT_S", 0.02)
    monkeypatch.setattr(instance_ipc, "CLOSING_INSTANCE_POLL_S", 0.005)

    started = time.monotonic()
    with pytest.raises(AssertionError, match="offered to end"):
        ExileLensApp._handle_second_instance(app)
    assert time.monotonic() - started < 5.0


def test_quit_while_the_copy_already_closes_succeeds(monkeypatch) -> None:
    closing = instance_ipc.InstanceRecord(pid=4242, exe="ExileLens.exe", started_at=1.0, closing=True)
    _second_launch(monkeypatch, record=closing, locks=[])
    monkeypatch.setattr(main_module.sys, "argv", ["ExileLens.exe", instance_ipc.QUIT_ARG])
    assert ExileLensApp._handle_second_instance(SimpleNamespace()) == 0


# --- dead wiring ------------------------------------------------------------------------------------------------------------


def test_item_check_hotkey_has_no_signals_nobody_emits() -> None:
    from exilelens.app.price_check_hotkey import PriceCheckHotkeyController

    assert not hasattr(PriceCheckHotkeyController, "poe_inactive")
    assert not hasattr(PriceCheckHotkeyController, "capture_blocked")
