"""The two system-wide input hooks never wait for the GUI thread and do next to nothing per event (APP-02, APP-03)."""

from __future__ import annotations

import gc
import logging
import os
import sys
import threading
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if sys.platform != "win32":
    pytest.skip("the hooks are Windows-only", allow_module_level=True)

from PySide6.QtCore import QCoreApplication  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from exilelens.platform.windows import foreground_info, low_level_keyboard, mouse_hook, user_clipboard_copy  # noqa: E402
from exilelens.platform.windows.hotkey_binding import HotkeyBinding  # noqa: E402
from exilelens.platform.windows.low_level_keyboard import EXILELENS_INJECT_TAG, LowLevelKeyboardHook  # noqa: E402
from exilelens.platform.windows.mouse_hook import MouseClickDismissHook  # noqa: E402
from tests.fake_user32 import WH_MOUSE_LL, WM_LBUTTONDOWN, WM_MOUSEMOVE, FakeUser32  # noqa: E402

VK_SHIFT, VK_CTRL, VK_C = 0x10, 0x11, 0x43
GAME, RESTARTED_GAME, BROWSER, STARTING = 500, 501, 600, 700
GAME_EXE = r"C:\Games\PathOfExileSteam.exe"


@pytest.fixture(scope="module", autouse=True)
def _qt():
    yield QApplication.instance() or QApplication([])


def _threads(name: str) -> list[threading.Thread]:
    return [thread for thread in threading.enumerate() if thread.name == name]


# --------------------------------------------------------------------------- mouse


@pytest.fixture
def mouse():
    api = FakeUser32()
    hook = MouseClickDismissHook(api=api)
    yield api, hook
    if api.install_gate is not None:
        api.install_gate.set()
    hook.stop()


def test_the_mouse_hook_lives_on_its_own_thread(mouse) -> None:
    api, hook = mouse
    assert hook.start() and hook.installed
    assert [kind for kind, _ in api.installs] == [WH_MOUSE_LL]
    installer = api.installs[0][1]
    assert installer != threading.get_ident(), "a busy GUI would stall every mouse event in the system"

    hook.stop()
    assert not hook.installed
    assert [thread for _, thread in api.removals] == [installer], "a hook is removed by the thread that set it"
    assert api.hooks == {} and _threads("exilelens-mouse-dismiss") == []


def test_a_click_is_delivered_to_the_gui_after_the_callback_returned(mouse) -> None:
    from PySide6.QtCore import QObject, Qt

    api, hook = mouse
    receiver = QObject()
    seen: list[tuple[int, int, int, int]] = []

    class Receiver(QObject):
        def take(self, button: int, x: int, y: int) -> None:
            seen.append((button, x, y, threading.get_ident()))

    receiver = Receiver()
    hook.clicked.connect(receiver.take, Qt.ConnectionType.QueuedConnection)
    hook.start()
    source = threading.Thread(target=lambda: (api.mouse(WM_MOUSEMOVE, 1, 2), api.mouse(WM_LBUTTONDOWN, 30, -40)))
    source.start()
    source.join(5.0)  # the GUI thread is busy here: the callback must not need it
    assert not source.is_alive() and seen == []
    QCoreApplication.processEvents()
    assert seen == [(WM_LBUTTONDOWN, 30, -40, threading.get_ident())]


def test_installed_is_false_when_windows_refuses_the_hook(mouse) -> None:
    api, hook = mouse
    api.refuse_install = True
    assert hook.start() is False
    assert not hook.installed and _threads("exilelens-mouse-dismiss") == []
    api.refuse_install = False
    assert hook.start() and hook.installed, "a later start may succeed"


def test_a_silently_removed_mouse_hook_is_noticed_and_set_again(mouse, caplog) -> None:
    api, hook = mouse
    hook.start()
    api.mouse(WM_MOUSEMOVE, 20, 20)
    api.tick()
    assert len(api.installs) == 1, "the hook sees the mouse: nothing to repair"
    api.tick()
    assert len(api.installs) == 1, "a mouse that rests says nothing about the hook"

    api.hooks.clear()  # LowLevelHooksTimeout: Windows drops the hook and tells nobody
    api.cursor = (300, 300)
    with caplog.at_level(logging.WARNING):
        api.tick()
    assert len(api.installs) == 2 and len(api.hooks) == 1 and hook.installed
    assert "mouse_hook_lost" in caplog.text

    api.hooks.clear()
    api.refuse_install = True
    api.cursor = (400, 400)
    api.tick()
    assert not hook.installed, "`installed` is the real state, not the state at start"
    api.refuse_install = False
    api.tick()
    assert hook.installed


def test_stop_during_a_slow_start_leaves_no_hook_behind(mouse, monkeypatch) -> None:
    api, hook = mouse
    monkeypatch.setattr(mouse_hook, "START_TIMEOUT_S", 0.05)
    api.install_gate = threading.Event()
    assert hook.start() is False
    api.install_gate.set()
    deadline = time.monotonic() + 5.0
    while _threads("exilelens-mouse-dismiss") and time.monotonic() < deadline:
        time.sleep(0.01)
    assert _threads("exilelens-mouse-dismiss") == [] and api.hooks == {}


