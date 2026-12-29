"""Path of Building was updated while ExileLens kept running (support report 0744d991).

The worker keeps PoB's Lua in memory but reads the calculation modules again with every build, so after an update the
old and the new code were mixed and no build loaded until the player restarted ExileLens.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from exilelens.app.build_state import BuildState
from exilelens.app.controller import POB_UPDATED_MESSAGE
from exilelens.config import PobConfig, pob_manifest_digest
from exilelens.engine import Engine, SubprocessWorkerClient
from exilelens.errors import PobBootFailed
from exilelens.tree.tracked_loader import TrackedTreeLoader
from tests.test_gui_blocking import _RestartRig, rig  # noqa: F401 - the restart fixture
from tests.test_stale_build_reload_controller import _write_build

pytestmark = pytest.mark.itemcheck


def _update(rig: _RestartRig) -> list[str]:  # noqa: F811
    rig.engine.pob_updated_on_disk = lambda: True  # type: ignore[attr-defined]
    messages: list[str] = []
    rig.controller.state_message.connect(messages.append)
    return messages


# ----------------------------------------------------------------------------------------------- noticing the update


@pytest.fixture
def pob(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path / "pob"
    folder.mkdir()
    (folder / "manifest.xml").write_text('<PoBVersion><Version number="0.23.1"/></PoBVersion>', encoding="utf-8")
    monkeypatch.setattr(SubprocessWorkerClient, "start", lambda self: None)
    monkeypatch.setattr(SubprocessWorkerClient, "shutdown", lambda self: None)
    return folder


def _started(pob: Path) -> Engine:
    engine = Engine(PobConfig(pob_path=pob), use_subprocess=True)
    engine.start()
    return engine


def test_a_new_manifest_means_pob_was_updated(pob: Path) -> None:
    engine = _started(pob)
    assert engine.pob_updated_on_disk() is False
    (pob / "manifest.xml").write_text('<PoBVersion><Version number="0.28.0"/></PoBVersion>', encoding="utf-8")
    assert engine.pob_updated_on_disk() is True
    assert _started(pob).pob_updated_on_disk() is False


def test_a_rewritten_but_equal_manifest_is_not_an_update(pob: Path) -> None:
    engine = _started(pob)
    manifest = pob / "manifest.xml"
    manifest.write_bytes(manifest.read_bytes())
    assert engine.pob_updated_on_disk() is False


def test_an_unreadable_manifest_never_restarts_anything(pob: Path) -> None:
    engine = _started(pob)
    (pob / "manifest.xml").unlink()
    assert pob_manifest_digest(pob) == ""
    assert engine.pob_updated_on_disk() is False
    without = _started(pob)
    (pob / "manifest.xml").write_text("<PoBVersion/>", encoding="utf-8")
    assert without.pob_updated_on_disk() is False


def test_an_update_during_the_boot_counts_as_newer(pob: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        SubprocessWorkerClient, "start", lambda self: (pob / "manifest.xml").write_text("<PoBVersion/>", encoding="utf-8")
    )
    assert _started(pob).pob_updated_on_disk() is True


def test_the_tree_worker_is_replaced_too(pob: Path) -> None:
    loader = TrackedTreeLoader(PobConfig(pob_path=pob))
    first = loader._ensure_engine()
    assert loader._ensure_engine() is first
    (pob / "manifest.xml").write_text("<PoBVersion/>", encoding="utf-8")
    second = loader._ensure_engine()
    assert second is not first and loader._ensure_engine() is second


# ------------------------------------------------------------------------------------- replacing the worker on refresh


def test_refresh_loads_the_build_on_a_new_worker_and_says_why(rig: _RestartRig) -> None:  # noqa: F811
    messages = _update(rig)
    path = rig.controller.build_info.path
    outcomes: list[tuple[bool, str, str]] = []
    rig.controller.build_load_finished.connect(lambda *row: outcomes.append(row))

    rig.controller.reload_evaluation_build()   # the file did not change: only PoB did

    rig.wait(lambda: rig.boots and rig.ready(), "the build on the new worker")
    assert rig.killed.is_set() and len(rig.boots) == 1
    assert rig.controller.engine is rig.boots[0] and rig.boots[0].loaded_source.path == path
    assert messages == [POB_UPDATED_MESSAGE]
    assert outcomes and all(ok and where == path for ok, where, _reason in outcomes)
    assert rig.controller.last_build_error == ""


def test_a_build_chosen_after_the_update_is_the_one_loaded(rig: _RestartRig, tmp_path: Path) -> None:  # noqa: F811
    _update(rig)
    other = tmp_path / "other.xml"
    _write_build(other, "other-build")
    rig.controller.change_build(str(other))
    rig.wait(lambda: rig.boots and rig.ready(), "the chosen build")
    assert rig.controller.build_info.path == str(other.resolve())
    assert rig.controller.settings.build_path == str(other.resolve())
    assert rig.boots[0].loaded_source.path == str(other.resolve()) and len(rig.boots) == 1


def test_an_unreadable_build_file_does_not_replace_a_working_worker(rig: _RestartRig) -> None:  # noqa: F811
    messages = _update(rig)
    path = Path(rig.controller.build_info.path)
    path.write_text("<half a build", encoding="utf-8")
    rig.controller.load_build_async(str(path))
    assert rig.controller.build_info.state is BuildState.READY
    assert not rig.killed.is_set() and rig.boots == []
    assert POB_UPDATED_MESSAGE not in messages


def test_a_running_item_check_is_answered_by_the_new_worker(rig: _RestartRig) -> None:  # noqa: F811
    request_id = rig.start_held_check()
    _update(rig)
    rig.controller.load_build_async(rig.controller.build_info.path)
    rig.evaluation_gate.set()
    rig.wait(lambda: rig.finished == [request_id], "the held check's result")
    assert rig.errors == [] and rig.controller.engine is rig.boots[0]


def test_a_new_pob_that_does_not_start_is_reported(rig: _RestartRig) -> None:  # noqa: F811
    _update(rig)
    rig.boot_error = PobBootFailed("lua would not boot")
    rig.controller.reload_evaluation_build()
    rig.wait(lambda: rig.failures, "the failed boot")
    assert rig.controller.build_info.state is BuildState.FAILED
    assert "lua would not boot" in rig.controller.build_info.error_message
    assert not rig.controller.build_load_pending


def test_an_unchanged_pob_keeps_its_worker(rig: _RestartRig) -> None:  # noqa: F811
    rig.engine.pob_updated_on_disk = lambda: False  # type: ignore[attr-defined]
    rig.controller.load_build_async(rig.controller.build_info.path)
    rig.wait(rig.ready, "the reload")
    assert rig.boots == [] and not rig.killed.is_set()
