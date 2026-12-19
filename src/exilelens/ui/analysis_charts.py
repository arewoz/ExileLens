"""Analyze Build charts: defences, what each item gives, what moves the build, damage composition, best passives.

Painted with QPainter and built from the Upgrades N2 pieces (cards, the ring, the stat chart): QtCharts is left out of
the build. Marks stay grey as on Upgrades (owner decision 8): a state is told by its word, its size and a hatch, never
by colour alone. The charts are open; the item ring and the slot list below follow each other's pick. All numbers and
words come from `analysis.chart_model`.
"""

from __future__ import annotations

import math
from typing import Any

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QBrush, QFontMetrics, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import QBoxLayout, QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout, QWidget

from exilelens.analysis.chart_model import (
    ITEM_METRICS,
    MAX_HIT_CAPTION,
    RESPONSE_AXES,
    damage_model,
    defence_model,
    item_detail,
    items_model,
    passives_model,
    responses_model,
)
from exilelens.ui import theme
from exilelens.ui.components import SegmentedControl, make_button
from exilelens.ui.upgrades_charts import (
    RoomRing,
    StatChart,
    _caption,
    _card,
    _color,
    _draw_label,
    _empty_height,
    _fit,
    _font,
    _value_width,
    stacked_minimum,
)

#: Below this width the paired cards stack. Wider than Upgrades' 660: two of these cards carry text columns.
STACK_BELOW = 720


class ResistBars(QWidget):
    """Each resistance against its cap: the dashed tick is the cap, a hatch the part still missing, a pale tail the
    part over the cap."""

    ROW = 26

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._rows: list[dict[str, Any]] = []
        self.setAccessibleName("Resistances")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._resize()

    def set_rows(self, rows: list[dict[str, Any]], summary: str = "") -> None:
        self._rows = list(rows)
        self.setAccessibleDescription(" ".join([summary, *(f"{row['label']}: {row['text']}." for row in rows)]).strip())
        self._resize()
        self.update()

    def rows(self) -> list[dict[str, Any]]:
        return list(self._rows)

    EMPTY = "Path of Building reported no resistances."

    def _resize(self) -> None:
        row_h = theme.scaled_px(self.ROW)
        height = row_h * len(self._rows) if self._rows else _empty_height(self, self.EMPTY, row_h)
        self.setFixedHeight(height + 4)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        if not self._rows:
            self._resize()  # the sentence wraps at the new width

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(theme.scaled_px(330), self.height())

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        font = _font(self, 13)
        if not self._rows:
            painter.setPen(_color(theme.TEXT_MUTED))
            painter.setFont(font)
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter | Qt.TextFlag.TextWordWrap,
                             self.EMPTY)
            painter.end()
            return
        row_h = theme.scaled_px(self.ROW)
        label_w = theme.scaled_px(76)
        value_w = _value_width(self, [str(row["text"]) for row in self._rows], 150, 0.48)
        gap = theme.scaled_px(10)
        left = label_w + gap
        width = max(10.0, self.width() - left - gap - value_w)
        low = min(0.0, *(row["current"] for row in self._rows))
        high = max(1.0, *(row["cap"] + row["overcap"] for row in self._rows), *(row["cap"] for row in self._rows))

        def x(value: float) -> float:
            return left + width * (value - low) / (high - low)

        bar_h = theme.scaled_px(10)
        for i, row in enumerate(self._rows):
            top = i * row_h
            mid = top + row_h / 2
            painter.setFont(font)
            painter.setPen(_color(theme.TEXT if row["state"] == "below" else theme.TEXT_BODY))
            painter.drawText(QRectF(0, top, label_w, row_h), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                             str(row["label"]))
            bar = QRectF(left, mid - bar_h / 2, width, bar_h)
            painter.fillRect(bar, _color("#ffffff", 14))
            zero, current, cap = x(0.0), x(row["current"]), x(row["cap"])
            painter.fillRect(QRectF(min(zero, current), bar.top(), abs(current - zero), bar_h), _color(theme.TEXT_BODY, 200))
            if row["state"] == "below":
                painter.fillRect(QRectF(current, bar.top(), max(0.0, cap - current), bar_h),
                                 QBrush(_color(theme.TEXT_MUTED, 170), Qt.BrushStyle.BDiagPattern))
            elif row["overcap"] > 0:
                painter.fillRect(QRectF(cap, bar.top(), max(0.0, x(row["cap"] + row["overcap"]) - cap), bar_h),
                                 _color(theme.TEXT, 46))
            pen = QPen(_color(theme.TEXT, 150), 1.5, Qt.PenStyle.DashLine)
            painter.setPen(pen)
            painter.drawLine(QPointF(cap, top + 3), QPointF(cap, top + row_h - 3))
            painter.setPen(_color(theme.TEXT if row["state"] == "below" else theme.TEXT_MUTED))
            _draw_label(painter, self, QRectF(self.width() - value_w, top, value_w, row_h), Qt.AlignmentFlag.AlignRight,
                        str(row["text"]), 12.5)
        painter.end()


