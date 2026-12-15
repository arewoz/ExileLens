"""Upgrade Finder: fetch the best listings of a search and turn them into item texts for Item Check (no Qt).

DORMANT since the GGG compliance audit of 2026-12-09: ``market_policy.UPGRADE_LISTINGS_AUTHORIZED`` is False, so nothing
here sends a request and the Upgrades tab does not offer it. The trade API is not in GGG's API Reference or Data
Exports; this code stays for the day GGG documents or authorizes the access.

What it does when the policy is on (as in 1.1.0 and 1.1.1): the Upgrades tab searches the trade site and fetches the
top listings itself, so every listing is judged by Item Check instead of by the linear weighted sum. Scope and limits:

- Upgrades tab only. The market provider (price check) stays behind ``market_policy.LIVE_TRADE2_AUTHORIZED``. Both
  take the no-network check, the kill switch and their policy constant from ``market_policy`` (the one trade2 gate).
- One player click starts one run: at most ``MAX_SEARCHES`` searches (plus ``MAX_SHRINKS`` smaller retries when the
  site calls the search too complex) and ``WANT`` listings. No background polling.
- Anonymous: no session cookie, no login, no account data kept. ExileLens identifies itself (``USER_AGENT``).
- The shared trade2 rate-limit state applies; a run never waits longer than ``MAX_PACING_WAIT`` for the site.
- The audit/no-network build and the trade2 kill switch (``EXILELENS_TRADE2=0``; the older
  ``EXILELENS_UPGRADE_LISTINGS=0`` still works) turn it off; tests never reach the network.

Listing texts stay in memory only. They are never logged or persisted.
"""

from __future__ import annotations

import copy
import json
import logging
import re
import time
import urllib.parse
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping

from exilelens._version import __version__
from exilelens.price_check import market_policy
from exilelens.price_check.market_policy import UPGRADE_LISTINGS_AUTHORIZED  # noqa: F401 - re-exported for callers
from exilelens.price_check.trade2_client import Trade2Client, Trade2Error
from exilelens.price_check.trade2_query_validation import InvalidTradeQuery
from exilelens.price_check.transport import AuthorizedTransport, Trade2Transport, UrllibTransport
from exilelens.upgrade.trade_link import TRADE_SEARCH_BASE

logger = logging.getLogger(__name__)

USER_AGENT = f"ExileLens/{__version__} (upgrade-finder; +https://github.com/arewoz/ExileLens)"
DISABLE_ENV = market_policy.TRADE2_KILL_SWITCH_ENV
WANT = 20
FIRST_BATCH = 10
CLIP_TOTAL = 10_000  # the trade site stops counting here; the order is then only over the matches it collected
MAX_SEARCHES = 3
MAX_PACING_WAIT = 15.0

NETWORK_DISABLED = "NETWORK_DISABLED"
DISABLED_BY_ENV = "DISABLED_BY_ENV"
NOT_AUTHORIZED = "NOT_AUTHORIZED"
TEST_RUNTIME = "TEST_RUNTIME"
AVAILABLE = "AVAILABLE"

_REASONS = {
    NETWORK_DISABLED: "Network access is disabled in this build.",
    DISABLED_BY_ENV: market_policy.TRADE2_KILLED_REASON,
    NOT_AUTHORIZED: "Fetching listings is not available in this version.",
    TEST_RUNTIME: "No network in tests.",
    AVAILABLE: "",
}


@dataclass(frozen=True)
class ListingsAccess:
    state: str
    network_permitted: bool
    reason: str


def upgrade_listings_access() -> ListingsAccess:
    """May the Upgrades tab send a trade request right now? Checked again before every request."""
    from exilelens.runtime_mode import is_test_runtime
    from exilelens.security_audit import network_disabled

    if network_disabled():
        state = NETWORK_DISABLED
    elif market_policy.trade2_kill_switch_engaged():
        state = DISABLED_BY_ENV
    elif not market_policy.trade2_feature_authorized(market_policy.Trade2Feature.UPGRADE_LISTINGS):
        state = NOT_AUTHORIZED
    elif is_test_runtime():
        state = TEST_RUNTIME
    else:
        state = AVAILABLE
    return ListingsAccess(state, state == AVAILABLE, _REASONS[state])


