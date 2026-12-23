"""R3.0: real Qt file observation, canonical transactions and signed capability gating."""

from __future__ import annotations

import os
import threading
import time
from dataclasses import replace

import pytest

from exilelens.app.settings import AppSettings
from exilelens.build_source import read_build_source
from exilelens.build_sources import BuildSourceKind, BuildSourceRef
from exilelens.cloud import entitlement
from exilelens.app.updates import trust
from tests.test_perf01_async_build_load import controller_and_engine, _pump, _write_build  # noqa: F401 (pytest fixture)

pytestmark = pytest.mark.itemcheck


def _wait(seconds=0.12):
    end = time.monotonic() + seconds
    assert _pump(lambda: time.monotonic() >= end)


def _replace(source, target, timeout=5.0):
    """os.replace, retried while the sync's read thread still holds the target open (Windows denies it then)."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
            _wait(0.02)


@pytest.fixture
def ready(controller_and_engine):
    controller, engine, directory = controller_and_engine
    path = directory / "linked.xml"
    _write_build(path, "initial")
    controller.load_build_async(str(path))
    assert _pump(lambda: controller.build_info.is_ready and controller.lane.scheduler.active is None)
    sync = controller.build_sync
    sync._debounce = 0.04
    sync._timer.setInterval(10)
    return controller, engine, path, sync


def _enable(sync):
    sync.set_gate(lambda: True)
    assert sync.set_enabled(True)
    assert _pump(lambda: sync.status()["message"] == "Build up to date")


def test_manual_free_sync_skips_unchanged_and_preserves_caches(ready):
    c, engine, path, sync = ready
    assert not sync.set_enabled(True)
    generation, calls = c.baseline_generation, len(engine.load_calls)
    intelligence = {"priorities": ["life"]}
    c.analysis._build_intelligence = intelligence
    c._result_cache.put("retained", {"value": 1})
    # A save can alter metadata without altering any build bytes.
    os.utime(path, ns=(path.stat().st_atime_ns, path.stat().st_mtime_ns + 100_000_000))
    c.reload_evaluation_build()
    assert _pump(lambda: sync.status()["message"] == "Build up to date")
    assert len(engine.load_calls) == calls and c.baseline_generation == generation
    assert c.analysis._build_intelligence is intelligence
    assert c._result_cache.get("retained") == {"value": 1}
    assert c._build_file_revision.mtime_ns == path.stat().st_mtime_ns


@pytest.mark.parametrize("component", ["Items", "Skills", "Tree", "Config", "Loadouts"])
def test_every_saved_build_component_invalidates_dependent_caches(ready, component):
    c, engine, path, sync = ready
    _enable(sync)
    c.analysis._build_intelligence = {"old": True}
    c._result_cache.put("old", {"value": 1})
    c.enrichment.upgrade_path_cache["old"] = {"value": 1}
    c._offense_coverage_cache["old"] = {"value": 1}
    generation = c.baseline_generation
    source = path.read_text().replace("</PathOfBuilding>", f'<{component} changed="yes"/></PathOfBuilding>')
    path.write_text(source)
    assert _pump(lambda: c.baseline_generation > generation and c.build_info.is_ready)
    assert engine.loaded_source.sha256 == read_build_source(path).sha256
    assert c.analysis._build_intelligence is None and c.analysis._last_analysis is None
    assert c._result_cache.get("old") is None
    assert not c.enrichment.upgrade_path_cache and not c._offense_coverage_cache


def test_burst_writes_are_debounced_and_atomic_replacement_rearms_watch(ready):
    c, engine, path, sync = ready
    _enable(sync)
    calls = len(engine.load_calls)
    for name in ("save-1", "save-2", "save-final"):
        _write_build(path, name)
        _wait(0.015)
    final = read_build_source(path)
    assert _pump(lambda: engine.loaded_source.sha256 == final.sha256 and c.build_info.is_ready)
    _wait()
    assert len(engine.load_calls) == calls + 1
    for number in range(2):
        temporary = path.with_suffix(".tmp")
        changed = _write_build(temporary, f"atomic-save-{number}")
        _replace(temporary, path)
        assert _pump(lambda: engine.loaded_source.sha256 == changed.sha256 and c.build_info.is_ready)
        assert str(path) in sync._watcher.files()
        assert str(path.parent) in sync._watcher.directories()


def test_incomplete_invalid_missing_and_recovered_files_keep_active_build(ready):
    c, engine, path, sync = ready
    _enable(sync)
    previous = c.baseline_state.fingerprint
    calls = len(engine.load_calls)
    path.write_text("<PathOfBuilding><Build")
    assert _pump(lambda: "Sync failed" in sync.status()["message"])
    assert c.build_info.is_ready and c.baseline_state.fingerprint == previous
    assert len(engine.load_calls) == calls
    path.unlink()
    _wait()
    assert c.build_info.is_ready and engine.loaded_source is not None
    changed = _write_build(path, "recreated-valid-file")
    assert _pump(lambda: engine.loaded_source.sha256 == changed.sha256 and c.build_info.is_ready)
    assert c.reload_warning == ""


def test_temporarily_locked_read_retries_without_a_new_save(ready, monkeypatch):
    import exilelens.app.build_sync as module
    from exilelens.errors import BuildNotFound

    c, engine, path, sync = ready
    _enable(sync)
    changed = _write_build(path, "locked-save")
    real_read = module.read_build_source
    monkeypatch.setattr(module, "read_build_source", lambda _p: (_ for _ in ()).throw(BuildNotFound("locked")))
    assert _pump(lambda: "Sync failed" in sync.status()["message"])
    assert c.build_info.is_ready
    monkeypatch.setattr(module, "read_build_source", real_read)
    sync._due = 0
    assert _pump(lambda: engine.loaded_source.sha256 == changed.sha256)


@pytest.mark.parametrize("failure", ["engine", "capture"])
def test_transactional_rejection_restores_last_good_bytes_and_baseline(ready, monkeypatch, failure):
    c, engine, path, sync = ready
    old, fingerprint = engine.loaded_source, c.baseline_state.fingerprint
    changed = _write_build(path, "rejected-new-version")
    if failure == "engine":
        engine.reject.add(changed.sha256)
    else:
        get_metrics = engine.get_metrics

        def metrics(**kwargs):
            if engine.loaded_source.sha256 == changed.sha256:
                raise RuntimeError("capture failed")
            return get_metrics(**kwargs)

        monkeypatch.setattr(engine, "get_metrics", metrics)
    c.reload_evaluation_build()
    assert _pump(lambda: "Sync failed" in sync.status()["message"])
    assert c.build_info.is_ready and c.baseline_state.fingerprint == fingerprint
    assert engine.loaded_source.sha256 == old.sha256
    assert c._last_good_source.sha256 == old.sha256
    assert engine.load_calls[-2:] == [changed.sha256, old.sha256]
    assert path.read_bytes() == changed.data  # ExileLens never writes the user's file


def test_sync_waits_for_actual_evaluation_and_restore_before_invalidating(ready, monkeypatch):
    import exilelens.app.controller_worker as module
    from tests.test_stale_build_reload_controller import _item

    c, engine, path, sync = ready
    _enable(sync)
    entered, release = threading.Event(), threading.Event()
    restored = []
    old = engine.loaded_source.sha256

    def evaluate(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        assert engine.loaded_source.sha256 == old
        return {"recommendation": {}, "slot_comparisons": []}

    monkeypatch.setattr(module, "evaluate_item", evaluate)

    def finalize():
        restored.append(engine.loaded_source.sha256)
        return {"status": "IDLE"}

    engine.finalize_transaction = finalize
    c._offense_coverage = {}
    c.submit_clipboard_text(_item(), copy_anchor_screen_px=(1, 1))
    assert _pump(entered.is_set)
    generation = c.baseline_generation
    c._result_cache.put("during-evaluation", {"valid": True})
    changed = _write_build(path, "saved-during-item-check")
    for _ in range(5):
        c.reload_evaluation_build()
    _wait(0.16)
    assert c.baseline_generation == generation and c.build_info.is_ready
    assert c._result_cache.get("during-evaluation") == {"valid": True}
    release.set()
    assert _pump(lambda: engine.loaded_source.sha256 == changed.sha256 and c.build_info.is_ready)
    assert restored == [old]
    assert c.baseline_generation == generation + 1


def test_a_new_item_check_after_a_save_waits_for_the_running_evaluation(ready, monkeypatch):
    import exilelens.app.controller_worker as module
    from tests.test_stale_build_reload_controller import _item

    c, engine, path, sync = ready
    entered, release = threading.Event(), threading.Event()
    evaluated = []

    def evaluate(*args, **kwargs):
        evaluated.append(engine.loaded_source.sha256)
        if len(evaluated) == 1:
            entered.set()
            assert release.wait(5)
        return {"recommendation": {}, "slot_comparisons": []}

    monkeypatch.setattr(module, "evaluate_item", evaluate)
    c._offense_coverage = {}
    generation = c.baseline_generation
    old = engine.loaded_source.sha256
    c.submit_clipboard_text(_item("First"), copy_anchor_screen_px=(1, 1), clipboard_sequence=1)
    assert _pump(entered.is_set)
    changed = _write_build(path, "save-between-checks")
    c.submit_clipboard_text(_item("Second"), copy_anchor_screen_px=(1, 1), clipboard_sequence=2)
    _wait()
    assert c.baseline_generation == generation and c.build_info.is_ready
    release.set()
    assert _pump(lambda: len(evaluated) == 2 and c.lane.scheduler.active is None)
    assert evaluated == [old, changed.sha256]


def test_atomic_replacement_is_detected_by_polling_when_native_watch_is_unavailable(ready, monkeypatch):
    c, engine, path, sync = ready
    _enable(sync)
    paths = sync._watcher.files() + sync._watcher.directories()
    sync._watcher.removePaths(paths)
    monkeypatch.setattr(sync._watcher, "addPaths", lambda _paths: [])
    metadata = path.stat()
    temporary = path.with_suffix(".tmp")
    changed = _write_build(temporary, "changed-in-atomic-file")
    os.utime(temporary, ns=(metadata.st_atime_ns, metadata.st_mtime_ns))
    _replace(temporary, path)
    assert _pump(lambda: c.build_info.is_ready and engine.loaded_source.sha256 == changed.sha256)


def test_switch_builds_during_reader_drops_old_source(ready, monkeypatch):
    import exilelens.app.build_sync as module

    c, engine, path, sync = ready
    _enable(sync)
    entered, release = threading.Event(), threading.Event()
    real_read = module.read_build_source

    def read(p):
        if p == str(path):
            entered.set()
            assert release.wait(5)
        return real_read(p)

    monkeypatch.setattr(module, "read_build_source", read)
    _write_build(path, "old-build-new-save")
    assert _pump(entered.is_set)
    second = path.with_name("second.xml")
    selected = _write_build(second, "selected-second-build")
    c.change_build(str(second))
    assert _pump(lambda: c.build_info.is_ready and c.build_info.path == str(second))
    release.set()
    _wait()
    assert engine.loaded_source.sha256 == selected.sha256
    assert str(path) not in sync._watcher.files()
    changed = _write_build(second, "second-build-new-save")
    assert _pump(lambda: engine.loaded_source.sha256 == changed.sha256)


def test_saves_and_manual_requests_during_reload_coalesce_to_latest_version(ready):
    c, engine, path, sync = ready
    _enable(sync)
    first = _write_build(path, "save-first")
    engine.hold = threading.Event()
    engine.entered.clear()
    assert _pump(engine.entered.is_set)
    generation = c.baseline_generation
    final = _write_build(path, "save-latest")
    for _ in range(5):
        c.reload_evaluation_build()
    _wait()
    assert c.baseline_generation == generation
    engine.hold.set()
    assert _pump(lambda: c.build_info.is_ready and engine.loaded_source.sha256 == final.sha256)
    _wait()
    assert engine.load_calls[-2:] == [first.sha256, final.sha256]
    assert c.baseline_generation == generation + 1


def test_sync_preserves_selected_loadout_and_evaluation_context(ready):
    c, engine, path, sync = ready
    c.settings.selected_loadout = "Boss"
    c.set_context("BOSS")
    assert _pump(lambda: c.build_info.is_ready and c.lane.scheduler.active is None)
    _enable(sync)
    changed = _write_build(path, "changed-equipment-and-configuration")
    assert _pump(lambda: c.build_info.is_ready and engine.loaded_source.sha256 == changed.sha256)
    assert c.build_info.context == "BOSS" and c.active_loadout == "Boss"


def test_gate_expiry_cancels_pending_auto_but_preserves_manual_and_preference(ready):
    c, engine, path, sync = ready
    eligible = [True]
    sync.set_gate(lambda: eligible[0])
    assert sync.set_enabled(True)
    assert _pump(lambda: sync.status()["message"] == "Build up to date")
    generation = c.baseline_generation
    changed = _write_build(path, "pending-at-expiry")
    eligible[0] = False
    sync.refresh()
    _wait()
    assert not sync.status()["enabled"] and c.settings.automatic_pob_sync
    assert not sync._watcher.files() and not sync._watcher.directories()
    assert c.baseline_generation == generation and c.build_info.is_ready
    c.reload_evaluation_build()
    assert _pump(lambda: engine.loaded_source.sha256 == changed.sha256)


def test_nonlocal_import_keeps_automation_unavailable(ready):
    c, _engine, _path, sync = ready
    sync.set_gate(lambda: True)
    c.build_info = replace(c.build_info, source_ref=BuildSourceRef(BuildSourceKind.API_CHARACTER, "imported"))
    sync.refresh()
    assert not sync.set_enabled(True)
    assert "build file saved by Path of Building" in sync.status()["reason"]
    assert not sync._watcher.files()


def test_opt_in_is_strictly_persisted_and_resumes_after_startup(ready):
    c, _engine, _path, sync = ready
    assert not AppSettings.from_dict({}).automatic_pob_sync
    for value in ("true", "false", 1, None):
        assert not AppSettings.from_dict({"automatic_pob_sync": value}).automatic_pob_sync
    saved = AppSettings.from_dict(AppSettings(automatic_pob_sync=True).to_dict())
    c.settings.automatic_pob_sync = saved.automatic_pob_sync
    sync.set_gate(lambda: True)
    assert sync.status()["enabled"]
    assert _pump(lambda: sync.status()["message"] == "Build up to date")


def _start_cloud_services(link, controller):
    """The app's own wiring of the entitlement gates, without a window or the network."""
    from types import SimpleNamespace

    from exilelens.app.main import ExileLensApp

    cloud = SimpleNamespace(patreon=link, start=lambda **_kw: None, report_startup=lambda _service: None)
    dashboard = SimpleNamespace(update_service=SimpleNamespace(set_automation_gate=lambda _gate: None))
    app = SimpleNamespace(cloud=cloud, controller=controller, dashboard=dashboard, overlay=None, settings=controller.settings)
    ExileLensApp._start_cloud_services(app)


