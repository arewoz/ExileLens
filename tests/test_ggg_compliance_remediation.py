"""GGG third-party policy contracts (remediation of the 2026-12-09 compliance audit).

Each test pins one rule the app must keep, with a synthetic clipboard and fake input. Nothing here reads the real
clipboard content, sends input, registers a system hotkey or opens a connection.

* Overlay rule: "Reading from the screen or clipboard may only be performed once per manual key press."
* Macro rules: manual invocation, one function per invocation, one game action per invocation.
* "You may only read this information as long as the user is aware of what you are doing with that data."
* Only documented GGG resources: the trade API is in neither the API Reference nor the Data Exports.
"""

from __future__ import annotations

import logging
from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QApplication

from exilelens.app import input_notice
from exilelens.app.price_check_capture import PriceCheckCaptureCoordinator
from exilelens.app.settings import (
    DEFAULT_COPIED_ITEM_HOTKEY,
    INPUT_NOTICE_VERSION,
    AppSettings,
    input_notice_required,
)
from exilelens.platform.windows import clipboard as clipboard_module
from exilelens.platform.windows.clipboard import ClipboardWatcher

pytestmark = pytest.mark.itemcheck
ROOT = Path(__file__).resolve().parents[1]

ITEM = """Item Class: Rings
Rarity: Rare
Grim Loop
Sapphire Ring
--------
Item Level: 80
--------
+20 to maximum Life
"""


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


class FakeDesktop:
    """A synthetic clipboard: a sequence number, a text, and a count of every content read."""

    def __init__(self, text: str = "", sequence: int = 100) -> None:
        self.content = text
        self.sequence = sequence
        self.reads = 0

    def copy(self, text: str) -> None:
        self.content = text
        self.sequence += 1

    def read_sequence(self) -> int:
        return self.sequence

    def text(self, _mode=None) -> str:  # the QClipboard.text signature
        self.reads += 1
        return self.content

    def read_text(self) -> str:
        return self.text()


def _watcher(monkeypatch, desktop: FakeDesktop, *, enabled: bool, sequence_owned=None) -> ClipboardWatcher:
    monkeypatch.setattr(clipboard_module, "read_clipboard_sequence_number", desktop.read_sequence)
    watcher = ClipboardWatcher(sequence_owned=sequence_owned)
    watcher._clipboard = desktop  # every content read of the watcher goes through the counter
    if enabled:
        watcher.set_enabled(True)
        watcher._sequence_poll_timer.stop()  # the tests drive the ticks themselves
    return watcher


def _tick(watcher: ClipboardWatcher, times: int = 1) -> None:
    for _ in range(times):
        watcher._poll_clipboard_sequence()


# --------------------------------------------------------------------------- clipboard: one read per change, none unasked


def test_automatic_copy_item_checks_are_on_by_default_and_older_profiles_are_migrated() -> None:
    assert AppSettings().passive_clipboard_capture is True
    # 1.1.2-1.1.4 (schema 25) wrote the old off default into every profile: schema 26 turns it back on.
    assert AppSettings.from_dict({"schema_version": 25, "passive_clipboard_capture": False}).passive_clipboard_capture is True
    assert AppSettings.from_dict({"schema_version": 1}).passive_clipboard_capture is True
    # From schema 26 on, the player's own choice is kept.
    assert AppSettings.from_dict({"schema_version": 26, "passive_clipboard_capture": False}).passive_clipboard_capture is False
    assert AppSettings.from_dict({"schema_version": 26}).passive_clipboard_capture is True
    off = AppSettings.from_dict({"schema_version": 26, "passive_clipboard_capture": False}).to_dict()
    assert AppSettings.from_dict(off).passive_clipboard_capture is False


def test_the_clipboard_watcher_reads_nothing_while_turned_off(qapp, monkeypatch) -> None:
    desktop = FakeDesktop(ITEM)
    watcher = _watcher(monkeypatch, desktop, enabled=False)
    assert not watcher.enabled and not watcher._sequence_poll_timer.isActive() and watcher._clipboard_listener is None
    events: list[object] = []
    watcher.clipboard_event.connect(events.append)
    desktop.copy(ITEM)
    watcher._on_clipboard_update()
    watcher._on_data_changed()
    watcher._process_pending()
    _tick(watcher, 20)
    assert desktop.reads == 0 and events == []


