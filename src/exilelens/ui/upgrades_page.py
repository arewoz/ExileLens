"""Upgrades page (UF-01): one trade search for one equipped slot, built from the player's own build.

Two views on one page. The slot list (equipped armour and jewellery first, weapons after, jewels on demand) and
the slot page: what the search asks for (neutral weight bars), what a replacement must keep, the stricter-minimum
switch, and the link to the official trade site. PoB runs the generator on the worker lane (the controller's
scheduler, below Item Check and Analyze Build); composing the search and the link is pure and runs here.

Nothing on this page contacts the trade site. The player opens the link in their own browser.
"""

from __future__ import annotations

from typing import Any, Callable

from PySide6.QtCore import QRectF, QSize, Qt, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QPainter
from PySide6.QtWidgets import QApplication, QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout, QWidget

from exilelens.ui import theme
from exilelens.ui.components import SegmentedControl, StatusValue, make_button, make_link_button
from exilelens.ui.dashboard_widgets import ColumnPage, Notice, SettingsGroup, SettingsRow, ThemedSwitch, WrapLabel, set_property
from exilelens.upgrade.search_intent import MODE_LABELS, MODES
from exilelens.upgrade.service import (
    DEFAULT_MODE,
    compose_search,
    jewel_slot_rows,
    slot_label,
    upgrade_slot_rows,
)
from exilelens.upgrade.view import (
    BEAT_CURRENT_HELPER,
    FIX_MINIMUM_HELPER,
    INTRO,
    SORT_HINT,
    failure_state,
    minimum_text,
    state_text,
    weight_value_text,
)

LIST, SLOT = "LIST", "SLOT"
IDLE, RUNNING, READY, FAILED, STALE = "IDLE", "RUNNING", "READY", "FAILED", "STALE"
_MAX_WEIGHT_ROWS = 12


