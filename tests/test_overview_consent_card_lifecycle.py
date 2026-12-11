"""The Overview privacy card is deleted after Save / Not now; the next refresh must not touch it (EL-APP-099)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest


@pytest.fixture()
def overview_with_card(monkeypatch):
    from PySide6.QtWidgets import QApplication, QVBoxLayout, QWidget

    from exilelens.app.settings import AppSettings
    from exilelens.cloud import consent, hooks
    from exilelens.ui.overview_page import OverviewPage

    app = QApplication.instance() or QApplication([])
    cloud = SimpleNamespace()
    settings = AppSettings()
    monkeypatch.setattr(hooks, "get", lambda: cloud)
    monkeypatch.setattr(consent, "should_show_card", lambda s, _c, onboarding_pending: not s.privacy_card_resolved)
    monkeypatch.setattr(consent, "set_consent", lambda s, **_k: setattr(s, "privacy_card_resolved", True))
    monkeypatch.setattr(consent, "dismiss_card", lambda s: setattr(s, "privacy_card_resolved", True))
    monkeypatch.setattr("exilelens.app.settings.onboarding_required", lambda _s: False)

    host = QWidget()
    slot = QVBoxLayout(host)
    page = SimpleNamespace(_status=None, _consent_card=None, _consent_slot=slot, settings=settings)
    page._forget_consent_card = lambda: OverviewPage._forget_consent_card(page)
    page.sync = lambda: OverviewPage._sync_consent_card(page)
    yield page, app
    host.deleteLater()


def _flush_deletes(app) -> None:
    from PySide6.QtCore import QCoreApplication, QEvent

    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()


@pytest.mark.parametrize("button", ["save_button", "later_button"])
def test_refresh_after_the_card_resolved_itself_does_not_raise(overview_with_card, button: str) -> None:
    page, app = overview_with_card
    page.sync()
    card = page._consent_card
    assert card is not None

    getattr(card, button).click()
    assert page._consent_card is None  # forgotten at once, before Qt deletes the widget

    _flush_deletes(app)
    page.sync()  # was: RuntimeError, Internal C++ object (ConsentCard) already deleted
    page._status = SimpleNamespace(key="NOT_READY", health=None)
    page.sync()
    assert page._consent_card is None  # resolved for good: not recreated


def test_a_card_deleted_by_qt_is_forgotten_instead_of_raising(overview_with_card) -> None:
    import shiboken6

    page, app = overview_with_card
    page.sync()
    card = page._consent_card
    card.resolved.disconnect()  # simulate a deletion that did not go through Save / Not now
    card.deleteLater()
    _flush_deletes(app)
    assert not shiboken6.isValid(card)

    page.sync()  # must not raise on the dead wrapper
    assert page._consent_card is None or shiboken6.isValid(page._consent_card)
