"""WHY KEEP CURRENT damage / EHP reasons also exist for campaign-level builds (no endgame-only floor)."""

from __future__ import annotations

from exilelens.items.decision import _keep_current_reasons


def _codes(offense: tuple[float, float], ehp: tuple[float, float]) -> set[str]:
    profile = {
        "primary_offense": {"current": offense[0], "candidate": offense[0] + offense[1], "absolute_delta": offense[1]},
        "ehp": {"current": ehp[0], "candidate": ehp[0] + ehp[1], "absolute_delta": ehp[1]},
    }
    return {r.code for r in _keep_current_reasons({"metric_profile": profile}, [])}


def test_level_16_build_losing_damage_and_ehp_gets_the_reasons() -> None:
    assert _codes((48.5, -3.0), (340.0, -20.0)) >= {"KEEP_CURRENT_DAMAGE", "KEEP_CURRENT_EHP"}


def test_small_build_ignores_losses_below_half_a_percent() -> None:
    assert not _codes((900.0, -0.6), (4000.0, -0.6)) & {"KEEP_CURRENT_DAMAGE", "KEEP_CURRENT_EHP"}


def test_endgame_behaviour_is_unchanged() -> None:
    assert _codes((2_000_000.0, -0.6), (40_000.0, -0.6)) >= {"KEEP_CURRENT_DAMAGE", "KEEP_CURRENT_EHP"}
    assert not _codes((2_000_000.0, -0.4), (40_000.0, 0.0)) & {"KEEP_CURRENT_DAMAGE", "KEEP_CURRENT_EHP"}
