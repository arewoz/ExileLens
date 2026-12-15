"""Tie a child process to the life of this process (PB-10).

The PoB worker is a second copy of the same executable. When ExileLens ended without its own shutdown (a crash, Task
Manager, ``os._exit`` of the exit watchdog) while Lua was busy, the worker stayed behind: invisible, holding the exe file
that the updater has to replace. Here the worker goes into a Windows Job Object with ``KILL_ON_JOB_CLOSE``. This process
holds the only handle to the job and never closes it, so Windows closes it when this process ends, however it ends, and
then ends every process in the job.

Off Windows nothing happens: the worker also ends when its stdin closes, once the call in flight is done.
"""

from __future__ import annotations

import ctypes
import logging
import subprocess
import sys
import threading
from ctypes import wintypes

logger = logging.getLogger(__name__)

JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS = 9


class _IoCounters(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_ulonglong),
        ("WriteOperationCount", ctypes.c_ulonglong),
        ("OtherOperationCount", ctypes.c_ulonglong),
        ("ReadTransferCount", ctypes.c_ulonglong),
        ("WriteTransferCount", ctypes.c_ulonglong),
        ("OtherTransferCount", ctypes.c_ulonglong),
    ]


class _BasicLimitInformation(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    ]


class _ExtendedLimitInformation(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _BasicLimitInformation),
        ("IoInfo", _IoCounters),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


_lock = threading.Lock()
_job: int | None = None
_kernel32 = None


def _api():
    global _kernel32
    if _kernel32 is None:
        # Own instance: the prototypes below must not change what other modules see on ctypes.windll.kernel32.
        api = ctypes.WinDLL("kernel32", use_last_error=True)
        api.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        api.CreateJobObjectW.restype = wintypes.HANDLE
        api.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        api.SetInformationJobObject.restype = wintypes.BOOL
        api.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        api.AssignProcessToJobObject.restype = wintypes.BOOL
        api.CloseHandle.argtypes = [wintypes.HANDLE]
        api.CloseHandle.restype = wintypes.BOOL
        _kernel32 = api
    return _kernel32


def _kill_on_close_job() -> int | None:
    """The one job of this process, created on first use. Its handle is deliberately never closed."""
    global _job
    with _lock:
        if _job is not None:
            return _job
        api = _api()
        handle = api.CreateJobObjectW(None, None)
        if not handle:
            logger.warning("worker_job_create_failed error=%s", ctypes.get_last_error())
            return None
        info = _ExtendedLimitInformation()
        info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not api.SetInformationJobObject(
            handle, JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS, ctypes.byref(info), ctypes.sizeof(info)
        ):
            logger.warning("worker_job_configure_failed error=%s", ctypes.get_last_error())
            api.CloseHandle(handle)
            return None
        _job = int(handle)
        return _job


def end_with_this_process(proc: subprocess.Popen) -> bool:
    """Make Windows end ``proc`` when this process ends. False when that could not be arranged (logged, not raised):
    the worker still runs, it only may outlive a crash of the app as before."""
    if sys.platform != "win32":
        return False
    process_handle = getattr(proc, "_handle", None)
    if not process_handle:
        return False
    try:
        job = _kill_on_close_job()
        if job is None:
            return False
        if not _api().AssignProcessToJobObject(job, int(process_handle)):
            logger.warning("worker_job_assign_failed pid=%s error=%s", proc.pid, ctypes.get_last_error())
            return False
    except OSError:
        logger.warning("worker_job_assign_failed pid=%s", proc.pid, exc_info=True)
        return False
    return True
