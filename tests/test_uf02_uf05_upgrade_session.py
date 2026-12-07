"""UF-02 (active search: copied items grouped by Item Check's verdict) and UF-05 (slot opportunity map).

Pure parts first (session, slot map, wording), then the Upgrades page and the overlay line. No PoB, no network:
nothing here contacts the trade site, and copied item texts never leave memory.
"""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication

from exilelens.upgrade.session import (
    GROUP_NOT_BETTER,
    GROUP_NOT_VIABLE,
    GROUP_UNCERTAIN,
    GROUP_UPGRADES,
    UpgradeSessionManager,
    mod_lines,
    order_key,
    pob_weighted_score,
    row_from_result,
)
from exilelens.upgrade.slot_map import (
    NOTHING,
    STAND_OUT_COST,
    STAND_OUT_DEPENDS,
    STAND_OUT_GAPS,
    STAND_OUT_ROOM,
    SlotCheckRun,
    slot_map,
    slot_opportunity,
    slot_potential,
    summary_line,
)
from exilelens.upgrade.view import (
    jewel_caption,
    map_status_text,
    pob_score_text,
    result_impact_text,
    session_empty_text,
)
from tests.test_uf01_upgrades_page import FakeController

RING_TEXT = (
    "Item Class: Rings\nRarity: Rare\nGrim Band\nSapphire Ring\n--------\nRequires: Level 40\n--------\n"
    "Item Level: 80\n--------\n+12% to Cold Resistance (implicit)\n--------\n+30% to Fire Resistance\n"
    "+40 to maximum Life\n+11 to Intelligence\n"
)
HELMET_TEXT = "Item Class: Helmets\nRarity: Rare\nDoom Crown\nIron Hat\n--------\n+50 to maximum Life\n"


def _result(content_hash: str, verdict: str, offense: float | None = None, defense: float | None = None, *,
            slot: str = "Ring 1", best: str = "", guardrails: list | None = None, closing: tuple = (),
            name: str = "Grim Band", damage: tuple | None = None, ehp: tuple | None = None) -> dict:
    """``damage`` / ``ehp``: Item Check's measured (current, candidate[, support]) of the primary metric / TotalEHP."""

    def metric(key, pair):
        current, candidate, support = (*pair, "MEASURED")[:3]
        return {"key": key, "current": current, "candidate": candidate, "support": support}

    def axis(value, key=None, pair=None):
        data = {"magnitude_pct": value, "support": "MEASURED"} if value is not None else {"support": "UNMEASURED"}
        if pair is not None:
            data["metrics"] = [metric(key, pair)]
        return data

    def comparison(pob_slot):
        return {
            "pob_slot": pob_slot,
            "resist_caps": {"elements": {f"e{i}": {"state": state} for i, state in enumerate(closing)}},
            "evaluation_outcome": {
                "verdict": verdict,
                "verdict_label": verdict.replace("_", " ").title(),
                "evaluation_quality": "FULL",
                "guardrails_applied": list(guardrails or []),
                "item_impact": {"axes": {"OFFENSE": axis(offense, "primary_offense", damage),
                                         "DEFENSE": axis(defense, "ehp", ehp)}},
            },
        }

    rows = [comparison(slot)]
    if best and best != slot:
        rows.append(comparison(best))
    return {
        "slot_comparisons": rows,
        "compatible_slots": [{"pob_slot": row["pob_slot"]} for row in rows],
        "best_slot": {"pob_slot": best or slot},
        "pob_parse": {"display_name": name, "item": {"base_name": "Sapphire Ring", "rarity": "RARE", "type": "Ring"}},
        "raw_input": {"content_hash": content_hash},
    }


def _manager(mode: str = "BETTER_FOR_BUILD") -> UpgradeSessionManager:
    manager = UpgradeSessionManager()
    manager.start(slot="Ring 1", slot_label="Ring 1", mode=mode, mode_label="Stronger build", current_item="Snakepit",
                  fingerprint="fp1", baseline_generation=1, url="https://example.invalid/search", league="Standard")
    return manager


# --------------------------------------------------------------------------- UF-02 session


def test_mod_lines_skip_header_implicit_and_requirements() -> None:
    assert mod_lines(RING_TEXT) == ["+30% to Fire Resistance", "+40 to maximum Life"]


def test_overlay_line_says_where_the_item_went_and_one_comparison() -> None:
    manager = _manager()
    _row, line = manager.ingest(_result("a", "MINOR_UPGRADE", 2.0, 1.0), text=RING_TEXT)
    assert line == "Added to Ring 1 results · first upgrade so far"
    _row, line = manager.ingest(_result("b", "MEANINGFUL_UPGRADE", 6.0, 0.0), text=RING_TEXT)
    assert line == "Added to Ring 1 results · best offense so far"
    _row, line = manager.ingest(_result("c", "MINOR_UPGRADE", 1.0, 0.0), text=RING_TEXT)
    assert line == "Added to Ring 1 results · 3 upgrades so far"
    _row, line = manager.ingest(_result("d", "UNCERTAIN", None, None), text=RING_TEXT)
    assert line == "Added to Ring 1 results · can't judge reliably"


