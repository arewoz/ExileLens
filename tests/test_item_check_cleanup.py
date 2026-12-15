"""Small Item Check corrections from the 1.1.6 review (no PoB).

Sections
  1. chaos cap      - the risk line and the "keep current" reason name it and never call it more than Medium
  2. metadata       - quality, requirements and base type of real Copy Item text (IC-06)
  3. flasks         - a whole flask is refused as a flask, a belt that mentions flasks is not (IC-09)
  4. requirements   - the item-impact contract reads the fields the bridge sends (IC-10)
  5. one verdict    - `comparison["verdict"]` is the public verdict; stored names of older versions still open (IC-12)
  6. ceilings       - every guardrail ceiling is tied to its verdict band
  7. off-hand       - a two-hander that clears a second weapon says so (IC-11)
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from exilelens.items import guardrails
from exilelens.items.baseline_item import resolve_candidate_item
from exilelens.items.decision import build_decision_summary, derive_swap_risk
from exilelens.items.evaluation import evaluate_item
from exilelens.items.evaluation_outcome import classify_score_verdict
from exilelens.items.item_impact import interpret_item_impact
from exilelens.items.loot_review import LootCategory, categorize_loot
from exilelens.items.metadata import LightweightItemMetadata, parse_lightweight_metadata
from exilelens.items.persistent_history import PersistentItemHistory
from exilelens.items.pob_parse import PobParseResult
from exilelens.items.ranking import enrich_slot_comparison, rank_slot_comparisons
from exilelens.items.raw_input import RawItemInput
from exilelens.items.recognition import ItemClassification, recognize_input
from exilelens.items.value_profiles import SCORE_SCALE
from exilelens.error_catalog.refusals import is_expected_refusal
from exilelens.errors import ItemUnsupported
from exilelens.price_check.comparable_query import build_search_query, listing_matches_query
from tests.bridge_recording import BUILD
from tests.fake_engine import FakeEngine
from tests.test_verdict_consistency_policy import _comparison, _damage, _metrics, _resist, _result

pytestmark = pytest.mark.itemcheck


# =========================================================================== 1. chaos cap


def _chaos_cap_lost(**changes: float) -> dict[str, Any]:
    before = _metrics(**_resist("Chaos", 75.0))
    return enrich_slot_comparison(_comparison("Amulet", before, {**_resist("Chaos", 60.0), **changes}))


def test_a_lost_chaos_cap_alone_is_a_named_medium_risk() -> None:
    risk = derive_swap_risk(_chaos_cap_lost())
    assert risk["level"] == "MEDIUM"
    assert "chaos resistance cap loss" in risk["detail"]


def test_a_lost_chaos_cap_does_not_raise_a_medium_risk_to_high() -> None:
    plain = enrich_slot_comparison(_comparison("Amulet", _metrics(**_resist("Chaos", 75.0)), _damage(0.8)))
    worse = _chaos_cap_lost(**_damage(0.8))
    assert worse["evaluation_outcome"]["verdict"] == plain["evaluation_outcome"]["verdict"] == "MEANINGFUL_DOWNGRADE"
    limited = {"state": "LIMITED"}
    for coverage in (None, limited):
        assert derive_swap_risk(plain, offense_coverage=coverage)["level"] == "MEDIUM"
        risk = derive_swap_risk(worse, offense_coverage=coverage)
        assert risk["level"] == "MEDIUM" and "chaos resistance cap loss" in risk["detail"]


def test_an_elemental_cap_is_still_a_high_risk_with_or_without_chaos() -> None:
    before = _metrics(**_resist("Chaos", 75.0), **_resist("Fire", 75.0))
    fire = {**_damage(0.8), **_resist("Fire", 60.0)}
    for changes in (fire, {**fire, **_resist("Chaos", 60.0)}):
        risk = derive_swap_risk(enrich_slot_comparison(_comparison("Amulet", before, changes)))
        assert risk["level"] == "HIGH" and "resistance cap loss" in risk["detail"]


def test_build_breaking_states_keep_their_high_risk_next_to_a_lost_chaos_cap() -> None:
    row = _chaos_cap_lost(ManaPerSecondCost=500.0)
    assert row["evaluation_outcome"]["verdict"] == "NOT_VIABLE"
    assert derive_swap_risk(row)["level"] == "HIGH"


def test_the_reason_to_keep_the_item_names_chaos_and_does_not_lead() -> None:
    reasons = build_decision_summary(_chaos_cap_lost(**_damage(0.8))).keep_current_reasons
    assert [item.code for item in reasons] == ["KEEP_CURRENT_DAMAGE", "KEEP_CURRENT_CHAOS_CAP"]
    assert reasons[1].explanation == "Current item keeps the chaos resistance cap"
    assert reasons[1].severity == "medium"


def test_the_reason_to_keep_an_elemental_cap_is_unchanged() -> None:
    before = _metrics(**_resist("Chaos", 75.0), **_resist("Fire", 75.0))
    row = enrich_slot_comparison(_comparison("Amulet", before, {**_resist("Fire", 60.0), **_resist("Chaos", 60.0)}))
    (reason,) = build_decision_summary(row).keep_current_reasons
    assert (reason.code, reason.severity) == ("KEEP_CURRENT_CAP", "critical")
    assert reason.explanation == "Current item keeps a resistance cap the candidate would break"


def test_an_upgrade_that_loses_the_chaos_cap_is_not_contradicted_by_its_risk_line() -> None:
    before = _metrics(**_resist("Chaos", 75.0))
    shown = _result(_comparison("Amulet", before, {**_damage(1.2), **_resist("Chaos", 70.0)}))["presentation"]
    assert shown["verdict"] == "MEANINGFUL_UPGRADE"
    assert shown["risk_summary"]["level"] == "MEDIUM"
    assert "chaos" in shown["risk_summary"]["label"]
    assert shown["why_not_upgrade"] == []


# =========================================================================== 2. metadata

MAGIC = """Item Class: Rings
Rarity: Magic
Vile Sapphire Ring of the Fox
--------
Requires: Level 20
--------
Item Level: 30
--------
+25% to Cold Resistance (implicit)
--------
+10 to Dexterity
"""
NORMAL = """Item Class: Body Armours
Rarity: Normal
Superior Vaal Cuirass
--------
Quality: +20% (augmented)
Armour: 300 (augmented)
--------
Requires: Level 45, 80 Str
--------
Sockets: S S
--------
Item Level: 50
"""
UNIDENTIFIED = """Item Class: Helmets
Rarity: {rarity}
Iron Hat
--------
Armour: 20
--------
Item Level: 12
--------
Unidentified
"""
RARE = """Item Class: Body Armours
Rarity: Rare
Doom Shell
Vaal Cuirass
--------
Quality: +12% (augmented)
Armour: 300
--------
Requires: Level 45, 80 Str
--------
Item Level: 50
--------
+80 to maximum Life
"""
FLASK = """Item Class: Life Flasks
Rarity: Magic
Seething Ultimate Life Flask of the Abundant
--------
Quality: +20% (augmented)
Recovers 920 Life over 3 Seconds
Consumes 10 of 75 Charges on use
Currently has 75 Charges
--------
Requires: Level 60
--------
Item Level: 81
--------
40% more Life Recovery
Instant Recovery
"""


def _meta(text: str) -> LightweightItemMetadata:
    return parse_lightweight_metadata(RawItemInput.from_text(text))


@pytest.mark.parametrize("text, name, base, quality, requirement", [
    pytest.param(MAGIC, "Vile Sapphire Ring of the Fox", "Sapphire Ring", None, "Level 20", id="magic"),
    pytest.param(NORMAL, "Superior Vaal Cuirass", "Vaal Cuirass", 20, "Level 45, 80 Str", id="normal"),
    pytest.param(RARE, "Doom Shell", "Vaal Cuirass", 12, "Level 45, 80 Str", id="rare"),
    pytest.param(FLASK, "Seething Ultimate Life Flask of the Abundant", "Ultimate Life Flask", 20, "Level 60", id="flask"),
])
def test_copied_items_give_their_base_quality_and_requirements(
    text: str, name: str, base: str, quality: int | None, requirement: str,
) -> None:
    meta = _meta(text)
    assert (meta.name, meta.base_type, meta.category) == (name, base, base)
    assert meta.quality == quality
    assert meta.requirements["text"] == requirement


@pytest.mark.parametrize("rarity", ["Magic", "Rare", "Unique"])
def test_an_unidentified_item_is_named_by_its_base(rarity: str) -> None:
    meta = _meta(UNIDENTIFIED.format(rarity=rarity))
    assert (meta.name, meta.base_type, meta.identified) == ("Iron Hat", "Iron Hat", False)
    assert ["Armour: 20"] in meta.raw_sections


def test_the_older_spellings_still_parse() -> None:
    meta = _meta("Rarity: RARE\nDoom Shell\nVaal Cuirass\nQuality: 20\nLevelReq: 45\nImplicits: 0\n+80 to maximum Life")
    assert (meta.name, meta.base_type, meta.quality) == ("Doom Shell", "Vaal Cuirass", 20)
    assert meta.requirements == {"level": 45, "implicits": 0}
    assert _meta("Rarity: Rare\nA\nB\n--------\nRequirements: Level 5").requirements["text"] == "Level 5"


def test_path_of_building_text_of_a_magic_item_has_no_section_breaks() -> None:
    meta = _meta("Rarity: MAGIC\nHeavy Runeforged Fists of Stone of the Fox\nItem Level: 80\nImplicits: 0\n+10 to Dexterity")
    assert meta.base_type == "Runeforged Fists of Stone"


def test_a_state_line_is_not_read_as_the_base() -> None:
    meta = parse_lightweight_metadata(RawItemInput(raw_text="Rarity: Magic\nRuby Ring\nUnidentified\nCorrupted"))
    assert (meta.name, meta.base_type, meta.identified, meta.corrupted) == ("Ruby Ring", "Ruby Ring", False, True)


def test_an_unknown_magic_base_is_left_to_path_of_building() -> None:
    """No base is better than a wrong one: every reader falls back to the base PoB resolved."""
    meta = _meta(MAGIC.replace("Sapphire Ring", "Unheard Circlet"))
    assert meta.base_type is None and meta.category is None
    pob = {"parse_ok": True, "category": "Ring", "identity": {"base_name": "Unheard Circlet", "rarity": "MAGIC"}}
    assert PobParseResult.from_engine(pob, meta).mismatches == []
    candidate = resolve_candidate_item(metadata=meta, pob_parse=pob, product_slot="RING_1", pob_slot="Ring 1")
    assert (candidate.base_type, candidate.category) == ("Unheard Circlet", "Ring")


def test_an_unreadable_base_list_does_not_fail_the_item(monkeypatch) -> None:
    from exilelens.filters import verified_bases

    def broken() -> dict[str, str]:
        raise ValueError("PoE2 base-item snapshot is incomplete")

    monkeypatch.setattr(verified_bases, "load_pob_bases", broken)
    assert _meta(MAGIC).base_type is None
    assert _meta(RARE).base_type == "Vaal Cuirass"


def test_the_parsed_base_agrees_with_path_of_building() -> None:
    for text, base in ((MAGIC, "Sapphire Ring"), (NORMAL, "Vaal Cuirass"), (UNIDENTIFIED.format(rarity="Rare"), "Iron Hat")):
        meta = _meta(text)
        pob = {"parse_ok": True, "identity": {"base_name": base, "rarity": meta.rarity}}
        assert PobParseResult.from_engine(pob, meta).mismatches == []


def test_the_price_query_searches_the_real_base() -> None:
    query = build_search_query(MAGIC)
    assert query.base_type == "Sapphire Ring"
    assert listing_matches_query(MAGIC.replace("Vile ", "").replace(" of the Fox", ""), query)
    assert not listing_matches_query(MAGIC.replace("Sapphire Ring", "Ruby Ring"), query)


# =========================================================================== 3. flasks


@pytest.mark.parametrize("text", [
    pytest.param(FLASK, id="copied"),
    pytest.param(FLASK.split("\n", 1)[1], id="no-class-line"),
    pytest.param("Item Class: Mana Flasks\nRarity: Normal\nUltimate Mana Flask\n--------\nItem Level: 60", id="normal"),
])
def test_a_flask_is_refused_as_a_flask(text: str) -> None:
    assert recognize_input(RawItemInput.from_text(text)).classification is ItemClassification.FLASK
    with pytest.raises(ItemUnsupported, match="flask items are not supported") as refused:
        evaluate_item(text, FakeEngine.replaying_bridge(), build_path=str(BUILD), context="MAP")
    assert is_expected_refusal(refused.value)


def test_a_belt_that_mentions_flasks_is_equipment() -> None:
    belt = "Item Class: Belts\nRarity: Magic\nHeavy Belt of Flasks\nQuality: +20%\n20% increased Flask Charges gained"
    for text in (belt, belt.split("\n", 1)[1]):
        assert recognize_input(RawItemInput.from_text(text)).classification is ItemClassification.EQUIPMENT


# =========================================================================== 4. requirements


def _constraints(before: dict[str, float], after: dict[str, float]) -> dict[str, Any]:
    row = enrich_slot_comparison(_comparison("Amulet", before, after))
    return {(item["code"], item["metric"]): item for item in row["evaluation_outcome"]["item_impact"]["constraints"]}


def test_the_impact_contract_measures_the_requirement_the_bridge_sends() -> None:
    before = _metrics(ReqStr=90.0, ReqDex=0.0, ReqInt=50.0)
    rows = _constraints(before, {"Str": 80.0})
    strength = rows[("ATTRIBUTE_REQUIREMENT", "strength")]
    assert (strength["support"], strength["status"], strength["critical"]) == ("MEASURED", "BROKEN", True)
    assert strength["detail"] == "Strength requirement not met (80/90)"
    assert rows[("ATTRIBUTE_REQUIREMENT", "intelligence")]["status"] == "SATISFIED"
    assert ("ATTRIBUTE_REQUIREMENT", "dexterity") not in rows        # nothing asks for it
    assert rows[("ATTRIBUTE_REQUIREMENT_LOST", "")]["support"] == "MEASURED"


def test_a_shortfall_the_build_already_had_is_not_held_against_the_item() -> None:
    before = _metrics(Str=80.0, ReqStr=90.0)
    assert _constraints(before, {})[("ATTRIBUTE_REQUIREMENT", "strength")]["critical"] is False
    assert _constraints(before, {"Str": 70.0})[("ATTRIBUTE_REQUIREMENT", "strength")]["critical"] is True


def test_attributes_of_an_older_passive_tree_are_not_measured_requirements() -> None:
    before = _metrics(ReqStr=90.0, PobTreeVersion=5.0)
    strength = _constraints(before, {"Str": 80.0})[("ATTRIBUTE_REQUIREMENT", "strength")]
    assert (strength["support"], strength["status"], strength["critical"]) == ("UNMEASURED", "UNKNOWN", False)


def test_no_requirement_fields_mean_no_requirement_rows() -> None:
    impact = interpret_item_impact({}, {}, {"Str": 10.0}, {"Str": 5.0})
    assert impact.constraints == ()


# =========================================================================== 5. one verdict


@pytest.mark.parametrize("changes, verdict", [
    pytest.param({}, "SIDEGRADE", id="no-change"),
    pytest.param(_damage(1.2), "MEANINGFUL_UPGRADE", id="damage"),
    pytest.param(_damage(0.8), "MEANINGFUL_DOWNGRADE", id="damage-loss"),
    pytest.param({"ManaPerSecondCost": 500.0}, "NOT_VIABLE", id="mana"),
])
def test_the_comparison_carries_only_the_public_verdict(changes: dict[str, float], verdict: str) -> None:
    row = enrich_slot_comparison(_comparison("Amulet", _metrics(), changes))
    assert row["verdict"] == row["evaluation_outcome"]["verdict"] == verdict
    assert row["verdict_explanation"] == row["evaluation_outcome"]["verdict_reason"]


def test_a_score_of_zero_ranks_below_every_other_score() -> None:
    rows = []
    for slot, rating in (("Ring 1", 0.0), ("Ring 2", 20.0)):
        row = enrich_slot_comparison(_comparison(slot, _metrics(), _damage(0.5)))
        row["value"].update(rating=rating, raw_rating=rating)
        rows.append(row)
    ranking = rank_slot_comparisons(rows, skip_enrich=True)
    assert [row["pob_slot"] for row in ranking["slot_comparisons"]] == ["Ring 2", "Ring 1"]


def test_comparisons_stored_without_an_outcome_still_rank_by_their_old_verdict() -> None:
    old = [{"pob_slot": slot, "verdict": verdict, "metric_profile": {"ehp": {}}, "value": {}}
           for slot, verdict in (("Ring 1", "STRONG_DOWNGRADE"), ("Ring 2", "CLEAR_UPGRADE"))]
    ranking = rank_slot_comparisons(old, skip_enrich=True)
    assert ranking["recommendation"]["pob_slot"] == "Ring 2"
    assert ranking["pareto"]["status"] == "DOMINATES"


@pytest.mark.parametrize("stored", ["STRONG_UPGRADE", "TRADEOFF", "NO_CHANGE", "STRONG_DOWNGRADE"])
def test_history_written_by_an_older_version_opens(tmp_path, stored: str) -> None:
    path = tmp_path / "item_history.json"
    path.write_text(json.dumps({"limit": 50, "seen": {}, "entries": [
        {"id": "a", "content_hash": "h", "baseline_identity": "b", "item_name": "Old Ring", "verdict": stored},
    ]}), encoding="utf-8")
    history = PersistentItemHistory(path=path)
    assert [row["verdict"] for row in history.entries()] == [stored]
    entry = history.record(
        {"raw_input": {"content_hash": "new"}, "recommendation": enrich_slot_comparison(
            _comparison("Amulet", _metrics(), _damage(1.2)))},
        identity="b",
    )
    assert entry["verdict"] == "MEANINGFUL_UPGRADE" and len(history.entries()) == 2
    assert history.flush()
    assert isinstance(categorize_loot(stored), LootCategory)


@pytest.mark.parametrize("damage, best", [(1.2, "better"), (0.8, "same")])
def test_market_and_gear_categories_read_the_public_verdict(damage: float, best: str) -> None:
    from exilelens.gear.categories import MEANINGFUL_VERDICTS as GEAR
    from exilelens.market.categories import MEANINGFUL_VERDICTS as MARKET

    verdict = enrich_slot_comparison(_comparison("Amulet", _metrics(), _damage(damage)))["verdict"]
    assert (verdict in GEAR) is (verdict in MARKET) is (best == "better")


# =========================================================================== 6. ceilings


@pytest.mark.parametrize("ceiling, verdict, next_edge", [
    (guardrails.MINOR_UPGRADE_CEILING, "MINOR_UPGRADE", SCORE_SCALE.useful),
    (guardrails.SIDEGRADE_CEILING, "SIDEGRADE", SCORE_SCALE.minor_upgrade),
    (guardrails.CAP_LOSS_DOWNGRADE_CEILING, "MINOR_DOWNGRADE", None),
    (guardrails.NOT_VIABLE_CEILING, "MEANINGFUL_DOWNGRADE", None),
])
def test_a_ceiling_sits_in_the_band_it_is_named_after(ceiling: float, verdict: str, next_edge: float | None) -> None:
    assert classify_score_verdict(ceiling).value == verdict
    if next_edge is not None:
        assert 0 < next_edge - ceiling <= 1.0


def test_the_other_ceilings_are_the_band_edges_themselves() -> None:
    assert guardrails.CAP_LOSS_DOWNGRADE_CEILING == SCORE_SCALE.minor_downgrade
    assert guardrails.NOT_VIABLE_CEILING == SCORE_SCALE.severe
    assert SCORE_SCALE.useful < guardrails.LEGACY_MILD_DEFICIT_CEILING < SCORE_SCALE.strong


def test_every_rule_uses_a_ceiling_of_its_kind() -> None:
    named = {guardrails.MINOR_UPGRADE_CEILING, guardrails.SIDEGRADE_CEILING, guardrails.LEGACY_MILD_DEFICIT_CEILING}
    for rule in guardrails.GUARDRAIL_RULES.values():
        if rule.not_viable:
            assert rule.score_ceiling <= guardrails.NOT_VIABLE_CEILING, rule.code
        else:
            assert rule.score_ceiling in named, rule.code


# =========================================================================== 7. off-hand


def _two_hander_check(offhand_type: str, *, cleared: bool) -> dict[str, Any]:
    """The recorded ring check, edited into a two-hander tried in Weapon 1 next to a filled Weapon 2."""
    engine = FakeEngine.replaying_bridge()

    def parse(answer: dict[str, Any]) -> None:
        answer["compatible_slots"] = ["Weapon 1"]
        answer["item"].update(type="Two Hand Mace", two_hand=True)

    def equipment(answer: dict[str, Any]) -> None:
        answer["equipment"] = [row for row in answer["equipment"] if row.get("slot") != "Weapon 2"] + [{
            "slot": "Weapon 2", "physical_slot": "Weapon 2", "equipped": True, "type": offhand_type,
            "name": "Old Off-hand", "base_name": "Old Base", "raw": "Rarity: RARE\nOld Off-hand\nOld Base",
        }]

    def measured(answer: dict[str, Any]) -> None:
        row = answer["slots"][0]
        row["slot"] = "Weapon 1"
        row["candidate"]["equipment"]["Weapon 2"] = "" if cleared else "Rarity: RARE\nOld Off-hand\nOld Base"
        answer["slots"] = [row]

    engine.bridge_edits = {"parse_item": parse, "get_equipment": equipment}
    for method in ("evaluate_item_slots", "evaluate_item_slots_deferred"):
        engine.bridge_edits[method] = measured
    return evaluate_item(RARE, engine, build_path=str(BUILD), context="MAP")


@pytest.mark.parametrize("offhand_type", ["One Hand Mace", "Sceptre", "Shield"])
def test_a_two_hander_names_whatever_it_removes_from_the_other_hand(offhand_type: str) -> None:
    result = _two_hander_check(offhand_type, cleared=True)
    assert result["paired_offhand_cleared"] is True
    assert result["presentation"]["paired_offhand_name"] == "Old Off-hand"


def test_a_second_weapon_that_stays_is_not_reported_as_removed() -> None:
    result = _two_hander_check("Two Hand Mace", cleared=False)        # Giant's Blood
    assert result["paired_offhand_cleared"] is False
    assert result["paired_offhand_name"] == ""
