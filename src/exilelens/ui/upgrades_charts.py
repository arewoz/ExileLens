"""Upgrades charts (concept N2): build profile radar, room by slot ring and the picked slot's stat chart.

Painted with QPainter like the page's WeightBar: QtCharts is left out of the build (ops/packaging_spec.py) and the
release gate fails a build that ships it. Marks stay grey, as on the rest of the page (owner decision 8): a state is
told by its word, its size and a hatch, never by colour alone. The slot list below stays the full text version.
"""

from __future__ import annotations

import math
from typing import Any

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen, QPolygonF
from PySide6.QtWidgets import QBoxLayout, QFrame, QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout, QWidget

from exilelens.ui import theme
from exilelens.ui.components import make_button
from exilelens.upgrade.chart_model import LIMITED, NOW_RING, OTHER, ROOM

#: Below this width the radar and the ring stack instead of standing side by side.
STACK_BELOW = 660


def _color(hex_or_name: str, alpha: int = 255) -> QColor:
    color = QColor(hex_or_name)
    color.setAlpha(alpha)
    return color


def _font(widget: QWidget, px: float, *, bold: bool = False) -> QFont:
    font = QFont(widget.font())
    font.setPixelSize(theme.scaled_px(px))
    font.setWeight(QFont.Weight.DemiBold if bold else QFont.Weight.Normal)
    return font


