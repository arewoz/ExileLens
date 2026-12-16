"""Passive tree per weapon set: set caption and point pool (P1), set marks (P2), node values per set (P3)."""

from __future__ import annotations

from typing import Any

import pytest

from exilelens.errors import EngineError, RestoreFailed
from exilelens.items.value_profiles import ValueProfile
from exilelens.tree.build_path import build_path_from_snapshot
from exilelens.tree.models import TreeBaseline, snapshot_from_payload
from exilelens.tree.overlay_frame import compose_overlay_frame
from exilelens.tree.overlay_mode import OverlayMode
from exilelens.tree.transform import TreeScreenTransform
from exilelens.tree.view_model import TreeCoachViewModel
from exilelens.tree.weapon_set_values import (
    evaluate_node_per_weapon_set,
    pool_line,
    tree_set_caption,
    weapon_set_mark,
    weapon_set_pool,
    weapon_set_value_lines,
)

pytestmark = pytest.mark.itemcheck

_BASELINE = {
    "build_path": "b.xml", "build_name": "b", "loadout": "Default", "tree_set": "Default", "item_set": "1",
    "context": "MAP", "profile": "BALANCED", "generation": 4, "fingerprint": "fp-1", "tree_fingerprint": "tree-1",
}


def _node(node_id: int, kind: str, *, allocated: bool, neighbors: list[int], x: float, alloc_mode: int = 0) -> dict:
    return {
        "id": node_id, "name": f"n{node_id}", "type": kind, "allocated": allocated, "neighbors": neighbors,
        "x": x, "y": 0.0, "support": "SUPPORTED", "alloc_mode": alloc_mode,
    }


def _payload(*, set_nodes: bool = True, weapon_sets: dict | None = None) -> dict:
    stats: dict[str, Any] = {}
    if weapon_sets is not False:
        stats["weapon_sets"] = weapon_sets or {"count": 2, "calc_weapon_set": 1, "points_max": 24, "used": [1, 2, 0]}
    return {
        "baseline": dict(_BASELINE),
        "nodes": [
            _node(1, "CLASS_START", allocated=True, neighbors=[2], x=0.0),
            _node(2, "SMALL", allocated=True, neighbors=[1, 3, 6], x=1.0),
            _node(3, "SMALL", allocated=True, neighbors=[2, 4], x=2.0, alloc_mode=2 if set_nodes else 0),
            _node(4, "NOTABLE", allocated=set_nodes, neighbors=[3, 5], x=3.0, alloc_mode=2 if set_nodes else 0),
            _node(5, "NOTABLE", allocated=False, neighbors=[4], x=4.0),
            _node(6, "NOTABLE", allocated=set_nodes, neighbors=[2], x=5.0, alloc_mode=1 if set_nodes else 0),
            _node(7, "NOTABLE", allocated=False, neighbors=[6], x=6.0),
        ],
        "edges": [[1, 2], [2, 3], [3, 4], [4, 5], [2, 6], [6, 7]],
        "tree_set": {"index": 0, "title": "Default"},
        "stats": stats,
    }


def _snapshot(**kwargs: Any):
    return snapshot_from_payload(_payload(**kwargs), baseline=TreeBaseline(**_BASELINE))


def _model(**kwargs: Any) -> TreeCoachViewModel:
    model = TreeCoachViewModel(profile="BALANCED")
    model.ingest_graph_payload(_payload(**kwargs))
    return model


# --- P1: caption and pool ----------------------------------------------------------------------------------------


def test_pool_reads_the_bridge_counts_per_set() -> None:
    pool = weapon_set_pool(_snapshot())
    assert pool == {
        "count": 2,
        "calc_weapon_set": 1,
        "points_max": 24,
        "sets": [
            {"weapon_set": 1, "used": 1, "free": 23},
            {"weapon_set": 2, "used": 2, "free": 22},
        ],
    }
    assert pool_line(_snapshot()) == "Weapon set points: I 1/24 · II 2/24"


def test_pool_is_none_without_bridge_counts() -> None:
    assert weapon_set_pool(_snapshot(weapon_sets=False)) is None
    assert weapon_set_pool(None) is None


