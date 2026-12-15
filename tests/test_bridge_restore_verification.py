"""PB-03/PB-12 without PoB: what bridge.lua checks, and reports, after it put the build back.

bridge.lua runs in LuaJIT against a small fake build. Like PoB, taking a jewel out of its socket deallocates the passives
that depend on it (and forgets their weapon set), and putting it back does not bring them back. The real-PoB counterpart is
tests/integration/test_restore_verification_real_pob.py.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
BRIDGE = ROOT / "runtime" / "lua" / "bridge.lua"
pytestmark = pytest.mark.itemcheck

HARNESS = r'''
package.preload.dkjson = function()
  return { null = {}, decode = function(v) return v end, encode = function(v) return v end }
end
__mainObject__ = {}

-- One item is its raw text; "+N Life" is all the fake calculation reads from it.
local function life_of(raw) return tonumber((raw or ""):match("%+(%d+) Life")) or 0 end
function new()
  return { ParseRaw = function(self, raw) self.raw, self.base, self.type = raw, { type = "Any" }, "Any" end }
end

local frames, after_frame
local function new_build()
  local b = { buildName = "fake", characterLevel = 90, mainSocketGroup = 1, buildFlag = false }
  b.configTab = { defaultState = {}, configSets = { { input = {} } }, activeConfigSetId = 1, BuildModList = function() end }
  b.configTab.input = b.configTab.configSets[1].input
  b.calcsTab = { mainOutput = {} }
  -- Passives: 1 is global, 2 belongs to weapon set 1, 3 to weapon set 2. The last two depend on the jewel in socket 7.
  local function node(id, life, mode) return { id = id, life = life, type = "Normal", alloc = true, allocMode = mode, linked = {} } end
  local nodes = { [1] = node(1, 5, 0), [2] = node(2, 20, 1), [3] = node(3, 40, 2), [7] = node(7, 0, 0), [9] = node(9, 300, 0) }
  nodes[9].alloc = false
  b.spec = {
    nodes = nodes, allocNodes = { [1] = nodes[1], [2] = nodes[2], [3] = nodes[3], [7] = nodes[7] }, jewels = { [7] = 0 },
    hashOverrides = {}, masterySelections = {}, allocMode = 0, tree = { classes = {} }, CountAllocNodes = function() return 0, 0 end,
    BuildAllDependsAndPaths = function(self)
      local jewel = b.itemsTab.items[self.jewels[7]]
      if not jewel or not jewel.raw:find("^jewel") then
        for _, id in ipairs({ 2, 3 }) do self.nodes[id].alloc, self.nodes[id].allocMode, self.allocNodes[id] = false, 0, nil end
      end
      local count = 0
      for _ in pairs(self.allocNodes) do count = count + 1 end
      self.nodes[7].distanceToClassStart = count
    end,
    AllocNode = function(self, n) n.alloc = true self.allocNodes[n.id] = n end,
    CreateUndoState = function(self) local s = {} for id in pairs(self.allocNodes) do s[id] = true end return s end,
    RestoreUndoState = function(self, s)
      for id, n in pairs(self.nodes) do n.alloc = s[id] or false self.allocNodes[id] = s[id] and n or nil end
    end,
  }
  local it = {
    slots = {}, items = {}, itemOrderList = {}, itemSets = {}, itemSetOrderList = { 1 }, activeItemSetId = 1,
    activeItemSet = { useSecondWeaponSet = false }, PopulateSlots = function() end, UpdateSockets = function() end,
  }
  function it:AddItem(item)
    item.id = #self.itemOrderList + 1
    while self.items[item.id] do item.id = item.id + 1 end
    self.items[item.id] = item
    self.itemOrderList[#self.itemOrderList + 1] = item.id
  end
  local function slot(name, raw, weapon_set, node_id)
    local s = { slotName = name, selItemId = 0, weaponSet = weapon_set, nodeId = node_id }
    function s:SetSelItemId(id)
      self.selItemId = id
      if node_id then b.spec.jewels[node_id] = id b.spec:BuildAllDependsAndPaths() end
    end
    if raw then local item = new("Item") item:ParseRaw(raw) it:AddItem(item) s.selItemId = item.id end
    if node_id then b.spec.jewels[node_id] = s.selItemId end
    it.slots[name] = s
  end
  slot("Helmet", "helmet +100 Life")
  slot("Boots", "boots +50 Life")
  slot("Weapon 1", "axe +1 Life", 1)
  slot("Weapon 1 Swap", "bow +2 Life", 2)
  slot("Jewel 7", "jewel +10 Life", nil, 7)
  b.itemsTab = it
  b.spec:BuildAllDependsAndPaths()
  local function group(label, slot_name)
    local function skill(id)
      local gem = { skillId = id, nameSpec = id }
      return { activeEffect = { grantedEffect = { id = id, name = id }, srcInstance = gem } }, gem
    end
    local first, first_gem = skill(label .. "A")
    local second, second_gem = skill(label .. "B")
    return { label = label, slot = slot_name, enabled = true, mainActiveSkill = 1, mainActiveSkillCalcs = 1,
      gemList = { first_gem, second_gem }, displaySkillList = { first, second } }
  end
  b.skillsTab = { socketGroupList = { group("Axe", "Weapon 1"), group("Bow", "Weapon 1 Swap") }, skillSetOrderList = { 1 }, activeSkillSetId = 1 }
  b.treeTab = { specList = { b.spec }, activeSpec = 1 }
  function b:GetLoadoutByName() end
  return b
end

local function calculate()
  local set = build.itemsTab.activeItemSet.useSecondWeaponSet and 2 or 1
  local life = 1000
  for _, s in pairs(build.itemsTab.slots) do
    local item = build.itemsTab.items[s.selItemId]
    if item and (s.weaponSet or set) == set then life = life + life_of(item.raw) end
  end
  for _, n in pairs(build.spec.allocNodes) do
    if n.allocMode == 0 or n.allocMode == set then life = life + n.life end
  end
  return {
    Life = life + build.spec.nodes[7].distanceToClassStart, Speed = 1.5, CombinedDPS = 1e6, FireResist = 0,
    ManaRegenRecovery = build.mainSocketGroup * 10 + (build.skillsTab.socketGroupList[build.mainSocketGroup].mainActiveSkill or 1),
  }
end
function runCallback()
  local ok, err = pcall(function()
    if build.buildFlag then
      build.buildFlag = false
      frames = frames + 1
      local out = calculate()
      if after_frame then after_frame(out, frames) end
      build.calcsTab.mainOutput = out
    end
  end)
  if not ok then __mainObject__.promptMsg = tostring(err) end
end
build = {}
function loadBuildFromXML()
  for k, v in pairs(new_build()) do build[k] = v end
  build.buildFlag = true
  runCallback("OnFrame")
end

frames = 0
local bridge = dofile(arg[1])
local function send(method, params) return bridge.handle_json({ id = 1, method = method, params = params or {} }) end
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
local function fresh()
  after_frame = nil
  local loaded = ok("load_build", { path = arg[1], context = "BUILD", revision = tostring(frames) })
  frames = 0
  return loaded
end
-- Changes one output from frame `from` on: a build that did not come back.
local function drift(field, by, from)
  after_frame = function(out, n) if n >= from then out[field] = out[field] + by end end
end
local function assert_unhealthy()
  assert(ok("ping").healthy == false, "no request may go on from this build")
  fails("WORKER_UNHEALTHY", "get_metrics")
end

local tests = {}

-- ------------------------------------------------------------------------------------------------ tolerance

function tests.a_small_metric_that_did_not_come_back_is_found()
  -- 0.4 attacks per second, 0.4 of a million damage: the old fixed 0.5 accepted both.
  fresh()
  drift("Speed", 0.4, 3)
  local err = fails("RESTORE_FAILED", "evaluate_candidate", { slot = "Helmet", item_raw = "hat +10 Life" })
  assert(err.details.bad_metric == "Speed", tostring(err.details.bad_metric))
  assert(err.details.baseline_value == 1.5 and err.details.restored_value == 1.9)
  assert_unhealthy()
end

function tests.floating_point_noise_is_not_a_difference()
  fresh()
  drift("CombinedDPS", 1e6 * 1e-12, 3)
  ok("evaluate_candidate", { slot = "Helmet", item_raw = "hat +10 Life" })
  fresh()
  drift("FireResist", 1e-12, 3)
  ok("evaluate_candidate", { slot = "Helmet", item_raw = "hat +10 Life" })
end

function tests.a_zero_that_became_something_is_a_difference()
  fresh()
  drift("FireResist", 0.01, 3)
  assert(fails("RESTORE_FAILED", "evaluate_candidate", { slot = "Helmet", item_raw = "hat +10 Life" }).details.bad_metric == "FireResist")
end

-- ------------------------------------------------------------------------------------------------ the tree after a jewel

function tests.passives_come_back_with_their_weapon_set()
  local before = fresh().metrics.Life
  local result = ok("evaluate_slot_cleared", { slot = "Jewel 7" })
  assert(result.cleared.metrics.Life < before)
  assert(result.restored.metrics.Life == before, "restored " .. result.restored.metrics.Life .. ", was " .. before)
  local modes = result.restored.fingerprint.weapon_set_alloc
  assert(#modes == 2 and modes[1].alloc_mode == 1 and modes[2].alloc_mode == 2, "both passives keep their weapon set")
  assert(build.spec.nodes[7].distanceToClassStart == 4, "paths are rebuilt on the repaired tree")
end

function tests.a_later_socket_is_measured_on_the_repaired_tree()
  fresh()
  local alone = ok("evaluate_candidate", { slot = "Helmet", item_raw = "hat +10 Life" }).candidate.metrics.Life
  local batch = ok("evaluate_item_slots", { slots = { "Jewel 7", "Helmet" }, item_raw = "hat +10 Life" })
  assert(batch.slots[2].candidate.metrics.Life == alone)
end

-- ------------------------------------------------------------------------------------------------ what a restore reports

local function assert_verified(restore)
  assert(restore.status == "OK" and restore.equipment_match == true and restore.metrics_match == true)
  assert(restore.fingerprint_match == nil and restore.pass == nil, "the bridge claims only what it compared")
end

function tests.a_gear_plan_and_a_cleared_slot_report_the_verification_that_ran()
  fresh()
  assert_verified(ok("evaluate_gear_plan", { replacements = { { slot = "Helmet", item_raw = "hat +10 Life" } } }).restore)
  assert_verified(ok("evaluate_slot_cleared", { slot = "Helmet" }).restore)
end

function tests.a_finalized_restore_carries_the_true_baseline()
  local before = fresh()
  local batch = ok("evaluate_item_slots", {
    slots = { "Boots" }, item_raw = "shoes +10 Life", defer_restore = true, baseline_overrides = { Helmet = "bare helmet" },
  })
  assert(batch.baseline.metrics.Life == before.metrics.Life - 100, "measured against the override")
  local done = ok("finalize_transaction")
  assert_verified(done.restore)
  assert(done.true_baseline.metrics.Life == before.metrics.Life)
  assert(done.true_baseline.fingerprint.equipment.Helmet == "helmet +100 Life")
  assert(done.restored.fingerprint.equipment.Helmet == "helmet +100 Life")
end

-- ------------------------------------------------------------------------------------------------ weapon sets

local function effect(set)
  -- The second skill of the group: reading it needs a calculation of its own.
  return ok("list_calculable_effects", { weapon_set = set }).effects[set * 2].reference
end

function tests.every_weapon_set_request_puts_the_build_back()
  local before = fresh().fingerprint
  local reference = effect(2)
  local results = {
    ok("list_calculable_effects", { weapon_set = 2 }),
    ok("read_effect_metrics", { reference = reference, weapon_set = 2 }),
    ok("evaluate_effect_candidate", { reference = reference, weapon_set = 2, physical_slot = "Weapon 1 Swap", item_raw = "long bow +9 Life" }),
    ok("evaluate_candidate", { slot = "Helmet", item_raw = "hat +10 Life", weapon_set = 2 }),
  }
  for i, result in ipairs(results) do
    local active = result.context
    if type(active) ~= "table" then active = result.weapon_context end
    assert(active.weapon_set == 2 and result.requested_weapon_set == 2, "request " .. i .. " ran in set 2")
    assert(result.frames.context_settle == 1 and result.frames.restore_settle == 1)
  end
  assert(results[2].status == "MEASURED" and results[3].status == "MEASURED")
  local after = ok("get_metrics").fingerprint
  assert(after.weapon_set == before.weapon_set and after.main_effect_semantic_id == before.main_effect_semantic_id)
end

function tests.every_weapon_set_request_fails_when_the_build_does_not_come_back()
  local requests = {
    { "list_calculable_effects", {} },
    { "read_effect_metrics", { reference = true } },
    { "evaluate_effect_candidate", { reference = true, physical_slot = "Weapon 1 Swap", item_raw = "long bow +9 Life" } },
    { "evaluate_candidate", { slot = "Helmet", item_raw = "hat +10 Life" } },
  }
  for _, request in ipairs(requests) do
    fresh()
    local method, params = request[1], request[2]
    if params.reference then params.reference = effect(2) end
    params.weapon_set = 2
    -- Only what is calculated back in set 1 after the switch is wrong.
    local switched = false
    after_frame = function(out)
      if build.itemsTab.activeItemSet.useSecondWeaponSet then switched = true elseif switched then out.Speed = out.Speed + 0.1 end
    end
    local err = fails("RESTORE_FAILED", method, params)
    assert(err.details.reason == "CONTEXT_RESTORE_METRICS_MISMATCH" and err.details.bad_metric == "Speed", method)
    assert(err.details.baseline_value == 1.5 and err.details.restored_value == 1.6, method .. " names the values the right way round")
    assert_unhealthy()
  end
end

function tests.a_set_that_cannot_be_activated_still_verifies_the_way_back()
  -- PoB keeps every skill in set 1, so set 2 never becomes the calculated one.
  local requests = { { "read_effect_metrics", { reference = true } }, { "evaluate_candidate", { slot = "Helmet", item_raw = "hat +10 Life" } } }
  for _, broken in ipairs({ false, true }) do
    for _, request in ipairs(requests) do
      fresh()
      local method, params = request[1], request[2]
      if params.reference then params.reference = effect(1) end
      params.weapon_set = 2
      build.skillsTab.GetSocketGroupWeaponSet = function() return 1 end
      frames = 0
      if broken then drift("Speed", 0.1, 3) end
      if broken then
        fails("RESTORE_FAILED", method, params)
        assert_unhealthy()
      else
        local result = ok(method, params)
        assert(result.status == "UNAVAILABLE" and result.reason == "NOT_VALID_IN_CONTEXT" and result.actual_weapon_set == 1)
        assert(result.restore.pass == true)
      end
      build.skillsTab.GetSocketGroupWeaponSet = nil
    end
  end
end

-- ------------------------------------------------------------------------------------------------ single effect, tree

function tests.an_effect_read_that_does_not_restore_stops_the_worker()
  fresh()
  local reference = effect(1)
  frames = 0
  drift("Speed", 0.75, 2)
  local err = fails("RESTORE_FAILED", "read_effect_metrics", { reference = reference })
  assert(err.details.reason == "EFFECT_RESTORE_METRICS_MISMATCH", tostring(err.details.reason))
  assert_unhealthy()
end

function tests.an_effect_read_that_cannot_restore_stops_the_worker()
  fresh()
  local reference = effect(1)
  frames = 0
  after_frame = function(_, n) if n == 2 then error("boom", 0) end end
  assert(fails("RESTORE_FAILED", "read_effect_metrics", { reference = reference }).details.reason == "EFFECT_RESTORE_EXCEPTION")
  assert_unhealthy()
end

function tests.a_tree_restore_names_the_values_the_right_way_round()
  fresh()
  drift("Speed", 0.75, 2)
  local err = fails("RESTORE_FAILED", "evaluate_tree_path", { target_id = 9, node_ids = { 9 } })
  assert(err.details.bad_metric == "Speed" and err.details.baseline_value == 1.5 and err.details.restored_value == 2.25,
    tostring(err.details.baseline_value) .. " " .. tostring(err.details.restored_value))
  assert_unhealthy()
end

tests[arg[2]]()
print("ok")
'''

CASES = tuple(line.split(".")[1].split("(")[0] for line in HARNESS.splitlines() if line.startswith("function tests."))


@pytest.mark.parametrize("case", CASES)
def test_restore_against_a_fake_build(tmp_path: Path, case: str) -> None:
    lua = shutil.which("luajit") or shutil.which("lua")
    if not lua:
        pytest.skip("Lua interpreter is required for bridge contract coverage")
    harness = tmp_path / "restore.lua"
    harness.write_text(HARNESS, encoding="utf-8")
    result = subprocess.run([lua, str(harness), str(BRIDGE), case], capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr + result.stdout
    assert result.stdout.strip().endswith("ok")
