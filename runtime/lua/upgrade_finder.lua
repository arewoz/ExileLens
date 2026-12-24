-- UF-00: Upgrade Finder trade weights.
--
-- One read-only verb for bridge.lua, `trade_weights`. It drives Path of Building's
-- own TradeQueryGenerator (the weighted search behind PoB's "Trader" window)
-- headless and returns, for one equipped slot:
--
--   * the ranked trade mods with PoB's measured weight for each,
--   * the weighted-sum trade query PoB itself would send (data only, never sent),
--   * the measured outputs per tested mod (axes), so the UI can say why a mod ranks.
--
-- Rules this module keeps:
--
--   * No network. The generator is constructed exactly as PoB's TradeQuery does,
--     but only when PoB ships Data/QueryMods.lua. Without that file the generator's
--     InitMods() would download /api/trade2/data/stats and write files into the
--     PoB folder, so we refuse with TRADE_WEIGHTS_UNAVAILABLE instead.
--     The generator's request callback is replaced before the query starts, so the
--     query JSON is captured here and never handed to a requester.
--   * The loaded build is not mutated. The generator only calls
--     calcsTab:GetMiscCalculator() with a {repSlotName, repItem} override, which
--     builds a fresh calc env per call. We still snapshot the build fingerprint,
--     the main outputs, the item count and the popup stack before and after, and a
--     difference fails closed: RESTORE_FAILED and the worker is marked unhealthy,
--     the same contract as every other bridge verb.
--   * PoB is not modified. Instance overrides (GenerateModWeights, the
--     alreadyWeightedMods metatable, the coroutine) are removed before returning.
--
-- Loaded lazily by bridge.lua, so a fault here can never stop Item Check.

local M = {}

-- Outputs captured for every calc the generator runs. They are measured axes,
-- reported side by side and never summed into one score here.
local AXIS_FIELDS = {
	"FullDPS", "CombinedDPS", "TotalDPS", "TotalDot", "FullDotDPS", "AverageDamage", "Speed",
	"PoisonDPS", "IgniteDPS", "BleedDPS", "WithImpaleDPS",
	"TotalEHP", "SecondMinimalMaximumHitTaken",
	"PhysicalMaximumHitTaken", "FireMaximumHitTaken", "ColdMaximumHitTaken",
	"LightningMaximumHitTaken", "ChaosMaximumHitTaken",
	"Life", "EnergyShield", "Mana", "Spirit", "SpiritUnreserved", "ManaUnreserved",
	"Str", "Dex", "Int", "ReqStr", "ReqDex", "ReqInt",
	"FireResist", "ColdResist", "LightningResist", "ChaosResist",
	"MissingFireResist", "MissingColdResist", "MissingLightningResist", "MissingChaosResist",
	"Armour", "Evasion", "BlockChance", "EffectiveMovementSpeedMod",
	"ManaRegenRecovery", "LifeRegenRecovery", "EnergyShieldRegenRecovery",
}
local MINION_FIELDS = { "CombinedDPS", "FullDPS", "TotalDPS", "TotalDot", "AverageDamage", "Life" }

-- Methods and fields of PoB's TradeQueryGenerator this module relies on. A PoB
-- update that renames any of them is reported as GENERATOR_INCOMPATIBLE rather
-- than surfacing as a Lua error deep inside the query.
local GENERATOR_METHODS = { "StartQuery", "FinishQuery", "GenerateModWeights" }

local QUERYMODS_PATH = "Data/QueryMods.lua"

local function finite(v)
	return type(v) == "number" and v == v and v ~= math.huge and v ~= -math.huge
end

local function axis_snapshot(output)
	if type(output) ~= "table" then return nil end
	local out = {}
	for _, field in ipairs(AXIS_FIELDS) do
		if finite(output[field]) then out[field] = output[field] end
	end
	if type(output.Minion) == "table" then
		for _, field in ipairs(MINION_FIELDS) do
			if finite(output.Minion[field]) then out["Minion" .. field] = output.Minion[field] end
		end
	end
	return out
end

local function deep_diff(a, b, path, diffs)
	if type(a) ~= type(b) then
		diffs[#diffs + 1] = path
		return
	end
	if type(a) ~= "table" then
		if a ~= b then diffs[#diffs + 1] = path end
		return
	end
	for k, v in pairs(a) do
		deep_diff(v, b[k], path .. "." .. tostring(k), diffs)
	end
	for k in pairs(b) do
		if a[k] == nil then diffs[#diffs + 1] = path .. "." .. tostring(k) end
	end
end

local function file_exists(path)
	local f = io.open(path, "r")
	if f then
		f:close()
		return true
	end
	return false
end

local function count_items()
	local n = 0
	for _ in pairs(build.itemsTab.items) do n = n + 1 end
	return n
end

local function popup_count()
	return (main and type(main.popups) == "table") and #main.popups or 0
end

local function unavailable(reason, message)
	error({ code = "TRADE_WEIGHTS_UNAVAILABLE", message = message, details = { reason = reason } })
end

local function failed(reason, message, extra)
	local details = { reason = reason }
	for k, v in pairs(extra or {}) do details[k] = v end
	error({ code = "TRADE_WEIGHTS_FAILED", message = message, details = details })
end

-- PoB slot object for an ExileLens slot name. Weapon slots follow the active
-- weapon set exactly like the bridge's own active_weapon_slot().
local function resolve_slot(slot_name, active_weapon_slot)
	local items_tab = build.itemsTab
	local physical = active_weapon_slot(slot_name)
	local slot = items_tab.slots[physical]
	if not slot then
		local node_id = tonumber(tostring(slot_name):match("^Jewel (%d+)$") or "")
		if node_id and type(items_tab.sockets) == "table" then slot = items_tab.sockets[node_id] end
	end
	if not slot then
		error({ code = "SLOT_INVALID", message = "unknown slot: " .. tostring(slot_name), details = { slot = slot_name } })
	end
	return slot, physical
end

-- A PoB class instance built with its constructor arguments, in either class style:
-- PoB 0.23.1 takes them in new("X", ...); later PoB (type-hint port) refuses arguments to
-- new() and constructs with new("X"):X(...). The old style is tried first; when PoB refuses
-- it, the class is new-style and new("X") alone runs no constructor, so retrying is safe.
local function construct(class_name, ...)
	local ok, object = pcall(new, class_name, ...)
	if ok then
		return object
	end
	local classes = type(common) == "table" and common.classes or {}
	local class = classes[class_name]
	if class and type(rawget(class, class_name)) ~= "function" then
		error(object, 0) -- an old-style class whose own constructor failed
	end
	local fresh = new(class_name)
	if type(fresh[class_name]) ~= "function" then
		error(object, 0)
	end
	return fresh[class_name](fresh, ...)
end

-- The generator is expensive to construct (it loads QueryMods once), so it is
-- cached per itemsTab: a new build load gets a new itemsTab and a new generator.
local CACHE = { gen = nil, items_tab = nil, completed = {} }

local function get_generator()
	local items_tab = build.itemsTab
	if CACHE.gen and CACHE.items_tab == items_tab then
		return CACHE.gen, false
	end
	if not file_exists(QUERYMODS_PATH) then
		unavailable("QUERYMODS_MISSING",
			"PoB's Data/QueryMods.lua is missing; the trade query generator would download trade stats, so it is not started")
	end
	if not items_tab.tradeQuery then
		unavailable("TRADE_QUERY_MISSING", "this PoB version has no trade query on the items tab")
	end
	local constructed, gen = pcall(construct, "TradeQueryGenerator", items_tab.tradeQuery)
	if not constructed or type(gen) ~= "table" then
		unavailable("GENERATOR_INCOMPATIBLE", "PoB's TradeQueryGenerator could not be constructed: " .. tostring(gen))
	end
	if type(gen.modData) ~= "table" then
		unavailable("QUERYMODS_MISSING", "PoB's TradeQueryGenerator has no mod data")
	end
	local class = getmetatable(gen)
	for _, name in ipairs(GENERATOR_METHODS) do
		if type(class) ~= "table" or type(class[name]) ~= "function" then
			unavailable("GENERATOR_INCOMPATIBLE", "PoB's TradeQueryGenerator has no " .. name)
		end
	end
	CACHE.gen, CACHE.items_tab, CACHE.completed = gen, items_tab, {}
	return gen, true
end

-- The item types PoB 0.28.0 introduced, with their trade categories. Its Data/QueryMods.lua lists none of the ordinary
-- modifiers of the four shield classes and few of the quarterstaff ones, so a search found next to nothing for them.
-- (Up to 0.27.0 the types are "Shield" and "Staff", with complete data, and nothing here applies.)
local NEW_TYPE_CATEGORY = {
	["Targe"] = "Targe", ["Tower Shield"] = "TowerShield", ["Crest Shield"] = "CrestShield", ["Buckler"] = "Buckler",
	["Quarterstaff"] = "Quarterstaff",
}

-- PoB's own spawn rule (TradeQueryGenerator canModSpawnForItemCategory): the first weight key the base carries decides.
local function can_spawn(mod, tags)
	for i, key in ipairs(mod.weightKey or {}) do
		if key ~= "default" and tags[key] then return (mod.weightVal[i] or 0) > 0 end
	end
	return false
end

-- Adds the missing modifiers to the generator's data in memory, from PoB's own modifier list and through PoB's own
-- ProcessMod (it reads the trade stats PoB ships, no network). With complete data the ranges stay as they are. The
-- implicits of quarterstaff bases are missing there too and stay out: they come with the base, not with a roll.
local function complete_mod_data(gen, item)
	local category = item and NEW_TYPE_CATEGORY[item.type]
	local tags = item and item.base and item.base.tags
	if not category or type(tags) ~= "table" or CACHE.completed[category] then return end
	if type(gen.ProcessMod) ~= "function" or type(data.itemMods) ~= "table" then return end
	CACHE.completed[category] = true
	local only = { [category] = true }
	for _, source in ipairs({ "Item", "Desecrated", "Bloodmarked", "Corruption" }) do
		for _, mod in pairs(data.itemMods[source] or {}) do
			if type(mod.tradeHashes) == "table" and can_spawn(mod, tags) then gen:ProcessMod(mod, only, only) end
		end
	end
end

local function power_stats()
	if type(data) ~= "table" or type(data.powerStatList) ~= "table" then
		unavailable("GENERATOR_INCOMPATIBLE", "PoB's data.powerStatList is missing")
	end
	local by_stat = {}
	for _, entry in ipairs(data.powerStatList) do
		if entry.stat then by_stat[entry.stat] = entry end
	end
	return by_stat
end

-- Stat weights in PoB Trader's own format. An empty request means PoB Trader's
-- default (TradeQuery.lua: FullDPS 1.0, TotalEHP 0.5).
local function build_stat_weights(requested)
	local by_stat = power_stats()
	local weights = {}
	for _, req in ipairs(requested or {}) do
		local stat_table
		if by_stat[req.stat] then
			stat_table = copyTable(by_stat[req.stat], true)
		elseif type(req.stat) == "string" and req.stat:match("^Minion%u") then
			stat_table = { stat = req.stat, label = req.stat }
		else
			failed("BAD_STAT", "unknown PoB power stat: " .. tostring(req.stat), { stat = tostring(req.stat) })
		end
		local weight = tonumber(req.weight)
		if not finite(weight) then
			failed("BAD_STAT", "stat weight is not a number: " .. tostring(req.weight), { stat = tostring(req.stat) })
		end
		stat_table.weightMult = weight
		weights[#weights + 1] = stat_table
	end
	if #weights == 0 then
		if not by_stat.FullDPS or not by_stat.TotalEHP then
			unavailable("GENERATOR_INCOMPATIBLE", "PoB's default trade stats FullDPS/TotalEHP are missing")
		end
		local full = copyTable(by_stat.FullDPS, true)
		full.weightMult = 1.0
		local ehp = copyTable(by_stat.TotalEHP, true)
		ehp.weightMult = 0.5
		weights = { full, ehp }
	end
	return weights
end

local function trade_text_index(gen)
	local idx = {}
	for group, mods in pairs(gen.modData) do
		if type(mods) == "table" then
			for _, entry in pairs(mods) do
				if type(entry) == "table" and type(entry.tradeMod) == "table" and entry.tradeMod.id then
					local id = entry.tradeMod.id
					if not idx[id] then idx[id] = { text = entry.tradeMod.text, group = group } end
				end
			end
		end
	end
	return idx
end

-- Stat hashes that PoB's item data knows only from a Bloodmarked mod, e.g. Mageblood's "Legacy of Granite" on a belt.
-- The generator tests them like ordinary affixes, but they are always fractured, so the trade site keeps them under
-- `fractured.` ids. Empty on a PoB without Bloodmarked mods.
local function bloodmarked_only_hashes()
	local sources = type(data) == "table" and type(data.itemMods) == "table" and data.itemMods or {}
	local only = {}
	local function each_hash(mods, visit)
		for _, mod in pairs(type(mods) == "table" and mods or {}) do
			for hash in pairs(type(mod) == "table" and type(mod.tradeHashes) == "table" and mod.tradeHashes or {}) do
				visit(tostring(hash))
			end
		end
	end
	each_hash(sources.Bloodmarked, function(hash) only[hash] = true end)
	each_hash(sources.Item, function(hash) only[hash] = nil end)
	each_hash(sources.Desecrated, function(hash) only[hash] = nil end)
	return only
end

-- "bloodmarked" for a trade id such as explicit.stat_264262054|6 whose stat has no other source, else nil.
local function mod_source(bloodmarked, trade_id)
	local hash = tostring(trade_id):match("^explicit%.stat_(%d+)")
	return hash and bloodmarked[hash] and "bloodmarked" or nil
end

local function group_name(gen, mods)
	for k, v in pairs(gen.modData) do
		if v == mods then return k end
	end
	return "custom"
end

-- The roll PoB tested for a trade mod (the same formula as GenerateModWeights).
local function tested_value(gen, group, trade_id, category)
	local mods = gen.modData[group] or gen.modData.Explicit
	for _, entry in pairs(mods or {}) do
		if type(entry) == "table" and entry.tradeMod and entry.tradeMod.id == trade_id and entry[category] then
			local range = entry[category]
			return math.ceil((range.max - range.min) * (main.defaultItemAffixQuality or 0.5) + range.min)
		end
	end
	return nil
end

-- The item's explicit lines as the player sees them (rolls applied, no colour codes), for the search minimum:
-- the trade site's Sum adds weight x roll over an item's mods. `tag` names the mods the trade site keeps under
-- their own stat ids (fractured, desecrated, crafted), which an `explicit.` weight never matches.
local function explicit_mod_lines(item)
	local rows = {}
	for _, mod_line in ipairs(item.explicitModLines or {}) do
		if type(item.CheckModLineVariant) ~= "function" or item:CheckModLineVariant(mod_line) then
			local formatted, line = pcall(itemLib.formatModLine, mod_line, false, true)
			if not formatted then line = mod_line.line end
			if type(line) == "string" and not mod_line.disabled then
				rows[#rows + 1] = {
					line = line:gsub("%^x%x%x%x%x%x%x", ""):gsub("%^%d", ""),
					tag = mod_line.fractured and "fractured" or mod_line.desecrated and "desecrated"
						or mod_line.crafted and "crafted" or nil,
				}
			end
		end
	end
	return rows
end

local function query_options(params)
	local options = {
		statWeights = build_stat_weights(params.stat_weights),
		includeCorrupted = params.include_corrupted == true,
		includeRunes = params.include_runes == true,
		includeMirrored = params.include_mirrored == true,
		jewelType = params.jewel_type or "Base",
		maxLevel = tonumber(params.max_level),
		requiredMods = nil,
	}
	if type(params.required_mods) == "table" and #params.required_mods > 0 then
		options.requiredMods = {}
		for _, rm in ipairs(params.required_mods) do
			if type(rm) ~= "table" or type(rm.trade_id) ~= "string" then
				failed("BAD_REQUEST", "required_mods entries need a trade_id")
			end
			options.requiredMods[#options.requiredMods + 1] = { tradeId = rm.trade_id, value = tonumber(rm.min) }
		end
	end
	return options
end

local function state_snapshot(fingerprint)
	return {
		fingerprint = fingerprint(),
		main = axis_snapshot(build.calcsTab and build.calcsTab.mainOutput) or {},
		items = count_items(),
		popups = popup_count(),
	}
end

local function compare_state(before, after)
	local fp_diffs, main_diffs = {}, {}
	deep_diff(before.fingerprint, after.fingerprint, "fingerprint", fp_diffs)
	deep_diff(before.main, after.main, "main", main_diffs)
	return {
		ok = #fp_diffs == 0 and #main_diffs == 0 and before.items == after.items and before.popups == after.popups,
		fingerprint_diffs = fp_diffs,
		main_output_diffs = main_diffs,
		item_count_before = before.items,
		item_count_after = after.items,
		popups_before = before.popups,
		popups_after = after.popups,
	}
end

-- Run the generator for one slot. `deps` comes from bridge.lua:
--   fingerprint()            bridge M.fingerprint_components
--   active_weapon_slot(name) bridge active_weapon_slot
--   json                     dkjson
--   mark_unhealthy()         sets the bridge's STATE.healthy = false
function M.trade_weights(params, deps)
	params = params or {}
	local t0 = os.clock()
	if type(params.slot) ~= "string" or params.slot == "" then
		failed("BAD_REQUEST", "trade_weights needs a slot name")
	end
	local slot_name = params.slot
	local slot, physical = resolve_slot(slot_name, deps.active_weapon_slot)

	local before = state_snapshot(deps.fingerprint)
	local gen, constructed = get_generator()
	local options = query_options(params)
	local t_gen = os.clock()

	-- Fresh per-call state on the cached generator (PoB's PriceItem builds a new one).
	gen.lastMaxPrice, gen.lastMaxPriceTypeIndex, gen.lastMaxLevel = nil, nil, nil
	gen.tradeTypeIndex = tonumber(params.trade_type_index) or 2 -- PoB Trader: "available"
	local captured = { query_json = nil, err = nil }
	gen.requesterContext = {}
	gen.requesterCallback = function(_, query_json, err_msg)
		captured.query_json = query_json
		captured.err = err_msg
	end

	local axis_capture = params.axis_capture ~= false
	local calc_calls = 0
	local per_mod = {}
	complete_mod_data(gen, slot.selItemId and build.itemsTab.items[slot.selItemId])
	local text_idx = trade_text_index(gen)
	local bloodmarked = bloodmarked_only_hashes()
	local blank_output, current_item_output, full_weights, equipped_score
	local ok, err = pcall(function()
		gen:StartQuery(slot, options)
		local ctx = gen.calcContext
		if type(ctx) ~= "table" or not ctx.co then
			failed("UNSUPPORTED_SLOT", "PoB Trader has no weighted search for slot " .. tostring(slot_name),
				{ slot = slot_name })
		end
		-- PoB 0.28.0 (TradeHelpers.getTradeCategory) sends a Targe to the foci. Search all shields, as PoB did before.
		if ctx.itemCategory == "Targe" and ctx.itemCategoryQueryStr == "armour.focus" then
			ctx.itemCategoryQueryStr = "armour.shield"
		end
		if type(ctx.calcFunc) ~= "function" or type(ctx.testItem) ~= "table" then
			unavailable("GENERATOR_INCOMPATIBLE", "PoB's trade query context has no calcFunc/testItem")
		end
		blank_output = axis_snapshot(ctx.calcFunc({ repSlotName = slot.slotName, repItem = ctx.testItem }))
		calc_calls = calc_calls + 1

		local last_output
		local real_calc = ctx.calcFunc
		ctx.calcFunc = function(...)
			calc_calls = calc_calls + 1
			local out = real_calc(...)
			last_output = out
			return out
		end
		local current_group = "?"
		gen.GenerateModWeights = function(self, mods)
			current_group = group_name(self, mods)
			return getmetatable(self).GenerateModWeights(self, mods)
		end
		if axis_capture and type(gen.alreadyWeightedMods) == "table" then
			setmetatable(gen.alreadyWeightedMods, {
				__newindex = function(t, k, v)
					rawset(t, k, v)
					local first = ctx.testItem.explicitModLines and ctx.testItem.explicitModLines[1]
					per_mod[#per_mod + 1] = {
						trade_id = k,
						group = current_group,
						source = mod_source(bloodmarked, k),
						text = (text_idx[k] or {}).text,
						line = first and first.line or nil,
						value = tested_value(gen, current_group, k, ctx.itemCategory),
						axes = axis_snapshot(last_output),
					}
				end,
			})
		end
		while ctx.co and coroutine.status(ctx.co) ~= "dead" do
			local resumed, co_err = coroutine.resume(ctx.co, gen)
			if not resumed then
				if type(co_err) == "table" and co_err.code then error(co_err) end
				failed("GENERATOR_FAILED", "PoB's trade query generator failed: " .. tostring(co_err))
			end
		end
		ctx.co = nil
		-- Copy the full ranked list before FinishQuery cuts it to the filter budget.
		full_weights = {}
		for i, w in ipairs(gen.modWeights or {}) do
			full_weights[i] = { tradeModId = w.tradeModId, weight = w.weight, meanStatDiff = w.meanStatDiff }
		end
		last_output = nil
		gen:FinishQuery()
		-- FinishQuery measured the equipped item's own mods (no calc when the slot is
		-- empty: PoB then uses the base output, and so do we).
		local current_full = last_output or ctx.baseOutput
		current_item_output = axis_snapshot(last_output)
		-- The equipped item's PoB score, computed exactly as FinishQuery does before it
		-- halves it into the default minimum. "Only items that beat my current <slot>"
		-- uses this number as the minimum (owner decision 6).
		local ratio = getmetatable(gen).WeightedRatioOutputs
		if type(ratio) == "function" and type(ctx.baseOutput) == "table" and type(current_full) == "table" then
			local scored, value = pcall(ratio, ctx.baseOutput, current_full, options.statWeights)
			if scored and finite(value) then
				equipped_score = value * 1000 - (ctx.baseStatValue or 0)
			end
		end
	end)

	-- Cleanup whatever happened: popups PoB opened, instance overrides, coroutine.
	while popup_count() > before.popups do table.remove(main.popups, 1) end
	gen.GenerateModWeights = nil
	if type(gen.alreadyWeightedMods) == "table" then setmetatable(gen.alreadyWeightedMods, nil) end
	if type(gen.calcContext) == "table" then gen.calcContext.co = nil end
	gen.requesterCallback, gen.requesterContext = nil, nil
	local t_done = os.clock()

	local restore = compare_state(before, state_snapshot(deps.fingerprint))
	if not restore.ok then
		-- Fail closed: the generator should never touch the build, so any difference
		-- means the session can no longer be trusted. Drop the cached generator too.
		CACHE.gen, CACHE.items_tab = nil, nil
		deps.mark_unhealthy()
		error({
			code = "RESTORE_FAILED",
			message = "trade weights changed the loaded build",
			details = { reason = "TRADE_WEIGHTS_STATE_CHANGED", restore = restore },
		})
	end
	if not ok then
		if type(err) == "table" and err.code then error(err) end
		failed("GENERATOR_FAILED", "PoB's trade query generator failed: " .. tostring(err))
	end

	local weights = {}
	for i, w in ipairs(full_weights or {}) do
		local info = text_idx[w.tradeModId] or {}
		weights[i] = {
			trade_id = w.tradeModId,
			text = info.text,
			group = info.group,
			source = mod_source(bloodmarked, w.tradeModId),
			weight = w.weight,
			mean_stat_diff = w.meanStatDiff,
		}
	end
	local query = nil
	-- PoB up to 97cb973 handed the callback a JSON string; from 8913dc6 (TradeQueryGenerator
	-- "requesterCallback(context, queryTable, errMsg)") it hands over the query table itself.
	-- The table is also only the inner `query` now (PoB wraps it with `sort` when it searches),
	-- so it is wrapped back into the shape the old JSON string had.
	if type(captured.query_json) == "table" then
		query = captured.query_json
		if query.query == nil and query.stats ~= nil then
			query = { query = query, sort = { ["statgroup.0"] = "desc" }, engine = "new" }
		end
	elseif type(captured.query_json) == "string" then
		local decoded = deps.json.decode(captured.query_json)
		if type(decoded) == "table" then query = decoded end
	end
	local stat_weights_used = {}
	for i, s in ipairs(options.statWeights) do
		stat_weights_used[i] = { stat = s.stat, weight = s.weightMult }
	end
	local ctx = gen.calcContext or {}
	local item = slot.selItemId and build.itemsTab.items[slot.selItemId] or nil
	return {
		slot = slot_name,
		pob_slot = slot.slotName,
		physical_slot = physical,
		current_item = item and {
			name = item.name,
			base = item.baseName,
			rarity = item.rarity,
			type = item.type,
			sub_type = item.base and item.base.subType or nil,
			explicit_mods = explicit_mod_lines(item),
		} or nil,
		item_category = ctx.itemCategory,
		item_category_query = ctx.itemCategoryQueryStr,
		stat_weights = stat_weights_used,
		query = query,
		generator_message = captured.err,
		weights = weights,
		equipped_score = equipped_score,
		axes = axis_capture and {
			base = axis_snapshot(ctx.baseOutput),
			blank_item = blank_output,
			current_item_mods = current_item_output,
			per_mod = per_mod,
		} or nil,
		diagnostics = {
			generator_constructed = constructed,
			generator_seconds = t_gen - t0,
			query_seconds = t_done - t_gen,
			calc_calls = calc_calls,
			mods_tested = #per_mod,
			affix_quality = main.defaultItemAffixQuality or 0.5,
			restore = restore,
		},
	}
end

-- Test hook: forget the cached generator (used after a build reload in tests).
function M.reset_cache()
	CACHE.gen, CACHE.items_tab = nil, nil
end

return M
