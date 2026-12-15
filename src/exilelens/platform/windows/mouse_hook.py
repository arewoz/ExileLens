from __future__ import annotations

import ctypes
import logging
import threading
import weakref
from ctypes import wintypes
from typing import Any, Callable

from PySide6.QtCore import QObject, Signal

logger = logging.getLogger(__name__)

WH_MOUSE_LL = 14
WM_QUIT = 0x0012
WM_TIMER = 0x0113
WM_LBUTTONDOWN = 0x0201
WM_RBUTTONDOWN = 0x0204
WM_MBUTTONDOWN = 0x0207
WM_XBUTTONDOWN = 0x020B

HOOK_CHECK_MS = 2000
START_TIMEOUT_S = 2.0
STOP_TIMEOUT_S = 2.0

# LRESULT is pointer-sized. Using c_long on 64-bit truncates hook results and
# can cause Windows to silently drop or uninstall WH_MOUSE_LL.
LRESULT = ctypes.c_ssize_t
HHOOK = ctypes.c_void_p
LowLevelMouseProc = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)

CLICK_DOWN_MESSAGES = frozenset(
    {
        WM_LBUTTONDOWN,
        WM_RBUTTONDOWN,
        WM_MBUTTONDOWN,
        WM_XBUTTONDOWN,
    }
)


class POINT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("pt", POINT),
        ("mouseData", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]

BUTTON_NAMES = {
    WM_LBUTTONDOWN: "left",
    WM_RBUTTONDOWN: "right",
    WM_MBUTTONDOWN: "middle",
    WM_XBUTTONDOWN: "x",
}

# Own instance: the prototypes below must not change what other modules see on ctypes.windll.user32.
user32 = ctypes.WinDLL("user32")


def _configure_user32(api: Any) -> None:
    api.SetWindowsHookExW.restype = HHOOK
    api.SetWindowsHookExW.argtypes = [
        ctypes.c_int,
        LowLevelMouseProc,
        wintypes.HINSTANCE,
        wintypes.DWORD,
    ]
    api.CallNextHookEx.restype = LRESULT
    api.CallNextHookEx.argtypes = [HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
    api.UnhookWindowsHookEx.restype = wintypes.BOOL
    api.UnhookWindowsHookEx.argtypes = [HHOOK]
    api.PostThreadMessageW.restype = wintypes.BOOL
    api.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    api.PeekMessageW.restype = wintypes.BOOL
    api.PeekMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT, wintypes.UINT]
    api.GetMessageW.restype = ctypes.c_int  # 0 for WM_QUIT, -1 for an error
    api.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
    api.SetTimer.restype = ctypes.c_size_t
    api.SetTimer.argtypes = [wintypes.HWND, ctypes.c_size_t, wintypes.UINT, ctypes.c_void_p]
    api.KillTimer.restype = wintypes.BOOL
    api.KillTimer.argtypes = [wintypes.HWND, ctypes.c_size_t]
    api.GetCursorPos.restype = wintypes.BOOL
    api.GetCursorPos.argtypes = [ctypes.POINTER(POINT)]


_configure_user32(user32)


def is_mouse_down_message(w_param: int) -> bool:
    return int(w_param) in CLICK_DOWN_MESSAGES


def button_name(w_param: int) -> str:
    return BUTTON_NAMES.get(int(w_param), "unknown")


