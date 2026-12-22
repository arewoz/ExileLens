"""Prospero's Coin slots: named like in PoB, and not part of the slots every build has."""

from __future__ import annotations

import pytest

from exilelens.items.best_slot import replacement_label
from exilelens.items.slots import (
    EVALUABLE_POB_SLOTS,
    ProductSlot,
    is_jewel_socket_pob_slot,
    is_prosperos_coin_pob_slot,
    pob_slot_to_product,
)

pytestmark = pytest.mark.itemcheck
COIN_SLOTS = ("Prospero's Coin 1", "Prospero's Coin 2")


@pytest.mark.parametrize("slot", COIN_SLOTS)
def test_coin_slot_keeps_its_pob_name(slot: str) -> None:
    assert is_prosperos_coin_pob_slot(slot)
    assert not is_jewel_socket_pob_slot(slot)
    assert pob_slot_to_product(slot, item_type="Prospero's Coin") == slot
    assert replacement_label(slot) == f"Replace {slot}"


@pytest.mark.parametrize("slot", ["", "Prospero's Coin", "Ring 1", "Jewel 26196"])
def test_other_slots_are_not_coin_slots(slot: str) -> None:
    assert not is_prosperos_coin_pob_slot(slot)


def test_coin_slots_stay_out_of_the_fixed_equipment_slots() -> None:
    assert not set(COIN_SLOTS) & set(EVALUABLE_POB_SLOTS)
    assert not any("COIN" in slot.value for slot in ProductSlot)
