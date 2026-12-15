"""Analyze Build weapon analysis, stage 2: weapons are measured with weapon-local tests on the equipped weapon, in its
own weapon set, never reusing global or other-hand results; refusals are never reported as "no response"."""

from __future__ import annotations

import re

import pytest

from exilelens.analysis.catalog import WEAPON_PROBES, weapon_magnitude
from exilelens.analysis.pipeline import (
    WEAPON_NOT_APPLIED,
    WEAPON_RESTORE_UNVERIFIED,
    analyze_build,
    refuse_main_skill_change,
    rescore_analysis,
    weapon_set_unavailable_text,
)
from exilelens.analysis.view import all_slot_rows, build_slot_view, slot_row_label, slot_row_texts
from exilelens.errors import RestoreFailed

from tests.test_m5_5_remediation import BASE_RAW, RING, _POOLS

pytestmark = pytest.mark.itemcheck

SWORD = "Rarity: RARE\nGrim Edge\nShortsword\nImplicits: 0\nAdds 3 to 6 Physical Damage\n"
UNIQUE_SWORD = "Rarity: UNIQUE\nSome Unique\nShortsword\nImplicits: 0\nAdds 3 to 6 Physical Damage\n"
BOW = "Rarity: RARE\nStorm Arc\nCrude Bow\n"
WAND = "Rarity: RARE\nGlyph Twig\nWithered Wand\n"
INERT = "Rarity: UNIQUE\nInert Blade\nShortsword\n"  # PoB rewrites it: appended lines are discarded

_FLAT = re.compile(r"Adds (\d+) to (\d+) Physical Damage")


class WeaponEngine:
    """Fake PoB: flat physical lines raise damage of the hand they are on, a lightning line breaks the main skill,
    +N pools move the pools (the canary). Weapon set 3 cannot be activated; a set listed in `broken_sets` fails its
    restore. Records (slot, weapon_set) of every evaluation."""

    def __init__(self, slots: dict[str, tuple[str, str, str]], *, sets: dict[str, tuple[str, str, str]] | None = None,
                 broken_sets: tuple[int, ...] = ()) -> None:
        self.slots = slots
        self.sets = sets
        self.broken_sets = broken_sets
        self.evaluations: list[tuple[str, int | None]] = []
        self.reloads = 0

    def load_build(self, *a, **k):
        return {"fingerprint_hash": "fp"}

    def ensure_build_ready(self, *a, **k):
        self.reloads += 1
        return {"fingerprint_hash": "fp"}

    def get_metrics(self, context=None):
        return {"fingerprint_hash": "fp", "raw": dict(BASE_RAW)}

    def get_build_info(self):
        return {"name": "fake", "main_skill_identity": {"skill_name": "Fake Strike", "damage_owner": "PLAYER"}}

    def get_equipment(self):
        rows = []
        for slot, (raw, item_type, base) in self.slots.items():
            rarity = raw.split("\n", 1)[0].replace("Rarity: ", "")
            rows.append({"slot": slot, "equipped": True, "raw": raw, "name": slot, "type": item_type, "base_name": base,
                         "rarity": rarity})
        return {"equipment": rows}

    def get_weapon_set_context(self):
        if self.sets is None:
            return {"weapon_set": 1, "weapon_set_count": 1, "physical_weapon_items": {}}
        items = {slot: {"slot": slot, "equipped": True, "raw": raw, "type": item_type, "base_name": base,
                        "rarity": raw.split("\n", 1)[0].replace("Rarity: ", ""), "name": slot}
                 for slot, (raw, item_type, base) in self.sets.items()}
        return {"weapon_set": 1, "weapon_set_count": 3, "physical_weapon_items": items}

    def evaluate_candidate(self, slot, raw, context=None, weapon_set=None):
        self.evaluations.append((slot, weapon_set))
        if weapon_set == 3:
            return {"status": "UNAVAILABLE", "reason": "NOT_VALID_IN_CONTEXT", "slot": slot}
        if weapon_set in self.broken_sets:
            raise RestoreFailed("weapon set switch did not restore the original calculation")
        after = dict(BASE_RAW)
        if "Inert" not in raw:
            for amount, pool in re.findall(r"\+(\d+) to maximum ([A-Za-z ]+)", raw):
                if pool.strip() in _POOLS:
                    after[_POOLS[pool.strip()]] += float(amount)
            flats = _FLAT.findall(raw)
            if len(flats) > 1:  # the equipped flat line is the baseline; an appended one adds damage
                low, high = map(float, flats[-1])
                after["CombinedDPS"] += (low + high) * 2
                after["TotalDPS"] = after["CombinedDPS"]
            if "Lightning Damage" in raw:
                after["CombinedDPS"] = 0.0
                after["TotalDPS"] = 0.0
        return {
            "baseline": {"metrics": dict(BASE_RAW), "fingerprint_hash": "fp"},
            "candidate": {"metrics": after},
            "restored": {"fingerprint_hash": "fp"},
            "restore": {"pass": True},
        }


