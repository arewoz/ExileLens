"""UF-00: PoB's trade query generator, run headless through the trade_weights verb.

Pinned to the locally installed PoB2. Checks the acceptance list of UF-00: the build is left exactly
as it was, the same build gives the same weights, every archetype slot works (ring, minion helmet,
weapon set II, jewel socket), and without Data/QueryMods.lua the generator is never constructed.
No network: the module refuses to start the generator when it would download trade stats.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from exilelens.engine import Engine
from exilelens.errors import SlotInvalid, TradeWeightsFailed, TradeWeightsUnavailable
from exilelens.upgrade.item_class import shown_item_class
from exilelens.upgrade.trade_weights import parse_trade_weights

pytestmark = [pytest.mark.integration, pytest.mark.real_pob]

ROOT = Path(__file__).resolve().parents[2]
CORPUS = ROOT / "fixtures" / "builds" / "public_corpus"
LIFE01 = CORPUS / "life01_blood_mage_ember_fusillade.xml"
MINION = CORPUS / "core04_minion_actor.xml"
CASTER = ROOT / "fixtures" / "builds" / "core04_player_ring.xml"
ONEHAND = CORPUS / "core04_onehand_weapon.xml"
SWAP = CORPUS / "core04_weapon_swap.xml"
MIXED = CORPUS / "core04_mixed_hit_ailment.xml"
RING_WEIGHTS = [{"stat": "TotalDPS", "weight": 1.0}, {"stat": "TotalEHP", "weight": 0.5}]


def _assert_unchanged(before, after) -> None:
    assert after["raw"] == before["raw"]
    assert after["fingerprint_hash"] == before["fingerprint_hash"]


def _signature(result):
    return [(w["trade_id"], round(w["weight"], 9)) for w in result["weights"]]


def test_ring_weights_are_deterministic_and_leave_the_build_untouched(real_pob_engine) -> None:
    engine = real_pob_engine
    engine.load_build(LIFE01)
    before = engine.get_metrics()

    first = parse_trade_weights(engine.trade_weights("Ring 1", stat_weights=RING_WEIGHTS))
    second = parse_trade_weights(engine.trade_weights("Ring 1", stat_weights=RING_WEIGHTS))

    _assert_unchanged(before, engine.get_metrics())
    assert first["item_category_query"] == "accessory.ring"
    assert first["weights"] and _signature(first) == _signature(second)
    assert first["diagnostics"]["restore"]["ok"] is True
    assert second["diagnostics"]["generator_constructed"] is False  # cached per loaded build
    group = first["query"]["query"]["stats"][0]
    assert group["type"] == "weight" and group["filters"]
    assert first["query"]["sort"] == {"statgroup.0": "desc"}
    # PoB's default minimum is half the equipped item's PoB score. ExileLens uses neither (see the minimum test below).
    assert first["equipped_score"] > 0
    assert first["pob_minimum"] == pytest.approx(first["equipped_score"] * 0.5, rel=1e-6)
    assert engine.ping()["healthy"] is True


def test_upgrades_service_builds_a_link_from_the_real_build(real_pob_engine) -> None:
    """UF-01 service end to end: primary metric -> PoB weights -> intent -> link. The build is untouched."""
    from exilelens.upgrade.service import UpgradeSearchCache, compose_search, measure_slot, primary_from_engine
    from exilelens.upgrade.trade_link import decode_search_query

    engine = real_pob_engine
    engine.load_build(LIFE01)
    before = engine.get_metrics()
    primary = primary_from_engine(engine)
    fingerprint = primary.pop("fingerprint_hash")
    assert fingerprint == before["fingerprint_hash"] and primary["pob_field"]
    cache = UpgradeSearchCache()
    generator, cached = measure_slot(engine, slot="Ring 1", mode="BETTER_FOR_BUILD", primary=primary, cache=cache,
                                     fingerprint=fingerprint, pob_version="test")
    again, cached_again = measure_slot(engine, slot="Ring 1", mode="BETTER_FOR_BUILD", primary=primary, cache=cache,
                                       fingerprint=fingerprint, pob_version="test")
    assert cached is False and cached_again is True and again is generator
    composed = compose_search(generator, mode="BETTER_FOR_BUILD", build={"fingerprint_hash": fingerprint},
                              primary=primary, league="Standard")
    assert composed["view"]["status"] == "READY" and composed["url"]
    query = decode_search_query(composed["url"])  # the link also carries the sort
    assert composed["view"]["minimum_source"] == "EQUIPPED_ITEM_SUM"
    assert 0 < query["stats"][0]["value"]["min"] <= _own_sum(composed, generator)
    _assert_unchanged(before, engine.get_metrics())


def _own_sum(composed, generator) -> float:
    """What the trade site would show in its Sum column for the equipped item."""
    from exilelens.upgrade.mod_values import equipped_values
    from exilelens.upgrade.search_intent import weighted_sum

    values = equipped_values(generator, composed["intent"]["retrieval"]["weights"])
    assert values is not None, "the bridge reports the equipped item's explicit mods"
    return weighted_sum(composed["body"], values)


@pytest.mark.parametrize("build", [LIFE01, SWAP, CORPUS / "core04_bow_quiver.xml"], ids=lambda path: path.stem)
def test_the_equipped_item_always_passes_its_own_minimum(real_pob_engine, build) -> None:
    """MK-01: the minimum used to be PoB's measurement of the whole item, which no listing's Sum could reach."""
    from exilelens.upgrade.service import compose_search, measure_context, measure_slot, upgrade_slot_rows

    engine = real_pob_engine
    engine.load_build(build)
    before = engine.get_metrics()
    primary, _blob = measure_context(engine)
    with_minimum = 0
    for row in upgrade_slot_rows(engine.get_equipment()):
        try:
            generator, _cached = measure_slot(engine, slot=row["slot"], mode="BETTER_FOR_BUILD", primary=primary)
        except TradeWeightsFailed:
            continue  # PoB has no weighted search for this item type
        for margin in (0, 5, 20):
            composed = compose_search(generator, mode="BETTER_FOR_BUILD", build={}, primary=primary, league="Standard",
                                      margin_pct=margin, judge_profile="BALANCED")
            if composed["body"] is None:
                continue
            minimum = composed["body"]["query"]["stats"][0]["value"].get("min")
            own = _own_sum(composed, generator)
            if minimum is None:
                assert own <= 0, row["slot"]
                continue
            with_minimum += 1
            assert minimum <= own * (1 + margin / 100) + 1e-6, row["slot"]
    assert with_minimum > 0
    _assert_unchanged(before, engine.get_metrics())


def test_bloodmarked_only_stats_are_marked_and_left_out(real_pob_engine) -> None:
    """PoB tests Mageblood's "Legacy of ..." like an ordinary belt affix; the ranking and the search must not."""
    engine = real_pob_engine
    engine.load_build(CORPUS / "core04_bow_quiver.xml")
    before = engine.get_metrics()
    payload = engine.trade_weights("Belt", stat_weights=RING_WEIGHTS)
    tested = payload["axes"]["per_mod"]
    legacy = [m for m in tested if str(m.get("line") or "").startswith("Legacy of ")]
    assert len(legacy) > 1, "this PoB release no longer tests Legacy mods on belts"
    assert {m.get("source") for m in legacy} == {"bloodmarked"}
    life = [m for m in tested if str(m.get("line") or "").endswith(" to maximum Life")]
    assert life and all(m.get("source") is None for m in life), "ordinary affixes stay"

    special = {m["trade_id"] for m in tested if m.get("source") == "bloodmarked"}
    parsed = parse_trade_weights(payload)
    assert parsed["weights"] and parsed["axes"]["per_mod"]
    assert not special & {w["trade_id"] for w in parsed["weights"]}
    assert not special & {m["trade_id"] for m in parsed["axes"]["per_mod"]}
    assert not special & {f["id"] for f in parsed["query"]["query"]["stats"][0]["filters"]}
    _assert_unchanged(before, engine.get_metrics())


