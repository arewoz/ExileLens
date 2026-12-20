# ExileLens 1.2.1

Build-aware item analysis for Path of Exile 2. Item Check compares the item you hover against your selected Path of Building for Path of Exile 2 build and shows an upgrade, downgrade, sidegrade or uncertain verdict in an overlay.

## What changed since 1.2.0

**Update Path of Building to 0.27.0, then check your quest rewards.** Path of Building 0.27.0 keeps campaign quest rewards (Spirit, life, resistances) on the passive tree and does not convert builds you saved before. Such a build is calculated without them, so its stats are too low. Select your quest rewards on the tree in Path of Building and save the build.

- **Missing quest rewards are named.** When your build has no quest rewards, Overview and Diagnostics say so and tell you what to do. ExileLens does not add them for you.
- **Path of Building 0.27.0.** ExileLens now targets this version, and the loot filter data comes from it.
- **Minion builds use Full DPS.** When two or more skill groups are included in Full DPS in Path of Building, Item Check, Analyze Build and Upgrades compare that total instead of a single minion. Results for these builds can differ from 1.2.0.
- **Sceptres.** A sceptre is compared only with the sceptre your build already has, no longer as a second one in the other hand. The minions it grants keep their supports, count and Full DPS setting in the comparison.
- **Open the window at startup.** A new switch under **Settings → Startup**. It is off by default: ExileLens starts in the system tray as before.
- **Text stays in the window.** Charts, page headers and the pinned item window no longer cut text or run past the right edge in a narrow window.
- **Fewer error reports.** A Shift+C that finds no item, and an update check that fails because of the network or GitHub, stay on your PC.
- **Campaign characters.** The resistance penalty follows the act levels Path of Building uses.

Everything from 1.2.0 is included: the Build page with charts, one Item Check verdict, a comparison in every weapon set, Split Personality sockets and weapon analysis.

## Installation

1. Install [Path of Building Community for Path of Exile 2](https://github.com/PathOfBuildingCommunity/PathOfBuilding-PoE2) if you do not have it yet.
2. Download **ExileLens-v1.2.1-win64.zip** below, extract the whole folder and run **ExileLens.exe**.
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