def upgrade_listings_client(transport: Trade2Transport | None = None) -> Trade2Client:
    """A trade2 client for the Upgrades tab. The default transport asks ``upgrade_listings_access`` on every request."""
    if transport is None:
        transport = AuthorizedTransport(UrllibTransport(), upgrade_listings_access)
    return Trade2Client(transport=transport, user_agent=USER_AGENT)


# --- listing JSON -> Copy Item text ------------------------------------------------------------------------------

# Trade category -> the "Item Class:" line of a copied item. Unknown categories leave the line out; Path of Building
# then reads the class from the base type.
ITEM_CLASS_BY_CATEGORY = {
    "armour.helmet": "Helmets", "armour.chest": "Body Armours", "armour.gloves": "Gloves", "armour.boots": "Boots",
    "armour.shield": "Shields", "armour.buckler": "Bucklers", "armour.focus": "Foci", "armour.quiver": "Quivers",
    "accessory.amulet": "Amulets", "accessory.ring": "Rings", "accessory.belt": "Belts",
    "weapon.bow": "Bows", "weapon.crossbow": "Crossbows", "weapon.wand": "Wands", "weapon.staff": "Staves",
    "weapon.warstaff": "Quarterstaves", "weapon.sceptre": "Sceptres", "weapon.spear": "Spears",
    "weapon.claw": "Claws", "weapon.dagger": "Daggers", "weapon.flail": "Flails", "weapon.talisman": "Talismans",
    "weapon.onemace": "One Hand Maces", "weapon.twomace": "Two Hand Maces", "weapon.onesword": "One Hand Swords",
    "weapon.twosword": "Two Hand Swords", "weapon.oneaxe": "One Hand Axes", "weapon.twoaxe": "Two Hand Axes",
    "jewel": "Jewels",
}

_TAGGED = re.compile(r"<[^>]+>\{([^}]+)\}")
_LINK = re.compile(r"\[([^|\]]+\|)?([^\]]+)\]")
_DEFENCE_PROPERTIES = ("Armour", "Evasion Rating", "Energy Shield", "Spirit", "Block chance")
# Mod lists of a fetched item, in Copy Item order, with the suffix the game prints after such a line.
_MOD_SECTIONS = (
    (("enchantMods", "(enchant)"), ("runeMods", "(rune)")),
    (("implicitMods", "(implicit)"),),
    (("fracturedMods", "(fractured)"), ("explicitMods", ""), ("desecratedMods", "(desecrated)"),
     ("craftedMods", "(crafted)")),
)
_SEPARATOR = "--------"


def plain(text: Any) -> str:
    """Trade markup to plain text: ``[Resistances|Cold Resistance]`` -> ``Cold Resistance``."""
    line = _TAGGED.sub(lambda match: match.group(1), str(text or ""))
    return _LINK.sub(lambda match: match.group(2), line).strip()


def _mod(row: Any) -> str:
    if isinstance(row, Mapping):
        return plain(row.get("description") or row.get("text") or "")
    return plain(row)


def _property(item: Mapping[str, Any], name: str) -> str:
    for row in item.get("properties") or []:
        if isinstance(row, Mapping) and plain(row.get("name")) == name:
            values = row.get("values") or []
            if values and isinstance(values[0], (list, tuple)) and values[0]:
                return str(values[0][0]).strip()
    return ""


def item_class_for(body: Mapping[str, Any] | None) -> str:
    try:
        option = body["query"]["filters"]["type_filters"]["filters"]["category"]["option"]  # type: ignore[index]
    except (KeyError, TypeError):
        return ""
    return ITEM_CLASS_BY_CATEGORY.get(str(option or ""), "")


