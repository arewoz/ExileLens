"""Equipment requirement validation from simulated PoB before/after metrics."""

from __future__ import annotations

import math
from typing import Any

from exilelens.items.pob_tree import stale_tree_note

ATTR_FIELDS = (
    ("Str", "strength"),
    ("Dex", "dexterity"),
    ("Int", "intelligence"),
    ("Strength", "strength"),
    ("Dexterity", "dexterity"),
    ("Intelligence", "intelligence"),
)
_ATTR_EPS = 0.05


def _num(raw: dict[str, Any], field: str) -> float | None:
    if field not in raw:
        return None
    value = raw.get(field)
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _first_known(raw: dict[str, Any], *fields: str) -> float | None:
    for field in fields:
        value = _num(raw, field)
        if value is not None:
            return value
    return None


def required_attribute(raw: dict[str, Any], field: str) -> float | None:
    """The highest requirement of the build for an attribute. The bridge sends ``ReqStr``; the others are older spellings."""
    return _first_known(raw, f"{field}Req", f"Required{field}", f"Req{field}")


def _attribute_requirement_detail(metric: str, required: float | None, current: float | None) -> str:
    label = metric.title()
    req_text = str(int(round(required))) if required is not None else "?"
    cur_text = str(int(round(current))) if current is not None else "?"
    # The value after the swap: "current" read as the character's value today.
    return f"Requires {req_text} {label} — {cur_text} with this item equipped"


def attribute_requirement_warnings(
    raw_current: dict[str, Any],
    raw_candidate: dict[str, Any],
) -> list[dict[str, Any]]:
    """Requirement shortfalls on the simulated candidate build (authoritative after swap)."""
    warnings: list[dict[str, Any]] = []
    seen: set[str] = set()
    # Attributes PoB computes on an older passive tree than the game's are not the character's: a shortfall is
    # then reported for checking in game (`ATTRIBUTE_REQUIREMENT_UNVERIFIED`), never as a lost requirement.
    stale_tree = stale_tree_note(raw_current, raw_candidate)
    for field, metric in ATTR_FIELDS:
        if metric in seen:
            continue
        cur = _num(raw_current, field)
        cand = _num(raw_candidate, field)
        req_cur = required_attribute(raw_current, field)
        req_cand = required_attribute(raw_candidate, field)
        missing_cur = _num(raw_current, f"Missing{field}")
        missing_cand = _num(raw_candidate, f"Missing{field}")
        if missing_cur is None and cur is not None and req_cur is not None:
            missing_cur = max(0.0, req_cur - cur)
        if missing_cand is None and cand is not None and req_cand is not None:
            missing_cand = max(0.0, req_cand - cand)
        if missing_cand is None:
            continue
        seen.add(metric)
        # A shortfall the build already had is not something the candidate causes.
        if missing_cand > _ATTR_EPS and (missing_cur is None or missing_cand > missing_cur + _ATTR_EPS):
            required = req_cand if req_cand is not None else req_cur
            detail = _attribute_requirement_detail(metric, required, cand)
            warnings.append(
                {
                    "code": "ATTRIBUTE_REQUIREMENT_UNVERIFIED" if stale_tree else "ATTRIBUTE_REQUIREMENT_LOST",
                    "severity": "warning" if stale_tree else "critical",
                    "metric": metric,
                    "before": cur,
                    "after": cand,
                    "detail": f"{detail} ({stale_tree})" if stale_tree else detail,
                }
            )
        elif (missing_cur or 0.0) > _ATTR_EPS and missing_cand <= _ATTR_EPS:
            warnings.append(
                {
                    "code": "ATTRIBUTE_REQUIREMENT_REACHED",
                    "severity": "info",
                    "metric": metric,
                    "before": cur,
                    "after": cand,
                    "detail": f"{metric.title()} requirement reached",
                }
            )
    return warnings
