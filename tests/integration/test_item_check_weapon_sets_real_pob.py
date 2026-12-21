"""Item Check Set tabs and Tree Tools per-weapon-set values on real PoB.

The bridge's weapon-set view must leave the build exactly as it was (fingerprint, active set, physical weapons), the
per-set slot check must address the set's physical slots without switching, and a full per-set Item Check and a
per-set tree measurement must restore the build.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from exilelens.errors import CalcFailed
from exilelens.items.evaluation import evaluate_item
from exilelens.items.value_profiles import ValueProfile
from exilelens.items.weapon_sets import attach_weapon_set_views, measure_weapon_set_views, plan_weapon_set_views
from exilelens.tree.graph import get_frontier_nodes
from exilelens.tree.models import TreeBaseline, snapshot_from_payload
from exilelens.tree.weapon_set_values import evaluate_node_per_weapon_set, weapon_set_pool

ROOT = Path(__file__).resolve().parents[2]
CORPUS = ROOT / "fixtures" / "builds" / "public_corpus"
WEAPON_SWAP_BUILD = CORPUS / "core04_weapon_swap.xml"  # weapon set II active (bow + quiver), set I holds other gear
MELEE_BUILD = CORPUS / "core04_melee_weapon.xml"  # one weapon set in use, a two-hand melee weapon
pytestmark = [pytest.mark.integration, pytest.mark.real_pob, pytest.mark.itemcheck]

_PHYSICAL = {1: "Weapon 1", 2: "Weapon 1 Swap", 3: "Weapon 1 Set 3"}


def _state(engine) -> tuple[str, int, dict[str, str]]:
    context = engine.get_weapon_set_context()
    return (str(engine.get_metrics()["fingerprint_hash"]), int(context["weapon_set"]),
            dict(context.get("physical_weapons") or {}))


def _other(active: int) -> int:
    return 1 if active == 2 else 2


def test_view_of_the_other_set_switches_and_restores_exactly(real_pob_engine) -> None:
    real_pob_engine.load_build(WEAPON_SWAP_BUILD)
    before = _state(real_pob_engine)
    other = _other(before[1])

    opened = real_pob_engine.weapon_set_view(other)
    if opened.get("status") == "UNAVAILABLE":
        # PoB will not calculate in that set (no skill uses it): the bridge restored it already.
        assert opened.get("activated") is False
        assert _state(real_pob_engine) == before
        return
    assert opened["status"] == "OK" and opened.get("opened") is True, opened
    assert int(real_pob_engine.get_weapon_set_context()["weapon_set"]) == other

    with pytest.raises(CalcFailed):
        real_pob_engine.weapon_set_view(before[1])  # a second view while one is open is refused

    closed = real_pob_engine.weapon_set_view(None)
    assert closed["status"] == "OK" and closed["pass"] is True, closed
    assert _state(real_pob_engine) == before
    assert real_pob_engine.weapon_set_view(None)["status"] == "IDLE"


def test_view_of_the_active_set_opens_nothing(real_pob_engine) -> None:
    real_pob_engine.load_build(WEAPON_SWAP_BUILD)
    before = _state(real_pob_engine)
    opened = real_pob_engine.weapon_set_view(before[1])
    assert opened["status"] == "OK" and opened.get("opened") is False, opened
    assert real_pob_engine.weapon_set_view(None)["status"] == "IDLE"
    assert _state(real_pob_engine) == before


def test_slot_check_of_another_set_uses_its_physical_slots_without_switching(real_pob_engine) -> None:
    real_pob_engine.load_build(WEAPON_SWAP_BUILD)
    before = _state(real_pob_engine)
    active_raw = before[2].get(_PHYSICAL[before[1]]) or ""
    assert active_raw.strip(), "the active set must hold a weapon in this fixture"

    fits = real_pob_engine.resolve_compatible_slots(active_raw, weapon_set=_other(before[1]))
    assert int(fits["weapon_set"]) == _other(before[1])
    assert set(fits.get("compatible_slots") or []) <= {"Weapon 1", "Weapon 2"}
    assert "Weapon 1" in (fits.get("compatible_slots") or []), fits
    assert _state(real_pob_engine) == before

    if int(real_pob_engine.get_weapon_set_context()["weapon_set_count"]) < 3:
        with pytest.raises(CalcFailed):
            real_pob_engine.resolve_compatible_slots(active_raw, weapon_set=3)
        assert _state(real_pob_engine) == before


def test_item_check_measures_every_weapon_set_and_restores_the_build(real_pob_engine) -> None:
    real_pob_engine.load_build(WEAPON_SWAP_BUILD)
    before = _state(real_pob_engine)
    active, other = before[1], _other(before[1])
    candidate = before[2].get(_PHYSICAL[active]) or ""

    def evaluate() -> dict:
        return evaluate_item(candidate, real_pob_engine, build_path=str(WEAPON_SWAP_BUILD))

    result = attach_weapon_set_views(evaluate(), real_pob_engine, evaluate)

    views = result["weapon_set_views"]
    tabs = {tab["weapon_set"]: tab for tab in views["tabs"]}
    assert views["active"] == active
    assert tabs[active]["status"] == "OK"
    assert tabs[other]["status"] in {"OK", "UNAVAILABLE", "NOT_COMPATIBLE"}, tabs[other]
    if tabs[other]["status"] == "OK":
        assert int(views["results"][str(other)]["build"]["weapon_set"]) == other
    assert views["recommended"] in {n for n, tab in tabs.items() if tab["status"] == "OK"}
    assert _state(real_pob_engine) == before


def test_the_tooltip_plan_touches_no_set_and_a_stop_in_an_open_view_restores_the_build(real_pob_engine) -> None:
    real_pob_engine.load_build(WEAPON_SWAP_BUILD)
    before = _state(real_pob_engine)
    active, other = before[1], _other(before[1])
    candidate = before[2].get(_PHYSICAL[active]) or ""

    def evaluate() -> dict:
        return evaluate_item(candidate, real_pob_engine, build_path=str(WEAPON_SWAP_BUILD))

    main = evaluate()
    planned = plan_weapon_set_views(main, real_pob_engine)
    assert planned is not None and planned["pending"] is True
    assert {tab["weapon_set"]: tab["status"] for tab in planned["tabs"]}[other] == "PENDING"
    assert _state(real_pob_engine) == before

    answers = iter([False, True])  # go into the other set, then a newer Item Check arrives once its view is open
    views = measure_weapon_set_views(planned, main, real_pob_engine, evaluate, should_stop=lambda: next(answers, True))
    tab = {tab["weapon_set"]: tab for tab in views["tabs"]}[other]
    assert tab["status"] in {"SKIPPED", "UNAVAILABLE", "NOT_COMPATIBLE"}, tab
    assert _state(real_pob_engine) == before
    assert real_pob_engine.weapon_set_view(None)["status"] == "IDLE"


def test_tree_snapshot_reports_the_weapon_set_point_pool(real_pob_engine) -> None:
    real_pob_engine.load_build(WEAPON_SWAP_BUILD)
    stats = real_pob_engine.get_tree_snapshot()["stats"]
    pool = stats.get("weapon_sets")
    assert pool is not None
    assert int(pool["count"]) in (2, 3)
    assert int(pool["calc_weapon_set"]) == int(real_pob_engine.get_weapon_set_context()["weapon_set"])
    assert int(pool["points_max"]) >= 0 and len(pool["used"]) == 3


def _snapshot(engine, build: Path):
    payload = engine.get_tree_snapshot()
    baseline = TreeBaseline(
        build_path=str(build), build_name="", loadout="", tree_set="Default", item_set="", context="MAP",
        profile="BALANCED", generation=0, fingerprint="", tree_fingerprint="",
    )
    return snapshot_from_payload(payload, baseline=baseline)


@pytest.mark.parametrize("build", [WEAPON_SWAP_BUILD, MELEE_BUILD], ids=["swap", "melee"])
def test_tree_node_is_measured_per_weapon_set_and_the_build_restored(real_pob_engine, build: Path) -> None:
    real_pob_engine.load_build(build)
    before = _state(real_pob_engine)
    snapshot = _snapshot(real_pob_engine, build)
    assert weapon_set_pool(snapshot) is not None
    frontier = [
        int(row["node_id"]) for row in get_frontier_nodes(snapshot)
        if row.get("status") == "VALID" and snapshot.node(int(row["node_id"])).support == "SUPPORTED"
    ]
    assert frontier, "the fixture must have an unallocated neighbour"
    target = frontier[0]

    result = evaluate_node_per_weapon_set(real_pob_engine, snapshot, target, profile=ValueProfile.BALANCED)

    assert result["status"] == "OK", result
    statuses = {row["weapon_set"]: row["status"] for row in result["rows"]}
    assert set(statuses) == set(range(1, weapon_set_pool(snapshot)["count"] + 1))
    assert statuses[before[1]] == "VALID", result["rows"]
    for row in result["rows"]:
        if row["status"] == "VALID":
            assert row["cost"] >= 1 and row["path"] and target in row["path"]
    assert _state(real_pob_engine) == before
    after = _snapshot(real_pob_engine, build)
    assert after.allocated_ids() == snapshot.allocated_ids()
    assert {nid: n.alloc_mode for nid, n in after.nodes.items() if n.allocated} == {
        nid: n.alloc_mode for nid, n in snapshot.nodes.items() if n.allocated
    }


def _main_skill_off_in_set_two(tmp_path: Path, *, other_skills: bool) -> Path:
    """The melee build with its main skill turned off for weapon set II, the way PoB saves a skill the set's weapons
    cannot use. Set II holds a shield, so PoB gives its shield skills to set II only; with ``other_skills`` False every
    other skill group is turned off and set II has no skill of its own."""
    import xml.etree.ElementTree as ET

    tree = ET.parse(MELEE_BUILD)
    root = tree.getroot()
    main = int(root.find("Build").get("mainSocketGroup"))
    groups = list(root.find("Skills").iter("Skill"))
    groups[main - 1].set("set1", "true")
    groups[main - 1].set("set2", "false")
    groups[main - 1].set("set3", "true")
    if not other_skills:
        for index, group in enumerate(groups, 1):
            if index != main:
                group.set("enabled", "false")
    path = tmp_path / f"melee_main_skill_off_in_set_two_{int(other_skills)}.xml"
    tree.write(path, encoding="utf-8", xml_declaration=True)
    return path


def test_a_set_where_the_main_skill_is_off_is_not_opened_and_names_the_skill(real_pob_engine, tmp_path: Path) -> None:
    build = _main_skill_off_in_set_two(tmp_path, other_skills=False)
    real_pob_engine.load_build(build)
    before = _state(real_pob_engine)
    assert before[1] == 1
    main_skill = str(real_pob_engine.get_build_info()["build"]["main_skill_identity"]["skill_name"])

    opened = real_pob_engine.weapon_set_view(2)
    assert opened["status"] == "UNAVAILABLE" and opened["reason"] == "MAIN_SKILL_NOT_IN_SET", opened
    assert opened["main_skill"] == main_skill and opened.get("activated") is False
    assert _state(real_pob_engine) == before
    assert real_pob_engine.weapon_set_view(None)["status"] == "IDLE"

    candidate = before[2].get(_PHYSICAL[1]) or ""

    def evaluate() -> dict:
        return evaluate_item(candidate, real_pob_engine, build_path=str(build))

    views = attach_weapon_set_views(evaluate(), real_pob_engine, evaluate)["weapon_set_views"]
    tab = {tab["weapon_set"]: tab for tab in views["tabs"]}[2]
    assert tab["status"] == "UNAVAILABLE", tab
    assert tab["message"].startswith(f"{main_skill} is turned off for Set II in Path of Building"), tab
    assert tab["message"].endswith("Set I shows the result."), tab
    assert _state(real_pob_engine) == before


def test_a_set_where_the_main_skill_is_off_uses_its_own_skill_not_a_default_attack(real_pob_engine, tmp_path: Path) -> None:
    build = _main_skill_off_in_set_two(tmp_path, other_skills=True)
    real_pob_engine.load_build(build)
    before = _state(real_pob_engine)
    main_skill = str(real_pob_engine.get_build_info()["build"]["main_skill_identity"]["skill_name"])

    opened = real_pob_engine.weapon_set_view(2)
    assert opened["status"] == "OK" and opened.get("opened") is True, opened
    there = real_pob_engine.get_build_info()["build"]["main_skill_identity"]
    assert there["skill_name"] != main_skill
    assert not (there.get("source") == "Default Attack" and len(there.get("gems") or []) <= 1), there
    assert real_pob_engine.weapon_set_view(None)["status"] == "OK"
    assert _state(real_pob_engine) == before
