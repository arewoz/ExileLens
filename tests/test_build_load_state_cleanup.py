"""APP-10 / PB-05: every asked-for build load is answered once, and finished Item Checks leave nothing behind.

``build_load_finished`` promises one answer per requested load. A load that a newer one replaced, or that a worker
restart dropped, used to end silently: whoever waited for it (build sync, the Settings page) waited forever. It is now
answered with ``BUILD_LOAD_SUPERSEDED``, which listeners treat as "a newer load reports", never as a failure.
"""

from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest

from exilelens.app import controller_items
from exilelens.app.build_state import BUILD_LOAD_SUPERSEDED, BuildState
from exilelens.app.item_check_lifecycle import KEPT_FINISHED_TRACKS, ItemCheckLifecycleRegistry, ItemCheckPhase
from tests.fake_engine import FakeEngine
from tests.test_perf01_async_build_load import _fake_boot, _pump, _settled, _write_build, controller_and_engine  # noqa: F401

pytestmark = pytest.mark.itemcheck


# --- superseded loads are answered ---------------------------------------------------------------------------------------


def test_a_worker_restart_answers_the_load_it_dropped(controller_and_engine, monkeypatch) -> None:
    controller, engine, tmp_path = controller_and_engine
    build = tmp_path / "ring.xml"
    _write_build(build, "ring")
    boots = _fake_boot(monkeypatch)
    engine.hold = threading.Event()
    engine.entered.clear()
    controller.load_build_async(str(build))
    assert _pump(engine.entered.is_set)

    assert controller.restart_engine()
    resolved = str(build.resolve())
    assert controller.finished_log == [(False, resolved, BUILD_LOAD_SUPERSEDED)]  # type: ignore[attr-defined]
    assert engine.killed

    engine.hold.set()   # the old worker's call ends; its result belongs to no job any more
    assert _pump(lambda: bool(boots) and controller.engine is boots[0] and _settled(controller))
    # Answered once, not again when the old call returned. (The app's engine_ready handler then loads it again.)
    assert controller.finished_log == [(False, resolved, BUILD_LOAD_SUPERSEDED)]  # type: ignore[attr-defined]
    assert controller.build_info.state is BuildState.LOADING          # waiting for that reload, not failed


def test_the_settings_page_keeps_waiting_through_a_superseded_load(monkeypatch) -> None:
    from exilelens.ui import dashboard_pages

    warnings: list[str] = []
    monkeypatch.setattr(dashboard_pages.QMessageBox, "warning", lambda *args: warnings.append(args[-1]))
    page = SimpleNamespace(
        _awaiting_build_path="C:/builds/a.xml",
        controller=SimpleNamespace(last_build_error=""),
        refresh_setup_status=lambda: None,
    )
    dashboard_pages.SettingsPage._on_build_load_finished(page, False, "C:/builds/a.xml", BUILD_LOAD_SUPERSEDED)
    assert warnings == []                                   # never "Couldn't load this build: superseded"
    assert page._awaiting_build_path == "C:/builds/a.xml"   # the load that replaced it reports

    dashboard_pages.SettingsPage._on_build_load_finished(page, True, "C:/builds/a.xml", "")
    assert page._awaiting_build_path is None and warnings == []


def _syncing(controller, path: str):
    sync = controller.build_sync
    sync._inflight = True
    sync._sync_path = sync._path = path
    sync._message = "Syncing…"
    return sync


def test_build_sync_does_not_report_a_superseded_sync_as_failed(controller_and_engine) -> None:
    controller, _engine, tmp_path = controller_and_engine
    other = tmp_path / "other.xml"
    _write_build(other, "other")
    sync = _syncing(controller, str((tmp_path / "linked.xml").resolve()))
    controller.build_info.path = str(other.resolve())       # the player picked another build meanwhile

    sync._load_finished(False, sync._sync_path, BUILD_LOAD_SUPERSEDED)
    assert sync._inflight is False
    assert "failed" not in sync._message.lower()


def test_build_sync_still_waits_when_the_same_build_is_loaded_again(controller_and_engine) -> None:
    controller, _engine, tmp_path = controller_and_engine
    path = str((tmp_path / "linked.xml").resolve())
    sync = _syncing(controller, path)
    controller.build_info.path = path                       # e.g. a worker restart reloads this very build

    sync._load_finished(False, path, BUILD_LOAD_SUPERSEDED)
    assert sync._inflight is True                           # its own reload reports later
    assert "failed" not in sync._message.lower()


# --- PB-05: quitting does not wait behind a running PoB call -------------------------------------------------------------


