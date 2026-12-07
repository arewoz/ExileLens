"""The MAP / BOSS enemy presets follow the character level (PoB's own default) below the endgame.

A level-16 build measured against level-82 armour made a fire weapon beat a stronger physical one by 18%.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
BUILD = ROOT / "fixtures" / "builds" / "core04_player_ring.xml"
pytestmark = [pytest.mark.integration, pytest.mark.real_pob, pytest.mark.itemcheck]


def _at_level(tmp_path: Path, level: int) -> Path:
    text = BUILD.read_text(encoding="utf-8")
    text, count = re.subn(r'(<Build [^>]*?\blevel=")\d+(")', rf"\g<1>{level}\g<2>", text, count=1)
    assert count == 1
    out = tmp_path / f"level_{level}.xml"
    out.write_text(text, encoding="utf-8")
    return out


def _enemy_config(engine) -> dict:
    info = engine.get_build_info() or {}
    return dict((info.get("fingerprint") or {}).get("config") or {})


@pytest.mark.parametrize(
    ("level", "context", "expected"),
    [
        (16, "MAP", {"enemyIsBoss": "None"}),
        (16, "BOSS", {"enemyIsBoss": "Boss"}),
        (70, "MAP", {"enemyIsBoss": "None", "enemyFireResist": 40, "enemyColdResist": 40,
                     "enemyLightningResist": 40, "enemyChaosResist": 20}),
        (85, "MAP", {"enemyIsBoss": "None", "enemyLevel": 82, "enemyFireResist": 40, "enemyColdResist": 40,
                     "enemyLightningResist": 40, "enemyChaosResist": 20}),
        (85, "BOSS", {"enemyIsBoss": "Boss", "enemyLevel": 84, "enemyFireResist": 50, "enemyColdResist": 50,
                      "enemyLightningResist": 50, "enemyChaosResist": 30}),
    ],
)
def test_enemy_preset_follows_the_character_level(real_pob_engine, tmp_path, level, context, expected) -> None:
    real_pob_engine.load_build(_at_level(tmp_path, level), context=context)
    assert int(real_pob_engine.get_metrics()["raw"]["CharacterLevel"]) == level
    assert _enemy_config(real_pob_engine) == expected
