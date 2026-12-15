# Upgrade Search Intent v2 contract (UF-00, UF-01, UF-02, UF-05)

Upgrade Finder builds a trade search for one equipped slot from the player's own build and hands the player a link to
the official trade site. It has three parts:

| Part | Where | What it does |
|---|---|---|
| Trade weights | `runtime/lua/upgrade_finder.lua`, `Engine.trade_weights()` | Runs Path of Building's own trade query generator (the weighted search behind PoB's Trader window) for one slot. |
| Search intent and compiler | `src/exilelens/upgrade/search_intent.py` | Turns those weights into a search for a mode and compiles it into a trade search body. |
| Trade link | `src/exilelens/upgrade/trade_link.py` | Encodes the body as an official trade site link. |

Search Intent v1 (`analysis/search_intent.py`, `docs/SEARCH_INTENT_CONTRACT.md`) stays as the explanation layer. v2 is the
search that runs.

## Guarantees

- **No network.** ExileLens never contacts the trade site. The player opens the link in their own browser. The Lua module
  loads no library. It replaces PoB's request callback before the query starts, so the query is captured as data.
- **No download from PoB.** PoB's generator downloads trade stats and writes files into the PoB folder when
  `Data/QueryMods.lua` is missing. The module checks for that file first and refuses (`TRADE_WEIGHTS_UNAVAILABLE`,
  reason `QUERYMODS_MISSING`) before constructing the generator.
- **The build is not changed.** The generator only uses PoB's misc calculator, which builds a fresh calculation per call.
  The module still compares the build fingerprint, the main outputs, the item count and the popup stack before and after.
  Any difference raises `RESTORE_FAILED` and marks the worker unhealthy, as every other verb does.
- **Item Check is the only judge.** Nothing here says whether an item is an upgrade. Weights and minimums only decide what
  the search asks for and how the trade site orders it.
- **Item Check and Shift+C are unchanged.** The module is loaded on first use, so a fault in it cannot stop the bridge.

## `trade_weights` verb

Request parameters (all optional except `slot`):

| Parameter | Meaning |
|---|---|
| `slot` | ExileLens slot name: `Ring 1`, `Helmet`, `Weapon 1`, `Jewel <node id>`. Weapon slots follow the active weapon set. |
| `stat_weights` | `[{stat, weight}]` in PoB power stats (`TotalDPS`, `PoisonDPS`, `MinionCombinedDPS`, `TotalEHP` …). Empty means PoB Trader's default: FullDPS 1.0, TotalEHP 0.5. |
| `required_mods` | `[{trade_id, min}]`, added by PoB as an `and` group. |
| `include_corrupted`, `include_runes`, `include_mirrored` | PoB Trader's switches. Off by default. |
| `jewel_type`, `max_level` | PoB Trader's options. |
| `axis_capture` | Measure the outputs of every tested mod (default on). |

Result fields, as normalised by `exilelens.upgrade.trade_weights.parse_trade_weights`:

| Field | Kind | Meaning |
|---|---|---|
| `slot`, `pob_slot`, `physical_slot` | | `physical_slot` is `Weapon 1 Swap` when weapon set II is active. |
| `current_item` | | `{name, base, rarity, explicit_mods}` of the equipped item, or none. `explicit_mods` are its explicit lines with rolls applied (`{line, tag}`; `tag` is `fractured`, `desecrated`, `crafted` or empty), for the minimum. The rest of the item text is not returned. |
| `item_category`, `item_category_query` | | PoB's category and the trade category (`accessory.ring`). |
| `weights` | MEASURED | Every trade mod PoB tested, ranked by PoB, with `weight` and `mean_stat_diff`. |
| `query` | MEASURED | PoB's own trade search body: a weighted group, its minimum, category, rarity, mirrored. Data only. |
| `equipped_score` | MEASURED | The equipped item's PoB score, computed the way PoB computes it before halving it into the default minimum. |
| `pob_minimum` | MEASURED | The minimum PoB put in its query (half of `equipped_score`). |
| `axes.base`, `axes.blank_item` | MEASURED | Build outputs as loaded, and with the slot holding a mod-less item of the current base. |
| `axes.per_mod` | MEASURED | Outputs with each mod alone at a mid roll, plus the tested roll `value` and the trade stat's `text`. |
| `diagnostics` | | Calc count, timings, affix quality, the before/after comparison (`restore.ok`). |

