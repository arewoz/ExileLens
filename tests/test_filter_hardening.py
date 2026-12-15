"""Filter hardening (review findings FL-02, FL-03, FL-05, FL-07, FL-09 and the groundwork for FL-01)."""
from __future__ import annotations

import os
import subprocess
import sys
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from exilelens.filters import data_drift as drift
from exilelens.filters import install as install_module
from exilelens.filters import native_bases as nb
from exilelens.filters import rule_ir, validation
from exilelens.filters.build_needs import BuildNeedsSnapshot
from exilelens.filters.install import get_filter_path, install_test_filter
from exilelens.filters.intel_generate import filter_body_sha256, generate
from exilelens.filters.preview import PreviewItem, preview_decision
from exilelens.filters.profile_policy import LEVELS
from exilelens.filters.rules import GeneratedRule
from exilelens.filters.serialize import FilterMetadata, FilterSerializer

ROOT = Path(__file__).resolve().parents[1]
NEEDS = ROOT / "tests" / "fixtures" / "filter_needs" / "filter08e"
GENERAL = BuildNeedsSnapshot.unavailable("General filter", "no build connected")


@pytest.fixture(scope="module")
def general():
    return {level: generate(GENERAL, level) for level in LEVELS}


# -- FL-02: a unique on a base the registry does not know is never hidden by a class-wide rule -----------------------------------------------
@pytest.mark.parametrize("item_class", ["Charms", "Life Flasks", "Mana Flasks", "Waystones"])
@pytest.mark.parametrize("level", LEVELS)
def test_unique_on_an_unknown_base_is_shown(general, level, item_class):
    for area in (1, 64, 65, 70, 75, 82):
        for tier in ((1, 10, 15) if item_class == "Waystones" else (0,)):
            for quality in (0, 12):
                item = PreviewItem("New Unique", "", item_class, "Base Added By A Patch", "Unique", item_level=area, area_level=area,
                                   waystone_tier=tier, quality=quality)
                decision = preview_decision(general[level].rules, item)
                assert not decision.hidden, (area, tier, quality, decision.rule_name)


def test_class_wide_hides_stay_one_rule_with_a_rarity_list(general):
    """`Rarity Normal Magic Rare` is the form the generator already emits; an operator in the file would be new to the game client."""
    for level, count in zip(LEVELS, (0, 1, 2, 6, 12)):
        rules = [r for r in general[level].rules if r.state == "HIDE" and r.row.startswith(("charms_", "flasks_", "waystones_"))]
        assert len(rules) == len({r.name for r in rules}) == count
        assert all(r.lines.count("\tRarity Normal Magic Rare") == 1 for r in rules)
        assert "Rarity <" not in general[level].text and "Rarity >" not in general[level].text


def test_ordinary_flasks_and_charms_keep_their_decision(general):
    for item_class, base in (("Charms", "Ruby Charm"), ("Flasks", "Ultimate Life Flask")):
        for rarity in ("Normal", "Magic"):
            item = PreviewItem(base, "", item_class, base, rarity, item_level=70, area_level=70)
            assert preview_decision(general["Uber Strict"].rules, item).hidden


@pytest.mark.parametrize("condition, matching", [
    ("Rarity <= Rare", {"Normal", "Magic", "Rare"}), ("Rarity >= Rare", {"Rare", "Unique"}), ("Rarity < Magic", {"Normal"}),
    ("Rarity = Unique", {"Unique"}), ("Rarity Normal Magic", {"Normal", "Magic"})])
def test_rarity_operators_mean_the_same_in_preview_and_validator(condition, matching):
    rule = GeneratedRule("T", "t", ["Hide", f"\t{condition}"], 1)
    hidden = {r for r in ("Normal", "Magic", "Rare", "Unique") if preview_decision([rule], PreviewItem("x", "", "Rings", "", r)).hidden}
    assert hidden == matching
    assert validation.validate_syntax(f"Hide\n\t{condition}\n").passed


@pytest.mark.parametrize("condition", ["Rarity <=", "Rarity <= Rare Unique", "Rarity <= Mythic", "Rarity == ", "Rarity"])
def test_malformed_rarity_is_rejected(condition):
    assert not validation.validate_syntax(f"Hide\n\t{condition}\n").passed