def test_fix_gaps_orders_by_gaps_closed_and_says_so() -> None:
    manager = _manager("FIX_MY_BUILD")
    manager.ingest(_result("a", "MINOR_UPGRADE", 9.0, 1.0, closing=("CAP_REACHED",)), text=RING_TEXT)
    _row, line = manager.ingest(_result("b", "MINOR_UPGRADE", 0.0, 1.0, closing=("CAP_REACHED", "BELOW_CAP_IMPROVED")),
                                text=RING_TEXT)
    assert line == "Added to Ring 1 results · closes the most gaps so far"
    upgrades = manager.session.to_dict()["groups"][0]
    assert upgrades["group"] == GROUP_UPGRADES and [row["content_hash"] for row in upgrades["rows"]] == ["b", "a"]


def test_results_group_by_item_check_verdict_and_never_promote_uncertain() -> None:
    manager = _manager()
    lose_int = [{"code": "ATTRIBUTE_REQUIREMENT", "reason": "Loses Intelligence your gems need.", "metric": "Int",
                 "not_viable": True}]
    manager.ingest(_result("up", "MINOR_UPGRADE", 2.0, 0.0), text=RING_TEXT)
    manager.ingest(_result("nv1", "NOT_VIABLE", 12.0, 0.0, guardrails=lose_int), text=RING_TEXT)
    manager.ingest(_result("nv2", "NOT_VIABLE", 3.0, 0.0, guardrails=lose_int), text=RING_TEXT)
    manager.ingest(_result("pot", "POTENTIAL_UPGRADE", 50.0, 50.0), text=RING_TEXT)
    manager.ingest(_result("side", "SIDEGRADE", 0.0, 0.0), text=RING_TEXT)
    data = manager.session.to_dict()
    groups = {group["group"]: [row["content_hash"] for row in group["rows"]] for group in data["groups"]}
    assert groups == {GROUP_UPGRADES: ["up"], GROUP_NOT_VIABLE: ["nv1", "nv2"], GROUP_UNCERTAIN: ["pot"],
                      GROUP_NOT_BETTER: ["side"]}
    assert data["not_viable_reason"] == "Loses Intelligence your gems need."
    assert data["checked"] == 5 and data["watching"] is True


def test_item_texts_stay_in_memory_and_out_of_every_dict() -> None:
    manager = _manager()
    row, _line = manager.ingest(_result("a", "MINOR_UPGRADE", 1.0, 1.0), text=RING_TEXT)
    assert row is not None and row.text == RING_TEXT and "Fire Resistance" not in repr(row).split("lines")[0]
    flat = repr(manager.session.to_dict())
    assert "Item Class" not in flat and "Requires" not in flat
    assert manager.session.texts() == [("a", RING_TEXT)]


def test_an_item_that_does_not_fit_is_named_not_listed() -> None:
    manager = _manager()
    row, line = manager.ingest(_result("h", "MINOR_UPGRADE", 5.0, 5.0, slot="Helmet"), text=HELMET_TEXT)
    assert row is None and line == ""
    data = manager.session.to_dict()
    assert data["last_misfit"] == "Helmets" and data["checked"] == 0


def test_better_in_another_slot_when_every_item_prefers_it() -> None:
    manager = _manager()
    manager.ingest(_result("a", "MINOR_UPGRADE", 1.0, 0.0, best="Ring 2"), text=RING_TEXT)
    manager.ingest(_result("b", "SIDEGRADE", 0.0, 0.0, best="Ring 2"), text=RING_TEXT)
    assert manager.session.to_dict()["best_elsewhere"] == "Ring 2"
    manager.ingest(_result("c", "SIDEGRADE", 0.0, 0.0), text=RING_TEXT)
    assert manager.session.to_dict()["best_elsewhere"] == ""


def test_build_change_greys_results_ends_watching_and_check_again_reopens() -> None:
    manager = _manager()
    manager.ingest(_result("a", "MINOR_UPGRADE", 1.0, 0.0), text=RING_TEXT)
    assert manager.build_changed("fp2", current_item="Andvarius") is True
    data = manager.session.to_dict()
    assert data["state"] == "STALE" and data["watching"] is False
    assert data["stale_reason"] == ("Checked against Snakepit. You've equipped a different Ring 1 since, so these "
                                    "verdicts may be out of date. Watching for copied items stopped.")
    assert all(row["stale"] for group in data["groups"] for row in group["rows"])
    assert manager.ingest(_result("z", "MINOR_UPGRADE", 1.0, 0.0), text=RING_TEXT) == (None, "")
    manager.replace_row(_result("a", "SIDEGRADE", 0.0, 0.0), text=RING_TEXT)
    manager.recheck_done("fp2", "Andvarius", 2)
    data = manager.session.to_dict()
    assert data["state"] == "ACTIVE" and data["current_item"] == "Andvarius" and data["stale_reason"] == ""
    assert data["groups"][3]["rows"][0]["stale"] is False


def test_a_build_change_with_no_results_simply_ends_the_search() -> None:
    manager = _manager()
    manager.build_changed("fp2")
    assert manager.active is None and manager.session.to_dict()["state"] == "ENDED"


