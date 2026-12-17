# ExileLens 1.2.0

Build-aware item analysis for Path of Exile 2. Item Check compares the item you hover against your selected Path of Building for Path of Exile 2 build and shows an upgrade, downgrade, sidegrade or uncertain verdict in an overlay.

## What changed since 1.1.6

- **One Build page.** Analyze Build and Upgrades are now one entry in the side rail, **Build**, with two tabs. **Summary** shows what to fix first and where to look. **Slots & upgrades** lists every slot with what its item gives now and how much room a better one has. After an analysis, the slot check starts on its own.
- **Build at a glance.** Summary opens with charts: resistances against the cap and the largest hit you survive per damage type, what moves your build, and how your main skill's damage splits. Slots & upgrades shows what each equipped item gives, measured in Path of Building.
- **One Item Check verdict.** The headline, the best slot, the profiles and the badges now always agree. Resistances below the cap are weighed by how much is missing, chaos resistance is weighed on its own, and an item is NOT VIABLE when your mana no longer covers 95% of a skill's cost.
- **Every weapon set.** Item Check compares a weapon in every weapon set of your build. The main set's result shows at once; the Set I, II and III tabs on the left of the tooltip fill in a moment later, and the set where the item does best is marked. Tree Tools and the tree overlay say which weapon set their values are for, mark weapon-set passives I, II and III, and show a selected passive's value in each set.
- **Split Personality.** Item Check now checks Split Personality sockets. When a candidate jewel unallocates passives, the overlay says how many.
- **Analyze Build measures weapons.** The weapon slots and the off-hand are now measured too, with tests that change the weapon itself.
- **Steadier Path of Building connection.** Restarting Path of Building and testing the connection no longer freeze the window. If a build stops the Path of Building worker, ExileLens restarts it with the last build that loaded. A notice says when your Path of Building version differs from the one ExileLens targets. One copy of ExileLens runs per Windows user.
- **Item Check errors you can see.** When Shift+C cannot read an item, the overlay says why. An overlay you closed stays closed.
- **Loot filters.** Broad Hide rules only apply where they are safe, a filter file you edited is not overwritten, the campaign can be previewed, and the filter page names the connected build.
- **Upgrades.** Auto-detect no longer replaces the league you picked, and the minimum a listing must beat is one a real item can reach.
- **Updates and support.** A failed update check says why and keeps an update that was already downloaded. Patreon linking shows the same code in the app and in the browser. A support package may wait at the service for up to 7 days when many arrive on one day; the app says so.
- **Supporter perks.** Patreon supporters can have every Item Check open with More info already expanded. Turn it on under Settings, Updates, **Supporter perks**, next to the seamless update switches.
- **The clipboard notice shows once more.** It now says that items you copy are checked automatically.

Everything from 1.1.6 is included: Path of Building 0.26.0 and the 1.0 bases in loot filters. From 1.1.5: Copy Item on the in-game market or the trade site opens Item Check again, and Item Check names a non-English game client. From 1.1.4: loot filters that load in Path of Exile 2 1.0 again. From 1.1.3: the Path of Exile 2 1.0 passive tree and no false NOT VIABLE for item-granted skills.

## Installation

1. Install [Path of Building Community for Path of Exile 2](https://github.com/PathOfBuildingCommunity/PathOfBuilding-PoE2) if you do not have it yet.
2. Download **ExileLens-v1.2.0-win64.zip** below, extract the whole folder and run **ExileLens.exe**.
3. On first launch, pick your Path of Building installation and a saved build.

If Windows shows "Windows protected your PC", choose **More info → Run anyway**. ExileLens is not signed with a paid code-signing certificate; download it only from this GitHub page.

Already on 1.0.0 or a 1.1 version? Use **Settings → Updates → Check for updates** instead.

Versions 1.1.0 and 1.1.1 could send an Upgrades search to the trade site themselves when you clicked "Find and check 20 listings" or "Open on trade site". 1.1.2 turned that off. Until you update, set the Windows environment variable `EXILELENS_TRADE2=0` and restart ExileLens, or do not use those two buttons.

This product isn't affiliated with or endorsed by Grinding Gear Games in any way.

## Known limitations

- **Build (Summary and Slots & upgrades) and Loot Filters are Experimental.** ExileLens does not show prices; the trade site shows them in your browser. Generated loot filters pass offline checks; select or reload the filter in PoE2 yourself.
- Some Path of Exile 2 mechanics are not fully modeled by Path of Building or ExileLens, so some results are partial or `UNCERTAIN`.
- Jewels that change passive-tree connectivity cannot be evaluated.
- Your Path of Building build is the comparison baseline, not your live in-game gear.

## Feedback

Discord: https://discord.gg/4jrhBbSwEn

Bug reports: **Diagnostics → Report an issue** (GitHub) with reproduction steps and copied diagnostics.
