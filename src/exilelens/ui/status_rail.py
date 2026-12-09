"""The Status Rail: global status, navigation, community links and version.

Replaces the header bar, the left sidebar and the version footer with one fixed rail.
Full width is :data:`theme.RAIL_WIDTH` (232px at 100% text size, scaled with the text size up
to 1.5x); below :data:`theme.COMPACT_BREAKPOINT` it narrows to :data:`theme.COMPACT_RAIL_WIDTH` (136px), a rail that keeps the
feature names and maturity badges readable (see ``set_compact``). The text/icon axis is x = 24 for the status block, navigation, community links and
version (rail padding 12 + item border/padding 12), and is checked by the QA harness.
"""

from __future__ import annotations

from typing import Callable, Sequence

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QFont, QFontInfo, QFontMetrics, QIcon
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from exilelens.ui import theme
from exilelens.ui.components import ElidedLabel, ExperimentalBadge, StatusDot
from exilelens.ui.dashboard_widgets import set_property
from exilelens.ui.status_model import AppStatus, derive_status
from exilelens.ui.ui_icons import apply_button_icon, outline_icon

#: (page id, visible label, outline icon for the compact rail)
NavItem = tuple[str, str, str]

_LINK_SPECS = (
    ("support", "Support ExileLens", "patreon",
     "Open Settings to link Patreon or support ExileLens."),
    ("discord", "Discord", "discord",
     "Join the ExileLens Discord for questions, feedback and community help."),
    ("issues", "Report an issue", "github",
     "Open the ExileLens issue tracker on GitHub to report a bug."),
)


