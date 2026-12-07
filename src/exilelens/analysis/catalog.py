from __future__ import annotations

from dataclasses import dataclass
from typing import Callable


@dataclass(frozen=True)
class ProbeDefinition:
    probe_id: str
    family: str
    label: str
    unit: str
    magnitudes: tuple[float, ...]
    default_magnitude: float
    line_fn: Callable[[float], str]
    confidence: str
    nonlinear_sampling: bool = False
    eligible_slots: tuple[str, ...] | None = None
    notes: str = ""

    def line(self, magnitude: float) -> str:
        return self.line_fn(magnitude)


# Magnitudes are centralized here. They are local measurement increments, not universal weights.
PROBE_MAGNITUDES: dict[str, tuple[float, ...]] = {
    "CAST_SPEED": (5.0, 10.0, 20.0),
    "SPELL_DAMAGE": (10.0, 20.0),
    "ATTACK_DAMAGE": (10.0, 20.0),
    "ATTACK_SPEED": (5.0, 10.0),
    "CRIT_CHANCE": (5.0,),
    "CRIT_MULTIPLIER": (20.0,),
    "SPELL_SKILL_LEVELS": (1.0,),
    "MINION_DAMAGE": (10.0, 20.0),
    "MINION_ATTACK_SPEED": (5.0, 10.0),
    "MINION_CAST_SPEED": (5.0, 10.0),
    "MINION_SKILL_LEVELS": (1.0,),
    "IGNITE_MAGNITUDE": (100.0,),
    "POISON_MAGNITUDE": (100.0,),
    "POISON_DURATION": (20.0,),
    "PROJECTILE_SKILL_LEVELS": (1.0,),
    "LIFE": (50.0,),
    "ENERGY_SHIELD": (50.0,),
    "MANA": (50.0,),
    "ARMOUR": (200.0,),
    "EVASION": (200.0,),
    "FIRE_RES": (20.0,),
    "COLD_RES": (20.0,),
    "LIGHTNING_RES": (20.0,),
    "CHAOS_RES": (20.0,),
    "MOVEMENT_SPEED": (10.0,),
    "STRENGTH": (20.0,),
    "DEXTERITY": (20.0,),
    "INTELLIGENCE": (20.0,),
}


def _pct_inc(stat: str) -> Callable[[float], str]:
    return lambda mag: f"{int(mag) if mag == int(mag) else mag}% increased {stat}"


def _plus_max(stat: str) -> Callable[[float], str]:
    return lambda mag: f"+{int(mag)} to maximum {stat}"


def _plus_res(element: str) -> Callable[[float], str]:
    return lambda mag: f"+{int(mag)}% to {element} Resistance"


def _plus_attr(stat: str) -> Callable[[float], str]:
    return lambda mag: f"+{int(mag)} to {stat}"