def test_row_from_result_ignores_measurements_item_check_could_not_make() -> None:
    row = row_from_result(_result("a", "UNCERTAIN", None, 3.0), pob_slot="Ring 1", text=RING_TEXT)
    assert row is not None and row.offense_pct is None and row.defense_pct == 3.0
    assert result_impact_text(row.to_dict()) == "Offense — · Defense +3%"
    assert result_impact_text({"offense_pct": -1.25, "defense_pct": 0.0, "gaps_closed": 2}, mode="FIX_MY_BUILD") == (
        "Closes 2 gaps · Offense -1.2% · Defense +0%")


# --------------------------------------------------------------------------- PoB weighted rank inside a group


def _slot(result: dict) -> dict:
    return result["slot_comparisons"][0]


def test_pob_score_is_the_weighted_output_ratio_of_what_item_check_measured() -> None:
    both = _slot(_result("a", "MINOR_UPGRADE", 10.0, -5.0, damage=(1000.0, 1100.0), ehp=(10_000.0, 9_500.0)))
    # Stronger build (1.0, 0.5): (1.0 * 1.1 + 0.5 * 0.95) / 1.5 - 1 = +5%.
    assert pob_weighted_score(both, "BETTER_FOR_BUILD") == 5.0
    # Fix gaps (0.25, 1.0): (0.25 * 1.1 + 1.0 * 0.95) / 1.25 - 1 = -2%.
    assert pob_weighted_score(both, "FIX_MY_BUILD") == -2.0
    # An unknown mode uses Stronger build's weights, like order_key does.
    assert pob_weighted_score(both, "") == 5.0


def test_pob_score_leaves_out_outputs_item_check_could_not_measure() -> None:
    damage_only = _slot(_result("a", "MINOR_UPGRADE", 10.0, None, damage=(1000.0, 1100.0),
                                ehp=(10_000.0, 9_000.0, "UNMEASURED")))
    assert pob_weighted_score(damage_only, "BETTER_FOR_BUILD") == 10.0
    assert pob_weighted_score(damage_only, "FIX_MY_BUILD") == 10.0
    ehp_only = _slot(_result("a", "MINOR_UPGRADE", None, -5.0, damage=(1000.0, 2000.0, "UNMEASURED"),
                             ehp=(10_000.0, 9_500.0)))
    assert pob_weighted_score(ehp_only, "BETTER_FOR_BUILD") == -5.0
    missing_value = _slot(_result("a", "MINOR_UPGRADE", 1.0, -5.0, damage=(1000.0, None), ehp=(10_000.0, 9_500.0)))
    assert pob_weighted_score(missing_value, "BETTER_FOR_BUILD") == -5.0
    zero_reference = _slot(_result("a", "MINOR_UPGRADE", None, -5.0, damage=(0.0, 500.0), ehp=(10_000.0, 9_500.0)))
    assert pob_weighted_score(zero_reference, "BETTER_FOR_BUILD") == -5.0
    nothing = _slot(_result("a", "UNCERTAIN", None, None, damage=(1000.0, 1200.0, "UNSUPPORTED"),
                            ehp=(10_000.0, 11_000.0, "UNMEASURED")))
    assert pob_weighted_score(nothing, "BETTER_FOR_BUILD") is None
    assert pob_weighted_score(_slot(_result("a", "MINOR_UPGRADE", 2.0, 1.0)), "BETTER_FOR_BUILD") is None
    assert pob_weighted_score(None, "BETTER_FOR_BUILD") is None


def test_rows_carry_the_pob_score_and_show_it_next_to_the_verdict() -> None:
    row = row_from_result(_result("a", "MINOR_UPGRADE", 10.0, -5.0, damage=(1000.0, 1100.0), ehp=(10_000.0, 9_500.0)),
                          pob_slot="Ring 1", text=RING_TEXT, mode="FIX_MY_BUILD")
    assert row is not None and row.pob_score_pct == -2.0 and row.to_dict()["pob_score_pct"] == -2.0
    plain = row_from_result(_result("b", "MINOR_UPGRADE", 2.0, 1.0), pob_slot="Ring 1", text=RING_TEXT)
    assert plain is not None and plain.to_dict()["pob_score_pct"] is None
    assert pob_score_text(3.25) == "PoB +3.2%" and pob_score_text(-2.0) == "PoB -2%" and pob_score_text(None) == ""


