from __future__ import annotations

import logging
import os
import threading
import time
from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import QObject, QTimer, Signal

from exilelens.app.build_revision import BuildFileRevision
from exilelens.app.build_cache import BuildCache, status_from_entry
from exilelens.app.item_check_lifecycle import ItemCheckLifecycleRegistry
from exilelens.app.heartbeat import HeartbeatState, StallKind
from exilelens.app.settings import AppSettings, BaselineMode
from exilelens._version import __version__, git_commit
from exilelens.branding import APP_NAME
from exilelens.build_source import BuildSource
from exilelens.config import PobConfig, pob_version_mismatch_note, validate_pob_path
from exilelens.engine import Engine
from exilelens.errors import PobBootFailed, error_log_text
from exilelens.items.history import baseline_identity
from exilelens.items.item_check_settings import ItemCheckProSettings
from exilelens.items.potential import UpgradePotentialAnalyzer
from exilelens.items.price import ManualPrice
from exilelens.items.result_cache import EvaluationResultCache
from exilelens.app.build_state import BUILD_LOAD_SUPERSEDED, BaselineState, BuildInfo, BuildState
from exilelens.app.item_dismiss import ItemDismissController
from exilelens.app.price_check_capture import PriceCheckCaptureCoordinator
from exilelens.price_check.panel_edits import apply_panel_edits
from exilelens.app.copied_item_hotkey import CopiedItemHotkeyController
from exilelens.app.price_check_hotkey import PriceCheckHotkeyController
from exilelens.app.refine_price_hotkey import RefinePriceHotkeyController
from exilelens.app.settings import DEFAULT_COPIED_ITEM_HOTKEY, DEFAULT_PRICE_CHECK_HOTKEY
from exilelens.app.modules.registry import FeatureModule, is_enabled
from exilelens.app.progress import OperationProgressHub, OperationStatus
from exilelens.price_check.diagnostic_mode import is_market_only_mode
from exilelens.price_check.models import LeagueContext
from exilelens.tree.calibration_session import CalibrationSession
from exilelens.tree.tracked_loader import TrackedTreeLoader
from exilelens.tree.tracked_source import TrackedTreeSource

# Re-exported: request dataclasses and the worker moved to controller_worker.py; feature areas are collaborator
# objects in the controller_* modules (Build and Item Check stay facade mixins). `from exilelens.app.controller
# import X` keeps working for these.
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
from exilelens.app.controller_lane import PobLane, ProgressTracker, forward, forward_property, pob_head_hint
from exilelens.app.controller_build import BuildMixin
from exilelens.app.controller_items import ItemCheckMixin
from exilelens.app.controller_enrichment import EnrichmentFeature
from exilelens.app.controller_history import HistoryFeature
from exilelens.app.controller_analysis import AnalysisFeature
from exilelens.app.controller_upgrades import UpgradesFeature
from exilelens.app.controller_price import PriceCheckFeature
from exilelens.app.controller_market import MarketFeature

logger = logging.getLogger(__name__)
#: Shown by the tray icon while the worker that ran the old Path of Building is replaced.
POB_UPDATED_MESSAGE = "Path of Building was updated. ExileLens is loading your build with the new version."
from exilelens.tree.view_model import TreeCoachViewModel


def _feature_signal_names(cls: type) -> list[str]:
    """Names of the public Qt signals ``cls`` declares itself, in declaration order."""
    return [name for name, value in vars(cls).items() if isinstance(value, Signal) and not name.startswith("_")]


