"""Upgrades page (UF-01): one trade search for one equipped slot, built from the player's own build.

Two views on one page. The slot list (equipped armour and jewellery first, weapons after, jewels on demand) and
the slot page: what the search asks for (neutral weight bars), what a replacement must keep, the stricter-minimum
switch, and the link to the official trade site. PoB runs the generator on the worker lane (the controller's
scheduler, below Item Check and Analyze Build); composing the search and the link is pure and runs here.

Nothing on this page contacts the trade site while market_policy.UPGRADE_LISTINGS_AUTHORIZED is False (the shipped
state): the player opens the link in their own browser.
"""

from __future__ import annotations

from typing import Any, Callable

from PySide6.QtCore import QRectF, QSize, Qt, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QPainter
from PySide6.QtWidgets import QApplication, QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout, QWidget

from exilelens.price_check.market_policy import upgrade_listings_offered
from exilelens.ui import theme
from exilelens.ui.components import SegmentedControl, StatusValue, make_button, make_link_button
from exilelens.ui.dashboard_widgets import (
    ChevronComboBox,
    ColumnPage,
    Notice,
    SettingsGroup,
    SettingsRow,
    ThemedSwitch,
    WrapLabel,
    set_property,
)
from exilelens.upgrade.search_intent import (
    DEFAULT_MARGIN_PCT,
    MARGIN_CHOICES,
    MODE_LABELS,
    MODES,
    next_smaller_search,
)
from exilelens.analysis.build_slots import gives_ring, slot_detail, slot_gives_words
from exilelens.ui.upgrades_charts import SlotCards, UpgradeCharts
from exilelens.upgrade.chart_model import chart_model
from exilelens.upgrade.learned_weights import refine
from exilelens.upgrade.service import (
    DEFAULT_MODE,
    compose_search,
    jewel_slot_rows,
    slot_label,
    upgrade_slot_rows,
)
from exilelens.upgrade.view import (
    BEAT_CURRENT_HELPER,
    auto_league_label,
    FIX_MINIMUM_HELPER,
    INGAME_BUTTON,
    INGAME_COPIED,
    INGAME_HELPER,
    LEAGUE_TOOLTIP,
    LISTINGS_BUTTON,
    LISTINGS_HELPER,
    MAP_INTRO,
    MARGIN_HELPER,
    MARGIN_LABEL,
    NO_LEAGUE_HINT,
    NO_LEAGUE_LABEL,
    REDUCED_MINIMUM_HELPER,
    OPENING_SORTED,
    SORT_HINT,
    best_elsewhere_text,
    copy_item_step,
    failure_state,
    intro_text,
    jewel_caption,
    listings_status_text,
    opened_search_text,
    map_status_text,
    minimum_text,
    misfit_text,
    pob_score_text,
    result_impact_text,
    session_empty_text,
    session_meta_text,
    session_watch_text,
    smaller_search_text,
    state_text,
    weight_value_text,
)

LIST, SLOT = "LIST", "SLOT"
IDLE, RUNNING, READY, FAILED, STALE = "IDLE", "RUNNING", "READY", "FAILED", "STALE"
_MAX_WEIGHT_ROWS = 12


class WeightBar(QWidget):
    """A neutral grey bar (owner decision 8): the share of the largest measured gain, never a colour judgement."""

    def __init__(self, share: float = 0.0, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._share = max(0.0, min(1.0, float(share)))
        self.setFixedHeight(6)
        self.setMinimumWidth(theme.scaled_px(96))
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

    def share(self) -> float:
        return self._share

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(theme.scaled_px(120), 6)

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)
        track = QRectF(0, 0, self.width(), self.height())
        painter.setBrush(QColor(255, 255, 255, 22))
        painter.drawRoundedRect(track, 3, 3)
        if self._share > 0:
            painter.setBrush(QColor(theme.TEXT_MUTED))
            painter.drawRoundedRect(QRectF(0, 0, max(3.0, self.width() * self._share), self.height()), 3, 3)
        painter.end()


