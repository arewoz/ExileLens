# ExileLens 1.1.3

Build-aware item analysis for Path of Exile 2. Item Check compares the item you hover against your selected Path of Building for Path of Exile 2 build and shows an upgrade, downgrade, sidegrade or uncertain verdict in an overlay.

## What changed since 1.1.2

- **Works with Path of Building 0.25.0.** ExileLens is now tested against Path of Building 0.25.0, which has the Path of Exile 2 1.0 passive tree. Builds still on the 0.5 tree load and are checked as before, including their loadouts.
- **Change build opens your PoB builds.** Change build opens the folder where Path of Building saves builds. A game Build Planner `.build` file gets a plain explanation instead of "not valid XML", and a PoB connection that stopped restarts by itself when you change builds.
- **Fix:** a shield or weapon that grants the build's main skill, such as Raise Shield, is no longer called NOT VIABLE because the new item's skill starts without the build's supports.
- **Path of Building 0.25.0 changes:** PoB no longer counts the poison-sizing hit of skills that deal no hit damage, and calculates some ignites differently, so Item Check results for such builds can shift a little.
- **Loot filters:** base data comes from Path of Building 0.25.0 and includes the new Runeforged and Runemastered Quarterstaffs.
- **Error reports:** optional error reports no longer send Item Check refusals that are expected, for example an off-hand your weapons cannot be used with.

## Installation

1. Install [Path of Building Community for Path of Exile 2](https://github.com/PathOfBuildingCommunity/PathOfBuilding-PoE2) if you do not have it yet.
2. Download **ExileLens-v1.1.3-win64.zip** below, extract the whole folder and run **ExileLens.exe**.
3. On first launch, pick your Path of Building installation and a saved build.

If Windows shows "Windows protected your PC", choose **More info → Run anyway**. ExileLens is not signed with a paid code-signing certificate; download it only from this GitHub page.

Already on 1.0.0, 1.1.0, 1.1.1 or 1.1.2? Use **Settings → Updates → Check for updates** instead.

Versions 1.1.0 and 1.1.1 could send an Upgrades search to the trade site themselves when you clicked "Find and check 20 listings" or "Open on trade site". 1.1.2 turned that off. Until you update, set the Windows environment variable `EXILELENS_TRADE2=0` and restart ExileLens, or do not use those two buttons.

This product isn't affiliated with or endorsed by Grinding Gear Games in any way.

## Known limitations

- **Upgrades, Loot Filters and Analyze Build are Experimental.** ExileLens does not show prices; the trade site shows them in your browser. Generated loot filters pass offline checks; select or reload the filter in PoE2 yourself.
- Some Path of Exile 2 mechanics are not fully modeled by Path of Building or ExileLens, so some results are partial or `UNCERTAIN`.
- Item Check does not use a build's third weapon set yet.
- Jewels that change passive-tree connectivity cannot be evaluated.
- Your Path of Building build is the comparison baseline, not your live in-game gear.

## Feedback

Discord: https://discord.gg/4jrhBbSwEn

Bug reports: **Diagnostics → Report an issue** (GitHub) with reproduction steps and copied diagnostics.
