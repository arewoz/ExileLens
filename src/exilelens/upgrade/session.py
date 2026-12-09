"""UF-02: the active Upgrades search and the items copied for it (no Qt).

One search is active at a time: the one opened last. Each item the player copies while it is active goes through the
ordinary Item Check; when the item fits the searched slot, its result is added here. Groups (and every verdict) come
only from Item Check. Inside a group, rows are ranked like Path of Building's Trader ranks items: by PoB's weighted
output ratio (``TradeQueryGenerator.WeightedRatioOutputs``) of the damage metric and TotalEHP, with the search mode's
own weights, computed from the values Item Check measured for the searched slot. The rank never changes a verdict or
a group, and nothing is estimated: an output Item Check could not measure is left out of the ratio.

Copied item texts stay in memory only (for "Check again"). They are never persisted and never logged.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping

from exilelens.items.evaluation_outcome import authoritative_public_verdict
from exilelens.upgrade.search_intent import MODE_STAT_RATIOS

ACTIVE = "ACTIVE"
ENDED = "ENDED"
STALE = "STALE"

GROUP_UPGRADES = "UPGRADES"
GROUP_NOT_VIABLE = "NOT_VIABLE"
GROUP_UNCERTAIN = "UNCERTAIN"
GROUP_NOT_BETTER = "NOT_BETTER"
GROUP_ORDER = (GROUP_UPGRADES, GROUP_NOT_VIABLE, GROUP_UNCERTAIN, GROUP_NOT_BETTER)
GROUP_TITLES = {
    GROUP_UPGRADES: "Upgrades",
    GROUP_NOT_VIABLE: "Not viable",
    GROUP_UNCERTAIN: "Can't judge reliably",
    GROUP_NOT_BETTER: "Not better",
}

_UPGRADE_VERDICTS = frozenset({"MEANINGFUL_UPGRADE", "MINOR_UPGRADE"})
# Never listed as an upgrade (acceptance): missing evidence or no measurable comparison.
_UNCERTAIN_VERDICTS = frozenset({"UNCERTAIN", "UNSUPPORTED", "NOT_EVALUATED", "POTENTIAL_UPGRADE",
                                 "POTENTIAL_DOWNGRADE", "UNRESOLVED"})
_CLOSING_STATES = frozenset({"CAP_REACHED", "BELOW_CAP_IMPROVED"})
_SKIPPED_LINE_SUFFIXES = ("(implicit)", "(rune)", "(enchant)", "(crafted)", "(desecrated)", "(fractured)")
_SKIPPED_LINE_PREFIXES = ("Item Class:", "Rarity:", "Requires", "Requirements", "Level:", "Item Level:", "Quality",
                          "Sockets:", "Note:", "Corrupted", "Unidentified", "Mirrored", "Spirit:", "Armour:",
                          "Evasion Rating:", "Energy Shield:", "Block chance:", "Physical Damage:", "Critical",
                          "Attacks per Second:", "Reload Time:", "Limited to:", "Radius:", "Str:", "Dex:", "Int:")
MAX_ROWS = 200


def _num(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number and abs(number) != float("inf") else None


def mod_lines(text: str, limit: int = 2) -> list[str]:
    """The first explicit modifier lines of a copied item, for the row title. Display only."""
    sections = [section.strip() for section in str(text or "").replace("\r\n", "\n").split("--------")]
    lines: list[str] = []
    for section in sections[1:]:
        for line in section.split("\n"):
            line = line.strip()
            if not line or line.startswith(_SKIPPED_LINE_PREFIXES) or line.endswith(_SKIPPED_LINE_SUFFIXES):
                continue
            if line.startswith("{") or line.startswith("\""):
                continue
            lines.append(line)
            if len(lines) >= limit:
                return lines
    return lines


PRICE_NOTE_MAX = 80


def price_note(text: str) -> str:
    """The seller's "Note:" line from a copied listing, exactly as written. Display only: never converted,
    compared or sorted, and empty when Copy Item carries no note."""
    for line in str(text or "").splitlines():
        line = line.strip()
        if line.startswith("Note:"):
            note = line[len("Note:"):].strip()
            return note if len(note) <= PRICE_NOTE_MAX else note[: PRICE_NOTE_MAX - 1].rstrip() + "…"
    return ""


def _item_class(text: str) -> str:
    for line in str(text or "").replace("\r\n", "\n").split("\n"):
        if line.startswith("Item Class:"):
            return line.split(":", 1)[1].strip()
    return ""


def _axis_pct(outcome: Mapping[str, Any], axis: str) -> float | None:
    data = (((outcome.get("item_impact") or {}).get("axes") or {}).get(axis)) or {}
    if str(data.get("support") or "") in {"UNMEASURED", "UNSUPPORTED", "MISSING"}:
        return None
    value = _num(data.get("magnitude_pct"))
    return None if value is None else round(value, 1)


def _comparison(result: Mapping[str, Any], pob_slot: str) -> Mapping[str, Any] | None:
    for row in result.get("slot_comparisons") or []:
        if str(row.get("pob_slot") or "") == pob_slot:
            return row
    return None


def fits_slot(result: Mapping[str, Any], pob_slot: str) -> bool:
    """True when Item Check compared the copied item in the searched slot."""
    if _comparison(result, pob_slot) is not None:
        return True
    return any(str(row.get("pob_slot") or "") == pob_slot for row in result.get("compatible_slots") or [])


def _guardrails(outcome: Mapping[str, Any]) -> list[dict[str, Any]]:
    rows = []
    for item in outcome.get("guardrails_applied") or []:
        if isinstance(item, Mapping):
            rows.append({"code": str(item.get("code") or ""), "reason": str(item.get("reason") or ""),
                         "metric": str(item.get("metric") or ""), "not_viable": bool(item.get("not_viable"))})
        elif item:
            rows.append({"code": str(item), "reason": "", "metric": "", "not_viable": False})
    return rows


def _gaps_closed(comparison: Mapping[str, Any]) -> int:
    elements = ((comparison.get("resist_caps") or {}).get("elements") or {}).values()
    return sum(1 for info in elements if str((info or {}).get("state") or "") in _CLOSING_STATES)


def _measured_pair(outcome: Mapping[str, Any], axis: str, key: str) -> tuple[float, float] | None:
    """(current, candidate) of one output Item Check measured for the slot, else None.

    Read from ``evaluation_outcome.item_impact.axes[axis].metrics``: the same metric entries Item Check judged, with
    its own ``support`` classification (only ``MEASURED`` counts; estimated or missing outputs never do).
    """
    data = ((outcome.get("item_impact") or {}).get("axes") or {}).get(axis) or {}
    for metric in data.get("metrics") or []:
        if not isinstance(metric, Mapping) or str(metric.get("key") or "") != key:
            continue
        if str(metric.get("support") or "") != "MEASURED":
            return None
        current, candidate = _num(metric.get("current")), _num(metric.get("candidate"))
        return None if current is None or candidate is None else (current, candidate)
    return None


def pob_weighted_score(comparison: Mapping[str, Any] | None, mode: str) -> float | None:
    """PoB's weighted output ratio for one slot comparison, as a percent change against the equipped item.

    PoB Trader ranks items by ``WeightedRatioOutputs`` = sum of weight_i x (output_i with the item / output_i of the
    reference). The weights are the search mode's own (``MODE_STAT_RATIOS``: damage, TotalEHP), the damage output is
    Item Check's resolved primary metric. The reference is the currently equipped item, which orders items the same
    way as PoB's mod-less reference. Returned as ``(sum w_i x cand_i / cur_i) / (sum w_i) - 1``, in percent, 1 decimal.

    Only measured outputs count: a missing or unmeasured output, or a reference that is not positive, drops that term
    (and its weight). None when no term is left.
    """
    if not comparison:
        return None
    outcome = comparison.get("evaluation_outcome") or {}
    damage_weight, ehp_weight = MODE_STAT_RATIOS.get(mode, MODE_STAT_RATIOS["BETTER_FOR_BUILD"])
    total = weights = 0.0
    for axis, key, weight in (("OFFENSE", "primary_offense", damage_weight), ("DEFENSE", "ehp", ehp_weight)):
        pair = _measured_pair(outcome, axis, key)
        if pair is None or pair[0] <= 0 or weight <= 0:
            continue
        total += weight * pair[1] / pair[0]
        weights += weight
    if weights <= 0:
        return None
    return round((total / weights - 1.0) * 100.0, 1)


def group_for(verdict: str) -> str:
    if verdict == "NOT_VIABLE":
        return GROUP_NOT_VIABLE
    if verdict in _UNCERTAIN_VERDICTS:
        return GROUP_UNCERTAIN
    if verdict in _UPGRADE_VERDICTS:
        return GROUP_UPGRADES
    return GROUP_NOT_BETTER


def verdict_words(verdict: str, label: str = "") -> str:
    """Item Check's own verdict, in sentence case for a list row ("MEANINGFUL DOWNGRADE" -> "Meaningful downgrade")."""
    words = (label or verdict).replace("_", " ").strip()
    return words.capitalize() if words.isupper() else words