class _WeightRow(QWidget):
    """One stat of the search: its trade text, a bar, and what PoB measured it adds alone ("+24% damage").

    Rows PoB could not measure alone (pseudo totals) show their search weight instead.
    """

    def __init__(self, row: dict[str, Any], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("settingsRow")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 8, 0, 8)
        layout.setSpacing(16)
        self.text = QLabel(str(row.get("text") or ""))
        self.text.setObjectName("bodyText")
        self.text.setWordWrap(True)
        self.bar = WeightBar(float(row.get("share") or 0.0))
        gain = str(row.get("gain_text") or "")
        # "#% increased Damage   +20% damage" read as the stat's roll; the arrow marks it as what the build gains.
        self.value = QLabel(f"→ {gain}" if gain else weight_value_text(float(row.get("weight") or 0.0)))
        self.value.setObjectName("measureValue")
        self.value.setFixedWidth(theme.scaled_px(150 if gain else 56))
        example = str(row.get("example") or "")
        if example:
            self.setToolTip(f"Measured in Path of Building with one stat alone: {example}")
        self.value.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        set_property(self.value, "tone", "muted")
        layout.addWidget(self.text, 1)
        layout.addWidget(self.bar, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(self.value, 0, Qt.AlignmentFlag.AlignVCenter)


def _clear(layout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        if widget is not None:
            widget.setParent(None)
            widget.deleteLater()


def _section(title: str, caption: str = "") -> tuple[QWidget, QVBoxLayout]:
    host = QWidget()
    layout = QVBoxLayout(host)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(0)
    heading = QLabel(title)
    heading.setObjectName("sectionHeading")
    layout.addWidget(heading)
    host.heading = heading  # type: ignore[attr-defined]
    note = QLabel(caption)
    note.setObjectName("helperText")
    note.setWordWrap(True)
    note.setVisible(bool(caption))
    layout.addWidget(note)
    host.caption = note  # type: ignore[attr-defined]
    layout.addSpacing(8)
    return host, layout


class UpgradesPage(ColumnPage):
    def __init__(self, controller: Any, *, navigate: Callable[[str], None] | None = None,
                 parent: QWidget | None = None) -> None:
        super().__init__("Upgrades", sticky_header=True, object_name="upgradesPage", parent=parent)
        self.controller = controller
        self._navigate = navigate
        self.set_max_width(808)
        self._view = LIST
        self._mode = DEFAULT_MODE
        self._beat_current = True
        self._margin = DEFAULT_MARGIN_PCT
        self._slot: dict[str, Any] | None = None
        self._state = IDLE
        self._pending_id: int | None = None
        self._measured: dict[str, Any] | None = None
        self._composed: dict[str, Any] | None = None
        self._failure: dict[str, Any] | None = None
        self._generation: int | None = None
        self._slot_rows: list[SettingsRow] = []
        self._jewel_rows: list[SettingsRow] = []
        self._jewels_open = False
        self._notice_key = ""
        self._max_weights: int | None = None
        # Layer D: weights refined from the listings Item Check judged in this search (None = Item Check aligned).
        self._learned: dict[str, Any] | None = None
        self._refine_candidate: dict[str, Any] | None = None
        # E2: what each equipped item gives now, from the last analysis of this build (slot id -> words).
        self._gives_words: dict[str, str] = {}

        # --- header: mode switch -------------------------------------------------------------
        self._mode_switch = SegmentedControl([(mode, MODE_LABELS[mode]) for mode in MODES])
        self._mode_switch.set_current_value(self._mode)
        self._mode_switch.setAccessibleName("Search mode")
        self._mode_switch.changed.connect(self._on_mode_changed)
        self.header.actions.addWidget(self._mode_switch)
        # The trade league the links open in: Auto-detect or one of the currently known leagues. Never a silent default.
        self._league_combo = ChevronComboBox()
        self._league_combo.setAccessibleName("Trade league")
        self._league_combo.setToolTip(LEAGUE_TOOLTIP)
        self._league_combo.currentIndexChanged.connect(self._on_league_changed)
        league_label = QLabel("League")  # "Auto-detect" alone did not say what it detects
        league_label.setObjectName("fieldLabel")
        league_host = QWidget()  # the label stays beside its list when the header stacks its controls
        league_row = QHBoxLayout(league_host)
        league_row.setContentsMargins(0, 0, 0, 0)
        league_row.setSpacing(self.header.actions.spacing())
        league_row.addWidget(league_label)
        league_row.addWidget(self._league_combo)
        self.header.actions.addWidget(league_host)
        self._header = self.header.subtitle_label
        self._header.setVisible(True)
        self._header.setWordWrap(True)
        self.column.setSpacing(theme.SECTION_GAP)

        self._intro = WrapLabel(self._intro_text())
        self._intro.setObjectName("bodyText")
        self._intro.setMaximumWidth(640)
        self.column.addWidget(self._intro)

        self._page_notice = Notice("", "plain")
        self._page_notice.setVisible(False)
        self.column.addWidget(self._page_notice)

        # --- list view: the slot map (UF-05) ------------------------------------------------------
        self._list_host = QWidget()
        list_layout = QVBoxLayout(self._list_host)
        list_layout.setContentsMargins(0, 0, 0, 0)
        list_layout.setSpacing(theme.SECTION_GAP)
        self._first_host, first_layout = _section("Where to look first", MAP_INTRO)
        self._map_status = QLabel("")
        self._map_status.setObjectName("bodyText")
        self._map_status.setWordWrap(True)
        first_layout.addWidget(self._map_status)
        first_layout.addSpacing(8)
        self._map_button = make_button("Compare slots", "secondary", compact=True)
        self._map_button.clicked.connect(self._on_map_button)
        first_layout.addLayout(self._button_line(self._map_button))
        first_layout.addSpacing(8)
        # Concept N2: the finished check as charts above the rows; the rows stay the full text version.
        self._charts = UpgradeCharts()
        self._charts.setVisible(False)
        self._charts.search_requested.connect(self._search_from_chart)
        first_layout.addWidget(self._charts)
        first_layout.addSpacing(theme.SPACE_MD)
        self._first_group = SettingsGroup()
        first_layout.addWidget(self._first_group)
        list_layout.addWidget(self._first_host)
        self._nothing_host, nothing_layout = _section("Nothing stands out")
        self._nothing_group = SettingsGroup()
        nothing_layout.addWidget(self._nothing_group)
        list_layout.addWidget(self._nothing_host)
        self._gear_host, gear_layout = _section("Equipped", "Armour and jewellery first. Pick a slot to build its search.")
        self._gear_group = SettingsGroup()
        gear_layout.addWidget(self._gear_group)
        list_layout.addWidget(self._gear_host)
        self._jewel_host, jewel_layout = _section("Jewels", "Socketed jewels are checked only when you ask.")
        self._jewel_toggle = make_button("Check jewels", "secondary", compact=True)
        self._jewel_toggle.clicked.connect(self._toggle_jewels)
        jewel_layout.addLayout(self._button_line(self._jewel_toggle))
        jewel_layout.addSpacing(8)
        self._jewel_first_group = SettingsGroup()
        self._jewel_first_group.setVisible(False)
        jewel_layout.addWidget(self._jewel_first_group)
        self._jewel_group = SettingsGroup()
        self._jewel_group.setVisible(False)
        jewel_layout.addWidget(self._jewel_group)
        self._jewel_empty = QLabel("No socketed jewels in this build.")
        self._jewel_empty.setObjectName("helperText")
        self._jewel_empty.setVisible(False)
        jewel_layout.addWidget(self._jewel_empty)
        list_layout.addWidget(self._jewel_host)
        self.column.addWidget(self._list_host)

        # --- slot view -----------------------------------------------------------------------
        self._slot_host = QWidget()
        slot_layout = QVBoxLayout(self._slot_host)
        slot_layout.setContentsMargins(0, 0, 0, 0)
        slot_layout.setSpacing(theme.SECTION_GAP)
        top = QVBoxLayout()
        top.setSpacing(4)
        self._back = make_link_button("All slots")
        self._back.clicked.connect(self.show_list)
        top.addLayout(self._button_line(self._back))
        self._slot_title = QLabel("")
        self._slot_title.setObjectName("focusHeadline")
        self._slot_title.setWordWrap(True)
        top.addWidget(self._slot_title)
        self._slot_status = StatusValue("", "neutral")
        top.addWidget(self._slot_status)
        # A running measurement had no way out but the small "All slots" link.
        self._cancel_btn = make_button("Cancel", "secondary", compact=True)
        self._cancel_btn.clicked.connect(self.cancel_search)
        self._cancel_btn.setVisible(False)
        top.addLayout(self._button_line(self._cancel_btn))
        slot_layout.addLayout(top)

        self._slot_notice = Notice("", "plain")
        self._slot_notice.setVisible(False)
        self._notice_button = make_button("", "secondary", compact=True)
        self._notice_button.clicked.connect(self._on_notice_action)
        self._slot_notice.add_action(self._notice_button)
        slot_layout.addWidget(self._slot_notice)

        # E2: the analysis of this slot's item and the slot check's profile, above the search.
        self._slot_cards = SlotCards()
        slot_layout.addWidget(self._slot_cards)

        # --- copied items for the active search (UF-02, boards D and E) ------------------------------
        self._session_host = QWidget()
        session_layout = QVBoxLayout(self._session_host)
        session_layout.setContentsMargins(0, 0, 0, 0)
        session_layout.setSpacing(8)
        self._session_heading = QLabel("Results")
        self._session_heading.setObjectName("sectionHeading")
        session_layout.addWidget(self._session_heading)
        self._session_meta = QLabel("")
        self._session_meta.setObjectName("helperText")
        self._session_meta.setWordWrap(True)
        session_layout.addWidget(self._session_meta)
        self._watch_status = StatusValue("", "neutral")
        self._watch_status.set_word_wrap(False)
        self._stop_watch = make_button("Stop watching", "secondary", compact=True)
        self._stop_watch.clicked.connect(self.stop_watching)
        watch_line = QHBoxLayout()
        watch_line.setContentsMargins(0, 0, 0, 0)
        watch_line.setSpacing(theme.SPACE_SM)
        watch_line.addWidget(self._watch_status, 0, Qt.AlignmentFlag.AlignVCenter)
        watch_line.addWidget(self._stop_watch, 0, Qt.AlignmentFlag.AlignVCenter)
        watch_line.addStretch(1)
        session_layout.addLayout(watch_line)
        self._session_notice = Notice("", "warn")
        self._session_notice_button = make_button("Check again", "secondary", compact=True)
        self._session_notice_button.clicked.connect(self._on_session_notice_action)
        self._session_notice.add_action(self._session_notice_button)
        self._session_notice.setVisible(False)
        session_layout.addWidget(self._session_notice)
        self._session_info = Notice("", "plain")
        self._session_info_button = make_button("", "secondary", compact=True)
        self._session_info_button.clicked.connect(self._on_session_info_action)
        self._session_info.add_action(self._session_info_button)
        self._session_info.setVisible(False)
        session_layout.addWidget(self._session_info)
        self._session_empty = QLabel("")
        self._session_empty.setObjectName("helperText")
        self._session_empty.setWordWrap(True)
        session_layout.addWidget(self._session_empty)
        self._session_groups = QVBoxLayout()
        self._session_groups.setContentsMargins(0, 0, 0, 0)
        self._session_groups.setSpacing(theme.SECTION_GAP)
        session_layout.addLayout(self._session_groups)
        self._session_host.setVisible(False)
        slot_layout.addWidget(self._session_host)
        self._session: dict[str, Any] | None = None
        self._result_rows: list[SettingsRow] = []
        self._info_action = ""

        self._results = QWidget()
        results = QVBoxLayout(self._results)
        results.setContentsMargins(0, 0, 0, 0)
        results.setSpacing(theme.SECTION_GAP)

        self._actions_host = QWidget()
        actions = QVBoxLayout(self._actions_host)
        actions.setContentsMargins(0, 0, 0, 0)
        actions.setSpacing(8)
        self._open_btn = make_button("Open on trade site", "primary")
        self._open_btn.clicked.connect(self.open_on_trade_site)
        self._copy_btn = make_button("Copy link", "secondary")
        self._copy_btn.clicked.connect(self.copy_link)
        self._ingame_btn = make_button(INGAME_BUTTON, "secondary")
        self._ingame_btn.setToolTip(INGAME_HELPER)
        self._ingame_btn.clicked.connect(self.copy_ingame_search)
        actions.addLayout(self._button_line(self._open_btn, self._copy_btn, self._ingame_btn))
        # "Find and check listings": ExileLens runs the search itself and Item Checks the best listings.
        self._fetch_btn = make_button(LISTINGS_BUTTON, "secondary")
        self._fetch_btn.clicked.connect(self.find_listings)
        self._fetch_status = StatusValue("", "neutral")
        self._fetch_status.setVisible(False)
        actions.addLayout(self._button_line(self._fetch_btn, self._fetch_status))
        self._fetch_helper = QLabel(LISTINGS_HELPER)
        self._fetch_helper.setObjectName("helperText")
        self._fetch_helper.setWordWrap(True)
        actions.addWidget(self._fetch_helper)
        # Both trade-request controls exist only while market_policy allows them. With the policy off (the shipped
        # state) the button is hidden and "Open on trade site" opens the plain link: this page sends nothing.
        listings_offered = upgrade_listings_offered()
        fetch_supported = listings_offered and callable(getattr(controller, "fetch_upgrade_listings", None))
        self._fetch_btn.setVisible(fetch_supported)
        self._fetch_helper.setVisible(fetch_supported)
        self._listing_run: dict[str, Any] = {}
        # "Open on trade site" sends the search first so the page keeps the Sum sort; the hint is for the plain link.
        self._sorted_open = listings_offered and callable(getattr(controller, "open_upgrade_search", None))
        self._opening: str | None = None
        self._sort_hint = Notice(SORT_HINT, "info")
        actions.addWidget(self._sort_hint)
        self._copied = QLabel("")
        self._copied.setObjectName("helperText")
        self._copied.setWordWrap(True)
        self._copied.setVisible(False)  # an empty label still takes a row of spacing
        actions.addWidget(self._copied)
        self._league_hint = Notice(NO_LEAGUE_HINT, "warn")
        self._league_hint.setVisible(False)
        actions.addWidget(self._league_hint)
        # "Too complex" fallback: the trade site's answer never reaches ExileLens, so the player steps down by hand.
        self._smaller_text = QLabel("")
        self._smaller_text.setObjectName("helperText")
        self._smaller_text.setWordWrap(True)
        actions.addWidget(self._smaller_text)
        self._smaller_btn = make_button("Smaller search", "secondary", compact=True)
        self._smaller_btn.clicked.connect(self.smaller_search)
        self._full_btn = make_link_button("Full search")
        self._full_btn.clicked.connect(self.full_search)
        actions.addLayout(self._button_line(self._smaller_btn, self._full_btn))
        # Layer D: refine the weights from listings Item Check already judged in this search (the player's choice).
        self._refine_text = QLabel("")
        self._refine_text.setObjectName("helperText")
        self._refine_text.setWordWrap(True)
        self._refine_text.setVisible(False)
        actions.addWidget(self._refine_text)
        self._refine_btn = make_button("Refine from checked items", "secondary", compact=True)
        self._refine_btn.clicked.connect(self.refine_search)
        self._unrefine_btn = make_link_button("Undo refine")
        self._unrefine_btn.clicked.connect(self.undo_refine)
        actions.addLayout(self._button_line(self._refine_btn, self._unrefine_btn))
        self._refine_btn.setVisible(False)
        self._unrefine_btn.setVisible(False)
        results.addWidget(self._actions_host)

        self._minimum_host, minimum_layout = _section("Minimum")
        self._beat_row = SettingsRow("Only items that beat my current item", BEAT_CURRENT_HELPER)
        self._beat_switch = ThemedSwitch("Only items that beat my current item")
        self._beat_switch.setChecked(True)
        self._beat_switch.toggled.connect(self._on_beat_toggled)
        self._beat_row.add_control(self._beat_switch)
        # How much better a listing must be: the trade site may sort by price, so a margin keeps near-equal items out.
        self._margin_row = SettingsRow(MARGIN_LABEL, MARGIN_HELPER)
        self._margin_switch = SegmentedControl([(str(m), "Any" if m == 0 else f"+{m}%") for m in MARGIN_CHOICES])
        self._margin_switch.set_current_value(str(self._margin))
        self._margin_switch.setAccessibleName(MARGIN_LABEL)
        self._margin_switch.changed.connect(self._on_margin_changed)
        self._margin_row.add_control(self._margin_switch)
        minimum_group = SettingsGroup()
        minimum_group.add_row(self._beat_row)
        minimum_group.add_row(self._margin_row)
        minimum_layout.addWidget(minimum_group)
        self._minimum_line = QLabel("")
        self._minimum_line.setObjectName("helperText")
        self._minimum_line.setWordWrap(True)
        self._minimum_line.setContentsMargins(0, 8, 0, 0)
        minimum_layout.addWidget(self._minimum_line)
        results.addWidget(self._minimum_host)

        self._weights_host, weights_layout = _section(
            "What the search asks for",
            "Strongest first. The number after the arrow is how much that stat raises your whole build on its own, "
            "at a typical roll, as Path of Building measures it. The trade site adds the stats of each item up into "
            "its Sum.",
        )
        self._weights_group = SettingsGroup()
        weights_layout.addWidget(self._weights_group)
        self._weights_more = QLabel("")
        self._weights_more.setObjectName("helperText")
        self._weights_more.setContentsMargins(0, 8, 0, 0)
        weights_layout.addWidget(self._weights_more)
        results.addWidget(self._weights_host)

        self._targets_host, targets_layout = _section("Gaps this slot can close", "Measured with this slot emptied.")
        self._targets_group = SettingsGroup()
        targets_layout.addWidget(self._targets_group)
        results.addWidget(self._targets_host)

        self._floors_host, floors_layout = _section(
            "Must keep", "What your current item provides that the build needs. The search requires it."
        )
        self._floors_group = SettingsGroup()
        floors_layout.addWidget(self._floors_group)
        results.addWidget(self._floors_host)

        self._notes = QLabel("")
        self._notes.setObjectName("helperText")
        self._notes.setWordWrap(True)
        results.addWidget(self._notes)

        slot_layout.addWidget(self._results)
        self._slot_host.setVisible(False)
        self.column.addWidget(self._slot_host)
        self.finish()

        for name, handler in (
            ("upgrade_search_finished", self._on_finished),
            ("upgrade_search_failed", self._on_failed),
            ("baseline_state_changed", self._on_baseline_changed),
            ("analysis_finished", self._on_analysis_finished),
            ("upgrade_session_changed", self._on_session_changed),
            ("upgrade_slot_map_changed", self._on_map_changed),
            ("upgrade_listings_changed", self._on_listings_changed),
            ("upgrade_search_opened", self._on_search_opened),
        ):
            signal = getattr(controller, name, None)
            if signal is not None:
                signal.connect(handler)
        self.refresh()

    # --- helpers ----------------------------------------------------------------------------

    def _set_copied(self, text: str) -> None:
        self._copied.setText(text)
        self._copied.setVisible(bool(text))

    @staticmethod
    def _button_line(*buttons: QWidget) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(theme.SPACE_SM)
        for button in buttons:
            row.addWidget(button)
        row.addStretch(1)
        return row

    def _context(self) -> dict[str, Any]:
        getter = getattr(self.controller, "upgrade_context", None)
        return dict(getter() or {}) if callable(getter) else {}

    def _build_ready(self) -> bool:
        info = getattr(self.controller, "build_info", None)
        return bool(getattr(info, "is_ready", False))

    def _build_loading(self) -> bool:
        state = getattr(getattr(self.controller, "baseline_state", None), "state", None)
        return str(getattr(state, "value", state) or "") in {"LOADING", "RELOADING"}

    def state(self) -> str:
        return self._state

    def view(self) -> str:
        return self._view

    def mode(self) -> str:
        return self._mode

    def composed(self) -> dict[str, Any] | None:
        return self._composed

    # --- list view ----------------------------------------------------------------------------

    def on_page_shown(self) -> None:
        self.refresh()
        # UF-05: the slot check starts the first time the page is opened for a build; one slot at a time.
        run = self._map_state().get("slots") or {}
        starter = getattr(self.controller, "start_slot_check", None)
        if callable(starter) and self._build_ready() and run.get("status") == "IDLE":
            starter()

    def refresh(self) -> None:
        context = self._context()
        build = context.get("build") or {}
        name = str(build.get("build_name") or "")
        league = str(context.get("league") or "") or NO_LEAGUE_LABEL
        self._header.setText(" · ".join(part for part in (name, league) if part))
        self._sync_league_combo(context)
        if not self._build_ready():
            key = "BUILDING" if self._build_loading() else "NO_BUILD"
            tone, title, detail = state_text(key)
            self._page_notice.set_text(f"<b>{title}</b><br>{detail}")
            set_property(self._page_notice, "tone", tone)
            self._page_notice.setVisible(True)
            self._list_host.setVisible(False)
            self._slot_host.setVisible(False)
            return
        self._page_notice.setVisible(False)
        self._list_host.setVisible(self._view == LIST)
        self._slot_host.setVisible(self._view == SLOT)
        # The how-to steps describe the slot map; on a slot's results they only push the search down.
        self._intro.setText(self._intro_text())  # the shortcut and the automatic-check setting can change
        self._intro.setVisible(self._view == LIST)
        self._render_map()

    def _equipment(self) -> Any:
        return self.controller.upgrade_equipment() if hasattr(self.controller, "upgrade_equipment") else {}

    def _map_state(self) -> dict[str, Any]:
        getter = getattr(self.controller, "slot_check_state", None)
        try:
            return dict(getter() or {}) if callable(getter) else {}
        except Exception:  # noqa: BLE001 - a test double without the runtime must not break the page
            return {}

    @staticmethod
    def _clear_rows(store: list[SettingsRow]) -> None:
        for row in store:
            row.setParent(None)
            row.deleteLater()
        store.clear()

    def _add_slot_row(self, group: SettingsGroup, store: list[SettingsRow], slot: dict[str, Any], *,
                      title: str = "", helper: str = "", action: str = "Search", mode: str = "") -> SettingsRow:
        item = slot.get("item_name") or "Empty"
        if int(slot.get("weapon_set") or 1) == 2:
            item = f"{item} · weapon set II"
        helper = helper or item
        gives = self._gives_words.get(str(slot.get("slot") or ""))
        if gives:
            helper = f"{helper} · {gives}"  # E2: what the item gives now, next to its room
        widget = SettingsRow(title or str(slot.get("label") or ""), helper)
        button = make_button(action, "secondary", compact=True)
        button.setAccessibleName(f"{action} {slot.get('label') or ''}".strip())
        button.clicked.connect(lambda _checked=False, data=dict(slot), m=mode: self.open_slot(data, mode=m or None))
        widget.add_control(button)
        widget.search_button = button  # type: ignore[attr-defined]
        widget.slot_data = slot  # type: ignore[attr-defined]
        group.add_row(widget)
        store.append(widget)
        return widget

    def _render_run(self, run: dict[str, Any], rows: list[dict[str, Any]], *, first_group: SettingsGroup,
                    other_group: SettingsGroup, nothing_group: SettingsGroup | None,
                    store: list[SettingsRow]) -> dict[str, int]:
        """Stand-out slots, then "nothing stands out", then slots not checked (yet). Returns the counts."""
        by_slot = {row["slot"]: row for row in rows}
        done: set[str] = set()
        first = 0
        for entry in run.get("first") or []:
            if entry.get("slot") not in by_slot:
                continue
            title = str(entry.get("title") or "")
            if not entry.get("shared") and not title.startswith(str(entry["label"])):
                title = f"{entry['label']} · {title}"
            self._add_slot_row(first_group, store, by_slot[entry["slot"]], title=title,
                               helper=str(entry.get("detail") or ""), action=str(entry.get("action") or "Search"),
                               mode=str(entry.get("mode") or ""))
            done.add(entry["slot"])
            first += 1
        nothing = 0
        for entry in run.get("nothing") or []:
            if entry.get("slot") not in by_slot:
                continue
            slot = by_slot[entry["slot"]]
            detail = str(entry.get("detail") or "")
            helper = f"{slot.get('item_name') or 'Empty'} · {detail}" if detail else ""
            self._add_slot_row(nothing_group or other_group, store, slot, helper=helper)
            done.add(entry["slot"])
            nothing += 1
        failed = {row["slot"]: row["words"] for row in run.get("failed") or []}
        current = str(run.get("current") or "")
        other = 0
        for slot in rows:
            if slot["slot"] in done:
                continue
            item = slot.get("item_name") or "Empty"
            helper = ""
            if slot["slot"] == current:
                helper = f"{item} · checking…"
            elif slot["slot"] in failed:
                helper = f"{item} · {failed[slot['slot']]}"
            self._add_slot_row(other_group, store, slot, helper=helper)
            other += 1
        return {"first": first, "nothing": nothing, "other": other}

    def _analysis_result(self) -> dict[str, Any] | None:
        """The last analysis when it belongs to the build loaded now (E2), else None."""
        if not self._context().get("analysis_current"):
            return None
        getter = getattr(self.controller, "last_analysis", None)
        result = getter() if callable(getter) else None
        return dict(result) if isinstance(result, dict) else None

    def _render_map(self) -> None:
        equipment = self._equipment()
        state = self._map_state()
        run = dict(state.get("slots") or {})
        status = str(run.get("status") or "IDLE")
        self._clear_rows(self._slot_rows)
        rows = upgrade_slot_rows(equipment)
        analysis = self._analysis_result()
        self._gives_words = slot_gives_words(analysis, rows)
        counts = self._render_run(run, rows, first_group=self._first_group,
                                  other_group=self._gear_group, nothing_group=self._nothing_group,
                                  store=self._slot_rows)
        supported = callable(getattr(self.controller, "start_slot_check", None))
        self._first_host.setVisible(supported)
        self._first_group.setVisible(counts["first"] > 0)
        self._nothing_host.heading.setText(f"Nothing stands out · {counts['nothing']}")  # type: ignore[attr-defined]
        self._nothing_host.setVisible(counts["nothing"] > 0)
        self._gear_host.setVisible(counts["other"] > 0)
        heading = {"IDLE": "Equipped", "RUNNING": "Not checked yet", "STOPPED": "Not checked yet"}.get(status, "Other slots")
        self._gear_host.heading.setText(heading)  # type: ignore[attr-defined]
        self._gear_host.caption.setVisible(status == "IDLE")  # type: ignore[attr-defined]
        text, button = map_status_text(run)
        self._map_status.setText(text)
        self._map_button.setText(button)
        self._map_button.setVisible(bool(button))
        self._render_charts(run, equipment, analysis)
        self._render_jewels(equipment, dict(state.get("jewels") or {}))
        self._render_slot_cards()

    def _room_model(self, run: dict[str, Any] | None = None, equipment: Any = None) -> dict[str, Any] | None:
        """The slot check's charts once it stops (done or stopped): a half-drawn ring would jump about."""
        run = dict(self._map_state().get("slots") or {}) if run is None else run
        if str(run.get("status") or "IDLE") not in {"DONE", "STOPPED"}:
            return None
        equipment = self._equipment() if equipment is None else equipment
        return chart_model(run, order=[row["slot"] for row in upgrade_slot_rows(equipment)])

    def _render_charts(self, run: dict[str, Any], equipment: Any, analysis: dict[str, Any] | None = None) -> None:
        """One ring, two lenses (D4): room a better item has (the slot check), what the item gives (the analysis)."""
        self._charts.set_model(self._room_model(run, equipment))
        self._charts.set_gives(gives_ring(analysis, upgrade_slot_rows(equipment)))
        self._charts.setVisible(self._charts.has_data())

    def _render_slot_cards(self) -> None:
        if self._slot is None:
            self._slot_cards.set_slot(None, None)
            return
        model = self._room_model() or {}
        detail = slot_detail(self._analysis_result(), self._slot)
        self._slot_cards.set_slot(detail, (model.get("slots") or {}).get(str(self._slot.get("slot") or "")),
                                  model.get("radar_caption", ""))

    def slot_cards(self) -> SlotCards:
        return self._slot_cards

    def charts(self) -> UpgradeCharts:
        return self._charts

    def _search_from_chart(self, slot: str) -> None:
        row = next((row for row in upgrade_slot_rows(self._equipment()) if row["slot"] == slot), None)
        if row is not None:
            self.open_slot(row)

    def map_status(self) -> str:
        return self._map_status.text()

    def _on_map_button(self) -> None:
        status = str((self._map_state().get("slots") or {}).get("status") or "IDLE")
        if status == "RUNNING":
            self.controller.stop_slot_check()
            return
        if status == "DONE" and hasattr(self.controller, "reset_slot_check"):
            self.controller.reset_slot_check()
        starter = getattr(self.controller, "start_slot_check", None)
        if callable(starter):
            starter()

    def _on_map_changed(self, _state: object = None) -> None:
        if self._build_ready():
            self._render_map()

    def slot_rows(self) -> list[SettingsRow]:
        return list(self._slot_rows)

    def jewel_rows(self) -> list[SettingsRow]:
        return list(self._jewel_rows)

    def _toggle_jewels(self) -> None:
        """Decision 10: jewels are checked only on "Check jewels"; the same button stops and resumes the check."""
        self._jewels_open = True
        starter = getattr(self.controller, "start_slot_check", None)
        if callable(starter):
            status = str((self._map_state().get("jewels") or {}).get("status") or "IDLE")
            if status == "RUNNING":
                self.controller.stop_slot_check(jewels=True)
            else:
                if status == "DONE" and hasattr(self.controller, "reset_slot_check"):
                    self.controller.reset_slot_check(jewels=True)
                starter(jewels=True)
        self._render_jewels(self._equipment(), dict(self._map_state().get("jewels") or {}))

    def _render_jewels(self, equipment: Any, run: dict[str, Any]) -> None:
        rows = jewel_slot_rows(equipment)
        count = len(rows)
        self._jewel_host.heading.setText(f"Jewels · {count}" if count else "Jewels")  # type: ignore[attr-defined]
        self._jewel_host.caption.setText(jewel_caption(count))  # type: ignore[attr-defined]
        status = str(run.get("status") or "IDLE")
        labels = {"RUNNING": "Stop", "STOPPED": "Resume", "DONE": "Check jewels again"}
        self._jewel_toggle.setText(labels.get(status, "Check jewels"))
        self._jewel_toggle.setVisible(bool(rows))
        self._clear_rows(self._jewel_rows)
        if not self._jewels_open and status == "IDLE":
            self._jewel_first_group.setVisible(False)
            self._jewel_group.setVisible(False)
            self._jewel_empty.setVisible(not rows)
            return
        counts = self._render_run(run, rows, first_group=self._jewel_first_group, other_group=self._jewel_group,
                                  nothing_group=None, store=self._jewel_rows)
        self._jewel_first_group.setVisible(counts["first"] > 0)
        self._jewel_group.setVisible(counts["nothing"] + counts["other"] > 0)
        self._jewel_empty.setVisible(not rows)

    def open_slot_id(self, slot_id: str) -> bool:
        """E3: open one slot from the Summary as its own Search button would; the list when it is not listed."""
        if self._view != LIST:
            self._view = LIST
        self.refresh()
        row = next((row for row in self._slot_rows if str(row.slot_data.get("slot") or "") == slot_id), None)  # type: ignore[attr-defined]
        if row is None:
            return False
        row.search_button.click()  # type: ignore[attr-defined]
        return True

    def show_list(self) -> None:
        self._view = LIST
        self.refresh()

    def cancel_search(self) -> None:
        """Stop waiting for this slot's measurement and go back to the slots.

        The engine has no cancel for this job: forgetting the request id makes its late result ignored (the
        same as leaving with "All slots"), and Path of Building finishes the job in the background."""
        self._pending_id = None
        self._state = FAILED
        self.show_list()

    # --- slot view ------------------------------------------------------------------------------

    def open_slot(self, slot: dict[str, Any], *, mode: str | None = None) -> None:
        """Show the slot page and start its search (the one active search, owner decision 2)."""
        if mode in MODES and mode != self._mode:
            self._mode = str(mode)
            self._mode_switch.set_current_value(self._mode)
        self._slot = dict(slot)
        self._view = SLOT
        self._list_host.setVisible(False)
        self._slot_host.setVisible(True)
        self._intro.setVisible(False)
        self._beat_current = True
        self._beat_switch.blockSignals(True)
        self._beat_switch.setChecked(True)
        self._beat_switch.blockSignals(False)
        label = slot.get("label") or slot_label(str(slot.get("slot") or ""))
        # The slot keeps its own name ("Ring 1", "Body Armour"), as everywhere else on the page.
        self._beat_row.label.setText(f"Only items that beat my current {label}")
        self._beat_switch.setAccessibleName(self._beat_row.label.text())
        self._max_weights = None
        self._learned = None
        self._render_slot_cards()
        self._render_session(self._controller_session())
        self.search()

    def search(self) -> None:
        if self._slot is None:
            return
        self._measured = None
        self._composed = None
        self._failure = None
        if self._mode == "FIX_MY_BUILD" and not self._context().get("analysis_current"):
            self._set_state(FAILED)
            self._show_notice("NOT_ANALYZED", action="Analyze Build")
            return
        submit = getattr(self.controller, "submit_upgrade_search", None)
        request_id = submit(self._slot["slot"], self._mode, weapon_set=int(self._slot.get("weapon_set") or 1)) if callable(submit) else None
        if request_id is None:
            if self._failure is None:
                self._set_state(FAILED)
                self._show_notice("NO_BUILD")
            return
        self._pending_id = request_id
        self._generation = self._context().get("baseline_generation")
        self._set_state(RUNNING)

    def _set_state(self, state: str) -> None:
        self._state = state
        slot = self._slot or {}
        label = slot.get("label") or ""
        item = slot.get("item_name") or "empty slot"
        self._slot_title.setText(f"{label}: {item}")
        mode_label = MODE_LABELS.get(self._mode, "")
        self._cancel_btn.setVisible(state == RUNNING)
        if state == RUNNING:
            self._slot_status.set_value(
                f"{mode_label} · measuring each stat in Path of Building…", "neutral"
            )
        elif state == READY:
            self._slot_status.set_value(f"{mode_label} · search ready", "ok")
        elif state == STALE:
            self._slot_status.set_value(f"{mode_label} · out of date", "warn")
        elif state == FAILED:
            self._slot_status.set_value(f"{mode_label} · no search", "neutral")
        else:
            self._slot_status.set_value(mode_label, "neutral")
        show_results = state in {READY, STALE} and self._composed is not None
        self._results.setVisible(show_results)
        # Owner decision 3: stale results stay visible but greyed, with Check again.
        self._results.setEnabled(state == READY)
        if state in {RUNNING, READY}:
            self._slot_notice.setVisible(False)

    def _show_notice(self, key: str, *, action: str = "") -> None:
        tone, title, detail = state_text(key)
        self._slot_notice.set_text(f"<b>{title}</b><br>{detail}")
        set_property(self._slot_notice, "tone", tone)
        self._notice_key = key
        self._notice_button.setText(action)
        self._notice_button.setVisible(bool(action))
        self._slot_notice.setVisible(True)

    def _on_notice_action(self) -> None:
        key = getattr(self, "_notice_key", "")
        if key == "NOT_ANALYZED":
            if self._navigate is not None:
                self._navigate("build_analysis")
            return
        self.search()

    # --- controller signals -----------------------------------------------------------------------

    def _on_finished(self, payload: object) -> None:
        data = dict(payload) if isinstance(payload, dict) else {}
        meta = data.get("request_meta") or {}
        if self._pending_id is None or meta.get("request_id") != self._pending_id:
            return
        self._pending_id = None
        self._measured = data
        if data.get("stale"):
            self._compose()
            self._set_state(STALE)
            self._show_notice("STALE", action="Check again")
            return
        self._compose()

    def _on_failed(self, failure: object) -> None:
        data = dict(failure) if isinstance(failure, dict) else {}
        request_id = data.get("request_id")
        if request_id is not None and request_id != self._pending_id:
            return
        if request_id is None and self._slot is not None and data.get("slot") not in (None, self._slot.get("slot")):
            return
        self._pending_id = None
        self._failure = data
        self._composed = None
        self._set_state(FAILED)
        key = failure_state(data)
        self._show_notice(key, action="" if key in {"UNSUPPORTED_SLOT", "NO_BUILD"} else "Search again")

    def _on_baseline_changed(self, _state: object = None) -> None:
        generation = self._context().get("baseline_generation")
        if self._view == SLOT and self._composed is not None and generation != self._generation and self._state == READY:
            self._set_state(STALE)
            self._show_notice("STALE", action="Check again")
        elif self._pending_id is not None and generation != self._generation:
            # A queued search is dropped when the build reloads: say so instead of waiting forever.
            self._pending_id = None
            self._set_state(FAILED)
            self._show_notice("STALE", action="Check again")
        self.refresh()

    def _on_analysis_finished(self, _payload: object = None) -> None:
        if self._build_ready():
            self._render_map()  # E2: the slot list and the ring say what each item gives
        if self._view == SLOT and self._mode == "FIX_MY_BUILD" and self._state == FAILED and getattr(self, "_notice_key", "") == "NOT_ANALYZED":
            self.search()

    def _on_mode_changed(self, mode: str) -> None:
        if mode not in MODES or mode == self._mode:
            return
        self._mode = mode
        self._max_weights = None
        self._learned = None
        if self._view == SLOT:
            self.search()

    def set_mode(self, mode: str) -> None:
        """Programmatic mode switch (tests, a future overlay hand-off)."""
        self._mode_switch.set_current_value(mode)
        self._on_mode_changed(mode)

    def _on_beat_toggled(self, checked: bool) -> None:
        self._beat_current = bool(checked)
        if self._measured is not None:
            self._compose()

    def _on_margin_changed(self, value: str) -> None:
        try:
            self._margin = int(value)
        except (TypeError, ValueError):
            return
        if self._measured is not None:
            self._compose()

    def set_margin(self, margin: int) -> None:
        """Programmatic "Better by at least" choice (tests)."""
        self._margin_switch.set_current_value(str(margin))
        self._on_margin_changed(str(margin))

    def margin(self) -> int:
        return self._margin

    # --- trade league -----------------------------------------------------------------------------

    def _sync_league_combo(self, context: dict[str, Any]) -> None:
        """Auto-detect plus the currently known leagues; a pinned league no longer listed stays selectable."""
        choices = [str(name) for name in (context.get("league_choices") or []) if str(name or "").strip()]
        chosen = str(context.get("league_choice") or "").strip()
        resolved = str(context.get("league") or "").strip()
        self._league_combo.blockSignals(True)
        try:
            self._league_combo.clear()
            self._league_combo.addItem(
                auto_league_label("" if chosen else resolved, str(context.get("league_source") or "")), "")
            for name in choices:
                self._league_combo.addItem(name, name)
            index = 0
            if chosen:
                index = self._league_combo.findData(chosen)
                if index < 0:
                    self._league_combo.addItem(f"{chosen} (not currently available)", chosen)
                    index = self._league_combo.count() - 1
            self._league_combo.setCurrentIndex(index)
        finally:
            self._league_combo.blockSignals(False)

    def league_choices(self) -> list[tuple[str, str]]:
        return [(self._league_combo.itemText(i), str(self._league_combo.itemData(i) or ""))
                for i in range(self._league_combo.count())]

    def _on_league_changed(self, _index: int) -> None:
        setter = getattr(self.controller, "set_upgrade_league", None)
        if callable(setter):
            setter(str(self._league_combo.currentData() or ""))
        self.refresh()
        if self._measured is not None:
            self._compose()

    # --- composition ------------------------------------------------------------------------------

    def _compose(self) -> None:
        measured = self._measured or {}
        generator = measured.get("generator")
        if not isinstance(generator, dict):
            return
        context = self._context()
        try:
            composed = compose_search(
                generator,
                mode=self._mode,
                build=context.get("build") or {},
                primary=measured.get("primary") or {},
                priorities=context.get("priorities"),
                league=str(context.get("league") or ""),
                beat_current=self._beat_current,
                margin_pct=self._margin,
                max_weights=self._max_weights,
                judge_profile=context.get("value_profile"),
                learned_weights=(self._learned or {}).get("weights"),
            )
        except Exception as exc:  # noqa: BLE001 - a malformed result must not take the page down
            self._on_failed({"request_id": None, "slot": (self._slot or {}).get("slot"), "code": "COMPOSE_FAILED",
                             "message": str(exc)})
            return
        self._composed = composed
        view = composed["view"]
        status = str(view.get("status") or "")
        if status != "READY":
            self._set_state(FAILED)
            self._show_notice(status if status in {"NOTHING_TO_FIX", "NO_WEIGHTS"} else "FAILED")
            return
        self._render(view, composed)
        self._set_state(READY if not measured.get("stale") else STALE)

    def _render(self, view: dict[str, Any], composed: dict[str, Any]) -> None:
        fix = self._mode == "FIX_MY_BUILD"
        # A smaller search drops the minimum, so the switch would change nothing.
        reduced = bool((view.get("search_size") or {}).get("reduced"))
        self._beat_switch.setEnabled(not fix and not reduced)
        margin_live = not fix and not reduced and self._beat_current
        self._margin_switch.setEnabled(margin_live)
        self._margin_row.set_disabled_look(not margin_live)
        if fix:
            self._beat_row.set_helper(FIX_MINIMUM_HELPER)
        else:
            self._beat_row.set_helper(REDUCED_MINIMUM_HELPER if reduced else BEAT_CURRENT_HELPER)
        self._beat_row.set_disabled_look(fix or reduced)
        self._minimum_line.setText(minimum_text(view))
        self._sort_hint.setVisible(bool(composed.get("sort_hint")) and not self._sorted_open)
        self._set_copied("")
        self._league_hint.setVisible(bool(composed.get("needs_league")))
        self._open_btn.setEnabled(bool(composed.get("url")) and self._opening is None)
        self._copy_btn.setEnabled(bool(composed.get("url")))
        self._ingame_btn.setEnabled(bool(self.ingame_search_text()))
        self._sync_fetch()

        _clear(self._weights_group.layout())
        weights = list(view.get("weights") or [])
        for row in weights[:_MAX_WEIGHT_ROWS]:
            self._weights_group.add_row(_WeightRow(row))
        hidden = len(weights) - _MAX_WEIGHT_ROWS
        self._weights_more.setText(f"{hidden} smaller stats are in the search too." if hidden > 0 else "")
        self._weights_more.setVisible(hidden > 0)

        _clear(self._floors_group.layout())
        floors = list(view.get("floors") or [])
        for floor in floors:
            self._floors_group.add_row(SettingsRow(floor["text"], str(floor.get("helper") or "")))
        self._floors_host.setVisible(bool(floors))

        _clear(self._targets_group.layout())
        targets = list(view.get("fix_targets") or [])
        for target in targets:
            self._targets_group.add_row(SettingsRow(target["text"]))
        self._targets_host.setVisible(fix and bool(targets))

        size = dict(view.get("search_size") or {})
        step = next_smaller_search(int(size.get("weights") or 0)) if size.get("weights") else None
        self._smaller_text.setText(smaller_search_text(size, step))
        self._smaller_text.setVisible(bool(self._smaller_text.text()))
        self._smaller_btn.setVisible(step is not None)
        self._smaller_btn.setText(f"Smaller search ({step} stats)" if step else "Smaller search")
        self._full_btn.setVisible(bool(size.get("reduced")))
        self._sync_refine(composed)

        notes = []
        if view.get("damage_fallback"):
            notes.append("Your main damage has no Path of Building trade stat; the search weighs combined damage.")
        notes.extend(str(note) for note in view.get("notes") or [] if "truncated" in str(note))
        self._notes.setText(" ".join(notes))
        self._notes.setVisible(bool(notes))

    # --- actions ------------------------------------------------------------------------------------

    def _automatic_copy_checks(self) -> bool:
        return bool(getattr(getattr(self.controller, "settings", None), "passive_clipboard_capture", False))

    def _copy_step(self) -> str:
        """Copy Item, then the "check copied item" shortcut (or Copy Item alone with automatic checks on)."""
        from exilelens.platform.windows.hotkey_binding import hotkey_display

        settings = getattr(self.controller, "settings", None)
        return copy_item_step(hotkey_display(getattr(settings, "copied_item_hotkey", "")),
                              automatic=self._automatic_copy_checks())

    def _intro_text(self) -> str:
        return intro_text(self._copy_step(), listings_offered=upgrade_listings_offered())

    def trade_url(self) -> str:
        return str((self._composed or {}).get("url") or "")

    def open_on_trade_site(self) -> None:
        """Opens the slot's search. With the controller's help the search is sent first, so the trade site opens it
        sorted by Sum; otherwise (or on any problem) the plain ?q= link opens."""
        url = self.trade_url()
        if not url:
            return
        opener = getattr(self.controller, "open_upgrade_search", None)
        composed = self._composed or {}
        slot = str((self._slot or {}).get("slot") or "")
        if self._sorted_open and callable(opener) and slot and composed.get("body") and opener(
                slot=slot, league=str(self._context().get("league") or ""), body=composed["body"], fallback_url=url):
            self._opening = slot
            self._open_btn.setEnabled(False)
            self._set_copied(OPENING_SORTED)
            return
        QDesktopServices.openUrl(QUrl(url))
        self._start_watching(url)

    def _on_search_opened(self, answer: object = None) -> None:
        if not isinstance(answer, dict) or self._opening is None or answer.get("slot") != self._opening:
            return
        self._opening = None
        self._open_btn.setEnabled(bool(self.trade_url()))
        target = str(answer.get("url") or answer.get("fallback") or "")
        if not target:
            return
        QDesktopServices.openUrl(QUrl(target))
        if self._slot is not None and self._slot.get("slot") == answer.get("slot"):
            self._start_watching(target)
            self._set_copied(opened_search_text(answer))

    def find_listings(self) -> None:
        """Search the trade site from ExileLens and Item Check the best listings (one bounded run per click)."""
        fetcher = getattr(self.controller, "fetch_upgrade_listings", None)
        composed = self._composed or {}
        if not callable(fetcher) or self._slot is None or not composed.get("body"):
            return
        slot = self._slot
        fetcher(
            slot=str(slot.get("slot") or ""),
            slot_label=str(slot.get("label") or slot_label(str(slot.get("slot") or ""))),
            mode=self._mode,
            mode_label=MODE_LABELS.get(self._mode, ""),
            current_item=str(slot.get("item_name") or ""),
            url=self.trade_url(),
            league=str(self._context().get("league") or ""),
            body=composed["body"],
        )

    def listing_run(self) -> dict[str, Any]:
        return dict(self._listing_run)

    def _on_listings_changed(self, run: object = None) -> None:
        self._listing_run = dict(run) if isinstance(run, dict) else {}
        self._sync_fetch()

    def _sync_fetch(self) -> None:
        run = self._listing_run
        here = self._slot is not None and run.get("slot") == self._slot.get("slot")
        busy = run.get("state") in {"SEARCHING", "CHECKING"}
        self._fetch_btn.setEnabled(bool((self._composed or {}).get("url")) and not busy)
        text, tone = listings_status_text(run) if here else ("", "neutral")
        if busy and not here:
            text, tone = "Checking listings for another slot…", "neutral"
        self._fetch_status.set_value(text, tone)
        self._fetch_status.setVisible(bool(text))

    def copy_link(self) -> None:
        url = self.trade_url()
        if url:
            QApplication.clipboard().setText(url)
            self._set_copied("Link copied.")
            self._start_watching(url)

    def ingame_search_text(self) -> str:
        return str(((self._composed or {}).get("ingame") or {}).get("text") or "")

    def copy_ingame_search(self) -> None:
        """Text for the game's own search box. Clipboard only; it is no trade search, so nothing is watched."""
        text = self.ingame_search_text()
        if text:
            QApplication.clipboard().setText(text)
            self._set_copied(INGAME_COPIED)

    def smaller_search(self) -> None:
        """One step down the "too complex" ladder, then open it: the player is on the trade site already."""
        size = dict(((self._composed or {}).get("view") or {}).get("search_size") or {})
        step = next_smaller_search(int(size.get("weights") or 0))
        if step is None or self._measured is None:
            return
        self._max_weights = step
        self._compose()
        self.open_on_trade_site()

    def _sync_refine(self, composed: dict[str, Any]) -> None:
        """Offer "Refine from N checked items" once enough clean Item Check verdicts exist for this search."""
        retrieval = ((composed.get("intent") or {}).get("retrieval") or {})
        source = str(retrieval.get("source") or "")
        self._refine_candidate = None
        if source in {"ITEM_CHECK_ALIGNED", "ITEM_CHECK_LEARNED"} and self._slot is not None:
            getter = getattr(self.controller, "upgrade_learning_rows", None)
            rows = getter(str(self._slot.get("slot") or ""), self._mode) if callable(getter) else []
            prior = [{**w, "weight": w.get("prior_weight", w["weight"])} for w in retrieval.get("weights") or []]
            self._refine_candidate = refine(prior, rows or [],
                                            equipped_points=(retrieval.get("minimum") or {}).get("equipped_points"))
        learned = self._learned is not None and source == "ITEM_CHECK_LEARNED"
        if learned:
            text = f"Weights refined from {self._learned['samples']} items Item Check judged in this search."
        elif self._refine_candidate:
            text = (f"Item Check has judged {self._refine_candidate['samples']} items from this search. Refining "
                    "moves the weights toward what it actually rated higher.")
        else:
            text = ""
        self._refine_text.setText(text)
        self._refine_text.setVisible(bool(text))
        self._refine_btn.setVisible(bool(self._refine_candidate) and not learned)
        if self._refine_candidate and not learned:
            self._refine_btn.setText(f"Refine from {self._refine_candidate['samples']} checked items")
        self._unrefine_btn.setVisible(learned)

    def refine_search(self) -> None:
        if not self._refine_candidate or self._measured is None:
            return
        self._learned = dict(self._refine_candidate)
        self._compose()

    def undo_refine(self) -> None:
        if self._learned is None or self._measured is None:
            return
        self._learned = None
        self._compose()

    def full_search(self) -> None:
        if self._max_weights is None or self._measured is None:
            return
        self._max_weights = None
        self._compose()

    def search_size(self) -> dict[str, Any]:
        return dict(((self._composed or {}).get("view") or {}).get("search_size") or {})

    # --- UF-02 active search -------------------------------------------------------------------------

    def _start_watching(self, url: str) -> None:
        starter = getattr(self.controller, "start_upgrade_watch", None)
        if not callable(starter) or self._slot is None:
            return
        slot = self._slot
        session = starter(
            slot=str(slot.get("slot") or ""),
            slot_label=str(slot.get("label") or slot_label(str(slot.get("slot") or ""))),
            mode=self._mode,
            mode_label=MODE_LABELS.get(self._mode, ""),
            current_item=str(slot.get("item_name") or ""),
            url=url,
            league=str(self._context().get("league") or ""),
        )
        self._render_session(session)

    def _controller_session(self) -> dict[str, Any] | None:
        getter = getattr(self.controller, "upgrade_session", None)
        try:
            data = getter() if callable(getter) else None
        except Exception:  # noqa: BLE001
            data = None
        return dict(data) if isinstance(data, dict) else None

    def session(self) -> dict[str, Any] | None:
        return self._session

    def stop_watching(self) -> None:
        stopper = getattr(self.controller, "stop_upgrade_watch", None)
        if callable(stopper):
            stopper()

    def open_active_search(self) -> None:
        """The overlay's "Open results": show the slot page of the active search with its results."""
        session = self._controller_session()
        if not session:
            self.show_list()
            return
        if self._view == SLOT and self._slot is not None and self._slot.get("slot") == session.get("slot"):
            self._render_session(session)
            return
        slot = next((row for row in upgrade_slot_rows(self._equipment()) + jewel_slot_rows(self._equipment())
                     if row.get("slot") == session.get("slot")), None)
        if slot is None:
            slot = {"slot": session.get("slot"), "label": session.get("slot_label"),
                    "item_name": session.get("current_item"), "weapon_set": 1}
        self.open_slot(slot, mode=str(session.get("mode") or "") or None)

    def _on_session_changed(self, session: object = None) -> None:
        self._render_session(dict(session) if isinstance(session, dict) else None)

    def _session_for_slot(self, session: dict[str, Any] | None) -> dict[str, Any] | None:
        if session is None or self._slot is None:
            return None
        return session if session.get("slot") == self._slot.get("slot") else None

    def _render_session(self, session: dict[str, Any] | None) -> None:
        session = self._session_for_slot(session)
        self._session = session
        self._clear_rows(self._result_rows)
        _clear(self._session_groups)
        if session is None:
            self._session_host.setVisible(False)
            return
        self._session_host.setVisible(True)
        self._session_meta.setText(session_meta_text(session))
        text, tone = session_watch_text(session, automatic=self._automatic_copy_checks())
        self._watch_status.set_value(text, tone)
        self._stop_watch.setVisible(bool(session.get("watching")))
        stale = session.get("state") == "STALE"
        self._session_notice.set_text(str(session.get("stale_reason") or ""))
        self._session_notice.setVisible(stale)
        self._session_notice_button.setEnabled(not int(session.get("rechecking") or 0))
        label = str(session.get("slot_label") or "")
        info, action = "", ""
        if session.get("last_misfit"):
            info = misfit_text(str(session["last_misfit"]), label)
        elif session.get("best_elsewhere"):
            other = slot_label(str(session["best_elsewhere"]))
            info, action = best_elsewhere_text(label, other), f"Switch to {other}"
        self._info_action = str(session.get("best_elsewhere") or "") if action else ""
        self._session_info.set_text(info)
        self._session_info_button.setText(action)
        self._session_info_button.setVisible(bool(action))
        self._session_info.setVisible(bool(info))
        groups = [group for group in session.get("groups") or [] if group.get("rows")]
        self._session_empty.setText(session_empty_text(session, self._copy_step()))
        self._session_empty.setVisible(not groups)
        mode = str(session.get("mode") or "")
        for group in groups:
            caption = ""
            if group.get("group") == "NOT_VIABLE" and session.get("not_viable_reason"):
                caption = str(session["not_viable_reason"])
            host, layout = _section(f"{group['title']} · {len(group['rows'])}", caption)
            box = SettingsGroup()
            for row in group["rows"]:
                widget = SettingsRow(self._result_title(row), self._result_helper(row, mode))
                widget.result_data = row  # type: ignore[attr-defined]
                if row.get("stale"):
                    widget.set_disabled_look(True)
                box.add_row(widget)
                self._result_rows.append(widget)
            layout.addWidget(box)
            self._session_groups.addWidget(host)

    @staticmethod
    def _result_title(row: dict[str, Any]) -> str:
        name = str(row.get("item_name") or row.get("base") or "Copied item")
        parts = [name, str(row.get("verdict_label") or ""), pob_score_text(row.get("pob_score_pct"))]
        return " · ".join(part for part in parts if part)

    @staticmethod
    def _result_helper(row: dict[str, Any], mode: str) -> str:
        parts = [result_impact_text(row, mode=mode)]
        lines = [str(line) for line in row.get("lines") or []]
        if lines:
            parts.append(" · ".join(lines))
        if row.get("price_note"):
            parts.append(f"Note: {row['price_note']}")
        if row.get("best_slot"):
            parts.append(f"Better in {slot_label(str(row['best_slot']))}")
        return "\n".join(parts)

    def result_rows(self) -> list[SettingsRow]:
        return list(self._result_rows)

    def _on_session_notice_action(self) -> None:
        recheck = getattr(self.controller, "recheck_upgrade_session", None)
        if callable(recheck):
            recheck()

    def _on_session_info_action(self) -> None:
        target = self._info_action
        if not target:
            return
        slot = next((row for row in upgrade_slot_rows(self._equipment()) if row.get("slot") == target), None)
        if slot is not None:
            self.open_slot(slot)
