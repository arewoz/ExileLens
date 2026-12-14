# Upgrades: charts (concept N2), plan

Status: plan, not started. The owner picked concept N2 "Radial and charts" on 2026-12-14. It is board N2 on the
Upgrade Finder design canvas. Every number on that board is made up.

## What N2 shows

The charts sit above today's slot list on the Upgrades page. They appear once "Check slots" has finished. The list,
the search and Item Check stay as they are, and the charts are a second view of the same results.

1. **Build profile radar.** It draws the build as it is now and the build with the best single stat in the slot you
   picked.
2. **Room by slot ring.** Each slot is a segment, and its size is the slot's room. Room means how much the best single
   tested stat adds beyond what the whole current item adds now. Clicking a segment picks the slot.
3. **Stat chart for the picked slot.** Each tested stat is a horizontal mark. A dashed line shows what the current item
   adds now. "Search this slot" opens the slot as it does today.

## What we can draw from measured data

The slot check (`upgrade/slot_map.py`, PoB's trade query generator) measures three things per slot. It measures the
build as it is, the slot holding a mod-less item of the same base, and every tested stat on its own. It measures them
on these axes:

| Chart part | Source | Measured? |
| --- | --- | --- |
| Damage, now and with the best stat | `slot_potential` `current_damage`, `best.damage` (% of build total) | yes |
| EHP, now and with the best stat | `current_ehp`, `best.ehp` | yes |
| Fire, Cold, Lightning, Chaos resistance | generator `Missing<El>Resist`, per stat deltas (`_headroom`) | yes |
| Room per slot (ring) | `slot_potential` `room` = best score minus current score | yes |
| Each stat's gain (stat chart) | `mod_deltas(generator)` per line | yes |
| Speed, recovery, armour/evasion axes from the board | not in the generator pass | **no** |

**Change from the board.** The radar uses only measured axes: Damage, EHP, and the four resistances (six axes). The
board's Speed, Recovery and Armour axes are dropped. Showing them would mean inventing numbers.

The radar has no absolute scale, because PoB gives none. Damage and EHP are drawn as a change against the build now,
with "now" on a fixed middle ring. Resistances are drawn against their cap. The caption says so, so the shape does not
read like a rating.

## Constraints from the code

- **QtCharts is not allowed.** `ops/packaging_spec.py` excludes it and `ops/release_gate.py` fails a release that
  ships it. All three charts are therefore QPainter widgets, like the existing `WeightBar` in `ui/upgrades_page.py`.
  There is no new dependency.
- **States are not shown by colour alone.** Each state has a word, plus a hatch pattern for Limited. The house greys
  and the accent follow the frozen dashboard design.
- **Accessibility.**
  - Each chart has an accessible name and a text summary (the board's `aria-label` texts).
  - The ring is keyboard navigable: arrow keys move between slots and Enter picks one.
  - The list below stays the full text version.
- **Narrow window.** Below 840 px (compact rail) the radar and the ring stack vertically. Below about 600 px the charts
  hide and only the list is shown.
- **Weapon slots.** Until weapon analysis stage 2 (`ANALYZE_BUILD_WEAPON_ANALYSIS_PLAN.md`), weapon slots the check
  cannot measure show as hatched "Limited". Off-hand slots are measured once #156 is merged.

## Steps

1. **Data shape, no Qt.** Add a pure function in `upgrade/` that turns the finished slot check into one chart model.
   The model holds the radar axes (now and best per slot), the ring segments (slot, room, state) and the stats per
   slot. Unit tests use fake generator payloads.
2. **Widgets.** Add `RadarChart`, `RoomRing` and `StatLollipops` as QPainter widgets in `ui/upgrades_charts.py`.
   - each has `sizeHint`, hover, focus and an accessible description;
   - unit tests check painting offscreen and keyboard selection.
3. **Page wiring.** The charts section goes above the slot list and is shown only when the check status is DONE.
   - picking a segment updates the radar and the stat chart;
   - "Search this slot" calls the existing `open_slot`.
4. **Visual QA.** Use `scripts/ui_visual_qa.py` and grab_app, offscreen, at 980x720 and 820x700 plus compact. Check
   that nothing is clipped, the states read without colour, and the dark theme is right.
5. **Real PoB check.** Run one public corpus build through "Check slots". The numbers in the charts must match the list
   rows. This step runs only on the installed PoB, after a SAFE preflight.

Estimate: steps 1 to 3 are about 2 to 3 days of work, step 4 is half a day, and step 5 is one real-PoB run.

## Owner decisions (2026-12-14)

- The charts are open by default, not folded under a "Show charts" toggle.
- The radar follows the slot you picked (as on the board); before any pick it shows the slot with the most room.

Both match the merged implementation (#157), so no code change was needed.
