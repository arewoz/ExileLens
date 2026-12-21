"""Item Check per weapon set: the Set I / II / III tabs of the tooltip.

PoB calculates a build in ONE weapon set: the set of its main skill. Ordinary Item Check therefore compares a weapon
only with that set. For a weapon-family candidate on a build with more than one weapon set, this module runs the
same ordinary Item Check once more inside every other set that holds weapons: the bridge opens a verified weapon-set
view (`Engine.weapon_set_view`), the whole pipeline runs there unchanged (main skill, baseline, slots, ranking,
presentation all of that set), and the view is closed and verified before the next set.

Two steps, so the main set's result is never slower than before: :func:`plan_weapon_set_views` (one cheap bridge
call, on the Item Check path) gives the tabs with the other sets PENDING; :func:`measure_weapon_set_views` (a later,
low-priority lane request) fills them and stops between steps when a newer Item Check is waiting. The tooltip stays
on the set PoB calculates in and marks the set where the item does best.

Safety: a failed restore (closing the view, or the evaluation inside it) never touches the main result, which was
measured and verified before any view was opened; the engine forgets the build so the next request reloads it, and
no further set is measured on that state.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Callable

from exilelens.errors import EngineError, EvaluationInvalidBuildState, RestoreFailed, WorkerUnhealthy
from exilelens.items.best_slot import best_slot_sort_key, select_best_comparison
from exilelens.items.primary_metric import PrimarySkill

logger = logging.getLogger(__name__)

WEAPON_SLOTS = ("Weapon 1", "Weapon 2")
_ROMAN = {1: "I", 2: "II", 3: "III"}
_PHYSICAL_SUFFIX = {1: "", 2: " Swap", 3: " Set 3"}

STATUS_OK = "OK"
STATUS_EMPTY = "EMPTY"
STATUS_NOT_COMPATIBLE = "NOT_COMPATIBLE"
STATUS_UNAVAILABLE = "UNAVAILABLE"
STATUS_FAILED = "FAILED"
STATUS_SKIPPED = "SKIPPED"
#: Planned, not measured yet: the tab fills in when the other sets' lane request finishes.
STATUS_PENDING = "PENDING"

_FATAL = (RestoreFailed, WorkerUnhealthy, EvaluationInvalidBuildState)


def set_label(number: int) -> str:
    return f"Set {_ROMAN.get(int(number), str(number))}"


def is_weapon_candidate(result: dict[str, Any]) -> bool:
    """Only a weapon or off-hand belongs to a weapon set; rings, armour and jewels are shared by every set."""
    return any(
        str(row.get("pob_slot") or "") in WEAPON_SLOTS
        for row in (result.get("compatible_slots") or [])
        if isinstance(row, dict)
    )


def _weapons_of_set(context: dict[str, Any], number: int) -> list[str]:
    items = context.get("physical_weapon_items") or {}
    suffix = _PHYSICAL_SUFFIX.get(int(number), "")
    names: list[str] = []
    for slot in WEAPON_SLOTS:
        entry = items.get(f"{slot}{suffix}") or {}
        if entry.get("equipped"):
            names.append(str(entry.get("name") or entry.get("base_name") or "").strip())
    return names


def _tab_from_result(number: int, result: dict[str, Any], weapons: list[str]) -> dict[str, Any]:
    best = select_best_comparison(list(result.get("slot_comparisons") or [])) or {}
    outcome = best.get("evaluation_outcome") or {}
    return {
        "weapon_set": number,
        "label": set_label(number),
        "status": STATUS_OK,
        "skill": PrimarySkill.from_build_info(result.get("build") or {}).name,
        "weapons": weapons,
        "best_slot": str(best.get("pob_slot") or ""),
        "verdict": str(outcome.get("verdict") or best.get("verdict") or ""),
        "verdict_label": str(outcome.get("verdict_label") or best.get("verdict_label") or ""),
        "message": "",
    }


def _tab(number: int, status: str, message: str, weapons: list[str] | None = None) -> dict[str, Any]:
    return {
        "weapon_set": number, "label": set_label(number), "status": status, "skill": "", "weapons": weapons or [],
        "best_slot": "", "verdict": "", "verdict_label": "", "message": message,
    }


def _recommended(tabs: list[dict[str, Any]], results: dict[int, dict[str, Any]], active: int) -> int:
    """The set where the item does best: the same order as Item Check's best slot, across the sets' best slots.

    A tie keeps the set PoB calculates in."""
    ranked: list[tuple[tuple, int]] = []
    for tab in tabs:
        number = int(tab["weapon_set"])
        best = select_best_comparison(list((results.get(number) or {}).get("slot_comparisons") or []))
        if tab["status"] == STATUS_OK and best is not None:
            ranked.append((best_slot_sort_key(best), number))
    if not ranked:
        return active
    return min(ranked, key=lambda row: (row[0][:-1], row[1] != active, row[1]))[1]


def plan_weapon_set_views(result: dict[str, Any], engine: Any) -> dict[str, Any] | None:
    """The tabs Item Check shows right away, before any other weapon set is measured (one cheap bridge call).

    The set PoB calculates in carries ``result``'s outcome; a set without weapons is EMPTY; every other set is PENDING
    until :func:`measure_weapon_set_views` fills it. None when the item is no weapon or the build has one weapon set.
    """
    if not is_weapon_candidate(result) or not hasattr(engine, "weapon_set_view"):
        return None
    try:
        context = engine.get_weapon_set_context() or {}
    except EngineError:
        logger.exception("weapon set context unavailable; Item Check shows the main skill's set only")
        return None
    count = int(context.get("weapon_set_count") or 1)
    active = int(context.get("weapon_set") or (result.get("build") or {}).get("weapon_set") or 1)
    if count < 2:
        return None
    tabs: list[dict[str, Any]] = []
    for number in range(1, count + 1):
        weapons = _weapons_of_set(context, number)
        if number == active:
            tabs.append(_tab_from_result(number, result, weapons))
        elif not weapons:
            tabs.append(_tab(number, STATUS_EMPTY, f"No weapons in weapon {set_label(number).lower()}.", weapons))
        else:
            tabs.append(_tab(number, STATUS_PENDING, f"Checking weapon {set_label(number).lower()}…", weapons))
    return {
        "active": active,
        # Until the other sets are measured, the set PoB calculates in is the only one known.
        "recommended": active,
        "tabs": tabs,
        "results": {},
        "pending": any(tab["status"] == STATUS_PENDING for tab in tabs),
        "cancelled": False,
        "elapsed_ms": 0.0,
    }


def measure_weapon_set_views(
    planned: dict[str, Any],
    main_result: dict[str, Any],
    engine: Any,
    evaluate: Callable[[], dict[str, Any]],
    *,
    should_stop: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Measure the PENDING sets of ``planned`` and return the complete views (``planned`` itself is not changed).

    ``main_result`` is the ordinary Item Check of the set PoB calculates in, already restored and verified (only its
    slot comparisons and raw text are read). ``evaluate()`` runs that same Item Check again (never deferred) on
    whatever weapon set the engine is in. ``should_stop()`` is asked before each step that touches PoB: once it says
    yes (a newer Item Check is waiting) the open view is closed and the remaining sets are SKIPPED, and the views
    say ``cancelled`` so nobody keeps them as final.
    """
    started = time.perf_counter()
    stop = should_stop or (lambda: False)
    active = int(planned.get("active") or 1)
    item_raw = str((main_result.get("raw_input") or {}).get("raw_text") or "")
    tabs = [dict(tab) for tab in planned.get("tabs") or []]
    results: dict[int, dict[str, Any]] = {active: main_result}
    broken = False
    stopped = False
    for index, tab in enumerate(tabs):
        if tab.get("status") != STATUS_PENDING:
            continue
        number = int(tab["weapon_set"])
        weapons = list(tab.get("weapons") or [])
        if broken:
            tabs[index] = _tab(number, STATUS_SKIPPED, "Not checked: the previous weapon set could not be restored.", weapons)
            continue
        if stopped or stop():
            stopped = True
            tabs[index] = _tab(number, STATUS_SKIPPED, "Not checked: a newer Item Check came first.", weapons)
            continue
        try:
            fits = engine.resolve_compatible_slots(item_raw, weapon_set=number) if item_raw else {}
        except EngineError:
            logger.exception("weapon set %s slot check failed", number)
            fits = {}
        if not [slot for slot in (fits.get("compatible_slots") or []) if slot in WEAPON_SLOTS]:
            tabs[index] = _tab(number, STATUS_NOT_COMPATIBLE,
                               f"This item does not fit the weapons of {set_label(number).lower()}.", weapons)
            continue
        measured_tab, measured, broken, stopped = _measure_in_set(engine, evaluate, number, weapons, stop, active)
        tabs[index] = measured_tab
        if measured is not None:
            results[number] = measured

    views = dict(planned)
    views.update({
        "recommended": _recommended(tabs, results, active),
        "tabs": tabs,
        # The other sets' complete Item Check results, keyed by set number as text (JSON-safe). The active set's
        # result is the main result itself and is not repeated here.
        "results": {str(number): value for number, value in results.items() if number != active},
        "pending": False,
        "cancelled": stopped,
        "elapsed_ms": round((time.perf_counter() - started) * 1000, 1),
    })
    return views


