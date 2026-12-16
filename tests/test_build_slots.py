"""E2: Build › Slots & upgrades is one slot list that says what each item gives now, one ring with two lenses (D4),
and a slot panel that puts the item's analysis above its search."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication, QBoxLayout

from exilelens.analysis.build_slots import analysis_slots, gives_ring, gives_word, slot_detail, slot_gives_words
from exilelens.upgrade.service import upgrade_slot_rows
from exilelens.upgrade.slot_map import slot_opportunity
from tests.test_analysis_charts import _contribution, _item, chart_analysis
from tests.test_upgrades_n2_chart_model import RING1, _ring_generator

pytestmark = pytest.mark.itemcheck

EQUIPMENT = {
    "equipment": [
        {"slot": "Gloves", "physical_slot": "Gloves", "equipped": True, "name": "Viper Grasp", "base_name": "Sectioned Bracers"},
        {"slot": "Ring 1", "physical_slot": "Ring 1", "equipped": True, "name": "Glyph Loop", "base_name": "Sapphire Ring"},
        {"slot": "Amulet", "physical_slot": "Amulet", "equipped": True, "name": "Rune Choker", "base_name": "Lapis Amulet"},
        {"slot": "Boots", "physical_slot": "Boots", "equipped": True, "name": "Ash Stride", "base_name": "Laced Boots"},
        {"slot": "Helmet", "physical_slot": "Helmet", "equipped": False},
    ]
}


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def _rows():
    return upgrade_slot_rows(EQUIPMENT)


def _row(slot):
    return next(row for row in _rows() if row["slot"] == slot)


# --------------------------------------------------------------------------------------------------- the join


def test_analysis_slots_are_keyed_by_pob_slot_and_weapon_set() -> None:
    result = chart_analysis()
    result["weapon_sets"] = [{**_item("WEAPON_1", "Weapon 1", "Spare Wand", "Attuned Wand", -1.0, 0.0),
                              "weapon_set": 2, "weapon_set_active": False}]
    keys = analysis_slots(result)
    assert keys["Gloves|1"] == 0 and keys["Ring 1|1"] == 6
    assert keys["Weapon 1|1"] == 2  # the active set searches as set 1
    assert keys["Weapon 1|2"] == len(result["slots"])  # the other set keeps its number


def test_gives_words_say_what_each_equipped_item_gives() -> None:
    words = slot_gives_words(chart_analysis(), _rows())
    assert words["Gloves"] == "gives Damage +4.1% · EHP +2.2%"
    assert words["Amulet"] == "gives Damage +9.8% · EHP +1.1%"
    assert words["Boots"] == "gives nothing measured"
    assert "Helmet" not in words  # empty in Upgrades' equipment: nothing to say
    assert slot_gives_words(None, _rows()) == {}


def test_a_slot_the_analysis_could_not_measure_says_why() -> None:
    result = chart_analysis()
    result["slots"][0]["contribution"] = {"status": "invalid"}
    assert gives_word(result["slots"][0]) == "couldn't measure: without its mods your main skill stops working"


def test_slot_detail_uses_the_upgrades_label_and_slot() -> None:
    result = chart_analysis()
    result["slots"][5]["probes"] = [
        {"status": "ok", "line": "+1 to Level of all Spell Skills", "offense_percent": 12.0, "ehp_percent": 0.0},
        {"status": "ok", "line": "+80 to maximum Life", "offense_percent": 0.0, "ehp_percent": 2.0},
    ]
    detail = slot_detail(result, _row("Amulet"))
    assert detail["slot"] == "Amulet" and detail["label"] == "Amulet" and detail["item_name"] == "Rune Choker"
    assert detail["gives_text"] == "Its mods give: Damage +9.8% · EHP +1.1%"
    assert [row["text"] for row in detail["rows"]] == ["Damage +12.0%", "EHP +2.0%"]
    assert slot_detail(result, _row("Helmet")) is None
    assert slot_detail(None, _row("Amulet")) is None


def test_gives_ring_is_keyed_by_upgrades_slots_and_drops_what_cannot_be_searched() -> None:
    ring = gives_ring(chart_analysis(), _rows())
    slots = [seg["slot"] for seg in ring["segments"]]
    assert set(slots) == {"Gloves", "Ring 1", "Amulet", "Boots"}  # no Belt, Helmet, Body Armour, Weapon in this gear
    assert ring["selected"] == "Amulet" and ring["summary"] == "Amulet gives the most damage: Damage +9.8%."
    assert set(ring["slots"]) == set(slots)
    ehp = gives_ring(chart_analysis(), _rows(), "ehp")
    assert ehp["summary"] == "Gloves gives the most EHP: EHP +2.2%."
    assert gives_ring(None, _rows()) is None
    assert gives_ring({"slots": []}, _rows()) is None


# ------------------------------------------------------------------------------------------------- the page


def _controller(*, analysis=True, check=False):
    from tests.test_uf02_uf05_upgrade_session import SessionController

    class Controller(SessionController):
        def upgrade_equipment(self):
            return EQUIPMENT

        def last_analysis(self):
            return self.result

    controller = Controller(analysis_current=analysis)
    controller.result = chart_analysis() if analysis else None
    if check:
        run = controller.runs["slots"]
        run.start([{"slot": "Ring 1", "label": "Ring 1", "item_name": "Glyph Loop", "weapon_set": 1}], generation=1)
        run.next_slot()
        run.record("Ring 1", slot_opportunity(_ring_generator(), slot_row={**RING1, "item_name": "Glyph Loop"}))
        run.next_slot()
    return controller


def _page(qapp, **kwargs):
    from exilelens.ui.upgrades_page import UpgradesPage

    controller = _controller(**kwargs)
    page = UpgradesPage(controller, navigate=lambda _page: None)
    page.resize(900, 800)
    return page, controller


def test_slot_rows_say_what_the_item_gives(qapp) -> None:
    page, _controller_ = _page(qapp)
    helpers = {row.slot_data["slot"]: row.helper.text() for row in page.slot_rows()}
    assert helpers["Gloves"] == "Viper Grasp · gives Damage +4.1% · EHP +2.2%"
    assert helpers["Boots"] == "Ash Stride · gives nothing measured"
    assert helpers["Helmet"] == "Empty"


def test_a_stale_analysis_adds_nothing(qapp) -> None:
    page, _controller_ = _page(qapp, analysis=False)
    assert all("gives" not in row.helper.text() for row in page.slot_rows())
    assert not page.charts().isVisibleTo(page)


def test_an_analysis_finishing_fills_the_list_in(qapp) -> None:
    page, controller = _page(qapp, analysis=False)
    controller.analysis_current = True
    controller.result = chart_analysis()
    controller.analysis_finished.emit(controller.result)
    assert any("gives Damage +4.1%" in row.helper.text() for row in page.slot_rows())


def test_the_ring_shows_what_items_give_before_any_slot_check(qapp) -> None:
    page, _controller_ = _page(qapp)
    charts = page.charts()
    assert charts.isVisibleTo(page)
    assert charts.lens() == "gives" and not charts.lens_switch.isVisibleTo(page)
    assert not charts.radar_card.isVisibleTo(page)  # the profile comes from the slot check only
    assert charts.ring_heading.text() == "What it gives" and charts.ring.accessibleName() == "What your items give"
    assert charts.ring.selected() == "Amulet"
    assert charts.stats_heading.text() == "Amulet · Rune Choker · Lapis Amulet"
    assert charts.now_label.text() == "Its mods give: Damage +9.8% · EHP +1.1%"
    charts.ring.set_selected("Gloves")
    assert charts.stats_heading.text().startswith("Gloves · Viper Grasp")
    charts.search_button.click()
    assert page.view() == "SLOT" and page._slot["slot"] == "Gloves"


def test_one_ring_two_lenses_once_the_check_is_done(qapp) -> None:
    page, _controller_ = _page(qapp, check=True)
    page.refresh()
    charts = page.charts()
    assert charts.lens() == "room" and charts.lens_switch.isVisibleTo(page)
    assert charts.ring_heading.text() == "Room by slot" and charts.radar_card.isVisibleTo(page)
    assert [seg["slot"] for seg in charts.ring.segments()] == ["Ring 1"]
    charts.lens_switch.buttons()[1].click()  # "What it gives"
    assert charts.lens() == "gives" and len(charts.ring.segments()) == 4
    assert charts.ring.selected() == "Ring 1"  # the pick follows across lenses
    assert charts.stats_heading.text().startswith("Ring 1 · Glyph Loop")
    assert charts.radar.axes()  # the slot check measured Ring 1: its profile stays beside the item
    charts.lens_switch.buttons()[0].click()
    assert charts.lens() == "room" and charts.ring.selected() == "Ring 1"
    assert charts.stats_heading.text() == "Ring 1 · what moves this build"


def test_a_lens_shown_for_lack_of_data_gives_way_to_the_players_pick(qapp) -> None:
    from exilelens.ui.upgrades_charts import UpgradeCharts

    page, _controller_ = _page(qapp, check=True)
    room, gives = page.charts().model(), page.charts().gives()
    charts = UpgradeCharts()
    charts.set_gives(gives)
    assert charts.lens() == "gives"  # the only lens with data
    charts.set_model(room)
    assert charts.lens() == "room"  # the check finished: back to the default the player never changed
    charts.set_lens("gives")
    charts.set_model(None)
    charts.set_model(room)
    assert charts.lens() == "gives"  # a pick made by the player stays
    charts.ring.set_selected("Gloves")
    assert not charts.radar.axes() and charts.radar._empty == "The slot check has not measured Gloves yet."


def test_the_room_lens_alone_when_there_is_no_analysis(qapp) -> None:
    page, _controller_ = _page(qapp, analysis=False, check=True)
    page.refresh()
    charts = page.charts()
    assert charts.lens() == "room" and not charts.lens_switch.isVisibleTo(page)
    gives = next(button for button in charts.lens_switch.buttons() if button.property("value") == "gives")
    assert not gives.isEnabled()


def test_the_slot_panel_shows_what_the_item_gives_and_what_a_better_one_adds(qapp) -> None:
    page, _controller_ = _page(qapp, check=True)
    page.refresh()
    ring = next(row for row in page.slot_rows() if row.slot_data["slot"] == "Ring 1")
    ring.search_button.click()
    cards = page.slot_cards()
    assert cards.isVisibleTo(page)
    assert cards.gives_card.isVisibleTo(page) and cards.gives_text.text() == "Its mods give: Damage +3.2% · EHP +0.9%"
    assert not cards.stats.isVisibleTo(page)  # Ring 1 has no measured stat: said in a wrapping line instead
    assert cards.stats_empty.text() == "No tested stat measurably moves your build in this slot."
    assert cards.adds_card.isVisibleTo(page) and cards.radar.axes()
    assert "Ring 1 holding “Adds # to # Physical Damage to Attacks” instead of your item" in cards.radar_legend.text()


def test_the_slot_panel_hides_cards_without_data(qapp) -> None:
    page, _controller_ = _page(qapp)
    helmet = next(row for row in page.slot_rows() if row.slot_data["slot"] == "Helmet")
    helmet.search_button.click()
    assert not page.slot_cards().isVisibleTo(page)  # empty slot, no check: nothing to show
    page.show_list()
    gloves = next(row for row in page.slot_rows() if row.slot_data["slot"] == "Gloves")
    gloves.search_button.click()
    cards = page.slot_cards()
    assert cards.gives_card.isVisibleTo(page) and not cards.adds_card.isVisibleTo(page)


def test_slot_cards_stack_in_a_narrow_window(qapp) -> None:
    from exilelens.ui.upgrades_charts import SlotCards

    cards = SlotCards()
    detail = slot_detail(chart_analysis(), _row("Gloves"))
    cards.set_slot(detail, None)
    cards.resize(800, 400)
    cards.show()
    QApplication.processEvents()
    assert cards._row.direction() == QBoxLayout.Direction.LeftToRight
    cards.resize(520, 600)
    QApplication.processEvents()
    assert cards._row.direction() == QBoxLayout.Direction.TopToBottom
    cards.hide()


def test_gives_ring_ignores_items_upgrades_does_not_list() -> None:
    result = chart_analysis()
    result["slots"] = [_item("BELT", "Belt", "Storm Tether", "Fine Belt", -1.0, -1.0)]
    assert gives_ring(result, _rows()) is None
    result["slots"][0]["contribution"] = _contribution(-1.0, 0.0)
    assert slot_gives_words(result, _rows()) == {}
