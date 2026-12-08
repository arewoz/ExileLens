"""NOT VIABLE for a transient reason (level / attributes / mana) still carries the verdict the item gets once usable."""
from __future__ import annotations

import pytest

from exilelens.items.compact_tooltip import verdict_headline
from exilelens.items.evaluation_outcome import (
    EvaluationQuality,
    PublicVerdict,
    decide_verdict,
    potential_suffix,
)
from exilelens.items.guardrails import GUARDRAIL_RULES, NOT_VIABLE_CEILING, TRANSIENT_NOT_VIABLE_CODES, AppliedGuardrail

pytestmark = pytest.mark.itemcheck


def _guardrail(code: str) -> AppliedGuardrail:
    rule = GUARDRAIL_RULES[code]
    return AppliedGuardrail(code, rule.score_ceiling, rule.not_viable, rule.reason)


def test_transient_codes_are_not_viable_rules():
    assert TRANSIENT_NOT_VIABLE_CODES <= {code for code, rule in GUARDRAIL_RULES.items() if rule.not_viable}


def test_level_requirement_keeps_not_viable_but_reports_the_usable_verdict():
    decision = decide_verdict(80.0, [_guardrail("EQUIP_REQUIREMENT_NOT_MET")], EvaluationQuality.FULL)
    assert decision.verdict == PublicVerdict.NOT_VIABLE
    assert decision.final_score == NOT_VIABLE_CEILING          # the item's score is still the not-viable one
    assert decision.potential is not None
    assert decision.potential.verdict == PublicVerdict.MEANINGFUL_UPGRADE
    assert decision.potential.final_score == 80.0


def test_other_guardrails_still_limit_the_usable_verdict():
    decision = decide_verdict(
        80.0, [_guardrail("ATTRIBUTE_REQUIREMENT_LOST"), _guardrail("RES_CAP_LOST")], EvaluationQuality.FULL
    )
    assert decision.verdict == PublicVerdict.NOT_VIABLE
    assert decision.potential.verdict == PublicVerdict.SIDEGRADE


def test_broken_build_or_skill_has_no_usable_verdict():
    for code in ("BUILD_INVALID", "MAIN_SKILL_INVALID"):
        decision = decide_verdict(80.0, [_guardrail(code), _guardrail("EQUIP_REQUIREMENT_NOT_MET")], EvaluationQuality.FULL)
        assert decision.verdict == PublicVerdict.NOT_VIABLE
        assert decision.potential is None


def test_headline_and_suffix():
    outcome = {"verdict": "NOT_VIABLE", "verdict_label": "NOT VIABLE", "potential_verdict": "MINOR_UPGRADE",
               "potential_verdict_label": "MINOR UPGRADE"}
    assert potential_suffix(outcome) == " · once usable: MINOR UPGRADE"
    assert verdict_headline({"evaluation_outcome": outcome}) == "NOT VIABLE · once usable: MINOR UPGRADE"
    assert potential_suffix({"verdict": "MINOR_UPGRADE", "potential_verdict": "MINOR_UPGRADE"}) == ""
    assert verdict_headline({"evaluation_outcome": {"verdict": "NOT_VIABLE", "verdict_label": "NOT VIABLE"}}) == "NOT VIABLE"
