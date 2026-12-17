"""State builders for ``ui_visual_qa.py``. Each takes the harness and leaves the window in that state."""

from __future__ import annotations


def _overview(state: str, **kw):
    def build(h):
        h.set_state(state, **kw)
        h.window.navigate("overview")
    return build


def _page(page: str, state: str = "ready"):
    def build(h):
        h.set_state(state)
        h.window.navigate(page)
    return build


def _settings(section: str | None, *, state: str = "ready", update=None, patreon=None, consent: bool = False, linking: bool = True):
    def build(h):
        h.set_state(state)
        h.cloud.patreon.is_available = linking
        h.patreon("not_connected")
        h.update("unchecked", "")
        if update:
            h.update(*update[:2], **(update[2] if len(update) > 2 else {}))
        if patreon:
            h.patreon(patreon[0], **(patreon[1] if len(patreon) > 1 else {}))
        h.window.navigate("settings")
        h.scroll_settings(section)
    return build


def _diagnostics(state: str, *, advanced: bool = False, mode: str = "events", scroll: str | None = None, notes: str = ""):
    def build(h):
        h.set_state(state)
        h.window.navigate("diagnostics")
        page = h.window._diagnostics
        page._advanced.set_expanded(advanced)
        page._repro_notes.setPlainText(notes)
        page._set_viewer_mode(mode)
        h.app.processEvents()
        bar = page.scroll.verticalScrollBar()
        bar.setValue(0)
        if scroll == "__bottom__":
            h.app.processEvents()
            bar.setValue(bar.maximum())
        elif scroll == "__report__":
            h.app.processEvents()
            zone = page._help_zone
            bar.setValue(max(0, zone.mapTo(page.scroll.widget(), zone.rect().topLeft()).y() - 12))
        h.app.processEvents()
    return build


def _analysis(kind: str):
    def build(h):
        h.set_state("ready")
        page = h.window._analysis
        controller = h.controller
        from exilelens.ui.analysis_window import IDLE

        page._result = None  # states are independent: drop whatever the previous analyze state left behind
        page._set_state(IDLE)
        controller.last_analysis = lambda: None  # type: ignore[method-assign]
        if kind != "empty":
            from tests.test_analysis_charts import chart_analysis
            from tests.test_r1_analyze_build_ui import realistic_analysis

            result = chart_analysis() if kind == "charts" else realistic_analysis()
            controller.last_analysis = lambda: result  # type: ignore[method-assign]
            controller.analysis_finished.emit(result)
            if kind == "stale":
                controller.analysis_stale.emit()
            elif kind == "running":
                controller.build_analysis_started.emit(2)
            elif kind == "error":
                controller.build_analysis_started.emit(2)
                controller.analysis_error.emit("Path of Building did not finish the analysis")
        h.window.navigate("build_analysis")
        h.app.processEvents()
        page.scroll.verticalScrollBar().setValue(0)
    return build


def _build_slots(kind: str):
    """Build › Slots & upgrades, after an analysis ("analyzed") or before one ("empty")."""
    def build(h):
        _analysis("results" if kind == "analyzed" else "empty")(h)
        h.window.navigate("build_slots")
        h.app.processEvents()
        h.window._upgrades.scroll.verticalScrollBar().setValue(0)
    return build


def _build_summary_checked(h):
    """Build › Summary after the analysis and the slot check: Where to look first and the actions' slot links (E3)."""
    _analysis("results")(h)
    from tests.test_build_slots import EQUIPMENT
    from tests.test_build_summary import RUN, _actionable

    controller = h.controller
    controller.upgrade_equipment = lambda: EQUIPMENT  # type: ignore[method-assign]
    controller.slot_check_state = lambda: {"slots": RUN, "jewels": {}}  # type: ignore[method-assign]
    page = h.window._analysis
    page.show_result(_actionable())
    h.window.navigate("build_summary")
    h.app.processEvents()
    page.scroll.verticalScrollBar().setValue(0)


def _build_slots_measured(*, check: bool, open_slot: str = ""):
    """Build › Slots & upgrades with gear, a current analysis and (``check``) a finished slot check (E2)."""
    def build(h):
        _analysis("results")(h)
        from tests.test_build_slots import _controller

        fake = _controller(check=check)
        controller = h.controller
        context = controller.upgrade_context
        controller.upgrade_equipment = fake.upgrade_equipment  # type: ignore[method-assign]
        controller.upgrade_context = lambda: {**context(), "analysis_current": True}  # type: ignore[method-assign]
        controller.last_analysis = lambda: fake.result  # type: ignore[method-assign]
        controller.slot_check_state = fake.slot_check_state  # type: ignore[method-assign]
        controller.submit_upgrade_search = lambda *_a, **_k: 1  # type: ignore[method-assign]  # measuring, never answers
        page = h.window._upgrades
        page.show_list()
        h.window.navigate("build_slots")
        if open_slot:
            row = next(row for row in page.slot_rows() if row.slot_data["slot"] == open_slot)
            row.search_button.click()
        h.app.processEvents()
        page.scroll.verticalScrollBar().setValue(0)
    return build