class MaxHitRadar(QWidget):
    """The biggest survivable hit of each damage type, against the best type (the edge). The weakest is named."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._axes: list[dict[str, Any]] = []
        self.setAccessibleName("Max hit by damage type")
        self.setMinimumSize(theme.scaled_px(240), theme.scaled_px(220))
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(theme.scaled_px(330), theme.scaled_px(220))

    def set_axes(self, axes: list[dict[str, Any]], summary: str = "") -> None:
        self._axes = list(axes)
        self.setAccessibleDescription(" ".join([summary, *(f"{a['label']}: {a['text']}." for a in axes)]).strip())
        self.update()

    def axes(self) -> list[dict[str, Any]]:
        return list(self._axes)

    def _point(self, centre: QPointF, radius: float, index: int, value: float) -> QPointF:
        angle = -math.pi / 2 + 2 * math.pi * index / len(self._axes)
        return QPointF(centre.x() + math.cos(angle) * radius * value, centre.y() + math.sin(angle) * radius * value)

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        if len(self._axes) < 3:
            painter.setPen(_color(theme.TEXT_MUTED))
            painter.setFont(_font(self, 13))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
                             "Path of Building reported too few damage types to draw.")
            painter.end()
            return
        count = len(self._axes)
        name_h, value_h = QFontMetrics(_font(self, 12.5)).height(), QFontMetrics(_font(self, 12)).height()
        centre = QPointF(self.width() / 2, self.height() / 2 + theme.scaled_px(4))
        radius = min(self.width() * 0.5 - theme.scaled_px(88), self.height() * 0.5 - name_h - value_h - theme.scaled_px(8))
        radius = max(radius, theme.scaled_px(36))
        for step in (0.25, 0.5, 0.75, 1.0):
            painter.setPen(QPen(_color("#ffffff", 36 if step == 1.0 else 18), 1))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPolygon(QPolygonF([self._point(centre, radius, i, step) for i in range(count)]))
        painter.setPen(QPen(_color("#ffffff", 18), 1))
        for i in range(count):
            painter.drawLine(centre, self._point(centre, radius, i, 1.0))
        shape = QPolygonF([self._point(centre, radius, i, max(0.04, float(a["share"]))) for i, a in enumerate(self._axes)])
        painter.setPen(QPen(_color(theme.TEXT_BODY), 1.5))
        painter.setBrush(_color(theme.TEXT, 40))
        painter.drawPolygon(shape)
        for i, axis in enumerate(self._axes):
            if axis.get("weakest"):
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(_color(theme.TEXT))
                painter.drawEllipse(self._point(centre, radius, i, max(0.04, float(axis["share"]))), 4, 4)
            anchor = self._point(centre, radius + theme.scaled_px(10), i, 1.0)
            dx = anchor.x() - centre.x()
            align = Qt.AlignmentFlag.AlignHCenter if abs(dx) < 1 else (
                Qt.AlignmentFlag.AlignLeft if dx > 0 else Qt.AlignmentFlag.AlignRight)
            width = theme.scaled_px(150)
            left = anchor.x() - width / 2 if abs(dx) < 1 else (anchor.x() if dx > 0 else anchor.x() - width)
            top = anchor.y() - name_h - value_h if (abs(dx) < 1 and anchor.y() < centre.y()) else (
                anchor.y() if abs(dx) < 1 else anchor.y() - (name_h + value_h) / 2)
            painter.setPen(_color(theme.TEXT if axis.get("weakest") else theme.TEXT_BODY))
            _draw_label(painter, self, QRectF(left, top, width, name_h), align, str(axis["label"]), 12.5,
                        bold=bool(axis.get("weakest")))
            painter.setPen(_color(theme.TEXT_MUTED))
            text = str(axis["text"])
            if axis.get("weakest"):  # the bold name, the dot and the caption still say it where the word has no room
                room = self.width() if abs(dx) < 1 else (self.width() - anchor.x() if dx > 0 else anchor.x())
                worded = f"{text} · weakest"
                text = worded if _fit(self, worded, min(room, width), 12)[1] == worded else text
            _draw_label(painter, self, QRectF(left, top + name_h, width, value_h), align, text, 12)
        painter.end()


class CompositionBars(QWidget):
    """Two stacked bars: hits against damage over time, and hits by damage type. Small parts go unlabelled; the
    caption lists every part."""

    _BRUSHES = ((theme.TEXT, 170, Qt.BrushStyle.SolidPattern), (theme.TEXT, 92, Qt.BrushStyle.SolidPattern),
                (theme.TEXT_MUTED, 190, Qt.BrushStyle.BDiagPattern), (theme.TEXT, 46, Qt.BrushStyle.SolidPattern),
                (theme.TEXT_MUTED, 190, Qt.BrushStyle.DiagCrossPattern))

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._bars: list[tuple[str, list[dict[str, Any]]]] = []
        self._reason = ""
        self.setAccessibleName("Damage composition")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._resize()

    def set_model(self, model: dict[str, Any]) -> None:
        self._bars = [(title, rows) for title, rows in (("Hits and damage over time", model.get("parts") or []),
                                                         ("Hits by damage type", model.get("types") or [])) if rows]
        self._reason = str(model.get("reason") or "")
        self.setAccessibleDescription(" ".join(
            [model.get("summary") or self._reason,
             *(f"{title}: " + ", ".join(f"{r['label']} {r['text']}" for r in rows) + "." for title, rows in self._bars)]).strip())
        self._resize()
        self.update()

    def bars(self) -> list[tuple[str, list[dict[str, Any]]]]:
        return list(self._bars)

    def _block(self) -> int:
        return QFontMetrics(_font(self, 12.5, bold=True)).height() + theme.scaled_px(16) + QFontMetrics(_font(self, 12)).height() + theme.scaled_px(12)

    def _resize(self) -> None:
        self.setFixedHeight(max(theme.scaled_px(40), self._block() * max(1, len(self._bars))))

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(theme.scaled_px(330), self.height())

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        title_font, label_font = _font(self, 12.5, bold=True), _font(self, 12)
        if not self._bars:
            painter.setPen(_color(theme.TEXT_MUTED))
            painter.setFont(_font(self, 13))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter | Qt.TextFlag.TextWordWrap,
                             self._reason or "No damage split to show.")
            painter.end()
            return
        title_h, label_h = QFontMetrics(title_font).height(), QFontMetrics(label_font).height()
        bar_h = theme.scaled_px(16)
        metrics = QFontMetrics(label_font)
        for block, (title, rows) in enumerate(self._bars):
            top = block * self._block()
            painter.setFont(title_font)
            painter.setPen(_color(theme.TEXT_BODY))
            painter.drawText(QRectF(0, top, self.width(), title_h), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, title)
            bar_top = top + title_h + theme.scaled_px(4)
            x = 0.0
            painter.setFont(label_font)
            for index, row in enumerate(rows):
                span = self.width() * float(row["share"])
                colour, alpha, style = self._BRUSHES[index % len(self._BRUSHES)]
                rect = QRectF(x, bar_top, max(0.0, span - 2), bar_h)
                painter.fillRect(rect, QBrush(_color(colour, alpha), style))
                text = f"{row['label']} {row['text']}"
                if metrics.horizontalAdvance(text) + 4 <= span or (index == 0 and span > self.width() * 0.3):
                    painter.setPen(_color(theme.TEXT if index == 0 else theme.TEXT_MUTED))
                    painter.drawText(QRectF(x, bar_top + bar_h + 2, max(span, 1.0), label_h),
                                     Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                                     metrics.elidedText(text, Qt.TextElideMode.ElideRight, int(max(span, 1.0))))
                x += span
        painter.end()


class ItemRing(RoomRing):
    """Every equipped item as a ring segment sized by what its own mods give. Click or arrow keys pick an item."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAccessibleName("What your items give")

    def _picked_word(self, seg: dict[str, Any], roomy: list[dict[str, Any]]) -> str:
        return str(seg["word"])


