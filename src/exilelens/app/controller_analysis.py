"""Build Analysis and tree tools of EvaluationController: tracked tree loading / tree sets, tree
overlay mode and calibration generation, build / slot / tree analysis requests and results.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from exilelens.config import PobConfig
from exilelens.app.modules.registry import FeatureModule, is_enabled
from exilelens.app.progress import OperationStatus
from exilelens.analysis.actionable import diff_actionable
from exilelens.items.build_context import snapshot_intelligence
from exilelens.tree.tracked_loader import TrackedTreeLoader

from exilelens.app.controller_worker import (
    AnalysisRequest,
)


class AnalysisMixin:
    """EvaluationController methods: Analysis (controller_analysis).

    Mixin only: all state lives on the EvaluationController instance (set up in its __init__) and
    all Qt signals are declared on EvaluationController itself.
    """

    def current_build_priorities(self) -> Any:
        """Build priorities of the last Analyze Build, only while it still matches the current baseline."""
        analysis = self._last_analysis
        if analysis and self._analysis_generation == self._baseline_generation and analysis.get("build_priorities"):
            return analysis.get("build_priorities")
        return None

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
        request_id = self.lane.next_request_id()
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
        if not self._require_module(FeatureModule.TREE_TOOLS, message="Tree Tools are disabled in current module preset."):
            return None
        if not self.build_info.is_ready:
            self.state_message.emit("No build loaded — select a build from the tray menu.")
            return None
        request_id = self.lane.next_request_id()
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
        self.progress.track("tree", module="TREE_TOOLS", title=title, request_id=request_id)
        self.lane.scheduler.submit(request)
        return request_id

    def submit_tree_snapshot(self) -> int | None:
        return self.submit_tree_analysis(scope="snapshot", task="tree_snapshot")

    def cancel_tree_analysis(self) -> None:
        self._analysis_cancelled = True
        self._analysis_resume = None
        self.lane.request_yield()

    def _on_analysis_finished(self, request_id: int, payload: object, error: Exception | None) -> None:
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
