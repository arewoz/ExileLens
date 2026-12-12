# ExileLens 1.1.4

Build-aware item analysis for Path of Exile 2. Item Check compares the item you hover against your selected Path of Building for Path of Exile 2 build and shows an upgrade, downgrade, sidegrade or uncertain verdict in an overlay.

## What changed since 1.1.3

- **Loot filters load in Path of Exile 2 1.0 again.** 1.0 removed 47 older bases, such as Ancient Greatblade, Mail Coat and Steeltoe Boots, and refuses a whole filter that still names one, falling back to the default look. Generated filters no longer name them. Generate and save your filter again after updating.
- **Fix:** after Save or Not now on the "Help improve ExileLens?" card, the Overview page stopped updating and, with error reports on, sent an error on every refresh. It now updates as before.

Everything from 1.1.3 is included: Path of Building 0.25.0 support with the Path of Exile 2 1.0 passive tree, Change build opening your PoB builds folder, no false NOT VIABLE for item-granted skills, loot filter data from PoB 0.25.0 and expected refusals kept out of error reports.

Items with bases that are new in Path of Exile 2 1.0, such as Bastard Sword, show "Item base not recognized" until Path of Building ships the 1.0 item data.

## Installation

1. Install [Path of Building Community for Path of Exile 2](https://github.com/PathOfBuildingCommunity/PathOfBuilding-PoE2) if you do not have it yet.
2. Download **ExileLens-v1.1.4-win64.zip** below, extract the whole folder and run **ExileLens.exe**.
3. On first launch, pick your Path of Building installation and a saved build.

If Windows shows "Windows protected your PC", choose **More info → Run anyway**. ExileLens is not signed with a paid code-signing certificate; download it only from this GitHub page.

Already on 1.0.0, 1.1.0, 1.1.1, 1.1.2 or 1.1.3? Use **Settings → Updates → Check for updates** instead.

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
