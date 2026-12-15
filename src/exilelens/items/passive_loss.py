"""A candidate jewel whose measurement unallocated passives of the build.

Some jewels hold passives of the build. "Split Personality" ("Can Allocate Passive Skills from the <Class>'s starting
point") keeps the passives behind a second class start connected; "From Nothing" keeps passives in its radius; "Voices"
allocates Sinister Jewel sockets. While another jewel sits in that socket, Path of Building unallocates those passives:
88 of 155 behind a Split Personality on core04_stage_context, 2-7 for From Nothing and Voices across the public corpus.
The candidate's numbers then measure the build without them, not the jewel, so the row gets a note instead of a verdict:
no score, no deltas, and it is never chosen as the best socket. A candidate that holds the same passives (a Split
Personality of the same class) keeps them and is compared normally.

The evidence is the allocated tree of the candidate frame (`fingerprint.tree_nodes`) against the build's. The bridge puts
the build back afterwards (`restore.pass`), so nothing here is about the restore.
"""

from __future__ import annotations

from typing import Any

from exilelens.items.slots import is_jewel_socket_pob_slot

CODE = "CANDIDATE_UNALLOCATES_PASSIVES"


def _tree_nodes(block: dict[str, Any] | None) -> set[Any] | None:
    nodes = ((block or {}).get("fingerprint") or {}).get("tree_nodes")
    return set(nodes) if isinstance(nodes, list) else None


def unallocated_passives(pob_slot: str, baseline: dict[str, Any], candidate: dict[str, Any]) -> dict[str, Any] | None:
    """`{"code", "count"}` when putting the candidate in this jewel socket left allocated passives of the build
    unallocated; None otherwise, and None when either frame has no tree to compare (then nothing is claimed)."""
    if not is_jewel_socket_pob_slot(pob_slot):
        return None
    before, after = _tree_nodes(baseline), _tree_nodes(candidate)
    if before is None or after is None:
        return None
    lost = len(before - after)
    return {"code": CODE, "count": lost} if lost else None


def note(info: dict[str, Any], replacing: str = "") -> str:
    """The row's note, in player words. `replacing` is the jewel now in the socket."""
    count = int(info.get("count") or 0)
    jewel = replacing or "the jewel in this socket"
    passives = "passive" if count == 1 else "passives"
    return (
        f"{jewel} holds {count} allocated {passives}; with this jewel in its place Path of Building unallocates "
        f"{'it' if count == 1 else 'them'}, so this socket is not compared"
    )
