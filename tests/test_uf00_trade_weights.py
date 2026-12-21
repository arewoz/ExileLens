"""UF-00: the trade_weights verb's contract, checked without a PoB installation.

The real-PoB half lives in tests/integration/test_uf00_trade_weights_real_pob.py.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from exilelens.config import PobConfig
from exilelens.engine import Engine
from exilelens.errors import (
    CalcFailed,
    RestoreFailed,
    SlotInvalid,
    TradeWeightsFailed,
    TradeWeightsUnavailable,
    raise_from_payload,
)
from exilelens.upgrade.trade_weights import AXIS_FIELDS, TradeWeightsContractError, parse_trade_weights

pytestmark = pytest.mark.itemcheck

ROOT = Path(__file__).resolve().parents[1]
LUA_DIR = ROOT / "runtime" / "lua"


def _lua_code(path: Path) -> str:
    """The file without comments, so the checks below look at code only."""
    text = path.read_text(encoding="utf-8")
    text = re.sub(r"--\[(=*)\[.*?\]\1\]", "", text, flags=re.S)
    return "\n".join(line.split("--", 1)[0] for line in text.splitlines())


# --------------------------------------------------------------------------- Lua module, static


def test_module_never_reaches_the_network_or_a_browser() -> None:
    code = _lua_code(LUA_DIR / "upgrade_finder.lua").lower()
    # The module loads no library at all (dkjson comes in through deps), so it cannot open a connection.
    assert re.search(r"\brequire\s*[(\"']", code) is None
    for token in ("curl", "http", "openurl", "launchsubscript", "downloadpage", "os.execute", "io.popen"):
        assert token not in code, token


def test_querymods_guard_runs_before_the_generator_is_constructed() -> None:
    code = _lua_code(LUA_DIR / "upgrade_finder.lua")
    body = code[code.index("local function get_generator()"):code.index("local function power_stats()")]
    guard = body.index("file_exists(QUERYMODS_PATH)")
    construct = body.index('construct, "TradeQueryGenerator"')  # construct(): PoB's old- or new-style class
    assert guard < construct
    assert 'QUERYMODS_PATH = "Data/QueryMods.lua"' in code


def test_request_callback_is_replaced_before_the_query_starts() -> None:
    code = _lua_code(LUA_DIR / "upgrade_finder.lua")
    assert code.index("gen.requesterCallback = function") < code.index("gen:StartQuery(slot, options)")


def test_state_change_fails_closed_and_marks_the_worker_unhealthy() -> None:
    code = _lua_code(LUA_DIR / "upgrade_finder.lua")
    branch = code[code.index("if not restore.ok then"):code.index("if not ok then")]
    assert "deps.mark_unhealthy()" in branch
    assert 'code = "RESTORE_FAILED"' in branch


def test_axis_fields_match_the_python_contract() -> None:
    code = _lua_code(LUA_DIR / "upgrade_finder.lua")
    block = code[code.index("local AXIS_FIELDS = {"):code.index("local MINION_FIELDS")]
    assert tuple(re.findall(r'"(\w+)"', block)) == AXIS_FIELDS


def test_bridge_registers_the_verb_after_the_health_guards_and_loads_it_lazily() -> None:
    code = _lua_code(LUA_DIR / "bridge.lua")
    dispatch = code[code.index("function M.dispatch(req)"):code.index("function M.handle_json")]
    unhealthy_guard = dispatch.index('code = "WORKER_UNHEALTHY"')
    verb = dispatch.index('method == "trade_weights"')
    assert unhealthy_guard < verb
    loader = code[code.index("local function upgrade_finder()"):code.index("function M.dispatch(req)")]
    assert "pcall(dofile" in loader
    assert '"/upgrade_finder.lua"' in loader
    assert 'reason = "MODULE_LOAD_FAILED"' in loader
    # Nothing at load time: a broken upgrade_finder.lua must not stop the bridge from loading.
    top_level = code[:code.index("local function upgrade_finder()")]
    assert "upgrade_finder.lua" not in top_level


# --------------------------------------------------------------------------- error mapping


@pytest.mark.parametrize(
    ("code", "cls"),
    [
        ("TRADE_WEIGHTS_UNAVAILABLE", TradeWeightsUnavailable),
        ("TRADE_WEIGHTS_FAILED", TradeWeightsFailed),
        ("SLOT_INVALID", SlotInvalid),
        ("RESTORE_FAILED", RestoreFailed),
    ],
)
def test_lua_error_codes_map_to_typed_errors(code: str, cls: type) -> None:
    with pytest.raises(cls) as raised:
        raise_from_payload({"code": code, "message": "m", "details": {"reason": "QUERYMODS_MISSING"}})
    assert raised.value.code == code


def test_unavailable_error_exposes_its_reason() -> None:
    with pytest.raises(TradeWeightsUnavailable) as raised:
        raise_from_payload({"code": "TRADE_WEIGHTS_UNAVAILABLE", "message": "m", "details": {"reason": "QUERYMODS_MISSING"}})
    assert raised.value.reason == "QUERYMODS_MISSING"
    assert not isinstance(raised.value, CalcFailed)


# --------------------------------------------------------------------------- Engine.trade_weights


class _FakeSession:
    def __init__(self, result=None, error=None):
        self.calls: list[tuple[str, dict]] = []
        self.result = result
        self.error = error

    def request(self, method, params=None):
        self.calls.append((method, dict(params or {})))
        if self.error:
            raise self.error
        return self.result

    def shutdown(self):
        pass


def _engine(session: _FakeSession) -> Engine:
    engine = Engine(PobConfig(pob_path=Path(".")))
    engine._session = session
    return engine


def test_engine_sends_only_the_options_given() -> None:
    session = _FakeSession(result={"ok": True})
    _engine(session).trade_weights("Ring 1")
    assert session.calls == [("trade_weights", {"slot": "Ring 1", "axis_capture": True})]


def test_engine_normalises_weights_and_required_mods() -> None:
    session = _FakeSession(result={})
    _engine(session).trade_weights(
        "Helmet",
        stat_weights=[{"stat": "MinionCombinedDPS", "weight": 1}, {"stat": "TotalEHP", "weight": "0.5"}],
        required_mods=[{"trade_id": "explicit.stat_1", "min": 10}],
        max_level=80,
        axis_capture=False,
    )
    method, params = session.calls[0]
    assert method == "trade_weights"
    assert params["stat_weights"] == [{"stat": "MinionCombinedDPS", "weight": 1.0}, {"stat": "TotalEHP", "weight": 0.5}]
    assert params["required_mods"] == [{"trade_id": "explicit.stat_1", "min": 10}]
    assert params["max_level"] == 80
    assert params["axis_capture"] is False
    assert "include_corrupted" not in params


def test_engine_invalidates_the_build_when_the_verb_reports_a_state_change() -> None:
    session = _FakeSession(error=RestoreFailed("trade weights changed the loaded build", {"reason": "TRADE_WEIGHTS_STATE_CHANGED"}))
    engine = _engine(session)
    engine._ready_path = "x.xml"
    with pytest.raises(RestoreFailed):
        engine.trade_weights("Ring 1")
    assert engine._ready_path is None


# --------------------------------------------------------------------------- parse_trade_weights


def _payload(**overrides):
    payload = {
        "slot": "Weapon 1",
        "pob_slot": "Weapon 1",
        "physical_slot": "Weapon 1 Swap",
        "current_item": {"name": "Storm Thirst", "base": "Gold Ring", "rarity": "RARE"},
        "item_category": "Bow",
        "item_category_query": "weapon.bow",
        "stat_weights": [{"stat": "PoisonDPS", "weight": 1}, {"stat": "TotalEHP", "weight": 0.5}],
        "query": {"query": {"stats": [{"type": "weight", "value": {"min": 12.5}, "filters": []}]}, "sort": {"statgroup.0": "desc"}},
        "weights": [
            {"trade_id": "explicit.a", "text": "A", "group": "Explicit", "weight": 2, "mean_stat_diff": 30},
            {"trade_id": "", "weight": 1},
            {"trade_id": "explicit.nan", "weight": "nan"},
        ],
        "equipped_score": 25.0,
        "axes": {"base": {"TotalDPS": 10, "Bogus": "x"}, "blank_item": {}, "per_mod": [{"trade_id": "explicit.a", "value": 5, "axes": {"TotalDPS": 12}}]},
        "diagnostics": {"restore": {"ok": True}},
    }
    payload.update(overrides)
    return payload


def test_parse_keeps_valid_rows_and_reads_pob_minimum() -> None:
    parsed = parse_trade_weights(_payload())
    assert [w["trade_id"] for w in parsed["weights"]] == ["explicit.a"]
    assert parsed["pob_minimum"] == 12.5
    assert parsed["equipped_score"] == 25.0
    assert parsed["physical_slot"] == "Weapon 1 Swap"
    assert parsed["axes"]["base"] == {"TotalDPS": 10.0}
    assert parsed["axes"]["per_mod"][0]["value"] == 5.0


def test_parse_refuses_a_result_without_restore_confirmation() -> None:
    with pytest.raises(TradeWeightsContractError):
        parse_trade_weights(_payload(diagnostics={"restore": {"ok": False}}))
    with pytest.raises(TradeWeightsContractError):
        parse_trade_weights({"slot": "Ring 1"})


def test_parse_does_not_mutate_its_input() -> None:
    payload = _payload()
    parsed = parse_trade_weights(payload)
    parsed["query"]["query"]["stats"][0]["value"]["min"] = 99
    assert payload["query"]["query"]["stats"][0]["value"]["min"] == 12.5


# --------------------------------------------------------------------------- Bloodmarked-only stats


LEGACY = "explicit.stat_264262054|6"
LIFE = "explicit.stat_3299347043"


def _belt_payload():
    """A belt where "Legacy of Granite" alone beats the equipped item and the ordinary life mod does not."""
    blank = {"TotalDPS": 100.0, "TotalEHP": 800.0}
    return _payload(
        slot="Belt", pob_slot="Belt", physical_slot="Belt",
        query={"query": {"stats": [{"type": "weight", "value": {"min": 1}, "filters": [
            {"id": LEGACY, "value": {"weight": 9}}, {"id": LIFE, "value": {"weight": 1}}]}]}},
        weights=[
            {"trade_id": LEGACY, "text": "Legacy of Granite", "group": "Explicit", "source": "bloodmarked", "weight": 9},
            {"trade_id": LIFE, "text": "# to maximum Life", "group": "Explicit", "weight": 1},
        ],
        axes={
            "base": {"TotalDPS": 100.0, "TotalEHP": 1000.0}, "blank_item": blank,
            "per_mod": [
                {"trade_id": LEGACY, "line": "Legacy of Granite", "value": 1, "source": "bloodmarked",
                 "axes": {**blank, "TotalEHP": 1300.0}},
                {"trade_id": LIFE, "line": "+95 to maximum Life", "value": 95, "axes": {**blank, "TotalEHP": 900.0}},
            ],
        },
    )


def test_bloodmarked_only_stats_are_left_out_everywhere() -> None:
    payload = _belt_payload()
    parsed = parse_trade_weights(payload)
    assert [w["trade_id"] for w in parsed["weights"]] == [LIFE]
    assert [m["trade_id"] for m in parsed["axes"]["per_mod"]] == [LIFE]
    assert [f["id"] for f in parsed["query"]["query"]["stats"][0]["filters"]] == [LIFE]
    assert parsed["pob_minimum"] == 1.0
    assert len(payload["query"]["query"]["stats"][0]["filters"]) == 2, "the input is not changed"


def test_a_bloodmarked_only_stat_gives_the_belt_no_room() -> None:
    from exilelens.upgrade.judge_weights import judge_weights, realistic_item
    from exilelens.upgrade.slot_map import NOTHING, STAND_OUT_ROOM, slot_opportunity

    belt = {"slot": "Belt", "label": "Belt", "item_name": "Test Belt"}
    row = slot_opportunity(parse_trade_weights(_belt_payload()), slot_row=belt, fields={}, profile="BALANCED")
    assert row["kind"] == NOTHING
    assert "Legacy" not in str(row)

    ordinary = _belt_payload()  # the same numbers from an ordinary affix still count
    for rows in (ordinary["weights"], ordinary["axes"]["per_mod"]):
        rows[0].pop("source")
    generator = parse_trade_weights(ordinary)
    assert slot_opportunity(generator, slot_row=belt, fields={})["kind"] == STAND_OUT_ROOM

    parsed = parse_trade_weights(_belt_payload())
    assert realistic_item(parsed, damage_axis="TotalDPS", profile="BALANCED")["lines"] == ["+95 to maximum Life"]
    assert [w["trade_id"] for w in judge_weights(parsed, damage_axis="TotalDPS", profile="BALANCED")] == [LIFE]
