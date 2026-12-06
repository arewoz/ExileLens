"""The trade league of the character a PoB build was imported from.

Path of Building writes the league of the last imported character into the build file:
``<Import lastLeague="..."/>`` (``Classes/ImportTab.lua``, set when the player imports a character and saved with the
build). The name comes from GGG's character API, the same league ids the trade site uses, so it needs no mapping.

This is the league source for PoE2 1.0 launch day: the trade league list cannot be fetched (live trade2 traffic stays
policy-blocked), so the list learns new leagues from the player's own PoB builds and Auto-detect picks the league of
the loaded build. Local files only, nothing is sent anywhere.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from pathlib import Path

from exilelens.build_source import read_build_stat

MAX_LEAGUE_LENGTH = 64
# GGG league ids are words, digits, spaces and a little punctuation ("Dawn of the Hunt", "HC Rise of the Abyssal").
_LEAGUE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 '\-.:()]*$")
# Solo Self-Found leagues have no trade market.
_SSF_RE = re.compile(r"(^|\s)SSF(\s|$)", re.IGNORECASE)

_cache: dict[str, tuple[tuple[int, int], str | None]] = {}


def pob_league_from_xml(data: bytes | str) -> str | None:
    """The raw ``lastLeague`` of a build file's ``<Import>`` element, or None."""
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        return None
    node = root.find("Import")
    if node is None:
        return None
    value = str(node.attrib.get("lastLeague") or "").strip()
    return value or None


def trade_league(pob_league: str | None) -> str | None:
    """The trade league for a PoB league name: unchanged, or None when it is not a tradable league name."""
    name = " ".join(str(pob_league or "").split())
    if not name or len(name) > MAX_LEAGUE_LENGTH or not _LEAGUE_RE.match(name):
        return None
    if _SSF_RE.search(name):
        return None
    return name


def read_build_league(path: str | Path | None) -> str | None:
    """Trade league of the character the build at ``path`` was imported from. Cached per file revision."""
    if not path:
        return None
    key = str(path)
    stat = read_build_stat(key)
    if stat is None:
        return None
    cached = _cache.get(key)
    if cached is not None and cached[0] == stat:
        return cached[1]
    try:
        data = Path(key).read_bytes()
    except OSError:
        return None
    league = trade_league(pob_league_from_xml(data))
    _cache[key] = (stat, league)
    return league
