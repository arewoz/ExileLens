"""Contracts the desktop UI redesign must keep: overlay styling untouched, privacy copy pinned to the
events contract, one shared status derivation, and the Patreon/Updates wording."""

from __future__ import annotations

import hashlib
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

from exilelens.ui import styles


# --------------------------------------------------------------------------------------- overlay unchanged
# These digests were taken from origin/main before the redesign. The overlay must not pick up dashboard tokens:
# if one of these fails, a dashboard change leaked into the overlay (or the overlay was changed on purpose and the
# digest needs a deliberate update in the same PR).
PRE_REDESIGN_OVERLAY_STYLESHEET_SHA256 = "5155b59ad3c3f6c9db25e398b0a1085f51c0f1b75c56dbb06821828292beeda1"
PRE_REDESIGN_OVERLAY_STYLESHEET_1X_SHA256 = "9fc81307f43bdc6b32733509c2bd84dfc9b83d425008b0f8b86940fef65f6077"
OVERLAY_INDEPENDENCE_SHA256 = "77702bc6aef7f26774c1d94ea32f7aded8901342a40312bf1d03561580a5da7e"

# The one approved overlay addition since the redesign: the Upgrades search-context line (Upgrade Finder UF-02,
# design board H, owner-approved exception to "overlay unchanged"; shipped in 668b9fd / PR #95, described in
# docs/UPGRADE_SEARCH_INTENT_V2_CONTRACT.md). Its rules only style its own `overlaySearchLine*` widgets; with them
# removed the overlay must still be byte-identical to the pre-redesign overlay.
OVERLAY_SEARCH_LINE_RULES = """QWidget#overlaySearchLine {
    background: transparent;
    border-top: 1px solid rgba(255,255,255,14);
}
QLabel#overlaySearchLineText {
    color: #e3e1dc;
    font-size: 11px;
    font-weight: 600;
}
QPushButton#overlaySearchLineOpen {
    color: #b2b0ab;
    font-size: 11px;
    font-weight: 700;
    padding: 2px 0;
    border: none;
    text-align: right;
}
QPushButton#overlaySearchLineOpen:hover {
    color: #f5f3ee;
}
"""
# The second approved overlay addition: the Item Check Set I / II / III tabs left of the tooltip (owner request
# 2026-12-16, branch fix/item-check-weapon-sets). Its rules only style its own `weaponSetTab*` / `weaponSetHint` widgets.
OVERLAY_WEAPON_SET_TAB_RULES = """QWidget#weaponSetTabs {
    background: rgba(0,0,0,40);
    border-right: 1px solid rgba(255,255,255,14);
}
QLabel#weaponSetTabsCaption {
    color: #726f6c;
    font-size: 9px;
    font-weight: 800;
    letter-spacing: 0.8px;
    padding-bottom: 2px;
}
QPushButton#weaponSetTab {
    color: #b2b0ab;
    background: transparent;
    font-size: 12px;
    font-weight: 800;
    padding: 9px 0;
    border: none;
    border-left: 3px solid transparent;
}
QPushButton#weaponSetTab[verdictClass="upgrade"] {
    color: #7dcf7d;
}
QPushButton#weaponSetTab[verdictClass="downgrade"] {
    color: #d97b7b;
}
QPushButton#weaponSetTab[verdictClass="tradeoff"] {
    color: #e0a040;
}
QPushButton#weaponSetTab:hover:enabled {
    background: rgba(255,255,255,8);
}
QPushButton#weaponSetTab[recommended="true"] {
    background: rgba(219,167,72,34);
}
QPushButton#weaponSetTab:checked {
    background: rgba(255,255,255,14);
    border-left: 3px solid #dba748;
}
QPushButton#weaponSetTab:disabled {
    color: #5d5b58;
}
QPushButton#weaponSetTab[pending="true"] {
    color: #8a877f;
    font-style: italic;
}
QPushButton#weaponSetHint {
    color: #dba748;
    background: transparent;
    border: none;
    padding: 1px 0 3px 0;
    font-size: 12px;
    font-weight: 700;
    text-align: left;
}
QPushButton#weaponSetHint[verdictClass="upgrade"] {
    color: #7dcf7d;
}
QPushButton#weaponSetHint:hover {
    color: #f5f3ee;
}
"""
OVERLAY_STYLESHEET_SHA256 = "ff2c4662761a7385d6d195d31f5fcf8bdb4e00ac80405705e2aac247f010e0e4"
OVERLAY_STYLESHEET_1X_SHA256 = "f4a06d384e6258a276e11d66fcf42c9c1302d654d0f1a1f01de0ba093049f600"


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def test_overlay_stylesheets_are_byte_identical_to_the_pre_redesign_overlay() -> None:
    sheet = styles.OVERLAY_STYLESHEET
    assert sheet.count(OVERLAY_SEARCH_LINE_RULES) == 1
    assert sheet.count(OVERLAY_WEAPON_SET_TAB_RULES) == 1
    pre_redesign = sheet.replace(OVERLAY_SEARCH_LINE_RULES, "").replace(OVERLAY_WEAPON_SET_TAB_RULES, "")
    assert _sha(pre_redesign) == PRE_REDESIGN_OVERLAY_STYLESHEET_SHA256
    assert _sha(pre_redesign + styles.OVERLAY_THEME_INDEPENDENCE_STYLESHEET) == PRE_REDESIGN_OVERLAY_STYLESHEET_1X_SHA256
    assert _sha(styles.OVERLAY_THEME_INDEPENDENCE_STYLESHEET) == OVERLAY_INDEPENDENCE_SHA256
    # The shipped overlay = pre-redesign overlay + the search line and Set tab rules at their place, nothing else.
    assert _sha(sheet) == OVERLAY_STYLESHEET_SHA256
    assert _sha(styles.overlay_stylesheet(1.0)) == OVERLAY_STYLESHEET_1X_SHA256


