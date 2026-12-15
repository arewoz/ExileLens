"""P2 (PoE2 1.0 readiness): the trade league comes from the player's own PoB builds and is chosen from a list.

PoB writes the league of an imported character into the build file (``<Import lastLeague>``). Auto-detect uses it,
and every league seen this way joins the picker list, so the 1.0 league is selectable on launch day although the trade
league list cannot be fetched. No free-text entry. No PoB, no network.
"""

from __future__ import annotations

import os
import time
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from exilelens.app.settings import AppSettings  # noqa: E402
from exilelens.price_check import build_league  # noqa: E402
from exilelens.price_check.build_league import pob_league_from_xml, read_build_league, trade_league  # noqa: E402
from exilelens.price_check.league_catalog import MAX_OBSERVED, LeagueCatalog  # noqa: E402
from exilelens.upgrade.view import auto_league_label  # noqa: E402
from tests.test_uf01_upgrades_page import qapp  # noqa: E402,F401
from tests.test_uf_trade_league import _LeagueController, _page  # noqa: E402

NEW_LEAGUE = "Conquerors of Wraeclast"


def _build_xml(league: str | None) -> str:
    attrs = 'lastRealm="PC" exportParty="false"'
    if league is not None:
        attrs += f' lastLeague="{league}"'
    return f'<?xml version="1.0" encoding="UTF-8"?>\n<PathOfBuilding2>\n<Build level="90"/>\n<Import {attrs}/>\n</PathOfBuilding2>\n'


# --------------------------------------------------------------------------- reading the build file


def test_last_league_is_read_from_the_import_element() -> None:
    assert pob_league_from_xml(_build_xml(NEW_LEAGUE)) == NEW_LEAGUE
    assert pob_league_from_xml(_build_xml(None)) is None
    assert pob_league_from_xml("<PathOfBuilding2><Build/></PathOfBuilding2>") is None
    assert pob_league_from_xml("not xml") is None


@pytest.mark.parametrize("raw, expected", [
    (NEW_LEAGUE, NEW_LEAGUE),
    ("HC Conquerors of Wraeclast", "HC Conquerors of Wraeclast"),
    ("Standard", "Standard"),
    ("  Dawn  of the Hunt ", "Dawn of the Hunt"),
    ("SSF Conquerors of Wraeclast", None),
    ("HC SSF Conquerors of Wraeclast", None),
    ("SSF Standard", None),
    ("", None),
    ("x" * 80, None),
    ("<script>", None),
    ("League/../../x", None),
])
def test_only_tradable_league_names_pass(raw, expected) -> None:
    assert trade_league(raw) == expected


def test_read_build_league_follows_the_file_and_caches_per_revision(tmp_path) -> None:
    path = tmp_path / "build.xml"
    path.write_text(_build_xml("Dawn of the Hunt"), encoding="utf-8")
    assert read_build_league(path) == "Dawn of the Hunt"
    assert build_league._cache[str(path)][1] == "Dawn of the Hunt"
    path.write_text(_build_xml(NEW_LEAGUE) + "\n", encoding="utf-8")  # new size, so a new revision
    assert read_build_league(path) == NEW_LEAGUE
    assert read_build_league(tmp_path / "missing.xml") is None
    assert read_build_league(None) is None


# --------------------------------------------------------------------------- the picker list


def test_observed_leagues_join_the_list_newest_first_and_capped() -> None:
    catalog = LeagueCatalog()
    assert catalog.observe("Dawn of the Hunt") is True
    assert catalog.observe(NEW_LEAGUE) is True
    assert catalog.observe(NEW_LEAGUE.upper()) is True  # same league, moved to the front with the new spelling
    assert catalog.observe(NEW_LEAGUE.upper()) is False
    assert catalog.observed == [NEW_LEAGUE.upper(), "Dawn of the Hunt"]
    assert catalog.selectable_leagues() == (NEW_LEAGUE.upper(), "Dawn of the Hunt", "Standard", "Hardcore")
    for i in range(MAX_OBSERVED + 2):
        catalog.observe(f"League {i}")
    assert len(catalog.observed) == MAX_OBSERVED and catalog.observed[0] == f"League {MAX_OBSERVED + 1}"


def test_observed_leagues_never_drive_the_live_list_guess() -> None:
    catalog = LeagueCatalog(observed=[NEW_LEAGUE])
    assert catalog.active_league() is None and catalog.challenge_leagues() == ()
    assert catalog.knows(NEW_LEAGUE) and catalog.canonicalize(NEW_LEAGUE.lower()) == NEW_LEAGUE


def test_observed_leagues_survive_a_restart() -> None:
    settings = AppSettings()
    catalog = LeagueCatalog.from_settings(settings)
    catalog.observe(NEW_LEAGUE)
    catalog.write_to_settings(settings)
    reloaded = AppSettings.from_dict(settings.to_dict())
    assert reloaded.market_league_observed == [NEW_LEAGUE]
    assert LeagueCatalog.from_settings(reloaded).selectable_leagues()[0] == NEW_LEAGUE


