"""P4 (docs/POE2_1_0_READINESS.md): a mod line the installed Path of Building cannot parse is counted and disclosed.

The candidate is a public fixture ring plus one invented line no PoB version knows. The note is informational:
the evaluation still runs and the line is only reported, never guessed.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from exilelens.items.evaluation import evaluate_item

ROOT = Path(__file__).resolve().parents[2]
BUILD = ROOT / "fixtures" / "builds" / "core04_player_ring.xml"
RING = ROOT / "fixtures" / "items" / "core04_offense_ring.txt"
pytestmark = [pytest.mark.integration, pytest.mark.real_pob, pytest.mark.itemcheck]

_INVENTED = "Grants a made up readiness effect that no Path of Building version knows"


def test_unknown_mod_line_is_counted_and_noted(real_pob_engine) -> None:
    plain = evaluate_item(RING.read_text(encoding="utf-8"), real_pob_engine, build_path=str(BUILD))
    assert plain["pob_parse"]["item"]["unparsed_mod_lines"] == 0

    candidate = RING.read_text(encoding="utf-8").rstrip() + f"\n{_INVENTED}\n"
    result = evaluate_item(candidate, real_pob_engine, build_path=str(BUILD))
    assert result["pob_parse"]["item"]["unparsed_mod_lines"] == 1
    row = next(r for r in result["slot_comparisons"] if r["pob_slot"] == "Ring 1")
    notes = [n for n in row["evaluation_outcome"]["unsupported_or_unmodeled"] if n["code"] == "POB_UNPARSED_MOD_LINES"]
    assert len(notes) == 1 and notes[0]["detail"].startswith("1 mod line on this item")
