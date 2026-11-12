# Upgrade Search Intent v2 contract (UF-00, UF-01)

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
| `current_item` | | `{name, base, rarity}` of the equipped item, or none. Item text is not returned. |
| `item_category`, `item_category_query` | | PoB's category and the trade category (`accessory.ring`). |
| `weights` | MEASURED | Every trade mod PoB tested, ranked by PoB, with `weight` and `mean_stat_diff`. |
| `query` | MEASURED | PoB's own trade search body: a weighted group, its minimum, category, rarity, mirrored. Data only. |
| `equipped_score` | MEASURED | The equipped item's PoB score, computed the way PoB computes it before halving it into the default minimum. |
| `pob_minimum` | MEASURED | The minimum PoB put in its query (half of `equipped_score`). |
| `axes.base`, `axes.blank_item` | MEASURED | Build outputs as loaded, and with the slot holding a mod-less item of the current base. |
| `axes.per_mod` | MEASURED | Outputs with each mod alone at a mid roll, plus the tested roll `value`. |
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

`build_intent(mode, build, primary, generator, priorities, league, status, beat_current)` returns one
`UpgradeSearchIntent` (contract version 2). `generator` is a parsed `trade_weights` result.

Modes (owner decision 5):

| Mode | Label | Weights | Minimum on the weighted sum |
|---|---|---|---|
| `BETTER_FOR_BUILD` | Stronger build | PoB's own, for the build's primary damage stat and TotalEHP (1.0 / 0.5) | `beat_current` on (default): the equipped item's PoB score. Off: PoB's default, half that score. |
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
| `hard_constraints` | Floors measured with the slot emptied: the resistance this slot provides, the attribute shortfall, Spirit. Resistances and attributes become an `and` group of pseudo filters; Spirit is checked by Item Check only. |
| `fix_targets` | Deficits to close, measured with the slot emptied. A deficit that emptying the slot already closes, or that no mod here moves (a pinned resistance), is dropped with a note. |
| `retrieval.weights` | The weights the search uses, cut to the filter budget. |
| `retrieval.minimum` | `{value, source, beat_current, equipped_score, pob_default}`. `source` is `EQUIPPED_ITEM_SCORE`, `POB_DEFAULT` or `HEURISTIC_DEFICIT_FRACTION`. |
| `notes` | Every dropped target, fallback and truncation, in words. |
| `network` | Always `false`. |

When the equipped item has no positive PoB score (empty slot), the stricter minimum falls back to PoB's default and says so
in `notes`.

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
| `gzip` (default) | `trade2/search/poe2/<league>/<base64url(gzip(json(query)))>` | **No**, checked by hand (M1) |
| `gzip_sorted` | the same with `{query, sort}` compressed together | Not checked yet (M1b) |
| `q` | `trade2/search/poe2/<league>?q=<json({query, sort})>` | Not checked yet (M1b) |

JSON is compact with sorted keys and gzip uses `mtime=0`, so the same search always gives the same link.

Manual check M1 (owner, 2026-11-12): the site accepts `gzip` links, applies the weighted group and its minimum, and shows
no "too complex" error, but lists results by price. Until M1b confirms a form that keeps the order,
`sort_hint_needed()` is true and the slot page asks the player to sort by the "Sum" column. When M1b passes, set
`FORM_KEEPS_SORT` and, if needed, `DEFAULT_FORM` in `trade_link.py`; nothing else changes.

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
  (build identity, Analyze Build priorities only when current, league from the offline league resolver),
  `upgrade_equipment()`; signals `upgrade_search_started`, `upgrade_search_finished`, `upgrade_search_failed`.
  Failures are recorded as EL-POB-005 / EL-POB-006 (see `docs/ERROR_CODES.md`).
- `upgrade/view.py`: board F states and wording (no build, loading, PoB not connected, QueryMods missing, PoB version
  not supported, unsupported slot, nothing to fix, no weights, Fix gaps needs Analyze Build, failed, build changed).
- `ui/upgrades_page.py`: rail entry "Upgrades" between Analyze Build and Loot Filters (experimental badge); mode switch
  Stronger build / Fix gaps; one active search; stale results greyed with "Check again"; neutral grey weight bars;
  "Open on trade site" opens the link in the browser, "Copy link" copies it; ExileLens never contacts the trade site.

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
  The service end to end on a real build: primary metric, weights, cache hit, link with the equipped-score minimum.
