"""Item class names per trade category, as the "Item Class:" line of an item spells them."""

from __future__ import annotations

from typing import Any, Mapping

# Trade category -> the "Item Class:" line of a copied item. Unknown categories leave the line out; Path of Building
# then reads the class from the base type.
ITEM_CLASS_BY_CATEGORY = {
    "armour.helmet": "Helmets", "armour.chest": "Body Armours", "armour.gloves": "Gloves", "armour.boots": "Boots",
    "armour.shield": "Shields", "armour.towershield": "Tower Shields", "armour.crestshield": "Crest Shields",
    "armour.buckler": "Bucklers", "armour.focus": "Foci", "armour.quiver": "Quivers",
    "accessory.amulet": "Amulets", "accessory.ring": "Rings", "accessory.belt": "Belts",
    "weapon.bow": "Bows", "weapon.crossbow": "Crossbows", "weapon.wand": "Wands", "weapon.staff": "Staves",
    "weapon.warstaff": "Quarterstaves", "weapon.sceptre": "Sceptres", "weapon.spear": "Spears",
    "weapon.claw": "Claws", "weapon.dagger": "Daggers", "weapon.flail": "Flails", "weapon.talisman": "Talismans",
    "weapon.onemace": "One Hand Maces", "weapon.twomace": "Two Hand Maces", "weapon.onesword": "One Hand Swords",
    "weapon.twosword": "Two Hand Swords", "weapon.oneaxe": "One Hand Axes", "weapon.twoaxe": "Two Hand Axes",
    "jewel": "Jewels",
}

# PoE2 1.0 has no class "Shields" any more, so no item shows it. PoB 0.28.0 names the class in the item's type; an older PoB
# says "Shield" with the defence type as sub type.
_SHIELD_CLASS_BY_TYPE = {
    "Targe": "Targes", "Buckler": "Bucklers", "Crest Shield": "Crest Shields", "Tower Shield": "Tower Shields",
}
_SHIELD_CLASS_BY_SUB_TYPE = {
    "Armour": "Tower Shields", "Evasion": "Bucklers", "Armour/Evasion": "Targes", "Armour/Energy Shield": "Crest Shields",
}


def shown_item_class(category: Any, item: Mapping[str, Any] | None) -> str:
    """The class line the game shows on items of a searched slot; "" when it is not known. ``item`` is the equipped item
    (PoB ``type`` and ``sub_type``), which tells the four shield classes apart."""
    item = item or {}
    kind = str(item.get("type") or "")
    if kind in _SHIELD_CLASS_BY_TYPE:
        return _SHIELD_CLASS_BY_TYPE[kind]
    if str(category or "") == "armour.shield":
        return _SHIELD_CLASS_BY_SUB_TYPE.get(str(item.get("sub_type") or ""), "")
    return ITEM_CLASS_BY_CATEGORY.get(str(category or ""), "")
