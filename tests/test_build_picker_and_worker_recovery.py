"""Change build opens where Path of Building saves builds, explains game Build Planner files, and survives a dead worker.

Player report (1.1.2): the picker kept opening in ``Documents/My Games/Path of Exile 2/BuildPlanner`` (the folder of
a ``.build`` file chosen earlier, a game Build Planner file that is not a PoB build); and once the PoB worker had
exited, every Change build failed with "PoB worker is not running (method load_build)" while the status still said
Connected, because only an Item Check restarted the worker.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from exilelens.app.build_state import BuildState
from exilelens.app.pob_builds_folder import build_picker_start_folder, is_game_build_planner_file, pob_builds_folder
from exilelens.app.setup_status import GAME_BUILD_PLANNER_HINT, check_build_file
from exilelens.engine import SubprocessWorkerClient
from exilelens.errors import WORKER_NOT_RUNNING, WORKER_STATE, WorkerUnhealthy
from tests.test_perf01_async_build_load import (  # noqa: F401 - controller_and_engine is a fixture
    _fake_boot,
    _HeldEngine,
    _pump,
    _settled,
    _write_build,
    controller_and_engine,
)

pytestmark = pytest.mark.itemcheck

POB_XML = '<PathOfBuilding2><Build level="90"/></PathOfBuilding2>'


def _documents(tmp_path: Path) -> Path:
    docs = tmp_path / "Documents"
    (docs / "Path of Building (PoE2)" / "Builds").mkdir(parents=True)
    planner = docs / "My Games" / "Path of Exile 2" / "BuildPlanner"
    planner.mkdir(parents=True)
    (planner / "Unnamed Build - Default [0.5].build").write_text('{"not": "xml"}', encoding="utf-8")
    return docs


# --- where PoB saves builds ----------------------------------------------------------------------------------------


def test_installed_pob_builds_folder_is_in_documents(tmp_path: Path) -> None:
    docs = _documents(tmp_path)
    assert pob_builds_folder("", documents=docs) == docs / "Path of Building (PoE2)" / "Builds"


def test_build_save_path_set_in_pob_options_wins(tmp_path: Path) -> None:
    docs = _documents(tmp_path)
    custom = tmp_path / "MyBuilds"
    custom.mkdir()
    (docs / "Path of Building (PoE2)" / "Settings.xml").write_text(
        f'<PathOfBuilding2><Misc buildPath="{custom}"/></PathOfBuilding2>', encoding="utf-8"
    )
    assert pob_builds_folder("", documents=docs) == custom


def test_a_missing_or_broken_custom_save_path_falls_back_to_builds(tmp_path: Path) -> None:
    docs = _documents(tmp_path)
    settings = docs / "Path of Building (PoE2)" / "Settings.xml"
    settings.write_text(f'<PathOfBuilding2><Misc buildPath="{tmp_path / "gone"}"/></PathOfBuilding2>', encoding="utf-8")
    assert pob_builds_folder("", documents=docs) == docs / "Path of Building (PoE2)" / "Builds"
    settings.write_text("<not closed", encoding="utf-8")
    assert pob_builds_folder("", documents=docs) == docs / "Path of Building (PoE2)" / "Builds"


def test_portable_pob_keeps_builds_next_to_launch_lua(tmp_path: Path) -> None:
    pob = tmp_path / "PoB"
    (pob / "Builds").mkdir(parents=True)
    assert pob_builds_folder(str(pob), documents=tmp_path / "NoDocs") == pob / "Builds"
    assert pob_builds_folder("", documents=tmp_path / "NoDocs") is None


# --- picker start folder -------------------------------------------------------------------------------------------


def test_picker_after_a_build_planner_file_opens_in_pob_builds(tmp_path: Path) -> None:
    docs = _documents(tmp_path)
    planner_file = docs / "My Games" / "Path of Exile 2" / "BuildPlanner" / "Unnamed Build - Default [0.5].build"
    expected = str(docs / "Path of Building (PoE2)" / "Builds")
    assert build_picker_start_folder(str(planner_file), documents=docs) == expected
    planner_file.unlink()                                   # the reported case: the configured file is gone too
    assert build_picker_start_folder(str(planner_file), documents=docs) == expected


def test_picker_opens_in_the_folder_of_a_valid_current_build(tmp_path: Path) -> None:
    docs = _documents(tmp_path)
    elsewhere = tmp_path / "Shared" / "Mine.xml"
    elsewhere.parent.mkdir()
    elsewhere.write_text(POB_XML, encoding="utf-8")
    assert build_picker_start_folder(str(elsewhere), documents=docs) == str(elsewhere.parent)
    assert build_picker_start_folder("", documents=docs) == str(docs / "Path of Building (PoE2)" / "Builds")


def test_picker_without_any_pob_folder_never_opens_in_build_planner(tmp_path: Path) -> None:
    planner = tmp_path / "BuildPlanner"
    planner.mkdir()
    planner_file = planner / "x.build"
    planner_file.write_text("{}", encoding="utf-8")
    assert build_picker_start_folder(str(planner_file), documents=tmp_path / "NoDocs") == ""
    gone = tmp_path / "Old" / "gone.xml"
    gone.parent.mkdir()
    assert build_picker_start_folder(str(gone), documents=tmp_path / "NoDocs") == str(gone.parent)


# --- .build files are explained ------------------------------------------------------------------------------------


def test_build_planner_file_is_explained_even_when_it_no_longer_exists(tmp_path: Path) -> None:
    missing = tmp_path / "Unnamed Build - Default [0.5].build"
    for path in (missing, _documents(tmp_path) / "My Games" / "Path of Exile 2" / "BuildPlanner" / "Unnamed Build - Default [0.5].build"):
        check = check_build_file(str(path))
        assert not check.ok and check.label == "GAME BUILD PLANNER FILE"
        assert check.detail == GAME_BUILD_PLANNER_HINT
    assert "Save As" in GAME_BUILD_PLANNER_HINT and "Path of Building (PoE2)" in GAME_BUILD_PLANNER_HINT
    assert is_game_build_planner_file("A.BUILD") and not is_game_build_planner_file("a.xml")


def test_picker_refuses_a_build_planner_file_for_every_caller(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from exilelens.app import pob_builds_folder as module
    from exilelens.ui import setup_dialog

    docs = _documents(tmp_path)
    monkeypatch.setattr(module, "documents_folder", lambda: docs)
    planner_file = docs / "My Games" / "Path of Exile 2" / "BuildPlanner" / "Unnamed Build - Default [0.5].build"
    opened: list[str] = []
    warnings: list[str] = []

    def dialog(_parent, _title, start, _filters):
        opened.append(start)
        return str(planner_file), ""

    monkeypatch.setattr(setup_dialog.QFileDialog, "getOpenFileName", dialog)
    monkeypatch.setattr(setup_dialog.QMessageBox, "warning", lambda _p, _t, text: warnings.append(text))
    assert setup_dialog.pick_build_file(str(planner_file)) == ""
    assert opened == [str(docs / "Path of Building (PoE2)" / "Builds")]
    assert warnings == [GAME_BUILD_PLANNER_HINT]

    good = docs / "Path of Building (PoE2)" / "Builds" / "Mine.xml"
    good.write_text(POB_XML, encoding="utf-8")
    monkeypatch.setattr(setup_dialog.QFileDialog, "getOpenFileName", lambda *_a: (str(good), ""))
    assert setup_dialog.pick_build_file(str(planner_file)) == str(good)
    assert len(warnings) == 1


# --- dead worker -----------------------------------------------------------------------------------------------------


def test_a_request_to_an_exited_worker_says_it_was_not_running() -> None:
    client = SubprocessWorkerClient.__new__(SubprocessWorkerClient)
    client._proc = None
    client._stderr_tail = []  # type: ignore[assignment]
    with pytest.raises(WorkerUnhealthy) as raised:
        client.request("load_build")
    assert raised.value.details[WORKER_STATE] == WORKER_NOT_RUNNING


class _ExitedEngine(_HeldEngine):
    def load_build(self, path: str, *, context: str, source) -> dict:
        raise WorkerUnhealthy("PoB worker is not running (method load_build)", {"method": "load_build", WORKER_STATE: WORKER_NOT_RUNNING})


def _with_exited_worker(controller) -> _ExitedEngine:
    dead = _ExitedEngine()
    controller.lane.engine = dead  # type: ignore[assignment]
    return dead


def test_change_build_on_an_exited_worker_restarts_it_and_loads_the_build(controller_and_engine, monkeypatch) -> None:
    controller, _engine, tmp_path = controller_and_engine
    dead = _with_exited_worker(controller)
    boots = _fake_boot(monkeypatch)
    build = tmp_path / "Mine.xml"
    _write_build(build, "mine")

    controller.change_build(str(build))
    assert _pump(lambda: _settled(controller) and controller.build_info.state is BuildState.READY)
    assert dead.shut_down and len(boots) == 1 and controller.engine is boots[0]
    assert controller.build_info.path == str(build.resolve())
    assert controller.finished_log == [(True, str(build.resolve()), "")]  # type: ignore[attr-defined]
    assert controller.lane.recovery_attempted is False


def test_a_worker_that_dies_while_loading_a_build_still_fails_that_load(controller_and_engine, monkeypatch) -> None:
    controller, engine, tmp_path = controller_and_engine
    boots = _fake_boot(monkeypatch)
    engine.unhealthy = True                                     # "ended unexpectedly during load_build": no worker_state
    build = tmp_path / "Heavy.xml"
    _write_build(build, "heavy")

    controller.load_build_async(str(build))
    assert _pump(lambda: _settled(controller) and controller.finished_log)  # type: ignore[attr-defined]
    assert controller.build_info.state is BuildState.FAILED
    assert boots == [] and controller.engine is engine
    assert controller.finished_log[0][0] is False  # type: ignore[attr-defined]


def test_only_one_restart_until_a_build_loads_again(controller_and_engine, monkeypatch) -> None:
    controller, _engine, tmp_path = controller_and_engine
    _with_exited_worker(controller)
    boots = _fake_boot(monkeypatch)
    controller.lane.recovery_attempted = True
    build = tmp_path / "Mine.xml"
    _write_build(build, "mine")

    controller.load_build_async(str(build))
    assert _pump(lambda: _settled(controller) and controller.finished_log)  # type: ignore[attr-defined]
    assert boots == []
    assert controller.build_info.state is BuildState.FAILED
    assert "not running" in controller.finished_log[0][2]  # type: ignore[attr-defined]


def test_a_replacement_worker_that_cannot_boot_answers_the_waiting_change_build(controller_and_engine, monkeypatch) -> None:
    from exilelens.errors import PobBootFailed

    controller, _engine, tmp_path = controller_and_engine
    _with_exited_worker(controller)
    _fake_boot(monkeypatch)
    monkeypatch.setattr(_HeldEngine, "start", lambda self: (_ for _ in ()).throw(PobBootFailed("lua would not boot")))
    build = tmp_path / "Mine.xml"
    _write_build(build, "mine")

    controller.change_build(str(build))
    assert _pump(lambda: bool(controller.finished_log))  # type: ignore[attr-defined]
    ok, path, reason = controller.finished_log[-1]  # type: ignore[attr-defined]
    assert ok is False and path == str(build.resolve()) and "lua would not boot" in reason
    assert controller.build_info.state is BuildState.FAILED
