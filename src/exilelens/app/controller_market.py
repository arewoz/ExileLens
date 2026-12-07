"""Market lab features of EvaluationController: market search, gear optimization and the market
capture assistant session.
"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QTimer

from exilelens.app.build_revision import read_build_revision
from exilelens.app.modules.registry import FeatureModule, is_enabled
from exilelens.app.progress import OperationStatus
from exilelens.platform.windows.clipboard_identity import is_duplicate_clipboard_event
from exilelens.market_assist.finalization import finalize_session_to_pool, pool_to_handoff_payload
from exilelens.market_assist.settings import MarketAssistantRuntimeSettings
from exilelens.market.models import ListingPrice

from exilelens.app.controller_worker import (
    MarketSearchRequest,
    GearOptimizationRequest,
    MarketCaptureEvalRequest,
)


class MarketMixin:
    """EvaluationController methods: Market (controller_market).

    Mixin only: all state lives on the EvaluationController instance (set up in its __init__) and
    all Qt signals are declared on EvaluationController itself.
    """

    def _on_market_progress(self, payload: object) -> None:
        if isinstance(payload, dict):
            self._emit_progress("market", payload, module="MARKET", title="Market Search")
        self.market_progress.emit(payload)

    def _on_gear_progress(self, payload: object) -> None:
        if isinstance(payload, dict):
            self._emit_progress("gear", payload, module="GEAR_OPTIMIZER", title="Gear Optimization")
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
        if not self._require_module(FeatureModule.MARKET, message="Market module is disabled in current module preset."):
            return None
        if not self.build_info.is_ready:
            self.state_message.emit("No build loaded — select a build from the tray menu.")
            return None
        self._request_id += 1
        request_id = self._request_id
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
            search_intent=self.search_intent_for_slot(slot),
            baseline_generation=self._baseline_generation,
        )
        self.market_started.emit(request_id)
        self._track_progress("market", module="MARKET", title="Market Search", request_id=request_id)
        self._scheduler.submit(request)
        return request_id

    def cancel_market_search(self) -> None:
        self._market_cancelled = True
        self._worker.request_yield()

    def _on_market_finished(self, request_id: int, payload: object, error: Exception | None) -> None:
        active = self._scheduler.active
        if active is not None and getattr(active, "request_id", None) == request_id:
            self._scheduler.complete(active)
        else:
            self._scheduler.complete_by_id(request_id)

        if error is not None:
            self.market_error.emit(str(error))
            self._finish_progress("market", status=OperationStatus.FAILED, detail=str(error))
            return
        if not isinstance(payload, dict):
            return
        if payload.get("status") == "yielded":
            if self._market_cancelled:
                self._market_cancelled = False
                self.market_error.emit("Market search cancelled")
                self._finish_progress("market", status=OperationStatus.CANCELLED)
            return
        meta = payload.get("request_meta") or {}
        if meta.get("baseline_generation", self._baseline_generation) != self._baseline_generation:
            self.market_stale.emit()
            return
        if payload.get("stale"):
            self.market_stale.emit()
            return
        self._last_market_result = payload
        fingerprint = self.baseline_state.fingerprint or self._equipment_fingerprint
        payload["baseline_fingerprint"] = fingerprint
        payload["baseline_generation"] = self._baseline_generation
        self.pool_registry.register_from_search_result(payload)
        self._finish_progress("market", status=OperationStatus.COMPLETE)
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
        if not self._require_module(FeatureModule.GEAR_OPTIMIZER, message="Gear Optimizer is disabled in current module preset."):
            return None
        if not self.build_info.is_ready:
            self.state_message.emit("No build loaded — select a build from the tray menu.")
            return None
        self._request_id += 1
        request_id = self._request_id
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
            baseline_generation=self._baseline_generation,
        )
        self.gear_started.emit(request_id)
        self._track_progress("gear", module="GEAR_OPTIMIZER", title="Gear Optimization", request_id=request_id)
        self._scheduler.submit(request)
        return request_id

    def cancel_gear_optimization(self) -> None:
        self._gear_cancelled = True
        self._worker.request_yield()

    @property
    def last_gear_result(self) -> dict[str, Any] | None:
        return self._last_gear_result

    def _on_gear_finished(self, request_id: int, payload: object, error: Exception | None) -> None:
        active = self._scheduler.active
        if active is not None and getattr(active, "request_id", None) == request_id:
            self._scheduler.complete(active)
        else:
            self._scheduler.complete_by_id(request_id)

        if error is not None:
            self.gear_error.emit(str(error))
            self._finish_progress("gear", status=OperationStatus.FAILED, detail=str(error))
            return
        if not isinstance(payload, dict):
            return
        if payload.get("status") == "yielded":
            if self._gear_cancelled:
                self._gear_cancelled = False
                self.gear_error.emit("Gear optimization cancelled")
                self._finish_progress("gear", status=OperationStatus.CANCELLED)
            return
        meta = payload.get("request_meta") or {}
        if meta.get("baseline_generation", self._baseline_generation) != self._baseline_generation:
            self.gear_stale.emit()
            return
        if payload.get("stale"):
            self.gear_stale.emit()
            return
        self._last_gear_result = payload
        self._finish_progress("gear", status=OperationStatus.COMPLETE)
        self.gear_finished.emit(payload)

    def _attach_market_context(self, result: dict[str, Any]) -> dict[str, Any]:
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
        if not self._require_module(FeatureModule.MARKET_ASSISTANT, message="Market Assistant is disabled."):
            return False, "Market Assistant module is disabled."
        if not self.build_info.is_ready:
            return False, "No build loaded — select a build from the tray menu."
        build_path = self.build_info.path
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
            baseline_generation=self._baseline_generation,
            baseline_fingerprint=self.baseline_state.fingerprint or self._equipment_fingerprint,
            build_path=build_path,
            budget=budget,
            search_intent=self.search_intent_for_slot(slot),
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
            baseline_generation=self._baseline_generation,
            baseline_fingerprint=self.baseline_state.fingerprint or self._equipment_fingerprint,
            build_path=self.build_info.path or "",
        )
        if not self.market_capture_active:
            return True, "SESSION ENDED — BUILD CHANGED"

        from exilelens.items.cache import ItemPipelineCache
        from exilelens.items.pob_parse import PobParseResult
        from exilelens.items.raw_input import RawItemInput
        from exilelens.items.recognition import recognize_input
        from exilelens.items.slots import pob_slot_to_product

        raw = RawItemInput.from_text(text, content_hash=content_hash)
        recognition = recognize_input(raw)
        if not recognition.recognized:
            return False, ""

        if is_duplicate_clipboard_event(self._last_clipboard_sequence, clipboard_sequence):
            return True, "duplicate sequence"
        if clipboard_sequence is not None:
            self._last_clipboard_sequence = clipboard_sequence

        compatible: set[str] = set()
        try:
            if self._engine is not None:
                pob_result = self._engine.parse_item(text)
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
            self._request_id += 1
            request_id = self._request_id
            price = row.price
            request = MarketCaptureEvalRequest(
                request_id=request_id,
                observation_id=row.observation_id,
                item_raw=row.item_raw,
                product_slot=session.target_slot,
                pob_slot=session.pob_slot,
                price_amount=price.amount if price else None,
                price_currency=price.currency if price else None,
                baseline_generation=self._baseline_generation,
            )
            self._market_capture_store.mark_evaluating(row.observation_id, request_id)
            self._scheduler.submit(request)
            active_kind = str(getattr(self._scheduler.active, "kind", "gameplay"))
            if active_kind not in {"gameplay", "baseline", "market_capture"}:
                self._worker.request_yield()

    def _on_market_capture_finished(self, request_id: int, payload: object, error: Exception | None) -> None:
        active = self._scheduler.active
        if active is not None and getattr(active, "request_id", None) == request_id:
            self._scheduler.complete(active)
        else:
            self._scheduler.complete_by_id(request_id)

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
        if session is None or not self._engine or not self.build_info.path:
            return
        self._track_progress("market_capture_ideal", module="MARKET_ASSISTANT", title="Ideal Target", request_id=0)

        def run() -> None:
            result = self._market_capture_ideal.analyze(
                self._engine,
                session,
                build_path=self.build_info.path,
                context=self.build_info.context,
                profile=self.settings.value_profile,
                on_progress=lambda payload: self._emit_progress(
                    "market_capture_ideal",
                    payload,
                    module="MARKET_ASSISTANT",
                    title="Ideal Target",
                ),
            )
            session.metadata["ideal_target"] = result.to_dict()
            self._finish_progress("market_capture_ideal", status=OperationStatus.COMPLETE)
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
