"""Flat probes read their level sizing from the real PoB affix table (Data/ModItem.lua)."""

from __future__ import annotations

import pytest

from exilelens.analysis.catalog import ProbeCatalog
from exilelens.analysis.level_scaling import LEVEL_SCALED_GROUPS, load_affix_tiers

pytestmark = [pytest.mark.integration, pytest.mark.real_pob]


def test_every_scaled_group_has_rollable_tiers_in_pob(pob_config) -> None:
    tiers = load_affix_tiers(str(pob_config.pob_path))
    missing = sorted(group for group in LEVEL_SCALED_GROUPS.values() if not tiers.get(group))
    assert missing == []


def test_a_campaign_character_gets_smaller_flat_probes(pob_config) -> None:
    catalog = ProbeCatalog()
    sized = catalog.for_character_level(16, pob_path=str(pob_config.pob_path))
    assert sized is not catalog
    for probe_id in ("LIFE", "ARMOUR", "FIRE_RES", "STRENGTH"):
        endgame = catalog.require(probe_id).default_magnitude
        assert 1 <= sized.require(probe_id).default_magnitude < endgame, probe_id
    assert sized.require("CAST_SPEED") is catalog.require("CAST_SPEED")


def test_an_endgame_character_keeps_the_catalog(pob_config) -> None:
    catalog = ProbeCatalog()
    assert catalog.for_character_level(80, pob_path=str(pob_config.pob_path)) is catalog
