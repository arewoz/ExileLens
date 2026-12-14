"""Analyze Build measures the off-hand (shield, quiver) on real PoB instead of calling it weapon analysis."""

from __future__ import annotations

from pathlib import Path

import pytest

from exilelens.analysis.pipeline import analyze_build

ROOT = Path(__file__).resolve().parents[2]
CORPUS = ROOT / "fixtures" / "builds" / "public_corpus"
ONEHAND_BUILD = CORPUS / "core04_onehand_weapon.xml"  # one-hand mace + Gloom Ward, Tawhoan Tower Shield
WEAPON_SWAP_BUILD = CORPUS / "core04_weapon_swap.xml"  # weapon set II active: Cadiro's Gambit, Primed Quiver
pytestmark = [pytest.mark.integration, pytest.mark.real_pob]


def _offhand_row(engine, pob_config, build: Path) -> dict:
    result = analyze_build(engine, build_path=str(build), slot_filter="Weapon 2", pob_path=str(pob_config.pob_path))
    rows = [row for row in result["slots"] if row["pob_slot"] == "Weapon 2"]
    assert len(rows) == 1
    return rows[0]


@pytest.mark.parametrize(
    ("build", "allowed", "not_offered"),
    [
        (ONEHAND_BUILD, {"LIFE", "FIRE_RES"}, {"CAST_SPEED", "ATTACK_SPEED"}),
        (WEAPON_SWAP_BUILD, {"ATTACK_SPEED"}, {"CAST_SPEED", "FIRE_RES"}),
    ],
    ids=["tower-shield", "swap-quiver"],
)
def test_offhand_is_measured_with_stats_its_base_can_roll(real_pob_engine, pob_config, build, allowed, not_offered):
    row = _offhand_row(real_pob_engine, pob_config, build)
    assert row["product_slot"] == "OFFHAND_1"
    assert row["analysis_limited"] is False
    assert row["opportunity"]["band"] != "ANALYSIS LIMITED"

    probes = {probe["probe_id"]: probe for probe in row["probes"]}
    assert allowed <= set(probes), sorted(probes)
    assert not (not_offered & set(probes)), sorted(probes)
    assert all(probe["status"] in {"ok", "NO_SIGNAL", "REJECTED", "UNSUPPORTED_PROBE"} for probe in probes.values())

    contribution = row["contribution"]
    assert contribution is not None and contribution["status"] in {"ok", "invalid"}, contribution
    if contribution["status"] == "ok":
        assert contribution["restore"]["pass"] is True
