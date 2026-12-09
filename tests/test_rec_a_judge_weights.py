"""Recommendation layer A: Stronger build search weighs mods the way Item Check judges them (pure, no engine)."""

from __future__ import annotations

import copy

import pytest

from exilelens.items.value_profiles import ValueProfile
from exilelens.upgrade.judge_weights import (
    MINOR_UPGRADE_POINTS,
    SUM_SCALE,
    axis_gains,
    equipped_points,
    judge_minimum,
    judge_points,
    judge_weights,
)
from exilelens.upgrade.search_intent import build_intent, compile_trade_query, weighted_sum
from exilelens.upgrade.service import compose_search
from exilelens.upgrade.trade_weights import parse_trade_weights

pytestmark = pytest.mark.itemcheck

BLANK = {"TotalDPS": 1000.0, "TotalEHP": 5000.0, "PhysicalMaximumHitTaken": 2000.0, "FireMaximumHitTaken": 3000.0,
         "FireResist": 60.0, "ColdResist": 75.0, "LightningResist": 75.0, "ChaosResist": 0.0,
         "EffectiveMovementSpeedMod": 1.0}


def _axes(**delta):
    axes = dict(BLANK)
    for key, value in delta.items():
        axes[key] = axes.get(key, 0.0) + value
    return axes


def _mod(trade_id, line, value, **delta):
    return {"trade_id": trade_id, "line": line, "value": value, "group": "Explicit", "axes": _axes(**delta)}


def _generator(base_delta=None, per_mod=None):
    payload = {
        "slot": "Ring 1", "pob_slot": "Ring 1", "physical_slot": "Ring 1",
        "current_item": {"name": "Test Ring", "base": "Sapphire Ring", "rarity": "RARE"},
        "item_category": "Ring", "item_category_query": "accessory.ring",
        "stat_weights": [{"stat": "TotalDPS", "weight": 1.0}, {"stat": "TotalEHP", "weight": 0.5}],
        "weights": [{"trade_id": "explicit.dmg", "text": "#% increased Damage", "weight": 2.0},
                    {"trade_id": "explicit.life", "text": "# to maximum Life", "weight": 0.3}],
        "equipped_score": 40.0,
        "query": {"query": {"stats": [{"type": "weight", "value": {"min": 20.0}, "filters": [
            {"id": "explicit.dmg", "value": {"weight": 2.0}}, {"id": "explicit.life", "value": {"weight": 0.3}}]}]}},
        "axes": {
            "base": _axes(**(base_delta or {})),
            "blank_item": dict(BLANK),
            "per_mod": per_mod if per_mod is not None else [
                _mod("explicit.dmg", "10% increased Damage", 10, TotalDPS=100.0),
                _mod("explicit.life", "+80 to maximum Life", 80, TotalEHP=400.0, PhysicalMaximumHitTaken=160.0),
                _mod("explicit.ms", "10% increased Movement Speed", 10, EffectiveMovementSpeedMod=0.10),
                _mod("explicit.light", "+30% to Lightning Resistance", 30),  # capped already: no response
            ],
        },
        "diagnostics": {"restore": {"ok": True}},
    }
    gen = parse_trade_weights(payload)
    gen["damage_stat"] = {"stat": "TotalDPS"}
    return gen


def test_balanced_item_beats_bigger_single_axis_like_item_check() -> None:
    # The owner's example: +15% damage alone vs +8% damage and +8% EHP. PoB's 1.0/0.5 sum prefers the first (15 > 12);
    # Item Check prefers the second, and so must the search.
    only_damage = judge_points({"primary_offense": 15.0}, ValueProfile.BALANCED, saturate=True)
    balanced = judge_points({"primary_offense": 8.0, "ehp": 8.0}, ValueProfile.BALANCED, saturate=True)
    assert balanced > only_damage
    assert 1.0 * 15 + 0.5 * 0 > 1.0 * 8 + 0.5 * 8  # the old ranking, for contrast


def test_judge_points_match_value_profile_formula() -> None:
    # 50 * 1.35 * 0.35 * (6 / 12) for BALANCED damage
    assert judge_points({"primary_offense": 6.0}, ValueProfile.BALANCED, saturate=True) == pytest.approx(11.8125)
    # saturation: the judge gives nothing past the axis scale
    assert judge_points({"ehp": 40.0}, ValueProfile.BALANCED, saturate=True) == pytest.approx(
        judge_points({"ehp": 10.0}, ValueProfile.BALANCED, saturate=True))


def test_axis_gains_read_max_hit_movement_and_chaos() -> None:
    gains = axis_gains(BLANK, _axes(PhysicalMaximumHitTaken=200.0, EffectiveMovementSpeedMod=0.05, ChaosResist=12.0),
                       BLANK, damage_axis="TotalDPS")
    assert gains["max_hit"] == pytest.approx(10.0)  # worst max hit 2000 -> 2200
    assert gains["movement"] == pytest.approx(5.0)
    assert gains["chaos_res"] == pytest.approx(12.0)
    assert gains["primary_offense"] == 0.0


