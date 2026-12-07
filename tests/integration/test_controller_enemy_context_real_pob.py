"""The application controller against real PoB: the Settings context choice reaches the baseline and Diagnostics.

Drives EvaluationController (the collaborator-object facade) the way Settings does: load a level-16 build on MAP,
switch to "My PoB config" (BUILD) and back. Each switch is a full baseline reload through the one PoB lane.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication

from exilelens.app.build_cache import BuildCache
from exilelens.app.controller import EvaluationController
from exilelens.app.enemy_context import describe_enemy_configuration
from exilelens.app.settings import AppSettings
from tests.test_perf01_async_build_load import _pump

pytestmark = [pytest.mark.integration, pytest.mark.real_pob, pytest.mark.itemcheck]
ROOT = Path(__file__).resolve().parents[2]


def _level_16_build(tmp_path: Path) -> Path:
    text = (ROOT / "fixtures/builds/core04_player_ring.xml").read_text(encoding="utf-8")
    text, count = re.subn(r'(<Build [^>]*?\blevel=")\d+(")', r"\g<1>16\g<2>", text, count=1)
    assert count == 1
    path = tmp_path / "campaign.xml"
    path.write_text(text, encoding="utf-8")
    return path


def _settled(controller: EvaluationController, after_generation: int) -> bool:
    return (
        controller.baseline_generation > after_generation
        and controller.build_info.is_ready
        and controller.lane.scheduler.active is None
    )


def test_the_settings_context_choice_reaches_the_baseline_and_diagnostics(tmp_path, monkeypatch, pob_config) -> None:
    app = QApplication.instance() or QApplication([])
    assert app is not None
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "app-data"))
    path = _level_16_build(tmp_path)
    c = EvaluationController(
        AppSettings(pob_path=str(pob_config.pob_path), build_path=str(path), context="MAP"),
        build_cache=BuildCache(tmp_path / "cache"),
    )
    try:
        c.start_engine()
        c.load_build_async(str(path))
        assert _pump(lambda: _settled(c, 0), timeout=90)
        on_map = dict(c.baseline_state.metrics)
        config = c.enemy_configuration()
        assert config["context"] == "MAP"
        assert config["config"]["resistancePenalty"] == -10
        value, detail = describe_enemy_configuration(config)
        assert value == "Map · resistance penalty -10% (from character level)"
        assert "enemy level 82 → PoB default" in detail

        generation = c.baseline_generation
        c.set_context("BUILD")
        assert _pump(lambda: _settled(c, generation), timeout=90)
        assert c.build_info.context == "BUILD"
        config = c.enemy_configuration()
        assert config["context"] == "BUILD"
        assert config["config"]["enemyLevel"] == 82
        assert config["config"]["enemyLightningResist"] == 40
        assert describe_enemy_configuration(config) == (
            "My PoB config · resistance penalty -10% (from character level)",
            "",
        )
        on_own = dict(c.baseline_state.metrics)
        assert on_own["Life"] == on_map["Life"]
        assert on_own["CombinedDPS"] != pytest.approx(on_map["CombinedDPS"], rel=0.01)

        generation = c.baseline_generation
        c.set_context("MAP")
        assert _pump(lambda: _settled(c, generation), timeout=90)
        back = dict(c.baseline_state.metrics)
        for key in ("CombinedDPS", "Life", "TotalEHP"):
            assert key in on_map, key
            assert back[key] == on_map[key], key
        assert c.enemy_configuration()["context"] == "MAP"
    finally:
        c.shutdown()
