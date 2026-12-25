# ExileLens 1.2.4

Build-aware item analysis for Path of Exile 2. Item Check compares the item you hover against your selected Path of Building for Path of Exile 2 build and shows an upgrade, downgrade, sidegrade or uncertain verdict in an overlay.

## What changed since 1.2.3

- **Loot filters load again.** Path of Exile 2 renamed the item base Runemastered Torment Jacket and refused every filter made by ExileLens with "No base types found exactly matching". The filter data is now up to date and also knows the 25 bases that are new in Path of Building 0.28.0.
- **Path of Building 0.28.0.** ExileLens now supports the new Path of Building release, which names shields and quarterstaves differently. With ExileLens 1.2.3 or older, Path of Building 0.28.0 leaves the **Slots & upgrades** search for shields and quarterstaves almost empty, and the Build page treats a shield as a second weapon.
- **Shield names in the in-game search.** **Copy in-game search** now uses the shield class the game shows, such as Targes or Tower Shields.

**Using an ExileLens loot filter?** Updating the app does not change the filter file in your game folder. Open **Loot Filters** and press **Generate & install** again, then refresh the item filter in the game.

**Coming from 1.2.0 or older?** Update Path of Building to 0.27.0 or newer, select your campaign quest rewards on the passive tree there and save the build. Path of Building does not convert builds you saved before, so without this your stats are too low.

Everything from 1.2.3 is included: Copy in-game search, and Automatic sync for Patreon supporters.

## Installation

1. Install [Path of Building Community for Path of Exile 2](https://github.com/PathOfBuildingCommunity/PathOfBuilding-PoE2) if you do not have it yet.
2. Download **ExileLens-v1.2.4-win64.zip** below, extract the whole folder and run **ExileLens.exe**.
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
