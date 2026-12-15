"""The window keeps answering: restarting Path of Building, the setup dialog's connection test and the item history file.

Each of these used to do its slow part on the Qt thread: Reconnect pumped events for up to 180 s and then shut the worker
down, the setup dialog booted a whole worker, and every Item Check rewrote the history file in place.
"""

from __future__ import annotations

import json
import logging
import sys
import threading
import time
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

import exilelens.app.controller as controller_module
from exilelens.app import controller_items, controller_worker
from exilelens.app.build_state import BuildState
from exilelens.app.main import ExileLensApp
from exilelens.app.settings import AppSettings
from exilelens.config import PobConfig
from exilelens.engine import Engine, SubprocessWorkerClient
from exilelens.errors import PobBootFailed, WorkerUnhealthy
from exilelens.items import persistent_history
from exilelens.items.persistent_history import PersistentItemHistory
from exilelens.ui import settings_dialog
from exilelens.ui.settings_dialog import SetupDialog
from tests.test_perf01_async_build_load import _fake_boot
from tests.test_shift_c_capture_errors import _click, _Rig
from tests.test_stale_build_reload_controller import _item, _write_build
from tests.test_ui_settings_diagnostics_regroup import harness  # noqa: F401 - the dashboard fixture

pytestmark = pytest.mark.itemcheck

#: What a click may cost at most. The slow parts below take seconds, so the bound is generous on purpose.
PROMPT_S = 0.5


def _pump(predicate, what: str, timeout: float = 15.0) -> None:
    app = QApplication.instance()
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return
        time.sleep(0.005)
    raise AssertionError(f"timed out waiting for {what}")


# ------------------------------------------------------------------------------------- restarting Path of Building


