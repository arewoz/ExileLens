from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path
from typing import Any

from exilelens.items.slots import ProductSlot

# PoE2 ModItem.lua weight keys → product slots. Derived from PoB data, not PoE1 memory.
_TAG_TO_SLOTS: dict[str, tuple[str, ...]] = {
    "ring": (ProductSlot.RING_1.value, ProductSlot.RING_2.value),
    "amulet": (ProductSlot.AMULET.value,),
    "belt": (ProductSlot.BELT.value,),
    "helmet": (ProductSlot.HELMET.value,),
    "gloves": (ProductSlot.GLOVES.value,),
    "boots": (ProductSlot.BOOTS.value,),
    "body_armour": (ProductSlot.BODY_ARMOUR.value,),
    "armour": (
        ProductSlot.HELMET.value,
        ProductSlot.BODY_ARMOUR.value,
        ProductSlot.GLOVES.value,
        ProductSlot.BOOTS.value,
    ),
    "str_armour": (ProductSlot.HELMET.value, ProductSlot.BODY_ARMOUR.value, ProductSlot.GLOVES.value, ProductSlot.BOOTS.value),
    "dex_armour": (ProductSlot.HELMET.value, ProductSlot.BODY_ARMOUR.value, ProductSlot.GLOVES.value, ProductSlot.BOOTS.value),
    "int_armour": (ProductSlot.HELMET.value, ProductSlot.BODY_ARMOUR.value, ProductSlot.GLOVES.value, ProductSlot.BOOTS.value),
    "str_dex_armour": (ProductSlot.HELMET.value, ProductSlot.BODY_ARMOUR.value, ProductSlot.GLOVES.value, ProductSlot.BOOTS.value),
    "str_int_armour": (ProductSlot.HELMET.value, ProductSlot.BODY_ARMOUR.value, ProductSlot.GLOVES.value, ProductSlot.BOOTS.value),
    "dex_int_armour": (ProductSlot.HELMET.value, ProductSlot.BODY_ARMOUR.value, ProductSlot.GLOVES.value, ProductSlot.BOOTS.value),
    "str_dex_int_armour": (ProductSlot.HELMET.value, ProductSlot.BODY_ARMOUR.value, ProductSlot.GLOVES.value, ProductSlot.BOOTS.value),
    "focus": (ProductSlot.OFFHAND_1.value,),
    "shield": (ProductSlot.OFFHAND_1.value,),
    "quiver": (ProductSlot.OFFHAND_1.value,),
}

WEAPON_TAGS = frozenset(
    {
        "wand",
        "staff",
        "warstaff",
        "bow",
        "crossbow",
        "mace",
        "axe",
        "sword",
        "spear",
        "claw",
        "dagger",
        "flail",
        "sceptre",
        "talisman",
        "trap",
    }
)

_PROBE_LINE_NEEDLES: dict[str, tuple[str, ...]] = {
    "CAST_SPEED": ("increased Cast Speed",),
    "SPELL_DAMAGE": ("increased Spell Damage",),
    "ATTACK_DAMAGE": ("increased Attack Damage",),
    "ATTACK_SPEED": ("increased Attack Speed",),
    "CRIT_CHANCE": ("increased Critical Hit Chance", "increased Critical Strike Chance"),
    "CRIT_MULTIPLIER": ("increased Critical Damage Bonus", "to Critical Damage Bonus"),
    "SPELL_SKILL_LEVELS": ("to Level of all Spell Skills",),
    "LIFE": ("to maximum Life",),
    "ENERGY_SHIELD": ("to maximum Energy Shield",),
    "MANA": ("to maximum Mana",),
    "ARMOUR": ("to Armour",),
    "EVASION": ("to Evasion",),
    "FIRE_RES": ("to Fire Resistance",),
    "COLD_RES": ("to Cold Resistance",),
    "LIGHTNING_RES": ("to Lightning Resistance",),
    "CHAOS_RES": ("to Chaos Resistance",),
    "MOVEMENT_SPEED": ("increased Movement Speed",),
    "STRENGTH": ("to Strength",),
    "DEXTERITY": ("to Dexterity",),
    "INTELLIGENCE": ("to Intelligence",),
}

_ENTRY_RE = re.compile(
    r'\["(?P<id>[^"]+)"\]\s*=\s*\{.*?weightKey\s*=\s*\{(?P<keys>.*?)\}'
    r".*?weightVal\s*=\s*\{(?P<vals>.*?)\}",
    re.DOTALL,
)
_STR_RE = re.compile(r'"([^"]+)"')
_NUM_RE = re.compile(r"-?\d+")


