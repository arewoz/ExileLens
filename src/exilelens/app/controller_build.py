"""Build lifecycle of EvaluationController: build load / reload / switch, loadouts and item sets,
baseline capture and settle, build cache and revision tracking, deferred Item Checks held across
a reload, and the idle-time prewarm pass.
"""

from __future__ import annotations

import logging
import time
from dataclasses import replace
from pathlib import Path
from typing import Any, Callable

from exilelens.app.baseline_capture import BaselineCapture, CaptureInputs, capture_baseline
from exilelens.app.build_freshness import OLD_FILE, assess_build_freshness
from exilelens.app.build_revision import BuildFileRevision, read_build_revision
from exilelens.app.build_cache import (
    ActiveBuildStatus,
    BuildCacheEntry,
    BuildCacheKey,
    revision_dict,
    status_from_entry,
)
from exilelens.app.runtime_trace import trace
from exilelens.build_source import BuildSource, read_build_source
from exilelens.build_sources import LocalPobBuildSource
from exilelens.errors import WORKER_NOT_RUNNING, WORKER_STATE, EngineError, WorkerUnhealthy
from exilelens.items.compare import STALE_BUILD_CHANGED
from exilelens.app.build_state import BUILD_LOAD_SUPERSEDED, BaselineState, BuildInfo, BuildState
from exilelens.app.modules.registry import FeatureModule, is_enabled
from exilelens.analysis.identity import AnalysisBaseline
from exilelens.items.build_context import build_item_context, intelligence_status
from exilelens.baseline import ResolvedBaseline, canonical_item_set_id, resolve_item_set

from exilelens.app.controller_lane import pob_head_hint
from exilelens.app.controller_worker import (
    BaselineLoadRequest,
    PrewarmRequest,
    _BaselineLoadJob,
    _BuildLoadPlan,
)

# Same logger name as before the split: log records and filters stay unchanged.
logger = logging.getLogger("exilelens.app.controller")