def test_turning_automatic_checks_on_does_not_read_what_is_already_on_the_clipboard(qapp, monkeypatch) -> None:
    desktop = FakeDesktop(ITEM)  # copied before ExileLens started, or before the option was turned on
    watcher = _watcher(monkeypatch, desktop, enabled=True)
    events: list[object] = []
    watcher.clipboard_event.connect(events.append)
    _tick(watcher, 20)
    assert desktop.reads == 0 and events == []
    watcher.set_enabled(False)


@pytest.mark.parametrize("content", ["", "x" * 64_001, "not an item", ITEM], ids=["non-text", "oversize", "text", "item"])
def test_one_clipboard_change_is_read_once_whatever_it_holds(qapp, monkeypatch, content) -> None:
    """The audit found 20 reads a second while the clipboard held an image: the sequence was only remembered for
    text that passed the size check."""
    desktop = FakeDesktop()
    watcher = _watcher(monkeypatch, desktop, enabled=True)
    events: list[object] = []
    watcher.clipboard_event.connect(events.append)
    desktop.copy(content)
    _tick(watcher, 20)
    assert desktop.reads == 1
    assert len(events) == (1 if content and len(content) <= 64_000 else 0)
    desktop.copy(content)  # a second copy is a second change: one more read
    watcher._on_clipboard_update()
    watcher._process_pending()
    _tick(watcher, 20)
    assert desktop.reads == 2
    watcher.set_enabled(False)


def _coordinator(desktop: FakeDesktop, *, answer: str) -> tuple[PriceCheckCaptureCoordinator, list[int]]:
    sent: list[int] = []

    def send_copy() -> bool:
        sent.append(1)
        desktop.copy(answer)  # the game answers the Ctrl+C with the hovered item
        return True

    coordinator = PriceCheckCaptureCoordinator(
        send_copy=send_copy, read_sequence=desktop.read_sequence, read_text=desktop.read_text,
        is_poe_foreground_fn=lambda: True,
    )
    return coordinator, sent


@pytest.mark.parametrize("answer", [ITEM, "no item under the cursor"], ids=["item", "not-an-item"])
def test_one_item_check_press_sends_one_ctrl_c_and_reads_the_clipboard_once(qapp, monkeypatch, answer) -> None:
    """With automatic checks ON as well: the watcher must not read the change the key press already read."""
    desktop = FakeDesktop("something older")
    coordinator, sent = _coordinator(desktop, answer=answer)
    watcher = _watcher(monkeypatch, desktop, enabled=True, sequence_owned=coordinator.is_hotkey_owned_sequence)
    ready: list[tuple] = []
    failed: list[tuple] = []
    coordinator.capture_ready.connect(lambda *args: ready.append(args))
    coordinator.capture_failed.connect(lambda *args: failed.append(args))
    coordinator.capture_not_item.connect(lambda *args: failed.append(args))

    assert coordinator.begin_capture((10, 10), request_id=1) == 1
    watcher._on_clipboard_update()
    watcher._process_pending()
    _tick(watcher, 20)

    assert sent == [1]                       # one game action
    assert desktop.reads == 1                # one clipboard read for the key press
    assert len(ready) + len(failed) == 1 and coordinator.is_idle
    assert bool(ready) == (answer == ITEM)
    coordinator.shutdown()
    watcher.set_enabled(False)


def test_a_failed_owner_check_never_turns_into_a_second_read(qapp, monkeypatch) -> None:
    desktop = FakeDesktop()

    def broken(_sequence):
        raise RuntimeError("owner check failed")

    watcher = _watcher(monkeypatch, desktop, enabled=True, sequence_owned=broken)
    desktop.copy(ITEM)
    _tick(watcher, 5)
    assert desktop.reads == 0
    watcher.set_enabled(False)


# --------------------------------------------------------------------------- "check copied item": one press, one read, no input


class _Items:
    def __init__(self) -> None:
        self.submitted: list[dict] = []
        self.failed: list[tuple[int, str]] = []

    def submit_clipboard_text(self, text: str, **kwargs) -> int:
        self.submitted.append({"text": text, **kwargs})
        return 7

    def fail_owned_capture(self, capture_id: int | None, message: str, **_kwargs) -> int:
        self.failed.append((capture_id, message))
        return 3


