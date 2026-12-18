"""A failed Shift+C capture is the player's situation: shown in the overlay, recorded locally, never reported.

Only a fault of ExileLens itself while routing the captured text is reported to the cloud error service.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from exilelens.app.controller_items import OWNED_CAPTURE_NOT_ITEM_MESSAGE, ItemCheckMixin
from exilelens.app.controller_price import PriceCheckFeature


def _items_feature() -> tuple[SimpleNamespace, list[tuple[int, str, dict[str, Any]]]]:
    emitted: list[tuple[int, str, dict[str, Any]]] = []
    feature = SimpleNamespace(
        _begin_failed_capture=lambda capture_id: 41,
        _emit_item_check_error=lambda request_id, message, **kwargs: emitted.append((request_id, message, kwargs)),
    )
    feature.fail_owned_capture = lambda *args, **kwargs: ItemCheckMixin.fail_owned_capture(feature, *args, **kwargs)
    return feature, emitted


def test_a_failed_capture_is_an_expected_refusal_and_stays_local() -> None:
    feature, emitted = _items_feature()

    request_id = ItemCheckMixin.fail_owned_capture(feature, 5, "Could not read hovered item.")

    assert request_id == 41
    assert emitted == [(41, "Could not read hovered item.", {"expected_refusal": True, "stage": "owned_capture"})]


def test_a_copy_that_is_not_an_item_stays_local() -> None:
    feature, emitted = _items_feature()

    ItemCheckMixin.fail_owned_capture_not_item(feature, 5, "Hello there, this is no item.")

    assert emitted[-1][1] == OWNED_CAPTURE_NOT_ITEM_MESSAGE
    assert emitted[-1][2]["expected_refusal"] is True


def test_an_expected_capture_failure_is_not_forwarded_to_cloud_reports(monkeypatch) -> None:  # noqa: ANN001
    from exilelens.cloud import hooks
    from exilelens.error_catalog import integration

    forwarded: list[str] = []
    recorded: list[str] = []
    monkeypatch.setattr(hooks, "error_recorded", lambda code, exc: forwarded.append(code))
    store = SimpleNamespace(record_error=lambda report: recorded.append(report.code))

    for expected in (True, False):
        integration.record_generic_failure(
            store, "Could not read hovered item.", el_code="EL-CHK-013", subsystem="item_check",
            stage="owned_capture", expected_refusal=expected,
        )

    assert recorded == ["EL-CHK-013", "EL-CHK-013"]  # both kept locally
    assert forwarded == ["EL-CHK-013"]  # only the unexpected one is reported


def test_a_routing_fault_of_exilelens_is_still_reported() -> None:
    calls: list[tuple[Any, str, dict[str, Any]]] = []

    def submit_clipboard_text(*_args: Any, **_kwargs: Any) -> int:
        raise RuntimeError("boom")

    items = SimpleNamespace(
        submit_clipboard_text=submit_clipboard_text,
        fail_owned_capture=lambda capture_id, message, **kwargs: calls.append((capture_id, message, kwargs)),
    )
    feature = SimpleNamespace(_items=items)

    PriceCheckFeature.on_capture_ready(feature, 9, "Item Class: Rings", (10, 20), 3)

    assert calls == [(9, "Could not analyze hovered item: boom", {"expected_refusal": False})]


def test_a_capture_timeout_from_the_hotkey_stays_local() -> None:
    calls: list[tuple[Any, str, dict[str, Any]]] = []
    items = SimpleNamespace(
        fail_owned_capture=lambda capture_id, message, **kwargs: calls.append((capture_id, message, kwargs)),
    )

    PriceCheckFeature.on_capture_failed(SimpleNamespace(_items=items), 9, "Could not read hovered item.")

    assert calls == [(9, "Could not read hovered item.", {})]
