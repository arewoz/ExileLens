from __future__ import annotations

import time
from typing import Any, Callable

from exilelens.analysis.audit import BuildNeed, build_state_audit
from exilelens.analysis.cache import ProbeCache
from exilelens.analysis.chart_model import chart_inputs
from exilelens.analysis.fingerprint import build_fingerprint, with_probe_signals
from exilelens.analysis.actionable import build_actionable
from exilelens.analysis.catalog import WEAPON_PROBES, ProbeCatalog, weapon_magnitude
from exilelens.analysis.curves import measure_response_curves
from exilelens.analysis.identity import AnalysisBaseline
from exilelens.analysis.priorities import build_priorities
from exilelens.analysis.sensitivity import build_sensitivity
from exilelens.analysis.strongest import strongest_responses
from exilelens.analysis.opportunity import (
    SAFE_CONTRIBUTION_SLOTS,
    WEAPON_PRODUCT_SLOTS,
    score_slot_opportunity,
)
from exilelens.analysis.probes import ProbeEngine
from exilelens.analysis.search_intent import build_search_intent
from exilelens.analysis.slot_compat import (
    load_slot_compat,
    slot_compatibility,
    weapon_base_tags,
    weapon_probe_rolls_on_base,
)
from exilelens.errors import EngineError, RestoreFailed
from exilelens.items.primary_metric import resolve_primary_metric
from exilelens.items.slots import EVALUABLE_POB_SLOTS, pob_slot_to_product
from exilelens.items.value_profiles import ValueProfile

YieldFn = Callable[[], bool]
ProgressFn = Callable[[dict[str, Any]], None]


def _equipment_map(equipment_payload: Any) -> dict[str, dict[str, Any]]:
    if isinstance(equipment_payload, dict):
        rows = equipment_payload.get("equipment") or equipment_payload.get("slots") or []
    else:
        rows = equipment_payload or []
    mapping: dict[str, dict[str, Any]] = {}
    for row in rows:
        if isinstance(row, dict) and row.get("slot"):
            mapping[str(row["slot"])] = row
    return mapping


def _strip_explicits(item_raw: str) -> str:
    lines = item_raw.replace("\r\n", "\n").split("\n")
    implicits = 0
    implicit_index = None
    for idx, line in enumerate(lines):
        if line.startswith("Implicits:"):
            try:
                implicits = int(line.split(":", 1)[1].strip() or "0")
            except ValueError:
                implicits = 0
            implicit_index = idx
            break
    if implicit_index is None:
        return "\n".join(lines[:4]) + "\n"
    end = implicit_index + 1 + implicits
    return "\n".join(lines[:end]).rstrip() + "\n"


def _compat_sets(pob_path: str) -> dict[str, set[str]]:
    table = load_slot_compat(pob_path)
    return {probe_id: set(info.get("slots") or []) for probe_id, info in table.items()}


_CARRIER_SLOTS = ("Ring 1", "Ring 2", "Amulet", "Belt", "Helmet", "Gloves", "Boots", "Body Armour")
# One experiment that must move at least one of these PoB outputs if the item accepts appended modifiers.
_CANARY_LINES = ("+50 to maximum Life", "+50 to maximum Energy Shield", "+50 to maximum Mana")
_CANARY_FIELDS = ("Life", "EnergyShield", "Mana")
PROBE_NOT_APPLIED = "PROBE_NOT_APPLIED"


def _carrier_candidates(equipment: dict[str, dict[str, Any]]) -> list[tuple[str, str]]:
    found = []
    for slot in _CARRIER_SLOTS:
        row = equipment.get(slot)
        raw = (row or {}).get("raw") or ""
        if row and row.get("equipped") and raw.strip():
            found.append((slot, raw))
    return found


def _carrier(equipment: dict[str, dict[str, Any]]) -> tuple[str, str] | None:
    candidates = _carrier_candidates(equipment)
    return candidates[0] if candidates else None


def item_applies_probe_mods(
    engine: Any, slot: str, raw: str, *, context: str, probes: ProbeEngine | None = None,
    cache: ProbeCache | None = None, identity: str = "", weapon_set: int | None = None, detail: bool = False,
) -> Any:
    """True only when PoB demonstrably applies modifiers appended to this item.

    PoB rewrites some items itself (Kalandra's Touch copies the opposite ring), so an appended line can be silently
    discarded. A probe on such an item would measure nothing and must never be reported as "no response". The check
    is capability based: one canary evaluation must raise Life, Energy Shield or Mana.

    ``weapon_set`` runs the canary with that weapon set active (weapon analysis). ``detail=True`` returns
    "applies" / "not_applied" / "unavailable" (the weapon set could not be made active) / "restore_failed" / "error"
    instead of a bool.
    """
    from exilelens.analysis.probes import clone_item_with_mods

    # The answer depends only on the baseline state and the item, which the cache key captures (fingerprint, build,
    # loadout, item set, context, generation, slot, item text); a later analysis of the same state reuses it.
    key = cache.carrier_key(identity, slot, raw) if cache is not None and identity else ""
    def answer(word: str) -> Any:
        return word if detail else word == "applies"

    if key:
        known = cache.get_carrier(key)
        if known is not None:
            return answer("applies" if known else "not_applied")
    try:
        evaluation = _evaluate(engine, slot, clone_item_with_mods(raw, list(_CANARY_LINES)), context=context, weapon_set=weapon_set)
    except RestoreFailed:
        return answer("restore_failed")
    except EngineError:
        return answer("error")  # not cached: an engine error says nothing stable about the item
    finally:
        if probes is not None:
            probes.pob_recalcs += 1
    if evaluation.get("status") == "UNAVAILABLE":
        return answer("unavailable")
    if not (evaluation.get("restore") or {}).get("pass"):
        return answer("error")  # not cached: a restore failure is a state problem, not a property of the item
    before = (evaluation.get("baseline") or {}).get("metrics") or {}
    after = (evaluation.get("candidate") or {}).get("metrics") or {}
    applies = any(float(after.get(f) or 0.0) > float(before.get(f) or 0.0) + 0.5 for f in _CANARY_FIELDS)
    if key:
        cache.put_carrier(key, applies)
    return answer("applies" if applies else "not_applied")


