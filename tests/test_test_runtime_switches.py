"""Test-only branches in production code are reached through explicit switches, never through the test runner's environment."""

from __future__ import annotations

import sys

import pytest

from exilelens import runtime_mode
from exilelens.price_check import market_policy
from exilelens.upgrade import listings as L
from exilelens.worker import allowed_test_fault


def test_the_suite_turns_the_switch_on() -> None:
    assert runtime_mode.is_test_runtime() is True


def test_the_runner_environment_alone_changes_nothing(monkeypatch) -> None:
    """A player whose environment happens to hold PYTEST_CURRENT_TEST gets the shipped behavior."""
    monkeypatch.setattr(runtime_mode, "_active", False)
    monkeypatch.setenv("PYTEST_CURRENT_TEST", "tests/x.py::y (call)")
    monkeypatch.setattr(market_policy, "UPGRADE_LISTINGS_AUTHORIZED", True)
    for name in (market_policy.TRADE2_KILL_SWITCH_ENV, *market_policy.LEGACY_TRADE2_KILL_SWITCH_ENVS, L.DISABLE_ENV):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr("exilelens.security_audit.network_disabled", lambda: False)
    assert L.upgrade_listings_access().state == L.AVAILABLE
    monkeypatch.delenv("POE2VALUE_LIVE_TRADE2_STRICT", raising=False)
    assert market_policy.resolve_strict_live() is True


def test_the_switch_blocks_listings_and_relaxes_strict_live(monkeypatch) -> None:
    monkeypatch.setattr(market_policy, "UPGRADE_LISTINGS_AUTHORIZED", True)
    for name in (market_policy.TRADE2_KILL_SWITCH_ENV, *market_policy.LEGACY_TRADE2_KILL_SWITCH_ENVS, L.DISABLE_ENV):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr("exilelens.security_audit.network_disabled", lambda: False)
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    assert L.upgrade_listings_access().state == L.TEST_RUNTIME
    monkeypatch.delenv("POE2VALUE_LIVE_TRADE2_STRICT", raising=False)
    assert market_policy.resolve_strict_live() is False
    assert market_policy.resolve_strict_live(True) is True        # an explicit setting still wins


def test_fault_injection_is_refused_in_the_packaged_app(monkeypatch) -> None:
    assert allowed_test_fault("corrupt_restore") == "corrupt_restore"
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    with pytest.raises(ValueError, match="packaged app"):
        allowed_test_fault("corrupt_restore")


def test_a_registered_settings_reader_does_not_outlive_its_test_part_one() -> None:
    market_policy.register_settings_reader(lambda: object())


def test_a_registered_settings_reader_does_not_outlive_its_test_part_two() -> None:
    assert market_policy._settings_reader is None