def test_minion_helmet_and_jewel_socket(real_pob_engine) -> None:
    engine = real_pob_engine
    engine.load_build(MINION)
    weights = [{"stat": "MinionCombinedDPS", "weight": 1.0}, {"stat": "TotalEHP", "weight": 0.5}]

    helmet = parse_trade_weights(engine.trade_weights("Helmet", stat_weights=weights))
    jewel = parse_trade_weights(engine.trade_weights("Jewel 11184", stat_weights=weights))

    assert helmet["item_category_query"] == "armour.helmet" and helmet["weights"]
    assert helmet["stat_weights"][0]["stat"] == "MinionCombinedDPS"
    assert jewel["item_category"] == "BaseJewel" and jewel["weights"]


@pytest.mark.parametrize(
    ("base", "categories", "item_class"),
    [
        ("Tawhoan Tower Shield", {"armour.towershield", "armour.shield"}, "Tower Shields"),
        ("Blazon Crest Shield", {"armour.crestshield", "armour.shield"}, "Crest Shields"),
        ("Leather Buckler", {"armour.buckler", "armour.shield"}, "Bucklers"),
        ("Baroque Targe", {"armour.shield"}, "Targes"),
    ],
)
def test_every_shield_class_is_searched_as_a_shield(real_pob_engine, tmp_path, base, categories, item_class) -> None:
    """PoB 0.28.0 has one item type per shield class (one "Shield" before) and files a Targe under the foci."""
    text = ONEHAND.read_text(encoding="utf-8")
    assert "\nTawhoan Tower Shield\n" in text
    build = tmp_path / "shield.xml"
    build.write_text(text.replace("\nTawhoan Tower Shield\n", f"\n{base}\n"), encoding="utf-8")
    engine = real_pob_engine
    engine.load_build(build)

    shield = parse_trade_weights(engine.trade_weights("Weapon 2", stat_weights=RING_WEIGHTS))

    assert shield["current_item"]["base"] == base
    assert shield["weights"]
    # PoB 0.28.0 ships no ordinary shield modifiers in QueryMods.lua; the module takes them from PoB's modifier list.
    tested = {row["text"] for row in shield["axes"]["per_mod"] if row["group"] == "Explicit"}
    assert len(tested) >= 30 and {"# to maximum Life", "#% to Fire Resistance", "#% to maximum Block chance"} <= tested
    assert shield["item_category_query"] in categories
    assert shield["query"]["query"]["filters"]["type_filters"]["filters"]["category"]["option"] == shield["item_category_query"]
    assert shown_item_class(shield["item_category_query"], shield["current_item"]) == item_class


