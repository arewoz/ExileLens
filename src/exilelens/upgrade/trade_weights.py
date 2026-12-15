"""Contract of the engine's ``trade_weights`` verb (``runtime/lua/upgrade_finder.lua``).

The verb runs Path of Building's own TradeQueryGenerator for one equipped slot. It returns PoB's
ranked trade mods with their measured weights, the weighted-sum query PoB would send (data only),
the equipped item's PoB score and, per tested mod, the measured outputs ("axes").

:func:`parse_trade_weights` checks the payload against this contract and returns a normalised copy
that :mod:`exilelens.upgrade.search_intent` reads. A payload that breaks the contract raises
:class:`TradeWeightsContractError` instead of producing a search built on missing data.
"""

from __future__ import annotations

import copy
import math
from typing import Any, Mapping

#: Measured output fields the Lua module may report per calc. Kept in step with AXIS_FIELDS there.
AXIS_FIELDS = (
    "FullDPS", "CombinedDPS", "TotalDPS", "TotalDot", "FullDotDPS", "AverageDamage", "Speed",
    "PoisonDPS", "IgniteDPS", "BleedDPS", "WithImpaleDPS",
    "TotalEHP", "SecondMinimalMaximumHitTaken",
    "PhysicalMaximumHitTaken", "FireMaximumHitTaken", "ColdMaximumHitTaken",
    "LightningMaximumHitTaken", "ChaosMaximumHitTaken",
    "Life", "EnergyShield", "Mana", "Spirit", "SpiritUnreserved", "ManaUnreserved",
    "Str", "Dex", "Int", "ReqStr", "ReqDex", "ReqInt",
    "FireResist", "ColdResist", "LightningResist", "ChaosResist",
    "MissingFireResist", "MissingColdResist", "MissingLightningResist", "MissingChaosResist",
    "Armour", "Evasion", "BlockChance", "EffectiveMovementSpeedMod",
    "ManaRegenRecovery", "LifeRegenRecovery", "EnergyShieldRegenRecovery",
)


class TradeWeightsContractError(ValueError):
    """The ``trade_weights`` payload does not have the shape this module relies on."""


def _finite(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _axes(raw: Any) -> dict[str, float]:
    out: dict[str, float] = {}
    for key, value in (raw or {}).items() if isinstance(raw, Mapping) else ():
        number = _finite(value)
        if number is not None:
            out[str(key)] = number
    return out


def _current_item(raw: Any) -> dict[str, Any] | None:
    """The equipped item, its explicit lines as ``{"line", "tag"}`` rows. No ``explicit_mods`` key: not reported."""
    if not isinstance(raw, Mapping):
        return None
    item = dict(raw)
    if "explicit_mods" in item:
        item["explicit_mods"] = [
            {"line": str(row["line"]), "tag": str(row.get("tag") or "")}
            for row in item["explicit_mods"] or [] if isinstance(row, Mapping) and row.get("line")
        ]
    return item


def pob_minimum(query: Mapping[str, Any] | None) -> float | None:
    """The weighted-sum minimum PoB put in its query: half the equipped item's PoB score."""
    stats = ((query or {}).get("query") or {}).get("stats") or []
    group = stats[0] if stats and isinstance(stats[0], Mapping) else {}
    return _finite((group.get("value") or {}).get("min"))


def parse_trade_weights(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Validate and normalise one ``trade_weights`` result. Never mutates ``payload``."""
    if not isinstance(payload, Mapping):
        raise TradeWeightsContractError("trade_weights result is not an object")
    for key in ("slot", "pob_slot", "weights", "diagnostics"):
        if key not in payload:
            raise TradeWeightsContractError(f"trade_weights result has no {key!r}")
    restore = (payload.get("diagnostics") or {}).get("restore") or {}
    if restore.get("ok") is not True:
        # The engine raises RestoreFailed before returning such a result; this is a second lock.
        raise TradeWeightsContractError("trade_weights result does not confirm the build was left unchanged")
    query = payload.get("query")
    if query is not None and not isinstance(query, Mapping):
        raise TradeWeightsContractError("trade_weights query is not an object")

    weights = []
    for row in payload.get("weights") or []:
        weight = _finite(row.get("weight"))
        if not row.get("trade_id") or weight is None:
            continue
        weights.append({
            "trade_id": str(row["trade_id"]),
            "text": row.get("text"),
            "group": row.get("group"),
            "weight": weight,
            "mean_stat_diff": _finite(row.get("mean_stat_diff")),
        })

    raw_axes = payload.get("axes") or {}
    per_mod = []
    for row in raw_axes.get("per_mod") or []:
        if not row.get("trade_id"):
            continue
        per_mod.append({
            "trade_id": str(row["trade_id"]),
            "group": row.get("group"),
            "text": row.get("text"),
            "line": row.get("line"),
            "value": _finite(row.get("value")),
            "axes": _axes(row.get("axes")),
        })

    current = payload.get("current_item") or None
    return {
        "slot": str(payload["slot"]),
        "pob_slot": str(payload["pob_slot"]),
        "physical_slot": str(payload.get("physical_slot") or payload["pob_slot"]),
        "current_item": _current_item(current),
        "item_category": payload.get("item_category"),
        "item_category_query": payload.get("item_category_query"),
        "stat_weights": [dict(s) for s in payload.get("stat_weights") or []],
        "query": copy.deepcopy(dict(query)) if query else None,
        "generator_message": payload.get("generator_message"),
        "weights": weights,
        "equipped_score": _finite(payload.get("equipped_score")),
        "pob_minimum": pob_minimum(query),
        "axes": {
            "base": _axes(raw_axes.get("base")),
            "blank_item": _axes(raw_axes.get("blank_item")),
            "current_item_mods": _axes(raw_axes.get("current_item_mods")),
            "per_mod": per_mod,
        },
        "diagnostics": copy.deepcopy(dict(payload.get("diagnostics") or {})),
    }
