"""The official trade site link for a compiled search. Nothing here fetches anything.

The player opens the link in their own browser; ExileLens never contacts the trade site.
Both link formats are undocumented by GGG, so this module is the only place that knows them.

Forms:

* ``gzip``        -- ``trade2/search/poe2/<league>/<base64url(gzip(json(query)))>``: the form the
  trade site itself uses for shared searches. Carries the query only.
* ``gzip_sorted`` -- the same, with ``{"query", "sort"}`` compressed together.
* ``q``           -- ``trade2/search/poe2/<league>?q=<json({query, sort})>``: the older form.

Manual check M1 (owner, 2026-11-12): the trade site accepts ``gzip`` links, applies the weighted
group and its minimum, and reports no "too complex" error, but ignores the sort, so listings come by
price. Owner request 2026-12-06 ("still no real upgrades"): :data:`DEFAULT_FORM` is ``q``, the form
other PoB-based upgrade tools open in the browser, because it carries the sort next to the query.
Check M1b still confirms that the site keeps that sort; until it does, :func:`sort_hint_needed` tells
the UI to ask the player to sort by the "Sum" column.
"""

from __future__ import annotations

import base64
import gzip
import json
import os
import urllib.parse
from typing import Any, Mapping

TRADE_SEARCH_BASE = "https://www.pathofexile.com/trade2/search/poe2/"
FORMS = ("gzip", "gzip_sorted", "q")
DEFAULT_FORM = "q"

#: True / False = checked by hand on the trade site; None = not checked yet (M1b pending).
FORM_KEEPS_SORT: dict[str, bool | None] = {"gzip": False, "gzip_sorted": None, "q": None}


#: Hand check M1b only: ``EXILELENS_UF_LINK_FORM=gzip_sorted`` (or ``q``) makes the app build that form, so the owner
#: can try it on the trade site with a real build. Unknown values are ignored.
LINK_FORM_ENV = "EXILELENS_UF_LINK_FORM"


def default_form() -> str:
    """The link form the app builds: :data:`DEFAULT_FORM`, unless the M1b hand-check override names another form."""
    override = os.environ.get(LINK_FORM_ENV, "").strip()
    return override if override in FORMS else DEFAULT_FORM


def _compact(payload: Any) -> str:
    return json.dumps(payload, separators=(",", ":"), sort_keys=True)


def official_search_url(league: str, body: Mapping[str, Any], *, form: str = DEFAULT_FORM) -> str:
    """Link for ``body`` (a compiled trade2 search body) in ``league``. Deterministic."""
    if form not in FORMS:
        raise ValueError(f"unknown link form {form!r}")
    if not isinstance(body.get("query"), Mapping):
        raise ValueError("trade search body has no query")
    league_part = urllib.parse.quote(str(league), safe="")
    if form == "q":
        payload = {"query": body["query"], **({"sort": body["sort"]} if body.get("sort") else {})}
        return f"{TRADE_SEARCH_BASE}{league_part}?q=" + urllib.parse.quote(_compact(payload), safe="")
    if form == "gzip_sorted":
        payload = {"query": body["query"], **({"sort": body["sort"]} if body.get("sort") else {})}
    else:
        payload = body["query"]
    token = base64.urlsafe_b64encode(gzip.compress(_compact(payload).encode("utf-8"), mtime=0)).decode("ascii")
    return f"{TRADE_SEARCH_BASE}{league_part}/{token}"


def decode_search_url(url: str) -> dict[str, Any]:
    """Inverse of :func:`official_search_url` for the gzip forms (used by tests and diagnostics)."""
    parsed = urllib.parse.urlparse(url)
    if parsed.query.startswith("q="):
        return json.loads(urllib.parse.unquote(parsed.query[2:]))
    token = parsed.path.rsplit("/", 1)[-1]
    return json.loads(gzip.decompress(base64.urlsafe_b64decode(token)).decode("utf-8"))


def decode_search_query(url: str) -> dict[str, Any]:
    """The trade query inside a link of any form (the ``query`` object, without the sort)."""
    payload = decode_search_url(url)
    return dict(payload["query"]) if isinstance(payload.get("query"), Mapping) else payload


def sort_hint_needed(form: str = DEFAULT_FORM) -> bool:
    """True unless a hand check confirmed that ``form`` keeps the "Sum" ordering."""
    return FORM_KEEPS_SORT.get(form) is not True
