"""Upgrades charts (concept N2): the measured numbers each slot keeps and the chart model built from a slot check."""

from __future__ import annotations

import pytest

from exilelens.upgrade.chart_model import LIMITED, NONE, NOW_RING, ROOM, chart_model, gain_text, radar_axes
from exilelens.upgrade.slot_map import CHART_MAX_STATS, SlotCheckRun, slot_opportunity

RING1 = {"slot": "Ring 1", "label": "Ring 1", "item_name": "Plain ring", "weapon_set": 1}
GLOVES = {"slot": "Gloves", "label": "Gloves", "item_name": "Gale Grip", "weapon_set": 1}
AMULET = {"slot": "Amulet", "label": "Amulet", "item_name": "Rapture Beads", "weapon_set": 1}


def _generator(base: dict, blank: dict, mods: list[tuple[str, dict]]) -> dict:
    per_mod = [{"trade_id": f"explicit.{i}", "line": line, "axes": {**blank, **axes}} for i, (line, axes) in enumerate(mods)]
    return {"axes": {"base": base, "blank_item": blank, "per_mod": per_mod}, "damage_stat": {"stat": "CombinedDPS"}}


def _ring_generator() -> dict:
    """Ring 1: the ring adds 3% damage and covers 10 points of Fire; one damage stat alone adds 18%."""
    base = {"CombinedDPS": 10_000, "TotalEHP": 8_000, "FireResist": 65, "MissingFireResist": 10,
            "ColdResist": 75, "MissingColdResist": 0}
    blank = {"CombinedDPS": 9_700, "TotalEHP": 8_000, "FireResist": 55, "MissingFireResist": 20,
             "ColdResist": 75, "MissingColdResist": 0}
    return _generator(base, blank, [
        ("Adds # to # Physical Damage to Attacks", {"CombinedDPS": 11_500}),
        ("+# to Dexterity", {"CombinedDPS": 10_200}),
        ("+#% to Fire Resistance", {"FireResist": 75, "MissingFireResist": 0}),
        ("+# to maximum Life", {"TotalEHP": 8_240}),
        ("Something PoB measures as nothing", {}),
    ])


def test_each_checked_slot_keeps_the_measured_chart_numbers() -> None:
    chart = slot_opportunity(_ring_generator(), slot_row=RING1)["chart"]
    assert chart["measured"] == ["damage", "ehp"]
    assert chart["current_damage"] == pytest.approx(3.0)
    assert chart["resists"]["Fire"] == {"value": 65, "missing_now": 10, "missing_blank": 20}
    lines = [stat["line"] for stat in chart["stats"]]
    # Strongest first; a stat PoB measures as nothing is not kept; a resistance-only stat is kept for the radar.
    assert lines == ["Adds # to # Physical Damage to Attacks", "+# to Dexterity", "+# to maximum Life",
                     "+#% to Fire Resistance"]
    assert chart["stats"][0]["damage"] == pytest.approx(18.0)
    assert chart["stats"][3]["closing"] == {"Fire": pytest.approx(20.0)}
    assert chart["room"] == pytest.approx(15.0)


def test_only_the_strongest_stats_are_kept() -> None:
    blank = {"CombinedDPS": 1_000, "TotalEHP": 1_000}
    mods = [(f"stat {i}", {"CombinedDPS": 1_000 + 10 * (i + 1)}) for i in range(CHART_MAX_STATS + 4)]
    chart = slot_opportunity(_generator(dict(blank), blank, mods), slot_row=RING1)["chart"]
    assert len(chart["stats"]) == CHART_MAX_STATS and chart["stats"][0]["line"] == f"stat {CHART_MAX_STATS + 3}"


def test_radar_shows_the_slot_holding_the_best_stat_instead_of_the_item() -> None:
    chart = slot_opportunity(_ring_generator(), slot_row=RING1)["chart"]
    axes = {axis["key"]: axis for axis in radar_axes(chart, chart["stats"][0])}
    assert [key for key in axes] == ["damage", "ehp", "Fire", "Cold", "Lightning", "Chaos"]
    # Damage: +18% with the stat against +3% the ring adds now: the build gains 15%.
    assert axes["damage"]["now"] == NOW_RING and axes["damage"]["with"] == pytest.approx(NOW_RING * 1.15)
    assert axes["damage"]["text"] == "+15%"
    assert axes["ehp"]["text"] == "no change"
    # Fire: the ring's 10 points go with it; the damage stat closes none, so Fire falls from 65% to 55%.
    assert axes["Fire"]["text"] == "65% → 55%" and axes["Fire"]["with"] < axes["Fire"]["now"]
    assert axes["Cold"]["text"] == "at cap" and axes["Cold"]["now"] == 1.0
    # Not measured axes are said so, never drawn as zero resistance.
    assert axes["Lightning"]["measured"] is False and axes["Lightning"]["text"] == "not measured"