class _NavButton(QPushButton):
    """Navigation entry: its name in both rails (a smaller shared size in the compact one), optional count."""

    def __init__(self, page_id: str, label: str, icon_name: str, parent: QWidget | None = None) -> None:
        super().__init__(label, parent)
        self.page_id = page_id
        self._label = label
        self._icon_name = icon_name
        self.setObjectName("railNav")
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setAccessibleName(label)
        self.setFixedHeight(theme.row_px(38))
        self._count_label = QLabel("", self)
        self._count_label.setObjectName("railNavCount")
        self._count_label.hide()
        self._compact = False
        self._count = 0
        self._note = ""
        self._experimental = ExperimentalBadge(self) if page_id in {"build_analysis", "upgrades", "filters"} else None
        if self._experimental:
            self.setAccessibleDescription("Experimental feature")

    def label(self) -> str:
        return self._label

    def set_note(self, note: str) -> None:
        """A one-dot hint for the compact rail (the wide rail says it in its footer): "Update available" on Settings."""
        self._note = note
        self.setToolTip(f"{self._label} · {note}" if (note and self._compact) else (self._label if self._compact else ""))
        self._sync_count()

    def set_count(self, count: int) -> None:
        self._count = max(0, int(count))
        self.setAccessibleDescription(f"{self._count} items need attention" if self._count else "")
        self._sync_count()

    def set_compact(self, compact: bool) -> None:
        self._compact = compact
        if compact:
            # Names, not icons (owner decision 2026-12-09): every entry reads the same as in the wide rail, only the
            # "Experimental" tag moves under the name. The tooltip repeats the name for elided text at large sizes.
            self.setIcon(QIcon())
            self.setText(self._label)
            self.setToolTip(f"{self._label} · {self._note}" if self._note else self._label)
            # Name and the "Experimental" tag stacked tightly: at 150% text a 560px-tall window must still hold
            # every entry (taller entries overflowed the rail and were drawn over each other).
            self._compact_size = (theme.COMPACT_RAIL_WIDTH - 20, 44 if self._experimental else 38)
            self._compact_base = (f"text-align:left; padding:0 4px {theme.scaled_px(14)}px 10px;" if self._experimental
                                  else "text-align:left; padding-left:10px;")
            self.apply_compact_font(0)
        else:
            self.setIcon(QIcon())
            self.setText(self._label)
            self.setToolTip("")
            self.setMinimumWidth(0)
            self.setMaximumWidth(16777215)
            self.setFixedHeight(theme.row_px(38))
            # Same text size as Overview/Settings: the muted "Experimental" tag already sets these apart, and a
            # smaller name made them look disabled (most visibly with 125% Windows text).
            self.setStyleSheet("text-align:left; padding-left:10px;" if self._experimental else "")
        self._sync_count()
        self._place_count()
        self._place_experimental()

    def _compact_text_width(self) -> int:
        return (theme.COMPACT_RAIL_WIDTH - 20) - 28  # 3px accent border + 10px padding left, 2px + 9px right, slack

    def compact_fit_px(self) -> int:
        """The font size at which this name fits the fixed 136px rail, down to 80% of the normal size."""
        self.setStyleSheet(self._compact_base)
        self.ensurePolished()
        size = QFontInfo(self.font()).pixelSize()
        font = QFont(self.font())
        font.setWeight(QFont.Weight.DemiBold)  # the current page's entry is semibold: fit the widest state
        fitted = size
        while fitted > size * 0.8 and QFontMetrics(font).horizontalAdvance(self._label) > self._compact_text_width():
            fitted -= 1
            font.setPixelSize(fitted)
        return fitted

    def apply_compact_font(self, px: int) -> None:
        """One size for every compact entry (the rail picks the smallest that fits all); a name that still does not
        fit is cut with "…", and the tooltip keeps it whole."""
        self.setStyleSheet(f"{self._compact_base} font-size:{px}px;" if px else self._compact_base)
        self.ensurePolished()
        font = QFont(self.font())
        font.setWeight(QFont.Weight.DemiBold)
        metrics = QFontMetrics(font)
        self.setText(metrics.elidedText(self._label, Qt.TextElideMode.ElideRight, self._compact_text_width()))
        # Height from the name's own line, not the text-scaled nav token: at 150% text the token made every entry
        # 55-66px tall and the rail no longer fit a 560px window.
        width, base_height = self._compact_size
        if self._experimental:
            self._experimental.adjustSize()
            tag = self._experimental.height()
            height = max(base_height, metrics.height() + tag + 4)
        else:
            height = max(38, metrics.height() + 16)
        self._compact_size = (width, height)
        # A style sheet repolish rewrites min/max sizes, so the size is fixed after it.
        self.setFixedSize(*self._compact_size)
        self._place_experimental()

    def _place_experimental(self) -> None:
        if getattr(self, "_experimental", None):
            self._experimental.adjustSize()
            if self._compact:
                self._experimental.move(10, self.height() - self._experimental.height() - 5)
            else:
                self._experimental.move(self.width() - self._experimental.width() - 7,
                                        (self.height() - self._experimental.height()) // 2)

    def _sync_count(self) -> None:
        note = bool(self._note) and self._compact
        if self._count <= 0 and not note:
            self._count_label.hide()
            return
        if self._compact:
            self._count_label.setText("")
            self._count_label.setFixedSize(12, 12)
            color = theme.WARN if self._count > 0 else theme.ACCENT
            self._count_label.setStyleSheet(
                f"background:{color}; border-radius:6px; border:2px solid {theme.RAIL_BG};"
            )
        else:
            self._count_label.setStyleSheet("")
            self._count_label.setText(str(self._count))
            self._count_label.adjustSize()
        self._count_label.show()
        self._place_count()

        self._place_experimental()

    def _place_count(self) -> None:
        if self._count_label.isHidden():
            return
        if self._compact:
            self._count_label.move(self.width() - 16, 2)
        else:
            self._count_label.adjustSize()
            self._count_label.move(self.width() - self._count_label.width() - 12, (self.height() - self._count_label.height()) // 2)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._place_count()
        self._place_experimental()


#: Shorter words for the compact rail (100px of text): "Needs attenti…" and "No build sele…" hid the very thing to fix.
_COMPACT_WORDS = {"Needs attention": "Attention", "Setup needed": "Setup", "No build selected": "No build"}


class _StatusBlock(QPushButton):
    """Three lines: dot + status word, build name, PoB connection. Click goes to Overview."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("railStatus")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self._dot = StatusDot("neutral")
        self._word = ElidedLabel("")
        self._word.setObjectName("railStatusWord")
        self._word.set_elide_mode(Qt.TextElideMode.ElideRight)  # "Not conne…" in the compact rail at 150% text
        self._build = ElidedLabel("")
        self._build.setObjectName("railBuildName")
        self._build.set_elide_mode(Qt.TextElideMode.ElideRight)
        self._pob = ElidedLabel("")
        self._pob.setObjectName("railPobLine")
        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(4)
        top.addWidget(self._dot, 0, Qt.AlignmentFlag.AlignVCenter)
        top.addWidget(self._word, 1, Qt.AlignmentFlag.AlignVCenter)
        self._top_row = top
        self._column = QVBoxLayout(self)
        self._column.setContentsMargins(10, 8, 10, 10)
        self._column.setSpacing(5)
        self._column.addLayout(top)
        self._column.addWidget(self._build)
        self._column.addWidget(self._pob)
        for child in (self._dot, self._word, self._build, self._pob):
            child.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._compact = False
        self._tone = "neutral"
        self._status: AppStatus | None = None

    def sizeHint(self) -> QSize:  # noqa: N802 - a QPushButton ignores its child layout's size
        hint = self.layout().sizeHint()
        return QSize(max(hint.width(), 0), hint.height() + 4)

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        hint = self.layout().minimumSize()
        return QSize(hint.width(), hint.height() + 4)

    def apply(self, status: AppStatus) -> None:
        self._status = status
        self._tone = status.tone
        self._dot.set_status(status.tone)
        self._word.set_full_text(self._short(status.label))
        color = theme.STATUS_COLORS.get(status.tone, theme.NEUTRAL)
        if status.tone == "neutral":
            color = theme.TEXT_BODY
        self._word.setStyleSheet(f"color:{color};")
        self._build.set_full_text(self._short(status.build_name))
        self._pob.set_full_text(status.pob_line)
        description = f"{status.label}. {status.build_name}. {status.pob_line}"
        self.setAccessibleName(description)
        self.setToolTip(description if self._compact else "")

    def set_compact(self, compact: bool) -> None:
        self._compact = compact
        # The compact rail keeps the status word and the build name (owner decision 2026-12-09: text, not a lone
        # dot); the PoB line is the one that goes, its state is already in the word.
        self._pob.setVisible(not compact)
        if compact:
            self._column.setContentsMargins(10, 8, 6, 8)
            self.setFixedWidth(theme.COMPACT_RAIL_WIDTH - 20)
            self.setMinimumHeight(0)
            self.setMaximumHeight(16777215)
        else:
            self._column.setContentsMargins(10, 8, 10, 10)
            self.setMinimumSize(0, 0)
            self.setMaximumSize(16777215, 16777215)
        self._dot.set_dot_size(theme.STATUS_DOT_SIZE)
        if self._status is not None:
            self.apply(self._status)
        self.setToolTip(self.accessibleName() if compact else "")

    def _short(self, text: str) -> str:
        return _COMPACT_WORDS.get(text, text) if self._compact else text


class _VersionText(QPushButton):
    """The installed version. Plain text until packaged notes exist; then a quiet button that opens them.

    Always a button with the same metrics, so the text sits on the rail's x = 24 axis either way. Hover lightens the
    text, adds a faint fill and underlines it; keyboard focus uses the shared focus ring.
    """

    def __init__(self, text: str, parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setObjectName("railVersion")
        self.setFlat(True)
        self._interactive = False
        self.set_interactive(False)

    def is_interactive(self) -> bool:
        return self._interactive

    def set_interactive(self, interactive: bool, tooltip: str = "") -> None:
        self._interactive = interactive
        set_property(self, "interactive", interactive)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, not interactive)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus if interactive else Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor if interactive else Qt.CursorShape.ArrowCursor)
        self.setToolTip(tooltip if interactive else "")
        self.setAccessibleName(tooltip if interactive else self.text())
        self._underline(False)

    def _underline(self, on: bool) -> None:
        font = self.font()
        if font.underline() != on:
            font.setUnderline(on)
            self.setFont(font)

    def enterEvent(self, event) -> None:  # noqa: N802
        if self._interactive:
            self._underline(True)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._underline(False)
        super().leaveEvent(event)


class StatusRail(QWidget):
    navigate_requested = Signal(str)
    update_action_requested = Signal()
    whats_new_requested = Signal()

    def __init__(
        self,
        controller,
        settings,
        nav_groups: Sequence[Sequence[NavItem]],
        *,
        open_support: Callable[[], None],
        open_discord: Callable[[], None],
        open_issues: Callable[[], None],
        version_text: str,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.controller = controller
        self.settings = settings
        self.setObjectName("statusRail")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFixedWidth(theme.RAIL_WIDTH)
        self._compact = False
        self._status: AppStatus | None = None

        column = QVBoxLayout(self)
        column.setContentsMargins(12, 12, 12, 14)
        column.setSpacing(0)

        self._status_block = _StatusBlock()
        self._status_block.clicked.connect(lambda: self.navigate_requested.emit("overview"))
        column.addWidget(self._status_block, 0, Qt.AlignmentFlag.AlignTop)
        column.addSpacing(8)
        self._top_divider = self._divider()
        column.addWidget(self._top_divider)
        column.addSpacing(8)

        # No QButtonGroup: Qt treats a group of checkable buttons as one tab stop, so keyboard users could not
        # Tab to each destination. set_current() keeps exactly one button checked instead.
        self._nav_buttons: dict[str, _NavButton] = {}
        nav = QVBoxLayout()
        nav.setContentsMargins(0, 0, 0, 0)
        nav.setSpacing(2)
        self._nav_layout = nav
        for index, items in enumerate(nav_groups):
            if index:
                nav.addSpacing(10)
            for page_id, label, icon_name in items:
                button = _NavButton(page_id, label, icon_name)
                button.clicked.connect(lambda _checked=False, pid=page_id: self.navigate_requested.emit(pid))
                self._nav_buttons[page_id] = button
                nav.addWidget(button)
        column.addLayout(nav)
        column.addStretch(1)

        column.addWidget(self._divider())
        column.addSpacing(8)
        self._links: dict[str, QPushButton] = {}
        handlers = {"support": open_support, "discord": open_discord, "issues": open_issues}
        links = QVBoxLayout()
        links.setContentsMargins(0, 0, 0, 0)
        links.setSpacing(1)
        ui_scale = float(getattr(settings, "ui_scale", 1.0) or 1.0)
        self._link_separator = QFrame()
        self._link_separator.setObjectName("railDivider")
        self._link_separator.setFixedHeight(1)
        for key, label, icon_name, tooltip in _LINK_SPECS:
            button = QPushButton(label)
            button.setObjectName("railSupport" if key == "support" else "railLink")
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setFocusPolicy(Qt.FocusPolicy.TabFocus)
            button.setFixedHeight(theme.row_px(40 if key == "support" else 36))
            button.setToolTip(tooltip)
            button.setAccessibleName(label)
            apply_button_icon(button, icon_name, ui_scale=1.0)
            button.setIconSize(QSize(16, 16))
            button.clicked.connect(lambda _checked=False, fn=handlers[key]: fn())
            self._links[key] = button
            links.addWidget(button)
            if key == "support":
                links.addSpacing(5)
                links.addWidget(self._link_separator)
                links.addSpacing(5)
        column.addLayout(links)

        version_row = QVBoxLayout()  # the update action sits under the version so neither ever clips
        version_row.setContentsMargins(8, 10, 0, 0)   # the version button's 4px border + padding puts its text back on x = 24
        version_row.setSpacing(2)
        self._version = _VersionText(version_text)
        self._version.clicked.connect(self.whats_new_requested.emit)
        self._update_button = QPushButton("")
        self._update_button.setObjectName("railUpdate")
        self._update_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self._update_button.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self._update_button.clicked.connect(self.update_action_requested.emit)
        self._update_button.hide()
        version_row.addWidget(self._version, 0, Qt.AlignmentFlag.AlignLeft)
        version_row.addWidget(self._update_button, 0, Qt.AlignmentFlag.AlignLeft)
        self._version_row_widget = QWidget()
        self._version_row_widget.setLayout(version_row)
        column.addWidget(self._version_row_widget)

        for name in ("engine_ready", "build_changed", "baseline_state_changed", "value_profile_changed"):
            signal = getattr(controller, name, None)
            if signal is not None:
                signal.connect(lambda *_args: self.refresh())
        failed = getattr(controller, "engine_failed", None)
        if failed is not None:
            failed.connect(lambda *_args: self.refresh())
        status_changed = getattr(controller, "active_build_status_changed", None)
        if status_changed is not None:
            status_changed.connect(lambda *_args: self.refresh())
        hotkey = getattr(controller, "price_check_hotkey", None)
        if hotkey is not None and hasattr(hotkey, "diagnostics_changed"):
            hotkey.diagnostics_changed.connect(self.refresh)
        self.set_compact(False)
        self.refresh()

    # --- structure --------------------------------------------------------------

    @staticmethod
    def _divider() -> QFrame:
        line = QFrame()
        line.setObjectName("railDivider")
        line.setFixedHeight(1)
        return line

    def nav_buttons(self) -> dict[str, QPushButton]:
        return dict(self._nav_buttons)

    def link_buttons(self) -> dict[str, QPushButton]:
        return dict(self._links)

    def status_button(self) -> QPushButton:
        return self._status_block

    def status(self) -> AppStatus | None:
        return self._status

    def is_compact(self) -> bool:
        return self._compact

    def set_current(self, page_id: str) -> None:
        for key, button in self._nav_buttons.items():
            button.setChecked(key == page_id)

    def set_page_visible(self, page_id: str, visible: bool) -> None:
        button = self._nav_buttons.get(page_id)
        if button is not None:
            button.setVisible(visible)

    # --- state ------------------------------------------------------------------

    def refresh(self) -> None:
        status = derive_status(self.controller, self.settings)
        self._status = status
        self._status_block.apply(status)
        diag = self._nav_buttons.get("diagnostics")
        if diag is not None:
            diag.set_count(status.attention_count)

    def version_text(self) -> str:
        return self._version.text()

    def version_button(self) -> QPushButton:
        return self._version

    def set_whats_new_available(self, version: str) -> None:
        """Make the version text open the local release notes (only when packaged notes exist for it)."""
        self._version.set_interactive(bool(version), f"What's new in {version}" if version else "")

    def update_text(self) -> str:
        """The actionable update link label shown beside the version, or ''."""
        return self._update_button.text() if not self._update_button.isHidden() else ""

    def set_update_state(self, text: str) -> None:
        """``text`` is the actionable link label ("Update available", "Restart to update") or empty."""
        self._update_button.setText(text)
        self._update_button.setVisible(bool(text) and not self._compact)
        self._pending_update_text = text
        # The compact rail has no footer: a dot on Settings, where the update is, says it instead.
        settings_nav = self._nav_buttons.get("settings")
        if settings_nav is not None:
            settings_nav.set_note(text)

    # --- responsive -------------------------------------------------------------

    def set_compact(self, compact: bool) -> None:
        self._compact = compact
        # Retain readable feature names and maturity badges in the narrower rail.
        self.setFixedWidth(theme.COMPACT_RAIL_WIDTH if compact else theme.RAIL_WIDTH)
        layout = self.layout()
        if compact:
            layout.setContentsMargins(10, 10, 10, 12)
        else:
            layout.setContentsMargins(12, 12, 12, 14)
        self._status_block.set_compact(compact)
        for button in self._nav_buttons.values():
            button.set_compact(compact)
        if compact and self._nav_buttons:
            shared_px = min(button.compact_fit_px() for button in self._nav_buttons.values())
            for button in self._nav_buttons.values():
                button.apply_compact_font(shared_px)
        for key, button in self._links.items():
            label = next(spec[1] for spec in _LINK_SPECS if spec[0] == key)
            # Re-resolve the stylesheet first: QStyleSheetStyle rewrites min/max sizes on repolish, which would
            # otherwise undo the fixed sizes set below.
            set_property(button, "compact", compact)
            if compact:
                button.setText("")
                button.setFixedSize(44, 40 if key == "support" else 36)  # icon only: no text to scale
                button.setToolTip(label)
            else:
                button.setText(label)
                button.setMinimumWidth(0)
                button.setMaximumWidth(16777215)
                button.setFixedHeight(theme.row_px(40 if key == "support" else 36))
                button.setToolTip(next(spec[3] for spec in _LINK_SPECS if spec[0] == key))
        self._version_row_widget.setVisible(not compact)
        self._update_button.setVisible(bool(self._update_button.text()) and not compact)
        if self._status is not None:
            self.refresh()
