"""Leave out rules that can never be the first match, proven from their own conditions.

Two proofs, both independent of the item catalog and of anything assumed about the game:

  * a rule contradicts itself (`AreaLevel >= 65` with `AreaLevel <= 64`);
  * every rarity the rule accepts is already taken by ONE earlier rule whose conditions are all implied by this rule's conditions. Repeated
    rules (two ring slots ask for the same bases) and the "every other rarity" rest of a rarity split (see `rules._rarity_parts`) are the
    usual cases.

A rule with `Continue` hands the item on to the rules below it, so it never counts as the one that takes an item.

Deliberately not proven here: a rule taken only by several earlier rules together (their base lists would have to be added up), and
`ItemLevel >= 75` inside the campaign. A campaign monster does not drop such an item, but how far an item level may exceed the area level
is not established in the repository, and an item the player carried in and dropped does match.
"""
from __future__ import annotations

import shlex
from dataclasses import dataclass
from typing import TYPE_CHECKING, Iterable, List, Sequence

from exilelens.filters.base_match import BaseCondition, BaseMatch

if TYPE_CHECKING:
    from exilelens.filters.rules import GeneratedRule

ACTION_PREFIXES = ("Show", "Hide", "Set", "Play", "MinimapIcon", "Continue", "DisableDropSound", "#")     # every line that is not a condition
RARITIES = ("Normal", "Magic", "Rare", "Unique")
_INFINITY = float("inf")
_OPERATORS = (">=", "<=", ">", "<", "=")


def condition_lines(lines: Iterable[str]) -> tuple[str, ...]:
    """The conditions of a rule, whitespace normalised."""
    return tuple(" ".join(line.split()) for line in lines if line.strip() and not line.strip().startswith(ACTION_PREFIXES))


def _hands_on(lines: Iterable[str]) -> bool:
    """True for a rule with `Continue`: the item goes on to the next rules."""
    return any(line.split()[:1] == ["Continue"] for line in lines)


@dataclass(frozen=True)
class _Conditions:
    rarities: frozenset[str]
    bases: frozenset[str] | None                  # exact base names; None = any base
    ranges: dict[str, tuple[float, float]]        # numeric condition -> inclusive range
    classes: tuple[frozenset[str], ...]           # one entry per Class line (substring match, any of the values)
    other: frozenset[str]                         # everything else, compared as text

    @property
    def impossible(self) -> bool:
        return not self.rarities or self.bases == frozenset() or any(lo > hi for lo, hi in self.ranges.values())


def _read(lines: Iterable[str]) -> _Conditions:
    rarities, bases = frozenset(RARITIES), None
    ranges: dict[str, tuple[float, float]] = {}
    classes: list[frozenset[str]] = []
    other: set[str] = set()
    for line in condition_lines(lines):
        key, *values = shlex.split(line)
        if key == "Rarity" and values and set(values) <= set(RARITIES):
            rarities &= frozenset(values)
        elif key == "Class" and values and not set(values) & {*_OPERATORS, "=="}:
            classes.append(frozenset(value.casefold() for value in values))
        elif key == "BaseType" and (condition := BaseCondition.parse(line)) is not None and condition.match == BaseMatch.EXACT_BASE:
            names = frozenset(name.casefold() for name in condition.names)
            bases = names if bases is None else bases & names
        elif len(values) in (1, 2) and values[-1].isdigit() and (len(values) == 1 or values[0] in _OPERATORS):
            operator, number = values[0] if len(values) == 2 else "=", int(values[-1])
            lo = {">=": number, ">": number + 1, "=": number}.get(operator, -_INFINITY)
            hi = {"<=": number, "<": number - 1, "=": number}.get(operator, _INFINITY)
            before = ranges.get(key, (-_INFINITY, _INFINITY))
            ranges[key] = (max(before[0], lo), min(before[1], hi))
        else:
            other.add(line)
    return _Conditions(rarities, bases, ranges, tuple(classes), frozenset(other))


def _takes(earlier: _Conditions, rule: _Conditions) -> bool:
    """True when every item that meets ``rule`` also meets ``earlier``, the rarity aside."""
    if not earlier.other <= rule.other:
        return False
    for key, (lo, hi) in earlier.ranges.items():
        own_lo, own_hi = rule.ranges.get(key, (-_INFINITY, _INFINITY))
        if own_lo < lo or own_hi > hi:
            return False
    for wanted in earlier.classes:
        # an item class containing the rule's value also contains every part of that value
        if not any(all(any(part in value for part in wanted) for value in own) for own in rule.classes):
            return False
    return earlier.bases is None or (rule.bases is not None and rule.bases <= earlier.bases)


def drop_unmatchable(rules: Sequence["GeneratedRule"]) -> List["GeneratedRule"]:
    """``rules`` (in file order) without those that can never decide an item. First match is unchanged for every item."""
    kept: List["GeneratedRule"] = []
    earlier: list[_Conditions] = []
    for rule in rules:
        conditions = _read(rule.lines)
        if conditions.impossible:
            continue
        open_rarities = set(conditions.rarities)
        for other in earlier:
            if open_rarities & other.rarities and _takes(other, conditions):
                open_rarities -= other.rarities
                if not open_rarities:
                    break
        if open_rarities:
            kept.append(rule)
            if not _hands_on(rule.lines):
                earlier.append(conditions)
    return kept