class RadarChart(QWidget):
    """The build now (solid) and with one tested stat in the picked slot (dashed), on the measured axes only."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._axes: list[dict[str, Any]] = []
        self.setAccessibleName("Build profile")
        self.setMinimumSize(theme.scaled_px(240), theme.scaled_px(260))
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(theme.scaled_px(330), theme.scaled_px(260))

    def set_axes(self, axes: list[dict[str, Any]], summary: str = "") -> None:
        self._axes = [axis for axis in axes if axis.get("measured")]
        self.setAccessibleDescription(summary)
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
                             "Path of Building measured too few axes for this slot.")
            painter.end()
            return
        count = len(self._axes)
        name_font, value_font = _font(self, 12.5, bold=True), _font(self, 12)
        name_h, value_h = QFontMetrics(name_font).height(), QFontMetrics(value_font).height()
        # Room for the two-line labels above the top axis and below the bottom one.
        label_h = name_h + value_h + theme.scaled_px(14)
        centre = QPointF(self.width() / 2, self.height() / 2)
        radius = min(self.width() * 0.5 - theme.scaled_px(96), self.height() * 0.5 - label_h)
        radius = max(radius, theme.scaled_px(40))
        for step in (0.2, 0.4, 0.6, 0.8, 1.0):
            ring = QPolygonF([self._point(centre, radius, i, step) for i in range(count)])
            strong = step in (NOW_RING, 1.0)
            painter.setPen(QPen(_color("#ffffff", 36 if strong else 18), 1))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPolygon(ring)
        painter.setPen(QPen(_color("#ffffff", 18), 1))
        for i in range(count):
            painter.drawLine(centre, self._point(centre, radius, i, 1.0))
        now = QPolygonF([self._point(centre, radius, i, float(axis["now"])) for i, axis in enumerate(self._axes)])
        painter.setPen(QPen(_color(theme.TEXT_BODY), 1.5))
        painter.setBrush(_color(theme.TEXT, 33))
        painter.drawPolygon(now)
        with_stat = QPolygonF([self._point(centre, radius, i, float(axis["with"])) for i, axis in enumerate(self._axes)])
        pen = QPen(_color(theme.TEXT), 2, Qt.PenStyle.CustomDashLine)
        pen.setDashPattern([2.5, 2])
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPolygon(with_stat)
        for i, axis in enumerate(self._axes):
            anchor = self._point(centre, radius + theme.scaled_px(12), i, 1.0)
            dx = anchor.x() - centre.x()
            align = Qt.AlignmentFlag.AlignHCenter if abs(dx) < 1 else (
                Qt.AlignmentFlag.AlignLeft if dx > 0 else Qt.AlignmentFlag.AlignRight)
            width = theme.scaled_px(110)
            left = anchor.x() - width / 2 if abs(dx) < 1 else (anchor.x() if dx > 0 else anchor.x() - width)
            top = anchor.y() - (name_h + value_h) / 2
            if abs(dx) < 1:
                top = anchor.y() - name_h - value_h if anchor.y() < centre.y() else anchor.y()
            painter.setFont(name_font)
            painter.setPen(_color(theme.TEXT_BODY))
            painter.drawText(QRectF(left, top, width, name_h), align | Qt.AlignmentFlag.AlignVCenter, str(axis["label"]))
            painter.setFont(value_font)
            painter.setPen(_color(theme.TEXT_MUTED))
            painter.drawText(QRectF(left, top + name_h, width, value_h), align | Qt.AlignmentFlag.AlignVCenter,
                             str(axis["text"]))
        painter.end()


class RoomRing(QWidget):
    """Every checked slot as a ring segment sized by its room. Click or arrow keys pick a slot."""

    picked = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._segments: list[dict[str, Any]] = []
        self._selected = ""
        self._centre_word = ""
        self.setAccessibleName("Room by slot")
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMouseTracking(True)
        self.setMinimumSize(theme.scaled_px(240), theme.scaled_px(240))
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(theme.scaled_px(330), theme.scaled_px(240))

    def set_segments(self, segments: list[dict[str, Any]], selected: str = "", summary: str = "") -> None:
        self._segments = list(segments)
        self._summary = summary
        self.set_selected(selected, emit=False)

    def segments(self) -> list[dict[str, Any]]:
        return list(self._segments)

    def selected(self) -> str:
        return self._selected

    def set_selected(self, slot: str, *, emit: bool = True) -> None:
        if slot not in {seg["slot"] for seg in self._segments}:
            slot = self._segments[0]["slot"] if self._segments else ""
        changed = slot != self._selected
        self._selected = slot
        seg = self._segment(slot)
        picked = f" Picked: {seg['label']}, {seg['word']}." if seg else ""
        self.setAccessibleDescription(f"{getattr(self, '_summary', '')}{picked}")
        self.update()
        if emit and changed and slot:
            self.picked.emit(slot)

    def _segment(self, slot: str) -> dict[str, Any] | None:
        return next((seg for seg in self._segments if seg["slot"] == slot), None)

    def _geometry(self) -> tuple[QPointF, float, float]:
        centre = QPointF(self.width() / 2, self.height() / 2)
        outer = max(theme.scaled_px(48), min(self.width() * 0.5 - theme.scaled_px(84), self.height() * 0.5 - theme.scaled_px(24)))
        return centre, outer, outer * 0.62

    def _spans(self) -> list[tuple[dict[str, Any], float, float]]:
        """(segment, start degrees clockwise from 12 o'clock, span degrees)."""
        total = sum(float(seg["weight"]) for seg in self._segments) or 1.0
        out, start = [], 0.0
        for seg in self._segments:
            span = 360.0 * float(seg["weight"]) / total
            out.append((seg, start, span))
            start += span
        return out

    def segment_at(self, point: QPointF) -> str:
        centre, outer, inner = self._geometry()
        dx, dy = point.x() - centre.x(), point.y() - centre.y()
        distance = math.hypot(dx, dy)
        if not inner * 0.85 <= distance <= outer * 1.1:
            return ""
        angle = (math.degrees(math.atan2(dy, dx)) + 90.0) % 360.0
        for seg, start, span in self._spans():
            if start <= angle < start + span:
                return str(seg["slot"])
        return ""

    def _brush(self, seg: dict[str, Any], rank: int) -> QBrush:
        state = seg["state"]
        if state == LIMITED:
            brush = QBrush(_color(theme.TEXT_MUTED, 150), Qt.BrushStyle.BDiagPattern)
            return brush
        if state == ROOM:
            return QBrush(_color(theme.TEXT, 158 if rank < 2 else 92))
        if state == OTHER:
            return QBrush(_color(theme.TEXT, 82))
        return QBrush(_color(theme.TEXT, 33))

    def _picked_word(self, seg: dict[str, Any], roomy: list[dict[str, Any]]) -> str:
        """The line under the picked slot's name in the ring's centre."""
        return "most room" if roomy and roomy[0]["slot"] == seg["slot"] else str(seg["word"]).lower()

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        centre, outer, inner = self._geometry()
        outer_rect = QRectF(centre.x() - outer, centre.y() - outer, 2 * outer, 2 * outer)
        inner_rect = QRectF(centre.x() - inner, centre.y() - inner, 2 * inner, 2 * inner)
        roomy = sorted((s for s in self._segments if s["state"] == ROOM), key=lambda s: -float(s["room"]))
        ranks = {seg["slot"]: i for i, seg in enumerate(roomy)}
        label_font = _font(self, 12.5, bold=False)
        bold_font = _font(self, 12.5, bold=True)
        metrics = QFontMetrics(label_font)
        for seg, start, span in self._spans():
            gap = min(1.2, span * 0.2)
            qt_start, qt_span = 90.0 - start - gap / 2, -(span - gap)
            path = QPainterPath()
            path.arcMoveTo(outer_rect, qt_start)
            path.arcTo(outer_rect, qt_start, qt_span)
            path.arcTo(inner_rect, qt_start + qt_span, -qt_span)
            path.closeSubpath()
            if seg["state"] == LIMITED:
                painter.fillPath(path, QBrush(_color(theme.TEXT, 12)))
            painter.fillPath(path, self._brush(seg, ranks.get(seg["slot"], 9)))
            if seg["slot"] == self._selected:
                painter.setPen(QPen(_color(theme.FOCUS), 2))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawPath(path)
            labelled = span >= 22 or seg["slot"] == self._selected or seg["state"] == LIMITED
            if labelled:
                mid = math.radians(start + span / 2 - 90.0)
                anchor = QPointF(centre.x() + math.cos(mid) * (outer + theme.scaled_px(10)),
                                 centre.y() + math.sin(mid) * (outer + theme.scaled_px(10)))
                text = str(seg["label"])
                width = metrics.horizontalAdvance(text) + 4
                left = anchor.x() if math.cos(mid) > 0.2 else (anchor.x() - width if math.cos(mid) < -0.2 else anchor.x() - width / 2)
                top = anchor.y() - metrics.height() / 2 + (metrics.height() / 2 if math.sin(mid) > 0.8 else 0) - (
                    metrics.height() / 2 if math.sin(mid) < -0.8 else 0)
                strong = seg["state"] == ROOM and ranks.get(seg["slot"], 9) < 2
                painter.setFont(bold_font if strong else label_font)
                painter.setPen(_color(theme.TEXT if strong else theme.TEXT_BODY))
                painter.drawText(QRectF(left, top, width, metrics.height()), Qt.AlignmentFlag.AlignCenter, text)
        seg = self._segment(self._selected)
        if seg:
            painter.setFont(_font(self, 15, bold=True))
            painter.setPen(_color(theme.TEXT))
            head = QFontMetrics(painter.font()).height()
            box = QRectF(centre.x() - inner + 6, centre.y() - head, 2 * inner - 12, head)
            painter.drawText(box, Qt.AlignmentFlag.AlignCenter, str(seg["label"]))
            painter.setFont(_font(self, 12))
            painter.setPen(_color(theme.TEXT_MUTED))
            word = self._picked_word(seg, roomy)
            painter.drawText(QRectF(centre.x() - inner + 6, centre.y() + 2, 2 * inner - 12, head * 2),
                             Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop | Qt.TextFlag.TextWordWrap, word)
        if self.hasFocus():
            pen = QPen(_color(theme.FOCUS, 160), 1, Qt.PenStyle.DashLine)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(outer_rect.adjusted(-5, -5, 5, 5))
        painter.end()

    def mousePressEvent(self, event) -> None:  # noqa: N802
        slot = self.segment_at(event.position())
        if slot:
            self.setFocus(Qt.FocusReason.MouseFocusReason)
            self.set_selected(slot)
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        seg = self._segment(self.segment_at(event.position()))
        self.setToolTip(f"{seg['label']} · {seg['word']}" if seg else "")
        self.setCursor(Qt.CursorShape.PointingHandCursor if seg else Qt.CursorShape.ArrowCursor)
        super().mouseMoveEvent(event)

    def keyPressEvent(self, event) -> None:  # noqa: N802
        step = {Qt.Key.Key_Right: 1, Qt.Key.Key_Down: 1, Qt.Key.Key_Left: -1, Qt.Key.Key_Up: -1}.get(event.key())
        if step and self._segments:
            slots = [seg["slot"] for seg in self._segments]
            index = slots.index(self._selected) if self._selected in slots else 0
            self.set_selected(slots[(index + step) % len(slots)])
            event.accept()
            return
        super().keyPressEvent(event)


class StatChart(QWidget):
    """Each tested stat of one slot as a grey mark; the dashed line is what your item adds now."""

    ROW = 26

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._rows: list[dict[str, Any]] = []
        self._now: float | None = 0.0
        self._empty = ""
        self.setAccessibleName("Tested stats")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._resize()

    def set_rows(self, rows: list[dict[str, Any]], now_share: float | None, summary: str = "", empty: str = "") -> None:
        """``now_share`` None draws no dashed line (a chart with nothing to compare against)."""
        self._rows = list(rows)
        self._now = None if now_share is None else max(0.0, min(1.0, float(now_share)))
        self._empty = empty
        lines = "; ".join(f"{row['line']}: {row['text']}" for row in self._rows)
        self.setAccessibleDescription(f"{summary} {lines}".strip())
        self._resize()
        self.update()

    def rows(self) -> list[dict[str, Any]]:
        return list(self._rows)

    def _resize(self) -> None:
        self.setFixedHeight(theme.scaled_px(self.ROW) * max(1, len(self._rows)) + 4)

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(theme.scaled_px(620), self.height())

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        font = _font(self, 13)
        value_font = _font(self, 12.5)
        painter.setFont(font)
        if not self._rows:
            painter.setPen(_color(theme.TEXT_MUTED))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                             self._empty or "No tested stat adds anything measurable here.")
            painter.end()
            return
        row_h = theme.scaled_px(self.ROW)
        text_w = min(theme.scaled_px(260), int(self.width() * 0.42))
        value_w = theme.scaled_px(118)
        gap = theme.scaled_px(12)
        track_left = text_w + gap
        track_w = max(10.0, self.width() - track_left - gap - value_w)
        metrics = QFontMetrics(font)
        dash = QPen(_color(theme.TEXT, 115), 1.5, Qt.PenStyle.DashLine)
        dot_r = 5
        for i, row in enumerate(self._rows):
            top = i * row_h
            mid = top + row_h / 2
            painter.setFont(font)
            painter.setPen(_color(theme.TEXT))
            text = metrics.elidedText(str(row["line"]), Qt.TextElideMode.ElideRight, text_w)
            painter.drawText(QRectF(0, top, text_w, row_h), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, text)
            if self._now is not None:
                painter.setPen(dash)
                now_x = track_left + track_w * self._now
                painter.drawLine(QPointF(now_x, top + 3), QPointF(now_x, top + row_h - 3))
            end_x = track_left + track_w * float(row["share"])
            painter.setPen(QPen(_color(theme.TEXT_MUTED), 2))
            painter.drawLine(QPointF(track_left, mid), QPointF(end_x, mid))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(_color(theme.TEXT_BODY))
            painter.drawEllipse(QPointF(end_x, mid), dot_r, dot_r)
            painter.setFont(value_font)
            painter.setPen(_color(theme.TEXT_BODY))
            painter.drawText(QRectF(self.width() - value_w, top, value_w, row_h),
                             Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, str(row["text"]))
        painter.end()