class EvaluationController(
    BuildMixin,
    ItemCheckMixin,
    QObject,
):
    build_changed = Signal(object)
    #: PERF-01: outcome of a non-blocking build load: (ok, build path, failure reason). Emitted once per
    #: requested load, after the controller state it describes has been applied.
    build_load_finished = Signal(bool, str, str)
    loadouts_changed = Signal(object)
    evaluation_started = Signal(int)
    evaluation_finished = Signal(int, object)
    #: Item Check's Set tabs filled in: (Item Check request id, complete weapon_set_views).
    weapon_set_views_ready = Signal(int, object)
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
    #: The "check copied items automatically" setting (on by default) changed (the app shell owns the clipboard listener).
    passive_clipboard_capture_changed = Signal(bool)
    #: Upgrades "Find and check listings": the run's state dict (see upgrade_listings_state).
    upgrade_listings_changed = Signal(object)
    #: Upgrades "Open on trade site": {"slot", "url", "fallback", "message", "stats_kept", "floors_dropped"}.
    #: Emitted from the network thread; Qt queues it to the page on the UI thread.
    upgrade_search_opened = Signal(object)
    #: R5-B: (parent request id, enriched result) after a market evidence lookup was applied to the CURRENT Item Check result.
    market_evidence_updated = Signal(int, object)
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
        #: The one PoB lane (engine, worker thread, scheduler, request ids) shared by every feature.
        self.lane = PobLane()
        self._started_monotonic = time.monotonic()
        self._engine_booting = False
        self._engine_error = ""
        #: The PoB folder of the boot in progress, and whether a restart asked for another folder meanwhile.
        self._booting_pob_path = ""
        self._boot_again = False
        self._last_build_error = ""
        #: Bytes of the last build that loaded successfully; restored if a reload breaks.
        self._last_good_source: BuildSource | None = None
        self._build_loaded_at: float | None = None
        self._reload_warning = ""
        # TRUST-01B: the soft old-file advisory is shown in Item Check at most once per app session.
        self._old_file_note_surfaced = False
        self._engine_boot_result.connect(self._on_engine_boot_result)
        self._latest_request_id = 0
        self._last_clipboard_sequence: int | None = None
        self._last_clipboard_hash: str = ""
        self._result_cache = EvaluationResultCache()
        worker = self.lane.worker
        worker.finished_eval.connect(self._on_worker_finished)
        worker.finished_weapon_sets.connect(self._on_weapon_sets_finished)
        worker.finished_baseline.connect(self._on_baseline_finished)
        worker.finished_prewarm.connect(self._on_prewarm_finished)
        self.lane.thread.start()
        self._last_result: dict[str, Any] | None = None
        self._last_timing: EvaluationTiming | None = None
        self._item_check_watchdogs: dict[int, QTimer] = {}
        self._item_check_user_timeouts: dict[int, QTimer] = {}
        self._item_check_lifecycle = ItemCheckLifecycleRegistry()
        self._pob_warm = False
        self._retry_request: EvaluationRequest | None = None
        self._baseline_generation = 0
        self._evaluation_fingerprint_components: dict[str, Any] = {}
        self._equipment_fingerprint = ""
        self._presentation_generation = 0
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
        self._heartbeat_timer = QTimer(self)
        self._heartbeat_timer.timeout.connect(self._on_heartbeat)
        self._heartbeat_timer.start(1000)
        #: History, pinned results / windows, compare and loot review.
        self.history = HistoryFeature(
            settings=self.settings,
            items=self,
            baseline_identity=self._baseline_identity,
            update_item_check_settings=self.update_item_check_settings,
            parent=self,
        )
        self._chain_signals(self.history)
        self._offense_coverage_cache: dict[str, dict[str, Any]] = {}
        self._offense_coverage: dict[str, Any] | None = None
        #: The get_build_info payload captured with the current baseline (read by _ensure_offense_coverage).
        self._baseline_build_info: dict[str, Any] | None = None
        self._prices: dict[tuple[str, str], ManualPrice] = {}
        self._market_capture_cancelled = False
        self._baseline_jobs: dict[int, _BaselineLoadJob] = {}
        #: (path, context) to reload once the replacement worker of a crash recovery is up.
        self._recovery_reload: tuple[str, str] | None = None
        #: With ``_recovery_reload``: a build killed the worker, so the replacement loads these last good bytes (and the
        #: reason) instead of the file on disk.
        self._recovery_restore: tuple[BuildSource, str] | None = None
        #: A loadout / item-set switch asked for while a load was still in flight; applied when that load settles.
        self._pending_identity_switch: tuple[str, str] | None = None
        self._build_file_revision: BuildFileRevision | None = None
        self._deferred_evaluation: EvaluationRequest | None = None
        #: The Item Check whose worker restart_engine stopped; its outcome is ignored (see _hold_interrupted_item_check).
        self._interrupted_request_id: int | None = None
        self._auto_reload_status = "UNCHANGED"
        self._reload_status_message = ""
        self._last_copy_anchor_physical: tuple[int, int] | None = None
        self._overlay_placement_diag: dict[str, Any] = {}
        self._request_anchors: dict[int, tuple[int, int]] = {}
        #: (capture id, anchor) of the last started Shift+C capture; capture ids are not request ids.
        self._owned_capture_anchor: tuple[int, tuple[int, int]] | None = None
        self.progress_hub = OperationProgressHub(self)
        self.progress = ProgressTracker(self.progress_hub)
        #: Build Analysis and the tree tools.
        self.analysis = AnalysisFeature(
            settings=self.settings,
            lane=self.lane,
            progress=self.progress,
            tree_view_model=self.tree_view_model,
            calibration_session=self.calibration_session,
            build=self,
            parent=self,
        )
        self._chain_signals(self.analysis)
        worker.finished_analysis.connect(self.analysis.on_analysis_finished)
        worker.analysis_progress.connect(self.analysis.on_analysis_progress)
        #: Market search, gear optimization and the market capture assistant.
        self.market = MarketFeature(
            settings=self.settings,
            lane=self.lane,
            progress=self.progress,
            build=self,
            items=self,
            analysis=self.analysis,
            parent=self,
        )
        self._chain_signals(self.market)
        worker.finished_market.connect(self.market.on_market_finished)
        worker.finished_gear.connect(self.market.on_gear_finished)
        worker.finished_market_capture.connect(self.market.on_market_capture_finished)
        worker.market_progress.connect(self.market.on_market_progress)
        worker.gear_progress.connect(self.market.on_gear_progress)
        self.item_dismiss = ItemDismissController(self)
        self.price_check_hotkey = PriceCheckHotkeyController(
            self,
            hotkey=str(settings.price_check_hotkey or DEFAULT_PRICE_CHECK_HOTKEY),
            release_wait_ms=int(settings.price_check_release_wait_ms or 500),
        )
        # "Check copied item": one key press reads the clipboard once; nothing is sent to the game.
        self.copied_item_hotkey = CopiedItemHotkeyController(
            self,
            hotkey=str(settings.copied_item_hotkey or DEFAULT_COPIED_ITEM_HOTKEY),
            item_check_hotkey=str(settings.price_check_hotkey or DEFAULT_PRICE_CHECK_HOTKEY),
        )
        self.refine_price_hotkey = RefinePriceHotkeyController(
            self,
            hotkey=str(settings.price_check_refine_hotkey or "ctrl+shift+r"),
            price_check_hotkey=str(settings.price_check_hotkey or DEFAULT_PRICE_CHECK_HOTKEY),
        )
        timeout_ms = int(settings.price_check_capture_timeout_ms or 600)
        self.price_check_capture = PriceCheckCaptureCoordinator(self, timeout_ms=timeout_ms)
        from exilelens.price_check.market_policy import register_settings_reader

        register_settings_reader(lambda: self.settings)
        #: Price check, league resolution and the Shift+C capture routing.
        self.price = PriceCheckFeature(
            settings=self.settings,
            lane=self.lane,
            price_check_capture=self.price_check_capture,
            price_check_hotkey=self.price_check_hotkey,
            items=self,
            market=self.market,
            build=self,
            parent=self,
        )
        self._chain_signals(self.price)
        self.price_check_capture.capture_started.connect(self.price.on_capture_started)
        self.price_check_capture.capture_ready.connect(self.price.on_capture_ready)
        self.price_check_capture.capture_failed.connect(self.price.on_capture_failed)
        self.price_check_capture.capture_not_item.connect(self.price.on_capture_not_item)
        #: Optional post-paint enrichment: upgrade path, build decomposition and market evidence.
        self.enrichment = EnrichmentFeature(
            settings=self.settings,
            lane=self.lane,
            progress_hub=self.progress_hub,
            items=self,
            build=self,
            history=self.history,
            market=self.market,
            price=self.price,
            analysis=self.analysis,
            parent=self,
        )
        self._chain_signals(self.enrichment)
        worker.finished_upgrade_path.connect(self.enrichment.on_upgrade_path_finished)
        worker.finished_build_decomp.connect(self.enrichment.on_build_decomp_finished)
        #: Upgrade Finder: upgrade searches, the active search, live listings and the slot checks.
        self.upgrades = UpgradesFeature(
            settings=self.settings,
            lane=self.lane,
            error_context=self.error_context,
            build=self,
            analysis=self.analysis,
            price=self.price,
            parent=self,
        )
        self._chain_signals(self.upgrades)
        self.baseline_state_changed.connect(self.upgrades.on_baseline_changed)
        # D3: the slot check follows a finished build analysis on its own, queued on the worker behind it.
        self.analysis.analysis_finished.connect(self.upgrades.on_analysis_finished)
        worker.finished_upgrade_search.connect(self.upgrades.on_upgrade_search_finished)
        worker.finished_upgrade_recheck.connect(self.upgrades.on_upgrade_recheck_finished)
        from exilelens.app.build_sync import BuildSyncService

        self.build_sync = BuildSyncService(self)

    # --- History (controller_history.HistoryFeature) ---
    pin_last_result = forward("history", HistoryFeature.pin_last_result)
    unpin_entry = forward("history", HistoryFeature.unpin_entry)
    can_pin_more = forward("history", HistoryFeature.can_pin_more)
    pin_from_overlay = forward("history", HistoryFeature.pin_from_overlay)
    compare_entries = forward("history", HistoryFeature.compare_entries)
    refresh_pinned_results = forward("history", HistoryFeature.refresh_pinned_results)
    history_result = forward("history", HistoryFeature.history_result)
    is_entry_pinned = forward("history", HistoryFeature.is_entry_pinned)
    pin_history_entry = forward("history", HistoryFeature.pin_history_entry)
    unpin_history_entry = forward("history", HistoryFeature.unpin_history_entry)
    activate_history_entry = forward("history", HistoryFeature.activate_history_entry)
    build_item_summary = forward("history", HistoryFeature.build_item_summary)
    start_loot_review = forward("history", HistoryFeature.start_loot_review)
    stop_loot_review = forward("history", HistoryFeature.stop_loot_review)
    loot_review_entries = forward("history", HistoryFeature.loot_review_entries)
    loot_review_by_category = forward("history", HistoryFeature.loot_review_by_category)
    history_entries = forward_property("history", "history_entries")

    # --- Market (controller_market.MarketFeature) ---
    last_market_result = forward_property("market", "last_market_result")
    last_gear_result = forward_property("market", "last_gear_result")
    pool_registry = forward_property("market", "pool_registry")
    market_capture_active = forward_property("market", "market_capture_active")
    submit_market_search = forward("market", MarketFeature.submit_market_search)
    cancel_market_search = forward("market", MarketFeature.cancel_market_search)
    submit_gear_optimization = forward("market", MarketFeature.submit_gear_optimization)
    cancel_gear_optimization = forward("market", MarketFeature.cancel_gear_optimization)
    market_assist_runtime_settings = forward("market", MarketFeature.market_assist_runtime_settings)
    market_assist_suppress_popup = forward("market", MarketFeature.market_assist_suppress_popup)
    market_capture_snapshot = forward("market", MarketFeature.market_capture_snapshot)
    start_market_capture_session = forward("market", MarketFeature.start_market_capture_session)
    stop_market_capture_session = forward("market", MarketFeature.stop_market_capture_session)
    try_market_capture_clipboard = forward("market", MarketFeature.try_market_capture_clipboard)
    market_capture_next_search_clipboard = forward("market", MarketFeature.market_capture_next_search_clipboard)
    analyze_market_ideal_target = forward("market", MarketFeature.analyze_market_ideal_target)
    handoff_market_capture_to_gear = forward("market", MarketFeature.handoff_market_capture_to_gear)

    # --- Enrichment (controller_enrichment.EnrichmentFeature) ---
    run_upgrade_potential = forward("enrichment", EnrichmentFeature.run_upgrade_potential)
    market_capability = forward("enrichment", EnrichmentFeature.market_capability)
    set_market_prices_enabled = forward("enrichment", EnrichmentFeature.set_market_prices_enabled)
    market_evidence_diagnostics = forward("enrichment", EnrichmentFeature.market_evidence_diagnostics)

    # --- Price check (controller_price.PriceCheckFeature) ---
    league_catalog = forward_property("price", "league_catalog")
    refresh_league_catalog = forward("price", PriceCheckFeature.refresh_league_catalog)
    resolve_price_check_league = forward("price", PriceCheckFeature.resolve_price_check_league)
    apply_league_selection = forward("price", PriceCheckFeature.apply_league_selection)
    begin_price_check_request = forward("price", PriceCheckFeature.begin_price_check_request)
    active_price_check_id = forward_property("price", "active_price_check_id")
    begin_price_check_capture = forward("price", PriceCheckFeature.begin_price_check_capture)
    notify_app_deactivated = forward("price", PriceCheckFeature.notify_app_deactivated)
    route_price_check_clipboard = forward("price", PriceCheckFeature.route_price_check_clipboard)
    should_suppress_gameplay_for_price_capture = forward(
        "price", PriceCheckFeature.should_suppress_gameplay_for_price_capture
    )
    try_external_clipboard_item_check = forward("price", PriceCheckFeature.try_external_clipboard_item_check)
    check_copied_item = forward("price", PriceCheckFeature.check_copied_item)
    submit_price_check_failure = forward("price", PriceCheckFeature.submit_price_check_failure)
    submit_capture_test_result = forward("price", PriceCheckFeature.submit_capture_test_result)
    submit_market_only_diagnostic = forward("price", PriceCheckFeature.submit_market_only_diagnostic)
    submit_price_check = forward("price", PriceCheckFeature.submit_price_check)
    price_check_session = forward_property("price", "price_check_session")
    submit_panel_refresh = forward("price", PriceCheckFeature.submit_panel_refresh)
    has_last_price_check = forward("price", PriceCheckFeature.has_last_price_check)
    last_price_check_hypothesis = forward("price", PriceCheckFeature.last_price_check_hypothesis)
    last_price_check_presentation = forward("price", PriceCheckFeature.last_price_check_presentation)
    request_refine_last_price_check = forward("price", PriceCheckFeature.request_refine_last_price_check)
    submit_refined_price_check = forward("price", PriceCheckFeature.submit_refined_price_check)

    # --- Analysis and tree tools (controller_analysis.AnalysisFeature) ---
    tree_analysis_generation = forward_property("analysis", "tree_analysis_generation")
    overlay_calibration_generation = forward_property("analysis", "overlay_calibration_generation")
    tracked_tree_generation = forward_property("analysis", "tracked_tree_generation")
    tracked_tree_loading = forward_property("analysis", "tracked_tree_loading")
    tracked_tree_source = forward_property("analysis", "tracked_tree_source")
    tracked_tree_sets = forward_property("analysis", "tracked_tree_sets")
    tracked_snapshot = forward("analysis", AnalysisFeature.tracked_snapshot)
    reload_tracked_tree = forward("analysis", AnalysisFeature.reload_tracked_tree)
    set_tracked_tree_set = forward("analysis", AnalysisFeature.set_tracked_tree_set)
    step_tracked_tree_set = forward("analysis", AnalysisFeature.step_tracked_tree_set)
    bump_calibration_generation = forward("analysis", AnalysisFeature.bump_calibration_generation)
    set_tree_overlay_mode = forward("analysis", AnalysisFeature.set_tree_overlay_mode)
    submit_analyze_build = forward("analysis", AnalysisFeature.submit_analyze_build)
    submit_tree_analysis = forward("analysis", AnalysisFeature.submit_tree_analysis)
    submit_tree_snapshot = forward("analysis", AnalysisFeature.submit_tree_snapshot)
    cancel_tree_analysis = forward("analysis", AnalysisFeature.cancel_tree_analysis)
    last_analysis = forward("analysis", AnalysisFeature.last_analysis)
    search_intent_for_slot = forward("analysis", AnalysisFeature.search_intent_for_slot)

    # --- Upgrades (controller_upgrades.UpgradesFeature) ---
    upgrade_equipment = forward("upgrades", UpgradesFeature.upgrade_equipment)
    upgrade_context = forward("upgrades", UpgradesFeature.upgrade_context)
    upgrade_league_options = forward("upgrades", UpgradesFeature.upgrade_league_options)
    set_upgrade_league = forward("upgrades", UpgradesFeature.set_upgrade_league)
    submit_upgrade_search = forward("upgrades", UpgradesFeature.submit_upgrade_search)
    upgrade_session = forward("upgrades", UpgradesFeature.upgrade_session)
    upgrade_learning_rows = forward("upgrades", UpgradesFeature.upgrade_learning_rows)
    start_upgrade_watch = forward("upgrades", UpgradesFeature.start_upgrade_watch)
    stop_upgrade_watch = forward("upgrades", UpgradesFeature.stop_upgrade_watch)
    upgrade_listings_state = forward("upgrades", UpgradesFeature.upgrade_listings_state)
    open_upgrade_search = forward("upgrades", UpgradesFeature.open_upgrade_search)
    fetch_upgrade_listings = forward("upgrades", UpgradesFeature.fetch_upgrade_listings)
    recheck_upgrade_session = forward("upgrades", UpgradesFeature.recheck_upgrade_session)
    slot_check_state = forward("upgrades", UpgradesFeature.slot_check_state)
    start_slot_check = forward("upgrades", UpgradesFeature.start_slot_check)
    stop_slot_check = forward("upgrades", UpgradesFeature.stop_slot_check)
    reset_slot_check = forward("upgrades", UpgradesFeature.reset_slot_check)

    def set_passive_clipboard_capture(self, enabled: bool) -> None:
        """The "check copied items automatically" setting (on by default). The app shell starts or stops the clipboard listener."""
        from exilelens.app.settings import save_settings

        self.settings.passive_clipboard_capture = bool(enabled)
        save_settings(self.settings)
        logger.info("passive_clipboard_capture enabled=%s", bool(enabled))
        self.passive_clipboard_capture_changed.emit(bool(enabled))

    def _on_price_check_capture_failed(self, request_id: int, message: str) -> None:
        """An owned Shift+C capture failed before Item Check could start (also called by the app shell)."""
        self.price.on_capture_failed(request_id, message)

    def _chain_signals(self, feature: QObject) -> None:
        """Re-emit every signal a feature declares on the facade signal of the same name."""
        for name in _feature_signal_names(type(feature)):
            getattr(feature, name).connect(getattr(self, name))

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

    def cancel_module_work(self, module: FeatureModule) -> None:
        if module is FeatureModule.BUILD_ANALYSIS:
            self.analysis.cancel_build_analysis()
            self.progress.finish("analysis", status=OperationStatus.CANCELLED)
        if module is FeatureModule.TREE_TOOLS:
            self.analysis.cancel_tree_analysis()
            self.progress.finish("tree", status=OperationStatus.CANCELLED)
        if module is FeatureModule.MARKET:
            self.market.cancel_market_search()
            self.progress.finish("market", status=OperationStatus.CANCELLED)
        if module is FeatureModule.MARKET_ASSISTANT:
            self.market.stop_market_capture_session(finalize=False)
            self.progress.finish("market_capture", status=OperationStatus.CANCELLED)
        if module is FeatureModule.GEAR_OPTIMIZER:
            self.market.cancel_gear_optimization()
            self.progress.finish("gear", status=OperationStatus.CANCELLED)
        if module is FeatureModule.LIVE_TREE_OVERLAY:
            self.settings.tree_overlay_enabled = False
            self.tree_overlay_show_requested.emit(False)

    def _configure_worker(self) -> None:
        if not self.lane.engine or not self.build_info.path:
            return
        self.lane.worker.configure(
            self.lane.engine,
            self.build_info.path,
            self.build_info.context,
            baseline_mode=BaselineMode(self.settings.baseline_mode),
            value_profile=self.settings.value_profile,
            loadout=self._active_loadout,
            item_set=self._active_item_set_id,
            pob_path=self.settings.pob_path,
            gear_registry=self.market.pool_registry,
            gear_baseline_fingerprint=self.gear_baseline_fingerprint(),
            item_check_pro=self.settings.item_check_pro,
            upgrade_path_cache=self.enrichment.upgrade_path_cache,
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
        self.history.set_history_limit(pro.clamp_history_size())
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
        return self.lane.engine

    @staticmethod
    def _pob_head_hint() -> str:
        return pob_head_hint()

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

    def passive_tree(self) -> tuple[str, str, str]:
        """(value, status, detail) for the loaded baseline's passive tree; empty strings until PoB reported it."""
        from exilelens.items.pob_tree import describe_passive_tree

        return describe_passive_tree(getattr(self.baseline_state, "metrics", None) or {})

    @property
    def baseline_generation(self) -> int:
        return self._baseline_generation

    @property
    def heartbeat_state(self) -> HeartbeatState:
        return self.lane.heartbeat_state

    @property
    def scheduler_metrics(self):
        return self.lane.scheduler.metrics

    @property
    def presentation_generation(self) -> int:
        return self._presentation_generation

    @property
    def latest_request_id(self) -> int:
        return self._latest_request_id

    @property
    def has_inflight_request(self) -> bool:
        return self.lane.pending_request_id is not None or self.lane.scheduler.active is not None

    @property
    def has_inflight_gameplay_request(self) -> bool:
        active = self.lane.scheduler.active
        pending = self.lane.scheduler.pending
        if getattr(active, "kind", None) == "gameplay":
            return True
        if getattr(pending, "kind", None) == "gameplay":
            return True
        return False

    @property
    def item_presentation_generation(self) -> int:
        return self._presentation_generation

    def invalidate_presentation(self) -> None:
        self._presentation_generation += 1
        self.presentation_invalidated.emit()

    def start_engine(self) -> None:
        config = PobConfig(pob_path=Path(self.settings.pob_path))
        # Subprocess worker avoids Lua/Qt DLL conflicts on Windows when QApplication is active.
        self.lane.engine = Engine(config, use_subprocess=True)
        self.lane.engine.start()
        self.lane.bump_worker_generation()

    def shutdown_engine(self) -> None:
        if self.lane.engine:
            self.lane.engine.shutdown()
            self.lane.engine = None

    @property
    def engine_error(self) -> str:
        return self._engine_error

    def restart_engine(self) -> bool:
        """Apply a changed PoB folder, or replace a worker that hangs, without restarting ExileLens.

        Returns at once: the old worker is killed, whatever it was doing, and released in the background. The build is
        reloaded by the ``engine_ready`` handler once the new worker is up; an Item Check that was running is held until
        then. While a worker is already booting this starts no second one.
        """
        logger.info("engine_restart_requested pob_path=%s", self.settings.pob_path)
        if self._engine_booting:
            self._boot_again = self._booting_pob_path != str(Path(self.settings.pob_path))
            return True
        self._retire_engine()
        path, context = self.build_info.path, self.build_info.context
        if path and self._baseline_jobs:
            # This build was still loading, so the settings may name the one before it. The new worker loads this one.
            try:
                self._persist_build_settings(path, context)
            except OSError as exc:
                logger.warning("settings_save_failed stage=engine_restart reason=%s", error_log_text(exc))
        self._drop_loads_of_retired_engine()
        started = self.start_engine_async()
        if path:
            # Booting is already visible when this publishes the new state.
            self._begin_reload_transaction(path, context, reloading=False)
        return started

    def _retire_engine(self) -> None:
        """Kill the worker, whatever it is doing, and hold the Item Check it was running for the next one."""
        engine, self.lane.engine = self.lane.engine, None
        if engine is not None:
            engine.kill()
        self._release_in_background(engine, self.analysis.detach_tracked_loader())
        self._hold_interrupted_item_check()

    def _drop_loads_of_retired_engine(self) -> None:
        """Their outcome no longer counts, and nobody may wait for it instead of loading again."""
        replaced = list(self._baseline_jobs.values())
        self._baseline_jobs.clear()
        for job in replaced:
            self.build_load_finished.emit(False, job.path, BUILD_LOAD_SUPERSEDED)

    def _restart_engine_for_updated_pob(self, path: str, context: str) -> None:
        """Path of Building was updated while its worker ran: replace the worker and load ``path`` on the new one.

        The caller has already begun the build's reload transaction. The load on the new worker reports the outcome.
        """
        logger.info("engine_restart_pob_updated pob_path=%s", self.settings.pob_path)
        self._retire_engine()
        self._drop_loads_of_retired_engine()
        # The app loads the build named in the settings once the worker is up; it must not be the previous one.
        try:
            self._persist_build_settings(path, context)
        except OSError as exc:
            logger.warning("settings_save_failed stage=pob_updated reason=%s", error_log_text(exc))
        self._recovery_reload = (path, context)
        self.start_engine_async()
        self.state_message.emit(POB_UPDATED_MESSAGE)

    @staticmethod
    def _release_in_background(*owners: Any) -> None:
        """Shut down engines / loaders that nothing uses any more. That can take seconds, so never on the GUI thread."""
        owners = tuple(owner for owner in owners if owner is not None)
        if not owners:
            return

        def _release() -> None:
            for owner in owners:
                try:
                    owner.shutdown()
                except Exception:  # noqa: BLE001 - a dead worker must not keep the next one from being released
                    logger.exception("engine_release_failed")

        threading.Thread(target=_release, name="exilelens-engine-release", daemon=True).start()

    @property
    def engine_booting(self) -> bool:
        return self._engine_booting

    def engine_status(self) -> str:
        if self.lane.engine is not None:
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
        if self.lane.engine is not None:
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
        self._booting_pob_path = str(config.pob_path)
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
        if self._boot_again and not self.lane.shutting_down:
            # The folder was changed while this worker booted: its result, good or bad, is about a folder nobody wants.
            self._boot_again = False
            self._release_in_background(engine)
            self.start_engine_async()
            return
        if error is not None or engine is None:
            detail = getattr(error, "message", None) or str(error or "unknown error")
            self._engine_error = f"Path of Building could not start: {detail}"
            if isinstance(error, PobBootFailed):
                # A newer PoB (e.g. a game-launch release) can change the internals the bridge relies on; say so
                # instead of only pointing at the installation folder. Folder/revision errors keep their own text.
                note = pob_version_mismatch_note(self.settings.pob_path)
                if note:
                    self._engine_error = f"{self._engine_error}\n\n{note}"
            # ``detail`` is for the player's screen; the log can end up in a support package.
            reason = error_log_text(error) if isinstance(error, BaseException) else detail
            logger.error("engine_failed reason=%s", reason)
            if self._recovery_reload is not None:
                pending_path = self._recovery_reload[0]
                self._recovery_reload = None
                self._recovery_restore = None
                # Terminal for the baseline, the held Item Check and every status surface, like a failed load.
                self._fail_baseline(self._engine_error)
                # A Change build waiting on the replacement worker gets its answer too.
                self.build_load_finished.emit(False, pending_path, self._engine_error)
            elif self.build_info.state in {BuildState.LOADING, BuildState.RELOADING}:
                # Restarted, and no worker will come to load the build: end the Item Check that waits for it.
                self._fail_baseline(self._engine_error, recorded=True)
            self.engine_failed.emit(self._engine_error)
            return
        if self.lane.shutting_down:
            engine.shutdown()  # type: ignore[union-attr]
            return
        self.lane.engine = engine  # type: ignore[assignment]
        self.lane.bump_worker_generation()
        logger.info("engine_ready")
        pending, self._recovery_reload = self._recovery_reload, None
        restore, self._recovery_restore = self._recovery_restore, None
        if pending is not None and restore is not None:
            self.load_build_async(pending[0], context=pending[1], source=restore[0], restore_reason=restore[1])
        elif pending is not None:
            self.load_build_async(pending[0], context=pending[1])
        self.engine_ready.emit()

    def _on_heartbeat(self) -> None:
        heartbeat = self.lane.heartbeat_state
        heartbeat.touch_gui()
        stall = heartbeat.detect_stall()
        self.heartbeat_updated.emit(heartbeat)
        if stall != StallKind.NONE and stall == StallKind.POB:
            # Clear analyzing overlay if PoB appears wedged but queue drained.
            if self.lane.scheduler.active is None:
                self.lane.mark_pending(None)

    def _attempt_recovery(self, error: Exception) -> None:
        if self.lane.recovery_attempted:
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
        self.lane.recovery_attempted = True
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
        self.lane.shutting_down = True
        self.build_sync.close()
        self.item_dismiss.stop()
        self.price_check_capture.shutdown()
        self.price_check_hotkey.stop()
        self.copied_item_hotkey.stop()
        self.history.close_all_pinned_windows()
        self._heartbeat_timer.stop()
        # Before the worker is stopped: that can wait for a call in flight, and the player may end the process meanwhile.
        if not self.history.flush():
            logger.warning("item_history_not_saved_on_exit")
        self.lane.thread.quit()
        thread_done = self.lane.thread.wait(5000)
        if not thread_done and self.lane.engine is not None:
            # PB-05: a PoB call is still running (it may run up to its full timeout). Stop the worker now instead of
            # letting the engine's shutdown queue behind that call.
            logger.warning("shutdown_pob_call_in_flight: stopping the worker")
            try:
                self.lane.engine.kill()
            except Exception:  # noqa: BLE001 - the engine's own shutdown below still stops it
                logger.exception("shutdown_worker_kill_failed")
        self.analysis.shutdown_tracked_loader()
        self.shutdown_engine()
        if not thread_done:
            # A PoB call was still in flight (a load can take several seconds): stopping the worker process ends it,
            # so give the thread a moment to unwind instead of leaving a running QThread to be destroyed.
            self.lane.thread.wait(3000)

    def diagnostic_report(self) -> str:
        from exilelens.app.diagnostics import render_global_diagnostics

        return render_global_diagnostics(self)