import time as _time

_GRACE_UNTIL = int(_time.mktime((2026, 10, 10, 12, 0, 0, 0, 0, -1)))

def _versions() -> tuple[str, str, str]:
    """Remote versions relative to the version this checkout ships (older / same / newer), never frozen numbers."""
    from exilelens import __version__

    parts = [int(part) for part in __version__.split(".")[:2] if part.isdigit()] + [0, 0]
    major, minor = parts[0], parts[1]
    older = f"{major}.{minor - 1}.0" if minor else f"{max(major - 1, 0)}.9.0"
    return older, __version__, f"{major}.{minor + 1}.0"


_OLDER, _INSTALLED, _NEWER = _versions()


STATE_REGISTRY = {
    "overview-consent": lambda h: (h.set_state("setup"), h.consent_card(True), h.window.navigate("overview")),
    "settings-general": _settings(None),
    "settings-privacy": _settings("Privacy"),
    "settings-updates-ahead": _settings("Updates", update=("ahead", _OLDER)),
    "settings-updates-current": _settings("Updates", update=("current", _INSTALLED)),
    "settings-updates-available": _settings("Updates", update=("available", _NEWER)),
    "settings-updates-downloading": _settings("Updates", update=("available", _NEWER, {"download": "downloading", "percent": 42})),
    "settings-updates-ready": _settings("Updates", update=("available", _NEWER, {"download": "ready"})),
    "settings-updates-failed": _settings("Updates", update=("failed", "")),
    "settings-patreon-not-linked": _settings("Updates"),
    "settings-patreon-linking": _settings("Updates", patreon=("linking",)),
    "settings-patreon-linking-code": _settings("Updates", patreon=("linking", {"link_code": "K7M-2QX"})),
    "settings-patreon-active": _settings("Updates", update=("ahead", _OLDER), patreon=("active",)),
    "settings-patreon-not-eligible": _settings("Updates", patreon=("not_eligible",)),
    "settings-patreon-grace": _settings("Updates", patreon=("offline_grace", {"expires_at": _GRACE_UNTIL})),
    "settings-patreon-expired": _settings("Updates", patreon=("expired",)),
    "settings-patreon-reconnect": _settings("Updates", patreon=("reconnect_required",)),
    "settings-patreon-unavailable": _settings("Updates", patreon=("service_unavailable",)),
    "settings-supporter": _settings("__supporter__"),
    "settings-overlay": _settings("Overlay"),
    "settings-overlay-supporter": _settings("Overlay", patreon=("active",)),
    "settings-supporter-unavailable": _settings("__supporter__", linking=False),
    "settings-updates-top": _settings("Updates", update=("ahead", _OLDER)),
    "settings-supporter-active": _settings("__supporter__", update=("ahead", _OLDER), patreon=("active",)),
    "settings-supporter-grace": _settings("__supporter__", patreon=("offline_grace", {"expires_at": _GRACE_UNTIL})),
    "settings-pob-down": _settings(None, state="disconnected"),
    "settings-pob-setup": _settings(None, state="setup"),
    "settings-pob-attention": _settings(None, state="attention"),
    "settings-reset": _settings("__bottom__"),
    "overview-ready": _overview("ready"),
    "overview-setup": _overview("setup"),
    "overview-pob-missing": _overview("pob-missing"),
    "overview-connecting": _overview("connecting"),
    "overview-disconnected": _overview("disconnected"),
    "overview-attention": _overview("attention"),
    "overview-build-failed": _overview("build-failed"),
    "settings-top": _page("settings"),
    "diagnostics-healthy": _page("diagnostics", "ready"),
    "diagnostics-degraded": _page("diagnostics", "disconnected"),
    "diagnostics-report": _diagnostics("disconnected", scroll="__report__", notes="Shift + C does nothing since Path of Building closed while I was changing gear."),
    "diagnostics-advanced-collapsed": _diagnostics("disconnected", scroll="__bottom__"),
    "diagnostics-advanced": _diagnostics("disconnected", advanced=True, scroll="__bottom__"),
    "diagnostics-advanced-report": _diagnostics("disconnected", advanced=True, mode="report", scroll="__bottom__"),
    "diagnostics-healthy-advanced": _diagnostics("ready", advanced=True, scroll="__bottom__"),
    "analyze-empty": _analysis("empty"),
    "analyze-results": _analysis("results"),
    "analyze-charts": _analysis("charts"),
    "analyze-stale": _analysis("stale"),
    "analyze-running": _analysis("running"),
    "analyze-error": _analysis("error"),
    "build-slots-empty": _build_slots("empty"),
    "build-slots": _build_slots("analyzed"),
    "build-summary-checked": _build_summary_checked,
    "build-slots-gives": _build_slots_measured(check=False),
    "build-slots-checked": _build_slots_measured(check=True),
    "build-slot-open": _build_slots_measured(check=True, open_slot="Ring 1"),
}