def default_catalog() -> dict[str, ProbeDefinition]:
    defs = [
        ProbeDefinition(
            "CAST_SPEED",
            "offense",
            "Cast Speed",
            "percent",
            PROBE_MAGNITUDES["CAST_SPEED"],
            10.0,
            _pct_inc("Cast Speed"),
            "high",
            nonlinear_sampling=True,
        ),
        ProbeDefinition(
            "SPELL_DAMAGE",
            "offense",
            "Spell Damage",
            "percent",
            PROBE_MAGNITUDES["SPELL_DAMAGE"],
            20.0,
            _pct_inc("Spell Damage"),
            "high",
        ),
        ProbeDefinition(
            "ATTACK_DAMAGE",
            "offense",
            "Attack Damage",
            "percent",
            PROBE_MAGNITUDES["ATTACK_DAMAGE"],
            20.0,
            _pct_inc("Attack Damage"),
            "medium",
        ),
        ProbeDefinition(
            "ATTACK_SPEED",
            "offense",
            "Attack Speed",
            "percent",
            PROBE_MAGNITUDES["ATTACK_SPEED"],
            10.0,
            _pct_inc("Attack Speed"),
            "medium",
        ),
        ProbeDefinition(
            "CRIT_CHANCE",
            "offense",
            "Critical Hit Chance",
            "percent",
            PROBE_MAGNITUDES["CRIT_CHANCE"],
            5.0,
            lambda mag: f"{int(mag)}% increased Critical Hit Chance",
            "medium",
        ),
        ProbeDefinition(
            "CRIT_MULTIPLIER",
            "offense",
            "Critical Damage Bonus",
            "percent",
            PROBE_MAGNITUDES["CRIT_MULTIPLIER"],
            20.0,
            lambda mag: f"{int(mag)}% increased Critical Damage Bonus",
            "medium",
        ),
        ProbeDefinition(
            "SPELL_SKILL_LEVELS",
            "offense",
            "Spell Skill Levels",
            "levels",
            PROBE_MAGNITUDES["SPELL_SKILL_LEVELS"],
            1.0,
            lambda mag: f"+{int(mag)} to Level of all Spell Skills",
            "medium",
        ),
        ProbeDefinition(
            "MINION_DAMAGE",
            "offense",
            "Minion Damage",
            "percent",
            PROBE_MAGNITUDES["MINION_DAMAGE"],
            20.0,
            _pct_inc("Minion Damage"),
            "high",
        ),
        ProbeDefinition("IGNITE_MAGNITUDE", "offense", "Ignite Magnitude", "percent",
                        PROBE_MAGNITUDES["IGNITE_MAGNITUDE"], 100.0, _pct_inc("Ignite Magnitude"), "medium"),
        ProbeDefinition("POISON_MAGNITUDE", "offense", "Poison Magnitude", "percent",
                        PROBE_MAGNITUDES["POISON_MAGNITUDE"], 100.0, _pct_inc("Poison Magnitude"), "medium"),
        ProbeDefinition("POISON_DURATION", "offense", "Poison Duration", "percent",
                        PROBE_MAGNITUDES["POISON_DURATION"], 20.0, _pct_inc("Poison Duration"), "medium"),
        ProbeDefinition("PROJECTILE_SKILL_LEVELS", "offense", "Projectile Skill Levels", "levels",
                        PROBE_MAGNITUDES["PROJECTILE_SKILL_LEVELS"], 1.0,
                        lambda mag: f"+{int(mag)} to Level of all Projectile Skills", "medium"),
        ProbeDefinition(
            "MINION_ATTACK_SPEED",
            "offense",
            "Minion Attack Speed",
            "percent",
            PROBE_MAGNITUDES["MINION_ATTACK_SPEED"],
            10.0,
            lambda mag: f"Minions have {int(mag)}% increased Attack Speed",
            "high",
        ),
        ProbeDefinition(
            "MINION_CAST_SPEED",
            "offense",
            "Minion Cast Speed",
            "percent",
            PROBE_MAGNITUDES["MINION_CAST_SPEED"],
            10.0,
            lambda mag: f"Minions have {int(mag)}% increased Cast Speed",
            "high",
        ),
        ProbeDefinition(
            "MINION_SKILL_LEVELS",
            "offense",
            "Minion Skill Levels",
            "levels",
            PROBE_MAGNITUDES["MINION_SKILL_LEVELS"],
            1.0,
            lambda mag: f"+{int(mag)} to Level of all Minion Skills",
            "medium",
        ),
        ProbeDefinition(
            "LIFE",
            "defense",
            "Life",
            "flat",
            PROBE_MAGNITUDES["LIFE"],
            50.0,
            _plus_max("Life"),
            "high",
        ),
        ProbeDefinition(
            "ENERGY_SHIELD",
            "defense",
            "Energy Shield",
            "flat",
            PROBE_MAGNITUDES["ENERGY_SHIELD"],
            50.0,
            _plus_max("Energy Shield"),
            "high",
        ),
        ProbeDefinition(
            "MANA",
            "defense",
            "Mana",
            "flat",
            PROBE_MAGNITUDES["MANA"],
            50.0,
            _plus_max("Mana"),
            "medium",
        ),
        ProbeDefinition(
            "ARMOUR",
            "defense",
            "Armour",
            "flat",
            PROBE_MAGNITUDES["ARMOUR"],
            200.0,
            lambda mag: f"+{int(mag)} to Armour",
            "medium",
        ),
        ProbeDefinition(
            "EVASION",
            "defense",
            "Evasion",
            "flat",
            PROBE_MAGNITUDES["EVASION"],
            200.0,
            lambda mag: f"+{int(mag)} to Evasion",
            "medium",
        ),
        ProbeDefinition(
            "FIRE_RES",
            "resistance",
            "Fire Resistance",
            "resistance",
            PROBE_MAGNITUDES["FIRE_RES"],
            20.0,
            _plus_res("Fire"),
            "high",
        ),
        ProbeDefinition(
            "COLD_RES",
            "resistance",
            "Cold Resistance",
            "resistance",
            PROBE_MAGNITUDES["COLD_RES"],
            20.0,
            _plus_res("Cold"),
            "high",
        ),
        ProbeDefinition(
            "LIGHTNING_RES",
            "resistance",
            "Lightning Resistance",
            "resistance",
            PROBE_MAGNITUDES["LIGHTNING_RES"],
            20.0,
            _plus_res("Lightning"),
            "high",
        ),
        ProbeDefinition(
            "CHAOS_RES",
            "resistance",
            "Chaos Resistance",
            "resistance",
            PROBE_MAGNITUDES["CHAOS_RES"],
            20.0,
            _plus_res("Chaos"),
            "high",
        ),
        ProbeDefinition(
            "MOVEMENT_SPEED",
            "utility",
            "Movement Speed",
            "percent",
            PROBE_MAGNITUDES["MOVEMENT_SPEED"],
            10.0,
            _pct_inc("Movement Speed"),
            "high",
        ),
        ProbeDefinition(
            "STRENGTH",
            "utility",
            "Strength",
            "flat",
            PROBE_MAGNITUDES["STRENGTH"],
            20.0,
            _plus_attr("Strength"),
            "medium",
        ),
        ProbeDefinition(
            "DEXTERITY",
            "utility",
            "Dexterity",
            "flat",
            PROBE_MAGNITUDES["DEXTERITY"],
            20.0,
            _plus_attr("Dexterity"),
            "medium",
        ),
        ProbeDefinition(
            "INTELLIGENCE",
            "utility",
            "Intelligence",
            "flat",
            PROBE_MAGNITUDES["INTELLIGENCE"],
            20.0,
            _plus_attr("Intelligence"),
            "medium",
        ),
    ]
    return {item.probe_id: item for item in defs}


