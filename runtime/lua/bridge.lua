-- Minimal PoB2 bridge for poe2-value-overlay (product core).
-- Adapted concepts from archived lab.lua + mut.lua; optimization logic excluded.

local json = require("dkjson")
local M = {}

local STATE = {
	loaded = false,
	healthy = true,
	build_path = nil,
	-- Revision token of the bytes last parsed (mtime:size:sha). The in-memory build is
	-- only reused when the caller asks for exactly this revision.
	revision = nil,
	context = "MAP",
	active_loadout = nil,
	active_item_set_id = nil,
	-- True after a failed or unsettled frame, until a recalculation succeeds: PoB still holds the previous output.
	output_stale = false,
	-- PERF-02: a transaction whose restore was deferred. Drained by M.dispatch before
	-- any other request reads or mutates the build.
	pending = nil,
}

local METRIC_FIELDS = {
	"CombinedDPS", "FullDPS", "TotalDPS", "TotalDot", "FullDotDPS", "AverageDamage", "Speed", "HitSpeed",
	"CritChance", "CritMultiplier", "ProjectileCount", "ProjectileSpeedMod", "Duration",
	"Life", "LifeUnreserved", "EnergyShield", "Mana", "ManaUnreserved", "Spirit", "SpiritUnreserved",
	"TotalEHP", "PhysicalMaximumHitTaken", "FireMaximumHitTaken", "ColdMaximumHitTaken",
	"LightningMaximumHitTaken", "ChaosMaximumHitTaken",
	"FireResist", "ColdResist", "LightningResist", "ChaosResist",
	"FireResistOverCap", "ColdResistOverCap", "LightningResistOverCap", "ChaosResistOverCap",
	"FireResistTotal", "ColdResistTotal", "LightningResistTotal", "ChaosResistTotal",
	"MissingFireResist", "MissingColdResist", "MissingLightningResist", "MissingChaosResist",
	"Armour", "Evasion", "BlockChance",
	"ManaCost", "ManaPerSecondCost", "ManaRegenRecovery",
	"LifeCost", "LifePerSecondCost", "LifeRegenRecovery", "EnergyShieldRegenRecovery",
	"MovementSpeedMod",
	-- CORPUS-02G: attributes and PoB's own item/gem requirement (the highest of them) per attribute.
	"Str", "Dex", "Int", "ReqStr", "ReqDex", "ReqInt",
	-- M5.5: per-use mana cost, leech/on-hit mana gain and energy-shield-paid cost, so resource pressure is read from
	-- PoB's own accounting instead of cost-per-second versus passive regeneration alone.
	"ManaCost", "ManaLeechGainRate", "ESPerSecondCost",
}

-- Offensive fields exposed by PoB for a selected non-player actor.  Keep this
-- allowlist intentionally small: Build Intelligence needs calculation results,
-- not the complete actor/Lua environment.
local ACTOR_OUTPUT_FIELDS = {
	"CombinedDPS", "TotalDPS", "FullDPS", "TotalDot", "TotalDotDPS", "FullDotDPS", "AverageDamage",
	"AverageHit", "Speed", "HitSpeed", "WithDotDPS", "WithBleedDPS", "WithIgniteDPS", "WithPoisonDPS",
	"PoisonDPS", "IgniteDPS", "BleedDPS", "DecayDPS", "CullingDPS",
}

-- Preserve the distinction between skill DoT and damaging ailments on the
-- selected player skill.  Missing PoB outputs stay absent, not fabricated 0s.
-- CORPUS-02D1: PoB2's damaging-ailment calculation (CalcOffence
-- calcDamagingAilmentOutputs) writes <Ailment>ChancePerHit, <Ailment>StacksMax,
-- <Ailment>StackPotential, <Ailment>MagnitudeEffect, <Ailment>RollAverage and
-- <Ailment>EffMult. They are the factors PoB already multiplied into
-- <Ailment>DPS, copied here as explanatory evidence only. The older names
-- PoisonChance/PoisonStacks/MaxPoisonStacks/PoisonApplicationRate are never written
-- by the supported PoB2 and stay listed only so an older runtime still reports them.
local PLAYER_AILMENT_FIELDS = {
	"IgniteDPS", "PoisonDPS", "BleedDPS", "TotalDotDPS",
	"WithIgniteDPS", "WithPoisonDPS", "WithBleedDPS", "WithDotDPS",
	"IgniteChancePerHit", "IgniteDamage", "IgniteDuration", "TotalIgniteDPS",
	"PoisonChance", "PoisonDamage", "PoisonDuration", "TotalPoisonDPS",
	"BleedChance", "BleedDamage", "BleedDuration", "TotalBleedDPS",
	"PoisonStacks", "MaxPoisonStacks", "PoisonApplicationRate",
	"PoisonChancePerHit", "BleedChancePerHit",
	"PoisonStacksMax", "IgniteStacksMax", "BleedStacksMax",
	"PoisonStackPotential", "IgniteStackPotential", "BleedStackPotential",
	"PoisonMagnitudeEffect", "IgniteMagnitudeEffect", "BleedMagnitudeEffect",
	"PoisonRollAverage", "IgniteRollAverage", "BleedRollAverage",
	"PoisonEffMult", "IgniteEffMult", "BleedEffMult",
	"CausticGroundDPS", "BurningGroundDPS", "ImpaleDPS", "MirageDPS",
	"CullMultiplier", "ReservationDpsMultiplier",
}

local MODE_OUTPUT_FIELDS = { "ChannelTime", "Time" }

-- Analyze Build charts: the main skill's average hit per damage type (after PoB's own enemy mitigation). A spell writes
-- them on the skill output itself, an attack on each hand's pass output; the main hand is read then. Display only:
-- never compared on restore and never used for a decision.
local HIT_TYPE_FIELDS = { "PhysicalHitAverage", "FireHitAverage", "ColdHitAverage", "LightningHitAverage", "ChaosHitAverage" }

-- PoB-native evidence retained for later proof work.  These are copied values,
-- never interpreted or composed by the bridge.
local EFFECT_INVARIANT_FIELDS = {
	"SkillTriggerRate", "TriggerRateCap", "Speed", "HitSpeed", "ProjectileCount",
	"Duration", "DurationSecondary", "DurationTertiary", "Cooldown",
	"ActiveMinionLimit", "ActiveTotemLimit", "ActiveBrandLimit", "ActiveTrapLimit",
	"ActiveMineLimit", "TotemsSummoned", "GroupCount",
}

