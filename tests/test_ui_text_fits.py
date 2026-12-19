"""Text stays inside its chart and its window: ring and radar labels, stacked cards after a window got narrower, pins."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QFontMetricsF, QPainter
from PySide6.QtWidgets import QApplication, QScrollArea, QVBoxLayout, QWidget

from exilelens.ui import theme


@pytest.fixture(scope="module")
def qapp():
    """With the bundled font: the offscreen platform has none, and its placeholder boxes are far wider than letters."""
    from PySide6.QtGui import QFont, QFontDatabase

    from exilelens.ui.fonts import font_files

    app = QApplication.instance() or QApplication([])
    before = app.font()
    ids = [QFontDatabase.addApplicationFont(str(path)) for path in font_files()]
    families = [family for font_id in ids if font_id >= 0 for family in QFontDatabase.applicationFontFamilies(font_id)]
    assert families
    app.setFont(QFont(families[0], 9))
    yield app
    app.setFont(before)
    for font_id in ids:
        if font_id >= 0:
            QFontDatabase.removeApplicationFont(font_id)


@pytest.fixture(params=[1.0, 1.5])
def text_scale(request):
    before = theme.TEXT_SCALE
    theme.apply_text_scale(request.param)
    yield request.param
    theme.apply_text_scale(before)


@pytest.fixture
def painted(monkeypatch):
    """Every drawText of the chart modules as (widget, rect, text, width the text needs)."""
    import exilelens.ui.analysis_charts as analysis_charts
    import exilelens.ui.upgrades_charts as upgrades_charts

    calls: list[tuple[QWidget, QRectF, str, float]] = []

    class Recorder(QPainter):
        def __init__(self, widget) -> None:
            super().__init__(widget)
            self._widget = widget

        def drawText(self, rect, flags, text):  # noqa: N802
            wraps = bool(flags & Qt.TextFlag.TextWordWrap)
            metrics = QFontMetricsF(self.font())
            need = metrics.boundingRect(QRectF(rect), int(flags), text).width() if wraps else metrics.horizontalAdvance(text)
            calls.append((self._widget, QRectF(rect), text, need))
            return super().drawText(rect, flags, text)

    monkeypatch.setattr(upgrades_charts, "QPainter", Recorder)
    monkeypatch.setattr(analysis_charts, "QPainter", Recorder)
    return calls


def _assert_fits(calls) -> None:
    assert calls
    for widget, rect, text, need in calls:
        where = f"{type(widget).__name__} {widget.width()}px: {text!r}"
        assert need <= rect.width() + 1.5, where
        assert rect.left() >= -1 and rect.right() <= widget.width() + 1, where


def _ring(width: float, pick: str, word: str = "Can close gaps"):
    from exilelens.ui.upgrades_charts import RoomRing

    slots = [("Body armour", 20.0), ("Ring 2", 18.0), ("Gloves", 3.0), ("Amulet", 3.0), ("Weapon 1 (Set 2)", 6.0)]
    ring = RoomRing()
    ring.own_words = True
    ring.resize(round(width * theme.TEXT_SCALE), ring.sizeHint().height())
    ring.set_segments([{"slot": s, "label": s, "state": "room", "word": word, "room": r, "weight": r} for s, r in slots], pick)
    return ring


@pytest.mark.parametrize("width", [240, 298, 420])
@pytest.mark.parametrize("pick", ["Body armour", "Weapon 1 (Set 2)", "Ring 2"])
def test_ring_text_fits_the_hole_and_the_card(qapp, painted, text_scale, width, pick) -> None:
    ring = _ring(width, pick)
    ring.grab()
    _assert_fits(painted)
    centre, _outer, inner = ring._geometry()
    inside = [(rect, text) for _w, rect, text, _n in painted if rect.center().x() == pytest.approx(centre.x(), abs=0.6)
              and abs(rect.center().y() - centre.y()) < inner]
    if width >= 298 or pick != "Weapon 1 (Set 2)":  # 298px is the narrowest ring a page shows
        shown = " ".join(text for _rect, text in inside).split()
        assert shown[:len(pick.split())] == pick.split()  # whole, never cut
    for rect, text in inside:  # the hole is a circle: every line's corners are inside it
        for corner in (rect.topLeft(), rect.bottomRight()):
            assert (corner.x() - centre.x()) ** 2 + (corner.y() - centre.y()) ** 2 <= inner ** 2 + 1, text


def test_ring_keeps_a_slot_and_its_number_on_one_line(qapp, painted) -> None:
    _ring(306, "Weapon 1 (Set 2)").grab()
    texts = [text for _w, _r, text, _n in painted]
    assert "Weapon 1" in texts and "(Set 2)" in texts


@pytest.mark.parametrize("width", [240, 306, 420])
def test_other_chart_labels_fit(qapp, painted, text_scale, width) -> None:
    from exilelens.ui.analysis_charts import MaxHitRadar, ResistBars
    from exilelens.ui.upgrades_charts import RadarChart, StatChart

    px = round(width * theme.TEXT_SCALE)
    radar = RadarChart()
    radar.set_axes([{"key": label, "label": label, "now": 0.6, "with": 0.8, "text": text, "measured": True} for label, text in (
        ("Damage", "+12.5% spell damage"), ("EHP", "no measured gain"), ("Fire res", "75% → 60%"),
        ("Cold res", "-60% → -15%"), ("Lightning res", "-60% → -15%"), ("Chaos res", "at cap"))])
    hits = MaxHitRadar()
    hits.set_axes([{"label": label, "text": "123,456", "share": 0.5, "weakest": label == "Chaos"}
                   for label in ("Physical", "Fire", "Cold", "Lightning", "Chaos")])
    resists = ResistBars()
    resists.set_rows([{"label": label, "text": "-60% · 135% below cap", "current": -60.0, "cap": 75.0, "overcap": 0.0,
                       "state": "below"} for label in ("Fire", "Lightning")])
    stats = StatChart()
    stats.set_rows([{"line": "Adds # to # Physical Damage to Attacks", "text": "+123% damage, +1,234 EHP", "share": 0.5}], 0.3)
    for chart in (radar, hits, resists, stats, ResistBars(), StatChart()):
        chart.resize(px, max(chart.height() if chart.maximumHeight() < 10_000 else 0, chart.sizeHint().height()))
        chart.grab()
    _assert_fits(painted)


def _scrolled(widget: QWidget) -> QScrollArea:
    """As on a page: the body follows the viewport's width and nothing scrolls sideways."""
    body = QWidget()
    layout = QVBoxLayout(body)
    layout.addWidget(widget)
    layout.addStretch(1)
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    area.setWidget(body)
    return area