def test_gain_words() -> None:
    assert gain_text(18.0, 0.0) == "+18% damage"
    assert gain_text(0.0, 3.0) == "+3% EHP"
    assert gain_text(0.0, 0.0, {"Fire": 20.0}) == "+20% Fire res"
    assert gain_text(4.0, 2.0, damage_word="minion damage") == "+4% minion damage"
    assert gain_text(0.0, 0.0) == "no measured gain"


def _run(rows: list[tuple[dict, dict]], *, failed: tuple[str, ...] = ()) -> dict:
    run = SlotCheckRun("slots")
    slots = [slot for slot, _gen in rows] + [{"slot": s, "label": s} for s in failed]
    run.start(slots, generation=1)
    for slot, generator in rows:
        run.record(slot["slot"], slot_opportunity(generator, slot_row=slot))
    for slot in failed:
        run.fail(slot, "Couldn't check this slot.")
    run.next_slot()
    return run.to_dict()


def test_chart_model_ring_radar_and_stats() -> None:
    blank = {"CombinedDPS": 15_000, "TotalEHP": 10_000}
    gloves = _generator({**blank, "CombinedDPS": 15_075}, blank, [("+2 to Level of all Projectile Skills",
                                                                   {"CombinedDPS": 18_650})])
    amulet = _generator({"CombinedDPS": 15_000, "TotalEHP": 10_000}, {"CombinedDPS": 9_600, "TotalEHP": 10_000},
                        [("+2 to Level of all Spell Skills", {"CombinedDPS": 11_950})])
    run = _run([(RING1, _ring_generator()), (GLOVES, gloves), (AMULET, amulet)], failed=("Belt",))
    assert run["status"] == "DONE"
    model = chart_model(run, order=["Gloves", "Ring 1", "Amulet", "Belt"])
    assert model is not None
    segments = {seg["slot"]: seg for seg in model["segments"]}
    assert [seg["slot"] for seg in model["segments"]] == ["Gloves", "Ring 1", "Amulet", "Belt"]
    assert segments["Gloves"]["state"] == ROOM and segments["Ring 1"]["state"] == ROOM
    assert segments["Amulet"]["state"] == NONE and segments["Amulet"]["weight"] == 1.0
    assert segments["Belt"]["state"] == LIMITED and segments["Belt"]["word"] == "Couldn't check"
    assert segments["Gloves"]["weight"] > segments["Ring 1"]["weight"] > 1.0
    assert model["selected"] == model["most_room"] == "Gloves"
    assert model["ring_summary"] == ("Slots sized by room. Gloves has the most room, then Ring 1. "
                                     "Couldn't check: Belt.")
    ring = model["slots"]["Ring 1"]
    assert ring["stat_line"] == "Adds # to # Physical Damage to Attacks"
    assert ring["rows"][0] == {"line": "Adds # to # Physical Damage to Attacks", "share": 1.0, "text": "+18% damage"}
    assert ring["now_share"] == pytest.approx(3.0 / 18.0) and ring["now_text"] == "Your item now: +3% damage"
    assert ring["radar_summary"] == ("Build profile now and with Adds # to # Physical Damage to Attacks in Ring 1 "
                                     "instead of your item: Damage +15%; Fire res 65% → 55%.")
    # The amulet's own item beats every single stat: the stat chart shows it, the dashed line sits past the stat.
    amulet_view = model["slots"]["Amulet"]
    assert amulet_view["now_share"] == 1.0 and amulet_view["rows"][0]["share"] < 1.0


def test_no_chart_before_anything_is_measured() -> None:
    run = SlotCheckRun("slots")
    run.start([RING1], generation=1)
    assert chart_model(run.to_dict()) is None
