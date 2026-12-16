"""Upgrade Finder of EvaluationController: per-slot upgrade search, upgrade session / watch and
recheck, live listings and the active-search open, slot check runs.

R5-A invariant: exilelens.upgrade.listings and the trade2 stack are imported lazily inside the
methods below, never at module level.
"""

from __future__ import annotations

import copy
import logging
import threading
from typing import Any, Protocol

from PySide6.QtCore import QObject, Signal

from exilelens.app.build_state import BaselineState, BuildInfo
from exilelens.app.settings import AppSettings, save_settings
from exilelens.errors import EngineError
from exilelens.upgrade.service import jewel_slot_rows, upgrade_slot_rows
from exilelens.upgrade.session import GROUP_UPGRADES, UpgradeSessionManager
from exilelens.upgrade.slot_map import SlotCheckRun, slot_opportunity
from exilelens.app.modules.registry import FeatureModule
from exilelens.price_check.league_resolver import MODE_AUTO, MODE_PINNED

from exilelens.app.controller_lane import PobLane, pob_head_hint, require_module
from exilelens.app.controller_worker import (
    UpgradeSearchRequest,
    UpgradeRecheckRequest,
)

# Same logger name as before the split: log records and filters stay unchanged.
logger = logging.getLogger("exilelens.app.controller")


class BaselineView(Protocol):
    """What Upgrades reads from Build: the loaded build and its current baseline."""

    build_info: BuildInfo
    baseline_state: BaselineState

    @property
    def baseline_generation(self) -> int: ...


class PrioritiesSource(Protocol):
    def current_build_priorities(self) -> Any: ...


class LeagueSource(Protocol):
    """What Upgrades needs from Price Check: the trade league and the league picker."""

    @property
    def league_catalog(self) -> Any: ...

    def resolve_price_check_league(self, *, allow_network: bool = True) -> Any: ...

    def apply_league_selection(self, league: str, *, pinned: bool = True) -> bool: ...