def test_a_dropped_mouse_hook_object_takes_its_thread_with_it() -> None:
    api = FakeUser32()
    hook = MouseClickDismissHook(api=api)
    hook.start()
    thread = _threads("exilelens-mouse-dismiss")[0]
    del hook
    gc.collect()
    thread.join(5.0)
    assert not thread.is_alive() and api.hooks == {}


def test_start_and_stop_can_be_repeated(mouse) -> None:
    api, hook = mouse
    hook.stop()
    for _ in range(3):
        assert hook.start() and hook.start()
        hook.stop()
        hook.stop()
    assert len(api.installs) == 3 and api.hooks == {}


# --------------------------------------------------------------------------- keyboard


class _Desktop:
    """Windows by handle; counts every lookup that has no place in a hook callback."""

    def __init__(self, api: FakeUser32, monkeypatch: pytest.MonkeyPatch) -> None:
        self.executables = {GAME: GAME_EXE, RESTARTED_GAME: GAME_EXE, BROWSER: r"C:\Browser\browser.exe", STARTING: ""}
        self.lookups: list[str] = []
        self.api = api
        monkeypatch.setattr(foreground_info, "user32", api)
        monkeypatch.setattr(foreground_info, "_window_pid", lambda hwnd: int(hwnd) + 1)
        monkeypatch.setattr(foreground_info, "_read_process_executable", self._executable)
        monkeypatch.setattr(foreground_info, "enumerate_top_level_windows", lambda: self.lookups.append("enumerate") or [])
        monkeypatch.setattr(api, "GetWindowTextLengthW", lambda _hwnd: self.lookups.append("title") or 0, raising=False)
        monkeypatch.setattr(api, "GetWindowTextW", lambda *_args: self.lookups.append("title") or 0, raising=False)
        monkeypatch.setattr(api, "GetAncestor", lambda hwnd, _flag: hwnd, raising=False)

    def _executable(self, pid: int) -> str:
        self.lookups.append("process")
        return self.executables[pid - 1]


@pytest.fixture
def keyboard(monkeypatch):
    api = FakeUser32()
    desktop = _Desktop(api, monkeypatch)
    monkeypatch.setattr(low_level_keyboard, "user32", api)
    hook = LowLevelKeyboardHook(HotkeyBinding.parse("shift+c"))
    fired: list[int] = []
    from PySide6.QtCore import Qt

    hook.triggered.connect(lambda: fired.append(1), Qt.ConnectionType.DirectConnection)
    yield api, desktop, hook, fired
    hook.stop()


def _press_shift_c(api: FakeUser32) -> int:
    """One press and release; returns what the callback answered for C down (1: the game does not see it)."""
    api.key(VK_SHIFT, down=True)
    api.settle()
    consumed = api.key(VK_C, down=True)
    api.key(VK_C, down=False)
    api.key(VK_SHIFT, down=False)
    return consumed


def test_a_key_event_looks_nothing_up_and_logs_nothing(keyboard, caplog) -> None:
    api, desktop, hook, fired = keyboard
    api.foreground = GAME
    assert hook.start()
    api.settle()
    desktop.lookups.clear()
    with caplog.at_level(logging.DEBUG):
        caplog.clear()
        api.key(VK_CTRL, down=True)
        api.key(VK_C, down=True)  # the player's own Ctrl+C
        api.key(VK_C, down=False)
        api.key(VK_CTRL, down=False)
        assert _press_shift_c(api) == 1
    assert fired == [1]
    assert desktop.lookups == [] and caplog.records == []
    assert user_clipboard_copy.last_foreign_ctrl_c_source() == "physical", "the copy itself is still remembered"
    user_clipboard_copy.reset_foreign_ctrl_c_copy_state()


def test_the_game_may_start_restart_and_lose_focus_while_the_hook_runs(keyboard) -> None:
    api, _desktop, hook, fired = keyboard
    api.foreground = BROWSER
    hook.start()
    assert _press_shift_c(api) == 0 and fired == [], "Shift+C in another app belongs to that app"
    api.foreground_event(GAME)
    assert _press_shift_c(api) == 1 and fired == [1]
    api.foreground_event(BROWSER)
    assert _press_shift_c(api) == 0 and fired == [1]
    api.foreground_event(RESTARTED_GAME)
    assert _press_shift_c(api) == 1 and fired == [1, 1]


def test_a_missed_foreground_event_is_repaired_by_the_next_key(keyboard) -> None:
    api, _desktop, hook, fired = keyboard
    api.foreground = BROWSER
    hook.start()
    api.settle()
    api.foreground = GAME  # no event arrives
    assert _press_shift_c(api) == 1 and fired == [1], "the Shift of Shift+C is enough to notice the new window"
    api.foreground = BROWSER
    assert api.key(VK_C, down=True) == 0, "an unknown window is never taken for the game"


