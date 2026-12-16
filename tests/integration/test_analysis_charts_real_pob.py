"""Analyze Build charts: real PoB reports what the charts draw, for a spell, an attack and a minion build."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from exilelens.analysis.chart_model import DAMAGE_TYPES, chart_inputs, damage_model

ROOT = Path(__file__).resolve().parents[2]
CORPUS = ROOT / "fixtures" / "builds" / "public_corpus"
TYPES = {key for key, _label in DAMAGE_TYPES}
pytestmark = [pytest.mark.integration, pytest.mark.real_pob, pytest.mark.itemcheck]


def _inputs(engine, name: str) -> tuple[dict, dict]:
    engine.load_build(CORPUS / name)
    raw = engine.get_metrics()["raw"]
    inputs = chart_inputs(raw)
    json.dumps(inputs)  # it travels in the analysis result
    print(name, json.dumps(inputs))
    return inputs, raw


def _assert_max_hit(inputs: dict) -> None:
    assert set(inputs["max_hit"]) == TYPES
    assert all(value > 0 for value in inputs["max_hit"].values())


@pytest.mark.parametrize("name", ["life01_blood_mage_ember_fusillade.xml", "core04_melee_weapon.xml"])
def test_player_builds_report_a_hit_split_by_damage_type(real_pob_engine, name: str) -> None:
    inputs, raw = _inputs(real_pob_engine, name)
    _assert_max_hit(inputs)
    hits = inputs["hit_by_type"]
    assert set(hits) <= TYPES and any(value > 0 for value in hits.values())
    assert inputs["damage_parts"].get("TotalDPS", 0) > 0
    model = damage_model({"build_fingerprint": {"offense": {"owner": "PLAYER"}}, "chart_inputs": inputs})
    assert model["available"] and model["types"]


def test_minion_build_keeps_max_hit_and_the_chart_names_the_minions(real_pob_engine) -> None:
    inputs, _raw = _inputs(real_pob_engine, "core04_minion_actor.xml")
    _assert_max_hit(inputs)
    model = damage_model({"build_fingerprint": {"offense": {"owner": "MINION"}}, "chart_inputs": inputs})
    assert not model["available"] and "minions" in model["reason"]
