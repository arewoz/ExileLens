# ExileLens 1.2.2

Build-aware item analysis for Path of Exile 2. Item Check compares the item you hover against your selected Path of Building for Path of Exile 2 build and shows an upgrade, downgrade, sidegrade or uncertain verdict in an overlay.

## What changed since 1.2.1

- **Not enough Spirit.** Item Check now warns when an item takes Spirit that your minions or persistent skills need. It says how much is missing and rates the item a Sidegrade at most. Build Impact shows the Spirit change. When your build has no quest rewards in Path of Building, ExileLens asks you to check your Spirit in game instead.
- **Prospero's Coins.** Item Check compares an Assassin's coins with both coin slots and says which one to replace. Your build in Path of Building needs the passive **Prospero's Blade**. A coin modifier that Path of Building cannot calculate is not counted.
- **Slots & upgrades.** Stats that exist only on Bloodmarked items no longer count in the slot ranking and the trade search. The belt often looked like the slot with the most room because of them.
- **Weapon sets.** When Path of Building turns your main skill off for a weapon set and no other skill uses only that set, the tab of that set says so. Before, it could show a basic attack with 0 DPS.
- **Builds without items.** Item Check works again for a build that has no items equipped. In 1.2.0 and 1.2.1 every item ended with a message that the restored build does not match.
- **Window position.** Keeping a window on the screen could repeat until it ended in an error. It now stops after a few tries.

**Coming from 1.2.0 or older?** Update Path of Building to 0.27.0, select your campaign quest rewards on the passive tree there and save the build. Path of Building does not convert builds you saved before, so without this your stats are too low.

Everything from 1.2.1 is included: Path of Building 0.27.0, Full DPS for minion builds, sceptres compared one to one, and the switch to open the window at startup.

## Installation

1. Install [Path of Building Community for Path of Exile 2](https://github.com/PathOfBuildingCommunity/PathOfBuilding-PoE2) if you do not have it yet.
2. Download **ExileLens-v1.2.2-win64.zip** below, extract the whole folder and run **ExileLens.exe**.
3. On first launch, pick your Path of Building installation and a saved build.

If Windows shows "Windows protected your PC", choose **More info → Run anyway**. ExileLens is not signed with a paid code-signing certificate; download it only from this GitHub page.

Already on 1.0.0 or newer? Use **Settings → Updates → Check for updates** instead.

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
