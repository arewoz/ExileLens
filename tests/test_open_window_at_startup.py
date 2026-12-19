"""Settings > Startup: "Open the window at startup". Off (the default) keeps the tray-only start."""

from __future__ import annotations

import json
import os
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

from exilelens.app import main as main_module
from exilelens.app.main import ExileLensApp
from exilelens.app.settings import ONBOARDING_VERSION, AppSettings, load_settings, save_settings, settings_path
from tests.test_ui_settings_diagnostics_regroup import _go, harness  # noqa: F401 (pytest fixture)

pytestmark = pytest.mark.itemcheck


def test_off_by_default_and_remembered(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    assert AppSettings().open_window_at_startup is False
    assert AppSettings.from_dict({"schema_version": 26}).open_window_at_startup is False
    assert AppSettings.from_dict({"schema_version": 26, "open_window_at_startup": "yes"}).open_window_at_startup is False
    save_settings(AppSettings(open_window_at_startup=True))
    assert json.loads(settings_path().read_text(encoding="utf-8"))["open_window_at_startup"] is True
    assert load_settings().open_window_at_startup is True


class _Dashboard:
    def __init__(self, visible: bool = False) -> None:
        self.visible, self.shown = visible, 0

    def isVisible(self) -> bool:  # noqa: N802
        return self.visible

    def show_dashboard(self) -> None:
        self.shown += 1


def _start(monkeypatch, *, enabled: bool, onboarded: bool = True, visible: bool = False) -> tuple[list[str], _Dashboard]:
    """Run the two startup steps that decide what the player sees."""
    events: list[str] = []
    dashboard = _Dashboard(visible)
    shell = SimpleNamespace(
        settings=AppSettings(
            open_window_at_startup=enabled, onboarding_version_completed=ONBOARDING_VERSION if onboarded else 0
        ),
        dashboard=dashboard,
        tray=SimpleNamespace(
            show=lambda: events.append("tray"),
            show_startup_notification=lambda: events.append("notification"),
            isVisible=lambda: True,
        ),
        _show_settings_recovery_notice=lambda: None,
        _set_item_check_active=lambda active: None,
        _show_onboarding=lambda: events.append("setup"),
    )
    shell._open_window_at_startup = lambda: ExileLensApp._open_window_at_startup(shell)
    monkeypatch.setattr(main_module.QSystemTrayIcon, "isSystemTrayAvailable", staticmethod(lambda: True))
    monkeypatch.setattr(main_module.QTimer, "singleShot", staticmethod(lambda _delay, action: action()))
    ExileLensApp._show_tray(shell)
    ExileLensApp._begin_item_check_session(shell)
    return events, dashboard


def test_off_starts_in_the_tray_with_the_notification(monkeypatch) -> None:
    events, dashboard = _start(monkeypatch, enabled=False)
    assert events == ["tray", "notification"]
    assert dashboard.shown == 0


def test_on_opens_the_window_and_skips_the_notification(monkeypatch) -> None:
    events, dashboard = _start(monkeypatch, enabled=True)
    assert events == ["tray"]
    assert dashboard.shown == 1


def test_first_run_setup_comes_before_the_window(monkeypatch) -> None:
    events, dashboard = _start(monkeypatch, enabled=True, onboarded=False)
    assert "setup" in events
    assert dashboard.shown == 0


def test_a_window_already_opened_by_a_startup_problem_is_left_alone(monkeypatch) -> None:
    _events, dashboard = _start(monkeypatch, enabled=True, visible=True)
    assert dashboard.shown == 0


def test_the_settings_switch_stores_the_choice(harness) -> None:  # noqa: F811
    _go(harness, "settings-top", (980, 720))
    switch = harness.window._settings_page._open_at_startup
    assert switch.isChecked() is False
    switch.click()
    assert harness.settings.open_window_at_startup is True
    assert load_settings().open_window_at_startup is True
    switch.click()
    assert load_settings().open_window_at_startup is False
