from __future__ import annotations

import copy
import logging
import os
import threading
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import QObject, QPoint, QThread, QTimer, Signal

from exilelens.app.baseline_capture import BaselineCapture, CaptureInputs, capture_baseline
from exilelens.app.build_freshness import OLD_FILE, assess_build_freshness
from exilelens.app.build_revision import BuildFileRevision, read_build_revision
from exilelens.app.build_cache import (
    ActiveBuildStatus,
    BuildCache,
    BuildCacheEntry,
    BuildCacheKey,
    revision_dict,
    status_from_entry,
)
from exilelens.app.item_check_lifecycle import (
    ITEM_CHECK_USER_TIMEOUT_MS,
    ITEM_CHECK_WATCHDOG_MS,
    ItemCheckLifecycleRegistry,
    ItemCheckPhase,
)
from exilelens.app.heartbeat import HeartbeatState, StallKind
from exilelens.app.runtime_trace import trace
from exilelens.app.scheduler import BoundedEvaluationScheduler
from exilelens.app.settings import AppSettings, BaselineMode, save_settings
from exilelens._version import __version__, git_commit
from exilelens.branding import APP_NAME
from exilelens.build_source import BuildSource, read_build_source
from exilelens.build_sources import LocalPobBuildSource
from exilelens.config import PobConfig, pob_version_mismatch_note, validate_pob_path
from exilelens.engine import Engine
from exilelens.errors import EngineError, ItemUnsupported, NotPoe2Item, PobBootFailed, UnsupportedGameLanguage, WorkerUnhealthy
from exilelens.items.cache import ItemPipelineCache
from exilelens.items.evaluation import classify_localization_failure, evaluate_item
from exilelens.items.language_detect import UNSUPPORTED_LANGUAGE_TITLE
from exilelens.items.unknown_base import UNKNOWN_BASE_TITLE, is_unknown_base_error, unknown_base_message
from exilelens.items.history import baseline_identity
from exilelens.items.compare import STALE_BUILD_CHANGED, PinCompareState, build_compare_summary
from exilelens.items.item_check_settings import ItemCheckProSettings
from exilelens.items.loot_review import LootReviewSession
from exilelens.items.persistent_history import PersistentItemHistory
from exilelens.items.potential import UpgradePotentialAnalyzer
from exilelens.items.primary_metric import resolve_primary_metric
from exilelens.items.build_intel.decomposition import DecompositionYielded, run_bounded_decomposition
from exilelens.items.build_intel.engine import attach_decomposition
from exilelens.items.build_intel.item_semantics import parse_item_semantics
from exilelens.items.build_intel.relevance import rank_groups_for_decomposition
from exilelens.items.build_intel.models import BuildMod
from exilelens.items.price import ManualPrice, ManualPriceError, parse_manual_price
from exilelens.items.evaluation_identity import EvaluationContextIdentity, EvaluationIdentity, identity_from_state
from exilelens.items.raw_input import ItemInputSource, RawItemInput
from exilelens.items.recognition import recognize_input
from exilelens.items.result_cache import EvaluationResultCache, evaluation_cache_key
from exilelens.items.upgrade_path import attach_upgrade_path_presentation
from exilelens.upgrade.service import UpgradeSearchCache, jewel_slot_rows, measure_context, measure_slot, upgrade_slot_rows
from exilelens.upgrade.session import GROUP_UPGRADES, UpgradeSessionManager
from exilelens.upgrade.slot_map import SlotCheckRun, primary_fields, slot_opportunity
from exilelens.items.value_layer import rescore_evaluation
from exilelens.app.build_state import BaselineState, BuildInfo, BuildState
from exilelens.app.item_dismiss import ItemDismissController
from exilelens.app.external_clipboard_capture import (
    ExternalClipboardCandidate,
    ExternalClipboardDecision,
    ExternalClipboardRouter,
)
from exilelens.app.price_check_capture import PriceCheckCaptureCoordinator
from exilelens.app.price_check_session import PriceCheckSession
from exilelens.price_check.panel_edits import apply_panel_edits
from exilelens.app.price_check_hotkey import PriceCheckHotkeyController
from exilelens.app.refine_price_hotkey import RefinePriceHotkeyController
from exilelens.app.settings import DEFAULT_PRICE_CHECK_HOTKEY
from exilelens.app.modules.registry import FeatureModule, is_enabled
from exilelens.app.progress import OperationProgressHub, OperationStatus
from exilelens.platform.windows.clipboard_identity import is_duplicate_clipboard_event
from exilelens.platform.windows.cursor import get_cursor_pos_physical
from exilelens.analysis.actionable import diff_actionable
from exilelens.analysis.cache import ProbeCache
from exilelens.analysis.identity import AnalysisBaseline
from exilelens.items.build_context import build_item_context, intelligence_status, snapshot_intelligence
from exilelens.analysis.pipeline import AnalysisYielded, analyze_build, analyze_slot, rescore_analysis
from exilelens.market.engine import run_market_search
from exilelens.market.eval_cache import MarketEvalCache
from exilelens.market.models import MarketSearchRequest as DomainMarketSearchRequest
from exilelens.market.models import SearchDepth
from exilelens.gear.engine import run_gear_optimization
from exilelens.gear.cache import GearPlanEvalCache
from exilelens.gear.models import GearOptimizationRequest as DomainGearOptimizationRequest, GearSearchPreset, PlanConstraint
from exilelens.gear.registry import CandidatePoolRegistry
from exilelens.market_assist.evaluator import evaluate_capture_observation
from exilelens.market_assist.finalization import finalize_session_to_pool, pool_to_handoff_payload
from exilelens.market_assist.guidance import AdaptiveMarketGuidance
from exilelens.market_assist.ideal_target import IdealTargetAnalyzer
from exilelens.market_assist.session_store import MarketCaptureSessionStore
from exilelens.market_assist.settings import MarketAssistantRuntimeSettings
from exilelens.market.models import ListingPrice
from exilelens.platform.windows.foreground_info import evaluate_poe_foreground_match
from exilelens.price_check.capture_diagnostics import CapturePhase, log_capture_phase
from exilelens.price_check.cache import PriceCheckCache
from exilelens.price_check.diagnostic_mode import (
    is_market_only_mode,
    load_market_fixture_text,
)
from exilelens.price_check.factory import build_default_price_check_providers, build_market_only_price_check_providers
from exilelens.price_check.build_league import read_build_league
from exilelens.price_check.league_catalog import LeagueCatalog
from exilelens.price_check.league_resolver import (
    MODE_AUTO,
    MODE_PINNED,
    LeagueResolution,
    describe_resolution,
    resolve_market_league,
)
from exilelens.price_check.models import CompiledPriceCheckRequest, LeagueContext, PriceCheckRequest as DomainPriceCheckRequest
from exilelens.price_check.presentation import (
    build_capture_test_presentation,
    build_market_only_presentation,
    build_price_check_acquisition_failure,
    build_price_check_league_required,
    build_price_check_queued,
)
from exilelens.price_check.service import PriceCheckService
from exilelens.baseline import ResolvedBaseline, canonical_item_set_id, resolve_item_set
from exilelens.tree.calibration_session import CalibrationSession
from exilelens.tree.tracked_loader import TrackedTreeLoader
from exilelens.tree.tracked_source import TrackedTreeSource

logger = logging.getLogger(__name__)
from exilelens.tree.view_model import TreeCoachViewModel


@dataclass
class EvaluationRequest:
    request_id: int
    raw_text: str
    content_hash: str
    clipboard_received_ms: float
    copy_timestamp: float
    cursor_position: QPoint | None = None
    copy_anchor_screen_px: tuple[int, int] | None = None
    baseline_generation: int = 0
    presentation_generation: int = 0
    clipboard_sequence: int | None = None
    kind: str = "gameplay"
    context_identity: str = ""
    candidate_fingerprint: str = ""
    #: PERF-01: inputs for the minion / ailment offense-coverage audit, which runs on the PoB lane (in the worker)
    #: instead of on the UI thread. ``None`` when no audit is needed or its result is already known.
    coverage_inputs: dict[str, Any] | None = None


@dataclass
class BaselineLoadRequest:
    """PERF-01: one PoB-lane job that (re)loads or re-asserts a build and captures its baseline off the UI thread.

    The UI thread only begins the transaction (state -> LOADING/RELOADING, caches invalidated, generation bumped)
    and, when the job finishes, applies the capture behind a generation check.
    """

    request_id: int
    baseline_generation: int
    path: str
    context: str
    engine: Any
    inputs: CaptureInputs
    #: Engine-bound steps that run before the capture, on the PoB lane. Must not touch controller state. It
    #: receives the engine and a dict it fills as it goes, so partial results survive an exception.
    prepare: Callable[[Any, dict[str, Any]], None] | None = None
    rollback: Callable[[Any, dict[str, Any], Exception], None] | None = None
    kind: str = "baseline"
    priority: int = 0


@dataclass
class PrewarmRequest:
    """PERF-01: low-priority lane job that pays a loaded build's one-time native report pass while idle."""

    request_id: int
    engine: Any
    context: str
    baseline_generation: int = 0
    kind: str = "prewarm"
    priority: int = 0


@dataclass
class _BaselineLoadJob:
    """UI-thread bookkeeping for one in-flight :class:`BaselineLoadRequest`."""

    path: str
    context: str
    generation: int
    started: float
    reloading: bool
    #: ``str(error)`` (the loadout / item-set switches) instead of the engine error's own message (build loads).
    plain_error_text: bool = False
    #: (path, context) to load instead when this load fails and leaves no ready build (``change_build``).
    fallback: tuple[str, str] | None = None
    #: UI-thread hook run with the prepare step's extras just before the capture is applied.
    after_prepare: Callable[[dict[str, Any]], None] | None = None


@dataclass
class _BuildLoadPlan:
    source: BuildSource
    same_build: bool
    reloading: bool
    started: float


@dataclass
class MarketSearchRequest:
    request_id: int
    slot: str
    profile: str = "BALANCED"
    budget_amount: float | None = None
    budget_currency: str | None = None
    depth: str = "BALANCED"
    source: str = "fixture"
    fixture_corpus: str | None = None
    import_path: str | None = None
    search_intent: dict[str, Any] | None = None
    baseline_generation: int = 0
    kind: str = "market"
    priority: int = 0


@dataclass
class GearOptimizationRequest:
    request_id: int
    budget_amount: float
    budget_currency: str
    profile: str = "BALANCED"
    search_preset: str = "BALANCED"
    enabled_slots: tuple[str, ...] = ()
    max_purchases: int | None = None
    min_dps_floor: float | None = None
    min_max_hit_floor: float | None = None
    baseline_generation: int = 0
    kind: str = "gear"
    priority: int = 0


@dataclass
class MarketCaptureEvalRequest:
    request_id: int
    observation_id: str
    item_raw: str
    product_slot: str
    pob_slot: str
    price_amount: float | None = None
    price_currency: str | None = None
    baseline_generation: int = 0
    kind: str = "market_capture"
    priority: int = 0


@dataclass
class UpgradePathRequest:
    request_id: int
    parent_request_id: int
    content_hash: str
    item_raw: str
    slot: str
    result_snapshot: dict[str, Any]
    baseline_generation: int = 0
    presentation_generation: int = 0
    profile: str = "BALANCED"
    style: str = "BALANCED"
    deep: bool = False
    kind: str = "upgrade_path"
    priority: int = 22



def _spawn_market_thread(job: Callable[[], None]) -> None:
    """Run a market lookup on its own daemon thread (never the PoB worker queue). Tests replace this hook to control completion."""
    import threading

    threading.Thread(target=job, name="market-evidence", daemon=True).start()

@dataclass
class BuildDecompRequest:
    request_id: int
    parent_request_id: int
    content_hash: str
    item_raw: str
    slot: str
    result_snapshot: dict[str, Any]
    baseline_generation: int = 0
    presentation_generation: int = 0
    profile: str = "BALANCED"
    kind: str = "build_decomp"
    priority: int = 20


@dataclass
class UpgradeSearchRequest:
    """UF-01: PoB's trade query generator for one slot. Explicit (the Search button); never runs on Item Check."""

    request_id: int
    slot: str
    mode: str
    weapon_set: int = 1
    baseline_generation: int = 0
    pob_version: str = ""
    #: "page" (the Search button), "slots" (the slot map) or "jewels" ("Check jewels").
    purpose: str = "page"
    kind: str = "upgrade_search"
    priority: int = 35


