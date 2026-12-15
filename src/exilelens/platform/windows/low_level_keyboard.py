"""Foreground-aware WH_KEYBOARD_LL hook used by Item Check.

Windows runs the callback for every key press in every app and waits for it. Inside the callback there is no window or
process lookup and no logging; whether the game is in front comes from ``PoeForegroundCache``.
"""

from __future__ import annotations

import ctypes
import logging
import sys
import threading
from ctypes import wintypes
from dataclasses import dataclass
from typing import Callable

from PySide6.QtCore import QObject, Signal

from exilelens.platform.windows.foreground_info import PoeForegroundCache
from exilelens.platform.windows.hotkey_binding import HotkeyBinding, MODIFIER_VKS
from exilelens.platform.windows.hotkey_chord_tracker import HotkeyChordTracker
from exilelens.platform.windows.user_clipboard_copy import note_foreign_ctrl_c_copy

_ACTIVE_CHORD_TRACKER: HotkeyChordTracker | None = None


def active_chord_tracker() -> HotkeyChordTracker | None:
    return _ACTIVE_CHORD_TRACKER


def hook_modifier_snapshot() -> dict[str, bool] | None:
    tracker = _ACTIVE_CHORD_TRACKER
    return tracker.modifier_snapshot() if tracker is not None else None

logger = logging.getLogger(__name__)

WH_KEYBOARD_LL = 13
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_SYSKEYDOWN = 0x0104
WM_SYSKEYUP = 0x0105
WM_QUIT = 0x0012
WM_TIMER = 0x0113
WM_REFRESH_FOREGROUND = 0x8000 + 1  # WM_APP + 1, posted by the hook thread to itself
EVENT_SYSTEM_FOREGROUND = 0x0003
WINEVENT_OUTOFCONTEXT = 0x0000
LLKHF_INJECTED = 0x10
EXILELENS_INJECT_TAG = 0x4558494C454C454E & ((1 << (ctypes.sizeof(ctypes.c_void_p) * 8)) - 1)
_DOWN_MASK = 0x8000
#: How often the hook thread checks that Windows still delivers key events to the hook (same as the mouse hook).
HOOK_CHECK_MS = 2000

user32 = ctypes.windll.user32 if sys.platform == "win32" else None
kernel32 = ctypes.windll.kernel32 if sys.platform == "win32" else None
ULONG_PTR = ctypes.c_ulonglong if ctypes.sizeof(ctypes.c_void_p) == 8 else wintypes.ULONG
LRESULT = wintypes.LPARAM
HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM) if sys.platform == "win32" else None
WINEVENTPROC = (
    ctypes.WINFUNCTYPE(
        None, wintypes.HANDLE, wintypes.DWORD, wintypes.HWND, wintypes.LONG, wintypes.LONG, wintypes.DWORD, wintypes.DWORD
    )
    if sys.platform == "win32"
    else None
)

if user32 is not None and HOOKPROC is not None:
    user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD]
    user32.SetWindowsHookExW.restype = wintypes.HANDLE
    user32.CallNextHookEx.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
    user32.CallNextHookEx.restype = LRESULT
    user32.UnhookWindowsHookEx.argtypes = [wintypes.HANDLE]
    user32.UnhookWindowsHookEx.restype = wintypes.BOOL
    user32.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.PostThreadMessageW.restype = wintypes.BOOL
    user32.SetWinEventHook.argtypes = [
        wintypes.DWORD, wintypes.DWORD, wintypes.HMODULE, WINEVENTPROC, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD
    ]
    user32.SetWinEventHook.restype = wintypes.HANDLE
    user32.UnhookWinEvent.argtypes = [wintypes.HANDLE]
    user32.UnhookWinEvent.restype = wintypes.BOOL
    kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    kernel32.GetModuleHandleW.restype = wintypes.HMODULE


class LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("vkCode", wintypes.DWORD), ("scanCode", wintypes.DWORD), ("flags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]


@dataclass(frozen=True)
class HookDecision:
    matched: bool = False
    consume: bool = False
    fire: bool = False
    ignored_own_injection: bool = False


class KeyboardMatcher:
    """Pure state machine, separated from Win32 so behavior is unit-testable."""

    def __init__(self, binding: HotkeyBinding) -> None:
        self.binding = binding
        self._down = False
        self._swallowed = False

    def reset(self) -> None:
        """Drop the held-key latch so a missed KEYUP cannot disable the hotkey."""
        self._down = False
        self._swallowed = False

    @property
    def key_down(self) -> bool:
        return self._down

    def handle(self, *, vk: int, is_down: bool, extra_info: int, modifiers: set[str], poe_foreground: bool, test_mode: bool = False) -> HookDecision:
        if extra_info == EXILELENS_INJECT_TAG:
            return HookDecision(ignored_own_injection=True)
        if vk != self.binding.vk:
            return HookDecision()
        if not is_down:
            swallowed = self._swallowed
            self._down = False
            self._swallowed = False
            return HookDecision(matched=swallowed, consume=swallowed and not test_mode)
        if self._down:
            # Auto-repeat of the held key. Checked before the modifiers (APP-12): after the player lets go of Shift
            # first, a repeat must not reach the game either, or the game sees a key go down that never comes up.
            return HookDecision(matched=True, consume=self._swallowed and not test_mode)
        matched = modifiers == set(self.binding.modifiers)
        if not matched:
            return HookDecision()
        self._down = True
        self._swallowed = bool(poe_foreground and not test_mode)
        return HookDecision(matched=True, consume=self._swallowed, fire=bool(test_mode or poe_foreground))


def current_modifiers(get_state: Callable[[int], int] | None = None) -> set[str]:
    if user32 is None and get_state is None:
        return set()
    getter = get_state or user32.GetAsyncKeyState
    return {name for name, vks in MODIFIER_VKS.items() if any(int(getter(vk)) & _DOWN_MASK for vk in vks)}


def _modifiers_from_tracker(tracker: HotkeyChordTracker) -> set[str]:
    snap = tracker.modifier_snapshot()
    return {name for name in ("shift", "ctrl", "alt", "win") if snap.get(name)}


class LowLevelKeyboardHook(QObject):
    triggered = Signal()
    binding_released = Signal()
    tested = Signal()
    seen_not_poe = Signal()
    install_changed = Signal(bool, str)

    def __init__(self, binding: HotkeyBinding, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.binding = binding
        self.matcher = KeyboardMatcher(binding)
        self.chord_tracker = HotkeyChordTracker(binding)
        self._foreground = PoeForegroundCache()
        self._refresh_posted = False
        self._thread: threading.Thread | None = None
        self._thread_id = 0
        self._hook = None
        self._running = threading.Event()
        self._started = threading.Event()
        self._test_mode = False
        self._event_seen = False
        self._input_tick: int | None = None
        self._cursor: tuple[int, int] | None = None
        self._loss_logged = False
        self.install_error = ""

    @property
    def installed(self) -> bool:
        """Whether the hook is set now; a hook Windows dropped is noticed within ``HOOK_CHECK_MS``."""
        return self._running.is_set() and bool(self._hook)

    def set_test_mode(self, enabled: bool) -> None:
        self._test_mode = bool(enabled)

    def reset_chord_state(self) -> None:
        """Drop the held keys and the latch in one step, so the next key press can fire again."""
        with self.chord_tracker.lock:
            self.chord_tracker.reset()
            self.matcher.reset()

    def start(self) -> bool:
        if self.installed:
            return True
        if self._thread is not None and self._thread.is_alive():
            return False  # its hook was dropped and could not be set again yet: the running thread keeps trying
        global _ACTIVE_CHORD_TRACKER
        _ACTIVE_CHORD_TRACKER = self.chord_tracker
        if user32 is None or kernel32 is None:
            self.install_error = "Low-level keyboard hooks require Windows."
            self.install_changed.emit(False, self.install_error)
            return False
        self._started.clear()
        self._thread = threading.Thread(target=self._message_loop, name="exilelens-item-hotkey", daemon=True)
        self._thread.start()
        self._started.wait(2.0)
        return self.installed

    def stop(self) -> None:
        if self._thread_id and user32 is not None:
            user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2.0)
        self._thread = None

    def process_key_event(
        self,
        *,
        vk: int,
        is_down: bool,
        extra_info: int = 0,
        injected: bool = False,
        poe_foreground: bool | None = None,
    ) -> HookDecision:
        """Process one hook event; used by the native callback and deterministic tests."""
        active = self._poe_in_front() if poe_foreground is None else bool(poe_foreground)
        test_mode = self._test_mode
        with self.chord_tracker.lock:
            if is_down and int(vk) == 0x43 and "ctrl" in _modifiers_from_tracker(self.chord_tracker):
                if int(extra_info) != EXILELENS_INJECT_TAG:
                    note_foreign_ctrl_c_copy("injected" if injected else "physical")
            released = self.chord_tracker.observe(vk=int(vk), is_down=bool(is_down))
            decision = self.matcher.handle(
                vk=int(vk), is_down=bool(is_down), extra_info=int(extra_info),
                modifiers=_modifiers_from_tracker(self.chord_tracker), poe_foreground=active,
                test_mode=test_mode,
            )
            if decision.fire:
                self.chord_tracker.arm()
        if decision.fire:
            (self.tested if test_mode else self.triggered).emit()
        if released:
            self.binding_released.emit()
        elif decision.matched and is_down and not active:
            self.seen_not_poe.emit()
        return decision

    def _poe_in_front(self) -> bool:
        """The cached answer. An unknown window counts as "not the game" and is looked up after this callback.

        The binding always has a modifier, so after a missed foreground event that modifier's own key press already
        brings the cache up to date before the key that fires.
        """
        in_front = self._foreground.in_front()
        if in_front is None and self._thread_id and not self._refresh_posted:
            self._refresh_posted = bool(user32.PostThreadMessageW(self._thread_id, WM_REFRESH_FOREGROUND, 0, 0))
        return bool(in_front)

    def _refresh_foreground(self) -> None:
        self._refresh_posted = False
        self._foreground.refresh()

    def _check_hook(self) -> None:
        """Windows drops a hook that answered too slowly and tells nobody; Shift+C would then do nothing.

        Input the system saw (``GetLastInputInfo``) while the cursor stayed put and no key event came through the hook
        gives it away. A click without moving, or typing into a program running as administrator, looks the same:
        setting the hook again is harmless then.
        """
        info = LASTINPUTINFO(cbSize=ctypes.sizeof(LASTINPUTINFO))
        tick = int(info.dwTime) if user32.GetLastInputInfo(ctypes.byref(info)) else self._input_tick
        point = wintypes.POINT()
        cursor = (int(point.x), int(point.y)) if user32.GetCursorPos(ctypes.byref(point)) else self._cursor
        typed = self._input_tick is not None and tick != self._input_tick
        moved = self._cursor is not None and cursor != self._cursor
        self._input_tick, self._cursor = tick, cursor
        seen, self._event_seen = self._event_seen, False
        if seen:
            self._loss_logged = False
        if self._hook and (seen or not typed or moved):
            return
        was_installed = bool(self._hook)
        if self._hook:
            user32.UnhookWindowsHookEx(self._hook)
        self._hook = user32.SetWindowsHookExW(WH_KEYBOARD_LL, self._callback, kernel32.GetModuleHandleW(None), 0)
        if not self._loss_logged:
            self._loss_logged = True
            logger.warning("keyboard_hook_lost binding=%s set_again=%s", self.binding.canonical, bool(self._hook))
        if bool(self._hook) != was_installed:
            self.install_error = "" if self._hook else "Windows removed the keyboard hook and it could not be set again."
            self.install_changed.emit(bool(self._hook), self.install_error)

    def _message_loop(self) -> None:
        self._thread_id = int(kernel32.GetCurrentThreadId())
        self._refresh_foreground()
        def callback(code: int, wparam: int, lparam: int) -> int:
            self._event_seen = True
            if code < 0:
                return int(user32.CallNextHookEx(self._hook, code, wparam, lparam))
            event = ctypes.cast(lparam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
            down = int(wparam) in (WM_KEYDOWN, WM_SYSKEYDOWN)
            decision = self.process_key_event(
                vk=int(event.vkCode), is_down=down, extra_info=int(event.dwExtraInfo),
                injected=bool(int(event.flags) & LLKHF_INJECTED),
            )
            return 1 if decision.consume else int(user32.CallNextHookEx(self._hook, code, wparam, lparam))

        assert HOOKPROC is not None
        self._callback = HOOKPROC(callback)
        self._hook = user32.SetWindowsHookExW(WH_KEYBOARD_LL, self._callback, kernel32.GetModuleHandleW(None), 0)
        if not self._hook:
            error = int(kernel32.GetLastError() or 0)
            self.install_error = f"SetWindowsHookEx failed (Win32 error {error})."
            logger.error("hotkey_hook_install_failed binding=%s error=%s", self.binding.canonical, error)
            self._started.set()
            self.install_changed.emit(False, self.install_error)
            return
        # Out of context: the system posts the event to this thread, which handles it between two key events.
        self._foreground_callback = WINEVENTPROC(lambda *_event: self._refresh_foreground())
        foreground_events = user32.SetWinEventHook(
            EVENT_SYSTEM_FOREGROUND, EVENT_SYSTEM_FOREGROUND, None, self._foreground_callback, 0, 0, WINEVENT_OUTOFCONTEXT
        )
        self._running.set()
        self._started.set()
        if not foreground_events:
            logger.warning("foreground_event_hook_failed; a window change is noticed at the next key press")
        logger.info("hotkey_hook_installed binding=%s", self.binding.canonical)
        self.install_changed.emit(True, "")
        msg = wintypes.MSG()
        timer = int(user32.SetTimer(None, ctypes.c_size_t(0), wintypes.UINT(HOOK_CHECK_MS), None) or 0)
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == WM_REFRESH_FOREGROUND:
                self._refresh_foreground()
                continue
            if msg.message == WM_TIMER:
                self._check_hook()
                continue
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
        if timer:
            user32.KillTimer(None, ctypes.c_size_t(timer))
        if foreground_events:
            user32.UnhookWinEvent(foreground_events)
        if self._hook:
            user32.UnhookWindowsHookEx(self._hook)
        self._hook = None
        self._thread_id = 0
        self._running.clear()
        global _ACTIVE_CHORD_TRACKER
        if _ACTIVE_CHORD_TRACKER is self.chord_tracker:
            _ACTIVE_CHORD_TRACKER = None
        self.chord_tracker.reset()
        logger.info("hotkey_hook_stopped binding=%s", self.binding.canonical)
