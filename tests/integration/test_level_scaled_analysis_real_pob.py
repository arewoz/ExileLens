"""A real build analysis probes a campaign character with flat stats it can actually roll.

The same fixture is analysed at character level 16 and 85. At 16 the flat probes (life, attributes) come from PoB's
affix table and are smaller; percentage probes are the same; every probe is still measured by PoB.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from exilelens.analysis.pipeline import analyze_build

ROOT = Path(__file__).resolve().parents[2]
BUILD = ROOT / "fixtures" / "builds" / "core04_player_ring.xml"
pytestmark = [pytest.mark.integration, pytest.mark.real_pob]

FLAT = ("LIFE", "ENERGY_SHIELD", "MANA", "STRENGTH", "DEXTERITY", "INTELLIGENCE")


def _at_level(tmp_path: Path, level: int) -> Path:
    text = BUILD.read_text(encoding="utf-8")
    text, count = re.subn(r'(<Build [^>]*?\blevel=")\d+(")', rf"\g<1>{level}\g<2>", text, count=1)
    assert count == 1
    out = tmp_path / f"analysis_level_{level}.xml"
    out.write_text(text, encoding="utf-8")
    return out


def _probes(result: dict) -> dict[str, dict]:
    """The default-magnitude global probe of each id (breakpoint and nonlinear samples left out)."""
    out: dict[str, dict] = {}
    for probe in result["global_probes"]:
        if probe.get("breakpoint_exact") or probe.get("nonlinear_sample") or probe.get("curve"):
            continue
        out.setdefault(probe["probe_id"], probe)
    return out


@pytest.fixture(scope="module")
def analyses(real_pob_engine, pob_config, tmp_path_factory) -> dict[int, dict]:
    tmp_path = tmp_path_factory.mktemp("level_analysis")
    pob_path = str(pob_config.pob_path)
    return {
        level: analyze_build(
            real_pob_engine, build_path=str(_at_level(tmp_path, level)), slot_filter="Amulet", pob_path=pob_path
        )
        for level in (16, 85)
    }


def test_campaign_flat_probes_are_smaller_and_still_measured(analyses) -> None:
    campaign, endgame = _probes(analyses[16]), _probes(analyses[85])
    for probe_id in FLAT:
        if probe_id not in endgame:
            continue
        small, full = campaign[probe_id], endgame[probe_id]
        assert 1 <= small["magnitude"] < full["magnitude"], probe_id
        # The line PoB measured is the sized one, not the endgame line.
        assert str(int(small["magnitude"])) in small["line"], probe_id
        assert small["status"] == full["status"], probe_id
    assert campaign["LIFE"]["magnitude"] <= 20


def test_percentage_probes_keep_their_size(analyses) -> None:
    campaign, endgame = _probes(analyses[16]), _probes(analyses[85])
    for probe_id in ("CAST_SPEED", "SPELL_DAMAGE"):
        assert campaign[probe_id]["magnitude"] == endgame[probe_id]["magnitude"], probe_id
        assert campaign[probe_id]["line"] == endgame[probe_id]["line"], probe_id


def test_a_smaller_life_probe_measures_a_smaller_life_gain(analyses) -> None:
    campaign, endgame = _probes(analyses[16])["LIFE"], _probes(analyses[85])["LIFE"]
    assert campaign["status"] == endgame["status"] == "ok"
    assert 0 < campaign["ehp_percent"] < endgame["ehp_percent"]


def test_without_pob_affix_data_the_endgame_sizes_are_kept(real_pob_engine, tmp_path) -> None:
    result = analyze_build(real_pob_engine, build_path=str(_at_level(tmp_path, 16)), slot_filter="Amulet", pob_path="")
    assert _probes(result)["LIFE"]["magnitude"] == 50.0