@dataclass
class UpgradeRecheckRequest:
    """UF-02 "Check again": Item Check for one stored copied item, without the overlay. Text stays in memory only."""

    request_id: int
    content_hash: str
    text: str = field(default="", repr=False)
    baseline_generation: int = 0
    kind: str = "upgrade_recheck"
    priority: int = 34


@dataclass
class AnalysisRequest:
    request_id: int
    baseline_generation: int = 0
    profile: str = "BALANCED"
    slot: str | None = None
    kind: str = "analysis"
    task: str = "build"
    max_points: int = 3
    scope: str = "frontier"
    node_ids: list[int] | None = None
    priority: int = 0
    # Optional extra defence probes for filters; standard Analyze Build remains unchanged.
    defence_probes: bool = False


@dataclass
class EvaluationTiming:
    request_id: int
    clipboard_received_ms: float = 0.0
    evaluation_started_ms: float = 0.0
    evaluation_finished_ms: float = 0.0
    ui_updated_ms: float = 0.0
    pipeline_timings: dict[str, Any] = field(default_factory=dict)


class _EvaluationWorker(QObject):
    evaluate = Signal(object)
    analyze = Signal(object)
    market_search = Signal(object)
    gear_optimization = Signal(object)
    market_capture_eval = Signal(object)
    reload_baseline = Signal(object)
    prewarm = Signal(object)
    finished_prewarm = Signal(int, object, object)
    upgrade_path = Signal(object)
    build_decomp = Signal(object)
    upgrade_search = Signal(object)
    upgrade_recheck = Signal(object)
    finished_eval = Signal(int, object, object)  # request_id, (result, timing)|None, error|None
    finished_analysis = Signal(int, object, object)
    finished_market = Signal(int, object, object)
    finished_gear = Signal(int, object, object)
    finished_market_capture = Signal(int, object, object)
    finished_baseline = Signal(int, object, object)
    finished_upgrade_path = Signal(int, object, object)
    finished_build_decomp = Signal(int, object, object)
    finished_upgrade_search = Signal(int, object, object)
    finished_upgrade_recheck = Signal(int, object, object)
    analysis_progress = Signal(object)
    market_progress = Signal(object)
    gear_progress = Signal(object)

    def __init__(self) -> None:
        super().__init__()
        self._engine: Engine | None = None
        self._build_path = ""
        self._context = "MAP"
        self._baseline_mode = BaselineMode.POB_BUILD_GEAR
        self._value_profile = "BALANCED"
        self._cache = ItemPipelineCache()
        self._probe_cache = ProbeCache()
        self._market_cache = MarketEvalCache()
        self._gear_cache = GearPlanEvalCache()
        self._gear_registry = CandidatePoolRegistry()
        self._gear_baseline_fingerprint = ""
        self._tree_cache = None
        self._yield_analysis = False
        self._loadout = ""
        self._item_set = ""
        self._pob_path = ""
        self._item_check_pro: dict[str, Any] = {}
        self._upgrade_path_cache: dict[str, dict[str, Any]] = {}
        self._offense_coverage_cache: dict[str, dict[str, Any]] = {}
        self._offense_coverage: dict[str, Any] | None = None
        self._potential_analyzer: UpgradePotentialAnalyzer | None = None
        #: UF-01: measured slots of the current build state (keyed by build fingerprint, slot, mode ...).
        self._upgrade_search_cache = UpgradeSearchCache()
        #: PERF-01: asked by background Build Intelligence work between PoB probes. True when a
        #: higher-priority request (a new Item Check, a build load) is waiting for the single PoB lane.
        #: Set by the controller to read the scheduler's own flag, so there is no second flag to race.
        self.yield_probe: Callable[[], bool] | None = None
        self.evaluate.connect(self.run_evaluation)
        self.analyze.connect(self.run_analysis)
        self.market_search.connect(self.run_market_search)
        self.gear_optimization.connect(self.run_gear_optimization)
        self.market_capture_eval.connect(self.run_market_capture_eval)
        self.reload_baseline.connect(self.run_baseline_load)
        self.prewarm.connect(self.run_prewarm)
        self.upgrade_path.connect(self.run_upgrade_path)
        self.build_decomp.connect(self.run_build_decomp)
        self.upgrade_search.connect(self.run_upgrade_search)
        self.upgrade_recheck.connect(self.run_upgrade_recheck)

    def request_yield(self) -> None:
        self._yield_analysis = True

    def configure(
        self,
        engine: Engine,
        build_path: str,
        context: str,
        *,
        baseline_mode: BaselineMode = BaselineMode.POB_BUILD_GEAR,
        value_profile: str = "BALANCED",
        loadout: str = "",
        item_set: str = "",
        pob_path: str = "",
        gear_registry: CandidatePoolRegistry | None = None,
        gear_baseline_fingerprint: str = "",
        item_check_pro: dict[str, Any] | None = None,
        upgrade_path_cache: dict[str, dict[str, Any]] | None = None,
        offense_coverage: dict[str, Any] | None = None,
        offense_coverage_cache: dict[str, dict[str, Any]] | None = None,
    ) -> None:
        self._engine = engine
        self._build_path = build_path
        self._context = context
        self._baseline_mode = baseline_mode
        self._value_profile = value_profile
        self._loadout = loadout
        self._item_set = item_set
        self._pob_path = pob_path
        self._gear_registry = gear_registry or CandidatePoolRegistry()
        self._gear_baseline_fingerprint = gear_baseline_fingerprint
        self._item_check_pro = dict(item_check_pro or {})
        self._upgrade_path_cache = upgrade_path_cache if upgrade_path_cache is not None else {}
        self._offense_coverage = dict(offense_coverage) if offense_coverage else None
        self._offense_coverage_cache = offense_coverage_cache if offense_coverage_cache is not None else {}
        self._potential_analyzer = None

    def invalidate_baseline_caches(self) -> None:
        self._cache.invalidate()
        self._upgrade_search_cache.clear()
        self._probe_cache.invalidate()
        self._market_cache.invalidate()
        if self._tree_cache is not None:
            self._tree_cache.invalidate()

    def _audit_offense_coverage(self, inputs: dict[str, Any]) -> dict[str, Any]:
        """The minion / ailment offense-coverage audit (PoB probes), on the PoB lane. Same calls, same cache, same
        result as the controller used to make on the UI thread before the first paint."""
        from exilelens.items.offense_coverage import OffenseCoverageAuditor

        auditor = OffenseCoverageAuditor(self._engine, cache=self._offense_coverage_cache)
        cached = auditor.get_cached(
            fingerprint=inputs["fingerprint"], context=inputs["context"], primary_field=inputs["primary_field"]
        )
        if cached is not None:
            return cached.to_dict()
        coverage = auditor.ensure(
            build_info=inputs["build_info"],
            baseline_metrics=inputs["baseline_metrics"],
            fingerprint=inputs["fingerprint"],
            context=inputs["context"],
            generation=inputs["generation"],
        )
        return coverage.to_dict()

    def run_prewarm(self, request: PrewarmRequest) -> None:
        from exilelens.items.prewarm import prewarm_native_report

        try:
            warmed = prewarm_native_report(request.engine, context=request.context)
        except Exception as exc:  # noqa: BLE001 - a prewarm is only an optimisation; Item Check repeats it if needed
            self.finished_prewarm.emit(request.request_id, None, exc)
            return
        self.finished_prewarm.emit(request.request_id, warmed, None)

    def run_baseline_load(self, request: BaselineLoadRequest) -> None:
        """Run the engine half of a build load on the PoB lane and hand a plain capture to the UI thread."""
        extras: dict[str, Any] = {}
        meta = {
            "request_id": request.request_id,
            "baseline_generation": request.baseline_generation,
            "kind": "baseline",
        }
        try:
            self.invalidate_baseline_caches()
            if request.prepare is not None:
                request.prepare(request.engine, extras)
            capture = capture_baseline(request.engine, request.inputs)
        except Exception as exc:  # noqa: BLE001 - every job reports exactly once
            try:
                if request.rollback is None:
                    raise exc
                request.rollback(request.engine, extras, exc)
                capture = capture_baseline(request.engine, request.inputs)
            except Exception as restore_error:
                self.finished_baseline.emit(request.request_id, {"extras": extras, "request_meta": meta}, restore_error)
                return
        self.finished_baseline.emit(
            request.request_id, {"capture": capture, "extras": extras, "request_meta": meta}, None
        )

    def run_evaluation(self, request: EvaluationRequest) -> None:
        started = time.perf_counter() * 1000
        payload: tuple[dict[str, Any], EvaluationTiming] | None = None
        terminal_error: Exception | None = None
        try:
            assert self._engine is not None
            coverage = self._offense_coverage
            audited: dict[str, Any] | None = None
            if coverage is None and request.coverage_inputs is not None:
                audited = self._audit_offense_coverage(request.coverage_inputs)
                coverage = audited
            result = evaluate_item(
                request.raw_text,
                self._engine,
                build_path=self._build_path,
                context=self._context,
                source=ItemInputSource.CLIPBOARD,
                cache=self._cache,
                debug=False,
                value_profile=self._value_profile,
                loadout=self._loadout,
                item_set=self._item_set,
                item_check_pro=self._item_check_pro,
                offense_coverage=coverage,
                # PERF-02: this is the delivery path the restore is moved off. Safe here
                # and only here, because _finalize_deferred_restore below runs before
                # this slot returns, and this thread processes one request at a time --
                # so the next evaluation cannot start on an unverified state. The worker
                # enforces the same invariant independently.
                defer_restore=True,
            )
            finished = time.perf_counter() * 1000
            timing = EvaluationTiming(
                request_id=request.request_id,
                clipboard_received_ms=request.clipboard_received_ms,
                evaluation_started_ms=started,
                evaluation_finished_ms=finished,
                pipeline_timings=result.get("timings", {}),
            )
            result["request_meta"] = {
                "request_id": request.request_id,
                "content_hash": request.content_hash,
                "copy_timestamp": request.copy_timestamp,
                "cursor_position": (
                    {"x": request.cursor_position.x(), "y": request.cursor_position.y()}
                    if request.cursor_position is not None
                    else None
                ),
                "copy_anchor_screen_px": (
                    {"x": request.copy_anchor_screen_px[0], "y": request.copy_anchor_screen_px[1]}
                    if request.copy_anchor_screen_px is not None
                    else None
                ),
                "baseline_generation": request.baseline_generation,
                "baseline_mode": self._baseline_mode.value,
                "presentation_generation": request.presentation_generation,
                "context": self._context,
                "value_profile": self._value_profile,
                "clipboard_sequence": request.clipboard_sequence,
                "cache_hit": False,
                "evaluation_context_identity": request.context_identity,
                "candidate_fingerprint": request.candidate_fingerprint,
                "worker_source_revision": str(result.get("source_revision") or ""),
                "worker_source_generation": int(result.get("source_generation") or 0),
                # Which exact build bytes produced this result (More Info / diagnostics).
                "build_sha": source.short_sha if isinstance(source := getattr(self._engine, "loaded_source", None), BuildSource) else "",
            }
            if audited is not None:
                result["request_meta"]["offense_coverage_audit"] = audited
            payload = (result, timing)
        except NotPoe2Item as exc:
            terminal_error = exc
        except Exception as exc:
            terminal_error = exc

        try:
            # Restoration is part of the transaction's terminal outcome.  Do not emit
            # success first: a failed restore invalidates the engine state and must be
            # reported as the single request error instead of reaching UI/cache as a
            # normal evaluation result.
            self._finalize_deferred_restore()
        except Exception as exc:  # noqa: BLE001 - preserve the typed engine failure
            logger.exception("deferred PoB restore failed; suppressing evaluation result")
            payload = None
            terminal_error = exc

        self.finished_eval.emit(request.request_id, payload, terminal_error)

    def _finalize_deferred_restore(self) -> None:
        """Complete the restore + verification parked by a deferred evaluation.

        Runs before the terminal worker signal, still on this thread and still inside the
        slot that handled the request, so the next queued evaluation cannot begin until it
        returns. Engine.finalize_transaction invalidates the loaded build on failure; the
        exception is allowed to propagate so a successful result is never emitted for an
        incompletely restored transaction.
        """
        engine = self._engine
        if engine is None or not hasattr(engine, "finalize_transaction"):
            return
        engine.finalize_transaction()

    def run_analysis(self, request: AnalysisRequest) -> None:
        self._yield_analysis = False
        try:
            assert self._engine is not None

            def should_yield() -> bool:
                return self._yield_analysis

            def on_progress(payload: dict[str, Any]) -> None:
                self.analysis_progress.emit(payload)

            kwargs = {
                "build_path": self._build_path,
                "context": self._context,
                "profile": request.profile or self._value_profile,
                "generation": request.baseline_generation,
                "loadout": self._loadout,
                "item_set": self._item_set,
                "pob_path": self._pob_path,
                "cache": self._probe_cache,
                "should_yield": should_yield,
                "on_progress": on_progress,
            }
            if getattr(request, "task", "build") in {"tree", "tree_snapshot"}:
                from exilelens.tree.cache import TreeEvalCache
                from exilelens.tree.pipeline import analyze_tree

                if self._tree_cache is None:
                    self._tree_cache = TreeEvalCache()
                result = analyze_tree(
                    self._engine,
                    build_path=self._build_path,
                    context=self._context,
                    profile=request.profile or self._value_profile,
                    generation=request.baseline_generation,
                    loadout=self._loadout,
                    item_set=self._item_set,
                    max_points=getattr(request, "max_points", 3),
                    scope="snapshot" if request.task == "tree_snapshot" else getattr(request, "scope", "frontier"),
                    visible_node_ids=getattr(request, "node_ids", None),
                    cache=self._tree_cache,
                    should_yield=should_yield,
                    on_progress=on_progress,
                )
            elif request.slot:
                result = analyze_slot(self._engine, slot=request.slot, **kwargs)
            else:
                if request.defence_probes:
                    from exilelens.filters.probe_policy import FilterProbeCatalog
                    kwargs["catalog"] = FilterProbeCatalog()
                result = analyze_build(self._engine, **kwargs)
            result["request_meta"] = {
                "request_id": request.request_id,
                "baseline_generation": request.baseline_generation,
                "kind": "analysis",
            }
            self.finished_analysis.emit(request.request_id, result, None)
        except AnalysisYielded:
            self.finished_analysis.emit(
                request.request_id,
                {
                    "status": "yielded",
                    "request_meta": {
                        "request_id": request.request_id,
                        "baseline_generation": request.baseline_generation,
                    },
                },
                None,
            )
        except Exception as exc:
            self.finished_analysis.emit(request.request_id, None, exc)

    def run_market_search(self, request: MarketSearchRequest) -> None:
        self._yield_analysis = False
        try:
            assert self._engine is not None

            def should_yield() -> bool:
                return self._yield_analysis

            def on_progress(payload: dict[str, Any]) -> None:
                self.market_progress.emit(payload)

            revision = read_build_revision(self._build_path)
            domain = DomainMarketSearchRequest(
                slot=request.slot,
                profile=request.profile or self._value_profile,
                budget_amount=request.budget_amount,
                budget_currency=request.budget_currency,
                depth=SearchDepth(str(request.depth).upper()),
                source=request.source,
                fixture_corpus=request.fixture_corpus,
                import_path=request.import_path,
                search_intent=request.search_intent,
                baseline_generation=request.baseline_generation,
                build_revision=(
                    {
                        "path": revision.path,
                        "mtime_ns": revision.mtime_ns,
                        "size": revision.size,
                    }
                    if revision
                    else None
                ),
            )
            result = run_market_search(
                self._engine,
                domain,
                build_path=self._build_path,
                context=self._context,
                loadout=self._loadout,
                item_set=self._item_set,
                generation=request.baseline_generation,
                pob_path=self._pob_path,
                cache=self._market_cache,
                should_yield=should_yield,
                on_progress=on_progress,
            )
            payload = result.to_dict()
            payload["request_meta"] = {
                "request_id": request.request_id,
                "baseline_generation": request.baseline_generation,
                "kind": "market",
            }
            self.finished_market.emit(request.request_id, payload, None)
        except AnalysisYielded:
            self.finished_market.emit(
                request.request_id,
                {
                    "status": "yielded",
                    "request_meta": {
                        "request_id": request.request_id,
                        "baseline_generation": request.baseline_generation,
                    },
                },
                None,
            )
        except Exception as exc:
            self.finished_market.emit(request.request_id, None, exc)

    def run_gear_optimization(self, request: GearOptimizationRequest) -> None:
        self._yield_analysis = False
        try:
            assert self._engine is not None

            def should_yield() -> bool:
                return self._yield_analysis

            def on_progress(payload: dict[str, Any]) -> None:
                self.gear_progress.emit(payload)

            revision = read_build_revision(self._build_path)
            pools = self._gear_registry.ready_pools(
                baseline_fingerprint=self._gear_baseline_fingerprint,
                baseline_generation=request.baseline_generation,
                profile=request.profile or self._value_profile,
                enabled_slots=request.enabled_slots,
            )
            domain = DomainGearOptimizationRequest(
                baseline_fingerprint=self._gear_baseline_fingerprint,
                baseline_generation=request.baseline_generation,
                pools=pools,
                budget_amount=float(request.budget_amount),
                budget_currency=request.budget_currency,
                profile=request.profile or self._value_profile,
                context=self._context,
                constraints=(
                    PlanConstraint.MAIN_SKILL_MUST_REMAIN_VALID,
                    PlanConstraint.KEEP_ELEMENTAL_RES_CAPS,
                    PlanConstraint.EHP_NOT_BELOW_CURRENT,
                    PlanConstraint.RESOURCE_STATE_NOT_WORSE,
                    PlanConstraint.MAX_PURCHASES,
                ),
                search_preset=GearSearchPreset(str(request.search_preset).upper()),
                enabled_slots=request.enabled_slots,
                max_purchases=request.max_purchases,
                min_dps_floor=request.min_dps_floor,
                min_max_hit_floor=request.min_max_hit_floor,
                build_revision=(
                    {
                        "path": revision.path,
                        "mtime_ns": revision.mtime_ns,
                        "size": revision.size,
                    }
                    if revision
                    else None
                ),
            )
            result = run_gear_optimization(
                self._engine,
                domain,
                build_path=self._build_path,
                context=self._context,
                loadout=self._loadout,
                item_set=self._item_set,
                registry=self._gear_registry,
                cache=self._gear_cache,
                should_yield=should_yield,
                on_progress=on_progress,
            )
            payload = result.to_dict()
            payload["request_meta"] = {
                "request_id": request.request_id,
                "baseline_generation": request.baseline_generation,
                "kind": "gear",
            }
            self.finished_gear.emit(request.request_id, payload, None)
        except Exception as exc:
            self.finished_gear.emit(request.request_id, None, exc)

    def run_market_capture_eval(self, request: MarketCaptureEvalRequest) -> None:
        try:
            assert self._engine is not None
            price = None
            if request.price_amount is not None and request.price_currency:
                price = ListingPrice(amount=float(request.price_amount), currency=str(request.price_currency))
            fingerprint = self._gear_baseline_fingerprint or str(self._engine.get_metrics().get("fingerprint_hash") or "")
            evaluation = evaluate_capture_observation(
                self._engine,
                item_raw=request.item_raw,
                product_slot=request.product_slot,
                pob_slot=request.pob_slot,
                build_path=self._build_path,
                context=self._context,
                profile=self._value_profile,
                price=price,
                fingerprint=fingerprint,
                cache=self._market_cache,
                budget_currency=request.price_currency,
            )
            payload = {
                "observation_id": request.observation_id,
                "evaluation": evaluation,
                "request_meta": {
                    "request_id": request.request_id,
                    "baseline_generation": request.baseline_generation,
                    "kind": "market_capture",
                },
            }
            self.finished_market_capture.emit(request.request_id, payload, None)
        except Exception as exc:
            self.finished_market_capture.emit(request.request_id, None, exc)

    def run_upgrade_path(self, request: UpgradePathRequest) -> None:
        try:
            assert self._engine is not None
            if self._potential_analyzer is None:
                self._potential_analyzer = UpgradePotentialAnalyzer(self._engine, cache=self._upgrade_path_cache)
            analyzer = self._potential_analyzer
            result = dict(request.result_snapshot)
            payload = analyzer.analyze(
                slot=request.slot,
                item_raw=request.item_raw,
                result=result,
                profile=request.profile or self._value_profile,
                style=request.style,
                deep=request.deep,
            ).to_dict()
            self.finished_upgrade_path.emit(
                request.request_id,
                {
                    "parent_request_id": request.parent_request_id,
                    "content_hash": request.content_hash,
                    "upgrade_potential": payload,
                    "presentation_generation": request.presentation_generation,
                    "baseline_generation": request.baseline_generation,
                    "request_meta": {
                        "request_id": request.request_id,
                        "parent_request_id": request.parent_request_id,
                        "kind": "upgrade_path",
                    },
                },
                None,
            )
        except Exception as exc:
            self.finished_upgrade_path.emit(request.request_id, None, exc)

    def run_build_decomp(self, request: BuildDecompRequest) -> None:
        try:
            assert self._engine is not None
            snapshot = dict(request.result_snapshot)
            intel = (snapshot.get("recommendation") or {}).get("build_comparison") or snapshot.get("build_comparison") or {}
            semantic_payload = intel.get("semantic") or {}
            metadata = snapshot.get("metadata") or {}
            if hasattr(metadata, "__dict__") and not isinstance(metadata, dict):
                metadata = dict(metadata.__dict__)
            semantic = parse_item_semantics(
                request.item_raw,
                metadata=metadata,
                product_slot=str((snapshot.get("recommendation") or {}).get("product_slot") or ""),
            )
            mods: list[BuildMod] = []
            for item in intel.get("mods") or []:
                if isinstance(item, BuildMod):
                    mods.append(item)
                    continue
                if isinstance(item, dict):
                    allowed = {key: item[key] for key in item if key in BuildMod.__dataclass_fields__}
                    mods.append(BuildMod(**allowed))
            groups = rank_groups_for_decomposition(mods)
            if not groups:
                groups = list((semantic_payload.get("groups") or semantic.groups or {}).keys())[:5]

            def should_yield() -> bool:
                probe = self.yield_probe
                return bool(probe is not None and probe())

            primary = snapshot.get("primary_metric") or {}
            recommendation = snapshot.get("recommendation") or {}
            payload = run_bounded_decomposition(
                self._engine,
                slot=request.slot,
                item_raw=request.item_raw,
                semantic=semantic,
                groups=groups,
                whole_comparison=recommendation,
                context=self._context,
                profile=request.profile or self._value_profile,
                primary_field=primary.get("pob_field") or "CombinedDPS",
                primary_confidence=primary.get("confidence") or "high",
                offense_coverage=snapshot.get("offense_coverage"),
                cache=self._upgrade_path_cache,
                should_yield=should_yield,
            )
            self.finished_build_decomp.emit(
                request.request_id,
                {
                    "parent_request_id": request.parent_request_id,
                    "content_hash": request.content_hash,
                    "decomposition": payload,
                    "presentation_generation": request.presentation_generation,
                    "baseline_generation": request.baseline_generation,
                    "request_meta": {
                        "request_id": request.request_id,
                        "parent_request_id": request.parent_request_id,
                        "kind": "build_decomp",
                    },
                },
                None,
            )
        except DecompositionYielded:
            # PERF-01: a newer Item Check or a build load is waiting for the PoB lane. The result of this
            # decomposition would be discarded (the presentation/baseline generation moved on), so it is
            # abandoned between probes instead of holding the lane. No payload, no cache entry, no error.
            self.finished_build_decomp.emit(request.request_id, None, None)
        except Exception as exc:
            self.finished_build_decomp.emit(request.request_id, None, exc)


    def run_upgrade_search(self, request: UpgradeSearchRequest) -> None:
        """UF-01: measure one slot with PoB's trade query generator. Composition happens on the UI thread."""
        import copy

        try:
            assert self._engine is not None
            if self._build_path and hasattr(self._engine, "ensure_build_ready"):
                self._engine.ensure_build_ready(self._build_path, context=self._context)
                from exilelens.baseline import apply_engine_identity

                apply_engine_identity(self._engine, loadout=self._loadout, item_set=self._item_set)
            primary, build_blob = measure_context(self._engine)
            fingerprint = str(primary.pop("fingerprint_hash", "") or "")
            generator, from_cache = measure_slot(
                self._engine,
                slot=request.slot,
                mode=request.mode,
                primary=primary,
                cache=self._upgrade_search_cache,
                fingerprint=fingerprint,
                pob_version=request.pob_version,
                weapon_set=request.weapon_set,
            )
            # UF-05: which damage type PoB measures with the item equipped and with the slot empty ("depends on it").
            slot_facts = primary_fields(build_blob, generator)
            self.finished_upgrade_search.emit(
                request.request_id,
                {
                    "slot": request.slot,
                    "mode": request.mode,
                    "generator": copy.deepcopy(generator),
                    "primary": primary,
                    "fingerprint_hash": fingerprint,
                    "from_cache": from_cache,
                    "slot_facts": slot_facts,
                    "purpose": request.purpose,
                    "request_meta": {
                        "request_id": request.request_id,
                        "baseline_generation": request.baseline_generation,
                        "kind": "upgrade_search",
                        "purpose": request.purpose,
                    },
                },
                None,
            )
        except Exception as exc:
            self.finished_upgrade_search.emit(
                request.request_id,
                {"slot": request.slot, "mode": request.mode, "purpose": request.purpose,
                 "request_meta": {"request_id": request.request_id, "purpose": request.purpose}},
                exc,
            )

    def run_upgrade_recheck(self, request: UpgradeRecheckRequest) -> None:
        """UF-02 "Check again": the ordinary Item Check on a stored copied item (restores the build inline)."""
        try:
            assert self._engine is not None
            result = evaluate_item(
                request.text,
                self._engine,
                build_path=self._build_path,
                context=self._context,
                source=ItemInputSource.CLIPBOARD,
                cache=self._cache,
                debug=False,
                value_profile=self._value_profile,
                loadout=self._loadout,
                item_set=self._item_set,
                item_check_pro=self._item_check_pro,
                offense_coverage=self._offense_coverage,
            )
            self.finished_upgrade_recheck.emit(
                request.request_id,
                {"content_hash": request.content_hash, "result": result,
                 "baseline_generation": request.baseline_generation},
                None,
            )
        except Exception as exc:
            self.finished_upgrade_recheck.emit(request.request_id, {"content_hash": request.content_hash}, exc)


