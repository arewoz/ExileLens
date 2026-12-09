"""Recommendation layer D: refine Stronger build weights from listings Item Check has already judged.

Layer A gives each mod a weight from single-mod PoB measurements, assuming mods add up. Item Check then judges whole
items, where mods interact and axes saturate. After the player has checked enough listings from one search, those
verdicts say how far the linear estimate is off. This module fits the weights to them with ridge regression that pulls
every weight toward its layer-A value (the prior), so a handful of listings nudges the search and never replaces it:

    minimise  sum_i (x_i . w - y_i)^2  +  sum_j k * d_j * (w_j - w0_j)^2,   d_j = sum_i x_ij^2

``y_i`` is the listing's Item Check score in trade-Sum units against a mod-less item (score - 50 + the equipped item's
points, times SUM_SCALE), ``x_i`` the listing's rolled values for the searched trade stats. With ``k = 1`` an
uncorrelated weight lands half-way between the data and the prior.

Only listings with a clean judgement count: no guardrail ceilings (they cap the score for reasons the Sum cannot see)
and a definite verdict. Pure, no network: the listing text comes from the player's own clipboard checks.
"""

from __future__ import annotations

import re
from typing import Any, Iterable, Mapping

from exilelens.upgrade.judge_weights import SUM_SCALE

#: Fewer judged listings than this and the search is not refined.
MIN_SAMPLES = 8
#: Prior strength k (see module doc).
PRIOR_STRENGTH = 1.0
_NUMBER = r"([+-]?\d+(?:\.\d+)?)"
_TAIL = re.compile(r"\s*\((?:implicit|rune|enchant|crafted|desecrated|fractured)\)\s*$", re.I)


def _template_pattern(text: str) -> re.Pattern[str] | None:
    """"#% increased Damage" -> a regex with one group per '#'. A leading '+' on the item line is optional."""
    text = str(text or "").strip()
    if "#" not in text:
        return None
    parts = [re.escape(part) for part in text.split("#")]
    body = _NUMBER.join(parts)
    body = body.replace(r"\+" + _NUMBER, _NUMBER)  # "+#" in the template: the sign is captured by the number
    return re.compile(rf"^{body}$", re.I)


def listing_values(text: str, templates: Iterable[Mapping[str, Any]]) -> dict[str, float]:
    """Rolled values of explicit mods in a copied listing, per trade stat id. Ranges ("Adds # to #") average."""
    patterns = [(str(t.get("trade_id") or ""), _template_pattern(str(t.get("text") or ""))) for t in templates]
    patterns = [(tid, pattern) for tid, pattern in patterns if tid.startswith("explicit.") and pattern is not None]
    values: dict[str, float] = {}
    for raw in str(text or "").replace("\r\n", "\n").split("\n"):
        line = raw.strip()
        if not line or _TAIL.search(line) or line.startswith(("{", "\"")):
            continue
        line = re.sub(r"\(\d+(?:\.\d+)?-\d+(?:\.\d+)?\)", "", line).strip()  # advanced-copy roll ranges
        for trade_id, pattern in patterns:
            match = pattern.match(line)
            if match:
                numbers = [float(group) for group in match.groups()]
                values[trade_id] = values.get(trade_id, 0.0) + sum(numbers) / len(numbers)
                break
    return values


def _solve(matrix: list[list[float]], vector: list[float]) -> list[float] | None:
    """Gauss-Jordan with partial pivoting; None when singular."""
    n = len(vector)
    a = [row[:] + [vector[i]] for i, row in enumerate(matrix)]
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(a[r][col]))
        if abs(a[pivot][col]) < 1e-12:
            return None
        a[col], a[pivot] = a[pivot], a[col]
        for r in range(n):
            if r != col and a[r][col]:
                factor = a[r][col] / a[col][col]
                a[r] = [x - factor * y for x, y in zip(a[r], a[col])]
    return [a[i][n] / a[i][i] for i in range(n)]


def fit_weights(samples: list[tuple[Mapping[str, float], float]], prior: Mapping[str, float],
                *, strength: float = PRIOR_STRENGTH) -> dict[str, float] | None:
    """Ridge toward ``prior``. ``samples`` are (trade values, target Sum). None below MIN_SAMPLES or when unsolvable."""
    if len(samples) < MIN_SAMPLES or not prior:
        return None
    ids = list(prior)
    xs = [[float(values.get(tid, 0.0)) for tid in ids] for values, _y in samples]
    ys = [float(y) for _values, y in samples]
    n = len(ids)
    gram = [[sum(x[i] * x[j] for x in xs) for j in range(n)] for i in range(n)]
    rhs = [sum(x[i] * y for x, y in zip(xs, ys)) for i in range(n)]
    for i, tid in enumerate(ids):
        # Stats no listing had keep their prior exactly (penalty dominates: d_j = 0 -> unit penalty).
        penalty = strength * gram[i][i] if gram[i][i] > 0 else 1.0
        gram[i][i] += penalty
        rhs[i] += penalty * float(prior[tid])
    solved = _solve(gram, rhs)
    if solved is None:
        return None
    # A stat never makes an item worse in the search: negative fits fall back to zero.
    return {tid: round(max(0.0, value), 4) for tid, value in zip(ids, solved)}


def samples_from_rows(rows: Iterable[Mapping[str, Any]], templates: Iterable[Mapping[str, Any]],
                      *, equipped_points: float) -> list[tuple[dict[str, float], float]]:
    """Judged session rows -> fitting samples. Rows need ``text``, ``score``, ``verdict`` and ``guardrails``."""
    templates = list(templates)
    samples = []
    for row in rows:
        score, text = row.get("score"), str(row.get("text") or "")
        if score is None or not text or row.get("guardrails") or str(row.get("group") or "") == "UNCERTAIN":
            continue
        values = listing_values(text, templates)
        if values:
            samples.append((values, SUM_SCALE * (float(score) - 50.0 + float(equipped_points))))
    return samples


def refine(intent_weights: list[Mapping[str, Any]], rows: Iterable[Mapping[str, Any]], *,
           equipped_points: float | None) -> dict[str, Any] | None:
    """Learned weights for an Item Check aligned search, or None when there is not enough clean evidence."""
    if equipped_points is None:
        return None
    prior = {str(w["trade_id"]): float(w["weight"]) for w in intent_weights if w.get("trade_id")}
    templates = [{"trade_id": w.get("trade_id"), "text": w.get("text")} for w in intent_weights]
    samples = samples_from_rows(rows, templates, equipped_points=equipped_points)
    fitted = fit_weights(samples, prior)
    if fitted is None:
        return None
    return {"weights": fitted, "samples": len(samples)}
