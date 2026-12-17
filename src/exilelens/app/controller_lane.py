"""Shared infrastructure of the EvaluationController feature collaborators.

``PobLane`` is the ONE PoB work lane of the application: the PoB engine handle, the worker that runs on its own
QThread, the bounded scheduler in front of it and the request-id counter every feature draws from. PoB is
single-threaded, so every feature submits its work here; there is never a second lane.

``ProgressTracker`` maps a feature's progress "kind" (analysis, tree, market, gear ...) to the operation it
started on the shared ``OperationProgressHub``.
"""

from __future__ import annotations

from typing import Any, Callable

from PySide6.QtCore import QThread

from exilelens.app.controller_worker import _EvaluationWorker
from exilelens.app.heartbeat import HeartbeatState
from exilelens.app.modules.registry import FeatureModule, is_enabled
from exilelens.app.progress import OperationProgressHub, OperationStatus
from exilelens.app.scheduler import BoundedEvaluationScheduler
from exilelens.engine import Engine


def pob_head_hint() -> str:
    """Short form of the PoB revision this build of ExileLens supports."""
    from exilelens import SUPPORTED_POB_HEAD

    return SUPPORTED_POB_HEAD[:12]


def require_module(module: FeatureModule, *, message: str, state_message: Any) -> bool:
    """True when ``module`` is enabled; otherwise reports ``message`` on ``state_message`` (a Qt signal)."""
    if is_enabled(module):
        return True
    state_message.emit(message)
    return False


class PobLane:
    """The single PoB lane: engine, worker thread, scheduler and request ids, shared by every feature.

    Owns: ``engine``, ``worker``, ``thread``, ``scheduler``, the request-id counter, the pending request id, the
    worker generation, the heartbeat state, the shutdown flag and the "one crash recovery per healthy load" flag.
    """

    def __init__(self) -> None:
        self.engine: Engine | None = None
        self.worker = _EvaluationWorker()
        self.thread = QThread()
        self.worker.moveToThread(self.thread)
        self.heartbeat_state = HeartbeatState()
        self.scheduler = BoundedEvaluationScheduler(self.dispatch)
        self.worker.yield_probe = lambda: self.scheduler.yield_requested
        self._request_id = 0
        self._pending_request_id: int | None = None
        self._worker_generation = 0
        #: Set once the application shuts down; late results and new background work are then ignored.
        self.shutting_down = False
        #: One automatic worker restart per healthy build load (cleared when a baseline is applied).
        self.recovery_attempted = False

    # --- request ids -------------------------------------------------------------------------------------

    @property
    def request_id(self) -> int:
        """The last request id handed out."""
        return self._request_id

    def next_request_id(self) -> int:
        self._request_id += 1
        return self._request_id

    def raise_request_id(self, request_id: int) -> None:
        """An id allocated elsewhere (a Shift+C capture) was adopted: never hand it out again."""
        if request_id > self._request_id:
            self._request_id = request_id

    # --- pending request / worker generation -------------------------------------------------------------

    @property
    def pending_request_id(self) -> int | None:
        return self._pending_request_id

    def mark_pending(self, request_id: int | None) -> None:
        self._pending_request_id = request_id

    def sync_pending_request_id(self) -> None:
        pending = self.scheduler.pending
        if pending is None and self.scheduler.active is None:
            self._pending_request_id = None
        elif pending is not None:
            self._pending_request_id = pending.request_id
        elif self.scheduler.active is not None:
            self._pending_request_id = self.scheduler.active.request_id

    @property
    def worker_generation(self) -> int:
        return self._worker_generation

    def bump_worker_generation(self) -> None:
        self._worker_generation += 1

    # --- scheduler / worker --------------------------------------------------------------------------------

    def complete_request(self, request_id: int) -> None:
        """Release the lane for a finished request (the active one, or a queued one dropped by id)."""
        active = self.scheduler.active
        if active is not None and getattr(active, "request_id", None) == request_id:
            self.scheduler.complete(active)
        else:
            self.scheduler.complete_by_id(request_id)

    def request_yield(self) -> None:
        self.worker.request_yield()

    def invalidate_baseline_caches(self) -> None:
        self.worker.invalidate_baseline_caches()

    def dispatch(self, request: Any) -> None:
        """Scheduler callback: hand one request to the worker thread."""
        self._pending_request_id = request.request_id
        kind = str(getattr(request, "kind", "gameplay"))
        if kind == "baseline":
            self.worker.reload_baseline.emit(request)
            return
        if kind == "prewarm":
            self.worker.prewarm.emit(request)
            return
        if kind == "market_capture":
            self.worker.market_capture_eval.emit(request)
            return
        if kind == "upgrade_path":
            self.worker.upgrade_path.emit(request)
            return
        if kind == "build_decomp":
            self.worker.build_decomp.emit(request)
            return
        if kind == "weapon_sets":
            self.worker.weapon_sets.emit(request)
            return
        if kind == "upgrade_search":
            self.worker.upgrade_search.emit(request)
            return
        if kind == "upgrade_recheck":
            self.worker.upgrade_recheck.emit(request)
            return
        if kind == "market":
            self.worker.market_search.emit(request)
            return
        if kind == "gear":
            self.worker.gear_optimization.emit(request)
            return
        if kind != "gameplay":
            self.worker.analyze.emit(request)
            return
        self.heartbeat_state.note_eval_started(request.request_id)
        self.worker.evaluate.emit(request)


class ProgressTracker:
    """One progress operation per feature kind on the shared progress hub."""

    def __init__(self, hub: OperationProgressHub) -> None:
        self._hub = hub
        self._by_kind: dict[str, str] = {}

    def track(self, kind: str, *, module: str, title: str, request_id: int) -> str:
        op = self._hub.begin(module=module, title=title, operation_id=f"{kind}-{request_id}", cancellable=True)
        self._by_kind[kind] = op.operation_id
        return op.operation_id

    def emit(self, kind: str, payload: dict[str, Any], *, module: str, title: str) -> None:
        op_id = self._by_kind.get(kind)
        if not op_id:
            return
        self._hub.update_from_payload(op_id, payload, module=module, title=title)

    def finish(self, kind: str, *, status: OperationStatus = OperationStatus.COMPLETE, detail: str = "") -> None:
        op_id = self._by_kind.pop(kind, None)
        if op_id:
            self._hub.finish(op_id, status=status, detail=detail)


def forward(attr: str, function: Callable[..., Any]) -> Callable[..., Any]:
    """A facade method that delegates to ``getattr(self, attr).<function name>``.

    ``inspect.signature`` and ``help`` of the facade method show the collaborator method's signature.
    """
    import functools

    name = function.__name__

    @functools.wraps(function)
    def method(self: Any, *args: Any, **kwargs: Any) -> Any:
        return getattr(getattr(self, attr), name)(*args, **kwargs)

    return method


def forward_property(attr: str, name: str, doc: str | None = None) -> property:
    """A read-only facade property that reads ``getattr(self, attr).<name>``."""

    def getter(self: Any) -> Any:
        return getattr(getattr(self, attr), name)

    return property(getter, doc=doc)