def _slot_cards():
    from exilelens.ui.upgrades_charts import SlotCards
    from exilelens.upgrade.chart_model import radar_axes
    from exilelens.upgrade.slot_map import slot_opportunity
    from tests.test_upgrades_n2_chart_model import RING1, _ring_generator

    chart = slot_opportunity(_ring_generator(), slot_row=RING1)["chart"]
    cards = SlotCards()
    cards.set_slot(
        {"gives_text": "Its mods give: Damage +3.2% · EHP +0.9%", "rows": [], "label": "Ring 1", "empty": "No tested stat moves it."},
        {"axes": radar_axes(chart, chart["stats"][0]), "radar_summary": "", "label": "Ring 1",
         # long enough to hold the side by side row wider than the width that stacks it
         "stat_line": "#% increased Elemental Damage with Attack Skills during any Flask Effect"}, "Resistances: against their cap.")
    return cards


def _upgrade_charts():
    from exilelens.ui.upgrades_charts import UpgradeCharts

    return UpgradeCharts()


def _analysis_charts():
    from exilelens.ui.analysis_charts import AnalysisCharts
    from tests.test_analysis_charts import chart_analysis

    charts = AnalysisCharts()
    charts.set_result(chart_analysis())
    charts.set_passives([], available=True)
    return charts


@pytest.mark.parametrize("build", [_slot_cards, _upgrade_charts, _analysis_charts])
def test_cards_follow_a_window_that_got_narrower(qapp, text_scale, build) -> None:
    """A wide window snapped to a screen edge: side by side cards used to hold the page wider than the window."""
    area = _scrolled(build())
    area.resize(1600, 700)
    area.show()
    for width in (1600, 500, 1600, 560):
        area.resize(width, 700)
        for _ in range(8):
            qapp.processEvents()
        assert area.widget().width() <= area.viewport().width(), width
    area.hide()