def test_stronger_build_ranks_each_group_by_pob_score_and_keeps_item_check_groups() -> None:
    def ingest_all(manager, *, measured: bool) -> dict:
        def m(pair):
            return pair if measured else None

        # Offense alone would put "dps" first; PoB's weighted ratio puts the balanced "both" first.
        manager.ingest(_result("dps", "MEANINGFUL_UPGRADE", 8.0, -6.0, damage=m((1000.0, 1080.0)),
                               ehp=m((10_000.0, 9_400.0))), text=RING_TEXT)
        manager.ingest(_result("both", "MINOR_UPGRADE", 5.0, 6.0, damage=m((1000.0, 1050.0)),
                               ehp=m((10_000.0, 10_600.0))), text=RING_TEXT)
        manager.ingest(_result("blind", "MINOR_UPGRADE", 30.0, 30.0), text=RING_TEXT)
        manager.ingest(_result("nv", "NOT_VIABLE", 40.0, 0.0, damage=m((1000.0, 1400.0)), ehp=m((10_000.0, 10_000.0))),
                       text=RING_TEXT)
        manager.ingest(_result("pot", "POTENTIAL_UPGRADE", 50.0, 50.0, damage=m((1000.0, 1500.0))), text=RING_TEXT)
        manager.ingest(_result("side", "SIDEGRADE", 0.0, 0.0, damage=m((1000.0, 1000.0)), ehp=m((10_000.0, 10_000.0))),
                       text=RING_TEXT)
        return {group["group"]: [row["content_hash"] for row in group["rows"]]
                for group in manager.session.to_dict()["groups"]}

    ranked = ingest_all(_manager(), measured=True)
    # dps: (1.08 + 0.5 * 0.94) / 1.5 - 1 = +3.3%; both: (1.05 + 0.5 * 1.06) / 1.5 - 1 = +5.3%; blind: no score, last.
    assert ranked[GROUP_UPGRADES] == ["both", "dps", "blind"]
    unranked = ingest_all(_manager(), measured=False)
    assert unranked[GROUP_UPGRADES] == ["blind", "dps", "both"]  # no measured outputs: offense order, as before
    # Item Check's groups and verdicts are the same either way: the rank only orders rows inside a group.
    assert {k: sorted(v) for k, v in ranked.items()} == {k: sorted(v) for k, v in unranked.items()}
    assert ranked[GROUP_NOT_VIABLE] == ["nv"] and ranked[GROUP_UNCERTAIN] == ["pot"]
    assert ranked[GROUP_NOT_BETTER] == ["side"]


def test_fix_gaps_ranks_by_gaps_closed_then_pob_score() -> None:
    manager = _manager("FIX_MY_BUILD")
    manager.ingest(_result("gap_low", "MINOR_UPGRADE", 0.0, 1.0, closing=("CAP_REACHED",),
                           damage=(1000.0, 1000.0), ehp=(10_000.0, 10_100.0)), text=RING_TEXT)
    manager.ingest(_result("gap_high", "MINOR_UPGRADE", 0.0, 4.0, closing=("CAP_REACHED",),
                           damage=(1000.0, 990.0), ehp=(10_000.0, 10_400.0)), text=RING_TEXT)
    manager.ingest(_result("no_gap", "MEANINGFUL_UPGRADE", 20.0, 20.0, damage=(1000.0, 1200.0), ehp=(10_000.0, 12_000.0)),
                   text=RING_TEXT)
    manager.ingest(_result("two_gaps", "MINOR_UPGRADE", 0.0, 0.0, closing=("CAP_REACHED", "BELOW_CAP_IMPROVED")),
                   text=RING_TEXT)
    rows = manager.session.to_dict()["groups"][0]["rows"]
    assert [row["content_hash"] for row in rows] == ["two_gaps", "gap_high", "gap_low", "no_gap"]
    assert [row["pob_score_pct"] for row in rows] == [None, 3.0, 0.8, 20.0]


def test_order_key_puts_rows_without_a_pob_score_last() -> None:
    scored = row_from_result(_result("a", "MINOR_UPGRADE", 1.0, 0.0, damage=(1000.0, 1010.0)), pob_slot="Ring 1")
    blind = row_from_result(_result("b", "MINOR_UPGRADE", 9.0, 9.0), pob_slot="Ring 1")
    assert scored is not None and blind is not None
    assert sorted([blind, scored], key=lambda row: order_key(row, "BETTER_FOR_BUILD")) == [scored, blind]
    assert sorted([blind, scored], key=lambda row: order_key(row, "FIX_MY_BUILD")) == [scored, blind]


def test_overlay_still_names_the_best_offense_not_the_top_ranked_row() -> None:
    manager = _manager()
    manager.ingest(_result("both", "MINOR_UPGRADE", 5.0, 6.0, damage=(1000.0, 1050.0), ehp=(10_000.0, 10_600.0)),
                   text=RING_TEXT)
    _row, line = manager.ingest(_result("dps", "MINOR_UPGRADE", 8.0, -6.0, damage=(1000.0, 1080.0),
                                        ehp=(10_000.0, 9_400.0)), text=RING_TEXT)
    assert [row["content_hash"] for row in manager.session.to_dict()["groups"][0]["rows"]] == ["both", "dps"]
    assert line == "Added to Ring 1 results · best offense so far"
    _row, line = manager.ingest(_result("tank", "MINOR_UPGRADE", 1.0, 30.0, damage=(1000.0, 1010.0),
                                        ehp=(10_000.0, 13_000.0)), text=RING_TEXT)
    assert line == "Added to Ring 1 results · 3 upgrades so far"


# --------------------------------------------------------------------------- UF-05 slot map

RING2 = {"slot": "Ring 2", "label": "Ring 2", "item_name": "Andvarius", "weapon_set": 1}


