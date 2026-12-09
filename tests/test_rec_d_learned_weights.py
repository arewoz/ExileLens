"""Recommendation layer D: refine Stronger build weights from listings Item Check has judged in this search."""

from __future__ import annotations

import random

import pytest

from exilelens.upgrade import learned_weights as lw
from exilelens.upgrade.judge_weights import SUM_SCALE

pytestmark = pytest.mark.itemcheck

TEMPLATES = [
    {"trade_id": "explicit.stat_life", "text": "+# to maximum Life"},
    {"trade_id": "explicit.stat_fire", "text": "+#% to Fire Resistance"},
    {"trade_id": "explicit.stat_phys", "text": "Adds # to # Physical Damage to Attacks"},
    {"trade_id": "explicit.stat_ias", "text": "#% increased Attack Speed"},
    {"trade_id": "implicit.stat_life", "text": "+# to maximum Life"},
]

LISTING = (
    "Item Class: Rings\nRarity: Rare\nGale Band\nRuby Ring\n--------\nItem Level: 80\n--------\n"
    "+12% to Fire Resistance (implicit)\n--------\n+70 to maximum Life\n+31(30-35)% to Fire Resistance\n"
    "Adds 4 to 10 Physical Damage to Attacks\n7% increased Attack Speed\n+5% to Cold Resistance\n"
)


def test_listing_values_read_explicit_mods_by_trade_template() -> None:
    values = lw.listing_values(LISTING, TEMPLATES)
    assert values == {"explicit.stat_life": 70.0, "explicit.stat_fire": 31.0, "explicit.stat_phys": 7.0,
                      "explicit.stat_ias": 7.0}  # implicit skipped, ranges averaged, unknown mods ignored


def _samples(true, n, noise=0.0, seed=3):
    rng = random.Random(seed)
    rows = []
    for _ in range(n):
        values = {tid: rng.uniform(0, 80) for tid in true}
        rows.append((values, sum(true[t] * v for t, v in values.items()) + rng.gauss(0, noise)))
    return rows


def test_too_few_listings_never_refine() -> None:
    prior = {"a": 1.0, "b": 1.0}
    assert lw.fit_weights(_samples({"a": 2.0, "b": 0.5}, lw.MIN_SAMPLES - 1), prior) is None


def test_fit_moves_toward_the_judged_weights_and_stays_anchored_to_the_prior() -> None:
    true, prior = {"a": 2.0, "b": 0.5}, {"a": 1.0, "b": 1.0}
    samples = _samples(true, 10)
    few = lw.fit_weights(samples, prior)

    def error(weights):
        return sum((sum(weights[t] * v for t, v in x.items()) - y) ** 2 for x, y in samples)

    assert error(few) < error(prior)  # closer to what Item Check said
    assert few["a"] > prior["a"] and few["a"] < true["a"]  # moved toward the evidence, held back by the prior
    weak = lw.fit_weights(_samples(true, 10), prior, strength=0.01)
    assert weak["a"] == pytest.approx(2.0, rel=0.05) and weak["b"] == pytest.approx(0.5, rel=0.1)


def test_unseen_stats_keep_their_prior_and_weights_never_go_negative() -> None:
    prior = {"a": 1.0, "b": 1.0, "unseen": 3.0}
    fitted = lw.fit_weights(_samples({"a": 1.0, "b": -2.0}, 12, seed=5), prior, strength=0.01)
    assert fitted["unseen"] == 3.0
    assert fitted["b"] == 0.0


