"""Setup dialog: one way out at a time, and no red "Build required" while Path of Building is still missing."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication

import exilelens.ui.onboarding_dialog as onboarding
from exilelens.app.readiness import AppReadiness, ReadinessStatus
from exilelens.app.settings import AppSettings


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


class _Controller(QObject):
    build_changed = Signal(object)
    engine_ready = Signal()
    engine_failed = Signal(str)

    def __init__(self, name: str = "") -> None:
        super().__init__()
        self.build_info = SimpleNamespace(name=name)


def _dialog(qapp, monkeypatch, state: AppReadiness, *, build_name: str = ""):
    monkeypatch.setattr(onboarding, "derive_readiness", lambda _s, _c: ReadinessStatus(state, ""))
    settings = AppSettings()
    settings.pob_path = ""
    return onboarding.OnboardingDialog(settings, _Controller(build_name))


def test_until_ready_only_finish_later_is_offered(qapp, monkeypatch) -> None:
    dialog = _dialog(qapp, monkeypatch, AppReadiness.BUILD_REQUIRED)
    assert dialog._skip.isVisibleTo(dialog) and dialog._skip.text() == "Finish setup later"
    assert not dialog._finish.isVisibleTo(dialog)


def test_when_ready_only_start_is_offered(qapp, monkeypatch) -> None:
    dialog = _dialog(qapp, monkeypatch, AppReadiness.READY, build_name="Spark Stormweaver")
    assert dialog._finish.isVisibleTo(dialog) and dialog._finish.isEnabled()
    assert not dialog._skip.isVisibleTo(dialog)


@pytest.mark.parametrize("state", [AppReadiness.POB_NOT_FOUND, AppReadiness.INITIALIZING, AppReadiness.RUNTIME_ERROR])
def test_build_waits_for_pob_instead_of_failing(qapp, monkeypatch, state) -> None:
    dialog = _dialog(qapp, monkeypatch, state, build_name="Spark Stormweaver")
    # PoB is already "Detected" while it starts, so the build line says it waits for PoB to start, not to be found.
    expected = "Loads once Path of Building starts" if state is AppReadiness.INITIALIZING else "Waiting for Path of Building"
    assert dialog._build_status.text() == expected
    assert dialog._build_status.status() == "neutral"