def test_caption_names_the_main_skill_set_only_when_the_build_has_set_passives() -> None:
    assert tree_set_caption(_snapshot()) == "Values for weapon set I (main skill)"
    second = _snapshot(weapon_sets={"count": 3, "calc_weapon_set": 2, "points_max": 24, "used": [1, 2, 0]})
    assert tree_set_caption(second) == "Values for weapon set II (main skill)"
    assert tree_set_caption(_snapshot(set_nodes=False)) == ""
    assert pool_line(_snapshot(set_nodes=False)) == ""


def test_view_model_exposes_caption_and_pool_line() -> None:
    model = _model()
    assert model.weapon_set_caption() == "Values for weapon set I (main skill)"
    assert model.weapon_set_pool_line() == "Weapon set points: I 1/24 · II 2/24"


# --- P2: marks ---------------------------------------------------------------------------------------------------


def test_presentation_marks_allocated_set_nodes_only() -> None:
    model = _model()
    assert model.presentation(4).weapon_set == 2
    assert model.presentation(6).weapon_set == 1
    assert model.presentation(2).weapon_set == 0
    assert model.presentation(5).weapon_set == 0  # unallocated
    assert model.selected_detail(4)["weapon_set"] == 2
    assert weapon_set_mark(2) == "set II"
    assert weapon_set_mark(0) == ""


def test_build_path_and_overlay_markers_carry_the_set() -> None:
    snapshot = _snapshot()
    path = build_path_from_snapshot(snapshot)
    marks = {node.node_id: node.weapon_set for node in path.nodes}
    assert marks[4] == 2 and marks[6] == 1 and marks[2] == 0
    frame = compose_overlay_frame(
        snapshot=snapshot,
        transform=TreeScreenTransform(a=1.0, b=0.0, c=0.0, d=1.0, tx=0.0, ty=0.0),
        mode=OverlayMode.BUILD_PATH,
        baseline_generation=4,
        calibration_status="CALIBRATED",
    )
    by_id = {marker.node_id: marker for marker in frame.markers}
    assert by_id[4].weapon_set == 2
    assert by_id[4].to_dict()["weapon_set"] == 2
    assert by_id[2].weapon_set == 0
    assert "weapon set passives marked I / II / III" in frame.status_line


def test_build_path_status_has_no_set_note_without_set_passives() -> None:
    frame = compose_overlay_frame(
        snapshot=_snapshot(set_nodes=False),
        transform=TreeScreenTransform(a=1.0, b=0.0, c=0.0, d=1.0, tx=0.0, ty=0.0),
        mode=OverlayMode.BUILD_PATH,
        baseline_generation=4,
        calibration_status="CALIBRATED",
    )
    assert "weapon set" not in frame.status_line


# --- P3: values per set ------------------------------------------------------------------------------------------


def _metrics(dps: float) -> dict[str, Any]:
    return {"CombinedDPS": dps, "TotalDPS": dps, "Life": 1000.0, "TotalEHP": 5000.0}


class _TreeEngine:
    def __init__(self, *, dps: dict[int, tuple[float, float]] | None = None) -> None:
        self.calls: list[str] = []
        self.dps = dps or {1: (100.0, 110.0), 2: (200.0, 260.0)}
        self.current: int | None = None
        self.fail_open: dict[int, Exception] = {}
        self.unavailable: set[int] = set()
        self.fail_eval: dict[int, Exception] = {}
        self.fail_close: dict[int, Exception] = {}
        self.invalidated = 0
        self.path = [5]

    def weapon_set_view(self, weapon_set: int | None) -> dict[str, Any]:
        self.calls.append(f"view:{weapon_set}")
        if weapon_set is None:
            number, self.current = self.current, None
            if number in self.fail_close:
                raise self.fail_close[number]
            return {"status": "OK", "pass": True}
        if weapon_set in self.fail_open:
            raise self.fail_open[weapon_set]
        if weapon_set in self.unavailable:
            return {"status": "UNAVAILABLE", "reason": "NOT_VALID_IN_CONTEXT", "activated": False}
        self.current = weapon_set
        return {"status": "OK", "activated": True, "opened": True}

    def get_build_info(self) -> dict[str, Any]:
        return {"build": {"main_skill": {"name": "Strike"}}}

    def get_metrics(self, *_args: Any) -> dict[str, Any]:
        return {"raw": _metrics(self.dps.get(self.current or 1, (0.0, 0.0))[0])}

    def evaluate_tree_path(
        self, node_ids: list[int], *, target_id: int | None = None, context: str | None = None,
        alloc_mode: int | None = None,
    ) -> dict[str, Any]:
        self.calls.append(f"tree:{alloc_mode}:{target_id}:{list(node_ids)}")
        if alloc_mode in self.fail_eval:
            raise self.fail_eval[alloc_mode]
        base, cand = self.dps[int(alloc_mode or 1)]
        return {
            "status": "VALID",
            "path": list(self.path),
            "cost": len(self.path),
            "baseline": {"metrics": _metrics(base)},
            "candidate": {"metrics": _metrics(cand)},
        }

    def invalidate_build(self) -> None:
        self.invalidated += 1


