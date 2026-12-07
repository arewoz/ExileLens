from __future__ import annotations

import pytest

from exilelens.app.enemy_context import CONTEXT_CHOICES, context_label, describe_enemy_configuration

pytestmark = pytest.mark.itemcheck


def test_the_pickers_offer_the_users_own_pob_config() -> None:
    assert [value for _label, value in CONTEXT_CHOICES] == ["MAP", "BOSS", "BUILD"]
    assert context_label("BUILD") == "My PoB config"


def test_nothing_is_described_without_a_loaded_build() -> None:
    assert describe_enemy_configuration({}) == ("", "")
    assert describe_enemy_configuration(None) == ("", "")


def test_a_preset_names_every_value_it_replaced() -> None:
    value, detail = describe_enemy_configuration({
        "context": "MAP",
        "config": {"enemyIsBoss": "None", "resistancePenalty": -10},
        "config_sources": {"enemyIsBoss": "preset", "enemyLevel": "pob_default", "enemyFireResist": "pob_default",
                           "resistancePenalty": "level"},
        "build_config": {"enemyIsBoss": "None", "enemyLevel": 82, "enemyFireResist": 40},
    })
    assert value == "Map · resistance penalty -10% (from character level)"
    assert "enemy level 82 → PoB default" in detail
    assert "enemy fire resistance 40% → PoB default" in detail
    assert "enemy type" not in detail  # same value, nothing replaced
    assert "My PoB config" in detail


def test_the_build_context_replaces_nothing() -> None:
    value, detail = describe_enemy_configuration({
        "context": "BUILD",
        "config": {"enemyLevel": 82, "resistancePenalty": -30},
        "config_sources": {"enemyLevel": "build", "resistancePenalty": "build"},
        "build_config": {"enemyLevel": 82, "resistancePenalty": -30},
    })
    assert value == "My PoB config · resistance penalty -30% (from your PoB config)"
    assert detail == ""
