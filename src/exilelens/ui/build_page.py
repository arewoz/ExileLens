"""Build page (E1): Analyze Build and Upgrades on one page, as two tabs.

Summary is the Analyze Build page and Slots & upgrades is the Upgrades page, each kept whole: this page owns the title,
the tabs and which tab shows. Each page keeps its own subtitle and actions (the Analyze button; the search mode and
league), shown under the tabs. Later stages move content between the two tabs; this one only puts them together.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QFont, QFontMetrics
from PySide6.QtWidgets import QButtonGroup, QHBoxLayout, QPushButton, QStackedWidget, QVBoxLayout, QWidget

from exilelens.ui import theme
from exilelens.ui.dashboard_widgets import PageHeader

SUMMARY = "summary"
SLOTS = "slots"
TABS = ((SUMMARY, "Summary"), (SLOTS, "Slots & upgrades"))


class PageTabs(QWidget):
    """A row of page tabs: one is current, marked by weight and an underline (never by colour alone)."""

    changed = Signal(str)

    def __init__(self, tabs: tuple[tuple[str, str], ...], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("pageTabs")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._row = QHBoxLayout(self)
        self._row.setSpacing(24)
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self._buttons: dict[str, QPushButton] = {}
        for key, label in tabs:
            button = QPushButton(label.replace("&", "&&"))  # a single & would be read as a mnemonic
            button.setObjectName("pageTab")
            button.setCheckable(True)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setAccessibleName(f"{label} tab")
            button.clicked.connect(lambda _checked=False, k=key: self._on_clicked(k))
            self._group.addButton(button)
            self._buttons[key] = button
            self._row.addWidget(button)
        self._row.addStretch(1)
        self.set_compact(False)

    def set_compact(self, compact: bool) -> None:
        gutter = theme.PAGE_GUTTER_COMPACT if compact else theme.PAGE_GUTTER
        self._row.setContentsMargins(gutter, 0, gutter + theme.SCROLLBAR_WIDTH, 0)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        # The current tab is bold, but a button asks for the width of its regular weight: "Slots & upgrades" lost
        # the edge of its last letter.
        for button in self._buttons.values():
            button.ensurePolished()
            font = QFont(button.font())
            font.setWeight(QFont.Weight.DemiBold)
            text = button.text()
            extra = QFontMetrics(font).horizontalAdvance(text) - QFontMetrics(button.font()).horizontalAdvance(text)
            button.setMinimumWidth(button.sizeHint().width() + max(0, extra) + 2)

    def buttons(self) -> dict[str, QPushButton]:
        return dict(self._buttons)

    def current(self) -> str:
        return next((key for key, button in self._buttons.items() if button.isChecked()), "")

    def set_current(self, key: str) -> None:
        """Select without emitting."""
        for candidate, button in self._buttons.items():
            button.setChecked(candidate == key)

    def _on_clicked(self, key: str) -> None:
        self.changed.emit(key)

    def keyPressEvent(self, event) -> None:  # noqa: N802
        keys = list(self._buttons)
        step = {Qt.Key.Key_Left: -1, Qt.Key.Key_Right: 1}.get(Qt.Key(event.key()))
        if step is None or not keys:
            super().keyPressEvent(event)
            return
        index = (keys.index(self.current()) + step) % len(keys) if self.current() in keys else 0
        self._buttons[keys[index]].setFocus()
        self._on_clicked(keys[index])


class BuildPage(QWidget):
    """The Build page: a title, the Summary / Slots & upgrades tabs, and the two pages under them."""

    tab_changed = Signal(str)

    def __init__(self, summary: QWidget, slots: QWidget, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("buildPage")
        self.setAccessibleName("Build")
        self._summary = summary
        self._slots = slots
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.header = PageHeader("Build")
        self.header.setProperty("tabbed", True)  # the tabs below carry the hairline
        outer.addWidget(self.header)
        self.tabs = PageTabs(TABS)
        self.tabs.changed.connect(self.show_tab)
        outer.addWidget(self.tabs)
        self._stack = QStackedWidget()
        for page in (summary, slots):
            # The tabs say which page this is; each page keeps its own subtitle and actions under them.
            header = getattr(page, "header", None)
            if header is not None:
                header.title_label.setVisible(False)
            self._stack.addWidget(page)
        outer.addWidget(self._stack, 1)
        self.tabs.set_current(SUMMARY)
        requested = getattr(summary, "slot_requested", None)
        if requested is not None:
            requested.connect(self.open_slot)
            enable = getattr(summary, "enable_slot_links", None)
            if callable(enable):
                enable()

    def open_slot(self, slot_id: str = "") -> None:
        """E3: a Summary link: the Slots tab, at that slot's search when one is named, else at the slot list."""
        self.show_tab(SLOTS)
        opener = getattr(self._slots, "open_slot_id", None)
        if slot_id and callable(opener):
            opener(slot_id)
        elif callable(getattr(self._slots, "show_list", None)):
            self._slots.show_list()

    def current_tab(self) -> str:
        return SLOTS if self._stack.currentWidget() is self._slots else SUMMARY

    def tab_page(self, key: str) -> QWidget:
        return self._slots if key == SLOTS else self._summary

    def set_tab(self, key: str) -> bool:
        """Show a tab without refreshing it; True when the tab changed."""
        key = SLOTS if key == SLOTS else SUMMARY
        changed = key != self.current_tab()
        self.tabs.set_current(key)
        self._stack.setCurrentWidget(self.tab_page(key))
        return changed

    def show_tab(self, key: str) -> None:
        """The player picked a tab: show it and let it refresh."""
        if self.set_tab(key):
            if self.isVisible():
                self.on_page_shown()
            self.tab_changed.emit(self.current_tab())

    def on_page_shown(self) -> None:
        """The dashboard opened this page, or the player switched to a tab: let the visible page refresh."""
        hook = getattr(self._stack.currentWidget(), "on_page_shown", None)
        if callable(hook):
            hook()

    def set_compact(self, compact: bool) -> None:
        self.header.set_compact(compact)
        self.tabs.set_compact(compact)
        for page in (self._summary, self._slots):
            setter = getattr(page, "set_compact", None)
            if callable(setter):
                setter(compact)
