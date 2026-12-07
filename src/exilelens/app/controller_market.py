"""Market lab features of EvaluationController: market search, gear optimization and the market
capture assistant session.
"""

from __future__ import annotations

from typing import Any, Protocol

from PySide6.QtCore import QObject, QTimer, Signal

from exilelens.app.build_revision import read_build_revision
from exilelens.app.build_state import BaselineState, BuildInfo
from exilelens.app.controller_lane import PobLane, ProgressTracker, require_module
from exilelens.app.modules.registry import FeatureModule, is_enabled
from exilelens.app.progress import OperationStatus
from exilelens.app.settings import AppSettings
from exilelens.gear.registry import CandidatePoolRegistry
from exilelens.market_assist.finalization import finalize_session_to_pool, pool_to_handoff_payload
from exilelens.market_assist.guidance import AdaptiveMarketGuidance
from exilelens.market_assist.ideal_target import IdealTargetAnalyzer
from exilelens.market_assist.session_store import MarketCaptureSessionStore
from exilelens.market_assist.settings import MarketAssistantRuntimeSettings
from exilelens.market.models import ListingPrice

from exilelens.app.controller_worker import (
    MarketSearchRequest,
    GearOptimizationRequest,
    MarketCaptureEvalRequest,
)


class BaselineView(Protocol):
    """What the market features read from Build: the loaded build and its current baseline."""

    build_info: BuildInfo
    baseline_state: BaselineState

    @property
    def baseline_generation(self) -> int: ...

    def gear_baseline_fingerprint(self) -> str: ...


class ClipboardSequenceGate(Protocol):
    def claim_clipboard_sequence(self, clipboard_sequence: int | None) -> bool: ...


class SearchIntentSource(Protocol):
    def search_intent_for_slot(self, slot: str) -> Any: ...