class WeightBar(QWidget):
    """A neutral grey bar (owner decision 8): the share of the largest weight, never a colour judgement."""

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
        self.value = QLabel(weight_value_text(float(row.get("weight") or 0.0)))
        self.value.setObjectName("measureValue")
        self.value.setFixedWidth(theme.scaled_px(56))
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

        # --- header: mode switch -------------------------------------------------------------
        self._mode_switch = SegmentedControl([(mode, MODE_LABELS[mode]) for mode in MODES])
        self._mode_switch.set_current_value(self._mode)
        self._mode_switch.setAccessibleName("Search mode")
        self._mode_switch.changed.connect(self._on_mode_changed)
        self.header.actions.addWidget(self._mode_switch)
        self._header = self.header.subtitle_label
        self._header.setVisible(True)
        self._header.setWordWrap(True)
        self.column.setSpacing(theme.SECTION_GAP)

        self._intro = WrapLabel(INTRO)
        self._intro.setObjectName("bodyText")
        self._intro.setMaximumWidth(640)
        self.column.addWidget(self._intro)

        self._page_notice = Notice("", "plain")
        self._page_notice.setVisible(False)
        self.column.addWidget(self._page_notice)

        # --- list view -----------------------------------------------------------------------
        self._list_host = QWidget()
        list_layout = QVBoxLayout(self._list_host)
        list_layout.setContentsMargins(0, 0, 0, 0)
        list_layout.setSpacing(theme.SECTION_GAP)
        self._gear_host, gear_layout = _section("Equipped", "Armour and jewellery first. Pick a slot to build its search.")
        self._gear_group = SettingsGroup()
        gear_layout.addWidget(self._gear_group)
        list_layout.addWidget(self._gear_host)
        self._jewel_host, jewel_layout = _section("Jewels", "Socketed jewels are checked on demand.")
        self._jewel_toggle = make_button("Check jewels", "secondary", compact=True)
        self._jewel_toggle.clicked.connect(self._toggle_jewels)
        jewel_layout.addLayout(self._button_line(self._jewel_toggle))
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
        slot_layout.addLayout(top)

        self._slot_notice = Notice("", "plain")
        self._slot_notice.setVisible(False)
        self._notice_button = make_button("", "secondary", compact=True)
        self._notice_button.clicked.connect(self._on_notice_action)
        self._slot_notice.add_action(self._notice_button)
        slot_layout.addWidget(self._slot_notice)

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
        actions.addLayout(self._button_line(self._open_btn, self._copy_btn))
        self._sort_hint = Notice(SORT_HINT, "info")
        actions.addWidget(self._sort_hint)
        self._copied = QLabel("")
        self._copied.setObjectName("helperText")
        actions.addWidget(self._copied)
        results.addWidget(self._actions_host)

        self._minimum_host, minimum_layout = _section("Minimum")
        self._beat_row = SettingsRow("Only items that beat my current item", BEAT_CURRENT_HELPER)
        self._beat_switch = ThemedSwitch("Only items that beat my current item")
        self._beat_switch.setChecked(True)
        self._beat_switch.toggled.connect(self._on_beat_toggled)
        self._beat_row.add_control(self._beat_switch)
        minimum_group = SettingsGroup()
        minimum_group.add_row(self._beat_row)
        minimum_layout.addWidget(minimum_group)
        self._minimum_line = QLabel("")
        self._minimum_line.setObjectName("helperText")
        self._minimum_line.setWordWrap(True)
        self._minimum_line.setContentsMargins(0, 8, 0, 0)
        minimum_layout.addWidget(self._minimum_line)
        results.addWidget(self._minimum_host)

        self._weights_host, weights_layout = _section(
            "What the search asks for",
            "Weights from Path of Building's own trade search for your build. Longer bar: more of your build per point.",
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
        ):
            signal = getattr(controller, name, None)
            if signal is not None:
                signal.connect(handler)
        self.refresh()

    # --- helpers ----------------------------------------------------------------------------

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

    def refresh(self) -> None:
        context = self._context()
        build = context.get("build") or {}
        name = str(build.get("build_name") or "")
        league = str(context.get("league") or "")
        self._header.setText(" · ".join(part for part in (name, league) if part))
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
        equipment = self.controller.upgrade_equipment() if hasattr(self.controller, "upgrade_equipment") else {}
        self._fill_slots(self._gear_group, self._slot_rows, upgrade_slot_rows(equipment))
        if self._jewels_open:
            self._fill_jewels(equipment)

    def _fill_slots(self, group: SettingsGroup, store: list[SettingsRow], rows: list[dict[str, Any]]) -> None:
        for row in store:
            row.setParent(None)
            row.deleteLater()
        store.clear()
        for slot in rows:
            item = slot["item_name"] or "Empty"
            if slot["weapon_set"] == 2:
                item = f"{item} · weapon set II"
            widget = SettingsRow(slot["label"], item)
            button = make_button("Search", "secondary", compact=True)
            button.setAccessibleName(f"Search {slot['label']}")
            button.clicked.connect(lambda _checked=False, data=dict(slot): self.open_slot(data))
            widget.add_control(button)
            widget.search_button = button  # type: ignore[attr-defined]
            widget.slot_data = slot  # type: ignore[attr-defined]
            group.add_row(widget)
            store.append(widget)

    def slot_rows(self) -> list[SettingsRow]:
        return list(self._slot_rows)

    def jewel_rows(self) -> list[SettingsRow]:
        return list(self._jewel_rows)

    def _toggle_jewels(self) -> None:
        self._jewels_open = not self._jewels_open
        self._jewel_toggle.setText("Hide jewels" if self._jewels_open else "Check jewels")
        if self._jewels_open:
            equipment = self.controller.upgrade_equipment() if hasattr(self.controller, "upgrade_equipment") else {}
            self._fill_jewels(equipment)
        else:
            self._jewel_group.setVisible(False)
            self._jewel_empty.setVisible(False)

    def _fill_jewels(self, equipment: Any) -> None:
        rows = jewel_slot_rows(equipment)
        self._fill_slots(self._jewel_group, self._jewel_rows, rows)
        self._jewel_group.setVisible(bool(rows))
        self._jewel_empty.setVisible(not rows)

    def show_list(self) -> None:
        self._view = LIST
        self.refresh()

    # --- slot view ------------------------------------------------------------------------------

    def open_slot(self, slot: dict[str, Any]) -> None:
        """Show the slot page and start its search (the one active search, owner decision 2)."""
        self._slot = dict(slot)
        self._view = SLOT
        self._list_host.setVisible(False)
        self._slot_host.setVisible(True)
        self._beat_current = True
        self._beat_switch.blockSignals(True)
        self._beat_switch.setChecked(True)
        self._beat_switch.blockSignals(False)
        label = slot.get("label") or slot_label(str(slot.get("slot") or ""))
        self._beat_row.label.setText(f"Only items that beat my current {str(label).lower()}")
        self._beat_switch.setAccessibleName(self._beat_row.label.text())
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
        if state == RUNNING:
            self._slot_status.set_value(f"{mode_label} · measuring in Path of Building…", "neutral")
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
        if self._view == SLOT and self._mode == "FIX_MY_BUILD" and self._state == FAILED and getattr(self, "_notice_key", "") == "NOT_ANALYZED":
            self.search()

    def _on_mode_changed(self, mode: str) -> None:
        if mode not in MODES or mode == self._mode:
            return
        self._mode = mode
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
                league=str(context.get("league") or "Standard"),
                beat_current=self._beat_current,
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
        self._beat_switch.setEnabled(not fix)
        self._beat_row.set_helper(FIX_MINIMUM_HELPER if fix else BEAT_CURRENT_HELPER)
        self._beat_row.set_disabled_look(fix)
        self._minimum_line.setText(minimum_text(view))
        self._sort_hint.setVisible(bool(composed.get("sort_hint")))
        self._copied.setText("")
        self._open_btn.setEnabled(bool(composed.get("url")))
        self._copy_btn.setEnabled(bool(composed.get("url")))

        _clear(self._weights_group.layout())
        weights = list(view.get("weights") or [])
        for row in weights[:_MAX_WEIGHT_ROWS]:
            self._weights_group.add_row(_WeightRow(row))
        hidden = len(weights) - _MAX_WEIGHT_ROWS
        self._weights_more.setText(f"{hidden} smaller weights are in the search too." if hidden > 0 else "")
        self._weights_more.setVisible(hidden > 0)

        _clear(self._floors_group.layout())
        floors = list(view.get("floors") or [])
        for floor in floors:
            self._floors_group.add_row(SettingsRow(floor["text"], "" if floor.get("in_search") else "Not in the trade search"))
        self._floors_host.setVisible(bool(floors))

        _clear(self._targets_group.layout())
        targets = list(view.get("fix_targets") or [])
        for target in targets:
            self._targets_group.add_row(SettingsRow(target["text"]))
        self._targets_host.setVisible(fix and bool(targets))

        notes = []
        if view.get("damage_fallback"):
            notes.append("Your main damage has no Path of Building trade stat; the search weighs combined damage.")
        notes.extend(str(note) for note in view.get("notes") or [] if "truncated" in str(note))
        self._notes.setText(" ".join(notes))
        self._notes.setVisible(bool(notes))

    # --- actions ------------------------------------------------------------------------------------

    def trade_url(self) -> str:
        return str((self._composed or {}).get("url") or "")

    def open_on_trade_site(self) -> None:
        url = self.trade_url()
        if url:
            QDesktopServices.openUrl(QUrl(url))

    def copy_link(self) -> None:
        url = self.trade_url()
        if url:
            QApplication.clipboard().setText(url)
            self._copied.setText("Link copied.")
