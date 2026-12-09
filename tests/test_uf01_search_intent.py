"""UF-01: Upgrade Search Intent v2, its compiler and the official trade link (pure, no engine, no network)."""

from __future__ import annotations

import copy

import pytest

from exilelens.upgrade.search_intent import (
    MAX_FILTERS,
    MODE_LABELS,
    MODES,
    better_minimum,
    build_intent,
    compile_trade_query,
    deficit_weights,
    fix_targets,
    pob_damage_stat,
    preserve_floors,
    stat_weights_for_mode,
    weighted_sum,
)
from exilelens.upgrade.trade_link import (
    DEFAULT_FORM,
    FORM_KEEPS_SORT,
    decode_search_query,
    decode_search_url,
    official_search_url,
    sort_hint_needed,
)
from exilelens.upgrade.trade_weights import parse_trade_weights
from exilelens.upgrade.view import minimum_text

pytestmark = pytest.mark.itemcheck

BLANK = {"TotalDPS": 1000.0, "TotalEHP": 5000.0, "FireResist": 60.0, "ColdResist": 75.0, "LightningResist": 40.0,
         "ChaosResist": 0.0, "Str": 100.0, "ReqStr": 120.0, "SpiritUnreserved": 10.0}
BASE = {**BLANK, "FireResist": 75.0, "Str": 130.0}


def _mod(trade_id, line, value, group="Explicit", **delta):
    axes = dict(BLANK)
    for k, v in delta.items():
        axes[k] = axes.get(k, 0.0) + v
    return {"trade_id": trade_id, "line": line, "value": value, "group": group, "axes": axes}


PAYLOAD = {
    "slot": "Ring 1",
    "pob_slot": "Ring 1",
    "physical_slot": "Ring 1",
    "current_item": {"name": "Test Ring", "base": "Sapphire Ring", "rarity": "RARE"},
    "item_category": "Ring",
    "item_category_query": "accessory.ring",
    "stat_weights": [{"stat": "TotalDPS", "weight": 1.0}, {"stat": "TotalEHP", "weight": 0.5}],
    "weights": [
        {"trade_id": "explicit.stat_dmg", "text": "#% increased Damage", "weight": 2.0, "mean_stat_diff": 40.0},
        {"trade_id": "explicit.stat_life", "text": "# to maximum Life", "weight": 0.3, "mean_stat_diff": 20.0},
    ],
    "equipped_score": 50.0,
    "query": {
        "query": {
            "filters": {"type_filters": {"filters": {"category": {"option": "accessory.ring"}, "rarity": {"option": "nonunique"}}},
                        "misc_filters": {"disabled": False, "filters": {"mirrored": False}}},
            "status": {"option": "available"},
            "stats": [{"type": "weight", "value": {"min": 25.0}, "filters": [
                {"id": "explicit.stat_dmg", "value": {"weight": 2.0}},
                {"id": "explicit.stat_life", "value": {"weight": 0.3}},
            ]}],
        },
        "sort": {"statgroup.0": "desc"},
        "engine": "new",
    },
    "axes": {
        "base": BASE,
        "blank_item": BLANK,
        "per_mod": [
            _mod("explicit.stat_dmg", "20% increased Damage", 20, TotalDPS=200.0),
            _mod("explicit.stat_life", "+60 to maximum Life", 60, TotalEHP=300.0),
            _mod("explicit.stat_fire", "+30% to Fire Resistance", 30, FireResist=15.0),  # caps at 75
            _mod("explicit.stat_light", "+30% to Lightning Resistance", 30, LightningResist=30.0),
            _mod("explicit.stat_str", "+20 to Strength", 20, Str=20.0),
            _mod("explicit.stat_chaos", "+20% to Chaos Resistance", 20),  # pinned: no response
        ],
    },
    "diagnostics": {"calc_calls": 7, "mods_tested": 6, "query_seconds": 0.1, "restore": {"ok": True}},
}
GEN = parse_trade_weights(PAYLOAD)

PRIORITIES = {"fix_first": [
    {"kind": "RESISTANCE_CAP", "title": "Lightning Resistance", "detail": "+35% reaches cap", "severity": "critical"},
    {"kind": "RESISTANCE_CAP", "title": "Chaos Resistance", "detail": "+75% reaches cap", "severity": "critical"},
    {"kind": "RESOURCE", "title": "Mana pool", "detail": "x", "severity": "critical"},
]}