def test_segments_wrap_only_when_one_row_does_not_fit(qapp) -> None:
    from exilelens.ui.components import SegmentedControl

    control = SegmentedControl([(name, name) for name in ("Damage", "EHP", "Max hit", "Movement")], wraps=True)
    host = QWidget()
    layout = QVBoxLayout(host)
    layout.addWidget(control)
    host.show()

    def rows() -> int:
        for _ in range(5):
            qapp.processEvents()
        return len({button.y() for button in control.buttons() if button.isVisible()})

    full = control.sizeHint().width()
    host.resize(full + 60, 200)
    assert rows() == 1
    host.resize(full - 40, 200)
    assert rows() == 2
    host.resize(full + 60, 200)
    assert rows() == 1
    control.buttons()[3].hide()
    control.reflow()
    assert control.sizeHint().width() < full
    host.hide()


def test_the_rail_turns_compact_before_it_squeezes_the_page(qapp, text_scale) -> None:
    """At 150% text the wide rail took 348px of an 840px window and Overview ran past the right edge."""
    assert theme.COMPACT_BREAKPOINT - theme.RAIL_WIDTH == 840 - 232


def test_page_header_drops_its_controls_below_when_they_do_not_fit(qapp) -> None:
    """At 150% text "Fix gaps" was cut in an 840px window."""
    from PySide6.QtWidgets import QPushButton

    from exilelens.ui.dashboard_widgets import PageHeader

    host = QWidget()  # as in the app, the window decides the width, not the header's own minimum
    header = PageHeader("Build", "Spark Stormweaver")
    header.setParent(host)
    buttons = [QPushButton("Stronger build"), QPushButton("Fix gaps")]
    for button in buttons:
        button.setMinimumWidth(160)
        header.actions.addWidget(button)
    host.resize(1000, 300)
    host.show()
    for width, below, stacked in ((900, False, False), (420, True, False), (300, True, True), (900, False, False)):
        header.resize(width, 200)
        for _ in range(5):
            qapp.processEvents()
        assert (buttons[0].x() < header.subtitle_label.geometry().right()) is below
        assert (buttons[1].y() > buttons[0].y()) is stacked
        assert all(button.geometry().right() < header.width() for button in buttons)
    host.hide()


def test_zone_footer_returns_from_a_column_to_a_row(qapp) -> None:
    """Going back from the column raised AttributeError (Qt.AlignmentFlag has no ``Alignment``)."""
    from PySide6.QtWidgets import QLabel, QPushButton

    from exilelens.ui.dashboard_widgets import ZoneFooter

    footer = ZoneFooter(QLabel("Status"))
    for name in ("Check for updates", "Release notes", "Open folder"):
        footer.add_action(QPushButton(name))
    for width in (900, 150, 900):
        footer.resize(width, 200)
        footer.reflow()
        assert footer._actions_in_column is (width == 150)


def test_pinned_window_grows_for_the_comparison(qapp) -> None:
    from PySide6.QtWidgets import QLabel

    from exilelens.app.settings import AppSettings
    from exilelens.ui.pinned_item_overlay import PinnedItemOverlay

    name = "Dusk Whisper of the Forgotten Thaumaturge, Expert Sacrificial Regalia"
    result = {"presentation": {"item_name": name, "rarity": "RARE", "verdict_headline": "Upgrade", "compact_surface": True}}
    window = PinnedItemOverlay(AppSettings(), entry_id="x", pin_label="P1", result=result, on_unpin=lambda _id: None)
    window.show()
    qapp.processEvents()
    width, height = window.width(), window.height()
    rows = [{"pin_label": f"P{i}", "item_name": name, "rating": 80.0 - i} for i in range(1, 5)]
    window.update_result({**result, "compare_summary": {
        "rows": rows, "comparable": True, "best_current_option": {"label": f"Best current option: P1 {name}"}}})
    for _ in range(5):
        qapp.processEvents()
    assert window.width() == width and window.height() > height
    for label in window.findChildren(QLabel):
        if label.isVisible() and label.wordWrap() and label.text():
            assert label.height() >= label.heightForWidth(label.width()), label.text()
    assert window._title.full_text().endswith(name) and window._title.toolTip().endswith(name)
    assert window._title.text().endswith("…")
    window.hide()
    window.deleteLater()
