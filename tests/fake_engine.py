"""The one fake of ``exilelens.engine.Engine`` for controller, worker and Item Check tests.

Its public interface is the engine's: ``tests/test_fake_engine_contract.py`` compares every signature, so a changed engine
fails there instead of leaving the tests green against an interface that no longer exists. Load bookkeeping (source, revision,
generation, what a failed load forgets) follows the engine; what PoB would calculate is small fixed data, or the answers of a
real bridge when built with ``FakeEngine.replaying_bridge()``.

``_call`` is missing on purpose: the app treats an engine that has it as one that can make native report passes
(``hasattr(engine, "_call")``). A test about those sets it on its instance.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from exilelens import worker
from exilelens.build_source import BuildSource, read_build_source
from exilelens.build_sources import (
    BuildRevision,
    BuildSource as BuildOrigin,
    BuildSourceRef,
    LocalPobBuildSource,
    PobEngineInput,
    local_input_from_snapshot,
)
from exilelens.errors import BuildParseFailed, RestoreFailed
from tests import bridge_recording

#: What a held call waits for at most before the test fails.
HOLD_TIMEOUT_S = 10.0


class FakeEngine:
    #: Public names the engine does not have: how a test steers the fake and what it can ask afterwards.
    TEST_CONTROLS = frozenset({
        "TEST_CONTROLS", "replaying_bridge", "boot_gate", "start_error", "start_threads", "shut_down", "killed",
        "hold", "entered", "reject", "load_error", "load_calls", "load_threads", "active_loadout", "calls",
        "evaluate_error", "finalize_calls", "restore_error", "invalidate_calls", "bridge_answers", "bridge_edits",
    })

    #: Set on the class: holds ``start`` of every engine created meanwhile (a replacement worker's boot).
    boot_gate: threading.Event | None = None

    def __init__(self, config: Any = None, *, use_subprocess: bool = False) -> None:
        self.config = config
        self.use_subprocess = use_subprocess
        # What the engine reports about the loaded build.
        self.loaded_source: BuildSource | None = None
        self.loaded_source_ref: BuildSourceRef | None = None
        self.loaded_revision: BuildRevision | None = None
        self.source_generation = 0
        self.last_load_reloaded = False
        self.reload_count = 0
        self._ready_context: str | None = None
        # Boot.
        self.start_error: Exception | None = None
        self.start_threads: list[str] = []
        self.shut_down = False
        self.killed = False
        # Loads: ``hold`` blocks one until released, on whichever thread calls it; ``reject`` holds sha256 values.
        self.hold: threading.Event | None = None
        self.entered = threading.Event()
        self.reject: set[str] = set()
        self.load_error: Exception | None = None
        self.load_calls: list[str] = []
        self.load_threads: list[str] = []
        self.active_loadout = "Default"
        #: ``name:argument:thread`` of every identity switch.
        self.calls: list[str] = []
        # Evaluation.
        self.evaluate_error: Exception | None = None
        self.restore_error: Exception | None = None
        self.finalize_calls = 0
        self.invalidate_calls = 0
        #: ``None``, or which recorded bridge answer each method replays (see ``replaying_bridge``).
        self.bridge_answers: dict[str, str] | None = None
        #: Changes to make to a method's recorded answer before it is decorated.
        self.bridge_edits: dict[str, Callable[[Any], None]] = {}

    @classmethod
    def replaying_bridge(cls) -> FakeEngine:
        """Answer the Item Check calls with the recorded PoB answers, decorated by the real ``worker.decorate_*``."""
        engine = cls()
        engine.bridge_answers = {}
        engine._call = lambda method, params=None: engine._replay(method)  # type: ignore[attr-defined]
        return engine

    def _replay(self, method: str) -> Any:
        name = (self.bridge_answers or {}).get(method, method)
        if self.bridge_answers is None or name not in bridge_recording.names():
            raise AssertionError(f"FakeEngine has no answer for {name}: override the method, or record it (tests/bridge_recording.py)")
        answer = bridge_recording.replay(name)
        if method in self.bridge_edits:
            self.bridge_edits[method](answer)
        return answer

    def _evaluate(self, method: str, error: Exception | None = None) -> Any:
        """One transaction: a failed restore forgets the build, as the engine's ``_guard_restore`` does."""
        try:
            if error is not None:
                raise error
            return self._replay(method)
        except RestoreFailed:
            self.invalidate_build()
            raise

    # --- process ---------------------------------------------------------------------------------------------------------

    def pob_updated_on_disk(self) -> bool:
        return False

    def start(self) -> None:
        self.start_threads.append(threading.current_thread().name)
        gate = type(self).boot_gate
        if gate is not None:
            assert gate.wait(HOLD_TIMEOUT_S), "test never released the held engine boot"
        if self.start_error is not None:
            raise self.start_error

    def kill(self) -> None:
        self.killed = True

    def shutdown(self) -> None:
        self.shut_down = True
        self._forget_build()

    def worker_diagnostics(self) -> dict[str, Any]:
        return {"pid": None, "stderr_tail": []}

    def ping(self) -> dict[str, Any]:
        return {"pong": True, "healthy": True, "loaded": self.loaded_source is not None}

    def engine_info(self) -> dict[str, Any]:
        return {"loaded": self.loaded_source is not None, "healthy": True, "slots": []}

    # --- build -----------------------------------------------------------------------------------------------------------

    def load_build(
        self, path: str | Path, context: str = "MAP", *, source: BuildSource | None = None,
    ) -> dict[str, Any]:
        resolved = str(Path(path).resolve())
        if source is None or source.path != resolved:
            source = read_build_source(resolved)
        return self.load_prepared_input(local_input_from_snapshot(source), context=context)

    def load_source(self, source: BuildOrigin, context: str = "MAP") -> dict[str, Any]:
        return self.load_prepared_input(source.prepare_engine_input(), context=context)

    def load_prepared_input(self, engine_input: PobEngineInput, context: str = "MAP") -> dict[str, Any]:
        snapshot = engine_input.local_snapshot
        assert snapshot is not None, "only local builds are faked"
        self.load_threads.append(threading.current_thread().name)
        self.load_calls.append(snapshot.sha256)
        self.entered.set()
        if self.hold is not None:
            assert self.hold.wait(HOLD_TIMEOUT_S), "test never released the held load"
        error = self.load_error
        if error is None and snapshot.sha256 in self.reject:
            error = BuildParseFailed("worker rejected build")
        if error is not None:
            self._forget_build()
            raise error
        self.loaded_source = snapshot
        self.loaded_source_ref = engine_input.source_ref
        self.loaded_revision = engine_input.revision
        self._ready_context = context
        self.last_load_reloaded = True
        self.source_generation += 1
        self.reload_count += 1
        if self.bridge_answers is not None:
            return worker.decorate_build_result(self._replay("load_build"))
        return {"build": {"name": Path(snapshot.path).stem}}

    def acknowledge_unchanged_source(self, source: BuildSource) -> bool:
        loaded, revision = self.loaded_source, self.loaded_revision
        if loaded is None or revision is None or (loaded.path, loaded.sha256) != (source.path, source.sha256):
            return False
        self.loaded_source = source
        self.loaded_revision = BuildRevision(revision.token, f"{source.mtime_ns}:{source.size}")
        self.last_load_reloaded = False
        return True

    def ensure_build_ready(self, path: str | Path, context: str = "MAP") -> dict[str, Any]:
        return self.ensure_source_ready(LocalPobBuildSource(path), context=context)

    def ensure_source_ready(self, source: BuildOrigin, context: str = "MAP") -> dict[str, Any]:
        loaded = self.loaded_revision
        if loaded is not None and self.loaded_source_ref == source.ref and self._ready_context == context:
            current = source.current_revision()
            if current is None or current.freshness_token == loaded.freshness_token:
                self.last_load_reloaded = False
                return self.get_build_info()
        return self.load_source(source, context=context)

    def invalidate_build(self) -> None:
        self.invalidate_calls += 1
        self._forget_build()

    def _forget_build(self) -> None:
        self.loaded_source = None
        self.loaded_source_ref = None
        self.loaded_revision = None

    def get_build_info(self) -> dict[str, Any]:
        if self.bridge_answers is not None:
            return worker.decorate_build_result(self._replay("get_build_info"))
        return {"name": Path(self.loaded_source.path).stem} if self.loaded_source else {}

    def get_metrics(self, context: str | None = None) -> dict[str, Any]:
        if self.bridge_answers is not None:
            return worker.decorate_metrics(self._replay("get_metrics"))
        sha = self.loaded_source.short_sha if self.loaded_source else ""
        return {"fingerprint": {"build": sha}, "fingerprint_hash": f"fp-{sha}", "raw": {"Life": 1}}

    def get_equipment(self) -> dict[str, Any]:
        return self._replay("get_equipment") if self.bridge_answers is not None else {"equipment": []}

    def apply_live_equipment(self, equipment: list[dict[str, Any]]) -> dict[str, Any]:
        return worker.decorate_build_result(self._replay("apply_live_equipment"))

    def list_loadouts(self) -> dict[str, Any]:
        return {"loadouts": [{"name": "Default"}, {"name": "Boss"}], "active": self.active_loadout}

    def list_item_sets(self) -> dict[str, Any]:
        return {"item_sets": [{"id": "1", "title": "Default"}], "active_id": "1"}

    def list_tree_sets(self) -> dict[str, Any]:
        return self._replay("list_tree_sets")

    def set_active_loadout(self, name: str) -> dict[str, Any]:
        self.calls.append(f"set_active_loadout:{name}:{threading.current_thread().name}")
        self.active_loadout = name
        return {}

    def set_active_item_set(self, item_set_id: str | int) -> dict[str, Any]:
        self.calls.append(f"set_active_item_set:{item_set_id}")
        return {}

    def set_active_tree_set(self, tree_set_id: str | int) -> dict[str, Any]:
        self.calls.append(f"set_active_tree_set:{tree_set_id}")
        return {}

    # --- items -----------------------------------------------------------------------------------------------------------

    def parse_item(self, item_raw: str) -> dict[str, Any]:
        return self._replay("parse_item")

    def resolve_compatible_slots(self, item_raw: str, *, weapon_set: int | None = None) -> dict[str, Any]:
        return self._replay("resolve_compatible_slots")

    def evaluate_candidate(
        self, slot: str, item_raw: str, *, context: str | None = None, test_fault: str | None = None,
        component_keys: list[str] | None = None, weapon_set: int | None = None,
    ) -> dict[str, Any]:
        return worker.decorate_evaluation(self._evaluate("evaluate_candidate", self.evaluate_error))

    def evaluate_item_slots(
        self, slots: list[str], item_raw: str, *, context: str | None = None, component_keys: list[str] | None = None,
        defer_restore: bool = False, test_fault: str | None = None, baseline_overrides: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        raw = self._evaluate("evaluate_item_slots_deferred" if defer_restore else "evaluate_item_slots", self.evaluate_error)
        return worker.decorate_item_slot_evaluation(raw)

    def evaluate_item_variants(
        self, slots: list[str], item_raws: list[str], *, context: str | None = None,
        component_keys: list[str] | None = None, baseline_overrides: dict[str, str] | None = None,
        test_fault: str | None = None,
    ) -> list[dict[str, Any]]:
        return worker.decorate_item_variant_evaluation(self._evaluate("evaluate_item_variants", self.evaluate_error))

    def finalize_transaction(self) -> dict[str, Any]:
        self.finalize_calls += 1
        if self.bridge_answers is None and self.restore_error is None:
            return {"status": "IDLE"}
        return worker.decorate_restored_block(self._evaluate("finalize_transaction", self.restore_error))

    def evaluate_slot_cleared(self, slot: str, *, context: str | None = None) -> dict[str, Any]:
        return worker.decorate_slot_cleared(self._evaluate("evaluate_slot_cleared", self.evaluate_error))

    def evaluate_gear_plan(
        self, replacements: list[dict[str, Any]], *, context: str | None = None,
    ) -> dict[str, Any]:
        return worker.decorate_gear_plan_evaluation(self._evaluate("evaluate_gear_plan", self.evaluate_error))

    # --- effects, trade weights, tree: no fixed answer; a test that needs one overrides the method -----------------------

    def list_calculable_effects(
        self, *, indices: list[int] | None = None, max_effects: int = 8, force_cache_miss: bool = False,
        malformed_cache: bool = False, weapon_set: int | None = None,
    ) -> dict[str, Any]:
        return self._replay("list_calculable_effects")

    def read_effect_metrics(
        self, reference: dict[str, Any] | Any, *, force_cache_miss: bool = False, malformed_cache: bool = False,
        malformed_fallback: bool = False, weapon_set: int | None = None,
    ) -> dict[str, Any]:
        return worker.decorate_contextual_effect_result(self._evaluate("read_effect_metrics", self.evaluate_error))

    def get_weapon_set_context(self) -> dict[str, Any]:
        return self._replay("get_weapon_set_context")

    def weapon_set_view(self, weapon_set: int | None) -> dict[str, Any]:
        self.calls.append(f"weapon_set_view:{weapon_set}")
        return self._replay("weapon_set_view")

    def evaluate_effect_candidate(
        self, reference: dict[str, Any] | Any, *, weapon_set: int, physical_slot: str, item_raw: str,
        test_fault: str | None = None,
    ) -> dict[str, Any]:
        return worker.decorate_contextual_effect_result(self._evaluate("evaluate_effect_candidate", self.evaluate_error))

    def trade_weights(
        self, slot: str, *, stat_weights: list[dict[str, Any]] | None = None,
        required_mods: list[dict[str, Any]] | None = None, include_corrupted: bool = False, include_runes: bool = False,
        include_mirrored: bool = False, jewel_type: str | None = None, max_level: int | None = None,
        axis_capture: bool = True,
    ) -> dict[str, Any]:
        return self._evaluate("trade_weights", self.evaluate_error)

    def get_tree_snapshot(self) -> dict[str, Any]:
        return self._replay("get_tree_snapshot")

    def evaluate_tree_path(
        self, node_ids: list[int], *, target_id: int | None = None, context: str | None = None,
        alloc_mode: int | None = None,
    ) -> dict[str, Any]:
        return self._evaluate("evaluate_tree_path", self.evaluate_error)

    def __enter__(self) -> FakeEngine:
        self.start()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        self.shutdown()
        return False
