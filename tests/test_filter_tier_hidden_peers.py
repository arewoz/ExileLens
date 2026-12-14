"""Bases PoB hides (unique-only, special, Runemastered) do not set the top level of their class.

Before PoB 0.26.0 data this did not matter; with it a hidden level-90 two-hand sword pushed every droppable top sword
to T2 or out of the filter, and hidden staves, wands, amulets and belts did the same in their classes.
"""

from __future__ import annotations

import pytest

from exilelens.filters.opportunity import global_quality_tier
from exilelens.filters.profiles import BaseTier
from exilelens.filters.snapshot_tools import parse_bases
from exilelens.filters.verified_bases import load_base_properties, native_class


def _tier(base: str) -> BaseTier:
    return global_quality_tier(base, native_class(base))[0]


def test_base_properties_carry_pobs_hidden_flag() -> None:
    props = load_base_properties()
    assert props["Primordial Blade"]["hidden"] is True
    assert props["Balanced Longsword"]["hidden"] is False


@pytest.mark.parametrize(
    ("base", "tier"),
    [
        ("Balanced Longsword", BaseTier.T1),  # 79: top droppable two-hand sword (hidden Primordial Blade is 90)
        ("Holy Longsword", BaseTier.T1),
        ("Ornate Longsword", BaseTier.T2),
        ("Ravenous Staff", BaseTier.T1),  # hidden Permafrost Staff is 75
        ("Primordial Wand", BaseTier.T1),
        ("Absent Amulet", BaseTier.T1),  # hidden Scarlet Pendant is 60
        ("Primordial Blade", BaseTier.T1),  # a hidden base itself keeps its own band
        ("Scarlet Pendant", BaseTier.T1),
    ],
)
def test_droppable_top_bases_are_judged_against_droppable_peers(base: str, tier: BaseTier) -> None:
    assert _tier(base) == tier


@pytest.mark.parametrize(
    ("base", "tier"),
    [("Golden Bracers", BaseTier.T3), ("Golden Wreath", BaseTier.T3), ("Fists of Stone", BaseTier.IGNORE)],
)
def test_armour_without_intrinsic_defences_keeps_the_previous_rule(base: str, tier: BaseTier) -> None:
    assert _tier(base) == tier


def test_snapshot_marks_a_name_hidden_only_when_every_definition_is_hidden(tmp_path) -> None:
    bases = tmp_path / "src" / "Data" / "Bases"
    bases.mkdir(parents=True)
    (bases / "gloves.lua").write_text(
        'itemBases["Metadata/A"] = {\n\tname = "Twice Gloves",\n\ttype = "Gloves",\n\thidden = true,\n'
        "\ttags = { gloves = true, },\n\treq = { },\n}\n"
        'itemBases["Metadata/B"] = {\n\tname = "Twice Gloves",\n\ttype = "Gloves",\n'
        "\ttags = { gloves = true, },\n\treq = { },\n}\n"
        'itemBases["Metadata/C"] = {\n\tname = "Hidden Gloves",\n\ttype = "Gloves",\n\thidden = true,\n'
        "\ttags = { gloves = true, },\n\treq = { level = 38, },\n}\n",
        encoding="utf-8",
    )
    parsed = parse_bases(tmp_path)
    assert parsed["Twice Gloves"]["hidden"] is False
    assert parsed["Hidden Gloves"]["hidden"] is True
