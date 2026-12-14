# ExileLens 1.1.5

Build-aware item analysis for Path of Exile 2. Item Check compares the item you hover against your selected Path of Building for Path of Exile 2 build and shows an upgrade, downgrade, sidegrade or uncertain verdict in an overlay.

## What changed since 1.1.4

- **Copy Item opens Item Check again.** Clicking Copy Item on the in-game market or the trade site checks the item right away, as before 1.1.2. **Settings → Hotkey → Check copied items automatically** is on by default again, also for players updating from 1.1.2, 1.1.3 or 1.1.4. Turn it off there if you prefer to press Alt+Shift+C after Copy Item.
- **Non-English game client.** Item Check (Shift+C) on a game client in another language now says that ExileLens reads English item text and names the detected language. Before, it showed "Could not read hovered item." (EL-CHK-013) for every item. Switch the game language to English to check items.

Everything from 1.1.4 is included: loot filters that load in Path of Exile 2 1.0 again and the Overview fix after the "Help improve ExileLens?" card. From 1.1.3: Path of Building 0.25.0 support with the Path of Exile 2 1.0 passive tree, Change build opening your PoB builds folder and no false NOT VIABLE for item-granted skills.

**Update Path of Building to 0.26.0 or newer**, then restart ExileLens. Path of Building 0.26.0 adds the Path of Exile 2 1.0 item data. With an older Path of Building, items with bases that are new in 1.0, such as Bastard Sword, show "Item base not recognized". Loot filter base data inside ExileLens still comes from Path of Building 0.25.0, so generated filters do not name the new 1.0 bases yet.

## Installation

1. Install [Path of Building Community for Path of Exile 2](https://github.com/PathOfBuildingCommunity/PathOfBuilding-PoE2) if you do not have it yet.
2. Download **ExileLens-v1.1.5-win64.zip** below, extract the whole folder and run **ExileLens.exe**.
3. On first launch, pick your Path of Building installation and a saved build.

If Windows shows "Windows protected your PC", choose **More info → Run anyway**. ExileLens is not signed with a paid code-signing certificate; download it only from this GitHub page.

Already on 1.0.0, 1.1.0, 1.1.1, 1.1.2, 1.1.3 or 1.1.4? Use **Settings → Updates → Check for updates** instead.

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
