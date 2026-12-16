"""Passive tree per weapon set: which set a value belongs to, the weapon-set point pool, and node values per set.

PoB calculates a build in ONE weapon set, the set of its main skill. Passives allocated with weapon set N's points
(``alloc_mode`` N) only count while PoB calculates in set N, and every set has its own pool of weapon-set points.
Tree Tools ranks nodes as shared points in the main skill's set; this module adds:

- ``weapon_set_pool``: the points each set has used and has left, as PoB's own progress estimate counts them;
- ``tree_set_caption``: the "Values for weapon set I (main skill)" caption, shown when the build has set passives;
- ``evaluate_node_per_weapon_set``: the value of one node taken with set N's points, measured in set N (the bridge
  opens a verified weapon-set view per set, as Item Check's Set tabs do).

Safety: each set's measurement is restored and verified by the bridge (tree, equipment, metrics); a failed restore
makes the engine forget the build, and no further set is measured on that state.
"""

from __future__ import annotations

import logging
import time
from typing import Any

from exilelens.errors import EngineError, EvaluationInvalidBuildState, RestoreFailed, WorkerUnhealthy
from exilelens.items.value_profiles import ValueProfile
from exilelens.tree.models import EvalStatus, PassiveTreeSnapshot
from exilelens.tree.value import score_tree_metrics

logger = logging.getLogger(__name__)

_ROMAN = {1: "I", 2: "II", 3: "III"}
_FATAL = (RestoreFailed, WorkerUnhealthy, EvaluationInvalidBuildState)

STATUS_OK = "OK"
STATUS_UNAVAILABLE = "UNAVAILABLE"
STATUS_FAILED = "FAILED"
STATUS_SKIPPED = "SKIPPED"


def set_roman(number: int) -> str:
    return _ROMAN.get(int(number), str(number))


def weapon_set_pool(snapshot: PassiveTreeSnapshot | None) -> dict[str, Any] | None:
    """Weapon-set point pool from the bridge snapshot; None when the bridge did not report one."""
    if snapshot is None:
        return None
    raw = (snapshot.stats or {}).get("weapon_sets")
    if not isinstance(raw, dict):
        return None
    try:
        count = max(2, min(3, int(raw.get("count") or 2)))
        points_max = max(0, int(raw.get("points_max") or 0))
        calc_set = int(raw.get("calc_weapon_set") or 1)
    except (TypeError, ValueError):
        return None
    used_raw = list(raw.get("used") or [])
    sets = []
    for number in range(1, count + 1):
        try:
            used = int(used_raw[number - 1]) if number - 1 < len(used_raw) else 0
        except (TypeError, ValueError):
            used = 0
        sets.append({"weapon_set": number, "used": used, "free": points_max - used})
    return {
        "count": count,
        "calc_weapon_set": calc_set if calc_set in (1, 2, 3) else 1,
        "points_max": points_max,
        "sets": sets,
    }


def weapon_set_node_counts(snapshot: PassiveTreeSnapshot | None) -> dict[int, int]:
    """Allocated nodes per weapon set (alloc_mode 1/2/3); shared nodes are not counted."""
    counts: dict[int, int] = {}
    if snapshot is None:
        return counts
    for node in snapshot.nodes.values():
        if node.allocated and node.alloc_mode in (1, 2, 3):
            counts[node.alloc_mode] = counts.get(node.alloc_mode, 0) + 1
    return counts


def has_weapon_set_passives(snapshot: PassiveTreeSnapshot | None) -> bool:
    return bool(weapon_set_node_counts(snapshot))


def calc_weapon_set(snapshot: PassiveTreeSnapshot | None) -> int:
    pool = weapon_set_pool(snapshot)
    return int(pool["calc_weapon_set"]) if pool else 1


def tree_set_caption(snapshot: PassiveTreeSnapshot | None) -> str:
    """Which weapon set the tree values are for; empty when the build has no weapon-set passives."""
    if not has_weapon_set_passives(snapshot):
        return ""
    return f"Values for weapon set {set_roman(calc_weapon_set(snapshot))} (main skill)"


