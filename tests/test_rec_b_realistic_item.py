"""Recommendation layer B: Item Check's likely verdict for a good rare in a slot (estimate, no new PoB calls)."""

from __future__ import annotations

import pytest

from exilelens.upgrade.judge_weights import realistic_item
from exilelens.upgrade.slot_map import estimate_text, slot_opportunity
from tests.test_rec_a_judge_weights import _generator, _mod

pytestmark = pytest.mark.itemcheck


def test_good_rare_against_a_weak_item_is_an_upgrade() -> None:
    estimate = realistic_item(_generator(), damage_axis="TotalDPS", profile="BALANCED")
    assert estimate is not None and estimate["estimate"] is True
    assert estimate["verdict"] in {"MINOR_UPGRADE", "MEANINGFUL_UPGRADE"}
    assert len(estimate["lines"]) == 3  # the dead resistance mod is not part of it


def test_strong_equipped_item_leaves_only_a_sidegrade() -> None:
    # The equipped item already adds what the three tested mods add together.
    gen = _generator(base_delta={"TotalDPS": 100.0, "TotalEHP": 400.0, "PhysicalMaximumHitTaken": 160.0,
                                 "EffectiveMovementSpeedMod": 0.10})
    estimate = realistic_item(gen, damage_axis="TotalDPS", profile="BALANCED")
    assert estimate["verdict"] == "SIDEGRADE"
    assert "Even a good rare" in estimate_text(estimate)


def test_at_most_six_affixes_and_one_per_stat() -> None:
    mods = [_mod(f"explicit.d{i}", f"{i}% increased Damage", 5, TotalDPS=10.0 + i) for i in range(9)]
    mods.append(_mod("explicit.d0", "9% increased Damage", 9, TotalDPS=30.0))  # same stat, better roll
    estimate = realistic_item(_generator(per_mod=mods), damage_axis="TotalDPS", profile="BALANCED")
    assert len(estimate["lines"]) == 6
    assert "9% increased Damage" in estimate["lines"] and "0% increased Damage" not in estimate["lines"]


def test_no_measurements_no_estimate() -> None:
    assert realistic_item(_generator(per_mod=[]), damage_axis="TotalDPS", profile="BALANCED") is None
    assert estimate_text(None) == ""


def test_slot_row_carries_the_estimate_only_with_a_profile() -> None:
    slot_row = {"slot": "Ring 1", "label": "Ring 1", "item_name": "Test Ring"}
    plain = slot_opportunity(_generator(), slot_row=slot_row, fields={})
    assert "estimate" not in plain
    row = slot_opportunity(_generator(), slot_row=slot_row, fields={}, profile="BALANCED")
    assert row["estimate"]["verdict"].endswith("UPGRADE")
    assert row["detail"].endswith("for Item Check (estimate).")