def test_dashboard_redesign_rules_stay_scoped_to_the_dashboard_root() -> None:
    from exilelens.ui.redesign_style import REDESIGN_STYLESHEET

    import re

    css = re.sub(r"/\*.*?\*/", "", REDESIGN_STYLESHEET, flags=re.S)
    for block in css.split("}"):
        selector = block.split("{", 1)[0].strip()
        if not selector:
            continue
        for part in selector.split(","):
            assert part.strip().startswith("QWidget#dashboardRoot"), part.strip()


# ----------------------------------------------------------------------------------------- privacy copy
def test_privacy_summaries_come_from_the_events_contract() -> None:
    from exilelens.cloud import contract
    from exilelens.ui.privacy_panel import category_summary

    categories = contract.schema()["categories"]
    assert set(categories) >= {"errors", "usage"}
    for key in ("errors", "usage"):
        assert category_summary(key) == categories[key]["summary"] != ""


def test_settings_privacy_rows_show_the_contract_text_and_two_independent_off_by_default_switches() -> None:
    from PySide6.QtWidgets import QApplication

    from exilelens.app.settings import AppSettings
    from exilelens.cloud import contract
    from exilelens.ui.privacy_panel import PrivacyPanel

    QApplication.instance() or QApplication([])
    panel = PrivacyPanel(AppSettings(), None)
    categories = contract.schema()["categories"]
    # The row shows a short line; the contract wording is the tooltip, so it can never drift from events.v1.json.
    assert panel.errors_row.toolTip() == categories["errors"]["summary"]
    assert panel.usage_row.toolTip() == categories["usage"]["summary"]
    for text in (panel.errors_row.helper.text(), panel.usage_row.helper.text()):
        assert text.startswith(("Error code", "App starts")) and "Never" in text
    assert panel.errors_box is not panel.usage_box
    assert not panel.errors_box.isChecked() and not panel.usage_box.isChecked()
    assert panel.errors_box.accessibleName() and panel.usage_box.accessibleName()


def test_privacy_copy_never_calls_the_usage_id_anonymous() -> None:
    from exilelens.ui import patreon_panel, privacy_panel

    for text in (privacy_panel.PrivacyPanel.INTRO, patreon_panel.PRIVACY_LINE, privacy_panel.ERRORS_LABEL, privacy_panel.USAGE_LABEL):
        assert "anonymous" not in text.lower()


def test_patreon_copy_is_the_agreed_wording() -> None:
    from exilelens.ui import patreon_panel

    assert patreon_panel.PRIVACY_LINE == (
        "ExileLens never receives your Patreon name or email in the desktop app. The ExileLens service keeps only "
        "what it needs to confirm supporter status, separate from usage stats and error reports."
    )
    assert patreon_panel.FREE_LINE == "Manual updates and all core features stay free."
    assert patreon_panel.SUPPORT_HELP == "Help fund development and get seamless automatic updates."


# ---------------------------------------------------------------------------------------- status model
class _Row:
    def __init__(self, value: str, status: str = "ok") -> None:
        self.label, self.value, self.status, self.action = "x", value, status, ""


def _health(pob=("Connected", "ok"), build=("Loaded", "ok"), hotkey=("Shift+C", "ok")):

    items = {}
    for key, (value, status) in {"pob": pob, "build": build, "hotkey": hotkey}.items():
        items[key] = _Row(value, status)
    return type("H", (), {"pob": items["pob"], "build": items["build"], "hotkey": items["hotkey"]})()


@pytest.mark.parametrize(
    "kwargs, expected",
    [
        ({}, "ready"),
        ({"pob": ("Not found", "error")}, "setup"),
        ({"pob": ("Connecting…", "warn")}, "connecting"),
        ({"pob": ("Not connected", "error")}, "disconnected"),
        ({"build": ("Not selected", "warn")}, "setup"),
        ({"build": ("Could not load", "error")}, "attention"),
        ({"build": ("loading…", "neutral")}, "loading"),
        ({"hotkey": ("Not active", "error")}, "attention"),
    ],
)
def test_status_classification_ladder(kwargs, expected) -> None:
    from exilelens.ui import status_model

    assert status_model.classify(_health(**kwargs)) == expected


def test_only_action_states_repeat_on_the_page() -> None:
    from exilelens.ui import status_model as sm

    def needs(key):
        word, tone = sm._WORDS[key]
        return sm.AppStatus(key, word, tone, "b", "", 0, None).needs_action  # type: ignore[arg-type]

    assert not needs(sm.READY) and not needs(sm.LOADING) and not needs(sm.CONNECTING)
    assert needs(sm.SETUP) and needs(sm.ATTENTION) and needs(sm.DISCONNECTED)


# ------------------------------------------------------------------------------------------------ fonts
def test_build_name_font_stack_falls_back_to_georgia_and_loader_is_safe_without_files() -> None:
    from PySide6.QtWidgets import QApplication

    from exilelens.ui import fonts, theme

    QApplication.instance() or QApplication([])
    assert theme.BUILD_NAME_FONT_FAMILY.startswith('"Spectral", "Georgia"')
    assert isinstance(fonts.register_bundled_fonts(), list)  # empty when the optional files are not shipped
