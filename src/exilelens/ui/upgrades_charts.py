"""Upgrades charts (concept N2): build profile radar, room by slot ring and the picked slot's stat chart.

Painted with QPainter like the page's WeightBar: QtCharts is left out of the build (ops/packaging_spec.py) and the
release gate fails a build that ships it. Marks stay grey, as on the rest of the page (owner decision 8): a state is
told by its word, its size and a hatch, never by colour alone. The slot list below stays the full text version.
"""

from __future__ import annotations

import math
from itertools import combinations
from typing import Any

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen, QPolygonF
from PySide6.QtWidgets import QBoxLayout, QFrame, QHBoxLayout, QLabel, QLayout, QSizePolicy, QVBoxLayout, QWidget

from exilelens.ui import theme
from exilelens.ui.components import SegmentedControl, make_button
from exilelens.upgrade.chart_model import LIMITED, NOW_RING, OTHER, ROOM

#: Below this width the radar and the ring stack instead of standing side by side.
STACK_BELOW = 660
#: The ring's two lenses (Build page decision D4): room a better item has, or what the item gives now.
ROOM_LENS, GIVES_LENS = "room", "gives"
LENSES = ((ROOM_LENS, "Room to improve"), (GIVES_LENS, "What it gives"))


def _color(hex_or_name: str, alpha: int = 255) -> QColor:
    color = QColor(hex_or_name)
    color.setAlpha(alpha)
    return color


def _font(widget: QWidget, px: float, *, bold: bool = False) -> QFont:
    font = QFont(widget.font())
    font.setPixelSize(theme.scaled_px(px))
    font.setWeight(QFont.Weight.DemiBold if bold else QFont.Weight.Normal)
    return font


def _fit(widget: QWidget, text: str, width: float, px: float, *, bold: bool = False, min_px: float = 11) -> tuple[QFont, str]:
    """The largest font from ``px`` down to ``min_px`` whose one line fits ``width``; below that the text is elided."""
    size = px
    while True:
        font = _font(widget, size, bold=bold)
        metrics = QFontMetrics(font)
        if metrics.horizontalAdvance(text) <= width:
            return font, text
        if size <= min_px:
            return font, metrics.elidedText(text, Qt.TextElideMode.ElideRight, max(0, int(width)))
        size = max(min_px, size - 0.5)


def _draw_label(painter: QPainter, widget: QWidget, rect: QRectF, align: Qt.AlignmentFlag, text: str, px: float,
                *, bold: bool = False) -> None:
    """One line of text in ``rect`` that never runs out of it or past the widget's edges."""
    if align & Qt.AlignmentFlag.AlignHCenter:  # stays centred on its point: both sides give way
        half = min(rect.width() / 2, rect.center().x(), widget.width() - rect.center().x())
        rect = QRectF(rect.center().x() - half, rect.top(), 2 * half, rect.height())
    else:
        left, right = max(0.0, rect.left()), min(float(widget.width()), rect.right())
        rect = QRectF(left, rect.top(), max(0.0, right - left), rect.height())
    font, text = _fit(widget, text, rect.width(), px, bold=bold)
    painter.setFont(font)
    painter.drawText(rect, align | Qt.AlignmentFlag.AlignVCenter, text)


def _split(text: str, lines: int, metrics: QFontMetrics) -> list[str] | None:
    """``text`` broken between words into ``lines`` lines as even as possible, or None with too few words."""
    words: list[str] = []
    for word in text.split():
        if words and word.isdigit():
            words[-1] += f" {word}"  # "Weapon 1" stays together
        else:
            words.append(word)
    if len(words) < lines:
        return None
    options = []
    for cuts in combinations(range(1, len(words)), lines - 1):
        edges = (0, *cuts, len(words))
        options.append([" ".join(words[a:b]) for a, b in zip(edges, edges[1:], strict=False)])
    return min(options, key=lambda option: max(metrics.horizontalAdvance(line) for line in option))


def _empty_height(widget: QWidget, text: str, row_h: int) -> int:
    """The height a chart's sentence needs when it wraps at the widget's width; at least one row."""
    metrics = QFontMetrics(_font(widget, 13))
    bounds = metrics.boundingRect(0, 0, max(1, widget.width()), 10_000, int(Qt.TextFlag.TextWordWrap), text)
    return max(row_h, bounds.height())