def _evaluate(engine: _TreeEngine, node_id: int = 5, **kwargs: Any) -> dict[str, Any]:
    return evaluate_node_per_weapon_set(engine, _snapshot(**kwargs), node_id, profile=ValueProfile.BALANCED)


def test_each_set_is_measured_inside_its_view_with_that_sets_points() -> None:
    engine = _TreeEngine()
    result = _evaluate(engine)
    assert engine.calls == [
        "view:1", "tree:1:5:[]", "view:None",
        "view:2", "tree:2:5:[]", "view:None",
    ]
    assert result["status"] == "OK"
    assert result["kind"] == "tree_weapon_sets"
    rows = {row["weapon_set"]: row for row in result["rows"]}
    assert rows[1]["status"] == rows[2]["status"] == "VALID"
    assert rows[2]["value"] > rows[1]["value"] > 0
    assert rows[1]["cost"] == 1 and rows[1]["free_points"] == 23 and rows[1]["fits_pool"] is True
    assert engine.invalidated == 0


def test_a_path_longer_than_the_free_set_points_is_flagged() -> None:
    engine = _TreeEngine()
    engine.path = list(range(100, 130))  # 30 points, 22 free in set II
    rows = {row["weapon_set"]: row for row in _evaluate(engine)["rows"]}
    assert rows[2]["fits_pool"] is False
    assert rows[2]["message"] == "Needs 30 weapon set points; 22 left."


def test_allocated_node_needs_no_pob_call() -> None:
    engine = _TreeEngine()
    result = _evaluate(engine, node_id=4)
    assert engine.calls == []
    assert [row["message"] for row in result["rows"]] == ["Allocated for set II."] * 2


def test_unavailable_set_is_reported_without_closing_a_view() -> None:
    engine = _TreeEngine()
    engine.unavailable = {2}
    rows = {row["weapon_set"]: row for row in _evaluate(engine)["rows"]}
    assert rows[2]["status"] == "UNAVAILABLE"
    assert engine.calls[-1] == "view:2"


def test_ordinary_error_closes_the_view_and_continues() -> None:
    engine = _TreeEngine()
    engine.fail_eval = {1: EngineError("CALC_FAILED", "boom")}
    result = _evaluate(engine)
    rows = {row["weapon_set"]: row for row in result["rows"]}
    assert rows[1]["status"] == "FAILED"
    assert rows[2]["status"] == "VALID"
    assert engine.calls[:3] == ["view:1", "tree:1:5:[]", "view:None"]
    assert engine.invalidated == 0


@pytest.mark.parametrize("where", ["open", "eval", "close"])
def test_broken_restore_reloads_the_build_and_skips_the_rest(where: str) -> None:
    engine = _TreeEngine()
    error = RestoreFailed("restore failed", {"reason": "X"})
    if where == "open":
        engine.fail_open = {1: error}
    elif where == "eval":
        engine.fail_eval = {1: error}
    else:
        engine.fail_close = {1: error}
    result = _evaluate(engine)
    rows = {row["weapon_set"]: row for row in result["rows"]}
    assert result["status"] == "FAILED"
    assert rows[2]["status"] == "SKIPPED"
    assert engine.invalidated == 1
    assert not any(call.startswith("view:2") for call in engine.calls)
    assert all("_broken" not in row for row in result["rows"])
    if where == "close":
        assert rows[1]["status"] == "VALID"  # measured before the close failed


def test_engine_without_views_is_unavailable() -> None:
    class _Old:
        pass

    result = evaluate_node_per_weapon_set(_Old(), _snapshot(), 5, profile=ValueProfile.BALANCED)
    assert result["status"] == "UNAVAILABLE"
    assert result["rows"] == []


