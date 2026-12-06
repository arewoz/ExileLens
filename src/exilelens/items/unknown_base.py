"""Player-facing wording for an item whose base type the installed Path of Building does not know.

The bridge reports this as ``ITEM_UNSUPPORTED`` with the message ``item base type could not be resolved``
(runtime/lua/bridge.lua ``parse_item_object``). After a game patch that adds bases (for example new swords),
that is the normal outcome until Path of Building ships the new data, so the player is told what to do instead
of seeing the raw engine text. Only the wording changes: the item is still refused and never evaluated.
Flask/jewel refusals and localized clipboards (re-classified earlier) carry other messages and are untouched.
"""

from __future__ import annotations

from typing import Any

UNKNOWN_BASE_TITLE = "Item base not recognized"

_UNRESOLVED_BASE_MESSAGE = "item base type could not be resolved"


def is_unknown_base_error(error: Any) -> bool:
    code = str(getattr(error, "code", "") or "")
    message = str(getattr(error, "message", "") or "").strip().lower()
    return code == "ITEM_UNSUPPORTED" and message == _UNRESOLVED_BASE_MESSAGE


def unknown_base_message(error: Any) -> str:
    details = getattr(error, "details", None) or {}
    base = str(details.get("base_name") or "").strip() if isinstance(details, dict) else ""
    subject = f"this item's base type ({base})" if base else "this item's base type"
    return (
        f"Path of Building does not recognize {subject}, so ExileLens did not evaluate it. "
        "If the base is new in the current game version, update Path of Building and restart ExileLens."
    )
