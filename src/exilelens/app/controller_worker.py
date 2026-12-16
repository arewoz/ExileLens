"""Worker side of EvaluationController: request dataclasses and the PoB-lane worker QObject.

_EvaluationWorker runs on the controller's worker QThread; every PoB transaction goes through it.
Re-exported from exilelens.app.controller for existing imports.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from PySide6.QtCore import QObject, QPoint, Signal

from exilelens.app.baseline_capture import CaptureInputs, capture_baseline
from exilelens.app.build_revision import read_build_revision
from exilelens.app.settings import BaselineMode
from exilelens.build_source import BuildSource
from exilelens.engine import Engine
from exilelens.errors import NotPoe2Item, RestoreFailed, WorkerUnhealthy, error_log_text
from exilelens.items.cache import ItemPipelineCache
from exilelens.items.evaluation import evaluate_item, fingerprint_mismatch
from exilelens.items.potential import UpgradePotentialAnalyzer
from exilelens.items.build_intel.decomposition import DecompositionYielded, run_bounded_decomposition
from exilelens.items.build_intel.item_semantics import parse_item_semantics
from exilelens.items.build_intel.relevance import rank_groups_for_decomposition
from exilelens.items.build_intel.models import BuildMod
from exilelens.items.raw_input import ItemInputSource
from exilelens.items.weapon_sets import measure_weapon_set_views, plan_weapon_set_views
from exilelens.upgrade.service import UpgradeSearchCache, measure_context, measure_slot
from exilelens.upgrade.slot_map import primary_fields
from exilelens.analysis.cache import ProbeCache
from exilelens.analysis.pipeline import AnalysisYielded, analyze_build, analyze_slot
from exilelens.market.engine import run_market_search
from exilelens.market.eval_cache import MarketEvalCache
from exilelens.market.models import MarketSearchRequest as DomainMarketSearchRequest
from exilelens.market.models import SearchDepth
from exilelens.gear.engine import run_gear_optimization
from exilelens.gear.cache import GearPlanEvalCache
from exilelens.gear.models import (
    GearOptimizationRequest as DomainGearOptimizationRequest,
    GearSearchPreset,
    PlanConstraint,
)
from exilelens.gear.registry import CandidatePoolRegistry
from exilelens.market_assist.evaluator import evaluate_capture_observation
from exilelens.market.models import ListingPrice

# Same logger name as before the split: log records and filters stay unchanged.
logger = logging.getLogger("exilelens.app.controller")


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
    #: The bytes that last loaded for this build (a reload of the same build), restored if this load kills the worker.
    restore_source: BuildSource | None = None
    #: Set on the load of those bytes into a replacement worker: why the newer bytes were not loaded. This load then
    #: answers for the one that killed the worker, as a failure that kept the previous build.
    restore_reason: str = ""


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
class WeaponSetsRequest:
    """Item Check's other weapon sets, measured after the main set's result is on screen (the Set tabs fill in)."""

    request_id: int
    #: The Item Check whose tabs this fills.
    parent_request_id: int
    content_hash: str
    item_raw: str
    #: The planned views (other sets PENDING) and the main set's slot comparisons, copied on the UI thread.
    planned: dict[str, Any]
    main_snapshot: dict[str, Any]
    baseline_generation: int = 0
    presentation_generation: int = 0
    kind: str = "weapon_sets"
    priority: int = 85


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
    weapon_sets = Signal(object)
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
    finished_weapon_sets = Signal(int, object, object)  # request_id, {parent_request_id, views, ...}|None, error|None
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
        self.weapon_sets.connect(self.run_weapon_sets)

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
            # PB-04: the load's own error is what the controller acts on. A worker that died or was stopped during this
            # load is not asked to roll back: that could only fail with "not running", which hides the cause and makes
            # the controller start a replacement worker that loads the same bytes again (another full timeout).
            if request.rollback is None or isinstance(exc, WorkerUnhealthy):
                self.finished_baseline.emit(request.request_id, {"extras": extras, "request_meta": meta}, exc)
                return
            try:
                request.rollback(request.engine, extras, exc)
                capture = capture_baseline(request.engine, request.inputs)
            except Exception as restore_error:  # noqa: BLE001 - reported with the load's own error below
                logger.warning(
                    "build_rollback_failed request_id=%s reason=%s", request.request_id, error_log_text(restore_error)
                )
                self.finished_baseline.emit(request.request_id, {"extras": extras, "request_meta": meta}, exc)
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
            eval_kwargs: dict[str, Any] = {
                "build_path": self._build_path,
                "context": self._context,
                "source": ItemInputSource.CLIPBOARD,
                "cache": self._cache,
                "debug": False,
                "value_profile": self._value_profile,
                "loadout": self._loadout,
                "item_set": self._item_set,
                "item_check_pro": self._item_check_pro,
                "offense_coverage": coverage,
            }
            result = evaluate_item(
                request.raw_text,
                self._engine,
                **eval_kwargs,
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

        if payload is not None:
            self._plan_weapon_set_views(payload[0])

        self.finished_eval.emit(request.request_id, payload, terminal_error)

    def _plan_weapon_set_views(self, result: dict[str, Any]) -> None:
        """Item Check's Set I / II / III tabs, planned only (one cheap bridge call after the restore): the other
        sets are measured by a later WeaponSetsRequest, so the main set's result is not held back."""
        engine = self._engine
        if engine is None:
            return
        try:
            planned = plan_weapon_set_views(result, engine)
        except Exception:  # noqa: BLE001 - the main result stands; the tabs are an addition
            logger.exception("weapon set tabs unavailable; Item Check shows the main skill's set only")
            planned = None
        if planned is not None:
            result["weapon_set_views"] = planned

    def run_weapon_sets(self, request: WeaponSetsRequest) -> None:
        """Measure the other weapon sets of one Item Check. Stops between steps when a newer Item Check or a build
        load waits for the lane: the views then say ``cancelled`` and the skipped sets are measured on a later copy."""
        engine = self._engine
        try:
            if engine is None:
                raise WorkerUnhealthy("PoB worker is not ready.")
            kwargs: dict[str, Any] = {
                "build_path": self._build_path,
                "context": self._context,
                "source": ItemInputSource.CLIPBOARD,
                "cache": self._cache,
                "debug": False,
                "value_profile": self._value_profile,
                "loadout": self._loadout,
                "item_set": self._item_set,
                "item_check_pro": self._item_check_pro,
                # Each set has its own main skill: the main set's coverage audit does not apply there.
                "offense_coverage": None,
            }

            def should_stop() -> bool:
                probe = self.yield_probe
                return bool(probe is not None and probe())

            views = measure_weapon_set_views(
                request.planned, request.main_snapshot, engine,
                lambda: evaluate_item(request.item_raw, engine, **kwargs),
                should_stop=should_stop,
            )
            self.finished_weapon_sets.emit(
                request.request_id,
                {
                    "parent_request_id": request.parent_request_id,
                    "content_hash": request.content_hash,
                    "views": views,
                    "presentation_generation": request.presentation_generation,
                    "baseline_generation": request.baseline_generation,
                },
                None,
            )
        except Exception as exc:  # noqa: BLE001 - every lane request needs a terminal signal
            logger.exception("weapon set tabs could not be measured")
            self.finished_weapon_sets.emit(request.request_id, None, exc)

    def _finalize_deferred_restore(self) -> None:
        """Complete the restore + verification parked by a deferred evaluation.

        Runs before the terminal worker signal, still on this thread and still inside the
        slot that handled the request, so the next queued evaluation cannot begin until it
        returns. Engine.finalize_transaction invalidates the loaded build on failure; the
        exception is allowed to propagate so a successful result is never emitted for an
        incompletely restored transaction.

        PoB reports no error when only the tree, a jewel or the configuration did not come
        back; the fingerprint of the restored build does, and is the same failure here.
        """
        engine = self._engine
        if engine is None or not hasattr(engine, "finalize_transaction"):
            return
        outcome = engine.finalize_transaction()
        if outcome["status"] == "IDLE" or outcome["restore"]["pass"] is True:
            return
        engine.invalidate_build()
        raise RestoreFailed(
            "restored build does not match the build before the comparison",
            {
                "reason": "RESTORE_FINGERPRINT_MISMATCH",
                "restore": outcome["restore"],
                # Names only: the values hold the player's build.
                "mismatched_fields": list(fingerprint_mismatch(
                    outcome["true_baseline"]["fingerprint"], outcome["restored"]["fingerprint"]
                )),
            },
        )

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
