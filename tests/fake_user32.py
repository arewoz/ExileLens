"""A scripted ``user32`` for the hook threads: a real blocking message queue, recorded hooks, no system-wide hook.

Both hook threads run their production message loop against it, so a test can deliver a mouse or key event, post a
message, move the foreground window or let the "system" drop a hook, without touching the desktop it runs on.
"""

from __future__ import annotations

import ctypes
import queue
import threading
from typing import Any, Callable

WH_KEYBOARD_LL = 13
WH_MOUSE_LL = 14
WM_QUIT = 0x0012
WM_TIMER = 0x0113
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN = 0x0201


class FakeUser32:
    def __init__(self) -> None:
        self._messages: queue.Queue[int | threading.Event] = queue.Queue()
        self._handled: threading.Event | None = None
        self._next_handle = 100
        self.hooks: dict[int, tuple[int, Any]] = {}
        self.win_event_hooks: dict[int, Any] = {}
        self.installs: list[tuple[int, int]] = []  # (hook kind, installing thread)
        self.removals: list[tuple[int, int]] = []  # (handle, removing thread)
        self.posted: list[int] = []
        self.foreground = 0
        self.cursor = (10, 10)
        self.input_tick = 1000  # GetLastInputInfo: the time of the last input the system saw, from any device
        self.install_gate: threading.Event | None = None
        self.refuse_install = False

    # -- the API the hook threads call

    def SetWindowsHookExW(self, kind: int, proc: Any, _module: Any, _thread: int) -> int:  # noqa: N802
        if self.install_gate is not None:
            self.install_gate.wait(5.0)
        if self.refuse_install:
            return 0
        self._next_handle += 1
        self.installs.append((int(kind), threading.get_ident()))
        self.hooks[self._next_handle] = (int(kind), proc)
        return self._next_handle

    def UnhookWindowsHookEx(self, handle: int) -> int:  # noqa: N802
        self.removals.append((int(handle), threading.get_ident()))
        return int(self.hooks.pop(int(handle), None) is not None)

    def CallNextHookEx(self, *_args: Any) -> int:  # noqa: N802
        return 0

    def SetWinEventHook(self, _first, _last, _module, proc, _pid, _tid, _flags) -> int:  # noqa: ANN001, N802
        self._next_handle += 1
        self.win_event_hooks[self._next_handle] = proc
        return self._next_handle

    def UnhookWinEvent(self, handle: int) -> int:  # noqa: N802
        return int(self.win_event_hooks.pop(int(handle), None) is not None)

    def PeekMessageW(self, *_args: Any) -> int:  # noqa: N802
        return 0

    def GetMessageW(self, message: Any, *_args: Any) -> int:  # noqa: N802
        if self._handled is not None:
            self._handled.set()
            self._handled = None
        item = self._messages.get()
        if isinstance(item, threading.Event):
            self._handled = item
        code = 0 if isinstance(item, threading.Event) else item  # 0: WM_NULL
        message._obj.message = code
        return 0 if code == WM_QUIT else 1

    def TranslateMessage(self, _message: Any) -> int:  # noqa: N802
        return 0

    def DispatchMessageW(self, _message: Any) -> int:  # noqa: N802
        return 0

    def PostThreadMessageW(self, _thread: int, message: int, _wparam: int, _lparam: int) -> int:  # noqa: N802
        self.posted.append(int(message))
        self._messages.put(int(message))
        return 1

    def SetTimer(self, *_args: Any) -> int:  # noqa: N802
        return 1

    def KillTimer(self, *_args: Any) -> int:  # noqa: N802
        return 1

    def GetCursorPos(self, point: Any) -> int:  # noqa: N802
        point._obj.x, point._obj.y = self.cursor
        return 1

    def GetLastInputInfo(self, info: Any) -> int:  # noqa: N802
        info._obj.dwTime = self.input_tick
        return 1

    def GetForegroundWindow(self) -> int:  # noqa: N802
        return self.foreground

    # -- what a test does to the "system"

    def settle(self) -> None:
        """Wait until the hook thread has handled every posted message and waits for the next one."""
        handled = threading.Event()
        self._messages.put(handled)
        assert handled.wait(5.0), "the hook thread does not read its messages"

    def tick(self) -> None:
        self._messages.put(WM_TIMER)
        self.settle()

    def hook_proc(self, kind: int) -> Callable[..., int]:
        procs = [proc for hook_kind, proc in self.hooks.values() if hook_kind == kind]
        assert len(procs) == 1, f"expected one installed hook of kind {kind}, got {len(procs)}"
        return procs[0]

    def mouse(self, message: int, x: int, y: int) -> None:
        from exilelens.platform.windows.mouse_hook import MSLLHOOKSTRUCT

        event = MSLLHOOKSTRUCT()
        event.pt.x, event.pt.y = x, y
        self.cursor = (x, y)
        self.hook_proc(WH_MOUSE_LL)(0, message, ctypes.addressof(event))

    def key(self, vk: int, *, down: bool, extra_info: int = 0) -> int:
        from exilelens.platform.windows.low_level_keyboard import KBDLLHOOKSTRUCT

        event = KBDLLHOOKSTRUCT(vkCode=vk, dwExtraInfo=extra_info)
        self.input_tick += 1
        return self.hook_proc(WH_KEYBOARD_LL)(0, WM_KEYDOWN if down else WM_KEYUP, ctypes.addressof(event))

    def foreground_event(self, hwnd: int) -> None:
        """The window comes to the front and the system reports it (EVENT_SYSTEM_FOREGROUND)."""
        self.foreground = hwnd
        for proc in list(self.win_event_hooks.values()):
            proc(0, 0x0003, hwnd, 0, 0, 0, 0)