def weapon_set_mark(alloc_mode: int) -> str:
    """Short mark of a weapon-set node ("set II"); empty for a shared node."""
    return f"set {set_roman(alloc_mode)}" if int(alloc_mode or 0) in (1, 2, 3) else ""


def pool_line(snapshot: PassiveTreeSnapshot | None) -> str:
    """"Weapon set points: I 4/24 · II 6/24" (used / available), or empty when nothing is allocated per set."""
    pool = weapon_set_pool(snapshot)
    if pool is None or not has_weapon_set_passives(snapshot):
        return ""
    parts = [f"{set_roman(row['weapon_set'])} {row['used']}/{pool['points_max']}" for row in pool["sets"]]
    return "Weapon set points: " + " · ".join(parts)


def _signed(value: float | None) -> str:
    if value is None:
        return "—"
    return f"{value:+.2f}"


def weapon_set_value_lines(result: dict[str, Any] | None) -> list[str]:
    """Text of the "Values per weapon set" block of Tree Tools' Selected Node panel."""
    if not result:
        return []
    lines = ["", "Values per weapon set (taken with that set's points):"]
    rows = result.get("rows") or []
    if not rows:
        lines.append(f"  {result.get('message') or 'Not available.'}")
        return lines
    for row in rows:
        label = row.get("label") or f"Set {set_roman(int(row.get('weapon_set') or 0))}"
        if row.get("status") == EvalStatus.VALID.value:
            text = (
                f"  {label}: {_signed(row.get('value'))}   {_signed(row.get('value_per_point'))}/pt"
                f"   cost {row.get('cost')}"
            )
            if row.get("free_points") is not None:
                text += f" (free {max(int(row['free_points']), 0)})"
            if row.get("message"):
                text += f" · {row['message']}"
        else:
            text = f"  {label}: {row.get('message') or row.get('status')}"
        lines.append(text)
    if result.get("status") == STATUS_FAILED:
        lines.append("  The build was reloaded after a failed restore; values above may be incomplete.")
    return lines


def _row(number: int, status: str, **extra: Any) -> dict[str, Any]:
    row = {
        "weapon_set": number,
        "label": f"Set {set_roman(number)}",
        "status": status,
        "value": None,
        "value_per_point": None,
        "cost": None,
        "path": [],
        "free_points": None,
        "fits_pool": None,
        "message": "",
    }
    row.update(extra)
    return row


def _primary_in_set(engine: Any) -> tuple[str, str]:
    from exilelens.tree.mutations import primary_from_engine

    return primary_from_engine(engine)


def evaluate_node_per_weapon_set(
    engine: Any,
    snapshot: PassiveTreeSnapshot,
    node_id: int,
    *,
    profile: ValueProfile,
    context: str | None = None,
) -> dict[str, Any]:
    """Value of ``node_id`` taken with each weapon set's points, measured in that set.

    One row per set: VALID rows carry the value, the path PoB allocates in that mode, its cost and whether it fits
    the set's free weapon-set points. ALREADY_ALLOCATED / UNREACHABLE / UNSUPPORTED rows come from PoB unchanged.
    """
    started = time.perf_counter()
    node_id = int(node_id)
    node = snapshot.node(node_id)
    pool = weapon_set_pool(snapshot)
    out: dict[str, Any] = {
        "kind": "tree_weapon_sets",
        "node_id": node_id,
        "name": node.name if node is not None else None,
        "baseline": snapshot.baseline.to_dict(),
        "pool": pool,
        "rows": [],
    }
    if pool is None or not hasattr(engine, "weapon_set_view"):
        out["status"] = STATUS_UNAVAILABLE
        out["message"] = "This engine does not report weapon sets."
        return out
    if node is not None and node.allocated:
        # No PoB call: an allocated node is either shared or already belongs to one set.
        where = f"for set {set_roman(node.alloc_mode)}" if node.alloc_mode in (1, 2, 3) else "(shared)"
        out["rows"] = [
            _row(n, EvalStatus.ALREADY_ALLOCATED.value, message=f"Allocated {where}.")
            for n in range(1, pool["count"] + 1)
        ]
        out["status"] = STATUS_OK
        return out
    free = {row["weapon_set"]: row["free"] for row in pool["sets"]}
    broken = False
    rows: list[dict[str, Any]] = []
    for number in range(1, pool["count"] + 1):
        if broken:
            rows.append(_row(number, STATUS_SKIPPED, message="Not measured: the build had to be reloaded."))
            continue
        rows.append(_measure_set(engine, node_id, number, profile=profile, context=context, free=free.get(number)))
        if rows[-1].pop("_broken", False):
            broken = True
    out["rows"] = rows
    out["status"] = STATUS_FAILED if broken else STATUS_OK
    out["elapsed_ms"] = round((time.perf_counter() - started) * 1000, 2)
    return out