def _parse_moditem(text: str) -> list[tuple[str, list[str], list[int]]]:
    rows: list[tuple[str, list[str], list[int]]] = []
    for match in _ENTRY_RE.finditer(text):
        blob = match.group(0)
        keys = _STR_RE.findall(match.group("keys"))
        vals = [int(x) for x in _NUM_RE.findall(match.group("vals"))]
        rows.append((blob, keys, vals))
    return rows


def _slots_for_weights(keys: list[str], vals: list[int]) -> set[str]:
    slots: set[str] = set()
    for key, val in zip(keys, vals):
        if val <= 0:
            continue
        if key in WEAPON_TAGS:
            continue
        mapped = _TAG_TO_SLOTS.get(key)
        if mapped:
            slots.update(mapped)
    return slots


@lru_cache(maxsize=4)
def load_slot_compat(pob_path: str) -> dict[str, dict[str, Any]]:
    from exilelens.config import PobConfig

    path = PobConfig(pob_path=Path(pob_path)).program_path / "Data" / "ModItem.lua"
    result: dict[str, dict[str, Any]] = {}
    if not path.is_file():
        return {
            probe_id: {"slots": set(), "weights": (), "confidence": "low", "source": "missing"}
            for probe_id in _PROBE_LINE_NEEDLES
        }
    text = path.read_text(encoding="utf-8", errors="replace")
    rows = _parse_moditem(text)
    for probe_id, needles in _PROBE_LINE_NEEDLES.items():
        slots: set[str] = set()
        weights: list[tuple[tuple[str, ...], tuple[int, ...]]] = []
        matched = 0
        for blob, keys, vals in rows:
            if not any(needle in blob for needle in needles):
                continue
            # Skip local-percent armour lines that are not global pools when probing jewellery.
            if probe_id in {"ARMOUR", "EVASION", "ENERGY_SHIELD"} and "LocalIncreased" in blob:
                continue
            if probe_id == "CAST_SPEED" and ("Allies in your Presence" in blob or "during any Flask Effect" in blob):
                continue
            if probe_id == "ATTACK_SPEED" and "Allies in your Presence" in blob:
                continue
            if "Minions have" in blob:
                continue
            weights.append((tuple(keys), tuple(vals)))
            found = _slots_for_weights(keys, vals)
            if found:
                matched += 1
                slots.update(found)
        result[probe_id] = {
            "slots": frozenset(slots),
            "weights": tuple(weights),
            "confidence": "high" if matched else "low",
            "source": "pob_moditem",
            "matches": matched,
        }
    return result


_BASE_NAME_RE = re.compile(r'^\s*name = "(?P<name>[^"]+)",', re.MULTILINE)
_BASE_TAGS_RE = re.compile(r"^\s*tags = \{(?P<tags>[^}]*)\}", re.MULTILINE)
_TAG_RE = re.compile(r"(\w+)\s*=\s*true")


@lru_cache(maxsize=4)
def load_base_tags(pob_path: str) -> dict[str, frozenset[str]]:
    """Base name -> PoB base tags (`Data/Bases/*.lua`), e.g. "Crest Shield" -> {"armour", "shield", "str_shield", ...}."""
    from exilelens.config import PobConfig

    folder = PobConfig(pob_path=Path(pob_path)).program_path / "Data" / "Bases"
    result: dict[str, frozenset[str]] = {}
    if not folder.is_dir():
        return result
    for path in sorted(folder.glob("*.lua")):
        text = path.read_text(encoding="utf-8", errors="replace")
        for block in text.split("itemBases[")[1:]:
            name, tags = _BASE_NAME_RE.search(block), _BASE_TAGS_RE.search(block)
            if name and tags:
                result.setdefault(name.group("name"), frozenset(_TAG_RE.findall(tags.group("tags"))))
    return result


def _spawn_weight(keys: tuple[str, ...], vals: tuple[int, ...], tags: frozenset[str]) -> int:
    """PoE spawn weight: the value of the first weight key the base has (`default` is last)."""
    for key, val in zip(keys, vals):
        if key in tags:
            return val
    return 0


def probe_rolls_on_base(probe_id: str, base_name: str | None, *, pob_path: str) -> bool | None:
    """Whether a mod behind the probe can roll on this exact base, by PoB's spawn weights. None when the base is not
    in PoB's base data (the caller keeps its slot-level answer)."""
    tags = load_base_tags(pob_path).get(base_name or "")
    if tags is None:
        return None
    info = load_slot_compat(pob_path).get(probe_id) or {}
    return any(_spawn_weight(keys, vals, tags) > 0 for keys, vals in info.get("weights") or ())


