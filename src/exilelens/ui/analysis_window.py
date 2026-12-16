"""Analyze Build page: what the loaded PoB build responds to, at a glance.

Reading order is the product order: which build and how fresh, the current focus and the next actions, the strongest
measured responses, then build health, stat priorities and per-slot detail. All wording comes from `analysis.view`; this module only lays it out.
The analysis itself is explicit (the button) and asynchronous; nothing here runs on Item Check.
"""

from __future__ import annotations

import html
import json
import time
from typing import Any, Callable

from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QSplitter,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from exilelens.analysis.build_slots import WHERE_TO_LOOK_CAPTION, action_links, slot_check_words, slot_gives_words, where_to_look
from exilelens.analysis.catalog import ProbeCatalog
from exilelens.analysis.view import (
    all_slot_rows,
    build_analysis_view,
    build_slot_view,
    display_name,
    progress_text,
    slot_row_texts,
    upgrades_room_line,
)
from exilelens.ui import theme
from exilelens.ui.analysis_charts import AnalysisCharts
import re

from exilelens.ui.components import Disclosure, StatusValue, ThemedCheckBox, make_button
from PySide6.QtWidgets import QSizePolicy
from exilelens.ui.dashboard_widgets import ColumnPage, MeasureRow, SettingsGroup, SettingsRow, WrapLabel, set_property
from exilelens.ui.redesign_style import REDESIGN_STYLESHEET
from exilelens.ui.styles import DASHBOARD_STYLESHEET, apply_exile_lens_chrome
from exilelens.ui.window_policy import WindowInteractionPolicy, apply_native_extended_style, apply_window_interaction_policy

IDLE, RUNNING, CURRENT, STALE, ERROR = "IDLE", "RUNNING", "CURRENT", "STALE", "ERROR"

_INTRO = (
    "Tests how your build responds to common stats. Runs in the background, never during Item Check."
)
_MAX_FIX_FIRST = 4
_EMPTY_GAINS = (
    "Which stats raise your damage and survivability the most",
    "Upgrade opportunities for each gear slot",
    "Build health: what to fix first",
)


def _present(text: Any) -> str:
    shown = str(text or "")
    for raw, label in (("RING_1", "Ring 1"), ("RING_2", "Ring 2"), ("BODY_ARMOUR", "Body armour"),
                       ("WEAPON_1", "Main hand"), ("WEAPON_2", "Off hand"), ("EHP", "Effective health")):
        shown = shown.replace(raw, label)
    return shown


def _esc(text: Any) -> str:
    return html.escape(_present(text))


