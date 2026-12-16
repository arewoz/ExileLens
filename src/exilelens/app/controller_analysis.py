"""Build Analysis and tree tools of EvaluationController: tracked tree loading / tree sets, tree
overlay mode and calibration generation, build / slot / tree analysis requests and results.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Protocol

from PySide6.QtCore import QObject, Signal

from exilelens.app.build_state import BuildInfo
from exilelens.app.controller_lane import PobLane, ProgressTracker, require_module
from exilelens.app.settings import AppSettings
from exilelens.config import PobConfig
from exilelens.app.modules.registry import FeatureModule, is_enabled
from exilelens.app.progress import OperationStatus
from exilelens.analysis.actionable import diff_actionable
from exilelens.analysis.pipeline import rescore_analysis
from exilelens.items.build_context import snapshot_intelligence
from exilelens.tree.calibration_session import CalibrationSession
from exilelens.tree.tracked_loader import TrackedTreeLoader
from exilelens.tree.tracked_source import TrackedTreeSource
from exilelens.tree.view_model import TreeCoachViewModel

from exilelens.app.controller_worker import (
    AnalysisRequest,
)


class BuildView(Protocol):
    """What Analysis needs from Build: the loaded build, its baseline generation and the active tree set."""

    build_info: BuildInfo

    @property
    def baseline_generation(self) -> int: ...

    def note_analysis_tree_set(self, tree_set: Any, baseline_tree_set: Any) -> None: ...


class AnalysisFeature(QObject):
    """Build Analysis and the tree tools: Analyze Build / slot / tree analysis requests and results, the tracked
    tree (loader, source, tree sets), the tree overlay mode and the calibration generation.

    Owns: the last analysis and its baseline generation, the interrupted analysis to resume, the cancel flag, the
    previous actionable plan, the Build Intelligence snapshot, the tree analysis and overlay calibration generations
    and the tracked tree loader / source / sets / generation / loading flag / error. PoB work goes through ``lane``.
    """

    state_message = Signal(str)
    analysis_started = Signal(int)
    build_analysis_started = Signal(int)
    analysis_progress = Signal(object)
    analysis_finished = Signal(object)
    analysis_error = Signal(str)
    analysis_stale = Signal()
    tree_overlay_invalidated = Signal()
    tree_overlay_mode_requested = Signal(str)
    tracked_tree_changed = Signal(object)
    tracked_tree_sets_changed = Signal(object)
    tracked_tree_error = Signal(str)

    def __init__(
        self,
        *,
        settings: AppSettings,
        lane: PobLane,
        progress: ProgressTracker,
        tree_view_model: TreeCoachViewModel,
        calibration_session: CalibrationSession,
        build: BuildView,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.settings = settings
        self.lane = lane
        self.progress = progress
        self.tree_view_model = tree_view_model
        self.calibration_session = calibration_session
        self._build = build
        self._tree_analysis_generation = 0
        self._overlay_calibration_generation = 0
        self._tracked_loader: TrackedTreeLoader | None = None
        self.tracked_tree_source: TrackedTreeSource | None = None
        self.tracked_tree_sets: list[dict[str, Any]] = []
        self._tracked_tree_generation = 0
        self._tracked_tree_loading = False
        self._tracked_tree_error = ""
        self._last_analysis: dict[str, Any] | None = None
        # R1: Build Intelligence from the last explicit Analyze Build, read (never produced) by Item Check.
        self._build_intelligence: dict[str, Any] | None = None
        # R1.5: the last successful actionable analysis, kept across baseline changes only to describe what changed.
        # Item Check never reads it.
        self._previous_actionable: dict[str, Any] | None = None
        self._analysis_resume: AnalysisRequest | None = None
        self._analysis_generation = -1
        self._analysis_cancelled = False

    # --- read-only state ------------------------------------------------------------------------------------

    @property
    def build_intelligence(self) -> dict[str, Any] | None:
        return self._build_intelligence

    @property
    def tree_analysis_generation(self) -> int:
        return self._tree_analysis_generation

    @property
    def overlay_calibration_generation(self) -> int:
        return self._overlay_calibration_generation

    @property
    def tracked_tree_generation(self) -> int:
        return self._tracked_tree_generation

    @property
    def tracked_tree_loading(self) -> bool:
        return self._tracked_tree_loading

    def current_build_priorities(self) -> Any:
        """Build priorities of the last Analyze Build, only while it still matches the current baseline."""
        analysis = self._last_analysis
        if analysis and self._analysis_generation == self._build.baseline_generation and analysis.get("build_priorities"):
            return analysis.get("build_priorities")
        return None

    # --- calls from Build, Item Check and Enrichment ------------------------------------------------------

    def interrupt_for_reload(self) -> None:
        """A build reload starts: the analysis waiting to resume is dropped and a running one is cancelled."""
        self._analysis_resume = None
        self._analysis_cancelled = True

    def bump_tree_analysis_generation(self) -> None:
        self._tree_analysis_generation += 1

    def forget_results(self) -> None:
        """The build is being replaced: its analysis and Build Intelligence no longer apply."""
        self._last_analysis = None
        self._build_intelligence = None

    def drop_results_for_new_baseline(self) -> None:
        """A new baseline was applied: drop the analysis of the old one (announced as stale) and the pending resume."""
        self._build_intelligence = None
        if self._last_analysis is not None:
            self._last_analysis = None
            self.analysis_stale.emit()
        self._analysis_resume = None

    def resubmit_interrupted(self) -> None:
        """Queue the analysis an Item Check interrupted again, once the lane is free and the baseline unchanged."""
        if self._analysis_resume is not None and self.lane.scheduler.active is None:
            resume = self._analysis_resume
            if resume.baseline_generation == self._build.baseline_generation:
                self.lane.scheduler.submit(resume)

    def rescore_for_profile(self, profile: str) -> None:
        """Re-rank the current analysis for a new value profile (no PoB work) and publish it."""
        if self._last_analysis and self._analysis_generation == self._build.baseline_generation:
            if self._last_analysis.get("kind") == "tree":
                from exilelens.tree.ranking import rescore_tree_results

                self._last_analysis = rescore_tree_results(self._last_analysis, profile)
            else:
                self._last_analysis = rescore_analysis(self._last_analysis, profile)
            self.analysis_finished.emit(self._last_analysis)

    def cancel_build_analysis(self) -> None:
        """Module switched off: drop queued and resumable analysis work and cancel the running one."""
        self.lane.scheduler.discard_queued_analysis()
        self._analysis_resume = None
        self._analysis_cancelled = True
        self.lane.request_yield()

    def detach_tracked_loader(self) -> TrackedTreeLoader | None:
        """Give the loader up without stopping it: the caller shuts it down. The next use creates a new one."""
        loader, self._tracked_loader = self._tracked_loader, None
        return loader

    def shutdown_tracked_loader(self) -> None:
        loader = self.detach_tracked_loader()
        if loader is not None:
            loader.shutdown()

    # --- public API (forwarded by EvaluationController) -----------------------------------------------------

    def tracked_snapshot(self):
        if self.tracked_tree_source is not None:
            return self.tracked_tree_source.passive_tree_snapshot
        return self.tree_view_model.snapshot

    def _ensure_tracked_loader(self) -> TrackedTreeLoader:
        if self._tracked_loader is None:
            config = PobConfig(pob_path=Path(self.settings.pob_path))
            self._tracked_loader = TrackedTreeLoader(config)
        return self._tracked_loader

    def on_analysis_progress(self, payload: object) -> None:
        if isinstance(payload, dict):
            kind = str(payload.get("kind") or "analysis")
            title = "Tree Analysis" if kind.startswith("tree") else "Analyze Build"
            progress_kind = "tree" if kind.startswith("tree") else "analysis"
            self.progress.emit(progress_kind, payload, module=progress_kind.upper(), title=title)
        self.analysis_progress.emit(payload)

    def reload_tracked_tree(
        self,
        *,
        build_path: str | None = None,
        tree_set_id: str | None = None,
        refresh_sets_only: bool = False,
    ) -> None:
        if not is_enabled(FeatureModule.TREE_TOOLS):
            return
        path = (build_path or self.settings.tracked_build_path or self._build.build_info.path or "").strip()
        if not path:
            self._tracked_tree_error = "Select a tracked build first."
            self.tracked_tree_error.emit(self._tracked_tree_error)
            return
        self._tracked_tree_loading = True
        self._tracked_tree_error = ""
        try:
            loader = self._ensure_tracked_loader()
            context = self._build.build_info.context or self.settings.context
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
        if not require_module(FeatureModule.BUILD_ANALYSIS, message="Build Analysis is disabled in current module preset.", state_message=self.state_message):
            return None
        if not self._build.build_info.is_ready:
            self.state_message.emit("No build loaded — select a build from the tray menu.")
            return None
        request_id = self.lane.next_request_id()
        request = AnalysisRequest(
            request_id=request_id,
            baseline_generation=self._build.baseline_generation,
            profile=self.settings.value_profile,
            slot=slot,
            defence_probes=defence_probes,
        )
        self._analysis_resume = request
        self._analysis_cancelled = False
        self.analysis_started.emit(request_id)
        if slot is None:
            self.build_analysis_started.emit(request_id)
        self.progress.track("analysis", module="BUILD_ANALYSIS", title="Analyze Build", request_id=request_id)
        self.lane.scheduler.submit(request)
        return request_id

    def submit_tree_analysis(
        self,
        *,
        max_points: int = 3,
        scope: str = "frontier",
        node_ids: list[int] | None = None,
        task: str = "tree",
    ) -> int | None:
        if not require_module(FeatureModule.TREE_TOOLS, message="Tree Tools are disabled in current module preset.", state_message=self.state_message):
            return None
        if not self._build.build_info.is_ready:
            self.state_message.emit("No build loaded — select a build from the tray menu.")
            return None
        request_id = self.lane.next_request_id()
        self._analysis_cancelled = False
        kind = self._tree_request_kind(task=task, scope=scope, node_ids=node_ids)
        request = AnalysisRequest(
            request_id=request_id,
            baseline_generation=self._build.baseline_generation,
            profile=self.settings.value_profile,
            kind=kind,
            task=task,
            max_points=max_points,
            scope=scope,
            node_ids=node_ids,
        )
        if task != "tree_snapshot" and scope != "weapon_sets":
            if node_ids:
                self.tree_view_model.mark_pending(node_ids)
            elif self.tree_view_model._frontier_valid:
                self.tree_view_model.mark_pending(self.tree_view_model._frontier_valid)
        self._analysis_resume = request
        self.analysis_started.emit(request_id)
        title = "Tree Snapshot" if task == "tree_snapshot" else "Tree Analysis"
        self.progress.track("tree", module="TREE_TOOLS", title=title, request_id=request_id)
        self.lane.scheduler.submit(request)
        return request_id

    def submit_tree_snapshot(self) -> int | None:
        return self.submit_tree_analysis(scope="snapshot", task="tree_snapshot")

    def cancel_tree_analysis(self) -> None:
        self._analysis_cancelled = True
        self._analysis_resume = None
        self.lane.request_yield()

    def on_analysis_finished(self, request_id: int, payload: object, error: Exception | None) -> None:
        self.lane.complete_request(request_id)

        if error is not None:
            self.analysis_error.emit(str(error))
            self.progress.finish("analysis", status=OperationStatus.FAILED, detail=str(error))
            self.progress.finish("tree", status=OperationStatus.FAILED, detail=str(error))
            return
        if not isinstance(payload, dict):
            return
        if payload.get("status") == "yielded":
            if self._analysis_cancelled:
                self._analysis_cancelled = False
                self._analysis_resume = None
                self.analysis_error.emit("Tree analysis cancelled")
                self.progress.finish("tree", status=OperationStatus.CANCELLED)
                self.progress.finish("analysis", status=OperationStatus.CANCELLED)
            return
        meta = payload.get("request_meta") or {}
        if meta.get("baseline_generation", self._build.baseline_generation) != self._build.baseline_generation:
            self.analysis_stale.emit()
            return
        if payload.get("kind") == "tree_weapon_sets":
            # One node's values per weapon set: a side result, not an analysis (keeps the last analysis intact).
            self._analysis_resume = None
            self.tree_view_model.ingest_weapon_set_values(payload)
            self.progress.finish("tree", status=OperationStatus.COMPLETE)
            self.analysis_finished.emit(payload)
            return
        baseline = payload.get("baseline") or {}
        self._build.note_analysis_tree_set(payload.get("tree_set") or {}, baseline.get("tree_set"))
        self._last_analysis = payload
        self._analysis_generation = self._build.baseline_generation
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
            self.progress.finish("tree", status=OperationStatus.COMPLETE)
        else:
            self.progress.finish("analysis", status=OperationStatus.COMPLETE)
        self.analysis_finished.emit(payload)

    def last_analysis(self) -> dict[str, Any] | None:
        return self._last_analysis

    def search_intent_for_slot(self, slot: str) -> dict[str, Any] | None:
        analysis = self._last_analysis
        if not analysis:
            return None
        for row in analysis.get("slots") or []:
            if row.get("product_slot") == slot or row.get("pob_slot") == slot:
                return row.get("search_intent")
        return None