def _row(*widgets: QWidget, stretch_first: bool = True) -> QHBoxLayout:
    row = QHBoxLayout()
    row.setContentsMargins(0, 0, 0, 0)
    row.setSpacing(theme.SPACE_SM)
    for index, widget in enumerate(widgets):
        row.addWidget(widget, 1 if (index == 0 and stretch_first) else 0, Qt.AlignmentFlag.AlignVCenter)
    return row


class AnalysisCharts(QWidget):
    """The Analyze Build charts for one finished analysis. ``item_picked`` carries the slot list index."""

    item_picked = Signal(int)
    passives_requested = Signal()
    open_tree_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("analysisCharts")
        self._result: dict[str, Any] = {}
        self._metric = "damage"
        self._responses: dict[str, Any] = {"axes": []}
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(theme.SPACE_MD)

        # Row 1: defences | the item ring.
        self._top = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self._top.setSpacing(theme.SPACE_MD)
        defence_card, defence, _h, _n = _card("Defences", "")
        self.resists = ResistBars()
        defence.addSpacing(4)
        defence.addWidget(self.resists)
        self.resist_caption = _caption()
        defence.addWidget(self.resist_caption)
        defence.addSpacing(6)
        hit_heading = QLabel("Max hit by damage type")
        hit_heading.setObjectName("fieldLabel")
        defence.addWidget(hit_heading)
        self.max_hit = MaxHitRadar()
        defence.addWidget(self.max_hit)
        self.max_hit_caption = _caption()
        self.max_hit_caption.setToolTip(MAX_HIT_CAPTION)
        defence.addWidget(self.max_hit_caption)
        defence.addStretch(1)
        items_card, items, _h2, _n2 = _card("What your items give", "pick an item")
        self.metric_switch = SegmentedControl(list(ITEM_METRICS))
        self.metric_switch.set_current_value(self._metric)
        self.metric_switch.changed.connect(self._set_metric)
        items.addLayout(_row(QWidget(), self.metric_switch))
        self.ring = ItemRing()
        self.ring.picked.connect(self._on_ring_pick)
        items.addWidget(self.ring)
        self.ring_caption = _caption()
        items.addWidget(self.ring_caption)
        items.addStretch(1)
        self._top.addWidget(defence_card, 1)
        self._top.addWidget(items_card, 1)
        self._items_card = items_card
        root.addLayout(self._top)

        # The picked item, its own analysis.
        detail_card, detail, self.detail_heading, self.detail_note = _card("", "each stat tested alone in this slot")
        self.detail_gives = QLabel("")
        self.detail_gives.setObjectName("bodyText")
        self.detail_gives.setWordWrap(True)
        detail.addWidget(self.detail_gives)
        detail.addSpacing(4)
        self.detail_stats = StatChart()
        self.detail_stats.setAccessibleName("Measured stats of the picked item")
        detail.addWidget(self.detail_stats)
        root.addWidget(detail_card)
        self._detail_card = detail_card

        # Row 2: what moves the build | damage composition.
        self._bottom = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self._bottom.setSpacing(theme.SPACE_MD)
        responses_card, responses, _h3, _n3 = _card("What moves your build", "")
        self.axis_switch = SegmentedControl(list(RESPONSE_AXES), wraps=True)
        self.axis_switch.changed.connect(self._set_axis)
        responses.addLayout(_row(QWidget(), self.axis_switch))
        self.responses = StatChart()
        self.responses.setAccessibleName("What moves your build")
        responses.addWidget(self.responses)
        self.responses_caption = _caption()
        responses.addWidget(self.responses_caption)
        responses.addStretch(1)
        damage_card, damage, _h4, _n4 = _card("Damage composition", "main skill")
        damage.addSpacing(4)
        self.composition = CompositionBars()
        damage.addWidget(self.composition)
        self.damage_caption = _caption()
        damage.addWidget(self.damage_caption)
        damage.addStretch(1)
        self._bottom.addWidget(responses_card, 1)
        self._bottom.addWidget(damage_card, 1)
        self._damage_card = damage_card
        self._items_shown = True
        root.addLayout(self._bottom)

        # Best next passives (Tree Tools).
        self.passives_card, passives, _h5, _n5 = _card("Best next passives", "next to your tree")
        self.passives = StatChart()
        self.passives.setAccessibleName("Best next passives")
        passives.addSpacing(4)
        passives.addWidget(self.passives)
        self.passives_caption = _caption()
        self.find_passives_button = make_button("Find best passives", "secondary", compact=True)
        self.find_passives_button.clicked.connect(self.passives_requested.emit)
        self.open_tree_button = make_button("Open Passive Tree", "tertiary", compact=True)
        self.open_tree_button.clicked.connect(self.open_tree_requested.emit)
        passives.addLayout(_row(self.passives_caption, self.find_passives_button, self.open_tree_button))
        self.passives_card.setVisible(False)
        root.addWidget(self.passives_card)

    def set_items_shown(self, shown: bool) -> None:
        """E4: on Build › Summary the items have their own tab (Slots: one ring with two lenses, a panel per slot),
        so the item ring and the picked item's card leave; Damage composition moves up beside Defences."""
        if shown == self._items_shown:
            return
        self._items_shown = shown
        self._items_card.setVisible(shown)
        self._detail_card.setVisible(shown)
        if shown:
            self._top.removeWidget(self._damage_card)
            self._bottom.addWidget(self._damage_card, 1)
        else:
            self._bottom.removeWidget(self._damage_card)
            self._top.addWidget(self._damage_card, 1)

    def items_shown(self) -> bool:
        return self._items_shown

    # --- data ----------------------------------------------------------------------------------------------------

    def set_result(self, result: dict[str, Any] | None) -> None:
        self._result = dict(result or {})
        defence = defence_model(self._result)
        self.resists.set_rows(defence["resists"], defence["resist_summary"])
        self.resist_caption.setText(defence["resist_summary"])
        self.max_hit.set_axes(defence["max_hit"], defence["max_hit_summary"])
        self.max_hit_caption.setText(" ".join(part for part in (defence["max_hit_summary"], defence["pool_line"]) if part))
        # A new analysis keeps the picked item by its slot, not by its place in the list (the order can change).
        picked = next((seg["label"] for seg in self.ring.segments() if seg["slot"] == self.ring.selected()), "")
        self._render_items(keep_label=picked)
        self._responses = responses_model(self._result)
        keys = {axis["key"] for axis in self._responses["axes"]}
        for button in self.axis_switch.buttons():
            button.setVisible(button.property("value") in keys)
        self.axis_switch.reflow()
        current = self.axis_switch.current_value()
        self._set_axis(current if current in keys else next((key for key, _label in RESPONSE_AXES if key in keys), ""))
        self.responses_caption.setText(self._responses["caption"] if keys else "")
        damage = damage_model(self._result)
        self.composition.set_model(damage)
        self.damage_caption.setText(" ".join(part for part in (damage["legend"] or damage["summary"], damage.get("caption", "")) if part)
                                    if damage["available"] else "")

    def _render_items(self, keep: str = "", keep_label: str = "") -> None:
        model = items_model(self._result, self._metric)
        slots = {seg["slot"] for seg in model["segments"]}
        if keep_label:
            keep = next((seg["slot"] for seg in model["segments"] if seg["label"] == keep_label), "")
        self.ring.set_segments(model["segments"], keep if keep in slots else model["selected"], model["summary"])
        self.ring_caption.setText(f"{model['summary']} {model['caption']}")
        self._show_item(self.ring.selected())

    def _set_metric(self, metric: str) -> None:
        self._metric = metric
        self.metric_switch.set_current_value(metric)
        self._render_items(keep=self.ring.selected())

    def _set_axis(self, key: str) -> None:
        self.axis_switch.set_current_value(key)
        axis = next((axis for axis in self._responses["axes"] if axis["key"] == key), None)
        self.responses.set_rows(axis["rows"] if axis else [], None, axis["label"] if axis else "",
                                empty=self._responses.get("empty") or "")

    def _show_item(self, slot: str) -> None:
        detail = item_detail(self._result, int(slot)) if slot.isdigit() else None
        if detail is None:
            self.detail_heading.setText("Your items")
            self.detail_gives.setText("No equipped item to show.")
            self.detail_stats.set_rows([], None)
            return
        base = f" · {detail['base']}" if detail["base"] else ""
        self.detail_heading.setText(f"{detail['label']} · {detail['item_name']}{base}")
        self.detail_gives.setText(detail["gives_text"])
        self.detail_stats.set_rows(detail["rows"], None, f"{detail['label']}.", empty=detail["empty"])

    def _on_ring_pick(self, slot: str) -> None:
        self._show_item(slot)
        if slot.isdigit():
            self.item_picked.emit(int(slot))

    def pick(self, index: int) -> None:
        """Follow a pick made elsewhere (the slot list). Emits nothing."""
        self.ring.set_selected(str(index), emit=False)
        self._show_item(self.ring.selected())

    def selected_index(self) -> int:
        slot = self.ring.selected()
        return int(slot) if slot.isdigit() else -1

    def set_passives(self, ranked: list[dict[str, Any]] | None, *, available: bool, running: bool = False) -> None:
        self.passives_card.setVisible(available)
        if not available:
            return
        model = passives_model(ranked or [])
        empty = "Checking the passives next to your tree…" if running else model["empty"]
        self.passives.set_rows(model["rows"], None, "Best next passives.", empty=empty)
        self.passives_caption.setText(model["caption"] if model["rows"] else "")
        self.find_passives_button.setEnabled(not running)
        self.find_passives_button.setText("Checking…" if running else ("Check again" if model["rows"] else "Find best passives"))

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return stacked_minimum(self, super().minimumSizeHint(), self._top, self._bottom)

    def resizeEvent(self, event) -> None:  # noqa: N802
        direction = QBoxLayout.Direction.TopToBottom if self.width() < theme.scaled_px(STACK_BELOW) else (
            QBoxLayout.Direction.LeftToRight)
        for layout in (self._top, self._bottom):
            if layout.direction() != direction:
                layout.setDirection(direction)
                self.updateGeometry()
        super().resizeEvent(event)