class UpgradesFeature(QObject):
    """Upgrade Finder: per-slot upgrade search, the active search (watch / recheck), live listings, the
    sorted trade-site open and the slot / jewel check runs.

    Owns: the upgrade runtime state (session manager, copied texts, rechecks, listings, the listing run and the
    slot / jewel runs). PoB work goes through the shared ``lane``.
    """

    state_message = Signal(str)
    upgrade_search_started = Signal(int, str, str)
    upgrade_search_finished = Signal(object)
    upgrade_search_failed = Signal(object)
    upgrade_session_changed = Signal(object)
    upgrade_slot_map_changed = Signal(object)
    upgrade_listings_changed = Signal(object)
    upgrade_search_opened = Signal(object)
    market_league_changed = Signal(str, str)
    #: Internal: the network thread hands the fetched listings back to the UI thread (run id, outcome or error).
    _upgrade_listings_fetched = Signal(int, object)

    def __init__(
        self,
        *,
        settings: AppSettings,
        lane: PobLane,
        error_context: Any,
        build: BaselineView,
        analysis: PrioritiesSource,
        price: LeagueSource,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.settings = settings
        self.lane = lane
        self.error_context = error_context
        self._build = build
        self._analysis = analysis
        self._price = price
        self._state: dict[str, Any] = {
            "sessions": UpgradeSessionManager(),
            "texts": {},  # request_id -> copied text, only while a search is active; memory only
            "rechecks": {},  # request_id -> content_hash
            "listings": {},  # request_id -> (run id, listing text); memory only
            "listing_run": {},  # the last "Find and check listings" run
            "slots": SlotCheckRun("slots"),
            "jewels": SlotCheckRun("jewels"),
        }
        self._upgrade_listings_fetched.connect(self._on_upgrade_listings_fetched)

    # --- UF-01 Upgrades ---------------------------------------------------------------------

    def _upgrade_state(self) -> dict[str, Any]:
        return self._state

    # --- calls from Item Check -----------------------------------------------------------------

    def remember_copied_text(self, request_id: int, text: str) -> None:
        """While a search is active, keep the copied text of an Item Check so its result can join the search."""
        if self._upgrade_state()["sessions"].active is not None:
            texts = self._upgrade_state()["texts"]
            texts[request_id] = text
            while len(texts) > 16:
                texts.pop(next(iter(texts)))

    def upgrade_equipment(self) -> Any:
        """The equipment captured with the current baseline (slot rows, never re-read from PoB on the UI thread)."""
        return (self._build.baseline_state.equipped_items or {}).get("raw") or {}

    def upgrade_context(self) -> dict[str, Any]:
        """What the Upgrades page needs to compose a search on the UI thread: build identity, priorities, league."""
        priorities = self._analysis.current_build_priorities()
        league = ""
        league_source = ""
        try:
            resolution = self._price.resolve_price_check_league(allow_network=False)
            context = getattr(resolution, "context", None)
            # A league that needs the player's confirmation is a guess: no link is built for it, the page asks instead.
            confirmed = not getattr(resolution, "needs_confirmation", False)
            if getattr(resolution, "resolved", False) and confirmed and context is not None:
                league = str(getattr(context, "league", "") or "")
                league_source = str(getattr(resolution, "source", "") or "")
        except Exception:  # noqa: BLE001 - the league only names the search; never block it
            league = ""
        return {
            "build": {
                "build_name": self._build.baseline_state.build_name or self._build.build_info.name,
                "fingerprint_hash": self._build.baseline_state.fingerprint,
                "context": self._build.baseline_state.context,
            },
            "priorities": priorities,
            "analysis_current": priorities is not None,
            # No silent "Standard": an unresolved league stays empty and the page asks the player to choose one.
            "league": league,
            "league_source": league_source,
            **self.upgrade_league_options(),
            "baseline_generation": self._build.baseline_generation,
            # Item Check's value profile: Stronger build weighs its search the way Item Check will judge it.
            "value_profile": str(self.settings.value_profile or "BALANCED"),
        }

    def upgrade_league_options(self) -> dict[str, Any]:
        """The trade-league picker on the Upgrades page: Auto-detect (``""``) plus the currently known leagues.

        The list is the cached league catalog plus the permanent leagues; while market prices are unavailable it is
        never refreshed from the network, so a pinned league that is no longer listed is still offered as is.
        """
        try:
            choices = list(self._price.league_catalog.selectable_leagues())
        except Exception:  # noqa: BLE001 - the picker degrades to Auto-detect only
            choices = []
        pinned = str(self.settings.market_league_mode or "").upper() == MODE_PINNED
        return {"league_choice": str(self.settings.market_league or "").strip() if pinned else "", "league_choices": choices}

    def set_upgrade_league(self, league: str) -> None:
        """Save the Upgrades page league choice: a league name pins it, ``""`` returns to Auto-detect."""
        cleaned = str(league or "").strip()
        if cleaned:
            self._price.apply_league_selection(cleaned, pinned=True)
            return
        self.settings.market_league_mode = MODE_AUTO
        self._price.league_catalog.write_to_settings(self.settings)
        save_settings(self.settings)
        self.market_league_changed.emit(str(self.settings.market_league or ""), self.settings.market_league_mode)

    def submit_upgrade_search(self, slot: str, mode: str, *, weapon_set: int = 1) -> int | None:
        """Queue one Upgrades search on the PoB lane, below Item Check and Analyze Build. Returns the request id."""
        if not require_module(
            FeatureModule.BUILD_ANALYSIS, message="Upgrades is disabled in current module preset.", state_message=self.state_message
        ):
            return None
        if not self._build.build_info.is_ready or self.lane.engine is None:
            self.upgrade_search_failed.emit({"slot": slot, "mode": mode, "code": "NO_BUILD_LOADED", "reason": "",
                                             "message": _not_ready_message(self._build.build_info.is_ready)})
            return None
        new_request_id = self.lane.next_request_id()
        request = UpgradeSearchRequest(
            request_id=new_request_id,
            slot=slot,
            mode=mode,
            weapon_set=weapon_set,
            baseline_generation=self._build.baseline_generation,
            pob_version=pob_head_hint(),
        )
        self.upgrade_search_started.emit(request.request_id, slot, mode)
        self.lane.scheduler.submit(request)
        return request.request_id

    # --- UF-02 active search ---------------------------------------------------------------

    def upgrade_learning_rows(self, slot: str, mode: str) -> list[dict[str, Any]]:
        """Listings Item Check judged in the search for this slot and mode (layer D). Memory only."""
        session = self._upgrade_state()["sessions"].session
        if session is None or session.slot != slot or session.mode != mode or session.state == "STALE":
            return []
        return session.learning_rows()

    def upgrade_session(self) -> dict[str, Any] | None:
        session = self._upgrade_state()["sessions"].session
        if session is None:
            return None
        data = session.to_dict()
        data["rechecking"] = len(self._upgrade_state()["rechecks"])
        return data

    def start_upgrade_watch(self, *, slot: str, slot_label: str, mode: str, mode_label: str, current_item: str,
                            url: str = "", league: str = "") -> dict[str, Any] | None:
        """The search was opened (on the trade site, or its link copied): it becomes the one active search."""
        self._upgrade_state()["sessions"].start(
            slot=slot,
            slot_label=slot_label,
            mode=mode,
            mode_label=mode_label,
            current_item=current_item,
            fingerprint=str(self._build.baseline_state.fingerprint or ""),
            baseline_generation=self._build.baseline_generation,
            url=url,
            league=league,
        )
        logger.info("upgrade_watch_started slot=%s mode=%s", slot, mode)
        data = self.upgrade_session()
        self.upgrade_session_changed.emit(data)
        return data

    def stop_upgrade_watch(self) -> None:
        self._upgrade_state()["sessions"].stop()
        self._upgrade_state()["texts"].clear()
        logger.info("upgrade_watch_stopped")
        self.upgrade_session_changed.emit(self.upgrade_session())

    # --- Upgrades "Find and check listings": dormant while market_policy.UPGRADE_LISTINGS_AUTHORIZED is False ---

    def upgrade_listings_state(self) -> dict[str, Any]:
        return dict(self._upgrade_state()["listing_run"])

    def _set_listing_run(self, run: dict[str, Any]) -> None:
        self._upgrade_state()["listing_run"] = run
        self.upgrade_listings_changed.emit(dict(run))

    def open_upgrade_search(self, *, slot: str, league: str, body: dict[str, Any] | None, fallback_url: str) -> bool:
        """One search request so the trade site opens the results sorted by Sum (a ?q= link loses the sort).

        Answers on ``upgrade_search_opened``; on any problem the answer carries the ?q= link as ``fallback``.
        Returns False (nothing sent) when fetching listings is off or there is no search."""
        # Imported here: the trade2 stack must not load at startup (R5-A).
        from exilelens.upgrade.listings import upgrade_listings_access

        if not upgrade_listings_access().network_permitted or not league or not body:
            return False
        thread = threading.Thread(target=self._open_search_thread, name="upgrade-open-search", daemon=True,
                                  args=(slot, league, copy.deepcopy(body), fallback_url))
        thread.start()
        return True

    def _open_search_thread(self, slot: str, league: str, body: dict[str, Any], fallback_url: str) -> None:
        from exilelens.upgrade.listings import ListingsError, open_search, upgrade_listings_client

        answer: dict[str, Any] = {"slot": slot, "url": "", "fallback": fallback_url, "message": ""}
        try:
            opened = open_search(upgrade_listings_client(), league, body)
            answer.update(url=opened.url, stats_kept=opened.stats_kept, floors_dropped=opened.floors_dropped)
        except ListingsError as exc:
            logger.info("upgrade_open_search_failed code=%s", exc.code)
            answer["message"] = exc.message
        except Exception as exc:  # noqa: BLE001 - the player still gets the plain link
            logger.warning("upgrade_open_search_failed error=%s", type(exc).__name__)
            answer["message"] = "The trade site couldn't sort this search."
        self.upgrade_search_opened.emit(answer)

    def fetch_upgrade_listings(self, *, slot: str, slot_label: str, mode: str, mode_label: str, current_item: str,
                               url: str, league: str, body: dict[str, Any] | None) -> bool:
        """One player click: search the trade site, fetch the best listings and Item Check each for the slot.

        The network part runs on its own thread; each listing then goes through the ordinary Item Check on the PoB
        lane and joins the active search like a copied item. Returns False when nothing was started."""
        from exilelens.upgrade.listings import item_class_for, upgrade_listings_access

        state = self._upgrade_state()
        previous = state["listing_run"]
        if previous.get("state") in {"SEARCHING", "CHECKING"}:
            return False
        run_id = int(previous.get("run_id") or 0) + 1
        access = upgrade_listings_access()
        problem = ""
        if not access.network_permitted:
            problem = access.reason
        elif not league:
            problem = "Choose a league first."
        elif not body:
            problem = "There is no search to send yet."
        elif self.lane.engine is None or not self._build.build_info.is_ready:
            problem = _not_ready_message(self._build.build_info.is_ready)
        if problem:
            self._set_listing_run({"run_id": run_id, "slot": slot, "state": "FAILED", "message": problem})
            return False
        self.start_upgrade_watch(slot=slot, slot_label=slot_label, mode=mode, mode_label=mode_label,
                                 current_item=current_item, url=url, league=league)
        self._set_listing_run({"run_id": run_id, "slot": slot, "state": "SEARCHING", "found": 0, "checked": 0,
                               "upgrades": 0, "total": 0, "message": ""})
        thread = threading.Thread(target=self._fetch_listings_thread, name="upgrade-listings", daemon=True,
                                  args=(run_id, league, copy.deepcopy(body), item_class_for(body)))
        thread.start()
        logger.info("upgrade_listings_started slot=%s mode=%s", slot, mode)
        return True

    def _fetch_listings_thread(self, run_id: int, league: str, body: dict[str, Any], item_class: str) -> None:
        from exilelens.upgrade.listings import ListingsError, find_listings, upgrade_listings_client

        try:
            outcome: object = find_listings(upgrade_listings_client(), league, body, item_class=item_class)
        except ListingsError as exc:
            outcome = exc
        except Exception as exc:  # noqa: BLE001 - the thread must always report back
            logger.warning("upgrade_listings_failed error=%s", type(exc).__name__)
            outcome = ListingsError("FAILED", "Fetching listings failed.")
        self._upgrade_listings_fetched.emit(run_id, outcome)

    def _on_upgrade_listings_fetched(self, run_id: int, outcome: object) -> None:
        from exilelens.upgrade.listings import ListingsError

        state = self._upgrade_state()
        run = dict(state["listing_run"])
        if run.get("run_id") != run_id:
            return
        if isinstance(outcome, ListingsError):
            logger.info("upgrade_listings_failed code=%s", outcome.code)
            self._set_listing_run({**run, "state": "FAILED", "message": outcome.message})
            return
        session = state["sessions"].active
        if session is None or session.slot != run.get("slot") or self.lane.engine is None:
            self._set_listing_run({**run, "state": "FAILED", "message": "The search ended before the listings arrived."})
            return
        listings = list(getattr(outcome, "listings", []) or [])
        for listing in listings:
            new_request_id = self.lane.next_request_id()
            request = UpgradeRecheckRequest(request_id=new_request_id, content_hash="", text=listing.text,
                                            baseline_generation=self._build.baseline_generation)
            state["listings"][request.request_id] = (run_id, listing.text)
            self.lane.scheduler.submit(request)
        logger.info("upgrade_listings_fetched total=%s found=%s searches=%s fetches=%s stats_kept=%s",
                    getattr(outcome, "total", 0), len(listings), getattr(outcome, "searches", 0),
                    getattr(outcome, "fetches", 0), getattr(outcome, "stats_kept", None))
        self._set_listing_run({**run, "state": "CHECKING" if listings else "DONE", "found": len(listings),
                               "total": int(getattr(outcome, "total", 0) or 0), "skipped": getattr(outcome, "skipped", 0),
                               "stats_kept": getattr(outcome, "stats_kept", None),
                               "floors_dropped": bool(getattr(outcome, "floors_dropped", False))})

    def _on_upgrade_listing_checked(self, listing: tuple[int, str], payload: object, error: Exception | None) -> None:
        run_id, text = listing
        state = self._upgrade_state()
        run = dict(state["listing_run"])
        data = dict(payload) if isinstance(payload, dict) else {}
        upgrade = False
        if error is not None:
            logger.warning("upgrade_listing_check_failed code=%s", getattr(error, "code", type(error).__name__))
        elif data.get("baseline_generation") == self._build.baseline_generation:
            try:
                row, _line = state["sessions"].ingest(data.get("result") or {}, text=text)
            except Exception:  # noqa: BLE001 - one bad listing must not end the run
                logger.exception("upgrade_listing_ingest_failed")
                row = None
            upgrade = row is not None and row.group == GROUP_UPGRADES
        if run.get("run_id") == run_id:
            run["checked"] = int(run.get("checked") or 0) + 1
            run["upgrades"] = int(run.get("upgrades") or 0) + int(upgrade)
            if not any(pending == run_id for pending, _text in state["listings"].values()):
                run["state"] = "DONE"
            self._set_listing_run(run)
        self.upgrade_session_changed.emit(self.upgrade_session())

    def feed_session(self, request_id: int, result: dict[str, Any]) -> None:
        """Adds a finished Item Check to the active search when it fits the searched slot (board H overlay line).

        Runs after Item Check decided; it never changes the verdict or the result, it only adds the line."""
        state = self._upgrade_state()
        text = state["texts"].pop(request_id, "")
        manager = state["sessions"]
        if manager.active is None or not text:
            return
        try:
            row, line = manager.ingest(result, text=text)
        except Exception:  # noqa: BLE001 - the search list must never break Item Check
            logger.exception("upgrade_session_ingest_failed")
            return
        if row is not None and line:
            result["upgrade_search_line"] = {"text": line, "slot": manager.active.slot}
        self.upgrade_session_changed.emit(self.upgrade_session())

    def _current_item_name(self, slot: str) -> str:
        equipment = self.upgrade_equipment()
        rows = upgrade_slot_rows(equipment) + jewel_slot_rows(equipment)
        return next((str(row.get("item_name") or "") for row in rows if row.get("slot") == slot), "")

    def on_baseline_changed(self, _state: object = None) -> None:
        state = self._upgrade_state()
        fingerprint = str(self._build.baseline_state.fingerprint or "")
        session = state["sessions"].session
        if session is not None and fingerprint and state["sessions"].build_changed(
            fingerprint, current_item=self._current_item_name(session.slot)
        ):
            state["texts"].clear()
            state["rechecks"].clear()
            logger.info("upgrade_watch_stale slot=%s", session.slot)
            self.upgrade_session_changed.emit(self.upgrade_session())
        changed = False
        for run in (state["slots"], state["jewels"]):
            if run.status != "IDLE" and run.generation != self._build.baseline_generation:
                run.reset()
                changed = True
        if changed:
            self.upgrade_slot_map_changed.emit(self.slot_check_state())

    def recheck_upgrade_session(self) -> int:
        """ "Check again": Item Check for every stored copied item against the current build. Returns how many."""
        state = self._upgrade_state()
        session = state["sessions"].session
        if session is None or self.lane.engine is None or not self._build.build_info.is_ready:
            return 0
        state["rechecks"].clear()
        for content_hash, text in session.texts():
            new_request_id = self.lane.next_request_id()
            request = UpgradeRecheckRequest(
                request_id=new_request_id,
                content_hash=content_hash,
                text=text,
                baseline_generation=self._build.baseline_generation,
            )
            state["rechecks"][request.request_id] = content_hash
            self.lane.scheduler.submit(request)
        if not state["rechecks"]:
            self._finish_upgrade_recheck()
        logger.info("upgrade_recheck_started items=%s", len(state["rechecks"]))
        self.upgrade_session_changed.emit(self.upgrade_session())
        return len(state["rechecks"])

    def _finish_upgrade_recheck(self) -> None:
        state = self._upgrade_state()
        session = state["sessions"].session
        if session is None:
            return
        state["sessions"].recheck_done(
            str(self._build.baseline_state.fingerprint or ""),
            self._current_item_name(session.slot),
            self._build.baseline_generation,
        )

    def on_upgrade_recheck_finished(self, request_id: int, payload: object, error: Exception | None) -> None:
        self.lane.complete_request(request_id)
        state = self._upgrade_state()
        listing = state["listings"].pop(request_id, None)
        if listing is not None:
            self._on_upgrade_listing_checked(listing, payload, error)
            return
        content_hash = state["rechecks"].pop(request_id, None)
        session = state["sessions"].session
        if content_hash is None or session is None:
            return
        data = dict(payload) if isinstance(payload, dict) else {}
        stored = session.rows.get(content_hash)
        if error is not None:
            logger.warning("upgrade_recheck_failed code=%s", getattr(error, "code", type(error).__name__))
        elif data.get("baseline_generation") == self._build.baseline_generation and stored is not None:
            state["sessions"].replace_row(data.get("result") or {}, text=stored.text)
        if not state["rechecks"]:
            self._finish_upgrade_recheck()
        self.upgrade_session_changed.emit(self.upgrade_session())

    # --- UF-05 slot map -----------------------------------------------------------------------

    def slot_check_state(self) -> dict[str, Any]:
        state = self._upgrade_state()
        return {"slots": state["slots"].to_dict(), "jewels": state["jewels"].to_dict()}

    def start_slot_check(self, *, jewels: bool = False) -> bool:
        """Checks the equipped slots (or, on request, the jewel sockets) one at a time. Stoppable between slots."""
        if not require_module(
            FeatureModule.BUILD_ANALYSIS, message="Upgrades is disabled in current module preset.", state_message=self.state_message
        ):
            return False
        state = self._upgrade_state()
        run = state["jewels" if jewels else "slots"]
        if not self._build.build_info.is_ready or self.lane.engine is None:
            run.abort("NO_BUILD")
            self.upgrade_slot_map_changed.emit(self.slot_check_state())
            return False
        equipment = self.upgrade_equipment()
        if run.status == "STOPPED" and run.generation == self._build.baseline_generation:
            run.resume()
        elif run.status != "RUNNING":
            rows = jewel_slot_rows(equipment) if jewels else upgrade_slot_rows(equipment)
            # Decision 10: jewel sockets never enter the background slot check. Empty slots have nothing to measure.
            run.start([row for row in rows if row.get("equipped")], generation=self._build.baseline_generation)
        self._submit_next_slot_check(run)
        self.upgrade_slot_map_changed.emit(self.slot_check_state())
        return True

    def on_analysis_finished(self, payload: object) -> None:
        """A full build analysis finished (tree analyses and partial payloads share the signal): check the slots."""
        if not isinstance(payload, dict) or "slots" not in payload:
            return
        if str(payload.get("kind") or "").startswith("tree") or payload.get("nodes"):
            return
        self.auto_slot_check()

    def auto_slot_check(self) -> bool:
        """D3: after a full analysis the slots are checked on their own, queued on the worker behind it.

        Once per build state: a check of this build that is running, done or stopped by the player is left alone, and
        a disabled module, a missing build or a missing engine start nothing (and say nothing; no one asked)."""
        from exilelens.app.modules.registry import is_enabled

        if not is_enabled(FeatureModule.BUILD_ANALYSIS):
            return False
        if not self._build.build_info.is_ready or self.lane.engine is None:
            return False
        run = self._upgrade_state()["slots"]
        if run.status == "RUNNING":
            return False
        if run.generation == self._build.baseline_generation and run.status in {"DONE", "STOPPED"}:
            return False
        return self.start_slot_check()

    def stop_slot_check(self, *, jewels: bool = False) -> None:
        run = self._upgrade_state()["jewels" if jewels else "slots"]
        request_id = run.request_id
        run.stop()
        active = self.lane.scheduler.active
        if request_id is not None and getattr(active, "request_id", None) != request_id:
            # Still queued: drop it. A slot already running finishes and its result is ignored.
            self.lane.scheduler.complete_by_id(request_id)
        self.upgrade_slot_map_changed.emit(self.slot_check_state())

    def reset_slot_check(self, *, jewels: bool = False) -> None:
        """Forget a finished check so "Check again" measures every slot afresh."""
        run = self._upgrade_state()["jewels" if jewels else "slots"]
        if run.status != "RUNNING":
            run.reset()

    def _submit_next_slot_check(self, run: SlotCheckRun) -> None:
        if run.request_id is not None:
            return
        slot = run.next_slot()
        if slot is None:
            return
        new_request_id = self.lane.next_request_id()
        request = UpgradeSearchRequest(
            request_id=new_request_id,
            slot=str(slot["slot"]),
            mode="BETTER_FOR_BUILD",
            weapon_set=int(slot.get("weapon_set") or 1),
            baseline_generation=self._build.baseline_generation,
            pob_version=pob_head_hint(),
            purpose=run.kind,
            priority=30 if run.kind == "jewels" else 33,
        )
        run.request_id = request.request_id
        self.lane.scheduler.submit(request)

    def _on_slot_check_finished(self, purpose: str, request_id: int, data: dict[str, Any], error: Exception | None) -> None:
        from exilelens.upgrade.view import failure_state

        run = self._upgrade_state()[purpose]
        if run.request_id != request_id:
            return  # stopped or reset meanwhile
        slot = str(data.get("slot") or run.current)
        meta = data.get("request_meta") or {}
        if meta.get("baseline_generation", self._build.baseline_generation) != self._build.baseline_generation:
            run.reset()
        elif error is not None:
            code = str(getattr(error, "code", "") or type(error).__name__)
            reason = str((getattr(error, "details", None) or {}).get("reason") or "")
            words = failure_state({"code": code, "reason": reason})
            logger.warning("slot_check_failed slot=%s code=%s reason=%s", slot, code, reason)
            if words in {"POB_NOT_CONNECTED", "QUERYMODS_MISSING", "POB_INCOMPATIBLE", "NO_BUILD"}:
                run.abort(words)
            else:
                run.fail(slot, "No trade search for this slot." if words == "UNSUPPORTED_SLOT" else "Couldn't check this slot.")
        else:
            context = self.upgrade_context()
            try:
                row = slot_opportunity(
                    data.get("generator") or {},
                    slot_row=run.slot_row(slot),
                    fields=data.get("slot_facts") or {},
                    priorities=context.get("priorities"),
                    profile=context.get("value_profile"),
                )
                run.record(slot, row)
            except Exception:  # noqa: BLE001 - one slot never stops the map
                logger.exception("slot_check_row_failed slot=%s", slot)
                run.fail(slot, "Couldn't check this slot.")
        self._submit_next_slot_check(run)
        self.upgrade_slot_map_changed.emit(self.slot_check_state())

    def on_upgrade_search_finished(self, request_id: int, payload: object, error: Exception | None) -> None:
        self.lane.complete_request(request_id)
        data = dict(payload) if isinstance(payload, dict) else {}
        purpose = str(data.get("purpose") or (data.get("request_meta") or {}).get("purpose") or "page")
        if purpose in {"slots", "jewels"}:
            self._on_slot_check_finished(purpose, request_id, data, error)
            return
        if error is not None:
            code = str(getattr(error, "code", "") or type(error).__name__)
            reason = str((getattr(error, "details", None) or {}).get("reason") or "")
            if isinstance(error, EngineError):
                from exilelens.error_catalog.integration import record_engine_error

                record_engine_error(self.error_context, error, subsystem="upgrades", stage="trade_weights")
            else:
                from exilelens.error_catalog.integration import record_exception

                record_exception(self.error_context, error, subsystem="upgrades", stage="trade_weights")
            logger.warning("upgrade_search_failed slot=%s code=%s reason=%s", data.get("slot"), code, reason)
            self.upgrade_search_failed.emit({
                "request_id": request_id,
                "slot": data.get("slot"),
                "mode": data.get("mode"),
                "code": code,
                "reason": reason,
                "message": str(getattr(error, "message", "") or error),
            })
            return
        meta = data.get("request_meta") or {}
        data["stale"] = meta.get("baseline_generation", self._build.baseline_generation) != self._build.baseline_generation
        diagnostics = (data.get("generator") or {}).get("diagnostics") or {}
        logger.info(
            "upgrade_search slot=%s mode=%s cached=%s calc_calls=%s seconds=%s",
            data.get("slot"), data.get("mode"), data.get("from_cache"),
            diagnostics.get("calc_calls"), diagnostics.get("generator_seconds"),
        )
        self.upgrade_search_finished.emit(data)


def _not_ready_message(build_ready: bool) -> str:
    """A loaded build with Path of Building not (yet) running is not "No build loaded": say which one is missing."""
    return "Path of Building is not running yet. Try again in a moment." if build_ready else "No build loaded."