def test_shutdown_stops_a_worker_whose_call_does_not_end(controller_and_engine, monkeypatch) -> None:
    controller, engine, tmp_path = controller_and_engine
    build = tmp_path / "ring.xml"
    _write_build(build, "ring")
    engine.hold = threading.Event()
    engine.entered.clear()
    controller.load_build_async(str(build))
    assert _pump(engine.entered.is_set)

    thread = controller.lane.thread
    real_wait = type(thread).wait
    waits: list[int] = []

    def wait(ms: int) -> bool:
        waits.append(ms)
        if len(waits) == 1:
            return False                      # the 5 s grace ran out: the call is still inside PoB
        return real_wait(thread, ms)

    monkeypatch.setattr(thread, "wait", wait)
    real_kill = FakeEngine.kill

    def kill(self) -> None:
        real_kill(self)
        self.hold.set()                       # stopping the worker process ends the call in flight

    monkeypatch.setattr(FakeEngine, "kill", kill)
    try:
        controller.shutdown()
        assert engine.killed
        assert not thread.isRunning()
    finally:
        engine.hold.set()
        real_wait(thread, 5000)


# --- APP-10: finished Item Checks leave no anchors, timers or tracks behind ----------------------------------------------


def test_only_the_newest_overlay_anchors_are_kept(controller_and_engine) -> None:
    controller, _engine, _tmp = controller_and_engine
    for request_id in range(1, 101):
        controller.remember_request_anchor(request_id, (request_id, request_id))
    assert len(controller._request_anchors) == controller_items.KEPT_REQUEST_ANCHORS
    assert min(controller._request_anchors) == 101 - controller_items.KEPT_REQUEST_ANCHORS
    assert controller._request_anchors[100] == (100, 100)


def test_a_new_item_check_stops_the_timers_of_older_ones(controller_and_engine) -> None:
    controller, _engine, _tmp = controller_and_engine
    for request_id in (1, 2, 3):
        controller._start_item_check_watchdog(request_id)
        controller._start_item_check_user_timeout(request_id)
    assert set(controller._item_check_watchdogs) == {3}
    assert set(controller._item_check_user_timeouts) == {3}


def test_an_error_for_a_superseded_check_stops_its_timers(controller_and_engine) -> None:
    controller, _engine, _tmp = controller_and_engine
    controller._start_item_check_watchdog(7)
    controller._start_item_check_user_timeout(7)
    controller._latest_request_id = 8                     # a newer check exists, without timers of its own yet
    controller._emit_item_check_error(7, "late error")
    assert 7 not in controller._item_check_watchdogs
    assert 7 not in controller._item_check_user_timeouts


def test_a_fired_watchdog_leaves_no_timer_behind(controller_and_engine) -> None:
    controller, _engine, _tmp = controller_and_engine
    controller._start_item_check_watchdog(4)
    controller._start_item_check_user_timeout(4)
    controller._latest_request_id = 5
    controller._on_item_check_watchdog(4)
    controller._on_item_check_user_timeout(4)
    assert controller._item_check_watchdogs == {}
    assert controller._item_check_user_timeouts == {}


def test_only_recent_finished_check_tracks_are_kept() -> None:
    registry = ItemCheckLifecycleRegistry()
    registry.begin(1)                                        # still running: never dropped
    for request_id in range(2, 202):
        registry.begin(request_id)
        registry.advance(request_id, ItemCheckPhase.SUPERSEDED)
    registry.begin(202)
    assert registry.track(1) is not None and not registry.is_terminal(1)
    finished = [rid for rid in range(2, 202) if registry.track(rid) is not None]
    assert finished == list(range(202 - KEPT_FINISHED_TRACKS, 202))
    assert len(registry._tracks) == KEPT_FINISHED_TRACKS + 2


def test_a_superseded_startup_load_does_not_open_the_recovery_screen() -> None:
    """A worker restart drops the startup load before its state is LOADING: the reload that follows reports."""
    from exilelens.app.main import ExileLensApp

    opened: list[str] = []
    app = SimpleNamespace(
        _startup_build_path="C:/builds/a.xml",
        controller=SimpleNamespace(build_info=SimpleNamespace(state=BuildState.NO_BUILD)),
    )
    app._after_startup_build_load = lambda: opened.append("recovery")
    ExileLensApp._on_build_load_finished(app, False, "C:/builds/a.xml", BUILD_LOAD_SUPERSEDED)
    assert opened == []
    assert app._startup_build_path == "C:/builds/a.xml"     # still waiting for that build's real outcome

    ExileLensApp._on_build_load_finished(app, False, "C:/builds/a.xml", "PoB refused it")
    assert opened == ["recovery"] and app._startup_build_path is None