def _card(title: str, note: str) -> tuple[QFrame, QVBoxLayout, QLabel, QLabel]:
    card = QFrame()
    card.setObjectName("chartCard")
    card.setStyleSheet(
        f"QFrame#chartCard {{ background: {theme.SURFACE_1}; border: 1px solid {theme.CARD_LINE}; border-radius: 6px; }}"
        "QFrame#chartCard QLabel { background: transparent; border: none; }"
    )
    layout = QVBoxLayout(card)
    layout.setContentsMargins(12, 10, 12, 10)
    layout.setSpacing(4)
    head = QHBoxLayout()
    head.setSpacing(8)
    heading = QLabel(title)
    heading.setObjectName("sectionHeading")
    head.addWidget(heading, 1)
    side = QLabel(note)
    side.setObjectName("helperText")
    head.addWidget(side, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
    layout.addLayout(head)
    return card, layout, heading, side


def _caption(text: str = "") -> QLabel:
    label = QLabel(text)
    label.setObjectName("helperText")
    label.setWordWrap(True)
    return label


class UpgradeCharts(QWidget):
    """The three N2 charts for a finished slot check; ``search_requested`` carries the picked slot."""

    search_requested = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("upgradeCharts")
        self._model: dict[str, Any] | None = None
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(theme.SPACE_MD)
        self._top = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self._top.setSpacing(theme.SPACE_MD)
        radar_card, radar_layout, _h, self._radar_note = _card("Build profile", "")
        self.radar = RadarChart()
        radar_layout.addWidget(self.radar)
        self.radar_legend = _caption()
        radar_layout.addWidget(self.radar_legend)
        ring_card, ring_layout, _h2, _n2 = _card("Room by slot", "pick a slot")
        self.ring = RoomRing()
        self.ring.picked.connect(self._show_slot)
        ring_layout.addWidget(self.ring)
        self.ring_caption = _caption()
        ring_layout.addWidget(self.ring_caption)
        self._top.addWidget(radar_card, 1)
        self._top.addWidget(ring_card, 1)
        root.addLayout(self._top)
        stats_card, stats_layout, self.stats_heading, _n3 = _card("", "each stat tested alone")
        self.stats = StatChart()
        stats_layout.addSpacing(4)
        stats_layout.addWidget(self.stats)
        foot = QHBoxLayout()
        foot.setSpacing(theme.SPACE_MD)
        self.now_label = _caption()
        foot.addWidget(self.now_label, 1)
        self.search_button = make_button("Search this slot", "primary", compact=True)
        self.search_button.clicked.connect(lambda: self.search_requested.emit(self.ring.selected()))
        foot.addWidget(self.search_button, 0, Qt.AlignmentFlag.AlignRight)
        stats_layout.addSpacing(4)
        stats_layout.addLayout(foot)
        root.addWidget(stats_card)

    def set_model(self, model: dict[str, Any] | None) -> None:
        self._model = model
        if not model:
            self.ring.set_segments([])
            return
        keep = self.ring.selected() if self.ring.selected() in model["slots"] else model["selected"]
        self.ring_caption.setText(model["ring_caption"])
        self.ring.set_segments(model["segments"], keep, model["ring_summary"])
        self._show_slot(self.ring.selected())

    def model(self) -> dict[str, Any] | None:
        return self._model

    def pick(self, slot: str) -> None:
        self.ring.set_selected(slot)

    def _show_slot(self, slot: str) -> None:
        view = (self._model or {}).get("slots", {}).get(slot)
        if not view:
            label = next((seg["label"] for seg in (self._model or {}).get("segments", []) if seg["slot"] == slot), slot)
            self.radar.set_axes([], f"{label}: couldn't check this slot.")
            self.stats.set_rows([], 0.0)
            self.stats_heading.setText(f"{label} · couldn't check")
            self.now_label.setText("")
            self.radar_legend.setText("")
            self._radar_note.setText("")
            self.search_button.setAccessibleName(f"Search {label}")
            return
        self.radar.set_axes(view["axes"], view["radar_summary"])
        line = view["stat_line"]
        self._radar_note.setText(view["label"])
        self.radar_legend.setText(
            (f"Solid: your build now. Dashed: {view['label']} holding “{line}” instead of your item. "
             if line else "Solid: your build now. ") + (self._model or {}).get("radar_caption", ""))
        self.stats_heading.setText(f"{view['label']} · what moves this build")
        self.stats.set_rows(view["rows"], view["now_share"], f"{view['label']}.")
        self.now_label.setText(f"Dashed line · {view['now_text']}")
        self.search_button.setAccessibleName(f"Search {view['label']}")

    def resizeEvent(self, event) -> None:  # noqa: N802
        direction = QBoxLayout.Direction.TopToBottom if self.width() < theme.scaled_px(STACK_BELOW) else (
            QBoxLayout.Direction.LeftToRight)
        if self._top.direction() != direction:
            self._top.setDirection(direction)
            self.updateGeometry()  # stacked cards need twice the height: tell the page's layout
        super().resizeEvent(event)

