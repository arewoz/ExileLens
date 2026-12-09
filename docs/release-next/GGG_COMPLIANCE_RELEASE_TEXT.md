<!-- DRAFT, NOT ACTIVE. Texts for the release that ships the GGG compliance changes of 2026-12-09.
     The version number, the date and the release itself are the owner's decision. Nothing here is wired into
     packaging/CHANGELOG.txt, packaging/RELEASE_NOTES.md or src/exilelens/whats_new/whats_new.json yet: those files are
     pinned to the running version by tests and by the release gate, so they change together with the version bump. -->

# Draft texts for the next release

## Changelog entry (packaging/CHANGELOG.txt)

- **ExileLens no longer contacts the trade site:** "Find and check 20 listings" is removed and "Open on trade site" opens the search link in your own browser. The trade site's web interface is not part of what Grinding Gear Games offers to third-party tools, so ExileLens stops using it.
- **Check copied item (Alt + Shift + C):** after Copy Item on a trade listing, press the shortcut and ExileLens checks that item. One press reads the clipboard once and sends nothing to the game. You can change the shortcut in Settings → Hotkey.
- **Copied items are no longer checked automatically:** ExileLens used to watch the clipboard while it ran. That is now off by default. If you prefer the old behaviour, turn on Settings → Hotkey → Check copied items automatically.
- **"How ExileLens works with Path of Exile 2":** a short page at the first start says what ExileLens reads and the one input it sends (one Ctrl+C per Item Check press). You can open it again from Settings → Hotkey → What ExileLens reads.
- **Less in the log:** the log no longer records the names of items you copy or the keys pressed before an Item Check. Support packages remove such lines from older logs.
- **Fix:** one Item Check press reads the clipboard once. Before, a copy that was not an item could be read a second time.

## What's New highlights (whats_new.json)

1. Title: "Check copied item"
   Text: "After Copy Item on a trade listing, press Alt + Shift + C. ExileLens reads the clipboard once and checks the item. Copied items are no longer checked without a key press unless you turn that on in Settings."
2. Title: "ExileLens does not contact the trade site"
   Text: "Find and check 20 listings is removed. Upgrades searches open in your own browser."
3. Title: "What ExileLens reads"
   Text: "A short page at the first start says what ExileLens reads and the one input it sends to the game. Settings → Hotkey opens it again."

## Release note for people on 1.1.0 and 1.1.1

Versions 1.1.0 and 1.1.1 could send an Upgrades search to the trade site themselves when you clicked "Find and check
20 listings" or "Open on trade site". This release turns that off. Until you update, you can turn it off yourself: set
the Windows environment variable `EXILELENS_TRADE2=0` and restart ExileLens, or simply do not use those two buttons
(use Copy Item on the trade site in your browser instead).

This product isn't affiliated with or endorsed by Grinding Gear Games in any way.

## Still to do at release time (owner)

- Bump the version, then move the texts above into `packaging/CHANGELOG.txt`, `packaging/RELEASE_NOTES.md` and
  `src/exilelens/whats_new/whats_new.json` (the 1.1.0 entry "Copied trade items are checked for you" describes the old
  automatic behaviour and stays as history).
- Decide whether the 1.1.0 and 1.1.1 downloads stay available.
