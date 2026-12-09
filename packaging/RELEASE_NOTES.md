# ExileLens 1.1.2

Build-aware item analysis for Path of Exile 2. Item Check compares the item you hover against your selected Path of Building for Path of Exile 2 build and shows an upgrade, downgrade, sidegrade or uncertain verdict in an overlay.

## What changed since 1.1.1

- **ExileLens no longer contacts the trade site.** "Find and check 20 listings" is removed and "Open on trade site" opens the search link in your own browser. The trade site's web interface is not part of what Grinding Gear Games offers to third-party tools, so ExileLens stops using it.
- **Check copied item (Alt + Shift + C).** After Copy Item on a trade listing, press the shortcut and ExileLens checks that item. One press reads the clipboard once and sends nothing to the game. You can change the shortcut in Settings → Hotkey.
- **Copied items are no longer checked automatically.** ExileLens used to watch the clipboard while it ran. That is now off by default. If you prefer the old behaviour, turn on Settings → Hotkey → Check copied items automatically.
- **"How ExileLens works with Path of Exile 2".** A short page at the first start says what ExileLens reads and the one input it sends (one Ctrl+C per Item Check press). You can open it again from Settings → Hotkey → What ExileLens reads.
- **Less in the log.** The log no longer records the names of items you copy or the keys pressed before an Item Check. Support packages remove such lines from older logs.
- **Fix:** one Item Check press reads the clipboard once. Before, a copy that was not an item could be read a second time.

## Installation

1. Install [Path of Building Community for Path of Exile 2](https://github.com/PathOfBuildingCommunity/PathOfBuilding-PoE2) if you do not have it yet.
2. Download **ExileLens-v1.1.2-win64.zip** below, extract the whole folder and run **ExileLens.exe**.
3. On first launch, pick your Path of Building installation and a saved build.

If Windows shows "Windows protected your PC", choose **More info → Run anyway**. ExileLens is not signed with a paid code-signing certificate; download it only from this GitHub page.

Already on 1.0.0, 1.1.0 or 1.1.1? Use **Settings → Updates → Check for updates** instead.

Versions 1.1.0 and 1.1.1 could send an Upgrades search to the trade site themselves when you clicked "Find and check 20 listings" or "Open on trade site". This release turns that off. Until you update, set the Windows environment variable `EXILELENS_TRADE2=0` and restart ExileLens, or do not use those two buttons.

This product isn't affiliated with or endorsed by Grinding Gear Games in any way.

## Known limitations

- **Upgrades, Loot Filters and Analyze Build are Experimental.** ExileLens does not show prices; the trade site shows them in your browser. Generated loot filters pass offline checks; select or reload the filter in PoE2 yourself.
- Some Path of Exile 2 mechanics are not fully modeled by Path of Building or ExileLens, so some results are partial or `UNCERTAIN`.
- Path of Building does not have the Path of Exile 2 1.0 passive tree yet, so stats from passives, including attributes, can differ from the game until it does.
- Jewels that change passive-tree connectivity cannot be evaluated.
- Your Path of Building build is the comparison baseline, not your live in-game gear.

## Feedback

Discord: https://discord.gg/4jrhBbSwEn

Bug reports: **Diagnostics → Report an issue** (GitHub) with reproduction steps and copied diagnostics.
