# R3.0 — Local PoB Build Sync & Supporter Automation

## Product behavior

The existing Overview, Settings, tray and F5 refresh actions use **Sync with PoB2**. Manual synchronization is free. The selected local XML supplies equipment, gems, tree, configuration and loadouts; the existing capture pipeline preserves valid selected loadout/item-set choices and evaluation context. This is not a live character import. Builds without a linked local source retain their existing import workflow; automation explains that a saved local file must be linked first.

**Automatic PoB Sync — Supporter** is off by default, persisted as `automatic_pob_sync`, and described as: “Automatically refresh ExileLens whenever your linked PoB2 build is saved.” Eligibility is checked locally, including before an automatic read result can start a load. Expiry/unlink stops monitoring and drops pending automatic work, retaining the preference, active build and free manual action. An already admitted transaction finishes safely.

## Reused architecture

- `BuildSyncService` owns file observation and coalesces manual/automatic requests. Qt watches both the file and parent directory, reattaches after atomic replacement, and polls metadata every 500 ms as a fallback. A 450 ms quiet interval verifies stability before reading. No source file is written or moved by ExileLens.
- XML validation and SHA-256 run on a separate reader thread using the existing bounded stable reader. Requests wait for the existing serialized PoB lane to become idle before invalidating caches or starting a transaction; they check again after reading. Path epochs discard results from a former selection. Repeated requests collapse to the latest stable save.
- The immutable snapshot goes to the existing `load_build_async`/baseline-capture pipeline. Equal bytes bypass baseline generation changes, captures and cache invalidation. The engine acknowledges only file freshness while retaining its worker parse token, so the next Item Check also stays hot.
- A changed baseline invalidates the existing Item Check, offense, upgrade-path and Build Intelligence caches. Analyze Build remains explicit/lazy; the existing native report prewarm is preserved. Worker load or capture rejection restores the last-good bytes and captures the previous baseline before publishing READY. If restoration itself fails, the existing FAILED/recovery path remains authoritative.
- Missing/locked/invalid files retain a usable prior build and report failure. Monitoring retries every five seconds or sooner on a new save. Moving a file to another name requires selecting its new location; the watcher recovers when a file returns to the linked path.
- No network work was added to Shift+C, file observation or synchronization. No PoB UI automation, credential access, OAuth or GGG provider was added. The existing `BuildSourceRef`/`BuildRevision` boundary remains the future provider seam.

## Entitlements and deployment

The canonical capability is `automatic_pob_sync`, recognized by the existing signed-lease verifier and `PatreonLink.automatic_pob_sync_allowed`. `seamless_updates` alone does not grant it. Keys, device binding, expiry and test/frozen trust rules are unchanged.

The existing Worker policy already accepts capability names. Production activation requires an authorized policy update granting `automatic_pob_sync` to eligible members (and any intended existing creator overrides), followed by normal signed-lease refresh. This branch does **not** deploy or change the production policy and does not infer entitlement from a local boolean or Patreon UI state.

## Validation

Focused tests are in `tests/test_pob_build_sync.py`, the existing asynchronous-load/source-reliability suites, and `tests/integration/test_pob_build_sync_runtime.py`. They cover debounce, atomic replacement, unchanged content/caches, transactional load/capture rejection, locked/invalid/missing files, active evaluation and restore ordering, overlapping saves, selection changes, context preservation, persisted opt-in, settings controls and signed capability expiry/tampering.

The runtime smoke copies a public build to a temporary file, changes an equipped ring, verifies the real baseline Life increases, checks an unchanged save and subsequent real Item Check avoid reloading, and verifies an incomplete XML cannot replace READY state. It does not touch a player's build file or automate the PoB desktop UI.

Local validation evidence and any pre-existing regression failures are recorded in the delivery report; no packaging/release pipeline is required for this scoped change.

### Validation on 2026-11-30

- Final focused sync/load/source selection: **80 passed**. Two additional checks for a second Item Check during evaluation and polling when native watches are unavailable: **2 passed**.
- Real installed PoB2 runtime smoke: **1 passed**. The sandbox initially denied access to the runtime; the authorized local smoke then ran outside the sandbox, using only a temporary public build copy.
- Relevant application, entitlement, settings, analysis, filters and synchronization regression selection: **405 passed, 3 failed**. Two existing layout failures also reproduce on unchanged base `c078b33`: expired Patreon at 840×640 with 150% text size, and the card-stacking expectation at 720×560. The third is the Windows session-end sentinel with Qt's offscreen plugin; it also fails on the base and **passes separately with the native Windows plugin**. Existing assertions remain intact.
- Ruff undefined-name check, startup static check and `git diff --check`: **passed**. Settings and Overview captures at 980×720 were visually inspected.
- Independent review: **NOT RUN** because the Codex read-only sandbox provisioning service was unavailable. The owner instructed implementation to continue after this blocker; the primary implementer performed the final review.

Integration readiness: implementation and focused/runtime checks are complete. Integration uses the repository's required pull-request, smoke-check and squash-merge workflow; release publication is separate. Production Supporter activation still requires an authorized capability-policy grant. The two pre-existing layout failures remain visible regression limitations. Official character synchronization remains externally blocked as described in [ROADMAP.md](ROADMAP.md).
