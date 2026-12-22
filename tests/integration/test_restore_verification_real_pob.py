"""PB-03 against real PoB: after a measurement the whole build is back, also the part only its fingerprint shows.

Taking a jewel out can deallocate passives that were only reachable through it. PoB forgets the weapon set of a passive
it deallocates; the bridge put the passives back without it, so a passive of one weapon set counted in both. On one public
build that failed the restore (core04_stage_context, "Split Personality"), on another it went unnoticed: the numbers of
the active set did not move, and the app did not look at the fingerprint.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
CORPUS = ROOT / "fixtures" / "builds" / "public_corpus"
SPLIT_PERSONALITY = (CORPUS / "core04_stage_context.xml", "Jewel 54127")
WEAPON_SET_PASSIVES = CORPUS / "corpus02c_stonefist_martial_artist.xml"
PASSED = {"status": "OK", "equipment_match": True, "fingerprint_match": True, "metrics_match": True, "pass": True}
pytestmark = [pytest.mark.integration, pytest.mark.real_pob, pytest.mark.itemcheck]


def _worn(engine: Any, path: Path) -> dict[str, str]:
    engine.invalidate_build()
    engine.load_build(path, context="MAP")
    return {row["slot"]: row["raw"] for row in engine.get_equipment()["equipment"] if row.get("raw")}


def test_a_jewel_that_opens_another_class_start_comes_back_whole(real_pob_engine) -> None:
    path, socket = SPLIT_PERSONALITY
    assert "Split Personality" in _worn(real_pob_engine, path)[socket]
    untouched = real_pob_engine.get_metrics()
    result = real_pob_engine.evaluate_slot_cleared(socket)
    assert result["cleared"]["metrics"]["CombinedDPS"] != untouched["raw"]["CombinedDPS"]
    assert result["restore"] == PASSED
    after = real_pob_engine.get_metrics()
    assert after["raw"] == untouched["raw"]
    assert after["fingerprint"] == untouched["fingerprint"]


def test_every_socket_of_a_batch_is_measured_on_the_same_tree(real_pob_engine) -> None:
    worn = _worn(real_pob_engine, WEAPON_SET_PASSIVES)
    sockets = sorted(slot for slot in worn if slot.startswith("Jewel "))
    candidate = worn["Jewel 11184"].rstrip() + "\n+100 to maximum Life\n"
    batch = real_pob_engine.evaluate_item_slots(sockets, candidate)
    assert batch["restore"] == PASSED
    for entry in batch["slots"]:
        _worn(real_pob_engine, WEAPON_SET_PASSIVES)
        alone = real_pob_engine.evaluate_item_slots([entry["slot"]], candidate)["slots"][0]["candidate"]
        assert entry["candidate"]["metrics"] == alone["metrics"], entry["slot"]
        assert entry["candidate"]["fingerprint"]["weapon_set_alloc"] == alone["fingerprint"]["weapon_set_alloc"], entry["slot"]


@pytest.mark.parametrize("override", [False, True])
def test_a_deferred_restore_is_compared_with_the_build_before_the_check(real_pob_engine, override: bool) -> None:
    worn = _worn(real_pob_engine, WEAPON_SET_PASSIVES)
    before = real_pob_engine.get_metrics()["fingerprint_hash"]
    overrides = {"Amulet": worn["Amulet"].rstrip() + "\n+50 to maximum Life\n"} if override else None
    batch = real_pob_engine.evaluate_item_slots(
        ["Amulet"], worn["Amulet"].rstrip() + "\n+100 to maximum Life\n", defer_restore=True, baseline_overrides=overrides,
    )
    assert (batch["baseline"]["fingerprint_hash"] == before) is not override
    done = real_pob_engine.finalize_transaction()
    assert done["restore"] == PASSED
    assert done["true_baseline"]["fingerprint_hash"] == done["restored"]["fingerprint_hash"] == before


def test_a_gear_plan_reports_a_verified_restore(real_pob_engine) -> None:
    worn = _worn(real_pob_engine, WEAPON_SET_PASSIVES)
    plan = [{"slot": slot, "item_raw": worn[slot].rstrip() + "\n+50 to maximum Life\n"} for slot in ("Amulet", "Belt")]
    assert real_pob_engine.evaluate_gear_plan(plan)["restore"] == PASSED


def test_a_build_without_items_passes_the_restore_check(real_pob_engine, tmp_path) -> None:
    """PoB fills the jewel sockets of such a build only at the first swap; empty sockets are not a change of the build."""
    glove = _worn(real_pob_engine, WEAPON_SET_PASSIVES)["Gloves"]
    tree = ET.parse(WEAPON_SET_PASSIVES)
    items = tree.getroot().find("Items")
    for item in items.findall("Item"):
        items.remove(item)
    for slot in items.iter("Slot"):
        slot.set("itemId", "0")
    build = tmp_path / "no_items.xml"
    tree.write(build, encoding="utf-8", xml_declaration=True)

    assert _worn(real_pob_engine, build) == {}
    before = real_pob_engine.get_metrics()["fingerprint_hash"]
    for _ in range(2):
        real_pob_engine.evaluate_item_slots(["Gloves"], glove, defer_restore=True)
        assert real_pob_engine.finalize_transaction()["restore"] == PASSED
    assert real_pob_engine.get_metrics()["fingerprint_hash"] == before


def test_a_changed_jewel_still_changes_the_fingerprint(real_pob_engine) -> None:
    worn = _worn(real_pob_engine, WEAPON_SET_PASSIVES)
    socketed = real_pob_engine.get_metrics()["fingerprint"]["jewels"]
    assert {f"Jewel {row['node_id']}" for row in socketed} >= {slot for slot in worn if slot.startswith("Jewel ")}
    assert all(row["item_id"] > 0 for row in socketed)
    cleared = real_pob_engine.evaluate_slot_cleared("Jewel 11184")
    assert cleared["restore"] == PASSED
    assert 11184 not in {row["node_id"] for row in cleared["cleared"]["fingerprint"]["jewels"]}