class _RestartRig(_Rig):
    """The Item Check rig with an engine whose worker can be killed, replacement workers, and the app's reload on ready."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        super().__init__(tmp_path, monkeypatch)
        self.killed = threading.Event()
        self.shutdown_threads: list[str] = []
        self.engine.kill = self.killed.set  # type: ignore[attr-defined]
        self.engine.shutdown = lambda: self.shutdown_threads.append(threading.current_thread().name)  # type: ignore[method-assign]
        monkeypatch.setattr(controller_worker, "evaluate_item", self._killable_evaluate)

        self.boots = _fake_boot(monkeypatch)
        self.boot_folders: list[str] = []
        self.boot_gate = threading.Event()
        self.boot_gate.set()
        self.boot_error: Exception | None = None
        monkeypatch.setattr(controller_module, "validate_pob_path", self._validate)

        settings = self.controller.settings
        self.shell = SimpleNamespace(
            controller=self.controller,
            settings=settings,
            _startup_build_path=None,
            _resolve_startup_build_path=lambda: settings.build_path or None,
            _after_startup_build_load=lambda: None,
        )
        self.controller.engine_ready.connect(partial(ExileLensApp._on_engine_ready, self.shell))
        self.failures: list[str] = []
        self.controller.engine_failed.connect(self.failures.append)

    def _validate(self, config: PobConfig) -> None:
        self.boot_folders.append(str(config.pob_path))
        assert self.boot_gate.wait(15)
        if self.boot_error is not None:
            raise self.boot_error

    def _killable_evaluate(self, text: str, engine: Any, **kwargs: Any) -> dict[str, Any]:
        while engine is self.engine and not self.evaluation_gate.wait(0.01):
            if self.killed.is_set():
                raise WorkerUnhealthy("PoB worker process ended unexpectedly during 'evaluate_item_slots'", {})
        return self._evaluate(text, engine, **kwargs)

    def start_held_check(self) -> int:
        """An Item Check that is inside Path of Building and does not come back on its own."""
        self.evaluation_gate.clear()
        request_id = self.controller.submit_clipboard_text(_item(), copy_anchor_screen_px=(100, 200))
        assert self.controller.lane.scheduler.active.request_id == request_id
        return request_id

    def ready(self) -> bool:
        return self.controller.build_info.state is BuildState.READY and not self.controller.build_load_pending

    def close(self) -> None:
        self.boot_gate.set()
        self.killed.set()
        super().close()


@pytest.fixture
def rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    built = _RestartRig(tmp_path, monkeypatch)
    yield built
    built.close()


def test_restart_returns_at_once_and_the_interrupted_check_gets_its_result(rig: _RestartRig) -> None:
    request_id = rig.start_held_check()
    rig.boot_gate.clear()
    # The old restart waited for the call in flight: let it go after a while, so the failure is a number, not a hang.
    QTimer.singleShot(1500, rig.evaluation_gate.set)

    started = time.perf_counter()
    rig.controller.restart_engine()
    elapsed = time.perf_counter() - started

    assert elapsed < PROMPT_S
    assert rig.killed.is_set(), "the worker is stopped, not waited for"
    assert rig.controller.engine_booting and rig.controller.engine_status() == "starting"
    assert rig.controller.build_info.state is BuildState.LOADING
    assert rig.overlay.requested_visible, "the player still sees that the check is running"

    rig.boot_gate.set()
    rig.evaluation_gate.set()
    rig.wait(lambda: rig.finished == [request_id], "the interrupted check's result")
    assert rig.errors == [] and len(rig.boots) == 1
    assert rig.controller.engine is rig.boots[0]
    assert rig.controller.lane.recovery_attempted is False, "a restart is not a crash"
    assert rig.shutdown_threads and threading.main_thread().name not in rig.shutdown_threads


def test_a_window_closed_before_the_restart_stays_closed(rig: _RestartRig) -> None:
    request_id = rig.start_held_check()
    _click(rig)
    assert not rig.overlay.requested_visible
    QTimer.singleShot(1500, rig.evaluation_gate.set)
    rig.controller.restart_engine()
    assert not rig.overlay.requested_visible
    rig.evaluation_gate.set()
    rig.wait(lambda: rig.finished == [request_id], "the interrupted check's result")
    assert not rig.overlay.requested_visible


def test_a_second_restart_while_the_first_boots_starts_no_second_worker(rig: _RestartRig) -> None:
    rig.boot_gate.clear()
    rig.controller.restart_engine()
    rig.controller.restart_engine()
    rig.boot_gate.set()
    rig.wait(rig.ready, "the reloaded build")
    assert len(rig.boots) == 1 and rig.controller.engine is rig.boots[0]


def test_every_restart_kills_the_worker_it_replaces(rig: _RestartRig) -> None:
    rig.controller.restart_engine()
    rig.wait(rig.ready, "the first replacement")
    assert rig.killed.is_set() and not rig.boots[0].killed
    rig.controller.restart_engine()
    assert rig.boots[0].killed
    rig.wait(lambda: rig.ready() and rig.boots[0].shut_down, "the second replacement")
    assert rig.controller.engine is rig.boots[1] and not rig.boots[1].killed


def test_a_folder_chosen_while_the_worker_boots_is_the_one_used(rig: _RestartRig, tmp_path: Path) -> None:
    rig.boot_gate.clear()
    rig.controller.settings.pob_path = str(tmp_path / "first")
    rig.controller.restart_engine()
    _pump(lambda: rig.boot_folders, "the first boot")
    rig.controller.settings.pob_path = str(tmp_path / "second")
    rig.controller.restart_engine()
    rig.boot_gate.set()
    rig.wait(lambda: rig.ready() and len(rig.boots) == 2, "the worker of the second folder")
    assert rig.boot_folders == [str(tmp_path / "first"), str(tmp_path / "second")]
    assert rig.controller.engine is rig.boots[1]
    rig.wait(lambda: rig.boots[0].shut_down, "the unwanted worker to be released")


def test_a_build_that_was_loading_is_loaded_by_the_new_worker(rig: _RestartRig, tmp_path: Path) -> None:
    other = tmp_path / "other.xml"
    _write_build(other, "other-build")
    rig.load_gate.clear()
    rig.controller.change_build(str(other))
    rig.wait(lambda: rig.controller.lane.scheduler.active is not None, "the load to start")
    QTimer.singleShot(1500, rig.load_gate.set)

    started = time.perf_counter()
    rig.controller.restart_engine()
    assert time.perf_counter() - started < PROMPT_S

    rig.load_gate.set()
    rig.wait(rig.ready, "the new build")
    assert rig.controller.build_info.path == str(other.resolve())
    assert rig.controller.settings.build_path == str(other.resolve())
    assert rig.controller.engine is rig.boots[0] and rig.boots[0].loaded_source.path == str(other.resolve())


def test_a_restart_that_cannot_boot_answers_the_waiting_check(rig: _RestartRig) -> None:
    request_id = rig.start_held_check()
    rig.boot_error = PobBootFailed("lua would not boot")
    QTimer.singleShot(1500, rig.evaluation_gate.set)
    rig.controller.restart_engine()
    rig.wait(lambda: rig.failures, "the failed boot")
    [(failed_id, message)] = rig.errors
    assert failed_id == request_id and "lua would not boot" in message
    assert rig.controller.build_info.state is BuildState.FAILED
    assert rig.controller._deferred_evaluation is None
    assert not rig.controller.engine_booting


@pytest.mark.skipif(sys.platform != "win32", reason="the dashboard harness uses Windows-only capture helpers")
def test_reconnect_is_disabled_while_path_of_building_starts(harness) -> None:
    page = harness.window._settings_page
    harness.states["settings-top"](harness)
    harness.set_state("connecting")
    page.refresh_setup_status()
    assert page._reconnect_btn.isVisibleTo(page)
    harness.controller._engine_booting = True
    page.refresh_setup_status()
    assert not page._reconnect_btn.isEnabled()
    harness.controller._engine_booting = False
    page.refresh_setup_status()
    assert page._reconnect_btn.isEnabled()


# --------------------------------------------------------------------------------------------- killing the worker


#: Answers the first request (the boot ping) and then never again.
_HANGING_WORKER = """
import json, sys, time
line = json.loads(sys.stdin.readline())
print(json.dumps({"id": line["id"], "ok": True, "result": {}}), flush=True)
time.sleep(60)
"""


@pytest.fixture
def hanging_worker(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """Engines of this test run ``_HANGING_WORKER``; the fixture lists every client that started a process."""
    import os

    started: list[SubprocessWorkerClient] = []
    start = SubprocessWorkerClient.start

    def recording_start(self: SubprocessWorkerClient) -> None:
        started.append(self)
        start(self)

    monkeypatch.setattr(SubprocessWorkerClient, "start", recording_start)
    monkeypatch.setattr(
        SubprocessWorkerClient, "_command", lambda self: ([sys.executable, "-c", _HANGING_WORKER], dict(os.environ))
    )
    yield started
    for client in started:
        client.shutdown()


def test_kill_ends_the_call_in_flight_and_the_engine_never_restarts(hanging_worker, tmp_path: Path) -> None:
    engine = Engine(PobConfig(pob_path=tmp_path), use_subprocess=True)
    engine.start()
    errors: list[BaseException] = []

    def call() -> None:
        try:
            engine.get_metrics()
        except BaseException as exc:  # noqa: BLE001 - asserted below
            errors.append(exc)

    caller = threading.Thread(target=call)
    caller.start()
    time.sleep(0.2)
    started = time.perf_counter()
    engine.kill()
    assert time.perf_counter() - started < PROMPT_S
    caller.join(10)
    assert not caller.is_alive() and isinstance(errors[0], WorkerUnhealthy)

    started = time.perf_counter()
    engine.shutdown()
    assert time.perf_counter() - started < 2.0, "nothing is asked of a killed worker"
    with pytest.raises(WorkerUnhealthy):
        engine.ping()
    assert len(hanging_worker) == 1, "a late call must not start a worker nobody owns"


def test_kill_reaches_a_worker_that_is_still_booting(hanging_worker, monkeypatch, tmp_path: Path) -> None:
    import os

    monkeypatch.setattr(
        SubprocessWorkerClient, "_command",
        lambda self: ([sys.executable, "-c", "import time; time.sleep(60)"], dict(os.environ)),
    )
    engine = Engine(PobConfig(pob_path=tmp_path), use_subprocess=True)
    errors: list[BaseException] = []

    def boot() -> None:
        try:
            engine.start()
        except BaseException as exc:  # noqa: BLE001 - asserted below
            errors.append(exc)

    booting = threading.Thread(target=boot)
    booting.start()
    deadline = time.monotonic() + 10
    while not hanging_worker and time.monotonic() < deadline:
        time.sleep(0.01)
    engine.kill()
    booting.join(10)
    assert not booting.is_alive() and isinstance(errors[0], WorkerUnhealthy)


# ------------------------------------------------------------------------------------------------- the setup dialog


class _DialogEngine:
    """``Engine`` for the dialog's connection test: ``start`` blocks until released or killed."""

    instances: list["_DialogEngine"] = []
    gate = threading.Event()
    error: Exception | None = None

    def __init__(self, config: PobConfig, *, use_subprocess: bool = False) -> None:
        self.thread = ""
        self.killed = threading.Event()
        self.left = threading.Event()
        self.instances.append(self)

    def __enter__(self) -> "_DialogEngine":
        self.thread = threading.current_thread().name
        deadline = time.monotonic() + 2.0          # bounded: on the GUI thread nobody could release it
        while not self.gate.is_set() and not self.killed.is_set() and time.monotonic() < deadline:
            time.sleep(0.005)
        if self.killed.is_set():
            raise WorkerUnhealthy("stopped", {})
        if self.error is not None:
            raise self.error
        return self

    def __exit__(self, *_exc: object) -> bool:
        self.left.set()
        return False

    def ping(self) -> dict:
        return {}

    def load_build(self, path: str) -> dict:
        return {"build": {"name": "Loaded Build"}}

    def kill(self) -> None:
        self.killed.set()


