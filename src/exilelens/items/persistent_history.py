"""Persistent item evaluation history with dedupe and stale labeling."""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any

from exilelens.app.settings import app_data_dir
from exilelens.errors import error_log_text
from exilelens.items.history import ResultHistory, baseline_identity
from exilelens.items.upgrade_path import history_upgrade_path_hint

logger = logging.getLogger(__name__)

DEFAULT_HISTORY_LIMIT = 50
HISTORY_FILENAME = "item_history.json"
#: An antivirus or a backup tool can hold the file for a moment: how often the swap is tried, and the pause between.
REPLACE_ATTEMPTS = 3
REPLACE_RETRY_S = 0.05


def history_store_path() -> Path:
    return app_data_dir() / HISTORY_FILENAME


class _HistoryWriter:
    """Puts the newest history state on disk from a short-lived background thread.

    The file is replaced in one step, so it is always a complete older or newer state. Only the newest state matters: one
    that arrives during a write replaces the one that waits. The thread is not a daemon, so Python does not exit in the
    middle of a write. A state that could not be written is kept and tried again with the next one, or by ``flush``.
    """

    def __init__(self, path: Path) -> None:
        self._path = path
        self._changed = threading.Condition()
        self._waiting: dict[str, Any] | None = None
        self._running = False

    def submit(self, payload: dict[str, Any]) -> None:
        with self._changed:
            self._waiting = payload
            self._start_locked()

    def flush(self, timeout: float) -> bool:
        """Wait until everything submitted is on disk. False when it is not (the write failed or took too long)."""
        with self._changed:
            if self._waiting is not None:
                self._start_locked()
            return self._changed.wait_for(lambda: not self._running, timeout) and self._waiting is None

    def _start_locked(self) -> None:
        if not self._running:
            self._running = True
            threading.Thread(target=self._run, name="exilelens-history-write", daemon=False).start()

    def _run(self) -> None:
        while True:
            with self._changed:
                payload, self._waiting = self._waiting, None
                if payload is None:
                    self._running = False
                    self._changed.notify_all()
                    return
            try:
                self._write(payload)
            except Exception as exc:  # noqa: BLE001 - history is a convenience and must never take the app down
                logger.warning("item_history_write_failed reason=%s", error_log_text(exc))
                with self._changed:
                    if self._waiting is None:
                        self._waiting = payload
                        self._running = False
                        self._changed.notify_all()
                        return

    def _write(self, payload: dict[str, Any]) -> None:
        tmp_path = self._path.with_suffix(".json.tmp")
        try:
            with open(tmp_path, "w", encoding="utf-8") as handle:
                handle.write(json.dumps(payload, indent=2))
                handle.flush()
                os.fsync(handle.fileno())
            for attempt in range(1, REPLACE_ATTEMPTS + 1):
                try:
                    os.replace(tmp_path, self._path)
                    return
                except PermissionError:
                    if attempt == REPLACE_ATTEMPTS:
                        raise
                    time.sleep(REPLACE_RETRY_S)
        except Exception:
            try:
                tmp_path.unlink()
            except OSError:
                pass
            raise


def _seen_key(content_hash: Any, identity: Any) -> str:
    return f"{content_hash}|{identity}"


