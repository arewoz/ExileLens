"""Issue 213: an item that leaves the build short of Spirit says so and is at most a sidegrade (no PoB)."""

from __future__ import annotations

from typing import Any

import pytest

from exilelens.items.compact_tooltip import apply_compact_tooltip
from exilelens.items.more_info import build_more_info
from exilelens.items.spirit import SPIRIT_SHORTAGE, SPIRIT_SHORTAGE_UNVERIFIED, compare_spirit, spirit_warnings
from tests.test_verdict_consistency_policy import _comparison, _damage, _metrics, _outcome, _result

pytestmark = pytest.mark.itemcheck

TEXT = "Not enough Spirit: 18 short with this item. Damage assumes minions and persistent skills stay on."


def _spirit(total: float, free: float) -> dict[str, float]:
    return {"Spirit": total, "SpiritUnreserved": free}


BEFORE = _spirit(210.0, 16.0)
SHORT = _spirit(176.0, -18.0)


def _codes(before: dict[str, Any], after: dict[str, Any]) -> list[str]:
    return [row["code"] for row in spirit_warnings(before, after)]


@pytest.mark.parametrize("free_before, free_after, codes", [
    pytest.param(16.0, -18.0, [SPIRIT_SHORTAGE], id="shortage-caused"),
    pytest.param(0.0, -1.0, [SPIRIT_SHORTAGE], id="one-point"),
    pytest.param(16.0, 0.0, [], id="exactly-enough"),
    pytest.param(-5.0, -40.0, [], id="already-short"),
    pytest.param(-5.0, 10.0, [], id="shortage-repaired"),
    pytest.param(16.0, 50.0, [], id="gained"),
    pytest.param(16.0, 16.0, [], id="unchanged"),
])
def test_only_a_shortage_the_item_causes_is_reported(free_before: float, free_after: float, codes: list[str]) -> None:
    assert _codes(_spirit(200.0, free_before), _spirit(200.0 + free_after - free_before, free_after)) == codes


def test_a_shortage_without_a_total_change_counts_too() -> None:
    """The item can also raise what the skills reserve."""
    assert _codes(_spirit(100.0, 5.0), _spirit(100.0, -5.0)) == [SPIRIT_SHORTAGE]


@pytest.mark.parametrize("missing", ["Spirit", "SpiritUnreserved"])
def test_nothing_is_assumed_when_pob_reports_no_spirit(missing: str) -> None:
    after = {key: value for key, value in SHORT.items() if key != missing}
    assert compare_spirit(BEFORE, after) is None
    assert _codes(BEFORE, after) == []


@pytest.mark.parametrize("damage, plain, limited", [
    pytest.param(1.12, "MEANINGFUL_UPGRADE", "SIDEGRADE", id="an-upgrade-is-held-back"),
    pytest.param(0.80, "MEANINGFUL_DOWNGRADE", "MEANINGFUL_DOWNGRADE", id="a-downgrade-stays"),
])
def test_the_verdict_is_at_most_a_sidegrade(damage: float, plain: str, limited: str) -> None:
    before = _metrics(**BEFORE)
    assert _outcome(before, _damage(damage))["verdict"] == plain
    outcome = _outcome(before, {**_damage(damage), **SHORT})
    assert outcome["verdict"] == limited
    assert SPIRIT_SHORTAGE in [row["code"] for row in outcome["guardrails_applied"]]


def _views(after: dict[str, float], before: dict[str, float] = BEFORE) -> tuple[dict[str, Any], list[str]]:
    """(compact tooltip model, More Info SPIRIT lines) of an otherwise 12% damage upgrade."""
    model = _result(_comparison("Amulet", _metrics(**before), {**_damage(1.12), **after}))["presentation"]
    apply_compact_tooltip(model)
    sections = {section["id"]: section["lines"] for section in build_more_info(model)["sections"]}
    return model, sections.get("spirit", [])


def _row_text(model: dict[str, Any]) -> list[str]:
    return [f"{row['marker']} {row['label']} {row['delta_text']}" for row in model["impact_rows"] if row["key"] == "spirit"]


def test_the_player_reads_the_shortage_once_with_both_numbers() -> None:
    model, detail = _views(SHORT)
    assert model["critical_notes"][0] == f"⚠ {TEXT}"
    assert not [reason for reason in model["primary_reasons"] if "Spirit" in reason["text"]]
    assert _row_text(model) == ["▼ Spirit -34 (18 short)"]
    assert detail[:3] == ["Total: 210 → 176", "Unreserved: 16 → -18", TEXT]


def test_gained_spirit_is_shown_and_its_use_is_not_counted() -> None:
    model, detail = _views(_spirit(244.0, 50.0))
    assert model["evaluation_outcome"]["verdict"] == "MEANINGFUL_UPGRADE"
    assert not [note for note in model["critical_notes"] if "Spirit" in note]
    assert _row_text(model) == ["▲ Spirit +34 (50 free)"]
    assert detail == ["Total: 210 → 244", "Unreserved: 16 → 50",
                      "Extra minions or persistent skills this Spirit could pay for are not counted."]


def test_a_build_already_short_is_told_so_but_not_limited() -> None:
    model, detail = _views(_spirit(190.0, -30.0), before=_spirit(200.0, -20.0))
    assert model["evaluation_outcome"]["verdict"] == "MEANINGFUL_UPGRADE"
    assert detail[-1] == "Your build is already short of Spirit in Path of Building."


def test_unchanged_spirit_adds_nothing() -> None:
    model, detail = _views(BEFORE)
    assert _row_text(model) == [] and detail == []


def test_missing_quest_rewards_make_it_a_note_to_check_in_game() -> None:
    """PoB then shows less Spirit than the character has, so the item is not limited."""
    flags = {"QuestRewardsMissing": 1.0, "CharacterLevel": 60.0}
    assert _codes({**BEFORE, **flags}, {**SHORT, **flags}) == [SPIRIT_SHORTAGE_UNVERIFIED]
    model, _ = _views({**SHORT, **flags}, before={**BEFORE, **flags})
    assert model["evaluation_outcome"]["verdict"] == "MEANINGFUL_UPGRADE"
    assert [note for note in model["critical_notes"] if note.startswith("◐ Spirit may be 18 short")]