# --------------------------------------------------------------------------- promoted from the sandbox PoC


def test_damage_stat_follows_exilelens_primary_metric() -> None:
    assert pob_damage_stat("TotalDPS", "PLAYER")["stat"] == "TotalDPS"
    assert pob_damage_stat("Minion.CombinedDPS", "MINION")["stat"] == "MinionCombinedDPS"
    assert pob_damage_stat("PoisonDPS", "PLAYER")["stat"] == "PoisonDPS"
    fallback = pob_damage_stat("FullDotDPS", "PLAYER")
    assert fallback["stat"] == "CombinedDPS" and fallback["fallback"] is True


def test_preserve_floors_are_measured_from_blank_slot() -> None:
    floors = {f["id"]: f for f in preserve_floors(GEN)}
    assert floors["PRESERVE_FIRE_RES"]["min"] == 15
    assert floors["PRESERVE_FIRE_RES"]["trade_filter"]["id"] == "pseudo.pseudo_total_fire_resistance"
    assert floors["PRESERVE_STR"]["min"] == 20  # ReqStr 120 - Str 100 with the slot emptied
    assert "PRESERVE_COLD_RES" not in floors  # the slot contributes nothing to cold
    assert all(f["evidence"] == "MEASURED_BLANK_SLOT" for f in floors.values())


def test_fix_targets_drop_unmovable_axes_and_non_gear_rows() -> None:
    targets, notes = fix_targets(PRIORITIES, GEN)
    assert [t["axis"] for t in targets] == ["LightningResist"]
    assert any("ChaosResist" in n for n in notes)
    assert any("RESOURCE" in n for n in notes)


def test_fix_deficit_is_measured_with_the_slot_emptied() -> None:
    gen = copy.deepcopy(GEN)
    # The current item causes the lightning deficit (a negative-resistance ring): the blank slot is capped.
    gen["axes"]["blank_item"]["MissingLightningResist"] = 0.0
    targets, notes = fix_targets({"fix_first": [PRIORITIES["fix_first"][0]]}, gen)
    assert targets == []
    assert any("emptying this slot already closes" in n for n in notes)
    # The current item covers part of it: the replacement must close the larger blank-slot deficit.
    gen["axes"]["blank_item"]["MissingLightningResist"] = 50.0
    targets, _ = fix_targets({"fix_first": [PRIORITIES["fix_first"][0]]}, gen)
    assert targets[0]["deficit"] == 50.0 and targets[0]["deficit_source"] == "MEASURED_BLANK_SLOT"


def test_deficit_weights_clip_to_open_deficit() -> None:
    rows = deficit_weights(GEN, [{"axis": "LightningResist", "deficit": 25.0}])
    assert [r["trade_id"] for r in rows] == ["explicit.stat_light"]
    assert rows[0]["weight"] == pytest.approx(25.0 / 30.0)


def test_better_intent_keeps_pob_weights_and_adds_floors_without_global_score() -> None:
    intent = build_intent(mode="BETTER_FOR_BUILD", build={"build_name": "t"}, primary={"pob_field": "TotalDPS"}, generator=GEN)
    assert intent["status"] == "READY"
    assert intent["mode_label"] == "Stronger build"
    assert intent["objective"]["global_score"] is None
    assert intent["objective"]["final_judge"] == "ITEM_CHECK_EVALUATE_ITEM"
    assert [w["trade_id"] for w in intent["retrieval"]["weights"]] == ["explicit.stat_dmg", "explicit.stat_life"]
    assert intent["slot"]["current_base"] == "Sapphire Ring"
    assert intent["network"] is False


def test_fix_intent_without_movable_deficit_reports_nothing_to_fix() -> None:
    intent = build_intent(mode="FIX_MY_BUILD", build={}, primary={}, generator=GEN,
                          priorities={"fix_first": [PRIORITIES["fix_first"][1]]})
    assert intent["status"] == "NOTHING_TO_FIX"
    assert intent["mode_label"] == "Fix gaps"
    assert intent["retrieval"]["weights"] == []


