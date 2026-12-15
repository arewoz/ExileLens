"""PB-01 and PB-02 against real PoB: a loadout switch keeps the declared context, and a PoB error is never a result.

PB-01: PoB's config sets each have their own input table. The bridge wrote MAP/BOSS into the set that was active at load
time, so after a switch to a loadout with another config set the numbers came from that set's raw configuration while
the result still said MAP. A fresh load with that loadout already active is the reference.

PB-02: PoB catches an error inside a frame and shows a prompt. The bridge saw a settled build with the previous output,
so a candidate PoB could not calculate looked like an item that changes nothing.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from exilelens.engine import Engine
from exilelens.errors import BuildParseFailed, CalcFailed

ROOT = Path(__file__).resolve().parents[2]
BUILD = ROOT / "fixtures" / "builds" / "core04_player_ring.xml"
# The build wears an "Arcane Loop" already; the injected errors must hit the candidate only.
CANDIDATE = (ROOT / "fixtures" / "items" / "core04_offense_ring.txt").read_text(encoding="utf-8").replace(
    "Arcane Loop", "Fault Loop"
)
pytestmark = [pytest.mark.integration, pytest.mark.real_pob, pytest.mark.itemcheck]

MAIN, ALT = "Main {Main}", "Alt {Alt}"

# The second loadout's own enemy: neither MAP nor BOSS, so a preset that is not applied shows in every context.
ALT_CONFIG = f"""
\t\t<ConfigSet id="2" title="{ALT}">
\t\t\t<Input name="enemyIsBoss" string="Uber"/>
\t\t\t<Input name="enemyLevel" number="70"/>
\t\t\t<Input name="enemyFireResist" number="-60"/>
\t\t\t<Input name="enemyColdResist" number="-60"/>
\t\t\t<Input name="enemyLightningResist" number="-60"/>
\t\t</ConfigSet>"""


def _once(pattern: str, replacement: str, text: str) -> str:
    text, count = re.subn(pattern, lambda _match: replacement, text, count=1)
    assert count == 1, pattern
    return text


def _two_loadouts(folder: Path, *, active: str) -> Path:
    """The public fixture with a second linked loadout that differs in its config set only; ``active`` is the saved one."""
    text = BUILD.read_text(encoding="utf-8")
    copies = (
        (r'<Spec [^>]*?title="[^"]*"', r"</Spec>", None),
        (r'<SkillSet id="1" title="[^"]*"', r"</SkillSet>", 'id="2"'),
        (r'<ItemSet useSecondWeaponSet="false" id="1" title="[^"]*"', r"</ItemSet>", 'id="2"'),
    )
    text, removed = re.subn(r'\s*<SkillSet id="2" .*?</SkillSet>', "", text, flags=re.DOTALL)
    assert removed == 1
    for opening, closing, second_id in copies:
        start = re.search(opening, text)
        assert start is not None, opening
        end = text.index(closing.replace("\\", ""), start.end()) + len(closing)
        block = _once(r'title="[^"]*"', f'title="{MAIN}"', text[start.start():end])
        second = block.replace(f'title="{MAIN}"', f'title="{ALT}"', 1)
        if second_id:
            second = second.replace('id="1"', second_id, 1)
        text = text[:start.start()] + block + "\n\t\t" + second + text[end:]
    text = _once(r'<ConfigSet id="1" title="[^"]*">', f'<ConfigSet id="1" title="{MAIN}">', text)
    text = _once(r"</ConfigSet>", "</ConfigSet>" + ALT_CONFIG, text)
    number = "2" if active == ALT else "1"
    for attribute in ("activeSpec", "activeItemSet", "activeSkillSet", "activeConfigSet"):
        text = _once(rf'{attribute}="1"', f'{attribute}="{number}"', text)
    path = folder / f"two_loadouts_{number}.xml"
    path.write_text(text, encoding="utf-8")
    return path


def _measured(engine) -> dict:
    metrics = engine.get_metrics()
    fingerprint = metrics["fingerprint"]
    return {
        "context": metrics["context"],
        "loadout": fingerprint["active_loadout"],
        **{key: fingerprint[key] for key in ("config", "config_sources", "build_config")},
        "raw": metrics["raw"],
    }


# --------------------------------------------------------------------------------------------------------- PB-01


@pytest.mark.parametrize("context", ["MAP", "BOSS", "BUILD"])
@pytest.mark.parametrize(("start", "target"), [(MAIN, ALT), (ALT, MAIN)], ids=["main-to-alt", "alt-to-main"])
def test_a_loadout_switch_measures_what_a_fresh_load_measures(
    real_pob_engine, tmp_path: Path, context: str, start: str, target: str
) -> None:
    engine = real_pob_engine
    engine.load_build(_two_loadouts(tmp_path, active=target), context=context)
    fresh = _measured(engine)
    assert fresh["loadout"] == target

    engine.load_build(_two_loadouts(tmp_path, active=start), context=context)
    first = _measured(engine)
    response = engine.set_active_loadout(target)
    assert response["metrics"] == fresh["raw"]
    assert _measured(engine) == fresh
    # And back: the first set keeps its own table, which the switch must not have left in another state.
    engine.set_active_loadout(start)
    assert _measured(engine) == first
    if context == "BUILD":
        assert first["raw"]["CombinedDPS"] != pytest.approx(fresh["raw"]["CombinedDPS"], rel=0.01), (
            "the two configurations must give different damage, or this test proves nothing"
        )


def test_a_context_chosen_in_one_loadout_applies_to_the_other(real_pob_engine, tmp_path: Path) -> None:
    engine = real_pob_engine
    engine.load_build(_two_loadouts(tmp_path, active=MAIN), context="BOSS")
    boss = _measured(engine)
    engine.load_build(_two_loadouts(tmp_path, active=MAIN), context="MAP")
    engine.set_active_loadout(ALT)
    engine.get_metrics(context="BOSS")
    engine.set_active_loadout(MAIN)
    assert _measured(engine) == boss


# --------------------------------------------------------------------------------------------------------- PB-02

# PoB's own calculation entry point raises while `POE2VALUE_TEST_FAULT()` is true. The method is replaced on the live
# tab, so the next load_build gets a clean one.
_FAULT = """
local tab = build.calcsTab
local original = tab.BuildOutput
POE2VALUE_TEST_FAULT = function()
%s
end
tab.BuildOutput = function(...)
    if POE2VALUE_TEST_FAULT() then error("injected calculation error") end
    return original(...)
