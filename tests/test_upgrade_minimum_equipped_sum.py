"""MK-01: the Upgrades minimum is the equipped item's own Sum, in the measure the search uses.

The trade site adds ``weight x roll`` over the searched stats. The minimum is that same sum for the equipped item, so an
item a little better than the equipped one always passes. Its base, implicit and rune stats are not in the site's sum and
so not in the minimum.
"""

from __future__ import annotations

import copy
import random

import pytest

from exilelens.upgrade.learned_weights import listing_values
from exilelens.upgrade.search_intent import MARGIN_CHOICES, MAX_FILTERS, build_intent, compile_trade_query, weighted_sum
from exilelens.upgrade.trade_weights import parse_trade_weights
from exilelens.upgrade.view import minimum_text
from exilelens.upgrade.service import search_view

pytestmark = pytest.mark.itemcheck

# The review's example: 1000 DPS now, an empty-handed weapon of the same base gives 200, three mods alone 400/380/350.
BLANK = {"TotalDPS": 200.0, "TotalEHP": 5000.0, "PhysicalMaximumHitTaken": 2000.0, "ChaosResist": 0.0,
         "EffectiveMovementSpeedMod": 1.0}
STATS = {
    "explicit.phys": ("#% increased Physical Damage", "{}% increased Physical Damage", 100, {"TotalDPS": 200.0}),
    "explicit.flat": ("Adds # to # Physical Damage", "Adds {0} to {0} Physical Damage", 20, {"TotalDPS": 180.0}),
    "explicit.ias": ("#% increased Attack Speed (Local)", "{}% increased Attack Speed", 15, {"TotalDPS": 150.0}),
    "explicit.life": ("# to maximum Life", "+{} to maximum Life", 80, {"TotalEHP": 400.0}),
    # PoB's damage/EHP score never ranks movement, so it has no row in "weights"; its text comes with the measurement.
    "explicit.ms": ("#% increased Movement Speed", "{}% increased Movement Speed", 10, {"EffectiveMovementSpeedMod": 0.1}),
}


def _axes(**delta):
    axes = dict(BLANK)
    for key, value in delta.items():
        axes[key] = axes.get(key, 0.0) + value
    return axes


def _line(trade_id, roll):
    return STATS[trade_id][1].format(roll)


def _generator(mods, *, rarity="RARE", base=None, equipped_score=800.0, stats=None, per_mod=None):
    """``mods``: the equipped item's explicit lines (str, or (line, tag)), or None for an empty slot."""
    stats = stats or STATS
    item = None if mods is None else {
        "name": "Test Axe", "base": "Dull Hatchet", "rarity": rarity,
        "explicit_mods": [{"line": m} if isinstance(m, str) else {"line": m[0], "tag": m[1]} for m in mods],
    }
    gen = parse_trade_weights({
        "slot": "Weapon 1", "pob_slot": "Weapon 1", "current_item": item,
        "item_category": "1HAxe", "item_category_query": "weapon.oneaxe",
        "weights": [{"trade_id": k, "text": v[0], "weight": 1.0} for k, v in stats.items() if k != "explicit.ms"],
        "equipped_score": equipped_score,
        "query": {"query": {"stats": [{"type": "weight", "value": {"min": equipped_score / 2}, "filters": [
            {"id": k, "value": {"weight": 1.0}} for k in stats if k != "explicit.ms"]}]}},
        "axes": {
            "base": _axes(**(base if base is not None else {"TotalDPS": 800.0})),
            "blank_item": dict(BLANK),
            "per_mod": per_mod if per_mod is not None else [
                {"trade_id": k, "text": v[0], "line": v[1].format(v[2]), "value": v[2], "group": "Explicit",
                 "axes": _axes(**v[3])} for k, v in stats.items()],
        },
        "diagnostics": {"restore": {"ok": True}},
    })
    gen["damage_stat"] = {"stat": "TotalDPS"}
    return gen


def _search(gen, **kwargs):
    kwargs = {"judge_profile": "BALANCED", **kwargs}
    intent = build_intent(mode="BETTER_FOR_BUILD", build={}, primary={"pob_field": "TotalDPS"}, generator=gen, **kwargs)
    return intent, compile_trade_query(intent, gen.get("query"))