@pytest.mark.parametrize(
    "caps, unlocked",
    [
        ((entitlement.CAP_SEAMLESS_UPDATES,), True),  # all the production policy grants a paid tier
        ((entitlement.CAP_AUTOMATIC_POB_SYNC,), True),
        ((), False),  # a linked account without a paid tier
        (("future_perk",), False),
    ],
)
def test_any_supporter_lease_unlocks_automatic_sync_in_the_app(ready, tmp_path, monkeypatch, caps, unlocked):
    from exilelens.cloud import wiring
    from tests.test_r2_b_patreon_client import Credential, DEVICE_ID, DEVICE_TOKEN, ScriptedHttp, make_lease, make_link, sign

    c, _engine, _path, sync = ready
    monkeypatch.setattr(wiring, "attach", lambda *_args: None)
    link = make_link(tmp_path, ScriptedHttp())
    link.store.save_credential(Credential(DEVICE_ID, DEVICE_TOKEN))
    with trust.use_test_trust_profile():
        envelope = sign(make_lease(caps=caps))
        link.store.save_lease(envelope)
        _start_cloud_services(link, c)
        assert sync.status()["available"] is unlocked
        assert sync.set_enabled(True) is unlocked
        assert sync.status()["enabled"] is unlocked
        envelope["lease"]["expires_at"] += 1  # the signature no longer matches
        link.store.save_lease(envelope)
        sync.refresh()
        assert not sync.status()["available"] and not sync.status()["enabled"]


def test_settings_control_explains_free_access_and_tracks_entitlement(ready):
    from exilelens.ui.dashboard_pages import SettingsPage

    c, _engine, _path, sync = ready
    page = SettingsPage(c.settings, c)
    try:
        assert page._reload_btn.text() == "Sync with PoB2"
        assert not page._automatic_pob_sync.isChecked()
        assert not page._automatic_pob_sync.isEnabled()
        assert "everyone" in page._sync_reason.text()
        sync.set_gate(lambda: True)
        assert page._automatic_pob_sync.isEnabled()
        page._automatic_pob_sync.setChecked(True)
        assert c.settings.automatic_pob_sync
        sync.set_gate(lambda: False)
        assert not sync.status()["enabled"]
        page._automatic_pob_sync.setChecked(False)
        assert not c.settings.automatic_pob_sync
    finally:
        page.close()
