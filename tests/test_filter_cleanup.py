"""Remaining filter findings of the 1.1.6 review: FL-04, FL-06, FL-08, the second half of FL-09, FL-11 and FL-12."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from exilelens.filters import benchmark08b as bm
from exilelens.filters import native_bases as nb
from exilelens.filters import profile_policy as pp
from exilelens.filters import rule_ir
from exilelens.filters import rules as rules_module
from exilelens.filters.build_needs import BuildNeedsSnapshot
from exilelens.filters.install import unchanged_since_written
from exilelens.filters.intel_generate import filter_body_sha256, fingerprint_from_needs, generate
from exilelens.filters.preview import PreviewItem, UnknownCondition, preview_decision
from exilelens.filters.profile_policy import LEVELS
from exilelens.filters.rule_pruning import condition_lines, drop_unmatchable
from exilelens.filters.rules import GeneratedRule
from exilelens.filters.scene_pool import CAMPAIGN_SCENE, campaign_scene_area, campaign_scene_items, random_scene_items

ROOT = Path(__file__).resolve().parents[1]
NEEDS = ROOT / "tests" / "fixtures" / "filter_needs" / "filter08e"
GENERAL = BuildNeedsSnapshot.unavailable("General filter", "no build connected")


def _rule(name, *lines, **meta):
    return GeneratedRule(meta.pop("category", "T"), name, [lines[0], *(f"\t{line}" for line in lines[1:])], 1, **meta)


def _needs(name):
    return bm.load_snapshots(NEEDS)[name] if name else GENERAL


# -- FL-04: a connected build without an analysis ----------------------------------------------------------------------------------------------
@pytest.fixture
def page_and_controller(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import QObject, Signal
    from PySide6.QtWidgets import QApplication

    import exilelens.ui.filters_page as module

    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(module, "find_poe2_filter_directory", lambda: None)

    class Controller(QObject):
        build_changed = Signal()
        engine_ready = Signal()
        engine_failed = Signal(str)
        analysis_started = Signal(int)
        analysis_finished = Signal(object)
        analysis_error = Signal(str)
        analysis_stale = Signal()
        baseline_generation = 1
        build_info = SimpleNamespace(is_ready=False, path="", name="")

        def connect_build(self, name):
            self.build_info = SimpleNamespace(is_ready=True, path=f"C:/builds/{name}.xml", name=name)
            self.baseline_generation += 1
            self.build_changed.emit()

        def disconnect_build(self):
            self.build_info = SimpleNamespace(is_ready=False, path="", name="")
            self.build_changed.emit()

        def submit_analyze_build(self, *, slot=None, defence_probes=False):
            return 7

    controller = Controller()
    page = module.FiltersPage(controller, SimpleNamespace())
    yield page, controller
    page.close()
    app.processEvents()


def _everything_said(page) -> str:
    return "\n".join((page._personalization.text(), page._intel_label.text(), page._intelligence_note.text(), page._build_label.text(),
                      page._filter_text[:page._filter_text.index("# [[TOC]]")]))


def test_connected_build_is_not_called_missing(page_and_controller):
    page, controller = page_and_controller
    assert "no build connected" in _everything_said(page)
    general = filter_body_sha256(page._filter_text)
    controller.connect_build("spark")
    said = _everything_said(page)
    assert "no build connected" not in said and "no PoB build connected" not in said
    assert "build not analyzed" in page._intelligence_note.text()
    assert "# Build: spark (" in page._filter_text and "# Intelligence Notes: build not analyzed" in page._filter_text
    assert filter_body_sha256(page._filter_text) == general          # not analyzed: the rules stay the general filter
    controller.disconnect_build()
    assert "no build connected" in _everything_said(page) and "# Build: General filter (" in page._filter_text


def test_an_analysis_that_runs_or_fails_does_not_rebuild_the_same_filter(page_and_controller):
    page, controller = page_and_controller
    controller.connect_build("spark")
    text = page._filter_text
    page._analyze.click()
    page.on_page_shown()
    assert "analyzing" in page._intel_label.text().lower() and page._filter_text is text
    controller.analysis_error.emit("PoB stopped")
    page.on_page_shown()
    assert "PoB stopped" in page._intel_label.text() and page._filter_text is text


# -- FL-06: rules that can never decide an item ------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("name", ["", "spark_fixture", "core04_bow_quiver", "corpus02_giants_blood_shield"])
@pytest.mark.parametrize("level", LEVELS)
def test_no_rule_repeats_the_conditions_of_an_earlier_one(name, level):
    conditions = [frozenset(condition_lines(rule.lines)) for rule in generate(_needs(name), level).rules]
    assert len(conditions) == len(set(conditions))


@pytest.mark.parametrize("name, level", [("", "Uber Strict"), ("spark_fixture", "Strict"), ("core04_minion_actor", "Uber Strict")])
def test_leaving_rules_out_changes_no_decision(monkeypatch, name, level):
    """Exact comparison over the whole item space: visibility, style and the rule that decides are the same."""
    pruned = generate(_needs(name), level).rules
    monkeypatch.setattr(rules_module, "drop_unmatchable", list)
    full = generate(_needs(name), level).rules
    assert len(pruned) < len(full)
    report = rule_ir.compare(full, pruned)
    assert report.equivalent(strict=True), report.diffs[:3]


RINGS = 'BaseType == "Ruby Ring" "Iron Ring"'


@pytest.mark.parametrize("earlier, later", [
    ([], ["AreaLevel >= 65", "AreaLevel <= 64"]),
    ([], ["BaseType == \"Ruby Ring\"", "BaseType == \"Iron Ring\""]),
    ([[RINGS, "ItemLevel >= 75"]], ["ItemLevel >= 75", RINGS]),                                          # same conditions, other order
    ([[RINGS, "ItemLevel >= 75"]], ['BaseType == "Ruby Ring"', 'Class "Rings"', "ItemLevel >= 82"]),
    ([["Rarity Normal"], ["Rarity Magic Rare"], ["Rarity Unique", RINGS]], [RINGS]),                     # rarity by rarity
    ([['Class "Flasks"']], ['Class "Life Flasks"']),
    ([["Quality >= 10"]], ["Quality = 12"]),
])
def test_a_rule_nothing_can_reach_is_left_out(earlier, later):
    first = [_rule(str(i), "Show", *conditions) for i, conditions in enumerate(earlier)]
    assert drop_unmatchable([*first, _rule("later", "Hide", *later)]) == first


@pytest.mark.parametrize("earlier, later", [
    ([RINGS, "ItemLevel >= 75"], [RINGS, "ItemLevel >= 74"]),
    ([RINGS, "AreaLevel <= 64"], [RINGS]),
    (['BaseType == "Ruby Ring"'], [RINGS]),
    ([RINGS], ['Class "Rings"']),
    (['Class "Life Flasks"'], ['Class "Flasks"']),
    ([RINGS, "Corrupted False"], [RINGS]),
    ([RINGS, "Rarity <= Rare"], [RINGS, "Rarity Normal"]),                                               # not read, so never assumed
    (["ItemLevel >= 1"], ["AreaLevel <= 64"]),
])
def test_a_rule_with_an_item_of_its_own_stays(earlier, later):
    both = [_rule("earlier", "Show", *earlier), _rule("later", "Hide", *later)]
    assert drop_unmatchable(both) == both


def test_a_rule_with_continue_takes_nothing_from_the_rules_below():
    styled = _rule("styled", "Show", "Rarity Rare", "SetFontSize 40", "Continue")
    later = _rule("later", "Hide", "Rarity Rare", "AreaLevel >= 65")
    assert drop_unmatchable([styled, later]) == [styled, later]


def test_a_contradictory_rule_with_continue_is_left_out():
    assert drop_unmatchable([_rule("never", "Show", "AreaLevel >= 65", "AreaLevel <= 64", "Continue")]) == []


def test_high_item_levels_in_the_campaign_are_kept():
    """Not provable: a carried item dropped in a campaign area does match `ItemLevel >= 82` with `AreaLevel <= 64`."""
    rule = _rule("campaign", "Show", "ItemLevel >= 82", "AreaLevel <= 64")
    assert drop_unmatchable([rule]) == [rule]


# -- FL-08: the preview covers the campaign and names what it does not know ----------------------------------------------------------------------
@pytest.mark.parametrize("condition", ["DropLevel >= 10", "Identified True", "ItemLevel >= high", "ItemLevel >=", "Corrupted maybe", "Rarity <= Mythic",
                                       'Class == "Rings"', 'BaseType != "Ruby Ring"'])
@pytest.mark.parametrize("before", [(), ('Class "Belts"',)])          # also when another condition already rules the item out
def test_unknown_condition_is_reported(condition, before):
    rules = [_rule("odd", "Hide", *before, condition), _rule("rest", "Show")]
    with pytest.raises(UnknownCondition, match="does not know the condition"):
        preview_decision(rules, PreviewItem("Ruby Ring", "", "Rings", "Ruby Ring"))
    (finding,) = rule_ir.gate(rules)
    assert (finding.kind, finding.rule) == ("UNKNOWN_CONDITION", "odd") and condition in finding.detail
    assert [f.kind for f in rule_ir.analyse(rules).findings if f.rule == "odd"] == ["DEAD"]


def test_unknown_condition_blocks_generation(monkeypatch):
    original = rules_module.RuleGenerator.generate_all
    monkeypatch.setattr(rules_module.RuleGenerator, "generate_all",
                        lambda self: [_rule("odd", "Show", 'Class "Rings"', "ItemLevel >= 1", "Identified True"), *original(self)])
    result = generate(GENERAL, "Strict")
    assert not result.valid and any("UNKNOWN_CONDITION" in error and "Identified True" in error for error in result.errors)


def test_campaign_scene_is_one_campaign_area_with_bases_that_drop_there():
    areas = set()
    for seed in range(120):
        items, area = campaign_scene_items(seed), campaign_scene_area(seed)
        areas.add(area)
        assert items == campaign_scene_items(seed) and {(i.area_level, i.item_level) for i in items} == {(area, area)}
        assert area <= pp.CAMPAIGN_MAX_AREA_LEVEL
        assert all(nb.entry_of(i.base_type).drop_level <= area for i in items if i.category.startswith("Random: ") and nb.entry_of(i.base_type)
                   and nb.entry_of(i.base_type).pob_class)
        assert all(i.gem_level < 14 for i in items)
    assert min(areas) <= 15 < max(areas)                             # both sides of the early floor
    assert all(i.area_level >= pp.MAPS_MIN_AREA_LEVEL for seed in range(60) for i in random_scene_items(seed))


def test_campaign_scene_shows_the_campaign_half_of_the_filter():
    """The level changes the campaign too (the ladder): that difference was not visible in any scene."""
    rules = {level: generate(GENERAL, level).rules for level in ("Relaxed", "Uber Strict")}
    hidden = {level: sum(preview_decision(rules[level], item).hidden for seed in range(8) for item in campaign_scene_items(seed)) for level in rules}
    assert hidden["Relaxed"] == 0 < hidden["Uber Strict"]


def test_the_page_offers_the_campaign_scene_and_names_the_area(page_and_controller):
    page, _controller = page_and_controller
    assert page._preview_status.text().startswith("Maps · ")
    page._scene_preset.setCurrentText(CAMPAIGN_SCENE)
    assert page._scene_preset.currentText() == CAMPAIGN_SCENE
    assert page._preview_status.text().startswith(f"Campaign, area level {campaign_scene_area(page._seed)} · ")
    assert page._preview_labels


# -- FL-09, second half: an equipment base the registry cannot settle ----------------------------------------------------------------------------
_UNSETTLED = """
import json, sys
from pathlib import Path
from exilelens.filters import native_bases as nb
nb.REGISTRY_FILE = Path(sys.argv[1])
from exilelens.filters.build_needs import BuildNeedsSnapshot
from exilelens.filters.intel_generate import generate
from exilelens.filters.preview import PreviewItem, preview_decision
from exilelens.filters.profile_policy import LEVELS
out = {}
for level in LEVELS:
    result = generate(BuildNeedsSnapshot.unavailable("General filter", "no build connected"), level)
    hidden = [(base, rarity, tier, area) for base, cls in (("Ruby Ring", "Rings"), ("Rusted Cuirass", "Body Armours"))
              for rarity in ("Normal", "Magic", "Rare", "Unique") for tier in ((0, 2, 3, 4, 5) if rarity == "Rare" else (0,)) for area in (10, 40, 82)
              if preview_decision(result.rules, PreviewItem(base, "", cls, base, rarity, item_level=area, area_level=area, unidentified_item_tier=tier)).hidden]
    out[level] = {"valid": result.valid, "hidden": hidden, "named": '"Ruby Ring"' in result.text, "excluded": [e[:2] for e in result.excluded_bases],
                  "header": next(line for line in result.text.splitlines() if line.startswith("# Data:"))}
