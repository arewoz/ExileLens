"""Issue 213 on real PoB: the worn amulet without its Spirit line leaves the build short of Spirit."""

from __future__ import annotations

from pathlib import Path

import pytest

from exilelens.items.evaluation import evaluate_item

ROOT = Path(__file__).resolve().parents[2]
CORPUS = ROOT / "fixtures" / "builds" / "public_corpus"
pytestmark = [pytest.mark.integration, pytest.mark.real_pob, pytest.mark.itemcheck]


def _worn(engine, slot: str) -> str:
    return next(row["raw"] for row in engine.get_equipment()["equipment"] if row["slot"] == slot)


def _without_spirit(raw: str) -> str:
    kept = [line for line in raw.splitlines() if "to Spirit" not in line]
    assert len(kept) < len(raw.splitlines()), "the amulet of this fixture must give Spirit"
    return "\n".join(kept)


def _check(engine, item_raw: str, build: Path) -> dict:
    return evaluate_item(item_raw, engine, build_path=str(build))["recommendation"]


@pytest.mark.parametrize("name", ["core04_bow_quiver.xml", "core04_weapon_swap.xml"])
def test_losing_needed_spirit_is_reported_and_limits_the_verdict(real_pob_engine, name: str) -> None:
    build = CORPUS / name
    real_pob_engine.load_build(build)
    fingerprint = real_pob_engine.get_metrics()["fingerprint_hash"]
    worn = _worn(real_pob_engine, "Amulet")
    row = _check(real_pob_engine, _without_spirit(worn), build)

    before, after = row["baseline"]["metrics"], row["candidate"]["metrics"]
    assert before["SpiritUnreserved"] >= 0 > after["SpiritUnreserved"]
    codes = {warning["code"] for warning in row["warnings"]}
    outcome = row["evaluation_outcome"]
    assert "SPIRIT_SHORTAGE" in codes
    assert "SPIRIT_SHORTAGE" in [item["code"] for item in outcome["guardrails_applied"]]
    assert "UPGRADE" not in outcome["verdict"]
    assert real_pob_engine.get_metrics()["fingerprint_hash"] == fingerprint