def _evaluate(engine: Any, slot: str, raw: str, *, context: str, weapon_set: int | None = None) -> dict[str, Any]:
    if weapon_set is None:
        return engine.evaluate_candidate(slot, raw, context=context)
    return engine.evaluate_candidate(slot, raw, context=context, weapon_set=weapon_set)


# ------------------------------------------------------------------------------------- weapon analysis (stage 2)

WEAPON_NOT_APPLIED = "PoB does not apply test stats to this weapon, so it could not be measured."
WEAPON_RESTORE_UNVERIFIED = "Switching weapon sets could not be verified, so this weapon was not measured."
_ROMAN = {1: "I", 2: "II", 3: "III"}
_PHYSICAL_SUFFIX = {1: "", 2: " Swap", 3: " Set 3"}


def weapon_set_name(number: int) -> str:
    return f"set {_ROMAN.get(int(number), str(number))}"


def weapon_set_unavailable_text(number: int) -> str:
    return f"PoB could not switch to weapon {weapon_set_name(number)}, so it was not measured."


class _WeaponSetBroken(Exception):
    """A weapon set switch or restore could not be verified; the bridge marked the session unhealthy."""

    def __init__(self, row: dict[str, Any]):
        super().__init__("weapon set restore not verified")
        self.row = row


def refuse_main_skill_change(result: dict[str, Any]) -> dict[str, Any]:
    """A weapon test that changes or invalidates the main skill measured something else: REJECTED, never a value."""
    if result.get("status") not in {"ok", "NO_SIGNAL"}:
        return result
    if not any(w.get("code") == "MAIN_SKILL_INVALID" for w in result.get("warnings") or []):
        return result
    return {
        **result,
        "status": "REJECTED",
        "error": "MAIN_SKILL_CHANGED",
        "message": "the test changed the main skill, so it measured a different skill",
        "confidence": "UNSUPPORTED",
    }


def _weapon_set_layout(engine: Any) -> dict[str, Any]:
    """Active weapon set, how many PoB offers and what each physical weapon slot holds. One set without the API."""
    getter = getattr(engine, "get_weapon_set_context", None)
    if not callable(getter):
        return {"active": 1, "count": 1, "items": {}}
    try:
        ctx = getter() or {}
    except EngineError:
        return {"active": 1, "count": 1, "items": {}}
    active = int(ctx.get("weapon_set") or 1)
    count = int(ctx.get("weapon_set_count") or 1)
    items = ctx.get("physical_weapon_items") or {}
    return {"active": active, "count": max(count, active), "items": items if isinstance(items, dict) else {}}


def _physical_weapon_slot(hand: str, number: int) -> str:
    return f"{hand}{_PHYSICAL_SUFFIX.get(int(number), '')}"


def _limited_slot_row(
    product_slot: str, pob_slot: str, row: dict[str, Any], needs: list[BuildNeed], compat_sets: dict[str, set[str]],
    reason: str,
) -> dict[str, Any]:
    return {
        "product_slot": product_slot,
        "pob_slot": pob_slot,
        "current_item": {"name": row.get("name"), "base_name": row.get("base_name"), "raw": row.get("raw")},
        "analysis_limited": True,
        "limited_reason": reason,
        "contribution": None,
        "probes": [],
        "opportunity": score_slot_opportunity(
            product_slot=product_slot, needs=needs, slot_probes=[], contribution=None, compat=compat_sets,
            analysis_limited=True, limited_reason=reason,
        ),
        "search_intent": {
            "contract_version": 1,
            "kind": "SearchIntent",
            "slot": product_slot,
            "required": [],
            "high_value": [],
            "useful": [],
            "low_value": [],
            "avoid": [],
            "analysis_limited": True,
            "note": reason,
            "price": None,
            "network": False,
        },
    }


def _recover_engine(engine: Any, build_path: str, context: str) -> None:
    """After a weapon set restore could not be verified the worker refuses work until the build is reloaded."""
    reload = getattr(engine, "ensure_build_ready", None)
    if callable(reload):
        try:
            reload(build_path, context=context)
        except EngineError:
            pass


def _validated_carrier(
    engine: Any, equipment: dict[str, dict[str, Any]], *, context: str, probes: ProbeEngine,
    cache: ProbeCache | None = None, identity: str = "",
) -> tuple[tuple[str, str] | None, bool]:
    """(carrier, had_candidates). The first equipped item that demonstrably accepts probe modifiers."""
    candidates = _carrier_candidates(equipment)
    seen: set[str] = set()
    for slot, raw in candidates:
        if raw in seen:
            continue
        seen.add(raw)
        if item_applies_probe_mods(engine, slot, raw, context=context, probes=probes, cache=cache, identity=identity):
            return (slot, raw), True
    return None, bool(candidates)


