# Upgrade Finder: judging real listings (plan, 2026-12-06)

Status 2026-12-09: Track B is DISABLED. It shipped in 1.1.0 and 1.1.1 and is off since the GGG compliance audit of
2026-12-09: `market_policy.UPGRADE_LISTINGS_AUTHORIZED = False`, the "Find and check 20 listings" button is hidden and
"Open on trade site" opens the plain link in the player's browser. `/api/trade2/*` is not in GGG's API Reference or Data
Exports, and nothing in this repository establishes permission to call it (the same finding as R5-A, section A1 of
`R5-MARKET-INTELLIGENCE-PLAN.md`). The code stays, dormant, until GGG documents or authorizes the access. Track A (the
active search judging copied items) is unchanged; a copied item is now read on the "check copied item" shortcut.

Earlier status: Track B IMPLEMENTED 2026-12-06 after the owner's decisions (below), uncommitted, not yet run against the live
site. Track A turned out to exist already: the active search (UF-02) judges every item copied while it is open.

Owner decisions (2026-12-06):

1. Track B, for the Upgrades tab only. `market_policy.LIVE_TRADE2_AUTHORIZED` stays `False`, so price check is
   unchanged; the Upgrades tab has its own gate, `upgrade.listings.upgrade_listings_access`.
2. Consent is the click itself: one bounded run per click of "Find and check 20 listings", no stored consent, no
   background requests.
3. User-Agent: `ExileLens/<version> (upgrade-finder; +https://github.com/arewoz/ExileLens)`.

What was built:

| Part | Where |
|---|---|
| Gate (no-network build, `EXILELENS_UPGRADE_LISTINGS=0`, pytest) and client with the Upgrades User-Agent | `src/exilelens/upgrade/listings.py` |
| Search, narrowing of a clipped search (minimum raised halfway to the best listing's sum, never lowered), fetch of the best 20 | `find_listings` |
| Listing JSON to Copy Item text (class from the search category, quality and defences, sockets, rune / implicit / explicit / fractured / desecrated lines, Corrupted, price as `Note:`) | `listing_text` |
| Network thread, then one ordinary Item Check per listing on the PoB lane; results join the active search like copied items | `EvaluationController.fetch_upgrade_listings` and the `_on_upgrade_listing*` handlers |
| Button, status line and helper on the slot page | `ui/upgrades_page.py`, `upgrade/view.py` |
| Privacy wording | `PRIVACY.md`, `README.md` |
| Fix found on the way: the shared trade2 body check dropped the `weight` group's `min`, so the minimum would never have reached the site | `price_check/trade2_query_validation.py` |

First live click (owner, 2026-12-06, Gloves): the search came back HTTP 400 and nothing was checked, so the listings
the owner saw were the trade site's own list, not Item Check results. The 27-filter search is too big for a search
without an account (the site answers "Query is too complex"; its limit is lower signed out and moves with load). Fix:
`find_listings` now cuts the weighted group to its heaviest half and searches again, at most `MAX_SHRINKS` times; the
resistance/attribute floors stay, the minimum goes (it was the current item's score over every stat), and the status
line says how many stats were searched. Any other rejection now shows the site's own message.

Second click (same evening): still refused at every step, the last one 4 weighted stats plus the pseudo cold-resistance
floor. The other PoB-based tool sends only the weighted group (no floors; resistances it still needs get extra weight)
and steps down 30, 15, 10, 7, 5, 3 stats, remembering the size the site took. ExileLens now steps down `SIZE_STEPS`
(10 with floors, 5 with floors, 5 without, 3 without), drops the floors only last (Item Check's `RES_CAP_LOST` still
flags a listing that loses a cap) and remembers the step for the rest of the app run.

Owner request (same evening): open the trade site sorted by Sum by default. A `?q=` link loses the sort, a stored
search keeps it (Path of Building and the other tool open `trade2/search/poe2/<league>/<id>`). "Open on trade site" now
sends the search once (`listings.open_search`, same steps down) and opens the stored search; any failure opens the plain
link and says to click Sum. PRIVACY.md and README.md say so.

Checks: fake-transport tests (`tests/test_uf_live_listings.py`, conftest refuses real connections from it); synthetic
listings through the real Item Check on the owner build (Gloves): keeps cold = MINOR UPGRADE, no cold = MINOR
DOWNGRADE. NOT checked: a live request (the owner's first click is the first one), the Qt page on screen.

The sections below are the plan as written before the decisions.

## Why

The Upgrades tab builds a weighted trade search from Path of Building's own generator (`TradeQueryGenerator`), with hard
floors for the resistances and attributes the current item holds and a minimum of "current score + margin". The weighted
sum is linear; Item Check is not (saturating contributions, EHP about 0.86 x damage, max hit, the `RES_CAP_LOST`
guardrail). So a listing high in the weighted sum can still be a sidegrade in Item Check. The owner report
"it finds items, but they are not upgrades" (2026-12-06) comes from that gap plus the price sort of `gzip` links.

Another PoB-based upgrade tool closes the gap by judging every listing: it searches, fetches the top listings and runs
each one through Path of Building. Ideas only; its code is GPL-3.0 and is not copied.

What was tried and kept or reverted on 2026-12-06:

| Change | Result |
|---|---|
| Minimum = current score + "Better by at least" (default +5 %) | Kept |
| `q` link form, which carries the `Sum` sort | Kept, M1b still has to confirm the site keeps the order |
| Resistances only weighted up, no hard floor (the other tool's approach) | Reverted: 8 of 8 synthetic gloves below the cold floor were MINOR DOWNGRADE in Item Check, 5 of 6 that kept it were upgrades |

## Track A: judge listings the player copies (no network, can start now)

The player opens the search link as today, clicks the trade site's copy button on the listings that look good, and
ExileLens judges and ranks them for the slot. No request to the trade site leaves ExileLens.

1. **Candidates panel** on the slot page, under the search link: "Paste a listing" button. It reads the clipboard once
   on click (no clipboard monitoring), parses the item text with the existing Copy Item parser and refuses texts whose
   item class does not fit the slot.
2. **Batch judgement** in the worker: `engine.evaluate_item_variants([slot], item_raws)` measures several items in one
   PoB transaction with one baseline and a verified restore. Add a thin `evaluate_items_for_slot` that turns each result
   into the same verdict Item Check shows (profile, guardrails, `RES_CAP_LOST`), so the ranking is Item Check's, not the
   weighted sum. To check: that `items.evaluation.evaluate_item` can take a precomputed slot result without a second run.
3. **Ranking**: verdict band first (upgrade, sidegrade, downgrade), then rating. Each row shows the verdict, the
   damage / EHP change, any guardrail ("Loses your cold resistance cap") and the price the player pasted with it, if
   the copied text has one.
4. **Privacy**: item texts stay in memory for the session, are never logged or saved; the list clears when the build or
   slot changes.
5. **Tests**: unit tests on parsing, slot fit and ranking with recorded evaluation results; one real-PoB integration
   case (Gloves, the cold-floor build) run alone, per `exilelens-pob-measure`.
6. **Hand check** (owner): the trade site's copy button gives text the Copy Item parser accepts (PoE2 trade2, one
   rare, one with a rune socket).

Cost: about 2 to 3 days. It fixes the "is this really an upgrade" question exactly, but the player still picks which
listings to copy.

## Track B: fetch and judge listings automatically (blocked by policy)

What the other tool does, mapped onto ExileLens' existing market code. Only if the owner decides to change the policy.

1. **Gate**: `resolve_market_access` must return AVAILABLE: market prices opted in with recorded consent
   (`MARKET_CONSENT_VERSION`), and `LIVE_TRADE2_AUTHORIZED = True`. Today the constant is `False` because the trade2
   website API is not part of GGG's documented API (see `market_policy.py` and `docs/R5-MARKET-INTELLIGENCE-PLAN.md`).
   Flipping it is the owner's decision and reverses the R5-A decision.
2. **Search**: `Trade2Client.search(league, body)` with the body the tab already composes (weights, hard floors, minimum,
   `sort: statgroup.0 desc`). Anonymous only: no POESESSID, no login, no session capture. The shared rate-limit state
   and policy registry apply; the client already honours `Retry-After` and the `X-Rate-Limit-*` headers.
3. **Narrowing**: if the search returns more than 10,000 results raise the minimum, if fewer than 20 lower it toward
   PoB's default (half the current score), at most 3 searches per slot. Never below the hard floors.
4. **Fetch**: the top 20 ids (`MAX_FETCH_IDS_PER_SEARCH`), two batches of 10 (`FETCH_BATCH_SIZE`), cached for 120 s.
5. **Judge**: listing JSON to item text with the existing `_item_raw_from_trade2` (move it to a shared helper), then the
   Track A batch judgement. Rank as in Track A, with the listed price.
6. **UI**: "Find and check listings" button next to the link, a progress line ("Checking 12 of 20 listings"), a clear
   "Market lookups are off" state when the gate says no, and the link stays as the fallback.
7. **Identification**: the User-Agent format GGG expects is unresolved (`USER_AGENT` says "live provider disabled").
   It needs a decision before any request.
8. **Tests**: recorded fixtures only (sanitised per `exilelens-fixture-sanitize`); a test that no request is made while
   the gate is closed. No live canary from agents.

Cost: about 4 to 6 days on top of Track A, plus the policy decision. Risks: the trade2 API is undocumented, so it can
change or block without notice; rate limits make one slot take tens of seconds; terms-of-use exposure is the owner's
call.

## Optional: align the weights with Item Check

`MODE_STAT_RATIOS` uses PoB's 1.0 damage / 0.5 EHP for Stronger build. Item Check's BALANCED profile weighs EHP about
0.86 x damage per percent. Using the active value profile's ratio would make the search order closer to Item Check's.
The 2026-12-06 check (6 cap-keeping gloves) was too small to show a clear gain, so it needs a larger sample before it
changes. Independent of Tracks A and B.

## Owner decisions

1. Start Track A now?
2. Track B: change the market policy (`LIVE_TRADE2_AUTHORIZED`) for the Upgrades tab, or keep it blocked?
3. If Track B: the User-Agent / identification wording and whether it is opt-in per search or per session.
4. The value-profile ratio experiment: run it on a larger sample or drop it.
