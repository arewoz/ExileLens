"""Hook-observed chord state for Item Check release detection.

GetAsyncKeyState can disagree with WH_KEYBOARD_LL when swallowed chord events never
reach the normal input path. Release detection must follow what the hook actually saw.

Privacy: the hook sees every key event, so this tracker keeps NO key history. It holds only which
modifiers are down and whether the bound key is down; any other key is forgotten as soon as it is seen.

Threads: the hook thread feeds the tracker, the GUI thread reads, arms and resets it. Every method takes ``lock``;
hold it yourself to make several calls one step (it is re-entrant).
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field

from exilelens.platform.windows.hotkey_binding import MODIFIER_VKS, HotkeyBinding


def modifier_name_for_vk(vk: int) -> str | None:
    for name, vks in MODIFIER_VKS.items():
        if int(vk) in vks:
            return name
    return None


@dataclass
class HotkeyChordTracker:
    binding: HotkeyBinding
    _armed: bool = False
    _key_down: bool = False
    _modifiers_down: set[str] = field(default_factory=set)
    lock: threading.RLock = field(default_factory=threading.RLock, repr=False, compare=False)

    def reset(self) -> None:
        with self.lock:
            self._armed = False
            self._key_down = False
            self._modifiers_down.clear()

    def arm(self) -> None:
        with self.lock:
            self._armed = True

    def disarm(self) -> None:
        with self.lock:
            self._armed = False

    @property
    def armed(self) -> bool:
        with self.lock:
            return self._armed

    @property
    def key_down(self) -> bool:
        with self.lock:
            return self._key_down

    @property
    def modifiers_down(self) -> frozenset[str]:
        with self.lock:
            return frozenset(self._modifiers_down)

    def observe(self, *, vk: int, is_down: bool) -> bool:
        """Update chord state from a hook key event. Returns True when the armed chord fully released."""
        mod = modifier_name_for_vk(vk)
        with self.lock:
            if mod is not None:
                if is_down:
                    self._modifiers_down.add(mod)
                else:
                    self._modifiers_down.discard(mod)
            if int(vk) == int(self.binding.vk):
                self._key_down = bool(is_down)
            if not self._armed or self.binding_keys_down():
                return False
            self._armed = False
            return True

    def binding_keys_down(self) -> bool:
        with self.lock:
            return self._key_down or any(mod in self._modifiers_down for mod in self.binding.modifiers)

    def modifier_snapshot(self) -> dict[str, bool]:
        with self.lock:
            return {
                "shift": "shift" in self._modifiers_down,
                "ctrl": "ctrl" in self._modifiers_down,
                "alt": "alt" in self._modifiers_down,
                "win": "win" in self._modifiers_down,
                "c": self._key_down,
            }

    def diagnostics(self) -> dict[str, object]:
        with self.lock:
            return {
                "armed": self._armed,
                "key_down": self._key_down,
                "modifiers_down": sorted(self._modifiers_down),
            }
