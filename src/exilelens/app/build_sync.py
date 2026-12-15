"""Local file observation only; all PoB mutations use the controller's baseline pipeline.

The UI thread owns requests and watch state. Reading/validating XML runs on a
short-lived reader thread, separate from the serialized PoB lane. Neither a read
nor a pending sync may change the baseline while another lane job is active.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Callable

from PySide6.QtCore import QFileSystemWatcher, QObject, QTimer, Signal

from exilelens.app.build_state import BUILD_LOAD_SUPERSEDED, BuildState
from exilelens.build_source import BuildSource, read_build_source
from exilelens.build_sources import BuildSourceKind

DESCRIPTION = "Reloads your build in ExileLens every time you save it in Path of Building."


def _signature(path: str) -> tuple[int, int, int, int] | None:
    try:
        stat = Path(path).stat()
        return stat.st_mtime_ns, stat.st_size, stat.st_ctime_ns, stat.st_ino
    except OSError:
        return None


class BuildSyncService(QObject):
    changed = Signal()
    _read_done = Signal(int, object, object)

    def __init__(self, controller, *, debounce_ms: int = 450, poll_ms: int = 500) -> None:
        super().__init__(controller)
        self.controller = controller
        self._gate: Callable[[], bool] = lambda: False
        self._debounce = debounce_ms / 1000
        self._path = ""
        self._epoch = 0
        self._serial = 0
        self._observed = None
        self._due = 0.0
        self._manual = False
        self._automatic = False
        self._monitoring = False
        self._reading = False
        self._ready: BuildSource | None = None
        self._inflight = False
        self._sync_path = ""
        self._closed = False
        self._message = ""
        self._last_synced = 0.0
        self._view = None
        self._watcher = QFileSystemWatcher(self)
        self._watcher.fileChanged.connect(self._file_event)
        self._watcher.directoryChanged.connect(self._directory_event)
        self._read_done.connect(self._read_finished)
        controller.build_changed.connect(lambda _info: self.refresh())
        controller.build_load_finished.connect(self._load_finished)
        self._timer = QTimer(self)
        self._timer.setInterval(poll_ms)
        self._timer.timeout.connect(self.refresh)
        self._timer.start()

    def set_gate(self, gate: Callable[[], bool]) -> None:
        """The existing locally verified signed capability accessor; never a network call."""
        self._gate = gate
        self.refresh()

    def _allowed(self) -> bool:
        try:
            return bool(self._gate())
        except Exception:
            return False

    def _local_path(self) -> str:
        info = self.controller.build_info
        ref = info.source_ref
        if ref is not None and ref.kind != BuildSourceKind.LOCAL_POB:
            return ""
        return str(Path(info.path).resolve()) if info.path else ""

    def status(self) -> dict:
        local = bool(self._local_path())
        allowed = self._allowed()
        reason = ""
        if not local:
            reason = "Automatic sync needs a build file saved by Path of Building. Choose one with Change build."
        elif not allowed:
            reason = (
                "Automatic sync is paused until a valid Supporter entitlement is available. Manual sync remains free."
                if self.controller.settings.automatic_pob_sync else
                "Optional Supporter benefit. Sync with PoB2 remains available for everyone."
            )
        return {
            "available": local and allowed,
            "enabled": self._monitoring,
            "opted_in": self.controller.settings.automatic_pob_sync,
            "reason": reason,
            "message": self._message,
            "last_synced": self._last_synced,
        }

    def _publish(self) -> None:
        view = self.status()
        if view != self._view:
            self._view = view
            self.changed.emit()

    def set_enabled(self, enabled: bool) -> bool:
        if enabled and not (self._local_path() and self._allowed()):
            return False
        from exilelens.app.settings import save_settings

        self.controller.settings.automatic_pob_sync = bool(enabled)
        save_settings(self.controller.settings)
        self.refresh()
        return True

    def request_manual(self) -> None:
        self.refresh()
        if not self._path or self._closed:
            return
        self._manual = True
        self._message = "Build changes detected — waiting to sync…"
        self._due = time.monotonic() + self._debounce
        self._publish()

    def _watch(self) -> None:
        wanted = set()
        if self._monitoring and self._path:
            path = Path(self._path)
            # Keep observing the directory across atomic replacement/deletion.
            if path.parent.is_dir():
                wanted.add(str(path.parent))
            if path.is_file():
                wanted.add(str(path))
        existing = set(self._watcher.files()) | set(self._watcher.directories())
        if existing - wanted:
            self._watcher.removePaths(list(existing - wanted))
        if wanted - existing:
            self._watcher.addPaths(list(wanted - existing))

    def _mark_changed(self) -> None:
        self._serial += 1
        self._ready = None
        self._automatic = self._monitoring
        self._due = time.monotonic() + self._debounce
        if not self._inflight:
            self._message = "Build changes detected"

    def _file_event(self, _path: str) -> None:
        if self._monitoring:
            self._observed = _signature(self._path)
            self._mark_changed()
            self._watch()
            self._publish()

    def _directory_event(self, _path: str) -> None:
        # Unrelated files in the build directory must not postpone a sync.
        self.refresh()

    def _idle(self) -> bool:
        c = self.controller
        return (
            not c.lane.shutting_down
            and c.lane.engine is not None
            and c.lane.scheduler.active is None
            and not c.lane.scheduler.queued
            and not c._baseline_jobs
            and c.build_info.state not in {BuildState.LOADING, BuildState.RELOADING}
        )

    def refresh(self) -> None:
        if self._closed:
            return
        path = self._local_path()
        if path != self._path:
            self._epoch += 1
            self._path = path
            self._manual = self._automatic = False
            self._ready = None
            self._observed = _signature(path) if path else None
            self._message = ""
            self._last_synced = 0.0
        monitoring = bool(path and self.controller.settings.automatic_pob_sync and self._allowed())
        if monitoring != self._monitoring:
            self._monitoring = monitoring
            self._epoch += 1
            self._ready = None
            self._automatic = monitoring
            self._due = time.monotonic() + self._debounce
        if self._monitoring or self._manual:
            current = _signature(path)
            if current != self._observed:
                self._observed = current
                self._mark_changed()
        self._watch()
        self._publish()
        self._drain()

    def _drain(self) -> None:
        if self._automatic and not (self._allowed() and self.controller.settings.automatic_pob_sync):
            self._automatic = False
            if not self._manual:
                self._ready = None
        if (self._closed or self._reading or self._inflight or not (self._manual or self._automatic)
                or time.monotonic() < self._due or not self._idle()):
            return
        if self._ready is None:
            self._reading = True
            epoch, serial, path = self._epoch, self._serial, self._path

            def read() -> None:
                source, error = None, None
                try:
                    source = read_build_source(path)
                except Exception as exc:
                    error = exc
                try:
                    self._read_done.emit(epoch, (serial, source), error)
                except RuntimeError:
                    pass  # controller already destroyed during application shutdown

            threading.Thread(target=read, name="exilelens-build-sync-read", daemon=True).start()
            return
        source, self._ready = self._ready, None
        self._manual = self._automatic = False
        self._inflight = True
        self._sync_path = self._path
        self._message = "Syncing…"
        self._publish()
        self.controller.load_build_async(
            self._path, context=self.controller.build_info.context, source=source, skip_unchanged=True
        )

    def _read_finished(self, epoch: int, payload: object, error: object) -> None:
        self._reading = False
        if self._closed or epoch != self._epoch:
            return
        serial, source = payload
        if serial != self._serial or not (self._manual or self._automatic):
            return
        if error is not None:
            self._manual = self._automatic = False
            self._message = "Sync failed — previous build retained" if self.controller.build_info.is_ready else "Sync failed"
            if self.controller.build_info.is_ready:
                self.controller._keep_last_good_build(str(error))
            # Missing/locked files may recover without another metadata change.
            self._due = time.monotonic() + 5.0
            self._automatic = self._monitoring
            self._publish()
            return
        if source is None or not source.matches_stat((_signature(self._path) or ())[:2]):
            self._mark_changed()
            return
        self._ready = source
        self._drain()  # a check may have started during the read: wait again if so

    def _load_finished(self, ok: bool, path: str, reason: str) -> None:
        if self._closed:
            return
        if reason == BUILD_LOAD_SUPERSEDED:
            # Not an outcome: the load that replaced it reports. Only a replacement for another build ends this sync.
            if self._inflight and path == self._sync_path and self.controller.build_info.path != self._sync_path:
                self._inflight = False
            self.refresh()
            return
        if self._inflight and path == self._sync_path:
            self._inflight = False
            if path == self._path:
                self._message = "Build up to date" if ok else (
                    "Sync failed — previous build retained" if self.controller.build_info.is_ready
                    else "Sync failed — build unavailable"
                )
                if ok:
                    self._last_synced = time.time()
        elif path == self._path and ok:
            self._last_synced = time.time()
        # A selection supersedes an in-flight synchronization (its job reports BUILD_LOAD_SUPERSEDED, handled above).
        if self._sync_path != self._path:
            self._inflight = False
        self.refresh()

    def close(self) -> None:
        self._closed = True
        self._epoch += 1
        self._timer.stop()
        self._monitoring = False
        self._watch()