@pytest.fixture
def dialog(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    QApplication.instance() or QApplication([])
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "app-data"))
    _DialogEngine.instances = []
    _DialogEngine.gate = threading.Event()
    _DialogEngine.error = None
    monkeypatch.setattr(settings_dialog, "Engine", _DialogEngine)
    monkeypatch.setattr(settings_dialog, "validate_pob_path", lambda config: {"head": "", "layout": "portable"})
    pob = tmp_path / "pob"
    pob.mkdir()
    build = tmp_path / "build.xml"
    _write_build(build, "dialog-build")
    built = SetupDialog(AppSettings(pob_path=str(pob), build_path=str(build)))
    built.show()
    yield built
    _DialogEngine.gate.set()
    built.close()


def _button(dialog: SetupDialog, text: str):
    from PySide6.QtWidgets import QPushButton

    [button] = [b for b in dialog.findChildren(QPushButton) if b.text().replace("&", "") == text]
    return button


@pytest.mark.parametrize(("name", "expected"), [("Test", "PoB engine ready"), ("Load", "Build loaded: Loaded Build")])
def test_the_connection_test_runs_off_the_gui_thread(dialog: SetupDialog, name: str, expected: str) -> None:
    started = time.perf_counter()
    _button(dialog, name).click()
    assert time.perf_counter() - started < PROMPT_S
    assert not _button(dialog, "Test").isEnabled() and not _button(dialog, "Load").isEnabled()
    assert _button(dialog, "Cancel").isEnabled()
    _DialogEngine.gate.set()
    _pump(lambda: dialog._status.text().startswith(expected), "the test result")
    assert _button(dialog, "Test").isEnabled() and _button(dialog, "Load").isEnabled()
    [engine] = _DialogEngine.instances
    assert engine.thread != threading.main_thread().name and engine.left.is_set()