def _minimum(body):
    return body["query"]["stats"][0]["value"].get("min")


THREE = {"explicit.phys": 100, "explicit.flat": 20, "explicit.ias": 15}


def test_review_example_the_equipped_weapon_passes_its_own_minimum() -> None:
    """Was 16 000+ points asked against about 7 000 the same item can score: an unreachable search."""
    gen = _generator([_line(k, v) for k, v in THREE.items()])
    intent, body = _search(gen)
    own = weighted_sum(body, THREE)
    assert own > 0
    assert _minimum(body) == pytest.approx(own, abs=0.11)
    assert _minimum(body) <= own
    assert intent["retrieval"]["minimum"]["equipped_points"] == pytest.approx(own / 100.0)


@pytest.mark.parametrize("margin", MARGIN_CHOICES)
@pytest.mark.parametrize("profile", ["BALANCED", "DEFENSIVE", "MAPPING", "BOSSING", None])
def test_minimum_never_exceeds_the_equipped_sum_plus_margin(margin, profile) -> None:
    rng = random.Random(f"{margin}-{profile}")
    for _ in range(40):
        rolls = {k: rng.randint(1, 3 * v[2]) for k, v in STATS.items() if rng.random() < 0.6}
        base = {"TotalDPS": rng.uniform(0, 3000), "TotalEHP": rng.uniform(0, 4000)}
        gen = _generator([_line(k, v) for k, v in rolls.items()], base=base, equipped_score=rng.uniform(1, 4000))
        _, body = _search(gen, margin_pct=margin, judge_profile=profile)
        own = weighted_sum(body, rolls)
        minimum = _minimum(body)
        if own <= 0:
            assert minimum is None
            continue
        assert minimum <= own * (1 + margin / 100.0) + 1e-6
        assert minimum >= own * (1 + margin / 100.0) - 0.11  # and it is a real bar, not a trivially low one
        slightly_better = {k: v * (1 + margin / 100.0) * 1.001 for k, v in rolls.items()}
        assert weighted_sum(body, slightly_better) >= minimum


def test_base_implicit_and_runes_stay_out() -> None:
    lines = [_line("explicit.phys", 100)]
    small = _minimum(_search(_generator(lines, base={"TotalDPS": 250.0}))[1])
    huge = _minimum(_search(_generator(lines, base={"TotalDPS": 260.0, "TotalEHP": 9000.0}))[1])
    own = weighted_sum(_search(_generator(lines, base={"TotalDPS": 250.0}))[1], {"explicit.phys": 100})
    assert small == pytest.approx(own, abs=0.11)
    # The percent of the build changes the weight, never the rule: the whole item's 4 000 EHP is not in the minimum.
    other = _search(_generator(lines, base={"TotalDPS": 260.0, "TotalEHP": 9000.0}))[1]
    assert huge == pytest.approx(weighted_sum(other, {"explicit.phys": 100}), abs=0.11)


def test_mods_under_another_trade_prefix_are_not_counted() -> None:
    """The site lists fractured, desecrated and crafted mods under their own stat ids, not under ``explicit.``."""
    plain = _minimum(_search(_generator([_line("explicit.phys", 50)]))[1])
    tagged = _minimum(_search(_generator([
        _line("explicit.phys", 50), (_line("explicit.flat", 20), "fractured"),
        (_line("explicit.ias", 10), "desecrated"), (_line("explicit.life", 80), "crafted")]))[1])
    assert tagged == plain


def test_an_empty_slot_has_no_minimum() -> None:
    intent, body = _search(_generator(None, base={}, equipped_score=0.0), margin_pct=5)
    assert _minimum(body) is None
    minimum = intent["retrieval"]["minimum"]
    assert minimum["source"] == "NO_COUNTED_MODS" and minimum["beat_current"] is True
    assert intent["status"] == "READY"