def _generator(base: dict, blank: dict, per_mod: list | None = None) -> dict:
    return {"axes": {"base": base, "blank_item": blank, "per_mod": per_mod or []}}


def test_depends_is_a_change_of_measured_damage_type_only() -> None:
    generator = _generator({"TotalEHP": 10_000}, {"TotalEHP": 10_000})
    row = slot_opportunity(generator, slot_row=RING2, fields={"base_field": "CombinedDPS", "blank_field": "TotalDot"})
    assert row["kind"] == STAND_OUT_DEPENDS and row["title"] == "Your build depends on Andvarius"
    # The slot is searchable like any other: no "doesn't search this slot" / "Search anyway".
    assert row["action"] == "Search" and "doesn't search" not in row["detail"]
    assert row["detail"].endswith("Item Check compares each one with Andvarius.")
    same = slot_opportunity(generator, slot_row=RING2, fields={"base_field": "CombinedDPS", "blank_field": "CombinedDPS"})
    assert same["kind"] == NOTHING


def test_cost_names_ehp_and_closing_resistances() -> None:
    generator = _generator({"TotalEHP": 10_000, "MissingFireResist": 9}, {"TotalEHP": 11_000, "MissingFireResist": 0})
    row = slot_opportunity(generator, slot_row=RING2)
    assert row["kind"] == STAND_OUT_COST
    assert row["title"] == "Andvarius costs you resistances and EHP"
    assert row["detail"].startswith("With Ring 2 empty, EHP rises from 10,000 to 11,000 and the Fire gap closes.")
    assert row["action"] == "Stronger build"
    small = _generator({"TotalEHP": 10_000}, {"TotalEHP": 10_200})
    assert slot_opportunity(small, slot_row=RING2)["kind"] == NOTHING


def test_gaps_only_when_a_measured_mod_lowers_them() -> None:
    blank = {"TotalEHP": 10_000, "MissingColdResist": 12, "MissingChaosResist": 30}
    closes = [{"trade_id": "cold", "axes": {**blank, "MissingColdResist": 0}}]
    row = slot_opportunity(_generator(dict(blank), blank, closes), slot_row=RING2)
    assert row["kind"] == STAND_OUT_GAPS and row["title"] == "Ring 2 can close gaps"
    assert row["detail"] == "A new ring here can close Cold 12%." and row["mode"] == "FIX_MY_BUILD"
    assert slot_opportunity(_generator(dict(blank), blank), slot_row=RING2)["kind"] == NOTHING
    # The current ring already covers 10 of the 12 points: only 2 are left, below the bar, so nothing stands out.
    covered = {**blank, "MissingColdResist": 2}
    assert slot_opportunity(_generator(covered, blank, closes), slot_row=RING2)["kind"] == NOTHING
    # A slot-empty gap larger than the best single modifier is never promised: 12 left, best mod closes 8.
    partial = [{"trade_id": "cold", "axes": {**blank, "MissingColdResist": 4}}]
    assert slot_opportunity(_generator(dict(blank), blank, partial), slot_row=RING2)["detail"] == (
        "A new ring here can close Cold 8%.")
    # Chaos counts only when Analyze Build lists it (it knows whether the build caps chaos).
    chaos = [{"trade_id": "chaos", "axes": {**blank, "MissingChaosResist": 10}}]
    assert slot_opportunity(_generator(dict(blank), blank, chaos), slot_row=RING2)["kind"] == NOTHING
    gaps_first = slot_opportunity(_generator(dict(blank), blank, closes), slot_row=RING2)
    assert summary_line([gaps_first]) == "1 slot worth a search. Ring 2 first: a new ring here can close Cold 12%."


def _dps_generator(base_dps: float, blank_dps: float, mods: list[tuple[str, float]], *, ehp: float = 10_000,
                   blank_ehp: float | None = None) -> dict:
    base = {"CombinedDPS": base_dps, "TotalEHP": ehp}
    blank = {"CombinedDPS": blank_dps, "TotalEHP": ehp if blank_ehp is None else blank_ehp}
    per_mod = [{"trade_id": f"explicit.{i}", "line": line, "axes": {**blank, "CombinedDPS": blank_dps + gain}}
               for i, (line, gain) in enumerate(mods)]
    return {"axes": {"base": base, "blank_item": blank, "per_mod": per_mod},
            "damage_stat": {"stat": "CombinedDPS"}}


GLOVES = {"slot": "Gloves", "label": "Gloves", "item_name": "Gale Grip", "weapon_set": 1}


def test_room_names_the_best_stat_and_what_the_current_item_adds() -> None:
    """Measured on a real build: one stat on gloves adds ~24%, the current gloves add ~0.5%."""
    generator = _dps_generator(15_000, 14_928, [("+2 to Level of all Projectile Skills", 3_650),
                                                 ("25% increased Critical Hit Chance", 830)])
    potential = slot_potential(generator)
    assert round(potential["best"]["damage"]) == 24 and round(potential["current_damage"], 1) == 0.5
    row = slot_opportunity(generator, slot_row=GLOVES)
    assert row["kind"] == STAND_OUT_ROOM and row["title"] == "Up to +24% damage from one stat"
    assert row["detail"] == ("+2 to Level of all Projectile Skills alone adds about 24% damage. "
                             "Your current item adds 0.5% damage now.")
    assert row["action"] == "Search" and row["mode"] == "BETTER_FOR_BUILD"
    assert summary_line([row]) == "1 slot worth a search. Gloves first: Up to +24% damage from one stat."


