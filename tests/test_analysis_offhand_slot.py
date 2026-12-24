"""Analyze Build maps Weapon 2 by the PoB item type: a shield, focus or quiver is the off-hand slot and is measured,
while a second weapon in Weapon 2 is weapon analysis (measured with weapon-local tests, stage 2)."""

from __future__ import annotations

import pytest

from exilelens.analysis.pipeline import analyze_build

from tests.test_m5_5_remediation import RING, FakeEngine

pytestmark = pytest.mark.itemcheck

SWORD = "Rarity: RARE\nSome Blade\nShortsword\n"
SHIELD = "Rarity: RARE\nSome Crest\nCrest Shield\n"
FOCUS = "Rarity: RARE\nSome Focus\nCrystal Focus\n"
QUIVER = "Rarity: RARE\nSome Quiver\nBroadhead Quiver\n"


class TypedEngine(FakeEngine):
    """FakeEngine whose equipment rows carry the PoB item type and a base name that is not a type."""

    def __init__(self, equipment: dict[str, tuple[str, str, str]]) -> None:
        super().__init__({slot: raw for slot, (raw, _t, _b) in equipment.items()})
        self.typed = equipment

    def get_equipment(self):
        return {
            "equipment": [
                {
                    "slot": s,
                    "equipped": True,
                    "raw": raw,
                    "name": s,
                    "type": item_type,
                    "base_name": base,
                }
                for s, (raw, item_type, base) in self.typed.items()
            ]
        }


def _weapon2_row(item_type: str, base: str, raw: str) -> dict:
    engine = TypedEngine(
        {
            "Ring 1": (RING, "Ring", "Ruby Ring"),
            "Weapon 1": (SWORD, "One Hand Sword", "Shortsword"),
            "Weapon 2": (raw, item_type, base),
        }
    )
    result = analyze_build(engine, build_path="b.xml", slot_filter="Weapon 2")
    return next(s for s in result["slots"] if s["pob_slot"] == "Weapon 2")


@pytest.mark.parametrize(
    ("item_type", "base", "raw"),
    [
        ("Shield", "Crest Shield", SHIELD),
        # PoB 0.28.0 replaced its one type "Shield" with the game's classes.
        ("Targe", "Baroque Targe", SHIELD),
        ("Buckler", "Leather Buckler", SHIELD),
        ("Crest Shield", "Blazon Crest Shield", SHIELD),
        ("Tower Shield", "Aged Tower Shield", SHIELD),
        ("Focus", "Crystal Focus", FOCUS),
        ("Quiver", "Broadhead Quiver", QUIVER),
    ],
)
def test_offhand_in_weapon_2_is_the_offhand_slot_and_is_measured(
    item_type: str, base: str, raw: str
) -> None:
    row = _weapon2_row(item_type, base, raw)
    assert row["product_slot"] == "OFFHAND_1"
    assert row["analysis_limited"] is False
    assert row["opportunity"].get("analysis_limited") is False
    assert row["opportunity"]["band"] != "ANALYSIS LIMITED"
    assert row["search_intent"].get("note") != "WEAPON ANALYSIS LIMITED"


def test_second_weapon_in_weapon_2_is_weapon_analysis() -> None:
    from exilelens.analysis.catalog import WEAPON_PROBES

    row = _weapon2_row("One Hand Sword", "Shortsword", SWORD)
    assert row["product_slot"] == "WEAPON_2"
    assert row["weapon"] is True
    # Weapon-local tests only; this fake item has no implicit marker, the canary decides whether it is measurable.
    assert {p["probe_id"] for p in row["probes"]} <= set(WEAPON_PROBES)


MODITEM = """
	["IncreasedLife1"] = { type = "Prefix", "+(10-19) to maximum Life", weightKey = { "shield", "ring", "default", }, weightVal = { 1, 1, 0 }, },
	["FireResist1"] = { type = "Suffix", "+(6-10)% to Fire Resistance", weightKey = { "armour", "ring", "default", }, weightVal = { 1, 1, 0 }, },
	["CastSpeed1"] = { type = "Suffix", "(9-12)% increased Cast Speed", weightKey = { "focus", "ring", "default", }, weightVal = { 1, 1, 0 }, },
	["AttackSpeed1"] = { type = "Suffix", "(5-7)% increased Attack Speed", weightKey = { "quiver", "default", }, weightVal = { 1, 0 }, },
"""
BASES = """
itemBases["Metadata/Items/Armours/Shields/A"] = {
	name = "Test Tower Shield",
	type = "Shield",
	tags = { armour = true, default = true, shield = true, str_shield = true, },
}
itemBases["Metadata/Items/Armours/Focii/A"] = {
	name = "Test Focus",
	type = "Focus",
	tags = { armour = true, default = true, focus = true, },
}
itemBases["Metadata/Items/Quivers/A"] = {
	name = "Test Quiver",
	type = "Quiver",
	tags = { default = true, quiver = true, },
}
"""


@pytest.fixture
def fake_pob(tmp_path):
    from exilelens.analysis.slot_compat import load_base_tags, load_slot_compat

    (tmp_path / "Data" / "Bases").mkdir(parents=True)
    (tmp_path / "Data" / "ModItem.lua").write_text(MODITEM, encoding="utf-8")
    (tmp_path / "Data" / "Bases" / "offhand.lua").write_text(BASES, encoding="utf-8")
    load_slot_compat.cache_clear()
    load_base_tags.cache_clear()
    yield str(tmp_path)
    load_slot_compat.cache_clear()
    load_base_tags.cache_clear()


@pytest.mark.parametrize(
    ("base", "expected"),
    [
        ("Test Tower Shield", {"LIFE", "FIRE_RES"}),
        ("Test Focus", {"FIRE_RES", "CAST_SPEED"}),
        ("Test Quiver", {"ATTACK_SPEED"}),
    ],
)
def test_offhand_probes_follow_the_equipped_base(
    fake_pob, base: str, expected: set[str]
) -> None:
    from exilelens.analysis.slot_compat import slot_compatibility

    ids = ("LIFE", "FIRE_RES", "CAST_SPEED", "ATTACK_SPEED")
    got = {
        pid
        for pid in ids
        if slot_compatibility(pid, "OFFHAND_1", pob_path=fake_pob, base_name=base)[
            "compatible"
        ]
    }
    assert got == expected


def test_unknown_offhand_base_keeps_the_slot_level_answer(fake_pob) -> None:
    from exilelens.analysis.slot_compat import slot_compatibility

    assert (
        slot_compatibility(
            "CAST_SPEED", "OFFHAND_1", pob_path=fake_pob, base_name="Not A Base"
        )["compatible"]
        is True
    )
    assert (
        slot_compatibility(
            "FIRE_RES", "OFFHAND_1", pob_path=fake_pob, base_name="Not A Base"
        )["compatible"]
        is False
    )
