"""Analyze Build charts: the pure chart model and the charts on the Analyze Build page."""

from __future__ import annotations

import math
import os
import sys

if sys.platform != "win32":
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication

from exilelens.analysis.chart_model import (
    GIVES,
    NOT_MEASURED,
    NOTHING,
    chart_inputs,
    damage_model,
    defence_model,
    item_detail,
    items_model,
    passives_model,
    responses_model,
)
from exilelens.analysis.view import all_slot_rows
from tests.test_r1_analyze_build_ui import Controller, realistic_analysis

pytestmark = pytest.mark.itemcheck


def _leaf(value):
    return {"value": value, "evidence": "OBSERVED"}


def _resist(current, cap=75.0, overcap=0.0, state="CAPPED"):
    return {"current": _leaf(current), "cap": _leaf(cap), "missing": _leaf(max(0.0, cap - current)),
            "overcap": _leaf(overcap), "state": _leaf(state)}


def _contribution(offense, ehp):
    return {"status": "ok", "method": "strip_explicits", "offense_percent": offense, "ehp_percent": ehp}


def _item(slot, pob_slot, name, base, offense, ehp):
    return {"product_slot": slot, "pob_slot": pob_slot, "current_item": {"name": name, "base_name": base},
            "analysis_limited": False, "probes": [], "search_intent": {"slot": slot},
            "contribution": _contribution(offense, ehp), "opportunity": {"band": "LOW", "score": 10, "drivers": []}}


def chart_analysis() -> dict:
    """`realistic_analysis` with what the charts read: defences, chart inputs and measured item contributions."""
    result = realistic_analysis()
    fingerprint = result["build_fingerprint"]
    fingerprint["defense"] = {
        "life": {"value": _leaf(3850.0)}, "energy_shield": {"value": _leaf(1240.0)},
        "armour": _leaf(2100.0), "evasion": _leaf(6400.0), "block_chance": _leaf(0.0),
        "resistances": {"fire": _resist(75.0, overcap=12.0, state="OVER_CAPPED"), "cold": _resist(75.0),
                        "lightning": _resist(58.0, state="BELOW_CAP"), "chaos": _resist(34.0, state="BELOW_CAP")},
    }
    result["chart_inputs"] = {
        "max_hit": {"Physical": 4210.0, "Fire": 6900.0, "Cold": 6900.0, "Lightning": 5300.0, "Chaos": 2350.0},
        "hit_by_type": {"Physical": 600.0, "Cold": 900.0, "Lightning": 9100.0},
        "damage_parts": {"TotalDPS": 182000.0, "TotalDot": 21000.0},
    }
    gloves, belt, weapon = result["slots"]
    gloves["contribution"] = _contribution(-4.1, -2.2)
    belt["contribution"] = _contribution(-0.4, -6.0)
    result["slots"] = [gloves, belt, weapon,
                       _item("HELMET", "Helmet", "Storm Crown", "Feathered Tiara", -1.2, -8.5),
                       _item("BODY_ARMOUR", "Body Armour", "Grim Shell", "Pilgrim Vestments", -0.3, -14.2),
                       _item("AMULET", "Amulet", "Rune Choker", "Lapis Amulet", -9.8, -1.1),
                       _item("RING_1", "Ring 1", "Glyph Loop", "Sapphire Ring", -3.2, -0.9),
                       _item("BOOTS", "Boots", "Ash Stride", "Laced Boots", 0.0, 0.0)]
    result["slots"][5]["probes"] = [
        {"status": "ok", "line": "+1 to Level of all Spell Skills", "offense_percent": 14.6, "ehp_percent": 0.0},
        {"status": "ok", "line": "+30% to Lightning Resistance", "offense_percent": 0.0, "ehp_percent": 6.3},
        {"status": "ok", "line": "+80 to maximum Life", "offense_percent": 0.0, "ehp_percent": 3.1},
        {"status": "ok", "line": "20% increased Cast Speed", "offense_percent": 5.2, "ehp_percent": 0.0},
        {"status": "failed", "line": "Unused probe", "offense_percent": 99.0, "ehp_percent": 0.0},
    ]
    return result


