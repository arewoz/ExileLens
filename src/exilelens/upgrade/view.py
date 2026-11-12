"""Player wording for the Upgrades page (board F states). No Qt: the page only lays these out."""

from __future__ import annotations

from typing import Any, Mapping

INTRO = (
    "Builds a trade search for one slot from your build in Path of Building. You open it on the official "
    "trade site in your browser; ExileLens never contacts the trade site. Item Check still decides whether "
    "an item you find is an upgrade."
)
SORT_HINT = (
    "The trade site may list these results by price. Click the “Sum” column to see the best matches "
    "for your build first."
)
BEAT_CURRENT_HELPER = "Turn off if nothing shows: the search then asks for half your current item's score."
FIX_MINIMUM_HELPER = "Fix gaps sets its own minimum from the gaps this slot can close."

#: Page-level states (board F). Each is (tone, title, detail).
STATES: dict[str, tuple[str, str, str]] = {
    "NO_BUILD": ("plain", "No build loaded",
                 "Choose a Path of Building build from the tray menu. Upgrades searches the gear of that build."),
    "BUILDING": ("plain", "Loading your build",
                 "Path of Building is loading the build. Searches start as soon as it is ready."),
    "POB_NOT_CONNECTED": ("error", "Path of Building is not connected",
                          "Upgrades runs Path of Building's own trade search. Reconnect it from the tray or Settings, "
                          "then search again."),
    "QUERYMODS_MISSING": ("warn", "Path of Building has no trade data yet",
                          "Path of Building downloads its trade stat list when you first open its Trader window. "
                          "Open Trader once in Path of Building, then search again here. ExileLens never "
                          "downloads it for you."),
    "POB_INCOMPATIBLE": ("warn", "This Path of Building version is not supported for Upgrades",
                         "Its trade search changed in a way ExileLens does not recognise. Item Check is not "
                         "affected. Update ExileLens or Path of Building."),
    "UNSUPPORTED_SLOT": ("plain", "No trade search for this slot",
                         "Path of Building has no weighted trade search for the item type in this slot."),
    "NOTHING_TO_FIX": ("plain", "Nothing to fix in this slot",
                       "No gap of your build can be closed by a modifier in this slot. Try Stronger build."),
    "NO_WEIGHTS": ("plain", "Nothing stands out for this slot",
                   "Path of Building found no modifier here that moves your build. Try another slot."),
    "NOT_ANALYZED": ("plain", "Fix gaps needs Analyze Build",
                     "Fix gaps searches for what your build is missing. Run Analyze Build first so ExileLens "
                     "knows the gaps."),
    "FAILED": ("error", "The search could not be built",
               "Path of Building could not build a trade search for this slot. Try again or pick another slot. "
               "Item Check is not affected."),
    "STALE": ("warn", "Your build changed",
              "This search was built for the build as it was. Check again to update it."),
}


def failure_state(failure: Mapping[str, Any]) -> str:
    """Board F state for a failed search (``upgrade_search_failed`` payload)."""
    code = str(failure.get("code") or "")
    reason = str(failure.get("reason") or "")
    if code in {"NO_BUILD_LOADED", "STALE_BUILD_GENERATION"}:
        return "NO_BUILD"
    if code in {"WORKER_UNHEALTHY", "POB_BOOT_FAILED", "POB_PATH_INVALID", "WorkerUnhealthy"}:
        return "POB_NOT_CONNECTED"
    if code == "TRADE_WEIGHTS_UNAVAILABLE":
        return "QUERYMODS_MISSING" if reason == "QUERYMODS_MISSING" else "POB_INCOMPATIBLE"
    if code == "TRADE_WEIGHTS_FAILED" and reason == "UNSUPPORTED_SLOT":
        return "UNSUPPORTED_SLOT"
    return "FAILED"


def state_text(state: str) -> tuple[str, str, str]:
    return STATES.get(state, STATES["FAILED"])


def minimum_text(view: Mapping[str, Any]) -> str:
    """One line on the minimum weighted sum and where it came from."""
    value = view.get("minimum")
    if value is None:
        return "No minimum: the search lists every matching item, best match first."
    source = str(view.get("minimum_source") or "")
    reason = {
        "EQUIPPED_ITEM_SCORE": "your current item's score in Path of Building",
        "POB_DEFAULT": "half your current item's score, as Path of Building's Trader sets it",
        "HEURISTIC_DEFICIT_FRACTION": "part of the gaps this slot can close",
    }.get(source, "")
    shown = f"{float(value):.1f}".rstrip("0").rstrip(".")
    return f"Minimum weighted sum {shown}" + (f" ({reason})." if reason else ".")


def weight_value_text(weight: float) -> str:
    return f"{weight:.2f}".rstrip("0").rstrip(".") if abs(weight) < 100 else f"{weight:.0f}"