class _ResponseRow(MeasureRow):
    """One strongest measured response: what was measured, the tested change, and its measured result."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__("", "", "", "", parent=parent)
        # Keep the attribute names the tile had: callers and tests read caption / value / change / note.
        self.caption = self.lead
        self.change = self.title
        self.note = self.sub

    def set_tile(self, tile: dict[str, Any]) -> None:
        caption = str(tile.get("caption") or "")
        self._raw_caption = caption  # the view model's own wording, kept for text()
        # Captions arrive upper-case from the view model ("EHP · MAX HIT"); the page shows sentence case.
        shown = caption.title().replace("Ehp", "EHP") if caption.isupper() else caption
        # "EHP · Max Hit" names both numbers in the value ("+2.4% · +2.1%"); "Survivability" left them unexplained.
        self.caption.setText(_present(shown))
        self.caption.setToolTip(_present(caption))
        measured = bool(tile.get("measured"))
        value = str(tile.get("value") or "")
        self.value.setText(value or "—")
        set_property(self.value, "tone", "" if measured else "muted")
        self.change.setText(str(tile.get("change") or ""))
        self.note.setText(str(tile.get("note") or ""))
        self.note.setVisible(False)
        self.setToolTip("\n".join(str(tile.get(key) or "") for key in ("tested_change", "note")))

    def text(self) -> str:
        parts = (getattr(self, "_raw_caption", self.caption.text()), self.value.text() if self.value.text() != "—" else "", self.change.text(), self.note.text())
        return " ".join(part for part in parts if part)


class _ActionRow(MeasureRow):
    """One next action: rank, title with its summary beneath, and the measured result at the right axis."""

    _RESULT = re.compile(r"\s*→\s*([+-]?\d+(?:\.\d+)?%)\s*$")

    def __init__(self, number: Any, title: str, summary: str, fix: bool, parent: QWidget | None = None) -> None:
        match = self._RESULT.search(summary or "")
        value = match.group(1) if match else ""
        sub = self._RESULT.sub("", summary or "") if match else (summary or "")
        if self._repeats(title, sub):
            # "Life" over "+50 Life" said the stat twice: the tested amount alone names it.
            title, sub = sub, ""
        super().__init__(f"{number}", _present(title), _present(sub), value, lead_width=22, tone="ok" if value else "", title_name="fieldLabel", parent=parent)
        self._plain = f"{number}. {title} — {summary}"
        self.setObjectName("settingsRow")
        self.setProperty("fix", bool(fix))

    @staticmethod
    def _repeats(title: str, sub: str) -> bool:
        """True when every word of the title is already in the summary ("Spell Skill Levels" in "+1 Spell Skill Level")."""
        words = [w.lower().rstrip("s") for w in re.findall(r"[A-Za-z]+", title or "")]
        found = {w.lower().rstrip("s") for w in re.findall(r"[A-Za-z]+", sub or "")}
        return bool(words) and bool(sub.strip()) and all(w in found for w in words)

    def text(self) -> str:  # the shipped one-line form, used by tests and accessibility
        return self._plain

    def set_link(self, words: str, label: str, open_slot: Callable[[], None]) -> None:
        """E3: the slot whose better item serves this action, and its search one click away."""
        self.link_text = QLabel(words)
        self.link_text.setObjectName("helperText")
        self.link_text.setWordWrap(True)
        self.link_button = make_button(f"Search {label}", "tertiary", compact=True)
        self.link_button.setAccessibleName(f"Search {label} for this action")
        self.link_button.clicked.connect(lambda _checked=False: open_slot())
        text = self.layout().itemAt(1).layout()
        text.addWidget(self.link_text)
        text.addWidget(self.link_button, 0, Qt.AlignmentFlag.AlignLeft)


class _HealthLine(MeasureRow):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__("", "", "", "", lead_width=132, value_width=170, parent=parent)

    def set_row(self, row: dict[str, Any]) -> None:
        tone = {"warn": "warn", "ok": "ok", "neutral": "muted", "muted": "muted"}.get(str(row.get("tone")), "")
        self.set_texts(str(row.get("title") or ""), str(row.get("reason") or ""), "", str(row.get("state") or ""), tone)
        self.lead.setObjectName("fieldLabel")


class AnalysisWindow(ColumnPage):
    slot_requested = Signal(str)  # E3: open Build › Slots at this slot ("" = the slot list)

    def __init__(
        self,
        controller: Any,
        parent: QWidget | None = None,
        *,
        embedded: bool = False,
        navigate: Callable[[str], None] | None = None,
    ) -> None:
        super().__init__("Analyze Build", sticky_header=True, object_name="analysisPage", parent=parent)
        self.controller = controller
        self._navigate = navigate
        self._embedded = embedded
        if not embedded:
            self.setWindowTitle("Analyze Build")
            apply_window_interaction_policy(self, WindowInteractionPolicy.INTERACTIVE_TOOL)
            self.setObjectName("dashboardRoot")
            self.setStyleSheet(DASHBOARD_STYLESHEET + REDESIGN_STYLESHEET)
            apply_exile_lens_chrome(self)
            self.resize(920, 640)
        self._result: dict[str, Any] | None = None
        self._view: dict[str, Any] = {}
        self._slots: list[dict[str, Any]] = []
        self._rows: list[int] = []
        # M5.3: row 0 is the Build Priorities summary when present; slot rows follow.
        self._has_priorities = False
        self._state = IDLE
        self._analyzed_at: float | None = None
        self._run_id: Any = None
        self._probe_labels = {d.probe_id: d.label for d in ProbeCatalog().all()}
        self.set_max_width(808)

        # --- header: which build, how fresh, and the one action ---------------------
        self._analyze_btn = make_button("Analyze build", "primary")
        self._analyze_btn.clicked.connect(self._rerun)
        self._diagnostics_btn = make_button("Open Diagnostics", "tertiary")
        self._diagnostics_btn.clicked.connect(lambda: self._navigate("diagnostics") if self._navigate else None)
        self._diagnostics_btn.setVisible(False)
        self._header = self.header.subtitle_label  # "[build] · [main skill] · [context]"; the full path is its tooltip
        self._header.setVisible(True)
        self._header.setWordWrap(True)
        self._header.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        # The header holds only the one action. The status and Open Diagnostics sit on the first body line: in the
        # header, three items next to the title squeezed the build line and, at 150% text, cut "Analysis failed" and
        # pushed the window taller than its minimum.
        self.header.actions.addWidget(self._analyze_btn)
        self._status = StatusValue("Not analyzed yet", "neutral")
        status_host = QWidget()
        status_row = QHBoxLayout(status_host)
        status_row.setContentsMargins(0, 0, 0, 6)
        status_row.setSpacing(12)
        # The status takes the free width: beside a stretch its wrapping label shrank to two short lines.
        status_row.addWidget(self._status, 1, Qt.AlignmentFlag.AlignVCenter)
        # D3: the slot check runs on its own after the analysis; its state stays in sight until it ends.
        self._slot_status = QLabel("")
        self._slot_status.setObjectName("helperText")
        self._slot_status.setVisible(False)
        status_row.addWidget(self._slot_status, 0, Qt.AlignmentFlag.AlignVCenter)
        status_row.addWidget(self._diagnostics_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        self.column.addWidget(status_host)
        self._progress = WrapLabel(_INTRO)
        self._progress.setObjectName("bodyText")
        self._progress.setMaximumWidth(620)
        self._progress.setContentsMargins(0, 0, 0, 14)  # breathing room above the first section
        self.column.addWidget(self._progress)
        self.column.setSpacing(0)
        # Before the first analysis: what it gives you and the one action, in the page itself (the header button
        # alone, top right, left an empty page with its only action in the corner).
        self._empty = QWidget()
        empty = QVBoxLayout(self._empty)
        empty.setContentsMargins(0, 4, 0, 0)
        empty.setSpacing(6)
        for line in _EMPTY_GAINS:
            gain = WrapLabel(f"•  {line}")
            gain.setObjectName("bodyText")
            gain.setMaximumWidth(620)
            empty.addWidget(gain)
        empty.addSpacing(14)
        self._empty_btn = make_button("Analyze build", "primary")
        self._empty_btn.clicked.connect(self._rerun)
        empty.addWidget(self._empty_btn, 0, Qt.AlignmentFlag.AlignLeft)
        self._empty.setVisible(False)
        self.column.addWidget(self._empty)

        # --- build at a glance: the charts, open, under the header -------------------------------------------
        self._charts_host = QWidget()
        charts_layout = QVBoxLayout(self._charts_host)
        charts_layout.setContentsMargins(0, 0, 0, 0)
        charts_layout.setSpacing(0)
        charts_heading = QLabel("Build at a glance")
        charts_heading.setObjectName("sectionHeading")
        charts_layout.addWidget(charts_heading)
        charts_layout.addSpacing(8)
        self._charts = AnalysisCharts()
        self._charts.item_picked.connect(self._on_chart_item_picked)
        self._charts.passives_requested.connect(self._find_passives)
        self._charts.open_tree_requested.connect(lambda: self._navigate("tree") if self._navigate else None)
        charts_layout.addWidget(self._charts)
        self._charts_host.setVisible(False)
        self.column.addWidget(self._charts_host)
        self._passives_running = False
        self._slot_links = False  # set by the Build page, where the Slots tab exists (E3)

        def section(title: str, caption: str = "") -> tuple[QWidget, QVBoxLayout]:
            host = QWidget()
            layout = QVBoxLayout(host)
            layout.setContentsMargins(0, theme.SECTION_GAP, 0, 0)
            layout.setSpacing(0)
            heading = QLabel(title)
            heading.setObjectName("sectionHeading")
            layout.addWidget(heading)
            if caption:
                note = QLabel(caption)
                note.setObjectName("helperText")
                note.setWordWrap(True)
                layout.addWidget(note)
            layout.addSpacing(8)
            host.setVisible(False)
            host.heading = heading  # type: ignore[attr-defined]
            return host, layout

        # --- current focus and next actions --------------------------------------------------
        self._overview_host = QWidget()
        overview = QVBoxLayout(self._overview_host)
        overview.setContentsMargins(0, 0, 0, 0)
        overview.setSpacing(0)
        self._focus_card = QWidget()  # kept as an attribute name; no longer a card
        self._focus_card.setObjectName("analysisFocus")
        focus = QVBoxLayout(self._focus_card)
        # A section gap above: it follows the "Measured in PoB…" note and used to sit glued to it.
        focus.setContentsMargins(0, theme.SECTION_GAP, 0, 0)
        focus.setSpacing(2)
        self._focus_title = QLabel("Current focus")
        self._focus_title.setObjectName("helperText")
        self._focus_headline = QLabel("")
        self._focus_headline.setObjectName("focusHeadline")
        self._focus_headline.setWordWrap(True)
        self._focus_detail = QLabel("")
        self._focus_detail.setObjectName("leadText")
        self._focus_detail.setWordWrap(True)
        for widget in (self._focus_title, self._focus_headline, self._focus_detail):
            focus.addWidget(widget)
        overview.addWidget(self._focus_card)
        self._actions_card = QWidget()
        self._actions_card.setObjectName("analysisActions")
        actions_host = QVBoxLayout(self._actions_card)
        actions_host.setContentsMargins(0, theme.SECTION_GAP, 0, 0)
        actions_host.setSpacing(0)
        actions_title = QLabel("Next actions")
        actions_title.setObjectName("sectionHeading")
        actions_host.addWidget(actions_title)
        actions_host.addSpacing(8)
        self._actions_group = SettingsGroup()
        actions_host.addWidget(self._actions_group)
        overview.addWidget(self._actions_card)
        self._action_labels: list[Any] = []
        self._overview_host.setVisible(False)
        self.column.addWidget(self._overview_host)

        # --- E3: where to look first, from the slot check --------------------------------------------------
        self._where_host, where_layout = section("Where to look first", WHERE_TO_LOOK_CAPTION)
        self._where_all = make_button("All slots", "tertiary", compact=True)
        self._where_all.setAccessibleName("Open all slots")
        self._where_all.clicked.connect(lambda _checked=False: self.slot_requested.emit(""))
        heading_row = QHBoxLayout()
        heading_row.setContentsMargins(0, 0, 0, 0)
        where_heading = self._where_host.heading  # type: ignore[attr-defined]
        where_layout.removeWidget(where_heading)
        heading_row.addWidget(where_heading, 1)
        heading_row.addWidget(self._where_all, 0, Qt.AlignmentFlag.AlignVCenter)
        where_layout.insertLayout(0, heading_row)
        self._where_group = SettingsGroup()
        where_layout.addWidget(self._where_group)
        self._where_note = QLabel("")
        self._where_note.setObjectName("bodyText")
        self._where_note.setWordWrap(True)
        where_layout.addWidget(self._where_note)
        self._where_rows: list[SettingsRow] = []
        self.column.addWidget(self._where_host)

        # --- strongest measured responses ------------------------------------------------------
        self._strongest_host, strongest_layout = section("Strongest measured responses")
        self._strongest_title = self._strongest_host.heading  # type: ignore[attr-defined]
        self._tiles: list[_ResponseRow] = []
        self._strongest_group = SettingsGroup()
        strongest_layout.addWidget(self._strongest_group)
        self._strongest_note = QLabel("")
        self._strongest_note.setObjectName("helperText")
        self._strongest_note.setWordWrap(True)
        self._strongest_note.setContentsMargins(0, 8, 0, 0)
        strongest_layout.addWidget(self._strongest_note)
        self.column.addWidget(self._strongest_host)
        # Lead with measured responses, then the actionable issue and priorities.
        # E3 (Build › Summary): what is wrong and what to do first, then where to look, above the charts.
        for widget in (self._overview_host, self._where_host):
            self.column.removeWidget(widget)
            self.column.insertWidget(self.column.indexOf(self._charts_host), widget)
        self._measurement_details = Disclosure("Evidence & limitations")

        # --- build health --------------------------------------------------------------------------
        self._health_host, health_layout = section("Build health")
        self._health_group = SettingsGroup()
        health_layout.addWidget(self._health_group)
        self._health_lines: list[_HealthLine] = []
        self._measurement_details.add_widget(self._health_host)

        # --- analysis coverage -----------------------------------------------------------------------
        self._coverage_host, coverage_layout = section("Analysis coverage")
        self._coverage_lines = QVBoxLayout()
        self._coverage_lines.setContentsMargins(0, 0, 0, 0)
        self._coverage_lines.setSpacing(4)
        coverage_layout.addLayout(self._coverage_lines)
        self._measurement_details.add_widget(self._coverage_host)

        # --- upgrade opportunities and details ------------------------------------------------------------
        self._list = QListWidget()
        self._list.setAccessibleName("Upgrade opportunities")
        self._list.setWordWrap(True)
        self._list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._list.setMinimumWidth(190)
        self._detail = QTextEdit()
        self._detail.setAccessibleName("Upgrade opportunity details")
        self._detail.setReadOnly(True)
        # Text wraps to the pane; the page never needs a horizontal scrollbar.
        self._detail.setLineWrapMode(QTextEdit.LineWrapMode.WidgetWidth)
        self._detail.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        splitter = QSplitter()
        splitter.addWidget(self._list)
        splitter.addWidget(self._detail)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 3)
        splitter.setChildrenCollapsible(False)
        splitter.setFixedHeight(380)

        # Advanced actions: quiet by default, and the two exports only appear with the measurement details.
        self._slot_selected = False
        self._details_toggle = ThemedCheckBox("Show measurement details")
        self._details_toggle.setObjectName("advancedToggle")
        self._details_toggle.toggled.connect(self._on_details_toggled)
        self._copy_btn = make_button("Copy search details", "tertiary", compact=True)
        self._copy_btn.clicked.connect(self._copy_intent)
        self._export_btn = make_button("Export as JSON", "tertiary", compact=True)
        self._export_btn.clicked.connect(self._export_json)
        self._export_btn.setEnabled(False)
        footer = QHBoxLayout()
        footer.setContentsMargins(0, 0, 0, 0)
        footer.setSpacing(theme.SPACE_SM)
        footer.addWidget(self._details_toggle)
        footer.addStretch(1)
        footer.addWidget(self._copy_btn)
        footer.addWidget(self._export_btn)
        self._set_copy_available(False)

        # Nothing to browse before the first analysis: no empty list, no empty detail pane.
        self._body = QWidget()
        body = QVBoxLayout(self._body)
        body.setContentsMargins(0, theme.SECTION_GAP, 0, 0)
        body.setSpacing(0)
        self._upgrade_heading = QLabel("Upgrade opportunities")
        self._upgrade_heading.setObjectName("sectionHeading")
        body.addWidget(self._upgrade_heading)
        body.addSpacing(8)
        # UF-05 (board F 1): one line from the Upgrades slot map, and the way there.
        self._upgrades_line = QLabel("")
        self._upgrades_line.setObjectName("bodyText")
        self._upgrades_line.setWordWrap(True)
        self._open_upgrades_btn = make_button("Open Upgrades", "secondary", compact=True)
        self._open_upgrades_btn.clicked.connect(lambda: self._navigate("upgrades") if self._navigate else None)
        upgrades_row = QHBoxLayout()
        upgrades_row.setContentsMargins(0, 0, 0, 0)
        upgrades_row.setSpacing(theme.SPACE_SM)
        upgrades_row.addWidget(self._upgrades_line, 1)
        upgrades_row.addWidget(self._open_upgrades_btn, 0, Qt.AlignmentFlag.AlignTop)
        self._upgrades_host = QWidget()
        self._upgrades_host.setLayout(upgrades_row)
        body.addWidget(self._upgrades_host)
        body.addSpacing(8)
        body.addWidget(splitter)
        body.addSpacing(8)
        body.addLayout(footer)
        self._body.setVisible(False)
        self.column.addWidget(self._body)
        self.column.addWidget(self._measurement_details)
        self.finish()

        self._list.currentRowChanged.connect(self._show_slot)
        started = getattr(controller, "build_analysis_started", None) or controller.analysis_started
        started.connect(self._on_started)
        controller.analysis_progress.connect(self._on_progress)
        controller.analysis_finished.connect(self.show_result)
        controller.analysis_error.connect(self._on_error)
        controller.analysis_stale.connect(self._on_stale)
        for name in ("build_changed", "baseline_state_changed"):
            signal = getattr(controller, name, None)
            if signal is not None:
                signal.connect(lambda *_args: self._refresh_chrome())
        slot_map_changed = getattr(controller, "upgrade_slot_map_changed", None)
        if slot_map_changed is not None:
            slot_map_changed.connect(lambda *_args: self._on_slot_map_changed())
        self._render_upgrades_line()
        self._refresh_chrome()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        if not self._embedded:
            apply_native_extended_style(self, WindowInteractionPolicy.INTERACTIVE_TOOL)
        self._refresh_chrome()

    # --- state -------------------------------------------------------------------

    @property
    def state(self) -> str:
        return self._state

    def _build_ready(self) -> bool:
        info = getattr(self.controller, "build_info", None)
        return True if info is None else bool(getattr(info, "is_ready", False))

    def _build_name(self) -> str:
        if self._view:
            return str(self._view["build"]["name"])
        return display_name(getattr(getattr(self.controller, "build_info", None), "name", ""))

    def _set_state(self, state: str, detail: str = "") -> None:
        self._state = state
        self._refresh_chrome(detail)

    def _refresh_chrome(self, detail: str = "") -> None:
        """Header, freshness and the action button for the current state. No technical identifiers."""
        build = self._view.get("build") or {}
        from exilelens.app.enemy_context import context_label

        context = build.get("context")
        # Labelled, so "Default" and "Map" say what they are: the PoB loadout and the enemy (as in Settings).
        loadout = build.get("loadout")
        parts = [self._build_name() or "No build loaded", build.get("main_skill"),
                 f"{loadout} loadout" if loadout else "", f"Enemy: {context_label(context)}" if context else ""]
        self._header.setText(" · ".join(str(part) for part in parts if part))
        self._header.setToolTip(str(build.get("source_path") or ""))  # the file path is one hover away, not in the header
        ready = self._build_ready()
        state = self._state
        self._diagnostics_btn.setVisible(state == ERROR and self._navigate is not None)
        self._analyze_btn.setEnabled(ready and state != RUNNING)
        if state == RUNNING:
            self._analyze_btn.setText("Analyzing…")
            self._status.set_value("Analyzing…", "neutral")  # the button already says it: the word stays hidden
            self._status.setToolTip("Analysis runs in the background. Item Check stays available.")
            text = detail or self._progress.text()
            self._progress.setText(self._with_previous_note(text))
        elif state == CURRENT:
            self._analyze_btn.setText("Re-analyze")
            when = time.strftime("%H:%M", time.localtime(self._analyzed_at)) if self._analyzed_at else ""
            self._status.set_value(f"Up to date · analyzed at {when}" if when else "Up to date", "ok")
            self._progress.setText(detail)
        elif state == STALE:
            self._analyze_btn.setText("Re-analyze")
            self._status.set_value("Analysis outdated", "warn")
            self._status.setToolTip("Your build changed after this analysis. Re-analyze to update it.")
            self._progress.setText("Showing the previous analysis. Item Check does not use it until you re-analyze.")
        elif state == ERROR:
            self._analyze_btn.setText("Retry")
            self._status.set_value("Analysis failed", "error")
            previous = " Showing the previous analysis." if self._result is not None else ""
            self._progress.setText(
                f"{detail or 'Path of Building did not finish the analysis'}. Item Check still works.{previous}")
        else:
            self._analyze_btn.setText("Analyze build")
            self._status.set_value("Not analyzed yet" if ready else "No build loaded", "neutral")
            self._progress.setText(_INTRO if ready else "Choose a build on the Overview page first.")
        self._progress.setVisible(bool(self._progress.text()))
        self._status.setVisible(state != RUNNING)
        self._body.setVisible(self._result is not None)
        self._charts_host.setVisible(self._result is not None)
        first_run = state not in (RUNNING, CURRENT, STALE, ERROR) and ready and self._result is None
        self._empty.setVisible(first_run)
        self._analyze_btn.setVisible(not first_run)  # one primary action: the page's own while it is empty

    _PREVIOUS_NOTE = " Showing the previous analysis."

    def _with_previous_note(self, text: str) -> str:
        """While a re-analysis runs, the results below are still the previous run's: say so (the error state does)."""
        text = text.removesuffix(self._PREVIOUS_NOTE)
        if self._result is None or not text:
            return text
        return text.rstrip(".…") + ("…" if text.endswith("…") else ".") + self._PREVIOUS_NOTE

    def _rerun(self) -> None:
        self.controller.submit_analyze_build()

    def _on_started(self, request_id: int) -> None:
        self._set_state(RUNNING, "Starting the analysis…")

    def _on_progress(self, payload: object) -> None:
        if not isinstance(payload, dict) or str(payload.get("kind") or "").startswith("tree"):
            return
        if self._state == RUNNING:
            self._progress.setText(self._with_previous_note(progress_text(payload, self._probe_labels)))

    def _on_error(self, message: str) -> None:
        if self._passives_running:
            self._passives_running = False  # the tree check failed or was cancelled; the button comes back
            self._refresh_passives()
        if self._state != RUNNING:
            return  # an error from another kind of analysis is not this page's failure
        self._set_state(ERROR, str(message or "").strip().rstrip("."))

    def _on_stale(self) -> None:
        # The previous analysis stays readable but is marked; nothing consumes a stale analysis.
        self._set_state(STALE if self._result is not None else IDLE)

    # --- rendering ---------------------------------------------------------------

    def show_result(self, result: dict[str, Any]) -> None:
        if isinstance(result, dict) and (str(result.get("kind") or "").startswith("tree") or result.get("nodes")):
            # A tree analysis shares the signal: it is not a build analysis, but it feeds Best next passives.
            self._passives_running = False
            self._refresh_passives()
            return
        if not isinstance(result, dict) or "slots" not in result:
            return
        # A profile change re-emits the same analysis rescored: it is not a new run, so the time stays.
        run_id = (result.get("request_meta") or {}).get("request_id")
        if self._result is None or run_id is None or run_id != self._run_id or self._state != CURRENT:
            self._analyzed_at = time.time()
        self._run_id = run_id
        self._result = result
        self._view = build_analysis_view(result)
        self._slots = list(all_slot_rows(result))  # the other weapon sets' weapons follow the active set's slots
        self._render_overview_cards()
        self._render_where_to_look()
        self._render_strongest()
        self._render_health()
        self._render_coverage()
        # Rebuilding the list moves its current row through stale indexes: no slot pick may leak out of that.
        blocker = QSignalBlocker(self._list)
        self._list.clear()
        self._has_priorities = bool(self._view["has_priorities"])
        # Row map: the priorities summary, then a heading, then one row per slot in the existing opportunity order.
        self._rows = []
        if self._has_priorities:
            self._list.addItem(QListWidgetItem("Overview"))  # stat priorities and focus for the whole build
            self._rows.append(-1)
        if self._slots:
            heading = QListWidgetItem("UPGRADE OPPORTUNITIES")
            heading.setFlags(Qt.ItemFlag.NoItemFlags)
            font = heading.font()
            font.setPointSizeF(max(font.pointSizeF() - 1.5, 6.0))
            font.setBold(True)
            heading.setFont(font)
            heading.setForeground(QColor(theme.TEXT_MUTED))
            self._list.addItem(heading)
            self._rows.append(-2)
        for index, text in enumerate(slot_row_texts(self._slots)):
            self._list.addItem(QListWidgetItem(text))
            self._rows.append(index)
        blocker.unblock()
        self._export_btn.setEnabled(True)
        self._charts.set_result(result)
        self._refresh_passives()
        if self._rows:
            self._list.setCurrentRow(0 if self._has_priorities else 1)  # priorities first, else the first slot
        else:
            self._show_slot(-1)
        self._set_state(CURRENT)

    # --- charts ------------------------------------------------------------------------------------------------

    def _passives_available(self) -> bool:
        from exilelens.app.modules.registry import FeatureModule, is_enabled

        return (is_enabled(FeatureModule.TREE_TOOLS) and callable(getattr(self.controller, "submit_tree_analysis", None))
                and getattr(self.controller, "tree_view_model", None) is not None)

    def _refresh_passives(self) -> None:
        available = self._passives_available()
        ranked: list[dict[str, Any]] = []
        if available:
            try:
                ranked = list(self.controller.tree_view_model.ranked_rows())
            except Exception:  # noqa: BLE001 - a tree model without a snapshot yet has nothing to rank
                ranked = []
        self._charts.set_passives(ranked, available=available, running=self._passives_running)

    def _find_passives(self) -> None:
        if not self._passives_available():
            return
        if self.controller.submit_tree_analysis(scope="frontier") is not None:
            self._passives_running = True
            self._refresh_passives()

    def _on_chart_item_picked(self, index: int) -> None:
        """The item ring's pick moves the slot list below to the same item."""
        for row, slot_index in enumerate(self._rows):
            if slot_index == index:
                if self._list.currentRow() != row:
                    self._list.setCurrentRow(row)
                return

    def charts(self) -> AnalysisCharts:
        return self._charts

    def upgrades_line(self) -> str:
        return self._upgrades_line.text()

    def enable_slot_links(self) -> None:
        """Build › Summary: the Slots tab sits next door, so actions and slots link to it (E3), and what that tab
        already shows leaves the Summary (E4): the item ring and item card, the slot list with its Open Upgrades line,
        and Strongest measured responses (What moves your build charts the same measurements). The slot list and its
        details move into Evidence & limitations: they still hold the per-slot and weapon-set measurements."""
        self._slot_links = True
        self._charts.set_items_shown(False)
        # The charts now follow the actions and Where to look first: a section gap above their heading.
        self._charts_host.layout().setContentsMargins(0, theme.SECTION_GAP, 0, 0)
        self._upgrade_heading.setText("Measurements by slot")
        self._upgrades_host.setVisible(False)
        self.column.removeWidget(self._body)
        self._measurement_details.add_widget(self._body)
        self._refresh_chrome()
        self._render_strongest()
        self._render_where_to_look()
        if self._result is not None and self._view.get("has_actionable"):
            self._render_overview_cards()

    def _can_open_slots(self) -> bool:
        return self._slot_links

    def _gives_words(self) -> dict[str, str]:
        getter = getattr(self.controller, "upgrade_equipment", None)
        if self._result is None or not callable(getter):
            return {}
        from exilelens.upgrade.service import upgrade_slot_rows

        try:
            return slot_gives_words(self._result, upgrade_slot_rows(getter() or {}))
        except Exception:  # noqa: BLE001 - a test double without equipment
            return {}

    def _render_where_to_look(self) -> None:
        """E3: the slot check's first three slots, what each item gives now, and the way to its search."""
        for row in self._where_rows:
            row.setParent(None)
            row.deleteLater()
        self._where_rows.clear()
        run = self._slot_check()
        words = slot_check_words(run)
        self._slot_status.setText(words)
        self._slot_status.setVisible(bool(words) and self._result is not None)
        if self._result is None or not run or not self._can_open_slots():
            self._where_host.setVisible(False)
            return
        rows = where_to_look(run, self._gives_words())
        for entry in rows:
            helper = " · ".join(part for part in (entry["gives"], entry["room"]) if part)
            widget = SettingsRow(entry["label"], helper)
            button = make_button("Search", "secondary", compact=True)
            button.setAccessibleName(f"Search {entry['label']}")
            button.clicked.connect(lambda _checked=False, slot=entry["slot"]: self.slot_requested.emit(slot))
            widget.add_control(button)
            widget.search_button = button  # type: ignore[attr-defined]
            widget.slot_id = entry["slot"]  # type: ignore[attr-defined]
            self._where_group.add_row(widget)
            self._where_rows.append(widget)
        status = str(run.get("status") or "")
        if rows:
            note = ""
        elif status == "RUNNING":
            note = f"Checking your slots ({run.get('checked', 0)} of {run.get('total', 0)})…"
        elif status == "DONE":
            note = "No slot stands out: a better item anywhere adds little that Path of Building measures."
        else:
            note = ""
        self._where_note.setText(note)
        self._where_note.setVisible(bool(note))
        self._where_group.setVisible(bool(rows))
        self._where_host.setVisible(bool(rows or note))

    def where_rows(self) -> list[SettingsRow]:
        return list(self._where_rows)

    def slot_check_status(self) -> str:
        return self._slot_status.text() if not self._slot_status.isHidden() else ""

    def _on_slot_map_changed(self) -> None:
        self._render_upgrades_line()
        self._render_where_to_look()
        if self._result is not None and self._view.get("has_actionable"):
            self._render_overview_cards()  # the actions' slot links follow the check
        if self._slot_selected:  # a weapon's "FROM UPGRADES" line may have appeared
            self._show_slot(self._list.currentRow())

    def _slot_check(self) -> dict[str, Any]:
        """The cached Upgrades slot check (weapon analysis stage 3); empty without the Upgrades runtime."""
        getter = getattr(self.controller, "slot_check_state", None)
        try:
            return dict((getter() or {}).get("slots") or {}) if callable(getter) else {}
        except Exception:  # noqa: BLE001 - a test double without the Upgrades runtime
            return {}

    def _render_upgrades_line(self) -> None:
        getter = getattr(self.controller, "slot_check_state", None)
        try:
            run = dict((getter() or {}).get("slots") or {}) if callable(getter) else {}
        except Exception:  # noqa: BLE001 - a test double without the Upgrades runtime
            run = {}
        status = str(run.get("status") or "")
        if status == "DONE" and run.get("summary"):
            text = str(run["summary"])
        elif status == "RUNNING":
            text = f"Upgrades is checking your slots ({run.get('checked', 0)} of {run.get('total', 0)})."
        else:
            text = "Upgrades shows which slots are worth a trade search."
        self._upgrades_line.setText(text)
        self._upgrades_host.setVisible(bool(getter) and self._navigate is not None and not self._slot_links)

    def _render_strongest(self) -> None:
        tiles = self._view.get("tiles") or []
        while len(self._tiles) < len(tiles):
            row = _ResponseRow()
            self._tiles.append(row)
            self._strongest_group.add_row(row)
        for index, row in enumerate(self._tiles):
            row.setVisible(index < len(tiles))
            if index < len(tiles):
                row.set_tile(tiles[index])
        self._strongest_note.setText("Measured in PoB at the tested amounts; in-game results may differ.")
        self._strongest_note.setToolTip(f"{self._view.get('basis')} {self._view.get('caveat')}".strip())
        self._strongest_host.setVisible(bool(tiles) and not self._slot_links)

    def _render_health(self) -> None:
        rows = self._view.get("health") or []
        while len(self._health_lines) < len(rows):
            line = _HealthLine()
            self._health_lines.append(line)
            self._health_group.add_row(line)
        for index, line in enumerate(self._health_lines):
            line.setVisible(index < len(rows))
            if index < len(rows):
                line.set_row(rows[index])
        self._health_host.setVisible(bool(rows))

    def _render_coverage(self) -> None:
        while self._coverage_lines.count():
            item = self._coverage_lines.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()
        summary = self._view.get("coverage_summary") or {}
        label = str(summary.get("label") or "")
        self._coverage_host.heading.setText(f"Analysis coverage · {label}" if label else "Analysis coverage")  # type: ignore[attr-defined]
        lines = [summary.get("summary", ""), *summary.get("notes", []), *(self._view.get("coverage") or [])]
        for line in lines:
            if line:
                text = QLabel(str(line))
                text.setObjectName("bodyText")
                text.setWordWrap(True)
                text.setMaximumWidth(680)
                self._coverage_lines.addWidget(text)
        self._coverage_host.setVisible(bool(self._view.get("has_priorities") or lines))

    def _render_overview_cards(self) -> None:
        for row in self._action_labels:
            row.setParent(None)
            row.deleteLater()
        self._action_labels.clear()
        view = self._view
        if not view.get("has_actionable"):
            self._overview_host.setVisible(False)
            return
        focus = view["focus"]
        self._focus_title_raw = str(focus["title"])  # the view model's wording; the page shows sentence case
        self._focus_title.setText(self._focus_title_raw.capitalize())
        self._focus_card.setProperty("issue", bool(focus["issue"]))
        self._focus_headline.setText(_present(focus["headline"]))
        self._focus_detail.setText(focus["detail"])
        self._focus_detail.setVisible(False)
        self._focus_headline.setToolTip(focus["detail"])
        actions = (view.get("actions") or [])[:3]
        links = action_links(self._result, self._slot_check()) if self._can_open_slots() else []
        for index, action in enumerate(actions):
            row = _ActionRow(action["number"], action["title"], action["summary"], bool(action["fix"]))
            row.setObjectName("settingsRow")
            link = links[index] if index < len(links) else None
            if link is not None:
                row.set_link(link["words"], link["label"], lambda slot=link["slot"]: self.slot_requested.emit(slot))
            self._actions_group.add_row(row)
            self._action_labels.append(row)
        if not actions:
            row = _ActionRow("", "No action could be established from this analysis.", "", False)
            self._actions_group.add_row(row)
            self._action_labels.append(row)
        self._overview_host.setVisible(True)

    def strongest_text(self) -> list[str]:
        return [tile.text() for tile in self._tiles if not tile.isHidden()]

    def focus_text(self) -> list[str]:
        return [getattr(self, "_focus_title_raw", self._focus_title.text()), self._focus_headline.text(), self._focus_detail.text()] if not self._overview_host.isHidden() else []

    def actions_text(self) -> list[str]:
        return [row.text() for row in self._action_labels]

    def health_text(self) -> list[str]:
        return [line.text() for line in self._health_lines if not line.isHidden()]

    def coverage_text(self) -> list[str]:
        texts = [self._coverage_host.heading.text()]  # type: ignore[attr-defined]
        for index in range(self._coverage_lines.count()):
            item = self._coverage_lines.itemAt(index)
            if item.widget() is not None:
                texts.append(item.widget().text())
        return texts

    def _heading(self, title: str, note: str = "") -> str:
        extra = f" <span style='color:{theme.TEXT_MUTED};font-weight:400'>— {_esc(note)}</span>" if note else ""
        return f"<p style='margin:12px 0 3px 0;color:{theme.TEXT_MUTED};font-weight:700'>{_esc(title)}{extra}</p>"

    def _priorities_html(self) -> str:
        """The Overview: what changed, build health, stat priorities, stat focus, coverage. Details stay behind the toggle."""
        view = self._view
        muted, text, good = theme.TEXT_MUTED, theme.TEXT, theme.OK
        out: list[str] = []
        if view.get("changes"):
            out.append(self._heading("WHAT CHANGED", "since your previous analysis"))
            out.extend(f"<p style='margin:0 0 3px 0;color:{text}'>{_esc(line)}</p>" for line in view["changes"])
        if view.get("ladders"):
            out.append(self._heading("STAT PRIORITIES", "strongest measured responses, each at its tested amount"))
        for ladder in view.get("ladders") or []:
            out.append(f"<p style='margin:6px 0 1px 0;color:{muted};font-weight:700'>{_esc(ladder['title'])}</p>")
            out.append("<table cellspacing='0' cellpadding='2' width='100%'>")
            for row in ladder["rows"]:
                curve = f"<span style='color:{muted}'>{_esc(row['curve'])}</span>" if row.get("curve") else ""
                out.append(
                    f"<tr><td width='18' style='color:{muted}'>{row['position']}.</td><td style='color:{text}'>{_esc(row['change'])}</td>"
                    f"<td align='right' width='64'><b style='color:{good}'>{_esc(row['response'])}</b></td>"
                    f"<td style='padding-left:10px'>{curve}</td></tr>"
                )
            out.append("</table>")
        if not view.get("ladders"):
            out.append(f"<p style='color:{text}'>No measured response among the tested stats.</p>")
        if view.get("packages"):
            out.append(self._heading("STAT FOCUS", "each stat keeps its own measured result; they are not added together"))
        for package in view.get("packages") or []:
            out.append(f"<p style='margin:6px 0 1px 0;color:{muted};font-weight:700'>{_esc(package['title'])}</p>")
            for stat in package["stats"]:
                out.append(f"<p style='margin:0 0 2px 0;color:{text}'>{_esc(stat['change'])} "
                           f"<span style='color:{muted}'>· {_esc(stat['evidence'])}</span></p>")
        if self._details_toggle.isChecked():
            out.append(self._heading("MEASUREMENT DETAILS"))
            for line in [*(view.get("curve_details") or []), *(view.get("breakpoint_details") or []),
                         *(view.get("package_details") or []), *(view.get("details") or [])]:
                out.append(f"<p style='margin:0 0 3px 0;color:{muted}'>{_esc(line)}</p>")
        out.append(f"<p style='margin:14px 0 0 0;color:{muted}'>{_esc(view.get('coverage_basis'))}</p>")
        return "".join(out)

    def _slot_index(self, row: int) -> int:
        """Slot index for a list row, or -1 for the priorities summary, the heading, or no row."""
        return self._rows[row] if 0 <= row < len(self._rows) and self._rows[row] >= 0 else -1

    def _section(self, title: str, lines: list[str], *, muted: bool = False, bullets: bool = True) -> str:
        if not lines:
            return ""
        colour = theme.TEXT_MUTED if muted else theme.TEXT
        mark = "• " if bullets else ""
        body = "".join(f"<p style='margin:0 0 3px 0;color:{colour}'>{mark}{_esc(line)}</p>" for line in lines)
        return f"<p style='margin:12px 0 3px 0;color:{theme.TEXT_MUTED};font-weight:700'>{_esc(title)}</p>{body}"

    def _slot_html(self, slot: dict[str, Any]) -> str:
        view = build_slot_view(self._result or {}, slot)
        base = f" <span style='color:{theme.TEXT_MUTED}'>· {_esc(view['item_base'])}</span>" if view["item_base"] else ""
        place = " · ".join(part for part in (view["slot"], view["summary"]) if part)
        summary = f"<p style='margin:0 0 2px 0;color:{theme.TEXT_MUTED}'>{_esc(place)}</p>"
        out = [
            f"<p style='margin:0 0 3px 0;color:{theme.TEXT_MUTED};font-weight:700'>CURRENT ITEM</p>",
            f"<p style='margin:0 0 2px 0;color:{theme.TEXT_EMPHASIS};font-weight:700'>{_esc(view['item_name'])}{base}</p>",
            summary,
            self._section("WHY THIS SLOT MATTERS", view["why"]),
            self._section("USEFUL STATS", [" · ".join(view["useful_stats"])] if view["useful_stats"] else [], bullets=False),
            self._section("MEASURED ON THIS SLOT", view["measured"]),
            self._section("FROM UPGRADES", [line] if (line := upgrades_room_line(slot, self._slot_check())) else [], bullets=False),
            self._section("LIMITATIONS", view["limitations"], bullets=False),
        ]
        if self._details_toggle.isChecked():
            out.append(self._section("MORE REASONS", view["why_more"], muted=True))
            out.append(self._section("MEASUREMENT DETAILS", view["details"], muted=True, bullets=False))
        return "".join(out)

    def _show_slot(self, row: int) -> None:
        if 0 <= row < len(self._rows) and self._rows[row] == -1:
            self._set_copy_available(False)
            self._detail.setHtml(self._priorities_html())
            return
        index = self._slot_index(row)
        if index < 0:
            self._set_copy_available(False)
            self._detail.clear()
            return
        self._set_copy_available(True)
        self._detail.setHtml(self._slot_html(self._slots[index]))
        if self._charts.selected_index() != index:
            self._charts.pick(index)  # the item ring follows the list's pick

    def _current_intent(self) -> dict[str, Any]:
        index = self._slot_index(self._list.currentRow())
        return (self._slots[index].get("search_intent") or {}) if index >= 0 else {}

    def _notify(self, text: str) -> None:
        self._progress.setText(text)
        self._progress.setVisible(True)

    def _on_details_toggled(self, _checked: bool) -> None:
        self._refresh_advanced()
        self._show_slot(self._list.currentRow())

    def _refresh_advanced(self) -> None:
        """Copy Search Intent and Export JSON are advanced: offered only alongside the measurement details."""
        advanced = self._details_toggle.isChecked()
        for row in self._tiles:
            row.note.setVisible(advanced and bool(row.note.text()))
        self._focus_detail.setVisible(advanced and bool(self._focus_detail.text()))
        self._copy_btn.setVisible(advanced and self._slot_selected)
        self._export_btn.setVisible(advanced)

    def _set_copy_available(self, available: bool) -> None:
        self._slot_selected = available  # Search Intent belongs to a slot, not to the priorities row
        self._copy_btn.setEnabled(available)
        self._refresh_advanced()

    def _copy_intent(self) -> None:
        intent = self._current_intent()
        QApplication.clipboard().setText(json.dumps(intent, indent=2))
        self._notify("Search Intent copied to the clipboard.")

    def _export_json(self) -> None:
        if self._result is None:
            return
        QApplication.clipboard().setText(json.dumps(self._result, indent=2, default=str))
        self._notify("Full analysis copied to the clipboard as JSON.")
