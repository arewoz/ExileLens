"""PoE2 1.0 readiness: clearer fail-closed messages around a PoB/game update (docs/POE2_1_0_READINESS.md).

No PoB, no network. Covers only wording and routing: an unknown base is still refused, a PoB that fails to boot
still fails, and the trade-site link is still a plain browser URL.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from exilelens import TESTED_POB_VERSION
from exilelens.app.build_state import BuildInfo
from exilelens.app.controller import EvaluationController, EvaluationRequest
from exilelens.app.scheduler import BoundedEvaluationScheduler
from exilelens.config import pob_version_mismatch_note
from exilelens.errors import ItemUnsupported, PobBootFailed
from exilelens.items.unknown_base import UNKNOWN_BASE_TITLE, is_unknown_base_error, unknown_base_message
from exilelens.market.trade_url import official_trade_site_url

pytestmark = pytest.mark.itemcheck

_OFFICIAL_SOURCE = "https://raw.githubusercontent.com/PathOfBuildingCommunity/PathOfBuilding-PoE2/{branch}/src/"


def _fake_pob(root: Path, version: str) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "Launch.lua").write_text("-- stub", encoding="utf-8")
    (root / "manifest.xml").write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n<PoBVersion>\n'
        f'\t<Version branch="master" number="{version}" platform="win32"/>\n'
        f'\t<Source url="{_OFFICIAL_SOURCE}" part="program"/>\n'
        "</PoBVersion>\n",
        encoding="utf-8",
    )
    return root


# --- PoB version note on a failed boot ----------------------------------------------------------------------------


def test_newer_pob_gets_a_version_note(tmp_path: Path) -> None:
    pob = _fake_pob(tmp_path / "pob", "0.99.0")
    note = pob_version_mismatch_note(pob)
    assert "0.99.0" in note and TESTED_POB_VERSION in note
    assert "ExileLens update" in note


def test_tested_or_unknown_pob_version_adds_nothing(tmp_path: Path) -> None:
    assert pob_version_mismatch_note(_fake_pob(tmp_path / "same", TESTED_POB_VERSION)) == ""
    bare = tmp_path / "bare"
    bare.mkdir()
    assert pob_version_mismatch_note(bare) == ""          # no manifest: version unknown, keep the plain message
    assert pob_version_mismatch_note("") == ""
    assert pob_version_mismatch_note(None) == ""


def _boot_failure_message(pob_path: Path, error: Exception) -> str:
    class _Harness:
        _engine_booting = True
        _engine_error = ""
        _recovery_reload = None
        _boot_again = False
        build_info = BuildInfo()
        settings = type("S", (), {"pob_path": str(pob_path)})()
        emitted: list[str] = []

        class engine_failed:  # noqa: N801 - mimics a Qt signal attribute
            @staticmethod
            def emit(message: str) -> None:
                _Harness.emitted.append(message)

    harness = _Harness()
    EvaluationController._on_engine_boot_result(harness, None, error)  # type: ignore[arg-type]
    assert _Harness.emitted == [harness._engine_error]
    return harness._engine_error


def test_boot_failure_on_a_newer_pob_names_both_versions(tmp_path: Path) -> None:
    pob = _fake_pob(tmp_path / "pob", "1.0.0")
    message = _boot_failure_message(pob, PobBootFailed("Lua error during run worker_init: attempt to call a nil value"))
    assert message.startswith("Path of Building could not start: Lua error during run worker_init")
    assert "version 1.0.0" in message and f"tested with {TESTED_POB_VERSION}" in message


def test_boot_failure_on_the_tested_pob_keeps_the_plain_message(tmp_path: Path) -> None:
    pob = _fake_pob(tmp_path / "pob", TESTED_POB_VERSION)
    message = _boot_failure_message(pob, PobBootFailed("lua would not boot"))
    assert message == "Path of Building could not start: lua would not boot"


def test_non_boot_errors_are_not_annotated(tmp_path: Path) -> None:
    from exilelens.errors import PobPathInvalid

    pob = _fake_pob(tmp_path / "pob", "1.0.0")
    message = _boot_failure_message(pob, PobPathInvalid("Path of Building files could not be found."))
    assert "tested with" not in message


# --- Unknown base (e.g. a base added by a game patch before PoB has its data) --------------------------------------


def test_unknown_base_is_recognised_only_for_the_bridge_message() -> None:
    unresolved = ItemUnsupported("item base type could not be resolved", {"base_name": "Some New Sword"})
    assert is_unknown_base_error(unresolved)
    assert not is_unknown_base_error(ItemUnsupported("flask items are not supported", {}))
    assert not is_unknown_base_error(ItemUnsupported("jewel items are not supported", {}))
    assert not is_unknown_base_error(PobBootFailed("item base type could not be resolved"))


def test_unknown_base_message_names_the_base_and_the_fix() -> None:
    message = unknown_base_message(ItemUnsupported("item base type could not be resolved", {"base_name": "Some New Sword"}))
    assert "(Some New Sword)" in message
    assert "did not evaluate" in message and "update Path of Building" in message
    plain = unknown_base_message(ItemUnsupported("item base type could not be resolved", None))
    assert "base type," in plain and "()" not in plain


def _finish_with_error(error: Exception) -> list[tuple[Any, ...]]:
    scheduler: BoundedEvaluationScheduler[EvaluationRequest] = BoundedEvaluationScheduler(lambda request: None)

    class _Heartbeat:
        def note_eval_finished(self, request_id: int) -> None: ...
        def note_pending(self, request_id: int | None) -> None: ...

    class _Harness:
        lane = SimpleNamespace(scheduler=scheduler, heartbeat_state=_Heartbeat(), pending_request_id=None)
        lane.mark_pending = lambda request_id: setattr(_Harness.lane, "pending_request_id", request_id)
        _latest_request_id = 7
        _interrupted_request_id = None
        _presentation_generation = 1
        calls: list[tuple[Any, ...]] = []

        def _emit_item_check_error(self, request_id: int, message: str, **kwargs: Any) -> None:
            _Harness.calls.append((request_id, message, kwargs.get("title", ""), kwargs.get("engine_error")))

    EvaluationController._on_worker_finished(_Harness(), 7, None, error)  # type: ignore[arg-type]
    return _Harness.calls


def test_unknown_base_reaches_the_overlay_as_a_titled_explanation() -> None:
    error = ItemUnsupported("item base type could not be resolved", {"base_name": "Some New Sword"})
    [(request_id, message, title, engine_error)] = _finish_with_error(error)
    assert request_id == 7
    assert title == UNKNOWN_BASE_TITLE
    assert "Some New Sword" in message and "item base type could not be resolved" not in message
    assert engine_error is error                         # still recorded as EL-CHK-004 for diagnostics


def test_other_unsupported_items_keep_their_message() -> None:
    error = ItemUnsupported("flask items are not supported", {})
    [(_, message, title, _)] = _finish_with_error(error)
    assert (message, title) == ("flask items are not supported", "")


# --- Trade site link -----------------------------------------------------------------------------------------------


def test_trade_site_url_never_defaults_to_standard() -> None:
    assert official_trade_site_url() == "https://www.pathofexile.com/trade2/search/poe2"
    assert "Standard" not in official_trade_site_url(league="  ")


def test_trade_site_url_uses_the_chosen_league() -> None:
    url = official_trade_site_url(league="Conquerors of Wraeclast")
    assert url == "https://www.pathofexile.com/trade2/search/poe2/Conquerors%20of%20Wraeclast"
    assert official_trade_site_url(league="Standard", query_hint="a b").endswith("/Standard?q=a%20b")


# --- Untested PoB version while connected (P1) -------------------------------------------------------------------


class _ReadyController:
    build_info = None
    price_check_hotkey = None

    def __init__(self, pob: Path) -> None:
        self.settings = type("S", (), {"pob_path": str(pob), "overlay_enabled": False})()

    def engine_status(self) -> str:
        return "ready"

    def active_build_status(self):
        return None


def _ready_health(monkeypatch: pytest.MonkeyPatch, pob: Path):
    from exilelens.app.setup_status import SetupCheck
    from exilelens.ui.health import derive_health

    monkeypatch.setattr("exilelens.app.setup_status.check_pob_folder", lambda _path: SetupCheck(True, "FOUND"))
    controller = _ReadyController(pob)
    return derive_health(controller, controller.settings)


def test_connected_newer_pob_stays_ok_with_an_informational_note(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from exilelens.ui.health import header_status

    health = _ready_health(monkeypatch, _fake_pob(tmp_path / "pob", "1.0.0"))
    assert health.pob.status == "ok" and health.pob.value == "Connected · v1.0.0"
    assert "version 1.0.0" in health.pob.detail and f"tested with {TESTED_POB_VERSION}" in health.pob.detail
    assert header_status(health) == ("PoB connected · v1.0.0", "ok")   # never turns the header into a warning


def test_connected_tested_pob_has_no_note(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    health = _ready_health(monkeypatch, _fake_pob(tmp_path / "pob", TESTED_POB_VERSION))
    assert health.pob.status == "ok" and health.pob.detail == ""


def test_diagnostics_name_the_tested_pob_version(tmp_path: Path) -> None:
    from exilelens.app.diagnostics import build_global_diagnostics

    report = build_global_diagnostics(_ReadyController(_fake_pob(tmp_path / "pob", "1.0.0"))).render()
    assert "Version: 1.0.0" in report and f"Tested version: {TESTED_POB_VERSION}" in report


# --- Mod lines Path of Building did not understand (P4) -----------------------------------------------------------


def test_unparsed_mod_lines_add_an_informational_note_only() -> None:
    from exilelens.items.evaluation_outcome import _unsupported_or_unmodeled

    [note] = _unsupported_or_unmodeled([], {}, {"candidate_unparsed_mod_lines": 2})
    assert note["code"] == "POB_UNPARSED_MOD_LINES"
    assert note["detail"].startswith("2 mod lines on this item not understood by your Path of Building")
    [single] = _unsupported_or_unmodeled([], {}, {"candidate_unparsed_mod_lines": 1})
    assert single["detail"].startswith("1 mod line on")
    for absent in ({}, {"candidate_unparsed_mod_lines": 0}, {"candidate_unparsed_mod_lines": "x"}):
        assert _unsupported_or_unmodeled([], {}, absent) == []


def test_unparsed_mod_line_count_tolerates_old_or_odd_bridge_results() -> None:
    from exilelens.items.evaluation import _unparsed_mod_lines

    assert _unparsed_mod_lines({"unparsed_mod_lines": 3}) == 3
    assert _unparsed_mod_lines({}) == 0                    # an older bridge without the field
    assert _unparsed_mod_lines({"unparsed_mod_lines": -1}) == 0
    assert _unparsed_mod_lines(None) == 0


def test_overview_names_a_connected_pob_of_another_version_without_blocking(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Owner decision (N4): a non-blocking notice on Overview, the page the player sees first."""
    from types import SimpleNamespace

    from PySide6.QtWidgets import QApplication

    from exilelens.ui.components import StatusValue
    from exilelens.ui.overview_page import OverviewPage

    QApplication.instance() or QApplication([])
    health = _ready_health(monkeypatch, _fake_pob(tmp_path / "pob", "1.0.0"))
    notice = StatusValue("", "neutral")
    notice.setVisible(False)
    OverviewPage._apply_pob_version_notice(SimpleNamespace(_notice=notice), health.pob)
    assert not notice.isHidden() and notice.status() == "neutral"
    assert "version 1.0.0" in notice.text() and f"tested with {TESTED_POB_VERSION}" in notice.text()

    build_problem = StatusValue("Build reload failed — still using the build loaded at 12:00:00.", "error")
    build_problem.setVisible(True)
    OverviewPage._apply_pob_version_notice(SimpleNamespace(_notice=build_problem), health.pob)
    assert build_problem.text().startswith("Build reload failed"), "a build problem keeps the line"

    quiet = StatusValue("", "neutral")
    quiet.setVisible(False)
    tested = _ready_health(monkeypatch, _fake_pob(tmp_path / "tested", TESTED_POB_VERSION))
    OverviewPage._apply_pob_version_notice(SimpleNamespace(_notice=quiet), tested.pob)
    assert quiet.isHidden()