def _slots(**weapons: tuple[str, str, str]) -> dict[str, tuple[str, str, str]]:
    return {"Ring 1": (RING, "Ring", "Ruby Ring"), **weapons}


def _row(result: dict, pob_slot: str) -> dict:
    return next(s for s in result["slots"] if s["pob_slot"] == pob_slot)


def test_weapon_1_is_measured_with_weapon_local_tests_on_the_equipped_weapon() -> None:
    engine = WeaponEngine(_slots(**{"Weapon 1": (SWORD, "One Hand Sword", "Shortsword")}))
    row = _row(analyze_build(engine, build_path="b.xml"), "Weapon 1")
    assert row["product_slot"] == "WEAPON_1" and row["analysis_limited"] is False and row["weapon"] is True
    assert row["weapon_set"] == 1 and row["weapon_set_active"] is True
    assert row["probes"] and {p["probe_id"] for p in row["probes"]} <= set(WEAPON_PROBES)
    phys = next(p for p in row["probes"] if p["probe_id"] == "WEAPON_ADDED_PHYSICAL")
    assert phys["status"] == "ok" and phys["offense_percent"] > 0 and phys["line"] == "Adds 10 to 18 Physical Damage"
    assert phys["weapon_local"] is True and "measured_on" not in phys  # measured here, not borrowed from the carrier
    assert row["opportunity"]["band"] != "ANALYSIS LIMITED"
    assert ("Weapon 1", None) in engine.evaluations  # the active set is measured without any switch


def test_each_dual_wield_hand_is_measured_on_its_own_even_with_identical_items() -> None:
    engine = WeaponEngine(_slots(**{"Weapon 1": (SWORD, "One Hand Sword", "Shortsword"),
                                    "Weapon 2": (SWORD, "One Hand Sword", "Shortsword")}))
    result = analyze_build(engine, build_path="b.xml")
    first, second = _row(result, "Weapon 1"), _row(result, "Weapon 2")
    assert second["product_slot"] == "WEAPON_2" and second["analysis_limited"] is False
    hits = [p.get("cache_hit") for p in second["probes"]]
    assert hits and not any(hits)  # same probe id and magnitude, different hand: never a cache hit
    assert engine.evaluations.count(("Weapon 2", None)) >= len(second["probes"])
    assert len(first["probes"]) == len(second["probes"])


def test_a_test_that_breaks_the_main_skill_is_refused_never_no_signal() -> None:
    engine = WeaponEngine(_slots(**{"Weapon 1": (SWORD, "One Hand Sword", "Shortsword")}))
    row = _row(analyze_build(engine, build_path="b.xml"), "Weapon 1")
    lightning = next(p for p in row["probes"] if p["probe_id"] == "WEAPON_ADDED_LIGHTNING")
    assert lightning["status"] == "REJECTED" and lightning["error"] == "MAIN_SKILL_CHANGED"
    view = build_slot_view({}, row)
    assert not any("Lightning" in line for line in view["measured"])
    assert any("changed the main skill" in line for line in view["details"])


def test_a_weapon_that_ignores_appended_mods_is_limited_with_an_honest_reason() -> None:
    engine = WeaponEngine(_slots(**{"Weapon 1": (INERT, "One Hand Sword", "Shortsword")}))
    row = _row(analyze_build(engine, build_path="b.xml"), "Weapon 1")
    assert row["analysis_limited"] is True and row["probes"] == []
    assert row["limited_reason"] == WEAPON_NOT_APPLIED
    assert build_slot_view({}, row)["limitations"] == [WEAPON_NOT_APPLIED]
    assert slot_row_texts([row]) == ["Weapon 1 — Limited analysis"]