-- Enemy presets. `level` and `resists` describe the endgame enemy; a character below it meets enemies of its own
-- level (PoB's default: enemy level = min(85, character level)) and PoB's default resistances, so a level-16 build
-- is no longer measured against level-82 armour and evasion.
local ENDGAME_CHARACTER_LEVEL = 65 -- first waystone tier (area level 65)
-- Every config input a context controls. The bridge writes all of them on each context change and reports them in
-- the fingerprint.
local CONTEXT_INPUT_KEYS = { "enemyIsBoss", "enemyLevel", "enemyFireResist", "enemyColdResist", "enemyLightningResist",
	"enemyChaosResist", "resistancePenalty" }
local RESIST_KEYS = { "enemyFireResist", "enemyColdResist", "enemyLightningResist", "enemyChaosResist" }
local CONTEXTS = {
	MAP = {
		enemyIsBoss = "None",
		level = 82,
		resists = { enemyFireResist = 40, enemyColdResist = 40, enemyLightningResist = 40, enemyChaosResist = 20 },
	},
	BOSS = {
		enemyIsBoss = "Boss",
		level = 84,
		resists = { enemyFireResist = 50, enemyColdResist = 50, enemyLightningResist = 50, enemyChaosResist = 30 },
	},
}

-- The BUILD context measures against the enemy exactly as the user's own PoB build configures it: the build's
-- enemy inputs are kept, nothing is preset.
local BUILD_CONTEXT = "BUILD"

-- Elemental resistance penalty as the game applies it: none in Act 1, -10% for each later act, -60% in the
-- endgame (PoB's list runs "Act 1 (0%)" .. "Act 6 (-50%)", "Endgame (-60%)"). PoB defaults to the endgame value
-- whatever the character level, so a level-16 build looked 60 points short on every resistance. The character
-- level stands in for its progress, with the act start levels PoB itself uses for that estimate since v0.27.0
-- (Build.lua `self.acts`: 16, 33, 46, 54, 61 and 65 for the endgame).
local RESIST_PENALTY_STEPS = { { 15, 0 }, { 32, -10 }, { 45, -20 }, { 53, -30 }, { 60, -40 }, { 64, -50 } }
local ENDGAME_RESIST_PENALTY = -60

function M.resist_penalty_for_level(character_level)
	local level = tonumber(character_level) or 0
	if level <= 0 then
		return ENDGAME_RESIST_PENALTY
	end
	for _, step in ipairs(RESIST_PENALTY_STEPS) do
		if level <= step[1] then
			return step[2]
		end
	end
	return ENDGAME_RESIST_PENALTY
end

-- PoB config inputs for a context at a character level. nil = leave the input unset so PoB's own default applies
-- (it follows the character level on every calculation).
--
-- build_config holds the inputs the user's PoB build itself set (nil = not set). An explicit resistance penalty is
-- the user's own statement of progress and always wins; without one the penalty follows the character level. In
-- the BUILD context every enemy input is the build's own.
function M.context_overrides(context_name, character_level, build_config)
	build_config = build_config or {}
	local level = tonumber(character_level) or 0
	local out = {}
	if context_name == BUILD_CONTEXT then
		for _, k in ipairs(CONTEXT_INPUT_KEYS) do
			out[k] = build_config[k]
		end
	else
		local preset = CONTEXTS[context_name] or CONTEXTS.MAP
		out.enemyIsBoss = preset.enemyIsBoss
		if level >= preset.level then
			out.enemyLevel = preset.level
		end
		if level >= ENDGAME_CHARACTER_LEVEL then
			for _, k in ipairs(RESIST_KEYS) do
				out[k] = preset.resists[k]
			end
		end
	end
	if build_config.resistancePenalty ~= nil then
		out.resistancePenalty = build_config.resistancePenalty
	else
		out.resistancePenalty = M.resist_penalty_for_level(level)
	end
	return out
end

-- Where each input in use came from: "build" (the user's PoB build set it), "preset" (the MAP/BOSS preset),
-- "level" (derived from the character level) or "pob_default" (left unset, PoB's own default).
function M.context_sources(context_name, overrides, build_config)
	build_config = build_config or {}
	local sources = {}
	for _, k in ipairs(CONTEXT_INPUT_KEYS) do
		if k == "resistancePenalty" then
			sources[k] = build_config.resistancePenalty ~= nil and "build" or "level"
		elseif overrides[k] == nil then
			sources[k] = "pob_default"
		elseif context_name == BUILD_CONTEXT then
			sources[k] = "build"
		else
			sources[k] = "preset"
		end
	end
	return sources
end

local function num(v)
	return type(v) == "number" and v or 0
end

-- Text of a caught error; the bridge raises tables, whose tostring() is only an address.
local function error_text(err)
	if type(err) == "table" then
		return tostring(err.message or err.code or err)
	end
	return tostring(err)
end

local function read_file(path)
	local f, err = io.open(path, "r")
	if not f then
		error({ code = "BUILD_NOT_FOUND", message = "cannot open " .. tostring(path), details = { path = path, err = err } })
	end
	local s = f:read("*a")
	f:close()
	return s
end

-- The context inputs the loaded build file set itself, taken once per parse before any context is applied. PoB
-- fills every input with its default when it creates a config set, so "set by the build" means "differs from PoB's
-- default" -- the same test PoB uses to decide what to save. An input left at its default is absent here, and the
-- BUILD context then leaves it unset (PoB's default applies).
-- Each config set (a loadout can switch sets) is captured separately.
local function snapshot_build_config()
	local config_tab = build.configTab
	local defaults = config_tab.defaultState or {}
	local sets = {}
	for id, set in pairs(config_tab.configSets or {}) do
		sets[id] = set.input
	end
	if next(sets) == nil then
		sets[config_tab.activeConfigSetId or 1] = config_tab.input
	end
	STATE.build_configs = {}
	for id, input in pairs(sets) do
		local snapshot = {}
		for _, k in ipairs(CONTEXT_INPUT_KEYS) do
			local value = input and input[k]
			if value ~= nil and value ~= defaults[k] then
				snapshot[k] = value
			end
		end
		STATE.build_configs[id] = snapshot
	end
end

-- The build's own context inputs for the config set in use (empty when nothing was captured).
local function build_config()
	return (STATE.build_configs or {})[build.configTab.activeConfigSetId or 1] or {}
end

-- Writes the context's config inputs for the current character level into the active config set (no frame). recalc()
-- calls it again when PoB's auto level moves the character across a preset threshold, and when another config set
-- became active: each set has its own input table, so the context written into the previous one does not apply there.
local function set_context_inputs(context_name)
	local name = context_name or STATE.context
	local own = build_config()
	local overrides = M.context_overrides(name, build.characterLevel, own)
	for _, k in ipairs(CONTEXT_INPUT_KEYS) do
		build.configTab.input[k] = overrides[k]
	end
	STATE.context_sources = M.context_sources(name, overrides, own)
	STATE.context_level = build.characterLevel
	STATE.context_config_set = build.configTab.activeConfigSetId
	build.configTab:BuildModList()
end

-- PoB's error prompt as one plain line: no colour codes, no "Press Enter/Escape" footer.
local function prompt_text(prompt)
	local text = tostring(prompt):gsub("%^x%x%x%x%x%x%x", ""):gsub("%^%d", "")
	text = text:gsub("\n[^\n]*\nPress Enter/Escape.*$", ""):gsub("^%s*Error:%s*", "")
	return (text:gsub("%s+", " "):gsub("^ ", ""):gsub(" $", ""))
end

-- Runs a function that draws a PoB frame. PoB never lets a frame error out: Launch.lua catches it and keeps the text
-- in `promptMsg`, while Build.lua has already cleared buildFlag, so the build looks settled and still holds the
-- previous output. The prompt is cleared here: PoB keeps the first one until it is dismissed, so it would be blamed
-- on every later frame and hide their own errors.
local function guard_frame(frame, ...)
	local ok, err = pcall(frame, ...)
	local prompt = __mainObject__.promptMsg
	__mainObject__.promptMsg = nil
	if ok and not prompt then
		return
	end
	STATE.output_stale = true
	build.buildFlag = true
	error({
		code = "CALC_FAILED",
		message = "Path of Building error: " .. (prompt and prompt_text(prompt) or error_text(err)),
		details = { reason = "POB_FRAME_ERROR" },
	})
end

local function run_frame()
	guard_frame(runCallback, "OnFrame")
end

local function apply_context(context_name)
	set_context_inputs(context_name)
	build.buildFlag = true
	run_frame()
end

-- One PoB frame runs BuildOutput, then RefreshStatList -> EstimatePlayerProgress, which
-- may change the auto character level (e.g. after a loadout/tree switch) WITHOUT setting
-- buildFlag. The first output after such a change is computed at the previous level, so
-- keep recalculating until the level (and buildFlag) are stable. Bounded; normally 1-2 frames. A build that is still
-- moving after the last frame is an error: its output belongs to another level than the one it reports.
local SETTLE_MAX_FRAMES = 4

-- TOOLTIP-PERF (diagnostic only): opt-in stage timing for the Item Check hot path.
-- PERF.on is set per request from params.perf, so the default path is unchanged
-- apart from one boolean test per timed stage.
local PERF = { on = false, marks = nil, frames = 0 }

local function perf_begin()
	PERF.marks = {}
	PERF.frames = 0
	PERF.frame_ms = nil
	PERF.frame_why = nil
	PERF.native_calls = nil
end

local function perf_now()
	return os.clock() * 1000
end

local function perf_add(name, started)
	if not PERF.on or not PERF.marks then return end
	PERF.marks[name] = (PERF.marks[name] or 0) + (perf_now() - started)
end

local function recalc()
	for _ = 1, SETTLE_MAX_FRAMES do
		local level = build.characterLevel
		if STATE.context_level ~= nil
			and (level ~= STATE.context_level or build.configTab.activeConfigSetId ~= STATE.context_config_set) then
			set_context_inputs(STATE.context)
		end
		build.buildFlag = true
		local t_frame = PERF.on and perf_now() or 0
		if PERF.on then PERF.frames = PERF.frames + 1 end
		run_frame()
		if PERF.on then
			PERF.frame_ms = PERF.frame_ms or {}
			PERF.frame_ms[#PERF.frame_ms + 1] = perf_now() - t_frame
			PERF.frame_why = PERF.frame_why or {}
			PERF.frame_why[#PERF.frame_why + 1] =
				(build.characterLevel ~= level and "level_changed") or (build.buildFlag and "build_flag_set") or "settled"
		end
		if build.characterLevel == level and not build.buildFlag then
			STATE.output_stale = false
			return
		end
	end
	STATE.output_stale = true
	build.buildFlag = true
	error({
		code = "CALC_FAILED",
		message = "Path of Building did not settle on a result after " .. SETTLE_MAX_FRAMES .. " recalculations",
		details = { reason = "POB_NOT_SETTLED", character_level = build.characterLevel },
	})
end

local function slot_names()
	local names = {}
	for name in pairs(build.itemsTab.slots) do
		names[#names + 1] = name
	end
	table.sort(names)
	return names
end

-- PoB's ItemsTab always keeps FOUR independent weapon-slot objects: "Weapon 1",
-- "Weapon 2", "Weapon 1 Swap", "Weapon 2 Swap". Which physical pair is the
-- player's actual equipped loadout is decided per active item set by
-- `activeItemSet.useSecondWeaponSet` -- PoB itself never renames or re-links the
-- slot objects; its own calc setup (CalcSetup.lua) instead skips slots whose
-- `weaponSet` doesn't match the active flag and strips " Swap" off the surviving
-- slot's name before feeding it to the calc environment. This mirrors that same
-- redirection at the one place ExileLens reads or writes a weapon slot, so every
-- other caller (Python's ProductSlot/compatible-slot resolution, the UI) can keep
-- reasoning about the player's logical "Weapon 1"/"Weapon 2" without ever knowing
-- PoB's physical storage slot names. A no-op for every non-weapon slot and for any
-- build using its primary weapon set (the common case).
--
-- The weapon set PoB calculates with. Up to 97cb973 it is the item set's
-- `useSecondWeaponSet` flag. From v0.24.0 every skill group carries its own sets
-- (`set1`/`set2`; both = follow the flag) and CalcSetup uses the main group's set
-- (`env.weaponSet = skillsTab:GetSocketGroupWeaponSet(main group)`), so a main
-- skill pinned to Set 2 calculates with the swap weapons even while the flag says
-- Set 1.
--
-- v0.25.0 replaced the item set's boolean `useSecondWeaponSet` with a number
-- `weaponSet` (1, 2 or 3; set 3 needs the AdditionalWeaponSet flag) and added
-- the physical slots "Weapon 1 Set 3"/"Weapon 2 Set 3". These two helpers are
-- the only place that reads or writes the item set's flag, so the bridge works
-- on both layouts.
local function item_set_weapon_set(item_set)
	item_set = item_set or build.itemsTab.activeItemSet
	if item_set.weaponSet ~= nil then
		return tonumber(item_set.weaponSet) or 1
	end
	return item_set.useSecondWeaponSet and 2 or 1
end

local function set_item_set_weapon_set(target, item_set)
	item_set = item_set or build.itemsTab.activeItemSet
	if item_set.weaponSet ~= nil then
		item_set.weaponSet = target
	else
		item_set.useSecondWeaponSet = (target == 2)
	end
end

-- Physical slot name of a logical weapon slot in weapon set `set`.
local function weapon_set_slot_name(slot_name, set)
	if set == 2 then
		return slot_name .. " Swap"
	elseif set == 3 then
		return slot_name .. " Set 3"
	end
	return slot_name
end

-- Number of weapon sets PoB offers for this build (2, or 3 from v0.25.0).
local function weapon_set_count()
	local it = build.itemsTab
	if it.GetWeaponSetCount then
		return it:GetWeaponSetCount()
	end
	return 2
end

local function calc_weapon_set()
	local skills = build.skillsTab
	if skills and skills.GetSocketGroupWeaponSet then
		local main = skills.socketGroupList and skills.socketGroupList[build.mainSocketGroup]
		return skills:GetSocketGroupWeaponSet(main)
	end
	return item_set_weapon_set()
end

local function active_weapon_slot(slot_name)
	if slot_name == "Weapon 1" or slot_name == "Weapon 2" then
		return weapon_set_slot_name(slot_name, calc_weapon_set())
	end
	return slot_name
end

-- Item base by display name. Up to v0.24.0 `data.itemBases` is keyed by name;
-- v0.25.0 keys it by game metadata path (several bases can share a name, e.g.
-- Runeforged variants) and resolves names through `data.getItemBase`, which
-- returns PoB's own default for the name.
local function item_base_by_name(name)
	if data.getItemBase then
		return data.getItemBase(name)
	end
	return data.itemBases[name]
end

local function slot_item_raw(slot_name)
	local slot = build.itemsTab.slots[active_weapon_slot(slot_name)]
	if not slot then return nil end
	local item = slot.selItemId and build.itemsTab.items[slot.selItemId]
	return item and item.raw or nil
end

-- Slice 3: weapon-set calculation contexts. Written against PoB 97cb973f, which
-- had no `weaponSetEnvs`/`usingSkillSet` API (v0.24.0 adds both, plus per-skill
-- set1/set2, see calc_weapon_set above); there the weapon set
-- is the per-active-item-set `useSecondWeaponSet` boolean. Its calculation
-- effects all flow through a full recalc: CalcSetup.lua reads the flag for
-- the Condition:WeaponSet1/2 flag, weapon-slot inclusion (skipping the
-- inactive pair, stripping " Swap" off the survivor) and group.slotEnabled
-- gating; PassiveSpec/C Tags consume weapon-set-tagged jewel/passive mods;
-- CalcActiveSkill/CalcPerform resolve minion weapon items per item set.
-- The active skill-set id is carried as context identity (Slice 3 evaluates
-- only the currently active skill set).
local PHYSICAL_WEAPON_SLOTS = {
	["Weapon 1"] = 1, ["Weapon 2"] = 1,
	["Weapon 1 Swap"] = 2, ["Weapon 2 Swap"] = 2,
	["Weapon 1 Set 3"] = 3, ["Weapon 2 Set 3"] = 3, -- v0.25.0+
}

-- The physical weapon slots this PoB actually has, in set order.
local function physical_weapon_slot_names()
	local names = {}
	for _, set in ipairs({ 1, 2, 3 }) do
		for _, hand in ipairs({ "Weapon 1", "Weapon 2" }) do
			local name = weapon_set_slot_name(hand, set)
			if build.itemsTab.slots[name] then
				names[#names + 1] = name
			end
		end
	end
	return names
end

local function weapon_set_number()
	return calc_weapon_set()
end

local function weapon_set_context()
	return {
		weapon_set = weapon_set_number(),
		use_second_weapon_set = item_set_weapon_set() == 2,
		item_set_weapon_set = item_set_weapon_set(),
		weapon_set_count = weapon_set_count(),
		active_item_set_id = build.itemsTab.activeItemSetId,
		active_skill_set_id = build.skillsTab and build.skillsTab.activeSkillSetId or nil,
	}
end

-- A default attack with nothing added to it. PoB's own weapon-set contexts (CalcSetup) skip such a group, and its
-- damage says nothing about the build.
function M.is_bare_default_attack(grp)
	return grp.source == "Default Attack" and #(grp.gemList or {}) <= 1 and not grp.includeInFullDPS
end

-- The first enabled group that belongs to weapon set `target` only (its set flags leave out another set, or the weapon
-- slot that grants it is in `target`) and is more than a bare default attack: a skill of that set's own. nil if none.
function M.own_skill_in_set(target)
	local slots = build.itemsTab.slots
	for index, grp in ipairs(build.skillsTab.socketGroupList or {}) do
		local pinned = grp.set1 == false or grp.set2 == false or grp.set3 == false
		local from_slot = grp.slot and slots[grp.slot] and slots[grp.slot].weaponSet == target
		if grp.enabled ~= false and grp["set" .. target] ~= false and (pinned or from_slot)
			and not M.is_bare_default_attack(grp) then
			return index
		end
	end
	return nil
end

-- Reproduce PoB's own weapon-set switch (ItemsTab.lua weaponSwap1/weaponSwap2
-- button handlers) minus UI undo history: set the flag, mark the build dirty,
-- and re-pin the main socket group when it lives on the now-inactive set
-- (first group whose slot belongs to the newly active set). AddUndoState is
-- deliberately not called: it records UI undo history, not calculation state;
-- the transaction snapshots below own restore verification instead.
local function apply_weapon_set(target)
	local it = build.itemsTab
	if calc_weapon_set() == target then
		return false
	end
	if item_set_weapon_set() ~= target then
		set_item_set_weapon_set(target)
	end
	build.buildFlag = true
	local skills = build.skillsTab
	-- A group's own weapon set: its set1/set2 pin (v0.24.0) or the set of the
	-- weapon slot that grants it; nil when it has neither. From v0.24.0 a group
	-- set to both follows the flag just set, so it resolves to `target`.
	local function pinned_set(grp)
		if skills.GetSocketGroupWeaponSet and (grp.set1 == false or grp.set2 == false or grp.set3 == false) then
			return skills:GetSocketGroupWeaponSet(grp)
		end
		return grp.slot and it.slots[grp.slot] and it.slots[grp.slot].weaponSet or nil
	end
	local function group_set(grp)
		local pinned = pinned_set(grp)
		if pinned == nil and skills.GetSocketGroupWeaponSet then
			return skills:GetSocketGroupWeaponSet(grp)
		end
		return pinned
	end
	local main = skills.socketGroupList[build.mainSocketGroup]
	local main_set = main and group_set(main)
	if main_set and main_set ~= target then
		-- Prefer a group that belongs to the target set and is more than a bare default attack, then a bare default
		-- attack of that set, then a group set to every set.
		local own, bare, fallback
		for index, grp in ipairs(skills.socketGroupList) do
			if pinned_set(grp) == target then
				if grp.enabled ~= false and not M.is_bare_default_attack(grp) then
					own = index
					break
				end
				bare = bare or index
			elseif fallback == nil and group_set(grp) == target then
				fallback = index
			end
		end
		local pick = own or bare or fallback
		if pick then
			build.mainSocketGroup = pick
		end
	end
	return true
end

-- Switch to `target` and recalc. From v0.26.0 PoB's own recalc
-- (SkillsTab:ReconcileSocketGroupWeaponSets) can disable a set on a group that
-- is not valid there, e.g. a bow skill in a spear+shield set, after
-- apply_weapon_set kept it as main. Then the main group resolves to the other
-- set again; re-pin with the reconciled flags and recalc once more. Returns
-- whether `target` is active, and the number of settle recalcs.
local function settle_weapon_set(target)
	apply_weapon_set(target)
	recalc()
	if calc_weapon_set() == target then
		return true, 1
	end
	apply_weapon_set(target)
	recalc()
	return calc_weapon_set() == target, 2
end

-- Exact physical weapon access, bypassing `active_weapon_slot`. Normal Item
-- Check must never call these: they exist only for Slice 3 contextual
-- evaluation, which addresses the inactive set explicitly.
local function slot_item_raw_physical(physical_slot)
	local slot = build.itemsTab.slots[physical_slot]
	if not slot then return nil end
	local item = slot.selItemId and build.itemsTab.items[slot.selItemId]
	return item and item.raw or nil
end

local function set_item_physical(physical_slot, raw, item_cache)
	if PHYSICAL_WEAPON_SLOTS[physical_slot] == nil and build.itemsTab.slots[physical_slot] == nil then
		error({ code = "SLOT_INVALID", message = "unknown slot: " .. tostring(physical_slot), details = { slot = physical_slot } })
	end
	local it = build.itemsTab
	local slot = it.slots[physical_slot]
	if not slot then
		error({ code = "SLOT_INVALID", message = "unknown slot: " .. tostring(physical_slot), details = { slot = physical_slot } })
	end
	if not raw then
		slot:SetSelItemId(0)
		it:PopulateSlots()
		build.buildFlag = true
		return nil
	end
	local cached_id = item_cache and item_cache[raw]
	if cached_id and it.items[cached_id] then
		local ok, err = pcall(function()
			slot:SetSelItemId(cached_id)
			it:PopulateSlots()
		end)
		if not ok then
			error({ code = "ITEM_INCOMPATIBLE", message = tostring(err), details = { slot = physical_slot } })
		end
		build.buildFlag = true
		return cached_id, true
	end
	local item = new("Item")
	local ok, err = pcall(function() item:ParseRaw(raw) end)
	if not ok then
		error({ code = "ITEM_PARSE_FAILED", message = tostring(err), details = { slot = physical_slot } })
	end
	if not item.base then
		error({ code = "ITEM_PARSE_FAILED", message = "item has no recognised base type", details = { slot = physical_slot } })
	end
	it:AddItem(item, true)
	ok, err = pcall(function()
		slot:SetSelItemId(item.id)
		it:PopulateSlots()
	end)
	if not ok then
		it.items[item.id] = nil
		for index, id in ipairs(it.itemOrderList) do
			if id == item.id then
				table.remove(it.itemOrderList, index)
				break
			end
		end
		error({ code = "ITEM_INCOMPATIBLE", message = tostring(err), details = { slot = physical_slot } })
	end
	build.buildFlag = true
	if item_cache then
		item_cache[raw] = item.id
	end
	return item.id, false
end

local EVALUABLE_SLOTS = {
	["Helmet"] = true,
	["Body Armour"] = true,
	["Gloves"] = true,
	["Boots"] = true,
	["Belt"] = true,
	["Amulet"] = true,
	["Ring 1"] = true,
	["Ring 2"] = true,
	["Weapon 1"] = true,
	["Weapon 2"] = true,
}

-- "Prospero's Coin 1" and "Prospero's Coin 2" (PoB 0.27.0): the two extra slots an Assassin gets from the passive
-- "Prospero's Blade". PoB always has the slots and its `IsItemValidForSlot` accepts a coin without the passive, but
-- the calculation then skips the coin (`CalcSetup.lua`), so the comparison would be a false "no change". They are
-- offered only while the build has the passive's flag, the same check PoB uses to show them.
local function prosperos_coins_enabled()
	local main_env = build.calcsTab and build.calcsTab.mainEnv
	return main_env ~= nil and main_env.modDB:Flag(nil, "EnableProsperosCoins") == true
end

local function is_evaluable_slot(slot_name)
	if slot_name:match("^Prospero's Coin %d+$") then
		return prosperos_coins_enabled()
	end
	return EVALUABLE_SLOTS[slot_name] == true
end

-- M1.3: Jewel sockets are not `itemsTab` equipment slots with a fixed name --
-- PoB creates one `ItemSlotControl` per passive-tree jewel-socket NODE (slot
-- name "Jewel <nodeId>", see PoB's ItemsTab.lua's `addSlot(socketControl)`
-- loop over `node.type == "Socket" or node.containJewelSocket`), and it also
-- creates ring/weapon/etc.-embedded cluster-jewel sockets named
-- "<parent slot> Jewel Socket <n>" (see `addJewelSockets`). Both are ordinary
-- entries in `build.itemsTab.slots`, so `slot_names()`/`set_item`/the tx_*
-- transaction machinery already work on them BY NAME with zero change -- the
-- only architectural gap is that jewel sockets are per-build and dynamic
-- (keyed by tree node id), so they cannot be listed in a static table like
-- EVALUABLE_SLOTS the way equipment slots are.
local function is_jewel_socket_slot_name(slot_name)
	return slot_name:match("^Jewel %d+$") ~= nil
end

-- Every allocated jewel-socket slot name, in deterministic (ascending node id)
-- order. An unallocated socket is excluded (`slot.inactive`, set by PoB's own
-- `ItemsTabClass:UpdateSockets` -- a socket node with no passive-tree
-- allocation is not a valid placement target; see Phase A audit q7) but an
-- ALLOCATED socket is included whether or not it currently holds a jewel
-- (q6: an empty socket is simply `selItemId == 0`, not a distinct type).
-- M1.3 restore-safety finding: a socket whose CURRENTLY EQUIPPED jewel makes
-- other allocated passives reachable without a connected path (PoE's
-- "Intuitive Leap"-like mechanic; the real corpus example is the unique
-- jewel "From Nothing", "Passives in Radius can be Allocated without being
-- connected") cannot be safely round-tripped through the ordinary
-- `slot:SetSelItemId(candidate) ... SetSelItemId(original)` transaction.
-- Proven on a real fixture (core04_skill_native_dot.xml, socket "Jewel
-- 26196" holding "From Nothing"): temporarily replacing that socket's jewel
-- deallocates the passives that jewel was making reachable (PoB's
-- `PassiveSpecClass` dependency tracking correctly reacts to the jewel's
-- absence during the candidate frame), but restoring the ORIGINAL jewel via
-- `SetSelItemId` does not automatically reinstate them the way PoB's own
-- `ItemsTabClass:DeleteItem` explicitly does when fully removing such a
-- jewel -- there is no equivalent "please recheck connectivity" step on a
-- same-item-id-back swap. The transaction's own restore verification
-- correctly catches this (`tree_nodes` fingerprint mismatch ->
-- RESTORE_FAILED -> engine invalidated, never a delivered wrong answer),
-- but the product answer is to never attempt the risky swap in the first
-- place.
--
-- First attempt used `node.depends` (PoB's own "something else's allocation
-- depends on this node" tracking) as the signal, but that field is a GENERAL
-- tree-pathing structure present on ordinary, non-jewel-related nodes too
-- (ordinary branch dependency, ipairs count > 1 for perfectly safe sockets --
-- empirically over-excluded 3 of core04_melee_weapon.xml's 5 sockets that an
-- earlier real-PoB run had already proven safe, correct, and restorable).
-- The precise signal is the EQUIPPED ITEM's own flag PoB sets when parsing
-- an Intuitive-Leap-like jewel: `item.jewelData.intuitiveLeapLike` (see
-- PoB's `PassiveSpec.lua:1344`, `:1503` -- gates exactly this mechanic).
-- Checking the item, not the tree topology, means only sockets that
-- ACTUALLY hold this specific jewel family are excluded.
local function jewel_socket_is_connectivity_risky(slot)
	local it = build.itemsTab
	if not slot.selItemId or slot.selItemId <= 0 then
		return false
	end
	local item = it.items[slot.selItemId]
	if item == nil or item.jewelData == nil then
		return false
	end
	-- Two PoB mechanics make other passives' allocation depend on this jewel's
	-- presence (see `PassiveSpec.lua:1442-1460`, `BuildAllDependsAndPaths`):
	-- `intuitiveLeapLike` ("Passives in Radius can be Allocated without being
	-- connected") and `alternateClassStart` ("Can Allocate Passive Skills from
	-- the <Class>'s starting point", e.g. "Split Personality"). Both restore
	-- exactly since `repair_allocated_nodes` also puts back the weapon set of
	-- the passives. Only `intuitiveLeapLike` sockets stay out of Item Check. An
	-- `alternateClassStart` socket is measured: a candidate that does not open
	-- the same start leaves the passives behind it unallocated in its frame,
	-- which the app sees in the candidate's `tree_nodes` and reports instead of
	-- a verdict. See docs/POB2_ENGINE_CONTRACT.md.
	return item.jewelData.intuitiveLeapLike == true
end

-- Every allocated jewel-socket slot name, in deterministic (ascending node id)
-- order. An unallocated socket is excluded (`slot.inactive`, set by PoB's own
-- `ItemsTabClass:UpdateSockets` -- a socket node with no passive-tree
-- allocation is not a valid placement target; see Phase A audit q7) but an
-- ALLOCATED socket is included whether or not it currently holds a jewel
-- (q6: an empty socket is simply `selItemId == 0`, not a distinct type).
-- Excludes connectivity-risky sockets (see
-- `jewel_socket_is_connectivity_risky` above) unless `include_risky` is true.
local function allocated_jewel_socket_slots(include_risky)
	local it = build.itemsTab
	-- CORRECTNESS FIX: `slot.inactive` is only ever computed by
	-- `ItemsTabClass:UpdateSockets` (`self.build.spec.allocNodes[nodeId] ==
	-- nil` -> `slot.inactive = true`), and PoB itself only calls that from
	-- `ItemsTab:Draw` (never reached headless -- no render loop) and from one
	-- narrow `CalcSetup.lua` branch gated on `SetGrantedPassiveNodes`
	-- returning true (only fires when an item grants extra passive nodes --
	-- not an ordinary calc pass). `ItemSlotControl` never initializes
	-- `.inactive` in its constructor, so headless it stays Lua-`nil` (falsy)
	-- for every socket-type tree node until/unless one of those two paths
	-- happens to run -- order/state-dependent, not reliable. Proven on the
	-- public corpus: core04_melee_weapon.xml's `.inactive` happened to be
	-- correctly computed (5 active, matching `spec.allocNodes` ground truth),
	-- but core04_skill_native_dot.xml's was never computed at all (0 of its
	-- 19 Socket-type tree nodes marked inactive) -- ground truth is only 4
	-- actually allocated (`[7960, 21984, 26196, 61419]`), not the 19 the
	-- pre-fix code (and the M1.3 test docstring that trusted it) reported.
	-- Calling `UpdateSockets()` here makes `.inactive` authoritative before
	-- it is read, removing the accidental/order-dependent reliance on
	-- `CalcSetup.lua`'s narrow conditional. It only mutates `ItemsTab`-
	-- internal bookkeeping (`self.sockets[*].inactive/.label`,
	-- `self.activeSocketList`, `self.lastSlot`, `self.initSockets`) and is
	-- cheap: one pass over `self.sockets` keyed against `spec.allocNodes`,
	-- no recalculation.
	it:UpdateSockets()
	local names = {}
	local excluded_risky = 0
	for name, slot in pairs(it.slots) do
		if is_jewel_socket_slot_name(name) and not slot.inactive then
			if include_risky or not jewel_socket_is_connectivity_risky(slot) then
				names[#names + 1] = name
			else
				excluded_risky = excluded_risky + 1
			end
		end
	end
	table.sort(names, function(a, b)
		return tonumber(a:match("%d+")) < tonumber(b:match("%d+"))
	end)
	return names, excluded_risky
end

-- Compatible-jewel-socket discovery for a Jewel candidate item. Reuses PoB's
-- own `IsItemValidForSlot` (the single source of truth for jewel-family
-- compatibility: sinister sockets, ascendancy-embedded sockets like Lich,
-- cluster/expansion-jewel size rules -- see Phase A audit q8/q9) against every
-- allocated jewel socket, occupied or empty alike. There is no jewel
-- equivalent of "weapon layout" (that concept is specific to
-- one/two-handed weapon slot occupancy), so `weapon_layout` is always
-- "SUPPORTED" here; callers must not read it as a jewel-specific signal.
local function resolve_compatible_jewel_sockets_for_item(item)
	local it = build.itemsTab
	local slots = {}
	local allocated, excluded_risky = allocated_jewel_socket_slots()
	for _, slot_name in ipairs(allocated) do
		if it:IsItemValidForSlot(item, slot_name) then
			slots[#slots + 1] = slot_name
		end
	end
	-- `allocated_jewel_socket_count` lets the Python layer distinguish "this
	-- build has zero allocated jewel sockets at all" from "it has sockets but
	-- none of them accept this particular jewel family" -- both surface as an
	-- empty `compatible_slots` list otherwise, but they are different truthful
	-- failure reasons (Phase spec: do not collapse jewel failures into one
	-- generic code). `excluded_connectivity_risky_socket_count` is the number
	-- of otherwise-allocated sockets left out because their current jewel
	-- affects other passives' tree connectivity (see
	-- `jewel_socket_is_connectivity_risky`) -- reported so a truthful "some
	-- sockets could not be safely evaluated" note is possible instead of a
	-- silently smaller list.
	return {
		compatible_slots = slots,
		weapon_layout = "SUPPORTED",
		weapon_layout_reason = nil,
		allocated_jewel_socket_count = #allocated + excluded_risky,
		excluded_connectivity_risky_socket_count = excluded_risky,
	}
end

-- Mod lines on the item that this Path of Building could not parse (PoB's own `extra` marker, shown red in
-- PoB). A new game version can add mods before PoB knows them; their effect is then missing from the
-- comparison. Count only; informational, never part of the verdict.
local function unparsed_mod_line_count(item)
	local count = 0
	for _, list in ipairs({ item.enchantModLines, item.runeModLines, item.implicitModLines, item.explicitModLines }) do
		for _, modLine in ipairs(list or {}) do
			if modLine.extra then
				count = count + 1
			end
		end
	end
	return count
end

local function item_summary(item)
	if not item or not item.base then
		return nil
	end
	local tags = {}
	if item.base.tags then
		for tag, enabled in pairs(item.base.tags) do
			if enabled then
				tags[#tags + 1] = tag
			end
		end
		table.sort(tags)
	end
	return {
		name = item.name,
		base_name = item.baseName,
		rarity = item.rarity,
		type = item.type,
		sub_type = item.base.subType,
		identified = item.name ~= "Unidentified item",
		corrupted = item.corrupted or false,
		quality = item.quality,
		ilvl = item.itemLevel,
		level_req = item.requirements and item.requirements.level or nil,
		-- TRUST-01A: PoB's own post-local-mod attribute requirements of this item (Item:BuildModList).
		req_str = item.requirements and item.requirements.strMod or nil,
		req_dex = item.requirements and item.requirements.dexMod or nil,
		req_int = item.requirements and item.requirements.intMod or nil,
		primary_slot = item:GetPrimarySlot(),
		tags = tags,
		weapon = item.base.weapon and true or false,
		one_hand = item.base.tags and item.base.tags.onehand or false,
		two_hand = item.base.tags and item.base.tags.twohand or false,
		unparsed_mod_lines = unparsed_mod_line_count(item),
	}
end

local function parse_item_object(item_raw)
	local item = new("Item")
	local ok, err = pcall(function() item:ParseRaw(item_raw) end)
	if not ok then
		error({ code = "ITEM_PARSE_FAILED", message = tostring(err) })
	end
	if not item.base then
		error({ code = "ITEM_UNSUPPORTED", message = "item base type could not be resolved", details = { base_name = item.baseName } })
	end
	return item
end

-- The game allows one sceptre, in either hand, but PoB's IsItemValidForSlot accepts a second one (issue #205). With a
-- sceptre in one hand, another sceptre can only replace that one, so the other hand is not a valid slot for it. A build
-- that already has two sceptres in PoB keeps both slots.
local function would_add_second_sceptre(item, physical, other_physical)
	if item.type ~= "Sceptre" then return false end
	local function holds_sceptre(name)
		local slot = build.itemsTab.slots[name]
		local held = slot and slot.selItemId and build.itemsTab.items[slot.selItemId]
		return held ~= nil and held.type == "Sceptre"
	end
	return holds_sceptre(other_physical) and not holds_sceptre(physical)
end

-- `weapon_set` (1, 2 or 3; nil = the set PoB calculates with): the weapon slots of that set the item fits, by its
-- physical slots and without switching anything (Item Check's rows for the other weapon sets). Non-weapon slots are
-- not part of a weapon set and are left out then.
local function resolve_compatible_slots_for_item(item, weapon_set)
	if not STATE.loaded then
		error({ code = "NO_BUILD_LOADED", message = "load_build must be called first" })
	end
	if item.type == "Jewel" then
		return resolve_compatible_jewel_sockets_for_item(item)
	end
	if weapon_set ~= nil then
		weapon_set = tonumber(weapon_set)
		if weapon_set ~= 1 and weapon_set ~= 2 and not (weapon_set == 3 and weapon_set_count() >= 3) then
			error({ code = "CALC_FAILED", message = "weapon_set is not a weapon set of this build",
				details = { weapon_set = weapon_set, weapon_set_count = weapon_set_count() } })
		end
	end
	local slots = {}
	local weapon_slots = {}
	for _, slot_name in ipairs(slot_names()) do
		local is_weapon = slot_name == "Weapon 1" or slot_name == "Weapon 2"
		if is_evaluable_slot(slot_name) and (weapon_set == nil or is_weapon) then
			-- Check validity against the slot PoB is ACTUALLY using (see
			-- `active_weapon_slot`): e.g. PoB's own offhand-vs-twohand check for
			-- "Weapon 2 Swap" inspects "Weapon 1 Swap"'s selected item, not
			-- "Weapon 1"'s -- checking the untranslated logical name here would
			-- validate an offhand candidate against whichever weapon set is
			-- currently INACTIVE.
			local function physical_name(name)
				return (weapon_set ~= nil and is_weapon) and weapon_set_slot_name(name, weapon_set) or active_weapon_slot(name)
			end
			local physical = physical_name(slot_name)
			local valid = build.itemsTab.slots[physical] ~= nil and build.itemsTab:IsItemValidForSlot(item, physical)
			if valid and is_weapon then
				local other = slot_name == "Weapon 1" and "Weapon 2" or "Weapon 1"
				valid = not would_add_second_sceptre(item, physical, physical_name(other))
			end
			if valid then
				slots[#slots + 1] = slot_name
				if slot_name == "Weapon 1" or slot_name == "Weapon 2" then
					weapon_slots[#weapon_slots + 1] = slot_name
				end
			end
		end
	end
	local layout = "SUPPORTED"
	local layout_reason = nil
	if #weapon_slots > 1 then
		layout = "AMBIGUOUS_WEAPON_LAYOUT"
		layout_reason = "item is valid in multiple weapon slots; all will be evaluated"
	elseif item.base.tags and item.base.tags.twohand and #weapon_slots == 0 then
		layout = "UNSUPPORTED_EQUIPMENT_LAYOUT"
		layout_reason = "two-hand weapon is not compatible with the current weapon layout"
	-- The tag, not the type: PoB 0.28.0 split the type "Shield" into Targe, Buckler, Crest Shield and Tower Shield.
	elseif ((item.base.tags and item.base.tags.shield) or item.type == "Focus" or item.type == "Quiver" or item.type == "Sceptre")
		and #weapon_slots == 0 then
		layout = "UNSUPPORTED_EQUIPMENT_LAYOUT"
		layout_reason = "off-hand item is not compatible with the current weapon layout"
	end
	return {
		compatible_slots = slots,
		weapon_layout = layout,
		weapon_layout_reason = layout_reason,
		weapon_set = weapon_set,
	}
end

local function slot_item_summary(slot_name)
	local physical_slot = active_weapon_slot(slot_name)
	local slot = build.itemsTab.slots[physical_slot]
	if not slot then return nil end
	local item = slot.selItemId and build.itemsTab.items[slot.selItemId]
	if not item then
		return { slot = slot_name, physical_slot = physical_slot, equipped = false }
	end
	return {
		slot = slot_name,
		physical_slot = physical_slot,
		equipped = true,
		item_id = item.id,
		base_name = item.baseName,
		name = item.name,
		rarity = item.rarity,
		type = item.type,
		sub_type = item.base and item.base.subType or nil,
		raw = item.raw,
	}
end

local function collect_actor_output(out)
	if type(out) ~= "table" then return nil end
	local row = {}
	local present = false
	for _, k in ipairs(ACTOR_OUTPUT_FIELDS) do
		if type(out[k]) == "number" then
			row[k] = out[k]
			present = true
		end
	end
	return present and row or nil
end

-- Defined with the effect helpers below; forward-declared for collect_metrics.
local group_totem_limit

-- From v0.27.0 PoB keeps campaign quest rewards (Spirit, life, resistances, ...) as nodes of the 1.0 passive tree and
-- no longer reads the Config options that held them, which were on by default. Nothing is migrated, so a build saved
-- earlier is calculated without them. Returns nil while PoB has no such nodes, 1 when the loaded build has none of its
-- rewards, else 0. Rewards a player wrote as custom modifiers count as present; Spirit is the one every set contains.
local pob_has_quest_nodes = nil
local function quest_rewards_missing()
	if pob_has_quest_nodes == nil then
		local tree = main and main.tree and main.tree[latestTreeVersion]
		if not (tree and tree.nodes) then return nil end
		pob_has_quest_nodes = false
		for _, node in pairs(tree.nodes) do
			if node.isQuestReward then
				pob_has_quest_nodes = true
				break
			end
		end
	end
	if not pob_has_quest_nodes or not build.spec then return nil end
	for _, node in pairs(build.spec.allocNodes or {}) do
		if node.isQuestReward then return 0 end
	end
	local config = build.configTab
	local set = config and config.configSets and config.configSets[config.activeConfigSetId]
	for _, block in ipairs(set and set.customModsList or {}) do
		if block.enabled ~= false and tostring(block.text or ""):lower():find("%d+ to spirit") then return 0 end
	end
	return 1
end

local function collect_metrics()
	local out = build.calcsTab.mainOutput or {}
	local raw = {}
	for _, k in ipairs(METRIC_FIELDS) do
		-- Absence is not a measured zero. In particular, an invalid selected
		-- attack may have no DPS/Speed output at all.
		if type(out[k]) == "number" then raw[k] = out[k] end
	end
	for _, k in ipairs(PLAYER_AILMENT_FIELDS) do
		if type(out[k]) == "number" then raw[k] = out[k] end
	end
	for _, k in ipairs(MODE_OUTPUT_FIELDS) do
		if type(out[k]) == "number" then raw[k] = out[k] end
	end
	local hand = type(out.MainHand) == "table" and out.MainHand or nil
	for _, k in ipairs(HIT_TYPE_FIELDS) do
		local value = out[k]
		if type(value) ~= "number" and hand then value = hand[k] end
		if type(value) == "number" and value == value then raw[k] = value end
	end
	-- TRUST-01A: the loaded character's level (PoB build state), for item level-requirement checks.
	if type(build.characterLevel) == "number" then raw.CharacterLevel = build.characterLevel end
	-- The newest passive tree PoB ships ("0_5" -> 5, "1_0" -> 100) and the loaded spec's tree, as numbers.
	-- A PoB without the game's current tree computes tree-derived stats (attributes first) for an older tree.
	local function tree_number(version)
		local major, minor = tostring(version or ""):match("^(%d+)_(%d+)$")
		if major then return tonumber(major) * 100 + tonumber(minor) end
		return nil
	end
	raw.PobTreeVersion = tree_number(latestTreeVersion)
	raw.BuildTreeVersion = tree_number(build.spec and build.spec.treeVersion)
	raw.QuestRewardsMissing = quest_rewards_missing()
	local minion = collect_actor_output(out.Minion)
	if minion then
		for k, value in pairs(minion) do
			raw["Minion." .. k] = value
		end
	end
	-- CORPUS-02F: PoB reports a totem skill's damage for one totem. The number of totems the
	-- main group's summoning skill may keep is a separate PoB output that its DPS does not
	-- include, so it is exposed as evidence to detect items that change it.
	local totem_limit = group_totem_limit and group_totem_limit() or nil
	if totem_limit then raw.GroupTotemLimit = totem_limit end
	-- Effective cap = clamped resist + missing-to-cap. Overcap does not raise the cap.
	for _, elem in ipairs({"Fire", "Cold", "Lightning", "Chaos"}) do
		local resist = out[elem .. "Resist"]
		local missing = out["Missing" .. elem .. "Resist"]
		if type(resist) == "number" and type(missing) == "number" then
			raw[elem .. "ResistMax"] = resist + missing
		end
	end
	return raw
end

local function sorted_keys(t)
	local ids = {}
	for id in pairs(t or {}) do
		ids[#ids + 1] = id
	end
	table.sort(ids)
	return ids
end

local function tree_node_ids()
	return sorted_keys(build.spec.allocNodes)
end

local function active_tree_set()
	local tab = build.treeTab
	if not tab then
		return { index = 1, title = "Default", tree_version = nil, alloc_mode = 0 }
	end
	local index = tab.activeSpec or 1
	local spec = tab.specList and tab.specList[index] or build.spec
	return {
		index = index,
		title = spec and (spec.title or "Default") or "Default",
		tree_version = spec and spec.treeVersion or nil,
		alloc_mode = (build.spec and build.spec.allocMode) or 0,
	}
end

-- Socketed jewels only. PoB writes an empty socket as item 0 when it fills the slots: after loading a build with items,
-- but for a build without any item only at the first swap. Listing the empty ones made every Item Check of such a build
-- fail its restore check.
local function jewel_fingerprint()
	local out = {}
	for _, nid in ipairs(sorted_keys(build.spec.jewels or {})) do
		local item_id = build.spec.jewels[nid]
		if item_id and item_id > 0 then
			out[#out + 1] = { node_id = nid, item_id = item_id }
		end
	end
	return out
end

local function mastery_fingerprint()
	local out = {}
	for _, nid in ipairs(sorted_keys(build.spec.masterySelections or {})) do
		out[#out + 1] = { node_id = nid, effect = build.spec.masterySelections[nid] }
	end
	return out
end

local function override_fingerprint()
	return sorted_keys(build.spec.hashOverrides or {})
end

local function weapon_set_fingerprint()
	local out = {}
	for _, nid in ipairs(tree_node_ids()) do
		local node = build.spec.nodes[nid]
		local mode = node and (node.allocMode or 0) or 0
		if mode ~= 0 then
			out[#out + 1] = { node_id = nid, alloc_mode = mode }
		end
	end
	return out
end

local PRODUCT_TYPES = {
	Normal = "SMALL",
	Notable = "NOTABLE",
	Keystone = "KEYSTONE",
	Socket = "SOCKET",
	ClassStart = "CLASS_START",
	AscendClassStart = "ASCEND_START",
	Mastery = "MASTERY",
	OnlyImage = "OTHER",
}

local function classify_node(node)
	local ntype = node.type or "Normal"
	local product = PRODUCT_TYPES[ntype] or "OTHER"
	local support = "SUPPORTED"
	local reason = nil
	if ntype == "Socket" or ntype == "Mastery" or ntype == "ClassStart" or ntype == "AscendClassStart" or ntype == "OnlyImage" or node.containJewelSocket or node.isJewelSocket then
		support = "UNSUPPORTED_SPECIAL_NODE"
		reason = ntype
	elseif node.isMultipleChoice or node.isMultipleChoiceOption then
		support = "UNSUPPORTED_SPECIAL_NODE"
		reason = "multiple_choice"
	elseif node.expansionJewel then
		support = "UNSUPPORTED_SPECIAL_NODE"
		reason = "expansion_jewel"
	end
	return product, support, reason
end

local function neighbor_ids(node)
	local ids = {}
	local seen = {}
	if node.linkedId then
		for _, oid in ipairs(node.linkedId) do
			if build.spec.nodes[oid] and not seen[oid] then
				seen[oid] = true
				ids[#ids + 1] = oid
			end
		end
	end
	for _, other in ipairs(node.linked or {}) do
		local oid = other.id
		if oid and build.spec.nodes[oid] and not seen[oid] then
			seen[oid] = true
			ids[#ids + 1] = oid
		end
	end
	table.sort(ids)
	return ids
end

local function node_payload(id, node)
	local product, support, reason = classify_node(node)
	local path_dist = node.pathDist
	if type(path_dist) ~= "number" or path_dist >= 1000 then
		path_dist = nil
	end
	local x, y = node.x, node.y
	if type(x) ~= "number" then x = nil end
	if type(y) ~= "number" then y = nil end
	local constraints = nil
	if node.unlockConstraint and node.unlockConstraint.nodes then
		constraints = {}
		for _, cid in ipairs(node.unlockConstraint.nodes) do
			constraints[#constraints + 1] = cid
		end
	end
	return {
		id = id,
		name = node.dn or node.name or "",
		type = product,
		pob_type = node.type or "Normal",
		x = x,
		y = y,
		allocated = node.alloc and true or false,
		alloc_mode = node.allocMode or 0,
		ascendancy = node.ascendancyName or nil,
		is_attribute = node.isAttribute and true or false,
		is_free = node.isFreeAllocate and true or false,
		support = support,
		support_reason = reason,
		neighbors = neighbor_ids(node),
		path_dist = path_dist,
		unlock_constraint = constraints,
	}
end

local function collect_tree_snapshot()
	local spec = build.spec
	local nodes = {}
	local edges = {}
	local edge_seen = {}
	local type_counts = {}
	local support_counts = {}
	local allocated = 0
	for _, id in ipairs(sorted_keys(spec.nodes)) do
		local node = spec.nodes[id]
		if node and node.type ~= "OnlyImage" then
			local payload = node_payload(id, node)
			nodes[#nodes + 1] = payload
			type_counts[payload.type] = (type_counts[payload.type] or 0) + 1
			support_counts[payload.support] = (support_counts[payload.support] or 0) + 1
			if payload.allocated then
				allocated = allocated + 1
			end
			for _, oid in ipairs(payload.neighbors) do
				local a, b = id, oid
				if a > b then a, b = b, a end
				local key = tostring(a) .. ":" .. tostring(b)
				if not edge_seen[key] then
					edge_seen[key] = true
					edges[#edges + 1] = { a, b }
				end
			end
		end
	end
	local subgraph_count = 0
	for _ in pairs(spec.subGraphs or {}) do
		subgraph_count = subgraph_count + 1
	end
	local class_name, ascend_name
	if spec.tree and spec.curClassId and spec.tree.classes[spec.curClassId] then
		class_name = spec.tree.classes[spec.curClassId].name
		local asc = spec.tree.classes[spec.curClassId].classes
		if asc and spec.curAscendClassId and asc[spec.curAscendClassId] then
			ascend_name = asc[spec.curAscendClassId].name
		end
	end
	local set = active_tree_set()
	-- Weapon set passive points, as PoB's own progress estimate counts them (Build.lua EstimatePlayerProgress):
	-- each set has its own pool of `max` points; `used[n]` are the nodes allocated with set n's points.
	local weapon_sets = nil
	if spec.CountAllocNodes then
		local count_ok, _u, _a, _s, _k, set1, set2, set3 = pcall(spec.CountAllocNodes, spec)
		if count_ok then
			local output = build.calcsTab and build.calcsTab.mainOutput or {}
			local extra = tonumber(output.PassivePointsToWeaponSetPoints) or 0
			weapon_sets = {
				count = math.max(weapon_set_count(), (tonumber(set3) or 0) > 0 and 3 or 2),
				calc_weapon_set = weapon_set_number(),
				points_max = (tonumber(build.maxWeaponSets) or 0) + extra,
				used = { tonumber(set1) or 0, tonumber(set2) or 0, tonumber(set3) or 0 },
			}
		end
	end
	return {
		tree_set = set,
		class = class_name,
		ascendancy = ascend_name,
		nodes = nodes,
		edges = edges,
		jewels = jewel_fingerprint(),
		mastery = mastery_fingerprint(),
		stats = {
			node_count = #nodes,
			edge_count = #edges,
			allocated_count = allocated,
			types = type_counts,
			support = support_counts,
			subgraph_count = subgraph_count,
			weapon_sets = weapon_sets,
		},
	}
end

local function ids_to_nodes(ids)
	local spec = build.spec
	local path = {}
	for _, raw_id in ipairs(ids or {}) do
		local id = tonumber(raw_id)
		local node = id and spec.nodes[id]
		if not node then
			return nil, id or raw_id
		end
		path[#path + 1] = node
	end
	return path
end

local function sync_loadouts()
	if build and build.SyncLoadouts then
		build:SyncLoadouts(true)
	end
end

local function active_loadout_name()
	if not build or not build.treeTab then
		return nil
	end
	local spec = build.treeTab.specList[build.treeTab.activeSpec]
	return spec and (spec.title or "Default") or nil
end

-- PoB2 added GetLoadoutByName/SetActiveLoadout together with the managed
-- loadouts API (upstream 425f8a30). Older PoB2 builds expose the same
-- loadout semantics through the tab set lists and the link maps populated by
-- SyncLoadouts. Keep that implementation here rather than selecting a tree
-- alone: a loadout is only valid when its tree, item, skill, and config sets
-- all resolve together.
-- A tree spec by its own title. PoB's GetSpecList (and so GetLoadoutByName) prefixes
-- every spec that is not on the newest tree with "[<version>] ", so once a PoB release
-- ships a newer tree (v0.25.0: 1_0) an unlinked loadout of an older build no longer
-- finds its tree by name.
local function spec_id_by_title(tree_tab, name)
	for id, spec in ipairs((tree_tab and tree_tab.specList) or {}) do
		if (spec.title or "Default") == name then
			return id
		end
	end
	return nil
end

local function complete_loadout(loadout)
	return loadout and loadout.specId ~= nil and loadout.itemSetId ~= nil
		and loadout.skillSetId ~= nil and loadout.configSetId ~= nil
end

function M.resolve_loadout_compat(build_mode, name)
	if type(build_mode.GetLoadoutByName) == "function" and type(build_mode.SetActiveLoadout) == "function" then
		local loadout = build_mode:GetLoadoutByName(name)
		-- PoB returns whatever parts it found and SetActiveLoadout applies only those;
		-- without the tree it would switch the sets but keep another loadout's tree.
		if loadout and loadout.specId == nil then
			loadout.specId = spec_id_by_title(build_mode.treeTab, name)
		end
		return loadout, "native"
	end

	local tree_tab = build_mode.treeTab
	local items_tab = build_mode.itemsTab
	local skills_tab = build_mode.skillsTab
	local config_tab = build_mode.configTab
	if not (tree_tab and items_tab and skills_tab and config_tab
		and type(tree_tab.GetSpecList) == "function"
		and type(tree_tab.SetActiveSpec) == "function"
		and type(items_tab.SetActiveItemSet) == "function"
		and type(skills_tab.SetActiveSkillSet) == "function"
		and type(config_tab.SetActiveConfigSet) == "function") then
		return nil, "unsupported"
	end

	local function linked_set_id(special_links, value)
		local link_id = string.match(value, "%{(%w+)%}")
		local linked = link_id and special_links and special_links[link_id]
		return linked and linked.setId or nil
	end

	local function find_set_id(order_list, value, sets, special_links)
		for _, set_id in ipairs(order_list or {}) do
			local set = sets and sets[set_id]
			if set and value == (set.title or "Default") then
				return set_id
			end
		end
		return linked_set_id(special_links, value)
	end

	local function find_tree_id(tree_list, value, special_links)
		for id, title in ipairs(tree_list or {}) do
			if value == title then
				return id
			end
		end
		return spec_id_by_title(tree_tab, value) or linked_set_id(special_links, value)
	end

	local one_skill = #skills_tab.skillSetOrderList == 1
	local one_item = #items_tab.itemSetOrderList == 1
	local one_config = #config_tab.configSetOrderList == 1
	local spec_id = find_tree_id(tree_tab:GetSpecList(), name, build_mode.treeListSpecialLinks)
	local item_id = one_item and items_tab.itemSetOrderList[1]
		or find_set_id(items_tab.itemSetOrderList, name, items_tab.itemSets, build_mode.itemListSpecialLinks)
	local skill_id = one_skill and skills_tab.skillSetOrderList[1]
		or find_set_id(skills_tab.skillSetOrderList, name, skills_tab.skillSets, build_mode.skillListSpecialLinks)
	local config_id = one_config and config_tab.configSetOrderList[1]
		or find_set_id(config_tab.configSetOrderList, name, config_tab.configSets, build_mode.configListSpecialLinks)

	if not (spec_id and item_id and skill_id and config_id) then
		return nil, "not_found"
	end
	return {
		specId = spec_id,
		itemSetId = item_id,
		skillSetId = skill_id,
		configSetId = config_id,
	}, "legacy"
end

function M.activate_loadout_compat(build_mode, loadout, api)
	if api == "native" then
		build_mode:SetActiveLoadout(loadout)
		return
	end

	-- This is the pre-managed-loadouts selection sequence from PoB2 Build.lua.
	if loadout.specId ~= build_mode.treeTab.activeSpec then
		build_mode.treeTab:SetActiveSpec(loadout.specId)
	end
	if loadout.itemSetId ~= build_mode.itemsTab.activeItemSetId then
		build_mode.itemsTab:SetActiveItemSet(loadout.itemSetId)
	end
	if loadout.skillSetId ~= build_mode.skillsTab.activeSkillSetId then
		build_mode.skillsTab:SetActiveSkillSet(loadout.skillSetId)
	end
	if loadout.configSetId ~= build_mode.configTab.activeConfigSetId then
		build_mode.configTab:SetActiveConfigSet(loadout.configSetId)
	end
	if type(build_mode.SyncLoadouts) == "function" then
		build_mode:SyncLoadouts(true)
	end
end

local function legacy_loadouts()
	local loadouts = {}
	local seen = {}
	local controls = build.controls and build.controls.buildLoadouts
	for _, name in ipairs((controls and controls.list) or {}) do
		local loadout, api = M.resolve_loadout_compat(build, name)
		if loadout and api == "legacy" and not seen[name] then
			loadouts[#loadouts + 1] = { name = name, index = #loadouts + 1 }
			seen[name] = true
		end
	end
	return loadouts
end

local function list_tree_sets()
	local tab = build.treeTab
	local sets = {}
	local active = 1
	if tab then
		active = tab.activeSpec or 1
		for index, spec in ipairs(tab.specList or {}) do
			sets[#sets + 1] = {
				id = tostring(index),
				index = index,
				title = spec.title or ("Tree " .. tostring(index)),
				tree_version = spec.treeVersion,
				active = index == active,
			}
		end
	end
	return { tree_sets = sets, active_index = active }
end

local function set_active_tree_set(tree_set_id)
	local tab = build.treeTab
	if not tab then
		return list_tree_sets()
	end
	local index = tonumber(tree_set_id) or tab.activeSpec or 1
	if tab.specList[index] then
		tab:SetActiveSpec(index, true)
		build.spec = tab.specList[index]
		recalc()
	end
	return list_tree_sets()
end

local function list_loadouts()
	sync_loadouts()
	local loadouts = {}
	for index, spec in ipairs(build.loadoutsList or {}) do
		loadouts[#loadouts + 1] = {
			name = spec.title or "Default",
			index = index,
		}
	end
	if #loadouts == 0 then
		loadouts = legacy_loadouts()
	end
	-- Unlinked loadouts whose tree is not the newest one: PoB leaves them out of
	-- loadoutsList (see spec_id_by_title), yet their sets still match by name.
	local seen = {}
	for _, entry in ipairs(loadouts) do
		seen[entry.name] = true
	end
	for _, spec in ipairs((build.treeTab and build.treeTab.specList) or {}) do
		local name = spec.title or "Default"
		if not seen[name] and not name:match("%{[%w,]+%}") and complete_loadout(M.resolve_loadout_compat(build, name)) then
			loadouts[#loadouts + 1] = { name = name, index = #loadouts + 1 }
			seen[name] = true
		end
	end
	local active = active_loadout_name()
	STATE.active_loadout = active
	return {
		loadouts = loadouts,
		active = active,
	}
end

local function coerce_item_set_id(item_set_id)
	if item_set_id == nil or item_set_id == "" then
		return nil
	end
	local sets = build.itemsTab.itemSets
	if sets[item_set_id] then
		return item_set_id
	end
	local numeric = tonumber(item_set_id)
	if numeric ~= nil and sets[numeric] then
		return numeric
	end
	local as_string = tostring(item_set_id)
	if sets[as_string] then
		return as_string
	end
	return nil
end

local function list_item_sets()
	local item_sets = {}
	for order, set_id in ipairs(build.itemsTab.itemSetOrderList) do
		local set = build.itemsTab.itemSets[set_id]
		item_sets[#item_sets + 1] = {
			id = set_id,
			title = set and set.title or "",
			order = order,
			active = set_id == build.itemsTab.activeItemSetId,
		}
	end
	STATE.active_item_set_id = build.itemsTab.activeItemSetId
	return {
		item_sets = item_sets,
		active_id = build.itemsTab.activeItemSetId,
		follow_loadout = true,
	}
end

-- AMMO-01: defined next to main_skill_identity(); declared here so the loadout/item-set switches can settle
-- the main effect before they read metrics.
local settle_main_effect

-- PERF-01: re-activating what is already active, on a state PoB has already calculated, changes nothing.
-- Item Check, the tree snapshot and the baseline capture each re-assert the loadout / item set before they
-- read; on a heavy build every one of those was a full PoB recalculation (130-420 ms measured, per call,
-- per Item Check). The live PoB state decides, not a cache: the ids must be the ones PoB currently reports
-- AND no recalculation may be pending. Anything else (a different id, buildFlag set, an id this PoB version
-- does not expose) takes the original path unchanged. The settle and the response are never skipped.
local function loadout_is_active(loadout)
	if build.buildFlag then
		return false
	end
	local tree, items, skills, config = build.treeTab, build.itemsTab, build.skillsTab, build.configTab
	if not (tree and items and skills and config) then
		return false
	end
	return loadout.specId ~= nil and loadout.specId == tree.activeSpec
		and loadout.itemSetId ~= nil and loadout.itemSetId == items.activeItemSetId
		and loadout.skillSetId ~= nil and loadout.skillSetId == skills.activeSkillSetId
		and loadout.configSetId ~= nil and loadout.configSetId == config.activeConfigSetId
end

local function set_active_loadout(name, force)
	if not name or name == "" then
		return list_loadouts()
	end
	sync_loadouts()
	local loadout, api = M.resolve_loadout_compat(build, name)
	if not loadout then
		if api == "unsupported" then
			error({
				code = "POB_LOADOUT_API_UNSUPPORTED",
				message = "Installed Path of Building version is incompatible with loadout switching. Update Path of Building and reload the build.",
			})
		end
		error({ code = "LOADOUT_NOT_FOUND", message = "unknown loadout: " .. tostring(name), details = { name = name } })
	end
	if force or not loadout_is_active(loadout) then
		M.activate_loadout_compat(build, loadout, api)
		recalc()
	end
	settle_main_effect()
	STATE.active_loadout = active_loadout_name()
	STATE.active_item_set_id = build.itemsTab.activeItemSetId
	return {
		active = STATE.active_loadout,
		active_item_set_id = STATE.active_item_set_id,
		fingerprint = M.fingerprint_components(),
		metrics = collect_metrics(),
	}
end

local function set_active_item_set(item_set_id, force)
	if not item_set_id or item_set_id == "" then
		return list_item_sets()
	end
	local resolved = coerce_item_set_id(item_set_id)
	if not resolved then
		error({ code = "ITEM_SET_NOT_FOUND", message = "unknown item set: " .. tostring(item_set_id), details = { item_set_id = item_set_id } })
	end
	-- PERF-01: see loadout_is_active. Same item set, nothing pending: PoB's own SetActiveItemSet would
	-- reassign the same slots and recalculate to the same outputs.
	if force or build.buildFlag or resolved ~= build.itemsTab.activeItemSetId then
		build.itemsTab:SetActiveItemSet(resolved)
		recalc()
	end
	settle_main_effect()
	STATE.active_item_set_id = resolved
	return {
		active_id = resolved,
		fingerprint = M.fingerprint_components(),
		metrics = collect_metrics(),
	}
end

-- Identity of a socket group's selected active skill. Stable across item swaps for
-- gem groups; item-granted groups carry `source` ("Item:<id>:<name>").
-- PoB stat-set labels and positions are display information, not semantic IDs.
-- Fingerprint the granted effect's machine stat IDs/flags instead, and refuse
-- ambiguous duplicate fingerprints on multi-set effects.
local STAT_SET_IDENTITY_CACHE = setmetatable({}, { __mode = "k" })

local function stat_set_signature(set)
	if type(set) ~= "table" then return "" end
	local ids = {}
	for _, id in ipairs(set.stats or {}) do
		if type(id) == "string" then ids[#ids + 1] = "s:" .. id end
	end
	for key, value in pairs(set.baseFlags or {}) do
		if value then ids[#ids + 1] = "f:" .. tostring(key) end
	end
	for key in pairs(set.statMap or {}) do
		ids[#ids + 1] = "m:" .. tostring(key)
	end
	for _, entry in ipairs(set.constantStats or {}) do
		if type(entry) == "table" and type(entry[1]) == "string" then
			ids[#ids + 1] = "c:" .. entry[1]
		end
	end
	table.sort(ids)
	return table.concat(ids, ";")
end

local function stat_set_catalog(granted)
	local cached = STAT_SET_IDENTITY_CACHE[granted]
	if cached then return cached end
	local sets = granted.statSets or {}
	local signatures, counts, catalog = {}, {}, {}
	for index, set in ipairs(sets) do
		local signature = stat_set_signature(set)
		signatures[index] = signature
		counts[signature] = (counts[signature] or 0) + 1
	end
	for index, set in ipairs(sets) do
		local signature = signatures[index]
		local unique = #sets == 1 or (signature ~= "" and counts[signature] == 1)
		catalog[index] = { set = set, key = unique and (granted.id .. ":" .. (#sets == 1 and "sole-set" or signature)) or "", resolved = unique }
	end
	STAT_SET_IDENTITY_CACHE[granted] = catalog
	return catalog
end

local function stat_set_has_stat(set, stat_id)
	if type(set) ~= "table" then return false end
	for _, id in ipairs(set.stats or {}) do
		if id == stat_id then return true end
	end
	return false
end

local function selected_stat_set(granted, src)
	if not granted then return 1, nil, "", false, 0 end
	local count = #(granted.statSets or {})
	local chosen = src and src.statSet and (src.statSet[granted.id] or src.statSet.index) or 1
	local entry = stat_set_catalog(granted)[chosen]
	if not entry then return chosen, nil, "", false, count end
	return chosen, entry.set, entry.key, entry.resolved, count
end

local PART_IDENTITY_CACHE = setmetatable({}, { __mode = "k" })

local function part_signature(part)
	local ids = {}
	for key, value in pairs(part) do
		if key ~= "name" and (type(value) == "boolean" or type(value) == "number") then
			ids[#ids + 1] = tostring(key) .. "=" .. tostring(value)
		end
	end
	for _, id in ipairs(part.stats or {}) do
		if type(id) == "string" then ids[#ids + 1] = "s:" .. id end
	end
	table.sort(ids)
	return table.concat(ids, ";")
end

local function part_catalog(granted)
	local cached = PART_IDENTITY_CACHE[granted]
	if cached then return cached end
	local parts = granted.parts or {}
	local signatures, counts, catalog = {}, {}, {}
	for index, part in ipairs(parts) do
		local signature = part_signature(part)
		signatures[index] = signature
		counts[signature] = (counts[signature] or 0) + 1
	end
	for index, part in ipairs(parts) do
		local signature = signatures[index]
		local unique = signature ~= "" and counts[signature] == 1
		catalog[index] = { part = part, key = unique and (granted.id .. ":" .. signature) or "", resolved = unique }
	end
	PART_IDENTITY_CACHE[granted] = catalog
	return catalog
end

local function selected_part(granted, src)
	local parts = granted and granted.parts or {}
	if #parts == 0 then return nil, "", (granted and granted.id or "") .. ":whole", true, 0 end
	if #parts == 1 then return 1, parts[1].name or "", granted.id .. ":sole-part", true, 1 end
	local index = src and src.skillPart or 1
	local entry = part_catalog(granted)[index]
	if not entry then return index, "", "", false, #parts end
	return index, entry.part.name or "", entry.key, entry.resolved, #parts
end

local function group_semantic_key(group)
	local gems = {}
	for index, gem in ipairs(group.gemList or {}) do
		local id = gem.gemData and gem.gemData.id or gem.skillId
			or (gem.grantedEffect and gem.grantedEffect.id) or ""
		gems[#gems + 1] = table.concat({
			tostring(index), tostring(id), tostring(gem.level or ""),
			tostring(gem.quality or ""), tostring(gem.enabled ~= false),
		}, ":")
	end
	return table.concat({
		group.source ~= nil and tostring(group.source) or "gem",
		tostring(group.slot or ""),
		tostring(group.label or ""),
		table.concat(gems, ","),
	}, "|")
end

local function effect_semantic_key(identity)
	if not identity then return "" end
	return table.concat({
		identity.group_id or "", identity.skill_id or "", identity.source_gem_id or "",
		tostring(identity.source_gem_index or ""), identity.stat_set_key or "",
		identity.part_key or "", identity.actor_id or "", identity.actor_skill or "",
	}, "|")
end

-- `override_env` lets a caller supply a different (already-computed) calc environment
-- to source the calc-derived fields (stage_count/calculation_mode/active_flags) from,
-- instead of the shared `build.calcsTab.mainEnv`. Used by cached_group_report (PERF-09)
-- to reconstruct identity from a GlobalCache-cached per-skill Env without requiring
-- `index` to actually be `build.mainSocketGroup`. Every existing caller omits it, which
-- reduces to exactly today's behaviour (`index == build.mainSocketGroup and ...`).
-- AMMO-01: groups whose saved main effect was a crossbow ammo "Load" action and was resolved to the gem's fired
-- effect (see settle_main_effect). Weak-keyed by the PoB group table, so a reloaded build starts empty.
local EFFECT_REDIRECTS = setmetatable({}, { __mode = "k" })

-- A crossbow ammo effect ("Load Permafrost Bolts") is the parameter carrier for the gem's fired effect: PoB itself
-- copies its bolt count, reload speed and mana cost onto that sibling (calcCrossbowAmmoStats), and the game data marks
-- its stat set base_deal_no_damage. PoB still computes a number for the load effect (what its supports add to the
-- action) that does not read the weapon, so it is never a damage measure.
local function is_ammo_load_effect(granted, stat_data)
	return granted ~= nil and type(granted.skillTypes) == "table"
		and granted.skillTypes[SkillType.CrossbowAmmoSkill] == true
		and stat_set_has_stat(stat_data, "base_deal_no_damage")
end

-- AMMO-01: whether the selected effect is a legitimate damage-evaluation target. Not "PoB produced numbers"
-- (that is `calculable`): PoB's own data must not declare that the effect deals no damage while giving it no damage
-- flag, and it must not be an ammo load action. Evidence only (stat flags and skill types), never names; a selected
-- minion actor keeps its effect a target because the minion's output is what is read.
local DAMAGE_BEARING_FLAGS = { hit = true, dot = true, attack = true, spell = true, minion = true }

local function damage_target_state(granted, stat_data, src)
	if is_ammo_load_effect(granted, stat_data) then
		return false, "AMMO_LOAD_DEALS_NO_DAMAGE"
	end
	if stat_set_has_stat(stat_data, "base_deal_no_damage") then
		for flag, on in pairs(stat_data.baseFlags or {}) do
			if on and DAMAGE_BEARING_FLAGS[flag] then
				return true, ""
			end
		end
		if src and (src.skillMinionCalcs or src.skillMinion) then
			return true, ""
		end
		return false, "DECLARES_NO_DAMAGE"
	end
	return true, ""
end
M.damage_target_state = damage_target_state

local function group_identity(index, group, override_env, override_skill, override_selector)
	local selector = override_selector or group.mainActiveSkill or 1
	local skill = override_skill or (group.displaySkillList and group.displaySkillList[selector])
	local effect = skill and skill.activeEffect
	local granted = effect and effect.grantedEffect
	-- The selected stat set ("Projectile" vs "Damage over Time") decides what PoB's
	-- main output measures for multi-part skills; showAverage makes CombinedDPS per-hit.
	-- The gem instance stores the selection per granted effect (srcInstance.statSet[id]);
	-- display-list effects are not calculated skills, so read the label from the data.
	local src = effect and effect.srcInstance
	local source_gem_index = nil
	for gem_index, gem in ipairs(group.gemList or {}) do
		if gem == src then
			source_gem_index = gem_index
			break
		end
	end
	local stat_index, stat_data, stat_key, stat_resolved, stat_count = selected_stat_set(granted, src)
	local part_index, part_name, part_key, part_resolved, part_count = selected_part(granted, src)
	local flags = effect and effect.statSet and effect.statSet.skillFlags
	local env = override_env
	if env == nil and override_skill == nil and index == build.mainSocketGroup then
		env = build.calcsTab.mainEnv
	end
	local active = env and env.player and env.player.mainSkill
	local active_flags = active and active.skillFlags or flags or {}
	local staged = active_flags.multiStage or (part_count > 0 and granted.parts[part_index or 1] and granted.parts[part_index or 1].stages)
	local configured_stage = src and src.skillStageCount
	local stage_count = staged and (configured_stage or (active and active.skillData and active.skillData.stagesMin) or 1) or nil
	local calculation_mode = active_flags.channelRelease and "CHANNEL_RELEASE"
		or (active_flags.channel and "CHANNEL") or "DIRECT"
	local identity = {
		index = index,
		stat_set = stat_data and stat_data.label or "",
		stat_set_index = stat_index,
		stat_set_count = stat_count,
		stat_set_key = stat_key,
		stat_set_resolved = stat_resolved,
		part_index = part_index,
		part_name = part_name,
		part_key = part_key,
		part_resolved = part_resolved,
		part_count = part_count,
		stage_count = stage_count,
		stage_explicit = configured_stage ~= nil,
		calculation_mode = calculation_mode,
		actor_id = src and tostring(src.skillMinionCalcs or src.skillMinion or "") or "",
		actor_skill = src and tostring(src.skillMinionSkillCalcs or src.skillMinionSkill or "") or "",
		show_average = (flags and flags.showAverage) and true or false,
		-- CORPUS-02D1: the game data marks stat sets whose "hit" only carries an
		-- ailment (e.g. Poisonburst Arrow's Poison Burst). PoB still computes a
		-- TotalDPS for that fake hit, and CombinedDPS includes it.
		stat_set_no_hit_damage = stat_set_has_stat(stat_data, "display_statset_no_hit_damage"),
		-- AMMO-01: the selected effect is a crossbow ammo "Load" action (no damage of its own).
		ammo_load_effect = is_ammo_load_effect(granted, stat_data),
		damage_target = (damage_target_state(granted, stat_data, src)),
		damage_target_reason = select(2, damage_target_state(granted, stat_data, src)),
		effect_redirect = (function()
			local redirect = EFFECT_REDIRECTS[group]
			return redirect and redirect.to_selector == selector and redirect or nil
		end)(),
		-- PoB flags are only a cheap discovery hint; a displayed component
		-- still requires a directly calculated output from skill_report.
		-- A selected minion actor is also a hint: PoB's Fire/Sand Djinn summon
		-- stat sets carry empty baseFlags although PoB calculates their minion.
		native_damage_candidate = ((flags and (flags.hit or flags.dot or flags.minion))
			or (src and (src.skillMinionCalcs or src.skillMinion))) and true or false,
		label = group.label or "",
		display_label = group.displayLabel or "",
		source = group.source or "",
		slot = group.slot or "",
		enabled = group.enabled and true or false,
		slot_enabled = group.slotEnabled ~= false,
		main_active_skill = group.mainActiveSkill or 1,
		effect_selector = selector,
		skill_name = granted and granted.name or "",
		skill_id = granted and granted.id or "",
		source_gem_id = effect and effect.gemData and effect.gemData.id
			or (src and src.gemData and src.gemData.id)
			or (src and src.skillId) or "",
		source_gem_index = source_gem_index,
		skill_level = effect and effect.level or nil,
		is_main = index == build.mainSocketGroup,
		gems = (function()
			local names = {}
			for _, gem in ipairs(group.gemList or {}) do
				names[#names + 1] = gem.nameSpec or ""
			end
			return names
		end)(),
	}
	identity.damage_owner = (identity.actor_id or "") ~= "" and "MINION" or "PLAYER"
	identity.output_table = identity.damage_owner == "MINION" and "mainOutput.Minion" or "mainOutput"
	identity.group_id = group_semantic_key(group)
	identity.semantic_id = effect_semantic_key(identity)
	return identity
end

local function component_reference(identity)
	return {
		semantic_id = identity.semantic_id,
		group_id = identity.group_id,
		effect_id = identity.skill_id,
		source_gem_id = identity.source_gem_id,
		source_gem_index = identity.source_gem_index,
		owner = identity.damage_owner or ((identity.actor_id or "") ~= "" and "MINION" or "PLAYER"),
		stat_set_key = identity.stat_set_key or "",
		part_key = identity.part_key or "",
		stage_count = identity.stage_count,
		calculation_mode = identity.calculation_mode or "DIRECT",
		output_table = identity.output_table or "mainOutput",
		group_selector = identity.index,
		effect_selector = identity.effect_selector,
		-- AMMO-01: "calculable" only means PoB produced numbers. An ammo load action is not a legitimate damage
		-- target for ExileLens whatever number PoB reports for it.
		damage_target = identity.damage_target ~= false,
		damage_target_reason = identity.damage_target_reason or "",
	}
end

-- `override_out` lets a caller supply a different output table (e.g. a GlobalCache-cached
-- skill's own `Env.player.output`) instead of the shared `build.calcsTab.mainOutput`. Every
-- existing caller omits it, which is exactly today's behaviour.
local function offense_output(override_out)
	local out = override_out or build.calcsTab.mainOutput or {}
	local row = {}
	for _, k in ipairs(ACTOR_OUTPUT_FIELDS) do
		row[k] = num(out[k])
	end
	for _, k in ipairs(PLAYER_AILMENT_FIELDS) do
		if type(out[k]) == "number" then row[k] = out[k] end
	end
	for _, k in ipairs(MODE_OUTPUT_FIELDS) do
		if type(out[k]) == "number" then row[k] = out[k] end
	end
	row.Minion = collect_actor_output(out.Minion)
	return row
end

local function effect_invariants(out, group)
	local values = {}
	out = out or {}
	for _, field in ipairs(EFFECT_INVARIANT_FIELDS) do
		local value = field == "GroupCount" and group.groupCount or out[field]
		if type(value) == "number" or type(value) == "boolean" then
			values[field] = value
		end
	end
	return values
end

local function per_hit_combined_signature(out)
	local combined, average, dps = out.CombinedDPS, out.AverageDamage, out.TotalDPS
	-- PoB's showAverage skills report CombinedDPS == AverageDamage (per use). TotalDPS is the
	-- per-second rate, which is above it for fast skills and below it for cooldown-limited
	-- ones (e.g. Cluster Grenade, 0.15 uses/s). Ordinary skills only match when the rate
	-- equals the per-use value exactly, which is excluded.
	return type(combined) == "number" and type(average) == "number" and type(dps) == "number"
		and combined > 0 and dps > 0
		and math.abs(dps - combined) > math.max(0.000001, math.abs(combined) * 0.000001)
		and math.abs(combined - average) <= math.max(0.000001, math.abs(average) * 0.000001)
end

local function attach_damage_owner(identity)
	if not identity then return nil end
	local out = build.calcsTab.mainOutput or {}
	-- Some display-list skillFlags are stale until skill_report forces another
	-- recalc. PoB's per-hit output signature is stable in the same calculation.
	identity.show_average = identity.show_average or per_hit_combined_signature(out)
	if collect_actor_output(out.Minion) then
		identity.damage_owner = "MINION"
		identity.output_table = "mainOutput.Minion"
	else
		identity.damage_owner = "PLAYER"
		identity.output_table = "mainOutput"
	end
	identity.semantic_id = effect_semantic_key(identity)
	return identity
end

-- ===== PERF-09: GlobalCache-backed native discovery ==========================
-- A normal recalc() (Build:OnFrame -> CalcsTabClass:BuildOutput() ->
-- calcs.buildOutput(build, "MAIN")) unconditionally runs a full calcs.perform() pass for
-- EVERY active skill in the build -- not only build.mainSocketGroup's -- via its
-- buildActiveSkill loop (Modules/Calcs.lua), and caches each pass's complete environment
-- in GlobalCache.cachedData.MAIN[uuid] (Modules/Common.lua's cacheData, keyed by
-- cacheSkillUUID). This is unconditional, undocumented-but-load-bearing PoB behaviour
-- (PoB's own gem-swap/trigger/mirage DPS previews already depend on it) -- see the
-- PERF-08 research report for the full trace. skill_report's per-group loop below can
-- therefore often read a group's output straight out of that cache instead of switching
-- mainSocketGroup and paying another full recalc() for it.
--
-- Proven equivalence (PERF-08 research + PERF-09 identity-gate tests): both the output
-- metrics AND the full identity block (including the three calc-derived fields --
-- stage_count/calculation_mode/show_average -- that group_identity() can only source
-- from a live calc env) match exactly between this path and today's authoritative
-- switch-and-recalc path, for PLAYER and MINION groups, baseline and candidate-equipped
-- states. See tests/integration/test_perf09_native_cache_identity.py.
--
-- Lifetime: GlobalCache is candidate-state-local, not a new ExileLens cache. A report is
-- read and copied into plain Lua tables (row.output/row.* below) immediately after the
-- candidate slot's own mandatory recalc -- the same recalc(), not an extra one -- and
-- nothing here retains a reference to entry.Env past this function returning. The next
-- recalc() (next slot, or the transaction's own restore) is free to invalidate/overwrite
-- GlobalCache; nothing here assumes it survives that.
--
-- Fallback is mandatory and per-group: GlobalCache is undocumented PoB internal state,
-- not a stable API. cached_group_report returns nil for anything it cannot prove --
-- UUID not found, entry missing, or entry/Env malformed -- and skill_report's loop falls
-- back to today's switch-and-recalc path for exactly that group when it does. A cache
-- miss on one group never affects any other requested group's result.

-- Test-only fault injection, shared by the get_skill_report RPC and tx_measure's
-- component_keys block: JSON arrays decode as 1..N Lua arrays; cached_group_report's
-- opts want O(1) index sets. Every production caller passes indices=nil, which returns
-- nil unchanged (skill_report_opts_from_params below then omits the corresponding opts
-- field entirely).
local function to_index_set(indices)
	if type(indices) ~= "table" then return nil end
	local set = {}
	for _, index in ipairs(indices) do
		set[tonumber(index)] = true
	end
	return set
end

-- Build cached_group_report's test-only opts table from an RPC params table. Every
-- production call site's params never sets these three fields, so this is nil/false for
-- everything except the PERF-09 identity-gate and fallback tests.
local function skill_report_opts_from_params(params)
	return {
		force_cache_miss_indices = to_index_set(params.force_cache_miss_indices),
		force_native_cache_unavailable = params.force_native_cache_unavailable and true or nil,
		corrupt_cache_indices = to_index_set(params.corrupt_cache_indices),
	}
end

-- Match group.displaySkillList's selected skill to its calc-time counterpart in
-- env.player.activeSkillList. These are NOT the same table objects (display-list rows are
-- rebuilt separately from the calc pass), so identity must go through the stable
-- gem/item source instance, not table equality on the display-list's `.activeEffect`.
local function resolve_effect_active_skill(group, env, display_skill)
	if not (env and env.player and env.player.activeSkillList) then
		return nil
	end
	local wanted_effect = display_skill and display_skill.activeEffect
	local wanted_src = wanted_effect and wanted_effect.srcInstance
	local wanted_id = wanted_effect and wanted_effect.grantedEffect and wanted_effect.grantedEffect.id
	if not wanted_src or not wanted_id then
		return nil
	end
	for _, active_skill in ipairs(env.player.activeSkillList) do
		if active_skill.socketGroup == group and active_skill.activeEffect
			and active_skill.activeEffect.srcInstance == wanted_src
			and active_skill.activeEffect.grantedEffect
			and active_skill.activeEffect.grantedEffect.id == wanted_id then
			return active_skill
		end
	end
	return nil
end

-- Largest ActiveTotemLimit PoB calculated for a totem skill of the main socket group, read
-- from GlobalCache (no extra frame). nil when the group has no calculated totem skill.
group_totem_limit = function()
	local group = build.skillsTab and build.skillsTab.socketGroupList[build.mainSocketGroup]
	local main_env = build.calcsTab and build.calcsTab.mainEnv
	local cached = GlobalCache and GlobalCache.cachedData and GlobalCache.cachedData.MAIN
	if not (group and main_env and cached) then return nil end
	local best = nil
	for _, display_skill in ipairs(group.displaySkillList or {}) do
		local matched = resolve_effect_active_skill(group, main_env, display_skill)
		if matched then
			local ok, uuid = pcall(cacheSkillUUID, matched, main_env)
			local entry = ok and uuid and cached[uuid] or nil
			local player = type(entry) == "table" and type(entry.Env) == "table" and entry.Env.player or nil
			local skill = type(player) == "table" and player.mainSkill or nil
			local effect = type(skill) == "table" and skill.activeEffect or nil
			local flags = type(effect) == "table" and type(effect.statSet) == "table" and effect.statSet.skillFlags or nil
			local limit = type(player) == "table" and type(player.output) == "table" and player.output.ActiveTotemLimit or nil
			if type(flags) == "table" and flags.totem and type(limit) == "number" then
				best = math.max(best or 0, limit)
			end
		end
	end
	return best
end

local function resolve_group_active_skill(group, env)
	local skill = group.displaySkillList and group.displaySkillList[group.mainActiveSkill or 1]
	return resolve_effect_active_skill(group, env, skill)
end

-- Build one skill_report() row for `index` entirely from GlobalCache -- zero PoB frames.
-- Returns nil (never errors) for anything that isn't provably available, so the caller's
-- fallback is always "did this return a row", never a try/catch around calc code.
-- `opts` (test-only; every production call site omits it, see skill_report):
--   force_cache_miss_indices  {[index]=true,...}  pretend this group's entry is absent
--   force_native_cache_unavailable  true           pretend GlobalCache.cachedData.MAIN itself is gone
--   corrupt_cache_indices     {[index]=true,...}  overwrite this group's real cache entry
--                                                  with a malformed table first, to prove the
--                                                  defensive checks below (not a crash) are
--                                                  what actually runs, not merely unit logic
local function cached_group_report(index, group, opts)
	opts = opts or {}
	if opts.force_native_cache_unavailable then
		return nil
	end
	if opts.force_cache_miss_indices and opts.force_cache_miss_indices[index] then
		return nil
	end
	local main_env = build.calcsTab.mainEnv
	local matched = resolve_group_active_skill(group, main_env)
	if not matched then
		return nil
	end
	local cached = GlobalCache and GlobalCache.cachedData and GlobalCache.cachedData.MAIN
	if not cached then
		return nil
	end
	local ok, uuid = pcall(cacheSkillUUID, matched, main_env)
	if not ok or not uuid then
		return nil
	end
	if opts.corrupt_cache_indices and opts.corrupt_cache_indices[index] then
		-- Test-only: simulate a malformed entry (UUID present, expected shape missing) to
		-- exercise the defensive checks below for real, not just by code inspection.
		cached[uuid] = { Name = "corrupted-for-test" }
	end
	local entry = cached[uuid]
	if type(entry) ~= "table" or type(entry.Env) ~= "table"
		or type(entry.Env.player) ~= "table" or type(entry.Env.player.output) ~= "table" then
		return nil
	end
	local env = entry.Env
	local row = group_identity(index, group, env)
	row.output = offense_output(env.player.output)
	row.show_average = row.show_average or per_hit_combined_signature(env.player.output)
	row.damage_owner = row.output.Minion and "MINION" or "PLAYER"
	row.output_table = row.output.Minion and "mainOutput.Minion" or "mainOutput"
	row.semantic_id = effect_semantic_key(row)
	return row
end

local MAX_CALCULABLE_EFFECTS = 8

local function cached_effect_report(index, group, display_skill, selector, opts)
	opts = opts or {}
	local main_env = build.calcsTab.mainEnv
	local matched = resolve_effect_active_skill(group, main_env, display_skill)
	if not matched then return nil, "CACHE_IDENTITY_MISS" end
	local cached = GlobalCache and GlobalCache.cachedData and GlobalCache.cachedData.MAIN
	if not cached then return nil, "CACHE_UNAVAILABLE" end
	local ok, uuid = pcall(cacheSkillUUID, matched, main_env)
	if not ok or not uuid then return nil, "CACHE_KEY_UNAVAILABLE" end
	if opts.force_cache_miss then return nil, "CACHE_MISS" end
	if opts.malformed_cache then return nil, "MALFORMED_EFFECT_CACHE" end
	local entry = cached[uuid]
	if entry == nil then return nil, "CACHE_MISS" end
	if type(entry) ~= "table" or type(entry.Env) ~= "table"
		or type(entry.Env.player) ~= "table" or type(entry.Env.player.output) ~= "table"
		or type(entry.Env.player.mainSkill) ~= "table" then
		return nil, "MALFORMED_EFFECT_CACHE"
	end
	local cached_skill = entry.Env.player.mainSkill
	local wanted_effect = display_skill and display_skill.activeEffect
	local cached_effect = cached_skill.activeEffect
	if not (wanted_effect and cached_effect and wanted_effect.grantedEffect and cached_effect.grantedEffect
		and wanted_effect.srcInstance == cached_effect.srcInstance
		and wanted_effect.grantedEffect.id == cached_effect.grantedEffect.id) then
		return nil, "CACHE_IDENTITY_MISMATCH"
	end
	local env = entry.Env
	local identity = group_identity(index, group, env, cached_skill, selector)
	local output = offense_output(env.player.output)
	identity.show_average = identity.show_average or per_hit_combined_signature(env.player.output)
	identity.damage_owner = output.Minion and "MINION" or "PLAYER"
	identity.output_table = output.Minion and "mainOutput.Minion" or "mainOutput"
	identity.semantic_id = effect_semantic_key(identity)
	return {
		status = "MEASURED",
		cache_status = "HIT",
		selected = index == build.mainSocketGroup and selector == (group.mainActiveSkill or 1),
		enabled = group.enabled and group.slotEnabled ~= false,
		calculable = true,
		name = identity.skill_name,
		reference = component_reference(identity),
		output = output,
		invariants = effect_invariants(env.player.output, group),
	}, "HIT"
end

local function effect_catalog(indices, requested_max, opts)
	local maximum = math.max(1, math.min(tonumber(requested_max) or MAX_CALCULABLE_EFFECTS, MAX_CALCULABLE_EFFECTS))
	local selected = nil
	if type(indices) == "table" then
		selected = {}
		for _, index in ipairs(indices) do selected[tonumber(index)] = true end
	end
	local effects, total, hits, misses, malformed = {}, 0, 0, 0, 0
	for group_index, group in ipairs(build.skillsTab.socketGroupList) do
		if (not selected or selected[group_index]) and group.enabled and group.slotEnabled ~= false then
			for selector, display_skill in ipairs(group.displaySkillList or {}) do
				total = total + 1
				if #effects < maximum then
					local row, cache_status = cached_effect_report(group_index, group, display_skill, selector, opts)
					if row then
						hits = hits + 1
						effects[#effects + 1] = row
					else
						if cache_status == "MALFORMED_EFFECT_CACHE" or cache_status == "CACHE_IDENTITY_MISMATCH" then
							malformed = malformed + 1
						else
							misses = misses + 1
						end
						local identity = group_identity(group_index, group, nil, display_skill, selector)
						identity.damage_owner = (identity.actor_id or "") ~= "" and "MINION" or "PLAYER"
						identity.output_table = identity.damage_owner == "MINION" and "mainOutput.Minion" or "mainOutput"
						effects[#effects + 1] = {
							status = "UNAVAILABLE", cache_status = cache_status,
							selected = group_index == build.mainSocketGroup and selector == (group.mainActiveSkill or 1),
							enabled = true, calculable = true, name = identity.skill_name,
							reference = component_reference(identity),
							reason = cache_status,
						}
					end
				end
			end
		end
	end
	return {
		effects = effects,
		total_effects = total,
		max_effects = maximum,
		truncated = total > maximum,
		cache_stats = { hits = hits, misses = misses, malformed = malformed },
	}
end

-- Per-group PoB output: make each enabled group main in turn, recalc, capture, restore.
-- Read-only with respect to the build (mainSocketGroup is restored before return).
--
-- PERF-03 (diagnostic only, opt-in under params.perf): one recalc per requested group
-- plus one trailing recalc to restore mainSocketGroup -- both counted here as they run,
-- attributed to this call so a caller can tell native discovery's frame cost apart from
-- the candidate/restore frames around it.
--
-- PERF-04: `defer_restore_frame` restores mainSocketGroup (the property write) but skips
-- the trailing recalc(). Safe ONLY when the caller guarantees a recalculation happens
-- before mainOutput/mainEnv are read again for any purpose -- see tx_measure, which uses
-- this exclusively for the LAST slot of a batched item-slot transaction, where the very
-- next recalc is tx_finish's own (never an intermediate frame-free check that would read
-- stale calc state). Not used by any other caller.
local function skill_report(indices, defer_restore_frame, opts)
	local t_report = PERF.on and perf_now() or 0
	local frames_before = PERF.frames
	local original = build.mainSocketGroup
	local groups = {}
	local selected = nil
	local requested = 0
	local cache_hits, cache_misses = 0, 0
	if type(indices) == "table" then
		selected = {}
		for _, index in ipairs(indices) do
			selected[tonumber(index)] = true
			requested = requested + 1
		end
	end
	local ok, err = pcall(function()
		for index, group in ipairs(build.skillsTab.socketGroupList) do
			local applicable = (not selected or selected[index]) and group.enabled and group.slotEnabled ~= false
				and group.displaySkillList and #group.displaySkillList > 0
			local row
			if applicable then
				-- PERF-09: try the zero-frame GlobalCache path first. A nil result means
				-- "not provably available for this group" (never partial/wrong data), so
				-- the switch-and-recalc fallback below is the only path that ever runs
				-- when the cache can't answer -- exactly today's behaviour for that group.
				row = cached_group_report(index, group, opts)
				if row then
					cache_hits = cache_hits + 1
				else
					cache_misses = cache_misses + 1
					row = group_identity(index, group)
					build.mainSocketGroup = index
					recalc()
					row.output = offense_output()
					-- displaySkillList is rebuilt by the recalc; refresh identity from it.
					local refreshed = group_identity(index, group)
					row.skill_name, row.skill_id, row.skill_level = refreshed.skill_name, refreshed.skill_id, refreshed.skill_level
					for _, field in ipairs({ "stat_set", "stat_set_index", "stat_set_count", "stat_set_key", "stat_set_resolved",
						"part_index", "part_name", "part_key", "part_resolved", "part_count", "stage_count",
						"stage_explicit", "calculation_mode", "stat_set_no_hit_damage" }) do
						row[field] = refreshed[field]
					end
					row.show_average = refreshed.show_average or per_hit_combined_signature(build.calcsTab.mainOutput or {})
					row.damage_owner = row.output.Minion and "MINION" or "PLAYER"
					row.output_table = row.output.Minion and "mainOutput.Minion" or "mainOutput"
					row.semantic_id = effect_semantic_key(row)
				end
			else
				row = group_identity(index, group)
			end
			row.is_main = index == original
			groups[#groups + 1] = row
		end
	end)
	build.mainSocketGroup = original
	if not defer_restore_frame then
		recalc()
	end
	if PERF.on then
		PERF.marks.native_discovery_ms = (PERF.marks.native_discovery_ms or 0) + (perf_now() - t_report)
		PERF.marks.native_discovery_calls = (PERF.marks.native_discovery_calls or 0) + 1
		PERF.marks.native_discovery_frames = (PERF.marks.native_discovery_frames or 0) + (PERF.frames - frames_before)
		PERF.marks.native_cache_hits = (PERF.marks.native_cache_hits or 0) + cache_hits
		PERF.marks.native_cache_misses = (PERF.marks.native_cache_misses or 0) + cache_misses
		PERF.native_calls = PERF.native_calls or {}
		PERF.native_calls[#PERF.native_calls + 1] = {
			requested_groups = requested,
			frames = PERF.frames - frames_before,
			ms = perf_now() - t_report,
			cache_hits = cache_hits,
			cache_misses = cache_misses,
		}
	end
	if not ok then
		error({ code = "CALC_FAILED", message = "skill report failed: " .. error_text(err) })
	end
	-- collect_metrics() here means "original's own output, freshly recalculated" -- true
	-- only when the trailing recalc actually ran. In deferred mode mainOutput still
	-- reflects whichever group's read happened last, so returning it would silently hand
	-- a caller data that looks like `original`'s but isn't. Nothing reads this field today
	-- (component_report is only ever consumed via .groups, never .metrics -- see
	-- native_metric_discovery.compare_native_components), so nil rather than a plausible-
	-- looking wrong value is the safe contract for a future caller.
	local report_metrics = nil
	if not defer_restore_frame then
		report_metrics = collect_metrics()
	end
	return {
		main_socket_group = original,
		groups = groups,
		metrics = report_metrics,
		-- Always populated (unlike the PERF.marks.native_cache_* counters, which only
		-- accumulate when params.perf is set): cheap, and tests/observability should not
		-- need the diagnostic flag on just to see hit/miss counts.
		cache_stats = { hits = cache_hits, misses = cache_misses },
	}
end

-- Read-only evidence for composition research.  This exposes PoB's own
-- FullDPS membership/results; it does not recalculate, select or score skills.
local function composition_audit()
	local out = build.calcsTab.mainOutput or {}
	local entries = {}
	for _, entry in ipairs(out.SkillDPS or {}) do
		entries[#entries + 1] = {
			name = entry.name or "",
			dps = type(entry.dps) == "number" and entry.dps or nil,
			count = type(entry.count) == "number" and entry.count or nil,
			trigger = entry.trigger or "",
			source = entry.source or "",
			skill_part = entry.skillPart or "",
		}
	end
	local included = {}
	for index, group in ipairs(build.skillsTab.socketGroupList) do
		if group.includeInFullDPS then
			local identity = group_identity(index, group)
			included[#included + 1] = {
				index = index, skill_id = identity.skill_id, skill_name = identity.skill_name,
				stat_set_key = identity.stat_set_key, part_key = identity.part_key,
				group_count = group.groupCount, enabled = group.enabled and true or false,
			}
		end
	end
	return { full_dps = num(out.FullDPS), full_dot_dps = num(out.FullDotDPS), entries = entries, included = included }
end

local function main_skill_identity()
	local index = build.mainSocketGroup
	local group = build.skillsTab.socketGroupList[index]
	if not group then
		return nil
	end
	return attach_damage_owner(group_identity(index, group))
end

-- AMMO-01: PoB state-free pairing of a crossbow ammo "Load" effect with the fired effect of the SAME gem.
--
-- entries[i] = { granted = <granted effect>, instance = <the gem instance that grants it>, stat_data = <selected
-- stat set> } in PoB's display order. Returns (fired_selector, "OK") or (nil, reason):
--   NOT_AMMO_LOAD            the entry at `selector` is not an ammo load action (nothing to resolve)
--   NO_FIRED_SIBLING         the load action has no fired sibling in its own gem instance
--   AMBIGUOUS_FIRED_SIBLINGS more than one candidate: never guessed
-- The fired sibling is PoB's own pairing rule (calcCrossbowAmmoStats): same gem, CrossbowSkill, not CrossbowAmmoSkill.
-- Effects of any other gem instance are never considered, whatever their name or skill id.
function M.pair_ammo_effects(entries, selector)
	local current = entries[selector]
	if not current or not is_ammo_load_effect(current.granted, current.stat_data) then
		return nil, "NOT_AMMO_LOAD"
	end
	local target, count = nil, 0
	for other_selector, other in ipairs(entries) do
		local types = other.granted and other.granted.skillTypes
		if other_selector ~= selector and other.instance == current.instance and type(types) == "table"
			and types[SkillType.CrossbowSkill] and not types[SkillType.CrossbowAmmoSkill] then
			count = count + 1
			target = other_selector
		end
	end
	if count == 0 then
		return nil, "NO_FIRED_SIBLING"
	end
	if count > 1 then
		return nil, "AMBIGUOUS_FIRED_SIBLINGS"
	end
	return target, "OK"
end

-- AMMO-01: resolve a saved ammo "Load" main effect to the fired effect of the same gem instance.
--
-- PoB lists a crossbow ammo gem's effects as [fired, load] (grantedEffectDisplayOrder {1, 0}), so a saved
-- mainActiveSkill=2 selects the load action. Anything ambiguous is left alone and reported as the load effect,
-- which the Python resolver treats as not measurable. Only the in-memory build changes (never the file), the
-- redirect is recorded for disclosure, and every later snapshot/restore starts from the settled state.
-- Only the MAIN group is settled: PoB's own FullDPS already ignores the load action of any other group, and
-- native discovery refuses a load effect through the same resolver guard.
settle_main_effect = function()
	local index = build.mainSocketGroup
	local group = build.skillsTab.socketGroupList[index]
	local list = group and group.displaySkillList
	if not list then
		return false
	end
	local selector = group.mainActiveSkill or 1
	local entries = {}
	for entry_selector, skill in ipairs(list) do
		local effect = skill.activeEffect
		local granted = effect and effect.grantedEffect
		local _, stat_data = selected_stat_set(granted, effect and effect.srcInstance)
		entries[entry_selector] = { granted = granted, instance = effect and effect.srcInstance, stat_data = stat_data }
	end
	local target = M.pair_ammo_effects(entries, selector)
	if not target then
		return false
	end
	local from = group_identity(index, group)
	group.mainActiveSkill = target
	group.mainActiveSkillCalcs = target
	recalc()
	local to = group_identity(index, group)
	EFFECT_REDIRECTS[group] = {
		reason = "AMMO_LOAD_DEALS_NO_DAMAGE",
		group_index = index,
		from_selector = selector,
		from_skill_id = from.skill_id,
		from_skill_name = from.skill_name,
		from_stat_set = from.stat_set,
		to_selector = target,
		to_skill_id = to.skill_id,
		to_skill_name = to.skill_name,
		to_stat_set = to.stat_set,
	}
	return true
end

-- AMMO-01 audit: a read-only, data-only description of every gem that grants more than one effect (plus every ammo
-- gem), straight from PoB's loaded gem/skill data, with the result of the pairing rule above for each ammo load
-- effect. Needs no build and changes nothing.
local function describe_effect(granted)
	local types = {}
	for id, on in pairs(granted.skillTypes or {}) do
		if on then types[#types + 1] = SkillTypeName[id] or tostring(id) end
	end
	table.sort(types)
	local function string_keys(tbl)
		local keys = {}
		for key in pairs(type(tbl) == "table" and tbl or {}) do
			if type(key) == "string" then keys[#keys + 1] = key end
		end
		table.sort(keys)
		return keys
	end
	local sets = {}
	for set_index, set in ipairs(granted.statSets or {}) do
		local flags = {}
		for key, on in pairs(set.baseFlags or {}) do
			if on then flags[#flags + 1] = tostring(key) end
		end
		table.sort(flags)
		sets[set_index] = {
			label = set.label or "",
			base_flags = flags,
			base_deal_no_damage = stat_set_has_stat(set, "base_deal_no_damage"),
			no_hit_damage = stat_set_has_stat(set, "display_statset_no_hit_damage"),
			level_keys = string_keys(set.levels and set.levels[1]),
		}
	end
	return {
		id = granted.id,
		name = granted.name or "",
		hidden = granted.hidden and true or false,
		support = granted.support and true or false,
		cast_time = granted.castTime,
		skill_types = types,
		stat_sets = sets,
		part_count = #(granted.parts or {}),
		level_keys = string_keys(granted.levels and granted.levels[1]),
	}
end

local function describe_gem_effects()
	local ids = {}
	for gem_id in pairs(data.gems) do ids[#ids + 1] = gem_id end
	table.sort(ids)
	local gems = {}
	for _, gem_id in ipairs(ids) do
		local gem = data.gems[gem_id]
		local list = gem.grantedEffectList or { gem.grantedEffect }
		local has_ammo = false
		for _, granted in ipairs(list) do
			if granted.skillTypes and granted.skillTypes[SkillType.CrossbowAmmoSkill] then has_ammo = true end
		end
		if gem.grantedEffect and not gem.grantedEffect.support and (#list >= 2 or has_ammo) then
			local entries, effects = {}, {}
			for effect_index, granted in ipairs(list) do
				entries[effect_index] = { granted = granted, instance = gem, stat_data = (granted.statSets or {})[1] }
			end
			for effect_index, granted in ipairs(list) do
				local row = describe_effect(granted)
				row.index = effect_index
				local target, status = M.pair_ammo_effects(entries, effect_index)
				row.ammo_pairing = { status = status, fired_index = target }
				effects[effect_index] = row
			end
			gems[#gems + 1] = {
				gem_id = gem_id,
				-- The id PoB itself saves in <Gem gemId=...> and resolves on load (gemsByGameId). It differs from the
				-- data.gems key ("Metadata/Items/Gem/..." vs "Metadata/Items/Gems/..."); PoB 1.0 data no longer falls
				-- back to a name search for item-granted gems such as Requiem, so a build must carry this one.
				game_id = gem.gameId or "",
				name = gem.name or "",
				base_type_name = gem.baseTypeName or "",
				variant_id = gem.variantId or "",
				granted_effect_id = gem.grantedEffectId or "",
				display_order = gem.grantedEffectDisplayOrder,
				effects = effects,
			}
		end
	end
	return gems
end

local function listed_full_dps_skills()
	local names = {}
	for index, group in ipairs(build.skillsTab.socketGroupList) do
		if group.includeInFullDPS and group.enabled and group.slotEnabled ~= false then
			local identity = group_identity(index, group)
			local name = identity.skill_name ~= "" and identity.skill_name or identity.display_label
			if name ~= "" then
				names[#names + 1] = name
			end
		end
	end
	table.sort(names)
	return names
end

-- Allocated passives that transform an equipped item's base type in game (e.g. Way
-- of the Stonefist: "Gloves you equip have their Base Type transformed to Fists of
-- Stone while equipped, ..."). `modeled` is PoB's own verdict on that stat line: an
-- unparsed line means PoB compares the item untransformed.
local function item_base_transforms()
	local out = {}
	for _, id in ipairs(sorted_keys(build.spec.allocNodes)) do
		local node = build.spec.allocNodes[id]
		for index, line in ipairs(node.sd or {}) do
			local slot, base = line:match("^(%a+) you equip have their Base Type transformed to (.-) while equipped")
			if slot then
				local mod = node.mods and node.mods[index]
				out[#out + 1] = {
					node_id = id,
					node = node.dn or node.name or "",
					slot = slot,
					transformed_base = base,
					modeled = (mod and mod.list and not mod.extra) and true or false,
				}
			end
		end
	end
	return out
end

local function build_info()
	local spec = build.spec
	local class_name = nil
	local ascend_name = nil
	if spec.tree and spec.curClassId and spec.tree.classes[spec.curClassId] then
		class_name = spec.tree.classes[spec.curClassId].name
		local asc = spec.tree.classes[spec.curClassId].classes
		if asc and spec.curAscendClassId and asc[spec.curAscendClassId] then
			ascend_name = asc[spec.curAscendClassId].name
		end
	end
	local main_group = build.skillsTab.socketGroupList[build.mainSocketGroup]
	local native_damage_groups = {}
	for index, group in ipairs(build.skillsTab.socketGroupList) do
		if group.enabled and group.slotEnabled ~= false then
			local identity = group_identity(index, group)
			if identity.native_damage_candidate then native_damage_groups[#native_damage_groups + 1] = index end
		end
	end
	return {
		build_name = build.buildName,
		class = class_name,
		ascendancy = ascend_name,
		main_skill = main_group and main_group.label or nil,
		main_skill_identity = main_skill_identity(),
		main_socket_group = build.mainSocketGroup,
		full_dps_skills = listed_full_dps_skills(),
		native_damage_group_indices = native_damage_groups,
		item_base_transforms = item_base_transforms(),
		effect_catalog = effect_catalog({ build.mainSocketGroup }, MAX_CALCULABLE_EFFECTS),
		skill_group_count = #build.skillsTab.socketGroupList,
		passive_nodes = select(1, build.spec:CountAllocNodes()),
		ascendancy_nodes = select(2, build.spec:CountAllocNodes()),
		active_loadout = STATE.active_loadout or active_loadout_name(),
		active_item_set_id = STATE.active_item_set_id or build.itemsTab.activeItemSetId,
		-- Slice 3: weapon-set calculation context (see CalculationContext).
		-- Ordinary Item Check never switches it; explicit contextual requests do.
		weapon_set = weapon_set_number(),
		use_second_weapon_set = item_set_weapon_set() == 2,
		active_skill_set_id = build.skillsTab and build.skillsTab.activeSkillSetId or nil,
	}
end

-- Semantic identity of a skill group for one comparison: the same granted skill, from
-- the same kind of source (gem vs item) in the same slot, measuring the same stat set,
-- with the same gem/support setup. Never the list position, never the free-text label.
local function skill_key(identity)
	if not identity then
		return ""
	end
	local kind = (identity.source ~= "" and "item") or "gem"
	return table.concat({
		identity.skill_id or "",
		kind,
		identity.slot or "",
		identity.stat_set_key or "",
		identity.actor_id or "",
		identity.actor_skill or "",
		table.concat(identity.gems or {}, ","),
	}, "|")
end

-- After an item swap, keep PoB's main skill pointing at the same skill as the baseline.
-- Returns the candidate identity, whether it had to be re-pinned, whether it was lost,
-- and (when lost) whether the same granted skill still exists from the same kind of
-- source in the same slot. That last case is PoB re-creating an item-granted group for
-- the new item without the baseline's supports/state (PoB keys that state by item id),
-- not the skill disappearing: the candidate's main-skill numbers then describe another
-- skill and must not be read as the baseline skill breaking.
local function same_skill_source(a, b)
	return a and b and (a.skill_id or "") ~= "" and a.skill_id == b.skill_id
		and ((a.source or "") ~= "") == ((b.source or "") ~= "")
		and (a.slot or "") == (b.slot or "")
end

local function pin_main_skill(baseline_identity)
	local current = main_skill_identity()
	local wanted = skill_key(baseline_identity)
	if wanted == "" or skill_key(current) == wanted then
		return current, false, false, true
	end
	local present = false
	for index, group in ipairs(build.skillsTab.socketGroupList) do
		local identity = group_identity(index, group)
		if skill_key(identity) == wanted then
			build.mainSocketGroup = index
			recalc()
			return main_skill_identity(), true, false, true
		end
		if same_skill_source(identity, baseline_identity) then
			present = true
		end
	end
	return current, false, true, present
end

-- M1.3 Part B: the `.equipment` dict alone, without the full node/edge tree
-- payload `M.fingerprint_components()` also builds (`node_payload()` for
-- EVERY tree node, not just allocated ones -- thousands of entries on a real
-- PoE2 tree). The hot inter-slot restore-verification checks
-- (`tx_assert_reverted_structural`/`_full`/`_jewel_batch`) only ever read
-- `.equipment` from a fingerprint; they used to pay for the full tree walk on
-- every call (up to N-1 times per N-socket jewel batch) to get it. The
-- client-facing baseline/restored payloads (`tx_baseline_block`, `tx_finish`'s
-- return value) still use the full `M.fingerprint_components()` -- that
-- detailed snapshot is part of the product contract, not restore-verification
-- machinery, and is only built once per transaction either way.
local function equipment_snapshot()
	local equipment = {}
	for _, slot_name in ipairs(slot_names()) do
		equipment[slot_name] = slot_item_raw(slot_name) or ""
	end
	return equipment
end

-- Physical equipment snapshot: raw slot keys with NO active-weapon-slot
-- translation. `equipment_snapshot()` above resolves logical Weapon 1/2
-- through the active set, so one physical Swap item appears under two
-- keys; that translated view is correct for baseline/restore comparison
-- (same translation on both sides) but unusable for placement isolation,
-- where the check must see exactly which physical slot changed.
local function physical_equipment_snapshot()
	local equipment = {}
	for _, slot_name in ipairs(slot_names()) do
		local slot = build.itemsTab.slots[slot_name]
		local item = slot and slot.selItemId and build.itemsTab.items[slot.selItemId]
		equipment[slot_name] = (item and item.raw) or ""
	end
	return equipment
end

function M.fingerprint_components()
	local equipment = equipment_snapshot()
	local config = {}
	for _, k in ipairs(CONTEXT_INPUT_KEYS) do
		config[k] = build.configTab.input[k]
	end
	local main_group = build.skillsTab.socketGroupList[build.mainSocketGroup]
	local main_identity = main_skill_identity()
	local set = active_tree_set()
	return {
		build_name = build.buildName,
		build_path = STATE.build_path,
		context = STATE.context,
		equipment = equipment,
		tree_nodes = tree_node_ids(),
		tree_set_index = set.index,
		tree_set_title = set.title,
		tree_version = set.tree_version,
		alloc_mode = set.alloc_mode,
		jewels = jewel_fingerprint(),
		mastery = mastery_fingerprint(),
		hash_overrides = override_fingerprint(),
		weapon_set_alloc = weapon_set_fingerprint(),
		config = config,
		-- Where each `config` value came from ("build" / "preset" / "level" / "pob_default") and the values the
		-- build file itself set, so the app can show what the context replaced.
		config_sources = STATE.context_sources or {},
		build_config = build_config(),
		main_skill = main_group and main_group.label or nil,
		main_socket_group = build.mainSocketGroup,
		main_skill_id = main_identity and main_identity.skill_id or "",
		main_skill_name = main_identity and main_identity.skill_name or "",
		main_effect_semantic_id = main_identity and main_identity.semantic_id or "",
		main_effect_group_id = main_identity and main_identity.group_id or "",
		main_effect_source_gem_id = main_identity and main_identity.source_gem_id or "",
		main_stat_set = main_identity and main_identity.stat_set or "",
		main_stat_set_key = main_identity and main_identity.stat_set_key or "",
		main_part_index = main_identity and main_identity.part_index or nil,
		main_part_name = main_identity and main_identity.part_name or "",
		main_part_key = main_identity and main_identity.part_key or "",
		main_stage_count = main_identity and main_identity.stage_count or nil,
		main_calculation_mode = main_identity and main_identity.calculation_mode or "DIRECT",
		main_actor_id = main_identity and main_identity.actor_id or "",
		main_actor_skill = main_identity and main_identity.actor_skill or "",
		main_damage_owner = main_identity and main_identity.damage_owner or "PLAYER",
		main_output_table = main_identity and main_identity.output_table or "mainOutput",
		active_loadout = STATE.active_loadout or active_loadout_name(),
		active_item_set_id = STATE.active_item_set_id or (build.itemsTab and build.itemsTab.activeItemSetId or nil),
		-- Slice 3: the weapon-set calculation context participates in every
		-- fingerprint so a set-1 observation can never be reused as set-2
		-- (and vice versa), and skill-set crossings are equally rejected.
		weapon_set = weapon_set_number(),
		use_second_weapon_set = item_set_weapon_set() == 2,
		active_skill_set_id = build.skillsTab and build.skillsTab.activeSkillSetId or nil,
	}
end

-- PoB keys an item-granted skill group by "Item:<id>:<name>". A candidate item always gets a new id, so PoB drops the
-- group and appends a fresh one without the build's supports, count and Include in Full DPS, even when the new item
-- grants the same skill in the same slot (issue #201: a sceptre compared with itself lost its Skeletal Warriors from
-- FullDPS). Re-point a copy of the group to the new item before PoB recalculates; PoB then updates the skill level from
-- the new item. The original group table is never written to: restore_skill_state puts it back.
local GEM_TABLE_STATE_FIELDS = { "statSet", "statSetCalcs", "skillMinionSkillStatSetIndexLookup", "skillMinionSkillStatSetIndexLookupCalcs" }

local function copy_granted_group(group, item)
	local copy = {}
	for key, value in pairs(group) do copy[key] = value end
	copy.source, copy.sourceItem = item.modSource, item
	copy.displaySkillList, copy.displaySkillListCalcs = nil, nil
	copy.gemList = {}
	for index, gem in ipairs(group.gemList) do
		local gem_copy = {}
		for key, value in pairs(gem) do gem_copy[key] = value end
		for _, key in ipairs(GEM_TABLE_STATE_FIELDS) do
			if type(gem[key]) == "table" then gem_copy[key] = copyTable(gem[key]) end
		end
		gem_copy.displayEffect, gem_copy.supportEffect = nil, nil
		copy.gemList[index] = gem_copy
	end
	return copy
end

local function carry_granted_groups(physical_slot)
	local slot = build.itemsTab.slots[physical_slot]
	local item = slot and build.itemsTab.items[slot.selItemId or 0]
	if not item or not item.modSource then return end
	local list = build.skillsTab.socketGroupList
	for _, granted in ipairs(item.grantedSkills or {}) do
		local previous
		for index, group in ipairs(list) do
			local lead = group.gemList and group.gemList[1]
			if lead and lead.skillId == granted.skillId and group.slot == physical_slot then
				if group.source == item.modSource then
					previous = nil
					break
				elseif not previous and type(group.source) == "string" and group.source:match("^Item:") then
					previous = index
				end
			end
		end
		if previous then list[previous] = copy_granted_group(list[previous], item) end
	end
end

-- M1.3 Part B: `item_cache` (per-transaction, keyed by raw text -> item id)
-- lets a jewel batch parse/add the SAME candidate item text ONCE instead of
-- once per socket (`item:ParseRaw` + `it:AddItem` -- ~28ms/socket measured).
-- Safe because: (1) a cached id is only reused if `it.items[id]` still
-- exists (a discard elsewhere invalidates it naturally, no stale reuse);
-- (2) sockets are assigned sequentially with a full revert in between (see
-- `run_item_slot_evaluation`), so the SAME item id is never selected in two
-- slots at once; (3) `IsItemValidForSlot` is re-checked by `SetSelItemId`'s
-- own `Populate()` regardless of whether the item object is newly created or
-- reused, so per-socket compatibility is still verified every time, not
-- skipped by the cache. Every other caller (equipment transactions, single-
-- slot jewel calls) passes no cache and behaves exactly as before.
local function set_item(slot_name, raw, item_cache)
	local it = build.itemsTab
	local slot = it.slots[active_weapon_slot(slot_name)]
	if not slot then
		error({ code = "SLOT_INVALID", message = "unknown slot: " .. tostring(slot_name), details = { slot = slot_name } })
	end
	if not raw then
		slot:SetSelItemId(0)
		it:PopulateSlots()
		build.buildFlag = true
		return nil
	end
	local cached_id = item_cache and item_cache[raw]
	if cached_id and it.items[cached_id] then
		local ok, err = pcall(function()
			slot:SetSelItemId(cached_id)
			it:PopulateSlots()
		end)
		if not ok then
			error({ code = "ITEM_INCOMPATIBLE", message = tostring(err), details = { slot = slot_name } })
		end
		carry_granted_groups(active_weapon_slot(slot_name))
		build.buildFlag = true
		return cached_id, true
	end
	local item = new("Item")
	local ok, err = pcall(function() item:ParseRaw(raw) end)
	if not ok then
		error({ code = "ITEM_PARSE_FAILED", message = tostring(err), details = { slot = slot_name } })
	end
	-- ParseRaw accepts garbage without raising and leaves no base type; such an item
	-- must never enter the build (slot population indexes item.base).
	if not item.base then
		error({ code = "ITEM_PARSE_FAILED", message = "item has no recognised base type", details = { slot = slot_name } })
	end
	it:AddItem(item, true)
	ok, err = pcall(function()
		slot:SetSelItemId(item.id)
		it:PopulateSlots()
	end)
	if not ok then
		it.items[item.id] = nil
		for index, id in ipairs(it.itemOrderList) do
			if id == item.id then
				table.remove(it.itemOrderList, index)
				break
			end
		end
		error({ code = "ITEM_INCOMPATIBLE", message = tostring(err), details = { slot = slot_name } })
	end
	carry_granted_groups(active_weapon_slot(slot_name))
	build.buildFlag = true
	if item_cache then
		item_cache[raw] = item.id
	end
	return item.id, false
end

local function normalize_raw(s)
	if not s then return "" end
	return (s:gsub("\r\n", "\n"):gsub("\r", "\n"))
end

-- Two reads of one state. PoB calculates the same state to the same numbers: in 1592
-- before/after comparisons on the 23 corpus builds (PoB 0.26.0) the only one that was not bit-identical was a real
-- restore failure, so there is no noise to allow for.
-- The relative part allows for a sum taken in another order; the floor covers values that cancel out to about zero.
local RESTORE_RELATIVE_TOLERANCE = 1e-9
local RESTORE_ABSOLUTE_TOLERANCE = 1e-9

local function floats_close(a, b)
	if (a == nil) ~= (b == nil) then return false end
	a = num(a)
	b = num(b)
	if a == b then return true end
	-- NaN is unequal to itself; a metric PoB reports as NaN before and after is unchanged.
	if a ~= a and b ~= b then return true end
	local difference = math.abs(a - b)
	-- An infinite difference is never noise, although it is not greater than an infinite allowance.
	return difference < math.huge
		and difference <= math.max(RESTORE_ABSOLUTE_TOLERANCE, RESTORE_RELATIVE_TOLERANCE * math.max(math.abs(a), math.abs(b)))
end
M.floats_close = floats_close

-- Returns true, or false with the first metric that differs and its value in `a` and in `b`.
local function metrics_equal(a, b)
	for _, k in ipairs(METRIC_FIELDS) do
		if not floats_close(a[k], b[k]) then
			return false, k, a[k], b[k]
		end
	end
	for _, field in ipairs(ACTOR_OUTPUT_FIELDS) do
		local k = "Minion." .. field
		if not floats_close(a[k], b[k]) then
			return false, k, a[k], b[k]
		end
	end
	for _, k in ipairs(PLAYER_AILMENT_FIELDS) do
		if not floats_close(a[k], b[k]) then
			return false, k, a[k], b[k]
		end
	end
	for _, k in ipairs(MODE_OUTPUT_FIELDS) do
		if not floats_close(a[k], b[k]) then
			return false, k, a[k], b[k]
		end
	end
	return true
end

local function equipment_equal(a, b)
	for slot, raw in pairs(a) do
		if (b[slot] or "") ~= (raw or "") then
			return false, slot
		end
	end
	for slot, raw in pairs(b) do
		if (a[slot] or "") ~= (raw or "") then
			return false, slot
		end
	end
	return true
end

-- ===== Candidate-state transaction ==========================================
-- PoB matches an item-granted socket group to its item by source "Item:<id>:<name>".
-- Swapping an item removes that group and appends a fresh default one, so list order,
-- mainSocketGroup and per-group calc state (includeInFullDPS, ...) do not survive a
-- swap. One comparison is therefore a transaction: snapshot the skill state, apply,
-- measure the SAME main skill (by identity), then restore the original item ids and
-- the original group tables (which PoB re-matches), and verify semantic equality.

-- Per-group state that changes what PoB calculates.
-- set1/set2/forcedBoth: PoB v0.24.0 per-skill weapon sets, which BuildOutput can
-- rewrite (SkillsTab:ReconcileSocketGroupWeaponSets); nil on older PoB.
-- source/slot/sourceItem/sourceNode: from v0.26.0 CalcSetup migrates a legacy
-- item-granted group of the active set in place to a "Default Attack" group, so
-- a weapon-set switch rewrites them (and the lead gem, see LEAD_GEM_FIELDS).
-- displaySkillList(Calcs): CalcSetup only rebuilds them for groups of the active
-- set, so a group of the other set would keep the list from the switched context.
local GROUP_STATE_FIELDS = { "enabled", "includeInFullDPS", "label", "mainActiveSkill", "mainActiveSkillCalcs", "groupCount", "set1", "set2", "set3", "forcedBoth",
	"source", "slot", "sourceItem", "sourceNode", "displaySkillList", "displaySkillListCalcs" }
local LEAD_GEM_FIELDS = { "fromItem", "fromTree", "sourceLevel", "skillId", "gemId", "level", "quality", "enabled", "count" }

local function snapshot_skill_state()
	local list = build.skillsTab.socketGroupList
	local groups, states = {}, {}
	for i, group in ipairs(list) do
		groups[i] = group
		local state = {}
		for _, field in ipairs(GROUP_STATE_FIELDS) do
			state[field] = group[field]
		end
		local lead = group.gemList and group.gemList[1]
		if lead then
			local lead_state = {}
			for _, field in ipairs(LEAD_GEM_FIELDS) do
				lead_state[field] = lead[field]
			end
			state.lead_gem, state.lead_gem_state = lead, lead_state
		end
		states[i] = state
	end
	return {
		list = list,
		groups = groups,
		states = states,
		main_index = build.mainSocketGroup,
		main_identity = main_skill_identity(),
		-- From v0.24.0 the calc weapon set can differ from this flag, so a restore
		-- through apply_weapon_set alone would not bring the flag back.
		item_set_weapon_set = item_set_weapon_set(),
	}
end

-- Put the original group tables back, in their original order, with their original
-- calc state. Must run before the recalc that follows re-equipping the original items.
local function restore_skill_state(snap)
	local list = snap.list
	for i = #list, 1, -1 do
		list[i] = nil
	end
	for i, group in ipairs(snap.groups) do
		list[i] = group
		local state = snap.states[i]
		for _, field in ipairs(GROUP_STATE_FIELDS) do
			group[field] = state[field]
		end
		if state.lead_gem then
			for _, field in ipairs(LEAD_GEM_FIELDS) do
				state.lead_gem[field] = state.lead_gem_state[field]
			end
		end
	end
	build.mainSocketGroup = snap.main_index
	if snap.item_set_weapon_set ~= item_set_weapon_set() then
		set_item_set_weapon_set(snap.item_set_weapon_set)
		build.buildFlag = true
	end
end

-- settle_weapon_set for a transient switch: when PoB fails to calculate the target set, the original set and skill
-- groups are put back before the error is raised, so the next request does not run in the other set.
local function enter_weapon_set(target, original_set, original_snap)
	local ok, activated, settles = pcall(settle_weapon_set, target)
	if ok then
		return activated, settles
	end
	local undone = pcall(function()
		apply_weapon_set(original_set)
		restore_skill_state(original_snap)
		recalc()
	end)
	if not undone then
		STATE.healthy = false
	end
	error(activated)
end

-- Order-independent calculation state used to verify a restore.
local function semantic_state()
	local main = main_skill_identity()
	local groups, full_dps, full_dps_config = {}, {}, {}
	for i, group in ipairs(build.skillsTab.socketGroupList) do
		local identity = group_identity(i, group)
		local signature = table.concat({
			skill_key(identity),
			tostring(group.enabled and true or false),
			tostring(group.includeInFullDPS and true or false),
			tostring(group.mainActiveSkill or 1),
			tostring(group.mainActiveSkillCalcs or 1),
			tostring(group.groupCount or 1),
		}, "#")
		groups[signature] = (groups[signature] or 0) + 1
		if group.includeInFullDPS then
			full_dps[#full_dps + 1] = identity.skill_name ~= "" and identity.skill_name or identity.display_label
			full_dps_config[#full_dps_config + 1] = table.concat({
				skill_key(identity), identity.part_key or "", tostring(identity.stage_count or ""),
				identity.calculation_mode or "", tostring(group.enabled and true or false),
				tostring(group.mainActiveSkill or 1), tostring(group.groupCount or 1),
			}, "#")
		end
	end
	table.sort(full_dps)
	table.sort(full_dps_config)
	return {
		main_key = skill_key(main),
		main_effect_semantic_id = main and main.semantic_id or "",
		main_skill = main and main.skill_name or "",
		stat_set = main and main.stat_set or "",
		stat_set_key = main and main.stat_set_key or "",
		part_key = main and main.part_key or "",
		stage_count = main and main.stage_count or nil,
		calculation_mode = main and main.calculation_mode or "",
		damage_owner = main and main.damage_owner or "PLAYER",
		output_table = main and main.output_table or "mainOutput",
		groups = groups,
		full_dps = full_dps,
		full_dps_config = full_dps_config,
		loadout = active_loadout_name(),
		item_set = build.itemsTab.activeItemSetId,
		tree_set = build.treeTab and build.treeTab.activeSpec or nil,
		-- Slice 3: the weapon-set context is declarative calc input (PoB only
		-- reads it, never writes it), so both comparators track it.
		weapon_set = weapon_set_number(),
		active_skill_set_id = build.skillsTab and build.skillsTab.activeSkillSetId or nil,
	}
end

-- Compact, JSON-friendly view of a semantic state (the group multiset is omitted).
local function semantic_summary(state)
	return {
		main_skill = state.main_skill,
		main_effect_semantic_id = state.main_effect_semantic_id,
		stat_set = state.stat_set,
		stat_set_key = state.stat_set_key,
		part_key = state.part_key,
		stage_count = state.stage_count,
		calculation_mode = state.calculation_mode,
		damage_owner = state.damage_owner,
		output_table = state.output_table,
		full_dps = state.full_dps,
		full_dps_config = state.full_dps_config,
		loadout = state.loadout,
		item_set = state.item_set,
		weapon_set = state.weapon_set,
		active_skill_set_id = state.active_skill_set_id,
	}
end

local function compare_semantic(a, b)
	if a.loadout ~= b.loadout or tostring(a.item_set) ~= tostring(b.item_set) or a.tree_set ~= b.tree_set then
		return "RESTORE_LOADOUT_MISMATCH"
	end
	if (a.weapon_set or 1) ~= (b.weapon_set or 1) then
		return "RESTORE_WEAPON_SET_MISMATCH"
	end
	if tostring(a.active_skill_set_id or "") ~= tostring(b.active_skill_set_id or "") then
		return "RESTORE_SKILL_SET_MISMATCH"
	end
	if a.main_key ~= b.main_key then
		if a.main_skill == b.main_skill and a.stat_set_key ~= b.stat_set_key then
			return "RESTORE_STAT_SET_MISMATCH"
		end
		return "RESTORE_PRIMARY_SKILL_MISMATCH"
	end
	if a.main_effect_semantic_id ~= b.main_effect_semantic_id then
		return "RESTORE_EFFECT_IDENTITY_MISMATCH"
	end
	if a.part_key ~= b.part_key then return "RESTORE_SKILL_PART_MISMATCH" end
	if a.stage_count ~= b.stage_count then return "RESTORE_STAGE_CONFIGURATION_MISMATCH" end
	if a.calculation_mode ~= b.calculation_mode then return "RESTORE_CALCULATION_MODE_MISMATCH" end
	if a.damage_owner ~= b.damage_owner or a.output_table ~= b.output_table then
		return "RESTORE_DAMAGE_OWNER_MISMATCH"
	end
	if table.concat(a.full_dps, "|") ~= table.concat(b.full_dps, "|") then
		return "RESTORE_FULLDPS_MISMATCH"
	end
	if table.concat(a.full_dps_config, "|") ~= table.concat(b.full_dps_config, "|") then
		return "RESTORE_FULLDPS_CONFIG_MISMATCH"
	end
	for signature, count in pairs(a.groups) do
		if b.groups[signature] ~= count then
			return "RESTORE_SKILL_GROUPS_MISMATCH"
		end
	end
	for signature, count in pairs(b.groups) do
		if a.groups[signature] ~= count then
			return "RESTORE_SKILL_GROUPS_MISMATCH"
		end
	end
	return nil
end

local function find_effect_by_reference(reference)
	if type(reference) ~= "table" or type(reference.semantic_id) ~= "string"
		or reference.semantic_id == "" or type(reference.group_id) ~= "string"
		or type(reference.effect_id) ~= "string" then
		return nil, nil, nil, "INVALID_EFFECT_REFERENCE"
	end
	local matches = {}
	for group_index, group in ipairs(build.skillsTab.socketGroupList) do
		if group.enabled and group.slotEnabled ~= false then
			for selector, display_skill in ipairs(group.displaySkillList or {}) do
				local identity = group_identity(group_index, group, nil, display_skill, selector)
				-- Calc-derived fields such as damage owner and stage count can differ
				-- between the display list and the exact cached/calculated effect. Locate
				-- by durable source identity, then verify the full semantic id after the
				-- effect's own environment has been selected.
				if identity.group_id == reference.group_id
					and identity.skill_id == reference.effect_id
					and identity.source_gem_id == (reference.source_gem_id or "")
					and identity.source_gem_index == reference.source_gem_index
					and identity.stat_set_key == (reference.stat_set_key or "")
					and identity.part_key == (reference.part_key or "") then
					matches[#matches + 1] = { group_index, group, display_skill, selector }
				end
			end
		end
	end
	if #matches ~= 1 then
		return nil, nil, nil, #matches == 0 and "EFFECT_NOT_FOUND" or "EFFECT_IDENTITY_AMBIGUOUS"
	end
	return matches[1][1], matches[1][2], matches[1][3], nil, matches[1][4]
end

local function effect_calculation_matches(requested, actual)
	if type(requested) ~= "table" or type(actual) ~= "table" then return false end
	if requested.semantic_id ~= actual.semantic_id then return false end
	if (requested.stage_count or nil) ~= (actual.stage_count or nil) then return false end
	if (requested.calculation_mode or "DIRECT") ~= (actual.calculation_mode or "DIRECT") then return false end
	if (requested.output_table or "mainOutput") ~= (actual.output_table or "mainOutput") then return false end
	if (requested.owner or "PLAYER") ~= (actual.owner or "PLAYER") then return false end
	return true
end

local function read_effect_metrics(reference, opts)
	opts = opts or {}
	local group_index, group, display_skill, find_error, selector = find_effect_by_reference(reference)
	if not group then
		return { status = "UNAVAILABLE", reason = find_error, reference = reference }
	end
	local cached, cache_status = cached_effect_report(group_index, group, display_skill, selector, opts)
	if cached then
		if not cached.reference or not effect_calculation_matches(reference, cached.reference) then
			return {
				status = "UNAVAILABLE", reason = "CACHE_IDENTITY_MISMATCH",
				cache_status = "CACHE_IDENTITY_MISMATCH", reference = reference,
				restore = { status = "NOT_REQUIRED", pass = true },
			}
		end
		cached.source = "GLOBAL_CACHE"
		cached.restore = { status = "NOT_REQUIRED", pass = true }
		return cached
	end
	if cache_status == "MALFORMED_EFFECT_CACHE" or cache_status == "CACHE_IDENTITY_MISMATCH" then
		return {
			status = "UNAVAILABLE", reason = cache_status, cache_status = cache_status,
			reference = reference, restore = { status = "NOT_REQUIRED", pass = true },
		}
	end

	local snap = snapshot_skill_state()
	local baseline_semantic = semantic_state()
	local baseline_metrics = collect_metrics()
	local result
	local measured, measure_error = pcall(function()
		build.mainSocketGroup = group_index
		group.mainActiveSkill = selector
		group.mainActiveSkillCalcs = selector
		recalc()
		local identity = main_skill_identity()
		if not identity or identity.semantic_id ~= reference.semantic_id then
			error("selected effect identity did not match requested reference")
		end
		local out = build.calcsTab.mainOutput
		if opts.malformed_fallback or type(out) ~= "table" then
			result = {
				status = "UNAVAILABLE", reason = "MALFORMED_EFFECT_RESULT",
				reference = component_reference(identity), cache_status = cache_status,
			}
			return
		end
		identity = attach_damage_owner(identity)
		if not effect_calculation_matches(reference, component_reference(identity)) then
			error("selected effect calculation did not match requested reference")
		end
		result = {
			status = "MEASURED", source = "TRANSACTIONAL_RECALC", cache_status = cache_status,
			selected = true, enabled = true, calculable = true, name = identity.skill_name,
			reference = component_reference(identity), output = offense_output(out),
			invariants = effect_invariants(out, group),
		}
	end)

	local restored, restore_error = pcall(function()
		restore_skill_state(snap)
		recalc()
	end)
	if not restored then
		STATE.healthy = false
		error({ code = "RESTORE_FAILED", message = error_text(restore_error), details = { reason = "EFFECT_RESTORE_EXCEPTION" } })
	end
	local semantic_error = compare_semantic(baseline_semantic, semantic_state())
	local metrics_ok, bad_metric, restored_value, baseline_value = metrics_equal(collect_metrics(), baseline_metrics)
	if semantic_error or not metrics_ok then
		STATE.healthy = false
		error({
			code = "RESTORE_FAILED", message = "effect inspection did not restore the selected calculation",
			details = {
				reason = semantic_error or "EFFECT_RESTORE_METRICS_MISMATCH",
				bad_metric = bad_metric, baseline_value = baseline_value, restored_value = restored_value,
			},
		})
	end
	if not measured then
		error({ code = "CALC_FAILED", message = "effect calculation failed: " .. error_text(measure_error) })
	end
	result.restore = {
		status = "OK", pass = true,
		main_effect_semantic_id = baseline_semantic.main_effect_semantic_id,
		stat_set_key = baseline_semantic.stat_set_key,
		part_key = baseline_semantic.part_key,
		stage_count = baseline_semantic.stage_count,
		calculation_mode = baseline_semantic.calculation_mode,
	}
	return result
end

-- ===== Slice 3: weapon-set-qualified component contexts =====================
-- Python must never perform a procedural toggle/recalc/read/toggle-back
-- sequence: the bridge owns the whole transaction. `in_weapon_set` is that
-- transaction for every request with a `weapon_set`: snapshot, switch (via PoB's own flag + UI re-pin rule), recalculate,
-- verify the requested context is active, resolve the exact
-- ComponentReference, read PoB-native metrics, restore, recalculate and
-- verify exact restoration. Any restore mismatch raises RESTORE_FAILED and
-- marks the worker unhealthy, following the existing fail-closed policy.
--
-- Full restore fields verified after a context switch AND after a physical
-- candidate substitution: active item set id, useSecondWeaponSet (weapon
-- set), all four physical weapon raws (both pairs, via equipment_equal on
-- the full physical snapshot), active skill-set id, main socket group,
-- effect selection (mainActiveSkill), mainActiveSkillCalcs, stat set/part/
-- stage, calculation mode, damage owner/output table, FullDPS membership
-- and counts (via compare_semantic), equipment fingerprint, calculation
-- fingerprint (via metrics_equal), and the selected component identity.
-- Transient internal revision counters are never compared.

local function check_weapon_set_param(value)
	if value == nil then return nil end
	local target = tonumber(value)
	local count = weapon_set_count()
	if target ~= 1 and target ~= 2 and not (target == 3 and count >= 3) then
		error({ code = "CALC_FAILED", message = count >= 3 and "weapon_set must be 1, 2 or 3" or "weapon_set must be 1 or 2",
			details = { weapon_set = value, weapon_set_count = count } })
	end
	return target
end

-- Runs `body` with weapon set `target_set` active and puts the build back, whatever happened inside. `frames` counts the
-- recalculations of the switch. `restore_items` undoes what the body equipped, before the set is switched back; without
-- it and without a switch nothing is touched. Returns
--   { activated = true, result, context, restore }  after the body ran (its error is raised once the build is verified), or
--   { activated = false, actual_weapon_set, context, restore }  when PoB will not calculate in that set.
local function in_weapon_set(target_set, frames, body, restore_items, test_fault)
	local original = {
		weapon_set = weapon_set_number(),
		skills = snapshot_skill_state(),
		semantic = semantic_state(),
		metrics = collect_metrics(),
		equipment = equipment_snapshot(),
	}
	local switched = target_set ~= original.weapon_set

	local function restore()
		local restored, restore_err = pcall(function()
			if restore_items then restore_items() end
			apply_weapon_set(original.weapon_set)
			restore_skill_state(original.skills)
			if test_fault == "corrupt_restore" then
				build.mainSocketGroup = (original.skills.main_index % #original.skills.list) + 1
			end
			recalc()
		end)
		frames.restore_settle = frames.restore_settle + 1
		if not restored then
			STATE.healthy = false
			error({ code = "RESTORE_FAILED", message = error_text(restore_err),
				details = { reason = "CONTEXT_RESTORE_EXCEPTION" } })
		end
		local semantic_error = compare_semantic(original.semantic, semantic_state())
		local eq_ok, bad_slot = equipment_equal(equipment_snapshot(), original.equipment)
		local metrics_ok, bad_metric, restored_value, baseline_value = metrics_equal(collect_metrics(), original.metrics)
		if semantic_error or not eq_ok or not metrics_ok then
			STATE.healthy = false
			error({ code = "RESTORE_FAILED",
				message = "weapon set request did not restore the original calculation",
				details = {
					reason = semantic_error
						or ((not eq_ok) and "RESTORE_EQUIPMENT_MISMATCH")
						or "CONTEXT_RESTORE_METRICS_MISMATCH",
					bad_slot = bad_slot, bad_metric = bad_metric,
					baseline_value = baseline_value, restored_value = restored_value,
				},
			})
		end
		return {
			status = "OK", pass = true,
			main_effect_semantic_id = original.semantic.main_effect_semantic_id,
			stat_set_key = original.semantic.stat_set_key,
			part_key = original.semantic.part_key,
			stage_count = original.semantic.stage_count,
			calculation_mode = original.semantic.calculation_mode,
			weapon_set = original.weapon_set,
		}
	end

	if switched then
		local activated, settles = enter_weapon_set(target_set, original.weapon_set, original.skills)
		frames.context_settle = frames.context_settle + settles
		if not activated then
			-- No skill group can be main in the requested set (PoB disabled that set on every candidate).
			local actual = weapon_set_number()
			local verified = restore()
			return { activated = false, actual_weapon_set = actual, context = weapon_set_context(), restore = verified }
		end
	end
	local context = weapon_set_context()
	local ok, result = pcall(body)
	local verified = { status = "NOT_REQUIRED", pass = true }
	if switched or restore_items then verified = restore() end
	if not ok then
		if type(result) == "table" and result.code then error(result) end
		error({ code = "CALC_FAILED", message = "weapon set evaluation failed: " .. tostring(result) })
	end
	return { activated = true, result = result, context = context, restore = verified }
end

-- Item Check's weapon-set tabs: hold the build in another weapon set ACROSS requests, so the caller can run the
-- ordinary Item Check there (build info, main skill, baseline, measurement and restore checks all of that set). Unlike
-- `in_weapon_set` this leaves the switch open: `{weapon_set = N}` opens a view, `{}` closes it and verifies skills,
-- equipment and metrics against the state before it was opened (RESTORE_FAILED and an unhealthy worker otherwise, so
-- the caller reloads). A full reload or unload forgets the view. A set PoB will not calculate in is never left open.
-- A table field, not a local: the main chunk is close to Lua's 200-local limit and M.dispatch to its 60-upvalue one.
function M.weapon_set_view(params)
	local function close(view)
		local restored, restore_err = pcall(function()
			apply_weapon_set(view.weapon_set)
			restore_skill_state(view.skills)
			recalc()
		end)
		if not restored then
			STATE.healthy = false
			error({ code = "RESTORE_FAILED", message = error_text(restore_err),
				details = { reason = "WEAPON_SET_VIEW_RESTORE_EXCEPTION" } })
		end
		local semantic_error = compare_semantic(view.semantic, semantic_state())
		local eq_ok, bad_slot = equipment_equal(equipment_snapshot(), view.equipment)
		local metrics_ok, bad_metric, restored_value, baseline_value = metrics_equal(collect_metrics(), view.metrics)
		if semantic_error or not eq_ok or not metrics_ok then
			STATE.healthy = false
			error({ code = "RESTORE_FAILED", message = "weapon set view did not restore the original calculation",
				details = {
					reason = semantic_error or ((not eq_ok) and "RESTORE_EQUIPMENT_MISMATCH") or "CONTEXT_RESTORE_METRICS_MISMATCH",
					bad_slot = bad_slot, bad_metric = bad_metric,
					baseline_value = baseline_value, restored_value = restored_value,
				},
			})
		end
		return { status = "OK", pass = true, weapon_set = weapon_set_number(), fingerprint = M.fingerprint_components() }
	end

	local view = STATE.weapon_set_view
	if params.weapon_set == nil then
		if not view then
			return { status = "IDLE", weapon_set = weapon_set_number() }
		end
		STATE.weapon_set_view = nil
		return close(view)
	end
	if view then
		error({ code = "CALC_FAILED", message = "a weapon set view is already open",
			details = { weapon_set = view.target, requested = params.weapon_set } })
	end
	local target = check_weapon_set_param(params.weapon_set)
	local original = {
		weapon_set = weapon_set_number(),
		target = target,
		skills = snapshot_skill_state(),
		semantic = semantic_state(),
		metrics = collect_metrics(),
		equipment = equipment_snapshot(),
	}
	if target == original.weapon_set then
		return { status = "OK", activated = true, opened = false, weapon_set = target, context = weapon_set_context() }
	end
	-- The main skill PoB calculates is turned off in that set, and the set has no skill of its own: any skill picked
	-- there would be a stand-in (often a bare default attack), so the set is not opened. Nothing was touched.
	local main = build.skillsTab.socketGroupList[build.mainSocketGroup]
	if main and main["set" .. target] == false and not M.own_skill_in_set(target) then
		local identity = main_skill_identity() or {}
		return { status = "UNAVAILABLE", reason = "MAIN_SKILL_NOT_IN_SET", activated = false, opened = false,
			requested_weapon_set = target, actual_weapon_set = original.weapon_set,
			main_skill = identity.skill_name or identity.display_label or "" }
	end
	local activated, settles = enter_weapon_set(target, original.weapon_set, original.skills)
	if not activated then
		local actual = weapon_set_number()
		local restore = close(original)
		return { status = "UNAVAILABLE", reason = "NOT_VALID_IN_CONTEXT", activated = false, opened = false,
			requested_weapon_set = target, actual_weapon_set = actual, restore = restore, frames = settles }
	end
	STATE.weapon_set_view = original
	return { status = "OK", activated = true, opened = true, weapon_set = weapon_set_number(),
		context = weapon_set_context(), frames = settles }
end

local function read_effect_in_weapon_context(reference, target_set, opts)
	local frames = { context_settle = 0, restore_settle = 0 }
	local run = in_weapon_set(target_set, frames, function() return read_effect_metrics(reference, opts) end)
	if not run.activated then
		-- The component has no context in that set.
		return {
			status = "UNAVAILABLE", reason = "NOT_VALID_IN_CONTEXT", reference = reference,
			context = run.context, requested_weapon_set = target_set,
			actual_weapon_set = run.actual_weapon_set, frames = frames, restore = run.restore,
		}
	end
	local result = run.result
	-- Context-qualified status: a component valid in one set and absent in
	-- the other is UNAVAILABLE there, never a synthetic zero.
	result.context = run.context
	result.requested_weapon_set = target_set
	result.frames = frames
	if result.status == "UNAVAILABLE" and result.reason == "EFFECT_NOT_FOUND" then
		result.reason = "NOT_VALID_IN_CONTEXT"
	end
	if result.restore == nil then
		result.restore = run.restore
	end
	return result
end

-- Component-relative delta between two PoB-native outputs for the SAME
-- reference. Only fields numeric on both sides are compared; a zero/near-
-- zero baseline yields no percentage (no manufactured rate). This is
-- component evidence only, never a whole-build claim.

-- Slice 4D follow-up: weapon-set-qualified effect catalog enumeration
-- (read-only, GlobalCache-backed, no skill selection). Lets an explicit
-- diagnostic caller list effects for an inactive set without persistently
-- switching the build. Absent `weapon_set`, the plain `effect_catalog` path
-- below runs with zero extra frames.
local function list_effects_in_weapon_context(indices, requested_max, target_set, opts)
	local frames = { context_settle = 0, restore_settle = 0 }
	local run = in_weapon_set(target_set, frames, function() return effect_catalog(indices, requested_max, opts) end)
	if not run.activated then
		error({ code = "CALC_FAILED", message = "requested weapon context did not activate",
			details = { requested_weapon_set = target_set, actual_weapon_set = run.actual_weapon_set } })
	end
	local catalog = run.result
	catalog.context = run.context
	catalog.requested_weapon_set = target_set
	catalog.frames = frames
	return catalog
end

-- PERF-06: the structural half of compare_semantic -- everything in a semantic_state()
-- snapshot that PERF-05's research proved is fresh (rebuilt every recalc, for every
-- enabled group, regardless of which one is mainSocketGroup) or independent of recalc
-- entirely (declarative config PoB's calc engine only ever reads, never writes):
-- main/part identity (skill_id, source, slot, stat_set_key, actor_id, actor_skill --
-- actor_id/actor_skill specifically come from srcInstance.skillMinionCalcs, a gem-
-- instance field the calc engine never touches), loadout/item_set/tree_set, the
-- skill-groups multiset (same identity fields plus declarative group config), and
-- full_dps (skill names/labels only -- also rebuilt every recalc regardless of which
-- group is active).
--
-- Intentionally NOT checked here -- see the PERF-06 report for the full trace:
-- stage_count and calculation_mode (both flow through group_identity's `active_flags`,
-- which trusts calcsTab.mainEnv.player.mainSkill whenever the group's own index happens
-- to equal build.mainSocketGroup -- an index match that does not imply mainEnv actually
-- describes that group after a property-only restore); damage_owner and output_table
-- (read directly from calcsTab.mainOutput/mainOutput.Minion, which describes whichever
-- group was mainSocketGroup during the LAST recalc, not necessarily the one being
-- verified); and full_dps_config, which embeds calculation_mode/stage_count per FullDPS
-- group and so inherits the same risk for any group that happens to be the current
-- mainSocketGroup.
--
-- These calc-derived fields remain tx_finish's responsibility: it always runs its own
-- recalc before its own full compare_semantic, so by the time they are actually checked,
-- they are guaranteed fresh. This function must never be used as a substitute for that
-- final check -- only to let an intermediate slot skip a frame it does not need.
local function compare_semantic_structural(a, b)
	if a.loadout ~= b.loadout or tostring(a.item_set) ~= tostring(b.item_set) or a.tree_set ~= b.tree_set then
		return "RESTORE_LOADOUT_MISMATCH"
	end
	if (a.weapon_set or 1) ~= (b.weapon_set or 1) then
		return "RESTORE_WEAPON_SET_MISMATCH"
	end
	if tostring(a.active_skill_set_id or "") ~= tostring(b.active_skill_set_id or "") then
		return "RESTORE_SKILL_SET_MISMATCH"
	end
	if a.main_key ~= b.main_key then
		if a.main_skill == b.main_skill and a.stat_set_key ~= b.stat_set_key then
			return "RESTORE_STAT_SET_MISMATCH"
		end
		return "RESTORE_PRIMARY_SKILL_MISMATCH"
	end
	if a.part_key ~= b.part_key then return "RESTORE_SKILL_PART_MISMATCH" end
	if table.concat(a.full_dps, "|") ~= table.concat(b.full_dps, "|") then
		return "RESTORE_FULLDPS_MISMATCH"
	end
	for signature, count in pairs(a.groups) do
		if b.groups[signature] ~= count then
			return "RESTORE_SKILL_GROUPS_MISMATCH"
		end
	end
	for signature, count in pairs(b.groups) do
		if a.groups[signature] ~= count then
			return "RESTORE_SKILL_GROUPS_MISMATCH"
		end
	end
	return nil
end

-- Remove a throw-away candidate item once nothing references it.
local function discard_item(item_id)
	local it = build.itemsTab
	if not item_id or not it.items[item_id] then
		return
	end
	for _, slot in pairs(it.slots) do
		if slot.selItemId == item_id then
			return
		end
	end
	for _, item_set in pairs(it.itemSets or {}) do
		for _, entry in pairs(item_set) do
			if type(entry) == "table" and entry.selItemId == item_id then
				return
			end
		end
	end
	it.items[item_id] = nil
	for index, id in ipairs(it.itemOrderList) do
		if id == item_id then
			table.remove(it.itemOrderList, index)
			break
		end
	end
end

local function component_delta(before_out, after_out)
	before_out = before_out or {}
	after_out = after_out or {}
	local fields = {}
	for _, k in ipairs(ACTOR_OUTPUT_FIELDS) do fields[#fields + 1] = k end
	for _, k in ipairs(PLAYER_AILMENT_FIELDS) do fields[#fields + 1] = k end
	local entries = {}
	for _, field in ipairs(fields) do
		local before, after = before_out[field], after_out[field]
		if type(before) == "number" and type(after) == "number" then
			local entry = { before = before, after = after, absolute = after - before, relative_pct = nil }
			if math.abs(before) > 0.5 then
				entry.relative_pct = (after / before - 1.0) * 100.0
			end
			entries[field] = entry
		end
	end
	return entries
end

local function evaluate_effect_candidate_in_context(params)
	params = params or {}
	local reference = params.reference
	if type(reference) ~= "table" then
		error({ code = "CALC_FAILED", message = "reference is required" })
	end
	local target_set = check_weapon_set_param(params.weapon_set)
	if target_set == nil then
		error({ code = "CALC_FAILED", message = "weapon_set is required" })
	end
	local physical_slot = params.physical_slot
	if PHYSICAL_WEAPON_SLOTS[physical_slot] == nil then
		error({ code = "SLOT_INVALID", message = "unknown physical weapon slot: " .. tostring(physical_slot),
			details = { slot = physical_slot } })
	end
	if PHYSICAL_WEAPON_SLOTS[physical_slot] ~= target_set then
		error({ code = "CALC_FAILED", message = "physical slot does not belong to the requested weapon set",
			details = { physical_slot = physical_slot, weapon_set = target_set } })
	end
	if params.item_raw == nil then
		error({ code = "ITEM_PARSE_FAILED", message = "item_raw is required" })
	end
	local frames = { context_settle = 0, candidate_settle = 0, restore_settle = 0 }

	local it = build.itemsTab
	local original_physical_equipment = physical_equipment_snapshot()
	-- The same hand in another set: set 2/3 pair with set 1, set 1 with set 2.
	local opposite_slot = PHYSICAL_WEAPON_SLOTS[physical_slot] == 1 and (physical_slot .. " Swap")
		or (physical_slot:gsub(" Swap$", ""):gsub(" Set 3$", ""))
	local original_opposite_raw = slot_item_raw_physical(opposite_slot)
	local created = {}
	-- Every slot's selection, not just the target physical slot: PoB may
	-- disturb a paired slot (e.g. the same-set offhand when a candidate's
	-- base type conflicts with it), and only a full revert can undo that.
	local original_selection = {}
	for slot_name, slot in pairs(it.slots) do
		original_selection[slot_name] = slot.selItemId or 0
	end

	local function restore_items()
		for slot_name, item_id in pairs(original_selection) do
			local slot = it.slots[slot_name]
			if slot and slot.selItemId ~= item_id then
				slot:SetSelItemId(item_id)
			end
		end
		for _, item_id in ipairs(created) do
			discard_item(item_id)
		end
		created = {}
		it:PopulateSlots()
	end

	-- Every non-target slot must keep its exact equipped item. The target
	-- slot itself is excluded: holding the candidate there is the point.
	-- A cross-base placement can disturb a paired slot (e.g. the same-set
	-- offhand when its item conflicts with the candidate's base type);
	-- such disturbance aborts measurement instead of corrupting it.
	local function disturbed_slots()
		local current = physical_equipment_snapshot()
		local disturbed = {}
		for slot_name, raw in pairs(original_physical_equipment) do
			if slot_name ~= physical_slot and (current[slot_name] or "") ~= (raw or "") then
				disturbed[#disturbed + 1] = slot_name
			end
		end
		table.sort(disturbed)
		return disturbed
	end

	local outcome
	local run = in_weapon_set(target_set, frames, function()
		local baseline = read_effect_metrics(reference, {})
		if baseline.status ~= "MEASURED" then
			outcome = {
				status = baseline.status, reason = baseline.reason == "EFFECT_NOT_FOUND"
					and "NOT_VALID_IN_CONTEXT" or baseline.reason,
				baseline = baseline, candidate = nil, delta = nil,
			}
			return
		end
		local item_id, was_cached = set_item_physical(physical_slot, params.item_raw, nil)
		if item_id and not was_cached then
			created[#created + 1] = item_id
		end
		local disturbed_before = disturbed_slots()
		if #disturbed_before > 0 then
			outcome = {
				status = "UNAVAILABLE", reason = "NOT_VALID_IN_CONTEXT",
				baseline = baseline, candidate = nil, delta = nil,
				disturbed_slots = disturbed_before,
			}
			return
		end
		recalc()
		frames.candidate_settle = frames.candidate_settle + 1
		local disturbed_after = disturbed_slots()
		if #disturbed_after > 0 then
			outcome = {
				status = "UNAVAILABLE", reason = "NOT_VALID_IN_CONTEXT",
				baseline = baseline, candidate = nil, delta = nil,
				disturbed_slots = disturbed_after,
			}
			return
		end
		local candidate = read_effect_metrics(reference, {})
		if candidate.status ~= "MEASURED" then
			outcome = {
				status = "UNAVAILABLE", reason = "EFFECT_REMOVED_BY_CANDIDATE",
				baseline = baseline, candidate = candidate, delta = nil,
			}
			return
		end
		-- No pin_main_skill here (unlike tx_measure): both reads resolve the
		-- exact effect by semantic identity, never by list position, so group
		-- reordering across the candidate frame cannot misattribute output.
		-- Same-component proof is the semantic-id match below, enforced by
		-- read_effect_metrics itself (CACHE_IDENTITY_MISMATCH / selection
		-- mismatch fail closed there).
		outcome = {
			status = "MEASURED",
			baseline = baseline,
			candidate = candidate,
			delta = component_delta(baseline.output, candidate.output),
		}
	end, restore_items, params.test_fault)
	if not run.activated then
		error({ code = "CALC_FAILED", message = "requested weapon context did not activate",
			details = { requested_weapon_set = target_set, actual_weapon_set = run.actual_weapon_set } })
	end

	outcome.context = run.context
	outcome.requested_weapon_set = target_set
	outcome.physical_target = {
		physical_pob_slot = physical_slot,
		weapon_set = target_set,
		opposite_slot = opposite_slot,
		opposite_set_unchanged = slot_item_raw_physical(opposite_slot) == original_opposite_raw,
	}
	outcome.frames = frames
	-- `frames` counts this transaction's own settle passes (context switch,
	-- candidate placement, final restore). Each nested effect read settles
	-- independently on a cache miss only; its `source` field
	-- (GLOBAL_CACHE vs TRANSACTIONAL_RECALC) says whether it did.
	outcome.restore = run.restore
	return outcome
end

-- Apply `changes` ({ slot, raw } with raw=nil clearing the slot), measure, restore, verify.
-- Returns baseline / candidate / restored blocks; raises RESTORE_FAILED (worker marked
-- unhealthy) with a precise reason when the restored state is not the baseline.
local function component_indices_for_keys(keys)
	local indices = {}
	for _, key in ipairs(keys) do
		local matches = {}
		for index, group in ipairs(build.skillsTab.socketGroupList) do
			if group.enabled and group.slotEnabled ~= false and skill_key(group_identity(index, group)) == key then
				matches[#matches + 1] = index
			end
		end
		-- An ambiguous or removed group is not substituted with another one.
		if #matches == 1 then indices[#indices + 1] = matches[1] end
	end
	return indices
end

-- PERF-02: one item comparison is still one transaction, but a transaction can now
-- cover several candidate slots and can defer its restore.
--
--   baseline A -> measure slot 1 -> revert+measure slot 2 -> ... -> restore -> verify A
--
-- Two costs leave the user-visible path:
--
--   * the per-slot restore recalculation. Reverting the previous slot mutation and
--     applying the next one both happen before a single recalculation, so N slots cost
--     N candidate frames instead of 2N. Reverting without a frame of its own is sound
--     because recalc() recomputes the whole build from current state; it never
--     accumulates. What a revert cannot prove without a frame is metric equality, so
--     the cheap half of the verification -- equipment and the structural (non-calc-
--     derived) half of semantic state, both pure reads -- still runs between slots
--     (tx_assert_reverted_structural; see PERF-06 for why it is the structural half,
--     not the full one).
--
--   * the final restore + verification, which prepares the NEXT comparison and is not
--     needed to produce this one. Under params.defer_restore it is parked in
--     STATE.pending and drained by M.dispatch before anything else reads or mutates the
--     build, so no request can ever start from an unverified candidate state.
--
-- The integrity contract is unchanged: every candidate is measured from a baseline some
-- earlier transaction verified, and a failed restore still marks the worker unhealthy so
-- no later request runs on a corrupt state.

-- ITEM-CHECK-SOCKET-NORM: `params.baseline_overrides` (slot -> raw item text) lets
-- the "ignore socketed modifiers" Item Check setting substitute a normalized
-- version of the currently equipped item for BASELINE MEASUREMENT ONLY. The
-- override is applied here, once, right after the true pre-mutation state is
-- captured (`true_baseline_*`) and before `ctx.baseline_*` -- the values every
-- candidate delta and the returned "baseline" block are computed against -- are
-- read. `ctx.working_selection` is the item-id set the batch reverts to BETWEEN
-- slot measurements (tx_revert); it includes the override items so they stay
-- equipped for every slot in this transaction. `ctx.original_selection` (the
-- true, un-overridden ids) and `ctx.true_baseline_*` are untouched by any of this
-- and are what the FINAL restore (tx_finish) reverts to and verifies against --
-- the build is always left exactly as it truly was, override or not.
local function tx_begin(params)
	local it = build.itemsTab
	-- Settle the calc engine before trusting it as "the baseline", rather than
	-- reading `collect_metrics()` straight off whatever
	-- `build.calcsTab.mainOutput` already held. Cheap: a settle loop that
	-- returns immediately once already-converged (`SETTLE_MAX_FRAMES`).
	recalc()
	local ctx = {
		test_fault = params.test_fault,
		created = {},
		baseline_created = {},
		true_baseline_fp = M.fingerprint_components(),
		true_baseline_metrics = collect_metrics(),
		true_baseline_semantic = semantic_state(),
	}
	-- Raw snapshots (id -> the actual prior value, not just the fingerprint's
	-- id list) for `repair_tree_allocation` below. A jewel that replaces node
	-- data (PoB's `PassiveSpecClass:ReplaceNode`/`hashOverrides`, e.g. Timeless
	-- Jewel Conquered/Desecrated transformations) or grants mastery selections
	-- needs the ACTUAL prior value restored, not just "was this id present" --
	-- the fingerprint's `hash_overrides`/`mastery` fields are id-only (privacy/
	-- size), so they cannot drive a repair by themselves.
	ctx.true_alloc_modes = {}
	for id, node in pairs(build.spec.allocNodes or {}) do
		ctx.true_alloc_modes[id] = node.allocMode or 0
	end
	ctx.true_hash_overrides_snapshot = {}
	for id, node in pairs(build.spec.hashOverrides or {}) do
		ctx.true_hash_overrides_snapshot[id] = node
	end
	ctx.true_mastery_snapshot = {}
	for id, effect in pairs(build.spec.masterySelections or {}) do
		ctx.true_mastery_snapshot[id] = effect
	end
	-- M1.3 Part B: raw text -> item id, so a multi-socket batch parses/adds
	-- the SAME candidate item once (see `set_item`'s `item_cache` param).
	ctx.candidate_item_cache = {}
	ctx.snap = snapshot_skill_state()
	-- Every slot, not only the changed ones: equipping one item can unequip another
	-- (two-handers vs off-hand). M1.3: this MUST also include jewel-socket slots
	-- (`slot.nodeId` set) -- they used to be filtered out here because nothing
	-- wrote to them, but `set_item`/`ItemSlotClass:SetSelItemId` already handles
	-- them correctly (writes `spec.jewels[nodeId]` instead of
	-- `activeItemSet[slotName].selItemId`, see Phase A audit q2/q10), so the
	-- ONLY thing standing between a jewel evaluation and a corrupted build was
	-- this transaction never tracking (and therefore never restoring) the
	-- jewel-socket slots it touched.
	ctx.original_selection = {}
	for slot_name, slot in pairs(it.slots) do
		ctx.original_selection[slot_name] = slot.selItemId or 0
	end
	ctx.working_selection = {}
	for slot_name, item_id in pairs(ctx.original_selection) do
		ctx.working_selection[slot_name] = item_id
	end

	local overrides = params.baseline_overrides
	if type(overrides) == "table" and next(overrides) ~= nil then
		-- Applying an override mutates the build (set_item adds/selects an item), so a
		-- failure partway through -- e.g. a second overridden slot whose normalized
		-- text fails to parse, after a first slot's override already landed -- must
		-- not leave that partial mutation in place. tx_begin itself is never called
		-- under pcall by its callers (it used to be pure reads, so nothing could ever
		-- need rolling back); now that it can mutate, it must be exception-safe on
		-- its own. On failure this rolls back to the TRUE original selection created
		-- above and discards any override items already created, before re-raising.
		local override_ok, override_err = pcall(function()
			for slot_name, raw in pairs(overrides) do
				if not it.slots[slot_name] then
					error({ code = "SLOT_INVALID", message = "unknown slot: " .. tostring(slot_name), details = { slot = slot_name } })
				end
				local item_id = set_item(slot_name, raw)
				if item_id then
					ctx.baseline_created[#ctx.baseline_created + 1] = item_id
					-- Must key by the PHYSICAL slot `set_item` actually wrote to (see
					-- `active_weapon_slot`), not the logical name: this dict is what
					-- `tx_revert`/`tx_revert_final` use to decide which physical slot
					-- to restore. Keying it by the logical name here would corrupt the
					-- primary slot's own (untouched) restore record -- see the
					-- weapon-swap defect this guards against.
					ctx.working_selection[active_weapon_slot(slot_name)] = item_id
				end
			end
			recalc()
		end)
		if not override_ok then
			local cleanup_ok = pcall(function()
				for slot_name, item_id in pairs(ctx.original_selection) do
					local slot = it.slots[slot_name]
					if slot.selItemId ~= item_id then
						slot:SetSelItemId(item_id)
					end
				end
				for _, item_id in ipairs(ctx.baseline_created) do
					discard_item(item_id)
				end
				ctx.baseline_created = {}
				it:PopulateSlots()
				restore_skill_state(ctx.snap)
			end)
			if not cleanup_ok then
				-- The build may still be holding a partial override; never let a later
				-- request treat it as trustworthy.
				STATE.healthy = false
			end
			if type(override_err) == "table" and override_err.code then error(override_err) end
			error({ code = "ITEM_INCOMPATIBLE", message = tostring(override_err), details = { slots = overrides } })
		end
		ctx.baseline_fp = M.fingerprint_components()
		ctx.baseline_metrics = collect_metrics()
		ctx.baseline_semantic = semantic_state()
		ctx.baseline_overridden = true
	else
		ctx.baseline_fp = ctx.true_baseline_fp
		ctx.baseline_metrics = ctx.true_baseline_metrics
		ctx.baseline_semantic = ctx.true_baseline_semantic
		ctx.baseline_overridden = false
	end
	return ctx
end

local function tx_baseline_block(ctx)
	return {
		fingerprint = ctx.baseline_fp,
		metrics = ctx.baseline_metrics,
		equipment = ctx.baseline_fp.equipment,
		primary_skill = ctx.snap.main_identity,
		semantic = semantic_summary(ctx.baseline_semantic),
		overridden = ctx.baseline_overridden or false,
	}
end

-- M1.3 restore-safety fix (root cause, not a workaround): a jewel granting
-- "Passives in Radius can be Allocated without being connected" ("From
-- Nothing", "Split Personality" -- PoE's Intuitive-Leap-like mechanic; real
-- corpus examples on core04_stage_context.xml, core04_mixed_hit_ailment.xml,
-- core04_minion_actor.xml) makes OTHER passives reachable without a
-- connected path while it is socketed. PoB's own `ItemsTabClass:DeleteItem`
-- explicitly deallocates those dependents when such a jewel is fully
-- removed (`depNode.alloc = false; spec.allocNodes[depNodeId] = nil`), but
-- `ItemSlotClass:SetSelItemId` -- the swap-and-restore primitive this
-- transaction uses -- has no symmetric "reallocate" step when the SAME
-- jewel is put back. A candidate frame that briefly displaces such a jewel
-- therefore leaves those dependents deallocated even after the jewel is
-- restored to its socket, so `recalc()` alone never recovers the true
-- baseline metrics (proven: `core04_stage_context.xml`'s Flameblast
-- CombinedDPS restores to 81401.6 instead of the true, clean-reload value of
-- 265994.9 -- a genuinely WRONG restored metric, not a false-positive
-- comparison; see `docs/POB2_ENGINE_CONTRACT.md`'s Jewel section for the
-- earlier, incorrect baseline/restored attribution this superseded, caused
-- by a separate pre-existing field-swap bug in this file's RESTORE_FAILED
-- diagnostics -- also fixed below).
--
-- The fix mirrors PoB's own `DeleteItem` logic in reverse: after every
-- ordinary slot revert, compare the tree's actual allocated-node set against
-- `ctx.true_baseline_fp.tree_nodes` (captured once, before anything was
-- touched) and directly repair any drift using the SAME `spec.allocNodes`/
-- `node.alloc` fields PoB's own code mutates -- never a synthetic metric
-- correction, never a widened tolerance. Zero-cost (the id-set comparison is
-- the only overhead) for every ordinary slot -- equipment or a jewel with no
-- connectivity effect -- where the sets already match trivially.
-- Generic "make this id-keyed table match the true baseline snapshot exactly"
-- helper, shared by node-data overrides and mastery selections below -- each is
-- a plain `[nodeId] = <reference>` table PoB itself mutates the same way
-- (add/remove entries), so one comparison shape covers both.
local function repair_id_table(current, wanted_snapshot, on_add, on_remove)
	local changed = false
	for id, value in pairs(wanted_snapshot) do
		if current[id] == nil then
			on_add(id, value)
			changed = true
		end
	end
	for id in pairs(current) do
		if wanted_snapshot[id] == nil then
			on_remove(id)
			changed = true
		end
	end
	return changed
end

-- Allocates exactly the passives in `wanted_modes` (id -> weapon set the passive belongs to, 0 = both). PoB's
-- `DeallocSingleNode` clears `allocMode` along with `alloc`: a passive that came back without it counted in both sets.
local function repair_allocated_nodes(spec, wanted_modes)
	local changed = false
	for id, mode in pairs(wanted_modes) do
		local node = spec.nodes[id]
		if node and (spec.allocNodes[id] == nil or (node.allocMode or 0) ~= mode) then
			node.alloc, node.allocMode, spec.allocNodes[id] = true, mode, node
			changed = true
		end
	end
	for id, node in pairs(spec.allocNodes) do
		if wanted_modes[id] == nil then
			node.alloc, node.allocMode, spec.allocNodes[id] = false, 0, nil
			changed = true
		end
	end
	return changed
end

local function repair_tree_allocation(ctx)
	local spec = build.spec
	local changed = repair_allocated_nodes(spec, ctx.true_alloc_modes)
	-- `hashOverrides` records a node whose data PoB replaced in place
	-- (`PassiveSpecClass:ReplaceNode` -- Timeless Jewel Conquered/Desecrated
	-- transformations, and other jewel-driven node-data rewrites). Removing
	-- the jewel that caused the override does not reverse `ReplaceNode`'s
	-- in-place field mutation on its own; re-applying it here (the same call
	-- PoB's own load path uses when replaying `hashOverrides`, `PassiveSpec.lua`
	-- `:1571-1572`) is what actually restores the node's true baseline stats.
	if repair_id_table(
		spec.hashOverrides or {},
		ctx.true_hash_overrides_snapshot or {},
		function(id, node)
			spec.hashOverrides[id] = node
			if spec.nodes[id] and spec.ReplaceNode then spec:ReplaceNode(spec.nodes[id], node) end
		end,
		function(id) spec.hashOverrides[id] = nil end
	) then changed = true end
	if repair_id_table(
		spec.masterySelections or {},
		ctx.true_mastery_snapshot or {},
		function(id, effect) spec.masterySelections[id] = effect end,
		function(id) spec.masterySelections[id] = nil end
	) then changed = true end
	-- PoB last built its paths while those passives were missing. The distance from a jewel socket to the class start,
	-- which some jewels scale with, comes from there.
	if changed then spec:BuildAllDependsAndPaths() end
	return changed
end

-- Put the batch's working items and skill groups back WITHOUT recalculating. Used
-- BETWEEN slot measurements (and, when there is no baseline override, at the very
-- end too): reverts to `ctx.working_selection`, which is the true original items
-- unless a baseline override is active, in which case it is the override items --
-- either way, exactly what this transaction's shared baseline measures. Discards
-- only `ctx.created` (throw-away candidate items); override items are not
-- throw-away for the life of the transaction and must survive every inter-slot
-- revert. See `tx_revert_final` for the transaction-closing revert to the TRUE
-- pre-override state.
local function tx_revert(ctx)
	local it = build.itemsTab
	for slot_name, item_id in pairs(ctx.working_selection) do
		local slot = it.slots[slot_name]
		if slot.selItemId ~= item_id then
			slot:SetSelItemId(item_id)
		end
	end
	-- Drop throw-away candidate items before PopulateSlots: a malformed candidate
	-- (e.g. no base type) would otherwise break slot population during the restore.
	for _, item_id in ipairs(ctx.created) do
		discard_item(item_id)
	end
	ctx.created = {}
	it:PopulateSlots()
	restore_skill_state(ctx.snap)
	-- The snapshot predates a baseline override, so its groups still point at the original item of that slot.
	for slot_name, item_id in pairs(ctx.working_selection) do
		if item_id ~= ctx.original_selection[slot_name] then carry_granted_groups(slot_name) end
	end
	repair_tree_allocation(ctx)
end

-- The transaction-closing revert: always the TRUE, un-overridden equipped items,
-- regardless of any baseline override -- the build must never be left holding a
-- baseline-override item once evaluation is done. Discards both the transient
-- candidate items and any baseline-override items created in `tx_begin`.
local function tx_revert_final(ctx)
	local it = build.itemsTab
	for slot_name, item_id in pairs(ctx.original_selection) do
		local slot = it.slots[slot_name]
		if slot.selItemId ~= item_id then
			slot:SetSelItemId(item_id)
		end
	end
	for _, item_id in ipairs(ctx.created) do
		discard_item(item_id)
	end
	for _, item_id in ipairs(ctx.baseline_created) do
		discard_item(item_id)
	end
	ctx.created = {}
	ctx.baseline_created = {}
	it:PopulateSlots()
	restore_skill_state(ctx.snap)
	repair_tree_allocation(ctx)
end

-- Recalculation between two slots of a batch. When the reverted build itself cannot be calculated, the batch has no
-- baseline to go on with.
local function recalc_reverted(next_slot)
	local ok, err = pcall(recalc)
	if not ok then
		STATE.healthy = false
		error({
			code = "RESTORE_FAILED",
			message = error_text(err),
			details = { reason = "RESTORE_EXCEPTION", next_slot = next_slot },
		})
	end
end

-- The frame-free half of the restore verification, run between slots so a corrupted
-- revert can never become the baseline for the next slot measurement. Both reads are
-- pure (no recalc); this is why it can only use compare_semantic_STRUCTURAL, not the
-- full comparator -- see that function's comment for exactly which fields are excluded
-- and why. tx_finish is the other half: it always recalculates before its own full
-- compare_semantic, so the calc-derived fields this function skips are still verified,
-- just at the end of the transaction rather than at every inter-slot boundary. PERF-04
-- already shipped this exact tradeoff for the last slot (skill_report's own restore
-- frame); PERF-06 extends it to every slot, per the PERF-05 research spike. The one exception is a slot whose frame
-- failed: PoB stopped halfway through rebuilding the skill groups these reads use, so the build is recalculated first.
local function tx_assert_reverted_structural(ctx, next_slot)
	if STATE.output_stale then recalc_reverted(next_slot) end
	local eq_ok, bad_slot = equipment_equal(equipment_snapshot(), ctx.baseline_fp.equipment)
	local reason
	if not eq_ok then
		reason = "RESTORE_EQUIPMENT_MISMATCH"
	else
		reason = compare_semantic_structural(ctx.baseline_semantic, semantic_state())
	end
	if reason then
		STATE.healthy = false
		error({
			code = "RESTORE_FAILED",
			message = "inter-slot revert does not match baseline (" .. reason .. ")",
			details = { reason = reason, equipment_match = eq_ok, bad_slot = bad_slot, next_slot = next_slot },
		})
	end
end

-- M1.3: the RECALCULATING half of the inter-slot check, used for jewel-socket
-- batches instead of `tx_assert_reverted_structural`. Unlike ordinary
-- equipment, a jewel can change which tree-granted skill groups exist (e.g. a
-- Timeless Jewel's Conquered/Desecrated-passive transformation, or a cluster
-- jewel's own granted notables -- see Phase A audit q13 and
-- `PassiveSpecClass:BuildClusterJewelGraphs`, which `ItemSlotClass:SetSelItemId`
-- already calls on every jewel-socket change). `compare_semantic_STRUCTURAL`
-- trusts calc-derived fields (including which "Tree:<node>" skill groups are
-- currently pinned) without a recalc -- proven UNSAFE for jewels empirically:
-- reverting a Timeless-Jewel-socket swap and immediately reading
-- `snapshot_skill_state()` without recalculating first can observe the
-- CANDIDATE frame's stale tree-granted group set, which correctly does not
-- match the true (Timeless-Jewel-holding) baseline -- a false-positive
-- RESTORE_FAILED, not a real corruption (proven by the fact the exact same
-- socket passes both the single-slot case and "timeless jewel measured last"
-- case, where no frame-skipped structural check ever runs against it). This
-- function pays for one recalculation per jewel-socket transition instead of
-- risking that false failure (and the `STATE.healthy = false` fail-closed
-- lockout a real one would trigger).
local function tx_assert_reverted_full(ctx, next_slot)
	recalc_reverted(next_slot)
	local eq_ok, bad_slot = equipment_equal(equipment_snapshot(), ctx.baseline_fp.equipment)
	local reason, bad_metric, bad_a, bad_b
	if not eq_ok then
		reason = "RESTORE_EQUIPMENT_MISMATCH"
	else
		reason = compare_semantic(ctx.baseline_semantic, semantic_state())
	end
	if not reason then
		local metric_ok
		-- a=restored (collect_metrics()), b=baseline (ctx.baseline_metrics) -- see
		-- tx_finish's matching fix above for why this order matters for the error
		-- details below.
		metric_ok, bad_metric, bad_a, bad_b = metrics_equal(collect_metrics(), ctx.baseline_metrics)
		if not metric_ok then
			reason = "RESTORE_METRICS_MISMATCH"
		end
	end
	if reason then
		STATE.healthy = false
		error({
			code = "RESTORE_FAILED",
			message = "inter-slot revert does not match baseline (" .. reason .. ")",
			details = {
				reason = reason, equipment_match = eq_ok, bad_slot = bad_slot, next_slot = next_slot,
				bad_metric = bad_metric, baseline_value = bad_b, restored_value = bad_a,
			},
		})
	end
end

-- M1.3: cheap-first, recalc-only-on-suspicion inter-slot check for jewel
-- batches. Empirically, unconditionally recalculating on EVERY jewel-socket
-- transition (`tx_assert_reverted_full` on every slot) is itself risky for a
-- different reason than the one it was built to fix: on public fixtures whose
-- main skill accumulates state across calc passes (stage-based skills,
-- ailment/DoT stacking, some minion actor chains -- proven on
-- core04_mixed_hit_ailment.xml and core04_stage_context.xml), MORE
-- recalculations of an unchanged build produce a MEASURABLY DIFFERENT number
-- than fewer would, so paying for a recalculation at every one of a jewel
-- batch's (potentially 5-19) inter-slot transitions can itself manufacture a
-- false RESTORE_FAILED that a cheaper, equipment-style check would never have
-- triggered. Ordinary jewels never change tree-granted skill groups, so the
-- cheap structural check (no recalc, matches equipment's own inter-slot path)
-- passes them with zero extra cost. Only a socket that ALREADY looks
-- suspicious under the cheap check (in practice: a Timeless Jewel changing
-- which "Tree:<node>" skill groups exist, per Phase A audit q13) pays for one
-- confirming recalculation before being called a real restore failure -- and
-- that confirming recalculation is exactly `tx_assert_reverted_full` above.
local function tx_assert_reverted_jewel_batch(ctx, next_slot)
	local eq_ok, bad_slot = equipment_equal(equipment_snapshot(), ctx.baseline_fp.equipment)
	if eq_ok then
		local structural_reason = compare_semantic_structural(ctx.baseline_semantic, semantic_state())
		if not structural_reason then
			return
		end
	end
	tx_assert_reverted_full(ctx, next_slot)
end

-- Measure one candidate state: the baseline with `changes` applied. One recalculation.
--
-- PERF-04/PERF-06: `in_batch` lets native component discovery (if any) skip its own
-- trailing restore recalc -- see the integrity-design note above skill_report's call
-- below. Pass it only from the batched item-slot path (run_item_slot_evaluation), for
-- every slot: the inter-slot check that follows a non-last slot is now
-- tx_assert_reverted_STRUCTURAL, which -- unlike the full check -- never reads the
-- calc-derived state this skips refreshing, so it is safe for every slot in the batch,
-- not only the last one. run_equipment_transaction never passes it, so its behaviour
-- (and frame count) is exactly what it was before PERF-04.
local function tx_measure(ctx, changes, params, in_batch)
	local candidate = {}
	local t = perf_now()
	for _, change in ipairs(changes) do
		local item_id, was_cached = set_item(change.slot, change.raw, ctx.candidate_item_cache)
		if item_id and not was_cached then
			ctx.created[#ctx.created + 1] = item_id
		end
	end
	perf_add("candidate_set_item_ms", t)
	t = perf_now()
	recalc()
	perf_add("candidate_recalc_ms", t)
	t = perf_now()
	local skill, repinned, changed, present = pin_main_skill(ctx.snap.main_identity)
	perf_add("candidate_pin_skill_ms", t)
	t = perf_now()
	candidate.primary_skill = skill
	candidate.primary_skill_repinned = repinned
	candidate.primary_skill_changed = changed
	candidate.primary_skill_regrouped = changed and present or false
	candidate.metrics = collect_metrics()
	candidate.fingerprint = M.fingerprint_components()
	candidate.semantic = semantic_summary(semantic_state())
	perf_add("candidate_read_ms", t)
	if type(params.component_keys) == "table" and #params.component_keys > 0 then
		-- Optional, bounded PoB component reads inside the *same* item transaction.
		-- No ExileLens damage formula and no second candidate item evaluation.
		-- Deliberately outside candidate_read_ms: this is an optional extra PoB
		-- read (skill_report) gated on native-damage-discovery being applicable,
		-- not part of the baseline candidate measurement TOOLTIP-PERF times.
		--
		-- PERF-04/PERF-06 integrity design: skill_report switches mainSocketGroup across
		-- other groups and back; `candidate.metrics`/`.fingerprint`/`.semantic` above were
		-- all captured BEFORE it ran, so they are immutable and correct regardless of what
		-- happens next -- nothing native discovery does can retroactively change what this
		-- slot already measured. The `metrics_equal` check below is therefore not
		-- protecting the delivered data; it is a defensive tripwire against PoB's calc
		-- engine being non-deterministic across a mainSocketGroup round-trip (recalc for
		-- group B, then back to A, giving a different answer for A than a direct recalc
		-- would).
		--
		-- Skipping this call's own trailing recalc (and this specific check) is safe when
		-- we are in the batched item-slot path (`in_batch`), for every slot, not only the
		-- last: whatever runs next -- tx_assert_reverted_structural for a non-last slot,
		-- tx_finish for the last one -- either does not read the calc-derived state this
		-- skips refreshing (the structural check), or refreshes it itself before reading
		-- it (tx_finish's own recalc). PERF-05's research proved the risk this used to
		-- guard against: an inter-slot check that DOES trust stale calc-derived state
		-- (damage_owner, output_table, calculation_mode, stage_count, and skill_key's
		-- actor_id/actor_skill IF read the wrong way -- see compare_semantic_structural's
		-- comment) would spuriously fail any multi-slot item whose discovered secondary
		-- component differs from the primary in those fields, which is a real build shape,
		-- not a hypothetical one. tx_assert_reverted_structural never reads them, so it
		-- cannot be fooled by them, and cannot spuriously fail because of them either.
		-- run_equipment_transaction (direct/general callers) never passes `in_batch`, so
		-- their behaviour is exactly what it was before PERF-04.
		-- Test-only fault injection params (force_cache_miss_indices etc.) flow through
		-- exactly like any other transaction param; every production caller's params
		-- table never sets them, so this is a no-op opts table in normal operation.
		local cache_opts = skill_report_opts_from_params(params)
		if in_batch then
			candidate.component_report = skill_report(component_indices_for_keys(params.component_keys), true, cache_opts)
			if PERF.on and PERF.native_calls then
				PERF.native_calls[#PERF.native_calls].slot = changes[1] and changes[1].slot or nil
			end
		else
			candidate.component_report = skill_report(component_indices_for_keys(params.component_keys), false, cache_opts)
			if PERF.on and PERF.native_calls then
				-- Tag the call this block just produced with the slot it measured, so a
				-- multi-slot transaction's per-slot native-discovery cost is visible.
				PERF.native_calls[#PERF.native_calls].slot = changes[1] and changes[1].slot or nil
			end
			local unchanged = metrics_equal(collect_metrics(), candidate.metrics)
			if not unchanged then
				error({ code = "CALC_FAILED", message = "component report changed selected candidate output" })
			end
		end
	end
	return candidate
end

-- Restore the TRUE baseline (discarding any socket-normalization override along
-- with the candidate) and prove it: equipment, semantic calc state, then metrics
-- -- always against `ctx.true_baseline_*`, never the (possibly overridden)
-- `ctx.baseline_*` used for candidate deltas. Raises RESTORE_FAILED (worker marked
-- unhealthy) when the restored state does not match. Returns the restored state and
-- what was compared. The fingerprint (tree, jewels, config, ...) is not compared here:
-- the caller gets both and compares their hashes, so nothing here claims it matched.
local function tx_finish(ctx)
	local t_restore = perf_now()
	local restore_ok, restore_err = pcall(function()
		tx_revert_final(ctx)
		if ctx.test_fault == "corrupt_restore" then
			-- Test hook: simulate a restore that lands on another skill.
			build.mainSocketGroup = (ctx.snap.main_index % #ctx.snap.list) + 1
		end
		perf_add("restore_apply_ms", t_restore)
		local t = perf_now()
		recalc()
		perf_add("restore_recalc_ms", t)
	end)
	if not restore_ok then
		STATE.healthy = false
		error({ code = "RESTORE_FAILED", message = error_text(restore_err), details = { reason = "RESTORE_EXCEPTION" } })
	end

	local t_verify = perf_now()
	local restored_metrics = collect_metrics()
	local restored_fp = M.fingerprint_components()
	local restored_semantic = semantic_state()
	local reason, bad_metric, bad_a, bad_b
	local eq_ok, bad_slot = equipment_equal(restored_fp.equipment, ctx.true_baseline_fp.equipment)
	if not eq_ok then
		reason = "RESTORE_EQUIPMENT_MISMATCH"
	else
		reason = compare_semantic(ctx.true_baseline_semantic, restored_semantic)
	end
	if not reason then
		local metric_ok
		metric_ok, bad_metric, bad_a, bad_b = metrics_equal(restored_metrics, ctx.true_baseline_metrics)
		if not metric_ok then
			reason = "RESTORE_METRICS_MISMATCH"
		end
	end
	if reason then
		STATE.healthy = false
		error({
			code = "RESTORE_FAILED",
			message = "restored state does not match baseline (" .. reason .. ")",
			details = {
				reason = reason,
				equipment_match = eq_ok,
				bad_slot = bad_slot,
				bad_metric = bad_metric,
				-- M1.3 fix: `metrics_equal(restored_metrics, ctx.true_baseline_metrics, ...)`
				-- returns `(ok, key, a[key], b[key])` with a=restored, b=baseline, so
				-- `bad_a` is the RESTORED value and `bad_b` is the BASELINE value. This
				-- assignment used to have them backwards (pre-existing, predates M1.3;
				-- never visibly wrong before because production equipment restores never
				-- actually mismatched) -- discovered while root-causing the jewel
				-- connectivity restore issue above, where it inverted which side looked
				-- wrong.
				baseline_value = bad_b,
				restored_value = bad_a,
				baseline = semantic_summary(ctx.true_baseline_semantic),
				restored = semantic_summary(restored_semantic),
			},
		})
	end
	perf_add("verify_ms", t_verify)
	return {
		fingerprint = restored_fp,
		metrics = restored_metrics,
		equipment = restored_fp.equipment,
		primary_skill = main_skill_identity(),
		semantic = semantic_summary(restored_semantic),
		restore_ok = reason == nil,
	}, { status = "OK", equipment_match = eq_ok, metrics_match = bad_metric == nil }
end

local function perf_payload_now(t_perf)
	if not PERF.on then return nil end
	PERF.marks.total_ms = perf_now() - t_perf
	PERF.marks.recalc_frames = PERF.frames
	PERF.marks.frame_ms = PERF.frame_ms
	PERF.marks.frame_why = PERF.frame_why
	PERF.marks.native_calls = PERF.native_calls
	local payload = PERF.marks
	PERF.on = false
	PERF.native_calls = nil
	return payload
end

local function run_equipment_transaction(changes, params)
	params = params or {}
	PERF.on = params.perf and true or false
	if PERF.on then perf_begin() end
	local t_perf = perf_now()
	local it = build.itemsTab
	for _, change in ipairs(changes) do
		if not it.slots[change.slot] then
			error({ code = "SLOT_INVALID", message = "unknown slot: " .. tostring(change.slot), details = { slot = change.slot } })
		end
	end

	local ctx = tx_begin(params)
	perf_add("baseline_read_ms", t_perf)

	local candidate
	local ok, err = pcall(function()
		candidate = tx_measure(ctx, changes, params)
	end)

	-- The restore runs even when the measurement failed: the build must never be left
	-- holding a candidate item.
	local restored, restore = tx_finish(ctx)

	if not ok then
		if type(err) == "table" and err.code then error(err) end
		error({ code = "ITEM_INCOMPATIBLE", message = tostring(err), details = { changes = changes } })
	end

	return {
		perf = perf_payload_now(t_perf),
		baseline = tx_baseline_block(ctx),
		candidate = candidate,
		restored = restored,
		restore = restore,
	}
end

-- PERF-02: every compatible slot for one item, measured inside a single transaction.
-- One baseline read, N candidate frames, one restore -- instead of N independent
-- transactions costing 2N frames.
local function run_item_slot_evaluation(slots, item_raw, params)
	params = params or {}
	PERF.on = params.perf and true or false
	if PERF.on then perf_begin() end
	local t_perf = perf_now()
	local it = build.itemsTab
	if type(slots) ~= "table" or #slots == 0 then
		error({ code = "SLOT_INVALID", message = "at least one slot is required" })
	end
	for _, slot in ipairs(slots) do
		if it.slots[slot] == nil then
			error({ code = "SLOT_INVALID", message = "slot not present in build", details = { slot = slot } })
		end
	end

	-- Baseline item summaries must be read before anything is mutated.
	local slot_items = {}
	for _, slot in ipairs(slots) do
		slot_items[slot] = slot_item_summary(slot)
	end

	-- M1.3: a jewel-socket batch cannot safely use the PERF-06 frame-skipped
	-- structural-only inter-slot check -- see `tx_assert_reverted_full`'s
	-- comment for the empirically-proven false-positive RESTORE_FAILED this
	-- avoids (a Timeless Jewel socket transition can change which tree-granted
	-- skill groups exist, which the structural check cannot see without a
	-- recalc). Mixed batches do not occur in practice (one item's compatible
	-- slots are either all equipment or all jewel sockets, never both -- see
	-- `resolve_compatible_slots_for_item`), so "any slot in this batch is a
	-- jewel socket" is an unambiguous, cheap batch-level classification.
	local is_jewel_batch = false
	for _, slot in ipairs(slots) do
		if is_jewel_socket_slot_name(slot) then
			is_jewel_batch = true
			break
		end
	end

	local ctx = tx_begin(params)
	perf_add("baseline_read_ms", t_perf)

	local measured = {}
	for index, slot in ipairs(slots) do
		if index > 1 then
			-- Back to baseline equipment and groups. The measurement below recalculates
			-- once, so this needs no frame; the frame-free half of the verification that
			-- a frame would give us runs here (equipment), or a full recalculating check
			-- (jewel sockets -- see `is_jewel_batch` above).
			local reverted, revert_err = pcall(tx_revert, ctx)
			if not reverted then
				STATE.healthy = false
				error({
					code = "RESTORE_FAILED",
					message = tostring(revert_err),
					details = { reason = "REVERT_EXCEPTION", next_slot = slot },
				})
			end
			if is_jewel_batch then
				tx_assert_reverted_jewel_batch(ctx, slot)
			else
				tx_assert_reverted_structural(ctx, slot)
			end
		end
		-- PERF-06: every slot in the batch lets native component discovery (if any) skip
		-- its own trailing restore recalc -- see tx_measure's integrity-design note.
		-- Jewel batches now request this too (M1.3 Part B): the concern PERF-06's
		-- comment raises -- a stale `mainEnv`/calc-derived read after native
		-- discovery's own skipped recalc -- is specifically about the STRUCTURAL
		-- inter-slot check never refreshing that state before reading it.
		-- `tx_assert_reverted_jewel_batch` does not have that gap: its fallback
		-- (`tx_assert_reverted_full`, used only when the cheap check already looks
		-- suspicious) always recalculates BEFORE reading anything, so any staleness
		-- native discovery's skip could have left behind is refreshed regardless.
		-- Native component discovery was measured as the dominant cost of jewel
		-- evaluation (~70-80% of total wall time on multi-skill builds, one full
		-- `skill_report` pass per socket) precisely because it was paying for its
		-- own uncached trailing recalc on every socket; this restores the same
		-- amortization equipment batches already had.
		local ok, result = pcall(tx_measure, ctx, { { slot = slot, raw = item_raw } }, params, true)
		if ok then
			local candidate = result
			candidate.equipment = candidate.fingerprint.equipment
			candidate.item_present = normalize_raw(candidate.equipment[slot]) == normalize_raw(item_raw)
			measured[#measured + 1] = { slot = slot, candidate = candidate, slot_item = slot_items[slot] }
		else
			-- A legal slot whose measurement raised is reported as a failed slot, not a
			-- silent drop. RESTORE_FAILED is never swallowed: the build state is then in
			-- doubt, so the whole transaction stops here.
			if type(result) == "table" and result.code == "RESTORE_FAILED" then
				error(result)
			end
			local code = (type(result) == "table" and result.code) or "SLOT_EVALUATION_FAILED"
			local message = (type(result) == "table" and result.message) or tostring(result)
			measured[#measured + 1] = {
				slot = slot,
				slot_item = slot_items[slot],
				error = { code = code, message = message, details = (type(result) == "table" and result.details) or nil },
			}
		end
	end

	if params.defer_restore then
		STATE.pending = ctx
		return {
			perf = perf_payload_now(t_perf),
			context = STATE.context,
			baseline = tx_baseline_block(ctx),
			true_baseline = { fingerprint = ctx.true_baseline_fp, metrics = ctx.true_baseline_metrics },
			slots = measured,
			restore = { status = "DEFERRED" },
		}
	end

	local restored, restore = tx_finish(ctx)
	return {
		perf = perf_payload_now(t_perf),
		context = STATE.context,
		baseline = tx_baseline_block(ctx),
		true_baseline = { fingerprint = ctx.true_baseline_fp, metrics = ctx.true_baseline_metrics },
		slots = measured,
		restored = restored,
		restore = restore,
	}
end

-- Several variants of one item (e.g. Way of the Stonefist roll configurations) for the
-- same slots, measured inside ONE transaction: one baseline read, one measurement frame
-- per variant x slot, one verified restore -- instead of three frames per variant.
-- Between measurements the build is reverted and structurally verified exactly as
-- between the slots of `run_item_slot_evaluation`; the final restore is verified by
-- `tx_finish` against the true baseline. Never deferred.
local function run_item_variant_evaluation(slots, item_raws, params)
	params = params or {}
	PERF.on = params.perf and true or false
	if PERF.on then perf_begin() end
	local t_perf = perf_now()
	local it = build.itemsTab
	if type(slots) ~= "table" or #slots == 0 then
		error({ code = "SLOT_INVALID", message = "at least one slot is required" })
	end
	if type(item_raws) ~= "table" or #item_raws == 0 then
		error({ code = "ITEM_PARSE_FAILED", message = "at least one item_raw is required" })
	end
	for _, slot in ipairs(slots) do
		if it.slots[slot] == nil then
			error({ code = "SLOT_INVALID", message = "slot not present in build", details = { slot = slot } })
		end
		if is_jewel_socket_slot_name(slot) then
			error({ code = "SLOT_INVALID", message = "variant batches do not support jewel sockets", details = { slot = slot } })
		end
	end
	local slot_items = {}
	for _, slot in ipairs(slots) do
		slot_items[slot] = slot_item_summary(slot)
	end

	local ctx = tx_begin(params)
	perf_add("baseline_read_ms", t_perf)

	local variants = {}
	local first = true
	for variant_index, item_raw in ipairs(item_raws) do
		local measured = {}
		for _, slot in ipairs(slots) do
			if not first then
				local reverted, revert_err = pcall(tx_revert, ctx)
				if not reverted then
					STATE.healthy = false
					error({
						code = "RESTORE_FAILED",
						message = tostring(revert_err),
						details = { reason = "REVERT_EXCEPTION", next_slot = slot, variant = variant_index },
					})
				end
				tx_assert_reverted_structural(ctx, slot)
			end
			first = false
			local ok, result = pcall(tx_measure, ctx, { { slot = slot, raw = item_raw } }, params, true)
			if ok then
				local candidate = result
				candidate.equipment = candidate.fingerprint.equipment
				candidate.item_present = normalize_raw(candidate.equipment[slot]) == normalize_raw(item_raw)
				measured[#measured + 1] = { slot = slot, candidate = candidate, slot_item = slot_items[slot] }
			else
				if type(result) == "table" and result.code == "RESTORE_FAILED" then
					error(result)
				end
				local code = (type(result) == "table" and result.code) or "SLOT_EVALUATION_FAILED"
				local message = (type(result) == "table" and result.message) or tostring(result)
				measured[#measured + 1] = {
					slot = slot,
					slot_item = slot_items[slot],
					error = { code = code, message = message, details = (type(result) == "table" and result.details) or nil },
				}
			end
		end
		variants[#variants + 1] = { item_raw = item_raw, slots = measured }
	end

	local restored, restore = tx_finish(ctx)
	return {
		perf = perf_payload_now(t_perf),
		context = STATE.context,
		baseline = tx_baseline_block(ctx),
		true_baseline = { fingerprint = ctx.true_baseline_fp, metrics = ctx.true_baseline_metrics },
		variants = variants,
		restored = restored,
		restore = restore,
	}
end

-- evaluate_candidate in the active weapon set (the logical Weapon 1/2 slots resolve to it).
local function evaluate_candidate_request(params)
	local slot = params.slot
	local item_raw = params.item_raw
	if not slot then error({ code = "SLOT_INVALID", message = "slot is required" }) end
	if not item_raw then error({ code = "ITEM_PARSE_FAILED", message = "item_raw is required" }) end
	if params.context and params.context ~= STATE.context then
		STATE.context = params.context
		apply_context(params.context)
	end

	-- PERF-01: this used to also test fingerprint_components().equipment[slot], which
	-- serialised every slot's raw item text and the whole allocated tree just to
	-- answer one nil question. That test could never fire independently: the
	-- equipment table is built from slot_names(), i.e. exactly the keys of
	-- build.itemsTab.slots, and an empty slot is stored as "" rather than nil. So
	-- equipment[slot] == nil holds if and only if slots[slot] == nil. Same
	-- "slot populated / slot missing" semantics, no serialisation.
	if build.itemsTab.slots[slot] == nil then
		error({ code = "SLOT_INVALID", message = "slot not present in build", details = { slot = slot } })
	end
	local slot_item = slot_item_summary(slot)
	local tx = run_equipment_transaction({ { slot = slot, raw = item_raw } }, params)
	local candidate = tx.candidate
	candidate.equipment = candidate.fingerprint.equipment
	candidate.item_present = normalize_raw(candidate.equipment[slot]) == normalize_raw(item_raw)
	tx.baseline.slot_item = slot_item
	return {
		slot = slot,
		context = STATE.context,
		perf = tx.perf,
		baseline = tx.baseline,
		candidate = candidate,
		restored = tx.restored,
		restore = tx.restore,
	}
end

-- Analyze Build weapon analysis: evaluate_candidate with an explicit `weapon_set` that is not the active one. Same
-- bridge-owned transaction as the effect reads (`in_weapon_set`): settle into the requested set (the
-- logical Weapon 1/2 slots then resolve to it and PoB re-pins the main skill to a group of that set), run the plain
-- transaction there (its own baseline, candidate and restore inside the set), switch back and verify that skills,
-- equipment and metrics equal the state before the request. A set PoB will not activate is UNAVAILABLE, never zero.
local function evaluate_candidate_in_weapon_set(params, target_set)
	local frames = { context_settle = 0, restore_settle = 0 }
	local run = in_weapon_set(target_set, frames, function() return evaluate_candidate_request(params) end)
	if not run.activated then
		return {
			status = "UNAVAILABLE", reason = "NOT_VALID_IN_CONTEXT", slot = params.slot,
			requested_weapon_set = target_set, actual_weapon_set = run.actual_weapon_set, frames = frames,
			restore = run.restore,
		}
	end
	local result = run.result
	result.weapon_context = run.context
	result.requested_weapon_set = target_set
	result.frames = frames
	return result
end

-- `params.alloc_mode` (0 = shared points, 1/2/3 = that weapon set's points): allocate the path as PoB does with that
-- allocation mode selected, so a weapon-set node only counts when PoB calculates in that set. Restored with the tree.
local function evaluate_tree_path(params)
	local spec = build.spec
	local target_id = tonumber(params.target_id or (params.node_ids and params.node_ids[#params.node_ids]))
	local provided = params.node_ids
	local status = "VALID"
	local path_ids = {}
	local original_alloc_mode = spec.allocMode or 0
	local alloc_mode = tonumber(params.alloc_mode) or original_alloc_mode
	if alloc_mode ~= 0 and alloc_mode ~= 1 and alloc_mode ~= 2 and alloc_mode ~= 3 then
		error({ code = "CALC_FAILED", message = "alloc_mode must be 0, 1, 2 or 3", details = { alloc_mode = params.alloc_mode } })
	end
	local undo = spec:CreateUndoState()
	-- Tree nodes can grant skills ("Tree:<node>" groups) just like items do.
	local skill_snapshot = snapshot_skill_state()
	local baseline_fp = M.fingerprint_components()
	local baseline_metrics = collect_metrics()
	local mutated = false
	local candidate_metrics = nil
	local candidate_fp = nil

	local function restore()
		spec.allocMode = original_alloc_mode
		spec:RestoreUndoState(undo)
		restore_skill_state(skill_snapshot)
		recalc()
	end

	local function fail_restore(err)
		STATE.healthy = false
		error({
			code = "RESTORE_FAILED",
			message = error_text(err or "tree restore failed"),
			details = { target_id = target_id },
		})
	end

	local ok, err = pcall(function()
		if not target_id then
			status = "INVALID_NODE"
			return
		end
		local target = spec.nodes[target_id]
		if not target then
			status = "INVALID_NODE"
			return
		end
		local _product, support = classify_node(target)
		if support == "UNSUPPORTED_SPECIAL_NODE" then
			status = "UNSUPPORTED_SPECIAL_NODE"
			path_ids = { target_id }
			return
		end
		if target.alloc then
			status = "ALREADY_ALLOCATED"
			path_ids = {}
			return
		end
		local path_nodes
		if provided and #provided > 0 then
			local converted = ids_to_nodes(provided)
			if not converted then
				status = "INVALID_NODE"
				return
			end
			path_nodes = converted
		else
			path_nodes = spec:GetAllocationPath(target, alloc_mode) or (alloc_mode == 0 and target.path or nil)
		end
		if not path_nodes or #path_nodes == 0 then
			status = "UNREACHABLE"
			return
		end
		for _, n in ipairs(path_nodes) do
			if not n.alloc then
				path_ids[#path_ids + 1] = n.id
			end
		end
		if #path_ids == 0 then
			status = "ALREADY_ALLOCATED"
			return
		end
		if not target.path then
			target.path = path_nodes
		end
		mutated = true
		spec.allocMode = alloc_mode
		spec:AllocNode(target, path_nodes)
		spec.allocMode = original_alloc_mode
		recalc()
		candidate_metrics = collect_metrics()
		candidate_fp = M.fingerprint_components()
	end)

	if not ok then
		local restored, restore_err = pcall(restore)
		if not restored then
			fail_restore(restore_err)
		end
		local restored_metrics = collect_metrics()
		local metric_ok = metrics_equal(restored_metrics, baseline_metrics)
		if not metric_ok then
			STATE.healthy = false
			error({
				code = "RESTORE_FAILED",
				message = "restored metrics do not match baseline after tree error",
				details = { target_id = target_id },
			})
		end
		if type(err) == "table" and err.code then
			error(err)
		end
		error({ code = "CALC_FAILED", message = tostring(err), details = { target_id = target_id } })
	end

	local restored, restore_err = pcall(restore)
	if not restored then
		fail_restore(restore_err)
	end
	local restored_metrics = collect_metrics()
	local restored_fp = M.fingerprint_components()
	local eq_ok = equipment_equal(restored_fp.equipment, baseline_fp.equipment)
	local metric_ok, bad_key, restored_value, baseline_value = metrics_equal(restored_metrics, baseline_metrics)
	local tree_ok = true
	local bnodes = baseline_fp.tree_nodes or {}
	local rnodes = restored_fp.tree_nodes or {}
	if #bnodes ~= #rnodes then
		tree_ok = false
	else
		for i = 1, #bnodes do
			if bnodes[i] ~= rnodes[i] then
				tree_ok = false
				break
			end
		end
	end
	local restore_ok = eq_ok and metric_ok and tree_ok
	if not restore_ok then
		STATE.healthy = false
		error({
			code = "RESTORE_FAILED",
			message = "restored tree state does not match baseline",
			details = {
				equipment_match = eq_ok,
				metric_match = metric_ok,
				tree_match = tree_ok,
				bad_metric = bad_key,
				baseline_value = baseline_value,
				restored_value = restored_value,
				target_id = target_id,
				mutated = mutated,
			},
		})
	end

	return {
		status = status,
		target_id = target_id,
		path = path_ids,
		cost = #path_ids,
		context = STATE.context,
		baseline = {
			fingerprint = baseline_fp,
			metrics = baseline_metrics,
			equipment = baseline_fp.equipment,
		},
		candidate = {
			fingerprint = candidate_fp or baseline_fp,
			metrics = candidate_metrics or baseline_metrics,
			equipment = (candidate_fp and candidate_fp.equipment) or baseline_fp.equipment,
		},
		restored = {
			fingerprint = restored_fp,
			metrics = restored_metrics,
			equipment = restored_fp.equipment,
			restore_ok = restore_ok,
		},
	}
end

-- UF-00: Upgrade Finder lives in its own file next to this one and is loaded on
-- first use, so a fault in it can never stop the bridge or Item Check.
local BRIDGE_DIR = (debug.getinfo(1, "S").source or ""):gsub("^@", ""):gsub("\\", "/"):match("^(.*)/[^/]*$")
local upgrade_finder_module = nil

local function upgrade_finder()
	if upgrade_finder_module then return upgrade_finder_module end
	local loaded, mod = pcall(dofile, (BRIDGE_DIR or ".") .. "/upgrade_finder.lua")
	if not loaded or type(mod) ~= "table" or type(mod.trade_weights) ~= "function" then
		error({
			code = "TRADE_WEIGHTS_UNAVAILABLE",
			message = "upgrade_finder.lua could not be loaded: " .. tostring(mod),
			details = { reason = "MODULE_LOAD_FAILED" },
		})
	end
	upgrade_finder_module = mod
	return mod
end

-- Requests that work while the last calculation failed: they list sets, or activate one and recalculate themselves
-- (the way out of a loadout PoB cannot calculate).
local WORKS_ON_STALE_OUTPUT = {
	set_context = true, set_active_loadout = true, set_active_item_set = true, set_active_tree_set = true,
	list_loadouts = true, list_item_sets = true, list_tree_sets = true,
}

-- A failed calculation outside a transaction leaves the new state with the previous state's output. Calculate it
-- before anything reads it; if PoB still cannot, the request fails too.
local function refresh_stale_output(method)
	if not STATE.output_stale or WORKS_ON_STALE_OUTPUT[method] then
		return
	end
	recalc()
	settle_main_effect()
	STATE.active_loadout = active_loadout_name()
	STATE.active_item_set_id = build.itemsTab.activeItemSetId
end

-- Parses a build and calculates it in `context_name`. A build PoB cannot calculate counts as not loaded: every later
-- request needs its output.
local function load_xml(xml, path, context_name)
	guard_frame(loadBuildFromXML, xml, path)
	run_frame()
	STATE.context = context_name
	snapshot_build_config()
	apply_context(context_name)
	recalc()
	settle_main_effect()
end

function M.dispatch(req)
	local method = req.method
	local params = req.params or {}
	-- TOOLTIP-PERF: every request starts with timing off, so a transaction that
	-- errors out cannot leave it collecting frames for unrelated later calls.
	PERF.on = false

	-- PERF-02: settle a deferred restore before anything else can read or mutate the
	-- build. This is the guarantee that no request ever starts from an unverified
	-- candidate state, and it is held here -- by the component that owns the state --
	-- rather than by any caller. finalize_transaction settles it itself; shutdown does
	-- not care.
	--
	-- load_build does not run the deferred restore: the build is about to be replaced, so
	-- recalculating and verifying a state we are throwing away is wasted work and the
	-- riskiest thing we could do to an already-suspect build. It does put the baseline
	-- items and skill groups back, which is frame-free and cannot fail a verification,
	-- so PoB never re-parses a build that is still holding a candidate item. Clearing
	-- STATE.revision additionally forces the full re-parse, so load_build can never take
	-- its reuse path and hand back a dirty build. Together this is what makes load_build
	-- a reliable recovery path.
	if STATE.pending and method ~= "finalize_transaction" and method ~= "shutdown" then
		local ctx = STATE.pending
		STATE.pending = nil
		if method == "load_build" then
			pcall(tx_revert_final, ctx)
			STATE.revision = nil
		else
			tx_finish(ctx)
		end
	end

	if method == "ping" then
		return { pong = true, healthy = STATE.healthy, loaded = STATE.loaded }
	end

	if method == "describe_gem_effects" then
		return { gems = describe_gem_effects() }
	end

	if method == "engine_info" then
		return {
			loaded = STATE.loaded,
			healthy = STATE.healthy,
			build_path = STATE.build_path,
			context = STATE.context,
			slots = STATE.loaded and slot_names() or {},
		}
	end

	if method == "shutdown" then
		return { shutting_down = true }
	end

	-- PERF-02: complete a deferred restore. Returns IDLE when the dispatch drain above
	-- already finished it, so the caller can always ask without tracking who got there
	-- first. Placed before the loaded/healthy guards: it finishes work already begun.
	if method == "finalize_transaction" then
		local ctx = STATE.pending
		if not ctx then
			return { status = "IDLE" }
		end
		STATE.pending = nil
		local restored, restore = tx_finish(ctx)
		return {
			status = "OK",
			true_baseline = { fingerprint = ctx.true_baseline_fp, metrics = ctx.true_baseline_metrics },
			restored = restored,
			restore = restore,
		}
	end

	if method == "unload_build" then
		STATE.pending = nil
		STATE.weapon_set_view = nil
		STATE.loaded = false
		STATE.build_path = nil
		STATE.revision = nil
		STATE.healthy = true
		return { unloaded = true }
	end

	if method == "load_build" then
		local path = params.path
		if not path then
			error({ code = "BUILD_NOT_FOUND", message = "path is required" })
		end
		local requested_context = params.context or STATE.context
		local requested_revision = params.revision
		-- Reuse the parsed build only for the same file AND the same bytes. A path match
		-- alone used to return the pre-save build forever (stale equipment after a PoB save).
		-- Never reuse a build whose restore failed: recovery must re-parse the bytes.
		-- Nor one whose last calculation failed: its output is still the previous state's.
		if STATE.loaded and STATE.healthy and not STATE.output_stale and STATE.build_path == path
			and requested_revision ~= nil and STATE.revision == requested_revision then
			if requested_context ~= STATE.context then
				STATE.context = requested_context
				apply_context(STATE.context)
				recalc()
			end
			STATE.active_loadout = active_loadout_name()
			STATE.active_item_set_id = build.itemsTab.activeItemSetId
			return {
				build = build_info(),
				fingerprint = M.fingerprint_components(),
				metrics = collect_metrics(),
				equipment = M.get_equipment(),
				reloaded = false,
				revision = STATE.revision,
			}
		end
		-- xml_path: a snapshot of the exact bytes the caller hashed (see build_source.py).
		local xml = read_file(params.xml_path or path)
		local ok, err = pcall(load_xml, xml, path, requested_context)
		if not ok then
			-- The previous build may be half-replaced: never reuse it. The caller reloads
			-- its last known-good bytes explicitly.
			STATE.loaded = false
			STATE.healthy = false
			STATE.build_path = nil
			STATE.revision = nil
			error({ code = "BUILD_PARSE_FAILED", message = error_text(err), details = { path = path } })
		end
		STATE.loaded = true
		STATE.healthy = true
		STATE.weapon_set_view = nil
		STATE.build_path = path
		STATE.revision = requested_revision
		STATE.active_loadout = active_loadout_name()
		STATE.active_item_set_id = build.itemsTab.activeItemSetId
		return {
			build = build_info(),
			fingerprint = M.fingerprint_components(),
			metrics = collect_metrics(),
			equipment = M.get_equipment(),
			reloaded = true,
			revision = STATE.revision,
		}
	end

	if not STATE.loaded then
		error({ code = "NO_BUILD_LOADED", message = "load_build must be called first" })
	end
	if not STATE.healthy then
		error({ code = "WORKER_UNHEALTHY", message = "worker session is unhealthy; reload build" })
	end
	refresh_stale_output(method)

	-- UF-00: read-only. Any pending PERF-02 restore was settled at the top of dispatch.
	if method == "trade_weights" then
		return upgrade_finder().trade_weights(params, {
			fingerprint = M.fingerprint_components,
			active_weapon_slot = active_weapon_slot,
			json = json,
			mark_unhealthy = function() STATE.healthy = false end,
		})
	end

	if method == "set_context" then
		local ctx = params.context or "MAP"
		if not CONTEXTS[ctx] and ctx ~= BUILD_CONTEXT then
			error({ code = "CALC_FAILED", message = "unknown context: " .. tostring(ctx) })
		end
		STATE.context = ctx
		apply_context(ctx)
		recalc()
		return { context = ctx, metrics = collect_metrics() }
	end

	if method == "get_build_info" then
		return { build = build_info(), fingerprint = M.fingerprint_components(), metrics = collect_metrics() }
	end

	if method == "list_loadouts" then
		return list_loadouts()
	end

	if method == "list_item_sets" then
		return list_item_sets()
	end

	if method == "set_active_loadout" then
		return set_active_loadout(params.name, params.force)
	end

	if method == "set_active_item_set" then
		return set_active_item_set(params.item_set_id, params.force)
	end

	if method == "list_tree_sets" then
		return list_tree_sets()
	end

	if method == "set_active_tree_set" then
		return set_active_tree_set(params.tree_set_id)
	end

	if method == "get_equipment" then
		return { equipment = M.get_equipment(), slots = slot_names() }
	end

	if method == "list_calculable_effects" then
		-- Targeted fix: an explicit `weapon_set` (1/2) enumerates under a
		-- transient bridge-owned context switch with full restore
		-- verification. Absent: today's behavior, zero extra frames.
		local target = check_weapon_set_param(params.weapon_set)
		if target ~= nil then
			return list_effects_in_weapon_context(params.indices, params.max_effects, target, {
				force_cache_miss = params.force_cache_miss and true or nil,
				malformed_cache = params.malformed_cache and true or nil,
			})
		end
		return effect_catalog(params.indices, params.max_effects, {
			force_cache_miss = params.force_cache_miss and true or nil,
			malformed_cache = params.malformed_cache and true or nil,
		})
	end

	if method == "read_effect_metrics" then
		-- Slice 3: an explicit `weapon_set` (1/2) routes through the
		-- bridge-owned context transaction. Absent: today's behavior, zero
		-- extra frames, ordinary Item Check untouched.
		local target = check_weapon_set_param(params.weapon_set)
		if target ~= nil then
			return read_effect_in_weapon_context(params.reference, target, {
				force_cache_miss = params.force_cache_miss and true or nil,
				malformed_cache = params.malformed_cache and true or nil,
				malformed_fallback = params.malformed_fallback and true or nil,
			})
		end
		return read_effect_metrics(params.reference, {
			force_cache_miss = params.force_cache_miss and true or nil,
			malformed_cache = params.malformed_cache and true or nil,
			malformed_fallback = params.malformed_fallback and true or nil,
		})
	end

	if method == "evaluate_effect_candidate" then
		return evaluate_effect_candidate_in_context(params)
	end

	if method == "weapon_set_view" then
		return M.weapon_set_view(params)
	end

	if method == "get_weapon_set_context" then
		local ctx = weapon_set_context()
		local equipment = {}
		for _, slot_name in ipairs(physical_weapon_slot_names()) do
			equipment[slot_name] = slot_item_raw_physical(slot_name) or ""
		end
		ctx.physical_weapons = equipment
		-- Analyze Build weapon analysis: what each physical weapon slot holds (no active-set redirect), so the
		-- caller can measure every weapon set's items by their own base.
		local items = {}
		for _, slot_name in ipairs(physical_weapon_slot_names()) do
			local slot = build.itemsTab.slots[slot_name]
			local item = slot and slot.selItemId and build.itemsTab.items[slot.selItemId]
			if item then
				items[slot_name] = {
					slot = slot_name, equipped = true, name = item.name, base_name = item.baseName,
					rarity = item.rarity, type = item.type, raw = item.raw,
				}
			end
		end
		ctx.physical_weapon_items = items
		ctx.fingerprint = M.fingerprint_components()
		return ctx
	end

	if method == "get_skill_report" then
		-- Test-only fault injection (PERF-09 identity-gate / fallback tests; every
		-- production caller omits these params, see cached_group_report's doc comment).
		-- PERF tracking mirrors run_equipment_transaction/run_item_slot_evaluation: opt-in
		-- under params.perf, inert (and costing nothing beyond skill_report's own
		-- always-on cache_stats) otherwise.
		PERF.on = params.perf and true or false
		if PERF.on then perf_begin() end
		local t_perf = perf_now()
		local report = skill_report(params.indices, false, skill_report_opts_from_params(params))
		report.perf = perf_payload_now(t_perf)
		return report
	end

	-- PERF-06 regression tooling (diagnostic; not on any product path): pins the exact
	-- field-inclusion contract between compare_semantic and compare_semantic_structural
	-- as a pure-function test -- given two semantic-state-shaped tables, what does each
	-- comparator say? This is how the tests prove the structural check tolerates a
	-- damage_owner/output_table/calculation_mode/stage_count-only difference (the PERF-05
	-- "bounded gap") while the full comparator still catches it, without needing to
	-- reproduce real PoB calc staleness to exercise that specific contract.
	if method == "debug_compare_semantic" then
		return {
			structural = compare_semantic_structural(params.a, params.b),
			full = compare_semantic(params.a, params.b),
		}
	end
	if method == "get_composition_audit" then
		return composition_audit()
	end

	if method == "get_metrics" then
		if params.context and params.context ~= STATE.context then
			STATE.context = params.context
			apply_context(params.context)
			recalc()
		end
		return { context = STATE.context, raw = collect_metrics(), fingerprint = M.fingerprint_components() }
	end

	if method == "apply_live_equipment" then
		-- Persistent (not a transaction), but the main skill must still follow its
		-- identity when PoB re-appends item-granted groups.
		local main_identity = main_skill_identity()
		local equipment = params.equipment or {}
		for _, entry in ipairs(equipment) do
			local slot = entry.slot
			local raw = entry.item_raw
			if slot and raw and raw ~= "" then
				set_item(slot, raw)
			end
		end
		recalc()
		pin_main_skill(main_identity)
		return {
			applied = true,
			equipment = M.get_equipment(),
			fingerprint = M.fingerprint_components(),
			metrics = collect_metrics(),
		}
	end

	if method == "parse_item" then
		local item_raw = params.item_raw
		if not item_raw then
			error({ code = "ITEM_PARSE_FAILED", message = "item_raw is required" })
		end
		local item = parse_item_object(item_raw)
		local summary = item_summary(item)
		local slot_resolution = STATE.loaded and resolve_compatible_slots_for_item(item) or nil
		return {
			parse_ok = true,
			identity = {
				name = summary.name,
				base_name = summary.base_name,
				rarity = summary.rarity,
				type = summary.type,
				sub_type = summary.sub_type,
			},
			category = summary.type,
			display_name = summary.name ~= "?" and summary.name or summary.base_name,
			valid_slot_families = { summary.primary_slot },
			primary_slot = summary.primary_slot,
			item = summary,
			compatible_slots = slot_resolution and slot_resolution.compatible_slots or {},
			weapon_layout = slot_resolution and slot_resolution.weapon_layout or nil,
			weapon_layout_reason = slot_resolution and slot_resolution.weapon_layout_reason or nil,
			allocated_jewel_socket_count = slot_resolution and slot_resolution.allocated_jewel_socket_count or nil,
			excluded_connectivity_risky_socket_count = slot_resolution and slot_resolution.excluded_connectivity_risky_socket_count or nil,
		}
	end

	if method == "resolve_compatible_slots" then
		local item_raw = params.item_raw
		if not item_raw then
			error({ code = "ITEM_PARSE_FAILED", message = "item_raw is required" })
		end
		local item = parse_item_object(item_raw)
		local resolution = resolve_compatible_slots_for_item(item, params.weapon_set)
		return {
			item = item_summary(item),
			compatible_slots = resolution.compatible_slots,
			weapon_layout = resolution.weapon_layout,
			weapon_layout_reason = resolution.weapon_layout_reason,
			weapon_set = resolution.weapon_set,
			allocated_jewel_socket_count = resolution.allocated_jewel_socket_count,
			excluded_connectivity_risky_socket_count = resolution.excluded_connectivity_risky_socket_count,
		}
	end

	if method == "evaluate_gear_plan" then
		local replacements = params.replacements or {}
		if params.context and params.context ~= STATE.context then
			STATE.context = params.context
			apply_context(params.context)
		end

		local changes = {}
		for _, entry in ipairs(replacements) do
			if entry.slot and entry.item_raw and entry.item_raw ~= "" then
				changes[#changes + 1] = { slot = entry.slot, raw = entry.item_raw }
			end
		end
		local tx = run_equipment_transaction(changes, params)
		local final = tx.candidate
		final.equipment = final.fingerprint.equipment
		return {
			context = STATE.context,
			baseline = tx.baseline,
			final = final,
			restored = tx.restored,
			restore = tx.restore,
		}
	end

	if method == "evaluate_item_slots" then
		if params.context and params.context ~= STATE.context then
			STATE.context = params.context
			apply_context(params.context)
		end
		if not params.item_raw then error({ code = "ITEM_PARSE_FAILED", message = "item_raw is required" }) end
		return run_item_slot_evaluation(params.slots, params.item_raw, params)
	end

	if method == "evaluate_item_variants" then
		if params.context and params.context ~= STATE.context then
			STATE.context = params.context
			apply_context(params.context)
		end
		return run_item_variant_evaluation(params.slots, params.item_raws, params)
	end

	if method == "evaluate_candidate" then
		-- Optional `weapon_set` (1, 2 or 3): measure in that set without leaving the build switched. Absent or the
		-- active set: today's behaviour, no extra frames.
		local target = check_weapon_set_param(params.weapon_set)
		if target ~= nil and target ~= weapon_set_number() then
			return evaluate_candidate_in_weapon_set(params, target)
		end
		return evaluate_candidate_request(params)
	end

	if method == "evaluate_slot_cleared" then
		local slot = params.slot
		if not slot then error({ code = "SLOT_INVALID", message = "slot is required" }) end
		if params.context and params.context ~= STATE.context then
			STATE.context = params.context
			apply_context(params.context)
		end

		if build.itemsTab.slots[slot] == nil or M.fingerprint_components().equipment[slot] == nil then
			error({ code = "SLOT_INVALID", message = "slot not present in build", details = { slot = slot } })
		end
		local slot_item = slot_item_summary(slot)
		local tx = run_equipment_transaction({ { slot = slot, raw = nil } }, params)
		local cleared = tx.candidate
		cleared.equipment = cleared.fingerprint.equipment
		tx.baseline.slot_item = slot_item
		return {
			slot = slot,
			context = STATE.context,
			baseline = tx.baseline,
			cleared = cleared,
			restored = tx.restored,
			restore = tx.restore,
		}
	end

	if method == "get_tree_snapshot" then
		return collect_tree_snapshot()
	end

	-- PoB's own data for an item-base transform (Way of the Stonefist: the game's
	-- `HandWraps<SourceModId>` mods). Read-only; the transformation itself happens
	-- on the Python side and the transformed item is then calculated by PoB.
	if method == "get_item_transform_mods" then
		local prefix = tostring(params.prefix or "HandWraps")
		local tables = { "Item", "Desecrated", "Exclusive" }
		local function mod_lines(mod)
			local lines = {}
			for index, line in ipairs(mod) do
				lines[index] = line
			end
			return lines
		end
		-- Game data ids sometimes carry trailing underscores that the transformed id does
		-- not (e.g. EnergyShieldRechargeRate5______ -> HandWrapsEnergyShieldRechargeRate5):
		-- a source is the same id, or the same id with the fewest trailing underscores.
		local by_stripped = {}
		for _, table_name in ipairs(tables) do
			for id in pairs(data.itemMods[table_name] or {}) do
				local stripped = id:gsub("_+$", "")
				if stripped ~= id then
					local entry = by_stripped[stripped]
					if not entry or #id < #entry.id then
						by_stripped[stripped] = { id = id, table_name = table_name }
					end
				end
			end
		end
		local out = {}
		-- Targets of ordinary modifiers live in the Item table; those of unique
		-- modifiers (HandWrapsUnique...) in the Exclusive table.
		for _, target_table in ipairs({ "Item", "Exclusive" }) do
		for target_id, target in pairs(data.itemMods[target_table] or {}) do
			if target_id:sub(1, #prefix) == prefix then
				local source_id = target_id:sub(#prefix + 1)
				local found, found_table
				for _, table_name in ipairs(tables) do
					local mods = data.itemMods[table_name] or {}
					found = mods[source_id]
					if found then found_table = table_name break end
				end
				if not found and source_id:gsub("_+$", "") == source_id then
					local entry = by_stripped[source_id]
					if entry then
						source_id = entry.id
						found_table = entry.table_name
						found = data.itemMods[found_table][source_id]
					end
				end
				out[#out + 1] = {
					target_id = target_id,
					target_table = target_table,
					target_lines = mod_lines(target),
					target_type = target.type or "",
					source_id = found and source_id or nil,
					source_table = found_table,
					source_lines = found and mod_lines(found) or nil,
					source_type = found and (found.type or "") or nil,
					source_group = found and found.group or nil,
					source_level = found and found.level or nil,
					target_group = target.group,
					affix = target.affix or "",
					source_affix = found and (found.affix or "") or nil,
				}
			end
		end
		end
		table.sort(out, function(a, b) return a.target_id < b.target_id end)
		return { prefix = prefix, mods = out }
	end

	if method == "get_base_implicits" then
		local base = item_base_by_name(tostring(params.base_name or ""))
		if not base then
			error({ code = "ITEM_UNSUPPORTED", message = "unknown base type", details = { base_name = params.base_name } })
		end
		local lines = {}
		for line in ((base.implicit or "") .. "\n"):gmatch("(.-)\n") do
			if line ~= "" then lines[#lines + 1] = line end
		end
		return { base_name = params.base_name, lines = lines }
	end

	-- PoB's own lines of item modifiers, by id (``ids``) or id prefix (``prefix``),
	-- from the Exclusive (unique) and Item tables.
	if method == "get_mod_lines" then
		local wanted = {}
		for _, id in ipairs(params.ids or {}) do wanted[tostring(id)] = true end
		local prefix = params.prefix and tostring(params.prefix) or nil
		local out = {}
		for _, table_name in ipairs({ "Exclusive", "Item" }) do
			for id, mod in pairs(data.itemMods[table_name] or {}) do
				if not out[id] and (wanted[id] or (prefix and id:sub(1, #prefix) == prefix)) then
					local lines = {}
					for i, line in ipairs(mod) do lines[i] = line end
					out[id] = { lines = lines, table = table_name, group = mod.group or "" }
				end
			end
		end
		return { mods = out }
	end

	-- PoB's own parse of an item, by modifier category, for the transform adapter.
	if method == "describe_item" then
		local item = parse_item_object(params.item_raw)
		local function lines(list)
			local rows = {}
			for index, modLine in ipairs(list or {}) do
				rows[index] = {
					line = modLine.line,
					fractured = modLine.fractured and true or false,
					desecrated = modLine.desecrated and true or false,
					crafted = modLine.crafted and true or false,
					mutated = modLine.mutated and true or false,
					custom = modLine.custom and true or false,
				}
			end
			return rows
		end
		return {
			name = item.title,
			base_name = item.baseName,
			type = item.type,
			rarity = item.rarity,
			runic = item.runicItem and true or false,
			corrupted = item.corrupted and true or false,
			rune = lines(item.runeModLines),
			enchant = lines(item.enchantModLines),
			implicit = lines(item.implicitModLines),
			explicit = lines(item.explicitModLines),
		}
	end

	-- Re-emit an item in PoB's raw format with a replaced base type, implicit and
	-- explicit lines (rune/enchant lines, name, quality, sockets, corruption kept).
	-- The caller decides every line; PoB then parses and calculates the result.
	if method == "rebuild_item" then
		local item = parse_item_object(params.item_raw)
		local base_name = tostring(params.base_name or "")
		local base = item_base_by_name(base_name)
		if not base then
			error({ code = "ITEM_UNSUPPORTED", message = "unknown base type", details = { base_name = base_name } })
		end
		local function lines(rows)
			local out = {}
			for index, row in ipairs(rows or {}) do
				out[index] = {
					line = tostring(row.line),
					fractured = row.fractured or nil,
					desecrated = row.desecrated or nil,
					crafted = row.crafted or nil,
				}
			end
			return out
		end
		item.baseName = base_name
		item.base = base
		item.armourData = nil
		item.implicitModLines = lines(params.implicit)
		item.explicitModLines = lines(params.explicit)
		local raw = item:BuildRaw()
		local check = parse_item_object(raw)
		return { item_raw = raw, base_name = check.baseName, type = check.type }
	end

	if method == "evaluate_tree_path" then
		return evaluate_tree_path(params)
	end

	error({ code = "CALC_FAILED", message = "unknown method: " .. tostring(method) })
end

function M.get_equipment()
	local equipment = {}
	for _, slot_name in ipairs(slot_names()) do
		equipment[#equipment + 1] = slot_item_summary(slot_name)
	end
	return equipment
end

-- One request line in, one response line out. Nothing may raise past this function: an uncaught error makes the host
-- close the Lua state. `id` is null when the request could not be read.
function M.handle_json(json_text)
	local id = json.null
	local ok, result = xpcall(function()
		local req, _, decode_err = json.decode(json_text)
		if type(req) ~= "table" then
			error({
				code = "CALC_FAILED",
				message = "malformed request: " .. tostring(decode_err or "not a JSON object"),
				details = { reason = "MALFORMED_REQUEST" },
			})
		end
		id = req.id
		return json.encode({ id = id, ok = true, result = M.dispatch(req) })
	end, function(err)
		if type(err) == "table" and err.code then return err end
		return { code = "CALC_FAILED", message = error_text(err) }
	end)
	if ok then
		return result
	end
	local encoded, response = pcall(json.encode, { id = id, ok = false, error = result })
	if encoded then
		return response
	end
	-- The details were what could not be encoded.
	return json.encode({ id = id, ok = false, error = { code = tostring(result.code), message = error_text(result) } })
end

return M
