"""Is the build calculated on the game's current passive tree?

PoE2 1.0.0 (official patch notes, "Passive Skill Tree Changes") reworked the passive tree and refunded every
character. PoB's tree data for it is `1_0`. While a 1.0 character is calculated on an older tree, tree-derived stats
(attributes first of all, but also life, resistances and damage from passives) are not the character's: an attribute
shortfall PoB reports is then a warning to check in game, never a fact that makes an item not viable.

Two ways to be on an older tree:
- PoB ships no `1_0` tree yet: the bridge reports the newest tree PoB has as `PobTreeVersion`;
- PoB has it, but the build still uses an older one until it is converted in PoB: `BuildTreeVersion`.
Both are numbered major * 100 + minor (`"0_5"` -> 5, `"1_0"` -> 100). Without either field (an older bridge, a
synthetic payload) nothing is assumed stale.

PoB 0.27.0 also moved the campaign quest rewards from its Config tab to nodes of the 1.0 tree without converting saved
builds. `QuestRewardsMissing` (1/0, absent on an older PoB) says the loaded build is calculated without any of them.
"""
from __future__ import annotations

import math
from typing import Any, Mapping

# The passive tree of the current game version, in the bridge's numbering (major * 100 + minor).
GAME_TREE_VERSION = 100
STALE_TREE_NOTE = "PoB has no PoE2 1.0 passive tree yet, check in game"
# From here on a character has finished Act 1, so a build without a single quest reward lost them in PoB.
QUEST_REWARDS_MIN_LEVEL = 16
OLD_BUILD_TREE_NOTE = "the build uses a pre-1.0 passive tree in PoB, convert it there, then check in game"


def _tree(raw: Mapping[str, Any] | None, key: str) -> float | None:
    value = (raw or {}).get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        return None
    return float(value)


def _pob_lacks_tree(raw: Mapping[str, Any] | None) -> bool:
    pob = _tree(raw, "PobTreeVersion")
    return pob is not None and pob < GAME_TREE_VERSION


def _build_on_old_tree(raw: Mapping[str, Any] | None) -> bool:
    build = _tree(raw, "BuildTreeVersion")
    return build is not None and build < GAME_TREE_VERSION


def pob_tree_predates_game(*raws: Mapping[str, Any] | None) -> bool:
    """True when any given PoB payload is calculated on a passive tree older than the game's."""
    return any(_pob_lacks_tree(raw) or _build_on_old_tree(raw) for raw in raws)


def stale_tree_note(*raws: Mapping[str, Any] | None) -> str:
    """What the player should know about an older tree, or "" when the tree is current or unknown."""
    if any(_pob_lacks_tree(raw) for raw in raws):
        return STALE_TREE_NOTE
    if any(_build_on_old_tree(raw) for raw in raws):
        return OLD_BUILD_TREE_NOTE
    return ""


def quest_rewards_missing(raw: Mapping[str, Any] | None) -> bool:
    """True when PoB reports that the build has none of the quest rewards its character must already own."""
    level = _tree(raw, "CharacterLevel")
    return _tree(raw, "QuestRewardsMissing") == 1 and (level is None or level >= QUEST_REWARDS_MIN_LEVEL)


def _label(version: float | None) -> str:
    if version is None:
        return "?"
    major, minor = divmod(int(version), 100)
    return f"{major}.{minor}"


def describe_passive_tree(raw: Mapping[str, Any] | None) -> tuple[str, str, str]:
    """(value, status, detail) for the loaded baseline's passive tree; ("", "", "") when PoB did not report it."""
    pob, build = _tree(raw, "PobTreeVersion"), _tree(raw, "BuildTreeVersion")
    if pob is None and build is None:
        return "", "", ""
    value = f"Build tree {_label(build)} · newest in PoB {_label(pob)}"
    if _pob_lacks_tree(raw):
        return value, "warn", (
            "Path of Building has no PoE2 1.0 passive tree yet, so stats from passives (attributes, life, resistances, "
            "damage) are approximate. Attribute requirements are a warning to check in game."
        )
    if _build_on_old_tree(raw):
        if quest_rewards_missing(raw):
            return value, "warn", (
                "Your build uses a pre-1.0 passive tree and has no quest rewards (Spirit, life, resistances), so its stats "
                "are too low. In Path of Building, convert it to the 1.0 tree, select your quest rewards on it and save."
            )
        return value, "warn", (
            "Your build uses a pre-1.0 passive tree. Convert it to the 1.0 tree in Path of Building and save; until then "
            "stats from passives are approximate."
        )
    if quest_rewards_missing(raw):
        return value, "warn", (
            "Your build has no quest rewards (Spirit, life, resistances), so its stats are too low. Path of Building now "
            "keeps them on the passive tree: select them there and save."
        )
    return value, "ok", ""
