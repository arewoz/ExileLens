"""The tooltip's "what would make it an upgrade" line (recommendation layer E, main Item Check tooltip).

Source: the upgrade-path probes (``items.potential``), which put the missing stats on a copy of the checked item and
measure it in PoB with the same score and verdict bands as Item Check. Only measured outcomes become a line:

* a tested repair turns the item into an upgrade -> "Becomes an upgrade with +12% Fire Resistance from another slot
  or a craft. Tested in PoB."
* the tested repair does not -> "Even with +12% Fire Resistance it stays a sidegrade." (the resistance is not the
  only problem, so the player should not go looking for it)

Nothing is shown while the probes run, for items that are already upgrades, when damage could not be judged, or when
no repair was tested. The line never changes the verdict: it describes a different, hypothetical item.
"""

from __future__ import annotations

from typing import Any, Mapping

_UPGRADES = frozenset({"MEANINGFUL_UPGRADE", "MINOR_UPGRADE", "STRONG_UPGRADE", "CLEAR_UPGRADE",
                       "OFFENSE_UPGRADE", "DEFENSE_UPGRADE"})
_SKIP_STATES = frozenset({"ALREADY_UPGRADE", "BUILD_REPAIR", "UNCERTAIN", "PENDING"})
_WORDS = {
    "MEANINGFUL_UPGRADE": "a meaningful upgrade",
    "MINOR_UPGRADE": "a minor upgrade",
    "SIDEGRADE": "a sidegrade",
    "MINOR_DOWNGRADE": "a minor downgrade",
    "MEANINGFUL_DOWNGRADE": "a downgrade",
    "DOWNGRADE": "a downgrade",
    "STRONG_DOWNGRADE": "a downgrade",
    "TRADEOFF": "a trade-off",
}


def _stat_text(entry: Mapping[str, Any]) -> str:
    label = str(entry.get("label") or entry.get("probe_id") or "").strip()
    magnitude = entry.get("magnitude")
    if not label:
        return ""
    if magnitude is None:
        return label
    try:
        amount = float(magnitude)
    except (TypeError, ValueError):
        return label
    unit = "%" if str(entry.get("unit") or "") in {"percent", "resistance"} else ""
    return f"+{amount:g}{unit} {label}"


def _join(parts: list[str]) -> str:
    parts = [part for part in parts if part]
    if len(parts) <= 1:
        return "".join(parts)
    return ", ".join(parts[:-1]) + " and " + parts[-1]


def next_step_lines(upgrade_path: Mapping[str, Any] | None, *, source: str = "") -> list[dict[str, Any]]:
    """At most one measured next-step line for the compact tooltip.

    ``source`` names where the build can most cheaply get a missing resistance ("your Boots"), from Analyze Build;
    without it the line says "another slot or a craft"."""
    block = upgrade_path or {}
    if not block or block.get("pending") or str(block.get("product_state") or "") in _SKIP_STATES:
        return []
    paths = [p for p in block.get("paths") or [] if isinstance(p, Mapping)]
    if paths:
        repairs = [_stat_text(p) for p in paths if p.get("kind") != "secondary"][:2]
        extra = [_stat_text(p) for p in paths if p.get("kind") == "secondary"][:1]
        if not any(repairs + extra):
            return []
        if extra:
            text = f"Becomes an upgrade with {_join(repairs + extra)} more on this item. Tested in PoB."
        else:
            where = f"{source} or a craft" if source else "another slot or a craft"
            text = f"Becomes an upgrade with {_join(repairs)} from {where}. Tested in PoB."
        return [{"text": text, "kind": "NEXT_STEP_UPGRADE", "next_step": True}]
    after = block.get("after_repair") or {}
    repaired = str(after.get("repaired_verdict") or "").upper()
    steps = [str(step.get("line") or "").strip() for step in block.get("repair_steps") or [] if isinstance(step, Mapping)][:2]
    if repaired and repaired not in _UPGRADES and any(steps):
        words = _WORDS.get(repaired, repaired.replace("_", " ").lower())
        return [{"text": f"Even with {_join(steps)} it stays {words}.", "kind": "NEXT_STEP_NOT_ENOUGH",
                 "next_step": True}]
    return []


def repair_line_texts(upgrade_path: Mapping[str, Any] | None) -> frozenset[str]:
    """The bare repair-step lines ("+12% Fire Resistance"): the next-step line says them, reasons never do."""
    steps = (upgrade_path or {}).get("repair_steps") or []
    return frozenset(str(step.get("line") or "").strip() for step in steps if isinstance(step, Mapping) and step.get("line"))
