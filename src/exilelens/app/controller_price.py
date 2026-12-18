"""Price check of EvaluationController: league resolution and the league catalog, the price check
session / capture routing, budgeted and paced lookups, queued live refresh, the panel model,
refine-last-price and the market-only diagnostic.

R5-A invariant: live price modules (trade2 client / transport / providers) are imported lazily
inside the methods below, never at module level.
"""

from __future__ import annotations

import logging
from typing import Any, Protocol

from PySide6.QtCore import QObject, QPoint, QTimer, Signal

from exilelens.app.controller_lane import PobLane
from exilelens.app.external_clipboard_capture import ExternalClipboardRouter
from exilelens.app.price_check_capture import PriceCheckCaptureCoordinator
from exilelens.app.price_check_hotkey import PriceCheckHotkeyController
from exilelens.app.settings import AppSettings, known_market_league, save_settings
from exilelens.items.raw_input import RawItemInput
from exilelens.app.external_clipboard_capture import ExternalClipboardCandidate, ExternalClipboardDecision
from exilelens.app.price_check_session import PriceCheckSession
from exilelens.platform.windows.cursor import get_cursor_pos_physical
from exilelens.platform.windows.foreground_info import evaluate_poe_foreground_match
from exilelens.price_check.capture_diagnostics import CapturePhase, log_capture_phase
from exilelens.price_check.cache import PriceCheckCache
from exilelens.price_check.diagnostic_mode import load_market_fixture_text
from exilelens.price_check.factory import build_default_price_check_providers, build_market_only_price_check_providers
from exilelens.price_check.build_league import read_build_league
from exilelens.price_check.league_catalog import LeagueCatalog
from exilelens.price_check.league_resolver import (
    MODE_PINNED,
    LeagueResolution,
    describe_resolution,
    resolve_market_league,
)
from exilelens.price_check.models import CompiledPriceCheckRequest, PriceCheckRequest as DomainPriceCheckRequest
from exilelens.price_check.presentation import (
    build_capture_test_presentation,
    build_market_only_presentation,
    build_price_check_acquisition_failure,
    build_price_check_league_required,
    build_price_check_queued,
)
from exilelens.price_check.service import PriceCheckService

# Same logger name as before the split: log records and filters stay unchanged.
logger = logging.getLogger("exilelens.app.controller")

COPIED_ITEM_HOTKEY_DECISION = "copied_item_hotkey"
COPIED_ITEM_EMPTY_MESSAGE = "No item on the clipboard. Click Copy Item on a listing, then press the shortcut again."


class ItemCheckEntry(Protocol):
    """What Price Check needs from Item Check: the Shift+C capture hands the copied item over to it."""

    @property
    def last_clipboard_sequence(self) -> int | None: ...

    def submit_clipboard_text(self, text: str, **kwargs: Any) -> int | None: ...

    def remember_request_anchor(self, request_id: int, anchor: tuple[int, int]) -> None: ...

    def copy_anchor_for_request(self, request_id: int) -> tuple[int, int] | None: ...

    def note_copy_anchor(self, anchor: tuple[int, int]) -> None: ...

    def remember_capture_anchor(self, capture_id: int, anchor: tuple[int, int]) -> None: ...

    def fail_owned_capture(self, capture_id: int | None, message: str) -> int: ...


class CaptureSessionSource(Protocol):
    @property
    def active_capture_session(self) -> Any: ...


class BuildInfoSource(Protocol):
    build_info: Any


