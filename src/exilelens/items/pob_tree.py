"""Does the loaded PoB carry the game's current passive tree?

PoE2 1.0.0 (official patch notes, "Passive Skill Tree Changes") reworked the passive tree and refunded every
character. PoB's tree data for it is `1_0`. Until PoB ships it, a 1.0 character is calculated on an older tree,
so tree-derived stats (attributes first of all) are not the character's: an attribute shortfall PoB reports
is then a warning to check in game, never a fact that makes an item not viable.

The bridge reports the newest tree PoB ships as `PobTreeVersion` (`"0_5"` -> 5, `"1_0"` -> 100). Without that
field (an older bridge, a synthetic payload) nothing is assumed stale.
"""
from __future__ import annotations

import math
from typing import Any, Mapping

# The passive tree of the current game version, in the bridge's numbering (major * 100 + minor).
GAME_TREE_VERSION = 100
STALE_TREE_NOTE = "PoB has no PoE2 1.0 passive tree yet, check in game"


def pob_tree_predates_game(*raws: Mapping[str, Any] | None) -> bool:
    """True when any given PoB payload reports a newest tree older than the game's."""
    for raw in raws:
        value = (raw or {}).get("PobTreeVersion")
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
            continue
        if float(value) < GAME_TREE_VERSION:
            return True
    return False