def slot_compatibility(
    probe_id: str,
    product_slot: str,
    *,
    pob_path: str,
    base_name: str | None = None,
) -> dict[str, Any]:
    """Whether the probe's stat can roll in the slot. For the off-hand slot the equipped base decides (a shield is not
    offered focus-only stats, a quiver not shield-only ones); an unknown base keeps the slot-level answer."""
    table = load_slot_compat(pob_path)
    info = table.get(probe_id) or {"slots": frozenset(), "confidence": "low", "source": "unknown"}
    legal = product_slot in info["slots"]
    if product_slot == ProductSlot.OFFHAND_1.value:
        on_base = probe_rolls_on_base(probe_id, base_name, pob_path=pob_path)
        if on_base is not None:
            legal = on_base
    confidence = info["confidence"] if legal else ("high" if info["confidence"] == "high" else "medium")
    return {
        "probe_id": probe_id,
        "product_slot": product_slot,
        "compatible": legal,
        "SLOT_COMPATIBILITY_CONFIDENCE": confidence if legal else "high",
        "confidence": "high" if legal else "low",
        "source": info.get("source"),
    }


# ----------------------------------------------------------------------------------------------- weapon-local tests
#
# Weapon tests are matched by PoB mod group, not by text: "Adds # to # Physical Damage" also exists as a non-local
# "to Attacks" ring mod, and "% increased Spell Damage" on wands is a zero-weight legacy group in PoB 0.26.
_WEAPON_PROBE_GROUPS: dict[str, tuple[str, ...]] = {
    "WEAPON_ADDED_PHYSICAL": ("LocalPhysicalDamage",),
    "WEAPON_PHYSICAL_PERCENT": ("LocalPhysicalDamagePercent",),
    "WEAPON_ADDED_FIRE": ("LocalFireDamage",),
    "WEAPON_ADDED_COLD": ("LocalColdDamage",),
    "WEAPON_ADDED_LIGHTNING": ("LocalLightningDamage",),
    "WEAPON_ATTACK_SPEED": ("LocalIncreasedAttackSpeed",),
    "WEAPON_CRIT_CHANCE": ("LocalCriticalStrikeChance",),
    "WEAPON_CRIT_DAMAGE": ("LocalCriticalStrikeMultiplier",),
    "WEAPON_MELEE_LEVELS": ("GlobalIncreaseMeleeSkillGemLevelWeapon", "GlobalIncreaseMeleeSkillGemLevel"),
    "WEAPON_PROJECTILE_LEVELS": ("GlobalIncreaseProjectileSkillGemLevelWeapon",),
    "WEAPON_SPELL_MORE": ("WandMoreSpellDamage", "StaffMoreSpellDamage"),
    "WEAPON_CAST_SPEED": ("IncreasedCastSpeed",),
    "WEAPON_SPELL_LEVELS": ("GlobalIncreaseSpellSkillGemLevelWeapon",),
    "WEAPON_MINION_LEVELS": ("GlobalIncreaseMinionSpellSkillGemLevelWeapon",),
}
_GROUP_RE = re.compile(r'group = "(\w+)"')


@lru_cache(maxsize=4)
def load_weapon_probe_weights(pob_path: str) -> dict[str, tuple[tuple[tuple[str, ...], tuple[int, ...]], ...]]:
    """Weapon probe id -> the (weightKey, weightVal) pairs of every PoB mod in its groups. Empty without ModItem.lua."""
    from exilelens.config import PobConfig

    path = PobConfig(pob_path=Path(pob_path)).program_path / "Data" / "ModItem.lua"
    if not path.is_file():
        return {}
    wanted = {group: probe_id for probe_id, groups in _WEAPON_PROBE_GROUPS.items() for group in groups}
    found: dict[str, list[tuple[tuple[str, ...], tuple[int, ...]]]] = {probe_id: [] for probe_id in _WEAPON_PROBE_GROUPS}
    for blob, keys, vals in _parse_moditem(path.read_text(encoding="utf-8", errors="replace")):
        group = _GROUP_RE.search(blob)
        probe_id = wanted.get(group.group(1)) if group else None
        if probe_id:
            found[probe_id].append((tuple(keys), tuple(vals)))
    return {probe_id: tuple(rows) for probe_id, rows in found.items()}


def weapon_base_tags(base_name: str | None, *, pob_path: str) -> frozenset[str] | None:
    """PoB tags of a weapon base, or None when PoB has no such base (or no data)."""
    if not pob_path:
        return None
    return load_base_tags(pob_path).get(base_name or "")


def weapon_probe_rolls_on_base(probe_id: str, base_name: str | None, *, pob_path: str) -> bool | None:
    """Whether a mod behind this weapon test can roll on this exact weapon base, by PoB's spawn weights. None when the
    base or PoB's mod data is unknown (the caller then runs the test and lets the measurement decide)."""
    tags = weapon_base_tags(base_name, pob_path=pob_path)
    weights = load_weapon_probe_weights(pob_path) if pob_path else {}
    if tags is None or not weights:
        return None
    return any(_spawn_weight(keys, vals, tags) > 0 for keys, vals in weights.get(probe_id) or ())