def test_refine_uses_clean_judged_rows_only() -> None:
    intent = [{"trade_id": "explicit.stat_life", "text": "+# to maximum Life", "weight": 1.0},
              {"trade_id": "explicit.stat_fire", "text": "+#% to Fire Resistance", "weight": 1.0}]
    rows = []
    for i in range(10):
        life, fire = 20 + 6 * i, 40 - 3 * i
        score = 50 - 2.0 + (0.02 * life + 0.04 * fire)  # Sum/100 with true weights 2 and 4, equipped item = 2 points
        rows.append({"text": f"R\n--------\n+{life} to maximum Life\n+{fire}% to Fire Resistance\n", "score": score,
                     "verdict": "SIDEGRADE", "guardrails": [], "group": "NOT_BETTER"})
    rows.append({"text": rows[0]["text"], "score": 10.0, "verdict": "NOT_VIABLE", "group": "NOT_VIABLE",
                 "guardrails": [{"code": "RESISTANCE_CAP", "not_viable": True}]})  # capped: dropped
    rows.append({"text": rows[0]["text"], "score": None, "verdict": "UNCERTAIN", "guardrails": [], "group": "UNCERTAIN"})
    result = lw.refine(intent, rows, equipped_points=2.0)
    assert result["samples"] == 10
    assert result["weights"]["explicit.stat_fire"] > result["weights"]["explicit.stat_life"] > 1.0
    assert lw.refine(intent, rows, equipped_points=None) is None
    assert SUM_SCALE == 100.0


def test_search_intent_uses_learned_weights_only_on_item_check_aligned_searches() -> None:
    from exilelens.upgrade.search_intent import build_intent
    from tests.test_rec_a_judge_weights import _generator

    generator = _generator()
    kwargs = dict(mode="BETTER_FOR_BUILD", build={}, primary={}, generator=generator, judge_profile="BALANCED")
    plain = build_intent(**kwargs)["retrieval"]
    first = plain["weights"][0]["trade_id"]
    learned = build_intent(**kwargs, learned_weights={first: 0.0})["retrieval"]
    assert learned["source"] == "ITEM_CHECK_LEARNED"
    row = next(w for w in learned["weights"] if w["trade_id"] == first)
    assert row["weight"] == 0.0 and row["prior_weight"] == plain["weights"][0]["weight"]
    assert learned["weights"][-1]["trade_id"] == first  # re-ordered by its new weight


# --------------------------------------------------------------------------- Upgrades page


def _page_with_rows(monkeypatch, rows):
    from PySide6.QtWidgets import QApplication

    from tests import test_uf01_upgrades_page as uf01
    from tests.test_rec_a_judge_weights import _generator

    QApplication.instance() or QApplication([])
    monkeypatch.setattr(uf01, "_generator", lambda: _generator(base_delta={"TotalDPS": 50.0}))
    page, controller, _ = uf01._page(QApplication.instance())
    context = controller.upgrade_context
    monkeypatch.setattr(controller, "upgrade_context", lambda: {**context(), "value_profile": "BALANCED"}, raising=False)
    monkeypatch.setattr(controller, "upgrade_learning_rows", lambda slot, mode: list(rows), raising=False)
    uf01._open_ring(page)
    controller.finish()
    return page


def _judged(n):
    return [{"text": f"R\n--------\n{10 + i}% increased Damage\n+{40 + 5 * i} to maximum Life\n",
             "score": 50.0 + 0.1 * i, "verdict": "SIDEGRADE", "guardrails": [], "group": "NOT_BETTER"} for i in range(n)]


def test_page_offers_refine_only_after_enough_clean_verdicts(monkeypatch) -> None:
    page = _page_with_rows(monkeypatch, _judged(lw.MIN_SAMPLES - 1))
    assert page._refine_btn.isHidden() and page._unrefine_btn.isHidden()


def test_page_refines_from_checked_items_and_undoes_it(monkeypatch) -> None:
    page = _page_with_rows(monkeypatch, _judged(lw.MIN_SAMPLES + 2))
    aligned_url = page.trade_url()
    assert not page._refine_btn.isHidden()
    assert page._refine_btn.text() == f"Refine from {lw.MIN_SAMPLES + 2} checked items"

    page._refine_btn.click()
    assert page._composed["intent"]["retrieval"]["source"] == "ITEM_CHECK_LEARNED"
    assert page.trade_url() != aligned_url
    assert page._refine_btn.isHidden() and not page._unrefine_btn.isHidden()
    assert "refined from" in page._refine_text.text()

    page._unrefine_btn.click()
    assert page.trade_url() == aligned_url and not page._refine_btn.isHidden()
