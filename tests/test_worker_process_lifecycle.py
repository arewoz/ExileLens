"""Package N4: the PoB worker process and the app's process (PB-04, PB-09, PB-10).

* PB-04: a build load whose worker died is not rolled back on that dead worker, and a failed rollback never replaces the
  load's own error; otherwise the "this build killed the worker" guard never saw the real cause. Owner decision: a new
  worker then starts with the last good bytes, once.
* PB-09: the PoB version gate only compares a commit when the PoB folder is itself a git checkout.
* PB-10: Windows ends the worker when the app process ends, however it ends.
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from exilelens import config as config_module
from exilelens.app.build_state import BuildState
from exilelens.config import PobConfig, validate_pob_path
from exilelens.errors import BuildParseFailed, CalcFailed, UnsupportedPobRevision, WorkerUnhealthy
from tests.test_perf01_async_build_load import _fake_boot, _pump, _write_build, controller_and_engine  # noqa: F401
from tests.test_pob_installation_discovery import _make_install

SRC = Path(__file__).resolve().parents[1] / "src"


# --- PB-04 --------------------------------------------------------------------------------------------------------------


def _ready(controller, tmp_path: Path):
    build = tmp_path / "selected.xml"
    old = _write_build(build, "old")
    controller.load_build_async(str(build))
    assert _pump(lambda: controller.build_info.state is BuildState.READY)
    controller.finished_log.clear()
    return build, old


def _tree_step_like_the_real_one(monkeypatch) -> None:
    """The fixture stubs the capture's tree step; the real one asks the engine for the build first (see below)."""
    from exilelens.tree import mutations as tree_mutations
    from tests.test_perf01_async_build_load import _minimal_snapshot

    def tree_step(engine, *, build_path, context, keep_loaded_build=False, **_kwargs):
        if not keep_loaded_build:
            engine.ensure_build_ready(build_path, context=context)
        return _minimal_snapshot()

    monkeypatch.setattr(tree_mutations, "load_tree_snapshot", tree_step)


def test_the_capture_tree_step_keeps_the_loaded_bytes_when_the_file_is_newer(tmp_path) -> None:
    """Real ``load_tree_snapshot``: with ``keep_loaded_build`` it describes what the engine holds; without it (other
    callers) it still loads a newer file. A restore of the last good bytes was undone by that reload (real PoB run)."""
    from exilelens.build_source import read_build_source
    from exilelens.tree.mutations import load_tree_snapshot
    from tests.fake_engine import FakeEngine
    from tests.test_perf01_async_build_load import _write_build

    build = tmp_path / "b.xml"
    good = _write_build(build, "good")
    engine = FakeEngine()
    engine.get_tree_snapshot = lambda: {"tree_set": {"index": 0, "title": "Default"}, "nodes": {}, "edges": []}
    engine.load_build(str(build), source=good)
    newer = _write_build(build, "newer")
    assert read_build_source(str(build)).sha256 == newer.sha256 != good.sha256

    load_tree_snapshot(engine, build_path=str(build), context="MAP", profile="default", keep_loaded_build=True)
    assert engine.load_calls == [good.sha256] and engine.loaded_source.sha256 == good.sha256
    load_tree_snapshot(engine, build_path=str(build), context="MAP", profile="default")
    assert engine.load_calls == [good.sha256, newer.sha256], "other callers keep loading a newer file"


def test_a_build_that_killed_the_worker_leaves_the_last_good_build_on_a_new_worker(controller_and_engine, monkeypatch) -> None:  # noqa: F811
    """The saved build hung PoB and the worker was stopped. Owner decision (N4): a new worker starts with the bytes that
    last loaded, and the player is told the new version did not load. The dead worker is not asked to roll back, and the
    bytes that killed it are not loaded again."""
    controller, engine, tmp_path = controller_and_engine
    build, old = _ready(controller, tmp_path)
    boots = _fake_boot(monkeypatch)
    _tree_step_like_the_real_one(monkeypatch)
    calls: list[str] = []

    def load(engine_input, context="MAP"):
        calls.append(engine_input.local_snapshot.sha256)
        raise WorkerUnhealthy("PoB worker did not answer 'load_build' within 120 s and was stopped", {"method": "load_build"})

    monkeypatch.setattr(engine, "load_prepared_input", load)
    changed = _write_build(build, "hangs-pob")
    controller.reload_evaluation_build()

    assert _pump(lambda: bool(controller.finished_log))
    assert len(controller.finished_log) == 1, "one answer for the load that killed the worker"
    ok, path, reason = controller.finished_log[0]
    assert ok is False and path == str(build.resolve()) and "did not answer" in reason
    assert calls == [changed.sha256], "nothing more is asked of a worker that was stopped"
    assert len(boots) == 1 and controller.engine is boots[0]
    assert boots[0].loaded_source is not None and boots[0].loaded_source.sha256 == old.sha256, "the last good bytes"
    assert controller.build_info.state is BuildState.READY
    assert controller.reload_warning.startswith("Build reload failed")
    assert controller.build_freshness()["state"] == "USING_LAST_GOOD"
    assert controller.lane.recovery_attempted is False, "a build loaded again: a later crash may recover again"


