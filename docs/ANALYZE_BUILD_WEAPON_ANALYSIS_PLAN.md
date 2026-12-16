# Analyze Build: real weapon analysis (plan)

Status: Stage 1 merged (#156). Stages 2 and 3 implemented on `feat/analyze-weapon-stage2` (from main `3eea91c`),
uncommitted; unit tests pass, the real-PoB tests (`tests/integration/test_analyze_weapon_stage2_real_pob.py`) are
written but not run yet.

## Why weapons say "Weapon analysis is currently limited."

Analyze Build measures a slot by appending one test stat to the equipped item, recalculating in PoB and restoring
(`analysis/probes.py:134`, bridge `evaluate_candidate`). For weapons that misleads: attack damage comes from the
weapon's base damage, its local mods (flat damage, attack speed, crit apply to that weapon only), weapon-granted skills
and the active weapon set. In Phase 5A every weapon slot was therefore switched off (`analysis/opportunity.py:68`,
`analysis/pipeline.py:402`). Item Check and Upgrades already measure weapons; only Analyze Build does not.

## Findings that shape the work

- **Off-hands are misclassified.** `pipeline.py:398` maps the slot with `base_name or type`; `pob_slot_to_product`
  (`items/slots.py:91`) expects the PoB type ("Shield", "Focus", "Quiver"), so a shield in Weapon 2 becomes
  `WEAPON_2` and shows as limited. Item Check maps it right (`items/evaluation.py:118`).
- **Two different `WEAPON_PRODUCT_SLOTS`.** `analysis/opportunity.py:8` = {W1, W2, OFFHAND_2};
  `items/slots.py:139` = {W1, W2, OFFHAND_1}. OFFHAND_1 is already a safe contribution slot
  (`opportunity.py:23`) and shield/focus/quiver tags map to it (`analysis/slot_compat.py:31-33`).
- **Removing the gate alone would lie.** `slot_compat._slots_for_weights` skips weapon tags (`slot_compat.py:101`),
  so W1/W2 have no compatible tests and would fall through to "current slot already performs efficiently"
  (`opportunity.py:144`).
- **Cache trap.** The probe cache key has no slot (`analysis/cache.py:16`) and the slot loop reuses global results
  by probe id and magnitude (`pipeline.py:455-463`). Weapon-local tests need their own probe ids.

## Approaches considered

| Approach | Verdict |
| --- | --- |
| (a) Reuse Upgrade Finder `trade_weights` per weapon slot | Correct for local mods and all weapon categories, ~1 s per slot, but its numbers mean "this stat on an empty base of the same type", not "on your weapon". Unverified: whether PoB's mod-less test item keeps a "Grants Skill" implicit. Good as an extra, separately worded line (Stage 3). |
| (b) Weapon-local tests on the equipped weapon | **Recommended.** Same contract and wording as armour/jewellery; ~9 recalcs per weapon slot. |
| (c) Compare with an invented "typical" weapon of the same class | Weak claim; not recommended. |

## Staged plan

### Stage 1: off-hands (small) — merged as #156
- `pipeline.py:398`: map with the PoB item type ("Shield", "Focus", "Quiver"), not the base name.
- Found while doing it: off-hand probe compatibility was the union of shield, focus and quiver mods, so a shield would
  be offered Cast Speed and a quiver Life. `slot_compat.slot_compatibility` now decides the off-hand by the equipped
  base's PoB tags and PoB's spawn-weight rule (first weight key the base has); an unknown base keeps the old answer.
  `load_base_tags` / `probe_rolls_on_base` are reused by Stage 2 for weapon bases.
- Tests: shield, focus and quiver rows become OFFHAND_1 and are measured; real-PoB Analyze Build run on the shield
  build already used by `tests/integration/test_public_real_pob.py` shows a measured "Off hand" row and a clean restore.

### Stage 2: weapon-local tests (main work) — implemented, uncommitted
- `analysis/catalog.py`: `WEAPON_*` probes (added flat damage, % physical/elemental, attack speed, crit chance,
  skill levels; spell damage, cast speed and spell levels for casters), never reused from global results.
- `analysis/slot_compat.py`: allow a test only if PoB's mod data allows it on that weapon base; roll size from it.
- `analysis/pipeline.py`: weapon branch with its own canary and a "remove explicit mods" contribution (keeps base and
  implicits; emptying the slot would remove the main skill).
- Refuse a test (REJECTED, never NO_SIGNAL) when the main skill changes (reuse the `MAIN_SKILL_INVALID` refusal).
  Dual wield: each hand measured on its own. Nothing is swapped, so two-hand / off-hand rules cannot break.
- `analysis/opportunity.py`: weapon need/driver rules; no "+12 contributes little offense" bump for uniques.
- `analysis/view.py`: lines such as "Adds 10-18 Physical Damage (on this weapon) -> Damage +6%".
- Tests: cache key keeps weapon tests apart; refusal paths; real-PoB builds for attack, spell (wand-granted skill),
  dual wield, weapon set II and minion sceptre.
- Judge check: for the strongest weapon test, build "equipped weapon + that line" and run Item Check; its verdict and
  damage direction must agree. No Item Check rule or ratchet changes.

### Stage 3 (optional): room from Upgrades — implemented, uncommitted
- Show the cached Upgrades slot check (`upgrade/slot_map.py:138`) as a separately worded line ("a same-base weapon
  with ..."). Needs the "Grants Skill" check above first.

## What was built (stages 2 and 3)
- Bridge: `evaluate_candidate` takes `weapon_set` (1-3). Another set is made active, the candidate runs, then the set,
  skills, equipment and metrics are restored and compared; a mismatch marks the worker unhealthy (RESTORE_FAILED).
  A set PoB cannot activate returns UNAVAILABLE. `get_weapon_set_context` also lists each physical weapon item.
- Probes: 14 `WEAPON_*` tests (not in the global catalog), offered only when PoB's mod groups roll on that base
  (martial: flat physical/elemental, % physical, attack speed, crit, melee/projectile levels; wand/staff: more spell
  damage, cast speed, spell levels; sceptre: minion levels). Two-hand bases use the two-hand roll size.
- Each weapon (each hand, each set) has its own cache scope and canary. A test that changes the main skill is REJECTED
  with `MAIN_SKILL_CHANGED`. Uniques get tests but no "contributes little offense" bump.
- Other weapon sets go to `result["weapon_sets"]` (rows "Weapon 1 · set II"); the active set stays in `slots`. A set
  whose restore fails stops the remaining sets (limited, honest text) and the build is reloaded.
- Stage 3: the Analyze Build detail of the active weapon shows "FROM UPGRADES: A same-base weapon (Upgrades check): ..."
  only for a ROOM row of the same slot and set, and only when the mod-less test weapon kept the build's damage
  (current damage share below 99.5%), so a weapon whose granted skill vanishes on the test item shows nothing.

## Stays limited (honest text)
- Third weapon set active: "Weapon analysis does not cover a third weapon set yet." (Item Check covers all three sets
  since its Set I / II / III tabs; Analyze Build still does not.)
- The inactive weapon set is not analysed.
- A weapon whose tests PoB does not apply (canary fails): unavailable.
- Update the coverage note (`analysis/actionable.py:402`) and the tests that pin today's text
  (`tests/test_r1_5_actionable.py:291`, `tests/test_r1_analyze_build_ui.py:114/473/531`).

## Cost
About +18 PoB recalcs per build on top of ~37 today (~+50% cold). Cached runs are unchanged.

## Owner decisions (2026-12-14)
1. Weapon sets: measure **all three** weapon sets, not only the active one. This replaces "stays limited" for the
   inactive set and set 3 above: each set is measured with that set made active (bridge `apply_weapon_set`) and
   restored afterwards. A set whose switch or restore cannot be verified stays limited with honest text.
2. Time: ~+50% cold Analyze Build time is accepted; weapon tests run as part of the normal analysis.
3. Stage 3 (room from the offline Upgrades measurement): yes.
4. Unique weapons get tests too.
5. Start with Stage 1 now.