class RadarChart(QWidget):
    """The build now (solid) and with one tested stat in the picked slot (dashed), on the measured axes only."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._axes: list[dict[str, Any]] = []
        self._empty = ""
        self.setAccessibleName("Build profile")
        self.setMinimumSize(theme.scaled_px(240), theme.scaled_px(260))
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(theme.scaled_px(330), theme.scaled_px(260))

    def set_axes(self, axes: list[dict[str, Any]], summary: str = "", empty: str = "") -> None:
        """``empty``: the sentence painted instead of a radar with fewer than three measured axes."""
        self._axes = [axis for axis in axes if axis.get("measured")]
        self._empty = empty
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
                             self._empty or "Path of Building measured too few axes for this slot.")
            painter.end()
            return
        count = len(self._axes)
        name_h = QFontMetrics(_font(self, 12.5, bold=True)).height()
        value_h = QFontMetrics(_font(self, 12)).height()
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
            width = theme.scaled_px(150)
            left = anchor.x() - width / 2 if abs(dx) < 1 else (anchor.x() if dx > 0 else anchor.x() - width)
            top = anchor.y() - (name_h + value_h) / 2
            if abs(dx) < 1:
                top = anchor.y() - name_h - value_h if anchor.y() < centre.y() else anchor.y()
            painter.setPen(_color(theme.TEXT_BODY))
            _draw_label(painter, self, QRectF(left, top, width, name_h), align, str(axis["label"]), 12.5, bold=True)
            painter.setPen(_color(theme.TEXT_MUTED))
            _draw_label(painter, self, QRectF(left, top + name_h, width, value_h), align, str(axis["text"]), 12)
        painter.end()


class RoomRing(QWidget):
    """Every checked slot as a ring segment sized by its room. Click or arrow keys pick a slot."""

    picked = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._segments: list[dict[str, Any]] = []
        self._selected = ""
        self._centre_word = ""
        self.own_words = False  # True: the centre shows the picked segment's own word (the "What it gives" lens)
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
        if self.own_words:
            return str(seg["word"])
        return "most room" if roomy and roomy[0]["slot"] == seg["slot"] else str(seg["word"]).lower()

    def _centre_lines(self, name: str, word: str, inner: float) -> list[tuple[QFont, QColor, QRectF, str]]:
        """The picked slot's name and word, placed inside the ring's hole (offsets from its centre).

        The hole is a circle, so each line has the room of the chord at its own height. The name gets smaller, then
        breaks onto two lines ("Weapon 1" / "(Set 2)"), before anything is left out. In the smallest ring the word goes
        first: the tooltip and the caption under the ring have it.
        """
        gap = 2
        word_font = _font(self, 12)
        word_metrics = QFontMetrics(word_font)

        def chord(top: float, height: float, pad: float) -> float:
            edge = max(abs(top), abs(top + height))
            return 2 * math.sqrt(max(0.0, inner * inner - edge * edge)) - 2 * pad

        def place(name_font: QFont, names: list[str], words: list[str], *, pad: float = 4, cut: bool = False):
            metrics = QFontMetrics(name_font)
            rows = [(name_font, metrics, theme.TEXT, text) for text in names]
            rows += [(word_font, word_metrics, theme.TEXT_MUTED, text) for text in words]
            top = -(metrics.height() * len(names) + gap + word_metrics.height() * len(words)) / 2
            placed = []
            for index, (font, row_metrics, colour, text) in enumerate(rows):
                if index == len(names):
                    top += gap
                height, width = row_metrics.height(), max(0.0, chord(top, row_metrics.height(), pad))
                if row_metrics.horizontalAdvance(text) > width:
                    if not cut:
                        return None
                    text = row_metrics.elidedText(text, Qt.TextElideMode.ElideRight, int(width))
                placed.append((font, _color(colour), QRectF(-width / 2, top, width, height), text))
                top += height
            return placed

        for word_choices, pad in (((1, 2, 3), 4), ((0,), 4), ((0,), 1)):
            for lines, px in ((1, 15), (1, 14), (1, 13), (2, 14), (2, 13), (1, 12), (2, 12), (1, 11), (2, 11)):
                name_font = _font(self, px, bold=True)
                names = _split(name, lines, QFontMetrics(name_font))
                for word_lines in word_choices if names else ():
                    words = _split(word, word_lines, word_metrics) if word_lines else []
                    placed = place(name_font, names, words, pad=pad) if words is not None else None
                    if placed:
                        return placed
        small = _font(self, 11, bold=True)
        return place(small, _split(name, 2, QFontMetrics(small)) or [name], [], pad=1, cut=True) or []

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        centre, outer, inner = self._geometry()
        outer_rect = QRectF(centre.x() - outer, centre.y() - outer, 2 * outer, 2 * outer)
        inner_rect = QRectF(centre.x() - inner, centre.y() - inner, 2 * inner, 2 * inner)
        roomy = sorted((s for s in self._segments if s["state"] == ROOM), key=lambda s: -float(s["room"]))
        ranks = {seg["slot"]: i for i, seg in enumerate(roomy)}
        label_h = QFontMetrics(_font(self, 12.5)).height()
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
                width = theme.scaled_px(150)
                if math.cos(mid) > 0.2:
                    align, left = Qt.AlignmentFlag.AlignLeft, anchor.x() + 2
                elif math.cos(mid) < -0.2:
                    align, left = Qt.AlignmentFlag.AlignRight, anchor.x() - width - 2
                else:
                    align, left = Qt.AlignmentFlag.AlignHCenter, anchor.x() - width / 2
                top = anchor.y() - label_h / 2 + (label_h / 2 if math.sin(mid) > 0.8 else 0) - (
                    label_h / 2 if math.sin(mid) < -0.8 else 0)
                strong = seg["state"] == ROOM and ranks.get(seg["slot"], 9) < 2
                painter.setPen(_color(theme.TEXT if strong else theme.TEXT_BODY))
                _draw_label(painter, self, QRectF(left, top, width, label_h), align, str(seg["label"]), 12.5, bold=strong)
        seg = self._segment(self._selected)
        if seg:
            for font, colour, rect, text in self._centre_lines(str(seg["label"]), self._picked_word(seg, roomy), inner):
                painter.setFont(font)
                painter.setPen(colour)
                painter.drawText(rect.translated(centre), Qt.AlignmentFlag.AlignCenter, text)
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


def _value_width(widget: QWidget, texts: list[str], px: float, share: float) -> int:
    """The value column: ``px`` wide, or as wide as its longest value up to ``share`` of the chart."""
    metrics = QFontMetrics(_font(widget, 12.5))
    longest = max((metrics.horizontalAdvance(text) for text in texts), default=0) + 2
    base = min(theme.scaled_px(px), int(widget.width() * share))
    return max(base, min(longest, int(widget.width() * share)))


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

    def _empty_text(self) -> str:
        return self._empty or "No tested stat adds anything measurable here."

    def _resize(self) -> None:
        row_h = theme.scaled_px(self.ROW)
        height = row_h * len(self._rows) if self._rows else _empty_height(self, self._empty_text(), row_h)
        self.setFixedHeight(height + 4)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        if not self._rows:
            self._resize()  # the sentence wraps at the new width

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(theme.scaled_px(620), self.height())

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        font = _font(self, 13)
        painter.setFont(font)
        if not self._rows:
            painter.setPen(_color(theme.TEXT_MUTED))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter | Qt.TextFlag.TextWordWrap,
                             self._empty_text())
            painter.end()
            return
        row_h = theme.scaled_px(self.ROW)
        text_w = min(theme.scaled_px(260), int(self.width() * 0.42))
        value_w = _value_width(self, [str(row["text"]) for row in self._rows], 118, 0.4)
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
            painter.setPen(_color(theme.TEXT_BODY))
            _draw_label(painter, self, QRectF(self.width() - value_w, top, value_w, row_h), Qt.AlignmentFlag.AlignRight,
                        str(row["text"]), 12.5)
        painter.end()


class _Note(QLabel):
    """A card's side note: one line that gives way to the heading, ends in "…" and then has the full text as tooltip."""

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        hint = super().minimumSizeHint()
        hint.setWidth(min(hint.width(), theme.scaled_px(40)))
        return hint

    def paintEvent(self, event) -> None:  # noqa: N802
        rect = self.contentsRect()
        text = self.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideRight, rect.width())
        painter = QPainter(self)
        self.style().drawItemText(painter, rect, int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
                                  self.palette(), self.isEnabled(), text, self.foregroundRole())
        painter.end()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self.setToolTip(self.text() if self.sizeHint().width() > self.width() else "")


