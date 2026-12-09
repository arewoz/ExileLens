"""Player wording for the Upgrades page (board F states). No Qt: the page only lays these out."""

from __future__ import annotations

from typing import Any, Mapping

COPY_ITEM_STEP = "Click Copy Item on any listing"


def copy_item_step(hotkey: str = "", *, automatic: bool = False) -> str:
    """How a listing reaches ExileLens. By default the player presses the "check copied item" shortcut after Copy Item
    (one key press, one clipboard read). With automatic checks turned on in Settings, Copy Item alone is enough."""
    if automatic or not hotkey:
        return COPY_ITEM_STEP
    return f"Click Copy Item on a listing, then press {hotkey}"


def intro_text(copy_step: str = COPY_ITEM_STEP, *, listings_offered: bool = False) -> str:
    """The three steps of the Upgrades page. One step per line, and the trade-site promise on its own line: as one
    paragraph it read as a wall of text. ``listings_offered`` follows market_policy (off in the shipped build)."""
    third = f"3. {copy_step}"
    if listings_offered:
        third += ", or let ExileLens find and check the best listings for you"
    promise = ("ExileLens contacts the trade site only when you click Open on trade site or Find and check listings."
               if listings_offered else
               "ExileLens never contacts the trade site: the search opens in your own browser.")
    return (
        "1. Check slots to see where one good stat adds the most to your build.\n"
        "2. Open that slot's search on the official trade site in your browser.\n"
        f"{third}; the upgrades are listed here.\n\n"
        f"{promise}"
    )


# "Find and check listings": one click = one bounded run, no background polling. Hidden while
# market_policy.UPGRADE_LISTINGS_AUTHORIZED is False (the shipped state since the 2026-12-09 compliance audit).
LISTINGS_BUTTON = "Find and check 20 listings"
LISTINGS_HELPER = (
    "ExileLens searches the trade site for you, fetches the 20 best matches and checks each with Item Check against "
    "your build. Each click sends a few requests to pathofexile.com, without your account."
)
# "Open on trade site" sends the search first, so the page opens sorted by Sum. Only while the listings policy is on.
OPENING_SORTED = "Opening the search on the trade site, best matches for your build first…"


def opened_search_text(answer: Mapping[str, Any] | None) -> str:
    """What the page says after "Open on trade site" (sorted search, or the plain link as the fallback)."""
    answer = answer or {}
    if not answer.get("url"):
        said = str(answer.get("message") or "").strip()
        return ((said + " " if said else "") + "Opened the plain link instead: click the “Sum” column on the trade "
                "site to see the best matches first.")
    kept = answer.get("stats_kept")
    if not kept:
        return "Opened on the trade site, best matches for your build first."
    text = (f"Opened on the trade site, best matches first. The trade site takes only smaller searches without an "
            f"account, so the search has your {kept} strongest stats")
    if answer.get("floors_dropped"):
        return text + " and no resistance or attribute minimums."
    return text + "."


def listings_status_text(run: Mapping[str, Any] | None) -> tuple[str, str]:
    """(text, tone) for the last "Find and check listings" run; ("", "neutral") before the first."""
    run = run or {}
    state = str(run.get("state") or "")
    found = int(run.get("found") or 0)
    if state == "SEARCHING":
        return "Searching the trade site…", "neutral"
    if state == "CHECKING":
        checked = min(int(run.get("checked") or 0) + 1, max(found, 1))
        return f"Checking listing {checked} of {found} with Item Check…", "neutral"
    if state == "DONE":
        kept = run.get("stats_kept")
        reduced = (f" The trade site only takes smaller searches without an account, so ExileLens searched your "
                   f"{kept} strongest stats") if kept else ""
        if reduced:
            reduced += (" without the resistance and attribute minimums; Item Check still flags any listing that "
                        "loses them.") if run.get("floors_dropped") else "."
        if not found:
            return ("No listings above your minimum on the trade site right now. "
                    "A lower “Better by at least” finds more." + reduced), "neutral"
        upgrades = int(run.get("upgrades") or 0)
        plural = "s" if found != 1 else ""
        if upgrades:
            return (f"Checked {found} listing{plural}: {upgrades} upgrade{'s' if upgrades != 1 else ''} for your build."
                    + reduced), "ok"
        return f"Checked {found} listing{plural}: none is an upgrade for your build." + reduced, "neutral"
    if state == "FAILED":
        return str(run.get("message") or "Fetching listings failed."), "warn"
    return "", "neutral"