def test_a_strong_current_item_has_no_room_and_says_what_it_adds() -> None:
    """An amulet adding 36% while the best single stat adds 16%: nothing stands out, and the row says why."""
    generator = _dps_generator(15_000, 9_600, [("+2 to Level of all Spell Skills", 2_350)])
    row = slot_opportunity(generator, slot_row={"slot": "Amulet", "label": "Amulet", "item_name": "Rapture Beads"})
    assert row["kind"] == NOTHING
    assert row["detail"] == "Adds 36% damage now. No single stat beats it."


def test_a_weapon_carrying_the_damage_never_shows_room_for_ehp() -> None:
    """Measured on a real staff: it adds 83% of the damage and no EHP; a block stat alone adds 21% EHP. Damage counts
    fully and EHP at half (the search's own ratios), so the block stat is no upgrade over the staff."""
    generator = _dps_generator(15_000, 2_570, [("+4 to Level of all Spell Skills", 1_470)], ehp=11_860)
    generator["axes"]["per_mod"].append({"trade_id": "block", "line": "+23% to Block chance",
                                         "axes": {"CombinedDPS": 2_570, "TotalEHP": 14_350}})
    row = slot_opportunity(generator, slot_row={"slot": "Weapon 1", "label": "Main hand", "item_name": "Staff"})
    assert row["kind"] == NOTHING and row["detail"] == "Adds 83% damage now. No single stat beats it."


def test_slots_with_more_room_come_first() -> None:
    small = slot_opportunity(_dps_generator(15_000, 14_230, [("cast speed", 1_680)]),
                             slot_row={"slot": "Ring 1", "label": "Ring 1", "item_name": "r1"})
    large = slot_opportunity(_dps_generator(15_000, 14_928, [("+2 projectile", 3_650)]), slot_row=GLOVES)
    belt = slot_opportunity(_dps_generator(15_000, 15_000, [("cast speed", 695)]),
                            slot_row={"slot": "Belt", "label": "Belt", "item_name": "b"})
    assert [r["kind"] for r in (small, large, belt)] == [STAND_OUT_ROOM] * 3
    assert [r["slot"] for r in slot_map([small, belt, large])["first"]] == ["Gloves", "Ring 1", "Belt"]


def test_the_same_gap_on_many_slots_is_one_row_starting_where_the_item_adds_least() -> None:
    blank = {"CombinedDPS": 1_000, "TotalEHP": 10_000, "MissingColdResist": 12}
    closes = [{"trade_id": "cold", "line": "+30% to Cold Resistance", "axes": {**blank, "MissingColdResist": 0}}]
    rows = []
    for slot, dps in (("Body Armour", 1_000), ("Boots", 1_050), ("Belt", 1_010)):
        generator = {"axes": {"base": {**blank, "CombinedDPS": dps}, "blank_item": dict(blank), "per_mod": closes},
                     "damage_stat": {"stat": "CombinedDPS"}}
        rows.append(slot_opportunity(generator, slot_row={"slot": slot, "label": slot, "item_name": slot.lower()}))
    assert all(r["kind"] == STAND_OUT_GAPS for r in rows)
    grouped = slot_map(rows)
    assert len(grouped["first"]) == 1
    merged = grouped["first"][0]
    assert merged["slot"] == "Body Armour" and merged["title"] == "Gaps to close: Cold resistance 12%"
    assert merged["detail"] == ("3 slots can roll it: Body Armour, Boots and Belt. Your Body Armour adds the least "
                                "now, so Fix gaps starts there.")
    assert merged["action"] == "Fix gaps" and merged["shared"] == ["Body Armour", "Boots", "Belt"]
    assert [(r["slot"], r["detail"]) for r in grouped["nothing"]] == [
        ("Boots", "Can also close Cold resistance 12%."), ("Belt", "Can also close Cold resistance 12%.")]


def test_map_orders_stand_outs_and_never_says_worse_than_empty() -> None:
    rows = [
        {"slot": "Belt", "label": "Belt", "item_name": "b", "kind": NOTHING, "title": "", "gap_total": 0},
        {"slot": "Ring 1", "label": "Ring 1", "item_name": "r", "kind": STAND_OUT_GAPS, "title": "Ring 1 can close gaps",
         "gap_total": 5},
        {"slot": "Ring 2", "label": "Ring 2", "item_name": "Andvarius", "kind": STAND_OUT_COST,
         "title": "Andvarius costs you resistances and EHP", "gap_total": 0},
        {"slot": "Amulet", "label": "Amulet", "item_name": "a", "kind": STAND_OUT_GAPS, "title": "Amulet can close gaps",
         "gap_total": 20},
    ]
    grouped = slot_map(rows)
    assert [row["slot"] for row in grouped["first"]] == ["Ring 2", "Amulet", "Ring 1"]  # no gap_key: not merged
    assert [row["slot"] for row in grouped["nothing"]] == ["Belt"]
    line = summary_line(rows)
    assert line == "3 slots worth a search. Ring 2 first: Andvarius costs you resistances and EHP."
    assert "empty slot" not in line.lower() and "worse" not in line.lower()
    depends = [{"slot": "Ring 2", "label": "Ring 2", "item_name": "Andvarius", "kind": STAND_OUT_DEPENDS, "title": "x"}]
    assert summary_line(depends) == "No slot stands out for a search. Your build depends on Andvarius in Ring 2."


