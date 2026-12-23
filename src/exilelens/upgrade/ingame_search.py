"""Text for the game's own search box (stash or vendor): highlights items that carry a slot's strongest stats.

Pure: no Qt, no engine, no network, and nothing is sent to the game. The player copies the text and pastes it.

The text is one or two quoted groups, and an item must match every group::

    "class: rings" "to maximum life|increased cast|spell damage$"

The first group names the item class, the second lists one fragment per stat with ``|`` (any of them is enough).
A fragment is the shortest run of whole words that matches its stat and none of the other stats Path of Building tested
for the slot. That list holds every stat the slot can roll, also those worth nothing to the build. A stat whose text is
part of another stat's text is told apart with a line anchor, or with its whole line as the last resort.

Search box syntax this module relies on: quoted groups, ``|``, ``^`` and ``$`` per line, ``[ ]``, ``\\d``, ``+``, ``?``,
upper and lower case treated alike, and the "Item Class:" line being searched. GGG does not document it; the owner checked
the length limit, the item class group, ``$`` and ``^`` with a number in the game on 2026-12-23.
"""

from __future__ import annotations

import re
from typing import Any, Iterable, Mapping

from exilelens.upgrade.item_class import ITEM_CLASS_BY_CATEGORY

#: Characters the search box takes, quotes included (checked in the game on 2026-12-23: a longer text is cut here).
MAX_LENGTH = 250
MAX_STATS = 8
#: Stats under this share of the strongest one are left out: nearly every item carries some small stat.
MIN_SHARE = 0.15

_LOCAL = re.compile(r"\s*\(Local\)\s*$", re.I)
_NUMBER = re.compile(r"[+-]?\d+(?:\.\d+)?|\+?#")
_SPECIAL = re.compile(r"([\\.^$|?*+()\[\]{}])")
_ANY_NUMBER = r"[\d.]+"
#: Words that say nothing on their own: a fragment never ends with one and never consists of them alone.
_FILLER = frozenset("a against all also and as deal for from gain have in is of on per the to with you your".split())
#: Lines an item shows besides its mods. A fragment must not match them either.
_PROPERTY_LINES = (
    "Item Class: #", "Rarity: Rare", "Quality: #%", "Armour: #", "Evasion Rating: #", "Energy Shield: #",
    "Block chance: #%", "Spirit: #", "Runic Ward: #", "Physical Damage: #-#", "Elemental Damage: #-#",
    "Fire Damage: #-#", "Cold Damage: #-#", "Lightning Damage: #-#", "Chaos Damage: #-#", "Critical Hit Chance: #%",
    "Attacks per Second: #", "Reload Time: #", "Requires: Level #, # Str, # Dex, # Int", "Sockets: S S",
    "Item Level: #", "Corrupted", "Unidentified",
)


def _templates(text: Any) -> list[str]:
    """Item lines of a stat text, lower case, with ``#`` for every number. The trade site's "(Local)" is not on items."""
    lines = (_NUMBER.sub("#", _LOCAL.sub("", line)) for line in str(text or "").split("\n"))
    return [line for line in (" ".join(raw.split()).lower() for raw in lines) if line]


def _sample(template: str) -> str:
    return template.replace("#", "12")


def _escape(text: str) -> str:
    return _SPECIAL.sub(r"\\\1", text)


def _candidates(template: str) -> list[str]:
    """Possible fragments, best first: plain words, words at the start or end of the line, the whole line."""
    parts = template.split("#")
    plain: set[str] = set()
    anchored: set[str] = set()
    for index, part in enumerate(parts):
        words = [word for word in part.split() if word != "%"]
        for start in range(len(words)):
            for end in range(start + 2, len(words) + 1):
                run = words[start:end]
                if run[-1] in _FILLER or all(word in _FILLER for word in run):
                    continue
                fragment = _escape(" ".join(run))
                plain.add(fragment)
                if index == len(parts) - 1 and end == len(words):
                    anchored.add(fragment + "$")
                if index == 0 and start == 0:
                    anchored.add("^" + fragment)
    whole = _ANY_NUMBER.join(_escape(part) for part in parts)
    whole = "^" + (r"\+?" if template.startswith("#") else "") + whole + "$"
    by_length = lambda fragment: (len(fragment), fragment)  # noqa: E731
    return [*sorted(plain, key=by_length), *sorted(anchored, key=by_length), whole]


def stat_fragment(template: str, other_lines: Iterable[str]) -> str | None:
    """The shortest fragment that matches ``template`` and none of ``other_lines``; None when there is none."""
    others = list(other_lines)
    own = _sample(template)
    for candidate in _candidates(template):
        if '"' in candidate:
            continue  # a quote would end the group
        pattern = re.compile(candidate)
        if pattern.search(own) and not any(pattern.search(line) for line in others):
            return candidate
    return None


def ingame_search(view: Mapping[str, Any], generator: Mapping[str, Any]) -> dict[str, Any]:
    """The search box text for a measured slot: ``{"text", "item_class", "stats"}``. ``text`` is "" with nothing to find.

    ``view`` is :func:`exilelens.upgrade.service.search_view` (stats strongest first), ``generator`` the measurement
    behind it. The weakest stats are dropped until the text fits :data:`MAX_LENGTH`.
    """
    tested: set[str] = set()
    for row in (generator.get("axes") or {}).get("per_mod") or []:
        tested.update(_templates(row.get("line")))
        tested.update(_templates(row.get("text")))
    properties = [_sample(template) for line in _PROPERTY_LINES for template in _templates(line)]
    item_class = ITEM_CLASS_BY_CATEGORY.get(str(view.get("trade_category") or ""), "")
    head = f'"class: {item_class.lower()}" ' if item_class else ""
    # Fix gaps lists only what is missing, so its small stats count too.
    min_share = 0.0 if view.get("mode") == "FIX_MY_BUILD" else MIN_SHARE

    text = ""
    stats: list[dict[str, str]] = []
    seen: set[str] = set()
    for row in view.get("weights") or []:
        trade_id = str(row.get("trade_id") or "")
        if trade_id.startswith("pseudo.") or float(row.get("share") or 0.0) < min_share:
            continue  # pseudo totals are sums the trade site makes; no item shows them
        # The measured line is worded as on the item ("reduced" for a negative roll); the trade text may not be.
        wording = _templates(row.get("example")) or _templates(row.get("text"))
        if not wording or wording[0] in seen:
            continue  # the same line as an implicit and an explicit
        seen.add(wording[0])
        own = {*wording, *_templates(row.get("text"))}
        fragment = stat_fragment(wording[0], [*map(_sample, tested - own), *properties])
        if fragment is None:
            continue
        longer = head + '"' + "|".join([*(stat["fragment"] for stat in stats), fragment]) + '"'
        if len(stats) >= MAX_STATS or len(longer) > MAX_LENGTH:
            break
        text = longer
        stats.append({"trade_id": trade_id, "line": wording[0], "fragment": fragment})
    return {"text": text, "item_class": item_class, "stats": stats}