def test_a_game_whose_process_cannot_be_read_yet_is_asked_about_again(keyboard) -> None:
    api, desktop, hook, fired = keyboard
    hook.start()
    api.foreground_event(STARTING)
    assert _press_shift_c(api) == 0 and fired == []
    desktop.executables[STARTING] = GAME_EXE
    assert _press_shift_c(api) == 1 and fired == [1]


def test_stopping_the_keyboard_hook_removes_both_hooks(keyboard) -> None:
    api, _desktop, hook, _fired = keyboard
    hook.start()
    assert len(api.hooks) == 1 and len(api.win_event_hooks) == 1
    hook.stop()
    assert api.hooks == {} and api.win_event_hooks == {} and not hook.installed


def test_is_poe_foreground_needs_neither_titles_nor_the_window_list(keyboard) -> None:
    api, desktop, _hook, _fired = keyboard
    for hwnd, expected in ((GAME, True), (BROWSER, False), (0, False)):
        api.foreground = hwnd
        assert foreground_info.is_poe_foreground() is expected
    assert set(desktop.lookups) == {"process"}


def test_the_hook_thread_and_the_gui_never_see_half_a_chord(keyboard) -> None:
    """Both threads change the tracker and the matcher: one lock covers a whole key event and a whole reset."""
    _api, _desktop, hook, _fired = keyboard
    finished = threading.Event()

    def press() -> None:
        hook.process_key_event(vk=VK_SHIFT, is_down=True, poe_foreground=True)
        hook.process_key_event(vk=VK_C, is_down=True, poe_foreground=True)
        finished.set()

    with hook.chord_tracker.lock:
        thread = threading.Thread(target=press)
        thread.start()
        assert not finished.wait(0.2), "a key event changed the chord while the GUI held it"
    thread.join(5.0)
    assert finished.is_set() and hook.chord_tracker.armed and hook.matcher.key_down

    with hook.chord_tracker.lock:
        thread = threading.Thread(target=hook.reset_chord_state)
        thread.start()
        thread.join(0.2)
        assert hook.matcher.key_down and hook.chord_tracker.binding_keys_down()
    thread.join(5.0)
    assert not hook.matcher.key_down and not hook.chord_tracker.binding_keys_down()


def test_our_own_injected_copy_is_not_a_foreign_one(keyboard) -> None:
    api, _desktop, hook, fired = keyboard
    user_clipboard_copy.reset_foreign_ctrl_c_copy_state()
    api.foreground = GAME
    hook.start()
    api.key(VK_CTRL, down=True, extra_info=EXILELENS_INJECT_TAG)
    assert api.key(VK_C, down=True, extra_info=EXILELENS_INJECT_TAG) == 0
    assert user_clipboard_copy.last_foreign_ctrl_c_source() == "" and fired == []


def test_a_silently_removed_keyboard_hook_is_noticed_and_set_again(keyboard, caplog) -> None:
    api, _desktop, hook, fired = keyboard
    changes: list[bool] = []
    from PySide6.QtCore import Qt

    hook.install_changed.connect(lambda ok, _error: changes.append(ok), Qt.ConnectionType.DirectConnection)
    api.foreground = GAME
    assert hook.start()
    api.tick()
    _press_shift_c(api)
    api.tick()
    assert len(api.installs) == 1, "the hook sees the keys: nothing to repair"
    api.tick()
    assert len(api.installs) == 1, "no input at all says nothing about the hook"

    api.hooks.clear()          # LowLevelHooksTimeout: Windows drops the hook and tells nobody
    api.input_tick += 3        # the player types; not one key reaches the hook
    with caplog.at_level(logging.WARNING):
        api.tick()
    assert len(api.installs) == 2 and len(api.hooks) == 1 and hook.installed
    assert "keyboard_hook_lost" in caplog.text
    assert _press_shift_c(api) == 1 and fired == [1, 1], "Shift+C works again"

    api.hooks.clear()
    api.input_tick += 1
    api.cursor = (300, 300)    # the mouse moved: the input may have been the mouse alone
    api.tick()
    assert len(api.installs) == 2

    api.refuse_install = True
    api.input_tick += 1
    api.tick()
    assert not hook.installed, "`installed` is the real state, not the state at start"
    assert hook.start() is False and len(_threads("exilelens-item-hotkey")) == 1, "no second hook thread"
    api.refuse_install = False
    api.input_tick += 1
    api.tick()
    assert hook.installed
    assert changes[-2:] == [False, True]


def test_a_key_repeat_after_shift_was_released_does_not_reach_the_game(keyboard) -> None:
    """APP-12: Shift goes up before C. The game must not get a C press whose release ExileLens then takes."""
    api, _desktop, hook, fired = keyboard
    api.foreground = GAME
    hook.start()
    api.key(VK_SHIFT, down=True)
    api.settle()
    assert api.key(VK_C, down=True) == 1 and fired == [1]
    api.key(VK_SHIFT, down=False)
    assert api.key(VK_C, down=True) == 1, "the auto-repeat of the held C"
    assert api.key(VK_C, down=False) == 1
    assert fired == [1], "a repeat never fires a second check"
    assert api.key(VK_C, down=True) == 0, "a later plain C is the game's"
    api.key(VK_C, down=False)