def _price_feature(desktop: FakeDesktop):
    from exilelens.app.controller_price import PriceCheckFeature

    coordinator, sent = _coordinator(desktop, answer=ITEM)
    feature = SimpleNamespace(
        price_check_capture=coordinator, _items=_Items(), _external_clipboard_counts={},
        _last_external_clipboard_decision="",
    )
    return feature, sent, lambda **kwargs: PriceCheckFeature.check_copied_item(feature, **kwargs)


def test_check_copied_item_runs_item_check_and_sends_nothing_to_the_game(qapp) -> None:
    desktop = FakeDesktop(ITEM, sequence=55)
    feature, sent, check = _price_feature(desktop)
    assert check(text=ITEM, sequence=55, anchor_screen_px=(5, 6)) == 7
    assert check(text=ITEM, sequence=55, anchor_screen_px=(5, 6)) == 7  # an explicit press is never a "duplicate"
    assert [row["text"] for row in feature._items.submitted] == [ITEM, ITEM]
    assert feature._items.submitted[0]["copy_anchor_screen_px"] == (5, 6)
    assert sent == [] and desktop.reads == 0          # no Ctrl+C, and the feature itself reads nothing
    assert feature.price_check_capture.is_hotkey_owned_sequence(55)  # the automatic watcher skips this change


def test_check_copied_item_says_so_when_the_clipboard_is_empty(qapp) -> None:
    from exilelens.app.controller_price import COPIED_ITEM_EMPTY_MESSAGE

    feature, sent, check = _price_feature(FakeDesktop())
    assert check(text="  ", sequence=9) == 3
    assert feature._items.failed == [(None, COPIED_ITEM_EMPTY_MESSAGE)] and feature._items.submitted == [] and sent == []


def test_the_app_shell_reads_the_clipboard_exactly_once_per_press(qapp, monkeypatch) -> None:
    from exilelens.app.main import ExileLensApp as Application
    from exilelens.platform.windows import clipboard_identity

    desktop = FakeDesktop(ITEM, sequence=12)
    monkeypatch.setattr(clipboard_identity, "read_clipboard_sequence_number", desktop.read_sequence)
    monkeypatch.setattr(clipboard_identity, "read_clipboard_text", desktop.read_text)
    calls: list[dict] = []
    shell = SimpleNamespace(
        _item_check_active=True,
        controller=SimpleNamespace(check_copied_item=lambda text, **kwargs: calls.append({"text": text, **kwargs})),
    )
    Application._on_copied_item_hotkey(shell)
    assert desktop.reads == 1 and calls[0]["text"] == ITEM and calls[0]["sequence"] == 12
    shell._item_check_active = False  # before the notice was confirmed the press does nothing at all
    Application._on_copied_item_hotkey(shell)
    assert desktop.reads == 1 and len(calls) == 1


def test_the_clipboard_listener_runs_only_with_the_setting_on_and_an_active_item_check(qapp) -> None:
    from exilelens.app.main import ExileLensApp as Application

    class Watch:
        enabled = False

        def set_enabled(self, enabled: bool) -> None:
            self.enabled = enabled

    shell = SimpleNamespace(clipboard=Watch(), settings=AppSettings(passive_clipboard_capture=False), _item_check_active=True)
    Application._apply_clipboard_watch(shell)
    assert shell.clipboard.enabled is False                      # active Item Check alone is not enough
    shell.settings.passive_clipboard_capture = True
    Application._apply_clipboard_watch(shell)
    assert shell.clipboard.enabled is True
    shell._item_check_active = False
    Application._apply_clipboard_watch(shell)
    assert shell.clipboard.enabled is False