class BuildMixin:
    """EvaluationController methods: Build (controller_build).

    Mixin: build and baseline state live on the EvaluationController instance and its Qt signals are declared
    there. Collaborators reach Build only through public properties and methods (build_info, baseline_state,
    baseline_generation, active loadout / item set, gear_baseline_fingerprint, note_analysis_tree_set).
    """

    def note_analysis_tree_set(self, tree_set: Any, baseline_tree_set: Any) -> None:
        """An analysis reported the tree set PoB has active (and the baseline's tree set name)."""
        if isinstance(tree_set, dict) and tree_set:
            index = tree_set.get("index")
            self._active_tree_set_id = "" if index is None else str(index)
            self._active_tree_set_name = str(tree_set.get("title") or tree_set.get("name") or "")
        if not self._active_tree_set_name and baseline_tree_set:
            self._active_tree_set_name = str(baseline_tree_set)

    def gear_baseline_fingerprint(self) -> str:
        """Fingerprint of the equipment the gear / market features compare against."""
        return self.baseline_state.fingerprint or self._equipment_fingerprint

    @property
    def loadouts(self) -> list[dict[str, Any]]:
        return self._loadouts

    @property
    def item_sets(self) -> list[dict[str, Any]]:
        return self._item_sets

    @property
    def active_loadout(self) -> str:
        return self._active_loadout

    @property
    def active_item_set_id(self) -> str:
        return self._active_item_set_id

    @property
    def active_item_set_name(self) -> str:
        return self._active_item_set_name

    def resolved_baseline(self) -> ResolvedBaseline:
        resolved = resolve_item_set(self._item_sets, self._active_item_set_id)
        loadout = self._active_loadout
        fingerprint = self.baseline_state.fingerprint
        return ResolvedBaseline(
            build_path=self.build_info.path,
            build_name=self.build_info.name or self.baseline_state.build_name,
            loadout_id=loadout,
            loadout_name=self.baseline_state.loadout_name or loadout,
            item_set_id=resolved.id,
            item_set_name=resolved.name or self._active_item_set_name,
            tree_set_id=self._active_tree_set_id,
            tree_set_name=self._active_tree_set_name,
            context=self.build_info.context or self.settings.context,
            fingerprint=fingerprint,
            item_set_valid=resolved.valid,
        )

    def _publish_baseline_state(self) -> None:
        self.baseline_state_changed.emit(self.baseline_state)
        self.build_changed.emit(self.build_info)

    def active_build_status(self) -> ActiveBuildStatus:
        return self._active_build_status

    def _publish_active_build_status(self) -> None:
        self.active_build_status_changed.emit(self._active_build_status)

    def _cache_key_for_path(self, path: str) -> BuildCacheKey:
        return BuildCacheKey.for_source(LocalPobBuildSource(path).ref)

    def _persist_ready_build_cache(self, path: str, *, loaded_revision: Any = None) -> None:
        key = self._cache_key_for_path(path)
        previous = self._build_cache.get(key)
        entry = previous or BuildCacheEntry(key=str(key), build_path=path)
        entry.build_path = str(Path(path).resolve())
        entry.source_kind = LocalPobBuildSource(path).ref.kind.value
        entry.source_identity = LocalPobBuildSource(path).ref.identity
        if loaded_revision is None:
            loaded_revision = getattr(self.lane.engine, "loaded_revision", None)
        entry.source_revision = loaded_revision.token if loaded_revision is not None else ""
        entry.display_name = self.baseline_state.build_name
        entry.context = self.baseline_state.context
        entry.loadout = self.baseline_state.loadout_id
        entry.item_set_id = str(self.baseline_state.item_set_id or "")
        entry.item_set_name = self.baseline_state.item_set_name
        entry.tree_set_name = self.baseline_state.tree_set_name
        entry.fingerprint = self.baseline_state.fingerprint
        entry.tree_fingerprint = self.baseline_state.tree_fingerprint
        entry.equipment_fingerprint = self.baseline_state.equipment_fingerprint
        entry.metrics = dict(self.baseline_state.metrics)
        # The revision that was loaded, next to the fingerprints it produced.
        entry.build_revision = revision_dict(self._build_file_revision or read_build_revision(path))
        entry.pob_head = pob_head_hint()
        entry.loaded_at = time.time()
        entry.last_refresh_attempt_at = entry.loaded_at
        entry.last_refresh_error = None
        self._build_cache.upsert(entry)
        self._active_build_status = status_from_entry(entry, engine_state=BuildState.READY.value)
        self._publish_active_build_status()

    def _begin_reload_transaction(self, path: str, context: str, *, reloading: bool) -> None:
        self._accept_tree = False
        dropped = self.lane.scheduler.discard_queued_analysis()
        self.analysis.interrupt_for_reload()
        self.lane.request_yield()
        # PERF-01: drop queued upgrade-path work for the build that is being replaced and flag the controller-side
        # analyzer (its result is dropped by generation anyway). A job already running on the worker uses the
        # worker's own analyzer and finishes within its probe budget: a known remaining wait, see docs/PERF-01.md.
        self.enrichment.cancel_upgrade_path_work()
        self._pending_identity_switch = None
        self._baseline_generation += 1
        self.analysis.bump_tree_analysis_generation()
        self.history.mark_baseline_replaced(STALE_BUILD_CHANGED)
        self.analysis.forget_results()
        self._last_result = None
        self.tree_view_model.reset_for_baseline()
        self.analysis_stale.emit()
        self.tree_overlay_invalidated.emit()
        self.invalidate_presentation()
        self._equipment_fingerprint = ""
        self._last_clipboard_sequence = None
        self._last_clipboard_hash = ""
        self._result_cache.invalidate()
        self.lane.invalidate_baseline_caches()
        self._offense_coverage = None
        self._baseline_build_info = None
        self._offense_coverage_cache.clear()
        self.enrichment.clear_upgrade_path_cache()
        trace("baseline_reload_begin", generation=self._baseline_generation, dropped=dropped, path=path)
        state = BuildState.RELOADING if reloading else BuildState.LOADING
        self.build_info = BuildInfo(path=path, source_ref=LocalPobBuildSource(path).ref, context=context, state=state, name=Path(path).stem)
        self.baseline_state = BaselineState(
            state=state,
            build_path=path,
            source_ref=LocalPobBuildSource(path).ref,
            build_name=Path(path).stem,
            context=context,
            generation=self._baseline_generation,
        )
        self._publish_baseline_state()
        self._active_build_status = replace(
            self._active_build_status,
            freshness="REFRESHING",
            engine_state=state.value,
        )
        self._publish_active_build_status()
        held = self._deferred_evaluation
        if held is not None and held.request_id == self._latest_request_id:
            # Invalidating the presentation above also hid the window of the Item Check that waits for this very load.
            # Show it again, as waiting; a window the player closed stays closed (OverlayVisibilityState).
            self._begin_eval_feedback(held.request_id)

    def _wait_for_pob_idle(self, timeout_ms: int = 180_000) -> None:
        from PySide6.QtWidgets import QApplication

        app = QApplication.instance()
        if app is None:
            return
        deadline = time.perf_counter() + (timeout_ms / 1000.0)
        while self.lane.scheduler.active is not None and time.perf_counter() < deadline:
            kind = str(getattr(self.lane.scheduler.active, "kind", ""))
            if kind not in {"gameplay", "baseline"}:
                self.lane.request_yield()
            app.processEvents()
            time.sleep(0.01)

    def _fail_baseline(self, message: str, *, recorded: bool = False) -> None:
        """Mark the build load as failed. ``recorded``: the caller already recorded this failure as a structured error."""
        if not recorded:
            from exilelens.error_catalog.integration import record_generic_failure

            record_generic_failure(
                self.error_context,
                message,
                el_code="EL-BLD-002",
                subsystem="build",
                stage="load_build",
            )
        self._last_build_error = message
        logger.warning("build_load_failed path=%s reason=%s", self.build_info.path, message)
        self._accept_tree = False
        self.build_info = BuildInfo(
            path=self.build_info.path,
            name=self.build_info.name,
            context=self.build_info.context,
            state=BuildState.FAILED,
            error_message=message,
        )
        self.baseline_state = BaselineState(
            state=BuildState.FAILED,
            build_path=self.build_info.path,
            build_name=self.build_info.name,
            context=self.build_info.context,
            generation=self._baseline_generation,
            error=message,
        )
        self._publish_baseline_state()
        key = self._cache_key_for_path(self.build_info.path) if self.build_info.path else None
        if key is not None:
            self._build_cache.record_refresh_error(key, "POB_LOAD_FAILED", message)
        self._active_build_status = status_from_entry(
            self._build_cache.load_active(), engine_state=BuildState.FAILED.value
        )
        self._publish_active_build_status()
        if self._baseline_wait_loop is not None:
            self._baseline_wait_loop.quit()
        if self._deferred_evaluation is not None:
            deferred = self._deferred_evaluation
            self._deferred_evaluation = None
            self._auto_reload_status = "FAILED"
            self._stop_item_check_watchdog(deferred.request_id)
            self._item_check_lifecycle.mark_error(deferred.request_id, message, stage="baseline")
            self.evaluation_error.emit(deferred.request_id, message)

    def _bump_baseline_generation(self) -> None:
        self._baseline_generation += 1
        self.analysis.bump_tree_analysis_generation()
        self._equipment_fingerprint = ""
        self._last_clipboard_sequence = None
        self._last_clipboard_hash = ""
        self.history.mark_baseline_replaced()
        self._result_cache.invalidate()
        self.lane.invalidate_baseline_caches()
        self._offense_coverage = None
        self._offense_coverage_cache.clear()
        self.enrichment.clear_upgrade_path_cache()
        self.analysis.drop_results_for_new_baseline()
        self.tree_view_model.reset_for_baseline()
        self.tree_overlay_invalidated.emit()

    @property
    def last_build_error(self) -> str:
        return self._last_build_error

    @property
    def reload_warning(self) -> str:
        """Non-empty while a reload failed and the previous build is still in use."""
        return self._reload_warning

    def build_freshness(self) -> dict:
        """Cheap freshness of the loaded build (stat only: no XML read, hashing or PoB work)."""
        path = self.build_info.path
        return assess_build_freshness(
            has_build=bool(path) and self.build_info.state != BuildState.NO_BUILD,
            loaded_revision=self._build_file_revision,
            current_revision=read_build_revision(path) if path else None,
            loaded_at=self._build_loaded_at,
            reload_in_progress=self.build_info.state in {BuildState.RELOADING, BuildState.LOADING},
            reload_failed_kept_previous=bool(self._reload_warning),
        )

    def _item_check_build_freshness(self) -> dict:
        """Freshness for one Item Check result; the old-file advisory is surfaced only once per session."""
        try:
            freshness = self.build_freshness()
        except Exception:  # noqa: BLE001 - freshness must never break Item Check
            return {}
        if freshness.get("state") == OLD_FILE:
            if self._old_file_note_surfaced:
                freshness = {**freshness, "note": ""}
            else:
                self._old_file_note_surfaced = True
        return freshness

    def _analysis_baseline(self, fingerprint: str = "") -> AnalysisBaseline:
        """The baseline an analysis must have been run against to describe the build Item Check evaluates now."""
        return AnalysisBaseline(
            build_path=str(self.build_info.path or ""),
            build_name=str(self.build_info.name or ""),
            loadout=str(self._active_loadout or ""),
            item_set=str(self._active_item_set_id or ""),
            context=str(self.build_info.context or ""),
            profile=str(self.settings.value_profile or ""),
            generation=self._baseline_generation,
            fingerprint=str(fingerprint or self.baseline_state.fingerprint or self._equipment_fingerprint or ""),
        )

    def build_intelligence_status(self, fingerprint: str = "") -> str:
        """AVAILABLE / NOT_ANALYZED / STALE / NO_SIGNAL for the cached Analyze Build result. Runs nothing."""
        return intelligence_status(self.analysis.build_intelligence, self._analysis_baseline(fingerprint))

    def _item_check_build_context(self, result: dict[str, Any]) -> dict:
        """Build-aware explanation context for one Item Check result. Reads the cache only: no PoB, no analysis."""
        try:
            baseline = (result.get("recommendation") or {}).get("baseline") or {}
            status = self.build_intelligence_status(str(baseline.get("fingerprint_hash") or ""))
            return build_item_context(result, self.analysis.build_intelligence, status=status)
        except Exception:  # noqa: BLE001 - explanation context must never break Item Check
            logger.exception("item_check build context failed")
            return {}

    @property
    def build_loaded_at(self) -> float | None:
        return self._build_loaded_at

    @property
    def last_good_source(self) -> BuildSource | None:
        return self._last_good_source

    @property
    def build_load_pending(self) -> bool:
        """A non-blocking build load is queued, running, or waiting for a replacement worker to boot."""
        return bool(self._baseline_jobs) or self._recovery_reload is not None

    def _refresh_loadout_catalog(self) -> None:
        if not self.lane.engine:
            return
        try:
            loadout_info = self.lane.engine.list_loadouts()
            item_set_info = self.lane.engine.list_item_sets()
            self._loadouts = list(loadout_info.get("loadouts") or [])
            self._item_sets = list(item_set_info.get("item_sets") or [])
            self._active_loadout = str(loadout_info.get("active") or "")
            resolved = resolve_item_set(self._item_sets, item_set_info.get("active_id"))
            self._active_item_set_id = resolved.id
            self._active_item_set_name = resolved.name
            self.loadouts_changed.emit(
                {
                    "loadouts": self._loadouts,
                    "item_sets": self._item_sets,
                    "active_loadout": self._active_loadout,
                    "active_item_set_id": self._active_item_set_id,
                }
            )
        except Exception:
            self._loadouts = []
            self._item_sets = []

    def _apply_loadout_selection(self) -> None:
        if not self.lane.engine:
            return
        selected = self.settings.selected_loadout.strip()
        if selected:
            names = {entry.get("name") for entry in self._loadouts}
            if selected in names:
                self.lane.engine.set_active_loadout(selected)
                self._active_loadout = selected
        if not self.settings.item_set_follow_loadout:
            item_set_id = self.settings.selected_item_set_id.strip()
            if item_set_id:
                known = {canonical_item_set_id(entry.get("id")) for entry in self._item_sets}
                canonical = canonical_item_set_id(item_set_id)
                if canonical in known:
                    self.lane.engine.set_active_item_set(canonical)
                    resolved = resolve_item_set(self._item_sets, canonical)
                    self._active_item_set_id = resolved.id
                    self._active_item_set_name = resolved.name

    def _slot_item_name(self, equipment: dict[str, Any], slot: str) -> str:
        rows = []
        if isinstance(equipment, dict):
            rows = equipment.get("equipment") or equipment.get("slots") or []
            if isinstance(equipment.get(slot), dict):
                rows = [equipment[slot], *list(rows or [])]
        elif isinstance(equipment, list):
            rows = equipment
        for row in rows or []:
            if isinstance(row, dict) and str(row.get("slot") or "") == slot:
                return str(row.get("name") or row.get("typeLine") or row.get("base_name") or "")
        return ""

    def _capture_inputs(self, path: str, context: str) -> CaptureInputs:
        """Everything the engine-bound capture needs, read on the UI thread."""
        return CaptureInputs(
            path=path,
            context=context,
            generation=self._baseline_generation,
            value_profile=self.settings.value_profile,
            selected_loadout=str(self.settings.selected_loadout or ""),
            item_set_follow_loadout=bool(self.settings.item_set_follow_loadout),
            selected_item_set_id=str(self.settings.selected_item_set_id or ""),
            previous_loadouts=tuple(self._loadouts),
            previous_item_sets=tuple(self._item_sets),
            previous_active_loadout=self._active_loadout,
            previous_active_item_set_id=str(self._active_item_set_id or ""),
            previous_active_item_set_name=self._active_item_set_name,
        )

    def _capture_ready_baseline(
        self,
        path: str,
        context: str,
        *,
        started: float,
        resume_deferred: bool = True,
    ) -> None:
        """Synchronous capture: the engine round trips inline, then the same apply step the async path uses."""
        assert self.lane.engine is not None
        capture = capture_baseline(self.lane.engine, self._capture_inputs(path, context))
        self._apply_baseline_capture(capture, path, context, started=started, resume_deferred=resume_deferred)

    def _apply_baseline_capture(
        self,
        capture: BaselineCapture,
        path: str,
        context: str,
        *,
        started: float,
        resume_deferred: bool = True,
    ) -> None:
        """Apply a capture to controller state (UI thread). Reads no engine state: the engine may already be
        busy with the next job on the PoB lane, so everything it knows comes from ``capture``."""
        # Loadout / item-set catalog (was _refresh_loadout_catalog).
        self._loadouts = list(capture.loadouts)
        self._item_sets = list(capture.item_sets)
        if not capture.catalog_failed:
            self._active_loadout = capture.catalog_active_loadout
            self._active_item_set_id = capture.catalog_active_item_set_id
            self._active_item_set_name = capture.catalog_active_item_set_name
            self.loadouts_changed.emit(
                {
                    "loadouts": self._loadouts,
                    "item_sets": self._item_sets,
                    "active_loadout": self._active_loadout,
                    "active_item_set_id": self._active_item_set_id,
                }
            )
        # Stored selection (was _apply_loadout_selection).
        self._active_loadout = capture.active_loadout
        self._active_item_set_id = capture.active_item_set_id
        self._active_item_set_name = capture.active_item_set_name

        metrics = capture.metrics
        self._evaluation_fingerprint_components = dict(metrics.get("fingerprint") or {})
        fingerprint = str(metrics.get("fingerprint_hash") or "")
        equipment = capture.equipment
        equipment_fp = capture.equipment_fingerprint
        tree_fp = capture.tree_fingerprint_fallback
        snapshot = capture.snapshot
        tree_set = snapshot.tree_set if isinstance(snapshot.tree_set, dict) else {}
        index = tree_set.get("index")
        self._active_tree_set_id = "" if index is None else str(index)
        self._active_tree_set_name = str(tree_set.get("title") or tree_set.get("name") or "")
        self._equipment_fingerprint = fingerprint or equipment_fp
        name = self.build_info.name or Path(path).stem
        info = capture.build_info
        self._baseline_build_info = dict(info) if isinstance(info, dict) and info else None
        if isinstance(info, dict) and info.get("name"):
            name = str(info.get("name"))
        elapsed = (time.perf_counter() - started) * 1000
        equipped_summary = {
            "Helmet": self._slot_item_name(equipment, "Helmet"),
            "Ring 1": self._slot_item_name(equipment, "Ring 1"),
            "raw": equipment,
        }
        source_ref = capture.source_ref or LocalPobBuildSource(path).ref
        loaded_revision = capture.loaded_revision
        self.build_info = BuildInfo(path=path, source_ref=source_ref, name=name, context=context, state=BuildState.READY)
        self.baseline_state = BaselineState(
            state=BuildState.READY,
            build_path=path,
            source_ref=source_ref,
            source_revision=loaded_revision.token if loaded_revision is not None else "",
            build_name=name,
            loadout_id=self._active_loadout,
            loadout_name=self._active_loadout,
            item_set_id=self._active_item_set_id,
            item_set_name=self._active_item_set_name,
            tree_set_id=self._active_tree_set_id,
            tree_set_name=self._active_tree_set_name,
            context=context,
            generation=self._baseline_generation,
            fingerprint=fingerprint,
            tree_fingerprint=snapshot.baseline.tree_fingerprint or tree_fp,
            equipment_fingerprint=equipment_fp,
            metrics=metrics.get("raw") or metrics.get("normalized") or metrics,
            equipped_items=equipped_summary,
            reload_ms=round(elapsed, 2),
        )
        if capture.tree_ingest is not None:
            self.tree_view_model.apply_prepared_graph(capture.tree_ingest)
            if self.tree_view_model.profile != self.settings.value_profile:
                self.tree_view_model.rescore_profile(self.settings.value_profile)
        self._accept_tree = True
        self._configure_worker()
        self.lane.recovery_attempted = False
        self._publish_baseline_state()
        logger.info(
            "build_loaded path=%s name=%s generation=%s equipment_fp=%s reload_ms=%.0f",
            path,
            self.build_info.name,
            self._baseline_generation,
            str(equipment_fp or "")[:12],
            elapsed,
        )
        self._record_build_revision(path, source=capture.loaded_source)
        self._persist_ready_build_cache(path, loaded_revision=loaded_revision)
        self._persist_build_settings(path, context)
        if self._baseline_wait_loop is not None:
            self._baseline_wait_loop.quit()
        if resume_deferred:
            self._resume_deferred_evaluation()
        self._schedule_prewarm()

    def _record_build_revision(self, path: str, *, source: Any = None) -> None:
        if source is None:
            source = getattr(self.lane.engine, "loaded_source", None) if self.lane.engine is not None else None
        if isinstance(source, BuildSource) and source.path == str(Path(path).resolve()):
            # Record the revision that was parsed, not a later stat: a PoB save landing
            # during the load must still be seen as a change on the next Item Check.
            if self._last_good_source is None or self._last_good_source.sha256 != source.sha256:
                self._build_loaded_at = time.time()
            self._last_good_source = source
            self._build_file_revision = BuildFileRevision(path=source.path, mtime_ns=source.mtime_ns, size=source.size)
            return
        revision = read_build_revision(path)
        if revision is not None:
            self._build_file_revision = revision

    def _disk_revision_changed(self, path: str) -> bool:
        resolved = str(Path(path).resolve())
        current = read_build_revision(path)
        if current is None:
            # Missing or inaccessible files must not look unchanged vs the last load.
            if self.build_info.is_ready and self.build_info.path == resolved:
                return True
            if self._build_file_revision is not None and self._build_file_revision.path == resolved:
                return True
            return False
        if self._build_file_revision is None:
            if self.build_info.is_ready:
                self._build_file_revision = current
            return False
        return current.changed_from(self._build_file_revision)

    def _resume_deferred_evaluation(self) -> None:
        request = self._deferred_evaluation
        if request is None or not self.build_info.is_ready:
            return
        if self._disk_revision_changed(self.build_info.path):
            # Another save landed during capture. Keep the request held until the latest
            # stable snapshot is published, rather than letting ensure_build_ready reload
            # newer bytes behind the controller's baseline identity.
            self.build_sync.request_manual()
            return
        self._deferred_evaluation = None
        # Built before the reload; it now belongs to the new baseline. Keeping the old
        # generation made every held-back check fail "Build changed during evaluation".
        request = replace(
            request,
            baseline_generation=self._baseline_generation,
            presentation_generation=self._presentation_generation,
            context_identity=self._current_evaluation_identity().token,
        )
        self._submit_evaluation_request(request)

    def _reject_deferred_evaluation(self, message: str) -> None:
        """Finish a held Item Check without evaluating an older build revision."""
        deferred = self._deferred_evaluation
        if deferred is None:
            return
        self._deferred_evaluation = None
        self._stop_item_check_watchdog(deferred.request_id)
        self._item_check_lifecycle.mark_error(deferred.request_id, message, stage="baseline")
        self.evaluation_error.emit(deferred.request_id, message)

    def reload_evaluation_build(self) -> None:
        """Manual reload of the selected evaluation build from disk. Does not block the UI thread."""
        self._auto_reload_status = "MANUAL"
        self.build_sync.request_manual()

    def change_build(self, path: str) -> None:
        """Switch the evaluation build without blocking the UI thread.

        The state turns LOADING/RELOADING immediately; the outcome arrives as ``build_load_finished`` (and the
        usual build/baseline signals). When the new build cannot be loaded and nothing is ready, the previous
        build is loaded again, as before.
        """
        previous = self.build_info.path
        resolved = str(Path(path).resolve())
        fallback = (previous, self.settings.context) if previous and previous != resolved else None
        self.load_build_async(path, context=self.settings.context, fallback=fallback)

    def _begin_build_load(
        self, resolved: str, context: str, *, source: BuildSource | None = None, skip_unchanged: bool = False
    ) -> tuple[_BuildLoadPlan | None, str]:
        """Everything a build load does on the UI thread before PoB is involved.

        Returns the plan, or ``(None, reason)`` when the load was refused or failed here (state already updated).
        Shared by the synchronous and the non-blocking load so both begin identically.
        """
        if self.lane.engine is None:
            self._fail_baseline("PoB engine is not started")
            return None, "PoB engine is not started"
        # A reload that is still in flight (RELOADING) also has a good baseline behind it: a second request that
        # cannot read the file must keep that baseline, exactly as a request made while READY does.
        reloading = self.build_info.state in {BuildState.READY, BuildState.RELOADING}
        same_build = (
            reloading
            and self.build_info.path == resolved
            and self._last_good_source is not None
            # A replacement worker after a crash holds no build: there is no baseline to keep, only a load to retry.
            and getattr(self.lane.engine, "loaded_source", None) is not None
        )
        started = time.perf_counter()
        # Read and validate before touching anything: a broken or half-saved file must
        # not tear down a build that works.
        try:
            source = source if source is not None else read_build_source(resolved)
            if source.path != resolved:
                raise ValueError("Build snapshot does not match the requested source")
        except EngineError as exc:
            from exilelens.error_catalog.integration import record_engine_error

            record_engine_error(self.error_context, exc, subsystem="build", stage="read_build_source")
            if same_build:
                self._keep_last_good_build(exc.message)
                return None, exc.message
            self._begin_reload_transaction(resolved, context, reloading=reloading)
            self._fail_baseline(exc.message, recorded=True)  # recorded above; once, not twice
            return None, exc.message
        if (skip_unchanged and same_build and self.build_info.is_ready and context == self.build_info.context
                and self._last_good_source.sha256 == source.sha256):
            if hasattr(self.lane.engine, "acknowledge_unchanged_source"):
                self.lane.engine.acknowledge_unchanged_source(source)
            self._record_build_revision(resolved, source=source)
            self._reload_warning = ""
            self._persist_ready_build_cache(resolved)
            return None, "UNCHANGED"
        logger.info(
            "build_reload_begin path=%s sha=%s size=%s mtime_ns=%s reloading=%s",
            resolved,
            source.short_sha,
            source.size,
            source.mtime_ns,
            reloading,
        )
        self._begin_reload_transaction(resolved, context, reloading=reloading)
        return _BuildLoadPlan(source=source, same_build=same_build, reloading=reloading, started=started), ""

    def load_build(self, path: str, *, context: str | None = None) -> None:
        """Load a build and wait for it (the whole load runs on the calling thread)."""
        context = context or self.settings.context
        resolved = str(Path(path).resolve())
        plan, _reason = self._begin_build_load(resolved, context)
        if plan is None:
            return
        self._wait_for_pob_idle()
        try:
            result = self.lane.engine.load_build(resolved, context=context, source=plan.source)
            build = result.get("build") if isinstance(result.get("build"), dict) else {}
            name = (build or {}).get("name") or Path(resolved).stem
            self.build_info = BuildInfo(path=resolved, name=name, context=context, state=BuildState.LOADING if not plan.reloading else BuildState.RELOADING)
            self._reload_warning = ""
            self._capture_ready_baseline(resolved, context, started=plan.started)
        except Exception as exc:
            message = exc.message if isinstance(exc, EngineError) else str(exc)
            if plan.same_build and self._restore_last_good_build(resolved, context, message, started=plan.started):
                return
            self._fail_baseline(message)

    def load_build_async(
        self,
        path: str,
        *,
        context: str | None = None,
        fallback: tuple[str, str] | None = None,
        source: BuildSource | None = None,
        skip_unchanged: bool = False,
        restore_reason: str = "",
    ) -> None:
        """PERF-01: ``load_build`` without blocking the UI thread.

        The UI thread begins the transaction (state, generation, cache invalidation -- visible at once) and hands
        the PoB round trips to the PoB lane as a ``baseline`` job. When the job finishes, its capture is applied
        only if no newer load/loadout/item-set transaction has started since (the baseline generation is the
        guard); otherwise it is dropped and never shown. ``build_load_finished`` reports the outcome.
        """
        context = context or self.settings.context
        resolved = str(Path(path).resolve())
        if self.lane.engine is None and self._recovery_reload is not None:
            # The replacement worker of a crash recovery is still booting: the newest request is what gets loaded
            # when it is up (its outcome is reported by that load), instead of failing "PoB engine is not started".
            replaced, self._recovery_reload = self._recovery_reload, (resolved, context)
            if self._recovery_restore is not None:
                # The last good bytes waited to be restored for a load that killed the worker: that load is answered.
                self._recovery_restore = None
                self.build_load_finished.emit(False, replaced[0], BUILD_LOAD_SUPERSEDED)
            return
        plan, reason = self._begin_build_load(resolved, context, source=source, skip_unchanged=skip_unchanged)
        if plan is None:
            if reason == "UNCHANGED":
                self.build_load_finished.emit(True, resolved, "")
                self._resume_deferred_evaluation()
                return
            self.build_load_finished.emit(False, resolved, reason)
            if fallback and not self.build_info.is_ready:
                self.load_build_async(fallback[0], context=fallback[1])
            return
        engine = self.lane.engine
        assert engine is not None
        source = plan.source
        restore_source = self._last_good_source if plan.same_build else None
        fallback_for_job = fallback

        def prepare(worker_engine: Any, extras: dict[str, Any]) -> None:
            result = worker_engine.load_build(resolved, context=context, source=source)
            build = result.get("build") if isinstance(result.get("build"), dict) else {}
            extras["build_name"] = (build or {}).get("name") or Path(resolved).stem

        def rollback(worker_engine: Any, extras: dict[str, Any], exc: Exception) -> None:
            # Covers both a rejected load and a failure during baseline capture.
            worker_engine.load_build(resolved, context=context, source=restore_source)
            extras["restored"] = True
            extras["reason"] = exc.message if isinstance(exc, EngineError) else str(exc)
            extras["build_name"] = Path(resolved).stem

        self._submit_baseline_job(
            path=resolved,
            context=context,
            plan_started=plan.started,
            reloading=plan.reloading,
            prepare=prepare,
            fallback=fallback_for_job,
            rollback=rollback if restore_source is not None else None,
            restore_source=restore_source,
            restore_reason=restore_reason,
        )

    def _submit_baseline_job(
        self,
        *,
        path: str,
        context: str,
        plan_started: float,
        reloading: bool,
        prepare: Callable[[Any, dict[str, Any]], None] | None,
        plain_error_text: bool = False,
        fallback: tuple[str, str] | None = None,
        after_prepare: Callable[[dict[str, Any]], None] | None = None,
        rollback: Callable[[Any, dict[str, Any], Exception], None] | None = None,
        restore_source: BuildSource | None = None,
        restore_reason: str = "",
    ) -> None:
        """Queue one ``baseline`` job on the PoB lane (the transaction was already begun by the caller)."""
        engine = self.lane.engine
        assert engine is not None
        request_id = self.lane.next_request_id()
        inputs = self._capture_inputs(path, context)
        self._baseline_jobs[request_id] = _BaselineLoadJob(
            path=path,
            context=context,
            generation=self._baseline_generation,
            started=plan_started,
            reloading=reloading,
            plain_error_text=plain_error_text,
            fallback=fallback,
            after_prepare=after_prepare,
            restore_source=restore_source,
            restore_reason=restore_reason,
        )
        request = BaselineLoadRequest(
            request_id=request_id,
            baseline_generation=self._baseline_generation,
            path=path,
            context=context,
            engine=engine,
            inputs=inputs,
            prepare=prepare,
            rollback=rollback,
        )
        self.lane.scheduler.submit(request)
        live = {request_id}
        active = self.lane.scheduler.active
        if active is not None:
            live.add(getattr(active, "request_id", None))
        live.update(getattr(queued, "request_id", None) for queued in self.lane.scheduler.queued)
        dropped = [self._baseline_jobs.pop(job_id) for job_id in list(self._baseline_jobs) if job_id not in live]
        for job in dropped:   # a queued load replaced by this one never runs, but it was asked for: it is answered
            self.build_load_finished.emit(False, job.path, BUILD_LOAD_SUPERSEDED)

    def _keep_last_good_build(self, reason: str) -> None:
        """Keep the last loaded build active, but reject the check that saw newer bytes."""
        loaded_at = (
            time.strftime("%H:%M:%S", time.localtime(self._build_loaded_at)) if self._build_loaded_at else "startup"
        )
        message = f"Build reload failed — still using the build loaded at {loaded_at}. {reason}"
        self._reload_warning = message
        self._reload_status_message = message
        self._auto_reload_status = "FAILED_KEPT_PREVIOUS"
        source = self._last_good_source
        logger.warning(
            "build_reload_failed kept_previous path=%s loaded_sha=%s reason=%s",
            self.build_info.path,
            source.short_sha if source else "",
            reason,
        )
        self.state_message.emit(message)
        self._reject_deferred_evaluation(message)

    def _restore_last_good_build(self, path: str, context: str, reason: str, *, started: float) -> bool:
        """PoB rejected the new file after validation; reload the previous bytes."""
        source = self._last_good_source
        if source is None or self.lane.engine is None:
            return False
        try:
            self.lane.engine.load_build(path, context=context, source=source)
            self.build_info = BuildInfo(path=path, name=self.build_info.name, context=context, state=BuildState.RELOADING)
            # Restoring makes the previous baseline usable for later checks, but the
            # Item Check that observed newer disk bytes must not resume against it.
            self._capture_ready_baseline(path, context, started=started, resume_deferred=False)
        except Exception:  # noqa: BLE001 - fall through to a visible failure
            logger.exception("build_restore_failed path=%s sha=%s", path, source.short_sha)
            return False
        self._keep_last_good_build(reason)
        return True

    def reload_build(self) -> None:
        if self.build_info.path:
            self.load_build(self.build_info.path, context=self.build_info.context)

    def set_context(self, context: str) -> None:
        self.settings.context = context
        if self.build_info.path:
            self.load_build_async(self.build_info.path, context=context)

    def set_active_loadout(self, name: str) -> None:
        if self.lane.engine and self.build_info.state in {BuildState.LOADING, BuildState.RELOADING}:
            self._pending_identity_switch = ("loadout", name)   # applied when the load in flight settles
            return
        if not self.lane.engine or not self.build_info.is_ready:
            return
        started = time.perf_counter()
        self.settings.selected_loadout = name
        path, context = self.build_info.path, self.build_info.context
        follow_loadout = bool(self.settings.item_set_follow_loadout)
        self._begin_reload_transaction(path, context, reloading=True)

        def prepare(engine: Any, extras: dict[str, Any]) -> None:
            engine.set_active_loadout(name)
            if follow_loadout:
                extras["item_sets"] = engine.list_item_sets()

        def after_prepare(extras: dict[str, Any]) -> None:
            self._active_loadout = name
            if follow_loadout:
                item_sets = extras.get("item_sets") or {}
                resolved = resolve_item_set(item_sets, item_sets.get("active_id"))
                self._active_item_set_id = resolved.id
                self._active_item_set_name = resolved.name
                self.settings.selected_item_set_id = self._active_item_set_id

        self._submit_baseline_job(
            path=path,
            context=context,
            plan_started=started,
            reloading=True,
            prepare=prepare,
            plain_error_text=True,
            after_prepare=after_prepare,
        )

    def set_active_item_set(self, item_set_id: str, *, follow_loadout: bool | None = None) -> None:
        if self.lane.engine and self.build_info.state in {BuildState.LOADING, BuildState.RELOADING}:
            if not (follow_loadout if follow_loadout is not None else self.settings.item_set_follow_loadout):
                self._pending_identity_switch = ("item_set", item_set_id)
            return
        if not self.lane.engine or not self.build_info.is_ready:
            return
        if follow_loadout is not None:
            self.settings.item_set_follow_loadout = follow_loadout
        if self.settings.item_set_follow_loadout:
            self.settings.selected_item_set_id = ""
            return
        started = time.perf_counter()
        self.settings.selected_item_set_id = canonical_item_set_id(item_set_id)
        selected = self.settings.selected_item_set_id
        path, context = self.build_info.path, self.build_info.context
        self._begin_reload_transaction(path, context, reloading=True)

        def prepare(engine: Any, extras: dict[str, Any]) -> None:
            engine.set_active_item_set(selected)

        def after_prepare(extras: dict[str, Any]) -> None:
            resolved = resolve_item_set(self._item_sets, selected)
            self._active_item_set_id = resolved.id
            self._active_item_set_name = resolved.name

        self._submit_baseline_job(
            path=path,
            context=context,
            plan_started=started,
            reloading=True,
            prepare=prepare,
            plain_error_text=True,
            after_prepare=after_prepare,
        )

    def _schedule_prewarm(self) -> None:
        """Queue the idle-time native report pass for the build that was just loaded (see items/prewarm.py)."""
        engine = self.lane.engine
        if engine is None or not hasattr(engine, "_call") or self.lane.shutting_down:
            return
        if not is_enabled(FeatureModule.ITEM_CHECK):
            return
        new_request_id = self.lane.next_request_id()
        self.lane.scheduler.submit(
            PrewarmRequest(
                request_id=new_request_id,
                engine=engine,
                context=self.build_info.context or self.settings.context,
                baseline_generation=self._baseline_generation,
            )
        )

    def _on_prewarm_finished(self, request_id: int, payload: object, error: Exception | None) -> None:
        self.lane.scheduler.complete_by_id(request_id)
        self.lane.sync_pending_request_id()
        if error is not None:
            logger.info("item_check_prewarm_failed request_id=%s error=%s", request_id, error)

    def _on_baseline_finished(self, request_id: int, payload: object, error: Exception | None) -> None:
        job = self._baseline_jobs.pop(request_id, None)
        try:
            if job is not None:
                self._settle_baseline_job(job, request_id, payload, error)
        finally:
            # Completed last: applying the result may submit the deferred Item Check, and the next queued job
            # must only start once the controller state it will read is the applied one.
            self.lane.complete_request(request_id)
            self.lane.sync_pending_request_id()

    def _settle_baseline_job(
        self, job: _BaselineLoadJob, request_id: int, payload: object, error: Exception | None
    ) -> None:
        if self.lane.shutting_down:
            return
        if job.generation != self._baseline_generation:
            # A newer load / loadout / item-set transaction owns the controller state. This result describes a
            # baseline that has been replaced: it is neither shown nor allowed to fail the newer one.
            logger.info(
                "build_load_stale request_id=%s generation=%s current=%s path=%s",
                request_id,
                job.generation,
                self._baseline_generation,
                job.path,
            )
            self.build_load_finished.emit(False, job.path, BUILD_LOAD_SUPERSEDED)
            return
        data = payload if isinstance(payload, dict) else {}
        extras = data.get("extras") or {}
        capture = data.get("capture")
        if error is not None and capture is None and self._recover_worker_for_load(job, error):
            return
        if error is not None and capture is None and self._restore_after_worker_died(job, error):
            return
        if error is not None or capture is None:
            if error is None:
                message = "baseline reload returned no payload"
            elif job.plain_error_text:
                message = str(error)
            else:
                message = error.message if isinstance(error, EngineError) else str(error)
            if extras.get("restored"):
                # PoB took the previous bytes back but the baseline capture failed: nothing is usable.
                logger.error("build_restore_failed path=%s", job.path)
                message = str(extras.get("reason") or message)
            self._fail_baseline(message)
            self.build_load_finished.emit(False, job.path, message)
            if job.fallback and not self.build_info.is_ready:
                self.load_build_async(job.fallback[0], context=job.fallback[1])
            return
        if job.after_prepare is not None:
            job.after_prepare(extras)
        restored = bool(extras.get("restored")) or bool(job.restore_reason)
        if job.restore_reason and not extras.get("reason"):
            extras["reason"] = job.restore_reason
        name = str(extras.get("build_name") or Path(job.path).stem)
        reloading = restored or job.reloading
        self.build_info = BuildInfo(
            path=job.path,
            name=name,
            context=job.context,
            state=BuildState.RELOADING if reloading else BuildState.LOADING,
        )
        if not restored:
            self._reload_warning = ""
        # A restored build makes the previous baseline usable again, but the Item Check that observed newer
        # bytes must not resume against it (it is rejected by _keep_last_good_build below).
        try:
            self._apply_baseline_capture(
                capture, job.path, job.context, started=job.started, resume_deferred=not restored
            )
        except Exception as exc:  # noqa: BLE001 - the synchronous load turned this into FAILED + a rejected check
            logger.exception("build_load_apply_failed path=%s", job.path)
            self._fail_baseline(str(exc))
            self.build_load_finished.emit(False, job.path, str(exc))
            return
        if restored:
            self._keep_last_good_build(str(extras.get("reason") or ""))
            self.build_load_finished.emit(False, job.path, str(extras.get("reason") or ""))
            return
        self.build_load_finished.emit(True, job.path, "")
        pending, self._pending_identity_switch = self._pending_identity_switch, None
        if pending is not None:
            kind, value = pending
            if kind == "loadout" and value != self._active_loadout:
                self.set_active_loadout(value)
            elif kind == "item_set":
                self.set_active_item_set(value)

    def _recover_worker_for_load(self, job: _BaselineLoadJob, error: Exception) -> bool:
        """A load that found the PoB worker already gone starts a replacement worker and loads the build on it.

        Without this, every Change build / Sync with PoB2 failed with "PoB worker is not running" until the user
        found Reconnect, while the status still said Connected (only an Item Check used to restart the worker).
        Only when the worker had exited before this load reached it: a worker that dies *while* loading a build may
        have been killed by that build, so that load fails as before (its fallback load then lands here). One
        attempt until a build loads again, as for Item Checks. The replacement's load reports the outcome.
        """
        if not isinstance(error, WorkerUnhealthy) or self.lane.recovery_attempted:
            return False
        if (error.details or {}).get(WORKER_STATE) != WORKER_NOT_RUNNING:
            return False
        logger.warning("build_load_worker_not_running path=%s: starting a replacement worker", job.path)
        self._attempt_recovery(error)
        return True

    def _restore_after_worker_died(self, job: _BaselineLoadJob, error: Exception) -> bool:
        """The worker died while loading newer bytes of the loaded build: start a new one with the last good bytes.

        Owner decision (package N4): the player keeps the build that worked and is told the new version did not load.
        The bytes that killed the worker are not loaded again; only a new save (build sync) or the player tries them.
        One attempt until a build loads again (``recovery_attempted``): if the last good bytes kill the new worker
        too, that load fails as before instead of looping. Its answer comes from the restore load.
        """
        source = job.restore_source
        if source is None or not isinstance(error, WorkerUnhealthy) or self.lane.recovery_attempted:
            return False
        message = error.message if isinstance(error, EngineError) else str(error)
        logger.warning(
            "build_load_killed_worker path=%s sha=%s reason=%s: restarting the worker with the last good build",
            job.path,
            source.short_sha,
            message,
        )
        reason = f"Path of Building stopped while loading the new version and was restarted ({message})."
        self._attempt_recovery(error)
        if self._recovery_reload is None:
            # No replacement worker could be started: the state already says so; the request still gets its answer.
            self.build_load_finished.emit(False, job.path, message)
            return True
        self._recovery_restore = (source, reason)
        return True

    def _persist_build_settings(self, path: str, context: str) -> None:
        from exilelens.app.settings import save_settings

        changed = False
        if self.settings.build_path != path:
            self.settings.build_path = path
            changed = True
        if self.settings.context != context:
            self.settings.context = context
            changed = True
        if changed:
            save_settings(self.settings)
