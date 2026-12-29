# ExileLens 1.2.5

Build-aware item analysis for Path of Exile 2. Item Check compares the item you hover against your selected Path of Building for Path of Exile 2 build and shows an upgrade, downgrade, sidegrade or uncertain verdict in an overlay.

## What changed since 1.2.4

- **An expired certificate no longer blocks updates.** GitHub changed its security certificate on 26 December. On PCs where Windows still keeps an old, expired certificate from the same issuer, ExileLens then said "Couldn't reach GitHub" and could not update. This version handles that. It still checks every certificate and the signature of every update.
- **You can update Path of Building while ExileLens runs.** The next time your build is loaded, ExileLens notices the new version, restarts Path of Building in the background and loads your build with it. Before, every refresh could fail with "Build could not be loaded" until you restarted ExileLens.
- **Path of Building 0.28.1.** ExileLens is now tested with this release, and loot filter data comes from it.
- **Clearer error reports.** If you turned on error reports, a report about a failed Item Check now says which check failed.

**Do you see "Couldn't reach GitHub"?** Your version cannot download this update itself. Do it by hand once: quit ExileLens from the tray icon, download the ZIP below and extract it over your old folder. Your settings are kept. Later updates work in the app again.

**Coming from 1.2.3 or older and using an ExileLens loot filter?** The game refuses filters made by those versions. After the update, open **Loot Filters** and press **Generate & install** again, then refresh the item filter in the game.

**Coming from 1.2.0 or older?** Update Path of Building to 0.27.0 or newer, select your campaign quest rewards on the passive tree there and save the build. Path of Building does not convert builds you saved before, so without this your stats are too low.

## Installation

1. Install [Path of Building Community for Path of Exile 2](https://github.com/PathOfBuildingCommunity/PathOfBuilding-PoE2) if you do not have it yet.
2. Download **ExileLens-v1.2.5-win64.zip** below, extract the whole folder and run **ExileLens.exe**.
3. On first launch, pick your Path of Building installation and a saved build.

If Windows shows "Windows protected your PC", choose **More info → Run anyway**. ExileLens is not signed with a paid code-signing certificate; download it only from this GitHub page.

Already on 1.0.0 or newer? Use **Settings → Updates → Check for updates** instead. If that says "Couldn't reach GitHub", update by hand as described above.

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