def test_the_copied_item_shortcut_never_takes_the_item_check_chord(qapp, monkeypatch) -> None:
    from exilelens.app import copied_item_hotkey as module
    from exilelens.platform.windows.keyboard_hook import (
        COPIED_ITEM_HOTKEY_ID,
        MOD_NOREPEAT,
        PRICE_CHECK_HOTKEY_ID,
        PriceCheckHotkeyHook,
        parse_price_check_hotkey,
    )

    started: list[str] = []
    monkeypatch.setattr(PriceCheckHotkeyHook, "start", lambda self: started.append(self.hotkey) or True)
    monkeypatch.setattr(PriceCheckHotkeyHook, "stop", lambda self: None)
    assert COPIED_ITEM_HOTKEY_ID != PRICE_CHECK_HOTKEY_ID  # RegisterHotKey, not the keyboard hook: it injects nothing
    modifiers, vk = parse_price_check_hotkey(DEFAULT_COPIED_ITEM_HOTKEY)
    assert modifiers == (0x0001 | 0x0004 | MOD_NOREPEAT) and vk == ord("C")  # no auto-repeat: one press, one event
    assert parse_price_check_hotkey("ctrl+f9")[1] == 0x78

    hotkey = module.CopiedItemHotkeyController(hotkey="shift+c", item_check_hotkey="SHIFT + C")
    assert hotkey.start() is False and started == [] and hotkey.error == module.COLLISION_MESSAGE
    assert hotkey.reconfigure("alt+shift+c") is True and started == ["alt+shift+c"] and hotkey.error == ""
    hotkey.set_item_check_hotkey("alt+shift+c")  # the player moved Item Check onto it: this one turns off
    assert hotkey.error == module.COLLISION_MESSAGE and started == ["alt+shift+c"]


def test_a_stored_copied_item_chord_that_equals_item_check_falls_back_to_the_default() -> None:
    assert AppSettings().copied_item_hotkey == DEFAULT_COPIED_ITEM_HOTKEY == "alt+shift+c"
    stored = AppSettings.from_dict({"price_check_hotkey": "ctrl+f", "copied_item_hotkey": "ctrl+f"})
    assert stored.copied_item_hotkey == DEFAULT_COPIED_ITEM_HOTKEY
    assert AppSettings.from_dict({"copied_item_hotkey": "Ctrl+F9"}).copied_item_hotkey == "ctrl+f9"
    assert AppSettings.from_dict({"copied_item_hotkey": "c"}).copied_item_hotkey == DEFAULT_COPIED_ITEM_HOTKEY


# --------------------------------------------------------------------------- the player is told before anything starts


def test_the_input_notice_is_required_until_the_current_version_was_confirmed() -> None:
    assert input_notice_required(AppSettings())
    assert input_notice_required(AppSettings.from_dict({"input_notice_version": INPUT_NOTICE_VERSION - 1}))
    confirmed = AppSettings.from_dict({"input_notice_version": INPUT_NOTICE_VERSION})
    assert not input_notice_required(confirmed)
    assert AppSettings.from_dict(confirmed.to_dict()).input_notice_version == INPUT_NOTICE_VERSION


@pytest.mark.parametrize("stored", [
    {"schema_version": 25, "passive_clipboard_capture": False, "input_notice_version": 1},  # 1.1.2-1.1.4: turned on by schema 26
    {"schema_version": 26, "passive_clipboard_capture": True, "input_notice_version": 1},   # 1.1.5-1.1.6
])
def test_a_profile_that_confirmed_the_first_notice_sees_the_corrected_one_once(stored, tmp_path, monkeypatch) -> None:
    """Notice 1 said an item is read only on request, while automatic checks of copied items were on (APP-08)."""
    from exilelens.app import settings as module

    monkeypatch.setattr(module, "settings_path", lambda: tmp_path / "settings.json")
    settings = AppSettings.from_dict(stored)
    assert settings.passive_clipboard_capture is True
    assert input_notice_required(settings)
    module.acknowledge_input_notice(settings)
    assert not input_notice_required(module.load_settings())


def test_nothing_that_reads_input_starts_before_the_notice_was_confirmed() -> None:
    """Source contract of the app shell: the hook, the shortcuts and the clipboard listener start only through
    _set_item_check_active, and startup reaches it only through the confirmation step."""
    import inspect

    from exilelens.app.main import ExileLensApp as Application

    run = inspect.getsource(Application.run)
    assert "_set_item_check_active(" not in run and "price_check_hotkey.start(" not in run
    assert "if input_notice_required(self.settings):" in run and "self._begin_item_check_session()" in run
    assert "price_check_hotkey.start(" not in inspect.getsource(Application._wire_signals)