Errors:

| Code | `details.reason` | Meaning |
|---|---|---|
| `TRADE_WEIGHTS_UNAVAILABLE` | `QUERYMODS_MISSING` | PoB has no `Data/QueryMods.lua`; the generator is not started. |
| | `TRADE_QUERY_MISSING`, `GENERATOR_INCOMPATIBLE` | This PoB version lacks what the module relies on (renamed fields or methods). |
| | `MODULE_LOAD_FAILED` | `upgrade_finder.lua` could not be loaded. |
| `TRADE_WEIGHTS_FAILED` | `UNSUPPORTED_SLOT` | PoB Trader has no weighted search for this slot. |
| | `BAD_STAT`, `BAD_REQUEST` | Unknown power stat or malformed parameters. |
| | `GENERATOR_FAILED` | The generator raised an error. |
| `SLOT_INVALID` | | Unknown slot name. |
| `RESTORE_FAILED` | `TRADE_WEIGHTS_STATE_CHANGED` | The build differs after the run. The worker is marked unhealthy and the engine reloads the build. |

Measured on the reference machine in the research spike: 0.6–1.4 s per armour, jewellery or weapon slot.

## Search intent

`build_intent(mode, build, primary, generator, priorities, league, status, beat_current, margin_pct)` returns one
`UpgradeSearchIntent` (contract version 2). `generator` is a parsed `trade_weights` result.

Modes (owner decision 5):

| Mode | Label | Weights | Minimum on the weighted sum |
|---|---|---|---|
| `BETTER_FOR_BUILD` | Stronger build | PoB's own, for the build's primary damage stat and TotalEHP (1.0 / 0.5) | `beat_current` on (default): the equipped item's own Sum, `margin_pct` percent higher ("Better by at least", default 5). Off: none. |
| `FIX_MY_BUILD` | Fix gaps | Deficit points a mod closes per roll unit, from Build Priorities `fix_first` | 30 % of the open deficit, at most 40 points (HEURISTIC). The switch does not apply. |

"Best value" is not offered: it needs price evidence ExileLens does not have.

The data is kept in three kinds:

- **MEASURED:** PoB outputs (blank slot, each mod alone, the equipped item's score).
- **HEURISTIC:** retrieval-only choices (stat ratios, the Fix gaps minimum, linear extrapolation per roll unit, the
  filter budget). Every intent lists them under `retrieval.heuristic`.
- **FINAL:** Item Check's verdict on a concrete item. An intent never contains one: `objective.global_score` is always
  null and `objective.final_judge` is `ITEM_CHECK_EVALUATE_ITEM`.

Key fields:

| Field | Meaning |
|---|---|
| `status` | `READY`, `NO_WEIGHTS` (Stronger build found nothing to weigh), `NOTHING_TO_FIX` (Fix gaps: no mod in this slot moves a deficit). |
| `hard_constraints` | Floors measured with the slot emptied: the resistance this slot provides, the attribute shortfall, Spirit. Resistances and attributes become an `and` group of pseudo filters in both modes (`in_trade_filter`); Spirit is checked by Item Check only. |
| `fix_targets` | Deficits to close, measured with the slot emptied. A deficit that emptying the slot already closes, or that no mod here moves (a pinned resistance), is dropped with a note. |
| `retrieval.weights` | The weights the search uses, cut to the filter budget. |
| `retrieval.minimum` | `{value, source, beat_current, margin_pct, equipped_sum, equipped_points, equipped_score, pob_default}`. `source` is `EQUIPPED_ITEM_SUM`, `NO_COUNTED_MODS`, `EQUIPPED_MODS_UNKNOWN`, `NO_MINIMUM`, `REDUCED_SEARCH` or `HEURISTIC_DEFICIT_FRACTION`; only the first and the last come with a value. PoB's `equipped_score` and `pob_default` are kept for reference and never used. |
| `notes` | Every dropped target, fallback and truncation, in words. |
| `network` | Always `false`. |

**The minimum uses the same measure as the weights (MK-01, owner decision 2026-12-15).** The trade site's Sum is
`weight x roll` added over the searched stats. `judge_weights.sum_minimum` computes that Sum for the equipped item, over
the weights the search really sends (after the filter budget, with learned weights when they are on), so an item a little
better than the equipped one always passes. The saturation is in the weights already. Until 1.1.6 the minimum was PoB's
measurement of the whole item without saturation, base, implicit and runes included. Over the public corpus (270 slots) it
was above the equipped item's own Sum in 265 slots, and for 13 of 23 main-hand weapons more than twice what the six best
searched mods add up to at the tested roll, so the search came back empty.

- Not counted: base, implicit and rune stats; mods the search does not name; fractured, desecrated and crafted mods
  (the trade site keeps them under their own stat ids). Leaving a mod out can only lower the minimum.
- "10% reduced X" counts as -10 under "#% increased X", and a "(Local)" stat matches the item line without that word
  (`upgrade/mod_values.py`, shared with the learned weights).
- An equipped item none of whose mods count (an empty slot, some uniques) sets no minimum (`NO_COUNTED_MODS`).

**Better by at least (owner report 2026-12-06, HEURISTIC).** With the minimum equal to the equipped item's score, the
search returned near-equal items first, because the trade site may sort a `gzip` link by price (M1). The margin asks for a
Sum that many percent above the equipped item's own. Choices are Any (0), +5 % (default), +10 % and +20 %. Changing it recomposes the link locally, without a new PoB run. It applies to Stronger build with the switch on; Fix
gaps and the smaller search ignore it.

**Resistances stay hard filters (tried and reverted 2026-12-06).** Another PoB-based upgrade tool drops the resistance
floor and only weights resistance stats up. Tried here, it filled the results with items that are not upgrades: Item
Check's `RES_CAP_LOST` guardrail limits every item that loses an elemental resistance cap to SIDEGRADE or MINOR DOWNGRADE. Real build check
(Gloves, current item holds the cold cap): 8 of 8 synthetic gloves below the cold floor were MINOR DOWNGRADE (-3.0),
5 of 6 that kept it were upgrades. The floor stays a hard `and` filter in Stronger build and Fix gaps.

## Compiler

`compile_trade_query(intent, generator_query)` starts from PoB's own query and adds to it. It never removes a filter PoB
set.

- Category and `rarity: nonunique` are kept or added; `mirrored: false` is added when absent.
- `status` comes from the intent (`available` by default).
- `stats[0]` is the weighted group with the intent's weights and minimum. `stats[1]` is the `and` group of floors, present
  only when there are floors.
- `sort` is `{"statgroup.0": "desc"}`: best weighted sum first.
- PoB's `engine` key is dropped.
- Filter budget: PoB's `MAX_FILTERS` (35) minus 3 extras minus the floors. Weights beyond it are cut and noted.

## Trade link

`official_search_url(league, body, form)` is the only code that knows the link formats. GGG documents none of them.

| Form | Link | Sort kept? |
|---|---|---|
| `gzip` | `trade2/search/poe2/<league>/<base64url(gzip(json(query)))>` | **No**, checked by hand (M1) |
| `gzip_sorted` | the same with `{query, sort}` compressed together | Not checked yet (M1b) |
| `q` (default since 2026-12-06) | `trade2/search/poe2/<league>?q=<json({query, sort})>` | Not checked yet (M1b) |

JSON is compact with sorted keys and gzip uses `mtime=0`, so the same search always gives the same link.

Manual check M1 (owner, 2026-11-12): the site accepts `gzip` links, applies the weighted group and its minimum, and shows
no "too complex" error, but lists results by price. On 2026-12-06 (owner: "still no real upgrades") `DEFAULT_FORM`
became `q`: it carries the sort next to the query, and another PoB-based upgrade tool opens searches in the browser in
this form. A `q` link for a full Gloves search is about 3,000 characters. Until M1b confirms the site keeps the order,
`sort_hint_needed()` is true and the slot page asks the player to sort by the "Sum" column. When M1b passes, set
`FORM_KEEPS_SORT["q"] = True`; if `q` fails, set `DEFAULT_FORM` back to `gzip`. `decode_search_query(url)` returns
the query of a link of any form.

For the M1b hand check, `default_form()` reads the environment variable `EXILELENS_UF_LINK_FORM` (`gzip`,
`gzip_sorted` or `q`; anything else falls back to `DEFAULT_FORM`), so a form can be tried in the real app without a code
change. The sort hint follows the form actually used. Check sheet with real links: `docs/UPGRADE_FINDER_M1B_M2_CHECKS.md`.

### Smaller search ("too complex")

The trade site's answer never reaches ExileLens, so the player steps down by hand. `build_intent(max_weights=N)` keeps
the N strongest weights by |weight| and drops the minimum (`minimum.source = "REDUCED_SEARCH"`, value `None`).
Item Check still judges each copied item. Steps: `SMALLER_SEARCH_STEPS = (30, 15, 10, 7, 5, 3)`;
`next_smaller_search(current)` is the first step that drops at least a tenth of the current size
(`SMALLER_SEARCH_MIN_CUT = 0.9`, so 31 or 32 stats go straight to 15), or `None`. A step at or above the full size
changes nothing. `search_view()["search_size"] = {"weights", "full", "reduced"}`.

On the slot page, under the open and copy buttons: one line in words, "Smaller search (N stats)" (recomposes locally,
no PoB run, and opens it on the trade site, which starts watching) and "Full search" to go back. Opening another slot,
changing mode or a new search resets it. Shown only when a smaller step exists. While a smaller search is shown, the
"beat my current item" switch is locked (no minimum to change) and its helper says so.

## Service and Upgrades page (UF-01)

- `upgrade/service.py` (no Qt): slot rows from the baseline equipment (owner order: armour, jewellery, weapons; jewels
  separately, on demand; item text is never copied), `primary_from_engine` (primary metric and fingerprint),
  `measure_slot` (the only caller of `Engine.trade_weights` besides the engine itself), `compose_search` (pure:
  intent, compiled body, link, sort hint and a page view) and `UpgradeSearchCache`.
- Cache key: build fingerprint, PoB version, slot, weapon set, mode and the stat weights. The cache is cleared when the
  baseline is invalidated and when a stored result reports a different affix quality; it holds at most 64 slots.
- Worker: `UpgradeSearchRequest` (scheduler kind `upgrade_search`, priority 35) runs on the PoB lane below Item Check
  (100) and Analyze Build (40), above prewarm (25). It only measures; composing runs on the UI thread, so the
  "Only items that beat my current ..." switch never re-runs PoB. Results of an older baseline generation are marked
  stale; queued requests are dropped on a build reload and the page shows the stale state.
- Controller: `submit_upgrade_search(slot, mode, weapon_set=)` (gated by `BUILD_ANALYSIS`), `upgrade_context()`
  (build identity, Analyze Build priorities only when current, league from the offline league resolver; a league that
  still `needs_confirmation` is left empty, so the page asks for it),
  `upgrade_equipment()`; signals `upgrade_search_started`, `upgrade_search_finished`, `upgrade_search_failed`.
  Failures are recorded as EL-POB-005 / EL-POB-006 (see `docs/ERROR_CODES.md`).
- `upgrade/view.py`: board F states and wording (no build, loading, PoB not connected, QueryMods missing, PoB version
  not supported, unsupported slot, nothing to fix, no weights, Fix gaps needs Analyze Build, failed, build changed).
- `ui/upgrades_page.py`: rail entry "Upgrades" between Analyze Build and Loot Filters (experimental badge); mode switch
  Stronger build / Fix gaps; one active search; stale results greyed with "Check again"; neutral grey weight bars;
  "Open on trade site" opens the link in the browser, "Copy link" copies it; ExileLens never contacts the trade site.

## Active search and copied items (UF-02)

- `upgrade/session.py` (no Qt): one active search (`UpgradeSessionManager`). "Open on trade site" or "Copy link" on a
  slot page starts it; opening another search, "Stop watching" or a build change ends it. Past results stay listed.
- While a search is active, every Item Check (Shift + C or a copied item) that compares the item in the searched slot
  adds a row. The row is built from Item Check's finished result only: verdict, `verdict_label`, the OFFENSE and
  DEFENSE axes (shown as "—" when Item Check could not measure them), gaps closed, guardrails, best slot. Item Check's
  verdict, result fields (other than the added `upgrade_search_line`) and latency are unchanged.
- Groups, in order: Upgrades, Not viable (the shared guardrail reason said once), Can't judge reliably (UNCERTAIN,
  UNSUPPORTED, NOT_EVALUATED, POTENTIAL_*, UNRESOLVED: never promoted), Not better. Stronger build orders by offense
  then defense; Fix gaps by gaps closed, then defense. At most 200 rows.
