"""Rarity text identity (equipment labels say Normal / Magic / Rare in their text) and the Toxic Mire theme.

Presentation only: splitting a rule per rarity must not change which items are shown or hidden.
Run with:  python -m pytest tests/test_filter_rarity_text.py -m ""
"""
from __future__ import annotations

import colorsys
import dataclasses
import json

import pytest

from exilelens.filters import canonical
from exilelens.filters.build_needs import BuildNeedsSnapshot
from exilelens.filters.inspector import make_item
from exilelens.filters.intel_generate import generate
from exilelens.filters.preview import preview_decision
from exilelens.filters.profiles import FilterThemeName
from exilelens.filters.rules import _rarity_parts
from exilelens.filters.style_system import GRADES, RARITIES, RARITY_TEXT_ROLES, ROLE_DESIGNS, contrast, native_style


def rgb(text: str) -> tuple[int, int, int]:
    return tuple(int(v) for v in text.split()[:3])


def test_rarity_parts_split_listed_rarities_only():
    body = ["\tRarity Normal Magic", '\tBaseType == "Rusted Greaves"']
    assert _rarity_parts(body, "generic") == [
        ("Normal", ["\tRarity Normal", '\tBaseType == "Rusted Greaves"']),
        ("Magic", ["\tRarity Magic", '\tBaseType == "Rusted Greaves"']),
    ]
    assert _rarity_parts(["\tRarity Rare"], "trade") == [("Rare", ["\tRarity Rare"])]
    assert _rarity_parts(["\tRarity <= Rare"], "generic") == [(None, ["\tRarity <= Rare"])]       # operators are left alone
    assert _rarity_parts(["\tRarity Unique"], "generic") == [(None, ["\tRarity Unique"])]
    assert _rarity_parts(body, "gem") == [(None, body)]                                         # not an equipment role


def test_rule_without_rarity_keeps_a_catch_all_for_other_rarities():
    parts = _rarity_parts(['\tBaseType == "Expert Bow"'], "build_weapon")
    assert [rarity for rarity, _ in parts] == [*RARITIES, None]
    assert parts[-1] == (None, ['\tBaseType == "Expert Bow"'])


@pytest.mark.parametrize("theme", list(FilterThemeName))
@pytest.mark.parametrize("role", sorted(RARITY_TEXT_ROLES))
def test_rarity_text_is_distinct_readable_and_keeps_plate_and_frame(theme, role):
    base = native_style(theme, role, None, "SHOW")
    styles = {rarity: native_style(theme, role, None, "SHOW", rarity=rarity) for rarity in RARITIES}
    texts = {rarity: rgb(style["text_color"]) for rarity, style in styles.items()}
    assert len(set(texts.values())) == 3, texts
    for rarity, style in styles.items():
        assert style["bg_color"] == base["bg_color"] and style["border_color"] == base["border_color"], rarity
        assert contrast(texts[rarity], rgb(style["bg_color"])) >= 4.5, rarity
    # Magic reads blue, Rare reads yellow, whatever the base tint
    r, g, b = texts["Magic"]
    assert b > r and b > g, texts["Magic"]
    r, g, b = texts["Rare"]
    assert min(r, g) > b, texts["Rare"]


def test_roles_outside_the_set_ignore_rarity():
    for role in ROLE_DESIGNS:
        if role in RARITY_TEXT_ROLES or role in ("hero", "currency_premium"):
            continue
        assert native_style(FilterThemeName.VOID_GOLD, role, rarity="Magic") == native_style(FilterThemeName.VOID_GOLD, role), role


def test_toxic_mire_is_green_everywhere_but_keeps_the_white_red_apex():
    grade = GRADES[FilterThemeName.TOXIC_MIRE]
    assert grade.plate_mix and grade.edge_mix and grade.text_mix
    for theme in FilterThemeName:
        if theme != FilterThemeName.TOXIC_MIRE:
            assert not (GRADES[theme].plate_mix or GRADES[theme].edge_mix or GRADES[theme].text_mix), theme
    def frame_hue(role):
        return colorsys.rgb_to_hls(*(c / 255 for c in rgb(native_style(FilterThemeName.TOXIC_MIRE, role)["border_color"])))[0] * 360

    for role in ("generic", "build_weapon", "currency", "jewel"):
        assert 60 <= frame_hue(role) <= 150, role                        # equipment, weapon, currency and jewel frames are green
    lime = 85.0

    def to_lime(hue):
        return min(abs(hue - lime), 360 - abs(hue - lime))

    untinted = dataclasses.replace(grade, plate_mix=0.0, edge_mix=0.0, text_mix=0.0)
    GRADES[FilterThemeName.TOXIC_MIRE] = untinted
    try:
        before = {role: frame_hue(role) for role in ("trade", "build_jewellery", "crafting_base", "gem", "unique")}
    finally:
        GRADES[FilterThemeName.TOXIC_MIRE] = grade
    for role, hue in before.items():                                    # other families keep their own hue but lean to lime
        assert to_lime(frame_hue(role)) < to_lime(hue) or to_lime(hue) < 20, (role, hue, frame_hue(role))
    hero = native_style(FilterThemeName.TOXIC_MIRE, "hero")
    r, g, b = rgb(hero["text_color"])
    assert r > 150 and g < 80 and b < 80                          # the apex keeps its vivid red text
    assert contrast(rgb(hero["text_color"]), rgb(hero["bg_color"])) >= 5.0


@pytest.fixture(scope="module")
def needs():
    path = canonical.CANONICAL_NEEDS_DIR / "spark_fixture.json"
    if not path.exists():
        pytest.skip("canonical needs not present")
    return BuildNeedsSnapshot.from_dict(json.loads(path.read_text(encoding="utf-8")))


@pytest.mark.parametrize("profile", ["Relaxed", "Recommended", "Uber Strict"])
def test_generated_filter_colours_normal_and_magic_apart_with_identical_visibility(needs, profile):
    result = generate(needs, profile, FilterThemeName.VOID_GOLD, intel=True)
    assert result.valid, result.errors
    split = [rule for rule in result.rules if rule.rarity]
    assert split, "no rule was split per rarity"
    seen = 0
    for rule in result.rules:
        if rule.row not in ("eq_normal_low", "eq_normal_top") or rule.rarity != "Normal" or not rule.base_types:
            continue
        base = rule.base_types[0]
        for area_level in (30, 82):                                     # campaign and maps
            normal = preview_decision(result.rules, dataclasses.replace(make_item(base, rarity="Normal"), area_level=area_level))
            magic = preview_decision(result.rules, dataclasses.replace(make_item(base, rarity="Magic"), area_level=area_level))
            assert normal.hidden == magic.hidden, (base, area_level)
            if not normal.hidden and normal.rule_name.startswith(rule.name.split(" [")[0]):
                assert normal.stylesheet != magic.stylesheet, (base, area_level)
                seen += 1
    assert seen or profile == "Uber Strict"