# -- FL-03: the order and hierarchy validators see the BaseType lines ------------------------------------------------------------------------
HIDE_FIRST = 'Hide\n\tBaseType == "Divine Orb"\nShow\n\tBaseType == "Divine Orb"\n'
SHOW_FIRST = 'Show\n\tBaseType == "Divine Orb"\nHide\n\tBaseType == "Divine Orb"\n'


def test_precedence_rejects_a_hide_that_covers_the_show():
    result = validation.validate_precedence(HIDE_FIRST)
    assert not result.passed
    assert "'Divine Orb' hidden at line 1" in result.errors[0] and "[3]" in result.errors[0]      # the lines of the two blocks
    assert validation.validate_precedence(SHOW_FIRST).passed
    assert not validation.validate_all(HIDE_FIRST).passed


def test_profile_hierarchy_reads_the_shown_bases():
    shown, hidden = 'Show\n\tBaseType == "Divine Orb"\n', 'Hide\n\tBaseType == "Divine Orb"\n'
    assert validation.validate_profile_hierarchy(shown, shown, shown).passed
    assert validation.validate_profile_hierarchy(shown, shown, hidden).warnings
    assert not validation.validate_profile_hierarchy(shown, hidden, shown).passed
    assert not validation.validate_profile_hierarchy(hidden, shown, shown).passed


def test_generated_levels_pass_the_hierarchy_check(general):
    text = {level: general[level].text for level in LEVELS}
    for trio in zip(LEVELS, LEVELS[1:], LEVELS[2:]):
        assert validation.validate_profile_hierarchy(*(text[level] for level in trio)).passed


# -- FL-05: blocks without conditions, control characters in the header ----------------------------------------------------------------------
@pytest.mark.parametrize("text", [
    'Hide\nShow\n\tClass "Stackable Currency"\n',                       # hides everything
    'Show\n\tClass "Stackable Currency"\nHide\n\tSetFontSize 18\n',    # ... also as the last block
    'Show\n\tSetFontSize 40\nHide\n\tClass "Rings"\n',                 # a Show for everything makes the rest unreachable
])
def test_a_block_without_conditions_is_rejected(text):
    result = validation.validate_syntax(text)
    assert not result.passed and "without conditions" in " ".join(result.errors)


def test_the_final_show_everything_block_stays_legal(general):
    assert validation.validate_syntax('Hide\n\tClass "Rings"\nShow\n\tSetFontSize 30\n').passed
    assert all(result.valid for result in general.values())


@pytest.mark.parametrize("separator", ["\n", "\r\n", "\r", "\x0b", "\x0c", "\x1c", "\x85", " ", " ", "\x00"])
def test_a_build_name_cannot_write_filter_lines(separator):
    name = separator.join(("My build", "Hide", "# x"))
    result = generate(replace(GENERAL, label=name), "Relaxed")
    assert result.valid
    assert "# Build: My build Hide # x (" in result.text
    assert separator in "\r\n" or separator not in result.text
    blocks = [line.strip() for line in result.text.splitlines() if line.strip() in ("Show", "Hide")]
    assert blocks[0] == "Show"


def test_every_header_field_is_cleaned():
    bad = "a\nHide\tb"
    metadata = FilterMetadata(bad, bad, bad, bad, bad, datetime(2026, 1, 1, tzinfo=timezone.utc), bad, bad, bad, bad, bad, bad)
    text = FilterSerializer(metadata).serialize([GeneratedRule("T", "t", ["Show", '\tClass "Rings"'], 1)])
    header = text[:text.index("# [[TOC]]")]
    assert all(line.startswith("#") or not line for line in header.splitlines()) and "\t" not in header


# -- the generation gate -----------------------------------------------------------------------------------------------------------------------
def _rule(name, *lines, **meta):
    return GeneratedRule(meta.pop("category", "T"), name, [lines[0], *(f"\t{line}" for line in lines[1:])], 1, **meta)


def test_gate_names_a_hide_that_takes_rare_and_unique():
    broad = _rule("broad", "Hide", 'Class "Charms"')
    assert [(f.kind, f.rule) for f in rule_ir.gate([broad])] == [("HIDE_TOO_BROAD", "broad")]
    for limit in ("Rarity Normal Magic Rare", "Rarity <= Rare"):
        assert rule_ir.gate([_rule("ok", "Hide", 'Class "Charms"', limit)]) == []
    # an earlier Show that takes every unique leaves the Hide nothing unique to hide
    assert rule_ir.gate([_rule("uniques", "Show", "Rarity Unique"), broad]) == []