UNSUPPORTED_PROBE_IDS = frozenset(
    {
        "GENERIC_GEM_LEVELS",
        "LOCAL_WEAPON_DAMAGE",
        "IMPLICIT_ONLY_BASE_SHIFT",
    }
)


class ProbeCatalog:
    #: Set on a catalog sized for a character level below the endgame (None: the endgame catalog).
    character_level: int | None = None

    def __init__(self, probes: dict[str, ProbeDefinition] | None = None) -> None:
        self._probes = probes or default_catalog()

    def for_character_level(self, character_level: object, *, pob_path: str = "") -> "ProbeCatalog":
        """This catalog with the flat probes sized for the character's level (see `level_scaling`).

        Returns self when the level is unknown or endgame, or PoB's affix table is unavailable."""
        from exilelens.analysis.level_scaling import ENDGAME_LEVEL, load_affix_tiers, scale_definitions

        try:
            level = int(float(character_level))  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return self
        if level <= 0 or level >= ENDGAME_LEVEL:
            return self
        tiers = load_affix_tiers(str(pob_path or ""))
        if not tiers:
            return self
        scaled = scale_definitions(self._probes, level, tiers)
        if scaled is self._probes:
            return self
        clone = type(self)(scaled)  # keeps subclasses (e.g. the FILTER catalog) and their probe selection
        clone.character_level = level
        return clone

    def get(self, probe_id: str) -> ProbeDefinition | None:
        return self._probes.get(probe_id)

    def require(self, probe_id: str) -> ProbeDefinition:
        probe = self.get(probe_id)
        if probe is None:
            raise KeyError(probe_id)
        return probe

    def all(self) -> list[ProbeDefinition]:
        return list(self._probes.values())

    def stage2_ids(self) -> tuple[str, ...]:
        return (
            "CAST_SPEED",
            "SPELL_DAMAGE",
            "LIFE",
            "ENERGY_SHIELD",
            "MANA",
            "FIRE_RES",
            "COLD_RES",
            "LIGHTNING_RES",
            "CHAOS_RES",
            "MOVEMENT_SPEED",
            "SPELL_SKILL_LEVELS",
        )

    # M5.5: build-level probes the global (sensitivity) stage runs besides `stage2_ids()`. They already exist in the
    # catalog with canonical increments; they previously ran only per slot, which Build Sensitivity does not read.
    GLOBAL_GENERIC_IDS = (
        "ATTACK_DAMAGE", "ATTACK_SPEED", "PROJECTILE_SKILL_LEVELS", "STRENGTH", "DEXTERITY", "INTELLIGENCE",
    )
    GLOBAL_CRIT_IDS = ("CRIT_CHANCE", "CRIT_MULTIPLIER")
    GLOBAL_MINION_IDS = ("MINION_DAMAGE", "MINION_ATTACK_SPEED", "MINION_CAST_SPEED", "MINION_SKILL_LEVELS")

    def global_ids(self, *, minion_owned: bool = False, crit_chance: float | None = None,
                   ignite_dps: float | None = None, poison_dps: float | None = None) -> tuple[str, ...]:
        """Probe ids for the global stage. Gating uses only observed PoB facts (offense owner, non-zero crit/ailment
        output) to bound cost; it never decides what the build should value, and the measurement still decides the signal."""
        ids = list(self.stage2_ids()) + list(self.GLOBAL_GENERIC_IDS)
        if crit_chance is not None and crit_chance > 0:
            ids.extend(self.GLOBAL_CRIT_IDS)
        if minion_owned:
            ids.extend(self.GLOBAL_MINION_IDS)
        if ignite_dps and ignite_dps > 0:
            ids.append("IGNITE_MAGNITUDE")
        if poison_dps and poison_dps > 0:
            ids.extend(("POISON_MAGNITUDE", "POISON_DURATION"))
        return tuple(pid for pid in ids if pid in self._probes)

    def is_unsupported(self, probe_id: str) -> bool:
        return probe_id in UNSUPPORTED_PROBE_IDS or probe_id not in self._probes
