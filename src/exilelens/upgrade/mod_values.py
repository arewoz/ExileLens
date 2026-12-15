"""Rolled values of an item's mods per trade stat id: what the trade site multiplies with a search's weights.

Pure text matching. A trade stat's text is a template ("#% increased Attack Speed (Local)") and an item line is that
template with numbers in it. Used for the equipped item (the search minimum) and for copied listings (learned weights).
"""

from __future__ import annotations

import re
from typing import Any, Iterable, Mapping

_NUMBER = r"([+-]?\d+(?:\.\d+)?)"
_TAIL = re.compile(r"\s*\((?:implicit|rune|enchant|crafted|desecrated|fractured)\)\s*$", re.I)
#: The trade site names the mods that act on the item itself "(Local)"; the item's own text does not.
_LOCAL = re.compile(r"\s*\(Local\)\s*$", re.I)
_ROLL_RANGE = re.compile(r"\(-?\d+(?:\.\d+)?-{1,2}\d+(?:\.\d+)?\)")  # advanced-copy roll ranges
_ANTONYMS = {"increased": "reduced", "reduced": "increased", "more": "less", "less": "more"}
_ANTONYM = re.compile(r"(?<=#% )(increased|reduced|more|less)\b")


def _pattern(text: str) -> re.Pattern[str]:
    body = _NUMBER.join(re.escape(part) for part in text.split("#"))
    body = body.replace(r"\+" + _NUMBER, _NUMBER)  # "+#" in the template: the sign is captured by the number
    return re.compile(rf"^{body}$", re.I)


def _patterns(text: str) -> list[tuple[re.Pattern[str], float]]:
    """"#% increased Damage" -> a regex with one group per '#', and its opposite wording with sign -1.

    The site stores "10% reduced Damage" as -10 under "#% increased Damage".
    """
    text = _LOCAL.sub("", str(text or "").strip())
    if "#" not in text:
        return []
    patterns = [(_pattern(text), 1.0)]
    opposite = _ANTONYM.sub(lambda match: _ANTONYMS[match.group(1)], text)
    if opposite != text:
        patterns.append((_pattern(opposite), -1.0))
    return patterns


def line_values(lines: Iterable[str], templates: Iterable[Mapping[str, Any]]) -> dict[str, float]:
    """Value per ``explicit.`` trade stat id over mod lines. Two-number stats ("Adds # to #") average, as on the site."""
    patterns = [(trade_id, pattern, sign) for trade_id, text in
                ((str(t.get("trade_id") or ""), str(t.get("text") or "")) for t in templates)
                if trade_id.startswith("explicit.") for pattern, sign in _patterns(text)]
    patterns.sort(key=lambda entry: -entry[2])  # a stat's own wording before another stat's opposite wording
    values: dict[str, float] = {}
    for raw in lines:
        line = raw.strip()
        if not line or _TAIL.search(line) or line.startswith(("{", "\"")):
            continue
        line = _ROLL_RANGE.sub("", line).strip()
        for trade_id, pattern, sign in patterns:
            match = pattern.match(line)
            if match:
                numbers = [float(group) for group in match.groups()]
                values[trade_id] = values.get(trade_id, 0.0) + sign * sum(numbers) / len(numbers)
                break
    return values


def listing_values(text: str, templates: Iterable[Mapping[str, Any]]) -> dict[str, float]:
    """Rolled values of explicit mods in a copied listing, per trade stat id."""
    return line_values(str(text or "").replace("\r\n", "\n").split("\n"), templates)


def equipped_values(generator: Mapping[str, Any], templates: Iterable[Mapping[str, Any]]) -> dict[str, float] | None:
    """The equipped item's values for the searched stats. ``{}`` for an empty slot, None when PoB reported no lines.

    Fractured, desecrated and crafted mods are left out: the trade site keeps them under their own stat ids, so a
    weight on the ``explicit.`` id never counts them.
    """
    item = generator.get("current_item")
    if not item:
        return {}
    rows = item.get("explicit_mods")
    if rows is None:
        return None
    lines = [part for row in rows if not row.get("tag") for part in str(row.get("line") or "").split("\n")]
    return line_values(lines, templates)
