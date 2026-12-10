"""Expected Item Check refusals are recorded locally but never forwarded to cloud error reports.

A refusal the player was told about in plain words (an off-hand that cannot be worn with the build's
two-handed weapon, a flask, a non-item clipboard, a localized client, no build loaded) is not a bug group
for the developer. Real failures keep being forwarded.
"""
from __future__ import annotations

import pytest

from exilelens.cloud import hooks
from exilelens.error_catalog.integration import record_engine_error, record_generic_failure
from exilelens.error_catalog.refusals import is_expected_refusal
from exilelens.error_catalog.session import ErrorContextStore
from exilelens.errors import (
    FLASK_REFUSAL,
    REFUSAL_DETAIL,
    CalcFailed,
    ItemUnsupported,
    NoCompatibleSlot,
    NotPoe2Item,
    RestoreFailed,
    SlotResolutionFailed,
    UnsupportedGameLanguage,
)

pytestmark = pytest.mark.itemcheck

LAYOUT_REFUSAL = SlotResolutionFailed(
    "This off-hand item can't be equipped with the main-hand weapon in your Path of Building build.",
    {"weapon_layout": "UNSUPPORTED_EQUIPMENT_LAYOUT"},
)
REFUSALS = [
    LAYOUT_REFUSAL,
    ItemUnsupported("flask items are not supported for equipment evaluation", {REFUSAL_DETAIL: FLASK_REFUSAL}),
    ItemUnsupported("item base type could not be resolved", {"base_name": "New Sword"}),
    NotPoe2Item("unsupported clipboard text"),
    UnsupportedGameLanguage("localized client", {"language_code": "de"}),
    NoCompatibleSlot("item has no compatible replacement slots in the loaded build"),
]
FAILURES = [
    SlotResolutionFailed("no slot evaluations succeeded"),
    SlotResolutionFailed("ambiguous", {"weapon_layout": "AMBIGUOUS_WEAPON_LAYOUT"}),
    ItemUnsupported("PoB could not parse item"),
    ItemUnsupported("flask items are not supported", {}),  # untagged: not a known refusal
    CalcFailed("calc failed"),
    RestoreFailed("restore failed"),
]


class _Errors:
    def __init__(self) -> None:
        self.codes: list[str] = []

    def capture_exception(self, code: str, exc: BaseException | None) -> bool:
        self.codes.append(code)
        return True


class _Services:
    def __init__(self) -> None:
        self.errors = _Errors()


@pytest.fixture
def forwarded():
    services = _Services()
    hooks.register(services)
    try:
        yield services.errors.codes
    finally:
        hooks.register(None)


@pytest.mark.parametrize("exc", REFUSALS, ids=lambda e: f"{type(e).__name__}")
def test_refusals_are_classified_as_expected(exc):
    assert is_expected_refusal(exc)


@pytest.mark.parametrize("exc", FAILURES, ids=lambda e: f"{type(e).__name__}:{e.message[:20]}")
def test_failures_are_not_classified_as_refusals(exc):
    assert not is_expected_refusal(exc)


def test_none_and_plain_exceptions_are_not_refusals():
    assert not is_expected_refusal(None)
    assert not is_expected_refusal(ValueError("x"))


@pytest.mark.parametrize("exc", REFUSALS, ids=lambda e: f"{type(e).__name__}")
def test_engine_refusal_is_recorded_locally_but_not_forwarded(exc, forwarded):
    store = ErrorContextStore()
    report = record_engine_error(store, exc, subsystem="item_check", stage="item_check")
    assert store.last_error is report
    assert forwarded == []


@pytest.mark.parametrize("exc", FAILURES, ids=lambda e: f"{type(e).__name__}:{e.message[:20]}")
def test_engine_failure_is_still_forwarded(exc, forwarded):
    store = ErrorContextStore()
    report = record_engine_error(store, exc, subsystem="item_check", stage="item_check")
    assert forwarded == [report.code]


def test_weapon_layout_refusal_keeps_its_local_code(forwarded):
    store = ErrorContextStore()
    report = record_engine_error(store, LAYOUT_REFUSAL, subsystem="item_check")
    assert report.code == "EL-CHK-006"
    assert forwarded == []


def test_generic_refusal_is_not_forwarded_but_generic_failure_is(forwarded):
    store = ErrorContextStore()
    record_generic_failure(store, "No build loaded", el_code="EL-CHK-013", subsystem="item_check", expected_refusal=True)
    assert store.last_error is not None
    assert forwarded == []
    record_generic_failure(store, "Could not analyze this item.", el_code="EL-CHK-013", subsystem="item_check")
    assert forwarded == ["EL-CHK-013"]