@dataclass
class SessionRow:
    content_hash: str
    item_name: str
    item_class: str
    rarity: str
    base: str
    lines: list[str]
    verdict: str
    verdict_label: str
    quality: str
    group: str
    offense_pct: float | None
    defense_pct: float | None
    gaps_closed: int
    guardrails: list[dict[str, Any]]
    best_slot: str
    best_slot_verdict: str
    best_offense_pct: float | None
    best_defense_pct: float | None
    checked_at: float
    stale: bool = False
    price_note: str = ""
    # PoB's weighted output ratio vs the equipped item, in percent (pob_weighted_score). Ranks rows inside a group.
    pob_score_pct: float | None = None
    # Item Check's final score. Memory only: refines the search weights (layer D), never shown as a rank.
    score: float | None = None
    # Memory only, for "Check again". Never in to_dict(), never logged.
    text: str = field(default="", repr=False)

    def to_dict(self) -> dict[str, Any]:
        return {
            "content_hash": self.content_hash,
            "item_name": self.item_name,
            "item_class": self.item_class,
            "rarity": self.rarity,
            "base": self.base,
            "lines": list(self.lines),
            "verdict": self.verdict,
            "verdict_label": self.verdict_label,
            "quality": self.quality,
            "group": self.group,
            "offense_pct": self.offense_pct,
            "defense_pct": self.defense_pct,
            "gaps_closed": self.gaps_closed,
            "guardrails": [dict(g) for g in self.guardrails],
            "best_slot": self.best_slot,
            "best_slot_verdict": self.best_slot_verdict,
            "best_offense_pct": self.best_offense_pct,
            "best_defense_pct": self.best_defense_pct,
            "stale": self.stale,
            "price_note": self.price_note,
            "pob_score_pct": self.pob_score_pct,
        }


