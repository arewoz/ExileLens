# PoE2 1.0 readiness (launch 2026-12-11 PST)

Audit of `origin/main` at `8884b2c` (R3.0), done 2026-12-01: what breaks or degrades when Path of Exile 2 leaves
Early Access, plus a day-1 runbook. This was a read-only audit. Three small fail-closed wording fixes were made
(section C, marked **DONE**). No Item Check rule, scoring, dependency or market policy was changed.
`LIVE_TRADE2_AUTHORIZED` is still `False`, and no trade2 endpoint was contacted.

## What is known about 1.0 (checked 2026-12-01)

| Fact | Status | Source |
|---|---|---|
| Full release on **December 11 (PST)**. No hour has been published. | official | Steam news for app 2694490 ("Path of Exile 2 Full Release on December 11 PST"); pathofexile.com forum thread 4021629 |
| Free-to-play from launch | official | same Steam post; pathofexile.com forum thread 4011278 |
| New classes: **Shadow** (Assassin, Infiltrator; daggers, traps) and **Duelist** (Knight, Master-at-Arms; swords) | official | Steam 1.0 post |
| **Acts 5 and 6** complete the campaign | official | Steam 1.0 post |
| Challenge league **"Conquerors of Wraeclast"** | official name; HC/SSF variant names **not published** | Steam 1.0 post |
| Two new weapon types (traps; swords return). 40+ new uniques, 70+ revamped | official (traps, uniques); swords reported by press | Steam 1.0 post; PC Gamer |
| Early Access characters go to an "Early Access" league, never to Standard | official, but **from 2024**; not restated for 1.0 | pathofexile.com forum thread 3587981 |
| Clipboard / Copy Item format changes | **not announced** | none |
| A PoB2 release for 1.0 | **not announced**. Latest is **0.23.1** (Jul 28, game data 0.5). | PathOfBuilding-PoE2 GitHub releases |