def test_slot_check_runs_one_slot_at_a_time_and_stops_and_resumes() -> None:
    run = SlotCheckRun("slots")
    slots = [{"slot": name, "label": name} for name in ("Ring 1", "Ring 2", "Belt")]
    run.start(slots, generation=1)
    assert run.next_slot()["slot"] == "Ring 1"
    run.record("Ring 1", {"slot": "Ring 1", "label": "Ring 1", "kind": NOTHING})
    assert run.next_slot()["slot"] == "Ring 2"
    run.stop()
    data = run.to_dict()
    assert data["status"] == "STOPPED" and data["checked"] == 1 and data["pending_labels"] == ["Ring 2", "Belt"]
    assert map_status_text(data) == ("Stopped after 1 of 3 slots.", "Resume")
    run.resume()
    run.fail(run.next_slot()["slot"], "Couldn't check this slot.")
    run.record(run.next_slot()["slot"], {"slot": "Belt", "label": "Belt", "kind": NOTHING})
    assert run.next_slot() is None
    data = run.to_dict()
    assert data["status"] == "DONE" and data["failed"][0]["slot"] == "Ring 2" and data["summary"]
    run.abort("POB_NOT_CONNECTED")
    assert map_status_text(run.to_dict())[0] == "Path of Building is not connected."


def test_jewel_caption_says_how_long_before_asking() -> None:
    assert jewel_caption(5) == ("Checked only when you ask. Each jewel takes about 4 s, so about 20 s for all 5. "
                                "Items you check with Shift + C in the meantime go first.")
    assert "the jewel" in jewel_caption(1)


def test_empty_results_tell_the_player_what_to_do() -> None:
    text = session_empty_text({"watching": True, "slot_label": "Ring 1", "current_item": "Snakepit"})
    assert text == ("Opened on the trade site. Click Copy Item on any listing; ExileLens checks it against Snakepit "
                    "and lists it here.")


# --------------------------------------------------------------------------- the page


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


class SessionController(FakeController):
    upgrade_session_changed = Signal(object)
    upgrade_slot_map_changed = Signal(object)

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self.sessions = UpgradeSessionManager()
        self.runs = {"slots": SlotCheckRun("slots"), "jewels": SlotCheckRun("jewels")}
        self.started: list[bool] = []
        self.rechecks = 0

    def slot_check_state(self):
        return {name: run.to_dict() for name, run in self.runs.items()}

    def start_slot_check(self, *, jewels=False):
        self.started.append(jewels)
        run = self.runs["jewels" if jewels else "slots"]
        if run.status == "STOPPED":
            run.resume()
        else:
            run.start([{"slot": "Ring 1", "label": "Ring 1", "item_name": "Test Ring", "weapon_set": 1}], generation=1)
        run.next_slot()
        self.upgrade_slot_map_changed.emit(self.slot_check_state())
        return True

    def stop_slot_check(self, *, jewels=False):
        self.runs["jewels" if jewels else "slots"].stop()
        self.upgrade_slot_map_changed.emit(self.slot_check_state())

    def upgrade_session(self):
        return self.sessions.session.to_dict() if self.sessions.session else None

    def start_upgrade_watch(self, **kwargs):
        self.sessions.start(fingerprint="fp1", baseline_generation=1, **kwargs)
        self.upgrade_session_changed.emit(self.upgrade_session())
        return self.upgrade_session()

    def stop_upgrade_watch(self):
        self.sessions.stop()
        self.upgrade_session_changed.emit(self.upgrade_session())

    def recheck_upgrade_session(self):
        self.rechecks += 1
        return 0

    def copied(self, result, text=RING_TEXT):
        row, line = self.sessions.ingest(result, text=text)
        self.upgrade_session_changed.emit(self.upgrade_session())
        return line


def _page(qapp):
    from exilelens.ui.upgrades_page import UpgradesPage

    controller = SessionController()
    navigated: list[str] = []
    page = UpgradesPage(controller, navigate=navigated.append)
    page.resize(900, 800)
    return page, controller


