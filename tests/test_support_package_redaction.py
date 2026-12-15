"""The support package never carries a Windows path, an account name or a build file name (PRIVACY.md)."""

from __future__ import annotations

import io
import json
import logging
import zipfile
from types import SimpleNamespace

import pytest

from exilelens.diagnostics.sanitize import sanitize_log_lines, sanitize_text

USER = "ExampleUser"
BUILD = "ExampleWitch"
PLAIN = rf"C:\Users\{USER}\Documents\Path of Building\Builds\{BUILD}.xml"
DOUBLED = PLAIN.replace("\\", "\\\\")
SPACED = rf"C:\Users\{USER} Second\Documents\Path of Building\Builds\{BUILD}.xml"


def _os_error(path: str = PLAIN) -> FileNotFoundError:
    return FileNotFoundError(2, "No such file or directory", path)


LEAKS = [
    pytest.param(PLAIN, id="single-backslashes"),
    pytest.param(DOUBLED, id="doubled-backslashes"),
    pytest.param(DOUBLED.replace("\\", "\\\\"), id="repr-of-a-repr"),
    pytest.param(str(_os_error()), id="str-oserror"),
    pytest.param(repr([f"lua: cannot open {PLAIN}", f"second {PLAIN}"]), id="list-repr"),
    pytest.param(f"PermissionError(13, 'Access is denied') filename='{DOUBLED}'", id="exception-repr"),
    pytest.param("\\\\?\\" + PLAIN, id="extended-prefix"),
    pytest.param(repr("\\\\?\\" + PLAIN), id="extended-prefix-repr"),
    pytest.param("\\\\?\\UNC\\server\\share\\" + USER + "\\" + BUILD + ".xml", id="extended-unc"),
    pytest.param(rf"\\server\share\{USER}\{BUILD}.xml", id="unc-share"),
    pytest.param(repr(rf"\\server\share\{USER}\{BUILD}.xml"), id="unc-share-repr"),
    pytest.param(SPACED, id="user-name-with-a-space"),
    pytest.param(repr(SPACED), id="user-name-with-a-space-repr"),
    pytest.param(PLAIN.replace("\\", "/"), id="forward-slashes"),
    pytest.param(SPACED.replace("\\", "/"), id="forward-slashes-user-name-with-a-space"),
    pytest.param(f"{SPACED.replace(chr(92), '/')} {SPACED.replace(chr(92), '/')}", id="two-forward-slash-paths"),
    pytest.param("file:///" + PLAIN.replace("\\", "/"), id="file-url"),
    pytest.param(rf"C:/Users\{USER} Second/Builds\{BUILD}.xml", id="mixed-slashes"),
]


@pytest.mark.parametrize("value", LEAKS)
def test_no_spelling_of_a_windows_path_survives(value: str) -> None:
    for clean in (sanitize_text(f"reason={value}"), *sanitize_log_lines([f"2026-12-01 10:00:00 ERROR x: reason={value}"])):
        assert USER not in clean and "Second" not in clean and BUILD not in clean
        assert clean.split("reason=")[0] == ("2026-12-01 10:00:00 ERROR x: " if clean.startswith("2026") else "")
        assert "<path>" in clean


def test_a_relative_users_folder_with_doubled_backslashes_hides_the_account_name() -> None:
    assert USER not in sanitize_text(rf"folder=Users\\{USER}")


@pytest.mark.parametrize(
    "value",
    [
        "update_check_failed reason=http_403",
        "see https://example.test/a/b?c=1 and http://example.test/x",
        "ratio a/b and 1:/2 at 10:00:00",
        "pob_worker_stopped pid=12 code=0",
    ],
)
def test_text_without_a_path_is_left_alone(value: str) -> None:
    assert sanitize_text(value) == value


def test_a_lua_error_keeps_its_line_number_and_message_after_a_forward_slash_path() -> None:
    clean = sanitize_text(f"lua: C:/Users/{USER}/PoB/Modules/Build.lua:12: attempt to index a nil value")
    assert clean == "lua: <path>:12: attempt to index a nil value"


def test_a_long_run_of_backslashes_is_handled_quickly() -> None:
    import time

    started = time.perf_counter()
    sanitize_text("\\" * 60_000)
    assert time.perf_counter() - started < 2.0


# --- the log call sites ----------------------------------------------------------------------------------------------


