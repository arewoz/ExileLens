from __future__ import annotations

import logging
import os
import threading
import time
from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import QObject, QThread, QTimer, Signal

from exilelens.app.build_revision import BuildFileRevision
from exilelens.app.build_cache import BuildCache, status_from_entry
from exilelens.app.item_check_lifecycle import ItemCheckLifecycleRegistry
from exilelens.app.heartbeat import HeartbeatState, StallKind
from exilelens.app.scheduler import BoundedEvaluationScheduler
from exilelens.app.settings import AppSettings, BaselineMode
from exilelens._version import __version__, git_commit
from exilelens.branding import APP_NAME
from exilelens.build_source import BuildSource
from exilelens.config import PobConfig, pob_version_mismatch_note, validate_pob_path
from exilelens.engine import Engine
from exilelens.errors import PobBootFailed
from exilelens.items.history import baseline_identity
from exilelens.items.compare import PinCompareState
from exilelens.items.item_check_settings import ItemCheckProSettings
from exilelens.items.loot_review import LootReviewSession
from exilelens.items.persistent_history import PersistentItemHistory
from exilelens.items.potential import UpgradePotentialAnalyzer
from exilelens.items.price import ManualPrice
from exilelens.items.result_cache import EvaluationResultCache
from exilelens.app.build_state import BaselineState, BuildInfo, BuildState
from exilelens.app.item_dismiss import ItemDismissController
from exilelens.app.external_clipboard_capture import ExternalClipboardRouter
from exilelens.app.price_check_capture import PriceCheckCaptureCoordinator
from exilelens.app.price_check_session import PriceCheckSession
from exilelens.price_check.panel_edits import apply_panel_edits
from exilelens.app.price_check_hotkey import PriceCheckHotkeyController
from exilelens.app.refine_price_hotkey import RefinePriceHotkeyController
from exilelens.app.settings import DEFAULT_PRICE_CHECK_HOTKEY
from exilelens.app.modules.registry import FeatureModule, is_enabled
from exilelens.app.progress import OperationProgressHub, OperationStatus
from exilelens.gear.registry import CandidatePoolRegistry
from exilelens.market_assist.guidance import AdaptiveMarketGuidance
from exilelens.market_assist.ideal_target import IdealTargetAnalyzer
from exilelens.market_assist.session_store import MarketCaptureSessionStore
from exilelens.price_check.cache import PriceCheckCache
from exilelens.price_check.diagnostic_mode import is_market_only_mode
from exilelens.price_check.factory import build_default_price_check_providers
from exilelens.price_check.league_catalog import LeagueCatalog
from exilelens.price_check.models import LeagueContext
from exilelens.price_check.service import PriceCheckService
from exilelens.tree.calibration_session import CalibrationSession
from exilelens.tree.tracked_loader import TrackedTreeLoader
from exilelens.tree.tracked_source import TrackedTreeSource

# Re-exported: request dataclasses and the worker moved to controller_worker.py; feature methods live in
# the controller_* mixin modules. `from exilelens.app.controller import X` keeps working for these.
from exilelens.app.controller_worker import (
    EvaluationRequest,
    BaselineLoadRequest,
    PrewarmRequest,
    _BaselineLoadJob,
    _BuildLoadPlan,
    MarketSearchRequest,
    GearOptimizationRequest,
    MarketCaptureEvalRequest,
    UpgradePathRequest,
    _spawn_market_thread,
    BuildDecompRequest,
    UpgradeSearchRequest,
    UpgradeRecheckRequest,
    AnalysisRequest,
    EvaluationTiming,
    _EvaluationWorker,
)
from exilelens.app.controller_build import BuildMixin
from exilelens.app.controller_items import ItemCheckMixin
from exilelens.app.controller_enrichment import EnrichmentMixin
from exilelens.app.controller_history import HistoryMixin
from exilelens.app.controller_analysis import AnalysisMixin
from exilelens.app.controller_upgrades import UpgradesMixin
from exilelens.app.controller_price import PriceCheckMixin
from exilelens.app.controller_market import MarketMixin

logger = logging.getLogger(__name__)
from exilelens.tree.view_model import TreeCoachViewModel