end
"""
_CANDIDATE_IN_RING_1 = """
    local slot = build.itemsTab.slots["Ring 1"]
    local item = build.itemsTab.items[slot.selItemId]
    return item ~= nil and item.title == "Fault Loop"
"""


@pytest.fixture
def fault_engine(pob_config):
    """An in-process engine: its Lua state can be patched without touching the PoB folder."""
    with Engine(pob_config, use_subprocess=False) as engine:
        engine.load_build(BUILD, context="MAP")
        yield engine


def _inject(engine, condition: str) -> None:
    engine._session.host._dostring(_FAULT % condition, "inject a calculation error")


def test_a_candidate_pob_cannot_calculate_is_an_error_and_the_build_is_restored(fault_engine) -> None:
    before = fault_engine.get_metrics()
    _inject(fault_engine, _CANDIDATE_IN_RING_1)
    with pytest.raises(CalcFailed, match="injected calculation error") as raised:
        fault_engine.evaluate_candidate("Ring 1", CANDIDATE)
    assert raised.value.details["reason"] == "POB_FRAME_ERROR"
    assert "Press Enter" not in raised.value.message and "^" not in raised.value.message

    after = fault_engine.get_metrics()
    assert after["fingerprint_hash"] == before["fingerprint_hash"]
    assert after["raw"] == before["raw"]
    result = fault_engine.evaluate_candidate("Ring 2", CANDIDATE)
    assert result["restore"]["pass"] is True
    assert result["candidate"]["metrics"] != result["baseline"]["metrics"]


@pytest.mark.parametrize("slots", [["Ring 1", "Ring 2"], ["Ring 2", "Ring 1"]], ids=["failed-first", "failed-last"])
def test_a_failed_slot_does_not_change_the_other_slot_of_the_batch(fault_engine, slots: list[str]) -> None:
    def rows(result: dict) -> dict:
        return {row["slot"]: row for row in result["slots"]}

    expected = rows(fault_engine.evaluate_item_slots(slots, CANDIDATE))["Ring 2"]["candidate"]["metrics"]
    _inject(fault_engine, _CANDIDATE_IN_RING_1)
    result = fault_engine.evaluate_item_slots(slots, CANDIDATE)
    measured = rows(result)
    assert measured["Ring 1"]["error"]["code"] == "CALC_FAILED"
    assert "candidate" not in measured["Ring 1"]
    assert measured["Ring 2"]["candidate"]["metrics"] == expected
    assert result["restore"]["pass"] is True


def test_a_baseline_override_pob_cannot_calculate_is_taken_off_again(fault_engine) -> None:
    before = fault_engine.get_metrics()
    _inject(fault_engine, _CANDIDATE_IN_RING_1)
    with pytest.raises(CalcFailed, match="injected calculation error"):
        fault_engine.evaluate_item_slots(["Ring 2"], CANDIDATE, baseline_overrides={"Ring 1": CANDIDATE})
    after = fault_engine.get_metrics()
    assert after["fingerprint_hash"] == before["fingerprint_hash"]
    assert after["raw"] == before["raw"]


def test_a_weapon_set_pob_cannot_calculate_leaves_the_build_in_its_own_set(fault_engine) -> None:
    before = fault_engine.get_metrics()
    original = fault_engine.get_weapon_set_context()["weapon_set"]
    assert original == 1
    _inject(fault_engine, """
    local set = build.itemsTab.activeItemSet
    return set.weaponSet == 2 or set.useSecondWeaponSet == true