def test_last_good_bytes_that_kill_the_new_worker_too_do_not_loop(controller_and_engine, monkeypatch) -> None:  # noqa: F811
    controller, engine, tmp_path = controller_and_engine
    build, old = _ready(controller, tmp_path)
    boots = _fake_boot(monkeypatch)
    calls: list[str] = []

    def load(self, engine_input, context="MAP"):
        calls.append(engine_input.local_snapshot.sha256)
        raise WorkerUnhealthy("PoB worker exited while loading", {"method": "load_build"})

    monkeypatch.setattr(type(engine), "load_prepared_input", load)
    changed = _write_build(build, "kills-pob")
    controller.reload_evaluation_build()

    assert _pump(lambda: bool(controller.finished_log) and controller.build_info.state is BuildState.FAILED)
    _pump(lambda: False, timeout=0.3)
    assert calls == [changed.sha256, old.sha256], "the new bytes once, the last good bytes once, nothing more"
    assert len(boots) == 1, "one replacement worker, no loop"
    assert len(controller.finished_log) == 1 and controller.finished_log[0][0] is False


def test_a_new_request_while_the_restore_waits_answers_the_killed_load(controller_and_engine, monkeypatch) -> None:  # noqa: F811
    import threading

    from exilelens.app.build_state import BUILD_LOAD_SUPERSEDED
    from tests.fake_engine import FakeEngine

    controller, engine, tmp_path = controller_and_engine
    build, _old = _ready(controller, tmp_path)
    boots = _fake_boot(monkeypatch)
    FakeEngine.boot_gate = threading.Event()
    monkeypatch.setattr(
        engine,
        "load_prepared_input",
        lambda *_a, **_k: (_ for _ in ()).throw(WorkerUnhealthy("PoB worker exited while loading", {})),
    )
    _write_build(build, "kills-pob")
    controller.reload_evaluation_build()
    assert _pump(lambda: controller._recovery_restore is not None)

    other = tmp_path / "other.xml"
    _write_build(other, "other")
    controller.load_build_async(str(other))
    assert controller.finished_log == [(False, str(build.resolve()), BUILD_LOAD_SUPERSEDED)]
    assert controller._recovery_restore is None
    FakeEngine.boot_gate.set()
    assert _pump(lambda: len(controller.finished_log) == 2)
    assert controller.finished_log[1] == (True, str(other.resolve()), "")
    assert len(boots) == 1


def test_a_failed_rollback_keeps_the_load_s_own_error(controller_and_engine, monkeypatch) -> None:  # noqa: F811
    controller, engine, tmp_path = controller_and_engine
    build, old = _ready(controller, tmp_path)
    real_load = engine.load_prepared_input
    changed = _write_build(build, "pob-rejects-this-one")

    def load(engine_input, context="MAP"):
        sha = engine_input.local_snapshot.sha256
        if sha == changed.sha256:
            raise BuildParseFailed("PoB could not read the saved build")
        raise CalcFailed("restore went wrong")

    monkeypatch.setattr(engine, "load_prepared_input", load)
    controller.reload_evaluation_build()
    assert _pump(lambda: bool(controller.finished_log))
    ok, _path, reason = controller.finished_log[0]
    assert ok is False
    assert "could not read the saved build" in reason and "restore went wrong" not in reason
    assert old.sha256 != changed.sha256
    monkeypatch.setattr(engine, "load_prepared_input", real_load)


