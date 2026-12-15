"""PB-01/02/06/08 without PoB: failed frames, the context of the active config set, and the request boundary.

The Lua half runs bridge.lua in LuaJIT against a small fake build whose "calculation" returns the enemy level it was
given. The real-PoB counterpart is tests/integration/test_bridge_context_and_frame_errors_real_pob.py.
"""

from __future__ import annotations

import io
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from exilelens import worker
from exilelens.config import PobConfig
from exilelens.errors import WORKER_NOT_RUNNING, WORKER_STATE, PobBootFailed, WorkerUnhealthy
from exilelens.pob.lua_host import LuaHost

ROOT = Path(__file__).resolve().parents[1]
BRIDGE = ROOT / "runtime" / "lua" / "bridge.lua"
pytestmark = pytest.mark.itemcheck

HARNESS = r'''
-- Requests and responses stay Lua tables; like dkjson, decode reports a problem and encode raises one.
local NULL = setmetatable({}, { __tostring = function() return "null" end })
local function check_encodable(value)
  if type(value) == "function" then error("type 'function' is not supported by JSON.", 0) end
  if type(value) == "table" then for _, v in pairs(value) do check_encodable(v) end end
end
package.preload.dkjson = function()
  return {
    null = NULL,
    decode = function(request)
      if request == "malformed" then return nil, 1, "no valid JSON value at line 1, column 1" end
      return request
    end,
    encode = function(value) check_encodable(value) return value end,
  }
end

-- A build with two loadouts; each has its own config set, as in PoB's ConfigTab.
local frames = 0
local before_frame = function() end
__mainObject__ = {}
local function new_build()
  local b = { buildName = "fake", characterLevel = 90, mainSocketGroup = 1, buildFlag = false }
  b.configTab = {
    defaultState = {},
    configSets = { { input = { enemyLevel = 11 } }, { input = { enemyLevel = 22 } } },
    activeConfigSetId = 1,
    BuildModList = function() end,
    SetActiveConfigSet = function(self, id)
      self.activeConfigSetId, self.input = id, self.configSets[id].input
      b.buildFlag = true
    end,
  }
  b.configTab.input = b.configTab.configSets[1].input
  b.calcsTab = { mainOutput = {} }
  b.itemsTab = { slots = {}, items = {}, itemSets = {}, itemSetOrderList = { 1 }, activeItemSetId = 1, activeItemSet = {} }
  b.skillsTab = { socketGroupList = {}, skillSetOrderList = { 1 }, activeSkillSetId = 1 }
  b.treeTab = { specList = { { title = "A" }, { title = "B" } }, activeSpec = 1 }
  b.spec = { nodes = {}, allocNodes = {}, tree = { classes = {} }, CountAllocNodes = function() return 0, 0 end }
  function b:GetLoadoutByName(name)
    local id = ({ A = 1, B = 2 })[name]
    return id and { specId = id, itemSetId = 1, skillSetId = 1, configSetId = id }
  end
  function b:SetActiveLoadout(loadout)
    self.treeTab.activeSpec = loadout.specId
    if loadout.configSetId ~= self.configTab.activeConfigSetId then self.configTab:SetActiveConfigSet(loadout.configSetId) end
  end
  return b
end
build = new_build()

-- Launch.lua's OnFrame: an error inside the frame becomes a prompt, which stays until it is dismissed.
function runCallback()
  frames = frames + 1
  local ok, err = pcall(function()
    if build.buildFlag then
      build.buildFlag = false
      before_frame()
      build.calcsTab.mainOutput = { Life = build.configTab.input.enemyLevel }
    end
  end)
  if not ok and not __mainObject__.promptMsg then
    __mainObject__.promptMsg = "^1Error:\n\n^0In 'OnFrame': " .. tostring(err) .. "\n^8v0.26.0\n^0Press Enter/Escape to dismiss, F4 to return."
  end
end
function loadBuildFromXML()
  for k, v in pairs(new_build()) do build[k] = v end
  build.buildFlag = true
  runCallback("OnFrame")
end

local bridge = dofile(arg[1])
local next_id = 0
local function send(method, params)
  next_id = next_id + 1
  local response = bridge.handle_json({ id = next_id, method = method, params = params or {} })
  assert(response.id == next_id, "every response carries its request's id")
  return response
end
local function ok(method, params)
  local response = send(method, params)
  assert(response.ok, method .. ": " .. tostring(response.error and response.error.message))
  return response.result
end
local function fails(code, method, params)
  local response = send(method, params)
  assert(not response.ok, method .. " must fail")
  assert(response.error.code == code, method .. ": " .. tostring(response.error.code) .. " " .. tostring(response.error.message))
  return response.error
end
local function fail_next_frame(text)
  before_frame = function() before_frame = function() end error(text, 0) end
end
local function fresh(context)
  before_frame = function() end
  return ok("load_build", { path = arg[1], context = context or "MAP", revision = "r1" })
end

local tests = {}

function tests.context_follows_the_active_config_set()
  for context, level in pairs({ MAP = 82, BOSS = 84 }) do
    assert(fresh(context).metrics.Life == level)
    assert(ok("set_active_loadout", { name = "B" }).metrics.Life == level, "set B is calculated in " .. context)
    assert(ok("set_active_loadout", { name = "A" }).metrics.Life == level, "set A is calculated in " .. context)
  end
  assert(fresh("BUILD").metrics.Life == 11)
  assert(ok("set_active_loadout", { name = "B" }).metrics.Life == 22, "the build's own enemy is the active set's")
  -- A context chosen while B is active applies to A as well, whose table still holds an older one.
  ok("set_active_loadout", { name = "A" })
  ok("set_active_loadout", { name = "B" })
  ok("set_context", { context = "BOSS" })
  local back = ok("set_active_loadout", { name = "A" })
  assert(back.metrics.Life == 84 and back.fingerprint.config_sources.enemyLevel == "preset")
end

function tests.a_failed_frame_is_an_error_with_pobs_text()
  fresh()
  fail_next_frame("Modules/CalcOffence.lua:12: boom")
  local err = fails("CALC_FAILED", "set_context", { context = "BOSS" })
  assert(err.message == "Path of Building error: In 'OnFrame': Modules/CalcOffence.lua:12: boom", err.message)
  assert(err.details.reason == "POB_FRAME_ERROR")
  assert(__mainObject__.promptMsg == nil, "a kept prompt would fail every later frame")
end

function tests.the_request_after_a_failed_frame_reads_a_new_result()
  fresh()
  fail_next_frame("boom")
  fails("CALC_FAILED", "set_active_loadout", { name = "B" })
  local before = frames
  local read = ok("get_metrics")
  assert(frames > before, "the output of the failed frame is the previous state's")
  assert(read.raw.Life == 82 and read.fingerprint.active_loadout == "B")
  before = frames
  ok("get_metrics")
  assert(frames == before, "an ordinary read costs no frame")
end

function tests.a_loadout_pob_cannot_calculate_can_be_left()
  fresh("BOSS")
  before_frame = function() if build.treeTab.activeSpec == 2 then error("broken loadout", 0) end end
  fails("CALC_FAILED", "set_active_loadout", { name = "B" })
  fails("CALC_FAILED", "get_metrics")
  ok("list_loadouts")
  assert(ok("set_active_loadout", { name = "A" }).metrics.Life == 84)
  ok("get_metrics")
end

function tests.a_build_pob_cannot_calculate_is_not_loaded()
  fresh()
  fail_next_frame("broken build")
  local err = fails("BUILD_PARSE_FAILED", "load_build", { path = arg[1], revision = "r2" })
  assert(err.message:find("broken build", 1, true), err.message)
  fails("NO_BUILD_LOADED", "get_metrics")
  assert(fresh().reloaded == true)
end

function tests.a_build_with_a_failed_calculation_is_not_reused()
  fresh()
  fail_next_frame("boom")
  fails("CALC_FAILED", "set_context", { context = "BOSS" })
  assert(ok("load_build", { path = arg[1], context = "BOSS", revision = "r1" }).reloaded == true)
  assert(ok("load_build", { path = arg[1], context = "BOSS", revision = "r1" }).reloaded == false)
end

function tests.a_build_that_never_settles_is_an_error()
  fresh()
  before_frame = function() build.characterLevel = build.characterLevel == 90 and 91 or 90 end
  assert(fails("CALC_FAILED", "set_context", { context = "BOSS" }).details.reason == "POB_NOT_SETTLED")
  before_frame = function() end
  assert(ok("get_metrics").raw.Life == 84)
  -- A level that moves and then stays is ordinary.
  before_frame = function() build.characterLevel = 70 end
  ok("set_context", { context = "MAP" })
end

function tests.a_request_that_cannot_be_read_gets_an_answer()
  for _, request in ipairs({ "malformed", "text", 5 }) do
    local response = bridge.handle_json(request)
    assert(response.ok == false and response.id == NULL and response.error.code == "CALC_FAILED")
    assert(response.error.details.reason == "MALFORMED_REQUEST")
  end
  assert(ok("ping").pong)
end

function tests.a_result_that_cannot_be_encoded_gets_an_answer()
  fresh()
  build.buildName = function() end
  assert(fails("CALC_FAILED", "get_build_info").message:find("not supported by JSON", 1, true))
  build.buildName = "fake"
  ok("get_build_info")
  -- The error itself: its details hold the value that cannot be encoded.
  local err = fails("LOADOUT_NOT_FOUND", "set_active_loadout", { name = setmetatable({ function() end }, { __tostring = function() return "odd" end }) })
  assert(err.details == nil and err.message == "unknown loadout: odd")
end

function tests.nan_is_unchanged_nan()
  local nan = 0 / 0
  assert(bridge.floats_close(nan, nan, 0.5))
  assert(not bridge.floats_close(nan, 1, 0.5) and not bridge.floats_close(1, nan, 0.5))
  assert(not bridge.floats_close(nan, nil, 0.5))
  assert(bridge.floats_close(math.huge, math.huge, 0.5) and not bridge.floats_close(1, 2, 0.5))
end

tests[arg[2]]()
print("ok")
'''