def test_gate_names_a_show_behind_a_hide():
    hide = _rule("hide", "Hide", 'Class "Rings"', "Rarity Normal Magic")
    (finding,) = rule_ir.gate([hide, _rule("late", "Show", 'Class "Rings"', "Rarity Magic Rare")])
    assert (finding.kind, finding.rule, finding.related) == ("SHOW_PREEMPTED_BY_HIDE", "late", ("hide",))
    assert rule_ir.gate([hide, _rule("rare", "Show", 'Class "Rings"', "Rarity Rare")]) == []
    protective = _rule("protective", "Show", 'Class "Rings"', category="PROTECTIVE")
    assert [f.kind for f in rule_ir.gate([hide, protective])] == ["SHOW_PREEMPTED_BY_HIDE"]


def test_gate_accepts_only_the_declared_fallback_layers():
    unid = _rule("unid", "Hide", "Rarity Rare", "UnidentifiedItemTier >= 3", row="eq_rare_unid_t3_4")
    traps = _rule("traps", "Show", 'Class "Traps"', row="known_generic_fallback")
    safety = _rule("safety", "Show", row="unknown_new_items", state="SAFETY")
    assert rule_ir.gate([unid, traps, safety]) == []
    other = _rule("other", "Hide", 'Class "Traps"', "Rarity Normal", row="eq_normal_low")
    assert [(f.rule, f.related) for f in rule_ir.gate([unid, other, traps, safety])] == [("traps", ("other",))]


def test_gate_blocks_generation(monkeypatch):
    from exilelens.filters.rules import RuleGenerator
    original = RuleGenerator.generate_all
    monkeypatch.setattr(RuleGenerator, "generate_all",
                        lambda self: [_rule("bad", "Hide", 'Class "Rings"'), *original(self)])
    result = generate(GENERAL, "Strict")
    assert not result.valid and any("HIDE_TOO_BROAD" in error and "bad" in error for error in result.errors)


def test_gate_yields_between_batches(general):
    """It runs on the dashboard's generation thread, which shares the GIL with the window."""
    calls = []
    assert rule_ir.gate(general["Strict"].rules, cooperate=lambda: calls.append(1)) == []
    assert len(calls) > 5


@pytest.mark.parametrize("name", ["", "spark_fixture", "core04_bow_quiver", "core04_melee_weapon"])
def test_gate_passes_every_level_and_agrees_with_the_full_analysis(name):
    from exilelens.filters import benchmark08b as bm
    needs = bm.load_snapshots(NEEDS).get(name) if name else GENERAL
    if needs is None:
        pytest.fail(f"fixture {name} is missing")
    for level in LEVELS:
        result = generate(needs, level)
        assert result.valid, result.errors
        report = rule_ir.analyse(result.rules)
        left = {(f.kind, f.rule) for f in report.findings if f.kind in ("HIDE_TOO_BROAD", "SHOW_PREEMPTED_BY_HIDE")}
        # what the analysis still names is exactly what the gate declares acceptable: currency / gems (no rarity) and the fallback layers
        allowed = ("Scroll of Wisdom", "Minor currency", "Utility currency", "UncutGems", "Known_Generic_", "Unknown / unclassified")
        assert all(rule.startswith(allowed) for _kind, rule in left), (level, left)


# -- FL-07: hand edits survive an install ------------------------------------------------------------------------------------------------------
def _backups(folder: Path) -> list[Path]:
    return sorted(folder.glob("*.bak"))


def test_generated_file_carries_its_content_hash(general, tmp_path):
    text = general["Strict"].text
    assert install_module.unchanged_since_written(text.encode("utf-8"))
    assert install_module.unchanged_since_written(b"\xef\xbb\xbf" + text.replace("\n", "\r\n").encode("utf-8"))   # an editor's BOM / CRLF
    assert not install_module.unchanged_since_written((text + "\nShow\n").encode("utf-8"))
    assert not install_module.unchanged_since_written(text.replace("# Profile: Strict", "# Profile: Strict \n", 1).encode("utf-8"))
    assert filter_body_sha256(text) == filter_body_sha256(generate(replace(GENERAL, label="Other"), "Strict").text)