def test_judge_weights_count_max_hit_and_movement_and_drop_dead_mods() -> None:
    rows = judge_weights(_generator(), damage_axis="TotalDPS", profile="BALANCED")
    ids = [row["trade_id"] for row in rows]
    assert "explicit.light" not in ids  # no measured response, no weight
    assert "explicit.ms" in ids  # PoB's damage/EHP weights never see movement
    life = next(row for row in rows if row["trade_id"] == "explicit.life")
    assert set(life["gains"]) >= {"ehp", "max_hit"}
    assert all(row["provenance"] == "ITEM_CHECK_VALUE_PROFILE" for row in rows)
    assert rows == sorted(rows, key=lambda row: -row["points"])
    for row in rows:
        assert row["weight"] == pytest.approx(SUM_SCALE * row["points"] / row["roll"], rel=1e-2)


def test_profile_changes_the_order() -> None:
    gen = _generator()
    bossing = [row["trade_id"] for row in judge_weights(gen, damage_axis="TotalDPS", profile="DEFENSIVE")]
    mapping = [row["trade_id"] for row in judge_weights(gen, damage_axis="TotalDPS", profile="MAPPING")]
    assert bossing != mapping or len(bossing) < 2


def test_minimum_is_equipped_points_plus_minor_upgrade() -> None:
    gen = _generator(base_delta={"TotalDPS": 60.0, "TotalEHP": 250.0})
    current = equipped_points(gen, damage_axis="TotalDPS", profile="BALANCED")
    assert current is not None and current > 0
    value, detail = judge_minimum(gen, damage_axis="TotalDPS", profile="BALANCED")
    assert value == pytest.approx(round(SUM_SCALE * (current + MINOR_UPGRADE_POINTS), 1))
    assert detail["source"] == "ITEM_CHECK_MINOR_UPGRADE"
    larger, _ = judge_minimum(gen, damage_axis="TotalDPS", profile="BALANCED", margin_pct=10)
    assert larger > value
    off, off_detail = judge_minimum(gen, damage_axis="TotalDPS", profile="BALANCED", beat_current=False)
    assert off is None and off_detail["source"] == "NO_MINIMUM"


def test_minimum_never_drops_to_zero_for_a_weak_item() -> None:
    gen = _generator(base_delta={"TotalDPS": -50.0})
    value, _ = judge_minimum(gen, damage_axis="TotalDPS", profile="BALANCED")
    assert value == pytest.approx(SUM_SCALE * MINOR_UPGRADE_POINTS / 2)


def test_build_intent_uses_aligned_weights_only_with_a_profile() -> None:
    gen = _generator(base_delta={"TotalDPS": 60.0})
    common = dict(mode="BETTER_FOR_BUILD", build={}, primary={"pob_field": "TotalDPS"}, generator=gen)
    plain = build_intent(**common)
    assert plain["retrieval"]["source"] == "POB_TRADE_QUERY_GENERATOR"
    aligned = build_intent(**common, judge_profile="BALANCED")
    assert aligned["retrieval"]["source"] == "ITEM_CHECK_ALIGNED"
    assert aligned["retrieval"]["minimum"]["source"] == "ITEM_CHECK_MINOR_UPGRADE"
    body = compile_trade_query(aligned, gen.get("query"))
    filters = body["query"]["stats"][0]["filters"]
    assert {f["id"] for f in filters} == {w["trade_id"] for w in aligned["retrieval"]["weights"]}
    # The trade Sum of one tested mod at its tested roll equals its judge points x SUM_SCALE.
    damage = next(w for w in aligned["retrieval"]["weights"] if w["trade_id"] == "explicit.dmg")
    assert weighted_sum(body, {"explicit.dmg": 10}) == pytest.approx(SUM_SCALE * damage["points"], rel=1e-3)


def test_build_intent_falls_back_without_per_mod_measurements() -> None:
    gen = _generator(per_mod=[])
    intent = build_intent(mode="BETTER_FOR_BUILD", build={}, primary={}, generator=gen, judge_profile="BALANCED")
    assert intent["retrieval"]["source"] == "POB_TRADE_QUERY_GENERATOR"
    assert any("PoB's own weights" in note for note in intent["notes"])


def test_fix_gaps_mode_is_unchanged_by_the_profile() -> None:
    gen = _generator()
    a = build_intent(mode="FIX_MY_BUILD", build={}, primary={}, generator=copy.deepcopy(gen))
    b = build_intent(mode="FIX_MY_BUILD", build={}, primary={}, generator=copy.deepcopy(gen), judge_profile="BOSSING")
    assert a["retrieval"] == b["retrieval"]


def test_compose_search_orders_rows_by_judge_points() -> None:
    gen = _generator(base_delta={"TotalDPS": 60.0})
    composed = compose_search(gen, mode="BETTER_FOR_BUILD", build={}, primary={"pob_field": "TotalDPS"},
                              league="Standard", judge_profile="BALANCED")
    rows = composed["view"]["weights"]
    assert rows and rows[0]["trade_id"] == composed["intent"]["retrieval"]["weights"][0]["trade_id"]
    assert composed["view"]["minimum_source"] == "ITEM_CHECK_MINOR_UPGRADE"