def attach_weapon_set_views(
    result: dict[str, Any],
    engine: Any,
    evaluate: Callable[[], dict[str, Any]],
    *,
    should_stop: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Plan and measure in one go: ``result["weapon_set_views"]`` with every set measured.

    Returns ``result``; unchanged when the item is no weapon or the build has a single weapon set. The app plans on
    the Item Check path and measures in a later lane request; this is the same thing, synchronously.
    """
    planned = plan_weapon_set_views(result, engine)
    if planned is None:
        return result
    result["weapon_set_views"] = (
        measure_weapon_set_views(planned, result, engine, evaluate, should_stop=should_stop)
        if planned["pending"] else planned
    )
    return result


def merge_weapon_set_views(result: dict[str, Any], views: dict[str, Any]) -> bool:
    """Put the measured ``views`` into a result that still waits for them, keeping the set the player looks at.

    False (nothing changed) when ``result`` waits for nothing: no tabs, or already complete.
    """
    current = result.get("weapon_set_views")
    if not isinstance(current, dict) or not current.get("pending"):
        return False
    merged = dict(views)
    if current.get("shown") is not None:
        merged["shown"] = current["shown"]
    result["weapon_set_views"] = merged
    return True


def weapon_set_hint(views: dict[str, Any] | None, shown: int | None) -> dict[str, Any] | None:
    """The "Better in Set I: Meaningful Upgrade" line: the recommended set when the player looks at another one."""
    if not views or views.get("pending"):
        return None
    recommended = int(views.get("recommended") or 0)
    if not recommended or recommended == int(shown or views.get("active") or 0):
        return None
    tab = next((tab for tab in views.get("tabs") or [] if int(tab.get("weapon_set") or 0) == recommended), None)
    if tab is None or tab.get("status") != STATUS_OK:
        return None
    verdict = str(tab.get("verdict_label") or "").strip()
    text = f"Better in {set_label(recommended)}" + (f": {verdict}" if verdict else "")
    return {"weapon_set": recommended, "text": text, "verdict": str(tab.get("verdict") or "")}


def _unavailable_message(opened: dict[str, Any], number: int, active: int) -> str:
    """Why weapon set ``number`` is not checked, from the bridge's UNAVAILABLE answer."""
    if opened.get("reason") == "MAIN_SKILL_NOT_IN_SET":
        skill = str(opened.get("main_skill") or "").strip() or "Your main skill"
        return (f"{skill} is turned off for {set_label(number)} in Path of Building, and no other skill uses only this "
                f"set, so it is not checked. {set_label(active)} shows the result.")
    return f"PoB does not calculate any skill in weapon {set_label(number).lower()}."


def _measure_in_set(
    engine: Any, evaluate: Callable[[], dict[str, Any]], number: int, weapons: list[str], should_stop: Callable[[], bool],
    active: int = 1,
) -> tuple[dict[str, Any], dict[str, Any] | None, bool, bool]:
    """One other set: open the view, run Item Check, close and verify.

    Returns (tab, result or None, broken, stopped): ``stopped`` when a newer Item Check came while the view was open
    (the view is closed without measuring)."""
    try:
        opened = engine.weapon_set_view(number) or {}
    except _FATAL:
        logger.exception("weapon set %s could not be opened and the build was not restored", number)
        engine.invalidate_build()
        return _tab(number, STATUS_FAILED, "PoB could not switch weapon sets safely.", weapons), None, True, False
    except EngineError:
        logger.exception("weapon set %s could not be opened", number)
        return _tab(number, STATUS_UNAVAILABLE, f"PoB could not switch to weapon {set_label(number).lower()}.", weapons), None, False, False
    if opened.get("status") == "UNAVAILABLE":
        return _tab(number, STATUS_UNAVAILABLE, _unavailable_message(opened, number, active), weapons), None, False, False

    measured: dict[str, Any] | None = None
    tab: dict[str, Any]
    broken = False
    stopped = False
    try:
        if should_stop():
            stopped = True
            tab = _tab(number, STATUS_SKIPPED, "Not checked: a newer Item Check came first.", weapons)
        else:
            measured = evaluate()
            calc_set = int((measured.get("build") or {}).get("weapon_set") or 0)
            if calc_set != number:
                # The build was reloaded during the evaluation (e.g. saved in PoB): this is not that set's result.
                measured = None
                tab = _tab(number, STATUS_FAILED, "The build changed while this weapon set was checked.", weapons)
            else:
                tab = _tab_from_result(number, measured, weapons)
    except _FATAL:
        logger.exception("Item Check in weapon set %s left the build unverified", number)
        measured = None
        broken = True
        tab = _tab(number, STATUS_FAILED, "PoB could not restore the build after this weapon set.", weapons)
    except EngineError as exc:
        logger.info("Item Check in weapon set %s: %s", number, exc)
        measured = None
        tab = _tab(number, STATUS_FAILED, str(getattr(exc, "message", "") or exc) or "Not measured.", weapons)
    finally:
        if not broken:
            try:
                engine.weapon_set_view(None)
            except _FATAL:
                logger.exception("weapon set %s view did not restore the build", number)
                engine.invalidate_build()
                broken = True
            except EngineError:
                logger.exception("weapon set %s view could not be closed", number)
                engine.invalidate_build()
                broken = True
        else:
            engine.invalidate_build()
    if broken and measured is not None:
        # Measured fine, but the switch back failed: the numbers stand, the build will be reloaded.
        tab = _tab_from_result(number, measured, weapons)
    return tab, measured, broken, stopped


def weapon_set_result(result: dict[str, Any], number: int) -> dict[str, Any]:
    """The Item Check to show for weapon set ``number``: ``result`` itself for the set PoB calculates in, otherwise
    that set's own result carrying the request's metadata (identity, context, staleness)."""
    views = result.get("weapon_set_views") or {}
    if not views or int(number) == int(views.get("active") or 0):
        return result
    other = (views.get("results") or {}).get(str(int(number)))
    if not other:
        return result
    shown = dict(other)
    shown["request_meta"] = result.get("request_meta") or {}
    return shown


def shown_weapon_set_result(result: dict[str, Any]) -> dict[str, Any]:
    """The Item Check the overlay shows (``weapon_set_views["shown"]``, set by the overlay; the set PoB calculates in
    until the player picks another tab). Pinning takes this one, so a pinned item compares what was on screen."""
    views = result.get("weapon_set_views") or {}
    if not views:
        return result
    return weapon_set_result(result, int(views.get("shown") or views.get("active") or 1))