def test_reinstall_over_an_untouched_file_makes_no_backup(general, tmp_path):
    assert install_test_filter(general["Strict"].text, tmp_path, "Strict", "Void Gold").backup is None
    second = install_test_filter(generate(GENERAL, "Strict", "Emberforge").text, tmp_path, "Strict", "Emberforge")
    assert second.success and second.backup is None and not _backups(tmp_path)


@pytest.mark.parametrize("where", ["body", "header"])
def test_hand_edited_file_is_kept_as_bak(general, tmp_path, where):
    text = general["Strict"].text
    install_test_filter(text, tmp_path, "Strict", "Void Gold")
    path = get_filter_path(tmp_path, "Strict")
    edited = (text + "\nShow\n\tClass \"Rings\"\n" if where == "body"
              else text.replace("# [[TOC]]", 'Show\n\tClass "Rings"\n# [[TOC]]', 1)).encode("utf-8")
    path.write_bytes(edited)
    result = install_test_filter(text, tmp_path, "Strict", "Void Gold")
    assert result.success and path.read_bytes() == text.encode("utf-8")
    assert result.backup == path.with_name("ExileLens_Strict.filter.bak") and result.backup.read_bytes() == edited
    # a second, different edit never replaces the first backup; the same bytes are not stored twice
    path.write_bytes(edited + b"# again\n")
    second = install_test_filter(text, tmp_path, "Strict", "Void Gold")
    assert second.backup.read_bytes() == edited + b"# again\n" and result.backup.read_bytes() == edited
    path.write_bytes(edited)
    assert install_test_filter(text, tmp_path, "Strict", "Void Gold").backup == result.backup
    assert len(_backups(tmp_path)) == 2 and len(list(tmp_path.glob("*.filter"))) == 1


def test_file_of_an_older_version_without_a_hash_is_backed_up(general, tmp_path):
    text = general["Strict"].text
    old = "\n".join(line for line in text.split("\n") if "SHA-256" not in line).encode("utf-8")
    path = get_filter_path(tmp_path, "Strict")
    path.write_bytes(old)
    result = install_test_filter(text, tmp_path, "Strict", "Void Gold")
    assert result.success and result.backup.read_bytes() == old


def test_no_backup_means_no_overwrite(general, tmp_path, monkeypatch):
    path = get_filter_path(tmp_path, "Strict")
    install_test_filter(general["Strict"].text, tmp_path, "Strict", "Void Gold")
    edited = path.read_bytes() + b"# mine\n"
    path.write_bytes(edited)

    def fail(*_args):
        raise OSError("disk full")

    monkeypatch.setattr(install_module, "_keep_backup", fail)
    result = install_test_filter(general["Strict"].text, tmp_path, "Strict", "Void Gold")
    assert not result.success and "disk full" in result.error_message and path.read_bytes() == edited


def test_ownership_has_one_definition(general, tmp_path):
    """The header somewhere below the first lines is a filter that merely quotes ExileLens, at every entry point."""
    path = get_filter_path(tmp_path, "Strict")
    foreign = "# my filter\n#\n#\n#\n# ExileLens Build-Aware Loot Filter\nShow\n"
    path.write_text(foreign, encoding="utf-8")
    result = install_test_filter(general["Strict"].text, tmp_path, "Strict", "Void Gold")
    assert not result.success and "not owned by ExileLens" in result.error_message
    assert path.read_text(encoding="utf-8") == foreign and not _backups(tmp_path)


# -- FL-09: a damaged registry is a message, not an import error --------------------------------------------------------------------------------
_BROKEN_REGISTRY = """
import sys
from pathlib import Path
from exilelens.filters import native_bases as nb
nb.REGISTRY_FILE = Path(sys.argv[1])
import exilelens.filters.rules, exilelens.filters.rule_ir, exilelens.filters.scene_pool, exilelens.ui.filters_page
from exilelens.filters.build_needs import BuildNeedsSnapshot
from exilelens.filters.intel_generate import generate
try:
    generate(BuildNeedsSnapshot.unavailable("General filter", "no build connected"), "Strict")
except nb.RegistryUnavailable as exc:
    print("BLOCKED", exc)
"""