# --------------------------------------------------------------------------------------------- model


def test_chart_inputs_keeps_only_the_finite_values_pob_reported() -> None:
    raw = {"PhysicalMaximumHitTaken": 4000, "ChaosMaximumHitTaken": float("nan"), "LightningHitAverage": 812.5,
           "TotalDPS": 1000, "IgniteDPS": "x", "Life": 100}
    inputs = chart_inputs(raw)
    assert inputs == {"max_hit": {"Physical": 4000.0}, "hit_by_type": {"Lightning": 812.5}, "damage_parts": {"TotalDPS": 1000.0}}


def test_defence_model_reads_resistances_against_cap_and_names_the_weakest_hit() -> None:
    model = defence_model(chart_analysis())
    rows = {row["key"]: row for row in model["resists"]}
    assert [row["label"] for row in model["resists"]] == ["Fire", "Cold", "Lightning", "Chaos"]
    assert rows["fire"]["state"] == "over" and rows["fire"]["text"] == "75% · +12 over cap"
    assert rows["cold"]["text"] == "75% · capped"
    assert rows["lightning"]["state"] == "below" and rows["lightning"]["text"] == "58% · 17 short"
    assert model["resist_summary"] == "Below cap: Lightning (17 short), Chaos (41 short)."
    weakest = [axis for axis in model["max_hit"] if axis["weakest"]]
    assert [axis["key"] for axis in weakest] == ["Chaos"]
    assert max(axis["share"] for axis in model["max_hit"]) == 1.0
    assert model["max_hit_summary"] == "Weakest against chaos hits: 2,350."
    assert model["pool_line"] == "Life 3,850 · Energy Shield 1,240 · Armour 2,100 · Evasion 6,400"


def test_defence_model_without_data_says_so() -> None:
    model = defence_model({})
    assert model["resists"] == [] and model["max_hit"] == []
    assert model["resist_summary"] == "Path of Building reported no resistances."
    assert model["max_hit_summary"] == "Path of Building reported no maximum hit."


def test_items_model_orders_items_like_equipment_and_sizes_them_by_what_their_mods_give() -> None:
    result = chart_analysis()
    model = items_model(result, "damage")
    labels = [seg["label"] for seg in model["segments"]]
    assert labels == ["Weapon 1", "Helmet", "Body Armour", "Gloves", "Boots", "Belt", "Amulet", "Ring 1"]
    by_label = {seg["label"]: seg for seg in model["segments"]}
    assert by_label["Weapon 1"]["state"] == NOT_MEASURED and by_label["Weapon 1"]["word"] == "not measured"
    assert by_label["Boots"]["state"] == NOTHING
    assert by_label["Amulet"]["state"] == GIVES and by_label["Amulet"]["word"] == "Damage +9.8%"
    assert by_label["Amulet"]["weight"] > by_label["Gloves"]["weight"] > by_label["Boots"]["weight"]
    assert model["selected"] == by_label["Amulet"]["slot"]
    assert model["summary"] == "Amulet gives the most damage: Damage +9.8%."
    # Keys are indexes into the page's slot list, whatever the ring order.
    slots = all_slot_rows(result)
    assert slots[int(by_label["Amulet"]["slot"])]["product_slot"] == "AMULET"
    ehp = items_model(result, "ehp")
    assert ehp["summary"] == "Body Armour gives the most EHP: EHP +14.2%."


def test_item_detail_lists_the_slot_stats_strongest_first() -> None:
    result = chart_analysis()
    gloves = item_detail(result, 0)
    assert gloves["label"] == "Gloves" and gloves["item_name"] == "Viper Grasp" and gloves["base"] == "Sectioned Bracers"
    assert gloves["gives_text"] == "Its mods give: Damage +4.1% · EHP +2.2%"
    assert [row["line"] for row in gloves["rows"]] == ["10% Cast Speed", "+50 Life", "+20 Strength", "+20% Chaos Resistance"]
    assert gloves["rows"][0]["share"] == 1.0 and gloves["rows"][0]["text"] == "Damage +4.7%"
    weapon = item_detail(result, 2)
    assert weapon["gives_text"] == "Its mods: couldn't measure (limited analysis)"
    assert weapon["rows"] == [] and weapon["empty"]
    assert item_detail(result, 99) is None
    amulet = item_detail(result, 5)
    assert [row["line"] for row in amulet["rows"]] == ["+1 Spell Skill Level", "+30% Lightning Resistance",
                                                       "20% Cast Speed", "+80 Life"]  # a failed probe is left out
    assert amulet["rows"][1]["text"] == "EHP +6.3%"