# --- PB-09 --------------------------------------------------------------------------------------------------------------


def _git(*args: str, cwd: Path) -> str:
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True, env=env).stdout.strip()


needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")


@pytest.fixture
def only_pob_files(monkeypatch):
    """The ExileLens half of the required files lives in the repo; these tests are about the PoB folder alone."""
    monkeypatch.setattr(config_module, "required_pob_files", lambda config: {"pob_root": config.pob_path})


@needs_git
def test_a_pob_folder_inside_another_repository_is_not_judged_by_that_repository(tmp_path, only_pob_files) -> None:
    profile = tmp_path / "profile"
    pob = _make_install(profile / "tools" / "PoB2")
    _git("init", "-q", cwd=profile)
    _git("add", "-A", cwd=profile)
    _git("commit", "-q", "-m", "dotfiles", cwd=profile)

    info = validate_pob_path(PobConfig(pob_path=pob))
    assert info["head"] is None


def test_an_installed_pob_starts_no_git_probe(tmp_path, only_pob_files, monkeypatch) -> None:
    pob = _make_install(tmp_path / "PoB2")

    def no_git(*_args, **_kwargs):
        raise AssertionError("an installed PoB has no commit to compare")

    monkeypatch.setattr(config_module.subprocess, "run", no_git)
    assert validate_pob_path(PobConfig(pob_path=pob))["head"] is None


@needs_git
def test_a_pob_checkout_at_another_commit_is_still_refused(tmp_path, only_pob_files) -> None:
    pob = _make_install(tmp_path / "PathOfBuilding-PoE2")
    _git("init", "-q", cwd=pob)
    _git("add", "-A", cwd=pob)
    _git("commit", "-q", "-m", "not the pin", cwd=pob)
    with pytest.raises(UnsupportedPobRevision):
        validate_pob_path(PobConfig(pob_path=pob))
    assert validate_pob_path(PobConfig(pob_path=pob, supported_head=_git("rev-parse", "HEAD", cwd=pob)))["head"]


def test_an_installed_pob_of_another_version_is_logged_once(tmp_path, only_pob_files, monkeypatch, caplog) -> None:
    monkeypatch.setattr(config_module, "_untested_version_logged", set())
    pob = _make_install(tmp_path / "PoB2")          # manifest 0.23.1, not the tested release
    with caplog.at_level(logging.WARNING, logger="exilelens.config"):
        validate_pob_path(PobConfig(pob_path=pob))
        validate_pob_path(PobConfig(pob_path=pob))
    assert [r.getMessage() for r in caplog.records].count("pob_version_untested installed=0.23.1 tested=0.28.0") == 1


# --- PB-10 --------------------------------------------------------------------------------------------------------------


@pytest.mark.skipif(sys.platform != "win32", reason="Job Objects are Windows-only")
def test_the_worker_ends_when_the_app_process_is_killed(tmp_path) -> None:
    import ctypes

    app = tmp_path / "app.py"
    app.write_text(textwrap.dedent("""
        import subprocess, sys, time
        sys.path.insert(0, sys.argv[1])
        from exilelens.platform.windows.process_job import end_with_this_process
        worker = subprocess.Popen([sys.executable, "-I", "-S", "-c", "import time; time.sleep(60)"])
        print(worker.pid, end_with_this_process(worker), flush=True)
        time.sleep(60)
    """), encoding="utf-8")
    proc = subprocess.Popen([sys.executable, "-I", str(app), str(SRC)], stdout=subprocess.PIPE, text=True)
    try:
        pid_text, bound = proc.stdout.readline().split()
    finally:
        proc.kill()  # the app dies without any shutdown of its own
        proc.wait(30)
        proc.stdout.close()
    worker_pid = int(pid_text)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = ctypes.c_void_p
    synchronize, terminate = 0x00100000, 0x0001
    handle = kernel32.OpenProcess(synchronize | terminate, False, worker_pid)
    if not handle:
        assert bound == "True"
        return  # already gone
    try:
        ended = kernel32.WaitForSingleObject(ctypes.c_void_p(handle), 10_000) == 0
        if not ended:
            kernel32.TerminateProcess(ctypes.c_void_p(handle), 1)
    finally:
        kernel32.CloseHandle(ctypes.c_void_p(handle))
    assert bound == "True" and ended, "the worker outlived the app"
