# Privacy

This document describes what ExileLens currently reads, stores, and
transmits. It describes current behavior only — not planned features.
See "Future features" at the end for how that's handled.

**In short:** ExileLens works fully offline for item checks and build
analysis. By default it contacts only GitHub, for updates. **ExileLens does
not contact Grinding Gear Games' trade site or any other Grinding Gear Games
service**: Upgrades searches open in your own browser, and
live market prices are not enabled in this build (see "The trade site" and
"Market prices" below).
It reads the clipboard when you press one of its two shortcuts and, while
automatic checks are on (the default), each time the clipboard changes. The
text it reads is not sent anywhere. Two *optional* settings — usage
statistics and crash/error reports — are **off by default** and send nothing
until you turn them on.

This product isn't affiliated with or endorsed by Grinding Gear Games in any
way.

## What ExileLens reads

- **Windows clipboard.** For a shortcut you press and, while automatic checks
  are on (the default), each time the clipboard changes — see "When clipboard
  access occurs" below for exactly what that means.
- **Keyboard.** A Windows keyboard hook, to notice the Item Check shortcut —
  see "Keyboard and input sent to the game" below.
- **Path of Building (PoB) build data.** The PoB build file (XML) you
  select, and PoB's own calculation output for that build.
- **Local configuration.** Your saved settings (hotkeys, PoB path, active
  build, feature toggles) from ExileLens's own settings file.
- **Foreground window / process information.** ExileLens checks which
  window is currently focused and which process it belongs to, so it can
  tell whether Path of Exile 2 is the active window before acting on the
  Item Check shortcut. This check reads window and process metadata (window
  handle, process id, executable name, window title); it does not read the
  target process's memory contents.

ExileLens does **not** read Path of Exile 2's memory, its screen (no
screenshots, no OCR) or its log files.

The first time ExileLens starts (and again if this statement changes) it
shows a short page, "How ExileLens works with Path of Exile 2", and starts
none of the features in the next two sections until you confirm it. Settings
→ Hotkey → **What ExileLens reads** shows the page again.

## When clipboard access occurs

ExileLens reads the clipboard in exactly these cases:

1. **Item Check (default `Shift+C`).** One press reads the clipboard once,
   after the game answered the copy (see the next section).
2. **Check copied item (default `Alt+Shift+C`).** One press reads the
   clipboard once, in any window. Use it after Copy Item on the trade site.
3. **Automatic checks of copied items — on by default.** While Settings →
   Hotkey → **Check copied items automatically** is on, ExileLens registers
   with Windows to be notified of clipboard changes and reads the clipboard
   once each time it changes, from any application, so Copy Item on the
   in-game market or the trade site opens the check without a key press.
   Text that is not a Path of Exile 2 item is discarded and never shown,
   stored or sent. Turning the setting on does not read what is already on
   the clipboard. You can turn it off there at any time.

While automatic checks are off, ExileLens has no clipboard listener at all.
It does not read the clipboard at startup.

Pressing the Item Check shortcut also **writes** to the clipboard: the game
copies the hovered item, which overwrites whatever was previously on your
clipboard. ExileLens does not save and restore your prior clipboard
contents around this — whatever you had copied before pressing the shortcut
may be gone afterward.

## Keyboard and input sent to the game

- To notice the Item Check shortcut, ExileLens installs a Windows low-level
  keyboard hook while it runs. Such a hook is called for every key event on
  the system. ExileLens uses it to track only whether Shift, Ctrl, Alt and
  the shortcut's own key are down; it keeps no history of other keys and
  never logs, stores or sends them.
- The Item Check shortcut works only while Path of Exile 2 is the active
  window. One press sends **one** synthetic `Ctrl+C` to the game, so the
  game's own copy function copies the item under your cursor. Holding the
  shortcut does not repeat it, and nothing is retried on a timer.
- That `Ctrl+C` is the only input ExileLens ever sends. It does not click,
  move items, type, or send chat commands.
- The Check copied item shortcut is an ordinary Windows hotkey. It sends
  nothing to the game.

## What is stored locally

