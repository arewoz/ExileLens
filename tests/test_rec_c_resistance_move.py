"""Recommendation layer C: when an item drops a resistance below the cap, name the cheapest gear slot to make it up,
priced by what each equipped item adds now (Analyze Build's measured contribution, in Item Check points)."""

from __future__ import annotations

import pytest

from exilelens.items import build_context as bc
from exilelens.items.compact_tooltip import apply_compact_tooltip
from tests.test_m2_3_deterministic_why import _delta, _outcome
from tests.test_r1_item_build_context import SLOT, _context, _item_result, _res_row, _snapshot

pytestmark = pytest.mark.itemcheck


def _analysis_slot(slot, item, offense, ehp, status="ok"):
    # contribution = build with the item's explicit mods removed vs the build now (negative = the item adds that much)
    return {"pob_slot": slot, "product_slot": slot, "current_item": {"name": item},
            "contribution": {"status": status, "offense_percent": -offense, "ehp_percent": -ehp}}


ANALYSIS_SLOTS = [
    _analysis_slot("Ring 2", "Bright Loop", 6.0, 2.0),
    _analysis_slot("Boots", "Tired Boots", 0.0, 1.5),
    _analysis_slot("Helmet", "Grim Crown", 1.0, 9.0),
    _analysis_slot("Belt", "Broken Belt", 0.0, 0.0, status="skipped"),
    _analysis_slot("Weapon 1", "Staff", 0.0, 0.0),  # weapons never carry the resistance plan
]


def _snap():
    snapshot = _snapshot()
    snapshot["slot_costs"] = bc.slot_costs({"slots": ANALYSIS_SLOTS})
    return snapshot


CAP_LOST = _outcome("MINOR_DOWNGRADE", [_delta("primary_offense", 9.0)],
                    resistances=[_res_row("chaos", "CAP_LOST", 75.0, 43.0)])


def test_slot_costs_keep_measured_gear_slots_only() -> None:
    costs = bc.slot_costs({"slots": ANALYSIS_SLOTS})
    assert [row["slot"] for row in costs] == ["Ring 2", "Boots", "Helmet"]
    assert costs[0]["offense_percent"] == 6.0  # what the item adds, not what removing it changes


def test_cheapest_slot_is_the_one_adding_least_and_never_the_replaced_one() -> None:
    costs = bc.slot_costs({"slots": ANALYSIS_SLOTS})
    assert bc.cheapest_slot(costs, exclude="Ring 1")["slot"] == "Boots"
    assert bc.cheapest_slot(costs, exclude="Boots")["slot"] == "Ring 2"
    assert bc.cheapest_slot([], exclude="Ring 1") is None


def test_cap_lost_names_the_cheapest_slot_and_the_missing_amount() -> None:
    context = _context(_item_result(CAP_LOST), _snap())
    move = [n for n in context["slots"][SLOT] if n["code"] == bc.RESISTANCE_MOVE]
    assert len(move) == 1
    assert move[0]["text"] == ("To keep the cap, get +32% Chaos Resistance elsewhere. Cheapest place: your Boots "
                               "(Tired Boots), which adds the least to your build now.")
    # Shown on the compact tooltip, first in the context block.
    lines = bc.compact_lines(context, SLOT, claimed=["chaos_res"])
    assert lines and lines[0]["code"] == bc.RESISTANCE_MOVE


def test_no_move_note_without_analysis_or_without_a_cap_loss() -> None:
    assert bc.RESISTANCE_MOVE not in _codes_of(_context(_item_result(CAP_LOST), None))
    kept = _outcome("MINOR_UPGRADE", [_delta("primary_offense", 5.0)], resistances=[_res_row("fire", "CAP_REACHED", 70.0, 75.0)])
    assert bc.RESISTANCE_MOVE not in _codes_of(_context(_item_result(kept), _snap()))


def _codes_of(context):
    return [n["code"] for n in (context["slots"].get(SLOT) or [])]


def test_tested_repair_line_names_the_slot_and_absorbs_the_move_note() -> None:
    context = _context(_item_result(CAP_LOST), _snap())
    model = {"evaluation_outcome": {**CAP_LOST, "replacement_slot": SLOT}, "rows": [], "warning_groups": [],
             "build_context": context,
             "upgrade_path": {"product_state": "TRADEOFF", "pending": False,
                              "repair_steps": [{"line": "+32% Chaos Resistance"}], "after_repair": None,
                              "paths": [{"label": "Chaos Resistance", "magnitude": 32, "unit": "percent"}]}}
    apply_compact_tooltip(model)
    assert model["next_step_lines"][0]["text"] == (
        "Becomes an upgrade with +32% Chaos Resistance from your Boots or a craft. Tested in PoB.")
    assert all(line.get("code") != bc.RESISTANCE_MOVE for line in model["build_context_lines"])
