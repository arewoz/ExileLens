"""Issue #201: Item Check on a build with several minion groups in PoB's Full DPS.

``core04_minion_actor.xml`` (Witch/Infernalist) equips a Rattling Sceptre that grants Skeletal Warriors. The test build
includes three groups in Full DPS: the Infernal Hound (main skill), Skeletal Arsonists and the sceptre's Skeletal
Warriors, with a support and a count on the granted group. Expected numbers come from an independent cold PoB load of
the same build with the other sceptre equipped.
"""

from __future__ import annotations

import re
from pathlib import Path
from xml.etree import ElementTree

import pytest

from exilelens.items.evaluation import evaluate_item


ROOT = Path(__file__).resolve().parents[2]
BUILD = ROOT / "fixtures" / "builds" / "public_corpus" / "core04_minion_actor.xml"
SCEPTRE_ID = "8"
pytestmark = [pytest.mark.integration, pytest.mark.real_pob, pytest.mark.itemcheck]


def _build(tmp_path: Path, name: str, *, sceptre: str | None = None, main: str | None = None, full_dps: bool = True) -> Path:
    tree = ElementTree.parse(BUILD)
    root = tree.getroot()
    if sceptre is not None:
        item = next(entry for entry in root.find("Items").findall("Item") if entry.get("id") == SCEPTRE_ID)
        item.text = "\n" + sceptre + "\n"
    skill_set = root.find("Skills").find("SkillSet")
    # The export also holds older copies of the granted skill without a source. PoB would merge the granted group into
    # them on load, dropping the settings below.
    for group in skill_set.findall("Skill"):
        if group.find("Gem").get("skillId") == "SummonSkeletalWarriorsPlayer" and not group.get("source"):
            skill_set.remove(group)
    groups = skill_set.findall("Skill")
    warriors = next(group for group in groups if group.get("slot") == "Weapon 1")
    # A support the player put on the granted skill, and a count: both live on the group PoB keys by the item.
    support = next(gem for group in groups for gem in group.findall("Gem") if gem.get("skillId") == "SupportFeedingFrenzyPlayerTwo")
    warriors.append(support)
    warriors.set("groupCount", "3")
    arsonists = next(group for group in groups if group.find("Gem").get("skillId") == "SummonSkeletalArsonistsPlayer")
    if full_dps:
        for group in (groups[0], arsonists, warriors):
            group.set("includeInFullDPS", "true")
    if main == "warriors":
        root.find("Build").set("mainSocketGroup", str(groups.index(warriors) + 1))
    path = tmp_path / f"{name}.xml"
    tree.write(path, encoding="utf-8")
    return path


def _sceptre() -> str:
    root = ElementTree.parse(BUILD).getroot()
    item = next(entry for entry in root.find("Items").findall("Item") if entry.get("id") == SCEPTRE_ID)
    return "\n".join(line.strip() for line in item.text.strip().splitlines())


def _weaker(raw: str) -> str:
    changed, count = re.subn(r"Level 19 Skeletal Warrior", "Level 11 Skeletal Warrior", raw)
    assert count == 1
    # The name stays: the build file refers to the granting item by id and name.
    return changed


def _row(result: dict) -> dict:
    return next(row for row in result["slot_comparisons"] if row["pob_slot"] == "Weapon 1")


def test_sceptre_compared_with_itself_keeps_its_granted_minions(real_pob_engine, tmp_path) -> None:
    build = _build(tmp_path, "self")
    real_pob_engine.load_build(build)
    row = _row(evaluate_item(_sceptre(), real_pob_engine, build_path=str(build)))
    before, after = row["baseline"], row["candidate"]
    assert row["primary_metric_field"] == "FullDPS"
    assert row["baseline_primary_metric"]["provenance"] == "POB_FULL_BUILD"
    assert len(before["semantic"]["full_dps"]) == 3
    assert after["metrics"]["FullDPS"] == pytest.approx(before["metrics"]["FullDPS"], rel=1e-9)
    assert after["semantic"]["full_dps_config"] == before["semantic"]["full_dps_config"]
    assert row["native_damage_discovery"]["full_build"]["available"] is True
    assert row["metric_profile"]["primary_offense"]["delta_kind"] == "MEASURED_ZERO"
    assert row["restore"]["pass"] is True


def test_other_sceptre_matches_a_cold_load_with_it_equipped(real_pob_engine, tmp_path) -> None:
    weaker = _weaker(_sceptre())
    real_pob_engine.load_build(_build(tmp_path, "cold", sceptre=weaker))
    cold = real_pob_engine.get_metrics()["raw"]
    build = _build(tmp_path, "warm")
    real_pob_engine.load_build(build)
    warm = real_pob_engine.get_metrics()["raw"]
    row = _row(evaluate_item(weaker, real_pob_engine, build_path=str(build)))
    assert len(row["baseline"]["semantic"]["full_dps"]) == len(row["candidate"]["semantic"]["full_dps"]) == 3
    assert cold["FullDPS"] < warm["FullDPS"]
    assert row["candidate"]["metrics"]["FullDPS"] == pytest.approx(cold["FullDPS"], rel=1e-9)
    assert row["metric_profile"]["primary_offense"]["delta_kind"] == "MEASURED"
    assert real_pob_engine.get_metrics()["raw"]["FullDPS"] == pytest.approx(warm["FullDPS"], rel=1e-9)


def test_granted_main_skill_is_measured_on_the_new_sceptre(real_pob_engine, tmp_path) -> None:
    weaker = _weaker(_sceptre())
    real_pob_engine.load_build(_build(tmp_path, "cold_main", sceptre=weaker, main="warriors", full_dps=False))
    cold = real_pob_engine.get_metrics()["raw"]
    build = _build(tmp_path, "warm_main", main="warriors", full_dps=False)
    real_pob_engine.load_build(build)
    row = _row(evaluate_item(weaker, real_pob_engine, build_path=str(build)))
    assert row["primary_metric_field"] == "Minion.CombinedDPS"
    assert not row["candidate"]["primary_skill_changed"]
    assert row["candidate"]["metrics"]["Minion.CombinedDPS"] == pytest.approx(cold["Minion.CombinedDPS"], rel=1e-9)
    assert row["metric_profile"]["primary_offense"]["delta_kind"] == "MEASURED"


def test_sceptre_without_the_granted_skill_loses_it(real_pob_engine, tmp_path) -> None:
    other = _sceptre().replace("Rattling Sceptre", "Stoic Sceptre").replace("Level 19 Skeletal Warrior Minion", "Level 19 Discipline")
    build = _build(tmp_path, "lost")
    real_pob_engine.load_build(build)
    row = _row(evaluate_item(other, real_pob_engine, build_path=str(build)))
    assert len(row["candidate"]["semantic"]["full_dps"]) == 2
    assert row["candidate"]["metrics"]["FullDPS"] < row["baseline"]["metrics"]["FullDPS"]
    offense = row["metric_profile"]["primary_offense"]
    assert (offense["delta_kind"], offense["coverage_state"]) == ("UNMEASURED", "FULL_DPS_CONFIG_CHANGED")
    assert row["restore"]["pass"] is True


def test_one_minion_group_keeps_the_selected_minion(real_pob_engine) -> None:
    build = BUILD
    real_pob_engine.load_build(build)
    row = _row(evaluate_item(_sceptre(), real_pob_engine, build_path=str(build)))
    assert row["primary_metric_field"] == "Minion.CombinedDPS"
