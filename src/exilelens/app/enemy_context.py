"""The enemy a build is measured against: the context choices and how the bridge's choice is described.

MAP and BOSS are ExileLens presets (endgame enemy level and resistances once the character is there). BUILD keeps
the enemy exactly as the user's own Path of Building config sets it. In every context an elemental resistance
penalty the build sets itself is kept; otherwise it follows the character level (see ``runtime/lua/bridge.lua``).
"""

from __future__ import annotations

from typing import Any, Mapping

BUILD_CONTEXT = "BUILD"

#: (label, value) for the context pickers, in display order.
CONTEXT_CHOICES: tuple[tuple[str, str], ...] = (("Map", "MAP"), ("Boss", "BOSS"), ("My PoB config", BUILD_CONTEXT))
CONTEXT_VALUES = frozenset(value for _label, value in CONTEXT_CHOICES)

_LABELS = dict((value, label) for label, value in CONTEXT_CHOICES)

_INPUT_LABELS = {
    "enemyIsBoss": "enemy type",
    "enemyLevel": "enemy level",
    "enemyFireResist": "enemy fire resistance",
    "enemyColdResist": "enemy cold resistance",
    "enemyLightningResist": "enemy lightning resistance",
    "enemyChaosResist": "enemy chaos resistance",
    "resistancePenalty": "resistance penalty",
}


def context_label(context: str | None) -> str:
    return _LABELS.get(str(context or "MAP").upper(), str(context or "MAP"))


def _fmt(key: str, value: Any) -> str:
    if value is None or value == "":
        return "PoB default"
    if key == "resistancePenalty" or key.endswith("Resist"):
        try:
            return f"{int(value)}%"
        except (TypeError, ValueError):
            return str(value)
    return str(value)


def describe_enemy_configuration(components: Mapping[str, Any] | None) -> tuple[str, str]:
    """One short value and one detail line for Diagnostics, from the bridge's fingerprint components.

    The detail names every input the context replaced (the build set it, the context uses something else) and where
    the resistance penalty came from. Empty strings when no build is loaded.
    """
    components = components or {}
    if not components.get("config_sources") and not components.get("config"):
        return "", ""
    context = str(components.get("context") or "MAP")
    used = dict(components.get("config") or {})
    sources = dict(components.get("config_sources") or {})
    own = dict(components.get("build_config") or {})

    penalty = used.get("resistancePenalty")
    penalty_source = sources.get("resistancePenalty")
    penalty_text = f"resistance penalty {_fmt('resistancePenalty', penalty)}"
    if penalty_source == "level":
        penalty_text += " (from character level)"
    elif penalty_source == "build":
        penalty_text += " (from your PoB config)"
    value = f"{context_label(context)} · {penalty_text}"

    replaced = [
        f"{_INPUT_LABELS.get(key, key)} {_fmt(key, own[key])} → {_fmt(key, used.get(key))}"
        for key in _INPUT_LABELS
        if key in own and sources.get(key) not in ("build", None) and own[key] != used.get(key)
    ]
    if replaced:
        detail = "Replaced from your PoB config: " + "; ".join(replaced) + ". Choose My PoB config in Settings to keep them."
    else:
        detail = ""
    return value, detail