ExileLens is pinned to PoB2 **0.28.1** (`SUPPORTED_POB_HEAD = 60e8e7c4…`, "Release 0.28.1" on PoB's `master`, `TESTED_POB_VERSION = "0.28.1"`); 0.28.1 fixes calculation bugs of 0.28.0 and keeps its item data. Earlier: 0.28.0 at `e149e23a…` (splits the item type "Shield" into the four game classes, 1.0.1 passive tree), 0.27.0 at `fe64d19f…` (moved the campaign quest rewards from the Config tab to nodes of the 1.0 passive tree, `1_0`), 0.26.0 at `3d6df1a6…` (first with the 1.0 item data), 0.25.0 at `9a094f80…` (1.0 tree, pre-1.0 items), 0.24.0 at `473b801a…` (tree data up to `0_5`), 0.23.1 at `97cb973f…`.
The filter datasets are a snapshot of that same release (`game_version_hint: 1.0`).

---

## A. Risk list (ranked by player impact)

### R1 — HIGH: the PoB that most players run is replaced on launch day, and ExileLens accepts any version

* **Where:** `src/exilelens/config.py` `validate_pob_path` (≈L305) only refuses another revision when the PoB folder is
  a **git checkout** (`git rev-parse HEAD` ≠ `SUPPORTED_POB_HEAD`). Installer and portable PoB have no `.git`, so
  `head is None` and **every version is accepted**. `ops/compatibility.json` calls this state "product refuses other
  revisions", which is true only for checkouts. `pob_discovery.py` ranks candidates by the highest manifest version.
* **Two ways it can go wrong:**
  1. *Hard failure.* PoB 1.0 changes something that `runtime/lua/pob_headless_wrapper.lua`,
     `pob_simplegraphic.def.lua` (SimpleGraphic stubs) or `bridge.lua` call: `build.itemsTab.*`, `build.skillsTab.socketGroupList`,
     `build.calcsTab.mainEnv/mainOutput`, `build.treeTab.specList`, `data.itemMods`, `data.itemBases`,
     `Item:ParseRaw`, `ItemsTab:IsItemValidForSlot`, `SetActiveItemSet`, item-set/loadout APIs. The worker boot then raises
     `PobBootFailed("Lua error during run worker_init: …")` (`pob/lua_host.py`), which becomes **EL-POB-002**.
     *Before this change, the player saw:* "Path of Building could not start: Lua error … Check the Path of Building
     installation in Settings." That sent them to the wrong fix. A Lua error later, inside one call, surfaces as
     `CALC_FAILED` (`bridge.lua` `handle_json`) on that Item Check or Analyze Build.
  2. *Silent drift.* PoB boots, but its calculations, mod data or tree changed. Numbers, verdicts and Build Intelligence
     lanes move without any error. The R4 gate (`docs/R4-1.0-RELIABILITY-GATE.md`, condition C3) says the results
     are specific to a PoB revision.
* **Mitigation done:** C1 below. The failed-boot message now names both the installed and the tested PoB version and
  points to an ExileLens update.
* **Done (P1):** a non-blocking "untested PoB version" note when boot *succeeds* on a different version.

### R2 — HIGH, until PoB ships 1.0 data: new bases, uniques and mods are unknown to PoB 0.23.1

* **Where:** `bridge.lua` `parse_item_object` (≈L547) raises `ITEM_UNSUPPORTED "item base type could not be resolved"`
  when `Item:ParseRaw` finds no base. Slot placement (≈L2370, L301) raises `ITEM_PARSE_FAILED "item has no recognised base type"`.
* **Affected items:** new sword bases (if GGG adds names PoB does not carry), trap weapons that are new to the game
  client, the 40+ new uniques, and new mods. PoB 0.23.1 already carries 17 One Hand Sword, 17 Two Hand Sword and
  13 TrapTool bases (`Data/Bases/sword.lua`, `traptool.lua`), so known names may still parse. Unknown **mod lines** on a
  known base do not fail: PoB ignores them, so the item is **under-valued without any warning**. That is the more
  dangerous case.
* **What the player saw before:** an overlay error with the raw engine text "item base type could not be resolved"
  and the EL-CHK-004 hint "Try another item or compare manually in Path of Building."
* **Mitigation done:** C2. The error now has the title "Item base not recognized" and tells the player to update PoB
  and restart ExileLens. The item is still refused (fails closed).
* **Done (P4):** unknown mod lines are counted and disclosed in More Info (no verdict change).

### R3 — MEDIUM (HIGH once market or Upgrade Finder links ship): league handling cannot learn the new league name

* **Where:**
  * `price_check/league_catalog.py`: `PERMANENT_LEAGUES = ("Standard", "Hardcore")`. The live list comes only from
    trade2, which is **policy-blocked** (`refresh()` returns `MARKET_DISABLED`). So the cached list
    (`settings.market_league_cache`) is frozen at whatever an older build fetched, possibly the 0.5 league.
  * `ui/dashboard_pages.py` `_build_league_controls` (≈L304): the picker is a **non-editable** combo. It offers
    "Auto-detect", the frozen cache and Standard/Hardcore. **A player cannot select "Conquerors of Wraeclast".**
  * `price_check/league_resolver.py`: in AUTO mode, a saved league is "stale" only when it is missing from the cached
    list. With a frozen cache that still holds the old challenge league, the **old league stays "known"**.
  * `market/trade_url.py` `official_trade_site_url(league="Standard")`, called from `ui/market_page.py` with no league,
    **always opened Standard**. This page is parked (`FeatureModule.MARKET` is not in `SUPPORTED_MODULES`), so only
    unparked/dev runs saw it.
  * Upgrade Finder (branch `feature/upgrade-finder`, not touched): `upgrade/service.py` `DEFAULT_LEAGUE = "Standard"`
    and `official_search_url(league or DEFAULT_LEAGUE, …)`. A player with no saved league gets **Standard links**.
* **What the player sees today:** Item Check market evidence is unavailable anyway (policy). The Settings status line
  may show an old league as "auto-detected". The resolver never picks a permanent league itself.
* **Mitigation done:** C3. The trade-site link uses the saved league, or no league segment at all (the site then
  picks its own default). It never substitutes Standard.
* **Done (P3):** Upgrade Finder has an Auto-detect/league picker and no Standard fallback. **Still open:** P2 (enter a league by hand).

### R4 — MEDIUM: filter data describes game 0.5, and drift detection cannot see the 1.0 client

* **Where:** `filters/data/poe2_data_manifest.json` (PoB 0.23.1, `game_version_hint 0.5`), `base_tiers.json`
  (21 classes, no sword/axe/trap tiers), `poe2_native_base_evidence.json` (PoE2DB, retrieved 2026-10-12),
  `filters/coverage_audit.py` `POE2DB_EQUIPMENT_CLASSES`, `verified_bases.FILTER_TO_POB_CLASS`.
* **Good:** rules are BaseType lists, followed by an explicit **SAFETY catch-all** (`filters/rules.py` ≈L726,
  `decision.py` ≈L162). New bases and new classes are **shown** with the generic style, never hidden.
* **Degraded:** new bases get no tiering and no build-aware styling. Classes are already listed for swords, axes and
  traps, but they have no `base_tiers` rows. `filters/data_drift.py` `check()` calls `detect_client_version()`
  **without an install dir**, so in production the client version is "not detected" and the state stays **CURRENT**.
  The "widen on newer game" safety (`UNVERIFIED_NEWER_GAME`) never triggers unless `EXILELENS_POE2_VERSION` is set.
* **Player sees:** a valid filter that styles new items generically. Nothing is lost, but the filter says nothing
  about its staleness.

### R5 — LOW–MEDIUM: Copy Item parsing outside PoB

* `items/recognition.py` needs the first line to be `Item Class:` or `Rarity:`, and rarity in
  {Normal, Magic, Rare, Unique, Relic}. A header or rarity change would show "Unsupported item — …" (fails closed).
  A new item class name passes recognition and is left to PoB.
* `items/socket_normalize.py` and `price_check/market_mod.py` recognise only the suffixes `(rune)` and `(soul core)`,
  the markup `{rune}` and `{soulcore}`, and `Bonded:` / `(bonded)`. A **new socketable type with a new suffix** would not
  be stripped by "Ignore socketed mods". Its lines would then be counted as the item's own, which inflates the value.
* `items/slots.py` `WEAPON_TYPES` uses "Sword", "Mace" and "Axe" while PoB types are "One Hand Sword" and so on.
  **This is harmless:** an unmatched type falls back to `WEAPON_2` anyway. Only the offhand set
  (Shield/Focus/Quiver) matters. Tidy it when new types are added.
* `items/language_detect.py`: a free-to-play launch brings more non-English clients. LANG-01 already fails closed with
  "Unsupported game language".

### R6 — LOW: integration fixtures and gates are pinned to PoB 0.23.1 and tree 0_5

* `fixtures/builds/public_corpus/*.xml`: 21 builds with `treeVersion="0_5"` and 2 with `0_4`. PoB keeps old trees,
  so they still load, but measured numbers in `tests/integration/*` and `tests/corpus_coverage` may drift once PoB
  changes calculations. The fixtures stay valid as **0.5 regression evidence**. A 1.0 corpus is new work.
* `fixtures/items/core04_*.txt` are synthetic ring texts and stay valid. There are **no 1.0 Copy Item fixtures**.
* `tests/conftest.py` `pob_config` runs integration tests against whatever PoB is installed (or `POB2_PATH`). After
  the player-side PoB update, integration failures mean drift, not a regression in ExileLens.

### R7 — LOW: environment notes for whoever runs the tests

* On this machine, a bare `python` imports `exilelens` from another worktree (an editable install of
  `ExileLens-FILTER-01`). `tests/conftest.py` puts `src` first, but `public_tests/` does not. Run
  `public_tests` with `PYTHONPATH=src`, or they test the wrong tree (4 false failures were seen this way).

---

## B. Day-1 runbook (owner)

**Before launch (now → Dec 10)**

1. Ship the C1–C3 wording fixes in the next release, so a player who updates PoB on launch day gets a correct message.
2. Prepare the release notes text: "ExileLens is tested with Path of Building 0.23.1. When PoB releases its 1.0
   update, ExileLens results may change until an ExileLens update confirms compatibility."
3. Record the baseline: `python -m exilelens.ops pob-compatibility` and `python -m exilelens.ops validate-manifest`.

**Launch day (Dec 11) and PoB 1.0 release day.** Do this in a disposable folder or a git checkout. Never let tests
write into the installed PoB.

1. Check for a PoB2 release with **official sources only**: the GitHub releases page of
   PathOfBuildingCommunity/PathOfBuilding-PoE2. Read its manifest version and `src/TreeData/` (expect `1_0` or similar).
   CI has a first answer already: **Real PoB integration** (`.github/workflows/real-pob.yml`) runs every real-PoB
   suite against the newest PoB2 release (its `master`) each Monday. To get it now, run that workflow by hand with `pob: latest`;
   its summary says whether the newest release differs from `TESTED_POB_VERSION`.
2. Point a PoB **checkout** at the new tag and run:
   `python -m exilelens.ops pob-compatibility --pob-path <checkout>` (lists the changed `RELEVANT_PATHS`).
   The same report is also available as `python -m exilelens.ops watch-pob --pob-path <checkout>`.
3. Paste the official patch notes into a file and run:
   `python -m exilelens.ops game-update --notes <notes.txt> --version 1.0.0`. This classifies the notes and
   selects tests. Add `--run-tests` to run them. It never rewrites code.
4. Integration on the new PoB (set `POB2_PATH=<checkout>`, run in the background, ~4 min):
   * `python -m pytest -m integration -o addopts=""`
   * `python -m pytest public_tests -o addopts=""` with `PYTHONPATH=src`
   * Gate halves (R4 §11): `python scripts/generate_corpus_coverage_report.py --check-gate` and
     `python scripts/r4_gate_measure.py`
5. Classify the failures. Boot or Lua errors are a **bridge port** (fix `runtime/lua/*`). Numeric drift with a
   plausible cause in the PoB changelog means **re-baselining**, with an owner decision for each case. Never loosen
   an Item Check rule to make a test green.
6. Only when everything passes plus the hand checks below: bump `SUPPORTED_POB_HEAD`, `TESTED_POB_VERSION` and
   `ops/compatibility.json` together, then the "Tested engine revision" in `docs/POB2_ENGINE_CONTRACT.md`.
   The nightly real-PoB CI follows `TESTED_POB_VERSION` (it fetches tag `v<version>`), so the bump moves CI to the
   new release too.
7. Filter data: regenerate the snapshot from the new PoB with `filters/snapshot_tools.py` (`build` → `validate` →
   `diff` → `accept`) and check `breaking()`. Refresh `poe2_native_base_evidence.json` and `coverage_audit`
   classes from PoE2DB by hand, as the earlier FILTER tasks did. Run `scripts/filter_native_preflight.py`,
   `scripts/filter_style_coverage.py` and `python -m pytest tests/test_filter08d_data.py`.

**Hand checks (real client, 1.0)**

* Item Check on: a new sword (one-handed and two-handed), a trap weapon, a new unique, a rare with a rune-socketed
  mod, a body armour (control). Expect a normal verdict, or the **"Item base not recognized"** card. Never a silent
  "no change".
* Analyze Build on one Duelist and one Shadow build exported from the new PoB, and on one old 0.5 build.
* Settings → Path of Building: version shown, Reconnect works after the PoB update.
* Filter: generate, load in the client, walk Act 1. Unknown bases should be visible with the generic style.

**Collecting new Copy Item fixtures (no real player names)**

* Copy items only from **your own** stash or inventory with Ctrl+C. Item text has no account or character name. Do
  **not** copy from trade listings or whispers, because they carry seller names and notes.
* Before saving, remove any `Note:` line and any line that is not item text. Rare item names are random and fine.
* Name files by content (`v1_0_one_hand_sword_rare_01.txt`), never by character or account. Keep provenance in the
  fixture manifest as a neutral source ID (e.g. `owner-capture-2026-12-11`), following the "no real handles" rule.
* Builds for the corpus: build them yourself in PoB, or use only public sources that are already allowed in
  `docs/BUILD_CORPUS_SOURCES.md`. Before committing, remove the `<Import>` attributes `lastAccountHash` and
  `lastCharacterHash`, plus any account or character name in notes or titles.
* Before committing, run `python -m exilelens.ops.leak_scan source .` (the same as CI) and
  `python -m exilelens.ops fixture-audit`.

---

## C. Proposed code changes

### Implemented here (low risk, wording or routing only; tests in `tests/test_poe2_1_0_readiness.py`)

* **C1 — DONE. PoB boot failure names the version mismatch.** New `TESTED_POB_VERSION` (`src/exilelens/__init__.py`).
  New `config.pob_version_mismatch_note()` reads `manifest.xml` safely and returns "" when the version is unknown or
  equal. `EvaluationController._on_engine_boot_result` appends the note **only for `PobBootFailed`**. Path and
  revision errors keep their own text. The EL-POB-002 recovery text now adds "If you just updated PoB, check for an
  ExileLens update."
* **C2 — DONE. Unknown base gets a titled explanation.** New `items/unknown_base.py`. `_on_worker_finished` turns
  `ITEM_UNSUPPORTED "item base type could not be resolved"` into the title "Item base not recognized" with
  "…update Path of Building and restart ExileLens". It is still refused and still recorded as EL-CHK-004.
  Flask/jewel refusals and localized clipboards are unchanged.
* **C3 — DONE. The trade-site link never substitutes Standard.** `official_trade_site_url(league="")` with no
  league opens the site's own default league. `market_page` passes `settings.market_league`. The URL is opened in the
  browser only, with no request from ExileLens. *Hand-check on day 1 that the league-less URL lands on the challenge
  league.*

### Implemented after review (owner asked: P1, P3, P4, P5, P7)

* **P1 — DONE. "Untested PoB version" note on a successful boot.** `ui/health.py` keeps PoB "Connected" (ok) and
  adds `pob_version_mismatch_note()` as the detail. Settings → Path of Building shows it under the status. The
  header tooltip carries it, but the header itself never turns into a warning. Diagnostics gains "Tested version:
  0.23.1". There is no Item Check marker.
* **P4 — DONE. Mod lines PoB did not understand are counted.** The bridge `item_summary` adds `unparsed_mod_lines`:
  enchant, rune, implicit and explicit lines that carry PoB's own `extra` marker (shown red in PoB). `evaluation.py`
  copies it to `comparison["candidate_unparsed_mod_lines"]`. `_unsupported_or_unmodeled` adds
  `POB_UNPARSED_MOD_LINES` "N mod line(s) on this item not understood by your Path of Building; their effect is not
  counted, so the value may be understated". The reason shows in More Info → "CONDITIONAL / UNMODELED". It is **not** a
  quality reason, so quality, score and verdict are unchanged. Real-PoB test:
  `tests/integration/test_poe2_1_0_unparsed_mod_lines_real_pob.py` (a fixture ring gives 0; the ring plus one invented
  line gives 1 and the note).
* **P7 — DONE.** The `ops/compatibility.json` `pob.source` text now says that only a git checkout is refused at another
  revision, and that installer and portable installs are accepted at any version, with the P1 note. `validate-manifest`
  returns `ok`. Record `game.version` once 1.0 is verified.
* **P5 — SKIPPED (no data).** Settings store only `filter_directory` (Documents\My Games\Path of Exile 2), not the
  game install folder, so `detect_client_version()` still has no exe to read. Until a game-folder setting exists, use
  `EXILELENS_POE2_VERSION=1.0…` on day 1 (runbook).
* **P3 — DONE in the UF worktree (`ExileLens-upgrade-finder`, uncommitted, mixed into its WIP).** No silent "Standard":
  * `upgrade_context()["league"]` comes from the resolver only (pinned > character > build > saved > cached active).
  * `service.DEFAULT_LEAGUE = ""`. `compose_search` builds no URL without a league and returns `needs_league`.
  * The Upgrades page header has a picker: "Auto-detect" (shows what it resolved) plus the known leagues
    (`LeagueCatalog.selectable_leagues()`: the cached list plus Standard and Hardcore). A pinned league that is no
    longer listed stays as "(not currently available)".
  * The choice is saved in the same `market_league` / `market_league_mode` settings as the hidden Settings row
    (`set_upgrade_league`).
  * With no league, "Open on trade site" and "Copy link" are disabled and the page says "Choose a trade league at the
    top of the page".
  * Tests: `tests/test_uf_trade_league.py`.
  * Limit: while the market is blocked, the league list is not refreshed, so the new 1.0 league appears only if it is
    in the cache. P2 (enter a name by hand) would close that gap.

### Proposed (need an owner decision or a real-PoB check)

* **P2 — League from the player's PoB builds (done 2026-12-05, owner: chosen from a list, no free text, auto).**
  PoB writes the league of an imported character into the build file (`<Import lastLeague>`, `Classes/ImportTab.lua`).
  `price_check/build_league.py` reads it from the loaded build (local file only, cached per file revision); SSF leagues
  and malformed names are ignored. Auto-detect resolves to it (`resolve_market_league` source `build`, after a PINNED
  choice and before the saved league; since MK-04 the result is kept in `market_league_detected`, never in the player's
  own `market_league`), and every league seen joins the picker list (`LeagueCatalog.observed`, newest
  first, at most 6, saved as `market_league_observed`). A league missing from a fresh live list has ended and is
  ignored; an old cache cannot hide the new league. The Upgrades picker shows "Auto-detect (<league>, from your PoB
  build)". Launch day: the player imports their 1.0 character into PoB once, and the league is there. A build without
  an import (share code, hand-made) still needs a choice from the list. Tests: `tests/test_p2_build_league.py`.
* **P6 — Socketable suffix list (LOW).** When 1.0 Copy Item samples exist, extend `_RUNE_TAG_RE` in
  `socket_normalize.py` and `market_mod.py` with any new socketable suffix, backed by a captured fixture.
