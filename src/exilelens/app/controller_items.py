"""Item Check pipeline of EvaluationController: clipboard submission, the evaluation result cache,
request submission, placeholder / warming / analyzing feedback, watchdogs and user timeouts,
worker result delivery, value profile and manual price.
"""

from __future__ import annotations

from copy import deepcopy
import logging
import time
from dataclasses import replace
from typing import Any

from PySide6.QtCore import QPoint, QTimer

from exilelens.app.item_check_lifecycle import ITEM_CHECK_USER_TIMEOUT_MS, ITEM_CHECK_WATCHDOG_MS, ItemCheckPhase
from exilelens.app.settings import save_settings
from exilelens.app.scheduler import request_kind
from exilelens.errors import (
    EngineError,
    ItemUnsupported,
    NotPoe2Item,
    UnsupportedGameLanguage,
    WorkerUnhealthy,
    error_log_text,
)
from exilelens.items.evaluation import classify_localization_failure
from exilelens.items.language_detect import UNSUPPORTED_LANGUAGE_TITLE
from exilelens.items.unknown_base import UNKNOWN_BASE_TITLE, is_unknown_base_error, unknown_base_message
from exilelens.items.history import baseline_identity
from exilelens.items.primary_metric import resolve_primary_metric
from exilelens.items.price import ManualPriceError, parse_manual_price
from exilelens.items.evaluation_identity import EvaluationContextIdentity, EvaluationIdentity, identity_from_state
from exilelens.items.raw_input import ItemInputSource, RawItemInput
from exilelens.items.recognition import recognize_input
from exilelens.items.result_cache import evaluation_cache_key
from exilelens.items.value_layer import rescore_evaluation
from exilelens.app.build_state import BuildState
from exilelens.app.modules.registry import FeatureModule
from exilelens.platform.windows.clipboard_identity import is_duplicate_clipboard_event
from exilelens.platform.windows.cursor import get_cursor_pos_physical

from exilelens.app.controller_worker import (
    EvaluationRequest,
    EvaluationTiming,
    WeaponSetsRequest,
)
from exilelens.items.weapon_sets import merge_weapon_set_views

# Same logger name as before the split: log records and filters stay unchanged.
logger = logging.getLogger("exilelens.app.controller")
#: Overlay anchors kept for the newest Item Checks; an older check can no longer open its overlay.
KEPT_REQUEST_ANCHORS = 16
# An owned Shift+C copy that is not item text (and not a non-English client): same wording as a copy that timed out.
OWNED_CAPTURE_NOT_ITEM_MESSAGE = "Could not read hovered item."