@pytest.mark.parametrize("confirmed", [False, True])
def test_the_confirmation_step_starts_input_only_after_the_notice_was_stored(confirmed, monkeypatch) -> None:
    """Declined: the app quits and nothing is stored or started. Confirmed: stored first, then the session starts."""
    from exilelens.app import main as module
    from exilelens.ui import input_notice_dialog

    calls: list[str] = []
    shell = module.ExileLensApp.__new__(module.ExileLensApp)
    shell.settings, shell.dashboard = AppSettings(), None
    shell._user_quit = lambda: calls.append("quit")
    shell._begin_item_check_session = lambda: calls.append("begin")
    monkeypatch.setattr(input_notice_dialog, "confirm_input_notice", lambda settings, parent=None: calls.append("ask") or confirmed)
    monkeypatch.setattr(module, "acknowledge_input_notice", lambda settings: calls.append("store"))
    shell._confirm_input_notice()
    assert calls == (["ask", "store", "begin"] if confirmed else ["ask", "quit"])


@pytest.mark.parametrize("confirmed", [True, False])
def test_automatic_checks_wait_for_the_answer_to_the_new_notice(confirmed, tmp_path, monkeypatch) -> None:
    """A profile that confirmed notice 1: no clipboard listener while notice 2 is open, on after it, never after Quit."""
    from exilelens.app import settings as module
    from exilelens.app.main import ExileLensApp as Application
    from exilelens.ui import input_notice_dialog

    monkeypatch.setattr(module, "settings_path", lambda: tmp_path / "settings.json")
    watch = SimpleNamespace(enabled=False)
    watch.set_enabled = lambda enabled: setattr(watch, "enabled", enabled)
    quits: list[bool] = []
    shell = SimpleNamespace(
        clipboard=watch, controller=None, dashboard=None, _item_check_active=False,
        settings=AppSettings(passive_clipboard_capture=True, input_notice_version=1, onboarding_version_completed=99),
        _user_quit=lambda: quits.append(True),
    )
    shell._apply_clipboard_watch = lambda: Application._apply_clipboard_watch(shell)
    shell._set_item_check_active = lambda active: Application._set_item_check_active(shell, active)
    shell._begin_item_check_session = lambda: Application._begin_item_check_session(shell)

    def answer(_settings, parent=None) -> bool:
        shell._apply_clipboard_watch()  # what switching the setting does while the notice is open
        assert watch.enabled is False
        return confirmed

    monkeypatch.setattr(input_notice_dialog, "confirm_input_notice", answer)
    Application._confirm_input_notice(shell)
    assert watch.enabled is confirmed
    assert quits == ([] if confirmed else [True])
    assert input_notice_required(shell.settings) is not confirmed


def test_the_notice_states_what_is_read_what_is_sent_and_the_non_affiliation() -> None:
    settings = AppSettings()
    settings.price_check_hotkey = "ctrl+f"
    text = input_notice.input_notice_text(settings)
    for needed in (
        "Item Check (Ctrl + F)", "Check copied item (Alt + Shift + C)", "one Ctrl+C to the game",
        "reads the clipboard once", "Windows keyboard hook", "Nothing is sent to the game",
        "does not read the game's memory, screen or log files", "does not contact the trade site",
    ):
        assert needed in text, needed
    assert "reads the clipboard each time it changes" in text  # on by default
    settings.passive_clipboard_capture = False
    assert "Off. You can turn this on in Settings" in input_notice.input_notice_text(settings)
    assert input_notice.NON_AFFILIATION_NOTICE == (
        "This product isn't affiliated with or endorsed by Grinding Gear Games in any way.")
    assert text.endswith(input_notice.NON_AFFILIATION_NOTICE)