def test_compiler_adds_and_group_and_preserves_existing_filters() -> None:
    gen = copy.deepcopy(GEN)
    gen["query"]["query"]["filters"]["trade_filters"] = {"filters": {"account": {"input": "keep-me"}}}
    intent = build_intent(mode="BETTER_FOR_BUILD", build={}, primary={}, generator=gen)
    body = compile_trade_query(intent, gen["query"])
    q = body["query"]
    assert q["filters"]["trade_filters"]["filters"] == {"account": {"input": "keep-me"}}  # kept, nothing added
    assert q["stats"][0]["type"] == "weight"
    and_ids = {f["id"] for f in q["stats"][1]["filters"]}
    # The resistance floor stays a hard filter: Item Check caps every item that loses a resistance cap at a downgrade
    # (real build check 2026-12-06: 8 of 8 synthetic gloves without the floor were MINOR_DOWNGRADE).
    assert and_ids == {"pseudo.pseudo_total_fire_resistance", "pseudo.pseudo_total_strength"}
    assert body["sort"] == {"statgroup.0": "desc"}
    assert "engine" not in body
    assert gen["query"]["query"]["stats"][0]["value"]["min"] == 25.0  # input not mutated


def test_filter_budget_truncates_weights() -> None:
    gen = copy.deepcopy(GEN)
    gen["query"]["query"]["stats"][0]["filters"] = [{"id": f"explicit.stat_{i}", "value": {"weight": 1.0}} for i in range(60)]
    intent = build_intent(mode="BETTER_FOR_BUILD", build={}, primary={}, generator=gen)
    body = compile_trade_query(intent, gen["query"])
    total = sum(len(g["filters"]) for g in body["query"]["stats"])
    assert total + 3 <= MAX_FILTERS
    assert any("truncated" in n for n in intent["notes"])


def test_level_requirement_filter_counts_against_the_filter_budget() -> None:
    gen = copy.deepcopy(GEN)
    gen["query"]["query"]["stats"][0]["filters"] = [{"id": f"explicit.stat_{i}", "value": {"weight": 1.0}} for i in range(60)]
    gen["query"]["query"].setdefault("filters", {})["req_filters"] = {"disabled": False, "filters": {"lvl": {"max": 16}}}
    intent = build_intent(mode="BETTER_FOR_BUILD", build={}, primary={}, generator=gen)
    body = compile_trade_query(intent, gen["query"])
    total = sum(len(g["filters"]) for g in body["query"]["stats"])
    assert total + 3 + 1 <= MAX_FILTERS
    assert body["query"]["filters"]["req_filters"]["filters"]["lvl"]["max"] == 16  # PoB's level filter is kept


def test_official_links_roundtrip_and_never_contain_hints() -> None:
    intent = build_intent(mode="BETTER_FOR_BUILD", build={}, primary={}, generator=GEN)
    body = compile_trade_query(intent, GEN["query"])
    gz = official_search_url("Fate of the Vaal", body, form="gzip")
    assert gz.startswith("https://www.pathofexile.com/trade2/search/poe2/Fate%20of%20the%20Vaal/")
    assert decode_search_url(gz) == body["query"]
    assert gz == official_search_url("Fate of the Vaal", body, form="gzip")  # deterministic
    q = official_search_url("Standard", body, form="q")
    assert "?q=%7B" in q  # JSON, not a human hint
    assert decode_search_url(q) == {"query": body["query"], "sort": body["sort"]}


def test_weighted_sum_is_linear_in_listed_mods_only() -> None:
    intent = build_intent(mode="BETTER_FOR_BUILD", build={}, primary={}, generator=GEN, beat_current=False)
    body = compile_trade_query(intent, GEN["query"])
    assert weighted_sum(body, {"explicit.stat_dmg": 10, "explicit.stat_life": 100, "explicit.stat_other": 99}) == pytest.approx(50.0)


def test_unknown_mode_and_status_rejected() -> None:
    with pytest.raises(ValueError):
        build_intent(mode="GLOBAL_SCORE", build={}, primary={}, generator=GEN)
    with pytest.raises(ValueError):
        build_intent(mode="BETTER_FOR_BUILD", build={}, primary={}, generator=GEN, status="instant")


# --------------------------------------------------------------------------- owner decisions


def test_only_the_two_owner_named_modes_exist() -> None:
    assert MODES == ("BETTER_FOR_BUILD", "FIX_MY_BUILD")
    assert MODE_LABELS == {"BETTER_FOR_BUILD": "Stronger build", "FIX_MY_BUILD": "Fix gaps"}
    with pytest.raises(ValueError):
        build_intent(mode="BEST_VALUE", build={}, primary={}, generator=GEN)
    with pytest.raises(ValueError):
        stat_weights_for_mode("BEST_VALUE", "TotalDPS")