def stacked_minimum(widget: QWidget, hint: QSize, *pairs: QBoxLayout) -> QSize:
    """``hint`` with the width ``widget`` needs once its card ``pairs`` stand one under another.

    Side by side the cards need about twice that. Reported as the widget's minimum, it kept the page wider than a
    window that had just been made narrower (snapped to a screen edge): the cards never got narrow enough to stack,
    and the page has no horizontal scrollbar, so its right part could not be reached.
    """
    def width_of(layout: QLayout) -> int:
        widths = [0]
        for index in range(layout.count()):
            item = layout.itemAt(index)
            if item.layout() in pairs:
                widths.append(width_of(item.layout()))
            elif not item.isEmpty():
                widths.append(item.minimumSize().width())
        return max(widths)

    layout = widget.layout()
    margins = layout.contentsMargins()
    return QSize(width_of(layout) + margins.left() + margins.right(), hint.height())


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
    heading.setWordWrap(not title)  # set later from an item's name, which can be long
    head.addWidget(heading, 1)
    side = _Note(note)
    side.setObjectName("helperText")
    head.addWidget(side, 0, Qt.AlignmentFlag.AlignVCenter)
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
        self._gives: dict[str, Any] | None = None
        self._chosen = ROOM_LENS  # the player's pick; shown whenever its data exists
        self._lens = ROOM_LENS  # the lens on screen
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(theme.SPACE_MD)
        self._top = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self._top.setSpacing(theme.SPACE_MD)
        radar_card, radar_layout, _h, self._radar_note = _card("Build profile", "")
        self.radar_card = radar_card
        self.radar = RadarChart()
        radar_layout.addWidget(self.radar)
        self.radar_legend = _caption()
        radar_layout.addWidget(self.radar_legend)
        ring_card, ring_layout, self.ring_heading, _n2 = _card("Room by slot", "pick a slot")
        self.lens_switch = SegmentedControl(list(LENSES))
        self.lens_switch.setAccessibleName("Ring shows")
        self.lens_switch.set_current_value(self._lens)
        self.lens_switch.changed.connect(self.set_lens)
        self.ring = RoomRing()
        self.ring.picked.connect(self._show_slot)
        ring_layout.addWidget(self.ring)
        self.ring_caption = _caption()
        ring_layout.addWidget(self.ring_caption)
        self._top.addWidget(radar_card, 1)
        self._top.addWidget(ring_card, 1)
        # Above both cards: inside the ring card the switch would set the narrowest width the cards can stack at.
        lens_row = QHBoxLayout()
        lens_row.setContentsMargins(0, 0, 0, 0)
        lens_row.addStretch(1)
        lens_row.addWidget(self.lens_switch)
        root.addLayout(lens_row)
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
        """The finished slot check (the "Room to improve" lens), or None."""
        self._model = model
        self._render()

    def set_gives(self, gives: dict[str, Any] | None) -> None:
        """What each equipped item gives now, from the last analysis (the "What it gives" lens), or None."""
        self._gives = gives
        self._render()

    def model(self) -> dict[str, Any] | None:
        return self._model

    def gives(self) -> dict[str, Any] | None:
        return self._gives

    def has_data(self) -> bool:
        return bool(self._model or self._gives)

    def lens(self) -> str:
        return self._lens

    def set_lens(self, lens: str) -> None:
        if lens in dict(LENSES):
            self._chosen = lens
        self._render()

    def _render(self) -> None:
        available = {ROOM_LENS: bool(self._model), GIVES_LENS: bool(self._gives)}
        for button in self.lens_switch.buttons():
            button.setEnabled(available[str(button.property("value"))])
        self._lens = self._chosen if available[self._chosen] else next(
            (lens for lens, _label in LENSES if available[lens]), self._chosen)
        self.lens_switch.set_current_value(self._lens)
        self.lens_switch.setVisible(all(available.values()))
        self.radar_card.setVisible(available[ROOM_LENS])  # the profile comes from the slot check only
        keep = self.ring.selected()
        if self._lens == GIVES_LENS and self._gives:
            gives = self._gives
            self.ring_heading.setText("What it gives")
            self.ring.setAccessibleName("What your items give")
            self.ring.own_words = True
            self.ring_caption.setText(f"{gives['summary']} {gives['caption']}")
            slots = {seg["slot"] for seg in gives["segments"]}
            self.ring.set_segments(gives["segments"], keep if keep in slots else gives["selected"], gives["summary"])
        elif self._model:
            model = self._model
            self.ring_heading.setText("Room by slot")
            self.ring.setAccessibleName("Room by slot")
            self.ring.own_words = False
            self.ring_caption.setText(model["ring_caption"])
            self.ring.set_segments(model["segments"], keep if keep in model["slots"] else model["selected"],
                                   model["ring_summary"])
        else:
            self.ring.set_segments([])
            return
        self._show_slot(self.ring.selected())

    def pick(self, slot: str) -> None:
        self.ring.set_selected(slot)

    def _show_slot(self, slot: str) -> None:
        if self._lens == GIVES_LENS and self._gives:
            self._show_gives(slot)
            return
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

    def _show_gives(self, slot: str) -> None:
        """The picked item: what its mods give, every stat tested alone in its slot, and the slot's profile."""
        detail = self._gives["slots"].get(slot) if self._gives else None
        label = next((seg["label"] for seg in (self._gives or {}).get("segments", []) if seg["slot"] == slot), slot)
        view = (self._model or {}).get("slots", {}).get(slot)
        if view:
            self.radar.set_axes(view["axes"], view["radar_summary"])
            self._radar_note.setText(view["label"])
            self.radar_legend.setText((self._model or {}).get("radar_caption", ""))
        else:
            words = f"The slot check has not measured {label} yet."
            self.radar.set_axes([], words, empty=words)
            self._radar_note.setText("")
            self.radar_legend.setText("")
        if detail is None:
            self.stats_heading.setText(f"{label} · not measured")
            self.stats.set_rows([], None, empty="The analysis did not measure this item.")
            self.now_label.setText("")
        else:
            base = f" · {detail['base']}" if detail["base"] else ""
            self.stats_heading.setText(f"{label} · {detail['item_name']}{base}")
            self.stats.set_rows(detail["rows"], None, f"{label}.", empty=detail["empty"])
            self.now_label.setText(detail["gives_text"])
        self.search_button.setAccessibleName(f"Search {label}")

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return stacked_minimum(self, super().minimumSizeHint(), self._top)

    def resizeEvent(self, event) -> None:  # noqa: N802
        direction = QBoxLayout.Direction.TopToBottom if self.width() < theme.scaled_px(STACK_BELOW) else (
            QBoxLayout.Direction.LeftToRight)
        if self._top.direction() != direction:
            self._top.setDirection(direction)
            self.updateGeometry()  # stacked cards need twice the height: tell the page's layout
        super().resizeEvent(event)



