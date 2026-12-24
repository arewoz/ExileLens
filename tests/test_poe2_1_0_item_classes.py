"""PoE2 1.0.0 item changes that ExileLens handles itself (official patch notes, Content Update 1.0.0).

- Shields were split into Tower Shields, Crest Shields and Targes (Bucklers stay). A filter Class condition is a substring
  match, so "Shields" still covers Tower and Crest Shields but not Targes.
- The Spear base Sword Spear was renamed to Bladed Spear, so the old name must never be emitted as a BaseType.
"""
from __future__ import annotations

import pytest

from exilelens.filters import native_bases
from exilelens.filters import snapshot_tools
from exilelens.filters.skill_facts import lookup
from exilelens.filters.validation import validate_base_types, validate_syntax
from exilelens.filters.verified_bases import load_base_properties, native_class, widen_shield_class_line
from exilelens.price_check.market_profiles import ItemClassKey, classify_item_class
from exilelens.upgrade.ingame_search import ingame_search
from exilelens.upgrade.item_class import shown_item_class
from exilelens.upgrade.service import upgrade_slot_rows


def test_a_shields_class_condition_also_names_targes() -> None:
    assert widen_shield_class_line('\tClass "Shields"') == '\tClass "Shields" "Targes"'
    assert widen_shield_class_line('\tClass "Shields" "Foci"') == '\tClass "Shields" "Foci" "Targes"'
    assert widen_shield_class_line('\tClass "Shields" "Targes"') == '\tClass "Shields" "Targes"'
    assert widen_shield_class_line('\tClass "Bucklers"') == '\tClass "Bucklers"'
    assert widen_shield_class_line('\tBaseType == "Aged Tower Shield"') == '\tBaseType == "Aged Tower Shield"'


def test_the_new_shield_classes_validate_with_targe_bases() -> None:
    rule = 'Show\n\tClass "Shields" "Targes"\n\tBaseType == "Baroque Targe" "Aged Tower Shield"\n\tSetFontSize 30\n'
    assert validate_base_types(rule).passed
    for cls in ("Tower Shields", "Crest Shields", "Targes"):
        assert validate_syntax(f'Show\n\tClass "{cls}"\n\tSetFontSize 30\n').passed, cls


def test_sword_spear_is_obsolete_and_never_emitted() -> None:
    entry = native_bases.entry_of("Sword Spear")
    assert entry is not None and entry.status is native_bases.Status.STALE_OBSOLETE
    assert entry.source == "official:patch-notes" and "Bladed Spear" in entry.note
    assert not native_bases.is_ground_base("Sword Spear")
    emitted, rejected = native_bases.partition_for_emission(["Sword Spear", "Akoyan Spear"])
    assert emitted == ["Akoyan Spear"] and [name for name, _ in rejected] == ["Sword Spear"]


def test_targes_are_an_offhand_class_for_price_check() -> None:
    assert classify_item_class("Item Class: Targes\nRarity: Rare\nGrim Ward\nBaroque Targe\n") is ItemClassKey.OFFHAND
    assert classify_item_class("Item Class: Tower Shields\nRarity: Rare\nX\nAged Tower Shield\n") is ItemClassKey.OFFHAND


def test_bases_removed_in_1_0_are_obsolete_and_never_emitted() -> None:
    # The 1.0 client refused a whole generated filter on "Ancient Greatblade" (No base types found exactly matching).
    assert len(native_bases.REMOVED_IN_GAME) == 47
    for name in native_bases.REMOVED_IN_GAME:
        entry = native_bases.entry_of(name)
        assert entry is not None and entry.status is native_bases.Status.STALE_OBSOLETE, name
        assert entry.source == "1.0:removed", name
        assert not native_bases.is_ground_base(name), name
    emitted, rejected = native_bases.partition_for_emission(["Ancient Greatblade", "Ultra Greatsword", "Akoyan Spear", "Steeltoe Boots"])
    assert emitted == ["Akoyan Spear"]
    assert [name for name, _ in rejected] == ["Ancient Greatblade", "Ultra Greatsword", "Steeltoe Boots"]


@pytest.mark.parametrize(
    ("category", "item", "expected"),
    [
        # PoB 0.28.0: the type is the game's class. A Targe has the category of the foci there.
        ("armour.towershield", {"type": "Tower Shield"}, "Tower Shields"),
        ("armour.crestshield", {"type": "Crest Shield"}, "Crest Shields"),
        ("armour.buckler", {"type": "Buckler"}, "Bucklers"),
        ("armour.focus", {"type": "Targe"}, "Targes"),
        ("armour.shield", {"type": "Targe"}, "Targes"),
        # PoB 0.27.0: one type, the defence type tells the classes apart.
        ("armour.shield", {"type": "Shield", "sub_type": "Armour"}, "Tower Shields"),
        ("armour.shield", {"type": "Shield", "sub_type": "Armour/Energy Shield"}, "Crest Shields"),
        ("armour.shield", {"type": "Shield", "sub_type": "Armour/Evasion"}, "Targes"),
        ("armour.shield", {"type": "Shield", "sub_type": "Evasion"}, "Bucklers"),
        # Nothing equipped or an unknown kind: no class rather than one no item shows.
        ("armour.shield", None, ""),
        ("armour.focus", {"type": "Focus"}, "Foci"),
        ("weapon.warstaff", {"type": "Quarterstaff"}, "Quarterstaves"),
        ("accessory.ring", None, "Rings"),
    ],
)
def test_the_searched_item_class_is_the_one_items_show(category: str, item: dict | None, expected: str) -> None:
    assert shown_item_class(category, item) == expected


def test_the_in_game_search_names_the_equipped_shield_class() -> None:
    weights = [{"trade_id": "explicit.stat_1", "text": "#% to Cold Resistance", "example": "+20% to Cold Resistance", "share": 1.0}]
    result = ingame_search({"trade_category": "armour.shield", "weights": weights},
                           {"current_item": {"type": "Targe"}, "axes": {"per_mod": []}})
    assert result["text"].startswith('"class: targes" ')


@pytest.mark.parametrize("item_type", ["Staff", "Quarterstaff"])
def test_no_empty_off_hand_is_offered_next_to_a_quarterstaff(item_type: str) -> None:
    rows = upgrade_slot_rows([{"slot": "Weapon 1", "name": "Pole", "base_name": "Gothic Quarterstaff", "type": item_type}])
    assert "Weapon 1" in {row["slot"] for row in rows if row["equipped"]}
    assert "Weapon 2" not in {row["slot"] for row in rows}


def test_the_filter_data_keeps_one_shield_family() -> None:
    properties = load_base_properties()
    assert not snapshot_tools._SHIELD_TYPES & {record["class"] for record in properties.values()}
    assert native_class("Aged Tower Shield") == "Shields" and native_class("Leather Buckler") == "Bucklers"


def test_skills_need_quarterstaves_not_caster_staves() -> None:
    skill = lookup(name="Tempest Bell")
    assert skill is not None and skill.weapon_classes == ("Quarterstaves",)
    shield_skill = lookup(name="Raise Shield")
    # PoB lists only Targes for it, but Tower and Crest Shields grant it: no class is required.
    assert shield_skill is not None and shield_skill.weapon_classes is None
