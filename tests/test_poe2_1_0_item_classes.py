"""PoE2 1.0.0 item changes that ExileLens handles itself (official patch notes, Content Update 1.0.0).

- Shields were split into Tower Shields, Crest Shields and Targes (Bucklers stay). A filter Class condition is a substring
  match, so "Shields" still covers Tower and Crest Shields but not Targes.
- The Spear base Sword Spear was renamed to Bladed Spear, so the old name must never be emitted as a BaseType.
"""
from __future__ import annotations

from exilelens.filters import native_bases
from exilelens.filters.validation import validate_base_types, validate_syntax
from exilelens.filters.verified_bases import widen_shield_class_line
from exilelens.price_check.market_profiles import ItemClassKey, classify_item_class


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