def test_view_model_keeps_values_for_its_baseline_and_drops_them_on_a_new_one() -> None:
    model = _model()
    result = _evaluate(_TreeEngine())
    assert model.ingest_weapon_set_values(result) is True
    assert model.selected_detail(5)["weapon_set_values"] is result
    other = dict(result, baseline=dict(_BASELINE, fingerprint="fp-2"))
    assert model.ingest_weapon_set_values(other) is False
    changed = _payload()
    changed["baseline"] = dict(_BASELINE, fingerprint="fp-2")
    model.ingest_graph_payload(changed)
    assert model.weapon_set_values == {}


def test_value_lines_render_each_set() -> None:
    lines = weapon_set_value_lines(_evaluate(_TreeEngine()))
    assert lines[1] == "Values per weapon set (taken with that set's points):"
    assert lines[2].startswith("  Set I: +")
    assert "cost 1 (free 23)" in lines[2]
    assert lines[3].startswith("  Set II: +")
    assert weapon_set_value_lines(None) == []


# --- wiring: pipeline scope and controller -----------------------------------------------------------------------


def test_pipeline_weapon_sets_scope_measures_only_the_selected_node(monkeypatch) -> None:
    from exilelens.tree import pipeline

    engine = _TreeEngine()
    monkeypatch.setattr(pipeline, "load_tree_snapshot", lambda *_a, **_k: _snapshot())
    monkeypatch.setattr(pipeline, "primary_from_engine", lambda _engine: ("CombinedDPS", "high"))
    progress: list[dict] = []
    result = pipeline.analyze_tree(
        engine, build_path="b.xml", scope="weapon_sets", visible_node_ids=[5], generation=4,
        on_progress=progress.append,
    )
    assert result["kind"] == "tree_weapon_sets"
    assert result["scope"] == "weapon_sets"
    assert result["node_id"] == 5
    assert progress == [{"stage": "weapon_sets", "node_id": 5}]
    assert [call for call in engine.calls if call.startswith("tree:")] == ["tree:1:5:[]", "tree:2:5:[]"]


def test_controller_keeps_per_set_values_as_a_side_result() -> None:
    from types import SimpleNamespace

    from exilelens.app.controller_analysis import AnalysisFeature

    model = _model()
    emitted: list[dict] = []
    finished: list[str] = []
    fake = SimpleNamespace(
        lane=SimpleNamespace(complete_request=lambda _rid: None),
        _build=SimpleNamespace(baseline_generation=4),
        _last_analysis={"kind": "analysis", "slots": []},
        _analysis_resume=object(),
        _analysis_cancelled=False,
        tree_view_model=model,
        progress=SimpleNamespace(finish=lambda key, **_k: finished.append(key)),
        analysis_finished=SimpleNamespace(emit=emitted.append),
    )
    payload = _evaluate(_TreeEngine())
    payload["request_meta"] = {"request_id": 7, "baseline_generation": 4}
    AnalysisFeature.on_analysis_finished(fake, 7, payload, None)
    assert model.weapon_set_values[5] is payload
    assert fake._last_analysis == {"kind": "analysis", "slots": []}  # the last analysis stays
    assert fake._analysis_resume is None
    assert finished == ["tree"]
    assert emitted == [payload]


def test_weapon_sets_request_marks_nothing_pending(monkeypatch) -> None:
    from types import SimpleNamespace

    from exilelens.app import controller_analysis
    from exilelens.app.controller_analysis import AnalysisFeature

    model = _model()
    submitted: list = []
    fake = SimpleNamespace(
        state_message=SimpleNamespace(emit=lambda _m: None),
        _build=SimpleNamespace(build_info=SimpleNamespace(is_ready=True), baseline_generation=4),
        lane=SimpleNamespace(next_request_id=lambda: 3, scheduler=SimpleNamespace(submit=submitted.append)),
        settings=SimpleNamespace(value_profile="BALANCED"),
        tree_view_model=model,
        analysis_started=SimpleNamespace(emit=lambda _rid: None),
        progress=SimpleNamespace(track=lambda *_a, **_k: None),
        _tree_request_kind=lambda **kw: AnalysisFeature._tree_request_kind(None, **kw),
    )
    monkeypatch.setattr(controller_analysis, "require_module", lambda *_a, **_k: True)
    AnalysisFeature.submit_tree_analysis(fake, scope="weapon_sets", node_ids=[5])
    assert model.pending_ids == set()
    assert submitted[0].scope == "weapon_sets" and submitted[0].node_ids == [5]