def test_the_worker_stderr_tail_is_logged_as_text_and_redacted(caplog: pytest.LogCaptureFixture) -> None:
    from exilelens.engine import SubprocessWorkerClient

    client = SubprocessWorkerClient.__new__(SubprocessWorkerClient)
    client._stderr_tail = [f"lua: cannot open {PLAIN}", "second line"]  # type: ignore[assignment]
    with caplog.at_level(logging.ERROR, logger="exilelens.engine"):
        error = client._unhealthy("worker ended", method="load_build")
    line = caplog.messages[-1]
    assert line.endswith(f"stderr_tail=lua: cannot open {PLAIN} | second line")
    assert error.details["stderr_tail"] == [f"lua: cannot open {PLAIN}", "second line"]
    (clean,) = sanitize_log_lines([line])
    assert USER not in clean and BUILD not in clean and clean.endswith("second line")


def _fail_boot(error: object) -> list[str]:
    from exilelens.app.build_state import BuildInfo
    from exilelens.app.controller import EvaluationController

    shown: list[str] = []
    stub = SimpleNamespace(
        _engine_booting=True,
        _engine_error="",
        _recovery_reload=None,
        _boot_again=False,
        build_info=BuildInfo(),
        settings=SimpleNamespace(pob_path=""),
        engine_failed=SimpleNamespace(emit=shown.append),
    )
    EvaluationController._on_engine_boot_result(stub, None, error)  # type: ignore[arg-type]
    return shown


def test_a_failed_boot_logs_the_os_error_without_its_file_name(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.ERROR, logger="exilelens.app.controller"):
        shown = _fail_boot(_os_error())
    assert "engine_failed reason=FileNotFoundError errno=2 strerror=No such file or directory" in caplog.messages
    assert USER not in caplog.text and BUILD not in caplog.text
    assert BUILD in shown[0]  # the player still sees, on this PC only, which file is missing


def test_a_failed_boot_still_logs_an_engine_error_message(caplog: pytest.LogCaptureFixture) -> None:
    from exilelens.errors import PobPathInvalid

    with caplog.at_level(logging.ERROR, logger="exilelens.app.controller"):
        _fail_boot(PobPathInvalid("Launch.lua is missing"))
        _fail_boot(None)
    assert "engine_failed reason=Launch.lua is missing" in caplog.messages
    assert "engine_failed reason=unknown error" in caplog.messages


# --- the package itself ----------------------------------------------------------------------------------------------


def test_the_package_hides_paths_and_leaves_out_the_loadout_name(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    from exilelens.diagnostics import bundle

    log = tmp_path / "poe2value.log"
    log.write_text(
        f"2026-12-01 10:00:00 ERROR exilelens.app.controller: engine_failed reason={_os_error()}\n"
        f"2026-12-01 10:00:01 ERROR exilelens.engine: pob_worker_unhealthy stderr_tail={[PLAIN]}\n"
        "2026-12-01 10:00:02 INFO exilelens.engine: pob_worker_started pid=12\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(bundle, "log_path", lambda: log)
    controller = SimpleNamespace(active_loadout="ExampleLoadout", active_item_set_id="1", settings=SimpleNamespace())

    payload = bundle.build_support_bundle_bytes(controller, controller.settings, reproduction_notes=f"it broke: {DOUBLED}")

    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        texts = {name: archive.read(name).decode("utf-8") for name in archive.namelist()}
    for name, text in texts.items():
        assert USER not in text and BUILD not in text and "ExampleLoadout" not in text, name
    assert json.loads(texts["summary.json"])["path_of_building"]["active_item_set_id"] == "1"
    assert "pob_worker_started pid=12" in texts["application.log.tail.txt"]


def test_a_log_tail_cut_inside_a_path_drops_the_broken_first_line(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    from exilelens.diagnostics import bundle

    rest = f"{USER}\\Documents\\{BUILD}.xml reason=x\n2026-12-01 10:00:02 INFO x: pob_worker_started pid=12\n"
    log = tmp_path / "poe2value.log"
    log.write_bytes(("2026-12-01 10:00:01 INFO x: path=C:\\Users\\" + rest).encode())
    monkeypatch.setattr(bundle, "log_path", lambda: log)
    monkeypatch.setattr(bundle, "MAX_LOG_TAIL_BYTES", len(rest))
    assert bundle._read_log_tail() == ["2026-12-01 10:00:02 INFO x: pob_worker_started pid=12"]


def test_an_error_without_a_message_is_logged_by_its_type() -> None:
    from exilelens.errors import error_log_text

    assert error_log_text(RuntimeError()) == "RuntimeError"
    assert error_log_text(ValueError("bad value")) == "bad value"