print(json.dumps(out))
"""


def test_unsettled_equipment_base_stays_visible_and_is_reported(tmp_path):
    data = json.loads(nb.REGISTRY_FILE.read_text(encoding="utf-8"))
    for name in ("Ruby Ring", "Rusted Cuirass"):
        data["entries"][name] = {**data["entries"][name], "status": "AMBIGUOUS", "note": "test"}
    registry = tmp_path / "registry.json"
    registry.write_text(json.dumps(data), encoding="utf-8")
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src"), "PYTHONDONTWRITEBYTECODE": "1"}
    run = subprocess.run([sys.executable, "-c", _UNSETTLED, str(registry)], capture_output=True, text=True, env=env, timeout=300)
    assert run.returncode == 0, run.stderr
    for level, seen in json.loads(run.stdout).items():
        assert seen["valid"] and not seen["named"]                   # one unsettled base does not cost the player the whole filter ...
        assert seen["hidden"] == [], level                           # ... and never hides the item
        assert ["(equipment base catalog)", "Ruby Ring"] in seen["excluded"]
        assert ["(equipment base catalog)", "Rusted Cuirass"] in seen["excluded"]
        assert f"{len(seen['excluded'])} item base(s) the base list cannot confirm: " in seen["header"]


def test_known_unidentified_rares_keep_their_hide():
    rules = generate(GENERAL, "Uber Strict").rules
    known = PreviewItem("Rusted Cuirass", "", "Body Armours", "Rusted Cuirass", "Rare", unidentified_item_tier=3)
    assert preview_decision(rules, known).hidden
    added = PreviewItem("Base Added By A Patch", "", "Body Armours", "Base Added By A Patch", "Rare", unidentified_item_tier=3)
    assert not preview_decision(rules, added).hidden


# -- FL-11: drop levels between the groups of the campaign ladder --------------------------------------------------------------------------------
def test_every_ladder_base_ages():
    bases = [base for base in rules_module.all_verified_bases() if rules_module.ladder_facts(base)]
    assert len(bases) > 500
    for base in bases:
        drop = rules_module.ladder_facts(base)[2]
        assert drop is not None, base
        for level in ("Strict", "Very Strict", "Uber Strict"):
            assert pp.outdated_threshold(level, drop) >= drop + pp.campaign_ladder()["outdated_gap"][level], base      # never early


def test_vampiric_longsword_follows_its_neighbours():
    assert nb.entry_of("Vampiric Longsword").drop_level == 9 and pp.drop_group_max(9) == 16
    assert (pp.drop_group_max(8), pp.drop_group_max(10), pp.drop_group_max(None)) == (8, 16, None)
    rules = generate(GENERAL, "Strict").rules

    def hidden(area):
        return preview_decision(rules, PreviewItem("Vampiric Longsword", "", "Two Hand Swords", "Vampiric Longsword", "Normal", item_level=area,
                                                   area_level=area)).hidden
    threshold = pp.outdated_threshold("Strict", 9)
    assert not hidden(threshold - 1) and hidden(threshold) and hidden(64)


# -- FL-12: the command line writes like the installer -------------------------------------------------------------------------------------------
@pytest.fixture
def run_cli(monkeypatch, tmp_path):
    from exilelens.filters import cli
    build, needs = tmp_path / "build.xml", tmp_path / "needs.json"
    build.write_text("<PathOfBuilding2/>", encoding="utf-8")
    needs.write_text(GENERAL.to_json(), encoding="utf-8")
    monkeypatch.setattr(cli, "load_config", lambda: None)
    monkeypatch.setattr(cli, "Engine", lambda _config: SimpleNamespace(load_build=lambda *a, **k: None, shutdown=lambda: None))
    monkeypatch.setattr(cli, "BuildFingerprintExtractor", lambda _engine: SimpleNamespace(extract=lambda context: fingerprint_from_needs(GENERAL)))

    def run(output: Path) -> int:
        monkeypatch.setattr(sys, "argv", ["cli", "--build", str(build), "--needs", str(needs), "--profile", "Strict", "--output", str(output)])
        return cli.main()
    return run


def test_cli_writes_the_exact_bytes_and_replaces_its_own_file(run_cli, tmp_path):
    output = tmp_path / "out" / "my choice.filter"
    assert run_cli(output) == 0
    content = output.read_bytes()
    assert b"\r" not in content and unchanged_since_written(content)
    assert run_cli(output) == 0 and output.read_bytes() == content
    assert [p.name for p in output.parent.iterdir()] == [output.name]


def test_cli_keeps_an_edited_file_as_bak(run_cli, tmp_path, capsys):
    output = tmp_path / "mine.filter"
    assert run_cli(output) == 0
    edited = output.read_bytes() + b"\n# my rule\n"
    output.write_bytes(edited)
    assert run_cli(output) == 0
    assert (tmp_path / "mine.filter.bak").read_bytes() == edited and b"# my rule" not in output.read_bytes()
    assert "mine.filter.bak" in capsys.readouterr().out


def test_cli_never_replaces_a_foreign_file(run_cli, tmp_path, capsys):
    output = tmp_path / "other.filter"
    output.write_bytes(b"# someone else's filter\nShow\n")
    assert run_cli(output) == 1
    assert output.read_bytes() == b"# someone else's filter\nShow\n" and "not owned by ExileLens" in capsys.readouterr().err
