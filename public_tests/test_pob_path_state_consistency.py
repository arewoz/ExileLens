"""Focused regression coverage for PoB folder selection state handling.

The supported flow is the visible **Change folder** action on the Path of Building card (and **Detect**, which
ends in the same place); the tests drive that action and assert what the user can rely on, not private widgets.
"""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QObject, Signal
from PySide6.QtWidgets import QApplication

from exilelens.app.settings import AppSettings
from exilelens.items.item_check_settings import ItemCheckProSettings
from exilelens.ui.dashboard_pages import SettingsPage


def _make_valid_pob(root: Path) -> Path:
    for relative in (
        "Launch.lua",
        "Modules/Main.lua",
        "Modules/Build.lua",
        "Data/ModItem.lua",
        "lua51.dll",
        "lua/xml.lua",
    ):
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("", encoding="utf-8")
    return root


class _HotkeyStub(QObject):
    hotkey_tested = Signal()


class _BuildSyncStub(QObject):
    changed = Signal()

    def status(self) -> dict:
        return {
            "available": False,
            "enabled": False,
            "opted_in": False,
            "reason": "Select a local build to configure synchronization.",
            "message": "",
            "last_synced": 0.0,
        }


class _DummyController(QObject):
    value_profile_changed = Signal(str)
    build_changed = Signal(object)
    baseline_state_changed = Signal(object)
    engine_ready = Signal()
    engine_failed = Signal(str)

    def __init__(self, settings: AppSettings) -> None:
        super().__init__()
        self.settings = settings
        self.build_info = SimpleNamespace(state=None, path="", name="")
        self.price_check_hotkey = _HotkeyStub()
        self.build_sync = _BuildSyncStub(self)
        self.restart_calls = 0

    def engine_status(self) -> str:
        return "ready"

    def active_build_status(self):
        return None

    def restart_engine(self) -> None:
        self.restart_calls += 1

    def item_check_settings(self) -> ItemCheckProSettings:
        return ItemCheckProSettings.from_dict(self.settings.item_check_pro)


def _choose_folder(monkeypatch, page: SettingsPage, folder: Path) -> list[str]:
    """Click Change folder with the native folder picker answering ``folder``; returns the saved pob_path values."""
    saved: list[str] = []
    monkeypatch.setattr("exilelens.ui.dashboard_pages.save_settings", lambda _settings: saved.append(_settings.pob_path))
    monkeypatch.setattr("exilelens.ui.dashboard_pages.QMessageBox.warning", lambda *args, **kwargs: None)
    monkeypatch.setattr("exilelens.ui.setup_dialog.pick_pob_directory", lambda _current: str(folder))
    page._change_pob_btn.click()
    return saved


_LIVE: list[QObject] = []


@pytest.fixture(autouse=True)
def _destroy_qt_objects_before_interpreter_exit():
    """Every SettingsPage built here is a parentless top-level widget. Left alone they are destroyed by garbage
    collection at interpreter exit, in no defined order relative to the QApplication, which intermittently aborts the
    process *after* pytest has already printed a green summary (seen with PySide6 6.12.0). Delete them while the
    application is still alive and its event loop can run the deferred deletes."""
    yield
    while _LIVE:
        _LIVE.pop().deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app = QApplication.instance()
    if app is not None:
        app.processEvents()


def _page(settings: AppSettings, controller: _DummyController | None = None) -> SettingsPage:
    app = QApplication.instance() or QApplication([])
    assert app is not None
    controller = controller or _DummyController(settings)
    page = SettingsPage(settings, controller)
    _LIVE.extend([page, controller])
    return page


def test_invalid_candidate_keeps_valid_connection(monkeypatch, tmp_path: Path) -> None:
    valid_path = _make_valid_pob(tmp_path / "previous-good")
    settings = AppSettings(pob_path=str(valid_path))
    controller = _DummyController(settings)
    page = _page(settings, controller)

    saved = _choose_folder(monkeypatch, page, tmp_path / "not-a-pob")

    assert settings.pob_path == str(valid_path)                    # the known-good folder is untouched
    assert page._pob_path_label.full_text() == str(valid_path)     # and still what the card shows
    assert saved == []                                             # the invalid folder was never persisted
    assert controller.restart_calls == 0                           # nothing reconnected against invalid state


def test_invalid_candidate_keeps_unconfigured_state(monkeypatch, tmp_path: Path) -> None:
    settings = AppSettings(pob_path="")
    controller = _DummyController(settings)
    page = _page(settings, controller)

    saved = _choose_folder(monkeypatch, page, tmp_path / "not-a-pob")

    assert settings.pob_path == ""                                 # still unconfigured
    assert page._pob_path_label.full_text() == ""                  # no phantom path on the card
    assert saved == []
    assert controller.restart_calls == 0


def test_valid_candidate_persists_and_restarts(monkeypatch, tmp_path: Path) -> None:
    settings = AppSettings(pob_path="")
    controller = _DummyController(settings)
    page = _page(settings, controller)
    candidate = _make_valid_pob(tmp_path / "next-good")

    saved = _choose_folder(monkeypatch, page, candidate)

    assert settings.pob_path == str(candidate)
    assert saved == [str(candidate)]                               # persisted once, after validation
    assert controller.restart_calls == 1                           # the worker is restarted against it
    assert page._pob_path_label.full_text() == str(candidate)      # and the card shows it


def test_choosing_the_already_configured_folder_changes_nothing(monkeypatch, tmp_path: Path) -> None:
    valid_path = _make_valid_pob(tmp_path / "current")
    settings = AppSettings(pob_path=str(valid_path))
    controller = _DummyController(settings)
    page = _page(settings, controller)

    saved = _choose_folder(monkeypatch, page, valid_path)

    assert saved == [] and controller.restart_calls == 0           # Reconnect, not Change folder, restarts the same folder
