"""Item Check of Prospero's Coins (Assassin, passive "Prospero's Blade") on real PoB.

No public build wears coins, so the tests give a corpus build the Assassin ascendancy and the path to the passive.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from exilelens.errors import NoCompatibleSlot
from exilelens.items.evaluation import evaluate_item

ROOT = Path(__file__).resolve().parents[2]
SOURCE_BUILD = ROOT / "fixtures" / "builds" / "public_corpus" / "corpus02g_strength_oracle_brutus.xml"
PASSIVE_PATH = "5162,43404,1053"  # Assassin start to "Prospero's Blade" (tree 1_0)
COIN_1, COIN_2 = "Prospero's Coin 1", "Prospero's Coin 2"
pytestmark = [pytest.mark.integration, pytest.mark.real_pob, pytest.mark.itemcheck]


def _coin(name: str, *mods: str) -> str:
    return "\n".join(["Rarity: Rare", name, "Prospero's Coin", "Item Level: 80", "Implicits: 0", *mods]) + "\n"


DEFENCE_COIN = _coin("Dire Token", "7% increased maximum Life", "25% increased Global Armour, Evasion and Energy Shield")
WEAK_COIN = _coin("Pale Token", "3% increased maximum Life")
RING = "Rarity: Rare\nDire Loop\nIron Ring\nItem Level: 80\nImplicits: 0\n+50 to maximum Life\n"


def _build(path: Path, *, passive: bool = True, coins: dict[str, str] | None = None) -> Path:
    tree = ET.parse(SOURCE_BUILD)
    root = tree.getroot()
    build = root.find("Build")
    build.set("className", "Shadow")
    build.set("ascendClassName", "Assassin")
    for spec in root.iter("Spec"):
        spec.set("treeVersion", "1_0")
        spec.set("classId", "4")
        spec.set("classInternalId", "4")
        spec.set("ascendClassId", "1")
        spec.set("ascendancyInternalId", "Shadow1")
        spec.set("nodes", PASSIVE_PATH if passive else "")
        for child in list(spec):
            if child.tag in ("URL", "WeaponSet1", "WeaponSet2", "WeaponSet3"):
                spec.remove(child)
    items = root.find("Items")
    for slot, raw in (coins or {}).items():
        item_id = str(max(int(item.get("id")) for item in items.iter("Item")) + 1)
        item = ET.Element("Item", {"id": item_id})
        item.text = "\n" + raw
        items.insert(0, item)
        for item_set in items.iter("ItemSet"):
            ET.SubElement(item_set, "Slot", {"name": slot, "itemId": item_id})
    tree.write(path, encoding="utf-8", xml_declaration=True)
    return path


def _check(engine, item_raw: str, build: Path) -> dict:
    return evaluate_item(item_raw, engine, build_path=str(build))


def _raw(metrics: dict) -> dict:
    """PoB's output fields; Item Check rows carry them directly, `get_metrics` under "raw"."""
    return metrics.get("raw") or metrics


def test_coin_fits_both_coin_slots_and_measures_like_pob(real_pob_engine, tmp_path) -> None:
    real_pob_engine.load_build(_build(tmp_path / "equipped.xml", coins={COIN_1: DEFENCE_COIN}))
    equipped = _raw(real_pob_engine.get_metrics())

    build = _build(tmp_path / "empty.xml")
    real_pob_engine.load_build(build)
    before = real_pob_engine.get_metrics()
    result = _check(real_pob_engine, DEFENCE_COIN, build)

    assert [row["pob_slot"] for row in result["compatible_slots"]] == [COIN_1, COIN_2]
    assert [row["product_slot"] for row in result["compatible_slots"]] == [COIN_1, COIN_2]
    assert not result["failed_slot_outcomes"]
    assert len(result["slot_comparisons"]) == 2
    for row in result["slot_comparisons"]:
        assert row["baseline_item"].get("empty") is True
        measured = _raw(row["candidate"]["metrics"])
        assert measured["Life"] > _raw(before)["Life"]
        # The same numbers PoB gives when the coin is worn in the saved build.
        for field in ("Life", "EnergyShield", "Armour", "Evasion", "TotalEHP"):
            assert measured[field] == pytest.approx(equipped[field], rel=1e-6), field
    assert result["recommendation"]["verdict"] != "DOWNGRADE"
    assert real_pob_engine.get_metrics()["fingerprint_hash"] == before["fingerprint_hash"]


def test_coin_is_compared_with_each_equipped_coin(real_pob_engine, tmp_path) -> None:
    build = _build(tmp_path / "two.xml", coins={COIN_1: DEFENCE_COIN, COIN_2: WEAK_COIN})
    real_pob_engine.load_build(build)
    before = real_pob_engine.get_metrics()
    better = _coin("Grand Token", "6% increased maximum Life", "20% increased Global Armour, Evasion and Energy Shield")
    result = _check(real_pob_engine, better, build)

    rows = {row["pob_slot"]: row for row in result["slot_comparisons"]}
    assert set(rows) == {COIN_1, COIN_2}
    life = _raw(before)["Life"]
    assert _raw(rows[COIN_1]["candidate"]["metrics"])["Life"] < life
    assert _raw(rows[COIN_2]["candidate"]["metrics"])["Life"] > life
    assert result["recommendation"]["pob_slot"] == COIN_2  # replace the weak coin, not the strong one
    assert real_pob_engine.get_metrics()["fingerprint_hash"] == before["fingerprint_hash"]


def test_coin_without_the_passive_is_refused_and_names_it(real_pob_engine, tmp_path) -> None:
    build = _build(tmp_path / "no_passive.xml", passive=False)
    real_pob_engine.load_build(build)
    assert real_pob_engine.resolve_compatible_slots(DEFENCE_COIN)["compatible_slots"] == []
    with pytest.raises(NoCompatibleSlot, match="Prospero's Blade"):
        _check(real_pob_engine, DEFENCE_COIN, build)


def test_coin_slots_take_only_coins(real_pob_engine, tmp_path) -> None:
    real_pob_engine.load_build(_build(tmp_path / "ring.xml"))
    assert real_pob_engine.resolve_compatible_slots(RING)["compatible_slots"] == ["Ring 1", "Ring 2"]
    # Not a weapon, so no weapon set offers a coin slot.
    assert real_pob_engine.resolve_compatible_slots(DEFENCE_COIN, weapon_set=2)["compatible_slots"] == []
