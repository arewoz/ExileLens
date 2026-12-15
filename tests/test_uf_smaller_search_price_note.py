"""Smaller search ("too complex" ladder), link form override for the M1b check, and the M2 listing price note."""

from __future__ import annotations

import copy

import pytest
from PySide6.QtWidgets import QApplication

from exilelens.upgrade import trade_link
from exilelens.upgrade.search_intent import SMALLER_SEARCH_STEPS, next_smaller_search
from exilelens.upgrade.service import compose_search
from exilelens.upgrade.session import mod_lines, price_note, row_from_result
from exilelens.upgrade.trade_link import LINK_FORM_ENV, decode_search_query, default_form
from exilelens.upgrade.view import minimum_text, smaller_search_text
from tests.test_uf01_upgrades_page import BUILD, PRIMARY, _generator, _open_ring, _page
from tests.test_uf02_uf05_upgrade_session import RING_TEXT, _result

WIDE = 20


def _wide_generator() -> dict:
    """The fake ring generator with 20 weights: the strongest are the highest indexes, so order is checkable."""
    generator = copy.deepcopy(_generator())
    generator["weights"] = [
        {"trade_id": f"explicit.stat_{i:02d}", "text": f"#% Stat {i}", "weight": float(i + 1) * (-1 if i == 5 else 1),
         "mean_stat_diff": 10.0}
        for i in range(WIDE)
    ]
    # Better-for-build reads the weights from PoB's own trade query; the list above only names them.
    generator["query"]["query"]["stats"][0]["filters"] = [
        {"id": w["trade_id"], "value": {"weight": w["weight"]}} for w in generator["weights"]
    ]
    generator["current_item"]["explicit_mods"] = [{"line": "10% Stat 19"}]
    return generator


def _weight_ids(url: str) -> list[str]:
    stats = decode_search_query(url)["stats"]
    return [f["id"] for group in stats if group.get("type") == "weight" for f in group.get("filters") or []]


# --------------------------------------------------------------------------- smaller search: intent


def test_ladder_steps_down_from_the_current_size() -> None:
    assert SMALLER_SEARCH_STEPS == (30, 15, 10, 7, 5, 3)
    assert next_smaller_search(35) == 30
    assert next_smaller_search(34) == 30
    # A step that drops less than a tenth is skipped: 31 or 32 stats go straight to 15.
    assert next_smaller_search(32) == 15
    assert next_smaller_search(31) == 15
    assert next_smaller_search(30) == 15
    assert next_smaller_search(20) == 15
    assert next_smaller_search(4) == 3
    assert next_smaller_search(3) is None
    assert next_smaller_search(2) is None


def test_smaller_search_keeps_the_strongest_weights_and_drops_the_minimum() -> None:
    generator = _wide_generator()
    full = compose_search(generator, mode="BETTER_FOR_BUILD", build=BUILD, primary=PRIMARY, league="Standard")
    assert full["view"]["search_size"] == {"weights": WIDE, "full": WIDE, "reduced": False}
    assert decode_search_query(full["url"])["stats"][0]["value"].get("min") is not None

    small = compose_search(generator, mode="BETTER_FOR_BUILD", build=BUILD, primary=PRIMARY, league="Standard", max_weights=7)
    assert small["view"]["search_size"] == {"weights": 7, "full": WIDE, "reduced": True}
    ids = _weight_ids(small["url"])
    # Strongest by |weight|: 20..14 plus the negative stat_05 (|−6|) is weaker than all of those.
    assert set(ids) == {f"explicit.stat_{i:02d}" for i in range(13, WIDE)}
    assert "min" not in (decode_search_query(small["url"])["stats"][0].get("value") or {})
    assert small["view"]["minimum"] is None and small["view"]["minimum_source"] == "REDUCED_SEARCH"
    assert "No minimum in a smaller search" in minimum_text(small["view"])


def test_a_step_at_or_above_the_full_size_changes_nothing() -> None:
    generator = _wide_generator()
    full = compose_search(generator, mode="BETTER_FOR_BUILD", build=BUILD, primary=PRIMARY, league="Standard")
    same = compose_search(generator, mode="BETTER_FOR_BUILD", build=BUILD, primary=PRIMARY, league="Standard", max_weights=30)
    assert same["url"] == full["url"] and same["view"]["search_size"]["reduced"] is False


def test_smaller_search_text_offers_the_next_step_in_words() -> None:
    assert smaller_search_text({"weights": 20, "full": 20, "reduced": False}, 15) == (
        "Trade site says the search is too complex? Try a smaller one with the 15 strongest stats.")
    assert smaller_search_text({"weights": 10, "full": 20, "reduced": True}, 7) == (
        "Smaller search: the 10 strongest of 20 stats. Still too complex? Try an even smaller one.")
    assert smaller_search_text({"weights": 3, "full": 20, "reduced": True}, None) == (
        "Smaller search: the 3 strongest of 20 stats.")
    assert smaller_search_text({"weights": 2, "full": 2, "reduced": False}, None) == ""