def test_responses_model_follows_the_priorities_lanes() -> None:
    model = responses_model(chart_analysis())
    axes = {axis["key"]: axis for axis in model["axes"]}
    assert list(axes) == ["offense", "ehp", "max_hit", "mobility"]
    assert axes["offense"]["rows"][0]["text"] == "+13.6%" and axes["offense"]["rows"][0]["share"] == 1.0
    assert axes["mobility"]["rows"][0]["line"] == "10% Movement Speed"
    assert responses_model({})["empty"]


def test_damage_model_splits_hits_by_type_and_hits_against_damage_over_time() -> None:
    model = damage_model(chart_analysis())
    assert model["available"]
    assert [row["label"] for row in model["types"]] == ["Lightning", "Cold", "Physical"]
    assert math.isclose(sum(row["share"] for row in model["types"]), 1.0)
    assert [row["text"] for row in model["parts"]] == ["90%", "10%"]
    assert model["summary"] == "Hits are mostly lightning (86%)."
    # Small segments carry no label on the bar, so the caption names every part.
    assert model["legend"] == "Hits 90% · Damage over time 10%. By type: Lightning 86% · Cold 8% · Physical 6%."


def test_damage_model_does_not_describe_a_minion_build_with_the_player_skill() -> None:
    result = chart_analysis()
    result["build_fingerprint"]["offense"]["owner"] = "MINION"
    model = damage_model(result)
    assert not model["available"] and "minions" in model["reason"]
    assert damage_model({"build_fingerprint": {"offense": {"owner": "PLAYER"}}})["reason"]


def test_passives_model_keeps_the_tree_tools_order() -> None:
    ranked = [
        {"node_id": 7, "name": "Arcane Surge", "cost": 1, "build_value_delta": 4.0,
         "metrics": {"primary_offense": {"percent_delta": 3.1}, "ehp": {"percent_delta": 0.0}}},
        {"node_id": 9, "name": "Thick Skin", "cost": 2, "build_value_delta": 2.0,
         "metrics": {"ehp": {"percent_delta": 4.4}, "worst_max_hit": {"percent_delta": 3.9}}},
    ]
    model = passives_model(ranked)
    assert [row["line"] for row in model["rows"]] == ["Arcane Surge", "Thick Skin · 2 points"]
    assert model["rows"][0]["text"] == "Damage +3.1%" and model["rows"][1]["text"] == "EHP +4.4% · Max hit +3.9%"
    assert model["rows"][1]["share"] == 0.5
    assert passives_model([])["empty"]


# --------------------------------------------------------------------------------------------- page


def _page():
    from exilelens.ui.analysis_window import AnalysisWindow

    QApplication.instance() or QApplication([])
    controller = Controller()
    page = AnalysisWindow(controller, embedded=True)
    page.resize(900, 1400)
    return page, controller


def test_charts_appear_open_with_the_first_analysis() -> None:
    page, controller = _page()
    page.show()
    assert page._charts_host.isHidden()
    controller.analysis_finished.emit(chart_analysis())
    QApplication.processEvents()
    assert not page._charts_host.isHidden()
    charts = page.charts()
    assert [row["label"] for row in charts.resists.rows()] == ["Fire", "Cold", "Lightning", "Chaos"]
    assert len(charts.max_hit.axes()) == 5
    assert charts.ring.selected() == "5"  # the amulet gives the most damage
    assert charts.detail_heading.text() == "Amulet · Rune Choker · Lapis Amulet"
    assert [title for title, _rows in charts.composition.bars()] == ["Hits and damage over time", "Hits by damage type"]
    assert charts.responses.rows()[0]["text"] == "+13.6%"
    # Painting every chart at the page's size raises nothing.
    assert not page.grab().isNull()
    page.close()