def test_a_unique_counts_only_the_mods_the_search_weighs() -> None:
    gen = _generator([_line("explicit.phys", 60), "Nearby Enemies are Intimidated", "+3 to Level of all Melee Skills"],
                     rarity="UNIQUE", base={"TotalDPS": 2500.0})
    body = _search(gen)[1]
    assert _minimum(body) == pytest.approx(weighted_sum(body, {"explicit.phys": 60}), abs=0.11)
    special_only = _generator(["Nearby Enemies are Intimidated"], rarity="UNIQUE", base={"TotalDPS": 2500.0})
    intent, body = _search(special_only)
    assert _minimum(body) is None and intent["retrieval"]["minimum"]["source"] == "NO_COUNTED_MODS"


def test_a_stat_without_a_pob_weight_still_counts_when_the_search_weighs_it() -> None:
    body = _search(_generator([_line("explicit.ms", 25)]))[1]
    assert _minimum(body) == pytest.approx(weighted_sum(body, {"explicit.ms": 25}), abs=0.11)


def test_negative_rolls_lower_the_sum_like_on_the_trade_site() -> None:
    body = _search(_generator([_line("explicit.phys", 100), "-30 to maximum Life"]))[1]
    assert _minimum(body) == pytest.approx(weighted_sum(body, {"explicit.phys": 100, "explicit.life": -30}), abs=0.11)


def test_only_the_stats_that_fit_in_the_search_count() -> None:
    """The site can only add what the search names; a stat cut by the filter budget must not raise the bar."""
    stats = {f"explicit.s{i}": (f"#% increased Thing {chr(65 + i // 26)}{chr(65 + i % 26)}",
                                f"{{}}% increased Thing {chr(65 + i // 26)}{chr(65 + i % 26)}", 10,
                                {"TotalDPS": 100.0 - i}) for i in range(MAX_FILTERS + 10)}
    gen = _generator([v[1].format(10) for v in stats.values()], stats=stats)
    body = _search(gen)[1]
    sent = {f["id"] for f in body["query"]["stats"][0]["filters"]}
    assert len(sent) < len(stats)
    assert _minimum(body) <= weighted_sum(body, {k: 10 for k in stats})


def test_learned_weights_score_the_equipped_item_too() -> None:
    gen = _generator([_line(k, v) for k, v in THREE.items()])
    _, body = _search(gen, learned_weights={"explicit.phys": 1.0, "explicit.flat": 2.0, "explicit.ias": 0.0})
    assert _minimum(body) == pytest.approx(100 * 1.0 + 20 * 2.0, abs=0.11)


def test_without_per_mod_measurements_pobs_weights_use_the_same_rule() -> None:
    gen = _generator([_line("explicit.phys", 100), _line("explicit.life", 50)], per_mod=[])
    intent, body = _search(gen, margin_pct=10)
    assert intent["retrieval"]["source"] == "POB_TRADE_QUERY_GENERATOR"
    assert _minimum(body) == pytest.approx(150 * 1.10, abs=0.11)  # weights of 1.0 x the rolls, not PoB's 800


def test_switch_off_asks_for_nothing() -> None:
    intent, body = _search(_generator([_line("explicit.phys", 100)]), beat_current=False)
    assert _minimum(body) is None and intent["retrieval"]["minimum"]["source"] == "NO_MINIMUM"


def test_inputs_are_not_changed() -> None:
    gen = _generator([_line("explicit.phys", 100)])
    before = copy.deepcopy(gen)
    _search(gen, margin_pct=5)
    assert gen == before


def test_local_mods_match_the_item_line() -> None:
    """An item says "15% increased Attack Speed"; the trade stat says "(Local)"."""
    assert listing_values("15% increased Attack Speed", [
        {"trade_id": "explicit.ias", "text": "#% increased Attack Speed (Local)"}]) == {"explicit.ias": 15.0}


def test_page_text_says_what_the_minimum_is() -> None:
    gen = _generator([_line(k, v) for k, v in THREE.items()])
    intent, body = _search(gen, margin_pct=5)
    text = minimum_text(search_view(intent, gen))
    assert f"{_minimum(body):.0f}" in text and "+5%" in text and "current item" in text
    empty = _generator(None, base={}, equipped_score=0.0)
    assert minimum_text(search_view(_search(empty)[0], empty)).startswith("No minimum")