- An item that does not fit the slot is not listed; the page names it ("Last copied item was a Helmet..."). When every
  item prefers another slot the page offers "Switch to <slot>".
- Overlay (board H): `result["upgrade_search_line"] = {"text", "slot"}` is set after Item Check decided, then shown by
  `ItemOverlayPanel.set_search_line` with "Open results" (opens the Upgrades page on the active search). Words only,
  never a rank or score: "first upgrade so far", "best offense so far" / "closes the most gaps so far",
  "N upgrades so far", "can't judge reliably".
- A build change (fingerprint) greys the rows and stops watching with the reason in words. "Check again" runs Item
  Check again for each listed item on the worker (`UpgradeRecheckRequest`, kind `upgrade_recheck`, priority 34), never
  through the overlay.
- Privacy: copied item texts are kept in memory only (for "Check again"), never logged, persisted or sent;
  `SessionRow.to_dict()` and the session dict carry no item text.
- Listing price note (M2): when the copied text has a `Note:` line, `SessionRow.price_note` keeps what follows, exactly
  as written (at most 80 characters), and the results row shows "Note: <as written>". It is never converted, compared,
  sorted or shown in the overlay, and it is never a modifier line. No note, nothing shown. Whether Copy Item on a trade
  listing carries the note is the owner's M2 hand check.

