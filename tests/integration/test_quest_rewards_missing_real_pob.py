"""PoB 0.27.0 keeps campaign quest rewards as nodes of the 1.0 passive tree and converts no saved build.

A build saved earlier is then calculated without them (100 Spirit, life, resistances). ExileLens says so and never adds
the rewards itself. The corpus fixtures carry theirs as a custom modifier block, which counts as present.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from exilelens.items.pob_tree import describe_passive_tree

ROOT = Path(__file__).resolve().parents[2]
BUILD = ROOT / "fixtures" / "builds" / "public_corpus" / "core04_bow_quiver.xml"
pytestmark = [pytest.mark.integration, pytest.mark.real_pob, pytest.mark.itemcheck]

# Nodes of PoB's 1_0 tree: Gemrot Skull, Gembloom Skull (+30 Spirit each) and Gemcrust Skull (+40 Spirit).
SPIRIT_REWARDS = (14354, 46213, 55625)


def _raw(engine, tmp_path: Path, name: str, text: str) -> dict:
    path = tmp_path / f"{name}.xml"
    path.write_text(text, encoding="utf-8")
    engine.load_build(path)
    return engine.get_metrics()["raw"]


def _without_rewards(text: str) -> str:
    text, count = re.subn(r'<CustomModifierBlock title="Quest rewards".*?</CustomModifierBlock>', "", text, flags=re.S)
    assert count == 1
    return text


def test_a_build_saved_before_pob_0_27_is_reported_without_quest_rewards(real_pob_engine, tmp_path) -> None:
    text = BUILD.read_text(encoding="utf-8")
    kept = _raw(real_pob_engine, tmp_path, "kept", text)
    if "QuestRewardsMissing" not in kept:
        pytest.skip("this PoB still keeps quest rewards in its Config tab")
    lost = _raw(real_pob_engine, tmp_path, "lost", _without_rewards(text))

    assert kept["QuestRewardsMissing"] == 0 and lost["QuestRewardsMissing"] == 1
    assert kept["Spirit"] - lost["Spirit"] >= 100
    assert "no quest rewards" in describe_passive_tree(lost)[2]
    assert "no quest rewards" not in describe_passive_tree(kept)[2]


def test_quest_rewards_selected_on_the_1_0_tree_are_counted(real_pob_engine, tmp_path) -> None:
    text = _without_rewards(BUILD.read_text(encoding="utf-8")).replace('treeVersion="0_5"', 'treeVersion="1_0"')
    bare = _raw(real_pob_engine, tmp_path, "tree_bare", text)
    if "QuestRewardsMissing" not in bare:
        pytest.skip("this PoB still keeps quest rewards in its Config tab")
    taken = _raw(
        real_pob_engine, tmp_path, "tree_taken", text.replace(' nodes="', f' nodes="{",".join(map(str, SPIRIT_REWARDS))},', 1)
    )

    assert bare["QuestRewardsMissing"] == 1 and "select them there" in describe_passive_tree(bare)[2]
    assert taken["QuestRewardsMissing"] == 0 and describe_passive_tree(taken)[1] == "ok"
    assert taken["Spirit"] - bare["Spirit"] >= 100
