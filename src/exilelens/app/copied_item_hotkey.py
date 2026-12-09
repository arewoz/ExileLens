"""The "check copied item" shortcut: one key press, one clipboard read, nothing sent to the game.

The player clicks Copy Item on a trade-site listing (or copies an item any other way) and then presses this
shortcut. ExileLens reads the clipboard a single time for that key press and runs Item Check on the text. It works
in any window, because the trade site lives in a browser.

It is a RegisterHotKey chord with MOD_NOREPEAT (holding the keys does not repeat it), separate from the Item Check
keyboard hook. It never injects input: the game receives nothing from this shortcut.
"""

from __future__ import annotations

import logging

from PySide6.QtCore import QObject, Qt, Signal

from exilelens.platform.windows.hotkey_binding import HotkeyBinding, HotkeyValidationError
from exilelens.platform.windows.keyboard_hook import (
    COPIED_ITEM_HOTKEY_ID,
    DEFAULT_COPIED_ITEM_HOTKEY,
    DEFAULT_PRICE_CHECK_HOTKEY,
    PriceCheckHotkeyHook,
)

logger = logging.getLogger(__name__)

COLLISION_MESSAGE = "This shortcut is already the Item Check shortcut. Choose a different one."
IN_USE_MESSAGE = "Windows did not register this shortcut: another program is using it. Choose a different one."


def _same_chord(first: str, second: str) -> bool:
    try:
        return HotkeyBinding.parse(first) == HotkeyBinding.parse(second)
    except HotkeyValidationError:
        return False


class CopiedItemHotkeyController(QObject):
    """Owns the registration; ``check_requested`` fires once per physical key press."""

    check_requested = Signal()

    def __init__(
        self,
        parent: QObject | None = None,
        *,
        hotkey: str = DEFAULT_COPIED_ITEM_HOTKEY,
        item_check_hotkey: str = DEFAULT_PRICE_CHECK_HOTKEY,
    ) -> None:
        super().__init__(parent)
        self._hotkey = str(hotkey or DEFAULT_COPIED_ITEM_HOTKEY).strip().lower()
        self._item_check_hotkey = str(item_check_hotkey or DEFAULT_PRICE_CHECK_HOTKEY).strip().lower()
        self._active = False
        self._error = ""
        self._hook = self._new_hook()

    def _new_hook(self) -> PriceCheckHotkeyHook:
        hook = PriceCheckHotkeyHook(self, hotkey=self._hotkey, hotkey_id=COPIED_ITEM_HOTKEY_ID)
        hook.triggered.connect(self.check_requested, Qt.ConnectionType.QueuedConnection)
        return hook

    @property
    def hotkey(self) -> str:
        return self._hotkey

    @property
    def registered(self) -> bool:
        return bool(self._hook.registered)

    @property
    def error(self) -> str:
        """Why the shortcut is not registered; "" while it works or was never started."""
        return self._error

    def collides(self, hotkey: str | None = None, *, item_check_hotkey: str | None = None) -> bool:
        return _same_chord(hotkey or self._hotkey, item_check_hotkey or self._item_check_hotkey)

    def start(self) -> bool:
        self._active = True
        return self._register()

    def stop(self) -> None:
        self._active = False
        self._hook.stop()

    def shutdown(self) -> None:
        self.stop()

    def set_item_check_hotkey(self, item_check_hotkey: str) -> None:
        """The Item Check chord changed; a collision turns this shortcut off instead of stealing the chord."""
        self._item_check_hotkey = str(item_check_hotkey or DEFAULT_PRICE_CHECK_HOTKEY).strip().lower()
        if self._active:
            self._hook.stop()
            self._register()

    def reconfigure(self, hotkey: str) -> bool:
        """Switch to ``hotkey``. Returns whether it is registered now (always True while not started)."""
        self._hook.stop()
        self._hook.deleteLater()
        self._hotkey = str(hotkey or DEFAULT_COPIED_ITEM_HOTKEY).strip().lower()
        self._hook = self._new_hook()
        return self._register() if self._active else True

    def _register(self) -> bool:
        if self.collides():
            self._error = COLLISION_MESSAGE
            logger.warning("copied_item_hotkey_not_registered reason=collision hotkey=%s", self._hotkey)
            return False
        ok = bool(self._hook.start())
        self._error = "" if ok else (self._hook.install_error or IN_USE_MESSAGE)
        if ok:
            logger.info("copied_item_hotkey_registered hotkey=%s", self._hotkey)
        else:
            logger.warning("copied_item_hotkey_not_registered reason=register_failed hotkey=%s", self._hotkey)
        return ok