def price_text(listing: Mapping[str, Any] | None) -> str:
    price = (listing or {}).get("price") if isinstance(listing, Mapping) else None
    if not isinstance(price, Mapping) or price.get("amount") in (None, ""):
        return ""
    amount = price.get("amount")
    if isinstance(amount, float) and amount.is_integer():
        amount = int(amount)
    kind = str(price.get("type") or "~price").strip()
    return f"{kind} {amount} {str(price.get('currency') or '').strip()}".strip()


def listing_text(entry: Mapping[str, Any], *, item_class: str = "") -> str:
    """The fetched listing as a Copy Item text Item Check reads. Empty when the item cannot be judged."""
    item = entry.get("item") if isinstance(entry.get("item"), Mapping) else {}
    if not item or item.get("identified") is False:
        return ""
    base = plain(item.get("typeLine") or item.get("baseType"))
    if not base:
        return ""
    head = [f"Item Class: {item_class}"] if item_class else []
    head.append(f"Rarity: {str(item.get('rarity') or 'Rare').strip().title()}")
    name = plain(item.get("name"))
    if name:
        head.append(name)
    head.append(base)
    sections = ["\n".join(head)]
    props = []
    quality = _property(item, "Quality")
    if quality:
        props.append(f"Quality: {quality}")
    props.extend(f"{name}: {value}" for name in _DEFENCE_PROPERTIES if (value := _property(item, name)))
    if props:
        sections.append("\n".join(props))
    sockets = [row for row in item.get("sockets") or [] if isinstance(row, Mapping) or row]
    if sockets:
        sections.append("Sockets: " + " ".join("S" for _ in sockets))
    if item.get("ilvl"):
        sections.append(f"Item Level: {int(item['ilvl'])}")
    for group in _MOD_SECTIONS:
        lines = []
        for key, suffix in group:
            for row in item.get(key) or []:
                text = _mod(row)
                if text and text not in lines:
                    lines.append(f"{text} {suffix}".strip() if suffix else text)
        if lines:
            sections.append("\n".join(lines))
    flags = [word for key, word in (("mirrored", "Mirrored"), ("corrupted", "Corrupted")) if item.get(key)]
    if flags:
        sections.append("\n".join(flags))
    note = price_text(entry.get("listing"))
    if note:
        sections.append(f"Note: {note}")
    return f"\n{_SEPARATOR}\n".join(sections) + "\n"


def weighted_sum(entry: Mapping[str, Any]) -> float | None:
    """The search's weighted sum for this listing ("Sum: 123.4" in the pseudo mods), when the site sent it."""
    item = entry.get("item") if isinstance(entry.get("item"), Mapping) else {}
    for row in item.get("pseudoMods") or []:
        match = re.search(r"Sum:\s*(-?[\d.]+)", _mod(row))
        if match:
            try:
                return float(match.group(1))
            except ValueError:
                return None
    return None


# --- search, narrow, fetch ----------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Listing:
    listing_id: str
    text: str = field(repr=False)
    weight: float | None = None
    price: str = ""


@dataclass
class ListingsOutcome:
    listings: list[Listing]
    total: int
    searches: int
    fetches: int
    minimum: float | None
    clipped: bool = False
    skipped: int = 0  # unidentified or unreadable listings
    stats_kept: int | None = None  # weighted stats left after "too complex" answers; None when the full search went
    floors_dropped: bool = False  # the resistance/attribute floors had to go too