def test_unique_weapons_are_tested_but_earn_no_little_offense_bump() -> None:
    rare = _row(analyze_build(WeaponEngine(_slots(**{"Weapon 1": (SWORD, "One Hand Sword", "Shortsword")})), build_path="b.xml"), "Weapon 1")
    unique = _row(analyze_build(WeaponEngine(_slots(**{"Weapon 1": (UNIQUE_SWORD, "One Hand Sword", "Shortsword")})), build_path="b.xml"), "Weapon 1")
    assert unique["unique"] is True and unique["analysis_limited"] is False and unique["probes"]
    kinds = lambda row: {d["kind"] for d in row["opportunity"]["drivers"]}  # noqa: E731
    assert "contribution" in kinds(rare)  # stripping the rare's mods changed nothing: "adds little damage"
    assert "contribution" not in kinds(unique)  # a unique without its mods is not that item: no evidence


def test_other_weapon_sets_are_measured_in_their_own_set_and_kept_out_of_slots() -> None:
    engine = WeaponEngine(
        _slots(**{"Weapon 1": (SWORD, "One Hand Sword", "Shortsword")}),
        sets={"Weapon 1": (SWORD, "One Hand Sword", "Shortsword"), "Weapon 1 Swap": (BOW, "Bow", "Crude Bow"),
              "Weapon 1 Set 3": (WAND, "Wand", "Withered Wand")},
    )
    result = analyze_build(engine, build_path="b.xml")
    assert [s["pob_slot"] for s in result["slots"]].count("Weapon 1") == 1  # only the active set in "slots"
    set2, set3 = result["weapon_sets"]
    assert set2["weapon_set"] == 2 and set2["weapon_set_active"] is False and set2["analysis_limited"] is False
    assert set2["current_item"]["base_name"] == "Crude Bow" and set2["probes"]
    assert ("Weapon 1", 2) in engine.evaluations  # the logical slot, resolved by the bridge inside set II
    assert set3["analysis_limited"] is True and set3["limited_reason"] == weapon_set_unavailable_text(3)
    assert slot_row_label(set2) == "Weapon 1 · set II" and slot_row_label(_row(result, "Weapon 1")) == "Weapon 1"
    assert [slot_row_label(s) for s in all_slot_rows(result)][-2:] == ["Weapon 1 · set II", "Weapon 1 · set III"]
    assert "1 weapon could not be measured." not in (result["actionable"]["coverage"]["notes"])  # active set fine


def test_a_set_whose_restore_fails_stays_limited_and_the_engine_is_reloaded() -> None:
    engine = WeaponEngine(
        _slots(**{"Weapon 1": (SWORD, "One Hand Sword", "Shortsword")}),
        sets={"Weapon 1 Swap": (BOW, "Bow", "Crude Bow"), "Weapon 1 Set 3": (WAND, "Wand", "Withered Wand")},
        broken_sets=(2,),
    )
    result = analyze_build(engine, build_path="b.xml")
    set2, set3 = result["weapon_sets"]
    assert set2["analysis_limited"] is True and set2["limited_reason"] == WEAPON_RESTORE_UNVERIFIED
    assert set3["analysis_limited"] is True and set3["limited_reason"] == WEAPON_RESTORE_UNVERIFIED  # not tried
    assert not any(ws == 3 for _slot, ws in engine.evaluations)
    assert engine.reloads >= 1


def test_weapon_set_rows_are_not_produced_for_single_slot_callers() -> None:
    engine = WeaponEngine(_slots(**{"Weapon 1": (SWORD, "One Hand Sword", "Shortsword")}),
                          sets={"Weapon 1 Swap": (BOW, "Bow", "Crude Bow")})
    result = analyze_build(engine, build_path="b.xml", slot_filter="Ring 1")
    assert "weapon_sets" not in result and not any(ws for _slot, ws in engine.evaluations)


def test_view_says_on_this_weapon_and_rescore_keeps_weapon_rows() -> None:
    engine = WeaponEngine(_slots(**{"Weapon 1": (SWORD, "One Hand Sword", "Shortsword")}),
                          sets={"Weapon 1 Swap": (BOW, "Bow", "Crude Bow")})
    result = analyze_build(engine, build_path="b.xml")
    view = build_slot_view(result, _row(result, "Weapon 1"))
    assert any(line.startswith("Adds 10 to 18 Physical Damage (on this weapon) → Damage +") for line in view["measured"])
    assert any(line.startswith("Measured with weapon set I active") for line in view["details"])
    rescored = rescore_analysis(result, "BOSSING")
    assert len(rescored["weapon_sets"]) == 1 and rescored["weapon_sets"][0]["weapon_set"] == 2
    lightning = next(p for p in _row(rescored, "Weapon 1")["probes"] if p["probe_id"] == "WEAPON_ADDED_LIGHTNING")
    assert lightning["status"] == "REJECTED"


