# ExileLens 1.1.1

Build-aware item analysis for Path of Exile 2. Item Check compares the item you hover against your selected Path of Building for Path of Exile 2 build and shows an upgrade, downgrade, sidegrade or uncertain verdict in an overlay.

## What changed since 1.1.0

- **Works with Path of Building 0.24.0.** Upgrades works again with Path of Building 0.24.0, and ExileLens is now tested against it. PoB still has no PoE2 1.0 passive tree, so 1.0 support stays partial.
- **NOT VIABLE still shows a verdict.** When an item is blocked only by character level, attributes or mana, Item Check also shows the verdict it gets once you can use it, for example "NOT VIABLE · once usable: MINOR UPGRADE".
- **Loot filters show rarity.** Equipment labels show the item's rarity in the text colour: white for Normal, blue for Magic, yellow for Rare, tinted toward the label's own colour. A ninth theme, Toxic Mire, adds acid-green plates and lime frames. Which items are shown or hidden does not change.
- **Stricter filter levels in the campaign.** From area level 16, Strict, Very Strict and Uber Strict hide white and blue gear whose base is well below the area level; Very Strict also hides current white gear and Uber Strict current blue gear. Blue boots always stay. Relaxed and Recommended are unchanged.
- **Send to developer.** Diagnostics → Send to developer… uploads the same reviewed support package you can export, with an optional note, and shows a reference id.
- **Old passive tree flagged.** A build on the pre-1.0 passive tree gets a notice in Overview and a Passive tree row in Diagnostics that says whether to wait for PoB or to convert the tree in PoB.
- **Fix:** Item Check no longer calls an item a downgrade because of a Path of Building effective-HP value that contradicts the item's own life, resistance and defence changes. Gold piles in loot filters no longer show a minimap icon; Scroll of Wisdom is hidden in maps from Strict up; saved filters show when they were generated.

## Installation

1. Install [Path of Building Community for Path of Exile 2](https://github.com/PathOfBuildingCommunity/PathOfBuilding-PoE2) if you do not have it yet.
2. Download **ExileLens-v1.1.1-win64.zip** below, extract the whole folder and run **ExileLens.exe**.
3. On first launch, pick your Path of Building installation and a saved build.

If Windows shows "Windows protected your PC", choose **More info → Run anyway**. ExileLens is not signed with a paid code-signing certificate; download it only from this GitHub page.

Already on 1.0.0 or 1.1.0? Use **Settings → Updates → Check for updates** instead.

## Known limitations

- **Upgrades, Loot Filters and Analyze Build are Experimental.** ExileLens does not show prices; the trade site shows them in your browser. Generated loot filters pass offline checks; select or reload the filter in PoE2 yourself.
- Some Path of Exile 2 mechanics are not fully modeled by Path of Building or ExileLens, so some results are partial or `UNCERTAIN`.
- Path of Building does not have the Path of Exile 2 1.0 passive tree yet, so stats from passives, including attributes, can differ from the game until it does.
- Jewels that change passive-tree connectivity cannot be evaluated.
- Your Path of Building build is the comparison baseline, not your live in-game gear.

## Feedback

Discord: https://discord.gg/4jrhBbSwEn

Bug reports: **Diagnostics → Report an issue** (GitHub) with reproduction steps and copied diagnostics.