def test_a_quarterstaff_is_searched_with_its_ordinary_modifiers(real_pob_engine, tmp_path) -> None:
    """PoB 0.28.0 lists 13 of the 51 explicit quarterstaff modifiers of this search; the rest come from its modifier list."""
    engine = real_pob_engine
    engine.load_build(CASTER)
    staff = next(row for row in engine.get_equipment()["equipment"] if isinstance(row, dict) and row["slot"] == "Weapon 1")
    pole = "\nRarity: RARE\nTest Pole\nCrackling Quarterstaff\nItem Level: 80\nImplicits: 0\n+50 to Strength\n"

    def swap(match: re.Match[str]) -> str:
        return match[1] + pole + match[3] if staff["base_name"] in match[2] else match[0]

    build = tmp_path / "quarterstaff.xml"
    build.write_text(re.sub(r"(<Item [^>]*>)(.*?)(<)", swap, CASTER.read_text(encoding="utf-8"), flags=re.S), encoding="utf-8")
    engine.load_build(build)
    before = engine.get_metrics()

    result = parse_trade_weights(engine.trade_weights("Weapon 1", stat_weights=RING_WEIGHTS))

    assert result["current_item"]["base"] == "Crackling Quarterstaff"
    assert result["item_category_query"] == "weapon.warstaff"
    assert sum(1 for row in result["axes"]["per_mod"] if row["group"] == "Explicit") >= 45
    assert result["weights"]
    _assert_unchanged(before, engine.get_metrics())


def test_weapon_set_two_resolves_the_physical_swap_slot(real_pob_engine) -> None:
    engine = real_pob_engine
    engine.load_build(SWAP)
    before = engine.get_metrics()

    weapon = parse_trade_weights(engine.trade_weights("Weapon 1", stat_weights=[{"stat": "PoisonDPS", "weight": 1.0}]))

    assert weapon["slot"] == "Weapon 1"
    assert weapon["physical_slot"] == "Weapon 1 Swap"
    assert weapon["weights"]
    _assert_unchanged(before, engine.get_metrics())


