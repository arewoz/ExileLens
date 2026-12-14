# ExileLens 1.1.6

Build-aware item analysis for Path of Exile 2. Item Check compares the item you hover against your selected Path of Building for Path of Exile 2 build and shows an upgrade, downgrade, sidegrade or uncertain verdict in an overlay.

## What changed since 1.1.5

- **Path of Building 0.26.0.** ExileLens now targets Path of Building 0.26.0, which adds the Path of Exile 2 1.0 item data. **Update Path of Building to 0.26.0 or newer**, then restart ExileLens. With an older Path of Building, items with bases that are new in 1.0, such as Bastard Sword, show "Item base not recognized".
- **Loot filters know the 1.0 bases.** Loot filter base data now comes from Path of Building 0.26.0, so generated filters cover the new 1.0 bases, such as Bastard Sword. Generate and save your filter again after updating.
- **Clearer Item Check error when the game runs as administrator.** When Shift+C gets no item text and Path of Exile 2 or Steam runs as administrator while ExileLens does not, "Could not read hovered item." now says so. Start both the same way, both as administrator or both normally.

Everything from 1.1.5 is included: Copy Item on the in-game market or the trade site opens Item Check again, and Item Check names a non-English game client. From 1.1.4: loot filters that load in Path of Exile 2 1.0 again and the Overview fix after the "Help improve ExileLens?" card. From 1.1.3: the Path of Exile 2 1.0 passive tree, Change build opening your PoB builds folder and no false NOT VIABLE for item-granted skills.

## Installation

1. Install [Path of Building Community for Path of Exile 2](https://github.com/PathOfBuildingCommunity/PathOfBuilding-PoE2) if you do not have it yet.
2. Download **ExileLens-v1.1.6-win64.zip** below, extract the whole folder and run **ExileLens.exe**.
3. On first launch, pick your Path of Building installation and a saved build.

If Windows shows "Windows protected your PC", choose **More info → Run anyway**. ExileLens is not signed with a paid code-signing certificate; download it only from this GitHub page.

Already on 1.0.0, 1.1.0, 1.1.1, 1.1.2, 1.1.3, 1.1.4 or 1.1.5? Use **Settings → Updates → Check for updates** instead.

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
