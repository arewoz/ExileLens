# ExileLens 1.1.0

Build-aware item analysis for Path of Exile 2. Item Check compares the item you hover against your selected Path of Building for Path of Exile 2 build and shows an upgrade, downgrade, sidegrade or uncertain verdict in an overlay.

## What changed since 1.0.0

- **Upgrades (Experimental).** Pick a gear slot and ExileLens builds a search for the official trade site, weighted by what your build gains from each stat. Choose between a stronger build and fixing gaps such as uncapped resistances, see which slots are worth upgrading, and try a smaller search when the full one finds nothing. The search opens in your browser; ExileLens itself never contacts the trade site.
- **Copied trade items are checked for you.** While an Upgrades search is active, items you copy from the trade site are checked against your build and grouped by the Item Check verdict.
- **Trade league from your PoB build.** Upgrades uses the league of the character you imported into Path of Building and remembers it in the league list, so a new league works without any setup. You can still pick another league from the list.
- **Sync with PoB2.** Overview, Settings and the tray reload your saved PoB2 build for free. If a save is incomplete, the previous valid build stays. Supporters can turn on Automatic PoB Sync (off by default) to reload whenever the build is saved.
- **Copy Item from the browser.** Item Check also runs on items copied with the trade site's Copy Item button; Path of Exile 2 no longer has to be in front.
- **Ready for game and PoB updates.** A different Path of Building version is named in Diagnostics, an item base ExileLens does not know yet gets a plain explanation, and More Info shows how many mod lines Path of Building could not read. Verdicts are unchanged.
- **Ready for Path of Exile 2 1.0.** Item Check and Loot Filters know the 1.0 item changes: Targes, the renamed Bladed Spear and 50% quality. Path of Building has no 1.0 passive tree yet, so an attribute requirement it calls unmet is a warning to check in game, no longer NOT VIABLE.
- **Campaign characters measured fairly.** Below endgame, items are measured against enemies of your character's level, and resistances use the campaign penalty for your level instead of the endgame -60%. Upgrades only searches for items you can equip. A new **My PoB config** enemy setting (Settings and tray) keeps the enemy you configured in Path of Building.
- **Works with newer Path of Building releases** (after 0.23.1).
- **Fix:** damage is measured when an item adds or removes a small ailment chance; an item that breaks a requirement of other gear or gems now says "Breaks requirement" instead of "Can't equip"; gold piles in loot filters keep their label but no longer get a minimap icon.
- **Fix:** trade searches never fall back to the Standard league silently.

## Installation

1. Install [Path of Building Community for Path of Exile 2](https://github.com/PathOfBuildingCommunity/PathOfBuilding-PoE2) if you do not have it yet.
2. Download **ExileLens-v1.1.0-win64.zip** below, extract the whole folder and run **ExileLens.exe**.
3. On first launch, pick your Path of Building installation and a saved build.

If Windows shows "Windows protected your PC", choose **More info → Run anyway**. ExileLens is not signed with a paid code-signing certificate; download it only from this GitHub page.

Already on 1.0.0? Use **Settings → Updates → Check for updates** instead.

## Known limitations

- **Upgrades, Loot Filters and Analyze Build are Experimental.** ExileLens does not show prices; the trade site shows them in your browser. Generated loot filters pass offline checks; select or reload the filter in PoE2 yourself.
- Some Path of Exile 2 mechanics are not fully modeled by Path of Building or ExileLens, so some results are partial or `UNCERTAIN`.
- Path of Building does not have the Path of Exile 2 1.0 passive tree yet, so stats from passives, including attributes, can differ from the game until it does.
- Jewels that change passive-tree connectivity cannot be evaluated.
- Your Path of Building build is the comparison baseline, not your live in-game gear.

## Feedback

Discord: https://discord.gg/4jrhBbSwEn

Bug reports: **Diagnostics → Report an issue** (GitHub) with reproduction steps and copied diagnostics.
