# ExileLens

**Know if an item is actually better for your build.**

Free and open-source, build-aware item analysis for Path of Exile 2.

[Download](https://github.com/arewoz/ExileLens/releases/latest) · [Report an issue](https://github.com/arewoz/ExileLens/issues) · [Discord](https://discord.gg/4jrhBbSwEn) · [Patreon](https://www.patreon.com/ExileLens)

![ExileLens: Item Check overlay, Analyze Build and Loot Filters](docs/media/exilelens-demo.jpg)

Hover an item in Path of Exile 2, press `Shift+C`, and ExileLens tells you whether it is an upgrade, downgrade or sidegrade for **your** Path of Building 2 build. It compares the item against your gear, skills, passive tree and configuration, not against a generic item score.

When a mechanic is not modeled well enough, ExileLens says the result is partial or `UNCERTAIN` instead of guessing.

## Install

1. Install [Path of Building Community for Path of Exile 2](https://github.com/PathOfBuildingCommunity/PathOfBuilding-PoE2) and save your build in it.
2. Download the latest ExileLens ZIP from **[GitHub Releases](https://github.com/arewoz/ExileLens/releases/latest)**.
3. Extract the whole folder and run `ExileLens.exe`.
4. Pick your Path of Building installation and your saved build.
5. In Path of Exile 2, hover an item and press `Shift+C`.

If Windows shows "Windows protected your PC", choose **More info → Run anyway**. ExileLens is not signed with a paid code-signing certificate. Download it only from this GitHub page.

**Requirements:** Windows 10 or 11 (64-bit), Path of Exile 2, Path of Building Community for PoE2 with a saved build. Path of Building is not bundled with ExileLens.

## What it does

- **Item Check:** upgrade, downgrade, sidegrade or uncertain verdicts for the hovered item, with offensive, defensive and utility impact and a More Info breakdown. It also runs on items you copy from the trade site in your browser.
- **Analyze Build (Experimental):** what your build responds to most, what to fix first and the next actions worth trying.
- **Upgrades (Experimental):** pick a gear slot and get a search for the official trade site, weighted by what your build gains from each stat. The search opens in your browser, or ExileLens can run it for you: **Find and check 20 listings** fetches the best matches from the trade site and checks each one with Item Check against your build. ExileLens contacts the trade site only when you click Open on trade site (one search, so the page opens sorted by best match) or that button, without your account.
- **Loot Filters (Experimental):** five strictness profiles and nine themes, with a preview before you install. Works without Path of Building; a build analysis adds personalization. See the [feature guide](docs/EXPERIMENTAL-FEATURES.md).

## Keeping your build up to date

ExileLens reads the build you saved in Path of Building. After you change it in PoB, save it there and press **Sync with PoB2** (Overview, Settings or the tray). Supporters can turn on **Automatic PoB Sync** in Settings to do this on every save.

ExileLens does not read your live in-game character: your saved PoB build is the comparison baseline.

## Updates

ExileLens checks for updates on its own. To update, open **Settings → Updates → Check for updates**, then **Download & install** and **Restart & update**. Your settings are kept.

## Limitations

- Windows only, and Path of Building 2 is required for Item Check, Analyze Build and Upgrades.
- Some mechanics (some minion, triggered or other complex setups) may give a partial or `UNCERTAIN` result.
- A few special jewels that change passive-tree connectivity cannot be evaluated.

## Help and feedback

Report bugs, wrong evaluations and ideas on **[GitHub Issues](https://github.com/arewoz/ExileLens/issues)** or on **[Discord](https://discord.gg/4jrhBbSwEn)**. Real build and item examples help most.

When asking for help, attach the output of **Copy diagnostic report** (Diagnostics page), what you expected and what happened. Diagnostics are created on your PC and copied only when you click the button; nothing is submitted automatically. Logs stay local unless you share them; do not post passwords, session tokens or unreviewed logs publicly.

For security issues, see [`SECURITY.md`](SECURITY.md).

## Privacy

ExileLens needs no account and evaluates items on your PC. By default the only network use is the update check; the Upgrades page contacts the trade site only when you click Open on trade site or Find and check 20 listings. Usage statistics and error reports are optional and off until you turn them on. See [`PRIVACY.md`](PRIVACY.md).

## Support development

ExileLens is free and open source. If you want to support it, you can do so on [Patreon](https://www.patreon.com/ExileLens). Everything above stays free; supporters get convenience extras such as background updates and Automatic PoB Sync.

## Build from source

See [`docs/PACKAGING.md`](docs/PACKAGING.md).

---

ExileLens is an unofficial fan project, not affiliated with or endorsed by Grinding Gear Games or the Path of Building project. Path of Exile and Path of Exile 2 are trademarks of Grinding Gear Games.