SORT_HINT = (
    "The trade site may list these results by price. Click the “Sum” column to see the best matches "
    "for your build first."
)
# Trade league (no silent default: links open only in a league the player has).
NO_LEAGUE_LABEL = "League not chosen"
NO_LEAGUE_HINT = "Choose a trade league at the top of the page to open this search."
LEAGUE_TOOLTIP = (
    "Trade league for the links. Auto-detect uses the league of the character you imported into Path of Building, "
    "else your saved or last known league. The list holds the leagues ExileLens knows about, the leagues of your "
    "PoB builds, plus Standard and Hardcore."
)


def auto_league_label(resolved: str, source: str = "") -> str:
    """The Auto-detect entry of the league picker, saying where the league came from."""
    if not resolved:
        return "Auto-detect"
    return f"Auto-detect ({resolved}, from your PoB build)" if source == "build" else f"Auto-detect ({resolved})"
BEAT_CURRENT_HELPER = "Turn off if nothing shows: the search then asks for half your current item's score."
MARGIN_LABEL = "Better by at least"
MARGIN_HELPER = (
    # The price-sort note lives once, above the results (SORT_HINT); here only what the number does.
    "Keeps near-equal items out: each 1% adds 10 points to the minimum Sum. +5% is about 5% more damage, "
    "10% more EHP, or a mix, than your current item. Lower it if nothing shows."
)
FIX_MINIMUM_HELPER = "Fix gaps sets its own minimum from the gaps this slot can close."
REDUCED_MINIMUM_HELPER = "A smaller search has no minimum. Full search brings the switch back."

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
    if value is None and view.get("minimum_source") == "REDUCED_SEARCH":
        return ("No minimum in a smaller search: your current item's score counts every stat of the full search, "
                "so Item Check judges each item you copy.")
    if value is None:
        return "No minimum: the search lists every matching item, best match first."
    source = str(view.get("minimum_source") or "")
    if source == "ITEM_CHECK_MINOR_UPGRADE":
        shown = f"{float(value):.0f}"
        return (f"Minimum weighted sum {shown}: the score Item Check needs to call an item at least a MINOR UPGRADE "
                "over your current one. The Sum is an estimate, so Item Check still judges each item you copy.")
    reason = {
        "EQUIPPED_ITEM_SCORE": "your current item's score in Path of Building",
        "EQUIPPED_ITEM_SCORE_PLUS_MARGIN": "",
        "POB_DEFAULT": "half your current item's score, as Path of Building's Trader sets it",
        "HEURISTIC_DEFICIT_FRACTION": "part of the gaps this slot can close",
    }.get(source, "")
    shown = f"{float(value):.1f}".rstrip("0").rstrip(".")
    if source == "EQUIPPED_ITEM_SCORE_PLUS_MARGIN":
        score = float(view.get("equipped_score") or 0.0)
        margin = float(view.get("margin_pct") or 0.0)
        # Spell out both parts: "plus 5% (50)" read as 5% of the score.
        score_text = f"{score:.1f}".rstrip("0").rstrip(".")
        return (f"Minimum weighted sum {shown}: your current item scores {score_text} in Path of Building, "
                f"plus {margin * 10:.0f} for the +{margin:.0f}% you asked for (10 points per 1%).")
    return f"Minimum weighted sum {shown}" + (f" ({reason})." if reason else ".")


def weight_value_text(weight: float) -> str:
    return f"{weight:.2f}".rstrip("0").rstrip(".") if abs(weight) < 100 else f"{weight:.0f}"


# --- UF-05 slot map (board A, board F 8-9) ---------------------------------------------------

MAP_INTRO = (
    "Path of Building measures, for each slot, what the best single stat would add next to what your whole "
    "current item adds now. Slots with the most room come first. A real item holds several stats, so Item Check "
    "still judges each item you copy."
)
JEWEL_SECONDS = 4


def jewel_caption(count: int) -> str:
    """Decision 10: jewels are checked only on request; say how long that takes before the player asks."""
    if count <= 0:
        return "Socketed jewels are checked only when you ask."
    total = count * JEWEL_SECONDS
    every = "the jewel" if count == 1 else f"all {count}"
    return (f"Checked only when you ask. Each jewel takes about {JEWEL_SECONDS} s, so about {total} s for {every}. "
            "Items you check with Shift + C in the meantime go first.")


