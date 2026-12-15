"""MK-04: automatic league detection never replaces the league the player chose, and a guess is not a league.

``market_league`` holds only the player's choice. What Auto-detect found last lives in ``market_league_detected``.
"""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

from exilelens.app.settings import AppSettings, known_market_league
from exilelens.price_check.league_catalog import LeagueCatalog
from exilelens.price_check.league_resolver import resolve_market_league

CHOSEN, WRONG, NEWER = "Runes of Aldur", "Fate of the Vaal", "Forbidden Rites"


@pytest.fixture
def app(monkeypatch, tmp_path):
    """The real league code of Price Check and Upgrades over real settings that are saved and read back."""
    from exilelens.app import controller_price, controller_upgrades
    from exilelens.app.controller_price import PriceCheckFeature
    from exilelens.app.controller_upgrades import UpgradesFeature

    disk: dict = {}

    class Price:
        resolve_price_check_league = PriceCheckFeature.resolve_price_check_league
        _remember_resolved_league = PriceCheckFeature._remember_resolved_league
        _build_league_for_price_check = PriceCheckFeature._build_league_for_price_check
        apply_league_selection = PriceCheckFeature.apply_league_selection

        def __init__(self, settings: AppSettings, build_league: str | None) -> None:
            self.settings = settings
            self.league_catalog = LeagueCatalog.from_settings(settings)
            self._build = SimpleNamespace(build_info=SimpleNamespace(league=build_league, path=None, name="b"))
            self.market_league_changed = SimpleNamespace(emit=lambda *args: None)

        def _character_league_for_price_check(self):
            return None

        def _resume_pending_price_check(self):
            return False

    class Upgrades:
        upgrade_context = UpgradesFeature.upgrade_context
        upgrade_league_options = UpgradesFeature.upgrade_league_options
        set_upgrade_league = UpgradesFeature.set_upgrade_league

        def __init__(self, price: Price) -> None:
            self.settings, self._price = price.settings, price
            self._analysis = SimpleNamespace(current_build_priorities=lambda: None)
            self._build = SimpleNamespace(build_info=price._build.build_info, baseline_generation=1,
                                          baseline_state=SimpleNamespace(build_name="b", fingerprint="f", context="MAP"))
            self.market_league_changed = price.market_league_changed

    def start(data: dict | None = None, *, build_league: str | None = None) -> Upgrades:
        """A start of the app: settings come from disk (or from ``data``, an older file)."""
        if data is not None:
            disk.clear()
            disk.update(data)
        return Upgrades(Price(AppSettings.from_dict(dict(disk)), build_league))

    def save(settings: AppSettings) -> None:
        disk.clear()
        disk.update(settings.to_dict())

    for module in (controller_price, controller_upgrades):
        monkeypatch.setattr(module, "save_settings", save)
    return start


def test_a_chosen_league_survives_a_wrong_detection_and_a_restart(app) -> None:
    first = app({})
    first.set_upgrade_league(CHOSEN)
    first.set_upgrade_league("")  # back to Auto-detect: the choice stays the player's saved league
    other = app(build_league=WRONG)  # restart with an old build of another league
    assert other.upgrade_context()["league"] == WRONG  # Auto-detect follows the loaded build ...
    assert other.settings.market_league == CHOSEN  # ... and does not take over the player's league
    assert other.settings.market_league_detected == WRONG
    again = app()  # restart with a build that names no league
    context = again.upgrade_context()
    assert (context["league"], context["league_source"]) == (CHOSEN, "saved")


def test_a_pinned_league_survives_detection_and_a_restart(app) -> None:
    app({}).set_upgrade_league(CHOSEN)
    for _ in range(2):
        context = app(build_league=WRONG).upgrade_context()
        assert (context["league"], context["league_source"], context["league_choice"]) == (CHOSEN, "pinned", CHOSEN)


def test_detection_is_remembered_in_its_own_field_for_a_build_without_a_league(app) -> None:
    assert app({}, build_league=NEWER).upgrade_context()["league"] == NEWER
    later = app()
    assert later.settings.market_league == ""
    context = later.upgrade_context()
    assert (context["league"], context["league_source"]) == (NEWER, "detected")


def test_a_guess_from_the_league_list_is_not_used_until_the_player_confirms(app) -> None:
    """One challenge league in the cached list is a guess (needs_confirmation); the cache may be from an old league."""
    data = {"market_league_cache": [WRONG, "Standard", "Hardcore"], "market_league_cache_at": time.time() - 90 * 86400}
    upgrades = app(data)
    for _ in range(2):  # the second time must not read the first guess back as a saved league
        context = upgrades.upgrade_context()
        assert context["league"] == "" and context["league_source"] == ""
        assert WRONG in context["league_choices"]  # still offered
    assert upgrades.settings.market_league == "" and upgrades.settings.market_league_detected == ""
    upgrades.set_upgrade_league(WRONG)
    assert upgrades.upgrade_context()["league"] == WRONG


def test_a_file_where_auto_already_replaced_the_league_is_read_as_detected(app) -> None:
    """1.1.6 and older wrote every detection into market_league; in AUTO that value is not a player's choice."""
    old = {"market_league": WRONG, "market_league_mode": "AUTO"}
    upgrades = app(old)
    assert upgrades.settings.market_league == "" and upgrades.settings.market_league_detected == WRONG
    assert upgrades.upgrade_context()["league"] == WRONG  # links keep working
    assert app(old, build_league=NEWER).upgrade_context()["league"] == NEWER
    assert app().settings.market_league_detected == NEWER


def test_a_pinned_league_in_an_old_file_stays_a_choice() -> None:
    settings = AppSettings.from_dict({"market_league": CHOSEN, "market_league_mode": "PINNED"})
    assert settings.market_league == CHOSEN and settings.market_league_detected == ""


def test_a_new_file_is_not_migrated_again() -> None:
    saved = AppSettings(market_league=CHOSEN, market_league_mode="AUTO", market_league_detected=WRONG).to_dict()
    again = AppSettings.from_dict(saved)
    assert (again.market_league, again.market_league_detected) == (CHOSEN, WRONG)
    untouched = AppSettings.from_dict(AppSettings(market_league=CHOSEN, market_league_mode="AUTO").to_dict())
    assert (untouched.market_league, untouched.market_league_detected) == (CHOSEN, "")


def test_an_old_league_list_cannot_end_a_league_the_player_chose() -> None:
    """The list cannot be refreshed in a released build, so only a fresh list may say that a league has ended."""
    def resolve(age: float):
        catalog = LeagueCatalog(leagues=[WRONG, "Standard"], fetched_at=time.time() - age)
        return resolve_market_league(settings_league=CHOSEN, settings_mode="PINNED", catalog=catalog, allow_network=False)

    assert resolve(90 * 86400).context.league == CHOSEN
    fresh = resolve(0)
    assert not fresh.resolved and fresh.stale_league == CHOSEN


def test_known_league_for_labels_and_the_plain_trade_link() -> None:
    assert known_market_league(AppSettings(market_league=CHOSEN, market_league_mode="PINNED",
                                           market_league_detected=WRONG)) == CHOSEN
    assert known_market_league(AppSettings(market_league=CHOSEN, market_league_detected=WRONG)) == WRONG
    assert known_market_league(AppSettings(market_league=CHOSEN)) == CHOSEN
    assert known_market_league(AppSettings()) == ""
