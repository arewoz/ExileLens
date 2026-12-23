"""The in-game search box text built from a measured slot, checked against stats recorded from real Path of Building runs."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from exilelens.upgrade import ingame_search as module
from exilelens.upgrade.ingame_search import MAX_LENGTH, MAX_STATS, ingame_search, stat_fragment

pytestmark = pytest.mark.itemcheck

SLOTS = json.loads((Path(__file__).parent / "fixtures" / "ingame_search_slots.json").read_text(encoding="utf-8"))["slots"]
PROPERTIES = """Rarity: Rare
Storm Loop
Quality: +20% (augmented)
Physical Damage: 80-120
Fire Damage: 10-20
Cold Damage: 10-20
Lightning Damage: 1-40
Chaos Damage: 5-9
Critical Hit Chance: 5.00%
Attacks per Second: 1.20
Armour: 300
Evasion Rating: 200
Energy Shield: 100
Runic Ward: 50
Spirit: 100
Requires: Level 60, 50 Str, 50 Dex, 50 Int
Item Level: 80"""


def _by_id(entry):
    return f"{entry['build'][:16]}-{entry['slot']}"


def _search(entry, **view):
    return ingame_search({"trade_category": entry["trade_category"], "weights": entry["weights"], **view},
                         {"axes": {"per_mod": entry["per_mod"]}})


def _highlights(text: str, item: str) -> bool:
    """The search box: every quoted group must match some line, upper and lower case alike."""
    groups = re.findall(r'"([^"]*)"', text)
    assert groups and " ".join(f'"{group}"' for group in groups) == text
    return all(re.search(group, item, re.I | re.M) for group in groups)


def _item(item_class: str, *mods: str) -> str:
    return "\n".join([f"Item Class: {item_class}", PROPERTIES, *mods])


def _wording(text: str) -> str:
    return re.sub(r"[+-]?\d+(?:\.\d+)?|\+?#", "#", text.replace(" (Local)", "")).lower()


def _row(text, *, trade_id="explicit.stat_1", example="", share=1.0):
    return {"trade_id": trade_id, "text": text, "example": example, "share": share}


def _built(rows, tested=(), category="accessory.ring", **view):
    return ingame_search({"trade_category": category, "weights": rows, **view},
                         {"axes": {"per_mod": [{"text": t, "line": t.replace("#", "12")} for t in tested]}})


# --------------------------------------------------------------------------- recorded slots


@pytest.mark.parametrize("entry", SLOTS, ids=_by_id)
def test_only_items_with_a_chosen_stat_are_highlighted(entry) -> None:
    result = _search(entry)
    chosen = {stat["line"] for stat in result["stats"]}
    assert 3 <= len(chosen) <= MAX_STATS and len(result["text"]) <= MAX_LENGTH
    assert not _highlights(result["text"], _item(result["item_class"]))
    hits = set()
    for mod in entry["per_mod"]:
        wording = _wording(mod["line"])
        assert _highlights(result["text"], _item(result["item_class"], mod["line"])) is (wording in chosen), mod["line"]
        hits |= {wording} & chosen
    assert hits == chosen


@pytest.mark.parametrize("entry", SLOTS, ids=_by_id)
def test_each_fragment_matches_only_its_own_stat(entry) -> None:
    for stat in _search(entry)["stats"]:
        matched = {_wording(mod["line"]) for mod in entry["per_mod"] if re.search(stat["fragment"], mod["line"], re.I)}
        assert matched == {stat["line"]}


@pytest.mark.parametrize("entry", SLOTS, ids=_by_id)
def test_other_item_classes_stay_dark(entry) -> None:
    result = _search(entry)
    line = next(m["line"] for m in entry["per_mod"] if _wording(m["line"]) == result["stats"][0]["line"])
    assert _highlights(result["text"], _item(result["item_class"], line))
    assert not _highlights(result["text"], _item("Charms", line))


def test_the_examples_the_owner_accepted() -> None:
    texts = {(entry["build"][:6], entry["slot"]): _search(entry)["text"] for entry in SLOTS}
    assert texts[("life01", "Ring 1")] == (
        r'"class: rings" "to level|extra chaos|increased cast|^\+?[\d.]+% increased maximum life$|extra fire|'
        r'to maximum life|spell damage$|extra cold"')
    assert texts[("core04", "Gloves")] == (
        '"class: gloves" "lightning and chaos|all projectile|to chaos|fire and chaos|cold and chaos|attack speed|'
        'to armour|lightning resistance"')


# --------------------------------------------------------------------------- rules


def test_the_weakest_stats_are_dropped_until_the_text_fits(monkeypatch) -> None:
    entry = next(entry for entry in SLOTS if entry["trade_category"] == "weapon.bow")
    full = _search(entry)
    monkeypatch.setattr(module, "MAX_LENGTH", 100)
    short = _search(entry)
    assert len(short["text"]) <= 100 < len(full["text"])
    assert 0 < len(short["stats"]) < len(full["stats"])
    assert short["stats"] == full["stats"][:len(short["stats"])]
    monkeypatch.setattr(module, "MAX_LENGTH", 5)
    assert _search(entry)["text"] == ""


def test_pseudo_totals_are_left_out() -> None:
    result = _built([_row("#% total to Fire Resistance", trade_id="pseudo.pseudo_total_fire_resistance"),
                     _row("# to maximum Life", trade_id="explicit.stat_2")])
    assert [stat["trade_id"] for stat in result["stats"]] == ["explicit.stat_2"]
    assert _built([_row("#% total to Fire Resistance", trade_id="pseudo.pseudo_total_fire_resistance")])["text"] == ""


def test_the_local_suffix_never_reaches_the_text() -> None:
    result = _built([_row("#% increased Attack Speed (Local)")], ["#% increased Attack Speed (Local)", "# to Strength"])
    assert "local" not in result["text"]
    assert _highlights(result["text"], _item("Rings", "12% increased Attack Speed"))


def test_a_negative_roll_is_searched_by_the_words_on_the_item() -> None:
    text = "#% increased Charm Charges used"
    result = _built([_row(text, example="10% reduced Charm Charges used")], ["#% increased Charm Charges gained"])
    assert _highlights(result["text"], _item("Rings", "10% reduced Charm Charges used"))
    clash = _built([_row("#% increased Light Radius", example="10% reduced Light Radius")], ["#% increased Light Radius of Allies"])
    assert _highlights(clash["text"], _item("Rings", "15% reduced Light Radius"))


def test_a_stat_inside_another_stats_text_is_told_apart() -> None:
    tested = ["#% increased Attack Speed", "Minions have #% increased Attack Speed", "#% increased Attack Speed with Bows"]
    result = _built([_row(tested[0])], tested)
    assert _highlights(result["text"], _item("Rings", "12% increased Attack Speed"))
    for line in ("Minions have 12% increased Attack Speed", "12% increased Attack Speed with Bows"):
        assert not _highlights(result["text"], _item("Rings", line))


def test_a_stat_that_cannot_be_told_apart_has_no_fragment() -> None:
    assert stat_fragment("# to strength", ["12 to strength"]) is None


def test_implicit_and_explicit_of_one_stat_count_once() -> None:
    result = _built([_row("# to maximum Life"), _row("# to maximum Life", trade_id="implicit.stat_1")])
    assert len(result["stats"]) == 1


def test_small_stats_are_left_out_except_when_fixing_gaps() -> None:
    rows = [_row("# to maximum Life"), _row("# to Strength", trade_id="explicit.stat_2", share=0.05)]
    assert len(_built(rows)["stats"]) == 1
    assert len(_built(rows, mode="FIX_MY_BUILD")["stats"]) == 2


def test_an_unknown_item_class_leaves_only_the_stat_group() -> None:
    result = _built([_row("# to maximum Life")], category=None)
    assert result["item_class"] == "" and result["text"] == '"to maximum"'


def test_nothing_measured_gives_no_text() -> None:
    assert ingame_search({"weights": []}, {}) == {"text": "", "item_class": "", "stats": []}