class SlotCards(QWidget):
    """The open slot's two cards (Build page E2): what its item gives now, and what a better one adds.

    "What it gives now" comes from the last analysis, "What a better one adds" from the slot check; a card without
    data is hidden, and the whole row is hidden when neither has any.
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("slotCards")
        self._row = QBoxLayout(QBoxLayout.Direction.LeftToRight, self)
        self._row.setContentsMargins(0, 0, 0, 0)
        self._row.setSpacing(theme.SPACE_MD)
        self.gives_card, gives, self.gives_heading, _n = _card("What it gives now", "each stat tested alone")
        self.gives_text = _caption()
        self.gives_text.setObjectName("bodyText")
        gives.addWidget(self.gives_text)
        gives.addSpacing(4)
        self.stats = StatChart()
        self.stats.setAccessibleName("Measured stats of this item")
        gives.addWidget(self.stats)
        self.stats_empty = _caption()  # wraps: the chart paints its empty line on one row and a half card clips it
        gives.addWidget(self.stats_empty)
        gives.addStretch(1)
        self.adds_card, adds, _h, self.adds_note = _card("What a better one adds", "")
        self.radar = RadarChart()
        adds.addWidget(self.radar)
        self.radar_legend = _caption()
        adds.addWidget(self.radar_legend)
        adds.addStretch(1)
        self._row.addWidget(self.gives_card, 1)
        self._row.addWidget(self.adds_card, 1)
        self.set_slot(None, None)

    def set_slot(self, detail: dict[str, Any] | None, view: dict[str, Any] | None, radar_caption: str = "") -> None:
        """``detail``: `analysis.build_slots.slot_detail`; ``view``: the slot's entry in the slot check's chart model."""
        self.gives_card.setVisible(detail is not None)
        if detail is not None:
            self.gives_text.setText(detail["gives_text"])
            self.stats.set_rows(detail["rows"], None, f"{detail['label']}.", empty=detail["empty"])
            self.stats.setVisible(bool(detail["rows"]))
            self.stats_empty.setText(detail["empty"])
            self.stats_empty.setVisible(not detail["rows"])
        self.adds_card.setVisible(bool(view))
        if view:
            line = view.get("stat_line") or ""
            self.radar.set_axes(view["axes"], view["radar_summary"])
            self.adds_note.setText(f"with {line}" if line else "")
            self.radar_legend.setText(
                (f"Solid: your build now. Dashed: {view['label']} holding “{line}” instead of your item. "
                 if line else "Solid: your build now. ") + radar_caption)
        self.setVisible(detail is not None or bool(view))

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return stacked_minimum(self, super().minimumSizeHint(), self._row)

    def resizeEvent(self, event) -> None:  # noqa: N802
        direction = QBoxLayout.Direction.TopToBottom if self.width() < theme.scaled_px(STACK_BELOW) else (
            QBoxLayout.Direction.LeftToRight)
        if self._row.direction() != direction:
            self._row.setDirection(direction)
            self.updateGeometry()
        super().resizeEvent(event)