class EvaluationController(QObject):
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

    def tracked_snapshot(self):
        if self.tracked_tree_source is not None:
            return self.tracked_tree_source.passive_tree_snapshot
        return self.tree_view_model.snapshot

    def _ensure_tracked_loader(self) -> TrackedTreeLoader:
        if self._tracked_loader is None:
            config = PobConfig(pob_path=Path(self.settings.pob_path))
            self._tracked_loader = TrackedTreeLoader(config)
        return self._tracked_loader

    def _on_analysis_progress(self, payload: object) -> None:
        if isinstance(payload, dict):
            kind = str(payload.get("kind") or "analysis")
            title = "Tree Analysis" if kind.startswith("tree") else "Analyze Build"
            progress_kind = "tree" if kind.startswith("tree") else "analysis"
            self._emit_progress(progress_kind, payload, module=progress_kind.upper(), title=title)
        self.analysis_progress.emit(payload)

    def _on_market_progress(self, payload: object) -> None:
        if isinstance(payload, dict):
            self._emit_progress("market", payload, module="MARKET", title="Market Search")
        self.market_progress.emit(payload)

    def _on_gear_progress(self, payload: object) -> None:
        if isinstance(payload, dict):
            self._emit_progress("gear", payload, module="GEAR_OPTIMIZER", title="Gear Optimization")
        self.gear_progress.emit(payload)

    def reload_tracked_tree(
        self,
        *,
        build_path: str | None = None,
        tree_set_id: str | None = None,
        refresh_sets_only: bool = False,
    ) -> None:
        if not is_enabled(FeatureModule.TREE_TOOLS):
            return
        path = (build_path or self.settings.tracked_build_path or self.build_info.path or "").strip()
        if not path:
            self._tracked_tree_error = "Select a tracked build first."
            self.tracked_tree_error.emit(self._tracked_tree_error)
            return
        self._tracked_tree_loading = True
        self._tracked_tree_error = ""
        try:
            loader = self._ensure_tracked_loader()
            context = self.build_info.context or self.settings.context
            sets = loader.list_tree_sets(path, context=context)
            self.tracked_tree_sets = sets
            self.tracked_tree_sets_changed.emit({"tree_sets": sets, "build_path": path})
            if refresh_sets_only:
                self._tracked_tree_loading = False
                return
            wanted = (tree_set_id or self.settings.tracked_tree_set_id or "").strip()
            if not wanted:
                for entry in sets:
                    if entry.get("active"):
                        wanted = str(entry.get("id") or entry.get("index") or "")
                        break
                if not wanted and sets:
                    wanted = str(sets[0].get("id") or sets[0].get("index") or "1")
            self._tracked_tree_generation += 1
            source = loader.load_tracked_source(
                build_path=path,
                tree_set_id=wanted,
                context=context,
                generation=self._tracked_tree_generation,
            )
            self.tracked_tree_source = source
            self.settings.tracked_build_path = path
            self.settings.tracked_tree_set_id = source.tree_set_id
            from exilelens.app.settings import save_settings

            save_settings(self.settings)
            self.tree_view_model.set_tracking_snapshot(source.passive_tree_snapshot)
            self.calibration_session.mark_layout(source.passive_tree_snapshot)
            self.tracked_tree_changed.emit(source.to_dict())
            self.tree_overlay_invalidated.emit()
        except Exception as exc:
            self._tracked_tree_error = str(exc)
            self.tracked_tree_error.emit(self._tracked_tree_error)
        finally:
            self._tracked_tree_loading = False

    def set_tracked_tree_set(self, tree_set_id: str) -> None:
        self.settings.tracked_tree_set_id = str(tree_set_id or "")
        from exilelens.app.settings import save_settings

        save_settings(self.settings)
        self.reload_tracked_tree(tree_set_id=str(tree_set_id))

    def step_tracked_tree_set(self, delta: int) -> None:
        sets = self.tracked_tree_sets
        if not sets:
            return
        current = str(self.settings.tracked_tree_set_id or "")
        ids = [str(entry.get("id") or entry.get("index") or "") for entry in sets]
        if current not in ids:
            idx = 0
        else:
            idx = ids.index(current)
        idx = (idx + int(delta)) % len(ids)
        self.set_tracked_tree_set(ids[idx])

    def bump_calibration_generation(self) -> None:
        self._overlay_calibration_generation += 1

    def set_tree_overlay_mode(self, mode: str) -> None:
        self.settings.tree_overlay_mode = str(mode)
        self.tree_overlay_mode_requested.emit(str(mode))
        self.tree_overlay_invalidated.emit()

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

    def invalidate_presentation(self) -> None:
        self._presentation_generation += 1
        self.presentation_invalidated.emit()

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
            loaded_revision = getattr(self._engine, "loaded_revision", None)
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
        entry.pob_head = self._pob_head_hint()
        entry.loaded_at = time.time()
        entry.last_refresh_attempt_at = entry.loaded_at
        entry.last_refresh_error = None
        self._build_cache.upsert(entry)
        self._active_build_status = status_from_entry(entry, engine_state=BuildState.READY.value)
        self._publish_active_build_status()

    def _begin_reload_transaction(self, path: str, context: str, *, reloading: bool) -> None:
        self._accept_tree = False
        dropped = self._scheduler.discard_queued_analysis()
        self._analysis_resume = None
        self._analysis_cancelled = True
        self._worker.request_yield()
        # PERF-01: drop queued upgrade-path work for the build that is being replaced and flag the controller-side
        # analyzer (its result is dropped by generation anyway). A job already running on the worker uses the
        # worker's own analyzer and finishes within its probe budget: a known remaining wait, see docs/PERF-01.md.
        self._cancel_upgrade_path_work()
        self._pending_identity_switch = None
        self._baseline_generation += 1
        self._tree_analysis_generation += 1
        self._history.mark_historical()
        self._pin_compare.mark_stale()
        self._refresh_pinned_overlay_stale(STALE_BUILD_CHANGED)
        self._loot_review.stop()
        self._last_analysis = None
        self._build_intelligence = None
        self._last_result = None
        self.tree_view_model.reset_for_baseline()
        self.analysis_stale.emit()
        self.tree_overlay_invalidated.emit()
        self.invalidate_presentation()
        self._equipment_fingerprint = ""
        self._last_clipboard_sequence = None
        self._last_clipboard_hash = ""
        self._result_cache.invalidate()
        self._worker.invalidate_baseline_caches()
        self._offense_coverage = None
        self._baseline_build_info = None
        self._offense_coverage_cache.clear()
        self._upgrade_path_cache.clear()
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

    def _wait_for_pob_idle(self, timeout_ms: int = 180_000) -> None:
        from PySide6.QtWidgets import QApplication

        app = QApplication.instance()
        if app is None:
            return
        deadline = time.perf_counter() + (timeout_ms / 1000.0)
        while self._scheduler.active is not None and time.perf_counter() < deadline:
            kind = str(getattr(self._scheduler.active, "kind", ""))
            if kind not in {"gameplay", "baseline"}:
                self._worker.request_yield()
            app.processEvents()
            time.sleep(0.01)

    def _fail_baseline(self, message: str) -> None:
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
        self._tree_analysis_generation += 1
        self._equipment_fingerprint = ""
        self._last_clipboard_sequence = None
        self._last_clipboard_hash = ""
        self._history.mark_historical()
        self._pin_compare.mark_stale()
        self._loot_review.stop()
        self._result_cache.invalidate()
        self._worker.invalidate_baseline_caches()
        self._offense_coverage = None
        self._offense_coverage_cache.clear()
        self._upgrade_path_cache.clear()
        self._build_intelligence = None
        if self._last_analysis is not None:
            self._last_analysis = None
            self.analysis_stale.emit()
        self._analysis_resume = None
        self.tree_view_model.reset_for_baseline()
        self.tree_overlay_invalidated.emit()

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
        return intelligence_status(self._build_intelligence, self._analysis_baseline(fingerprint))

    def _item_check_build_context(self, result: dict[str, Any]) -> dict:
        """Build-aware explanation context for one Item Check result. Reads the cache only: no PoB, no analysis."""
        try:
            baseline = (result.get("recommendation") or {}).get("baseline") or {}
            status = self.build_intelligence_status(str(baseline.get("fingerprint_hash") or ""))
            return build_item_context(result, self._build_intelligence, status=status)
        except Exception:  # noqa: BLE001 - explanation context must never break Item Check
            logger.exception("item_check build context failed")
            return {}

    @property
    def build_loaded_at(self) -> float | None:
        return self._build_loaded_at

    @property
    def last_good_source(self) -> BuildSource | None:
        return self._last_good_source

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

    @property
    def build_load_pending(self) -> bool:
        """A non-blocking build load is queued, running, or waiting for a replacement worker to boot."""
        return bool(self._baseline_jobs) or self._recovery_reload is not None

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

    def _refresh_loadout_catalog(self) -> None:
        if not self._engine:
            return
        try:
            loadout_info = self._engine.list_loadouts()
            item_set_info = self._engine.list_item_sets()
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
        if not self._engine:
            return
        selected = self.settings.selected_loadout.strip()
        if selected:
            names = {entry.get("name") for entry in self._loadouts}
            if selected in names:
                self._engine.set_active_loadout(selected)
                self._active_loadout = selected
        if not self.settings.item_set_follow_loadout:
            item_set_id = self.settings.selected_item_set_id.strip()
            if item_set_id:
                known = {canonical_item_set_id(entry.get("id")) for entry in self._item_sets}
                canonical = canonical_item_set_id(item_set_id)
                if canonical in known:
                    self._engine.set_active_item_set(canonical)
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
        assert self._engine is not None
        capture = capture_baseline(self._engine, self._capture_inputs(path, context))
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
        self._recovery_attempted = False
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
            source = getattr(self._engine, "loaded_source", None) if self._engine is not None else None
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
        if self._engine is None:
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
            and getattr(self._engine, "loaded_source", None) is not None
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
            self._fail_baseline(exc.message)
            return None, exc.message
        if (skip_unchanged and same_build and self.build_info.is_ready and context == self.build_info.context
                and self._last_good_source.sha256 == source.sha256):
            if hasattr(self._engine, "acknowledge_unchanged_source"):
                self._engine.acknowledge_unchanged_source(source)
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
            result = self._engine.load_build(resolved, context=context, source=plan.source)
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
    ) -> None:
        """PERF-01: ``load_build`` without blocking the UI thread.

        The UI thread begins the transaction (state, generation, cache invalidation -- visible at once) and hands
        the PoB round trips to the PoB lane as a ``baseline`` job. When the job finishes, its capture is applied
        only if no newer load/loadout/item-set transaction has started since (the baseline generation is the
        guard); otherwise it is dropped and never shown. ``build_load_finished`` reports the outcome.
        """
        context = context or self.settings.context
        resolved = str(Path(path).resolve())
        if self._engine is None and self._recovery_reload is not None:
            # The replacement worker of a crash recovery is still booting: the newest request is what gets loaded
            # when it is up (its outcome is reported by that load), instead of failing "PoB engine is not started".
            self._recovery_reload = (resolved, context)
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
        engine = self._engine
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
    ) -> None:
        """Queue one ``baseline`` job on the PoB lane (the transaction was already begun by the caller)."""
        engine = self._engine
        assert engine is not None
        self._request_id += 1
        request_id = self._request_id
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
        self._scheduler.submit(request)
        live = {request_id}
        active = self._scheduler.active
        if active is not None:
            live.add(getattr(active, "request_id", None))
        live.update(getattr(queued, "request_id", None) for queued in self._scheduler.queued)
        for stale_id in [job_id for job_id in self._baseline_jobs if job_id not in live]:
            self._baseline_jobs.pop(stale_id, None)     # a queued load replaced by this one never runs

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
        if source is None or self._engine is None:
            return False
        try:
            self._engine.load_build(path, context=context, source=source)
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
        if self._engine and self.build_info.state in {BuildState.LOADING, BuildState.RELOADING}:
            self._pending_identity_switch = ("loadout", name)   # applied when the load in flight settles
            return
        if not self._engine or not self.build_info.is_ready:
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
        if self._engine and self.build_info.state in {BuildState.LOADING, BuildState.RELOADING}:
            if not (follow_loadout if follow_loadout is not None else self.settings.item_set_follow_loadout):
                self._pending_identity_switch = ("item_set", item_set_id)
            return
        if not self._engine or not self.build_info.is_ready:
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
        loaded_revision = getattr(self._engine, "loaded_revision", None) if self._engine else None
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
            worker_generation=self._worker_generation,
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
        self._heartbeat_state.note_clipboard()
        if self.build_info.state in {BuildState.NO_BUILD, BuildState.FAILED}:
            self._request_id += 1
            request_id = self._request_id
            self._latest_request_id = request_id
            message = "No build loaded — choose a PoB build file on the Build page."
            self.state_message.emit(message)
            self._begin_eval_feedback(request_id)
            self._emit_item_check_error(request_id, message)
            return request_id

        # Upstream clipboard hashes identify capture events. Evaluation reuse must use
        # the semantic item fingerprint derived from the text itself.
        raw = RawItemInput.from_text(text, source=ItemInputSource.CLIPBOARD)
        recognition = recognize_input(raw)
        if not recognition.recognized:
            self._scheduler.metrics.dropped_non_item += 1
            self._request_id += 1
            request_id = self._request_id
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
                )
                return request_id
            self._emit_item_check_error(request_id, f"Unsupported item — {reason}")
            return request_id

        if is_duplicate_clipboard_event(self._last_clipboard_sequence, clipboard_sequence):
            return None
        if clipboard_sequence is not None:
            self._last_clipboard_sequence = clipboard_sequence
        self._last_clipboard_hash = raw.content_hash

        anchor = copy_anchor_screen_px or get_cursor_pos_physical()
        if anchor is not None and not (anchor[0] == 0 and anchor[1] == 0):
            self._last_copy_anchor_physical = anchor

        self._request_id += 1
        request_id = self._request_id
        self._latest_request_id = request_id
        item_class = ""
        for line in text.replace("\r\n", "\n").split("\n"):
            if line.startswith("Item Class:"):
                item_class = line.split(":", 1)[1].strip()
                break
        self._item_check_lifecycle.begin(request_id, content_hash=raw.content_hash, item_class=item_class)
        self._item_check_lifecycle.advance(request_id, ItemCheckPhase.RECOGNIZED, item_class=item_class)
        self._cancel_upgrade_path_work()
        self._cancel_market_evidence_work()
        self._presentation_generation += 1
        presentation_generation = self._presentation_generation
        received_ms = time.perf_counter() * 1000
        logical_cursor = cursor_position
        if logical_cursor is None and anchor is not None:
            from exilelens.platform.windows.poe_window import physical_to_logical

            lx, ly = physical_to_logical(float(anchor[0]), float(anchor[1]))
            logical_cursor = QPoint(int(round(lx)), int(round(ly)))
        if self._upgrade_state()["sessions"].active is not None:
            texts = self._upgrade_state()["texts"]
            texts[request_id] = text
            while len(texts) > 16:
                texts.pop(next(iter(texts)))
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
            self._request_anchors[request_id] = anchor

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
                if self._scheduler.active is not None:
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
        if not self._engine or not self.build_info.is_ready:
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
                raw_info = self._engine.get_build_info() if hasattr(self._engine, "get_build_info") else {}
                if isinstance(raw_info, dict):
                    build_info = raw_info
            except Exception:
                build_info = {}
        baseline_metrics = dict(self.baseline_state.metrics or {})
        if not baseline_metrics:
            try:
                payload = self._engine.get_metrics(context=context)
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
            auditor = OffenseCoverageAuditor(self._engine, cache=self._offense_coverage_cache)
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

        self._pending_request_id = request_id
        self._heartbeat_state.note_pending(request_id)
        self._begin_eval_feedback(request_id)

        self._scheduler.submit(request)
        active_kind = str(getattr(self._scheduler.active, "kind", "gameplay"))
        if active_kind not in {"gameplay", "baseline"}:
            self._worker.request_yield()
        return request_id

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

    def _tree_request_kind(self, *, task: str, scope: str, node_ids: list[int] | None) -> str:
        if node_ids and scope not in {"visible", "frontier"}:
            return "tree_node"
        if scope == "visible":
            return "tree_visible"
        if scope in {"radius3", "radius5"}:
            return "tree_nearby"
        if task == "tree_snapshot":
            return "tree_visible"
        return "tree_frontier"

    def submit_analyze_build(self, *, slot: str | None = None, defence_probes: bool = False) -> int | None:
        if not self._require_module(FeatureModule.BUILD_ANALYSIS, message="Build Analysis is disabled in current module preset."):
            return None
        if not self.build_info.is_ready:
            self.state_message.emit("No build loaded — select a build from the tray menu.")
            return None
        self._request_id += 1
        request_id = self._request_id
        request = AnalysisRequest(
            request_id=request_id,
            baseline_generation=self._baseline_generation,
            profile=self.settings.value_profile,
            slot=slot,
            defence_probes=defence_probes,
        )
        self._analysis_resume = request
        self._analysis_cancelled = False
        self.analysis_started.emit(request_id)
        if slot is None:
            self.build_analysis_started.emit(request_id)
        self._track_progress("analysis", module="BUILD_ANALYSIS", title="Analyze Build", request_id=request_id)
        self._scheduler.submit(request)
        return request_id

    def submit_tree_analysis(
        self,
        *,
        max_points: int = 3,
        scope: str = "frontier",
        node_ids: list[int] | None = None,
        task: str = "tree",
    ) -> int | None:
        if not self._require_module(FeatureModule.TREE_TOOLS, message="Tree Tools are disabled in current module preset."):
            return None
        if not self.build_info.is_ready:
            self.state_message.emit("No build loaded — select a build from the tray menu.")
            return None
        self._request_id += 1
        request_id = self._request_id
        self._analysis_cancelled = False
        kind = self._tree_request_kind(task=task, scope=scope, node_ids=node_ids)
        request = AnalysisRequest(
            request_id=request_id,
            baseline_generation=self._baseline_generation,
            profile=self.settings.value_profile,
            kind=kind,
            task=task,
            max_points=max_points,
            scope=scope,
            node_ids=node_ids,
        )
        if task != "tree_snapshot":
            if node_ids:
                self.tree_view_model.mark_pending(node_ids)
            elif self.tree_view_model._frontier_valid:
                self.tree_view_model.mark_pending(self.tree_view_model._frontier_valid)
        self._analysis_resume = request
        self.analysis_started.emit(request_id)
        title = "Tree Snapshot" if task == "tree_snapshot" else "Tree Analysis"
        self._track_progress("tree", module="TREE_TOOLS", title=title, request_id=request_id)
        self._scheduler.submit(request)
        return request_id

    def submit_tree_snapshot(self) -> int | None:
        return self.submit_tree_analysis(scope="snapshot", task="tree_snapshot")

    def cancel_tree_analysis(self) -> None:
        self._analysis_cancelled = True
        self._analysis_resume = None
        self._worker.request_yield()

    def _on_analysis_finished(self, request_id: int, payload: object, error: Exception | None) -> None:
        active = self._scheduler.active
        if active is not None and getattr(active, "request_id", None) == request_id:
            self._scheduler.complete(active)
        else:
            self._scheduler.complete_by_id(request_id)

        if error is not None:
            self.analysis_error.emit(str(error))
            self._finish_progress("analysis", status=OperationStatus.FAILED, detail=str(error))
            self._finish_progress("tree", status=OperationStatus.FAILED, detail=str(error))
            return
        if not isinstance(payload, dict):
            return
        if payload.get("status") == "yielded":
            if self._analysis_cancelled:
                self._analysis_cancelled = False
                self._analysis_resume = None
                self.analysis_error.emit("Tree analysis cancelled")
                self._finish_progress("tree", status=OperationStatus.CANCELLED)
                self._finish_progress("analysis", status=OperationStatus.CANCELLED)
            return
        meta = payload.get("request_meta") or {}
        if meta.get("baseline_generation", self._baseline_generation) != self._baseline_generation:
            self.analysis_stale.emit()
            return
        tree_set = payload.get("tree_set") or {}
        if isinstance(tree_set, dict) and tree_set:
            index = tree_set.get("index")
            self._active_tree_set_id = "" if index is None else str(index)
            self._active_tree_set_name = str(tree_set.get("title") or tree_set.get("name") or "")
        baseline = payload.get("baseline") or {}
        if not self._active_tree_set_name and baseline.get("tree_set"):
            self._active_tree_set_name = str(baseline.get("tree_set"))
        self._last_analysis = payload
        self._analysis_generation = self._baseline_generation
        self._analysis_resume = None
        if payload.get("actionable"):
            # R1.5 What Changed: compare with the previous successful analysis of the same build (session-local).
            payload["actionable"]["changes"] = diff_actionable(self._previous_actionable, payload["actionable"])
            self._previous_actionable = payload["actionable"]
        intelligence = snapshot_intelligence(payload)
        if intelligence is not None:
            # Only a full Analyze Build carries priorities; tree and single-slot analyses leave the cached one alone.
            self._build_intelligence = intelligence
        if payload.get("kind") in {"tree", "tree_snapshot"} or payload.get("nodes") or payload.get("graph"):
            graph = dict(payload.get("graph") or payload)
            if payload.get("baseline") and not graph.get("baseline"):
                graph["baseline"] = payload["baseline"]
            self.tree_view_model.ingest_graph_payload(graph)
            if payload.get("kind") == "tree":
                self.tree_view_model.ingest_analysis(payload, scope=payload.get("scope"))
            self._tree_analysis_generation = self.tree_view_model.tree_analysis_generation
        kind = str(payload.get("kind") or meta.get("kind") or "")
        if kind.startswith("tree") or payload.get("nodes"):
            self._finish_progress("tree", status=OperationStatus.COMPLETE)
        else:
            self._finish_progress("analysis", status=OperationStatus.COMPLETE)
        self.analysis_finished.emit(payload)

    def _schedule_prewarm(self) -> None:
        """Queue the idle-time native report pass for the build that was just loaded (see items/prewarm.py)."""
        engine = self._engine
        if engine is None or not hasattr(engine, "_call") or self._shutting_down:
            return
        if not is_enabled(FeatureModule.ITEM_CHECK):
            return
        self._request_id += 1
        self._scheduler.submit(
            PrewarmRequest(
                request_id=self._request_id,
                engine=engine,
                context=self.build_info.context or self.settings.context,
                baseline_generation=self._baseline_generation,
            )
        )

    def _on_prewarm_finished(self, request_id: int, payload: object, error: Exception | None) -> None:
        self._scheduler.complete_by_id(request_id)
        self._sync_pending_request_id()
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
            active = self._scheduler.active
            if active is not None and getattr(active, "request_id", None) == request_id:
                self._scheduler.complete(active)
            else:
                self._scheduler.complete_by_id(request_id)
            self._sync_pending_request_id()

    def _settle_baseline_job(
        self, job: _BaselineLoadJob, request_id: int, payload: object, error: Exception | None
    ) -> None:
        if self._shutting_down:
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
            return
        data = payload if isinstance(payload, dict) else {}
        extras = data.get("extras") or {}
        capture = data.get("capture")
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
        restored = bool(extras.get("restored"))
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

    def last_analysis(self) -> dict[str, Any] | None:
        return self._last_analysis

    # --- UF-01 Upgrades ---------------------------------------------------------------------

    def _upgrade_state(self) -> dict[str, Any]:
        state = self.__dict__.get("_upgrade_runtime")
        if state is None:
            state = {
                "sessions": UpgradeSessionManager(),
                "texts": {},  # request_id -> copied text, only while a search is active; memory only
                "rechecks": {},  # request_id -> content_hash
                "listings": {},  # request_id -> (run id, listing text); memory only
                "listing_run": {},  # the last "Find and check listings" run
                "slots": SlotCheckRun("slots"),
                "jewels": SlotCheckRun("jewels"),
            }
            self.__dict__["_upgrade_runtime"] = state
            self.baseline_state_changed.connect(self._on_upgrade_baseline_changed)
            self._upgrade_listings_fetched.connect(self._on_upgrade_listings_fetched)
        return state

    def upgrade_equipment(self) -> Any:
        """The equipment captured with the current baseline (slot rows, never re-read from PoB on the UI thread)."""
        return (self.baseline_state.equipped_items or {}).get("raw") or {}

    def upgrade_context(self) -> dict[str, Any]:
        """What the Upgrades page needs to compose a search on the UI thread: build identity, priorities, league."""
        priorities = None
        analysis = self._last_analysis
        if analysis and self._analysis_generation == self._baseline_generation and analysis.get("build_priorities"):
            priorities = analysis.get("build_priorities")
        league = ""
        league_source = ""
        try:
            resolution = self.resolve_price_check_league(allow_network=False)
            context = getattr(resolution, "context", None)
            if getattr(resolution, "resolved", False) and context is not None:
                league = str(getattr(context, "league", "") or "")
                league_source = str(getattr(resolution, "source", "") or "")
        except Exception:  # noqa: BLE001 - the league only names the search; never block it
            league = ""
        return {
            "build": {
                "build_name": self.baseline_state.build_name or self.build_info.name,
                "fingerprint_hash": self.baseline_state.fingerprint,
                "context": self.baseline_state.context,
            },
            "priorities": priorities,
            "analysis_current": priorities is not None,
            # No silent "Standard": an unresolved league stays empty and the page asks the player to choose one.
            "league": league,
            "league_source": league_source,
            **self.upgrade_league_options(),
            "baseline_generation": self._baseline_generation,
        }

    def upgrade_league_options(self) -> dict[str, Any]:
        """The trade-league picker on the Upgrades page: Auto-detect (``""``) plus the currently known leagues.

        The list is the cached league catalog plus the permanent leagues; while market prices are unavailable it is
        never refreshed from the network, so a pinned league that is no longer listed is still offered as is.
        """
        try:
            choices = list(self.league_catalog.selectable_leagues())
        except Exception:  # noqa: BLE001 - the picker degrades to Auto-detect only
            choices = []
        pinned = str(self.settings.market_league_mode or "").upper() == MODE_PINNED
        return {"league_choice": str(self.settings.market_league or "").strip() if pinned else "", "league_choices": choices}

    def set_upgrade_league(self, league: str) -> None:
        """Save the Upgrades page league choice: a league name pins it, ``""`` returns to Auto-detect."""
        cleaned = str(league or "").strip()
        if cleaned:
            self.apply_league_selection(cleaned, pinned=True)
            return
        self.settings.market_league_mode = MODE_AUTO
        self.league_catalog.write_to_settings(self.settings)
        save_settings(self.settings)
        self.market_league_changed.emit(str(self.settings.market_league or ""), self.settings.market_league_mode)

    def submit_upgrade_search(self, slot: str, mode: str, *, weapon_set: int = 1) -> int | None:
        """Queue one Upgrades search on the PoB lane, below Item Check and Analyze Build. Returns the request id."""
        if not self._require_module(FeatureModule.BUILD_ANALYSIS, message="Upgrades is disabled in current module preset."):
            return None
        if not self.build_info.is_ready or self._engine is None:
            self.upgrade_search_failed.emit({"slot": slot, "mode": mode, "code": "NO_BUILD_LOADED", "reason": "",
                                             "message": "No build loaded."})
            return None
        self._request_id += 1
        request = UpgradeSearchRequest(
            request_id=self._request_id,
            slot=slot,
            mode=mode,
            weapon_set=weapon_set,
            baseline_generation=self._baseline_generation,
            pob_version=self._pob_head_hint(),
        )
        self.upgrade_search_started.emit(request.request_id, slot, mode)
        self._scheduler.submit(request)
        return request.request_id

    # --- UF-02 active search ---------------------------------------------------------------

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
            fingerprint=str(self.baseline_state.fingerprint or ""),
            baseline_generation=self._baseline_generation,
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

    # --- Upgrades "Find and check listings" (owner decision 2026-12-06) -----------------------------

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
        elif self._engine is None or not self.build_info.is_ready:
            problem = "No build loaded."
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
        if session is None or session.slot != run.get("slot") or self._engine is None:
            self._set_listing_run({**run, "state": "FAILED", "message": "The search ended before the listings arrived."})
            return
        listings = list(getattr(outcome, "listings", []) or [])
        for listing in listings:
            self._request_id += 1
            request = UpgradeRecheckRequest(request_id=self._request_id, content_hash="", text=listing.text,
                                            baseline_generation=self._baseline_generation)
            state["listings"][request.request_id] = (run_id, listing.text)
            self._scheduler.submit(request)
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
        elif data.get("baseline_generation") == self._baseline_generation:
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

    def _feed_upgrade_session(self, request_id: int, result: dict[str, Any]) -> None:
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

    def _on_upgrade_baseline_changed(self, _state: object = None) -> None:
        state = self._upgrade_state()
        fingerprint = str(self.baseline_state.fingerprint or "")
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
            if run.status != "IDLE" and run.generation != self._baseline_generation:
                run.reset()
                changed = True
        if changed:
            self.upgrade_slot_map_changed.emit(self.slot_check_state())

    def recheck_upgrade_session(self) -> int:
        """ "Check again": Item Check for every stored copied item against the current build. Returns how many."""
        state = self._upgrade_state()
        session = state["sessions"].session
        if session is None or self._engine is None or not self.build_info.is_ready:
            return 0
        state["rechecks"].clear()
        for content_hash, text in session.texts():
            self._request_id += 1
            request = UpgradeRecheckRequest(
                request_id=self._request_id,
                content_hash=content_hash,
                text=text,
                baseline_generation=self._baseline_generation,
            )
            state["rechecks"][request.request_id] = content_hash
            self._scheduler.submit(request)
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
            str(self.baseline_state.fingerprint or ""),
            self._current_item_name(session.slot),
            self._baseline_generation,
        )

    def _on_upgrade_recheck_finished(self, request_id: int, payload: object, error: Exception | None) -> None:
        active = self._scheduler.active
        if active is not None and getattr(active, "request_id", None) == request_id:
            self._scheduler.complete(active)
        else:
            self._scheduler.complete_by_id(request_id)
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
        elif data.get("baseline_generation") == self._baseline_generation and stored is not None:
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
        if not self._require_module(FeatureModule.BUILD_ANALYSIS, message="Upgrades is disabled in current module preset."):
            return False
        state = self._upgrade_state()
        run = state["jewels" if jewels else "slots"]
        if not self.build_info.is_ready or self._engine is None:
            run.abort("NO_BUILD")
            self.upgrade_slot_map_changed.emit(self.slot_check_state())
            return False
        equipment = self.upgrade_equipment()
        if run.status == "STOPPED" and run.generation == self._baseline_generation:
            run.resume()
        elif run.status != "RUNNING":
            rows = jewel_slot_rows(equipment) if jewels else upgrade_slot_rows(equipment)
            # Decision 10: jewel sockets never enter the background slot check. Empty slots have nothing to measure.
            run.start([row for row in rows if row.get("equipped")], generation=self._baseline_generation)
        self._submit_next_slot_check(run)
        self.upgrade_slot_map_changed.emit(self.slot_check_state())
        return True

    def stop_slot_check(self, *, jewels: bool = False) -> None:
        run = self._upgrade_state()["jewels" if jewels else "slots"]
        request_id = run.request_id
        run.stop()
        active = self._scheduler.active
        if request_id is not None and getattr(active, "request_id", None) != request_id:
            # Still queued: drop it. A slot already running finishes and its result is ignored.
            self._scheduler.complete_by_id(request_id)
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
        self._request_id += 1
        request = UpgradeSearchRequest(
            request_id=self._request_id,
            slot=str(slot["slot"]),
            mode="BETTER_FOR_BUILD",
            weapon_set=int(slot.get("weapon_set") or 1),
            baseline_generation=self._baseline_generation,
            pob_version=self._pob_head_hint(),
            purpose=run.kind,
            priority=30 if run.kind == "jewels" else 33,
        )
        run.request_id = request.request_id
        self._scheduler.submit(request)

    def _on_slot_check_finished(self, purpose: str, request_id: int, data: dict[str, Any], error: Exception | None) -> None:
        from exilelens.upgrade.view import failure_state

        run = self._upgrade_state()[purpose]
        if run.request_id != request_id:
            return  # stopped or reset meanwhile
        slot = str(data.get("slot") or run.current)
        meta = data.get("request_meta") or {}
        if meta.get("baseline_generation", self._baseline_generation) != self._baseline_generation:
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
                )
                run.record(slot, row)
            except Exception:  # noqa: BLE001 - one slot never stops the map
                logger.exception("slot_check_row_failed slot=%s", slot)
                run.fail(slot, "Couldn't check this slot.")
        self._submit_next_slot_check(run)
        self.upgrade_slot_map_changed.emit(self.slot_check_state())

    def _on_upgrade_search_finished(self, request_id: int, payload: object, error: Exception | None) -> None:
        active = self._scheduler.active
        if active is not None and getattr(active, "request_id", None) == request_id:
            self._scheduler.complete(active)
        else:
            self._scheduler.complete_by_id(request_id)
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
        data["stale"] = meta.get("baseline_generation", self._baseline_generation) != self._baseline_generation
        diagnostics = (data.get("generator") or {}).get("diagnostics") or {}
        logger.info(
            "upgrade_search slot=%s mode=%s cached=%s calc_calls=%s seconds=%s",
            data.get("slot"), data.get("mode"), data.get("from_cache"),
            diagnostics.get("calc_calls"), diagnostics.get("generator_seconds"),
        )
        self.upgrade_search_finished.emit(data)

    @property
    def last_market_result(self) -> dict[str, Any] | None:
        return self._last_market_result

    def search_intent_for_slot(self, slot: str) -> dict[str, Any] | None:
        analysis = self._last_analysis
        if not analysis:
            return None
        for row in analysis.get("slots") or []:
            if row.get("product_slot") == slot or row.get("pob_slot") == slot:
                return row.get("search_intent")
        return None

    def _price_check_observations(self) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        session = self._market_capture_store.active_session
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
                    "league": self.settings.market_league or None,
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
        for holder in (getattr(self, "build_info", None), getattr(self, "_baseline", None)):
            league = getattr(holder, "league", None)
            cleaned = str(league or "").strip()
            if cleaned:
                return cleaned
        build_info = getattr(self, "build_info", None)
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
                    league=self.settings.market_league,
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
        if resolution.resolved and resolution.source != MODE_PINNED.lower():
            # Remember what automatic resolution produced so a later rate limit cannot
            # strand the user (MARKET-01B10 section 5).
            self._remember_resolved_league(resolution.context.league or "")
        return resolution

    def _remember_resolved_league(self, league: str) -> None:
        cleaned = str(league or "").strip()
        if not cleaned or cleaned == self.settings.market_league:
            return
        self.settings.market_league = cleaned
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
        self._request_id += 1
        resumed_id = self._request_id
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
        self._request_id += 1
        request_id = self._request_id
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
        if request_id > self._request_id:
            self._request_id = request_id
        self._latest_price_check_id = request_id
        self._active_price_check_id = request_id
        self._price_check_inflight = True
        if anchor_screen_px is not None and not (anchor_screen_px[0] == 0 and anchor_screen_px[1] == 0):
            self._request_anchors[request_id] = anchor_screen_px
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
            previous_sequence=self._last_clipboard_sequence,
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
        self.submit_clipboard_text(
            text,
            cursor_position=cursor_position,
            copy_anchor_screen_px=copy_anchor_screen_px,
            copy_timestamp=copy_timestamp,
            content_hash=content_hash or None,
            clipboard_sequence=sequence,
        )
        return True

    def _on_price_check_capture_started(self, request_id: int) -> None:
        anchor = self.price_check_capture.active_session
        if anchor is not None:
            self._request_anchors[request_id] = anchor.anchor_screen_px

    def _on_price_check_capture_ready(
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
            self.submit_clipboard_text(
                text,
                copy_anchor_screen_px=physical_anchor,
                clipboard_sequence=sequence if isinstance(sequence, int) else None,
            )
        except Exception as exc:  # noqa: BLE001 - a Qt slot must not raise
            logger.exception("owned Item Check capture routing failed")
            self._on_price_check_capture_failed(
                request_id,
                f"Could not analyze hovered item: {exc}",
            )

    def _on_price_check_capture_failed(self, request_id: int, message: str) -> None:
        """Surface owned Shift+C acquisition failures through Item Check only."""
        if request_id > self._request_id:
            self._request_id = request_id
        self._latest_request_id = max(self._latest_request_id, request_id)
        self._begin_eval_feedback(request_id)
        self._emit_item_check_error(request_id, message)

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
            self._request_id += 1
            request_id = self._request_id
        if emit_started:
            self.begin_price_check_request(request_id=request_id)
        elif request_id >= self._latest_price_check_id:
            self._latest_price_check_id = request_id
        anchor = self._request_anchors.get(request_id) or get_cursor_pos_physical()
        if anchor is not None and not (anchor[0] == 0 and anchor[1] == 0):
            self._request_anchors[request_id] = anchor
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
            self._request_id += 1
            request_id = self._request_id
        anchor = copy_anchor_screen_px or get_cursor_pos_physical()
        if anchor is not None and not (anchor[0] == 0 and anchor[1] == 0):
            self._request_anchors[request_id] = anchor
        session = self.price_check_capture.active_session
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
            self._request_id += 1
            request_id = self._request_id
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
            self._request_id += 1
            request_id = self._request_id
            self.begin_price_check_request(request_id=request_id, anchor_screen_px=copy_anchor_screen_px)
        elif request_id > self._request_id:
            self._request_id = request_id
        if request_id >= self._latest_price_check_id:
            self._latest_price_check_id = request_id

        anchor = copy_anchor_screen_px or get_cursor_pos_physical()
        if anchor is not None and not (anchor[0] == 0 and anchor[1] == 0):
            self._request_anchors[request_id] = anchor
            self._last_copy_anchor_physical = anchor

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

        self._request_id += 1
        request_id = self._request_id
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

    def _begin_eval_feedback(self, request_id: int) -> None:
        timer = self._analyzing_timers.pop(request_id, None)
        if timer:
            timer.stop()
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
        if not bool(getattr(self.settings, "show_hotkey_hints", True)):
            return
        if bool(getattr(self.settings, "hotkey_hints_dismissed", False)):
            return
        count = int(getattr(self.settings, "hotkey_hints_success_count", 0) or 0) + 1
        self.settings.hotkey_hints_success_count = count
        if count >= 5:
            self.settings.show_hotkey_hints = False
        save_settings(self.settings)

    def _paint_analyzing(self, request_id: int) -> None:
        if request_id != self._latest_request_id:
            return
        self._item_check_lifecycle.advance(request_id, ItemCheckPhase.FIRST_PAINT)
        self.analyzing.emit(request_id)

    def _emit_analyzing(self, request_id: int) -> None:
        """Re-show analyzing for deferred builds; respects presentation invalidation."""
        if request_id != self._latest_request_id:
            return
        if self._scheduler.active is None:
            deferred = self._deferred_evaluation
            if deferred is not None and deferred.request_id == request_id:
                if deferred.presentation_generation != self._presentation_generation:
                    return
                self._paint_analyzing(request_id)
            return
        active = self._scheduler.active
        if active.request_id != request_id:
            return
        if active.presentation_generation != self._presentation_generation:
            return
        self._paint_analyzing(request_id)

    def _start_item_check_watchdog(self, request_id: int) -> None:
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
        if self._item_check_lifecycle.is_terminal(request_id):
            return
        if request_id != self._latest_request_id:
            return
        # Four seconds is feedback, not cancellation: the real PoB result may still
        # arrive (multi-slot items often take longer on a cold worker).
        self._item_check_lifecycle.advance(request_id, ItemCheckPhase.SLOW)
        self.evaluation_timeout.emit(request_id)

    def _on_item_check_watchdog(self, request_id: int) -> None:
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
            worker_state="pending" if self._pending_request_id == request_id else "idle",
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
        **extra: Any,
    ) -> None:
        if request_id != self._latest_request_id:
            self._item_check_lifecycle.advance(request_id, ItemCheckPhase.SUPERSEDED, **extra)
            return
        if (
            presentation_generation is not None
            and presentation_generation != self._presentation_generation
        ):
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
            )
        if title:
            self.evaluation_titled_error.emit(request_id, title, message)
        else:
            self.evaluation_error.emit(request_id, message)

    def _on_worker_finished(self, request_id: int, payload: object, error: Exception | None) -> None:
        timer = self._analyzing_timers.pop(request_id, None)
        if timer:
            timer.stop()

        active = self._scheduler.active
        finishing = None
        if active is not None and active.request_id == request_id:
            finishing = active
        elif self._scheduler.pending is not None and self._scheduler.pending.request_id == request_id:
            finishing = self._scheduler.pending
        request_gen = finishing.presentation_generation if finishing is not None else None
        is_latest = request_id == self._latest_request_id

        recovery_error: WorkerUnhealthy | None = error if isinstance(error, WorkerUnhealthy) else None
        try:
            if is_latest:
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
                for queued in self._scheduler.queued:
                    queued_id = int(getattr(queued, "request_id", 0) or 0)
                    if queued_id:
                        self._stop_item_check_watchdog(queued_id)
                        self._item_check_lifecycle.mark_error(
                            queued_id, "PoB worker restarted before this analysis could run.", stage="worker_recovery"
                        )
                        if queued_id == self._latest_request_id:
                            self.evaluation_error.emit(queued_id, "PoB worker restarted — try Item Check again.")
                self._scheduler.discard_pending()
            if finishing is not None and finishing.request_id == request_id:
                self._scheduler.complete(finishing)
            else:
                self._scheduler.complete_by_id(request_id)
            self._heartbeat_state.note_eval_finished(request_id)
            pending = self._scheduler.pending
            self._heartbeat_state.note_pending(pending.request_id if pending else None)
            if pending is None and self._scheduler.active is None:
                self._pending_request_id = None
            elif pending is not None:
                self._pending_request_id = pending.request_id
            elif self._scheduler.active is not None:
                self._pending_request_id = self._scheduler.active.request_id

        if recovery_error is not None:
            self._attempt_recovery(recovery_error)

        if not is_latest:
            return

        if (
            request_gen is not None
            and request_gen != self._presentation_generation
            and request_id != self._latest_request_id
        ):
            return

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
            active = self._scheduler.active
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
        if (
            meta.get("presentation_generation", self._presentation_generation) != self._presentation_generation
            and request_id != self._latest_request_id
        ):
            self._item_check_lifecycle.advance(request_id, ItemCheckPhase.SUPERSEDED)
            return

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
        result = self._apply_optional_presentation_enrichment(result, pro, request_id=request_id)
        self._last_result = result
        from exilelens.error_catalog.integration import record_evaluation_outcome

        record_evaluation_outcome(self.error_context, result)
        slot = str(((result.get("recommendation") or {}).get("pob_slot")) or "")
        self._feed_upgrade_session(request_id, result)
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
            self._history.record(result, identity=identity, current=True)
        if self._loot_review.active and pro.loot_review_enabled:
            self._loot_review.record(result, baseline_identity=identity)
        self._pob_warm = True
        self._note_successful_item_check()
        self._item_check_lifecycle.advance(request_id, ItemCheckPhase.TERMINAL_PAINT, slot=slot)
        self._maybe_schedule_upgrade_path(request_id, result, pro)
        self._maybe_schedule_build_decomp(request_id, result)
        self._maybe_schedule_market_evidence(request_id, result)
        if self._analysis_resume is not None and self._scheduler.active is None:
            resume = self._analysis_resume
            if resume.baseline_generation == self._baseline_generation:
                self._scheduler.submit(resume)

    def set_value_profile(self, profile: str) -> dict[str, Any] | None:
        self.settings.value_profile = profile
        self._configure_worker()
        self.tree_view_model.rescore_profile(profile)
        if self._last_analysis and self._analysis_generation == self._baseline_generation:
            if self._last_analysis.get("kind") == "tree":
                from exilelens.tree.ranking import rescore_tree_results

                self._last_analysis = rescore_tree_results(self._last_analysis, profile)
            else:
                self._last_analysis = rescore_analysis(self._last_analysis, profile)
            self.analysis_finished.emit(self._last_analysis)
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

    def pin_last_result(self) -> dict[str, Any] | None:
        if not self._last_result:
            return None
        entry = self._pin_compare.pin(
            str((self._last_result.get("raw_input") or {}).get("content_hash") or "item"),
            self._last_result,
            baseline_identity=self._baseline_identity(),
        )
        if entry is None:
            return None
        self._sync_compare_summary()
        self._spawn_pinned_overlay(entry)
        self.pin_compare_changed.emit()
        return entry.to_dict()

    def unpin_entry(self, entry_id: str) -> None:
        self._close_pinned_window(entry_id)
        self._pin_compare.unpin(entry_id)
        self.settings.pinned_overlays.pop(str(entry_id), None)
        from exilelens.app.settings import save_settings

        save_settings(self.settings)
        self._sync_compare_summary()
        self.pin_compare_changed.emit()

    def can_pin_more(self) -> bool:
        return self._pin_compare.can_pin_more()

    def pin_from_overlay(self) -> bool:
        entry_dict = self.pin_last_result()
        return entry_dict is not None

    def _spawn_pinned_overlay(self, entry) -> None:
        from exilelens.ui.pinned_item_overlay import PinnedItemOverlay

        existing = self._pinned_windows.get(entry.entry_id)
        if existing is not None:
            existing.update_result(
                entry.result,
                stale_reason=entry.stale_reason if entry.stale else "",
            )
            existing.show()
            existing.raise_()
            return
        window = PinnedItemOverlay(
            self.settings,
            entry_id=entry.entry_id,
            pin_label=entry.pin_label,
            result=entry.result,
            on_unpin=self._pinned_window_requested_unpin,
        )
        saved = self.settings.pinned_overlays.get(str(entry.entry_id))
        if saved:
            window.restore_saved_geometry(saved)
        else:
            anchor = self._last_copy_anchor_physical
            if anchor:
                from exilelens.ui.overlay_positioning import compute_overlay_placement

                placement = compute_overlay_placement(
                    window.width(),
                    window.height(),
                    copy_anchor_physical=anchor,
                    offset_px=int(self.settings.overlay_near_offset_px) + 48,
                    last_valid_anchor_physical=anchor,
                )
                window.move(placement.logical_pos)
            window.show()
        self._pinned_windows[entry.entry_id] = window
        window.show()
        window.raise_()

    def _pinned_window_requested_unpin(self, entry_id: str) -> None:
        self._pinned_windows.pop(entry_id, None)
        self._pin_compare.unpin(entry_id)
        self.settings.pinned_overlays.pop(str(entry_id), None)
        from exilelens.app.settings import save_settings

        save_settings(self.settings)
        self._sync_compare_summary()
        self.pin_compare_changed.emit()

    def _close_pinned_window(self, entry_id: str) -> None:
        window = self._pinned_windows.pop(entry_id, None)
        if window is None:
            return
        window._on_unpin = None
        window.hide()
        window.deleteLater()

    def _refresh_pinned_overlay_stale(self, reason: str) -> None:
        for entry in self._pin_compare.entries:
            if entry.pinned and not entry.is_current and entry.stale:
                window = self._pinned_windows.get(entry.entry_id)
                if window is not None:
                    window.set_stale(reason)
        self.pin_compare_changed.emit()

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

    def compare_entries(self) -> list[dict[str, Any]]:
        return self._pin_compare.compare_table(profile=self.settings.value_profile)

    def _sync_compare_summary(self) -> dict[str, Any]:
        summary = build_compare_summary(self._pin_compare, profile=self.settings.value_profile)
        if self._last_result:
            self._last_result["compare_summary"] = summary
        for entry in self._pin_compare.entries:
            if entry.is_current:
                continue
            entry.result["compare_summary"] = summary
            window = self._pinned_windows.get(entry.entry_id)
            if window is not None:
                window.update_result(
                    entry.result,
                    stale_reason=entry.stale_reason if entry.stale else "",
                )
        return summary

    def refresh_pinned_results(self, result: dict[str, Any]) -> None:
        """Pinned snapshots stay frozen. New analyses only refresh compare chrome."""
        self._sync_compare_summary()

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

    def _patch_presentation_price(self, result: dict[str, Any]) -> dict[str, Any]:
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

    def history_result(self, entry_id: str) -> dict[str, Any] | None:
        for entry in self.history_entries:
            if entry.get("id") == entry_id:
                return entry.get("result")
        return None

    def is_entry_pinned(self, content_hash: str) -> bool:
        for row in self.compare_entries():
            if row.get("content_hash") == content_hash and row.get("pinned"):
                return True
        return False

    def pin_history_entry(self, entry_id: str) -> dict[str, Any] | None:
        result = self.history_result(entry_id)
        if not result:
            return None
        entry = self._pin_compare.pin(
            str(entry_id),
            result,
            baseline_identity=self._baseline_identity(),
        )
        if entry is None:
            return None
        self._sync_compare_summary()
        self._spawn_pinned_overlay(entry)
        self.pin_compare_changed.emit()
        return entry.to_dict()

    def unpin_history_entry(self, entry_id: str) -> None:
        self.unpin_entry(str(entry_id))

    def activate_history_entry(self, entry_id: str) -> dict[str, Any] | None:
        result = self.history_result(entry_id)
        if result:
            self._last_result = result
        return result

    def build_item_summary(self, result: dict[str, Any]) -> str:
        presentation = result.get("presentation") or {}
        pob = result.get("pob_parse") or {}
        rec = result.get("recommendation") or {}
        lines = [
            str(presentation.get("item_name") or pob.get("display_name") or "Item"),
            f"Verdict: {presentation.get('verdict_label') or rec.get('verdict') or '—'}",
            f"Best slot: {(result.get('best_slot') or {}).get('label') or '—'}",
            f"Decision: {(result.get('decision') or {}).get('headline') or '—'}",
        ]
        upgrade = result.get("upgrade_path") or presentation.get("upgrade_path") or {}
        if upgrade.get("summary"):
            lines.append(f"Upgrade path: {upgrade.get('summary')}")
        return "\n".join(lines)

    def start_loot_review(self) -> None:
        self.update_item_check_settings(loot_review_enabled=True)
        self._loot_review.start(baseline_identity=self._baseline_identity())

    def stop_loot_review(self) -> None:
        self._loot_review.stop()
        self.update_item_check_settings(loot_review_enabled=False)

    def loot_review_entries(self) -> list[dict[str, Any]]:
        return [entry.to_dict() for entry in self._loot_review.ranked()]

    def loot_review_by_category(self) -> dict[str, list[dict[str, Any]]]:
        return {key: [entry.to_dict() for entry in values] for key, values in self._loot_review.by_category().items()}

    def run_upgrade_potential(self) -> dict[str, Any] | None:
        if not self._last_result or not self._engine:
            return None
        if self._potential_analyzer is None:
            self._potential_analyzer = UpgradePotentialAnalyzer(self._engine)
        recommendation = self._last_result.get("recommendation") or {}
        slot = str(recommendation.get("pob_slot") or "")
        raw_text = str((self._last_result.get("raw_input") or {}).get("raw_text") or "")
        if not slot or not raw_text:
            return None
        pro = self.item_check_settings()
        op = self.progress_hub.begin(module="ITEM_CHECK", title="Upgrade path", cancellable=True)
        try:
            result = self._potential_analyzer.analyze(
                slot=slot,
                item_raw=raw_text,
                result=self._last_result,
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
            self._apply_upgrade_potential(self._last_result, payload, pro=pro)
            self.progress_hub.finish(op.operation_id)
            return payload
        except Exception as exc:
            self.progress_hub.fail(op.operation_id, detail=str(exc))
            return None

    def _cancel_upgrade_path_work(self) -> None:
        if self._potential_analyzer is not None:
            self._potential_analyzer.cancel()
        dropped = self._scheduler.discard_queued_upgrade_path()
        if dropped:
            self._upgrade_path_jobs.clear()
        self._active_upgrade_parent_id = None

    def _ensure_potential_analyzer(self) -> UpgradePotentialAnalyzer | None:
        if not self._engine:
            return None
        if self._potential_analyzer is None:
            self._potential_analyzer = UpgradePotentialAnalyzer(self._engine, cache=self._upgrade_path_cache)
        return self._potential_analyzer

    def _apply_optional_presentation_enrichment(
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
            ("market_context", self._attach_market_context),
            ("manual_price", self._patch_presentation_price),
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
            market_capture_active=self.market_capture_active,
            loot_review_active=self._loot_review.active and pro.loot_review_enabled,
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
        pro = pro or self.item_check_settings()
        merged = dict(result)
        merged["upgrade_potential"] = payload
        return attach_upgrade_path_presentation(merged, pending=False, style=pro.recommendation_style)

    def _maybe_schedule_upgrade_path(self, request_id: int, result: dict[str, Any], pro: ItemCheckProSettings) -> None:
        if not pro.upgrade_path_enabled() or not self._engine:
            return
        analyzer = self._ensure_potential_analyzer()
        if analyzer is None:
            return
        if not analyzer.should_auto_run(
            result,
            mode=pro.upgrade_potential,
            deep=pro.upgrade_path_deep(),
            style=pro.recommendation_style,
            market_capture_active=self.market_capture_active,
            loot_review_active=self._loot_review.active and pro.loot_review_enabled,
        ):
            return
        recommendation = result.get("recommendation") or {}
        slot = str(recommendation.get("pob_slot") or "")
        raw_text = str((result.get("raw_input") or {}).get("raw_text") or "")
        if not slot or not raw_text:
            return
        meta = result.get("request_meta") or {}
        self._request_id += 1
        upgrade_request = UpgradePathRequest(
            request_id=self._request_id,
            parent_request_id=request_id,
            content_hash=str((result.get("raw_input") or {}).get("content_hash") or meta.get("content_hash") or ""),
            item_raw=raw_text,
            slot=slot,
            result_snapshot=result,
            baseline_generation=self._baseline_generation,
            presentation_generation=int(meta.get("presentation_generation") or self._presentation_generation),
            profile=self.settings.value_profile,
            style=pro.recommendation_style,
            deep=pro.upgrade_path_deep(),
        )
        self._upgrade_path_jobs[upgrade_request.request_id] = upgrade_request
        self._active_upgrade_parent_id = request_id
        self._scheduler.submit(upgrade_request)


    def _sync_pending_request_id(self) -> None:
        pending = self._scheduler.pending
        if pending is None and self._scheduler.active is None:
            self._pending_request_id = None
        elif pending is not None:
            self._pending_request_id = pending.request_id
        elif self._scheduler.active is not None:
            self._pending_request_id = self._scheduler.active.request_id

    def _on_upgrade_path_finished(self, request_id: int, payload: object, error: Exception | None) -> None:
        self._scheduler.complete_by_id(request_id)
        self._upgrade_path_jobs.pop(request_id, None)
        self._sync_pending_request_id()
        if error is not None or payload is None:
            return
        if not isinstance(payload, dict):
            return
        parent_id = int(payload.get("parent_request_id") or 0)
        if parent_id != self._active_upgrade_parent_id:
            return
        presentation_generation = int(payload.get("presentation_generation") or 0)
        if presentation_generation != self._presentation_generation:
            return
        if payload.get("baseline_generation", self._baseline_generation) != self._baseline_generation:
            return
        if not self._last_result:
            return
        last_hash = str((self._last_result.get("raw_input") or {}).get("content_hash") or "")
        if last_hash and last_hash != str(payload.get("content_hash") or ""):
            return
        pro = self.item_check_settings()
        updated = self._apply_upgrade_potential(self._last_result, payload.get("upgrade_potential") or {}, pro=pro)
        updated["request_meta"] = dict(self._last_result.get("request_meta") or {})
        self._last_result = updated
        identity = baseline_identity(
            fingerprint=str(((updated.get("recommendation") or {}).get("baseline") or {}).get("fingerprint_hash") or ""),
            source_identity=self.build_info.source_ref.key if self.build_info.source_ref else self.build_info.path,
            loadout=self._active_loadout,
            item_set=self._active_item_set_id,
            context=self.build_info.context,
            generation=self._baseline_generation,
        )
        if pro.history_enabled:
            self._history.record(updated, identity=identity, current=True)
        self.refresh_pinned_results(updated)
        self.upgrade_path_updated.emit(parent_id, updated)
        if self._scheduler.active is None and self._analysis_resume is not None:
            resume = self._analysis_resume
            if resume.baseline_generation == self._baseline_generation:
                self._scheduler.submit(resume)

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
        self._cancel_market_evidence_work()
        self._market_accepted = {}
        if self._market_service is not None:
            self._market_service.invalidate()
        last = self._last_result
        if last and "market_evidence" in last:
            updated = dict(last)
            updated.pop("market_evidence", None)
            self._last_result = updated
            self.market_evidence_updated.emit(int((updated.get("request_meta") or {}).get("request_id") or 0), updated)

    def _cancel_market_evidence_work(self) -> None:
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

    def _maybe_schedule_market_evidence(self, request_id: int, result: dict[str, Any]) -> None:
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
            resolution = self.resolve_price_check_league(allow_network=False)
            league = str(resolution.context.league or "") if resolution.resolved else ""
            self._market_job_seq += 1
            job = {
                "job_id": self._market_job_seq,
                "parent_request_id": request_id,
                "content_hash": str(raw_input.get("content_hash") or meta.get("content_hash") or ""),
                "presentation_generation": int(meta.get("presentation_generation") or self._presentation_generation),
                "baseline_generation": self._baseline_generation,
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
            if int(payload.get("presentation_generation") or 0) != self._presentation_generation:
                return
            if payload.get("baseline_generation") != self._baseline_generation:
                return
            if tuple(payload.get("settings_key") or ()) != self._market_settings_key():
                return
            if not self._last_result:
                return
            last_hash = str((self._last_result.get("raw_input") or {}).get("content_hash") or "")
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
            updated = dict(self._last_result)
            updated["market_evidence"] = evidence.to_dict()
            updated["request_meta"] = dict(self._last_result.get("request_meta") or {})
            self._last_result = updated
            self.market_evidence_updated.emit(int(payload.get("parent_request_id") or 0), updated)
        except Exception:  # noqa: BLE001
            logger.exception("market evidence application failed")

    def _maybe_schedule_build_decomp(self, request_id: int, result: dict[str, Any]) -> None:
        # PERF-01: not started by a normal Item Check (see decomposition.AUTO_RUN_AFTER_ITEM_CHECK).
        from exilelens.items.build_intel import decomposition as decomposition_module

        if not decomposition_module.AUTO_RUN_AFTER_ITEM_CHECK:
            return
        if not self._engine:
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
        self._request_id += 1
        decomp_request = BuildDecompRequest(
            request_id=self._request_id,
            parent_request_id=request_id,
            content_hash=str((result.get("raw_input") or {}).get("content_hash") or meta.get("content_hash") or ""),
            item_raw=raw_text,
            slot=slot,
            result_snapshot=result,
            baseline_generation=self._baseline_generation,
            presentation_generation=int(meta.get("presentation_generation") or self._presentation_generation),
            profile=self.settings.value_profile,
        )
        self._scheduler.submit(decomp_request)

    def _on_build_decomp_finished(self, request_id: int, payload: object, error: Exception | None) -> None:
        self._scheduler.complete_by_id(request_id)
        self._sync_pending_request_id()
        if error is not None or payload is None or not isinstance(payload, dict):
            return
        if payload.get("baseline_generation", self._baseline_generation) != self._baseline_generation:
            return
        presentation_generation = int(payload.get("presentation_generation") or 0)
        if presentation_generation != self._presentation_generation:
            return
        if not self._last_result:
            return
        last_hash = str((self._last_result.get("raw_input") or {}).get("content_hash") or "")
        if last_hash and last_hash != str(payload.get("content_hash") or ""):
            return
        updated = attach_decomposition(self._last_result, payload.get("decomposition") or {})
        pro = self.item_check_settings()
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
            build_name=self.build_info.name,
            loadout_name=self._active_loadout,
            item_set_name=self._active_item_set_name or self._active_item_set_id,
            context=self.build_info.context,
        )
        updated["request_meta"] = dict(self._last_result.get("request_meta") or {})
        self._last_result = updated
        parent_id = int(payload.get("parent_request_id") or 0)
        self.refresh_pinned_results(updated)
        self.upgrade_path_updated.emit(parent_id, updated)

    def _schedule_potential_analysis(self, result: dict[str, Any]) -> None:
        """Legacy sync hook — prefer scheduler-backed upgrade path."""
        pro = self.item_check_settings()
        request_id = int((result.get("request_meta") or {}).get("request_id") or self._latest_request_id)
        self._maybe_schedule_upgrade_path(request_id, result, pro)
        self._maybe_schedule_build_decomp(request_id, result)

    @property
    def history_entries(self) -> list[dict[str, Any]]:
        return self._history.entries()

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