def row_from_result(result: Mapping[str, Any], *, pob_slot: str, text: str = "",
                    mode: str = "BETTER_FOR_BUILD") -> SessionRow | None:
    """One results row for the searched slot, from an Item Check result. None when the item does not fit.

    ``mode`` only picks the weights of the PoB rank (``pob_score_pct``); verdict and group never depend on it.
    """
    comparison = _comparison(result, pob_slot)
    if comparison is None:
        return None
    outcome = comparison.get("evaluation_outcome") or {}
    verdict = authoritative_public_verdict(dict(comparison))
    parse = result.get("pob_parse") or {}
    item = parse.get("item") or {}
    best = result.get("best_slot") or {}
    best_slot = str(best.get("pob_slot") or "")
    best_verdict = ""
    best_off = best_def = None
    if best_slot and best_slot != pob_slot:
        other = _comparison(result, best_slot) or {}
        other_outcome = other.get("evaluation_outcome") or {}
        best_verdict = verdict_words(authoritative_public_verdict(dict(other)), str(other_outcome.get("verdict_label") or ""))
        best_off = _axis_pct(other_outcome, "OFFENSE")
        best_def = _axis_pct(other_outcome, "DEFENSE")
    else:
        best_slot = ""
    content_hash = str((result.get("raw_input") or {}).get("content_hash") or "")
    return SessionRow(
        content_hash=content_hash,
        item_name=str(parse.get("display_name") or item.get("name") or "Item"),
        item_class=_item_class(text) or str(item.get("type") or ""),
        rarity=str(item.get("rarity") or "").title(),
        base=str(item.get("base_name") or ""),
        lines=mod_lines(text),
        verdict=verdict,
        verdict_label=verdict_words(verdict, str(outcome.get("verdict_label") or "")),
        quality=str(outcome.get("evaluation_quality") or ""),
        group=group_for(verdict),
        offense_pct=_axis_pct(outcome, "OFFENSE"),
        defense_pct=_axis_pct(outcome, "DEFENSE"),
        gaps_closed=_gaps_closed(comparison),
        guardrails=_guardrails(outcome),
        best_slot=best_slot,
        best_slot_verdict=best_verdict,
        best_offense_pct=best_off,
        best_defense_pct=best_def,
        checked_at=time.time(),
        price_note=price_note(text),
        pob_score_pct=pob_weighted_score(comparison, mode),
        score=_num(outcome.get("final_score")),
        text=str(text or ""),
    )