def test_stricter_minimum_is_on_by_default_and_equals_the_equipped_score() -> None:
    on = build_intent(mode="BETTER_FOR_BUILD", build={}, primary={}, generator=GEN)
    assert on["retrieval"]["min_weighted_sum"] == 50.0
    assert on["retrieval"]["minimum"]["source"] == "EQUIPPED_ITEM_SCORE"
    assert compile_trade_query(on, GEN["query"])["query"]["stats"][0]["value"] == {"min": 50.0}

    off = build_intent(mode="BETTER_FOR_BUILD", build={}, primary={}, generator=GEN, beat_current=False)
    assert off["retrieval"]["min_weighted_sum"] == 25.0  # PoB's own default: half the equipped score
    assert off["retrieval"]["minimum"]["source"] == "POB_DEFAULT"


def test_stricter_minimum_falls_back_when_the_equipped_score_is_not_positive() -> None:
    gen = copy.deepcopy(GEN)
    gen["equipped_score"] = 0.0
    value, detail, notes = better_minimum(gen, beat_current=True)
    assert value == 25.0 and detail["source"] == "POB_DEFAULT"
    assert notes


def test_better_by_a_margin_adds_ten_points_per_percent() -> None:
    """PoB's weights are 1000 x the weighted output ratio, so +5% is 50 points above the current item's score."""
    intent = build_intent(mode="BETTER_FOR_BUILD", build={}, primary={}, generator=GEN, margin_pct=5)
    minimum = intent["retrieval"]["minimum"]
    assert intent["retrieval"]["min_weighted_sum"] == 100.0  # 50 + 5 x 10
    assert minimum["source"] == "EQUIPPED_ITEM_SCORE_PLUS_MARGIN" and minimum["margin_pct"] == 5.0
    assert minimum_text({"minimum": 100.0, "minimum_source": minimum["source"], "equipped_score": 50.0,
                         "margin_pct": 5.0}) == (
        "Minimum weighted sum 100: your current item scores 50 in Path of Building, plus 50 for the +5% you asked for (10 points per 1%).")
    # The margin only applies on top of "beat my current item"; switched off, PoB's half-score default stays.
    off = build_intent(mode="BETTER_FOR_BUILD", build={}, primary={}, generator=GEN, beat_current=False, margin_pct=5)
    assert off["retrieval"]["min_weighted_sum"] == 25.0 and off["retrieval"]["minimum"]["margin_pct"] == 0.0
    # An item that adds nothing still gets a real bar: the margin alone.
    gen = copy.deepcopy(GEN)
    gen["equipped_score"] = 0.0
    assert better_minimum(gen, beat_current=True, margin_pct=10)[0] == 100.0


def test_fix_gaps_minimum_ignores_the_switch() -> None:
    intent = build_intent(mode="FIX_MY_BUILD", build={}, primary={}, generator=GEN, priorities=PRIORITIES, beat_current=True)
    assert intent["retrieval"]["minimum"]["source"] == "HEURISTIC_DEFICIT_FRACTION"


def test_default_link_form_carries_the_sort_and_still_asks_for_the_sum_sort() -> None:
    assert DEFAULT_FORM == "q"  # carries {"query", "sort"}; M1 showed gzip drops the sort
    assert FORM_KEEPS_SORT["gzip"] is False
    assert sort_hint_needed() is True  # until hand check M1b confirms the site keeps the sort
    intent = build_intent(mode="BETTER_FOR_BUILD", build={}, primary={}, generator=GEN)
    body = compile_trade_query(intent, GEN["query"])
    assert decode_search_url(official_search_url("Standard", body))["sort"] == {"statgroup.0": "desc"}
    assert decode_search_query(official_search_url("Standard", body)) == body["query"]


def test_sorted_gzip_form_carries_query_and_sort() -> None:
    intent = build_intent(mode="BETTER_FOR_BUILD", build={}, primary={}, generator=GEN)
    body = compile_trade_query(intent, GEN["query"])
    link = official_search_url("Standard", body, form="gzip_sorted")
    assert decode_search_url(link) == {"query": body["query"], "sort": {"statgroup.0": "desc"}}
    with pytest.raises(ValueError):
        official_search_url("Standard", body, form="post")