class MarketFeature(QObject):
    """Market search, gear optimization and the market capture assistant session.

    Owns: the capture session store, its guidance and ideal-target analyzer, the "new best" observation id, the
    market / gear cancel flags, the last market and gear results and the candidate pool registry. PoB work goes
    through the shared ``lane``.
    """

    state_message = Signal(str)
    market_started = Signal(int)
    market_progress = Signal(object)
    market_finished = Signal(object)
    market_error = Signal(str)
    market_stale = Signal()
    gear_started = Signal(int)
    gear_progress = Signal(object)
    gear_finished = Signal(object)
    gear_error = Signal(str)
    gear_stale = Signal()
    market_capture_updated = Signal(object)
    market_capture_session_changed = Signal(object)
    market_capture_new_best = Signal()

    def __init__(
        self,
        *,
        settings: AppSettings,
        lane: PobLane,
        progress: ProgressTracker,
        build: BaselineView,
        items: ClipboardSequenceGate,
        analysis: SearchIntentSource,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.settings = settings
        self.lane = lane
        self.progress = progress
        self._build = build
        self._items = items
        self._analysis = analysis
        self._last_market_result: dict[str, Any] | None = None
        self._last_gear_result: dict[str, Any] | None = None
        self.pool_registry = CandidatePoolRegistry()
        self._market_capture_store = MarketCaptureSessionStore()
        self._market_capture_guidance = AdaptiveMarketGuidance()
        self._market_capture_ideal = IdealTargetAnalyzer()
        self._market_capture_new_best_id: str | None = None
        self._market_cancelled = False
        self._gear_cancelled = False

    def bind_peers(self, *, build: BaselineView, items: ClipboardSequenceGate, analysis: SearchIntentSource) -> None:
        """Replace the peers given at construction (features created later hand themselves over here)."""
        self._build = build
        self._items = items
        self._analysis = analysis

    @property
    def active_capture_session(self) -> Any:
        """The running market capture session, or None (read by Price Check for its observations)."""
        return self._market_capture_store.active_session

    def on_market_progress(self, payload: object) -> None:
        if isinstance(payload, dict):
            self.progress.emit("market", payload, module="MARKET", title="Market Search")
        self.market_progress.emit(payload)

    def on_gear_progress(self, payload: object) -> None:
        if isinstance(payload, dict):
            self.progress.emit("gear", payload, module="GEAR_OPTIMIZER", title="Gear Optimization")
        self.gear_progress.emit(payload)

    @property
    def last_market_result(self) -> dict[str, Any] | None:
        return self._last_market_result

    def submit_market_search(
        self,
        *,
        slot: str,
        budget_amount: float | None = None,
        budget_currency: str | None = None,
        depth: str = "BALANCED",
        source: str = "fixture",
        import_path: str | None = None,
        fixture_corpus: str | None = None,
    ) -> int | None:
        if not require_module(
            FeatureModule.MARKET,
            message="Market module is disabled in current module preset.",
            state_message=self.state_message,
        ):
            return None
        if not self._build.build_info.is_ready:
            self.state_message.emit("No build loaded — select a build from the tray menu.")
            return None
        request_id = self.lane.next_request_id()
        self._market_cancelled = False
        request = MarketSearchRequest(
            request_id=request_id,
            slot=slot,
            profile=self.settings.value_profile,
            budget_amount=budget_amount,
            budget_currency=budget_currency,
            depth=depth,
            source=source,
            import_path=import_path,
            fixture_corpus=fixture_corpus,
            search_intent=self._analysis.search_intent_for_slot(slot),
            baseline_generation=self._build.baseline_generation,
        )
        self.market_started.emit(request_id)
        self.progress.track("market", module="MARKET", title="Market Search", request_id=request_id)
        self.lane.scheduler.submit(request)
        return request_id

    def cancel_market_search(self) -> None:
        self._market_cancelled = True
        self.lane.request_yield()

    def on_market_finished(self, request_id: int, payload: object, error: Exception | None) -> None:
        self.lane.complete_request(request_id)

        if error is not None:
            self.market_error.emit(str(error))
            self.progress.finish("market", status=OperationStatus.FAILED, detail=str(error))
            return
        if not isinstance(payload, dict):
            return
        if payload.get("status") == "yielded":
            if self._market_cancelled:
                self._market_cancelled = False
                self.market_error.emit("Market search cancelled")
                self.progress.finish("market", status=OperationStatus.CANCELLED)
            return
        meta = payload.get("request_meta") or {}
        if meta.get("baseline_generation", self._build.baseline_generation) != self._build.baseline_generation:
            self.market_stale.emit()
            return
        if payload.get("stale"):
            self.market_stale.emit()
            return
        self._last_market_result = payload
        fingerprint = self._build.gear_baseline_fingerprint()
        payload["baseline_fingerprint"] = fingerprint
        payload["baseline_generation"] = self._build.baseline_generation
        self.pool_registry.register_from_search_result(payload)
        self.progress.finish("market", status=OperationStatus.COMPLETE)
        self.market_finished.emit(payload)

    def submit_gear_optimization(
        self,
        *,
        budget_amount: float,
        budget_currency: str,
        search_preset: str = "BALANCED",
        enabled_slots: tuple[str, ...],
        max_purchases: int | None = None,
        min_dps_floor: float | None = None,
        min_max_hit_floor: float | None = None,
    ) -> int | None:
        if not require_module(
            FeatureModule.GEAR_OPTIMIZER,
            message="Gear Optimizer is disabled in current module preset.",
            state_message=self.state_message,
        ):
            return None
        if not self._build.build_info.is_ready:
            self.state_message.emit("No build loaded — select a build from the tray menu.")
            return None
        request_id = self.lane.next_request_id()
        self._gear_cancelled = False
        request = GearOptimizationRequest(
            request_id=request_id,
            budget_amount=budget_amount,
            budget_currency=budget_currency,
            profile=self.settings.value_profile,
            search_preset=search_preset,
            enabled_slots=enabled_slots,
            max_purchases=max_purchases,
            min_dps_floor=min_dps_floor,
            min_max_hit_floor=min_max_hit_floor,
            baseline_generation=self._build.baseline_generation,
        )
        self.gear_started.emit(request_id)
        self.progress.track("gear", module="GEAR_OPTIMIZER", title="Gear Optimization", request_id=request_id)
        self.lane.scheduler.submit(request)
        return request_id

    def cancel_gear_optimization(self) -> None:
        self._gear_cancelled = True
        self.lane.request_yield()

    @property
    def last_gear_result(self) -> dict[str, Any] | None:
        return self._last_gear_result

    def on_gear_finished(self, request_id: int, payload: object, error: Exception | None) -> None:
        self.lane.complete_request(request_id)

        if error is not None:
            self.gear_error.emit(str(error))
            self.progress.finish("gear", status=OperationStatus.FAILED, detail=str(error))
            return
        if not isinstance(payload, dict):
            return
        if payload.get("status") == "yielded":
            if self._gear_cancelled:
                self._gear_cancelled = False
                self.gear_error.emit("Gear optimization cancelled")
                self.progress.finish("gear", status=OperationStatus.CANCELLED)
            return
        meta = payload.get("request_meta") or {}
        if meta.get("baseline_generation", self._build.baseline_generation) != self._build.baseline_generation:
            self.gear_stale.emit()
            return
        if payload.get("stale"):
            self.gear_stale.emit()
            return
        self._last_gear_result = payload
        self.progress.finish("gear", status=OperationStatus.COMPLETE)
        self.gear_finished.emit(payload)

    def attach_market_context(self, result: dict[str, Any]) -> dict[str, Any]:
        from exilelens.market_assist.price_parser import parse_price_note

        raw = str((result.get("raw_input") or {}).get("text") or (result.get("raw_input") or {}).get("raw_text") or "")
        parsed = parse_price_note(raw)
        session = self._market_capture_store.active_session
        ctx: dict[str, Any] = {
            "active_session": session is not None,
            "parsed_price": parsed.to_dict() if parsed.supported else None,
        }
        if session is not None and parsed.supported:
            obs_id = str(
                result.get("market_observation_id")
                or (result.get("request_meta") or {}).get("market_observation_id")
                or ""
            )
            observations = list(session.observations)
            rank = next(
                (idx + 1 for idx, obs in enumerate(observations) if obs.observation_id == obs_id),
                None,
            )
            ctx["session_rank"] = rank
            ctx["session_total"] = len(observations)
            ctx["is_new_best"] = bool(obs_id and obs_id == self._market_capture_new_best_id)
        merged = dict(result)
        merged["market_context"] = ctx
        return merged

    # --- MARKET-ASSIST-01 ---

    @property
    def market_capture_active(self) -> bool:
        return self._market_capture_store.active_session is not None

    def market_assist_runtime_settings(self) -> MarketAssistantRuntimeSettings:
        return MarketAssistantRuntimeSettings.from_dict(self.settings.market_assist)

    def market_assist_suppress_popup(self) -> bool:
        if not self.market_capture_active:
            return False
        return self.market_assist_runtime_settings().suppress_item_popup

    def market_capture_snapshot(self) -> dict[str, Any] | None:
        return self._market_capture_store.snapshot()

    def start_market_capture_session(
        self,
        *,
        slot: str,
        budget_amount: float | None = None,
        budget_currency: str | None = None,
    ) -> tuple[bool, str]:
        if not require_module(
            FeatureModule.MARKET_ASSISTANT, message="Market Assistant is disabled.", state_message=self.state_message
        ):
            return False, "Market Assistant module is disabled."
        if not self._build.build_info.is_ready:
            return False, "No build loaded — select a build from the tray menu."
        build_path = self._build.build_info.path
        if not build_path:
            return False, "No build path."
        revision = read_build_revision(build_path)
        if revision is None:
            return False, "UX-01A: cannot read build revision — reload build first."

        budget = None
        if budget_amount is not None and budget_currency:
            budget = ListingPrice(amount=float(budget_amount), currency=str(budget_currency))

        session = self._market_capture_store.start_session(
            target_slot=slot,
            profile=self.settings.value_profile,
            baseline_generation=self._build.baseline_generation,
            baseline_fingerprint=self._build.gear_baseline_fingerprint(),
            build_path=build_path,
            budget=budget,
            search_intent=self._analysis.search_intent_for_slot(slot),
        )
        session.metadata.update(self.market_assist_runtime_settings().session_defaults())
        self._market_capture_new_best_id = None
        self.market_capture_session_changed.emit(session.to_dict())
        self.market_capture_updated.emit(session.to_dict())
        self._drain_market_capture_queue()
        return True, f"Capture session started for {slot}."

    def stop_market_capture_session(self, *, finalize: bool = True) -> dict[str, Any] | None:
        session = self._market_capture_store.stop_session()
        if session is None:
            return None
        payload = None
        if finalize:
            pool = finalize_session_to_pool(session)
            payload = pool_to_handoff_payload(pool, session)
            payload["baseline_fingerprint"] = session.baseline_fingerprint
            payload["baseline_generation"] = session.baseline_generation
            self.pool_registry.register_from_search_result(payload)
        self.market_capture_session_changed.emit(session.to_dict())
        self.market_capture_updated.emit(session.to_dict())
        return payload

    def try_market_capture_clipboard(
        self,
        text: str,
        *,
        content_hash: str | None = None,
        clipboard_sequence: int | None = None,
    ) -> tuple[bool, str]:
        if not is_enabled(FeatureModule.MARKET_ASSISTANT):
            return False, ""
        if not self.market_capture_active:
            return False, ""
        self._market_capture_store.check_baseline_frozen(
            baseline_generation=self._build.baseline_generation,
            baseline_fingerprint=self._build.gear_baseline_fingerprint(),
            build_path=self._build.build_info.path or "",
        )
        if not self.market_capture_active:
            return True, "SESSION ENDED — BUILD CHANGED"

        from exilelens.items.pob_parse import PobParseResult
        from exilelens.items.raw_input import RawItemInput
        from exilelens.items.recognition import recognize_input
        from exilelens.items.slots import pob_slot_to_product

        raw = RawItemInput.from_text(text, content_hash=content_hash)
        recognition = recognize_input(raw)
        if not recognition.recognized:
            return False, ""

        if not self._items.claim_clipboard_sequence(clipboard_sequence):
            return True, "duplicate sequence"

        compatible: set[str] = set()
        try:
            if self.lane.engine is not None:
                pob_result = self.lane.engine.parse_item(text)
                pob_parse = PobParseResult.from_engine(pob_result, raw.metadata)
                for pob_slot in pob_parse.compatible_slots:
                    compatible.add(pob_slot_to_product(pob_slot, item_type=pob_parse.item.get("type")).value)
        except Exception:
            compatible = set()

        observation, message = self._market_capture_store.capture_clipboard(
            text,
            content_hash=raw.content_hash,
            compatible_product_slots=compatible or None,
        )
        session = self._market_capture_store.active_session
        if session is not None:
            self.market_capture_updated.emit(session.to_dict())
        if observation is not None and observation.slot_match and observation.queue_state.value in {"QUEUED", "CAPTURED"}:
            self._drain_market_capture_queue()
        return True, message

    def _drain_market_capture_queue(self) -> None:
        session = self._market_capture_store.active_session
        if session is None:
            return
        for row in self._market_capture_store.pending_observations():
            request_id = self.lane.next_request_id()
            price = row.price
            request = MarketCaptureEvalRequest(
                request_id=request_id,
                observation_id=row.observation_id,
                item_raw=row.item_raw,
                product_slot=session.target_slot,
                pob_slot=session.pob_slot,
                price_amount=price.amount if price else None,
                price_currency=price.currency if price else None,
                baseline_generation=self._build.baseline_generation,
            )
            self._market_capture_store.mark_evaluating(row.observation_id, request_id)
            self.lane.scheduler.submit(request)
            active_kind = str(getattr(self.lane.scheduler.active, "kind", "gameplay"))
            if active_kind not in {"gameplay", "baseline", "market_capture"}:
                self.lane.request_yield()

    def on_market_capture_finished(self, request_id: int, payload: object, error: Exception | None) -> None:
        self.lane.complete_request(request_id)

        if error is not None:
            self.state_message.emit(f"Market capture eval failed: {error}")
            self._drain_market_capture_queue()
            return
        if not isinstance(payload, dict):
            self._drain_market_capture_queue()
            return

        observation_id = str(payload.get("observation_id") or "")
        evaluation = payload.get("evaluation") or {}
        prior_best = self._market_capture_new_best_id
        self._market_capture_store.apply_evaluation(observation_id, evaluation)
        session = self._market_capture_store.active_session
        if session is not None:
            if session.best_observation_id and session.best_observation_id != prior_best:
                self._market_capture_new_best_id = session.best_observation_id
                self.market_capture_new_best.emit()
            self.market_capture_updated.emit(session.to_dict())
        self._drain_market_capture_queue()

    def market_capture_next_search_clipboard(self) -> str:
        session = self._market_capture_store.active_session
        if session is None:
            return ""
        return self._market_capture_guidance.clipboard_hint(session.guidance)

    def analyze_market_ideal_target(self) -> None:
        session = self._market_capture_store.active_session
        if session is None or not self.lane.engine or not self._build.build_info.path:
            return
        self.progress.track("market_capture_ideal", module="MARKET_ASSISTANT", title="Ideal Target", request_id=0)

        def run() -> None:
            result = self._market_capture_ideal.analyze(
                self.lane.engine,
                session,
                build_path=self._build.build_info.path,
                context=self._build.build_info.context,
                profile=self.settings.value_profile,
                on_progress=lambda payload: self.progress.emit(
                    "market_capture_ideal",
                    payload,
                    module="MARKET_ASSISTANT",
                    title="Ideal Target",
                ),
            )
            session.metadata["ideal_target"] = result.to_dict()
            self.progress.finish("market_capture_ideal", status=OperationStatus.COMPLETE)
            self.market_capture_updated.emit(session.to_dict())

        QTimer.singleShot(0, run)

    def handoff_market_capture_to_gear(self) -> bool:
        history = self._market_capture_store.history
        if not history:
            return False
        session = history[-1]
        pool = finalize_session_to_pool(session)
        payload = pool_to_handoff_payload(pool, session)
        payload["baseline_fingerprint"] = session.baseline_fingerprint
        payload["baseline_generation"] = session.baseline_generation
        self.pool_registry.register_from_search_result(payload)
        return True
