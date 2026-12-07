"""The enemy context against real PoB: switching without a reload, several config sets, and what it does to damage.

The fixture's own config (one set, "T15 Maps") sets a level-82 map enemy: enemyIsBoss None, enemyLevel 82 and
40/40/40/20 resistances. PoB's own default enemy type is Pinnacle.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from exilelens.app.enemy_context import describe_enemy_configuration

ROOT = Path(__file__).resolve().parents[2]
BUILD = ROOT / "fixtures" / "builds" / "core04_player_ring.xml"
pytestmark = [pytest.mark.integration, pytest.mark.real_pob, pytest.mark.itemcheck]

OWN_ENEMY = {
    "enemyIsBoss": "None",
    "enemyLevel": 82,
    "enemyFireResist": 40,
    "enemyColdResist": 40,
    "enemyLightningResist": 40,
    "enemyChaosResist": 20,
}

# A second config set the user switched to: a level-70 uber boss with no resistances set.
SECOND_SET = """\t\t<ConfigSet id="2" title="Uber test">
\t\t\t<Input name="enemyIsBoss" string="Uber"/>
\t\t\t<Input name="enemyLevel" number="70"/>
\t\t\t<Input name="resistancePenalty" number="-30"/>
\t\t</ConfigSet>
"""


def _variant(tmp_path: Path, *, level: int, second_set_active: bool = False) -> Path:
    text = BUILD.read_text(encoding="utf-8")
    text, count = re.subn(r'(<Build [^>]*?\blevel=")\d+(")', rf"\g<1>{level}\g<2>", text, count=1)
    assert count == 1
    if second_set_active:
        text, count = re.subn(r"(\t\t</ConfigSet>\r?\n)", lambda m: m.group(1) + SECOND_SET, text, count=1)
        assert count == 1
        text, count = re.subn(r'<Config activeConfigSet="1">', '<Config activeConfigSet="2">', text, count=1)
        assert count == 1
    out = tmp_path / f"context_{level}_{int(second_set_active)}.xml"
    out.write_text(text, encoding="utf-8")
    return out


def _fingerprint(engine) -> dict:
    return dict((engine.get_build_info() or {}).get("fingerprint") or {})


def _switch(engine, context: str) -> tuple[dict, dict]:
    """Switch the loaded build to `context` without reloading; return (raw metrics, fingerprint)."""
    raw = dict(engine.get_metrics(context=context)["raw"])
    return raw, _fingerprint(engine)


def test_switching_context_without_a_reload_gives_each_enemy_and_keeps_the_own_config(real_pob_engine, tmp_path) -> None:
    real_pob_engine.load_build(_variant(tmp_path, level=85), context="MAP")
    seen = {}
    for context in ("BUILD", "BOSS", "MAP", "BUILD"):
        _raw, fingerprint = _switch(real_pob_engine, context)
        seen.setdefault(context, []).append(fingerprint["config"])
        # The snapshot of the user's own config is never polluted by a preset that was applied in between.
        assert fingerprint["build_config"] == OWN_ENEMY
    assert seen["BUILD"][0] == seen["BUILD"][1] == {**OWN_ENEMY, "resistancePenalty": -60}
    assert seen["BOSS"][0]["enemyIsBoss"] == "Boss"
    assert seen["BOSS"][0]["enemyLevel"] == 84
    assert seen["MAP"][0]["enemyLevel"] == 82


def test_metrics_return_exactly_after_a_round_trip_through_other_contexts(real_pob_engine, tmp_path) -> None:
    real_pob_engine.load_build(_variant(tmp_path, level=40), context="MAP")
    first, _ = _switch(real_pob_engine, "MAP")
    _switch(real_pob_engine, "BUILD")
    _switch(real_pob_engine, "BOSS")
    again, fingerprint = _switch(real_pob_engine, "MAP")
    assert fingerprint["config"]["resistancePenalty"] == -20
    for key in ("CombinedDPS", "TotalEHP", "Life", "FireResistTotal", "LightningResistTotal"):
        assert key in first, key
        assert again[key] == first[key], key


def test_the_own_enemy_reaches_the_damage_calculation(real_pob_engine, tmp_path) -> None:
    # At level 16 the MAP preset leaves the enemy to PoB's defaults (a level-16 enemy with 0% resistances); the build's
    # own config is a level-82 enemy with 40% elemental resistances. The direction of the change is PoB's business:
    # PoB 0.23.1 scores this lightning build (penetration and exposure) about 40% HIGHER against the 40% enemy, and the
    # enemy level alone changes nothing. Only that the build's own enemy reaches the calculation is checked.
    real_pob_engine.load_build(_variant(tmp_path, level=16), context="MAP")
    preset, _ = _switch(real_pob_engine, "MAP")
    own, fingerprint = _switch(real_pob_engine, "BUILD")
    assert fingerprint["config_sources"]["enemyLightningResist"] == "build"
    assert float(own["CombinedDPS"]) != pytest.approx(float(preset["CombinedDPS"]), rel=0.01)
    # The player's own defences do not depend on the enemy's resistances or level.
    assert own["LightningResistTotal"] == preset["LightningResistTotal"]


def test_build_context_reads_the_active_config_set(real_pob_engine, tmp_path) -> None:
    real_pob_engine.load_build(_variant(tmp_path, level=85, second_set_active=True), context="BUILD")
    fingerprint = _fingerprint(real_pob_engine)
    assert fingerprint["build_config"] == {"enemyIsBoss": "Uber", "enemyLevel": 70, "resistancePenalty": -30}
    config = fingerprint["config"]
    assert config["enemyIsBoss"] == "Uber"
    assert config["enemyLevel"] == 70
    # The set's own penalty wins over the endgame level value; resistances the set leaves alone stay PoB defaults.
    assert config["resistancePenalty"] == -30
    assert fingerprint["config_sources"]["resistancePenalty"] == "build"
    assert fingerprint["config_sources"]["enemyFireResist"] == "pob_default"


def test_a_preset_on_the_second_set_still_keeps_its_penalty(real_pob_engine, tmp_path) -> None:
    real_pob_engine.load_build(_variant(tmp_path, level=85, second_set_active=True), context="MAP")
    config = _fingerprint(real_pob_engine)["config"]
    assert config["enemyIsBoss"] == "None"
    assert config["enemyLevel"] == 82
    assert config["resistancePenalty"] == -30


def test_diagnostics_describes_the_real_bridge_output(real_pob_engine, tmp_path) -> None:
    real_pob_engine.load_build(_variant(tmp_path, level=16), context="MAP")
    value, detail = describe_enemy_configuration(_fingerprint(real_pob_engine))
    assert value == "Map · resistance penalty -10% (from character level)"
    assert "enemy level 82 → PoB default" in detail
    assert "enemy fire resistance 40% → PoB default" in detail
    assert "enemy type" not in detail  # the preset uses the same "None" the build set

    _switch(real_pob_engine, "BUILD")
    value, detail = describe_enemy_configuration(_fingerprint(real_pob_engine))
    assert value == "My PoB config · resistance penalty -10% (from character level)"
    assert detail == ""