class EvaluationController(
    BuildMixin,
    ItemCheckMixin,
    EnrichmentMixin,
    HistoryMixin,
    AnalysisMixin,
    UpgradesMixin,
    PriceCheckMixin,
    MarketMixin,
    QObject,
):
    build_changed = Signal(object)
    #: PERF-01: outcome of a non-blocking build load: (ok, build path, failure reason). Emitted once per
    #: requested load, after the controller state it describes has been applied.
    build_load_finished = Signal(bool, str, str)
    loadouts_changed = Signal(object)
    evaluation_started = Signal(int)
    evaluation_finished = Signal(int, object)
    evaluation_error = Signal(int, str)
    # LANG-01: errors that need their own headline instead of "Could not analyze".
    evaluation_titled_error = Signal(int, str, str)
    evaluation_warming = Signal(int)
    evaluation_timeout = Signal(int)
    analyzing = Signal(int)
    state_message = Signal(str)
    heartbeat_updated = Signal(object)
    presentation_invalidated = Signal()
    last_result_rescored = Signal(object)
    analysis_started = Signal(int)
    #: R1: an explicit Analyze Build run only (never a tree or single-slot analysis, which share `analysis_started`).
    build_analysis_started = Signal(int)
    analysis_progress = Signal(object)
    analysis_finished = Signal(object)
    analysis_error = Signal(str)
    analysis_stale = Signal()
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
    baseline_state_changed = Signal(object)
    active_build_status_changed = Signal(object)
    value_profile_changed = Signal(str)
    upgrade_path_updated = Signal(int, object)
    #: UF-01 Upgrades page: (request_id, slot, mode), the measured slot payload, and a failure dict.
    upgrade_search_started = Signal(int, str, str)
    upgrade_search_finished = Signal(object)
    upgrade_search_failed = Signal(object)
    #: UF-02: the active search and its copied items changed (session dict, or None).
    upgrade_session_changed = Signal(object)
    #: UF-05: the slot map / jewel check changed ({"slots": ..., "jewels": ...}).
    upgrade_slot_map_changed = Signal(object)
    #: Upgrades "Find and check listings": the run's state dict (see upgrade_listings_state).
    upgrade_listings_changed = Signal(object)
    #: Internal: the network thread hands the fetched listings back to the UI thread (run id, outcome or error).
    _upgrade_listings_fetched = Signal(int, object)
    #: Upgrades "Open on trade site": {"slot", "url", "fallback", "message", "stats_kept", "floors_dropped"}.
    #: Emitted from the network thread; Qt queues it to the page on the UI thread.
    upgrade_search_opened = Signal(object)
    #: R5-B: (parent request id, enriched result) after a market evidence lookup was applied to the CURRENT Item Check result.
    market_evidence_updated = Signal(int, object)
    #: Internal: market worker thread -> GUI thread hand-off.
    _market_evidence_ready = Signal(object)
    tree_overlay_invalidated = Signal()
    tree_overlay_show_requested = Signal(bool)
    tree_overlay_calibrate_requested = Signal()
    tree_overlay_mode_requested = Signal(str)
    tree_overlay_realign_requested = Signal()
    tree_overlay_scale_requested = Signal()
    tree_overlay_test_pattern_requested = Signal()
    tree_overlay_debug_requested = Signal(bool)
    tree_overlay_capture_requested = Signal(str)
    tree_overlay_fine_tune_requested = Signal()
    tree_overlay_looks_good_requested = Signal()
    tree_overlay_reset_calibration_requested = Signal()
    tree_overlay_anchors_only_requested = Signal(bool)
    tracked_tree_changed = Signal(object)
    tracked_tree_sets_changed = Signal(object)
    tracked_tree_error = Signal(str)
    pin_compare_changed = Signal()
    price_check_started = Signal(int)
    #: Emitted the moment a Shift+C capture is parsed, before any market work. The
    #: panel opens on this, so the user sees the item acknowledged rather than
    #: waiting on a search that may be queued behind the rate scheduler.
    price_check_captured = Signal(int, dict)
    price_check_finished = Signal(int, object)
    refine_last_price_requested = Signal()
    # MARKET-01B10: request_id, list[str] leagues, str failure_code, str stale_league
    league_selection_required = Signal(int, object, str, str)
    market_league_changed = Signal(str, str)
    #: PoB worker booted in the background and is ready for load_build.
    engine_ready = Signal()
    #: PoB worker could not start; the payload is a user-facing reason.
    engine_failed = Signal(str)
    #: Internal: boot thread -> GUI thread hand-off (engine or None, exception or None).
    _engine_boot_result = Signal(object, object)

    def __init__(
        self,
        settings: AppSettings,
        parent: QObject | None = None,
        build_cache: BuildCache | None = None,
    ) -> None:
        super().__init__(parent)
        self.settings = settings
        from exilelens.error_catalog.session import ErrorContextStore

        self.error_context = ErrorContextStore()
        self.build_info = BuildInfo(context=settings.context)
        self.baseline_state = BaselineState(state=BuildState.NO_BUILD, context=settings.context)
        self._build_cache = build_cache or BuildCache()
        self._active_build_status = status_from_entry(self._build_cache.load_active())
        self.tree_view_model = TreeCoachViewModel(profile=settings.value_profile)
        self.calibration_session = CalibrationSession()
        self.calibration_session.load_saved(settings.tree_overlay_calibration)
        self.tree_overlay_diagnostics: dict[str, Any] = {}
        self._engine: Engine | None = None
        self._started_monotonic = time.monotonic()
        self._engine_booting = False
        self._engine_error = ""
        self._last_build_error = ""
        #: Bytes of the last build that loaded successfully; restored if a reload breaks.
        self._last_good_source: BuildSource | None = None
        self._build_loaded_at: float | None = None
        self._reload_warning = ""
        # TRUST-01B: the soft old-file advisory is shown in Item Check at most once per app session.
        self._old_file_note_surfaced = False
        self._shutting_down = False
        self._engine_boot_result.connect(self._on_engine_boot_result)
        self._request_id = 0
        self._latest_request_id = 0
        self._pending_request_id: int | None = None
        self._last_clipboard_sequence: int | None = None
        self._last_clipboard_hash: str = ""
        self._result_cache = EvaluationResultCache()
        self._worker = _EvaluationWorker()
        self._thread = QThread()
        self._worker.moveToThread(self._thread)
        self._worker.finished_eval.connect(self._on_worker_finished)
        self._worker.finished_analysis.connect(self._on_analysis_finished)
        self._worker.finished_market.connect(self._on_market_finished)
        self._worker.finished_gear.connect(self._on_gear_finished)
        self._worker.finished_market_capture.connect(self._on_market_capture_finished)
        self._worker.finished_baseline.connect(self._on_baseline_finished)
        self._worker.finished_prewarm.connect(self._on_prewarm_finished)
        self._worker.finished_upgrade_path.connect(self._on_upgrade_path_finished)
        self._worker.finished_build_decomp.connect(self._on_build_decomp_finished)
        self._worker.finished_upgrade_search.connect(self._on_upgrade_search_finished)
        self._worker.finished_upgrade_recheck.connect(self._on_upgrade_recheck_finished)
        self._upgrade_state()
        self._worker.analysis_progress.connect(self._on_analysis_progress)
        self._market_evidence_ready.connect(self._on_market_evidence_ready)
        self._worker.market_progress.connect(self._on_market_progress)
        self._worker.gear_progress.connect(self._on_gear_progress)
        self._thread.start()
        self._recovery_attempted = False
        self._last_result: dict[str, Any] | None = None
        self._last_timing: EvaluationTiming | None = None
        self._analyzing_timers: dict[int, QTimer] = {}
        self._item_check_watchdogs: dict[int, QTimer] = {}
        self._item_check_user_timeouts: dict[int, QTimer] = {}
        self._item_check_lifecycle = ItemCheckLifecycleRegistry()
        self._pob_warm = False
        self._retry_request: EvaluationRequest | None = None
        self._baseline_generation = 0
        self._worker_generation = 0
        self._evaluation_fingerprint_components: dict[str, Any] = {}
        self._equipment_fingerprint = ""
        self._presentation_generation = 0
        self._tree_analysis_generation = 0
        self._overlay_calibration_generation = 0
        self._accept_tree = True
        self._clipboard_listening = True
        self._last_clipboard: dict[str, Any] = {}
        self._last_item_request: dict[str, Any] = {}
        self._loadouts: list[dict[str, Any]] = []
        self._item_sets: list[dict[str, Any]] = []
        self._active_loadout = ""
        self._active_item_set_id = ""
        self._active_item_set_name = ""
        self._active_tree_set_id = ""
        self._active_tree_set_name = ""
        self._tracked_loader: TrackedTreeLoader | None = None
        self.tracked_tree_source: TrackedTreeSource | None = None
        self.tracked_tree_sets: list[dict[str, Any]] = []
        self._tracked_tree_generation = 0
        self._tracked_tree_loading = False
        self._tracked_tree_error = ""
        self._heartbeat_state = HeartbeatState()
        self._scheduler = BoundedEvaluationScheduler(self._dispatch_to_worker)
        self._worker.yield_probe = lambda: self._scheduler.yield_requested
        self._heartbeat_timer = QTimer(self)
        self._heartbeat_timer.timeout.connect(self._on_heartbeat)
        self._heartbeat_timer.start(1000)
        pro = ItemCheckProSettings.from_dict(self.settings.item_check_pro)
        self._history = PersistentItemHistory(limit=pro.clamp_history_size())
        self._pin_compare = PinCompareState()
        self._pinned_windows: dict[str, Any] = {}
        self._loot_review = LootReviewSession()
        self._potential_analyzer: UpgradePotentialAnalyzer | None = None
        self._upgrade_path_cache: dict[str, dict[str, Any]] = {}
        self._offense_coverage_cache: dict[str, dict[str, Any]] = {}
        self._offense_coverage: dict[str, Any] | None = None
        #: The get_build_info payload captured with the current baseline (read by _ensure_offense_coverage).
        self._baseline_build_info: dict[str, Any] | None = None
        self._upgrade_path_jobs: dict[int, UpgradePathRequest] = {}
        self._active_upgrade_parent_id: int | None = None
        # R5-B: post-paint market enrichment. Created lazily; never part of the PoB worker queue.
        self._market_service: Any = None
        self._market_job_seq = 0
        self._market_active: dict[str, Any] | None = None
        #: Operational snapshot of the last market evidence the controller ACCEPTED (after every stale guard). Status fields only.
        self._market_accepted: dict[str, Any] = {}
        self._market_spawn: Callable[[Callable[[], None]], None] = _spawn_market_thread
        self._prices: dict[tuple[str, str], ManualPrice] = {}
        self._last_analysis: dict[str, Any] | None = None
        # R1: Build Intelligence from the last explicit Analyze Build, read (never produced) by Item Check.
        self._build_intelligence: dict[str, Any] | None = None
        # R1.5: the last successful actionable analysis, kept across baseline changes only to describe what changed.
        # Item Check never reads it.
        self._previous_actionable: dict[str, Any] | None = None
        self._last_market_result: dict[str, Any] | None = None
        self._last_gear_result: dict[str, Any] | None = None
        self.pool_registry = CandidatePoolRegistry()
        self._market_capture_store = MarketCaptureSessionStore()
        self._market_capture_guidance = AdaptiveMarketGuidance()
        self._market_capture_ideal = IdealTargetAnalyzer()
        self._market_capture_cancelled = False
        self._market_capture_new_best_id: str | None = None
        self._market_cancelled = False
        self._gear_cancelled = False
        self._analysis_resume: AnalysisRequest | None = None
        self._analysis_generation = -1
        self._analysis_cancelled = False
        self._baseline_wait_loop = None
        self._baseline_jobs: dict[int, _BaselineLoadJob] = {}
        #: (path, context) to reload once the replacement worker of a crash recovery is up.
        self._recovery_reload: tuple[str, str] | None = None
        #: A loadout / item-set switch asked for while a load was still in flight; applied when that load settles.
        self._pending_identity_switch: tuple[str, str] | None = None
        self._build_file_revision: BuildFileRevision | None = None
        self._deferred_evaluation: EvaluationRequest | None = None
        self._auto_reload_status = "UNCHANGED"
        self._reload_status_message = ""
        self._last_copy_anchor_physical: tuple[int, int] | None = None
        self._overlay_placement_diag: dict[str, Any] = {}
        self._request_anchors: dict[int, tuple[int, int]] = {}
        self.progress_hub = OperationProgressHub(self)
        self._progress_by_kind: dict[str, str] = {}
        self.item_dismiss = ItemDismissController(self)
        self.price_check_hotkey = PriceCheckHotkeyController(
            self,
            hotkey=str(getattr(settings, "price_check_hotkey", DEFAULT_PRICE_CHECK_HOTKEY) or DEFAULT_PRICE_CHECK_HOTKEY),
            release_wait_ms=int(getattr(settings, "price_check_release_wait_ms", 500) or 500),
        )
        self.refine_price_hotkey = RefinePriceHotkeyController(
            self,
            hotkey=str(getattr(settings, "price_check_refine_hotkey", "ctrl+shift+r") or "ctrl+shift+r"),
            price_check_hotkey=str(getattr(settings, "price_check_hotkey", DEFAULT_PRICE_CHECK_HOTKEY) or DEFAULT_PRICE_CHECK_HOTKEY),
        )
        self._last_price_check_item_raw = ""
        self._last_price_check_result = None
        self._last_price_check_presentation: dict[str, Any] = {}
        timeout_ms = int(getattr(settings, "price_check_capture_timeout_ms", 600) or 600)
        self.price_check_capture = PriceCheckCaptureCoordinator(self, timeout_ms=timeout_ms)
        self.price_check_capture.capture_started.connect(self._on_price_check_capture_started)
        self.price_check_capture.capture_ready.connect(self._on_price_check_capture_ready)
        self.price_check_capture.capture_failed.connect(self._on_price_check_capture_failed)
        self._external_clipboard_router = ExternalClipboardRouter()
        self._external_clipboard_counts: dict[str, int] = {}
        self._last_external_clipboard_decision = "(none)"
        self._price_check_cache = PriceCheckCache()
        # R5-A: one central market-access decision. The legacy `live_market_mode` setting is ignored; the provider chain and the
        # production transport both follow `market_policy.resolve_market_access` (off by default; the live provider is unauthorized).
        from exilelens.price_check.market_policy import live_market_mode_for_settings, register_settings_reader

        register_settings_reader(lambda: self.settings)
        _market_mode = live_market_mode_for_settings(settings)
        self._price_check_service = PriceCheckService(
            providers=build_default_price_check_providers(
                observations_fn=self._price_check_observations,
                league=settings.market_league,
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
        from exilelens.app.build_sync import BuildSyncService

        self.build_sync = BuildSyncService(self)

    @property
    def _last_support_error_code(self) -> str:
        last = self.error_context.last_error
        return last.code if last else ""

    @property
    def _last_coverage_reason(self) -> str:
        last = self.error_context.last_limitation
        return last.code if last else ""

    def _require_module(self, module: FeatureModule, *, message: str) -> bool:
        if is_enabled(module):
            return True
        self.state_message.emit(message)
        return False

    def _track_progress(self, kind: str, *, module: str, title: str, request_id: int) -> str:
        op = self.progress_hub.begin(module=module, title=title, operation_id=f"{kind}-{request_id}", cancellable=True)
        self._progress_by_kind[kind] = op.operation_id
        return op.operation_id

    def _emit_progress(self, kind: str, payload: dict[str, Any], *, module: str, title: str) -> None:
        op_id = self._progress_by_kind.get(kind)
        if not op_id:
            return
        self.progress_hub.update_from_payload(op_id, payload, module=module, title=title)

    def _finish_progress(self, kind: str, *, status: OperationStatus = OperationStatus.COMPLETE, detail: str = "") -> None:
        op_id = self._progress_by_kind.pop(kind, None)
        if op_id:
            self.progress_hub.finish(op_id, status=status, detail=detail)

    def cancel_module_work(self, module: FeatureModule) -> None:
        if module is FeatureModule.BUILD_ANALYSIS:
            self._scheduler.discard_queued_analysis()
            self._analysis_resume = None
            self._analysis_cancelled = True
            self._worker.request_yield()
            self._finish_progress("analysis", status=OperationStatus.CANCELLED)
        if module is FeatureModule.TREE_TOOLS:
            self.cancel_tree_analysis()
            self._finish_progress("tree", status=OperationStatus.CANCELLED)
        if module is FeatureModule.MARKET:
            self.cancel_market_search()
            self._finish_progress("market", status=OperationStatus.CANCELLED)
        if module is FeatureModule.MARKET_ASSISTANT:
            self.stop_market_capture_session(finalize=False)
            self._finish_progress("market_capture", status=OperationStatus.CANCELLED)
        if module is FeatureModule.GEAR_OPTIMIZER:
            self.cancel_gear_optimization()
            self._finish_progress("gear", status=OperationStatus.CANCELLED)
        if module is FeatureModule.LIVE_TREE_OVERLAY:
            self.settings.tree_overlay_enabled = False
            self.tree_overlay_show_requested.emit(False)

    def _configure_worker(self) -> None:
        if not self._engine or not self.build_info.path:
            return
        self._worker.configure(
            self._engine,
            self.build_info.path,
            self.build_info.context,
            baseline_mode=BaselineMode(self.settings.baseline_mode),
            value_profile=self.settings.value_profile,
            loadout=self._active_loadout,
            item_set=self._active_item_set_id,
            pob_path=self.settings.pob_path,
            gear_registry=self.pool_registry,
            gear_baseline_fingerprint=self.baseline_state.fingerprint or self._equipment_fingerprint,
            item_check_pro=self.settings.item_check_pro,
            upgrade_path_cache=self._upgrade_path_cache,
            offense_coverage=self._offense_coverage,
            offense_coverage_cache=self._offense_coverage_cache,
        )

    def item_check_settings(self) -> ItemCheckProSettings:
        return ItemCheckProSettings.from_dict(self.settings.item_check_pro)

    def update_item_check_settings(self, **kwargs: Any) -> ItemCheckProSettings:
        current = self.item_check_settings().to_dict()
        current.update({key: value for key, value in kwargs.items() if value is not None})
        self.settings.item_check_pro = current
        pro = ItemCheckProSettings.from_dict(current)
        self._history.limit = pro.clamp_history_size()
        self._configure_worker()
        return pro

    def _baseline_identity(self) -> str:
        fingerprint = self.baseline_state.fingerprint
        if not fingerprint and self._last_result:
            rec = self._last_result.get("recommendation") or {}
            fingerprint = str(((rec.get("baseline") or {}).get("fingerprint_hash")) or "")
        return baseline_identity(
            fingerprint=fingerprint,
            source_identity=self.build_info.source_ref.key if self.build_info.source_ref else self.build_info.path,
            loadout=self._active_loadout,
            item_set=self._active_item_set_id,
            context=self.build_info.context,
            generation=self._baseline_generation,
        )

    @property
    def engine(self) -> Engine | None:
        return self._engine

    @staticmethod
    def _pob_head_hint() -> str:
        from exilelens import SUPPORTED_POB_HEAD

        return SUPPORTED_POB_HEAD[:12]

    @property
    def last_result(self) -> dict[str, Any] | None:
        return self._last_result

    @property
    def last_timing(self) -> EvaluationTiming | None:
        return self._last_timing

    def enemy_configuration(self) -> dict[str, Any]:
        """The loaded baseline's enemy inputs: context, values in use, their sources and the build's own values."""
        components = self._evaluation_fingerprint_components or {}
        return {
            key: components.get(key)
            for key in ("context", "config", "config_sources", "build_config")
            if components.get(key) is not None
        }

    @property
    def baseline_generation(self) -> int:
        return self._baseline_generation

    @property
    def heartbeat_state(self) -> HeartbeatState:
        return self._heartbeat_state

    @property
    def scheduler_metrics(self):
        return self._scheduler.metrics

    @property
    def presentation_generation(self) -> int:
        return self._presentation_generation

    @property
    def latest_request_id(self) -> int:
        return self._latest_request_id

    @property
    def has_inflight_request(self) -> bool:
        return self._pending_request_id is not None or self._scheduler.active is not None

    @property
    def has_inflight_gameplay_request(self) -> bool:
        active = self._scheduler.active
        pending = self._scheduler.pending
        if getattr(active, "kind", None) == "gameplay":
            return True
        if getattr(pending, "kind", None) == "gameplay":
            return True
        return False

    @property
    def item_presentation_generation(self) -> int:
        return self._presentation_generation

    @property
    def tree_analysis_generation(self) -> int:
        return self._tree_analysis_generation

    @property
    def overlay_calibration_generation(self) -> int:
        return self._overlay_calibration_generation

    @property
    def tracked_tree_generation(self) -> int:
        return self._tracked_tree_generation

    def invalidate_presentation(self) -> None:
        self._presentation_generation += 1
        self.presentation_invalidated.emit()

    def start_engine(self) -> None:
        config = PobConfig(pob_path=Path(self.settings.pob_path))
        # Subprocess worker avoids Lua/Qt DLL conflicts on Windows when QApplication is active.
        self._engine = Engine(config, use_subprocess=True)
        self._engine.start()
        self._worker_generation += 1

    def shutdown_engine(self) -> None:
        if self._engine:
            self._engine.shutdown()
            self._engine = None

    @property
    def engine_error(self) -> str:
        return self._engine_error

    def restart_engine(self) -> bool:
        """Apply a changed PoB folder without restarting ExileLens.

        The build is reloaded by the ``engine_ready`` handler once the new worker is up.
        """
        logger.info("engine_restart_requested pob_path=%s", self.settings.pob_path)
        self._wait_for_pob_idle()
        if self._tracked_loader is not None:
            self._tracked_loader.shutdown()
            self._tracked_loader = None
        try:
            self.shutdown_engine()
        except Exception:  # noqa: BLE001 - a dead worker must not block the restart
            logger.exception("engine_restart_shutdown_failed")
            self._engine = None
        if self.build_info.path:
            self.build_info = BuildInfo(
                path=self.build_info.path,
                name=self.build_info.name,
                context=self.build_info.context,
                state=BuildState.LOADING,
            )
            self.build_changed.emit(self.build_info)
        return self.start_engine_async()

    @property
    def engine_booting(self) -> bool:
        return self._engine_booting

    def engine_status(self) -> str:
        if self._engine is not None:
            return "ready"
        if self._engine_booting:
            return "starting"
        if self._engine_error:
            return f"failed: {self._engine_error}"
        return "stopped"

    def start_engine_async(self, preboot: Any = None) -> bool:
        """Boot the PoB worker off the GUI thread.

        Startup used to block here before the tray existed, so a slow or hung worker
        left a process with no window, no tray and the single-instance lock held.
        Emits ``engine_ready`` or ``engine_failed`` on the GUI thread.

        ``preboot`` is an :class:`~exilelens.app.engine_preboot.EnginePreboot` started while the UI was being
        built; its result is delivered through the same signals instead of booting a second worker.
        """
        if self._engine is not None:
            if preboot is not None:
                preboot.discard()
            self.engine_ready.emit()
            return True
        if self._engine_booting:
            if preboot is not None:
                preboot.discard()
            return True
        self._engine_booting = True
        self._engine_error = ""
        config = PobConfig(pob_path=Path(self.settings.pob_path))
        logger.info("engine_boot_started pob_path=%s", config.pob_path)

        if preboot is not None and not preboot.matches(str(config.pob_path)):
            # The PoB folder changed after the preboot began: that engine is for a folder nobody wants now.
            preboot.discard()
            preboot = None

        def _boot() -> None:
            if preboot is not None:
                engine, error = preboot.wait()
                self._engine_boot_result.emit(engine, error)  # a failed preboot already cleaned up after itself
                return
            engine: Engine | None = None
            try:
                validate_pob_path(config)
                engine = Engine(config, use_subprocess=True)
                engine.start()
            except Exception as exc:  # noqa: BLE001 - reported to the GUI thread below
                logger.exception("engine_boot_failed")
                if engine is not None:
                    try:
                        engine.shutdown()
                    except Exception:  # noqa: BLE001
                        logger.exception("engine_boot_cleanup_failed")
                self._engine_boot_result.emit(None, exc)
                return
            self._engine_boot_result.emit(engine, None)

        threading.Thread(target=_boot, name="exilelens-engine-boot", daemon=True).start()
        return True

    def _on_engine_boot_result(self, engine: object, error: object) -> None:
        self._engine_booting = False
        if error is not None or engine is None:
            detail = getattr(error, "message", None) or str(error or "unknown error")
            self._engine_error = f"Path of Building could not start: {detail}"
            if isinstance(error, PobBootFailed):
                # A newer PoB (e.g. a game-launch release) can change the internals the bridge relies on; say so
                # instead of only pointing at the installation folder. Folder/revision errors keep their own text.
                note = pob_version_mismatch_note(self.settings.pob_path)
                if note:
                    self._engine_error = f"{self._engine_error}\n\n{note}"
            logger.error("engine_failed reason=%s", detail)
            if self._recovery_reload is not None:
                self._recovery_reload = None
                # Terminal for the baseline, the held Item Check and every status surface, like a failed load.
                self._fail_baseline(self._engine_error)
            self.engine_failed.emit(self._engine_error)
            return
        if self._shutting_down:
            engine.shutdown()  # type: ignore[union-attr]
            return
        self._engine = engine  # type: ignore[assignment]
        self._worker_generation += 1
        logger.info("engine_ready")
        pending, self._recovery_reload = self._recovery_reload, None
        if pending is not None:
            self.load_build_async(pending[0], context=pending[1])
        self.engine_ready.emit()

    def _dispatch_to_worker(self, request: EvaluationRequest | AnalysisRequest | BaselineLoadRequest | MarketSearchRequest | GearOptimizationRequest | MarketCaptureEvalRequest | UpgradePathRequest) -> None:
        self._pending_request_id = request.request_id
        kind = str(getattr(request, "kind", "gameplay"))
        if kind == "baseline":
            self._worker.reload_baseline.emit(request)
            return
        if kind == "prewarm":
            self._worker.prewarm.emit(request)
            return
        if kind == "market_capture":
            self._worker.market_capture_eval.emit(request)
            return
        if kind == "upgrade_path":
            self._worker.upgrade_path.emit(request)
            return
        if kind == "build_decomp":
            self._worker.build_decomp.emit(request)
            return
        if kind == "upgrade_search":
            self._worker.upgrade_search.emit(request)
            return
        if kind == "upgrade_recheck":
            self._worker.upgrade_recheck.emit(request)
            return
        if kind == "market":
            self._worker.market_search.emit(request)
            return
        if kind == "gear":
            self._worker.gear_optimization.emit(request)
            return
        if kind != "gameplay":
            self._worker.analyze.emit(request)
            return
        self._heartbeat_state.note_eval_started(request.request_id)
        self._worker.evaluate.emit(request)


    def _sync_pending_request_id(self) -> None:
        pending = self._scheduler.pending
        if pending is None and self._scheduler.active is None:
            self._pending_request_id = None
        elif pending is not None:
            self._pending_request_id = pending.request_id
        elif self._scheduler.active is not None:
            self._pending_request_id = self._scheduler.active.request_id

    def _on_heartbeat(self) -> None:
        self._heartbeat_state.touch_gui()
        stall = self._heartbeat_state.detect_stall()
        self.heartbeat_updated.emit(self._heartbeat_state)
        if stall != StallKind.NONE and stall == StallKind.POB:
            # Clear analyzing overlay if PoB appears wedged but queue drained.
            if self._scheduler.active is None:
                self._pending_request_id = None

    def _attempt_recovery(self, error: Exception) -> None:
        if self._recovery_attempted:
            self.build_info = BuildInfo(
                path=self.build_info.path,
                name=self.build_info.name,
                context=self.build_info.context,
                state=BuildState.ERROR,
                error_message=str(error),
            )
            self.build_changed.emit(self.build_info)
            self.evaluation_error.emit(self._latest_request_id, "Worker unhealthy — reload build from tray.")
            return
        self._recovery_attempted = True
        path, context = self.build_info.path, self.build_info.context
        try:
            self.shutdown_engine()
            if path:
                # PERF-01: the replacement worker boots off the UI thread (about 4 s) and the build is reloaded as
                # soon as it is up. Until then the build is RELOADING with caches invalidated, so an Item Check
                # arriving in the window is held instead of reaching the dead worker.
                self._begin_reload_transaction(path, context, reloading=True)
                self._recovery_reload = (path, context)
            self.start_engine_async()
        except Exception as exc:
            self._recovery_reload = None
            self.build_info = BuildInfo(
                path=self.build_info.path,
                state=BuildState.ERROR,
                error_message=str(exc),
            )
            self.build_changed.emit(self.build_info)

    def shutdown(self) -> None:
        self._shutting_down = True
        self.build_sync.close()
        self.item_dismiss.stop()
        self.price_check_capture.shutdown()
        self.price_check_hotkey.stop()
        for entry_id in list(self._pinned_windows):
            self._close_pinned_window(entry_id)
        self._heartbeat_timer.stop()
        self._thread.quit()
        thread_done = self._thread.wait(5000)
        if self._tracked_loader is not None:
            self._tracked_loader.shutdown()
            self._tracked_loader = None
        self.shutdown_engine()
        if not thread_done:
            # A PoB call was still in flight (a load can take several seconds): stopping the worker process ends it,
            # so give the thread a moment to unwind instead of leaving a running QThread to be destroyed.
            self._thread.wait(3000)

    def diagnostic_report(self) -> str:
        from exilelens.app.diagnostics import render_global_diagnostics

        return render_global_diagnostics(self)
