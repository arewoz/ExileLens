"""Upgrades charts (concept N2) in Qt: the painted widgets and their place on the Upgrades page."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QBoxLayout

from exilelens.upgrade.slot_map import slot_opportunity
from tests.test_upgrades_n2_chart_model import RING1, _ring_generator


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def _segments():
    return [
        {"slot": "Gloves", "label": "Gloves", "state": "room", "word": "Room for one stat", "room": 20.0, "weight": 21.0},
        {"slot": "Ring 1", "label": "Ring 1", "state": "room", "word": "Room for one stat", "room": 5.0, "weight": 6.0},
        {"slot": "Belt", "label": "Belt", "state": "limited", "word": "Couldn't check", "room": 0.0, "weight": 1.0},
    ]


def _painted(widget) -> set[int]:
    image = QImage(widget.size(), QImage.Format.Format_ARGB32)
    image.fill(0)
    widget.render(image)
    return {image.pixel(x, y) for x in range(0, image.width(), 7) for y in range(0, image.height(), 7)}


def test_ring_picks_by_click_and_arrow_keys(qapp) -> None:
    from exilelens.ui.upgrades_charts import RoomRing

    ring = RoomRing()
    ring.resize(330, 240)
    ring.set_segments(_segments(), "Gloves", "Slots sized by room.")
    picked: list[str] = []
    ring.picked.connect(picked.append)
    assert ring.selected() == "Gloves" and "Picked: Gloves" in ring.accessibleDescription()
    # Gloves fill the first 21/28 of the ring clockwise from 12 o'clock: 3 o'clock is inside them, 10 o'clock is not.
    centre_x, centre_y = 165, 120
    assert ring.segment_at(QPoint(centre_x + 70, centre_y).toPointF()) == "Gloves"
    assert ring.segment_at(QPoint(centre_x, centre_y).toPointF()) == ""  # the hole picks nothing
    QTest.keyClick(ring, Qt.Key.Key_Right)
    QTest.keyClick(ring, Qt.Key.Key_Right)
    assert picked == ["Ring 1", "Belt"]
    QTest.mouseClick(ring, Qt.MouseButton.LeftButton, pos=QPoint(centre_x + 70, centre_y))
    assert picked[-1] == "Gloves"
    assert len(_painted(ring)) > 3


def test_radar_draws_only_measured_axes_and_says_when_too_few(qapp) -> None:
    from exilelens.ui.upgrades_charts import RadarChart

    chart = slot_opportunity(_ring_generator(), slot_row=RING1)["chart"]
    from exilelens.upgrade.chart_model import radar_axes

    radar = RadarChart()
    radar.resize(330, 240)
    radar.set_axes(radar_axes(chart, chart["stats"][0]), "summary words")
    assert [axis["key"] for axis in radar.axes()] == ["damage", "ehp", "Fire", "Cold"]
    assert radar.accessibleDescription() == "summary words"
    assert len(_painted(radar)) > 3
    radar.set_axes(radar_axes(chart, None)[:2])
    assert len(radar.axes()) == 2  # painted as a sentence, not a two-point "radar"
    assert len(_painted(radar)) > 1


def test_charts_stack_in_a_narrow_window(qapp) -> None:
    from exilelens.ui.upgrades_charts import UpgradeCharts

    charts = UpgradeCharts()
    charts.resize(800, 700)
    charts.show()
    QApplication.processEvents()
    assert charts._top.direction() == QBoxLayout.Direction.LeftToRight
    charts.resize(520, 900)
    QApplication.processEvents()
    assert charts._top.direction() == QBoxLayout.Direction.TopToBottom
    charts.hide()


def test_page_shows_charts_after_the_check_and_searches_the_picked_slot(qapp) -> None:
    from tests.test_uf02_uf05_upgrade_session import _page

    page, controller = _page(qapp)
    page.on_page_shown()
    charts = page.charts()
    assert not charts.isVisibleTo(page)  # running: no half-drawn ring
    run = controller.runs["slots"]
    run.record("Ring 1", slot_opportunity(_ring_generator(), slot_row=RING1))
    run.next_slot()
    assert run.status == "DONE"
    controller.upgrade_slot_map_changed.emit(controller.slot_check_state())
    assert charts.isVisibleTo(page)
    assert [seg["slot"] for seg in charts.ring.segments()] == ["Ring 1"]
    assert charts.ring.selected() == "Ring 1"
    assert charts.stats_heading.text() == "Ring 1 · what moves this build"
    assert [row["text"] for row in charts.stats.rows()][:2] == ["+18% damage", "+5% damage"]
    assert charts.now_label.text() == "Dashed line · Your item now: +3% damage"
    assert "Ring 1 holding “Adds # to # Physical Damage to Attacks” instead of your item" in charts.radar_legend.text()
    # The slot list stays: the chart is a second view of the same check.
    assert any(row.slot_data["slot"] == "Ring 1" for row in page.slot_rows())
    charts.search_button.click()
    assert page.view() == "SLOT" and controller.submitted[-1][0] == "Ring 1"