def map_status_text(run: Mapping[str, Any]) -> tuple[str, str]:
    """The slot check's one status line and its button label ("" hides the button)."""
    status = str(run.get("status") or "IDLE")
    total = int(run.get("total") or 0)
    checked = int(run.get("checked") or 0)
    if status == "RUNNING":
        current = str(run.get("current_label") or "")
        done = f"{checked} of {total} slots checked"
        return (f"{done} · checking {current}…" if current else f"{done}…"), "Stop"
    if status == "STOPPED":
        return f"Stopped after {checked} of {total} slots.", "Resume"
    if status == "FAILED":
        _tone, title, _detail = state_text(str(run.get("failure_state") or "FAILED"))
        return f"{title}.", "Compare slots"
    if status == "DONE":
        if total == 0:
            return "No equipped items to check.", ""
        if not run.get("first"):
            return "Nothing stands out in your equipped slots. You can still search any slot.", "Check again"
        return f"{checked} of {total} slots checked.", "Check again"
    return ("Compares your equipped slots to find where an upgrade helps most, one slot at a time, while Item Check "
            "stays first in line. Search builds a trade search for one slot.", "Compare slots")


# --- UF-02 results of the active search (boards D and E) ------------------------------------------


def _pct(value: Any) -> str:
    if value is None:
        return "—"
    number = float(value)
    shown = f"{number:+.1f}".rstrip("0").rstrip(".")
    return f"{'+0' if shown in {'+0', '-0'} else shown}%"


def result_impact_text(row: Mapping[str, Any], *, mode: str = "") -> str:
    """ "Offense +4.2% · Defense −1%": Item Check's own axes, "—" where it couldn't measure."""
    parts = [f"Offense {_pct(row.get('offense_pct'))}", f"Defense {_pct(row.get('defense_pct'))}"]
    if mode == "FIX_MY_BUILD":
        gaps = int(row.get("gaps_closed") or 0)
        parts.insert(0, f"Closes {gaps} gap{'s' if gaps != 1 else ''}" if gaps else "Closes no gaps")
    return " · ".join(parts)


def pob_score_text(value: Any) -> str:
    """ "PoB +3.2%": PoB's weighted score against the equipped item, the rank inside a group; "" when unmeasured."""
    return "" if value is None else f"PoB {_pct(value)}"


def session_meta_text(session: Mapping[str, Any]) -> str:
    current = str(session.get("current_item") or "") or "Empty slot"
    checked = int(session.get("checked") or 0)
    return f"{current} equipped · {checked} item{'s' if checked != 1 else ''} checked"


def session_watch_text(session: Mapping[str, Any], *, automatic: bool = True) -> tuple[str, str]:
    """``automatic`` is the "check copied items automatically" setting: without it ExileLens reads the clipboard only
    when the player presses the shortcut, so the page must not say it is watching."""
    if int(session.get("rechecking") or 0):
        return f"Checking {session['rechecking']} items again…", "neutral"
    if session.get("watching"):
        return ("Watching for copied items" if automatic else "Ready for copied items"), "ok"
    if session.get("state") == "STALE":
        return "Out of date", "warn"
    return "Not watching", "neutral"


def session_empty_text(session: Mapping[str, Any], copy_step: str = COPY_ITEM_STEP) -> str:
    label = str(session.get("slot_label") or "this slot")
    current = str(session.get("current_item") or "") or f"your {label.lower()}"
    if session.get("watching"):
        return (f"Opened on the trade site. {copy_step}; ExileLens checks it against {current} "
                "and lists it here.")
    return "No copied items were checked for this search."


def misfit_text(item_class: str, slot_label: str) -> str:
    article = "an" if item_class[:1].lower() in "aeiou" else "a"
    return (f"Last copied item was {article} {item_class}. It doesn't fit {slot_label}, so it isn't in these results.")


def best_elsewhere_text(slot_label: str, other_label: str) -> str:
    return (f"Better in another slot. Every item checked so far does more in {other_label} than in {slot_label}.")


# --- "too complex" fallback (smaller search) -------------------------------------------------------

def smaller_search_text(size: Mapping[str, Any], next_step: int | None) -> str:
    """One line under the link buttons. The trade site's answer never reaches ExileLens; the player steps down."""
    used, full = int(size.get("weights") or 0), int(size.get("full") or 0)
    if size.get("reduced"):
        head = f"Smaller search: the {used} strongest of {full} stats."
        return head + (" Still too complex? Try an even smaller one." if next_step else "")
    if next_step:
        return f"Trade site says the search is too complex? Try a smaller one with the {next_step} strongest stats."
    return ""
