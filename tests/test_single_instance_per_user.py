"""One copy of the app per Windows user (owner decision, package N4).

The mutex used to be machine-wide (``Global\\``): a second Windows user on the same PC could not start the app. The
activation pipe and ``instance.json`` were already per user. A copy of an older release (which still holds the old
machine-wide name) running for the same user keeps a newer copy from starting next to it; another user's does not.

The real mutex tests use unique names only, never the app's own: the owner's real ExileLens may be running.
"""

from __future__ import annotations

import json
import os
import sys
import uuid

import pytest

from exilelens.app import single_instance
from exilelens.app.single_instance import acquire_single_instance_lock, lock_name

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="named kernel mutexes are Windows only")


def _unique(prefix: str) -> str:
    return f"Local\\exilelens-test-{prefix}-{uuid.uuid4().hex}"


def test_the_lock_name_is_per_windows_user_and_not_machine_wide() -> None:
    alice, bob = lock_name("alice"), lock_name("bob")
    assert alice != bob
    assert alice.startswith("Local\\") and "Global" not in alice
    assert lock_name("DOMAIN\\ann smith") == lock_name("DOMAIN_ann_smith"), "only safe characters in the name"
    assert "\\" not in lock_name("DOMAIN\\ann").removeprefix("Local\\")


def test_the_app_asks_for_this_user_s_lock(monkeypatch: pytest.MonkeyPatch) -> None:
    names: list[str] = []
    monkeypatch.setattr(single_instance.sys, "platform", "win32")
    monkeypatch.setattr(single_instance, "_current_user", lambda: "carol")
    monkeypatch.setattr(
        single_instance, "_acquire_windows", lambda name, **_: names.append(name) or single_instance.InstanceLock(True, "t")
    )
    assert acquire_single_instance_lock().acquired
    assert names == [lock_name("carol")]


@windows_only
def test_two_windows_users_each_run_one_copy() -> None:
    alice_name, bob_name = _unique("alice"), _unique("bob")
    alice = single_instance._acquire_windows(alice_name, legacy_name=None)
    bob = single_instance._acquire_windows(bob_name, legacy_name=None)
    try:
        assert alice.acquired and bob.acquired, "another user's copy does not block this one"
        second = single_instance._acquire_windows(alice_name, legacy_name=None)
        assert not second.acquired, "still one copy per user"
    finally:
        alice.release()
        bob.release()


@windows_only
def test_an_older_release_running_for_this_user_keeps_a_new_copy_from_starting() -> None:
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    legacy_name, name = _unique("legacy"), _unique("user")
    legacy = kernel32.CreateMutexW(None, True, legacy_name)   # what an older release holds
    assert legacy
    try:
        blocked = single_instance._acquire_windows(name, legacy_name=legacy_name, older_copy_running=lambda: True)
        assert not blocked.acquired and "older version" in blocked.reason
        other_user = single_instance._acquire_windows(name, legacy_name=legacy_name, older_copy_running=lambda: False)
        assert other_user.acquired, "the old name held by another user's older copy does not block this user"
        other_user.release()
        no_legacy = single_instance._acquire_windows(name, legacy_name=_unique("absent"), older_copy_running=lambda: True)
        assert no_legacy.acquired, "no older release running: this user's stale record does not matter"
        no_legacy.release()
    finally:
        kernel32.CloseHandle(legacy)


def test_an_older_copy_is_this_user_s_own_live_recorded_process(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    from exilelens.app import instance_ipc

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    record = instance_ipc.record_path()
    record.parent.mkdir(parents=True, exist_ok=True)
    exe = str(tmp_path / "old" / "ExileLens.exe")
    images = {4242: exe, 5151: str(tmp_path / "other.exe")}
    monkeypatch.setattr(instance_ipc, "_process_image", lambda pid: images.get(pid, ""))

    assert single_instance._older_copy_running_for_this_user() is False, "no record: nothing of this user's runs"
    for pid, expected in ((4242, True), (5151, False), (31337, False), (os.getpid(), False)):
        record.write_text(json.dumps({"pid": pid, "exe": exe, "started_at": 0}), encoding="utf-8")
        assert single_instance._older_copy_running_for_this_user() is expected, pid