def _desc(value: float | None) -> float:
    return -(value if value is not None else float("-inf"))


def order_key(row: SessionRow, mode: str) -> tuple:
    """Order inside one group (groups themselves come only from Item Check's verdict).

    Stronger build: PoB's weighted score (``pob_score_pct``, highest first, rows without one last), then offense,
    defense, item name, hash. Fix gaps: resistance gaps closed first, since closing them is what that mode searches
    for and the PoB score (damage and EHP only) does not see a resistance reaching its cap; then the PoB score, then
    defense, offense, item name, hash.
    """
    if mode == "FIX_MY_BUILD":
        return (-row.gaps_closed, _desc(row.pob_score_pct), _desc(row.defense_pct), _desc(row.offense_pct),
                row.item_name, row.content_hash)
    return (_desc(row.pob_score_pct), _desc(row.offense_pct), _desc(row.defense_pct), row.item_name, row.content_hash)


def _offense_key(row: SessionRow) -> tuple:
    return (_desc(row.offense_pct), _desc(row.defense_pct), row.item_name, row.content_hash)


def shared_guardrail_reason(rows: Iterable[SessionRow]) -> str:
    """The guardrail reason, said once when every Not viable row shares it."""
    reasons = {next((g["reason"] for g in row.guardrails if g.get("not_viable") and g.get("reason")), "")
               for row in rows}
    reasons.discard("")
    return next(iter(reasons)) if len(reasons) == 1 else ""


@dataclass
class UpgradeSearchSession:
    slot: str
    slot_label: str
    mode: str
    mode_label: str
    current_item: str
    fingerprint: str
    baseline_generation: int
    league: str = ""
    url: str = ""
    state: str = ACTIVE
    stale_reason: str = ""
    started_at: float = field(default_factory=time.time)
    rows: dict[str, SessionRow] = field(default_factory=dict)
    last_misfit: str = ""
    checked: int = 0

    @property
    def active(self) -> bool:
        return self.state == ACTIVE

    def add(self, row: SessionRow) -> SessionRow:
        self.rows.pop(row.content_hash, None)
        self.rows[row.content_hash] = row
        while len(self.rows) > MAX_ROWS:
            self.rows.pop(next(iter(self.rows)))
        self.checked = len(self.rows)
        self.last_misfit = ""
        return row

    def grouped(self) -> dict[str, list[SessionRow]]:
        groups: dict[str, list[SessionRow]] = {name: [] for name in GROUP_ORDER}
        for row in self.rows.values():
            groups.setdefault(row.group, []).append(row)
        for name in groups:
            groups[name].sort(key=lambda row: order_key(row, self.mode))
        return groups

    def best_elsewhere(self) -> str:
        """A slot every upgrade-or-better row prefers over the searched one ("Better in another slot")."""
        slots = {row.best_slot for row in self.rows.values()}
        if len(slots) == 1 and "" not in slots and self.rows:
            return next(iter(slots))
        return ""

    def overlay_line(self, row: SessionRow) -> str:
        """Board H: where the item went, then one comparison in words. Never a rank or a score."""
        head = f"Added to {self.slot_label} results"
        if row.group == GROUP_UNCERTAIN:
            return f"{head} · can't judge reliably"
        upgrades = self.grouped()[GROUP_UPGRADES]
        # The list is ranked by the PoB score, so "best offense" is checked on offense itself, not on list order.
        leader = upgrades[0] if self.mode == "FIX_MY_BUILD" or not upgrades else min(upgrades, key=_offense_key)
        if row.group == GROUP_UPGRADES and upgrades and leader.content_hash == row.content_hash:
            if len(upgrades) == 1:
                return f"{head} · first upgrade so far"
            return f"{head} · " + ("closes the most gaps so far" if self.mode == "FIX_MY_BUILD" else "best offense so far")
        count = len(upgrades)
        if count == 0:
            return f"{head} · no upgrades yet"
        return f"{head} · {count} upgrade{'s' if count != 1 else ''} so far"

    def mark_stale(self, reason: str) -> None:
        if not self.rows and self.state == ACTIVE:
            self.state = ENDED
            return
        self.state = STALE
        self.stale_reason = reason
        for row in self.rows.values():
            row.stale = True

    def end(self) -> None:
        if self.state == ACTIVE:
            self.state = ENDED

    def learning_rows(self) -> list[dict[str, Any]]:
        """Judged rows for refining the search (memory only, never logged)."""
        return [{"text": row.text, "score": row.score, "verdict": row.verdict, "guardrails": row.guardrails,
                 "group": row.group} for row in self.rows.values() if row.text and not row.stale]

    def texts(self) -> list[tuple[str, str]]:
        return [(row.content_hash, row.text) for row in self.rows.values() if row.text]

    def to_dict(self) -> dict[str, Any]:
        groups = self.grouped()
        not_viable = groups[GROUP_NOT_VIABLE]
        return {
            "slot": self.slot,
            "slot_label": self.slot_label,
            "mode": self.mode,
            "mode_label": self.mode_label,
            "current_item": self.current_item,
            "fingerprint": self.fingerprint,
            "league": self.league,
            "url": self.url,
            "state": self.state,
            "watching": self.state == ACTIVE,
            "stale_reason": self.stale_reason,
            "checked": len(self.rows),
            "last_misfit": self.last_misfit,
            "best_elsewhere": self.best_elsewhere(),
            "not_viable_reason": shared_guardrail_reason(not_viable),
            "groups": [
                {"group": name, "title": GROUP_TITLES[name], "rows": [row.to_dict() for row in groups[name]]}
                for name in GROUP_ORDER
            ],
        }