Under `%LOCALAPPDATA%\ExileLens\` (older installs may still have an
unused `poe2-value-overlay` folder from before the rename; ExileLens copies
its settings once and never deletes the old folder):

- **Settings** (`settings.json`) — your configuration (hotkey, PoB path,
  selected build, feature toggles, overlay position, privacy choices, and
  similar).
- **Build cache** — cached calculation results tied to your selected PoB
  build, to avoid recomputing on every check.
- **Item Check history** (`item_history.json`) — the last 50 items you
  checked: the item text that was copied, and the result. It feeds the
  History list in the app and never leaves your computer.
- **Application logs** (`logs\poe2value.log`, rotated) and a crash log
  — see "Logging" below.
- **Update files** (`updates\`) — a downloaded update package, its
  verification record and the external updater's status files, while an
  update is pending.
- **Optional cloud queues** (`cloud\`) — exists only if you turned on usage
  statistics and/or error reports: one random ID and a small bounded queue
  of not-yet-sent items per category. Turning a category off deletes its
  folder.

None of this leaves your machine on its own, except the opt-in items
described below.

## What leaves the computer

| Destination | What is sent | When |
|---|---|---|
| `api.github.com`, `github.com` (ExileLens releases) | A request for the list of ExileLens releases and, if a newer one exists, its signed update manifest. The update package is downloaded when you choose Download & install, or automatically if you are a linked Patreon supporter (see "Update checks and downloads"). No account, no identifier. | Packaged builds check at startup and then at most about once every 24 hours (about every 6 hours for linked supporters). There is no setting to turn the check off. |
| ExileLens cloud service (`api` host of the project; **only if this build has it configured**) | Opt-in usage statistics / error reports (items listed below), and, if you link Patreon, the device credential and lease refresh described below. | Only for what you switched on or linked. |

**Your raw clipboard/item text is not sent over the network.** ExileLens makes
no request to `www.pathofexile.com` or any other Grinding Gear Games host.

## Update checks and downloads

- Packaged builds check GitHub Releases automatically: at startup and then about every 24 hours. Source runs make no update request. The request carries no identifier.
- A signed update manifest is fetched only when a newer release exists. Every package is verified against it (signature, size and SHA-256) before it can be installed; a failed install is rolled back.
- For everyone, the update package is downloaded when you choose **Download & install**, and installed when you choose **Restart & update**.
- If you link Patreon and your membership includes seamless updates, two settings apply and both are **on by default** once the link is active: the package is downloaded in the background after a verified check, and it can be installed when you close ExileLens cleanly. Turn either off in Settings -> Updates. These supporters' checks also run about every 6 hours. Linking, the supporter state and what is stored are described under "Optional Patreon supporter link" below.
- Entitlement only turns on this convenience. It cannot choose what is installed: the update and its source are the same for everyone.

Opening the Patreon, GitHub or Discord pages from ExileLens is a browser action you trigger by clicking: your browser makes that request, not ExileLens, and ExileLens uploads nothing when it opens the page.

## The trade site

ExileLens does not contact the Path of Exile trade site. On the Upgrades
page, **Open on trade site** opens a search link in your own browser: your
browser makes that request, signed in as you are there, and ExileLens sends
nothing and receives nothing back. To have a listing checked, click Copy
Item on it; with automatic checks off, then press the Check copied item
shortcut.

Versions 1.1.0 and 1.1.1 could send the search themselves ("Find and check
20 listings", and a sorted "Open on trade site"). That used the trade site's
own web interface, which Grinding Gear Games' developer documentation does
not offer to third-party tools, so it is switched off in this build and the
button is gone. On those two versions, setting the environment variable
`EXILELENS_TRADE2=0` turns the requests off; updating removes them.

## Market prices

Market prices are **off by default**, and turning them on needs an explicit
opt-in. In this build the live market provider is additionally **not
enabled**: it relies on a website interface that Grinding Gear Games' developer
documentation does not offer, so it stays disabled until that access is
documented or authorized. Until then there is no switch to turn on, and
ExileLens simply reports in Diagnostics that the provider is unavailable.
Concretely:

- Settings shows no market control while the provider is unavailable, which is the case in this build. (If a provider is ever authorized, a "Market prices"
  switch appears, off by default, and turning it on asks you to confirm the data statement above.)
- No market request to `www.pathofexile.com` is made at startup, when you check an
  item, or from the settings or diagnostics screens. The league list is not
  fetched either.
- No session cookie (`POESESSID`) or account credential is ever sent. An old
  `POE2VALUE_TRADE2_SESSION` environment variable, if you have one, is ignored.
- A market request, if one is ever enabled, contains only the league, the item
  type/base and rarity, mapped stat ids with value ranges, the filters the
  search needs, the sort, and currency ids. It never contains your Path of
  Building file or XML, build name, account or character name, clipboard
  history, other equipped items, usage-statistics or Patreon identity, local
  file paths, or the item text as a block.
- Any price shown would be the asking price of comparable listings (the cost
  to buy a comparable item), not what the item is worth.
- `no_network` builds make no market request under any setting.

## Optional usage statistics and error reports

Two separate switches in Settings → Privacy, **both off by default**. They
are independent: turning one on never turns on the other, and ExileLens
behaves identically with both off. A card on the Overview page asks once
after setup; "Not now" leaves both off. **See what is collected** in
Settings summarises, on one short page, what can be sent and what is never
collected. The exact fields and identifiers are described below and in the
published event contract (`events.v1.json`).

**Privacy-friendly usage statistics** — counts that show whether
ExileLens works and is used: that the app started (and whether the previous
session ended unexpectedly), setup finished, PoB started and how long
that took in broad buckets, Item Check *result categories* with speed
buckets (verdict, confidence, evaluation quality — grouped counts, never
one event per item and never the item), Analyze Build outcome categories
(coverage, number of follow-up curves, whether a hard issue exists, health
category, duration bucket) and update outcomes. App version, release channel,
packaged/source and Windows 10/11 are included.

**Crash and error reports** — a registered ExileLens error code, its
component, the *type* of the exception (when a build could not be restored
after a comparison, also a fixed word for the check that failed, such as
`RESTORE_METRICS_MISMATCH`) and normalised stack frames
(module and function names, optionally a line number), how often, and when
(rounded to the hour).

**Never collected:** item text, item names or modifiers, anything from the
clipboard, build or PoB files, character, account, skill, stat or equipment
names, trade searches or prices, file paths, log files, settings values,
environment variables, error messages or raw stack traces, hardware or
Windows account identity, email, Path of Exile or Patreon identity. The
service rejects any field that is not in the published list.

**Identifiers.** Each category creates its own random ID on your PC the
first time it has something to send (no hardware, Windows account or
network information is used). The two IDs are different and are never
combined. The service stores only a keyed hash of the ID, never the ID
itself. This makes the data *pseudonymous*, not anonymous: the same install
can be recognised across uploads, which is what makes "active
installations" countable. Active-installation numbers describe only people
who opted in and are not a count of players.

**Turning a switch off** immediately stops collecting for that category,
deletes its queue and ID on your PC, and sends one best-effort request
asking the service to delete the data stored under that ID. A request that
was already in flight at that moment may still arrive. Turning it on again
creates a new random ID with no link to the old one. "Reset configuration"
also turns both off.

If ExileLens starts and finds such an ID although the category is off (left
by an older version, or because the list of collected data changed and you
have not confirmed it again), it does the same: it deletes the queue and the
ID on your PC and sends that one request, once. The request contains only
the ID to forget. In a build without the cloud service, or with networking
switched off, only the local files are deleted and nothing is sent.

**Retention.** Raw usage events are deleted after 30 days; install activity
after 120 days; daily summaries are kept 13 months. Error occurrences are
grouped, error groups are kept 12 months, and the list of which anonymous
IDs saw a group is deleted after 60 days. To limit how many new error
groups one sender can create, the service keeps a keyed one-way hash of the
sender's network address (for IPv6, of its network part) mixed with the
date. It is deleted within about an hour after the day (UTC) ends and cannot
be linked across days. The service does not store IP addresses, user agents
or request bodies in its database; the hosting provider (Cloudflare)
necessarily sees network addresses for any web request and keeps its own
short-lived operational logs, which are not used for statistics.

**Error alerts to the maintainer.** The service may post a short summary of
new or growing error groups to the maintainer's private Discord channel:
error code, component, exception type, the first three normalised stack frames,
app versions, days, occurrence counts and how many installations and how
many different senders (a number only) saw the group. It never includes an
ID, hashed or not, or anything from the "never collected" list above.

**If the service is unreachable or over its free quota**, ExileLens keeps a
small bounded queue (500 items, 7 days), backs off, and eventually discards
old items. Nothing about the app depends on it.

## Sending a report to the developer

Diagnostics → **Send to developer…** sends one support package, once,
when you click it and confirm the review dialog. It is the same file
**Export support package…** saves: the diagnostic summary (versions,
health, update status), the sanitized event history, the note you typed
and the sanitized end of the application log, with paths and user names
removed. It travels through the ExileLens cloud service to the
maintainer's private Discord channel, as a file with the start of your
note. Normally the service passes the file on at once and does not store
it; it keeps only a random report ID and the day, for 7 days, to limit how
many reports arrive per day. When more reports arrive on one day than it may
pass on, it keeps your file, your note and the app version in its database
until it can pass them on, then deletes them. After 7 days it deletes them
in any case. The review dialog tells you about this, and the app tells you
when your report is waiting. To limit how many reports one sender can send
per day, it also keeps, until the end of that day only, a keyed one-way hash
of your IP address (for IPv6, of its network part) mixed with the date. Your IP address itself is not stored, and the hash cannot
be linked across days.
The report ID is new for every report and is not linked to the usage or
error-report IDs. Nothing is sent without that click, and the button is
not shown in builds without the cloud service.

## Optional Patreon supporter link

Linking Patreon is optional, independent of the two switches above, and never required for any ExileLens
feature. There is no ExileLens account. Settings → Updates → *Supporter perks* → **Link Patreon** opens Patreon in your
browser; you approve ExileLens's read-only `identity` access there. The ExileLens service (not the app) completes
the sign-in and checks only **whether your membership currently includes a paid tier** (gifted memberships and free
trials count; free memberships do not). Before it links anything, it asks you in the browser to press **Connect**. The
app and that page show the same short random code, so you can see that you are linking your own ExileLens.
**Cancel** on that page deletes what the sign-in stored; if you just close the page, it is deleted within a day.

* **What ExileLens receives:** a random *device credential* and a short-lived signed *lease* that says whether this
  device may automate updates. It never receives your Patreon name, email, avatar, pledge amount, tokens or any other
  profile data, and shows none.
* **What the service stores:** a keyed hash of your Patreon user ID (so one person is not counted twice), your Patreon
  access/refresh tokens **encrypted at rest** (needed to re-check the membership; deleted when you disconnect, and when
  Patreon revokes them), which paid status applies, and a record per linked device (a hash of its credential, creation
  and last-refresh times; at most 5, idle devices are deleted after 60 days). Link attempts are kept for up to
  about a day. To limit open link attempts per sender, an attempt also holds a keyed one-way hash of your network
  address (for IPv6, of its network part) mixed with the date; it is cleared within hours after the attempt
  expires. Anonymous counts of link outcomes are kept 13 months.
* **Separation:** Patreon data lives in a different database, with different secrets, from usage statistics and error
  reports. The two use unrelated random identifiers and nothing links a Patreon identity to telemetry.
* **On your PC:** the credential is stored with Windows DPAPI (readable only by your Windows account); the lease and a
  small status file sit next to it under `cloud\patreon\`. They are not in `settings.json`.
* **Disconnect Patreon** deletes the credential and lease from your PC immediately and asks the service to delete the
  device (and your stored tokens if it was your last device). If the service is offline the local removal still happens.
* **When the service or Patreon is unreachable,** a still-valid lease keeps working for up to 7 days; after that, or if
  the lease is missing or invalid, ExileLens behaves like any free install. Manual updates always work.
* **Network:** the app contacts the ExileLens service; the service (not the app) contacts `patreon.com`.

## Logging

ExileLens writes a local, rotating application log
(`logs\poe2value.log`) to help diagnose bugs, and a separate crash log
for unexpected native crashes. Log lines record event metadata — things
like a clipboard sequence number, a text length, a recognition outcome,
an item class such as "Rings", or a request id — not the underlying text.

**Clipboard content specifically:** the code paths that handle a clipboard
read log only the sequence number, the length of the text and, for a
recognized item, its item class. They do not write the clipboard's actual
content — an item's name, its modifiers, or anything copied from another
application — into `poe2value.log`. Automated regression tests check this.

**Keyboard specifically:** the log records that the Item Check shortcut was
pressed and released, and which modifier keys were down at that moment. It
never records other keys.

Logs written by versions up to 1.1.1 can still contain the names of items
you copied and the last few key codes seen before an Item Check. ExileLens
removes those lines from anything it builds for *Send to developer*; if you
share an older `poe2value.log` by hand, delete it first or skim it.

That covers the clipboard and keyboard paths specifically, not a blanket
guarantee about every log line ExileLens can ever produce. Application
logs still contain other technical context (file paths, the title of the
active window when you press the shortcut, item categories, request/error
details), and we don't claim no future code path could ever log something
sensitive by mistake. If you're asked to share `poe2value.log` or
`crash.log` for a bug report, it's still good practice to skim it first and
redact anything you'd rather not share before attaching or pasting it
anywhere. Log files are **never** uploaded automatically; only *Send to
developer* (above) sends a sanitized log tail, and only when you click it.
You can copy a diagnostics report yourself from the app's
"Copy diagnostics" action; that is an explicit, user-initiated action.

## Third-party services

| Destination | Purpose | Trigger |
|---|---|---|
| `api.github.com` / `github.com` | Update check, and update download (on your action; automatic for linked supporters unless turned off) | Packaged builds, about once per 24 h (about 6 h for linked supporters) |
| ExileLens cloud service (Cloudflare Workers + D1) | Opt-in usage statistics and error reports; optional Patreon link and lease refresh; support packages you send | Only if configured in this build and you opted in / linked / clicked Send to developer |
| Discord (through the ExileLens service, never from the app) | Delivers error summaries and the support packages you send to the maintainer's private channel | Only what the service forwards, as described above |
| Patreon (through the ExileLens service, in your browser) | Optional supporter sign-in | Only when you click Link Patreon |

No other third-party service is contacted by ExileLens's normal
operation. In particular, ExileLens contacts no Grinding Gear Games service.

## Future features

Planned features (such as syncing your character from your Path of Exile
account) are **not implemented today** and
this document does not cover them. If and when such a feature ships, this
document will be updated to describe what it actually reads, stores, and
sends at that time — this privacy behavior may change as features are
added, and you'll be able to find the current behavior here rather than in
release announcements.