def test_page_starts_the_slot_check_once_and_shows_stand_outs_first(qapp) -> None:
    page, controller = _page(qapp)
    page.on_page_shown()
    assert controller.started == [False]
    assert "checking Ring 1" in page.map_status()
    page.on_page_shown()
    assert controller.started == [False]  # running: never started twice
    run = controller.runs["slots"]
    run.record("Ring 1", {"slot": "Ring 1", "label": "Ring 1", "item_name": "Test Ring", "weapon_set": 1,
                          "kind": STAND_OUT_GAPS, "title": "Ring 1 can close gaps",
                          "detail": "A new ring here can close Cold 12%.", "action": "Fix gaps", "mode": "FIX_MY_BUILD",
                          "gap_total": 12})
    run.next_slot()
    controller.upgrade_slot_map_changed.emit(controller.slot_check_state())
    first = page.slot_rows()[0]
    assert first.label.text() == "Ring 1 can close gaps" and first.search_button.text() == "Fix gaps"
    first.search_button.click()
    assert page.view() == "SLOT" and page.mode() == "FIX_MY_BUILD"
    assert controller.submitted[-1] == ("Ring 1", "FIX_MY_BUILD", 1)


def test_jewels_are_checked_only_when_asked(qapp) -> None:
    page, controller = _page(qapp)
    page.on_page_shown()
    assert controller.started == [False]
    page._toggle_jewels()
    assert controller.started == [False, True]
    page._toggle_jewels()
    assert controller.runs["jewels"].status == "STOPPED" and page._jewel_toggle.text() == "Resume"


def test_opening_the_search_starts_watching_and_lists_copied_items(qapp, monkeypatch) -> None:
    from exilelens.ui import upgrades_page

    opened: list[str] = []
    monkeypatch.setattr(upgrades_page.QDesktopServices, "openUrl", lambda url: opened.append(url.toString()))
    page, controller = _page(qapp)
    ring = next(row for row in page.slot_rows() if row.slot_data["slot"] == "Ring 1")
    ring.search_button.click()
    controller.finish()
    assert page.state() == "READY" and page.session() is None
    page.open_on_trade_site()
    assert opened and controller.sessions.active is not None
    session = page.session()
    assert session["watching"] and page._stop_watch.isVisibleTo(page)
    assert "Click Copy Item" in page._session_empty.text()
    line = controller.copied(_result("a", "MINOR_UPGRADE", 2.0, 1.0))
    assert line == "Added to Ring 1 results · first upgrade so far"
    controller.copied(_result("b", "SIDEGRADE", 0.0, 0.0, name="Plain Band"))
    rows = page.result_rows()
    assert [row.label.text() for row in rows] == ["Grim Band · Minor Upgrade", "Plain Band · Sidegrade"]
    controller.copied(_result("m", "MINOR_UPGRADE", 1.0, 0.0, name="Measured Band", damage=(1000.0, 1010.0),
                              ehp=(10_000.0, 10_000.0)))
    assert page.result_rows()[0].label.text() == "Measured Band · Minor Upgrade · PoB +0.7%"
    controller.sessions.session.rows.pop("m")
    controller.upgrade_session_changed.emit(controller.upgrade_session())
    rows = page.result_rows()
    assert "Offense +2% · Defense +1%" in rows[0].helper.text()
    assert not page._session_empty.isVisibleTo(page)
    controller.copied(_result("h", "MINOR_UPGRADE", 1.0, 1.0, slot="Helmet"), text=HELMET_TEXT)
    assert "doesn't fit Ring 1" in page._session_info._text.text()
    page.stop_watching()
    assert controller.sessions.active is None and not page._stop_watch.isVisibleTo(page)
    assert len(page.result_rows()) == 2  # past results stay


def test_stale_results_offer_check_again(qapp, monkeypatch) -> None:
    from exilelens.ui import upgrades_page

    monkeypatch.setattr(upgrades_page.QDesktopServices, "openUrl", lambda url: None)
    page, controller = _page(qapp)
    next(row for row in page.slot_rows() if row.slot_data["slot"] == "Ring 1").search_button.click()
    controller.finish()
    page.copy_link()
    controller.copied(_result("a", "MINOR_UPGRADE", 2.0, 1.0))
    controller.sessions.build_changed("fp2", current_item="Other Ring")
    controller.upgrade_session_changed.emit(controller.upgrade_session())
    assert page._session_notice.isVisibleTo(page) and "Watching for copied items stopped." in page._session_notice._text.text()
    page._session_notice_button.click()
    assert controller.rechecks == 1


def test_open_results_from_the_overlay_opens_the_searched_slot(qapp) -> None:
    page, controller = _page(qapp)
    controller.sessions.start(slot="Ring 1", slot_label="Ring 1", mode="BETTER_FOR_BUILD", mode_label="Stronger build",
                              current_item="Test Ring", fingerprint="fp1", baseline_generation=1)
    page.open_active_search()
    assert page.view() == "SLOT" and controller.submitted[-1][0] == "Ring 1" and page.session() is not None


# --------------------------------------------------------------------------- the overlay line


def test_overlay_panel_shows_the_search_line_with_open_results(qapp) -> None:
    from exilelens.ui.overlay_presentation import ItemOverlayPanel

    panel = ItemOverlayPanel()
    clicks: list[bool] = []
    panel.search_results_clicked.connect(lambda: clicks.append(True))
    panel.set_search_line({"text": "Added to Ring 1 results · best offense so far", "slot": "Ring 1"})
    assert panel.search_line_text == "Added to Ring 1 results · best offense so far"
    panel._search_line_open.click()
    assert clicks == [True]
    panel.set_search_line(None)
    assert panel.search_line_text == ""