def test_closing_the_dialog_during_the_test_stops_it(dialog: SetupDialog) -> None:
    started = time.perf_counter()
    _button(dialog, "Test").click()
    dialog.close()
    assert time.perf_counter() - started < PROMPT_S
    [engine] = _DialogEngine.instances or _wait_for_dialog_engine()
    assert engine.killed.wait(5)
    status = dialog._status.text()
    for _ in range(30):
        QApplication.processEvents()
        time.sleep(0.005)
    assert dialog._status.text() == status, "a result nobody waits for is dropped"
    assert dialog._verified_pob_path == ""


def _wait_for_dialog_engine() -> list[_DialogEngine]:
    _pump(lambda: _DialogEngine.instances, "the test engine")
    return _DialogEngine.instances


def test_deleting_the_dialog_during_the_test_is_safe(dialog: SetupDialog) -> None:
    import shiboken6

    _button(dialog, "Test").click()
    _wait_for_dialog_engine()
    shiboken6.delete(dialog)
    _DialogEngine.gate.set()
    for _ in range(30):
        QApplication.processEvents()
        time.sleep(0.005)
    dialog.close = lambda: None  # type: ignore[method-assign]  # the fixture's close has nothing left to close


def test_ok_tests_the_folder_first_and_then_accepts(dialog: SetupDialog) -> None:
    accepted: list[bool] = []
    dialog.accepted.connect(lambda: accepted.append(True))
    started = time.perf_counter()
    _button(dialog, "OK").click()
    assert time.perf_counter() - started < PROMPT_S and accepted == []
    _DialogEngine.gate.set()
    _pump(lambda: accepted, "the dialog to accept")
    assert len(_DialogEngine.instances) == 1