def test_two_handed_bases_use_the_two_hand_roll_and_refusal_keeps_failures() -> None:
    assert weapon_magnitude("WEAPON_ADDED_PHYSICAL", two_handed=True) > weapon_magnitude("WEAPON_ADDED_PHYSICAL", two_handed=False)
    failed = {"status": "RESTORE_FAILED", "warnings": [{"code": "MAIN_SKILL_INVALID"}]}
    assert refuse_main_skill_change(failed) is failed


# ------------------------------------------------------------------------------------------------------ stage 3

def _room_check(*, current_damage: float, kind: str = "ROOM", weapon_set: int = 1, status: str = "DONE") -> dict:
    row = {"slot": "Weapon 1", "label": "Weapon 1", "item_name": "Grim Edge", "weapon_set": weapon_set, "kind": kind,
           "title": "Up to +12% damage from one stat",
           "detail": "Adds 10 to 18 Physical Damage alone adds about +12% damage. Grim Edge adds 30% now.",
           "chart": {"current_damage": current_damage}}
    return {"status": status, "first": [row] if kind != "NOTHING" else [], "nothing": [row] if kind == "NOTHING" else []}


def _weapon_row() -> dict:
    engine = WeaponEngine(_slots(**{"Weapon 1": (SWORD, "One Hand Sword", "Shortsword")}))
    return _row(analyze_build(engine, build_path="b.xml"), "Weapon 1")


def test_upgrades_room_is_shown_for_a_weapon_worded_as_a_same_base_weapon() -> None:
    from exilelens.analysis.view import upgrades_room_line

    line = upgrades_room_line(_weapon_row(), _room_check(current_damage=30.0))
    assert line.startswith("A same-base weapon (Upgrades check): Up to +12% damage from one stat.")


@pytest.mark.parametrize(
    ("check", "why"),
    [
        (_room_check(current_damage=100.0), "the mod-less test weapon lost the build's damage (granted skill gone)"),
        (_room_check(current_damage=30.0, kind="NOTHING"), "no room measured"),
        (_room_check(current_damage=30.0, kind="DEPENDS"), "the build depends on this weapon"),
        (_room_check(current_damage=30.0, weapon_set=2), "a different weapon set"),
        (_room_check(current_damage=30.0, status="RUNNING"), "the check has not reached a result"),
        ({}, "no slot check"),
    ],
)
def test_upgrades_room_is_not_shown_when_it_cannot_be_trusted(check: dict, why: str) -> None:
    from exilelens.analysis.view import upgrades_room_line

    assert upgrades_room_line(_weapon_row(), check) == "", why


def test_upgrades_room_is_never_attached_to_armour_or_inactive_sets() -> None:
    from exilelens.analysis.view import upgrades_room_line

    check = _room_check(current_damage=30.0)
    assert upgrades_room_line({"pob_slot": "Weapon 1", "weapon_set": 1}, check) == ""
    assert upgrades_room_line({**_weapon_row(), "weapon_set_active": False}, check) == ""


def test_analysis_window_shows_the_upgrades_room_for_the_selected_weapon() -> None:
    from PySide6.QtCore import Signal
    from PySide6.QtWidgets import QApplication

    from exilelens.ui.analysis_window import AnalysisWindow
    from tests.test_r1_analyze_build_ui import Controller

    class SlotCheckController(Controller):
        upgrade_slot_map_changed = Signal(object)

        def __init__(self) -> None:
            super().__init__()
            self.check: dict = {}

        def slot_check_state(self):
            return {"slots": self.check}

    QApplication.instance() or QApplication([])
    controller = SlotCheckController()
    window = AnalysisWindow(controller, embedded=True)
    engine = WeaponEngine(_slots(**{"Weapon 1": (SWORD, "One Hand Sword", "Shortsword")}))
    result = analyze_build(engine, build_path="b.xml")
    window.show_result(result)
    weapon_index = next(i for i, s in enumerate(window._slots) if s.get("weapon"))
    window._list.setCurrentRow(window._rows.index(weapon_index))
    assert "FROM UPGRADES" not in window._detail.toPlainText()
    controller.check = _room_check(current_damage=30.0)
    controller.upgrade_slot_map_changed.emit(controller.slot_check_state())
    text = window._detail.toPlainText()
    assert "FROM UPGRADES" in text and "A same-base weapon (Upgrades check)" in text
    assert "(on this weapon)" in text
