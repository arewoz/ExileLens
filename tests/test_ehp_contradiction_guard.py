"""EHP contradiction guard for Path of Building 0.24 (PathOfBuilding-PoE2#2656).

PoB 0.24.0's accelerated hit count can lower TotalEHP when only maximum Life goes up.
ExileLens must not score that move: the EHP entry becomes "unreliable", keeps its
values for display, and drops out of deltas, scoring and the defence axis.
"""

from __future__ import annotations

from exilelens.items.evaluation_outcome import assess_quality
from exilelens.items.value_profiles import _metric_pct
from exilelens.metrics import build_metric_profile, ehp_contradicts_components, metric_unusable


def _raw(**fields: float) -> dict[str, float]:
    base = {
        "CombinedDPS": 1000.0,
        "TotalEHP": 140125.0,
        "Life": 2629.0,
        "EnergyShield": 0.0,
        "Mana": 400.0,
        "FireResist": 75.0,
        "ColdResist": 75.0,
        "LightningResist": 75.0,
        "ChaosResist": 20.0,
        "PhysicalMaximumHitTaken": 5000.0,
        "FireMaximumHitTaken": 9000.0,
        "ColdMaximumHitTaken": 9000.0,
        "LightningMaximumHitTaken": 9000.0,
        "ChaosMaximumHitTaken": 4000.0,
        "Armour": 3000.0,
        "Evasion": 0.0,
        "BlockChance": 25.0,
    }
    base.update(fields)
    return base


def test_life_gain_with_ehp_drop_is_a_contradiction() -> None:
    # Measured on PoB 0.24.0: +20 maximum Life, EHP 140,125 -> 96,696.
    assert ehp_contradicts_components(_raw(), _raw(Life=2653.0, TotalEHP=96696.0))


def test_max_res_gain_with_ehp_drop_is_a_contradiction() -> None:
    # +1% maximum fire resistance: fire max hit goes up, EHP drops to 98,868.
    candidate = _raw(FireResist=76.0, FireMaximumHitTaken=9400.0, TotalEHP=98868.0)
    assert ehp_contradicts_components(_raw(), candidate)


def test_life_loss_with_ehp_rise_is_a_contradiction() -> None:
    assert ehp_contradicts_components(_raw(TotalEHP=96696.0), _raw(Life=2600.0, TotalEHP=131439.0))


def test_consistent_moves_are_trusted() -> None:
    assert not ehp_contradicts_components(_raw(), _raw(Life=2800.0, TotalEHP=150000.0))
    assert not ehp_contradicts_components(_raw(), _raw(Life=2400.0, TotalEHP=120000.0))


def test_mixed_component_moves_are_trusted() -> None:
    # Life up, armour down: either direction of EHP can be legitimate.
    assert not ehp_contradicts_components(_raw(), _raw(Life=2700.0, Armour=1000.0, TotalEHP=120000.0))


def test_max_hit_alone_against_ehp_is_trusted() -> None:
    # EHP +9% while only physical max hit drops: weak evidence, scored as a mixed defence axis.
    assert not ehp_contradicts_components(_raw(), _raw(PhysicalMaximumHitTaken=4750.0, TotalEHP=152000.0))


def test_ehp_move_with_no_component_change_is_trusted() -> None:
    # Effects outside the component list may move EHP; the guard stays out of it.
    assert not ehp_contradicts_components(_raw(), _raw(TotalEHP=120000.0))


def test_small_ehp_moves_are_ignored() -> None:
    assert not ehp_contradicts_components(_raw(), _raw(Life=2640.0, TotalEHP=139000.0))


def test_missing_ehp_is_not_a_contradiction() -> None:
    current = _raw()
    del current["TotalEHP"]
    assert not ehp_contradicts_components(current, _raw(Life=2653.0))


def test_metric_profile_marks_contradicting_ehp_unreliable() -> None:
    profile = build_metric_profile(_raw(), _raw(Life=2653.0, TotalEHP=96696.0))
    ehp = profile["ehp"]
    assert ehp["availability"] == "unreliable"
    assert ehp["unreliable_reason"] == "EHP_CONTRADICTS_COMPONENTS"
    assert ehp["current"] == 140125.0
    assert ehp["candidate"] == 96696.0
    assert ehp["percent_delta"] is None
    assert ehp["absolute_delta"] is None
    assert ehp["direction"] == "neutral"
    assert metric_unusable(ehp)
    assert _metric_pct(ehp) == 0.0
    # The components themselves are still scored.
    assert profile["life"]["availability"] == "available"
    assert profile["life"]["absolute_delta"] == 24.0


def test_metric_profile_keeps_consistent_ehp() -> None:
    profile = build_metric_profile(_raw(), _raw(Life=2800.0, TotalEHP=150000.0))
    assert profile["ehp"]["availability"] == "available"
    assert not metric_unusable(profile["ehp"])
    assert profile["ehp"]["percent_delta"] is not None


def test_quality_reports_unreliable_ehp_not_unavailable() -> None:
    current, candidate = _raw(), _raw(Life=2653.0, TotalEHP=96696.0)
    comparison = {
        "pob_slot": "Ring 1",
        "baseline": {"metrics": current},
        "candidate": {"metrics": candidate, "item_present": True},
        "restore": {"pass": True},
    }
    profile = build_metric_profile(current, candidate)
    quality, reasons = assess_quality(comparison, metric_profile=profile, resist={"elements": {}})
    codes = [reason["code"] for reason in reasons]
    assert quality.value == "PARTIAL"
    assert "EHP_UNRELIABLE" in codes
    assert "EHP_UNAVAILABLE" not in codes