class ListingsError(Exception):
    """A run that ended without listings. ``code`` is stable; ``message`` is shown to the player."""

    def __init__(self, code: str, message: str, *, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retry_after = retry_after


def _wait_text(seconds: float | None) -> str:
    return f"{int(seconds + 0.999)} s" if seconds else "a moment"


def site_message(exc: Trade2Error) -> str:
    """The trade site's own error text from a rejected request ({"error": {"message": ...}}), or ""."""
    text = str(exc)
    start = text.find("{")
    if start >= 0:
        try:
            payload = json.loads(text[start:])
        except ValueError:
            payload = None
        error = payload.get("error") if isinstance(payload, dict) else None
        if isinstance(error, dict) and error.get("message"):
            return str(error["message"]).strip()[:200]
    if text and not text.startswith("trade2 HTTP"):
        return text.strip()[:200]
    return ""


def _error(exc: Trade2Error) -> ListingsError:
    code = exc.code
    if code == "not_permitted":
        return ListingsError("NOT_PERMITTED", upgrade_listings_access().reason or "Fetching listings is off.")
    if code in {"rate_limited", "rate_limit_pacing"}:
        return ListingsError("RATE_LIMITED", f"The trade site asks to wait {_wait_text(exc.retry_after)}. Try again then.",
                             retry_after=exc.retry_after)
    if code == "bad_request":
        said = site_message(exc)
        if "too complex" in said.lower():
            return ListingsError("TOO_COMPLEX", f"The trade site says: {said}")
        tail = f" It said: {said}" if said else ""
        return ListingsError("REJECTED", f"The trade site rejected this search.{tail} Try a smaller search.")
    if code in {"network_error", "timeout"}:
        return ListingsError("NETWORK", "Couldn't reach the trade site.")
    if code in {"forbidden", "auth_required", "http_error"}:
        status = f" (HTTP {exc.http_status})" if exc.http_status else ""
        return ListingsError("REFUSED", f"The trade site refused the request{status}.")
    return ListingsError("FAILED", "Fetching listings failed.")


def _call(fn: Callable[..., Any], *args: Any, wait: Callable[[float], None], **kwargs: Any) -> Any:
    """One trade request; a short pacing wait is taken once, anything longer ends the run."""
    for attempt in (1, 2):
        try:
            return fn(*args, **kwargs)
        except Trade2Error as exc:
            short = exc.retry_after is not None and 0 < exc.retry_after <= MAX_PACING_WAIT
            if exc.code in {"rate_limited", "rate_limit_pacing"} and short and attempt == 1:
                wait(float(exc.retry_after))
                continue
            raise _error(exc) from exc
        except InvalidTradeQuery as exc:  # the local body check, before any request
            raise ListingsError("REJECTED", "This search can't be sent to the trade site. Try a smaller search.") from exc
    raise ListingsError("FAILED", "Fetching listings failed.")


def _weight_group(body: Mapping[str, Any]) -> Mapping[str, Any] | None:
    for group in (body.get("query") or {}).get("stats") or []:
        if isinstance(group, Mapping) and group.get("type") == "weight":
            return group
    return None


def _minimum(body: Mapping[str, Any]) -> float | None:
    group = _weight_group(body)
    value = (group or {}).get("value") or {}
    try:
        return float(value["min"]) if value.get("min") is not None else None
    except (TypeError, ValueError):
        return None


def _live_filters(group: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    return [row for row in group.get("filters") or [] if isinstance(row, Mapping) and not row.get("disabled")]


def _weight_of(row: Mapping[str, Any]) -> float:
    try:
        return abs(float((row.get("value") or {}).get("weight") or 0.0))
    except (TypeError, ValueError):
        return 0.0


#: Smaller forms tried after "Query is too complex", in order: (weighted stats kept, keep the hard floors).
#: Without an account the site's limit is low and moves with its load (2026-12-06: 4 weighted stats plus one pseudo
#: resistance floor was still refused). Floors go last: Item Check still flags a listing that loses a resistance cap.
SIZE_STEPS: tuple[tuple[int, bool], ...] = ((10, True), (5, True), (5, False), (3, False))
MAX_SHRINKS = len(SIZE_STEPS)


class SearchSizeMemory:
    """The smallest form the site needed in this app run, so the next click starts there (fewer refused searches).

    It also counts, for this app run, how often the site refused a form as too complex and which form each search
    finally went out in (``None`` = the full search), so the logs show how often the step-down is needed."""

    def __init__(self) -> None:
        self.step: int | None = None
        self.refused: int = 0
        self.sent_at: dict[int | None, int] = {}

    def remember(self, step: int | None) -> None:
        self.sent_at[step] = self.sent_at.get(step, 0) + 1
        if step is not None and (self.step is None or step > self.step):
            self.step = step

    def note_refused(self) -> None:
        self.refused += 1

    def summary(self) -> str:
        """``refused=2 full=1 step1=0 step2=3 ...``: counts only, never a query or a listing."""
        parts = [f"refused={self.refused}", f"full={self.sent_at.get(None, 0)}"]
        parts += [f"step{index}={self.sent_at.get(index, 0)}" for index in range(len(SIZE_STEPS))]
        return " ".join(parts)


SEARCH_SIZE = SearchSizeMemory()


def shrink_body(body: Mapping[str, Any], size: int, *, keep_floors: bool = True) -> dict[str, Any] | None:
    """The search with only its ``size`` heaviest weighted stats (and without its hard floors if asked).

    The minimum goes: it is the current item's score over every weighted stat, so it can't be compared on fewer stats;
    the search still sorts by the weighted sum and Item Check judges each listing. None when this form would not be
    smaller than ``body``."""
    smaller = copy.deepcopy(dict(body))
    group = _weight_group(smaller)
    if group is None:
        return None
    live = _live_filters(group)
    stats = (smaller.get("query") or {}).get("stats") or []
    floors = [row for row in stats if row is not group]
    if len(live) <= size and (keep_floors or not floors):
        return None
    group["filters"] = sorted(live, key=_weight_of, reverse=True)[:size]  # type: ignore[index]
    group.pop("value", None)  # type: ignore[union-attr]
    if not keep_floors:
        smaller["query"]["stats"] = [group]
    return smaller


def _floors(body: Mapping[str, Any]) -> int:
    group = _weight_group(body)
    return sum(len(_live_filters(row)) for row in (body.get("query") or {}).get("stats") or []
               if isinstance(row, Mapping) and row is not group)


def _first_search(
    client: Trade2Client,
    league: str,
    original: dict[str, Any],
    *,
    memory: SearchSizeMemory | None,
    wait: Callable[[float], None],
) -> tuple[Any, dict[str, Any], int | None]:
    """The search, stepping down ``SIZE_STEPS`` while the site calls it too complex: (result, body sent, step)."""
    memory = memory if memory is not None else SEARCH_SIZE

    def form(index: int) -> dict[str, Any] | None:
        size, keep_floors = SIZE_STEPS[index]
        return shrink_body(original, size, keep_floors=keep_floors)

    body, step = original, None
    if memory.step is not None:
        start = form(memory.step)
        if start is not None:
            body, step = start, memory.step
    while True:
        try:
            result = _call(client.search, league, body, wait=wait)
        except ListingsError as exc:
            if exc.code != "TOO_COMPLEX":
                raise
            memory.note_refused()
            smaller, index = None, (-1 if step is None else step)
            while smaller is None and index + 1 < len(SIZE_STEPS):
                index += 1
                smaller = form(index)
                if smaller == body:
                    smaller = None
            if smaller is None:
                logger.info("Upgrades search: too complex even at the smallest form (%s)", memory.summary())
                raise ListingsError(exc.code, f"{exc.message} The trade site takes only small searches without an "
                                              "account right now. Try again in a few minutes.") from exc
            size, keep_floors = SIZE_STEPS[index]
            logger.info("Upgrades search: too complex, stepping down to step %d (%d weighted stats, floors %s)",
                        index, size, "kept" if keep_floors else "dropped")
            body, step = smaller, index
            continue
        memory.remember(step)
        if step is not None:
            logger.info("Upgrades search: sent at step %d (%s)", step, memory.summary())
        return result, body, step


@dataclass(frozen=True)
class SortedSearch:
    """A search stored on the trade site; its page opens in the search's own order (by Sum), unlike a ``?q=`` link."""

    url: str
    stats_kept: int | None = None
    floors_dropped: bool = False


def results_page_url(league: str, query_id: str) -> str:
    return f"{TRADE_SEARCH_BASE}{urllib.parse.quote(league, safe='')}/{urllib.parse.quote(query_id, safe='')}"


def open_search(
    client: Trade2Client,
    league: str,
    body: Mapping[str, Any],
    *,
    size_memory: SearchSizeMemory | None = None,
    wait: Callable[[float], None] = time.sleep,
) -> SortedSearch:
    """One search request (smaller forms if the site calls it too complex), for "Open on trade site".

    Path of Building and the other PoB-based tool open trade results this way: the site keeps a stored search's sort,
    while it drops the sort of a ``?q=`` link and lists by price."""
    if not league:
        raise ListingsError("NO_LEAGUE", "Choose a league first.")
    original = copy.deepcopy(dict(body))
    result, sent, step = _first_search(client, league, original, memory=size_memory, wait=wait)
    if not result.query_id:
        raise ListingsError("FAILED", "The trade site gave no search to open.")
    return SortedSearch(
        results_page_url(league, result.query_id),
        len(_live_filters(_weight_group(sent) or {})) if step is not None else None,
        step is not None and _floors(original) > 0 and _floors(sent) == 0,
    )


def find_listings(
    client: Trade2Client,
    league: str,
    body: Mapping[str, Any],
    *,
    item_class: str = "",
    want: int = WANT,
    max_searches: int = MAX_SEARCHES,
    wait: Callable[[float], None] = time.sleep,
    size_memory: SearchSizeMemory | None = None,
) -> ListingsOutcome:
    """Search, narrow a clipped search, fetch the best ``want`` listings in the search's own order.

    Narrowing follows Path of Building's idea: past 10,000 matches the site only orders the matches it collected, so the
    minimum is raised halfway to the best listing's sum (from zero when the search has none) and the search repeats.
    The minimum is never lowered: the player's "Better by at least" bar holds.

    Without an account the site refuses big searches ("Query is too complex"); then the search goes down
    ``SIZE_STEPS`` (``shrink_body``) and the step that worked is remembered for the next click of this app run.
    """
    if not league:
        raise ListingsError("NO_LEAGUE", "Choose a league first.")
    original = copy.deepcopy(dict(body))
    result, body, step = _first_search(client, league, original, memory=size_memory, wait=wait)
    searches, fetches = 1, 0
    earlier: list[dict[str, Any]] = []
    while True:
        group = _weight_group(body)
        minimum = _minimum(body)
        clipped = result.total >= CLIP_TOTAL
        if not clipped or searches >= max_searches or group is None:
            break
        first = _call(client.fetch, result.result_ids[:FIRST_BATCH], result.query_id, wait=wait)
        fetches += 1
        earlier = list(first)
        best = max((value for value in map(weighted_sum, first) if value is not None), default=None)
        floor = minimum if minimum is not None else 0.0
        if best is None or best <= floor:
            break
        value = group.get("value") if isinstance(group.get("value"), dict) else {}
        value["min"] = round((best + floor) / 2.0, 1)
        group["value"] = value  # type: ignore[index]
        result = _call(client.search, league, body, wait=wait)
        searches += 1
    rows: list[dict[str, Any]] = []
    ids = list(result.result_ids[:want])
    if ids:
        rows = list(_call(client.fetch, ids, result.query_id, wait=wait))
        fetches += (len(ids) + FIRST_BATCH - 1) // FIRST_BATCH
    if len(rows) < want and earlier:
        seen = {str(row.get("id")) for row in rows}
        rows.extend(row for row in earlier if str(row.get("id")) not in seen)
    listings: list[Listing] = []
    skipped = 0
    for row in rows[:want]:
        text = listing_text(row, item_class=item_class)
        if not text:
            skipped += 1
            continue
        listings.append(Listing(str(row.get("id") or ""), text, weighted_sum(row), price_text(row.get("listing"))))
    listings.sort(key=lambda row: -(row.weight if row.weight is not None else float("-inf")))
    stats_kept = len(_live_filters(_weight_group(body) or {})) if step is not None else None
    floors_dropped = step is not None and _floors(original) > 0 and _floors(body) == 0
    return ListingsOutcome(listings, int(result.total), searches, fetches, _minimum(body), clipped, skipped, stats_kept,
                           floors_dropped)