def not_applied_probe(definition: Any, *, slot: str = "") -> dict[str, Any]:
    """A probe whose experiment could not be established: REJECTED (not established), never NO_SIGNAL."""
    return {
        "probe_id": definition.probe_id,
        "status": "REJECTED",
        "error": PROBE_NOT_APPLIED,
        "message": "the probe modifier is not applied by the carrier item",
        "family": definition.family,
        "display_name": definition.label,
        "magnitude": definition.default_magnitude,
        "unit": definition.unit,
        "line": definition.line(definition.default_magnitude),
        "confidence": "UNSUPPORTED",
        "slot": slot,
    }


def _product_for_pob(pob_slot: str, item_type: str | None) -> str:
    try:
        return pob_slot_to_product(pob_slot, item_type=item_type).value
    except KeyError:
        return pob_slot.upper().replace(" ", "_")


class AnalysisYielded(Exception):
    def __init__(self, state: dict[str, Any]):
        super().__init__("analysis yielded to gameplay")
        self.state = state


def analyze_build(
    engine: Any,
    *,
    build_path: str,
    context: str = "MAP",
    profile: str | ValueProfile = ValueProfile.BALANCED,
    generation: int = 0,
    loadout: str = "",
    item_set: str = "",
    pob_path: str = "",
    cache: ProbeCache | None = None,
    catalog: ProbeCatalog | None = None,
    should_yield: YieldFn | None = None,
    on_progress: ProgressFn | None = None,
    slot_filter: str | None = None,
    resume: dict[str, Any] | None = None,
    build_intelligence: bool = True,
) -> dict[str, Any]:
    # build_intelligence=False is for single-slot callers (market search, SearchIntent): they keep the original global
    # probe set and do not build the sensitivity profile or priorities, so their cost does not grow with M5.5.
    started = time.perf_counter()
    selected = profile if isinstance(profile, ValueProfile) else ValueProfile(str(profile).upper())
    catalog = catalog or ProbeCatalog()
    cache = cache or ProbeCache()
    probes = ProbeEngine(engine, catalog=catalog, cache=cache)

    if hasattr(engine, "ensure_build_ready"):
        loaded = engine.ensure_build_ready(build_path, context=context)
    else:
        loaded = engine.load_build(build_path, context=context)
    from exilelens.baseline import apply_engine_identity

    apply_engine_identity(engine, loadout=loadout, item_set=item_set)
    metrics = engine.get_metrics(context)
    equipment = _equipment_map(engine.get_equipment())
    fingerprint = str(metrics.get("fingerprint_hash") or loaded.get("fingerprint_hash") or "")
    raw = metrics.get("raw") or metrics.get("metrics") or {}
    if not raw and "CombinedDPS" in metrics:
        raw = metrics
    build_info = {}
    if hasattr(engine, "get_build_info"):
        try:
            build_info = engine.get_build_info() or {}
        except Exception:
            build_info = loaded.get("build") or {}
    # Flat probes (+life, +armour, +resistance, +attribute) sized for what this character can roll at its level.
    sized = catalog.for_character_level(raw.get("CharacterLevel"), pob_path=pob_path)
    if sized is not catalog:
        catalog = sized
        probes.catalog = sized
    build_blob = build_info.get("build") if isinstance(build_info.get("build"), dict) else build_info
    build_name = str(build_blob.get("name") or build_blob.get("build_name") or loaded.get("build", {}).get("name") or loaded.get("build", {}).get("build_name") or "")
    primary = resolve_primary_metric(build_blob, raw)
    audit = build_state_audit(
        raw,
        primary_field=primary.pob_field,
        primary_confidence=primary.confidence.value,
    )
    baseline = AnalysisBaseline(
        build_path=str(build_path),
        build_name=build_name,
        loadout=loadout,
        item_set=item_set,
        context=context,
        profile=selected.value,
        generation=generation,
        fingerprint=fingerprint,
    )
    # M5.1: base Build Fingerprint from the data already loaded above (no extra PoB recalculation).
    base_fingerprint = build_fingerprint(raw=raw, baseline=baseline, primary=primary, audit=audit).to_dict()
    carrier, carrier_candidates_exist = _validated_carrier(
        engine, equipment, context=context, probes=probes, cache=cache, identity=baseline.probe_cache_prefix()
    )
    primary_owner = getattr(getattr(primary, "damage_owner", None), "value", "")
    global_ids = catalog.stage2_ids() if not build_intelligence else catalog.global_ids(
        minion_owned=primary_owner == "MINION",
        crit_chance=raw.get("CritChance") if primary_owner != "MINION" else None,
        ignite_dps=raw.get("IgniteDPS"),
        poison_dps=raw.get("PoisonDPS"),
    )
    skipped: list[dict[str, Any]] = []
    global_probes: list[dict[str, Any]] = []
    compat_sets = _compat_sets(pob_path) if pob_path else {}

    def progress(stage: str, **extra: Any) -> None:
        if on_progress:
            on_progress({"stage": stage, **extra})

    def check_yield(state: dict[str, Any]) -> None:
        if should_yield and should_yield():
            raise AnalysisYielded(state)

    progress("audit")

    if carrier:
        carrier_slot, carrier_raw = carrier
        # Stage 2: generic high-value families on a jewellery/armour carrier.
        for probe_id in global_ids:
            check_yield({"stage": "stage2", "global_probes": global_probes})
            definition = catalog.get(probe_id)
            if definition is None:
                skipped.append({"probe_id": probe_id, "reason": "unknown"})
                continue
            result = probes.run_probe(
                slot=carrier_slot,
                item_raw=carrier_raw,
                probe_id=probe_id,
                magnitude=definition.default_magnitude,
                baseline=baseline,
                profile=selected,
                primary_field=audit.primary_field,
                primary_confidence=audit.primary_confidence,
                context=context,
            )
            global_probes.append(result)
            progress("probe", probe_id=probe_id, slot=carrier_slot)

        # Exact deficit resistance probes.
        for need in audit.needs:
            if need.code not in {"RES_CAP_MISSING", "LOW_CHAOS_RES"} or not need.deficit:
                continue
            probe_id = {
                "fire_res": "FIRE_RES",
                "cold_res": "COLD_RES",
                "lightning_res": "LIGHTNING_RES",
                "chaos_res": "CHAOS_RES",
            }.get(need.metric)
            if not probe_id:
                continue
            mag = round(float(need.deficit))
            if mag <= 0:
                continue
            check_yield({"stage": "breakpoint", "global_probes": global_probes})
            result = probes.run_probe(
                slot=carrier_slot,
                item_raw=carrier_raw,
                probe_id=probe_id,
                magnitude=mag,
                baseline=baseline,
                profile=selected,
                primary_field=audit.primary_field,
                primary_confidence=audit.primary_confidence,
                context=context,
            )
            result["breakpoint_exact"] = True
            result["CAP_REACHED_AT"] = mag
            global_probes.append(result)

        # Selective nonlinearity for the strongest offense family.
        offense_ranked = sorted(
            [p for p in global_probes if p.get("family") == "offense" and p.get("status") == "ok"],
            key=lambda row: abs(float(row.get("score_delta") or 0)),
            reverse=True,
        )
        if offense_ranked:
            top = offense_ranked[0]["probe_id"]
            definition = catalog.get(top)
            if definition and definition.nonlinear_sampling:
                check_yield({"stage": "nonlinear", "global_probes": global_probes})
                curve = probes.sample_nonlinear(
                    slot=carrier_slot,
                    item_raw=carrier_raw,
                    probe_id=top,
                    baseline=baseline,
                    profile=selected,
                    should_yield=should_yield,
                    primary_field=audit.primary_field,
                    primary_confidence=audit.primary_confidence,
                    context=context,
                )
                for sample in curve["samples"]:
                    if sample not in global_probes and sample.get("magnitude") != catalog.require(top).default_magnitude:
                        global_probes.append({**sample, "nonlinear_sample": True})
                global_probes.append({"probe_id": top, "status": "curve", "linearity": curve["linearity"], "samples": curve["samples"]})
    else:
        skipped.append({"probe_id": "*", "reason": "carrier_ignores_probe_mods" if carrier_candidates_exist else "no_safe_carrier"})
        if carrier_candidates_exist:
            # Candidates exist but none accepts appended modifiers: the experiment is not established, which is not
            # the same as "no response". Report every global probe as REJECTED so coverage can say so.
            for probe_id in global_ids:
                definition = catalog.get(probe_id)
                if definition is not None:
                    global_probes.append(not_applied_probe(definition))

    if not carrier:
        # Attach MOVEMENT/OFFENSE needs only when probes exist.
        pass
    else:
        move = next((p for p in global_probes if p.get("probe_id") == "MOVEMENT_SPEED" and p.get("status") == "ok"), None)
        if move and float(move.get("score_delta") or 0) >= 4:
            audit.needs.append(
                BuildNeed(
                    code="MOVEMENT_OPPORTUNITY",
                    severity="medium",
                    metric="movement_speed",
                    current=audit.utility.get("movement_speed"),
                    target=None,
                    deficit=None,
                    explanation="Movement speed has meaningful mapping value on this baseline.",
                    confidence="medium",
                )
            )
        offense_probe = next((p for p in global_probes if p.get("family") == "offense" and float(p.get("score_delta") or 0) >= 6), None)
        if offense_probe:
            audit.needs.append(
                BuildNeed(
                    code="OFFENSE_OPPORTUNITY",
                    severity="medium",
                    metric=str(offense_probe.get("probe_id")),
                    current=audit.offense.get("primary"),
                    target=None,
                    deficit=None,
                    explanation=f"{offense_probe.get('display_name')} has high marginal value.",
                    confidence=str(offense_probe.get("confidence") or "medium").lower(),
                )
            )

    slot_results: list[dict[str, Any]] = []
    equipped_slots = [
        (pob_slot, row)
        for pob_slot, row in equipment.items()
        if pob_slot in EVALUABLE_POB_SLOTS and row.get("equipped") and (row.get("raw") or "").strip()
    ]
    identity = baseline.probe_cache_prefix()
    weapon_sets = _weapon_set_layout(engine)

    def contribution_for(pob_slot: str, item_raw: str, weapon_set: int | None) -> dict[str, Any] | None:
        """Strip the explicit mods (base and implicits stay; emptying a weapon slot would remove the main skill)."""
        try:
            stripped = _strip_explicits(item_raw)
            if stripped.strip() == item_raw.strip():
                return None
            evaluation = _evaluate(engine, pob_slot, stripped, context=context, weapon_set=weapon_set)
            probes.pob_recalcs += 1
            if evaluation.get("status") == "UNAVAILABLE":
                return {"status": "skipped", "reason": "weapon_set_unavailable"}
            from exilelens.analysis.probes import score_probe_metrics

            scored = score_probe_metrics(
                evaluation["baseline"]["metrics"],
                evaluation["candidate"]["metrics"],
                selected,
                primary_field=audit.primary_field,
                primary_confidence=audit.primary_confidence,
            )
            warnings = scored.get("warnings") or []
            if any(w.get("code") == "MAIN_SKILL_INVALID" for w in warnings):
                return {"status": "invalid", "reason": "neutralized item invalidated skills"}
            return {
                "status": "ok",
                "method": "strip_explicits",
                "offense_percent": (scored["metric_profile"].get("primary_offense") or {}).get("percent_delta"),
                "ehp_percent": (scored["metric_profile"].get("ehp") or {}).get("percent_delta"),
                "restore": evaluation.get("restore"),
            }
        except EngineError:
            return {"status": "skipped", "reason": "contribution_failed"}

    def regular_slot(pob_slot: str, row: dict[str, Any], product_slot: str, *, weapon_set: int | None = None) -> dict[str, Any]:
        """Armour, jewellery and off-hands. ``weapon_set`` set: an off-hand of an inactive weapon set, measured with
        that set active and never reusing the global (active set) results."""
        contribution = None
        slot_probe_rows: list[dict[str, Any]] = []
        per_probe_compat: dict[str, dict[str, Any]] = {}
        item_raw = str(row.get("raw") or "")
        scope = f"{pob_slot}|set{weapon_set}" if weapon_set is not None else ""
        slot_accepts_mods: bool | None = True if weapon_set is None and carrier and item_raw == carrier[1] else None
        # Stage 3: slot-compatible probes (reuse cache when same carrier/global already ran).
        for definition in catalog.all():
            check_yield({"stage": "slot", "slot": product_slot, "global_probes": global_probes})
            compat = (
                slot_compatibility(definition.probe_id, product_slot, pob_path=pob_path, base_name=row.get("base_name"))
                if pob_path
                else {"compatible": True, "confidence": "low"}
            )
            per_probe_compat[definition.probe_id] = compat
            if not compat.get("compatible"):
                skipped.append({"probe_id": definition.probe_id, "slot": product_slot, "reason": "slot_incompatible"})
                continue
            existing = None if weapon_set is not None else next(
                (
                    p
                    for p in global_probes
                    if p.get("probe_id") == definition.probe_id and p.get("magnitude") == definition.default_magnitude and p.get("status") in {"ok", "NO_SIGNAL", "REJECTED", "UNSUPPORTED_PROBE"}
                ),
                None,
            )
            if existing and existing.get("status") in {"ok", "NO_SIGNAL"}:
                row_probe = {**existing, "slot_compatible": True, "measured_on": existing.get("slot")}
            else:
                if slot_accepts_mods is None:
                    slot_accepts_mods = item_applies_probe_mods(
                        engine, pob_slot, item_raw, context=context, probes=probes, cache=cache,
                        identity=f"{identity}|{scope}" if scope else identity, weapon_set=weapon_set,
                    )
                if not slot_accepts_mods:
                    row_probe = not_applied_probe(definition, slot=pob_slot)
                    row_probe["slot_compatible"] = True
                    slot_probe_rows.append(row_probe)
                    continue
                row_probe = probes.run_probe(
                    slot=pob_slot,
                    item_raw=item_raw,
                    probe_id=definition.probe_id,
                    magnitude=definition.default_magnitude,
                    baseline=baseline,
                    profile=selected,
                    primary_field=audit.primary_field,
                    primary_confidence=audit.primary_confidence,
                    context=context,
                    weapon_set=weapon_set,
                    cache_scope=scope,
                )
                row_probe["slot_compatible"] = True
            slot_probe_rows.append(row_probe)

        if product_slot in SAFE_CONTRIBUTION_SLOTS:
            contribution = contribution_for(pob_slot, item_raw, weapon_set)

        opportunity = score_slot_opportunity(
            product_slot=product_slot,
            needs=audit.needs,
            slot_probes=slot_probe_rows,
            contribution=contribution,
            compat=compat_sets,
        )
        intent = build_search_intent(
            baseline=baseline,
            product_slot=product_slot,
            pob_slot=pob_slot,
            needs=audit.needs,
            probes=slot_probe_rows,
            opportunity=opportunity,
            profile=selected,
            slot_compat=per_probe_compat,
        )
        return {
            "product_slot": product_slot,
            "pob_slot": pob_slot,
            "current_item": {
                "name": row.get("name"),
                "base_name": row.get("base_name"),
                "raw": row.get("raw"),
            },
            "analysis_limited": False,
            "contribution": contribution,
            "probes": slot_probe_rows,
            "opportunity": opportunity,
            "search_intent": intent,
        }

    def weapon_slot(pob_slot: str, row: dict[str, Any], product_slot: str, *, set_number: int, active: bool) -> dict[str, Any]:
        """A weapon, measured with weapon-local tests on the equipped weapon in its own weapon set (stage 2)."""
        weapon_set = None if active else set_number
        item_raw = str(row.get("raw") or "")
        base_name = row.get("base_name")
        unique = str(row.get("rarity") or "").upper() in {"UNIQUE", "RELIC"}
        tags = weapon_base_tags(base_name, pob_path=pob_path)
        two_handed = bool(tags and tags & {"two_hand_weapon", "twohand"})
        scope = f"{pob_slot}|set{set_number}"
        facts = {"weapon": True, "weapon_set": set_number, "weapon_set_active": active, "unique": unique}

        def limited(reason: str) -> dict[str, Any]:
            return {**_limited_slot_row(product_slot, pob_slot, row, audit.needs, compat_sets, reason), **facts}

        applies = item_applies_probe_mods(
            engine, pob_slot, item_raw, context=context, probes=probes, cache=cache, identity=f"{identity}|{scope}",
            weapon_set=weapon_set, detail=True,
        )
        if applies == "unavailable":
            return limited(weapon_set_unavailable_text(set_number))
        if applies == "restore_failed":
            raise _WeaponSetBroken(limited(WEAPON_RESTORE_UNVERIFIED))
        if applies != "applies":
            return limited(WEAPON_NOT_APPLIED)

        slot_probe_rows: list[dict[str, Any]] = []
        per_probe_compat: dict[str, dict[str, Any]] = {}
        for probe_id, definition in WEAPON_PROBES.items():
            check_yield({"stage": "slot", "slot": product_slot, "global_probes": global_probes})
            on_base = weapon_probe_rolls_on_base(probe_id, base_name, pob_path=pob_path)
            compatible = on_base is not False  # unknown base or no PoB data: measure, the measurement decides
            per_probe_compat[probe_id] = {
                "probe_id": probe_id, "product_slot": product_slot, "compatible": compatible,
                "confidence": "high" if on_base else "low", "source": "pob_moditem_groups" if on_base is not None else "unknown",
            }
            if not compatible:
                skipped.append({"probe_id": probe_id, "slot": product_slot, "reason": "base_incompatible"})
                continue
            result = probes.run_probe(
                slot=pob_slot,
                item_raw=item_raw,
                probe_id=probe_id,
                magnitude=weapon_magnitude(probe_id, two_handed=two_handed),
                baseline=baseline,
                profile=selected,
                primary_field=audit.primary_field,
                primary_confidence=audit.primary_confidence,
                context=context,
                weapon_set=weapon_set,
                cache_scope=scope,
            )
            if result.get("status") == "UNAVAILABLE":
                return limited(weapon_set_unavailable_text(set_number))
            if result.get("status") == "RESTORE_FAILED" or result.get("error") == "RESTORE_FAILED":
                raise _WeaponSetBroken(limited(WEAPON_RESTORE_UNVERIFIED))
            result = refuse_main_skill_change(result)
            result["slot_compatible"] = True
            result["weapon_local"] = True
            result["weapon_set"] = set_number
            slot_probe_rows.append(result)
            progress("probe", probe_id=probe_id, slot=pob_slot)

        contribution = contribution_for(pob_slot, item_raw, weapon_set)
        opportunity = score_slot_opportunity(
            product_slot=product_slot,
            needs=audit.needs,
            slot_probes=slot_probe_rows,
            contribution=contribution,
            compat=compat_sets,
            unique=unique,
        )
        intent = build_search_intent(
            baseline=baseline,
            product_slot=product_slot,
            pob_slot=pob_slot,
            needs=audit.needs,
            probes=slot_probe_rows,
            opportunity=opportunity,
            profile=selected,
            slot_compat=per_probe_compat,
        )
        return {
            "product_slot": product_slot,
            "pob_slot": pob_slot,
            "current_item": {"name": row.get("name"), "base_name": row.get("base_name"), "raw": row.get("raw")},
            "analysis_limited": False,
            "contribution": contribution,
            "probes": slot_probe_rows,
            "opportunity": opportunity,
            "search_intent": intent,
            **facts,
        }

    def inactive_weapon_sets(broken: bool) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for number in range(1, weapon_sets["count"] + 1):
            if number == weapon_sets["active"]:
                continue
            for hand in ("Weapon 1", "Weapon 2"):
                item = weapon_sets["items"].get(_physical_weapon_slot(hand, number)) or {}
                if not str(item.get("raw") or "").strip():
                    continue
                product_slot = _product_for_pob(hand, item.get("type"))
                facts = {"weapon_set": number, "weapon_set_active": False}
                if broken:
                    rows.append({**_limited_slot_row(product_slot, hand, item, audit.needs, compat_sets, WEAPON_RESTORE_UNVERIFIED), **facts})
                    continue
                try:
                    if product_slot in WEAPON_PRODUCT_SLOTS:
                        row = weapon_slot(hand, item, product_slot, set_number=number, active=False)
                    else:
                        # The canary answer is cached under the same identity regular_slot uses, so this costs nothing.
                        canary = item_applies_probe_mods(
                            engine, hand, str(item.get("raw") or ""), context=context, probes=probes, cache=cache,
                            identity=f"{identity}|{hand}|set{number}", weapon_set=number, detail=True,
                        )
                        if canary == "restore_failed":
                            raise _WeaponSetBroken({**_limited_slot_row(product_slot, hand, item, audit.needs, compat_sets, WEAPON_RESTORE_UNVERIFIED), **facts})
                        if canary == "unavailable":
                            row = {**_limited_slot_row(product_slot, hand, item, audit.needs, compat_sets, weapon_set_unavailable_text(number)), **facts}
                        else:
                            row = {**regular_slot(hand, item, product_slot, weapon_set=number), **facts}
                            if any(p.get("error") == "RESTORE_FAILED" or p.get("status") == "RESTORE_FAILED" for p in row.get("probes") or []):
                                raise _WeaponSetBroken({**_limited_slot_row(product_slot, hand, item, audit.needs, compat_sets, WEAPON_RESTORE_UNVERIFIED), **facts})
                except _WeaponSetBroken as failure:
                    broken = True
                    row = failure.row
                    _recover_engine(engine, build_path, context)
                rows.append(row)
                progress("slot", slot=product_slot, weapon_set=number)
        return rows

    weapon_broken = False
    for pob_slot, row in equipped_slots:
        product_slot = _product_for_pob(pob_slot, row.get("type"))  # PoB item type ("Tower Shield", "Focus", "Quiver"), not the base name
        if slot_filter and slot_filter not in {product_slot, pob_slot}:
            skipped.append({"slot": product_slot, "reason": "filtered"})
            continue
        if product_slot in WEAPON_PRODUCT_SLOTS:
            if weapon_broken:
                slot_results.append(_limited_slot_row(product_slot, pob_slot, row, audit.needs, compat_sets, WEAPON_RESTORE_UNVERIFIED))
                continue
            try:
                slot_results.append(weapon_slot(pob_slot, row, product_slot, set_number=weapon_sets["active"], active=True))
            except _WeaponSetBroken as broken:
                weapon_broken = True
                slot_results.append(broken.row)
                _recover_engine(engine, build_path, context)
        else:
            slot_results.append(regular_slot(pob_slot, row, product_slot))
        progress("slot", slot=product_slot)

    ranked = sorted(
        slot_results,
        key=lambda row: (
            0 if row["opportunity"].get("score") is None else 1,
            -(row["opportunity"].get("score") or -1),
        ),
        reverse=True,
    )
    # sort: limited last, high scores first
    ranked.sort(key=lambda row: (row.get("analysis_limited") is True, -(row["opportunity"].get("score") or -1)))

    elapsed_ms = (time.perf_counter() - started) * 1000
    avg_probe = sum(probes.probe_times_ms) / len(probes.probe_times_ms) if probes.probe_times_ms else 0.0
    result = {
        "baseline": baseline.to_dict(),
        "audit": audit.to_dict(),
        "needs": [need.to_dict() if hasattr(need, "to_dict") else need for need in audit.needs],
        "global_probes": global_probes,
        "build_fingerprint": with_probe_signals(base_fingerprint, global_probes),
        # Analyze Build charts: baseline values the rest of the analysis does not keep (no extra PoB work).
        "chart_inputs": chart_inputs(raw),
        "slots": ranked,
        "skipped": skipped,
        "performance": {
            "elapsed_ms": elapsed_ms,
            "pob_recalcs": probes.pob_recalcs,
            "probe_count": len(probes.probe_times_ms),
            "average_probe_ms": avg_probe,
            "cache": cache.stats(),
        },
        "stale": False,
        "market": False,
        "network": False,
    }
    # M5.2: normalise the probes that just ran; no further PoB work.
    if build_intelligence:
        result["build_sensitivity"] = build_sensitivity(result)
        # M5.3: priorities from the measured sensitivity only (no PoB, no profile).
        result["build_priorities"] = build_priorities(result)
        # R1: the head of each priorities lane (no PoB, no profile, no new ranking).
        result["strongest_responses"] = strongest_responses(result["build_priorities"])
        # R1.5: one follow-up measurement (twice the tested change) for at most MAX_CURVES top stats. This is the only
        # R1.5 step that calls PoB; it runs here, inside the explicit analysis, and reuses the probe cache.
        if carrier:
            result["response_curves"] = measure_response_curves(
                probes, catalog, global_probes, result["build_priorities"],
                run_probe=lambda probe_id, magnitude: probes.run_probe(
                    slot=carrier[0], item_raw=carrier[1], probe_id=probe_id, magnitude=magnitude, baseline=baseline,
                    profile=selected, primary_field=audit.primary_field, primary_confidence=audit.primary_confidence,
                    context=context,
                ),
                before_probe=lambda: check_yield({"stage": "curves", "global_probes": global_probes}),
            )
            progress("curves")
            result["performance"].update(
                elapsed_ms=(time.perf_counter() - started) * 1000,
                pob_recalcs=probes.pob_recalcs,
                probe_count=len(probes.probe_times_ms),
                cache=cache.stats(),
            )
        # R1.5: the actionable layer is pure derivation over everything above.
        result["actionable"] = build_actionable(result)
    # Weapon analysis: the weapons (and off-hands) of the other weapon sets, each measured with its set made active
    # and restored. Last, so a set whose restore cannot be verified cannot disturb anything measured above. Kept out
    # of "slots" so every consumer that keys rows by product slot keeps seeing the active set only.
    if slot_filter is None and weapon_sets["count"] > 1:
        result["weapon_sets"] = inactive_weapon_sets(weapon_broken)
        result["performance"].update(
            elapsed_ms=(time.perf_counter() - started) * 1000,
            pob_recalcs=probes.pob_recalcs,
            probe_count=len(probes.probe_times_ms),
            cache=cache.stats(),
        )
    return result