def test_unknown_slot_is_a_typed_error_and_the_worker_stays_healthy(real_pob_engine) -> None:
    engine = real_pob_engine
    engine.load_build(LIFE01)
    with pytest.raises(SlotInvalid):
        engine.trade_weights("Ring 9")
    assert engine.ping()["healthy"] is True


_HIDE_QUERYMODS = """
UF_TEST = { constructed = 0, io_open = io.open, new = new }
io.open = function(path, ...)
    if tostring(path):gsub("\\\\", "/"):match("Data/QueryMods%.lua$") then return nil, "hidden by test" end
    return UF_TEST.io_open(path, ...)
end
new = function(name, ...)
    if name == "TradeQueryGenerator" then UF_TEST.constructed = UF_TEST.constructed + 1 end
    return UF_TEST.new(name, ...)
end
"""
_UNHIDE_AND_ASSERT_NOT_CONSTRUCTED = """
io.open = UF_TEST.io_open
new = UF_TEST.new
assert(UF_TEST.constructed == 0, "TradeQueryGenerator was constructed without QueryMods")
"""


def test_missing_querymods_refuses_before_constructing_the_generator(pob_config) -> None:
    # A fresh in-process engine: its generator cache is empty, and its Lua state can be patched
    # without touching the PoB folder.
    with Engine(pob_config, use_subprocess=False) as engine:
        engine.load_build(LIFE01)
        host = engine._session.host
        host._dostring(_HIDE_QUERYMODS, "hide QueryMods")
        try:
            with pytest.raises(TradeWeightsUnavailable) as raised:
                engine.trade_weights("Ring 1")
        finally:
            host._dostring(_UNHIDE_AND_ASSERT_NOT_CONSTRUCTED, "unhide QueryMods")
        assert raised.value.reason == "QUERYMODS_MISSING"
        assert engine.ping()["healthy"] is True
        # With the file visible again the same session works: the refusal left nothing behind.
        assert parse_trade_weights(engine.trade_weights("Ring 1"))["weights"]


# PoB 0.26.0 gives LIFE01's Ember Fusillade an ignite of its own (IgniteDPS 0 -> 21.8k), so its primary is
# already CombinedDPS and emptying Ring 2 no longer changes the damage type. The "depends on it" branch is
# covered by tests/test_uf02_uf05_upgrade_session.py; no corpus build exercises it on PoB 0.26.0.
@pytest.mark.parametrize("build, expect_depends", [(LIFE01, False), (MIXED, False)])
def test_uf05_depends_on_it_is_a_change_of_measured_damage_type(real_pob_engine, build, expect_depends) -> None:
    """UF-05 decision 7, on the real build: the slot map flags "depends on it" only when PoB measures a different
    primary damage type with the slot empty. One generator pass; the build is left untouched."""
    from exilelens.upgrade.service import measure_context, measure_slot
    from exilelens.upgrade.slot_map import STAND_OUT_DEPENDS, primary_fields, slot_opportunity

    engine = real_pob_engine
    engine.load_build(build)
    before = engine.get_metrics()
    primary, blob = measure_context(engine)
    primary.pop("fingerprint_hash")
    generator, _cached = measure_slot(engine, slot="Ring 2", mode="BETTER_FOR_BUILD", primary=primary)
    fields = primary_fields(blob, generator)
    row = slot_opportunity(generator, slot_row={"slot": "Ring 2", "label": "Ring 2", "item_name": "Current ring"},
                           fields=fields)
    _assert_unchanged(before, engine.get_metrics())
    assert fields["base_field"] == primary["pob_field"]
    assert (row["kind"] == STAND_OUT_DEPENDS) is expect_depends
    # Measured 2026-11-12 (PoB 0.25.0): LIFE01 Ring 2 TotalDPS -> CombinedDPS with the ring removed.
    # Measured 2026-12-14 (PoB 0.26.0): LIFE01 stays CombinedDPS; CORE04 mixed stays CombinedDPS.