class _MouseHookThread(threading.Thread):
    """Sets the hook, runs the message loop Windows delivers it through, and removes the hook again.

    A hook on the GUI thread would make every mouse move in the system wait for that thread. This object owns the
    ctypes trampoline, and a running thread keeps itself alive, so the hook can never outlive the code it calls.
    """

    def __init__(self, api: Any, on_button_down: Callable[[int, int, int], None]) -> None:
        super().__init__(name="exilelens-mouse-dismiss", daemon=True)
        self._api = api
        self._on_button_down = on_button_down
        self._proc = LowLevelMouseProc(self._handle_event)
        self._hook = 0
        self._win32_thread_id = 0
        self._stop_requested = threading.Event()
        self._event_seen = False
        self._cursor: tuple[int, int] | None = None
        self._loss_logged = False
        self.ready = threading.Event()

    @property
    def hook_set(self) -> bool:
        return self.is_alive() and bool(self._hook)

    def request_stop(self) -> None:
        self._stop_requested.set()
        if self._win32_thread_id:
            self._api.PostThreadMessageW(self._win32_thread_id, WM_QUIT, 0, 0)

    def run(self) -> None:
        api = self._api
        msg = wintypes.MSG()
        self._win32_thread_id = threading.get_native_id()
        api.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)  # creates the queue a WM_QUIT needs
        self._set_hook()
        installed = bool(self._hook)
        self.ready.set()
        if not installed:
            return
        timer = api.SetTimer(None, 0, HOOK_CHECK_MS, None)
        try:
            while not self._stop_requested.is_set() and api.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == WM_TIMER:
                    self._check_hook()
        finally:
            if timer:
                api.KillTimer(None, timer)
            self._remove_hook()

    def _set_hook(self) -> None:
        # WH_MOUSE_LL in-process callbacks should pass hMod=NULL.
        self._hook = int(self._api.SetWindowsHookExW(WH_MOUSE_LL, self._proc, None, 0) or 0)

    def _remove_hook(self) -> None:
        hook, self._hook = self._hook, 0
        if hook:
            self._api.UnhookWindowsHookEx(hook)

    def _check_hook(self) -> None:
        """Windows drops a hook that answered too slowly and tells nobody. A cursor that moved without one event
        through the hook gives it away (or the mouse was over a program running as administrator: setting the hook
        again is harmless then)."""
        point = POINT()
        cursor = (int(point.x), int(point.y)) if self._api.GetCursorPos(ctypes.byref(point)) else self._cursor
        moved = self._cursor is not None and cursor != self._cursor
        self._cursor = cursor
        seen, self._event_seen = self._event_seen, False
        if seen:
            self._loss_logged = False
        if self._hook and (seen or not moved):
            return
        self._remove_hook()
        self._set_hook()
        if not self._loss_logged:
            self._loss_logged = True
            logger.warning("mouse_hook_lost set_again=%s", bool(self._hook))

    def _handle_event(self, n_code: int, w_param: int, l_param: int) -> int:
        # Windows waits for this return on every mouse event. No widgets, no logging, no lookups.
        self._event_seen = True
        if n_code >= 0 and is_mouse_down_message(int(w_param)):
            try:
                self._on_button_down(int(w_param), *self._point(int(l_param)))
            except Exception:  # noqa: BLE001 - a ctypes callback has nobody to raise to
                pass
        return int(self._api.CallNextHookEx(self._hook, n_code, w_param, l_param) or 0)

    @staticmethod
    def _point(l_param: int) -> tuple[int, int]:
        if not l_param:
            return 0, 0
        info = ctypes.cast(l_param, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
        return int(info.pt.x), int(info.pt.y)


class MouseClickDismissHook(QObject):
    """Global WH_MOUSE_LL observer on its own thread. Clicks are never consumed.

    ``clicked`` is emitted on the hook thread: connect it queued.
    """

    # int wParam, x, y so queued delivery stays off the hook stack.
    clicked = Signal(int, int, int)

    def __init__(self, parent: QObject | None = None, *, api: Any | None = None) -> None:
        super().__init__(parent)
        self._api = api or user32
        self._thread: _MouseHookThread | None = None

    @property
    def installed(self) -> bool:
        """Whether the hook is set now; a hook Windows dropped is noticed within ``HOOK_CHECK_MS``."""
        return self._thread is not None and self._thread.hook_set

    def simulate_click(self, w_param: int = WM_LBUTTONDOWN) -> None:
        """Test helper: report a click without installing a real hook."""
        self.clicked.emit(int(w_param), 0, 0)

    def start(self) -> bool:
        if self.installed:
            return True
        self.stop()
        owner = weakref.ref(self)  # the thread must not keep a dropped hook object alive

        def report(button: int, x: int, y: int) -> None:
            hook = owner()
            if hook is not None:
                hook.clicked.emit(button, x, y)

        thread = _MouseHookThread(self._api, report)
        thread.start()
        if not thread.ready.wait(START_TIMEOUT_S):
            thread.request_stop()  # it removes a hook that is set late
            logger.error("mouse_hook_start_timeout")
            return False
        if not thread.hook_set:
            logger.error("mouse_hook_install_failed")
            return False
        self._thread = thread
        return True

    def stop(self) -> None:
        thread, self._thread = self._thread, None
        if thread is None:
            return
        thread.request_stop()
        if thread is not threading.current_thread():
            thread.join(STOP_TIMEOUT_S)
            if thread.is_alive():
                logger.error("mouse_hook_stop_timeout")

    def __del__(self) -> None:
        # Dropped without stop(). Nothing here touches Qt or waits: only the thread is told to remove its hook.
        try:
            if self._thread is not None:
                self._thread.request_stop()
        except Exception:  # noqa: BLE001 - finalisers must never raise
            pass


def _dismiss_click_through(overlay: Any) -> None:
    """Click-through dismissal is an ExileLens-owned close, not a bare hide."""
    handler = getattr(overlay, "handle_observed_click", None)
    if callable(handler):
        handler()
        return
    overlay.dismiss()


def apply_observed_click(
    *,
    overlay: Any | None,
    controller: Any | None,
    on_idle_hook: Callable[[], None] | None = None,
) -> None:
    """Observe a click: invalidate pending presentation and hide overlay."""
    if controller is not None:
        controller.invalidate_presentation()
        if overlay is not None:
            generation = getattr(controller, "presentation_generation", None)
            if generation is not None:
                overlay.set_presentation_generation(int(generation))
            _dismiss_click_through(overlay)
        return
    if overlay is not None:
        _dismiss_click_through(overlay)
    if on_idle_hook is not None:
        on_idle_hook()
