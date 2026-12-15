"""One running copy of the app, not two.

MARKET-01B13 §16. Nothing stopped a second instance from starting, and two instances
register the same global Price Check hotkey — one keypress, two overlays, two searches
against a shared per-IP request budget. The second copy now detects the first and exits
cleanly instead.

Windows uses a named kernel mutex, which the OS releases even if the process is killed,
so a crash cannot leave the app permanently unstartable. Other platforms fall back to a
PID file that is treated as stale when the process it names is gone.

One copy per Windows user (owner decision, package N4). The mutex used to live in the
machine-wide ``Global\\`` namespace, so a second Windows user on the same PC could not start
the app at all, while the activation pipe and ``instance.json`` were already per user. Now
the mutex is in the session namespace and carries the user name. Two users on one PC can
each run a copy; their hotkeys only reach their own session.

Trade2 note: GGG's trade2 rate limits count per IP address, and ``trade2_policy.json`` is
per user, so two users' copies would not see each other's budget. Live trade2 is off
(``LIVE_TRADE2_AUTHORIZED = False`` in ``price_check/market_policy.py``), so nothing is
shared today; turning it on must account for this.
"""

from __future__ import annotations

import getpass
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

LOCK_PREFIX = "Local\\ExileLens.singleton."
#: Held machine-wide by releases before this change (and by PoE2ValueForMyBuild.exe). Only probed, never created: such a
#: copy still running for this same user must keep a newer copy from starting next to it. See docs/BRANDING.md.
LEGACY_LOCK_NAME = "Global\\PoE2ValueForMyBuild.singleton"
_ERROR_ALREADY_EXISTS = 183
_ERROR_ACCESS_DENIED = 5
_SYNCHRONIZE = 0x00100000


def _current_user() -> str:
    try:
        return getpass.getuser()
    except Exception:  # noqa: BLE001 - any failure falls back to the environment
        return os.environ.get("USERNAME") or os.environ.get("USER") or "user"


def lock_name(user: str | None = None) -> str:
    """The mutex name of one Windows user's copy (same user-name rule as the activation pipe)."""
    raw = user if user is not None else _current_user()
    return LOCK_PREFIX + re.sub(r"[^A-Za-z0-9_.-]", "_", raw or "user")


def _older_copy_running_for_this_user() -> bool:
    """This user's ``instance.json`` names another live process of the same executable it recorded."""
    try:
        from exilelens.app.instance_ipc import _process_image, _same_exe, read_instance_record

        record = read_instance_record()
        if record is None or record.pid == os.getpid():
            return False
        return _same_exe(_process_image(record.pid), record.exe)
    except Exception:  # noqa: BLE001 - the guard must never be the reason the app cannot start
        return False


@dataclass
class InstanceLock:
    """The outcome of trying to become the one running instance."""

    acquired: bool
    reason: str
    _release: Callable[[], None] | None = None

    def release(self) -> None:
        if self._release is not None:
            try:
                self._release()
            finally:
                self._release = None


def _acquire_windows(
    name: str,
    *,
    legacy_name: str | None = LEGACY_LOCK_NAME,
    older_copy_running: Callable[[], bool] = _older_copy_running_for_this_user,
) -> InstanceLock:
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    kernel32.OpenMutexW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.OpenMutexW.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

    handle = kernel32.CreateMutexW(None, True, name)
    last_error = ctypes.get_last_error()
    if not handle:
        # Without a handle we cannot tell; let the app start rather than block it.
        return InstanceLock(True, f"could not create the instance mutex (error {last_error})")
    if last_error == _ERROR_ALREADY_EXISTS:
        kernel32.CloseHandle(handle)
        return InstanceLock(False, "another instance already holds the lock")
    if legacy_name:
        legacy = kernel32.OpenMutexW(_SYNCHRONIZE, False, legacy_name)
        # Access denied: it exists, created by another user. Either way, only this user's own older copy counts.
        legacy_exists = bool(legacy) or ctypes.get_last_error() == _ERROR_ACCESS_DENIED
        if legacy:
            kernel32.CloseHandle(legacy)
        if legacy_exists and older_copy_running():
            kernel32.CloseHandle(handle)
            return InstanceLock(False, "an older version of the app is running for this user")
    return InstanceLock(True, "acquired", lambda: kernel32.CloseHandle(handle))


def _process_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return True
    return True


def _acquire_pidfile(path: Path) -> InstanceLock:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        try:
            existing = int(path.read_text(encoding="utf-8").strip() or 0)
        except (ValueError, OSError):
            existing = 0
        if existing and existing != os.getpid() and _process_alive(existing):
            return InstanceLock(False, f"another instance is running (pid {existing})")
    try:
        path.write_text(str(os.getpid()), encoding="utf-8")
    except OSError as exc:
        return InstanceLock(True, f"could not write the instance lock file ({exc})")

    def _release() -> None:
        try:
            if path.exists() and path.read_text(encoding="utf-8").strip() == str(os.getpid()):
                path.unlink()
        except OSError:
            pass

    return InstanceLock(True, "acquired", _release)


def acquire_single_instance_lock(
    *,
    name: str | None = None,
    pid_file: Path | None = None,
) -> InstanceLock:
    """Become the one running instance, or report that another already is.

    A failure to evaluate the lock resolves to *acquired* on purpose: the guard exists to
    stop a duplicate, and it must never be the reason the app cannot start at all.
    """
    if sys.platform == "win32" and pid_file is None:
        try:
            return _acquire_windows(name or lock_name())
        except Exception as exc:  # pragma: no cover - defensive
            return InstanceLock(True, f"instance lock unavailable ({exc})")

    if pid_file is None:
        from exilelens.app.settings import app_data_dir

        pid_file = app_data_dir() / "instance.pid"
    return _acquire_pidfile(Path(pid_file))