# --------------------------------------------------------------------------- controller: Auto-detect


def _controller(monkeypatch, tmp_path, *, league: str | None, cache: list[str] | None = None, cache_age: float = 0.0,
                saved: str = "", mode: str = "AUTO"):
    from exilelens.app import controller_price, controller_upgrades
    from exilelens.app.controller_price import PriceCheckFeature as cls

    for module in (controller_price, controller_upgrades):
        monkeypatch.setattr(module, "save_settings", lambda settings: None)
    path = tmp_path / "imported.xml"
    path.write_text(_build_xml(league), encoding="utf-8")
    settings = SimpleNamespace(market_league=saved, market_league_mode=mode, market_league_cache=list(cache or []),
                               market_league_cache_at=time.time() - cache_age if cache else 0.0,
                               market_league_observed=[], market_league_detected="")
    harness = SimpleNamespace(settings=settings, league_catalog=LeagueCatalog.from_settings(settings),
                              _build=SimpleNamespace(build_info=SimpleNamespace(path=str(path))), _live_gear_sync=None)
    harness._character_league_for_price_check = lambda: None
    harness._build_league_for_price_check = lambda: cls._build_league_for_price_check(harness)
    harness._remember_resolved_league = lambda name: cls._remember_resolved_league(harness, name)
    return cls, harness


def _upgrade_league_options(harness):
    from exilelens.app.controller_upgrades import UpgradesFeature

    return UpgradesFeature.upgrade_league_options(SimpleNamespace(settings=harness.settings, _price=harness))


def test_auto_detect_uses_the_imported_character_league_and_lists_it(monkeypatch, tmp_path) -> None:
    cls, harness = _controller(monkeypatch, tmp_path, league=NEW_LEAGUE, saved="Dawn of the Hunt")
    resolution = cls.resolve_price_check_league(harness, allow_network=False)
    assert resolution.resolved and resolution.context.league == NEW_LEAGUE and resolution.source == "build"
    assert harness.settings.market_league_observed == [NEW_LEAGUE]
    assert harness.settings.market_league_detected == NEW_LEAGUE  # remembered for a later build without an import
    assert harness.settings.market_league == "Dawn of the Hunt"  # the player's own league is never overwritten
    assert _upgrade_league_options(harness)["league_choices"][0] == NEW_LEAGUE


def test_a_pinned_league_still_wins(monkeypatch, tmp_path) -> None:
    cls, harness = _controller(monkeypatch, tmp_path, league=NEW_LEAGUE, saved="Standard", mode="PINNED")
    resolution = cls.resolve_price_check_league(harness, allow_network=False)
    assert resolution.context.league == "Standard" and resolution.source == "pinned"


@pytest.mark.parametrize("league", [None, "SSF Conquerors of Wraeclast"])
def test_no_import_or_ssf_falls_back_to_the_saved_league(monkeypatch, tmp_path, league) -> None:
    cls, harness = _controller(monkeypatch, tmp_path, league=league, saved="Dawn of the Hunt")
    resolution = cls.resolve_price_check_league(harness, allow_network=False)
    assert resolution.context.league == "Dawn of the Hunt" and resolution.source == "saved"
    assert harness.settings.market_league_observed == []


def test_an_ended_league_is_ignored_only_against_a_fresh_live_list(monkeypatch, tmp_path) -> None:
    fresh, harness = _controller(monkeypatch, tmp_path, league="Dawn of the Hunt", cache=[NEW_LEAGUE, "Standard"])
    assert fresh._build_league_for_price_check(harness) is None
    # An old cache (from before 1.0) knows nothing about the new league: the build's league is trusted.
    old, stale = _controller(monkeypatch, tmp_path, league=NEW_LEAGUE, cache=["Dawn of the Hunt", "Standard"],
                             cache_age=30 * 24 * 3600)
    assert old._build_league_for_price_check(stale) == NEW_LEAGUE


# --------------------------------------------------------------------------- the Upgrades page picker


def test_auto_detect_label_names_the_source() -> None:
    assert auto_league_label(NEW_LEAGUE, "build") == f"Auto-detect ({NEW_LEAGUE}, from your PoB build)"
    assert auto_league_label("Standard", "saved") == "Auto-detect (Standard)"
    assert auto_league_label("", "build") == "Auto-detect"


def test_page_offers_the_build_league_in_the_list(qapp) -> None:
    controller = _LeagueController(league=NEW_LEAGUE, choices=(NEW_LEAGUE, "Standard", "Hardcore"))
    original = controller.upgrade_context
    controller.upgrade_context = lambda: {**original(), "league_source": "build"}
    page = _page(qapp, controller)
    assert page.league_choices()[0] == (f"Auto-detect ({NEW_LEAGUE}, from your PoB build)", "")
    assert (NEW_LEAGUE, NEW_LEAGUE) in page.league_choices()
