"""Expected Item Check refusals: the item or build makes the check impossible, ExileLens did not fail.

They are still recorded locally (error list, diagnostics events) so support can see them, but they are not
forwarded to the opt-in cloud error reports: a refusal the player was told about in plain words is not a bug
group for the developer. Classification is by exception type and structured details, never by message text
(the cloud reporter never reads messages); the one existing exception is the unknown-base check, which keeps
using its own helper.

Real failures keep being reported, e.g. ``SlotResolutionFailed("no slot evaluations succeeded")`` or
``ItemUnsupported("PoB could not parse item")``.
"""

from __future__ import annotations

from exilelens.errors import (
    FLASK_REFUSAL,
    REFUSAL_DETAIL,
    ItemUnsupported,
    NoCompatibleSlot,
    NotPoe2Item,
    SlotResolutionFailed,
    UnsupportedGameLanguage,
)

UNSUPPORTED_EQUIPMENT_LAYOUT = "UNSUPPORTED_EQUIPMENT_LAYOUT"


def is_expected_refusal(exc: BaseException | None) -> bool:
    """True when ``exc`` is a refusal the player was told about, not an ExileLens failure."""
    if exc is None:
        return False
    if isinstance(exc, (NotPoe2Item, UnsupportedGameLanguage, NoCompatibleSlot)):
        # Not a PoE 2 item / a localized client / no slot in the build that accepts this item.
        return True
    details = getattr(exc, "details", None)
    details = details if isinstance(details, dict) else {}
    if isinstance(exc, SlotResolutionFailed):
        # PoB's own IsItemValidForSlot: the item cannot be worn with the build's current weapons.
        return details.get("weapon_layout") == UNSUPPORTED_EQUIPMENT_LAYOUT
    if isinstance(exc, ItemUnsupported):
        # Lazy: importing ``exilelens.items`` loads the whole evaluation stack.
        from exilelens.items.unknown_base import is_unknown_base_error

        # Flasks are not evaluated; a base the installed PoB does not know yet waits for a PoB update.
        return details.get(REFUSAL_DETAIL) == FLASK_REFUSAL or is_unknown_base_error(exc)
    return False
