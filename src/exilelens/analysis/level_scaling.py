"""Flat analysis probes sized for the character's level.

The catalog's flat increments (+50 life, +200 armour, +20% resistance, +20 attribute) are endgame-sized. A level-16
character cannot roll anything near +200 armour, so its analysis rated armour (and every other flat stat) far above
what an item it can find would give. Below the endgame each flat probe now shrinks in proportion to the best affix
tier the character can roll at its level, read from PoB's own affix table (Data/ModItem.lua):

    magnitude(level) = endgame magnitude * min(1, tier_mid(level) / tier_mid(ENDGAME_LEVEL))

tier_mid(level) is the midpoint of the best tier of the plain affix (single stat, not local) with a level
requirement at or below `level`. From ENDGAME_LEVEL up the catalog is unchanged. Percentage probes (speed, increased
damage, crit) are left alone: they are relative and their tiers grow far less.
"""

from __future__ import annotations

import re
from dataclasses import replace
from functools import lru_cache
from pathlib import Path

ENDGAME_LEVEL = 65

#: probe id -> PoB ModItem group of the plain affix that carries the probe's stat.
LEVEL_SCALED_GROUPS: dict[str, str] = {
    "LIFE": "IncreasedLife",
    "ENERGY_SHIELD": "EnergyShield",
    "MANA": "IncreasedMana",
    "ARMOUR": "PhysicalDamageReductionRating",
    "EVASION": "EvasionRating",
    "FIRE_RES": "FireResistance",
    "COLD_RES": "ColdResistance",
    "LIGHTNING_RES": "LightningResistance",
    "CHAOS_RES": "ChaosResistance",
    "STRENGTH": "Strength",
    "DEXTERITY": "Dexterity",
    "INTELLIGENCE": "Intelligence",
}

# One ModItem entry on one line: ["Key"] = { type = "Prefix", affix = "Hale", "+(10-19) to maximum Life",
# statOrder = { 887 }, level = 1, group = "IncreasedLife", ... }. Only entries with exactly one stat line match.
_ENTRY_RE = re.compile(
    r'^\s*\["(?P<key>[^"]+)"\]\s*=\s*\{\s*type\s*=\s*"(?:Prefix|Suffix)",\s*affix\s*=\s*"[^"]*",\s*'
    r'"(?P<stat>[^"]*)",\s*statOrder\s*=\s*\{[^}]*\},\s*level\s*=\s*(?P<level>\d+),\s*group\s*=\s*"(?P<group>[^"]+)"'
    r'(?P<rest>[^\n]*)',
    re.MULTILINE,
)
_WEIGHTS_RE = re.compile(r"weightVal\s*=\s*\{(?P<vals>[^}]*)\}")
_RANGE_RE = re.compile(r"\((\d+)-(\d+)\)|(?<![\d(])(\d+)(?![\d)])")


def _stat_midpoint(stat: str) -> float | None:
    match = _RANGE_RE.search(stat)
    if not match:
        return None
    if match.group(1) is not None:
        return (int(match.group(1)) + int(match.group(2))) / 2.0
    return float(match.group(3))


def _rollable(rest: str) -> bool:
    """True when some item class can roll the affix (a positive spawn weight); unique-only rows have none."""
    weights = _WEIGHTS_RE.search(rest)
    if not weights:
        return False
    return any(float(v) > 0 for v in re.findall(r"-?\d+(?:\.\d+)?", weights.group("vals")))


def parse_affix_tiers(text: str) -> dict[str, list[tuple[int, float]]]:
    """group -> [(level requirement, stat midpoint)] for the plain, rollable, one-handed affixes of the scaled groups.

    Local affixes (armour pieces' own defences) and two-handed variants (double values) are left out so every tier
    compares like with like."""
    wanted = set(LEVEL_SCALED_GROUPS.values())
    tiers: dict[str, list[tuple[int, float]]] = {}
    for match in _ENTRY_RE.finditer(text):
        group = match.group("group")
        key = match.group("key")
        if group not in wanted or key.startswith("Local") or "TwoHand" in key or not _rollable(match.group("rest")):
            continue
        midpoint = _stat_midpoint(match.group("stat"))
        if midpoint is None:
            continue
        tiers.setdefault(group, []).append((int(match.group("level")), midpoint))
    for rows in tiers.values():
        rows.sort()
    return tiers


@lru_cache(maxsize=4)
def load_affix_tiers(pob_path: str) -> dict[str, list[tuple[int, float]]]:
    if not pob_path:
        return {}
    from exilelens.config import PobConfig

    path = PobConfig(pob_path=Path(pob_path)).program_path / "Data" / "ModItem.lua"
    if not path.is_file():
        return {}
    return parse_affix_tiers(path.read_text(encoding="utf-8", errors="replace"))


def _best_midpoint(rows: list[tuple[int, float]], level: int) -> float | None:
    reachable = [midpoint for required, midpoint in rows if required <= level]
    return max(reachable) if reachable else None


def level_factor(rows: list[tuple[int, float]], level: int) -> float | None:
    """The share of the endgame affix a character of `level` can roll; None when the table cannot say."""
    endgame = _best_midpoint(rows, ENDGAME_LEVEL)
    if not endgame:
        return None
    current = _best_midpoint(rows, level)
    if current is None:
        current = min(midpoint for _required, midpoint in rows)
    return min(1.0, current / endgame)


def scale_definitions(definitions: dict, level: int, tiers: dict[str, list[tuple[int, float]]]) -> dict:
    """A copy of `definitions` with the flat probes sized for `level` (unchanged from ENDGAME_LEVEL up)."""
    if level >= ENDGAME_LEVEL:
        return definitions
    scaled = dict(definitions)
    for probe_id, group in LEVEL_SCALED_GROUPS.items():
        definition = definitions.get(probe_id)
        rows = tiers.get(group)
        if definition is None or not rows:
            continue
        factor = level_factor(rows, level)
        if factor is None or factor >= 1.0:
            continue
        magnitudes = tuple(float(max(1, round(m * factor))) for m in definition.magnitudes)
        default = float(max(1, round(definition.default_magnitude * factor)))
        scaled[probe_id] = replace(
            definition,
            magnitudes=magnitudes,
            default_magnitude=default,
            notes=(definition.notes + " " if definition.notes else "")
            + f"Sized for character level {level} ({factor:.0%} of the endgame affix).",
        )
    return scaled
