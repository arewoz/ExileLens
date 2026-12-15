"""The test suite's explicit switch for production code paths that behave differently under tests.

`tests/conftest.py` turns it on for the whole session. Nothing in the app does, and no environment variable can,
so a player's environment never reaches the test-only branches. Code that reads it today:

* `upgrade.listings.upgrade_listings_access` refuses trade requests (state TEST_RUNTIME), a second barrier
  behind the authorization constants for tests that flip them;
* `price_check.market_policy.resolve_strict_live` defaults strict live mode to off when no setting is given.

`worker.allowed_test_fault` is a separate gate: fault injection (`test_fault`) is refused in the packaged app.
"""

from __future__ import annotations

_active = False


def enable_test_runtime(active: bool = True) -> None:
    global _active
    _active = bool(active)


def is_test_runtime() -> bool:
    return _active
