"""Weapon analysis stage 2 on real PoB: weapons are measured with weapon-local tests in their own weapon set, the
bridge's weapon-set candidate path restores the build exactly, and other sets are measured without changing it."""

from __future__ import annotations

from pathlib import Path

import pytest

from exilelens.analysis.catalog import WEAPON_PROBES
from exilelens.analysis.pipeline import analyze_build

ROOT = Path(__file__).resolve().parents[2]
CORPUS = ROOT / "fixtures" / "builds" / "public_corpus"
MELEE_BUILD = CORPUS / "core04_melee_weapon.xml"  # one weapon set, a two-hand melee weapon
WEAPON_SWAP_BUILD = CORPUS / "core04_weapon_swap.xml"  # weapon set II active (bow + quiver), set I holds other gear
pytestmark = [pytest.mark.integration, pytest.mark.real_pob, pytest.mark.itemcheck]

_STATUSES = {"ok", "NO_SIGNAL", "REJECTED", "UNSUPPORTED_PROBE"}


def _state(engine) -> tuple[str, int, dict[str, str]]:
    context = engine.get_weapon_set_context()
    return (str(engine.get_metrics()["fingerprint_hash"]), int(context["weapon_set"]),
            dict(context.get("physical_weapons") or {}))


def test_candidate_in_the_other_weapon_set_is_measured_and_restored(real_pob_engine) -> None:
    real_pob_engine.load_build(WEAPON_SWAP_BUILD)
    before = _state(real_pob_engine)
    active = before[1]
    other = 1 if active == 2 else 2
    raw = before[2].get("Weapon 1" if other == 1 else "Weapon 1 Swap") or ""
    assert raw.strip(), "the inactive set must hold a weapon in this fixture"

    result = real_pob_engine.evaluate_candidate("Weapon 1", raw + "\n+50 to maximum Mana\n", weapon_set=other)

    assert result.get("status") != "UNAVAILABLE", result
    assert int(result["requested_weapon_set"]) == other
    assert result["restore"]["pass"] is True
    # This build runs at 1 Life, so Mana shows that the line reached the inactive set's weapon.
    assert float(result["candidate"]["metrics"]["Mana"]) > float(result["baseline"]["metrics"]["Mana"])
    assert _state(real_pob_engine) == before  # same build, same active set, same physical weapons


def test_a_set_beyond_the_builds_weapon_sets_is_refused_and_nothing_changes(real_pob_engine) -> None:
    """The bridge refuses a set the build does not have (Analyze Build only asks for sets up to the build's count)."""
    from exilelens.errors import CalcFailed

    real_pob_engine.load_build(MELEE_BUILD)
    before = _state(real_pob_engine)
    count = int(real_pob_engine.get_weapon_set_context()["weapon_set_count"])
    if count >= 3:
        pytest.skip("this PoB build has three weapon sets")
    with pytest.raises(CalcFailed, match="weapon_set must be"):
        real_pob_engine.evaluate_candidate("Weapon 1", "Rarity: RARE\nX\nY\n", weapon_set=3)
    assert _state(real_pob_engine) == before


def test_analyze_build_measures_the_weapon_with_weapon_local_tests(real_pob_engine, pob_config) -> None:
    result = analyze_build(real_pob_engine, build_path=str(MELEE_BUILD), pob_path=str(pob_config.pob_path))
    row = next(row for row in result["slots"] if row["pob_slot"] == "Weapon 1")
    assert row["weapon"] is True and row["analysis_limited"] is False, row.get("limited_reason")
    probes = {probe["probe_id"]: probe for probe in row["probes"]}
    assert probes and set(probes) <= set(WEAPON_PROBES), sorted(probes)
    assert {"WEAPON_ADDED_PHYSICAL", "WEAPON_ATTACK_SPEED", "WEAPON_MELEE_LEVELS"} <= set(probes), sorted(probes)
    assert not {"WEAPON_SPELL_MORE", "WEAPON_CAST_SPEED", "WEAPON_MINION_LEVELS"} & set(probes)
    assert all(probe["status"] in _STATUSES for probe in probes.values())
    assert probes["WEAPON_ADDED_PHYSICAL"]["status"] == "ok"
    assert probes["WEAPON_ADDED_PHYSICAL"]["offense_percent"] > 0  # a melee hit build gains from flat physical
    assert "weapon_sets" not in result or all(r["weapon_set"] != 1 for r in result["weapon_sets"])


def test_analyze_build_measures_the_inactive_weapon_set_without_changing_the_build(real_pob_engine, pob_config) -> None:
    real_pob_engine.load_build(WEAPON_SWAP_BUILD)
    before = _state(real_pob_engine)
    result = analyze_build(real_pob_engine, build_path=str(WEAPON_SWAP_BUILD), pob_path=str(pob_config.pob_path))
    active = next(row for row in result["slots"] if row["pob_slot"] == "Weapon 1")
    assert active["weapon_set"] == before[1] and active["weapon_set_active"] is True
    assert active["analysis_limited"] is False, active.get("limited_reason")

    other = [row for row in result.get("weapon_sets") or [] if row["pob_slot"] == "Weapon 1"]
    assert other, "the inactive set's weapon must be listed"
    for row in other:
        assert row["weapon_set"] != before[1] and row["weapon_set_active"] is False
        if not row["analysis_limited"]:
            assert row["probes"] and all(p["status"] in _STATUSES for p in row["probes"])
        else:
            assert row["limited_reason"]  # an honest reason, never a silent "no response"
    assert _state(real_pob_engine) == before


def test_item_check_agrees_with_the_strongest_weapon_test(real_pob_engine, pob_config) -> None:
    """Judge check: the equipped weapon plus the strongest measured line, run through Item Check, must move damage
    the same way Analyze Build said. No Item Check rule is touched; Item Check stays the judge."""
    from exilelens.items.evaluation import evaluate_item

    result = analyze_build(real_pob_engine, build_path=str(MELEE_BUILD), pob_path=str(pob_config.pob_path))
    row = next(row for row in result["slots"] if row["pob_slot"] == "Weapon 1")
    measured = [p for p in row["probes"] if p["status"] == "ok" and float(p.get("offense_percent") or 0) > 0]
    assert measured, row["probes"]
    strongest = max(measured, key=lambda p: float(p["offense_percent"]))
    candidate = str(row["current_item"]["raw"]).rstrip("\n") + "\n" + strongest["line"] + "\n"

    checked = evaluate_item(candidate, real_pob_engine, build_path=str(MELEE_BUILD))
    comparison = next(r for r in checked["slot_comparisons"] if r["pob_slot"] == "Weapon 1")
    assert comparison["restore"]["pass"] is True
    assert comparison["evaluation_outcome"]["item_impact"]["axes"]["OFFENSE"]["direction"] == "POSITIVE", strongest