CASES = (
    "context_follows_the_active_config_set",
    "a_failed_frame_is_an_error_with_pobs_text",
    "the_request_after_a_failed_frame_reads_a_new_result",
    "a_loadout_pob_cannot_calculate_can_be_left",
    "a_build_pob_cannot_calculate_is_not_loaded",
    "a_build_with_a_failed_calculation_is_not_reused",
    "a_build_that_never_settles_is_an_error",
    "a_request_that_cannot_be_read_gets_an_answer",
    "a_result_that_cannot_be_encoded_gets_an_answer",
    "nan_is_unchanged_nan",
)


@pytest.mark.parametrize("case", CASES)
def test_bridge_against_a_fake_build(tmp_path: Path, case: str) -> None:
    lua = shutil.which("luajit") or shutil.which("lua")
    if not lua:
        pytest.skip("Lua interpreter is required for bridge contract coverage")
    harness = tmp_path / "frame_errors.lua"
    harness.write_text(HARNESS, encoding="utf-8")
    result = subprocess.run([lua, str(harness), str(BRIDGE), case], capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr + result.stdout
    assert result.stdout.strip().endswith("ok")


# ------------------------------------------------------------------------------------------------ the Python host


class _FakeLua:
    """The lua51 calls dispatch_json makes; `lua_pcall` fails while `failing` is set."""

    def __init__(self) -> None:
        self.failing = False
        self.calls = 0
        self.closed = 0

    def lua_pcall(self, *_args) -> int:
        self.calls += 1
        return 2 if self.failing else 0

    def lua_tolstring(self, *_args) -> bytes:
        return b"bridge broke" if self.failing else b'{"id":1,"ok":true,"result":{}}'

    def lua_close(self, _state) -> None:
        self.closed += 1

    def __getattr__(self, _name):
        return lambda *_args: 0


def _host(tmp_path: Path) -> tuple[LuaHost, _FakeLua]:
    host = LuaHost.__new__(LuaHost)
    (tmp_path / "Launch.lua").write_text("", encoding="utf-8")
    host.config = PobConfig(pob_path=tmp_path)
    host._cwd_anchor = str(Path.cwd())
    host.lua = _FakeLua()
    host.state = 1
    host._booted = True
    return host, host.lua


def test_a_closed_lua_state_is_an_unhealthy_worker(tmp_path: Path) -> None:
    host, lua = _host(tmp_path)
    assert json.loads(host.dispatch_json("{}"))["ok"] is True
    lua.failing = True
    with pytest.raises(WorkerUnhealthy, match="bridge broke") as first:
        host.dispatch_json("{}")
    assert lua.closed == 1
    # The request that broke the state may be the cause; the ones after it found the state already closed.
    assert (first.value.details or {}).get(WORKER_STATE) is None
    calls = lua.calls
    with pytest.raises(WorkerUnhealthy) as later:
        host.dispatch_json("{}")
    assert later.value.details == {WORKER_STATE: WORKER_NOT_RUNNING}
    assert lua.calls == calls, "a closed state must never be used again"


def test_a_boot_error_is_still_a_boot_error(tmp_path: Path) -> None:
    host, lua = _host(tmp_path)
    lua.failing = True
    with pytest.raises(PobBootFailed, match="bridge broke"):
        host._dostring("error()", "prelude")


def test_the_worker_process_reports_the_closed_state_to_the_app(monkeypatch, tmp_path: Path) -> None:
    host, lua = _host(tmp_path)
    lua.failing = True
    monkeypatch.setattr(worker, "validate_pob_path", lambda _config: None)
    monkeypatch.setattr(worker, "LuaHost", lambda _config: host)
    out = io.StringIO()
    monkeypatch.setattr(worker.sys, "stdin", io.StringIO('{"id":7,"method":"ping"}\n{"id":8,"method":"ping"}\n'))
    monkeypatch.setattr(worker.sys, "stdout", out)
    assert worker.run_worker_stdio(host.config) == 0
    broken, later = (json.loads(line) for line in out.getvalue().splitlines())
    assert (broken["id"], later["id"]) == (7, 8)
    assert broken["error"]["code"] == later["error"]["code"] == "WORKER_UNHEALTHY"
    assert later["error"]["details"] == {WORKER_STATE: WORKER_NOT_RUNNING}
