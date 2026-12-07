"""Optional post-paint enrichment lanes of an Item Check result in EvaluationController: upgrade
potential / upgrade path, opt-in market evidence (R5) and the build-intelligence decomposition.

R5-A invariant: the market evidence service (and with it the trade2 stack) is imported lazily
inside the methods below, never at module level.
"""

from __future__ import annotations

import logging
from typing import Any, Callable, Protocol

from PySide6.QtCore import QObject, Signal

from exilelens.app.build_state import BuildInfo
from exilelens.app.controller_lane import PobLane
from exilelens.app.progress import OperationProgressHub
from exilelens.app.settings import AppSettings, save_settings
from exilelens.items.history import baseline_identity
from exilelens.items.item_check_settings import ItemCheckProSettings
from exilelens.items.potential import UpgradePotentialAnalyzer
from exilelens.items.build_intel.engine import attach_decomposition
from exilelens.items.upgrade_path import attach_upgrade_path_presentation

from exilelens.app.controller_worker import (
    UpgradePathRequest,
    BuildDecompRequest,
    _spawn_market_thread,
)

# Same logger name as before the split: log records and filters stay unchanged.
logger = logging.getLogger("exilelens.app.controller")


class ItemResultSlot(Protocol):
    """What Enrichment needs from Item Check: the current result (read and replaced), its presentation generation,
    the latest request id, the Item Check Pro settings and the manual price presentation layer."""

    @property
    def last_result(self) -> dict[str, Any] | None: ...

    def set_last_result(self, result: dict[str, Any] | None) -> None: ...

    @property
    def presentation_generation(self) -> int: ...

    @property
    def latest_request_id(self) -> int: ...

    def item_check_settings(self) -> ItemCheckProSettings: ...

    def patch_presentation_price(self, result: dict[str, Any]) -> dict[str, Any]: ...


class BuildView(Protocol):
    """What Enrichment needs from Build: the loaded build, its baseline generation and the active loadout / item set."""

    build_info: BuildInfo

    @property
    def baseline_generation(self) -> int: ...

    @property
    def active_loadout(self) -> str: ...

    @property
    def active_item_set_id(self) -> str: ...

    @property
    def active_item_set_name(self) -> str: ...


