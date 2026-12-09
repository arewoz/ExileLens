"""Recommendation layer E on the main tooltip: the measured "what would make it an upgrade" line, and the repair
probe that feeds it (score_probe_metrics now reports a public verdict)."""

from __future__ import annotations

import pytest

from exilelens.items.compact_tooltip import apply_compact_tooltip
from exilelens.items.next_step import next_step_lines, repair_line_texts
from exilelens.items.upgrade_path import classify_upgrade_path_state
from tests.test_m2_3_deterministic_why import _delta, _outcome

pytestmark = pytest.mark.itemcheck

FIRE = {"probe_id": "FIRE_RES", "label": "Fire Resistance", "magnitude": 12, "unit": "percent"}
REPAIR_STEPS = [{"line": "+12% Fire Resistance", "label": "Fire Resistance", "magnitude": 12, "probe_id": "FIRE_RES"}]


def _block(**kw):
    return {"product_state": "TRADEOFF", "pending": False, "paths": [], "repair_steps": REPAIR_STEPS,
            "after_repair": None, **kw}


def test_verified_repair_becomes_an_upgrade_line() -> None:
    lines = next_step_lines(_block(paths=[dict(FIRE)]))
    assert [line["text"] for line in lines] == [
        "Becomes an upgrade with +12% Fire Resistance from another slot or a craft. Tested in PoB."]
    assert lines[0]["next_step"] is True


def test_repair_plus_item_stat_says_on_this_item() -> None:
    cast = {"label": "Cast Speed", "magnitude": 8, "unit": "percent", "kind": "secondary"}
    text = next_step_lines(_block(paths=[dict(FIRE), cast]))[0]["text"]
    assert text == "Becomes an upgrade with +12% Fire Resistance and +8% Cast Speed more on this item. Tested in PoB."


def test_tested_repair_that_is_not_enough_says_so() -> None:
    lines = next_step_lines(_block(product_state="NOT_CLOSE", after_repair={"repaired_verdict": "SIDEGRADE"}))
    assert [line["text"] for line in lines] == ["Even with +12% Fire Resistance it stays a sidegrade."]


@pytest.mark.parametrize("block", [
    {},
    _block(pending=True, paths=[dict(FIRE)]),
    _block(product_state="ALREADY_UPGRADE", paths=[dict(FIRE)]),
    _block(product_state="UNCERTAIN", paths=[dict(FIRE)]),
    _block(),  # nothing tested
    _block(after_repair={"repaired_verdict": "MINOR_UPGRADE"}, paths=[]),  # upgrade without a path: no claim
])
def test_no_line_without_a_measured_outcome(block) -> None:
    assert next_step_lines(block) == []


def test_repair_lines_no_longer_replace_the_reasons_on_the_tooltip() -> None:
    outcome = _outcome("SIDEGRADE", [_delta("primary_offense", 4.0), _delta("ehp", -6.0)])
    model = {"evaluation_outcome": outcome, "rows": [], "warning_groups": [],
             "current_edge": {"title": "WHY CURRENT WINS", "lines": ["+12% Fire Resistance"]},
             "upgrade_path": _block(paths=[dict(FIRE)])}
    apply_compact_tooltip(model)
    assert model["primary_reasons_title"] != "WHY CURRENT WINS"
    assert all(reason["text"] not in repair_line_texts(_block()) for reason in model["primary_reasons"])
    assert model["next_step_lines"][0]["kind"] == "NEXT_STEP_UPGRADE"


def test_other_current_edge_lines_are_kept() -> None:
    outcome = _outcome("SIDEGRADE", [_delta("ehp", -6.0)])
    model = {"evaluation_outcome": outcome, "rows": [], "warning_groups": [],
             "current_edge": {"title": "WHY CURRENT WINS", "lines": ["Loses 40 Life"]}, "upgrade_path": _block()}
    apply_compact_tooltip(model)
    assert model["primary_reasons_title"] == "WHY CURRENT WINS"


@pytest.mark.parametrize("verdict", ["MINOR_DOWNGRADE", "MEANINGFUL_DOWNGRADE"])
def test_public_downgrades_near_the_line_are_probed(verdict) -> None:
    result = {"recommendation": {"public_verdict": verdict, "verdict": verdict, "value": {"rating": 44.0},
                                 "warnings": [{"code": "RES_CAP_LOST"}]}, "decision": {}}
    assert classify_upgrade_path_state(result) != "NOT_CLOSE"


def test_score_probe_metrics_reports_a_public_verdict() -> None:
    from exilelens.analysis.probes import score_probe_metrics
    from exilelens.items.value_profiles import ValueProfile

    base = {"CombinedDPS": 1000.0, "TotalEHP": 5000.0, "FireResist": 75.0, "ColdResist": 75.0,
            "LightningResist": 75.0, "ChaosResist": 0.0}
    better = {**base, "CombinedDPS": 1150.0, "TotalEHP": 5300.0}
    scored = score_probe_metrics(base, better, ValueProfile.BALANCED)
    assert scored["verdict"] in {"MINOR_UPGRADE", "MEANINGFUL_UPGRADE"}
    assert score_probe_metrics(base, base, ValueProfile.BALANCED)["verdict"] == "SIDEGRADE"


def test_resistance_repair_lines_keep_the_percent_sign() -> None:
    # Real PoB (corpus02e tradeoff amulet) returned unit "resistance" for COLD_RES; the line lost its "%".
    from exilelens.items.upgrade_path import _format_path_line

    assert _format_path_line({"label": "Cold Resistance", "magnitude": 11.0, "unit": "resistance"}) == "+11% Cold Resistance"
    assert _format_path_line({"label": "Energy Shield", "magnitude": 81.0, "unit": "flat"}) == "+81 Energy Shield"


def test_next_step_line_keeps_the_percent_sign_on_resistances() -> None:
    from exilelens.items.next_step import next_step_lines

    block = {"product_state": "NEAR_MISS", "pending": False, "repair_steps": [{"line": "+11% Cold Resistance"}],
             "after_repair": {"repaired_verdict": "MEANINGFUL_UPGRADE"},
             "paths": [{"label": "Cold Resistance", "magnitude": 11.0, "unit": "resistance", "kind": "repair"}]}
    assert next_step_lines(block)[0]["text"] == "Becomes an upgrade with +11% Cold Resistance from another slot or a craft. Tested in PoB."
