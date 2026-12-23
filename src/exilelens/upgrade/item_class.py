"""Item class names per trade category, as the "Item Class:" line of an item spells them."""

from __future__ import annotations

# Trade category -> the "Item Class:" line of a copied item. Unknown categories leave the line out; Path of Building
# then reads the class from the base type.
ITEM_CLASS_BY_CATEGORY = {
    "armour.helmet": "Helmets", "armour.chest": "Body Armours", "armour.gloves": "Gloves", "armour.boots": "Boots",
    "armour.shield": "Shields", "armour.buckler": "Bucklers", "armour.focus": "Foci", "armour.quiver": "Quivers",
    "accessory.amulet": "Amulets", "accessory.ring": "Rings", "accessory.belt": "Belts",
    "weapon.bow": "Bows", "weapon.crossbow": "Crossbows", "weapon.wand": "Wands", "weapon.staff": "Staves",
    "weapon.warstaff": "Quarterstaves", "weapon.sceptre": "Sceptres", "weapon.spear": "Spears",
    "weapon.claw": "Claws", "weapon.dagger": "Daggers", "weapon.flail": "Flails", "weapon.talisman": "Talismans",
    "weapon.onemace": "One Hand Maces", "weapon.twomace": "Two Hand Maces", "weapon.onesword": "One Hand Swords",
    "weapon.twosword": "Two Hand Swords", "weapon.oneaxe": "One Hand Axes", "weapon.twoaxe": "Two Hand Axes",
    "jewel": "Jewels",
}