def test_ok_with_a_folder_that_cannot_start_says_so_and_stays_open(dialog: SetupDialog, monkeypatch) -> None:
    warnings: list[str] = []
    monkeypatch.setattr(settings_dialog.QMessageBox, "warning", lambda _p, _t, text: warnings.append(text))
    _DialogEngine.error = PobBootFailed("lua would not boot")
    _DialogEngine.gate.set()
    _button(dialog, "OK").click()
    _pump(lambda: warnings, "the warning")
    assert "could not start" in warnings[0] and dialog.isVisible()
    assert "lua would not boot" in dialog._status.text()


# ------------------------------------------------------------------------------------------------- the item history


def _result(content_hash: str) -> dict[str, Any]:
    return {"raw_input": {"content_hash": content_hash}, "pob_parse": {"display_name": f"Item {content_hash}"}}


def _stored(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def test_recording_does_not_wait_for_the_disk_and_flush_does(tmp_path: Path, monkeypatch) -> None:
    path = tmp_path / "item_history.json"
    history = PersistentItemHistory(path=path)
    writers: list[str] = []
    dumps = json.dumps

    def slow_dumps(*args: Any, **kwargs: Any) -> str:
        writers.append(threading.current_thread().name)
        time.sleep(0.3)
        return dumps(*args, **kwargs)

    monkeypatch.setattr(persistent_history.json, "dumps", slow_dumps)
    started = time.perf_counter()
    for number in range(5):
        history.record(_result(f"h{number}"), identity="build")
    assert time.perf_counter() - started < 0.25
    assert history.flush()
    assert [row["content_hash"] for row in _stored(path)["entries"]] == ["h0", "h1", "h2", "h3", "h4"]
    assert threading.main_thread().name not in writers
    assert len(writers) < 5, "states that were replaced before they were written are skipped"


def test_a_write_that_fails_keeps_the_previous_file_and_is_repeated(tmp_path: Path, monkeypatch, caplog) -> None:
    path = tmp_path / "item_history.json"
    history = PersistentItemHistory(path=path)
    history.record(_result("first"), identity="build")
    assert history.flush()
    before = path.read_bytes()

    replace = persistent_history.os.replace

    def locked(*_args: object) -> None:
        raise PermissionError(13, "Access is denied", str(path))

    monkeypatch.setattr(persistent_history.os, "replace", locked)
    with caplog.at_level(logging.WARNING, logger="exilelens.items.persistent_history"):
        history.record(_result("second"), identity="build")
        assert history.flush() is False
    assert path.read_bytes() == before
    assert [p.name for p in tmp_path.iterdir()] == [path.name], "no temporary file is left behind"
    assert "item_history_write_failed" in caplog.text and str(tmp_path) not in caplog.text

    monkeypatch.setattr(persistent_history.os, "replace", replace)
    assert history.flush()
    assert [row["content_hash"] for row in _stored(path)["entries"]] == ["first", "second"]


def test_a_process_that_dies_while_writing_leaves_the_previous_file(tmp_path: Path, monkeypatch) -> None:
    """The file itself is never opened for writing: whatever happens before the swap cannot cut it short."""
    path = tmp_path / "item_history.json"
    history = PersistentItemHistory(path=path)
    history.record(_result("first"), identity="build")
    assert history.flush()
    seen: list[bytes] = []
    replace = persistent_history.os.replace

    def observing(source: Any, target: Any) -> None:
        seen.append(Path(target).read_bytes())
        replace(source, target)

    monkeypatch.setattr(persistent_history.os, "replace", observing)
    before = path.read_bytes()
    history.record(_result("second"), identity="build")
    assert history.flush()
    assert seen == [before]


def test_seen_counts_are_kept_only_for_stored_entries(tmp_path: Path) -> None:
    path = tmp_path / "item_history.json"
    path.write_text(json.dumps({"limit": 3, "seen": {f"old{n}|build": 1 for n in range(500)}, "entries": []}), encoding="utf-8")
    history = PersistentItemHistory(path=path)
    for number in range(6):
        history.record(_result(f"h{number}"), identity="build")
    assert history.record(_result("h5"), identity="build")["seen_count"] == 2
    assert history.flush()
    assert _stored(path)["seen"] == {"h3|build": 1, "h4|build": 1, "h5|build": 2}


def test_an_unreadable_history_is_reported_in_the_log(tmp_path: Path, caplog) -> None:
    path = tmp_path / "item_history.json"
    path.write_text('{"entries": [', encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="exilelens.items.persistent_history"):
        assert PersistentItemHistory(path=path).entries() == []
    assert "item_history_unreadable" in caplog.text and str(tmp_path) not in caplog.text
    assert path.read_text(encoding="utf-8") == '{"entries": ['


def test_a_check_made_just_before_quitting_is_in_the_history_file(tmp_path: Path, monkeypatch) -> None:
    rig = _Rig(tmp_path, monkeypatch)
    dumps = json.dumps
    try:
        rig.check_item()
        path = rig.controller.history._history.path

        def slow_dumps(*args: Any, **kwargs: Any) -> str:
            time.sleep(0.3)
            return dumps(*args, **kwargs)

        monkeypatch.setattr(persistent_history.json, "dumps", slow_dumps)
        rig.check_item("Last Ring")
    finally:
        rig.close()
    assert len(_stored(path)["entries"]) == 2


# ----------------------------------------------------------------------------------- Item Check and the settings file


def test_a_locked_settings_file_does_not_replace_the_verdict_with_an_error(rig: _RestartRig, monkeypatch, caplog) -> None:
    def locked(_settings: object) -> None:
        raise PermissionError(13, "Access is denied", r"C:\Users\someone\settings.json")

    monkeypatch.setattr(controller_items, "save_settings", locked)
    with caplog.at_level(logging.WARNING, logger="exilelens.app.controller"):
        request_id = rig.controller.submit_clipboard_text(_item(), copy_anchor_screen_px=(100, 200))
        rig.wait(lambda: rig.finished or rig.errors, "the Item Check to end")
    assert rig.errors == [] and rig.finished == [request_id]
    assert "settings_save_failed" in caplog.text and "someone" not in caplog.text


# ------------------------------------------------------------------------------- the placeholder of a check that reloads


def test_the_placeholder_stays_while_the_check_itself_reloads_the_build(rig: _RestartRig) -> None:
    rig.load_gate.clear()
    _write_build(rig.build, "changed-build-with-another-size")
    request_id = rig.controller.submit_clipboard_text(_item(), copy_anchor_screen_px=(100, 200))
    assert rig.controller.build_info.state is BuildState.RELOADING
    assert rig.overlay.requested_visible and not rig.overlay.isHidden()
    rig.load_gate.set()
    rig.wait(lambda: rig.finished == [request_id], "the result")
    assert rig.overlay.requested_visible and rig.painted


@pytest.mark.parametrize("dismissed", [False, True])
def test_the_placeholder_of_a_reload_that_waits_for_the_previous_check(rig: _RestartRig, dismissed: bool) -> None:
    """Here the reload starts later, from the build sync: it must neither hide the placeholder nor reopen a closed one."""
    first = rig.start_held_check()
    _write_build(rig.build, "changed-build-with-another-size")
    rig.load_gate.clear()
    second = rig.controller.submit_clipboard_text(_item("Second Ring"), copy_anchor_screen_px=(100, 200))
    assert second > first and rig.overlay.requested_visible
    if dismissed:
        _click(rig)
    rig.evaluation_gate.set()
    rig.wait(lambda: rig.controller.build_info.state is BuildState.RELOADING, "the reload")
    assert rig.overlay.requested_visible is not dismissed
    rig.load_gate.set()
    rig.wait(lambda: second in rig.finished, "the result")
    assert rig.overlay.requested_visible is not dismissed