def test_item_ring_and_slot_list_follow_each_other() -> None:
    page, controller = _page()
    controller.analysis_finished.emit(chart_analysis())
    charts = page.charts()
    charts.ring.set_selected("1")  # Belt, as a click would
    assert page._rows[page._list.currentRow()] == 1
    assert charts.detail_heading.text().startswith("Belt")
    row_of_gloves = page._rows.index(0)
    page._list.setCurrentRow(row_of_gloves)
    assert charts.ring.selected() == "0" and charts.detail_heading.text().startswith("Gloves")
    page._list.setCurrentRow(0)  # the Overview row is not an item: the ring keeps its pick
    assert charts.ring.selected() == "0"


def test_metric_switch_resizes_the_ring_and_keeps_the_pick() -> None:
    page, controller = _page()
    controller.analysis_finished.emit(chart_analysis())
    charts = page.charts()
    charts.ring.set_selected("4")  # body armour
    charts._set_metric("ehp")
    assert charts.ring.selected() == "4"
    body = next(seg for seg in charts.ring.segments() if seg["slot"] == "4")
    assert body["word"] == "EHP +14.2%"


def test_a_new_analysis_keeps_the_picked_item_by_its_slot() -> None:
    page, controller = _page()
    controller.analysis_finished.emit(chart_analysis())
    charts = page.charts()
    charts.ring.set_selected("4")  # body armour
    again = chart_analysis()
    again["slots"] = [again["slots"][4], *again["slots"][:4], *again["slots"][5:]]  # the slot list order moved
    controller.analysis_finished.emit(again)
    assert charts.detail_heading.text().startswith("Body Armour")


def test_best_passives_stay_hidden_while_tree_tools_are_parked(monkeypatch) -> None:
    import exilelens.app.modules.registry as registry

    monkeypatch.setattr(registry, "is_enabled", lambda module: module in registry.SUPPORTED_MODULES)
    page, controller = _page()
    controller.analysis_finished.emit(chart_analysis())
    assert page.charts().passives_card.isHidden()


class _TreeModel:
    def __init__(self) -> None:
        self.rows: list[dict] = []

    def ranked_rows(self):
        return list(self.rows)


def test_best_passives_run_the_tree_check_and_show_its_ranking(monkeypatch) -> None:
    import exilelens.app.modules.registry as registry

    monkeypatch.setattr(registry, "is_enabled", lambda module: True)
    page, controller = _page()
    page.show()
    controller.tree_view_model = _TreeModel()
    calls = []
    controller.submit_tree_analysis = lambda **kwargs: calls.append(kwargs) or 5
    controller.analysis_finished.emit(chart_analysis())
    charts = page.charts()
    assert not charts.passives_card.isHidden()
    assert charts.find_passives_button.text() == "Find best passives"
    charts.find_passives_button.click()
    assert calls == [{"scope": "frontier"}]
    assert not charts.find_passives_button.isEnabled()
    controller.tree_view_model.rows = [{"node_id": 7, "name": "Arcane Surge", "cost": 1, "build_value_delta": 4.0,
                                         "metrics": {"primary_offense": {"percent_delta": 3.1}}}]
    controller.analysis_finished.emit({"kind": "tree", "nodes": [1]})
    assert charts.find_passives_button.isEnabled() and charts.find_passives_button.text() == "Check again"
    assert [row["line"] for row in charts.passives.rows()] == ["Arcane Surge"]
    assert not page._result.get("kind")  # the tree result never replaced the build analysis
    page.close()


def test_cancelled_tree_check_gives_the_button_back(monkeypatch) -> None:
    import exilelens.app.modules.registry as registry

    monkeypatch.setattr(registry, "is_enabled", lambda module: True)
    page, controller = _page()
    controller.tree_view_model = _TreeModel()
    controller.submit_tree_analysis = lambda **kwargs: 5
    controller.analysis_finished.emit(chart_analysis())
    page.charts().find_passives_button.click()
    controller.analysis_error.emit("Tree analysis cancelled")
    assert page.charts().find_passives_button.isEnabled()
    assert page.state != "ERROR"  # the build analysis itself did not fail