# --------------------------------------------------------------------------- smaller search: page


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def _wide_page(qapp, monkeypatch):
    from exilelens.ui import upgrades_page
    from tests import test_uf01_upgrades_page as uf01

    monkeypatch.setattr(uf01, "_generator", _wide_generator)
    opened: list[str] = []
    monkeypatch.setattr(upgrades_page.QDesktopServices, "openUrl", lambda url: opened.append(url.toString()))
    page, controller, _ = _page(qapp)
    _open_ring(page)
    controller.finish()
    return page, controller, opened


def test_page_steps_down_opens_the_smaller_search_and_goes_back(qapp, monkeypatch) -> None:
    page, controller, opened = _wide_page(qapp, monkeypatch)
    assert not page._smaller_btn.isHidden() and page._full_btn.isHidden()
    assert page._smaller_btn.text() == "Smaller search (15 stats)"
    assert "15 strongest" in page._smaller_text.text()
    full_url = page.trade_url()

    page._smaller_btn.click()
    assert len(controller.submitted) == 1  # recomposed locally, no PoB run
    assert page.search_size() == {"weights": 15, "full": WIDE, "reduced": True}
    assert opened == [page.trade_url()] and page.trade_url() != full_url
    assert not page._full_btn.isHidden() and page._smaller_btn.text() == "Smaller search (10 stats)"
    # No minimum in a smaller search: the "beat my current item" switch is locked and says why.
    assert not page._beat_switch.isEnabled() and "no minimum" in page._beat_row.helper.text()

    page._smaller_btn.click()
    assert page.search_size()["weights"] == 10

    page._full_btn.click()
    assert page.search_size() == {"weights": WIDE, "full": WIDE, "reduced": False}
    assert page.trade_url() == full_url and page._full_btn.isHidden()
    assert page._beat_switch.isEnabled() and "list weaker items too" in page._beat_row.helper.text()


def test_a_small_search_has_no_smaller_step(qapp) -> None:
    page, controller, _ = _page(qapp)
    _open_ring(page)
    controller.finish()
    assert page._smaller_btn.isHidden() and page._full_btn.isHidden() and page._smaller_text.isHidden()


def test_opening_another_slot_resets_the_smaller_search(qapp, monkeypatch) -> None:
    page, controller, _ = _wide_page(qapp, monkeypatch)
    page._smaller_btn.click()
    assert page.search_size()["reduced"] is True
    _open_ring(page)
    controller.finish()
    assert page.search_size()["reduced"] is False


# --------------------------------------------------------------------------- M1b link form override


def test_link_form_override_is_read_from_the_environment(monkeypatch) -> None:
    monkeypatch.delenv(LINK_FORM_ENV, raising=False)
    assert default_form() == trade_link.DEFAULT_FORM
    monkeypatch.setenv(LINK_FORM_ENV, "q")
    assert default_form() == "q"
    monkeypatch.setenv(LINK_FORM_ENV, "nonsense")
    assert default_form() == trade_link.DEFAULT_FORM


def test_link_form_override_reaches_the_composed_link(monkeypatch) -> None:
    monkeypatch.setenv(LINK_FORM_ENV, "q")
    composed = compose_search(_generator(), mode="BETTER_FOR_BUILD", build=BUILD, primary=PRIMARY, league="Standard")
    assert "?q=" in composed["url"]
    # Unconfirmed forms keep the "sort by weighted sum" hint until the owner's hand check says otherwise.
    assert composed["sort_hint"] is True


# --------------------------------------------------------------------------- M2 price note


PRICED = RING_TEXT + "--------\nNote: ~b/o 5 exalted\n"


def test_price_note_is_taken_as_written_and_never_a_mod_line() -> None:
    assert price_note(PRICED) == "~b/o 5 exalted"
    assert price_note(RING_TEXT) == ""
    assert price_note("Note: " + "x" * 200).endswith("…") and len(price_note("Note: " + "x" * 200)) == 80
    assert mod_lines(PRICED, limit=10) == mod_lines(RING_TEXT, limit=10)


def test_results_row_shows_the_note_and_the_dict_keeps_no_item_text() -> None:
    from exilelens.ui.upgrades_page import UpgradesPage

    row = row_from_result(_result("h1", "UPGRADE", offense=4.0), pob_slot="Ring 1", text=PRICED)
    data = row.to_dict()
    assert data["price_note"] == "~b/o 5 exalted" and "text" not in data
    assert "Note: ~b/o 5 exalted" in UpgradesPage._result_helper(data, "BETTER_FOR_BUILD")
    plain = row_from_result(_result("h2", "UPGRADE", offense=4.0), pob_slot="Ring 1", text=RING_TEXT).to_dict()
    assert plain["price_note"] == "" and "Note:" not in UpgradesPage._result_helper(plain, "BETTER_FOR_BUILD")