class PriceCheckFeature(QObject):
    """Price check: league resolution and the league catalog, the Shift+C capture routing, budgeted and paced
    lookups, queued live refresh, the panel model, refine-last-price and the market-only diagnostic.

    Owns: the price check service and its cache, the lazily created market-only service, the in-flight / active /
    latest price check ids, the price check session, the league catalog, the pending league request, the queued
    refreshes and their timers, the last price check (item, result, presentation) and the external clipboard router
    with its counters. The capture coordinator and the hotkey are shared services handed in by the facade.
    """

    state_message = Signal(str)
    price_check_started = Signal(int)
    price_check_captured = Signal(int, dict)
    price_check_finished = Signal(int, object)
    refine_last_price_requested = Signal()
    league_selection_required = Signal(int, object, str, str)
    market_league_changed = Signal(str, str)

    def __init__(
        self,
        *,
        settings: AppSettings,
        lane: PobLane,
        price_check_capture: PriceCheckCaptureCoordinator,
        price_check_hotkey: PriceCheckHotkeyController,
        items: ItemCheckEntry,
        market: CaptureSessionSource,
        build: BuildInfoSource,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.settings = settings
        self.lane = lane
        self.price_check_capture = price_check_capture
        self.price_check_hotkey = price_check_hotkey
        self._items = items
        self._market = market
        self._build = build
        self._last_price_check_item_raw = ""
        self._last_price_check_result = None
        self._last_price_check_presentation: dict[str, Any] = {}
        self._external_clipboard_router = ExternalClipboardRouter()
        self._external_clipboard_counts: dict[str, int] = {}
        self._last_external_clipboard_decision = "(none)"
        self._price_check_cache = PriceCheckCache()
        # R5-A: one central market-access decision. The legacy `live_market_mode` setting is ignored; the provider chain and the
        # production transport both follow `market_policy.resolve_market_access` (off by default; the live provider is unauthorized).
        from exilelens.price_check.market_policy import live_market_mode_for_settings

        _market_mode = live_market_mode_for_settings(settings)
        self._price_check_service = PriceCheckService(
            providers=build_default_price_check_providers(
                observations_fn=self._price_check_observations,
                league=known_market_league(settings),
                cache=self._price_check_cache,
                live_market_mode=_market_mode,
                diagnostic_mode=settings.price_check_diagnostic_mode,
            ),
            cache=self._price_check_cache,
            live_market_mode=_market_mode,
            settings_strict_live=settings.strict_live,
            diagnostic_mode=settings.price_check_diagnostic_mode,
        )
        # R5-A: the legacy market-only service builds the live trade provider stack, so it is created on first use, never at startup.
        self._market_only_service: PriceCheckService | None = None
        self._price_check_inflight = False
        self._active_price_check_id: int | None = None
        self._latest_price_check_id = 0
        self._price_check_session = PriceCheckSession()
        self._league_catalog: LeagueCatalog | None = None
        self._pending_league_request: tuple[str, int, tuple[int, int] | None] | None = None
        self._queued_refreshes: dict[str, tuple[str, int, tuple[int, int] | None, Any, Any]] = {}
        self._queued_timers: dict[str, QTimer] = {}

    def _price_check_observations(self) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        session = self._market.active_capture_session
        if session is None:
            return rows
        for obs in session.observations:
            price = obs.price
            rows.append(
                {
                    "observation_id": obs.observation_id,
                    "item_raw": obs.item_raw,
                    "content_hash": obs.content_hash,
                    "price_amount": price.amount if price else None,
                    "price_currency": price.currency if price else None,
                    "league": known_market_league(self.settings) or None,
                }
            )
        return rows

    def _character_league_for_price_check(self) -> str | None:
        live_sync = getattr(self, "_live_gear_sync", None)
        if live_sync is None:
            return None
        snapshot = getattr(getattr(live_sync, "state", None), "snapshot", None)
        if snapshot is None:
            return None
        league = getattr(snapshot, "league", None)
        return str(league).strip() if league else None

    @property
    def league_catalog(self) -> LeagueCatalog:
        if self._league_catalog is None:
            self._league_catalog = LeagueCatalog.from_settings(self.settings)
        return self._league_catalog

    def refresh_league_catalog(self, *, force: bool = False):
        """Refresh the cached league list and persist it. Safe to call on a 429."""
        catalog = self.league_catalog
        result = catalog.refresh(force=force)
        if not result.from_cache:
            catalog.write_to_settings(self.settings)
            save_settings(self.settings)
        return result

    def _build_league_for_price_check(self) -> str | None:
        """League of the character the loaded build was imported from, when PoB recorded one.

        PoB writes it as ``<Import lastLeague>`` when the player imports a character (price_check/build_league.py);
        a build made by hand, or from a share code, has none and this returns None. Solo Self-Found leagues have no
        trade market and are ignored. A league missing from a fresh live league list has ended and is ignored too.
        Each league seen is remembered in the picker list. The league is never inferred from a character name or any
        other unsafe heuristic.
        """
        for holder in (getattr(self._build, "build_info", None),):
            league = getattr(holder, "league", None)
            cleaned = str(league or "").strip()
            if cleaned:
                return cleaned
        build_info = getattr(self._build, "build_info", None)
        try:
            league = read_build_league(getattr(build_info, "path", None))
        except Exception:  # noqa: BLE001 - a league hint must never break a price check or a search
            league = None
        if not league:
            return None
        catalog = self.league_catalog
        if catalog.leagues and not catalog.is_stale and not catalog.is_live_listed(league):
            return None
        if catalog.observe(league):
            catalog.write_to_settings(self.settings)
            try:
                save_settings(self.settings)
            except Exception:  # noqa: BLE001 - remembering the league is a convenience
                logger.warning("price_check_league could not save the observed league list")
        return league

    def _get_market_only_service(self) -> PriceCheckService:
        """Create (once) the legacy market-only service. Central market access still applies: its production transport is the
        AuthorizedTransport, and there is no market-only bypass."""
        if self._market_only_service is None:
            self._market_only_service = PriceCheckService(
                providers=build_market_only_price_check_providers(
                    league=known_market_league(self.settings),
                    cache=PriceCheckCache(live_ttl_seconds=0.0),
                ),
                cache=PriceCheckCache(live_ttl_seconds=0.0),
                strict_live=True,
                diagnostic_mode="market_only",
            )
        return self._market_only_service

    def resolve_price_check_league(self, *, allow_network: bool = True) -> LeagueResolution:
        resolution = resolve_market_league(
            settings_league=self.settings.market_league,
            detected_league=self.settings.market_league_detected,
            settings_mode=self.settings.market_league_mode,
            character_league=self._character_league_for_price_check(),
            build_league=self._build_league_for_price_check(),
            catalog=self.league_catalog,
            allow_network=allow_network,
        )
        logger.info(
            "price_check_league %s",
            describe_resolution(
                resolution,
                mode=self.settings.market_league_mode,
                saved=self.settings.market_league,
            ),
        )
        if resolution.resolved and resolution.source != MODE_PINNED.lower() and not resolution.needs_confirmation:
            # Remember what automatic resolution produced so a later rate limit cannot strand the user (MARKET-01B10
            # section 5). Never in the player's own setting, and never a guess the player has not confirmed.
            self._remember_resolved_league(resolution.context.league or "")
        return resolution

    def _remember_resolved_league(self, league: str) -> None:
        cleaned = str(league or "").strip()
        if not cleaned or cleaned == self.settings.market_league_detected:
            return
        self.settings.market_league_detected = cleaned
        self.league_catalog.write_to_settings(self.settings)
        save_settings(self.settings)

    def apply_league_selection(self, league: str, *, pinned: bool = True) -> bool:
        """Persist a user league choice and resume any price check waiting on it."""
        cleaned = str(league or "").strip()
        if not cleaned:
            return False
        canonical = self.league_catalog.canonicalize(cleaned) or cleaned
        self.settings.market_league = canonical
        self.settings.market_league_mode = MODE_PINNED if pinned else "AUTO"
        self.league_catalog.write_to_settings(self.settings)
        save_settings(self.settings)
        logger.info(
            "price_check_league user selection league=%s mode=%s",
            canonical,
            self.settings.market_league_mode,
        )
        self.market_league_changed.emit(canonical, self.settings.market_league_mode)
        return self._resume_pending_price_check()

    def _resume_pending_price_check(self) -> bool:
        pending = self._pending_league_request
        self._pending_league_request = None
        if not pending:
            return False
        text, request_id, anchor = pending
        logger.info("price_check_league resuming pending request request_id=%s", request_id)
        resumed_id = self.lane.next_request_id()
        self.begin_price_check_request(request_id=resumed_id, anchor_screen_px=anchor)
        self.submit_price_check(text, copy_anchor_screen_px=anchor, request_id=resumed_id)
        return True

    def _check_price_within_budget(self, domain_request):
        """Decide *before* the network layer whether a fresh search may be sent.

        MARKET-01B11 section 11: when server policy does not currently allow another
        search, try the reusable live data first and only then queue. The live provider
        is not invoked at all, so no request can be dispatched against policy.

        MARKET-02F2A: a fetch-stage continuation may proceed when search is already
        done — only the fetch endpoint gate applies.
        """
        from exilelens.price_check.network_withhold import STAGE_FETCH
        from exilelens.price_check.rate_policy import FETCH, SEARCH, shared_policy_registry

        continuation = getattr(domain_request, "pipeline_continuation", None)
        if continuation is not None and getattr(continuation, "stage", "") == STAGE_FETCH:
            wait = shared_policy_registry().seconds_until_safe(FETCH)
            if wait <= 0:
                return self._price_check_service.check(domain_request)
            cached = self._price_from_session_cache(domain_request)
            if cached is not None:
                return cached
            return self._paced_result(domain_request, wait, stage=STAGE_FETCH)

        wait = shared_policy_registry().seconds_until_safe(SEARCH)
        if wait <= 0:
            return self._price_check_service.check(domain_request)

        cached = self._price_from_session_cache(domain_request)
        if cached is not None:
            logger.info(
                "price_check_budget search paced %.1fs — served from cached live market",
                wait,
            )
            return cached

        logger.info("price_check_budget search paced %.1fs — no reusable cache", wait)
        return self._paced_result(domain_request, wait)

    def _price_from_session_cache(self, domain_request):
        """Ask only the no-network provider for an answer."""
        if isinstance(domain_request, CompiledPriceCheckRequest):
            return self._price_check_service.cached_compiled(domain_request)
        for provider in getattr(self._price_check_service, "_providers", []) or []:
            if getattr(provider, "provider_id", "") != "market_session":
                continue
            try:
                result = provider.lookup(domain_request)
            except Exception:  # noqa: BLE001 - cache must never break a price check
                logger.exception("market session lookup failed")
                return None
            if result is not None and result.estimate.has_currency_estimate:
                return result
        return None

    def _paced_result(self, domain_request, wait: float, *, stage: str = "search"):
        """A result that says 'not yet', carrying the exact wait. No request was sent."""
        from exilelens.price_check.models import (
            LiveSearchState,
            PriceCheckDiagnostics,
            PriceCheckResult,
            PriceConfidence,
            PriceEstimate,
            PriceSourceKind,
        )
        from exilelens.price_check.network_withhold import (
            STAGE_FETCH,
            build_fetch_withhold,
            build_search_withhold,
        )

        if stage == STAGE_FETCH and domain_request.pipeline_continuation is not None:
            fetch = domain_request.pipeline_continuation.fetch
            withhold = build_fetch_withhold(
                wait_seconds=wait,
                request_id=domain_request.request_id,
                fetch=fetch,
                proactive=True,
            ) if fetch is not None else None
        else:
            withhold = build_search_withhold(
                wait_seconds=wait,
                request_id=domain_request.request_id,
                proactive=True,
            )

        message = (
            f"Comparables queued — ~{max(1, int(wait))}s"
            if stage == STAGE_FETCH
            else "Waiting for the market to allow another search."
        )
        return PriceCheckResult(
            request=domain_request,
            estimate=PriceEstimate(
                source_kind=PriceSourceKind.UNKNOWN,
                confidence=PriceConfidence.NONE,
                summary=message,
            ),
            provider_id="rate_policy",
            live_search_state=LiveSearchState.LIVE_SEARCH_RATE_LIMITED,
            message=message,
            network_withhold=withhold,
            diagnostics=PriceCheckDiagnostics(
                league=domain_request.league.league,
                provider_id="rate_policy",
                live_state=LiveSearchState.LIVE_SEARCH_RATE_LIMITED,
                rate_limit_retry_after=wait,
                search_requests=0,
                fetch_requests=0,
                total_http_requests=0,
            ),
        )

    def _maybe_queue_live_refresh(
        self,
        result,
        request_id: int,
        *,
        text: str,
        anchor: tuple[int, int] | None,
        league: str | None,
        hypothesis=None,
    ) -> int | None:
        """Turn ordinary server pacing into a short automatic wait.

        Only for waits the app can sit through. A genuine long penalty still surfaces
        as LIVE MARKET TEMPORARILY LIMITED so the user is not left staring at a spinner.
        """
        from exilelens.price_check.models import LiveSearchState
        from exilelens.price_check.network_withhold import STAGE_FETCH
        from exilelens.price_check.rate_policy import FETCH, SEARCH, shared_policy_registry

        if result.estimate.has_currency_estimate:
            return None
        if isinstance(getattr(result, "request", None), CompiledPriceCheckRequest):
            hypothesis = result.request
        withhold = getattr(result, "network_withhold", None)
        if withhold is not None and withhold.wait_seconds > 0:
            if withhold.wait_seconds > self.MAX_QUEUED_REFRESH_SECONDS:
                return None
            queued_hypothesis = getattr(result, "pending_hypothesis", None) or hypothesis
            queued_reason = withhold.reason or (
                "discovery" if getattr(result, "pending_hypothesis", None) is not None else ""
            )
            continuation = withhold.continuation
            stage = withhold.continuation_stage or STAGE_FETCH
            return self._queue_live_refresh(
                request_id,
                text=text,
                anchor=anchor,
                wait_seconds=withhold.wait_seconds,
                neighbourhood=self._neighbourhood_for(text, league, hypothesis=queued_hypothesis),
                hypothesis=queued_hypothesis,
                reason=queued_reason,
                pipeline_continuation=continuation,
                queue_stage=stage,
            )
        if result.live_search_state != LiveSearchState.LIVE_SEARCH_RATE_LIMITED:
            return None

        registry = shared_policy_registry()
        wait = max(registry.seconds_until_safe(SEARCH), registry.seconds_until_safe(FETCH))
        diagnostics = result.diagnostics
        if diagnostics is not None and diagnostics.rate_limit_retry_after:
            wait = max(wait, float(diagnostics.rate_limit_retry_after))
        if wait <= 0 or wait > self.MAX_QUEUED_REFRESH_SECONDS:
            return None

        queued_hypothesis = getattr(result, "pending_hypothesis", None) or hypothesis
        queued_reason = "discovery" if getattr(result, "pending_hypothesis", None) is not None else ""
        queue_stage = STAGE_FETCH if registry.seconds_until_safe(FETCH) > registry.seconds_until_safe(SEARCH) else "search"
        return self._queue_live_refresh(
            request_id,
            text=text,
            anchor=anchor,
            wait_seconds=wait,
            neighbourhood=self._neighbourhood_for(text, league, hypothesis=queued_hypothesis),
            hypothesis=queued_hypothesis,
            reason=queued_reason,
            queue_stage=queue_stage,
        )

    def _price_check_source_diagnostics(self, result) -> dict[str, Any]:
        """MARKET-01B11 section 24 — where each price came from and what it cost."""
        from exilelens.price_check.market_session import shared_market_session
        from exilelens.price_check.rate_policy import FETCH, SEARCH, shared_policy_registry

        diagnostics = result.diagnostics
        registry = shared_policy_registry()
        search_wait = registry.seconds_until_safe(SEARCH)
        return {
            "price_source": result.provider_id,
            "market_status": result.market_status,
            "live_cache_age_seconds": (
                round(result.cache_age_seconds, 1) if result.cache_age_seconds is not None else None
            ),
            "cached_comparable_count": result.comparable_count,
            "search_allowed_now": search_wait <= 0,
            "next_search_safe_in_ms": int(search_wait * 1000),
            "next_fetch_safe_in_ms": int(registry.seconds_until_safe(FETCH) * 1000),
            "search_requests": getattr(diagnostics, "search_requests", 0) if diagnostics else 0,
            "fetch_requests": getattr(diagnostics, "fetch_requests", 0) if diagnostics else 0,
            "http_status": getattr(diagnostics, "http_status", None) if diagnostics else None,
            "market_session": shared_market_session().snapshot(),
        }

    # ------------------------------------------------------------ queued live refresh

    # Anything longer than this is a real penalty, not ordinary pacing; the user is told
    # rather than left waiting.
    MAX_QUEUED_REFRESH_SECONDS = 90.0

    def _queue_live_refresh(
        self,
        request_id: int,
        *,
        text: str,
        anchor: tuple[int, int] | None,
        wait_seconds: float,
        neighbourhood: str,
        cached_age: float | None = None,
        cached_count: int = 0,
        hypothesis=None,
        reason: str = "",
        pipeline_continuation=None,
        queue_stage: str = "search",
    ) -> int:
        """Tell the user we are waiting, then retry by ourselves when policy allows.

        MARKET-01B11 section 14: pending work is coalesced by market neighbourhood, so
        checking five rings while one search is permitted schedules **one** refresh, not
        five.
        """
        self._queued_refreshes[neighbourhood] = (
            text,
            request_id,
            anchor,
            hypothesis,
            pipeline_continuation,
        )

        presentation = build_price_check_queued(
            seconds_until_refresh=wait_seconds,
            cached_age_seconds=cached_age,
            cached_comparable_count=cached_count,
            reason=reason,
            stage=queue_stage,
        )
        payload = {
            "price_check": {
                "queued_live_refresh": True,
                "request_id": request_id,
                "queued_seconds": round(wait_seconds, 1),
                "neighbourhood": neighbourhood,
            },
            "presentation": presentation,
            "request_meta": {
                "request_id": request_id,
                "kind": "price_check",
                "copy_anchor_screen_px": {"x": anchor[0], "y": anchor[1]} if anchor else None,
            },
        }
        if isinstance(hypothesis, CompiledPriceCheckRequest):
            queued_result = self._paced_result(hypothesis, wait_seconds)
            payload["panel_model"] = self._panel_model_for(queued_result, presentation, generation=hypothesis.generation)
            payload["request_meta"]["generation"] = hypothesis.generation
        self._emit_price_check_finished(request_id, payload)

        existing = self._queued_timers.pop(neighbourhood, None)
        if existing is not None:
            existing.stop()
            existing.deleteLater()
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.timeout.connect(lambda: self._run_queued_refresh(neighbourhood))
        timer.start(int(max(0.2, wait_seconds) * 1000))
        self._queued_timers[neighbourhood] = timer
        logger.info(
            "price_check_queued neighbourhood=%s wait=%.1fs request_id=%s",
            neighbourhood[:12],
            wait_seconds,
            request_id,
        )
        return request_id

    def _run_queued_refresh(self, neighbourhood: str) -> None:
        pending = self._queued_refreshes.pop(neighbourhood, None)
        timer = self._queued_timers.pop(neighbourhood, None)
        if timer is not None:
            timer.deleteLater()
        if not pending:
            return
        text, _original_id, anchor, hypothesis, pipeline_continuation = pending
        if isinstance(hypothesis, CompiledPriceCheckRequest):
            self.submit_price_check(text, copy_anchor_screen_px=anchor,
                                    compiled_request=hypothesis, pipeline_continuation=pipeline_continuation)
            return
        if hypothesis is not None:
            logger.info(
                "price_check_queued resuming refined neighbourhood=%s",
                neighbourhood[:12],
            )
            self.submit_refined_price_check(hypothesis)
            return
        request_id = self.lane.next_request_id()
        logger.info(
            "price_check_queued resuming neighbourhood=%s request_id=%s continuation=%s",
            neighbourhood[:12],
            request_id,
            getattr(pipeline_continuation, "stage", None),
        )
        self.begin_price_check_request(request_id=request_id, anchor_screen_px=anchor)
        self.submit_price_check(
            text,
            copy_anchor_screen_px=anchor,
            request_id=request_id,
            pipeline_continuation=pipeline_continuation,
        )

    def _neighbourhood_for(self, item_raw: str, league: str | None, *, hypothesis=None) -> str:
        if isinstance(hypothesis, CompiledPriceCheckRequest):
            return f"compiled:{league}:{hypothesis.compiled_query.query_fingerprint}"
        from exilelens.price_check.comparable_query import build_search_query
        from exilelens.price_check.market_drivers import neighbourhood_identity
        from exilelens.price_check.market_session import neighbourhood_fingerprint

        try:
            if hypothesis is not None:
                return neighbourhood_identity(hypothesis)
            return neighbourhood_fingerprint(
                build_search_query(item_raw, league=league), league=league
            )
        except Exception:  # noqa: BLE001 - never break a price check over a cache key
            return "unknown"

    def _emit_league_required(
        self,
        request_id: int,
        resolution: LeagueResolution,
        *,
        text: str,
        anchor: tuple[int, int] | None,
    ) -> int:
        """Show an actionable prompt and remember the request so it can resume."""
        self._pending_league_request = (text, request_id, anchor)
        leagues = list(self.league_catalog.selectable_leagues())
        presentation = build_price_check_league_required(
            failure_code=resolution.failure_code or "league_required",
            stale_league=resolution.stale_league,
            selecting=True,
        )
        payload = {
            "price_check": {
                "league_required": True,
                "request_id": request_id,
                "failure_code": resolution.failure_code,
                "stale_league": resolution.stale_league,
            },
            "presentation": presentation,
            "request_meta": {
                "request_id": request_id,
                "kind": "price_check",
                "copy_anchor_screen_px": {"x": anchor[0], "y": anchor[1]} if anchor else None,
            },
        }
        self._emit_price_check_finished(request_id, payload)
        self.league_selection_required.emit(
            request_id,
            leagues,
            str(resolution.failure_code or ""),
            str(resolution.stale_league or ""),
        )
        return request_id

    def begin_price_check_request(
        self,
        *,
        request_id: int,
        anchor_screen_px: tuple[int, int] | None = None,
    ) -> int:
        """New Shift+C request — clear prior presentation and supersede in-flight capture."""
        if not self.settings.price_check_enabled:
            return request_id
        self.lane.raise_request_id(request_id)
        self._latest_price_check_id = request_id
        self._active_price_check_id = request_id
        self._price_check_inflight = True
        if anchor_screen_px is not None and not (anchor_screen_px[0] == 0 and anchor_screen_px[1] == 0):
            self._items.remember_request_anchor(request_id, anchor_screen_px)
        if self.price_check_capture.has_pending_session:
            self.price_check_capture.cancel()
        log_capture_phase(CapturePhase.HOTKEY_RECEIVED, capture_id=request_id)
        self.price_check_started.emit(request_id)
        return request_id

    @property
    def active_price_check_id(self) -> int | None:
        return self._active_price_check_id

    def begin_price_check_capture(
        self,
        anchor_screen_px: tuple[int, int],
        *,
        request_id: int | None = None,
    ) -> int | None:
        """Begin the owned Shift+C capture used exclusively by Item Check."""
        return self.price_check_capture.begin_capture(anchor_screen_px, request_id=request_id)

    def notify_app_deactivated(self) -> None:
        """Reset price-check capture state when overlay app loses activation."""
        self.price_check_hotkey.notify_app_deactivated()
        self.price_check_capture.cancel()

    def route_price_check_clipboard(
        self,
        *,
        text: str,
        sequence: int | None,
        anchor_screen_px: tuple[int, int],
    ) -> bool:
        return self.price_check_capture.route_clipboard_event(
            text=text,
            sequence=sequence,
            anchor_screen_px=anchor_screen_px,
        )

    def should_suppress_gameplay_for_price_capture(self, sequence: int | None) -> bool:
        return self.price_check_capture.should_suppress_gameplay(sequence)

    def try_external_clipboard_item_check(
        self,
        text: str,
        *,
        sequence: int | None,
        content_hash: str,
        copy_anchor_screen_px: tuple[int, int],
        cursor_position: QPoint | None = None,
        copy_timestamp: float | None = None,
    ) -> bool:
        """Analyze PoE2 market clipboard copies when guards pass. Returns True if handled."""
        decision, _recognition = self._external_clipboard_router.evaluate(
            ExternalClipboardCandidate(
                text=text,
                sequence=sequence,
                content_hash=content_hash,
                copy_anchor_screen_px=copy_anchor_screen_px,
            ),
            previous_sequence=self._items.last_clipboard_sequence,
            hotkey_owns_sequence=self.price_check_capture.is_hotkey_owned_sequence,
        )
        decision_key = decision.value
        self._external_clipboard_counts[decision_key] = self._external_clipboard_counts.get(decision_key, 0) + 1
        self._last_external_clipboard_decision = f"{decision_key} sequence={sequence}"
        if decision in {
            ExternalClipboardDecision.SUPPRESSED_HOTKEY,
            ExternalClipboardDecision.IGNORED_FOREIGN_CTRL_C,
            ExternalClipboardDecision.IGNORED_FOREGROUND,
            ExternalClipboardDecision.IGNORED_NOT_ITEM,
            ExternalClipboardDecision.IGNORED_DUPLICATE,
        }:
            return decision == ExternalClipboardDecision.SUPPRESSED_HOTKEY
        if decision != ExternalClipboardDecision.ACCEPTED:
            return False
        self._items.submit_clipboard_text(
            text,
            cursor_position=cursor_position,
            copy_anchor_screen_px=copy_anchor_screen_px,
            copy_timestamp=copy_timestamp,
            content_hash=content_hash or None,
            clipboard_sequence=sequence,
        )
        return True

    def check_copied_item(
        self,
        text: str,
        *,
        sequence: int | None,
        anchor_screen_px: tuple[int, int] | None = None,
    ) -> int | None:
        """The "check copied item" shortcut: Item Check on the clipboard text read ONCE for this key press.

        The caller (the app shell) read the clipboard exactly once; nothing here reads it again and nothing is sent to
        the game. The clipboard change is marked as read, so the automatic watcher (when the player turned it on)
        does not read the same change a second time. An explicit key press is never dropped as a duplicate: pressing
        the shortcut again shows the result again."""
        self.price_check_capture.mark_hotkey_consumed_sequence(sequence)
        self._external_clipboard_counts[COPIED_ITEM_HOTKEY_DECISION] = (
            self._external_clipboard_counts.get(COPIED_ITEM_HOTKEY_DECISION, 0) + 1
        )
        self._last_external_clipboard_decision = f"{COPIED_ITEM_HOTKEY_DECISION} sequence={sequence}"
        logger.info("copied_item_hotkey sequence=%s len=%s", sequence, len(text or ""))
        if not str(text or "").strip():
            return self._items.fail_owned_capture(None, COPIED_ITEM_EMPTY_MESSAGE)
        return self._items.submit_clipboard_text(text, copy_anchor_screen_px=anchor_screen_px, clipboard_sequence=None)

    def on_capture_started(self, request_id: int) -> None:
        anchor = self.price_check_capture.active_session
        if anchor is not None:
            self._items.remember_capture_anchor(request_id, anchor.anchor_screen_px)

    def on_capture_ready(
        self,
        request_id: int,
        text: str,
        anchor: object,
        sequence: object,
    ) -> None:
        physical_anchor = anchor if isinstance(anchor, tuple) else None
        try:
            # Shift+C owns one game-side copy for Item Check. Market/Price Check is a
            # separate consumer and must never start implicitly from this payload.
            self._items.submit_clipboard_text(
                text,
                copy_anchor_screen_px=physical_anchor,
                clipboard_sequence=sequence if isinstance(sequence, int) else None,
            )
        except Exception as exc:  # noqa: BLE001 - a Qt slot must not raise
            logger.exception("owned Item Check capture routing failed")
            # A fault of ExileLens, not of the player's setup: this one is reported.
            self._items.fail_owned_capture(
                request_id,
                f"Could not analyze hovered item: {exc}",
                expected_refusal=False,
            )

    def on_capture_failed(self, request_id: int, message: str) -> None:
        """Surface owned Shift+C acquisition failures through Item Check only (local record, not reported)."""
        self._items.fail_owned_capture(request_id, message)

    def on_capture_not_item(self, request_id: int, text: str) -> None:
        """The game copied something that is not English item text for an owned Shift+C press."""
        self._items.fail_owned_capture_not_item(request_id, text)

    def _emit_price_check_finished(self, request_id: int, payload: dict[str, Any]) -> None:
        presentation = payload.get("presentation") or {}
        log_capture_phase(
            CapturePhase.PRICE_CHECK_RESULT_READY,
            capture_id=request_id,
            kind=(payload.get("request_meta") or {}).get("kind"),
            latest_capture_id=self._latest_price_check_id,
        )
        log_capture_phase(
            CapturePhase.PRESENTATION_BUILT,
            capture_id=request_id,
            has_presentation=bool(presentation),
            title=presentation.get("title"),
            source_label=presentation.get("source_label"),
            currency_band_count=len(presentation.get("currency_bands") or []),
        )
        if request_id < self._latest_price_check_id:
            log_capture_phase(
                CapturePhase.SESSION_STALE,
                capture_id=request_id,
                active_capture_id=self._latest_price_check_id,
                stage="price_check_finished",
            )
            return
        self.price_check_finished.emit(request_id, payload)
        if self._active_price_check_id == request_id:
            self._active_price_check_id = None
        self._price_check_inflight = False

    def submit_price_check_failure(
        self,
        message: str,
        *,
        request_id: int | None = None,
        emit_started: bool = True,
    ) -> int | None:
        if not self.settings.price_check_enabled:
            return None
        if request_id is None:
            request_id = self.lane.next_request_id()
        if emit_started:
            self.begin_price_check_request(request_id=request_id)
        elif request_id >= self._latest_price_check_id:
            self._latest_price_check_id = request_id
        anchor = self._items.copy_anchor_for_request(request_id) or get_cursor_pos_physical()
        if anchor is not None and not (anchor[0] == 0 and anchor[1] == 0):
            self._items.remember_request_anchor(request_id, anchor)
        presentation = build_price_check_acquisition_failure(message)
        payload = {
            "price_check": {
                "acquisition_failed": True,
                "request_id": request_id,
                "message": message,
            },
            "presentation": presentation,
            "request_meta": {
                "request_id": request_id,
                "kind": "price_check",
                "copy_anchor_screen_px": {"x": anchor[0], "y": anchor[1]} if anchor else None,
            },
        }
        self._emit_price_check_finished(request_id, payload)
        return request_id

    def submit_capture_test_result(
        self,
        text: str,
        *,
        copy_anchor_screen_px: tuple[int, int] | None = None,
        request_id: int | None = None,
        sequence: int | None = None,
        sequence_before: int | None = None,
    ) -> int | None:
        """CAPTURE-ONLY diagnostic — show acquisition proof without market pipeline."""
        if request_id is None:
            request_id = self.lane.next_request_id()
        anchor = copy_anchor_screen_px or get_cursor_pos_physical()
        if anchor is not None and not (anchor[0] == 0 and anchor[1] == 0):
            self._items.remember_request_anchor(request_id, anchor)
        start_sequence = sequence_before
        if start_sequence is None:
            stored = self.price_check_capture.completed_sequences.get(request_id)
            if stored is not None:
                start_sequence, stored_after = stored
                if sequence is None:
                    sequence = stored_after
        if start_sequence is None:
            start_sequence = 0
        foreground = evaluate_poe_foreground_match()
        presentation = build_capture_test_presentation(
            item_raw=text or "",
            capture_id=request_id,
            sequence_before=int(start_sequence),
            sequence_after=sequence,
            foreground_info=foreground,
        )
        payload = {
            "price_check": {
                "capture_test": True,
                "request_id": request_id,
                "capture_id": request_id,
            },
            "presentation": presentation,
            "request_meta": {
                "request_id": request_id,
                "kind": "capture_test",
                "copy_anchor_screen_px": {"x": anchor[0], "y": anchor[1]} if anchor else None,
            },
        }
        log_capture_phase(
            CapturePhase.PRICE_CHECK_SUBMITTED,
            capture_id=request_id,
            diagnostic_mode="capture_only",
            sequence_before=start_sequence,
            sequence_after=sequence,
            **{
                key: foreground.get(key)
                for key in (
                    "current_hwnd",
                    "current_pid",
                    "current_process_name",
                    "current_window_title",
                    "poe_match_result",
                )
            },
        )
        self._emit_price_check_finished(request_id, payload)
        return request_id

    def submit_market_only_diagnostic(
        self,
        *,
        fixture_text: str | None = None,
        request_id: int | None = None,
    ) -> int | None:
        """MARKET-ONLY diagnostic — run live pipeline on saved fixture without capture."""
        if request_id is None:
            request_id = self.lane.next_request_id()
        self._latest_price_check_id = request_id
        self._active_price_check_id = request_id
        self._price_check_inflight = True
        self.price_check_started.emit(request_id)
        try:
            item_raw = fixture_text or load_market_fixture_text()
            raw = RawItemInput.from_text(item_raw)
            resolution = self.resolve_price_check_league()
            domain_request = DomainPriceCheckRequest(
                item_raw=item_raw,
                content_hash=raw.content_hash,
                league=resolution.context,
                request_id=request_id,
                league_source=resolution.source,
            )
            result = self._get_market_only_service().check(domain_request)
            presentation = build_market_only_presentation(
                result,
                debug=bool(self.settings.debug),
            )
            payload = {
                "price_check": result.to_dict(),
                "presentation": presentation,
                "request_meta": {
                    "request_id": request_id,
                    "kind": "market_only",
                },
            }
            self._emit_price_check_finished(request_id, payload)
            return request_id
        except Exception as exc:  # noqa: BLE001 - diagnostic must never fail silently
            return self._emit_price_check_pipeline_error(request_id, exc)
        finally:
            if self._active_price_check_id == request_id:
                self._active_price_check_id = None
            self._price_check_inflight = False

    def submit_price_check(
        self,
        text: str,
        *,
        copy_anchor_screen_px: tuple[int, int] | None = None,
        request_id: int | None = None,
        pipeline_continuation=None,
        compiled_request=None,
    ) -> int | None:
        """Run the retained Price Check engine for an explicit or resumed request."""
        if not self.settings.price_check_enabled:
            return None
        if compiled_request is not None and not self._price_check_session.accepts(compiled_request.generation):
            logger.info("price_check_stale_compiled_retry_dropped generation=%s", compiled_request.generation)
            return None

        if request_id is None:
            request_id = self.lane.next_request_id()
            self.begin_price_check_request(request_id=request_id, anchor_screen_px=copy_anchor_screen_px)
        else:
            self.lane.raise_request_id(request_id)
        if request_id >= self._latest_price_check_id:
            self._latest_price_check_id = request_id

        anchor = copy_anchor_screen_px or get_cursor_pos_physical()
        if anchor is not None and not (anchor[0] == 0 and anchor[1] == 0):
            self._items.remember_request_anchor(request_id, anchor)
            self._items.note_copy_anchor(anchor)

        try:
            raw = RawItemInput.from_text(text or "")
            resolution = self.resolve_price_check_league()
            if not resolution.resolved:
                # MARKET-01B10: never a dead end. Park the request, ask once, resume.
                return self._emit_league_required(
                    request_id, resolution, text=text or "", anchor=anchor
                )
            if compiled_request is None:
                generation = self._begin_price_check_session(
                    request_id=request_id, item_raw=text or "", anchor=anchor
                )
                session = self._price_check_session
                if session.plan is None or session.compiled is None:
                    raise ValueError("Could not compile the market search plan")
                domain_request = CompiledPriceCheckRequest(
                    item_raw=text or "", content_hash=raw.content_hash, league=resolution.context,
                    request_id=request_id, league_source=resolution.source,
                    pipeline_continuation=pipeline_continuation,
                    plan=session.plan, compiled_query=session.compiled, generation=generation,
                    user_refined=session.user_refined,
                )
            else:
                from dataclasses import replace
                if not self._price_check_session.accepts(compiled_request.generation):
                    return None
                generation = compiled_request.generation
                domain_request = replace(compiled_request, request_id=request_id,
                                         pipeline_continuation=pipeline_continuation)
            result = self._check_price_within_budget(domain_request)

            queued = self._maybe_queue_live_refresh(
                result,
                request_id,
                text=text or "",
                anchor=anchor,
                league=resolution.context.league,
            )
            if queued is not None:
                return queued

            presentation = self._price_check_service.presentation_for(
                result,
                debug=bool(self.settings.debug),
            )
            self._remember_price_check(text or "", result, presentation)
            payload = {
                "price_check": result.to_dict(),
                "presentation": presentation,
                "panel_model": self._panel_model_for(result, presentation, generation=generation),
                "request_meta": {
                    "request_id": request_id,
                    "kind": "price_check",
                    "generation": generation,
                    "copy_anchor_screen_px": {"x": anchor[0], "y": anchor[1]} if anchor else None,
                },
            }
            log_capture_phase(
                CapturePhase.PRICE_CHECK_SUBMITTED,
                capture_id=request_id,
                **self._price_check_source_diagnostics(result),
            )
            self._emit_price_check_finished(request_id, payload)
            return request_id
        except Exception as exc:  # noqa: BLE001 - never leave Shift+C without a window
            # MARKET-01B9: an unhandled pipeline error used to escape into the Qt slot,
            # so price_check_finished was never emitted and no overlay ever appeared.
            return self._emit_price_check_pipeline_error(request_id, exc, anchor=anchor)
        finally:
            if self._active_price_check_id == request_id:
                self._active_price_check_id = None
            self._price_check_inflight = False

    def _emit_price_check_pipeline_error(
        self,
        request_id: int,
        exc: BaseException,
        *,
        anchor: tuple[int, int] | None = None,
    ) -> int:
        """Turn any unexpected price-check failure into a visible overlay."""
        logger.exception("price_check_pipeline_error request_id=%s", request_id)
        message = f"Price check failed: {type(exc).__name__}: {exc}"
        presentation = build_price_check_acquisition_failure(
            message,
            failure_code="pipeline_error",
        )
        presentation["title"] = "PRICE CHECK FAILED"
        presentation["disclaimer"] = "Unexpected error in the price check pipeline."
        payload = {
            "price_check": {
                "pipeline_error": True,
                "request_id": request_id,
                "message": message,
                "error_type": type(exc).__name__,
            },
            "presentation": presentation,
            "request_meta": {
                "request_id": request_id,
                "kind": "price_check",
                "copy_anchor_screen_px": {"x": anchor[0], "y": anchor[1]} if anchor else None,
            },
        }
        log_capture_phase(
            CapturePhase.PRICE_CHECK_SUBMITTED,
            capture_id=request_id,
            pipeline_error=type(exc).__name__,
        )
        self._emit_price_check_finished(request_id, payload)
        return request_id

    @property
    def price_check_session(self) -> PriceCheckSession:
        return self._price_check_session

    def _begin_price_check_session(
        self, *, request_id: int, item_raw: str, anchor: tuple[int, int] | None
    ) -> int:
        """Claim the session, plan the search, and tell the UI immediately.

        The plan is built here rather than after the network so the panel can show the
        item's real filters while the market is still being asked. A planning failure must
        not cost the user the acknowledgement, so it degrades to name-and-base only.
        """
        from exilelens.items.metadata import parse_lightweight_metadata
        from exilelens.price_check.market_plan import compile_plan, plan_for_item

        raw = RawItemInput.from_text(item_raw)
        meta = parse_lightweight_metadata(raw)
        base_parts = [str(meta.base_type or ""), str(meta.rarity or "").title()]
        if meta.ilvl is not None:
            base_parts.append(f"ilvl {meta.ilvl}")
        generation = self._price_check_session.begin(
            request_id=request_id,
            item_raw=item_raw,
            item_name=str(meta.name or meta.base_type or "Item"),
            base_line=" · ".join(part for part in base_parts if part),
            anchor=anchor,
        )
        try:
            plan = plan_for_item(
                item_raw,
                category=meta.category,
                base_type=meta.base_type,
                rarity=meta.rarity,
                item_level=meta.ilvl,
                quality=meta.quality,
                corrupted=meta.corrupted,
            )
            self._price_check_session.adopt_plan(plan, compile_plan(plan))
        except Exception:  # noqa: BLE001 - the acknowledgement matters more than the plan
            logger.exception("price_check_plan_failed request_id=%s", request_id)
        self.price_check_captured.emit(
            request_id,
            {
                "generation": generation,
                "item_name": self._price_check_session.item_name,
                "base_line": self._price_check_session.base_line,
                "anchor": anchor,
            },
        )
        return generation

    def _panel_model_for(
        self, result: Any, presentation: dict[str, Any], *, generation: int
    ) -> Any:
        """The MARKET-03 view model for this result, or None when planning failed."""
        from exilelens.price_check.panel_model import panel_model_for_result

        session = self._price_check_session
        if session.plan is None or not session.accepts(generation):
            return None
        bound_request = getattr(result, "request", None)
        plan = bound_request.plan if isinstance(bound_request, CompiledPriceCheckRequest) else session.plan
        compiled = bound_request.compiled_query if isinstance(bound_request, CompiledPriceCheckRequest) else session.compiled
        trust = None
        discovery = getattr(result, "discovery", None)
        if isinstance(discovery, dict):
            trust = discovery.get("price_trust") or discovery.get("price_trust_assessment") or None
        try:
            return panel_model_for_result(
                item_name=session.item_name,
                plan=plan,
                compiled=compiled,
                result=result,
                presentation=presentation,
                trust=trust,
                user_refined=session.user_refined,
            )
        except Exception:  # noqa: BLE001 - a view model failure must not lose the result
            logger.exception("price_check_panel_model_failed generation=%s", generation)
            return None

    def submit_panel_refresh(self, edits: dict[str, Any]) -> dict[str, Any] | None:
        """A user edit from the panel. Marks the plan theirs and re-runs the same item.

        Edits patch the logical plan and compile it before entering the canonical service.
        """
        session = self._price_check_session
        if not session.has_item:
            return None
        generation = int(edits.get("generation") or 0)
        if not session.accepts(generation):
            logger.info(
                "price_check_panel_stale_refresh_dropped incoming_generation=%s "
                "current_generation=%s",
                generation,
                session.generation,
            )
            return None
        from exilelens.price_check.panel_edits import apply_plan_edits
        from exilelens.price_check.market_plan import compile_plan
        if session.plan is None:
            return None
        try:
            plan = apply_plan_edits(session.plan, edits)
            compiled = compile_plan(plan)
        except (ValueError, AssertionError) as exc:
            from dataclasses import replace
            from exilelens.price_check.panel_model import PanelState
            message = f"Search unchanged: {exc}"
            self.state_message.emit(message)
            model = self._panel_model_for(session.last_result, session.last_presentation,
                                          generation=session.generation)
            if model is not None:
                self._emit_price_check_finished(self._latest_price_check_id, {
                    "presentation": session.last_presentation,
                    "panel_model": replace(model, state=PanelState.ERROR, state_text=message),
                    "request_meta": {"request_id": self._latest_price_check_id,
                                     "kind": "price_check", "generation": session.generation},
                })
            return None
        session.adopt_plan(plan, compiled)
        session.mark_user_refined()
        session.generation += 1
        raw = RawItemInput.from_text(session.item_raw)
        resolution = self.resolve_price_check_league()
        if not resolution.resolved:
            return None
        request = CompiledPriceCheckRequest(
            item_raw=session.item_raw, content_hash=raw.content_hash, league=resolution.context,
            league_source=resolution.source, plan=plan, compiled_query=compiled,
            generation=session.generation, user_refined=True,
        )
        self.submit_price_check(session.item_raw, copy_anchor_screen_px=session.anchor, compiled_request=request)
        return self.last_price_check_presentation()

    def _remember_price_check(self, item_raw: str, result: Any, presentation: dict[str, Any]) -> None:
        self._last_price_check_item_raw = str(item_raw or "")
        self._last_price_check_result = result
        self._last_price_check_presentation = dict(presentation or {})
        self._price_check_session.remember_result(result, presentation)

    def has_last_price_check(self) -> bool:
        return bool(str(self._last_price_check_item_raw or "").strip())

    def last_price_check_hypothesis(self):
        result = self._last_price_check_result
        if result is None:
            return None
        return getattr(result, "hypothesis", None)

    def last_price_check_presentation(self) -> dict[str, Any]:
        return dict(self._last_price_check_presentation)

    def request_refine_last_price_check(self) -> bool:
        if not self.has_last_price_check():
            self.state_message.emit("No Price Check session is available to refine.")
            return False
        self.refine_last_price_requested.emit()
        return True

    def submit_refined_price_check(self, hypothesis) -> dict[str, Any] | None:
        """Refresh the last captured item with an edited hypothesis. No recapture."""
        text = self._last_price_check_item_raw
        if not str(text or "").strip():
            self.state_message.emit("No Price Check session is available to refine.")
            return None
        from exilelens.platform.windows.cursor import get_cursor_pos_physical

        request_id = self.lane.next_request_id()
        self.begin_price_check_request(request_id=request_id)
        anchor = get_cursor_pos_physical()
        try:
            raw = RawItemInput.from_text(text)
            resolution = self.resolve_price_check_league()
            if not resolution.resolved:
                return None
            domain_request = DomainPriceCheckRequest(
                item_raw=text,
                content_hash=raw.content_hash,
                league=resolution.context,
                request_id=request_id,
                league_source=resolution.source,
                hypothesis=hypothesis,
            )
            result = self._check_price_within_budget(domain_request)
            queued = self._maybe_queue_live_refresh(
                result,
                request_id,
                text=text,
                anchor=anchor,
                league=resolution.context.league,
                hypothesis=hypothesis,
            )
            if queued is not None:
                from exilelens.price_check.rate_policy import SEARCH, shared_policy_registry

                wait = shared_policy_registry().seconds_until_safe(SEARCH)
                reason = "discovery" if getattr(hypothesis, "hypothesis_source", None) and str(getattr(hypothesis.hypothesis_source, "value", "")) == "AUTO_RECOVERY" else ""
                presentation = build_price_check_queued(
                    seconds_until_refresh=max(wait, 0.2),
                    reason=reason,
                )
                presentation["queued_live_refresh"] = True
                presentation["request_id"] = queued
                return presentation
            presentation = self._price_check_service.presentation_for(
                result,
                debug=bool(self.settings.debug),
            )
            self._remember_price_check(text, result, presentation)
            payload = {
                "price_check": result.to_dict(),
                "presentation": presentation,
                "request_meta": {
                    "request_id": request_id,
                    "kind": "price_check",
                    "copy_anchor_screen_px": {"x": anchor[0], "y": anchor[1]} if anchor else None,
                },
            }
            self._emit_price_check_finished(request_id, payload)
            return presentation
        except Exception as exc:  # noqa: BLE001
            self._emit_price_check_pipeline_error(request_id, exc, anchor=anchor)
            return None
