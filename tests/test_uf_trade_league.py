"""P3 (PoE2 1.0 readiness): Upgrades links use Auto-detect or a league the player picked, never a silent "Standard".

No PoB, no network: the page runs against the fake controller of the UF page tests.
"""

from __future__ import annotations

import os
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from exilelens.price_check.league_catalog import LeagueCatalog  # noqa: E402
from exilelens.upgrade.service import compose_search  # noqa: E402
from exilelens.upgrade.view import NO_LEAGUE_LABEL  # noqa: E402
from tests.test_uf01_upgrades_page import BUILD, PRIMARY, FakeController, _generator, _open_ring, qapp  # noqa: E402,F401


def test_no_league_means_no_link_and_an_ask() -> None:
    composed = compose_search(_generator(), mode="BETTER_FOR_BUILD", build=BUILD, primary=PRIMARY)
    assert composed["body"] is not None and composed["url"] is None and composed["needs_league"] is True
    assert composed["intent"]["market"]["league"] == ""


def test_a_chosen_league_names_the_link() -> None:
    composed = compose_search(_generator(), mode="BETTER_FOR_BUILD", build=BUILD, primary=PRIMARY,
                              league="Conquerors of Wraeclast")
    assert composed["url"].startswith("https://www.pathofexile.com/trade2/search/poe2/Conquerors%20of%20Wraeclast")
    assert composed["needs_league"] is False


class _LeagueController(FakeController):
    def __init__(self, *, league: str = "", choice: str = "", choices: tuple[str, ...] = ("Standard", "Hardcore")) -> None:
        super().__init__()
        self.league, self.choice, self.choices = league, choice, list(choices)
        self.saved: list[str] = []

    def upgrade_context(self):
        context = super().upgrade_context()
        context.update(league=self.league, league_choice=self.choice, league_choices=self.choices)
        return context

    def set_upgrade_league(self, league: str) -> None:
        self.saved.append(league)
        self.choice = league
        self.league = league


def _page(qapp, controller):
    from exilelens.ui.upgrades_page import UpgradesPage

    page = UpgradesPage(controller, navigate=lambda _key: None)
    page.resize(900, 800)
    page.refresh()
    return page


def test_unresolved_league_disables_the_link_until_one_is_chosen(qapp) -> None:
    controller = _LeagueController(choices=("Conquerors of Wraeclast", "Standard", "Hardcore"))
    page = _page(qapp, controller)
    assert NO_LEAGUE_LABEL in page._header.text()
    assert page.league_choices() == [("Auto-detect", ""), ("Conquerors of Wraeclast", "Conquerors of Wraeclast"),
                                     ("Standard", "Standard"), ("Hardcore", "Hardcore")]
    _open_ring(page)
    controller.finish()
    assert page.composed()["url"] is None
    assert not page._open_btn.isEnabled() and not page._league_hint.isHidden()

    page._league_combo.setCurrentIndex(1)
    assert controller.saved == ["Conquerors of Wraeclast"]
    assert "/Conquerors%20of%20Wraeclast?q=" in page.composed()["url"]
    assert page._open_btn.isEnabled() and page._league_hint.isHidden()


def test_auto_detect_shows_what_it_resolved_and_a_stale_pin_stays_selectable(qapp) -> None:
    page = _page(qapp, _LeagueController(league="Standard"))
    assert page.league_choices()[0] == ("Auto-detect (Standard)", "")
    stale = _page(qapp, _LeagueController(league="Old League", choice="Old League"))
    assert stale._league_combo.currentText() == "Old League (not currently available)"


# --- controller: the picker reads and writes the same league setting as Settings ----------------------------------


class _Settings(SimpleNamespace):
    pass


def _controller(monkeypatch, *, league: str = "", mode: str = "AUTO"):
    from exilelens.app import controller_price, controller_upgrades
    from exilelens.app.controller_price import PriceCheckFeature
    from exilelens.app.controller_upgrades import UpgradesFeature

    for module in (controller_price, controller_upgrades):
        monkeypatch.setattr(module, "save_settings", lambda settings: None)
    emitted: list[tuple[str, str]] = []
    settings = _Settings(market_league=league, market_league_mode=mode, market_league_cache=None)
    harness = SimpleNamespace(
        settings=settings,
        league_catalog=LeagueCatalog.from_settings(settings),
        market_league_changed=SimpleNamespace(emit=lambda *args: emitted.append(args)),
    )
    harness.apply_league_selection = lambda name, pinned=True: PriceCheckFeature.apply_league_selection(
        harness, name, pinned=pinned)
    harness._resume_pending_price_check = lambda: False
    harness._price = harness
    return UpgradesFeature, harness, emitted


def test_controller_offers_auto_detect_plus_known_leagues(monkeypatch) -> None:
    cls, harness, _ = _controller(monkeypatch, league="Standard", mode="PINNED")
    options = cls.upgrade_league_options(harness)
    assert options["league_choice"] == "Standard"
    assert {"Standard", "Hardcore"} <= set(options["league_choices"])
    cls_auto, auto, _ = _controller(monkeypatch, league="Standard", mode="AUTO")
    assert cls_auto.upgrade_league_options(auto)["league_choice"] == ""


def test_controller_pins_a_league_or_returns_to_auto(monkeypatch) -> None:
    cls, harness, emitted = _controller(monkeypatch)
    cls.set_upgrade_league(harness, "Hardcore")
    assert (harness.settings.market_league, harness.settings.market_league_mode) == ("Hardcore", "PINNED")
    cls.set_upgrade_league(harness, "")
    assert harness.settings.market_league_mode == "AUTO"
    assert emitted[-1] == ("Hardcore", "AUTO")