""")
    with pytest.raises(CalcFailed, match="injected calculation error"):
        fault_engine.evaluate_candidate("Ring 1", CANDIDATE, weapon_set=2)
    assert fault_engine.get_weapon_set_context()["weapon_set"] == original
    assert fault_engine.get_metrics()["raw"] == before["raw"]


def test_a_failed_context_switch_is_calculated_again_by_the_next_request(fault_engine) -> None:
    fault_engine.get_metrics(context="BOSS")
    boss = fault_engine.get_metrics()["raw"]
    assert fault_engine.get_metrics(context="MAP")["raw"] != boss
    _inject(fault_engine, """
    POE2VALUE_TEST_FAULT = function() return false end
    return true
""")
    with pytest.raises(CalcFailed, match="injected calculation error"):
        fault_engine.get_metrics(context="BOSS")
    again = fault_engine.get_metrics()
    assert (again["context"], again["raw"]) == ("BOSS", boss)


def test_a_build_pob_cannot_open_is_not_loaded_and_the_next_one_is(fault_engine, tmp_path: Path) -> None:
    before = fault_engine.get_metrics()["raw"]
    # Well-formed for ExileLens' own file check, but PoB stops on the config input without a value.
    broken = tmp_path / "broken.xml"
    text = BUILD.read_text(encoding="utf-8")
    broken.write_text(_once(r'<Input name="enemyLevel" [^>]*/>', '<Input name="enemyLevel"/>', text), encoding="utf-8")
    with pytest.raises(BuildParseFailed, match="missing number, string or boolean"):
        fault_engine.load_build(broken, context="MAP")
    fault_engine.load_build(BUILD, context="MAP")
    assert fault_engine.get_metrics()["raw"] == before


# --------------------------------------------------------------------------------------------------------- PB-06


def test_the_worker_process_survives_a_request_it_cannot_read(real_pob_engine) -> None:
    engine = real_pob_engine
    engine.load_build(BUILD, context="MAP")
    before = engine.get_metrics()["raw"]
    pid = engine.worker_diagnostics()["pid"]
    with pytest.raises(CalcFailed) as raised:  # Python writes NaN, which is not JSON: the bridge cannot decode the line
        engine._call("ping", {"value": float("nan")})
    assert raised.value.details["reason"] == "MALFORMED_REQUEST"
    assert engine.ping()["healthy"] is True
    assert engine.get_metrics()["raw"] == before
    assert engine.worker_diagnostics()["pid"] == pid


def test_a_result_that_cannot_be_encoded_is_an_error_and_the_next_request_works(fault_engine) -> None:
    host = fault_engine._session.host
    host._dostring("POE2VALUE_TEST_NAME = build.buildName; build.buildName = function() end", "unencodable name")
    with pytest.raises(CalcFailed, match="not supported by JSON"):
        fault_engine.get_build_info()
    host._dostring("build.buildName = POE2VALUE_TEST_NAME", "restore the name")
    assert fault_engine.get_build_info()["build"]["build_name"]
