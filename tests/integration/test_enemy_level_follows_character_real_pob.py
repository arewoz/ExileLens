"""The enemy and the resistance penalty follow the character level, and the BUILD context keeps the user's PoB config.

A level-16 build measured against level-82 armour made a fire weapon beat a stronger physical one by 18%. PoB's
default resistance penalty is the endgame -60% at any level, so a campaign character looked 60 points short on
every elemental resistance.

The fixture's own config sets a level-82 map enemy (enemyIsBoss None, enemyLevel 82, 40/40/40/20 resistances) and
no resistance penalty.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
BUILD = ROOT / "fixtures" / "builds" / "core04_player_ring.xml"
pytestmark = [pytest.mark.integration, pytest.mark.real_pob, pytest.mark.itemcheck]

MAP_RESISTS = {"enemyFireResist": 40, "enemyColdResist": 40, "enemyLightningResist": 40, "enemyChaosResist": 20}
BOSS_RESISTS = {"enemyFireResist": 50, "enemyColdResist": 50, "enemyLightningResist": 50, "enemyChaosResist": 30}


def _at_level(tmp_path: Path, level: int, *, penalty: int | None = None) -> Path:
    text = BUILD.read_text(encoding="utf-8")
    text, count = re.subn(r'(<Build [^>]*?\blevel=")\d+(")', rf"\g<1>{level}\g<2>", text, count=1)
    assert count == 1
    if penalty is not None:
        text, count = re.subn(
            r'(<ConfigSet id="1"[^>]*>)', rf'\g<1>\n<Input name="resistancePenalty" number="{penalty}"/>', text, count=1
        )
        assert count == 1
    out = tmp_path / f"level_{level}_{penalty}.xml"
    out.write_text(text, encoding="utf-8")
    return out


def _fingerprint(engine) -> dict:
    info = engine.get_build_info() or {}
    return dict(info.get("fingerprint") or {})


def _enemy_config(engine) -> dict:
    return dict(_fingerprint(engine).get("config") or {})


@pytest.mark.parametrize(
    ("level", "context", "expected"),
    [
        (16, "MAP", {"enemyIsBoss": "None", "resistancePenalty": -10}),
        (16, "BOSS", {"enemyIsBoss": "Boss", "resistancePenalty": -10}),
        (40, "MAP", {"enemyIsBoss": "None", "resistancePenalty": -20}),
        (70, "MAP", {"enemyIsBoss": "None", **MAP_RESISTS, "resistancePenalty": -60}),
        (85, "MAP", {"enemyIsBoss": "None", "enemyLevel": 82, **MAP_RESISTS, "resistancePenalty": -60}),
        (85, "BOSS", {"enemyIsBoss": "Boss", "enemyLevel": 84, **BOSS_RESISTS, "resistancePenalty": -60}),
        # BUILD keeps the fixture's own level-82 map enemy, whatever the character level.
        (16, "BUILD", {"enemyIsBoss": "None", "enemyLevel": 82, **MAP_RESISTS, "resistancePenalty": -10}),
    ],
)
def test_enemy_preset_follows_the_character_level(real_pob_engine, tmp_path, level, context, expected) -> None:
    real_pob_engine.load_build(_at_level(tmp_path, level), context=context)
    assert int(real_pob_engine.get_metrics()["raw"]["CharacterLevel"]) == level
    assert _enemy_config(real_pob_engine) == expected


def test_a_penalty_the_build_sets_itself_wins_over_the_level(real_pob_engine, tmp_path) -> None:
    real_pob_engine.load_build(_at_level(tmp_path, 16, penalty=-30), context="MAP")
    fingerprint = _fingerprint(real_pob_engine)
    assert fingerprint["config"]["resistancePenalty"] == -30
    assert fingerprint["config_sources"]["resistancePenalty"] == "build"
    assert fingerprint["build_config"]["resistancePenalty"] == -30


def test_the_level_penalty_reaches_the_character_resistances(real_pob_engine, tmp_path) -> None:
    # FireResistTotal is before the 75% cap (the fixture is over-capped either way). PoB never saves the endgame
    # -60% (its default), so the explicit comparison point is the Act 4 value.
    real_pob_engine.load_build(_at_level(tmp_path, 16), context="MAP")
    from_level = float(real_pob_engine.get_metrics()["raw"]["FireResistTotal"])
    real_pob_engine.load_build(_at_level(tmp_path, 16, penalty=-30), context="MAP")
    act_four = float(real_pob_engine.get_metrics()["raw"]["FireResistTotal"])
    assert from_level - act_four == pytest.approx(20.0)


def test_sources_name_what_the_preset_replaced(real_pob_engine, tmp_path) -> None:
    real_pob_engine.load_build(_at_level(tmp_path, 16), context="MAP")
    fingerprint = _fingerprint(real_pob_engine)
    sources = fingerprint["config_sources"]
    assert sources["enemyIsBoss"] == "preset"
    assert sources["enemyLevel"] == "pob_default"
    assert sources["resistancePenalty"] == "level"
    # The build's own enemy stays visible, so the app can say what the preset replaced.
    assert fingerprint["build_config"]["enemyLevel"] == 82
    assert fingerprint["build_config"]["enemyIsBoss"] == "None"