class PersistentItemHistory(ResultHistory):
    def __init__(self, limit: int = DEFAULT_HISTORY_LIMIT, *, path: Path | None = None) -> None:
        super().__init__(limit=limit)
        self.path = path or history_store_path()
        #: How often each stored item was checked against its build. Only for stored entries, so it cannot grow forever.
        self._seen: dict[str, int] = {}
        self._writer = _HistoryWriter(self.path)
        self._load()

    def record(self, result: dict[str, Any], *, identity: str, current: bool = True) -> dict[str, Any]:
        content_hash = str((result.get("raw_input") or {}).get("content_hash") or "")
        recommendation = result.get("recommendation") or {}
        outcome = recommendation.get("evaluation_outcome") or {}
        dedupe_key = _seen_key(content_hash, identity)
        seen_count = self._seen.get(dedupe_key, 0) + 1
        self._seen[dedupe_key] = seen_count
        entry = {
            "id": f"{content_hash[:12]}-{int(time.time() * 1000)}",
            "recorded_at": time.time(),
            "status": "CURRENT" if current else "HISTORICAL",
            "baseline_identity": identity,
            "evaluation_context": dict(result.get("evaluation_context") or {}),
            "evaluation_identity": dict(result.get("evaluation_identity") or {}),
            "content_hash": content_hash,
            "item_name": (result.get("pob_parse") or {}).get("display_name"),
            # Persist the player-facing verdict, not Ranking V2's compatibility
            # verdict. Older stored payloads still fall back to that field.
            "verdict": outcome.get("verdict") or recommendation.get("verdict"),
            "best_slot": (result.get("best_slot") or {}).get("label"),
            "upgrade_path_hint": history_upgrade_path_hint(result),
            "seen_count": seen_count,
            "stale": False,
            "result": result,
        }
        self._entries = [item for item in self._entries if not (item.get("content_hash") == content_hash and item.get("baseline_identity") == identity)]
        self._entries.append(entry)
        self._entries = self._entries[-self.limit :]
        stored = {_seen_key(item.get("content_hash"), item.get("baseline_identity")) for item in self._entries}
        self._seen = {key: count for key, count in self._seen.items() if key in stored}
        self._persist()
        return entry

    def mark_historical(self, except_identity: str | None = None) -> None:
        for entry in self._entries:
            if except_identity is None or entry.get("baseline_identity") != except_identity:
                entry["status"] = "HISTORICAL"
                entry["stale"] = True
        self._persist()

    def mark_stale_for_identity(self, identity: str) -> None:
        for entry in self._entries:
            if entry.get("baseline_identity") != identity:
                entry["stale"] = True
                entry["status"] = "HISTORICAL"
        self._persist()

    def find_by_content(self, content_hash: str, identity: str) -> dict[str, Any] | None:
        for entry in reversed(self._entries):
            if entry.get("content_hash") == content_hash and entry.get("baseline_identity") == identity:
                return entry
        return None

    def flush(self, timeout: float = 5.0) -> bool:
        """Wait until the current history is on disk. False when it could not be written."""
        return self._writer.flush(timeout)

    def _persist(self) -> None:
        """Hand a copy of the current state to the writer. The caller (the GUI thread) does not wait for the disk."""
        payload = {
            "limit": self.limit,
            "seen": dict(self._seen),
            "entries": [
                {
                    "id": item.get("id"),
                    "recorded_at": item.get("recorded_at"),
                    "status": item.get("status"),
                    "baseline_identity": item.get("baseline_identity"),
                    "evaluation_context": item.get("evaluation_context") or {},
                    "evaluation_identity": item.get("evaluation_identity") or {},
                    "content_hash": item.get("content_hash"),
                    "item_name": item.get("item_name"),
                    "verdict": item.get("verdict"),
                    "best_slot": item.get("best_slot"),
                    "seen_count": item.get("seen_count"),
                    "stale": item.get("stale"),
                }
                for item in self._entries
            ],
        }
        self._writer.submit(payload)

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, TypeError, ValueError) as exc:
            logger.warning("item_history_unreadable reason=%s", error_log_text(exc))
            return
        if not isinstance(data, dict):
            return  # not a history object: start empty (the file is only rewritten on the next real record)
        limit = data.get("limit")
        if isinstance(limit, int) and not isinstance(limit, bool) and limit > 0:
            self.limit = limit
        seen = data.get("seen")
        self._seen = dict(seen) if isinstance(seen, dict) else {}
        entries = data.get("entries")
        self._entries = [row for row in entries if isinstance(row, dict)] if isinstance(entries, list) else []


def make_baseline_identity_from_controller(
    *,
    fingerprint: str,
    build_path: str,
    loadout: str,
    item_set: str,
    context: str,
    generation: int,
) -> str:
    return baseline_identity(
        fingerprint=fingerprint,
        build_path=build_path,
        loadout=loadout,
        item_set=item_set,
        context=context,
        generation=generation,
    )