def test_the_notice_says_when_copied_items_are_checked_without_a_key_press() -> None:
    from exilelens.ui.dashboard_pages import PASSIVE_CAPTURE_LABEL

    where = f"Settings \u2192 Hotkey \u2192 {PASSIVE_CAPTURE_LABEL}"
    on = input_notice.input_notice_text(AppSettings(passive_clipboard_capture=True))
    off = input_notice.input_notice_text(AppSettings(passive_clipboard_capture=False))
    for text in (on, off):
        assert "only when you ask" not in text
        assert "while automatic checks are on, when you use Copy Item" in text
        assert "reads the clipboard each time it changes, from any program" in text
        assert where in text
    for needed in ("an item you copy with Copy Item is checked without a key press", "stays on this PC", "To turn this off"):
        assert needed in on and needed not in off, needed
    assert "Off. You can turn this on" in off and "Off. You can turn this on" not in on


def test_the_confirm_dialog_has_no_default_button_and_a_way_out(qapp) -> None:
    from exilelens.ui.input_notice_dialog import InputNoticeDialog

    dialog = InputNoticeDialog(AppSettings(), confirm=True)
    shown = dialog.visible_text()
    assert input_notice.NON_AFFILIATION_NOTICE in shown and "Check copied item" in shown
    assert dialog.close_button.text() == input_notice.CONFIRM_LABEL and dialog.quit_button.text() == "Quit"
    outcomes: list[int] = []
    dialog.finished.connect(outcomes.append)
    dialog.quit_button.click()
    assert outcomes == [0]  # rejected
    assert InputNoticeDialog(AppSettings(), confirm=False).quit_button is None


def test_the_non_affiliation_notice_ships_with_the_app_and_the_package() -> None:
    for relative in ("README.md", "packaging/README.txt"):
        text = " ".join((ROOT / relative).read_text(encoding="utf-8").split())
        assert input_notice.NON_AFFILIATION_NOTICE in text, relative


# --------------------------------------------------------------------------- the log keeps no key history and no item name


def test_the_keyboard_hook_keeps_no_key_history() -> None:
    from exilelens.platform.windows.hotkey_binding import HotkeyBinding
    from exilelens.platform.windows.hotkey_chord_tracker import HotkeyChordTracker

    tracker = HotkeyChordTracker(HotkeyBinding.parse("shift+c"))
    for vk in (0x50, 0x41, 0x53, 0x53, 0x57, 0x30, 0x52, 0x44):  # somebody types a password
        tracker.observe(vk=vk, is_down=True)
        tracker.observe(vk=vk, is_down=False)
    tracker.observe(vk=0x10, is_down=True)
    assert tracker.diagnostics() == {"armed": False, "key_down": False, "modifiers_down": ["shift"]}
    assert not any(isinstance(value, (list, tuple)) and any(isinstance(entry, tuple) for entry in value)
                   for value in vars(tracker).values())


def test_an_accepted_copied_item_logs_its_class_and_never_its_name(caplog) -> None:
    from exilelens.app.external_clipboard_capture import ExternalClipboardCandidate, ExternalClipboardRouter
    from exilelens.platform.windows.user_clipboard_copy import reset_user_ctrl_c_copy_state

    reset_user_ctrl_c_copy_state()
    with caplog.at_level(logging.INFO, logger="exilelens.app.external_clipboard_capture"):
        decision, _ = ExternalClipboardRouter().evaluate(
            ExternalClipboardCandidate(text=ITEM, sequence=4, content_hash="h"),
            previous_sequence=None, hotkey_owns_sequence=lambda _sequence: False,
        )
    assert decision.value == "accepted"
    assert "slot=Rings" in caplog.text
    assert "Grim Loop" not in caplog.text and "Sapphire Ring" not in caplog.text and "base_type" not in caplog.text


def test_the_support_package_redacts_item_names_and_key_history_from_older_logs() -> None:
    from exilelens.diagnostics.sanitize import sanitize_log_lines

    old = [
        "2026-12-08 10:00:00 INFO app: clipboard_item accepted base_type=Grim Loop slot=Rings sequence=4",
        "2026-12-08 10:00:01 INFO app: phase=KEY_RELEASED hook_chord_state={'armed': False, 'recent_events': [(80, True)]}",
        "2026-12-08 10:00:02 INFO app: clipboard_item accepted slot=Rings sequence=5",
    ]
    clean = sanitize_log_lines(old)
    assert clean[0] == clean[1] == "<redacted-item-or-key-history>"
    assert "slot=Rings" in clean[2] and not any("Grim Loop" in line or "(80, True)" in line for line in clean)


