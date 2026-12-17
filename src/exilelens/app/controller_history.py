"""Item history, pinned results / pinned overlay windows, compare and loot review (an EvaluationController collaborator)."""

from __future__ import annotations

from typing import Any, Callable, Protocol

from PySide6.QtCore import QObject, Signal

from exilelens.app.settings import AppSettings
from exilelens.items.compare import PinCompareState, build_compare_summary
from exilelens.items.item_check_settings import ItemCheckProSettings
from exilelens.items.loot_review import LootReviewSession
from exilelens.items.persistent_history import PersistentItemHistory


class LastResultSource(Protocol):
    """What History needs from Item Check: the current result and where the last item was copied."""

    @property
    def last_result(self) -> dict[str, Any] | None: ...

    def set_last_result(self, result: dict[str, Any] | None) -> None: ...

    @property
    def last_copy_anchor_physical(self) -> tuple[int, int] | None: ...


class HistoryFeature(QObject):
    """History, pinned results (and their overlay windows), compare and loot review.

    Owns: the persistent item history, the pin/compare state, the pinned overlay windows and the loot review session.
    Reads the current Item Check result through ``items``; never touches another feature's state.
    """

    pin_compare_changed = Signal()

    def __init__(
        self,
        *,
        settings: AppSettings,
        items: LastResultSource,
        baseline_identity: Callable[[], str],
        update_item_check_settings: Callable[..., ItemCheckProSettings],
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.settings = settings
        self._items = items
        self._baseline_identity = baseline_identity
        self._update_item_check_settings = update_item_check_settings
        pro = ItemCheckProSettings.from_dict(settings.item_check_pro)
        self._history = PersistentItemHistory(limit=pro.clamp_history_size())
        self._pin_compare = PinCompareState()
        self._pinned_windows: dict[str, Any] = {}
        self._loot_review = LootReviewSession()

    # --- read-only views (diagnostics and tests) ------------------------------------------------------------

    @property
    def pin_compare(self) -> PinCompareState:
        return self._pin_compare

    @property
    def pinned_windows(self) -> dict[str, Any]:
        return dict(self._pinned_windows)

    @property
    def loot_review_active(self) -> bool:
        return self._loot_review.active

    # --- calls from the other features ----------------------------------------------------------------------

    def set_history_limit(self, limit: int) -> None:
        self._history.limit = limit

    def record_history(self, result: dict[str, Any], *, identity: str) -> None:
        self._history.record(result, identity=identity, current=True)

    def flush(self) -> bool:
        """Wait until the history is on disk (application exit). False when it could not be written."""
        return self._history.flush()

    def record_loot_review(self, result: dict[str, Any], *, baseline_identity: str) -> None:
        self._loot_review.record(result, baseline_identity=baseline_identity)

    def mark_baseline_replaced(self, stale_reason: str = "") -> None:
        """The build changed: history entries become historical, pins stale, loot review stops.

        With ``stale_reason`` the open pinned overlay windows show it.
        """
        self._history.mark_historical()
        self._pin_compare.mark_stale()
        if stale_reason:
            self._refresh_pinned_overlay_stale(stale_reason)
        self._loot_review.stop()

    def close_all_pinned_windows(self) -> None:
        for entry_id in list(self._pinned_windows):
            self._close_pinned_window(entry_id)

    # --- public API (forwarded by EvaluationController) -----------------------------------------------------

    def pin_last_result(self) -> dict[str, Any] | None:
        last_result = self._items.last_result
        if not last_result:
            return None
        from exilelens.items.weapon_sets import shown_weapon_set_result

        # Item Check per weapon set: pin the set the overlay shows, not always the main skill's set.
        last_result = shown_weapon_set_result(last_result)
        entry = self._pin_compare.pin(
            str((last_result.get("raw_input") or {}).get("content_hash") or "item"),
            last_result,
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
            anchor = self._items.last_copy_anchor_physical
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

    def compare_entries(self) -> list[dict[str, Any]]:
        return self._pin_compare.compare_table(profile=self.settings.value_profile)

    def _sync_compare_summary(self) -> dict[str, Any]:
        summary = build_compare_summary(self._pin_compare, profile=self.settings.value_profile)
        last_result = self._items.last_result
        if last_result:
            last_result["compare_summary"] = summary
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
            self._items.set_last_result(result)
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
        self._update_item_check_settings(loot_review_enabled=True)
        self._loot_review.start(baseline_identity=self._baseline_identity())

    def stop_loot_review(self) -> None:
        self._loot_review.stop()
        self._update_item_check_settings(loot_review_enabled=False)

    def loot_review_entries(self) -> list[dict[str, Any]]:
        return [entry.to_dict() for entry in self._loot_review.ranked()]

    def loot_review_by_category(self) -> dict[str, list[dict[str, Any]]]:
        return {key: [entry.to_dict() for entry in values] for key, values in self._loot_review.by_category().items()}

    @property
    def history_entries(self) -> list[dict[str, Any]]:
        return self._history.entries()
