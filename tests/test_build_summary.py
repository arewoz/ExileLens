"""E3: Build › Summary says where to look first, links each action to the slot that serves it, and the slot check
follows a finished analysis on its own (D3)."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from types import SimpleNamespace

import pytest
from PySide6.QtCore import Signal
from PySide6.QtWidgets import QApplication, QWidget

from exilelens.analysis.build_slots import action_links, action_slots, slot_check_words, where_to_look

pytestmark = pytest.mark.itemcheck

RUN = {
    "status": "DONE", "checked": 5, "total": 5,
    "first": [
        {"slot": "Ring 1", "label": "Ring 1", "kind": "ROOM", "title": "Up to +18% damage from one stat",
         "gap_key": "Chaos resistance 30%", "rank": 18.0, "action": "Search"},
        {"slot": "Boots", "label": "Boots", "kind": "GAPS", "title": "Boots can close gaps",
         "gap_key": "Chaos resistance 20%, Fire resistance 10%", "rank": 0.0, "action": "Fix gaps"},
        {"slot": "Amulet", "label": "Amulet", "kind": "ROOM", "title": "Up to +25% damage from one stat",
         "gap_key": "", "rank": 25.0, "action": "Search"},
        {"slot": "Gloves", "label": "Gloves", "kind": "ROOM", "title": "Up to +6% EHP from one stat",
         "gap_key": "Strength 12", "rank": 6.0, "action": "Search"},
    ],
    "nothing": [{"slot": "Belt", "label": "Belt", "kind": "NOTHING", "title": "", "gap_key": ""}],
}


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def _actionable():
    from tests.test_r1_5_actionable import CHAOS_NEED, _analysis

    return _analysis(needs=[CHAOS_NEED], chaos=42.0, slots=[])


# ------------------------------------------------------------------------------------------------- the model


def test_where_to_look_takes_the_first_three_slots_with_what_they_give() -> None:
    rows = where_to_look(RUN, {"Ring 1": "gives Damage +3.2%"})
    assert [row["slot"] for row in rows] == ["Ring 1", "Boots", "Amulet"]
    assert rows[0] == {"slot": "Ring 1", "label": "Ring 1", "gives": "gives Damage +3.2%",
                       "room": "Up to +18% damage from one stat", "action": "Search"}
    assert rows[1]["gives"] == "" and rows[1]["action"] == "Fix gaps"
    assert where_to_look(None) == [] and where_to_look({"status": "RUNNING"}) == []


def test_slot_check_words_follow_the_run() -> None:
    assert slot_check_words({"status": "RUNNING", "checked": 2, "total": 9}) == "Slot check 2 of 9…"
    assert slot_check_words(RUN) == "Slot check done"
    assert slot_check_words({"status": "STOPPED"}) == "Slot check stopped"
    assert slot_check_words({"status": "FAILED", "failure_state": "NO_BUILD"}) == "Slot check couldn't run"
    assert slot_check_words({"status": "IDLE"}) == "" and slot_check_words(None) == ""


def test_a_fix_links_to_the_slots_that_can_close_its_gap() -> None:
    chaos = {"kind": "FIX", "fix_kind": "RESISTANCE_CAP", "subject": "Chaos Resistance"}
    assert [slot["slot"] for slot in action_slots(chaos, RUN)] == ["Ring 1", "Boots"]
    strength = {"kind": "FIX", "fix_kind": "ATTRIBUTE_REQUIREMENT", "subject": "Strength"}
    assert [slot["slot"] for slot in action_slots(strength, RUN)] == ["Gloves"]
    cold = {"kind": "FIX", "fix_kind": "RESISTANCE_CAP", "subject": "Cold Resistance"}
    assert action_slots(cold, RUN) == []
    mana = {"kind": "FIX", "fix_kind": "RESOURCE", "subject": "Mana for one use"}
    assert action_slots(mana, RUN) == []


def test_an_improvement_links_to_the_slots_with_the_most_room_on_its_axis() -> None:
    damage = {"kind": "IMPROVE", "axis": "damage"}
    assert [slot["slot"] for slot in action_slots(damage, RUN)] == ["Amulet", "Ring 1"]  # by measured room
    defence = {"kind": "IMPROVE", "axis": "max_hit"}
    assert [slot["slot"] for slot in action_slots(defence, RUN)] == ["Gloves"]


def test_action_links_follow_the_plan_order_and_say_which_slots() -> None:
    links = action_links(_actionable(), RUN)
    assert links == [
        {"words": "A new item in Ring 1 and Boots can close it.", "slot": "Ring 1", "label": "Ring 1"},
        {"words": "Gloves has the most room for EHP.", "slot": "Gloves", "label": "Gloves"},
        {"words": "Amulet and Ring 1 have the most room for damage.", "slot": "Amulet", "label": "Amulet"},
    ]
    assert action_links(_actionable(), {"first": [], "nothing": []}) == [None, None, None]
    assert action_links(None, RUN) == []


# --------------------------------------------------------------------------------------- D3: the auto check


class _Run:
    def __init__(self, status="IDLE", generation=0):
        self.status, self.generation = status, generation


def _feature(*, status="IDLE", generation=0, ready=True, engine=True):
    started = []
    fake = SimpleNamespace(
        _build=SimpleNamespace(build_info=SimpleNamespace(is_ready=ready), baseline_generation=3),
        lane=SimpleNamespace(engine=object() if engine else None),
        _upgrade_state=lambda: {"slots": run},
        start_slot_check=lambda: started.append(True) or True,
    )
    run = _Run(status, generation)
    return fake, started


@pytest.mark.parametrize(("status", "generation", "starts"), [
    ("IDLE", 0, True),       # never ran
    ("DONE", 2, True),       # done for an older build state
    ("STOPPED", 2, True),
    ("FAILED", 3, True),     # a failed check is tried again
    ("DONE", 3, False),      # already done for this build state
    ("STOPPED", 3, False),   # the player stopped it: left alone
    ("RUNNING", 2, False),
])
def test_the_slot_check_starts_once_per_build_state(status, generation, starts) -> None:
    from exilelens.app.controller_upgrades import UpgradesFeature

    fake, started = _feature(status=status, generation=generation)
    assert UpgradesFeature.auto_slot_check(fake) is starts
    assert bool(started) is starts


def test_no_build_or_engine_starts_nothing() -> None:
    from exilelens.app.controller_upgrades import UpgradesFeature

    for kwargs in ({"ready": False}, {"engine": False}):
        fake, started = _feature(**kwargs)
        assert UpgradesFeature.auto_slot_check(fake) is False and not started


def test_only_a_full_build_analysis_starts_it() -> None:
    from exilelens.app.controller_upgrades import UpgradesFeature

    calls = []
    fake = SimpleNamespace(auto_slot_check=lambda: calls.append(True))
    for payload in (None, {"kind": "tree", "slots": []}, {"nodes": [1], "slots": []}, {"kind": "analysis"}):
        UpgradesFeature.on_analysis_finished(fake, payload)
    assert calls == []
    UpgradesFeature.on_analysis_finished(fake, {"kind": "analysis", "slots": []})
    assert calls == [True]


def test_the_controller_wires_the_analysis_to_the_slot_check() -> None:
    from pathlib import Path

    source = Path(__file__).resolve().parents[1] / "src" / "exilelens" / "app" / "controller.py"
    assert "self.analysis.analysis_finished.connect(self.upgrades.on_analysis_finished)" in source.read_text(encoding="utf-8")


# ------------------------------------------------------------------------------------------------- the page


def _controller(run):
    from tests.test_build_slots import EQUIPMENT
    from tests.test_r1_analyze_build_ui import Controller

    class SummaryController(Controller):
        upgrade_slot_map_changed = Signal(object)

        def __init__(self) -> None:
            super().__init__()
            self.run = run

        def slot_check_state(self):
            return {"slots": self.run}

        def upgrade_equipment(self):
            return EQUIPMENT

    return SummaryController()


class _Slots(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.opened: list[str] = []
        self.lists = 0

    def open_slot_id(self, slot_id: str) -> bool:
        self.opened.append(slot_id)
        return True

    def show_list(self) -> None:
        self.lists += 1


def _build_page(qapp, run=RUN):
    from exilelens.ui.analysis_window import AnalysisWindow
    from exilelens.ui.build_page import BuildPage

    controller = _controller(run)
    summary = AnalysisWindow(controller, embedded=True)
    slots = _Slots()
    page = BuildPage(summary, slots)
    page.resize(1000, 900)
    summary.show_result(_actionable())
    return page, summary, slots, controller


def test_summary_says_where_to_look_first_and_opens_the_slot(qapp) -> None:
    page, summary, slots, _controller_ = _build_page(qapp)
    rows = summary.where_rows()
    assert [row.slot_id for row in rows] == ["Ring 1", "Boots", "Amulet"]
    assert summary._where_host.isVisibleTo(summary)
    assert rows[0].label.text() == "Ring 1"
    assert "Up to +18% damage from one stat" in rows[0].helper.text()
    rows[1].search_button.click()
    assert page.current_tab() == "slots" and slots.opened == ["Boots"]
    page.show_tab("summary")
    summary._where_all.click()
    assert page.current_tab() == "slots" and slots.lists == 1


def test_next_actions_name_the_slot_and_open_its_search(qapp) -> None:
    page, summary, slots, _controller_ = _build_page(qapp)
    rows = summary._action_labels
    assert rows[0].link_text.text() == "A new item in Ring 1 and Boots can close it."
    assert rows[0].link_button.text() == "Search Ring 1"
    assert rows[2].link_text.text() == "Amulet and Ring 1 have the most room for damage."
    rows[2].link_button.click()
    assert page.current_tab() == "slots" and slots.opened == ["Amulet"]
    assert summary.actions_text()[0] == "1. Cap Chaos Resistance — 42% → 75% · 33% needed"  # the shipped line stays


def test_the_status_line_follows_the_slot_check(qapp) -> None:
    running = {"status": "RUNNING", "checked": 2, "total": 5, "first": [], "nothing": []}
    _page, summary, _slots, controller = _build_page(qapp, running)
    assert summary.slot_check_status() == "Slot check 2 of 5…"
    assert summary._where_note.text() == "Checking your slots (2 of 5)…" and not summary.where_rows()
    assert not hasattr(summary._action_labels[0], "link_text")  # nothing checked yet: no slot to name
    controller.run = RUN
    controller.upgrade_slot_map_changed.emit(RUN)
    assert summary.slot_check_status() == "Slot check done"
    assert len(summary.where_rows()) == 3 and summary._action_labels[0].link_text.isVisibleTo(summary)


def test_a_finished_check_with_no_stand_out_says_so(qapp) -> None:
    done = {"status": "DONE", "checked": 1, "total": 1, "first": [], "nothing": RUN["nothing"]}
    _page, summary, _slots, _controller_ = _build_page(qapp, done)
    assert summary._where_note.text().startswith("No slot stands out")
    assert summary._where_host.isVisibleTo(summary)


def test_analyze_build_alone_has_no_slot_links(qapp) -> None:
    from exilelens.ui.analysis_window import AnalysisWindow

    summary = AnalysisWindow(_controller(RUN), embedded=True)
    summary.show_result(_actionable())
    assert not summary.where_rows() and not summary._where_host.isVisibleTo(summary)
    assert not hasattr(summary._action_labels[0], "link_text")


def test_the_slots_page_opens_a_slot_by_its_id(qapp) -> None:
    from tests.test_build_slots import _page

    page, _controller_ = _page(qapp, check=True)
    assert page.open_slot_id("Nowhere") is False and page.view() == "LIST"
    assert page.open_slot_id("Gloves") is True
    assert page.view() == "SLOT" and page._slot["slot"] == "Gloves"


# ------------------------------------------------------------------------------- E4: no duplicates in Summary


def test_build_summary_leaves_what_the_slots_tab_shows(qapp) -> None:
    from exilelens.ui.analysis_window import AnalysisWindow
    from tests.test_r1_analyze_build_ui import SLOT_ROW

    page, summary, _slots, _controller_ = _build_page(qapp)
    from tests.test_r1_5_actionable import CHAOS_NEED, _analysis

    summary.show_result(_analysis(needs=[CHAOS_NEED], chaos=42.0, slots=[dict(SLOT_ROW)]))
    assert summary.strongest_text() and not summary._strongest_host.isVisibleTo(summary)  # What moves your build charts it
    assert not summary._upgrades_host.isVisibleTo(summary)  # no "Open Upgrades": the search is in the slot
    charts = summary.charts()
    assert not charts.items_shown() and not charts._items_card.isVisibleTo(summary)
    assert not charts._detail_card.isVisibleTo(summary)
    assert charts._top.indexOf(charts._damage_card) >= 0  # Damage composition moves up beside Defences
    # The slot list and its details stay, folded into Evidence & limitations.
    assert summary._body.parentWidget() is not summary.column.parentWidget()
    assert summary._upgrade_heading.text() == "Measurements by slot"
    summary._measurement_details.set_expanded(True)
    assert summary._body.isVisibleTo(summary) and summary._list.count() > 0

    alone = AnalysisWindow(_controller(RUN), embedded=True)
    alone.show_result(_analysis(needs=[CHAOS_NEED], chaos=42.0, slots=[dict(SLOT_ROW)]))
    assert alone.charts().items_shown() and alone._strongest_host.isVisibleTo(alone)
    assert alone._upgrade_heading.text() == "Upgrade opportunities"


def test_the_charts_can_take_the_items_back(qapp) -> None:
    from exilelens.ui.analysis_charts import AnalysisCharts

    charts = AnalysisCharts()
    charts.set_items_shown(False)
    charts.set_items_shown(False)  # twice changes nothing
    assert charts._top.indexOf(charts._damage_card) >= 0 and charts._bottom.indexOf(charts._damage_card) < 0
    charts.set_items_shown(True)
    assert charts._bottom.indexOf(charts._damage_card) >= 0 and charts._top.indexOf(charts._damage_card) < 0
    assert charts._items_card.isVisibleTo(charts)
