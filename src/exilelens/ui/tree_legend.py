"""Compact Tree Coach legend. Colors come from centralized heatmap bands."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QHBoxLayout, QLabel, QWidget

from exilelens.tree.heatmap import BAND_FILL_HEX, BAND_LABEL
from exilelens.tree.models import HeatmapBand


class _Swatch(QWidget):
    def __init__(self, color: str, kind: str = "dot", parent=None) -> None:
        super().__init__(parent)
        self._color = QColor(color)
        self._kind = kind
        self.setFixedSize(14, 14)

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setBrush(self._color)
        painter.setPen(QColor("#1a1814"))
        if self._kind == "star":
            painter.drawEllipse(1, 1, 12, 12)
            painter.setPen(QColor("#ffd27a"))
            painter.drawEllipse(3, 3, 8, 8)
        elif self._kind == "diamond":
            from PySide6.QtCore import QPoint
            from PySide6.QtGui import QPolygon

            painter.setBrush(QColor("#7dcf7d"))
            painter.drawPolygon(QPolygon([QPoint(7, 1), QPoint(13, 7), QPoint(7, 13), QPoint(1, 7)]))
        elif self._kind == "alloc":
            painter.setBrush(QColor("#e8dcc4"))
            painter.setPen(QColor("#f6edd4"))
            painter.drawEllipse(1, 1, 12, 12)
        elif self._kind == "weapon_set":
            from PySide6.QtGui import QPen

            painter.setBrush(QColor("#e8dcc4"))
            painter.setPen(QPen(QColor("#dba748"), 2.0))
            painter.drawEllipse(2, 2, 10, 10)
        else:
            painter.drawEllipse(1, 1, 12, 12)


class TreeLegendWidget(QWidget):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        row = QHBoxLayout(self)
        row.setContentsMargins(4, 2, 4, 2)
        row.setSpacing(10)
        order = [
            HeatmapBand.UNKNOWN,
            HeatmapBand.LOW,
            HeatmapBand.USEFUL,
            HeatmapBand.HIGH,
            HeatmapBand.EXCEPTIONAL,
        ]
        for band in order:
            row.addWidget(_Swatch(BAND_FILL_HEX[band]))
            label = QLabel(BAND_LABEL[band])
            label.setObjectName("compactNote")
            row.addWidget(label)
        row.addWidget(_Swatch("#e8dcc4", "alloc"))
        alloc = QLabel("Allocated")
        alloc.setObjectName("compactNote")
        row.addWidget(alloc)
        row.addWidget(_Swatch("#ffd27a", "star"))
        best = QLabel("Best Next Point")
        best.setObjectName("compactNote")
        row.addWidget(best)
        row.addWidget(_Swatch("#7dcf7d", "diamond"))
        brk = QLabel("Breakpoint")
        brk.setObjectName("compactNote")
        row.addWidget(brk)
        # Shown only when the build has passives taken with a weapon set's points (set_weapon_sets_visible).
        self._weapon_set_swatch = _Swatch("#e8dcc4", "weapon_set")
        self._weapon_set_label = QLabel("Weapon set passive (I / II / III)")
        self._weapon_set_label.setObjectName("compactNote")
        row.addWidget(self._weapon_set_swatch)
        row.addWidget(self._weapon_set_label)
        self.set_weapon_sets_visible(False)
        row.addStretch(1)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, False)

    def set_weapon_sets_visible(self, visible: bool) -> None:
        self._weapon_set_swatch.setVisible(bool(visible))
        self._weapon_set_label.setVisible(bool(visible))