# --------------------------------------------------------------------------- unreviewed modules stay off in a release build


def test_a_packaged_build_ignores_the_unpark_switch(monkeypatch) -> None:
    import sys

    from exilelens.app.modules import registry

    monkeypatch.setenv("POE2VALUE_UNPARK_MODULES", "1")
    monkeypatch.delattr(sys, "frozen", raising=False)
    assert registry.parking_enforced() is False                       # a source run may unpark for development
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert registry.parking_enforced() is True
    assert registry.is_module_parked(registry.FeatureModule.MARKET_ASSISTANT)
    assert not registry.is_enabled(registry.FeatureModule.LIVE_TREE_OVERLAY)
    assert registry.is_enabled(registry.FeatureModule.ITEM_CHECK)


# --------------------------------------------------------------------------- the Upgrades wording follows the settings


def test_the_upgrades_steps_name_the_shortcut_unless_automatic_checks_are_on() -> None:
    from exilelens.upgrade.view import copy_item_step, intro_text, session_empty_text, session_watch_text

    manual = copy_item_step("Alt + Shift + C")
    assert manual == "Click Copy Item on a listing, then press Alt + Shift + C"
    assert copy_item_step("Alt + Shift + C", automatic=True) == "Click Copy Item on any listing"
    intro = intro_text(manual)
    assert f"3. {manual}; the upgrades are listed here." in intro
    assert intro.endswith("ExileLens never contacts the trade site: the search opens in your own browser.")
    assert "Find and check listings" in intro_text(manual, listings_offered=True)
    watching = {"watching": True, "slot_label": "Ring 1", "current_item": "Old Band"}
    assert "then press Alt + Shift + C; ExileLens checks it against Old Band" in session_empty_text(watching, manual)
    assert session_watch_text(watching, automatic=False) == ("Ready for copied items", "ok")
    assert session_watch_text(watching) == ("Watching for copied items", "ok")


# --------------------------------------------------------------------------- the shipped texts say what the code does


def test_shipped_texts_match_the_closed_trade_policy() -> None:
    """While no trade request is authorized, no shipped text may offer one, and each must say none is made."""
    from exilelens.price_check import market_policy

    assert market_policy.UPGRADE_LISTINGS_AUTHORIZED is False and market_policy.LIVE_TRADE2_AUTHORIZED is False
    promise = {
        "README.md": "never contacts the Path of Exile trade site",
        "packaging/README.txt": "does not contact the Path of Exile trade service",
        "PRIVACY.md": "ExileLens does not contact the Path of Exile trade site",
        "SECURITY.md": "ExileLens does not contact the Path of Exile trade service in this build",
    }
    for relative, sentence in promise.items():
        text = " ".join((ROOT / relative).read_text(encoding="utf-8").split())
        assert sentence in text, relative
    for relative in ("README.md", "packaging/README.txt"):
        assert "Find and check" not in (ROOT / relative).read_text(encoding="utf-8"), relative


def test_the_privacy_text_states_the_read_rules_the_tests_above_enforce() -> None:
    text = " ".join((ROOT / "PRIVACY.md").read_text(encoding="utf-8").split())
    for needed in (
        "One press reads the clipboard once",
        "Automatic checks of copied items — on by default",
        "It does not read the clipboard at startup",
        "it keeps no history of other keys",
        "`item_history.json`",
        input_notice.NON_AFFILIATION_NOTICE,
    ):
        assert needed in text, needed


def test_no_shipped_text_says_copied_items_need_a_key_press_or_an_opt_in() -> None:
    """Automatic checks are on by default, so no text may present them as something the player turns on first."""
    texts = {
        relative: " ".join((ROOT / relative).read_text(encoding="utf-8").split())
        for relative in ("README.md", "packaging/README.txt", "PRIVACY.md", "SECURITY.md")
    }
    for relative, text in texts.items():
        assert "unless you turn on automatic checks" not in text, relative
        assert "only when you press one of its two shortcuts" not in text, relative
        assert "ExileLens shows this once" not in text, relative  # shown again when the statement changes
    assert "then press `Alt+Shift+C`" not in texts["README.md"]
    assert "while automatic checks are on (the default)" in texts["PRIVACY.md"]