## Slot opportunity map (UF-05)

- `upgrade/slot_map.py` (no Qt). Each equipped slot is measured once with the same generator pass the search uses (no
  extra PoB call): equipped (`axes.base`), slot empty (`axes.blank_item`) and each tested modifier (`axes.per_mod`).
- Kinds, checked in this order: **Depends on it** (decision 7: the primary damage field resolved on the slot-empty
  snapshot differs from the equipped one; a large drop of the same damage type does not count; the slot is searched
  like any other, action "Search"), **Room** (one tested stat alone adds at least 3 points more than the whole current
  item, scored as damage % + 0.5 x EHP %, the Stronger build ratios; title "Up to +24% damage from one stat", detail
  names the stat and what the current item adds now; action "Search"), **Costs you** (EHP rises more than 3% or a
  resistance gap closes with the slot empty; action "Stronger build"), **Can close gaps** (action "Fix gaps"),
  **Nothing stands out** (detail: what the current item adds now). "Where to look first" lists Room (most room
  first), Costs you, Can close gaps, then Depends on it. No "worse than an empty slot" wording.
- Owner decision reversed (2026-12-06): the map now shows measured single-stat percentages. They are PoB's own
  single-stat deltas at the roll PoB tests against a mod-less item of the same base, percent of the build's total with
  the current item; never a promised item. Item Check still judges each real item.