class ItemCheckMixin:
    """EvaluationController methods: ItemCheck (controller_items).

    Mixin: Item Check state lives on the EvaluationController instance and its Qt signals are declared there.
    Collaborators (History, Market, Price Check, Enrichment) reach Item Check only through the public methods and
    properties of this mixin (last_result / set_last_result, claim_clipboard_sequence, request anchors, ...).
    """

    def _evaluation_cache_key(self, content_hash: str) -> str:
        identity = self.resolved_baseline()
        fingerprint = self._equipment_fingerprint or identity.fingerprint
        return evaluation_cache_key(
            content_hash=content_hash,
            fingerprint=fingerprint,
            source_identity=self.build_info.source_ref.key if self.build_info.source_ref else self.build_info.path,
            loadout=self._active_loadout,
            item_set=self._active_item_set_id,
            context=self.build_info.context or self.settings.context,
            generation=self._baseline_generation,
            context_identity=self._current_evaluation_identity().token,
            candidate_fingerprint=content_hash,
        )

    def _store_evaluation_cache(self, content_hash: str, result: dict[str, Any]) -> None:
        rec = result.get("recommendation") or {}
        fingerprint = str(((rec.get("baseline") or {}).get("fingerprint_hash")) or self._equipment_fingerprint)
        if fingerprint:
            self._equipment_fingerprint = fingerprint
        key = evaluation_cache_key(
            content_hash=content_hash,
            fingerprint=fingerprint,
            source_identity=self.build_info.source_ref.key if self.build_info.source_ref else self.build_info.path,
            loadout=self._active_loadout,
            item_set=self._active_item_set_id,
            context=self.build_info.context or self.settings.context,
            generation=self._baseline_generation,
            context_identity=self._current_evaluation_identity().token,
            candidate_fingerprint=content_hash,
        )
        self._result_cache.put(key, result)

    def _current_evaluation_identity(self) -> EvaluationContextIdentity:
        state = self.baseline_state
        source_ref = state.source_ref or self.build_info.source_ref
        loaded_revision = getattr(self.lane.engine, "loaded_revision", None) if self.lane.engine else None
        return identity_from_state(
            source_identity=source_ref.key if source_ref else (state.build_path or self.build_info.path),
            source_revision=state.source_revision or getattr(loaded_revision, "token", ""),
            build_generation=self._baseline_generation,
            baseline_fingerprint=state.fingerprint or self._equipment_fingerprint,
            equipment_fingerprint=state.equipment_fingerprint or self._equipment_fingerprint,
            tree_fingerprint=state.tree_fingerprint,
            fingerprint_components=self._evaluation_fingerprint_components,
            loadout=self._active_loadout,
            item_set=self._active_item_set_id,
            calculation_context=self.build_info.context or self.settings.context,
            worker_generation=self.lane.worker_generation,
            ignore_socketed_mods=self.item_check_settings().ignore_socketed_mods,
        )

    def submit_clipboard_text(
        self,
        text: str,
        *,
        cursor_position: QPoint | None = None,
        copy_anchor_screen_px: tuple[int, int] | None = None,
        copy_timestamp: float | None = None,
        content_hash: str | None = None,
        clipboard_sequence: int | None = None,
    ) -> int | None:
        if not self._require_module(FeatureModule.ITEM_CHECK, message="Item Check module is disabled."):
            return None
        self.lane.heartbeat_state.note_clipboard()
        if self.build_info.state in {BuildState.NO_BUILD, BuildState.FAILED}:
            request_id = self.lane.next_request_id()
            self._latest_request_id = request_id
            message = "No build loaded — choose a PoB build file on the Build page."
            self.state_message.emit(message)
            self._begin_eval_feedback(request_id)
            self._emit_item_check_error(request_id, message, expected_refusal=True)
            return request_id

        # Upstream clipboard hashes identify capture events. Evaluation reuse must use
        # the semantic item fingerprint derived from the text itself.
        raw = RawItemInput.from_text(text, source=ItemInputSource.CLIPBOARD)
        recognition = recognize_input(raw)
        if not recognition.recognized:
            self.lane.scheduler.metrics.dropped_non_item += 1
            request_id = self.lane.next_request_id()
            self._latest_request_id = request_id
            reason = recognition.reason or "unsupported clipboard text"
            logger.info(
                "item_check_submit dropped reason=%s seq=%s",
                reason,
                clipboard_sequence,
            )
            self._item_check_lifecycle.begin(request_id, content_hash=raw.content_hash)
            self._begin_eval_feedback(request_id)
            # LANG-01: recognition is the first boundary a localized client hits
            # (most languages have no "Rarity:" header at all). Same classifier as
            # the post-parse boundary — English text keeps the original message.
            classified = classify_localization_failure(text, NotPoe2Item(reason))
            if isinstance(classified, UnsupportedGameLanguage):
                self._emit_item_check_error(
                    request_id,
                    classified.message,
                    title=UNSUPPORTED_LANGUAGE_TITLE,
                    stage="unsupported_item_language",
                    detected_language=classified.language_code,
                    confidence=classified.confidence,
                    expected_refusal=True,
                )
                return request_id
            self._emit_item_check_error(request_id, f"Unsupported item — {reason}", expected_refusal=True)
            return request_id

        if is_duplicate_clipboard_event(self._last_clipboard_sequence, clipboard_sequence):
            return None
        if clipboard_sequence is not None:
            self._last_clipboard_sequence = clipboard_sequence
        self._last_clipboard_hash = raw.content_hash

        anchor = copy_anchor_screen_px or get_cursor_pos_physical()
        if anchor is not None and not (anchor[0] == 0 and anchor[1] == 0):
            self._last_copy_anchor_physical = anchor

        request_id = self.lane.next_request_id()
        self._latest_request_id = request_id
        item_class = ""
        for line in text.replace("\r\n", "\n").split("\n"):
            if line.startswith("Item Class:"):
                item_class = line.split(":", 1)[1].strip()
                break
        self._item_check_lifecycle.begin(request_id, content_hash=raw.content_hash, item_class=item_class)
        self._item_check_lifecycle.advance(request_id, ItemCheckPhase.RECOGNIZED, item_class=item_class)
        self.enrichment.cancel_upgrade_path_work()
        self.enrichment.cancel_market_evidence_work()
        self._presentation_generation += 1
        presentation_generation = self._presentation_generation
        received_ms = time.perf_counter() * 1000
        logical_cursor = cursor_position
        if logical_cursor is None and anchor is not None:
            from exilelens.platform.windows.poe_window import physical_to_logical

            lx, ly = physical_to_logical(float(anchor[0]), float(anchor[1]))
            logical_cursor = QPoint(int(round(lx)), int(round(ly)))
        self.upgrades.remember_copied_text(request_id, text)
        request = EvaluationRequest(
            request_id=request_id,
            raw_text=text,
            content_hash=raw.content_hash,
            clipboard_received_ms=received_ms,
            copy_timestamp=copy_timestamp if copy_timestamp is not None else time.time(),
            cursor_position=logical_cursor,
            copy_anchor_screen_px=anchor,
            baseline_generation=self._baseline_generation,
            presentation_generation=presentation_generation,
            clipboard_sequence=clipboard_sequence,
            context_identity=self._current_evaluation_identity().token,
            candidate_fingerprint=raw.content_hash,
        )
        self._retry_request = request
        if anchor is not None:
            self._remember_anchor(request_id, anchor)

        build_path = self.build_info.path
        if build_path and self._disk_revision_changed(build_path):
            self._auto_reload_status = "RELOADED"
            self._reload_status_message = "PoB build changed on disk — reloading..."
            self.state_message.emit(self._reload_status_message)
            self._defer_evaluation(request)
            self._begin_eval_feedback(request_id)
            logger.info(
                "item_check_submit deferred request_id=%s reason=disk_revision build_state=%s",
                request_id,
                self.build_info.state.value,
            )
            if self.build_info.state not in {BuildState.RELOADING, BuildState.LOADING}:
                # PERF-01: the analyzing placeholder is requested above; reloading on the PoB lane keeps the UI
                # thread free to paint it. The held request resumes against the new baseline (or is rejected,
                # keeping the last good build) when the load settles.
                if self.lane.scheduler.active is not None:
                    # A previous Item Check may still be restoring PoB state. Do not invalidate
                    # its generation/caches before its terminal result has been delivered.
                    self.build_sync.request_manual()
                else:
                    self.load_build_async(build_path, context=self.build_info.context, skip_unchanged=True)
            return request_id

        if self.build_info.state in {BuildState.RELOADING, BuildState.LOADING}:
            self._defer_evaluation(request)
            self._begin_eval_feedback(request_id)
            logger.info(
                "item_check_submit deferred request_id=%s reason=build_loading build_state=%s",
                request_id,
                self.build_info.state.value,
            )
            return request_id

        self._auto_reload_status = "UNCHANGED"
        logger.info(
            "item_check_submit accepted request_id=%s build_state=%s seq=%s",
            request_id,
            self.build_info.state.value,
            clipboard_sequence,
        )
        return self._submit_evaluation_request(request)

    def _defer_evaluation(self, request: EvaluationRequest) -> None:
        """Hold ``request`` until the build load settles. Only the newest held request is ever resumed, so an
        older one is retired here instead of being left to a watchdog."""
        previous = self._deferred_evaluation
        if previous is not None and previous.request_id != request.request_id:
            self._stop_item_check_watchdog(previous.request_id)
            self._item_check_lifecycle.advance(previous.request_id, ItemCheckPhase.SUPERSEDED)
        self._deferred_evaluation = request

    def _hold_interrupted_item_check(self) -> None:
        """The worker was stopped on purpose: hold the newest Item Check it had, to run it again on the next worker."""
        scheduler = self.lane.scheduler
        active = scheduler.active
        checks = [item for item in scheduler.queued if request_kind(item) == "gameplay"]
        for queued in checks:
            scheduler.complete_by_id(queued.request_id)
        if active is not None and request_kind(active) == "gameplay":
            self._interrupted_request_id = active.request_id
            checks.append(active)
        for request in checks:
            self._stop_item_check_watchdog(request.request_id)
            if request.request_id != self._latest_request_id:
                self._item_check_lifecycle.advance(request.request_id, ItemCheckPhase.SUPERSEDED)
            elif not self._item_check_lifecycle.is_terminal(request.request_id):
                self._defer_evaluation(request)

    @property
    def last_clipboard_sequence(self) -> int | None:
        return self._last_clipboard_sequence

    def remember_request_anchor(self, request_id: int, anchor: tuple[int, int]) -> None:
        """Screen position the overlay of ``request_id`` opens next to."""
        self._remember_anchor(request_id, anchor)

    def _remember_anchor(self, request_id: int, anchor: tuple[int, int]) -> None:
        """Only the newest checks can still open an overlay: older anchors are let go (APP-10)."""
        anchors = self._request_anchors
        anchors.pop(request_id, None)
        anchors[request_id] = anchor
        while len(anchors) > KEPT_REQUEST_ANCHORS:
            del anchors[min(anchors)]

    def note_copy_anchor(self, anchor: tuple[int, int]) -> None:
        self._last_copy_anchor_physical = anchor

    def remember_capture_anchor(self, capture_id: int, anchor: tuple[int, int]) -> None:
        """Screen position of the running Shift+C capture, used only when that capture fails.

        Capture ids are the hotkey's own numbering, so they must not be keys of ``_request_anchors``."""
        self._owned_capture_anchor = (capture_id, anchor)

    def _begin_failed_capture(self, capture_id: int | None) -> int:
        """Make a failed capture the newest Item Check and return its request id.

        The hotkey numbers its captures itself; that number is usually older than the last Item Check, and an error
        under it would be dropped as superseded. It is kept only for the log."""
        request_id = self.lane.next_request_id()
        self._latest_request_id = request_id
        logger.info("item_check_capture_failed capture_id=%s request_id=%s", capture_id, request_id)
        captured = self._owned_capture_anchor
        if captured is not None and captured[0] == capture_id:
            self._remember_anchor(request_id, captured[1])
        self._begin_eval_feedback(request_id)
        return request_id

    def fail_owned_capture(self, capture_id: int | None, message: str, *, expected_refusal: bool = True) -> int:
        """An owned Shift+C capture failed: show it as a new Item Check's error. Returns that check's request id.

        A failed capture is the player's situation (nothing hovered, not an item, the game did not answer the copy,
        the game window lost focus, the game runs as administrator): the overlay tells them, and the record stays
        local, never in cloud error reports. Only a fault of ExileLens itself passes ``expected_refusal=False``."""
        request_id = self._begin_failed_capture(capture_id)
        self._emit_item_check_error(request_id, message, expected_refusal=expected_refusal, stage="owned_capture")
        return request_id

    def fail_owned_capture_not_item(self, capture_id: int, text: str) -> None:
        """An owned Shift+C copy that is not English item text.

        A non-English client copies item text without the English headers, so recognition rejects it before Item
        Check runs. Tell that player about the language (LANG-01), as the copied-item path already does, instead of
        the generic "could not read" error. Any other non-item copy keeps that error.
        """
        reason = recognize_input(RawItemInput.from_text(text or "")).reason or "unsupported clipboard text"
        classified = classify_localization_failure(text or "", NotPoe2Item(reason))
        if not isinstance(classified, UnsupportedGameLanguage):
            self.fail_owned_capture(capture_id, OWNED_CAPTURE_NOT_ITEM_MESSAGE)
            return
        request_id = self._begin_failed_capture(capture_id)
        self._emit_item_check_error(
            request_id,
            classified.message,
            title=UNSUPPORTED_LANGUAGE_TITLE,
            stage="unsupported_item_language",
            detected_language=classified.language_code,
            confidence=classified.confidence,
            expected_refusal=True,
        )

    def claim_clipboard_sequence(self, clipboard_sequence: int | None) -> bool:
        """Record ``clipboard_sequence`` as handled; False when that clipboard event was already handled."""
        if is_duplicate_clipboard_event(self._last_clipboard_sequence, clipboard_sequence):
            return False
        if clipboard_sequence is not None:
            self._last_clipboard_sequence = clipboard_sequence
        return True

    @property
    def last_copy_anchor_physical(self) -> tuple[int, int] | None:
        """Screen position of the last copied item (pinned windows open next to it)."""
        return self._last_copy_anchor_physical

    def set_last_result(self, result: dict[str, Any] | None) -> None:
        """Make ``result`` the current Item Check result (a re-opened history entry)."""
        self._last_result = result

    def copy_anchor_for_request(self, request_id: int) -> tuple[int, int] | None:
        return self._request_anchors.get(request_id)

    def record_overlay_placement(self, placement: dict[str, Any]) -> None:
        self._overlay_placement_diag = dict(placement)

    def _ensure_offense_coverage(self) -> dict[str, Any] | None:
        """Make ``self._offense_coverage`` known for the current baseline without a PoB round trip.

        Returns the audit inputs when a minion / ailment audit is still needed: those are PoB probes, so they run on
        the PoB lane with the evaluation (never on the UI thread, never before the first paint) and the result is
        adopted from the delivered result.
        """
        if not self.lane.engine or not self.build_info.is_ready:
            return None
        # PERF-01: this early return used to sit below the engine calls, so every
        # accepted Item Check -- including every result-cache hit -- paid a
        # get_build_info round trip on the UI thread and threw the answer away.
        # Worse than its ~1-2 ms: SubprocessWorkerClient.request holds the worker
        # lock, so a UI-thread call here blocks behind an in-flight evaluation.
        # Nothing between here and the original early return had a side effect.
        if self._offense_coverage is not None:
            return None
        fingerprint = self.baseline_state.fingerprint or self._equipment_fingerprint
        if not fingerprint:
            return None
        context = self.build_info.context or self.settings.context
        # The build info captured with this baseline (the same get_build_info payload) instead of asking PoB again.
        build_info: dict[str, Any] = dict(self._baseline_build_info) if self._baseline_build_info else {}
        if not build_info:
            try:
                raw_info = self.lane.engine.get_build_info() if hasattr(self.lane.engine, "get_build_info") else {}
                if isinstance(raw_info, dict):
                    build_info = raw_info
            except Exception:
                build_info = {}
        baseline_metrics = dict(self.baseline_state.metrics or {})
        if not baseline_metrics:
            try:
                payload = self.lane.engine.get_metrics(context=context)
                baseline_metrics = dict(payload.get("raw") or payload.get("normalized") or payload)
            except Exception:
                baseline_metrics = {}
        primary = resolve_primary_metric(build_info, baseline_metrics)
        from exilelens.items.offense_coverage import (
            DamageOwner,
            DamageQuantity,
            OffenseCoverageAuditor,
            infer_offense_coverage,
        )

        if primary.damage_owner == DamageOwner.MINION or primary.semantic_quantity == DamageQuantity.AILMENT_DPS:
            auditor = OffenseCoverageAuditor(self.lane.engine, cache=self._offense_coverage_cache)
            cached = auditor.get_cached(
                fingerprint=fingerprint,
                context=context,
                primary_field=primary.pob_field,
            )
            if cached is not None:
                self._offense_coverage = cached.to_dict()
            else:
                return {
                    "build_info": build_info,
                    "baseline_metrics": baseline_metrics,
                    "fingerprint": fingerprint,
                    "context": context,
                    "generation": self._baseline_generation,
                    "primary_field": primary.pob_field,
                }
        else:
            coverage_payload = infer_offense_coverage(primary, baseline_metrics).to_dict()
            coverage_payload["audit_skipped"] = True
            self._offense_coverage = coverage_payload
        self._configure_worker()
        return None

    def _submit_evaluation_request(self, request: EvaluationRequest) -> int | None:
        request_id = request.request_id
        try:
            coverage_inputs = self._ensure_offense_coverage()
            if coverage_inputs is not None:
                request = replace(request, coverage_inputs=coverage_inputs)
        except Exception as exc:  # noqa: BLE001 - every accepted request needs a terminal state
            logger.exception("item_check_offense_coverage_failed request_id=%s", request_id)
            self._emit_item_check_error(request_id, f"Could not prepare item analysis: {exc}")
            return request_id
        raw_hash = request.content_hash
        cursor_position = request.cursor_position
        presentation_generation = request.presentation_generation
        clipboard_sequence = request.clipboard_sequence
        received_ms = request.clipboard_received_ms

        cached = self._result_cache.get(self._evaluation_cache_key(raw_hash))
        if cached is not None:
            cached_fp = str((((cached.get("recommendation") or {}).get("baseline") or {}).get("fingerprint_hash")) or "")
            current_fp = self.resolved_baseline().fingerprint
            if cached_fp and current_fp and cached_fp != current_fp:
                cached = None
        if cached is not None:
            result = rescore_evaluation(
                cached,
                profile=self.settings.value_profile,
                price=self._prices.get((raw_hash, self._baseline_identity())),
                build_name=self.build_info.name,
                loadout_name=self._active_loadout,
                item_set_name=self._active_item_set_name or self._active_item_set_id,
                context=self.build_info.context or self.settings.context,
                item_check_pro=self.settings.item_check_pro,
            )
            anchor = request.copy_anchor_screen_px
            result["request_meta"] = {
                "request_id": request_id,
                "content_hash": raw_hash,
                "copy_timestamp": request.copy_timestamp,
                "cursor_position": (
                    {"x": cursor_position.x(), "y": cursor_position.y()} if cursor_position is not None else None
                ),
                "copy_anchor_screen_px": {"x": anchor[0], "y": anchor[1]} if anchor is not None else None,
                "baseline_generation": self._baseline_generation,
                "baseline_mode": self.settings.baseline_mode,
                "presentation_generation": presentation_generation,
                "context": self.build_info.context or self.settings.context,
                "value_profile": self.settings.value_profile,
                "clipboard_sequence": clipboard_sequence,
                "cache_hit": True,
                "evaluation_context_identity": request.context_identity,
                "candidate_fingerprint": request.candidate_fingerprint,
            }
            timing = EvaluationTiming(
                request_id=request_id,
                clipboard_received_ms=received_ms,
                evaluation_started_ms=received_ms,
                evaluation_finished_ms=time.perf_counter() * 1000,
            )
            self._begin_eval_feedback(request_id)
            self._item_check_lifecycle.advance(request_id, ItemCheckPhase.EVAL_FINISHED)
            self._deliver_evaluation_result(request_id, result, timing, from_cache=True)
            return request_id

        self.lane.mark_pending(request_id)
        self.lane.heartbeat_state.note_pending(request_id)
        self._begin_eval_feedback(request_id)

        # An older item's queued Set tabs would only delay this one: its cache entry keeps them pending, so a later
        # copy of that item measures them again. (One that is already running stops between steps on its own.)
        self.lane.scheduler.discard_queued_kind("weapon_sets")
        self.lane.scheduler.submit(request)
        active_kind = str(getattr(self.lane.scheduler.active, "kind", "gameplay"))
        if active_kind not in {"gameplay", "baseline"}:
            self.lane.request_yield()
        return request_id

    def _begin_eval_feedback(self, request_id: int) -> None:
        self.evaluation_started.emit(request_id)
        self._item_check_lifecycle.advance(request_id, ItemCheckPhase.EVAL_STARTED)
        cold = self.build_info.state in {BuildState.LOADING, BuildState.RELOADING}
        if cold:
            self._paint_warming(request_id)
        else:
            self._paint_analyzing(request_id)
            self._start_item_check_user_timeout(request_id)
        self._start_item_check_watchdog(request_id)

    def _paint_warming(self, request_id: int) -> None:
        if request_id != self._latest_request_id:
            return
        self._item_check_lifecycle.advance(request_id, ItemCheckPhase.FIRST_PAINT)
        self.evaluation_warming.emit(request_id)

    def retry_last_item_check(self) -> int | None:
        """Re-run the last captured item. No second hover or clipboard copy."""
        request = self._retry_request
        if request is None or not str(request.raw_text or "").strip():
            return None
        return self.submit_clipboard_text(
            request.raw_text,
            cursor_position=request.cursor_position,
            copy_anchor_screen_px=request.copy_anchor_screen_px,
            copy_timestamp=request.copy_timestamp,
            content_hash=request.content_hash,
        )

    def _note_successful_item_check(self) -> None:
        if not bool(self.settings.show_hotkey_hints):
            return
        if bool(self.settings.hotkey_hints_dismissed):
            return
        count = int(self.settings.hotkey_hints_success_count or 0) + 1
        self.settings.hotkey_hints_success_count = count
        if count >= 5:
            self.settings.show_hotkey_hints = False
        try:
            save_settings(self.settings)
        except OSError as exc:
            # Only the hint counter: a locked settings file must not turn a finished check into an error.
            logger.warning("settings_save_failed stage=hotkey_hints reason=%s", error_log_text(exc))

    def _paint_analyzing(self, request_id: int) -> None:
        if request_id != self._latest_request_id:
            return
        self._item_check_lifecycle.advance(request_id, ItemCheckPhase.FIRST_PAINT)
        self.analyzing.emit(request_id)

    def _emit_analyzing(self, request_id: int) -> None:
        """Re-show analyzing for deferred builds; respects presentation invalidation."""
        if request_id != self._latest_request_id:
            return
        if self.lane.scheduler.active is None:
            deferred = self._deferred_evaluation
            if deferred is not None and deferred.request_id == request_id:
                if deferred.presentation_generation != self._presentation_generation:
                    return
                self._paint_analyzing(request_id)
            return
        active = self.lane.scheduler.active
        if active.request_id != request_id:
            return
        if active.presentation_generation != self._presentation_generation:
            return
        self._paint_analyzing(request_id)

    def _start_item_check_watchdog(self, request_id: int) -> None:
        # Both timers only ever act for the newest check: those of older checks would wait for nothing (APP-10).
        for older in [rid for rid in (*self._item_check_watchdogs, *self._item_check_user_timeouts) if rid < request_id]:
            self._stop_item_check_watchdog(older)
        timer = self._item_check_watchdogs.pop(request_id, None)
        if timer:
            timer.stop()
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.timeout.connect(lambda rid=request_id: self._on_item_check_watchdog(rid))
        timer.start(ITEM_CHECK_WATCHDOG_MS)
        self._item_check_watchdogs[request_id] = timer

    def _stop_item_check_watchdog(self, request_id: int) -> None:
        timer = self._item_check_watchdogs.pop(request_id, None)
        if timer:
            timer.stop()
        self._stop_item_check_user_timeout(request_id)

    def _start_item_check_user_timeout(self, request_id: int) -> None:
        timer = self._item_check_user_timeouts.pop(request_id, None)
        if timer:
            timer.stop()
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.timeout.connect(lambda rid=request_id: self._on_item_check_user_timeout(rid))
        timer.start(ITEM_CHECK_USER_TIMEOUT_MS)
        self._item_check_user_timeouts[request_id] = timer

    def _stop_item_check_user_timeout(self, request_id: int) -> None:
        timer = self._item_check_user_timeouts.pop(request_id, None)
        if timer:
            timer.stop()

    def _on_item_check_user_timeout(self, request_id: int) -> None:
        self._item_check_user_timeouts.pop(request_id, None)  # single shot: it has fired
        if self._item_check_lifecycle.is_terminal(request_id):
            return
        if request_id != self._latest_request_id:
            return
        # Four seconds is feedback, not cancellation: the real PoB result may still
        # arrive (multi-slot items often take longer on a cold worker).
        self._item_check_lifecycle.advance(request_id, ItemCheckPhase.SLOW)
        self.evaluation_timeout.emit(request_id)

    def _on_item_check_watchdog(self, request_id: int) -> None:
        self._item_check_watchdogs.pop(request_id, None)  # single shot: it has fired
        if self._item_check_lifecycle.is_terminal(request_id):
            return
        if request_id != self._latest_request_id:
            return
        track = self._item_check_lifecycle.track(request_id)
        phase = track.phase.value if track else "unknown"
        message = "Analysis timed out — PoB evaluation did not finish in time."
        self._item_check_lifecycle.advance(
            request_id,
            ItemCheckPhase.WATCHDOG,
            phase_reached=phase,
            worker_state="pending" if self.lane.pending_request_id == request_id else "idle",
        )
        self._emit_item_check_error(request_id, message)

    def _emit_item_check_error(
        self,
        request_id: int,
        message: str,
        *,
        presentation_generation: int | None = None,
        title: str = "",
        engine_error: EngineError | None = None,
        expected_refusal: bool = False,
        **extra: Any,
    ) -> None:
        """Show an Item Check error and record it.

        ``expected_refusal`` marks a refusal the player is told about (no build, not an item, localized
        client): recorded locally, never forwarded to cloud error reports. Engine errors are classified
        by ``error_catalog.refusals`` instead.
        """
        if request_id != self._latest_request_id or (
            presentation_generation is not None
            and presentation_generation != self._presentation_generation
        ):
            self._stop_item_check_watchdog(request_id)
            self._item_check_lifecycle.advance(request_id, ItemCheckPhase.SUPERSEDED, **extra)
            return
        self._stop_item_check_watchdog(request_id)
        self._item_check_lifecycle.mark_error(request_id, message, **extra)
        from exilelens.error_catalog.integration import record_engine_error, record_generic_failure

        stage = str(extra.get("stage") or "item_check")
        if engine_error is not None:
            record_engine_error(self.error_context, engine_error, subsystem="item_check", stage=stage)
        else:
            el_code = "EL-KEY-001" if stage == "unsupported_item_language" else "EL-CHK-013"
            if "Build changed" in message or "revision changed" in message:
                el_code = "EL-BLD-005"
            elif "display item analysis" in message.lower():
                el_code = "EL-CHK-014"
            record_generic_failure(
                self.error_context,
                message,
                el_code=el_code,
                subsystem="item_check",
                stage=stage,
                context={k: v for k, v in extra.items() if k != "stage"},
                expected_refusal=expected_refusal,
            )
        if title:
            self.evaluation_titled_error.emit(request_id, title, message)
        else:
            self.evaluation_error.emit(request_id, message)

    def _on_worker_finished(self, request_id: int, payload: object, error: Exception | None) -> None:
        active = self.lane.scheduler.active
        finishing = None
        if active is not None and active.request_id == request_id:
            finishing = active
        elif self.lane.scheduler.pending is not None and self.lane.scheduler.pending.request_id == request_id:
            finishing = self.lane.scheduler.pending
        request_gen = finishing.presentation_generation if finishing is not None else None
        is_latest = request_id == self._latest_request_id

        # Stopped by restart_engine: whatever it reports, the held copy of this check runs on the next worker.
        interrupted = request_id == self._interrupted_request_id
        if interrupted:
            self._interrupted_request_id = None
        recovery_error: WorkerUnhealthy | None = error if isinstance(error, WorkerUnhealthy) and not interrupted else None
        try:
            if interrupted:
                logger.info("item_check_interrupted_by_restart request_id=%s", request_id)
            elif is_latest:
                if error is not None:
                    message = error.message if isinstance(error, EngineError) else str(error)
                    error_title = ""
                    extra_fields: dict[str, Any] = {}
                    if isinstance(error, UnsupportedGameLanguage):
                        # Typed, not string-sniffed: the UI never has to parse a message.
                        error_title = UNSUPPORTED_LANGUAGE_TITLE
                        extra_fields = {
                            "stage": "unsupported_item_language",
                            "detected_language": error.language_code or "unknown",
                            "confidence": error.confidence,
                        }
                    elif isinstance(error, ItemUnsupported) and is_unknown_base_error(error):
                        # Typically a base added by a game patch before PoB ships its data: tell the player what to do.
                        error_title = UNKNOWN_BASE_TITLE
                        message = unknown_base_message(error)
                    self._emit_item_check_error(
                        request_id,
                        message,
                        presentation_generation=request_gen,
                        title=error_title,
                        engine_error=error if isinstance(error, EngineError) else None,
                        **extra_fields,
                    )
                elif payload is None:
                    self._emit_item_check_error(request_id, "Could not analyze this item.", presentation_generation=request_gen)
                else:
                    result, timing = payload
                    self._item_check_lifecycle.advance(request_id, ItemCheckPhase.EVAL_FINISHED)
                    try:
                        self._deliver_evaluation_result(request_id, result, timing, from_cache=False)
                    except Exception as exc:  # noqa: BLE001 - delivery must not strand the queue
                        logger.exception("item_check_delivery_failed request_id=%s", request_id)
                        self._emit_item_check_error(request_id, f"Could not display item analysis: {exc}")
            else:
                self._item_check_lifecycle.advance(request_id, ItemCheckPhase.SUPERSEDED)
        finally:
            if recovery_error is not None:
                for queued in self.lane.scheduler.queued:
                    queued_id = int(getattr(queued, "request_id", 0) or 0)
                    if queued_id:
                        self._stop_item_check_watchdog(queued_id)
                        self._item_check_lifecycle.mark_error(
                            queued_id, "PoB worker restarted before this analysis could run.", stage="worker_recovery"
                        )
                        if queued_id == self._latest_request_id:
                            self.evaluation_error.emit(queued_id, "PoB worker restarted — try Item Check again.")
                self.lane.scheduler.discard_pending()
            if finishing is not None and finishing.request_id == request_id:
                self.lane.scheduler.complete(finishing)
            else:
                self.lane.scheduler.complete_by_id(request_id)
            self.lane.heartbeat_state.note_eval_finished(request_id)
            pending = self.lane.scheduler.pending
            self.lane.heartbeat_state.note_pending(pending.request_id if pending else None)
            if pending is None and self.lane.scheduler.active is None:
                self.lane.mark_pending(None)
            elif pending is not None:
                self.lane.mark_pending(pending.request_id)
            elif self.lane.scheduler.active is not None:
                self.lane.mark_pending(self.lane.scheduler.active.request_id)

        if recovery_error is not None:
            self._attempt_recovery(recovery_error)

    def _deliver_evaluation_result(
        self,
        request_id: int,
        result: dict[str, Any],
        timing: EvaluationTiming,
        *,
        from_cache: bool,
    ) -> None:
        meta = result.get("request_meta") or {}
        if request_id != self._latest_request_id:
            self._item_check_lifecycle.advance(request_id, ItemCheckPhase.SUPERSEDED)
            return
        track = self._item_check_lifecycle.track(request_id)
        if track and track.phase in {ItemCheckPhase.ERROR, ItemCheckPhase.WATCHDOG}:
            return
        if not from_cache:
            active = self.lane.scheduler.active
            active_id = getattr(active, "request_id", None) if active is not None else None
            if active_id is not None and active_id != request_id:
                return
        if meta.get("baseline_generation", self._baseline_generation) != self._baseline_generation:
            self._emit_item_check_error(request_id, "Build changed during evaluation — copy the item again.")
            return
        expected_context = self._current_evaluation_identity().token
        produced_context = str(meta.get("evaluation_context_identity") or "")
        if produced_context and produced_context != expected_context:
            self._emit_item_check_error(request_id, "Evaluation context changed — copy the item again.")
            return
        produced_candidate = str(meta.get("candidate_fingerprint") or "")
        actual_candidate = str((result.get("raw_input") or {}).get("content_hash") or "")
        if not from_cache and produced_candidate and actual_candidate and produced_candidate != actual_candidate:
            self._emit_item_check_error(request_id, "Candidate identity changed during evaluation.")
            return
        worker_revision = str(meta.get("worker_source_revision") or result.get("source_revision") or "")
        expected_revision = self._current_evaluation_identity().source_revision
        if worker_revision and expected_revision and worker_revision != expected_revision:
            self._emit_item_check_error(request_id, "Build revision changed during evaluation — copy the item again.")
            return
        # A dismissed presentation (older presentation_generation) is not a reason to drop the result: history, the result
        # cache and an interrupted analysis still need it. The app shell decides whether the overlay shows it.

        audited = meta.pop("offense_coverage_audit", None)
        if isinstance(audited, dict) and self._offense_coverage is None:
            # The lane computed the audit for this baseline generation (guarded above); later checks reuse it.
            self._offense_coverage = dict(audited)
            self._configure_worker()
        timing.ui_updated_ms = time.perf_counter() * 1000
        self._stop_item_check_watchdog(request_id)
        identity = baseline_identity(
            fingerprint=str(((result.get("recommendation") or {}).get("baseline") or {}).get("fingerprint_hash") or ""),
            source_identity=self.build_info.source_ref.key if self.build_info.source_ref else self.build_info.path,
            loadout=self._active_loadout,
            item_set=self._active_item_set_id,
            context=self.build_info.context,
            generation=self._baseline_generation,
        )
        content_hash = str((result.get("raw_input") or {}).get("content_hash") or meta.get("content_hash") or "")
        stored_price = self._prices.get((content_hash, identity))
        if stored_price is not None:
            result = rescore_evaluation(
                result,
                profile=self.settings.value_profile,
                price=stored_price,
                build_name=self.build_info.name,
                loadout_name=self._active_loadout,
                item_set_name=self._active_item_set_name or self._active_item_set_id,
                context=self.build_info.context,
                item_check_pro=self.settings.item_check_pro,
            )
        result.setdefault("request_meta", meta)
        result["request_meta"]["loadout_name"] = self._active_loadout
        result["request_meta"]["item_set_name"] = self._active_item_set_name or self._active_item_set_id
        result["request_meta"]["build_name"] = self.build_info.name
        result["request_meta"]["context"] = self.build_info.context
        result["request_meta"]["cache_hit"] = bool(from_cache or meta.get("cache_hit"))
        result["request_meta"]["evaluation_context_identity"] = expected_context
        result["request_meta"]["candidate_fingerprint"] = content_hash
        result["evaluation_context"] = self._current_evaluation_identity().to_dict()
        slots = tuple(sorted(
            str(row.get("pob_slot"))
            for row in result.get("compatible_slots") or []
            if row.get("pob_slot")
        ))
        result["evaluation_identity"] = EvaluationIdentity(
            context_identity=expected_context,
            candidate_fingerprint=content_hash,
            slot_context=slots,
        ).to_dict()
        if not from_cache:
            self._store_evaluation_cache(content_hash, result)
        self._last_timing = timing
        rec = result.get("recommendation") or {}
        fp = str(((rec.get("baseline") or {}).get("fingerprint_hash")) or "")
        if fp:
            self._equipment_fingerprint = fp
        pro = self.item_check_settings()
        # Source context only (never scoring/verdict/quality); set after the evaluation cache store.
        result["build_freshness"] = self._item_check_build_freshness()
        # R1: explanation context only, from an already cached analysis; never starts one and never touches the outcome.
        result["build_context"] = self._item_check_build_context(result)
        result = self.enrichment.apply_optional_presentation_enrichment(result, pro, request_id=request_id)
        self._last_result = result
        from exilelens.error_catalog.integration import record_evaluation_outcome

        record_evaluation_outcome(self.error_context, result)
        slot = str(((result.get("recommendation") or {}).get("pob_slot")) or "")
        self.upgrades.feed_session(request_id, result)
        self._item_check_lifecycle.advance(request_id, ItemCheckPhase.PRESENTATION_BUILT, slot=slot)
        self.evaluation_finished.emit(request_id, result)
        # PERF-01: user-visible result first, persistence second. Recording history is
        # a JSON serialise plus a full-file write on the UI thread (~0.6 ms p50, 2-3 ms
        # p95); it used to run before the paint. Both recorders read only fields the
        # overlay never touches (content hash, display name, verdict, best slot,
        # upgrade-path hint), so the stored content and ordering are unchanged.
        # Exceptions are deliberately not swallowed here: the caller still turns a
        # failure into a terminal item-check error, it just no longer costs the paint.
        if pro.history_enabled:
            self.history.record_history(result, identity=identity)
        if self.history.loot_review_active and pro.loot_review_enabled:
            self.history.record_loot_review(result, baseline_identity=identity)
        self._pob_warm = True
        self._note_successful_item_check()
        self._item_check_lifecycle.advance(request_id, ItemCheckPhase.TERMINAL_PAINT, slot=slot)
        self._maybe_schedule_weapon_sets(request_id, result)
        self.enrichment.maybe_schedule_upgrade_path(request_id, result, pro)
        self.enrichment.maybe_schedule_build_decomp(request_id, result)
        self.enrichment.maybe_schedule_market_evidence(request_id, result)
        self.analysis.resubmit_interrupted()

    # --- Item Check per weapon set: the Set tabs fill in after the main set's result --------------------------------

    def _maybe_schedule_weapon_sets(self, request_id: int, result: dict[str, Any]) -> None:
        """The tooltip shows the main set at once; the other weapon sets are measured by one low-priority lane request
        that yields to a newer Item Check or a build load between steps."""
        views = result.get("weapon_set_views") or {}
        if not views.get("pending") or not self.lane.engine:
            return
        raw_input = result.get("raw_input") or {}
        raw_text = str(raw_input.get("raw_text") or "")
        if not raw_text:
            return
        meta = result.get("request_meta") or {}
        self.lane.scheduler.discard_queued_kind("weapon_sets")
        self.lane.scheduler.submit(WeaponSetsRequest(
            request_id=self.lane.next_request_id(),
            parent_request_id=request_id,
            content_hash=str(raw_input.get("content_hash") or meta.get("content_hash") or ""),
            item_raw=raw_text,
            # Copies: the worker thread reads them while the UI thread keeps working on the result.
            planned=deepcopy(views),
            main_snapshot={
                "slot_comparisons": deepcopy(result.get("slot_comparisons") or []),
                "build": dict(result.get("build") or {}),
                "raw_input": {"raw_text": raw_text},
            },
            baseline_generation=self._baseline_generation,
            presentation_generation=int(meta.get("presentation_generation") or 0),
        ))

    def _on_weapon_sets_finished(self, request_id: int, payload: object, error: Exception | None) -> None:
        self.lane.scheduler.complete_by_id(request_id)
        self.lane.sync_pending_request_id()
        if error is not None or not isinstance(payload, dict):
            return
        if payload.get("baseline_generation") != self._baseline_generation:
            return  # measured on a build that is gone
        views = payload.get("views") or {}
        parent = int(payload.get("parent_request_id") or 0)
        last = self._last_result
        if last and int((last.get("request_meta") or {}).get("request_id") or 0) == parent:
            if merge_weapon_set_views(last, views):
                self.weapon_set_views_ready.emit(parent, last["weapon_set_views"])
        if views.get("cancelled"):
            return  # never cached as final: a later copy of the item measures the skipped sets
        content_hash = str(payload.get("content_hash") or "")
        if not content_hash:
            return
        key = self._evaluation_cache_key(content_hash)
        cached = self._result_cache.get(key)
        if cached is not None and merge_weapon_set_views(cached, views):
            self._result_cache.put(key, cached)

    def set_value_profile(self, profile: str) -> dict[str, Any] | None:
        self.settings.value_profile = profile
        self._configure_worker()
        self.tree_view_model.rescore_profile(profile)
        self.analysis.rescore_for_profile(profile)
        if not self._last_result:
            return None
        content_hash = str((self._last_result.get("raw_input") or {}).get("content_hash") or "")
        price = self._prices.get((content_hash, self._baseline_identity()))
        if price is None and self._last_result.get("manual_price"):
            try:
                stored = self._last_result["manual_price"]
                price = parse_manual_price(stored.get("amount"), stored.get("currency"))
            except (ManualPriceError, TypeError, ValueError):
                price = None
        rescored = rescore_evaluation(
            self._last_result,
            profile=profile,
            price=price,
            build_name=self.build_info.name,
            loadout_name=self._active_loadout,
            item_set_name=self._active_item_set_name or self._active_item_set_id,
            context=self.build_info.context,
            item_check_pro=self.settings.item_check_pro,
        )
        if self._last_result.get("request_meta"):
            rescored["request_meta"] = self._last_result["request_meta"]
        self._last_result = rescored
        self.last_result_rescored.emit(rescored)
        return rescored

    def select_value_profile(self, profile: str) -> dict[str, Any] | None:
        from exilelens.items.value_profiles import ValueProfile

        try:
            selected = ValueProfile(str(profile)).value
        except ValueError:
            return None
        self.settings.value_profile = selected
        save_settings(self.settings)
        result = self.set_value_profile(selected)
        self.value_profile_changed.emit(selected)
        return result

    def apply_manual_price(self, amount: float, currency: str) -> dict[str, Any]:
        if not self._last_result:
            raise ManualPriceError("no last item to price")
        price = parse_manual_price(amount, currency)
        content_hash = str((self._last_result.get("raw_input") or {}).get("content_hash") or "")
        identity = self._baseline_identity()
        self._prices[(content_hash, identity)] = price
        rescored = rescore_evaluation(
            self._last_result,
            profile=self.settings.value_profile,
            price=price,
            build_name=self.build_info.name,
            loadout_name=self._active_loadout,
            item_set_name=self._active_item_set_name or self._active_item_set_id,
            context=self.build_info.context,
            item_check_pro=self.settings.item_check_pro,
        )
        if self._last_result.get("request_meta"):
            rescored["request_meta"] = self._last_result["request_meta"]
        self._last_result = rescored
        self.last_result_rescored.emit(rescored)
        return rescored

    def patch_presentation_price(self, result: dict[str, Any]) -> dict[str, Any]:
        """Add the manual price block to the result's presentation (an optional enrichment layer)."""
        from exilelens.items.presentation import _build_price_block

        presentation = dict(result.get("presentation") or {})
        price_block = _build_price_block(
            result,
            value_profile=str(result.get("value_profile") or self.settings.value_profile),
        )
        if price_block:
            presentation["price"] = price_block
        merged = dict(result)
        merged["presentation"] = presentation
        return merged
