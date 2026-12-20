"""Issue #205: the game allows one sceptre, in either hand, but PoB accepts a second one.

A sceptre is compared only with the sceptre the build already has; without one, both hands stay open to it.
"""

from __future__ import annotations

from pathlib import Path
from xml.etree import ElementTree

import pytest

from exilelens.errors import SlotResolutionFailed
from exilelens.items.evaluation import evaluate_item


ROOT = Path(__file__).resolve().parents[2]
BUILD = ROOT / "fixtures" / "builds" / "public_corpus" / "core04_skill_native_dot.xml"
pytestmark = [pytest.mark.integration, pytest.mark.real_pob, pytest.mark.itemcheck]

SCEPTRE = "Rarity: NORMAL\nOmen Sceptre"
UNIQUE_SCEPTRE = "Rarity: UNIQUE\nFont of Power\nOmen Sceptre\nImplicits: 0\n+50 to maximum Mana"
WAND = "Rarity: NORMAL\nWithered Wand"
MACE = "Rarity: NORMAL\nWooden Club"
FOCUS = "Rarity: NORMAL\nTwig Focus"
TALISMAN = "Rarity: NORMAL\nChangeling Talisman"
BOTH = ["Weapon 1", "Weapon 2"]
LORD_OF_THE_WILDS = "You can equip a non-Unique Sceptre while wielding a Talisman"


def _build(tmp_path: Path, weapons: dict[str, str], *, modifier: str = "") -> Path:
    """The public build with ``weapons`` (physical slot -> item text) as its only weapons."""
    tree = ElementTree.parse(BUILD)
    root = tree.getroot()
    items = root.find("Items")
    for slot in list(items.find("ItemSet").findall("Slot")):
        if slot.get("name").startswith("Weapon "):
            items.find("ItemSet").remove(slot)
    for offset, (name, raw) in enumerate(weapons.items()):
        item_id = str(900 + offset)
        entry = ElementTree.Element("Item", {"id": item_id})
        entry.text = "\n" + raw + "\n"
        items.insert(0, entry)
        ElementTree.SubElement(items.find("ItemSet"), "Slot", {"name": name, "itemId": item_id})
    if modifier:
        block = ElementTree.Element("CustomModifierBlock", {"title": "Test", "enabled": "true"})
        block.text = modifier
        root.find("Config").find("ConfigSet").insert(0, block)
    path = tmp_path / "build.xml"
    tree.write(path, encoding="utf-8")
    return path


def _slots(engine, item: str, weapon_set: int | None = None) -> list[str]:
    return engine.resolve_compatible_slots(item, weapon_set=weapon_set)["compatible_slots"]


@pytest.mark.parametrize(("main_hand", "off_hand", "expected"), [
    (SCEPTRE, FOCUS, ["Weapon 1"]),
    (SCEPTRE, None, ["Weapon 1"]),
    (WAND, SCEPTRE, ["Weapon 2"]),
    (MACE, SCEPTRE, ["Weapon 2"]),
    (WAND, FOCUS, BOTH),
    (MACE, FOCUS, BOTH),
    # PoB can hold a build the game cannot; each sceptre is still compared with the one it replaces.
    (SCEPTRE, SCEPTRE, BOTH),
], ids=["sceptre-focus", "sceptre-alone", "wand-sceptre", "mace-sceptre", "wand-focus", "mace-focus", "two-sceptres"])
def test_a_sceptre_replaces_only_the_sceptre_in_use(real_pob_engine, tmp_path, main_hand, off_hand, expected) -> None:
    weapons = {"Weapon 1": main_hand} | ({"Weapon 2": off_hand} if off_hand else {})
    real_pob_engine.load_build(_build(tmp_path, weapons))
    equipped = {row["slot"]: row["equipped"] for row in real_pob_engine.get_equipment()["equipment"]}
    assert (equipped["Weapon 1"], equipped["Weapon 2"]) == (True, off_hand is not None)

    assert _slots(real_pob_engine, SCEPTRE) == expected


def test_each_weapon_set_is_checked_on_its_own_weapons(real_pob_engine, tmp_path) -> None:
    weapons = {"Weapon 1": WAND, "Weapon 2": FOCUS, "Weapon 1 Swap": SCEPTRE, "Weapon 2 Swap": FOCUS}
    real_pob_engine.load_build(_build(tmp_path, weapons))

    assert _slots(real_pob_engine, SCEPTRE, 1) == BOTH
    assert _slots(real_pob_engine, SCEPTRE, 2) == ["Weapon 1"]


def test_item_check_shows_no_second_sceptre(real_pob_engine, tmp_path) -> None:
    build = _build(tmp_path, {"Weapon 1": SCEPTRE, "Weapon 2": FOCUS})
    real_pob_engine.load_build(build)

    result = evaluate_item(SCEPTRE, real_pob_engine, build_path=str(build))

    assert [row["pob_slot"] for row in result["slot_comparisons"]] == ["Weapon 1"]
    assert result["slot_comparisons"][0]["evaluation_outcome"]["verdict"] == "SIDEGRADE"


def test_talisman_with_a_sceptre(real_pob_engine, tmp_path) -> None:
    """Lord of the Wilds allows a non-unique sceptre next to a talisman: a unique one fits neither hand."""
    build = _build(tmp_path, {"Weapon 1": TALISMAN, "Weapon 2": SCEPTRE}, modifier=LORD_OF_THE_WILDS)
    real_pob_engine.load_build(build)

    assert _slots(real_pob_engine, SCEPTRE) == ["Weapon 2"]
    with pytest.raises(SlotResolutionFailed, match="can't be equipped with the main-hand weapon"):
        evaluate_item(UNIQUE_SCEPTRE, real_pob_engine, build_path=str(build))