@pytest.mark.parametrize("content", [None, "{not json", "{}", '{"entries": {"A": {}}, "registry_version": "1", "pob_commit": "x"}'])
def test_modules_import_with_a_broken_registry_and_generation_says_why(tmp_path, content):
    registry = tmp_path / "registry.json"
    if content is not None:
        registry.write_text(content, encoding="utf-8")
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src"), "QT_QPA_PLATFORM": "offscreen", "PYTHONDONTWRITEBYTECODE": "1"}
    run = subprocess.run([sys.executable, "-c", _BROKEN_REGISTRY, str(registry)], capture_output=True, text=True, env=env, timeout=120)
    assert run.returncode == 0, run.stderr
    assert run.stdout.startswith("BLOCKED") and "item base list" in run.stdout


def test_filters_page_explains_a_broken_registry_and_recovers(monkeypatch, tmp_path):
    from PySide6.QtCore import QObject, Signal
    from PySide6.QtWidgets import QApplication

    import exilelens.ui.filters_page as module

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])

    class Controller(QObject):
        build_changed = Signal()
        engine_ready = Signal()
        engine_failed = Signal(str)
        build_info = SimpleNamespace(is_ready=False, path="", name="")

    def broken(*_args, **_kwargs):
        raise nb.RegistryUnavailable("poe2_native_ground_bases.json is damaged")

    monkeypatch.setattr(module, "find_poe2_filter_directory", lambda: None)
    original = module.generate_filter
    monkeypatch.setattr(module, "generate_filter", broken)
    page = module.FiltersPage(Controller(), SimpleNamespace())
    text = page._preview_status.text()
    assert "Reinstall ExileLens" in text and "poe2_native_ground_bases.json" in text
    assert not page._filter_text and not page._install.isEnabled()
    monkeypatch.setattr(module, "generate_filter", original)
    page.on_page_shown()
    assert page._filter_text and "Reinstall" not in page._preview_status.text()
    page.close()
    app.processEvents()


# -- data drift: the installed game's version -------------------------------------------------------------------------------------------------
def test_check_reads_the_client_version_from_the_install_folder(monkeypatch, tmp_path):
    seen = []
    monkeypatch.setattr(drift, "detect_client_version", lambda explicit="", install_dir=None: seen.append(install_dir) or "9.9.9")
    status = drift.check(install_dir=tmp_path)
    assert seen == [tmp_path] and status.state == drift.DataState.UNVERIFIED_NEWER_GAME and status.client_version == "9.9.9"


def test_default_data_status_passes_the_detected_install_folder(monkeypatch, tmp_path):
    from exilelens.filters import intel_generate
    from exilelens.platform.windows import poe2_paths

    seen = []
    monkeypatch.setattr(poe2_paths, "find_poe2_install_directory", lambda: tmp_path)
    monkeypatch.setattr(intel_generate, "check_data", lambda **kwargs: seen.append(kwargs) or drift.DataStatus(drift.DataState.CURRENT, ()))
    intel_generate._default_data_status.__wrapped__()
    assert seen == [{"install_dir": tmp_path}]


def test_client_without_a_version_resource_is_not_detected(monkeypatch, tmp_path):
    monkeypatch.delenv("EXILELENS_POE2_VERSION", raising=False)
    (tmp_path / "PathOfExile_x64Steam.exe").write_bytes(b"MZ")
    assert drift.detect_client_version(install_dir=tmp_path) == ""


@pytest.mark.skipif(sys.platform != "win32", reason="reads a Windows version resource")
def test_version_resource_of_the_client_is_read(monkeypatch, tmp_path):
    import shutil
    monkeypatch.delenv("EXILELENS_POE2_VERSION", raising=False)
    shutil.copy(Path(os.environ["SystemRoot"]) / "System32" / "cmd.exe", tmp_path / "PathOfExile_x64Steam.exe")
    assert drift.detect_client_version(install_dir=tmp_path).split(".")[0] == "10"


def test_install_folder_comes_from_the_registry_and_must_hold_the_client(monkeypatch, tmp_path):
    from exilelens.platform.windows import poe2_paths

    empty, game = tmp_path / "empty", tmp_path / "game"
    empty.mkdir(), game.mkdir()
    (game / "PathOfExileSteam.exe").write_bytes(b"MZ")
    monkeypatch.setattr(poe2_paths, "_registered_install_locations", lambda: iter((str(empty), str(tmp_path / "gone"), str(game))))
    assert poe2_paths.find_poe2_install_directory() == game
    monkeypatch.setattr(poe2_paths, "_registered_install_locations", lambda: iter(()))
    assert poe2_paths.find_poe2_install_directory() is None