def _measure_set(
    engine: Any,
    node_id: int,
    number: int,
    *,
    profile: ValueProfile,
    context: str | None,
    free: int | None,
) -> dict[str, Any]:
    try:
        opened = engine.weapon_set_view(number)
    except _FATAL:
        logger.exception("weapon set %s view failed to open; the build is reloaded", number)
        engine.invalidate_build()
        return _row(number, STATUS_FAILED, message="Could not switch to this set.", _broken=True)
    except EngineError as exc:
        return _row(number, STATUS_UNAVAILABLE, message=str(exc) or "PoB cannot calculate in this set.")
    if str(opened.get("status") or "") == STATUS_UNAVAILABLE:
        # The bridge already restored the original set; there is no view to close.
        return _row(number, STATUS_UNAVAILABLE, message="PoB cannot calculate in this set (no skill uses it).")
    broken = False
    row: dict[str, Any]
    try:
        primary_field, primary_confidence = _primary_in_set(engine)
        raw = engine.evaluate_tree_path([], target_id=node_id, context=context, alloc_mode=number)
        row = _row_from_raw(
            number,
            raw,
            profile=profile,
            primary_field=primary_field,
            primary_confidence=primary_confidence,
            free=free,
        )
    except _FATAL:
        logger.exception("weapon set %s tree measurement failed to restore; the build is reloaded", number)
        broken = True
        row = _row(number, STATUS_FAILED, message="Measurement failed; the build is reloaded.")
    except EngineError as exc:
        row = _row(number, STATUS_FAILED, message=str(exc) or "Measurement failed.")
    finally:
        if not broken:
            try:
                engine.weapon_set_view(None)
            except Exception:  # noqa: BLE001 - any close failure means the state is not trusted
                logger.exception("weapon set %s view failed to close; the build is reloaded", number)
                broken = True
        if broken:
            engine.invalidate_build()
    if broken:
        row["_broken"] = True
    return row


def _row_from_raw(
    number: int,
    raw: dict[str, Any],
    *,
    profile: ValueProfile,
    primary_field: str,
    primary_confidence: str,
    free: int | None,
) -> dict[str, Any]:
    status = str(raw.get("status") or EvalStatus.VALID.value)
    path = [int(n) for n in (raw.get("path") or [])]
    if status != EvalStatus.VALID.value or not raw.get("baseline") or not raw.get("candidate"):
        messages = {
            EvalStatus.ALREADY_ALLOCATED.value: "Already allocated.",
            EvalStatus.UNREACHABLE.value: "Not reachable with this set's points.",
            EvalStatus.UNSUPPORTED_SPECIAL_NODE.value: "Not supported for this node type.",
            EvalStatus.INVALID_NODE.value: "Unknown node.",
        }
        return _row(number, status, path=path, message=messages.get(status, status))
    cost = int(raw.get("cost") or len(path) or 1)
    scored = score_tree_metrics(
        raw["baseline"]["metrics"],
        raw["candidate"]["metrics"],
        profile,
        primary_field=primary_field,
        primary_confidence=primary_confidence,
        cost=cost,
    )
    fits = None if free is None else cost <= free
    message = "" if fits is not False else f"Needs {cost} weapon set points; {max(free or 0, 0)} left."
    return _row(
        number,
        EvalStatus.VALID.value,
        value=scored["build_value_delta"],
        value_per_point=scored["value_per_point"],
        cost=cost,
        path=path,
        free_points=free,
        fits_pool=fits,
        primary_field=primary_field,
        message=message,
    )
