"""Flat analysis probes are sized for the character's level from PoB's affix table."""

from __future__ import annotations

import pytest

from exilelens.analysis import level_scaling
from exilelens.analysis.catalog import ProbeCatalog
from exilelens.analysis.level_scaling import ENDGAME_LEVEL, level_factor, parse_affix_tiers, scale_definitions
from exilelens.filters.probe_policy import FilterProbeCatalog

# A trimmed ModItem.lua: life tiers at levels 1/16/44/65, a local armour row, a two-handed row and a unique-only
# row that no item class can roll.
MOD_ITEM = "\n".join(
    [
        '\t["IncreasedLife1"] = { type = "Prefix", affix = "Hale", "+(10-14) to maximum Life", statOrder = { 887 }, '
        'level = 1, group = "IncreasedLife", weightKey = { "ring", "default", }, weightVal = { 1, 0 }, },',
        '\t["IncreasedLife3"] = { type = "Prefix", affix = "Stalwart", "+(20-24) to maximum Life", statOrder = { 887 }, '
        'level = 16, group = "IncreasedLife", weightKey = { "ring", "default", }, weightVal = { 1, 0 }, },',
        '\t["IncreasedLife5"] = { type = "Prefix", affix = "Robust", "+(40-44) to maximum Life", statOrder = { 887 }, '
        'level = 44, group = "IncreasedLife", weightKey = { "ring", "default", }, weightVal = { 1, 0 }, },',
        '\t["IncreasedLife7"] = { type = "Prefix", affix = "Virile", "+(80-84) to maximum Life", statOrder = { 887 }, '
        'level = 65, group = "IncreasedLife", weightKey = { "ring", "default", }, weightVal = { 1, 0 }, },',
        '\t["UniqueIncreasedLife"] = { type = "Prefix", affix = "", "+(205-221) to maximum Life", statOrder = { 887 }, '
        'level = 1, group = "IncreasedLife", weightKey = { "default", }, weightVal = { 0 }, },',
        '\t["IncreasedLifeTwoHand9"] = { type = "Prefix", affix = "Big", "+(300-320) to maximum Life", '
        'statOrder = { 887 }, level = 1, group = "IncreasedLife", weightKey = { "staff", }, weightVal = { 1 }, },',
        '\t["LocalIncreasedPhysicalDamageReductionRating1"] = { type = "Prefix", affix = "Lacquered", '
        '"+(8-13) to Armour", statOrder = { 1 }, level = 1, group = "PhysicalDamageReductionRating", '
        'weightKey = { "body_armour", }, weightVal = { 1 }, },',
    ]
)


@pytest.fixture
def tiers() -> dict[str, list[tuple[int, float]]]:
    return parse_affix_tiers(MOD_ITEM)


def test_only_plain_rollable_one_handed_tiers_count(tiers) -> None:
    assert tiers == {"IncreasedLife": [(1, 12.0), (16, 22.0), (44, 42.0), (65, 82.0)]}


def test_the_factor_follows_the_best_reachable_tier(tiers) -> None:
    rows = tiers["IncreasedLife"]
    assert level_factor(rows, 16) == pytest.approx(22 / 82)
    assert level_factor(rows, 43) == pytest.approx(22 / 82)
    assert level_factor(rows, 44) == pytest.approx(42 / 82)
    assert level_factor(rows, 90) == pytest.approx(1.0)


def test_endgame_definitions_are_unchanged(tiers) -> None:
    definitions = ProbeCatalog()._probes
    assert scale_definitions(definitions, ENDGAME_LEVEL, tiers) is definitions


def test_a_campaign_character_gets_smaller_flat_probes(tiers) -> None:
    definitions = ProbeCatalog()._probes
    scaled = scale_definitions(definitions, 16, tiers)
    life = scaled["LIFE"]
    assert life.default_magnitude == round(definitions["LIFE"].default_magnitude * 22 / 82)
    assert "character level 16" in life.notes
    # Groups the table does not carry and percentage probes stay endgame-sized.
    assert scaled["ARMOUR"] is definitions["ARMOUR"]
    assert scaled["CAST_SPEED"] is definitions["CAST_SPEED"]


def test_the_catalog_sizes_itself_and_keeps_its_class(monkeypatch, tiers) -> None:
    monkeypatch.setattr(level_scaling, "load_affix_tiers", lambda _path: tiers)
    catalog = FilterProbeCatalog()
    sized = catalog.for_character_level("16", pob_path="pob")
    assert type(sized) is FilterProbeCatalog
    assert sized.character_level == 16
    assert sized.require("LIFE").default_magnitude < catalog.require("LIFE").default_magnitude
    assert catalog.character_level is None


@pytest.mark.parametrize("level", [None, "", "abc", 0, -3, ENDGAME_LEVEL, 92])
def test_unknown_or_endgame_level_keeps_the_catalog(monkeypatch, tiers, level) -> None:
    monkeypatch.setattr(level_scaling, "load_affix_tiers", lambda _path: tiers)
    catalog = ProbeCatalog()
    assert catalog.for_character_level(level, pob_path="pob") is catalog


def test_without_pob_affix_data_the_catalog_is_kept(monkeypatch) -> None:
    monkeypatch.setattr(level_scaling, "load_affix_tiers", lambda _path: {})
    catalog = ProbeCatalog()
    assert catalog.for_character_level(16, pob_path="") is catalog
