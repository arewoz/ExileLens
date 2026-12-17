"""Supporter perk "Always open More info": the gate, the expanded start, and its switch in the supporter zone.

Owner decision 2026-12-17: the perk needs no capability of its own. Any verified lease that grants at least one
known capability unlocks it (the same supporter who has Seamless updates); a linked account without a paid tier
gets a valid lease with no capability and stays locked. No cloud change.

The expanded start must be the manual click, not a look-alike: the same toggle signal, so the frozen expansion
plan, the drawer width and the layout refresh follow the path a click on More info takes. The geometry test pins
that by comparing an auto-opened tooltip with one opened by ``toggle_more_info`` on the same result.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

from exilelens.app.settings import AppSettings, load_settings, save_settings, settings_path
from exilelens.app.updates import trust
from exilelens.cloud import entitlement, hooks
from exilelens.cloud.patreon import Credential, PatreonLink
from tests.test_more_info_drawer_layout_fix import _block
from tests.test_perf01_async_build_load import controller_and_engine  # noqa: F401 (pytest fixture)
from tests.test_r2_b_patreon_client import DEVICE_ID, DEVICE_TOKEN, NOW, Clock, fake_store, make_lease, sign

pytestmark = pytest.mark.itemcheck

ANCHOR = (300, 200)


# --- the gate -----------------------------------------------------------------------------------------------------


def _link(tmp_path: Path, clock: Clock | None = None) -> PatreonLink:
    link = PatreonLink(fake_store(tmp_path / "patreon"), base_url=lambda: "https://api.example.test", clock=clock or Clock())
    link.store.save_credential(Credential(DEVICE_ID, DEVICE_TOKEN))
    return link


@pytest.fixture
def _trust():
    with trust.use_test_trust_profile():
        yield


@pytest.mark.parametrize(
    "caps",
    [(entitlement.CAP_SEAMLESS_UPDATES,), (entitlement.CAP_AUTOMATIC_POB_SYNC,), tuple(entitlement.KNOWN_CAPABILITIES)],
)
def test_any_supporter_capability_unlocks_the_perk(tmp_path, _trust, caps) -> None:
    link = _link(tmp_path)
    link.store.save_lease(sign(make_lease(caps=caps)))
    assert link.supporter_allowed()


def test_no_lease_an_empty_lease_or_unknown_capabilities_stay_locked(tmp_path, _trust) -> None:
    link = _link(tmp_path)
    assert not link.supporter_allowed()                          # linked, no lease yet
    link.store.save_lease(sign(make_lease(caps=())))              # a linked account without a paid tier
    assert not link.supporter_allowed()
    link.store.save_lease(sign(make_lease(caps=("future_perk",))))
    assert not link.supporter_allowed()                          # unknown names are dropped by verification


def test_an_expired_or_tampered_lease_is_not_a_supporter(tmp_path, _trust) -> None:
    clock = Clock()
    link = _link(tmp_path, clock)
    envelope = sign(make_lease())
    link.store.save_lease(envelope)
    assert link.supporter_allowed()
    clock.now = NOW + 7 * 86400 + entitlement.CLOCK_SKEW_SECONDS + 1
    assert not link.supporter_allowed()
    clock.now = NOW
    envelope["lease"]["expires_at"] += 1                         # signature no longer matches
    link.store.save_lease(envelope)
    assert not link.supporter_allowed()


# --- the setting --------------------------------------------------------------------------------------------------


def test_the_setting_defaults_off_and_round_trips(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    assert AppSettings().overlay_more_info_always_open is False
    settings = load_settings()
    assert settings.overlay_more_info_always_open is False
    settings.overlay_more_info_always_open = True
    assert save_settings(settings)
    assert json.loads(settings_path().read_text(encoding="utf-8"))["overlay_more_info_always_open"] is True
    assert load_settings().overlay_more_info_always_open is True


@pytest.mark.parametrize("stored", ["yes", 1, "true", None])
def test_only_a_stored_true_turns_the_setting_on(tmp_path, monkeypatch, stored) -> None:
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    assert save_settings(load_settings())
    path = settings_path()
    data = json.loads(path.read_text(encoding="utf-8"))
    data["overlay_more_info_always_open"] = stored
    path.write_text(json.dumps(data), encoding="utf-8")
    assert load_settings().overlay_more_info_always_open is False


# --- the overlay --------------------------------------------------------------------------------------------------


def _app():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


@pytest.fixture
def widgets():
    from PySide6.QtCore import QCoreApplication, QEvent

    _app()
    made: list[Any] = []
    yield made
    for widget in made:
        if hasattr(widget, "dismiss"):
            widget.dismiss()
        widget.close()
        widget.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def _result(request_id: int) -> dict[str, Any]:
    block, model = _block(dense=True, item_name="Dragon Brow")
    presentation = dict(model)
    presentation["rarity"] = "RARE"
    presentation["more_info"] = block
    return {"presentation": presentation, "request_meta": {"request_id": request_id}}


def _overlay(widgets, *, always_open: bool, gate=None):
    from exilelens.ui.overlay import OverlayWindow

    settings = AppSettings(overlay_more_info_always_open=always_open, overlay_auto_hide_seconds=0.0)
    overlay = OverlayWindow(settings)
    widgets.append(overlay)
    if gate is not None:
        overlay.set_more_info_gate(gate)
    return overlay


def _check(overlay, request_id: int) -> None:
    """One Item Check, as the controller drives it: authorize, anchor at the cursor, then the result."""
    overlay.authorize_show(request_id)
    overlay.set_anchor_cursor(request_id, ANCHOR)
    overlay.show_result(request_id, _result(request_id))


def _settle(overlay) -> None:
    """Run the deferred layout refresh the way the event loop would."""
    if overlay._layout_refresh_timer.isActive():
        overlay._layout_refresh_timer.stop()
        overlay._run_layout_refresh()


def _shape(overlay) -> tuple:
    panel = overlay._panel
    return (
        overlay.geometry().getRect(),
        panel.detail_expanded,
        panel._drawer.isVisible(),
        panel._more_info.text(),
        overlay._expansion_plan.expanded_width_logical if overlay._expansion_plan else None,
    )


def test_off_by_default_the_tooltip_opens_compact_even_for_a_supporter(widgets) -> None:
    overlay = _overlay(widgets, always_open=False, gate=lambda: True)
    _check(overlay, 1)
    assert overlay.isVisible() and overlay._panel.more_info_offered
    assert not overlay._panel.detail_expanded
    assert overlay.width() == overlay._expansion_plan.compact_size_logical[0]


def test_a_supporter_with_the_setting_on_gets_more_info_expanded(widgets) -> None:
    overlay = _overlay(widgets, always_open=True, gate=lambda: True)
    _check(overlay, 1)
    _settle(overlay)
    panel = overlay._panel
    assert panel.detail_expanded and panel._drawer.isVisible()
    assert panel._more_info.text() == "Less info ‹"
    plan = overlay._expansion_plan
    assert plan is not None and overlay.width() == plan.expanded_width_logical


def test_the_expanded_start_has_the_same_geometry_as_a_click_on_more_info(widgets) -> None:
    auto = _overlay(widgets, always_open=True, gate=lambda: True)
    _check(auto, 1)
    _settle(auto)

    manual = _overlay(widgets, always_open=False, gate=lambda: True)
    _check(manual, 1)
    _settle(manual)
    manual.toggle_more_info()
    _settle(manual)

    assert _shape(auto) == _shape(manual)
    # The compact height was frozen before expanding, so closing it lands where a click-opened one does.
    auto.toggle_more_info()
    manual.toggle_more_info()
    _settle(auto)
    _settle(manual)
    assert _shape(auto) == _shape(manual)
    assert not auto._panel.detail_expanded


@pytest.mark.parametrize("gate", [None, lambda: False], ids=["no-gate", "no-lease"])
def test_without_a_lease_the_setting_does_nothing_and_a_click_still_works(widgets, gate) -> None:
    overlay = _overlay(widgets, always_open=True, gate=gate)
    _check(overlay, 1)
    assert not overlay._panel.detail_expanded
    overlay.toggle_more_info()                                    # More info is free; only the auto-open is a perk
    assert overlay._panel.detail_expanded


def test_a_gate_that_raises_fails_closed(widgets) -> None:
    def broken() -> bool:
        raise OSError("lease file unreadable")

    overlay = _overlay(widgets, always_open=True, gate=broken)
    _check(overlay, 1)
    assert not overlay._panel.detail_expanded and not overlay.more_info_opens_expanded()


def test_a_lease_that_expires_mid_session_turns_it_off_at_the_next_tooltip(widgets) -> None:
    supporter = {"valid": True}
    calls: list[bool] = []

    def gate() -> bool:
        calls.append(supporter["valid"])
        return supporter["valid"]

    overlay = _overlay(widgets, always_open=True, gate=gate)
    _check(overlay, 1)
    assert overlay._panel.detail_expanded

    supporter["valid"] = False                                    # the tooltip on screen keeps what it opened with
    assert overlay._panel.detail_expanded
    _check(overlay, 2)
    assert not overlay._panel.detail_expanded
    assert overlay.width() == overlay._expansion_plan.compact_size_logical[0]

    supporter["valid"] = True                                     # renewed: back at the next tooltip
    _check(overlay, 3)
    assert overlay._panel.detail_expanded
    assert calls == [True, False, True]                           # asked once per Item Check


def test_the_gate_is_not_asked_while_the_setting_is_off(widgets) -> None:
    asked: list[int] = []
    overlay = _overlay(widgets, always_open=False, gate=lambda: asked.append(1) or True)
    _check(overlay, 1)
    assert asked == []


def test_only_a_tooltip_that_offers_more_info_is_expanded(widgets) -> None:
    overlay = _overlay(widgets, always_open=False, gate=lambda: True)
    _check(overlay, 1)
    overlay.settings.overlay_more_info_always_open = True
    overlay._panel._more_info.hide()                              # e.g. a pinned or price-check surface
    assert not overlay._panel.more_info_offered
    overlay._open_more_info_if_wanted()
    assert not overlay._panel.detail_expanded


def test_escape_still_closes_the_auto_opened_pane_first(widgets) -> None:
    overlay = _overlay(widgets, always_open=True, gate=lambda: True)
    _check(overlay, 1)
    overlay._on_escape()
    assert overlay.isVisible() and not overlay._panel.detail_expanded
    overlay._on_escape()
    assert not overlay.requested_visible


def test_a_rescore_of_the_same_check_reopens_it_like_a_new_tooltip(widgets) -> None:
    overlay = _overlay(widgets, always_open=True, gate=lambda: True)
    _check(overlay, 1)
    overlay.show_last_result(_result(1))
    _settle(overlay)
    assert overlay._panel.detail_expanded
    assert overlay.width() == overlay._expansion_plan.expanded_width_logical


# --- the supporter zone (Settings › Updates › Supporter perks) --------------------------------------------------
# Owner, after testing the exe: the switch belongs in the Patreon zone with the other supporter perks, not under
# Overlay. Same gate, same locked look.


class _Cloud:
    def __init__(self, link: PatreonLink) -> None:
        self.patreon = link

    def configured(self) -> bool:  # the Privacy panel asks; no usage stats or reports here
        return False


@pytest.fixture
def settings_page(controller_and_engine):  # noqa: F811 (the imported fixture)
    from exilelens.ui.dashboard_pages import SettingsPage

    controller, _engine, _directory = controller_and_engine
    pages: list[Any] = []

    def make():
        page = SettingsPage(controller.settings, controller)
        pages.append(page)
        return page

    saved = hooks.get()
    try:
        yield controller, make
    finally:
        for page in pages:
            page.close()
            page.deleteLater()
        hooks.register(saved)


def _switch_names(widget) -> list[str]:
    from exilelens.ui.dashboard_widgets import ThemedSwitch

    return [switch.accessibleName() for switch in widget.findChildren(ThemedSwitch)]


def test_the_switch_lives_in_the_supporter_zone_after_the_update_switches(settings_page) -> None:
    from exilelens.ui.dashboard_widgets import SettingsSection

    _controller, make = settings_page
    hooks.register(None)
    page = make()
    zone = page._patreon_panel
    switch = zone.more_info_always_open
    assert zone.isAncestorOf(switch) and zone.isAncestorOf(zone._more_info_row)
    assert _switch_names(zone) == ["Automatically download updates", "Install when ExileLens closes", "Always open More info"]
    overlay = next(section for section in page.findChildren(SettingsSection) if section.title() == "Overlay")
    assert not any("More info" in name for name in _switch_names(overlay))
    assert not hasattr(page, "_more_info_always_open")
    assert zone._more_info_row.label.text() == "Always open More info"
    assert zone._more_info_row.helper.text() == "Item Check opens with the details pane already expanded."


def test_without_a_supporter_lease_it_is_locked_like_the_other_supporter_switches(settings_page) -> None:
    controller, make = settings_page
    hooks.register(None)
    controller.settings.overlay_more_info_always_open = True    # a lapsed supporter's stored choice
    page = make()
    zone = page._patreon_panel
    for switch in (zone.auto_download, zone.install_on_exit, zone.more_info_always_open):
        assert switch.is_locked() and not switch.isEnabled() and not switch.isChecked()
        assert switch.toolTip() == "Needs an active Patreon link."
    assert zone._more_info_row.property("disabledRow") is True
    assert "Manual updates still work." in zone.status.text()      # the zone's one reason line covers all three
    assert controller.settings.overlay_more_info_always_open is True  # kept for when the lease is back


def test_a_supporter_can_turn_it_on_and_the_choice_is_saved(settings_page, tmp_path, _trust) -> None:
    controller, make = settings_page
    link = _link(tmp_path)
    link.store.save_lease(sign(make_lease()))
    hooks.register(_Cloud(link))
    page = make()
    zone = page._patreon_panel
    switch = zone.more_info_always_open
    assert switch.isEnabled() and not switch.is_locked() and not switch.isChecked()
    assert zone._more_info_row.property("disabledRow") is not True
    switch.setChecked(True)
    assert controller.settings.overlay_more_info_always_open is True
    assert load_settings().overlay_more_info_always_open is True

    link.store.save_lease(sign(make_lease(caps=())))              # membership lapsed: locked at the next render
    zone.render()
    assert switch.is_locked() and not switch.isChecked()
    assert controller.settings.overlay_more_info_always_open is True


def test_any_supporter_capability_unlocks_it_even_where_the_update_switches_stay_locked(settings_page, tmp_path, _trust) -> None:
    _controller, make = settings_page
    link = _link(tmp_path)
    link.store.save_lease(sign(make_lease(caps=(entitlement.CAP_AUTOMATIC_POB_SYNC,))))
    hooks.register(_Cloud(link))
    zone = make()._patreon_panel
    assert zone.more_info_always_open.isEnabled() and not zone.more_info_always_open.is_locked()
    assert zone.auto_download.is_locked() and zone.install_on_exit.is_locked()


def test_a_broken_link_check_keeps_it_locked(settings_page, tmp_path) -> None:
    _controller, make = settings_page
    link = _link(tmp_path)

    def broken(now=None) -> bool:
        raise OSError("lease file unreadable")

    link.supporter_allowed = broken  # type: ignore[method-assign]
    hooks.register(_Cloud(link))
    zone = make()._patreon_panel
    assert not zone.more_info_allowed() and zone.more_info_always_open.is_locked()


def test_the_zone_is_titled_supporter_perks_and_its_description_names_every_perk(settings_page) -> None:
    from PySide6.QtWidgets import QLabel

    from exilelens.ui.patreon_panel import ZONE_DESCRIPTION, ZONE_TITLE

    _controller, make = settings_page
    hooks.register(None)
    zone = make()._patreon_panel
    labels = [label.text() for label in zone.findChildren(QLabel)]
    assert ZONE_TITLE == "Supporter perks" and ZONE_TITLE in labels and ZONE_DESCRIPTION in labels
    assert "Seamless updates" not in labels                          # the old heading is gone
    for perk in ("download verified updates automatically", "install them when ExileLens closes", "More info"):
        assert perk in ZONE_DESCRIPTION
    assert zone.accessibleName() == "Supporter perks, Patreon supporter features"
