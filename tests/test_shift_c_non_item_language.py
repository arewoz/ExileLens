"""Item Check (Shift+C) on a non-English client says so, instead of the generic "could not read" error.

The owned capture rejects copied text without the English item headers before Item Check runs, so the language
check (LANG-01) of the copied-item path never saw it: a German or French player got EL-CHK-013 "Could not read hovered
item." for every item. The capture now hands the copied text to Item Check, which words the error.
"""

from __future__ import annotations

from types import SimpleNamespace

from exilelens.app.controller_items import OWNED_CAPTURE_NOT_ITEM_MESSAGE, ItemCheckMixin
from exilelens.items.language_detect import UNSUPPORTED_LANGUAGE_TITLE

GERMAN_ITEM = (
    "Gegenstandsklasse: Stiefel\nSeltenheit: Selten\nSturm Gang\nLederstiefel\n--------\nRüstung: 41\n--------\n"
    "Anforderungen:\nStufe: 22\n--------\nGegenstandsstufe: 45\n--------\n+25% zu Feuerwiderstand\n"
)


def _feature() -> SimpleNamespace:
    calls: dict[str, list] = {"generic": [], "errors": []}
    feature = SimpleNamespace(
        calls=calls,
        _latest_request_id=0,
        lane=SimpleNamespace(raise_request_id=lambda _request_id: None),
        _begin_eval_feedback=lambda _request_id: None,
        fail_owned_capture=lambda request_id, message: calls["generic"].append((request_id, message)),
        _emit_item_check_error=lambda request_id, message, **kwargs: calls["errors"].append((request_id, message, kwargs)),
    )
    return feature


def test_a_non_english_item_copy_gets_the_language_message() -> None:
    feature = _feature()
    ItemCheckMixin.fail_owned_capture_not_item(feature, 7, GERMAN_ITEM)

    assert feature.calls["generic"] == []
    [(request_id, message, kwargs)] = feature.calls["errors"]
    assert request_id == 7 and feature._latest_request_id == 7
    assert kwargs["title"] == UNSUPPORTED_LANGUAGE_TITLE
    assert kwargs["stage"] == "unsupported_item_language" and kwargs["detected_language"] == "de"
    assert kwargs["expected_refusal"] is True
    assert "English" in message and "German" in message


def test_any_other_non_item_copy_keeps_the_could_not_read_error() -> None:
    for text in ("", "hello there", "Rarity: Strange\nSomething"):
        feature = _feature()
        ItemCheckMixin.fail_owned_capture_not_item(feature, 3, text)
        assert feature.calls["generic"] == [(3, OWNED_CAPTURE_NOT_ITEM_MESSAGE)], text
        assert feature.calls["errors"] == [], text
    assert OWNED_CAPTURE_NOT_ITEM_MESSAGE == "Could not read hovered item."


def test_the_capture_hands_a_non_item_read_to_item_check_with_its_text() -> None:
    from PySide6.QtWidgets import QApplication

    from exilelens.app.price_check_capture import PriceCheckCaptureCoordinator

    QApplication.instance() or QApplication([])

    coordinator = PriceCheckCaptureCoordinator(
        send_copy=lambda: True,
        read_sequence=lambda: 1,
        read_text=lambda: GERMAN_ITEM,
        is_poe_foreground_fn=lambda: True,
    )
    not_item: list[tuple[int, str]] = []
    failed: list[tuple[int, str]] = []
    coordinator.capture_not_item.connect(lambda request_id, text: not_item.append((request_id, text)))
    coordinator.capture_failed.connect(lambda request_id, message: failed.append((request_id, message)))
    assert coordinator.begin_capture((10, 20), request_id=5) == 5
    assert coordinator.route_clipboard_event(text=GERMAN_ITEM, sequence=2, anchor_screen_px=(10, 20))
    assert not_item == [(5, GERMAN_ITEM)] and failed == []
    assert coordinator.is_idle
    coordinator.shutdown()