- The same gap on two or more slots is one row ("Gaps to close: Chaos resistance 16%"); Fix gaps starts in the slot
  whose current item adds the least (measured). The other slots move to Nothing stands out ("Can also close ...").
- An empty off hand next to a two-handed weapon (PoB types Two Hand Axe/Mace/Sword, Staff, Crossbow, Talisman,
  TrapTool, Fishing Rod; not Bow) is not listed.
- The slot page orders "What the search asks for" by the measured single-stat gain (damage + 0.5 x EHP in Stronger
  build, 0.25 / 1.0 in Fix gaps) and shows it ("+24% damage"); stats PoB cannot measure alone (pseudo totals) follow in
  PoB's order with their weight. The search body keeps PoB's own weights.
- A gap counts only beyond what the current item already covers: the best single tested modifier minus what the current
  item already closes, capped by the gap left with the current item equipped, and at least 5 points. With current Analyze Build priorities
  only their `fix_first` gaps count; without them only Fire, Cold and Lightning (chaos is the build's own choice).
- `SlotCheckRun` checks one slot per worker request (kind `upgrade_search`, purpose `slots`, priority 33; jewels
  purpose `jewels`, priority 30) so Item Check always runs between two slots. It starts the first time the Upgrades
  page is shown for a build, can be stopped and resumed, and resets on a build change. Jewel sockets are checked only on
  "Check jewels" (about 4 s each, said before asking).
- Analyze Build shows one line from the map ("3 slots worth a search. Ring 2 first: ...") with "Open Upgrades"; the
  opportunity list no longer shows band words ("High opportunity").
- Measured on real PoB (integration test): LIFE01 Ring 2 depends on it (TotalDPS equipped, CombinedDPS empty);
  CORE04 mixed hit/ailment Ring 2 does not.

## Tests

- `tests/test_uf00_trade_weights.py`: Lua module checked as text (no network calls, QueryMods guard before construction,
  fail-closed restore, verb after the bridge's health guards, lazy load), error mapping, `Engine.trade_weights`
  parameters, payload parsing.
- `tests/test_uf01_search_intent.py`: intent, compiler, filter budget, both modes, the stricter-minimum switch, link forms.
- `tests/test_uf01_upgrades_page.py`: slot rows, mode weights, cache, worker job, scheduler order, the single
  `trade_weights` caller, error catalog, page states, the switch recomposing without a new search, open and copy,
  stale results, Fix gaps without Analyze Build, jewels on demand.
- `tests/integration/test_uf00_trade_weights_real_pob.py` (`-m integration`): ring, minion helmet, jewel socket,
  weapon set II, unknown slot, the same weights twice with the build unchanged, PoB's minimum equal to half the equipped
  score, and a hidden `QueryMods.lua` refusing before the generator is constructed.
  The service end to end on a real build: primary metric, weights, cache hit, link with the equipped item's own Sum as
  the minimum, and every slot of three builds passing its own minimum.
- `tests/test_upgrade_minimum_equipped_sum.py`: the minimum never above the equipped item's own Sum plus the margin.
- `tests/test_uf02_uf05_upgrade_session.py`: session grouping and ordering, overlay line wording, uncertain never an
  upgrade, item texts out of every dict, misfit and best-elsewhere, build change and "Check again", slot map kinds and
  gap headroom, the summary line, stop and resume, jewels only on request, the page's map and results, the overlay line.
- Integration: "depends on it" on LIFE01 Ring 2 and not on CORE04 mixed Ring 2.
- `tests/test_uf_smaller_search_price_note.py`: the smaller-search ladder, strongest weights kept and no minimum, the
  page stepping down and back without a PoB run, reset on another slot, the link form override, the price note parsed
  as written and shown only in the results row.