class EnrichmentFeature(QObject):
    """Optional post-paint enrichment of the current Item Check result: upgrade potential / upgrade path, the
    build-intelligence decomposition and opt-in market evidence (R5-B).

    Owns: the upgrade potential analyzer, the upgrade path cache (shared with the worker) and pending upgrade path
    jobs, the active upgrade parent request, the lazily created market evidence service, the market job sequence,
    the active and last accepted market evidence and the market thread spawner. PoB work goes through ``lane``.
    """

    upgrade_path_updated = Signal(int, object)
    market_evidence_updated = Signal(int, object)
    #: Internal: market worker thread -> GUI thread hand-off.
    _market_evidence_ready = Signal(object)

    def __init__(
        self,
        *,
        settings: AppSettings,
        lane: PobLane,
        progress_hub: OperationProgressHub,
        items: ItemResultSlot,
        build: BuildView,
        history: Any,
        market: Any,
        price: Any,
        analysis: Any,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.settings = settings
        self.lane = lane
        self.progress_hub = progress_hub
        self._items = items
        self._build = build
        self._history = history
        self._market = market
        self._price = price
        self._analysis = analysis
        self._potential_analyzer: UpgradePotentialAnalyzer | None = None
        self._upgrade_path_cache: dict[str, dict[str, Any]] = {}
        self._upgrade_path_jobs: dict[int, UpgradePathRequest] = {}
        self._active_upgrade_parent_id: int | None = None
        # R5-B: post-paint market enrichment. Created lazily; never part of the PoB worker queue.
        self._market_service: Any = None
        self._market_job_seq = 0
        self._market_active: dict[str, Any] | None = None
        #: Operational snapshot of the last market evidence the controller ACCEPTED (after every stale guard). Status fields only.
        self._market_accepted: dict[str, Any] = {}
        self._market_spawn: Callable[[Callable[[], None]], None] = _spawn_market_thread
        self._market_evidence_ready.connect(self._on_market_evidence_ready)

    def bind_peers(self, *, items: ItemResultSlot, build: BuildView) -> None:
        """Item Check and Build are created after Enrichment; the facade hands them over once they exist."""
        self._items = items
        self._build = build

    @property
    def upgrade_path_cache(self) -> dict[str, dict[str, Any]]:
        """The upgrade path cache, shared by reference with the PoB worker."""
        return self._upgrade_path_cache

    def clear_upgrade_path_cache(self) -> None:
        self._upgrade_path_cache.clear()

    def run_upgrade_potential(self) -> dict[str, Any] | None:
        if not self._items.last_result or not self.lane.engine:
            return None
        if self._potential_analyzer is None:
            self._potential_analyzer = UpgradePotentialAnalyzer(self.lane.engine)
        recommendation = self._items.last_result.get("recommendation") or {}
        slot = str(recommendation.get("pob_slot") or "")
        raw_text = str((self._items.last_result.get("raw_input") or {}).get("raw_text") or "")
        if not slot or not raw_text:
            return None
        pro = self._items.item_check_settings()
        op = self.progress_hub.begin(module="ITEM_CHECK", title="Upgrade path", cancellable=True)
        try:
            result = self._potential_analyzer.analyze(
                slot=slot,
                item_raw=raw_text,
                result=self._items.last_result,
                profile=self.settings.value_profile,
                style=pro.recommendation_style,
                deep=True,
                on_progress=lambda payload: self.progress_hub.update_from_payload(
                    op.operation_id,
                    payload,
                    module="ITEM_CHECK",
                    title="Upgrade path",
                ),
            )
            payload = result.to_dict()
            self._apply_upgrade_potential(self._items.last_result, payload, pro=pro)
            self.progress_hub.finish(op.operation_id)
            return payload
        except Exception as exc:
            self.progress_hub.fail(op.operation_id, detail=str(exc))
            return None

    def cancel_upgrade_path_work(self) -> None:
        if self._potential_analyzer is not None:
            self._potential_analyzer.cancel()
        dropped = self.lane.scheduler.discard_queued_upgrade_path()
        if dropped:
            self._upgrade_path_jobs.clear()
        self._active_upgrade_parent_id = None

    def _ensure_potential_analyzer(self) -> UpgradePotentialAnalyzer | None:
        if not self.lane.engine:
            return None
        if self._potential_analyzer is None:
            self._potential_analyzer = UpgradePotentialAnalyzer(self.lane.engine, cache=self._upgrade_path_cache)
        return self._potential_analyzer

    def apply_optional_presentation_enrichment(
        self,
        result: dict[str, Any],
        pro: ItemCheckProSettings,
        *,
        request_id: int,
    ) -> dict[str, Any]:
        """Optional upgrade-path/market/price layers must never block TIER-1 tooltip delivery."""
        enriched = dict(result)
        for step, fn in (
            ("upgrade_path", lambda payload: self._prime_upgrade_path(payload, pro)),
            ("market_context", self._market.attach_market_context),
            ("manual_price", self._items.patch_presentation_price),
        ):
            try:
                enriched = fn(enriched)
            except Exception:  # noqa: BLE001 - optional enrichment only
                logger.exception(
                    "item_check optional enrichment failed request_id=%s step=%s",
                    request_id,
                    step,
                )
        return enriched

    def _prime_upgrade_path(self, result: dict[str, Any], pro: ItemCheckProSettings) -> dict[str, Any]:
        if not pro.upgrade_path_enabled():
            return result
        analyzer = self._ensure_potential_analyzer()
        if analyzer is None:
            return result
        recommendation = result.get("recommendation") or {}
        slot = str(recommendation.get("pob_slot") or "")
        raw_text = str((result.get("raw_input") or {}).get("raw_text") or "")
        if not slot or not raw_text:
            return result
        immediate = analyzer.build_immediate(
            slot=slot,
            result=result,
            profile=self.settings.value_profile,
            style=pro.recommendation_style,
            pending=False,
        )
        needs_probe = analyzer.should_auto_run(
            result,
            mode=pro.upgrade_potential,
            deep=pro.upgrade_path_deep(),
            style=pro.recommendation_style,
            market_capture_active=self._market.market_capture_active,
            loot_review_active=self._history.loot_review_active and pro.loot_review_enabled,
        )
        if immediate.status == "COMPLETE":
            result = dict(result)
            result["upgrade_potential"] = immediate.to_dict()
        elif needs_probe:
            pending = immediate.__dict__.copy()
            pending["status"] = "PENDING"
            result = dict(result)
            result["upgrade_potential"] = pending
        return attach_upgrade_path_presentation(
            result,
            pending=needs_probe and immediate.status != "COMPLETE",
            style=pro.recommendation_style,
        )

    def _apply_upgrade_potential(
        self,
        result: dict[str, Any],
        payload: dict[str, Any],
        *,
        pro: ItemCheckProSettings | None = None,
    ) -> dict[str, Any]:
        pro = pro or self._items.item_check_settings()
        merged = dict(result)
        merged["upgrade_potential"] = payload
        return attach_upgrade_path_presentation(merged, pending=False, style=pro.recommendation_style)

    def maybe_schedule_upgrade_path(self, request_id: int, result: dict[str, Any], pro: ItemCheckProSettings) -> None:
        if not pro.upgrade_path_enabled() or not self.lane.engine:
            return
        analyzer = self._ensure_potential_analyzer()
        if analyzer is None:
            return
        if not analyzer.should_auto_run(
            result,
            mode=pro.upgrade_potential,
            deep=pro.upgrade_path_deep(),
            style=pro.recommendation_style,
            market_capture_active=self._market.market_capture_active,
            loot_review_active=self._history.loot_review_active and pro.loot_review_enabled,
        ):
            return
        recommendation = result.get("recommendation") or {}
        slot = str(recommendation.get("pob_slot") or "")
        raw_text = str((result.get("raw_input") or {}).get("raw_text") or "")
        if not slot or not raw_text:
            return
        meta = result.get("request_meta") or {}
        new_request_id = self.lane.next_request_id()
        upgrade_request = UpgradePathRequest(
            request_id=new_request_id,
            parent_request_id=request_id,
            content_hash=str((result.get("raw_input") or {}).get("content_hash") or meta.get("content_hash") or ""),
            item_raw=raw_text,
            slot=slot,
            result_snapshot=result,
            baseline_generation=self._build.baseline_generation,
            presentation_generation=int(meta.get("presentation_generation") or self._items.presentation_generation),
            profile=self.settings.value_profile,
            style=pro.recommendation_style,
            deep=pro.upgrade_path_deep(),
        )
        self._upgrade_path_jobs[upgrade_request.request_id] = upgrade_request
        self._active_upgrade_parent_id = request_id
        self.lane.scheduler.submit(upgrade_request)

    def on_upgrade_path_finished(self, request_id: int, payload: object, error: Exception | None) -> None:
        self.lane.scheduler.complete_by_id(request_id)
        self._upgrade_path_jobs.pop(request_id, None)
        self.lane.sync_pending_request_id()
        if error is not None or payload is None:
            return
        if not isinstance(payload, dict):
            return
        parent_id = int(payload.get("parent_request_id") or 0)
        if parent_id != self._active_upgrade_parent_id:
            return
        presentation_generation = int(payload.get("presentation_generation") or 0)
        if presentation_generation != self._items.presentation_generation:
            return
        if payload.get("baseline_generation", self._build.baseline_generation) != self._build.baseline_generation:
            return
        if not self._items.last_result:
            return
        last_hash = str((self._items.last_result.get("raw_input") or {}).get("content_hash") or "")
        if last_hash and last_hash != str(payload.get("content_hash") or ""):
            return
        pro = self._items.item_check_settings()
        updated = self._apply_upgrade_potential(self._items.last_result, payload.get("upgrade_potential") or {}, pro=pro)
        updated["request_meta"] = dict(self._items.last_result.get("request_meta") or {})
        self._items.set_last_result(updated)
        identity = baseline_identity(
            fingerprint=str(((updated.get("recommendation") or {}).get("baseline") or {}).get("fingerprint_hash") or ""),
            source_identity=self._build.build_info.source_ref.key if self._build.build_info.source_ref else self._build.build_info.path,
            loadout=self._build.active_loadout,
            item_set=self._build.active_item_set_id,
            context=self._build.build_info.context,
            generation=self._build.baseline_generation,
        )
        if pro.history_enabled:
            self._history.record_history(updated, identity=identity)
        self._history.refresh_pinned_results(updated)
        self.upgrade_path_updated.emit(parent_id, updated)
        self._analysis.resubmit_interrupted()

    # --- R5-B: market evidence enrichment (post-paint, off the PoB queue, identity-guarded) ---

    def _get_market_evidence_service(self) -> Any:
        if self._market_service is None:
            from exilelens.price_check.market_evidence_service import MarketEvidenceService

            self._market_service = MarketEvidenceService()
        return self._market_service

    def _market_settings_key(self) -> tuple[bool, int, str]:
        return (
            bool(getattr(self.settings, "market_prices_enabled", False)),
            int(getattr(self.settings, "market_consent_version", 0) or 0),
            str(getattr(self.settings, "market_league", "") or ""),
        )

    def market_capability(self) -> Any:
        from exilelens.price_check.market_policy import market_capability

        return market_capability(self.settings)

    def set_market_prices_enabled(self, enabled: bool) -> bool:
        """Settings entry point. The caller has already obtained explicit consent when enabling. Refused while the provider cannot serve
        prices. Any change obsoletes pending evidence and drops what is attached to the current result."""
        from exilelens.price_check.market_policy import set_market_prices_enabled

        applied = set_market_prices_enabled(self.settings, bool(enabled))
        if applied:
            save_settings(self.settings)
            self._invalidate_market_evidence()
        return applied

    def _invalidate_market_evidence(self) -> None:
        self.cancel_market_evidence_work()
        self._market_accepted = {}
        if self._market_service is not None:
            self._market_service.invalidate()
        last = self._items.last_result
        if last and "market_evidence" in last:
            updated = dict(last)
            updated.pop("market_evidence", None)
            self._items.set_last_result(updated)
            self.market_evidence_updated.emit(int((updated.get("request_meta") or {}).get("request_id") or 0), updated)

    def cancel_market_evidence_work(self) -> None:
        """Obsolete any pending lookup. The provider may finish internally; its result is discarded by identity."""
        self._market_active = None

    def market_evidence_diagnostics(self) -> dict[str, Any]:
        """Operational state only (no query, listing, seller, price, item text or identity)."""
        from exilelens.price_check.market_policy import market_access_for_settings

        access = market_access_for_settings(self.settings)
        out: dict[str, Any] = {
            "access_state": access.state.value,
            "network_permitted": access.network_permitted,
            "provider_id": "",
            "last_status": None,
            "last_reason_code": "",
            "freshness": None,
            "rate_limited": False,
            "cache_entries": 0,
            "provider_lookups": 0,
        }
        if self._market_service is not None:
            attempts = self._market_service.diagnostics()
            out["cache_entries"] = attempts.get("cache_entries", 0)
            out["provider_lookups"] = attempts.get("provider_lookups", 0)
        out.update(self._market_accepted)
        out["pending"] = self._market_active is not None
        return out

    def maybe_schedule_market_evidence(self, request_id: int, result: dict[str, Any]) -> None:
        """Runs only after TERMINAL_PAINT. Never raises into Item Check, never enters the PoB engine."""
        try:
            from exilelens.price_check.market_evidence import listed_price_from_note
            from exilelens.price_check.market_policy import MarketAccessState, market_access_for_settings

            self._market_active = None
            access = market_access_for_settings(self.settings)
            if access.state in {MarketAccessState.DISABLED_BY_USER, MarketAccessState.NETWORK_DISABLED}:
                return  # off: inert, nothing scheduled, no evidence attached
            meta = result.get("request_meta") or {}
            raw_input = result.get("raw_input") or {}
            raw_text = str(raw_input.get("raw_text") or raw_input.get("text") or "")
            if not raw_text:
                return
            resolution = self._price.resolve_price_check_league(allow_network=False)
            league = str(resolution.context.league or "") if resolution.resolved else ""
            self._market_job_seq += 1
            job = {
                "job_id": self._market_job_seq,
                "parent_request_id": request_id,
                "content_hash": str(raw_input.get("content_hash") or meta.get("content_hash") or ""),
                "presentation_generation": int(meta.get("presentation_generation") or self._items.presentation_generation),
                "baseline_generation": self._build.baseline_generation,
                "settings_key": self._market_settings_key(),
                "league": league,
            }
            self._market_active = job
            service = self._get_market_evidence_service()
            listed = listed_price_from_note(raw_text)

            def run() -> None:
                try:
                    evidence = service.evidence_for(raw_text, league=league, listed=listed)
                except Exception:  # noqa: BLE001 - the service contains its own failures; this is the last line of defence
                    from exilelens.price_check.market_evidence import EvidenceStatus, status_evidence

                    evidence = status_evidence(EvidenceStatus.UNAVAILABLE, "PROVIDER_ERROR", league=league, listed=listed)
                self._market_evidence_ready.emit({**job, "evidence": evidence})

            if access.state is MarketAccessState.PROVIDER_NOT_AUTHORIZED:
                run()  # the service answers from the access decision alone: no I/O, so no thread
            else:
                self._market_spawn(run)
        except Exception:  # noqa: BLE001 - market enrichment must never disturb Item Check
            logger.exception("market evidence scheduling failed")
            self._market_active = None

    def _on_market_evidence_ready(self, payload: object) -> None:
        try:
            if not isinstance(payload, dict):
                return
            active = self._market_active
            if active is None or payload.get("job_id") != active.get("job_id"):
                return
            if int(payload.get("parent_request_id") or 0) != int(active["parent_request_id"]):
                return
            if int(payload.get("presentation_generation") or 0) != self._items.presentation_generation:
                return
            if payload.get("baseline_generation") != self._build.baseline_generation:
                return
            if tuple(payload.get("settings_key") or ()) != self._market_settings_key():
                return
            if not self._items.last_result:
                return
            last_hash = str((self._items.last_result.get("raw_input") or {}).get("content_hash") or "")
            if last_hash and last_hash != str(payload.get("content_hash") or ""):
                return
            evidence = payload.get("evidence")
            if evidence is None:
                return
            self._market_active = None
            self._market_accepted = {
                "provider_id": evidence.provider_id,
                "last_status": evidence.status.value,
                "last_reason_code": evidence.reason_code,
                "freshness": evidence.freshness.value if evidence.freshness else None,
                "rate_limited": evidence.status.value == "RATE_LIMITED",
            }
            updated = dict(self._items.last_result)
            updated["market_evidence"] = evidence.to_dict()
            updated["request_meta"] = dict(self._items.last_result.get("request_meta") or {})
            self._items.set_last_result(updated)
            self.market_evidence_updated.emit(int(payload.get("parent_request_id") or 0), updated)
        except Exception:  # noqa: BLE001
            logger.exception("market evidence application failed")

    def maybe_schedule_build_decomp(self, request_id: int, result: dict[str, Any]) -> None:
        # PERF-01: not started by a normal Item Check (see decomposition.AUTO_RUN_AFTER_ITEM_CHECK).
        from exilelens.items.build_intel import decomposition as decomposition_module

        if not decomposition_module.AUTO_RUN_AFTER_ITEM_CHECK:
            return
        if not self.lane.engine:
            return
        intel = result.get("build_comparison") or {}
        if str(intel.get("decomposition_status") or "") not in {"PENDING", ""}:
            return
        recommendation = result.get("recommendation") or {}
        slot = str(recommendation.get("pob_slot") or "")
        raw_text = str((result.get("raw_input") or {}).get("raw_text") or "")
        if not slot or not raw_text:
            return
        mods = intel.get("mods") or []
        if not mods:
            return
        meta = result.get("request_meta") or {}
        new_request_id = self.lane.next_request_id()
        decomp_request = BuildDecompRequest(
            request_id=new_request_id,
            parent_request_id=request_id,
            content_hash=str((result.get("raw_input") or {}).get("content_hash") or meta.get("content_hash") or ""),
            item_raw=raw_text,
            slot=slot,
            result_snapshot=result,
            baseline_generation=self._build.baseline_generation,
            presentation_generation=int(meta.get("presentation_generation") or self._items.presentation_generation),
            profile=self.settings.value_profile,
        )
        self.lane.scheduler.submit(decomp_request)

    def on_build_decomp_finished(self, request_id: int, payload: object, error: Exception | None) -> None:
        self.lane.scheduler.complete_by_id(request_id)
        self.lane.sync_pending_request_id()
        if error is not None or payload is None or not isinstance(payload, dict):
            return
        if payload.get("baseline_generation", self._build.baseline_generation) != self._build.baseline_generation:
            return
        presentation_generation = int(payload.get("presentation_generation") or 0)
        if presentation_generation != self._items.presentation_generation:
            return
        if not self._items.last_result:
            return
        last_hash = str((self._items.last_result.get("raw_input") or {}).get("content_hash") or "")
        if last_hash and last_hash != str(payload.get("content_hash") or ""):
            return
        updated = attach_decomposition(self._items.last_result, payload.get("decomposition") or {})
        pro = self._items.item_check_settings()
        try:
            updated = attach_upgrade_path_presentation(
                updated,
                pending=bool((updated.get("upgrade_potential") or {}).get("status") == "PENDING"),
                style=pro.recommendation_style,
            )
        except Exception:  # noqa: BLE001 - TIER-2 enrichment must not discard TIER-1
            logger.exception("build_decomp upgrade-path presentation enrichment failed")
        from exilelens.items.intelligence import enrich_fast_result

        updated = enrich_fast_result(
            updated,
            recommendation_style=pro.recommendation_style,
            popup_density=pro.popup_density,
            multi_profile_enabled=pro.multi_profile,
            decision_enabled=pro.decision_intelligence,
            best_slot_enabled=pro.best_replacement_slot,
            build_name=self._build.build_info.name,
            loadout_name=self._build.active_loadout,
            item_set_name=self._build.active_item_set_name or self._build.active_item_set_id,
            context=self._build.build_info.context,
        )
        updated["request_meta"] = dict(self._items.last_result.get("request_meta") or {})
        self._items.set_last_result(updated)
        parent_id = int(payload.get("parent_request_id") or 0)
        self._history.refresh_pinned_results(updated)
        self.upgrade_path_updated.emit(parent_id, updated)

    def _schedule_potential_analysis(self, result: dict[str, Any]) -> None:
        """Legacy sync hook — prefer scheduler-backed upgrade path."""
        pro = self._items.item_check_settings()
        request_id = int((result.get("request_meta") or {}).get("request_id") or self._items.latest_request_id)
        self.maybe_schedule_upgrade_path(request_id, result, pro)
        self.maybe_schedule_build_decomp(request_id, result)