def analyze_slot(engine: Any, **kwargs: Any) -> dict[str, Any]:
    slot = kwargs.pop("slot")
    kwargs.setdefault("build_intelligence", False)
    result = analyze_build(engine, slot_filter=slot, **kwargs)
    matches = [row for row in result["slots"] if row["product_slot"] == slot or row["pob_slot"] == slot]
    result["slot"] = matches[0] if matches else None
    return result


def search_intent_for_slot(engine: Any, **kwargs: Any) -> dict[str, Any]:
    result = analyze_slot(engine, **kwargs)
    slot = result.get("slot") or {}
    return slot.get("search_intent") or {"error": "slot_not_found", "network": False, "price": None}


def rescore_analysis(result: dict[str, Any], profile: str | ValueProfile) -> dict[str, Any]:
    """Reuse raw probe metrics; do not call PoB."""
    from exilelens.analysis.probes import score_probe_metrics

    selected = profile if isinstance(profile, ValueProfile) else ValueProfile(str(profile).upper())
    primary_field = (result.get("audit") or {}).get("primary_field") or "CombinedDPS"
    primary_confidence = (result.get("audit") or {}).get("primary_confidence") or "high"

    def _rescore_probe(probe: dict[str, Any]) -> dict[str, Any]:
        if "metric_profile" in probe and "value" in probe and probe.get("status") in {"ok", "NO_SIGNAL"}:
            # Reconstruct from stored metric_profile currents/candidates via existing value? Safer: keep raw if present.
            pass
        if probe.get("baseline_raw") and probe.get("probed_raw"):
            scored = score_probe_metrics(
                probe["baseline_raw"],
                probe["probed_raw"],
                selected,
                primary_field=primary_field,
                primary_confidence=primary_confidence,
            )
            probe = {**probe, **scored, "cache_hit": True}
        elif probe.get("metric_profile") and probe.get("resist_caps") is not None:
            from exilelens.items.value_profiles import score_profile

            probe = dict(probe)
            probe["value"] = score_profile(
                probe["metric_profile"],
                probe.get("resist_caps") or {},
                probe.get("warnings") or [],
                selected,
            )
            probe["score_delta"] = probe["value"]["score_delta"]
        return probe

    updated = dict(result)
    updated["global_probes"] = [_rescore_probe(dict(p)) for p in result.get("global_probes") or []]
    baseline = AnalysisBaseline(**result["baseline"])
    baseline = AnalysisBaseline(**{**baseline.to_dict(), "profile": selected.value})
    from exilelens.analysis.audit import BuildNeed

    needs = [BuildNeed(**need) if isinstance(need, dict) else need for need in result.get("needs") or []]

    def _rescore_slot(slot: dict[str, Any]) -> dict[str, Any]:
        slot = dict(slot)
        slot["probes"] = [_rescore_probe(dict(p)) for p in slot.get("probes") or []]
        if slot.get("analysis_limited"):
            return slot
        if slot.get("weapon"):
            # A main-skill change is a refusal whatever the profile.
            slot["probes"] = [refuse_main_skill_change(p) for p in slot["probes"]]
        compat = {p["probe_id"]: {"compatible": p.get("slot_compatible", False)} for p in slot["probes"] if p.get("probe_id")}
        slot["opportunity"] = score_slot_opportunity(
            product_slot=slot["product_slot"],
            needs=needs,
            slot_probes=slot["probes"],
            contribution=slot.get("contribution"),
            compat={k: {slot["product_slot"]} if v.get("compatible") else set() for k, v in compat.items()},
            unique=bool(slot.get("unique")),
        )
        slot["search_intent"] = build_search_intent(
            baseline=baseline,
            product_slot=slot["product_slot"],
            pob_slot=slot["pob_slot"],
            needs=needs,
            probes=slot["probes"],
            opportunity=slot["opportunity"],
            profile=selected,
            slot_compat=compat,
        )
        return slot

    slots = [_rescore_slot(slot) for slot in result.get("slots") or []]
    if "weapon_sets" in result:
        updated["weapon_sets"] = [_rescore_slot(slot) for slot in result.get("weapon_sets") or []]
    updated["slots"] = slots
    updated["baseline"] = baseline.to_dict()
    if result.get("build_fingerprint"):
        # Profile-independent facts are carried over unchanged; only profile-dependent signal scores refresh.
        updated["build_fingerprint"] = with_probe_signals(result["build_fingerprint"], updated["global_probes"])
    if result.get("build_sensitivity"):
        updated["build_sensitivity"] = build_sensitivity(updated)  # pure: measured response unchanged, scores refreshed
        updated["build_priorities"] = build_priorities(updated)  # profile independent: identical after any rescore
        updated["strongest_responses"] = strongest_responses(updated["build_priorities"])
        # Response curves are measurement evidence bound to the baseline: carried over, never re-measured here.
        updated["actionable"] = build_actionable(updated)
        previous_changes = (result.get("actionable") or {}).get("changes")
        if previous_changes:
            updated["actionable"]["changes"] = previous_changes
    return updated