class UpgradeSessionManager:
    """One active search. A new search, a build change or "Stop watching" ends it; past results are kept."""

    def __init__(self) -> None:
        self.session: UpgradeSearchSession | None = None

    @property
    def active(self) -> UpgradeSearchSession | None:
        session = self.session
        return session if session is not None and session.active else None

    def start(self, **kwargs: Any) -> UpgradeSearchSession:
        session = self.session
        if (session is not None and session.slot == kwargs.get("slot") and session.mode == kwargs.get("mode")
                and session.fingerprint == kwargs.get("fingerprint") and session.state != STALE):
            # Reopening the same search keeps collecting into it.
            session.state = ACTIVE
            session.url = str(kwargs.get("url") or session.url)
            session.league = str(kwargs.get("league") or session.league)
            return session
        if session is not None:
            session.end()
        self.session = UpgradeSearchSession(**kwargs)
        return self.session

    def stop(self) -> None:
        if self.session is not None:
            self.session.end()

    def build_changed(self, fingerprint: str, *, current_item: str = "") -> bool:
        """Ends the active search and greys its results when the build fingerprint changed. True when it changed."""
        session = self.session
        if session is None or not fingerprint or fingerprint == session.fingerprint or session.state == STALE:
            return False
        before = session.current_item or "your previous item"
        reason = f"Checked against {before}. Your build changed since, so these verdicts may be out of date."
        if current_item and current_item != session.current_item:
            reason = (f"Checked against {before}. You've equipped a different {session.slot_label} since, "
                      "so these verdicts may be out of date.")
        if session.active:
            reason += " Watching for copied items stopped."
        session.mark_stale(reason)
        return True

    def ingest(self, result: Mapping[str, Any], *, text: str) -> tuple[SessionRow | None, str]:
        """Adds an Item Check result to the active search. Returns (row, overlay line); (None, "") when not added."""
        session = self.active
        if session is None:
            return None, ""
        row = row_from_result(result, pob_slot=session.slot, text=text, mode=session.mode)
        if row is None:
            item_class = _item_class(text) or str(((result.get("pob_parse") or {}).get("item") or {}).get("type") or "")
            session.last_misfit = item_class or "item"
            return None, ""
        session.add(row)
        return row, session.overlay_line(row)

    def recheck_done(self, fingerprint: str, current_item: str, baseline_generation: int) -> None:
        session = self.session
        if session is None:
            return
        session.fingerprint = fingerprint
        session.current_item = current_item
        session.baseline_generation = baseline_generation
        session.stale_reason = ""
        # Rows checked again were replaced with fresh ones; a row whose check failed keeps its stale mark.
        session.state = ACTIVE

    def replace_row(self, result: Mapping[str, Any], *, text: str) -> SessionRow | None:
        session = self.session
        if session is None:
            return None
        row = row_from_result(result, pob_slot=session.slot, text=text, mode=session.mode)
        if row is not None:
            session.add(row)
        return row
