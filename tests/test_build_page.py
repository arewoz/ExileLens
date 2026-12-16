"""E1: Analyze Build and Upgrades are one Build page with two tabs, and every old way in lands on the right tab."""

from __future__ import annotations

import importlib
import os
import sys
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="the dashboard harness uses Windows-only capture helpers")

_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def harness(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(_ROOT / "scripts"))
    monkeypatch.syspath_prepend(str(_ROOT))
    qa = importlib.import_module("ui_visual_qa")
    states = importlib.import_module("qa_states")
    original = os.environ.get("LOCALAPPDATA")
    instance = qa.Harness(tmp_path)
    instance.states = states.STATE_REGISTRY
    yield instance
    instance.controller.shutdown()
    instance.window.close()
    if original is None:
        os.environ.pop("LOCALAPPDATA", None)
    else:
        os.environ["LOCALAPPDATA"] = original


def _settle(harness) -> None:
    for _ in range(6):
        harness.app.processEvents()


def test_the_rail_has_one_build_entry(harness) -> None:
    rail = harness.window._rail.nav_buttons()
    assert "upgrades" not in rail
    assert rail["build_analysis"].accessibleName() == "Build"
    assert list(rail)[:3] == ["overview", "build_analysis", "filters"]


def test_the_build_page_holds_both_pages_under_its_tabs(harness) -> None:
    window = harness.window
    page = window._build_page
    assert window._pages["build_analysis"] is page
    assert page.header.title_label.text() == "Build"
    assert [button.text() for button in page.tabs.buttons().values()] == ["Summary", "Slots && upgrades"]
    assert page.tabs.buttons()["slots"].accessibleName() == "Slots & upgrades tab"
    assert page.tab_page("summary") is window._analysis and page.tab_page("slots") is window._upgrades
    # The tabs name the page, so the two pages drop their own titles but keep their actions.
    assert window._analysis.header.title_label.isHidden() and window._upgrades.header.title_label.isHidden()
    assert window._upgrades.header.actions.count() > 0 and window._analysis.header.actions.count() > 0


@pytest.mark.parametrize(
    ("page_id", "tab"),
    [
        ("build_analysis", "summary"),
        ("analyze", "summary"),
        ("build_summary", "summary"),
        ("upgrades", "slots"),
        ("upgrade_finder", "slots"),
        ("build_slots", "slots"),
    ],
)
def test_old_and_new_ids_open_the_right_tab(harness, page_id, tab) -> None:
    window = harness.window
    window.navigate("overview")
    window.navigate("build_slots" if tab == "summary" else "build_summary")
    window.navigate(page_id)
    assert window.current_page_id() == "build_analysis"
    assert window._build_page.current_tab() == tab
    assert window.settings.dashboard_last_page == "build_analysis"


def test_the_rail_entry_keeps_the_tab_the_player_left(harness) -> None:
    window = harness.window
    window.navigate("upgrades")
    window.navigate("overview")
    window._rail.navigate_requested.emit("build_analysis")
    _settle(harness)
    assert window.current_page_id() == "build_analysis" and window._build_page.current_tab() == "slots"


def test_clicking_a_tab_switches_and_refreshes_it(harness, monkeypatch) -> None:
    window = harness.window
    window.navigate("build_summary")
    shown: list[str] = []
    monkeypatch.setattr(window._upgrades, "on_page_shown", lambda: shown.append("slots"))
    window._build_page.tabs.buttons()["slots"].click()
    _settle(harness)
    assert window._build_page.current_tab() == "slots" and shown == ["slots"]
    window._build_page.tabs.buttons()["summary"].click()
    assert window._build_page.current_tab() == "summary"


def test_opening_slots_starts_the_upgrades_page_once(harness, monkeypatch) -> None:
    window = harness.window
    window.navigate("overview")
    shown: list[str] = []
    monkeypatch.setattr(window._upgrades, "on_page_shown", lambda: shown.append("slots"))
    window.navigate("upgrades")
    assert shown == ["slots"]
    window.navigate("analyze")
    assert shown == ["slots"]


def test_the_tabs_follow_the_arrow_keys(harness) -> None:
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    window = harness.window
    window.navigate("build_summary")
    tabs = window._build_page.tabs
    QTest.keyClick(tabs, Qt.Key.Key_Right)
    assert window._build_page.current_tab() == "slots"
    QTest.keyClick(tabs, Qt.Key.Key_Right)
    assert window._build_page.current_tab() == "summary"


def test_all_slots_and_fix_first_go_to_slots(harness, monkeypatch) -> None:
    window = harness.window
    harness.states["analyze-results"](harness)
    window._analysis._where_all.click()  # "All slots" beside Where to look first
    assert window._build_page.current_tab() == "slots"
    window.navigate("overview")
    window._overview._fix_link.click()
    assert window.current_page_id() == "build_analysis" and window._build_page.current_tab() == "slots"


def test_the_analyze_notice_on_slots_goes_back_to_summary(harness) -> None:
    window = harness.window
    window.navigate("upgrades")
    window._upgrades._navigate("build_analysis")  # the "Analyze Build" notice action
    assert window._build_page.current_tab() == "summary"


def test_a_saved_upgrades_page_reopens_on_slots(harness) -> None:
    window = harness.window
    window.navigate("build_summary")
    window.settings.dashboard_last_page = "upgrades"  # what an install from before the merge saved
    window.navigate(window.settings.dashboard_last_page)
    assert window.current_page_id() == "build_analysis" and window._build_page.current_tab() == "slots"


def test_compact_reaches_both_tabs(harness) -> None:
    window = harness.window
    window.resize(720, 560)
    _settle(harness)
    window._apply_responsive(720)
    assert window._analysis._compact and window._upgrades._compact


def test_build_summary_qa_state_renders(harness) -> None:
    harness.states["build-summary-checked"](harness)
    _settle(harness)
    summary = harness.window._analysis
    assert harness.window._build_page.current_tab() == "summary"
    assert len(summary.where_rows()) == 3 and summary.slot_check_status() == "Slot check done"


@pytest.mark.parametrize("state", ["build-slots", "build-slots-empty", "build-slots-gives", "build-slots-checked",
                                   "build-slot-open"])
def test_build_slots_qa_states_render(harness, state) -> None:
    harness.states[state](harness)
    _settle(harness)
    assert harness.window._build_page.current_tab() == "slots"
    page = harness.window._upgrades
    if state != "build-slots-empty" and state != "build-slots":
        assert page.charts().gives() is not None  # E2: the analysis reaches the Slots tab
    if state == "build-slot-open":
        assert page.view() == "SLOT" and page.slot_cards().isVisibleTo(page)
