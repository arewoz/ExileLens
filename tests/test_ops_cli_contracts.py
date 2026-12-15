"""Regression contracts for the developer ops CLI (`python -m exilelens.ops ...`).

Each command used by the PoE2 patch-day runbook must run or fail cleanly (exit code + message),
never crash with a traceback because of a missing data file or an argparse default.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest

from exilelens.ops import cli
from exilelens.ops.fixture_audit import audit_fixture_corpus
from exilelens.ops.patch_impact import CATEGORIES, REAL_POB_TEST_PREFIX, load_test_map
from exilelens.ops.pob_compat import RELEVANT_PATHS, filter_relevant_paths
from exilelens.ops.regression import load_registry
from exilelens.ops.smoke import SMOKE_TARGETS, missing_smoke_targets, run_pytest, run_smoke

pytestmark = pytest.mark.ops

ROOT = Path(__file__).resolve().parents[1]


def _run(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str, str]:
    code = cli.main(list(argv))
    captured = capsys.readouterr()
    return code, captured.out, captured.err


# --- game-update -------------------------------------------------------------------------------


def test_game_update_selects_tests_from_regression_registry(tmp_path: Path, capsys) -> None:
    notes = tmp_path / "notes.txt"
    notes.write_text(
        "- Skill gem damage increased\n- New unique ring added\n- Divine Orb exchange changed\n",
        encoding="utf-8",
    )
    code, out, err = _run(capsys, "--json", "game-update", "--notes", str(notes))
    assert code == 0, err
    payload = json.loads(out)
    registry_nodeids = {test.nodeid for entry in load_registry() for test in entry.tests}
    assert payload["selected_tests"], "a skills/items patch must select registry regression tests"
    assert set(payload["selected_tests"]) <= registry_nodeids
    assert not any(test.startswith(REAL_POB_TEST_PREFIX) for test in payload["selected_tests"])
    assert set(payload["real_pob_tests_not_run"]) <= registry_nodeids
    # currency_economy has no registry evidence: reported, not silently treated as covered.
    assert any("currency_economy" in note for note in payload["notes"])
    assert payload["compatibility_decision"] == "UNVERIFIED"


def test_game_update_test_map_uses_patch_categories() -> None:
    mapping = load_test_map(ROOT)
    assert mapping, "registry-derived test map must not be empty"
    assert set(mapping) <= set(CATEGORIES), "registry subsystems must use patch_impact CATEGORIES names"


def test_game_update_missing_notes_fails_cleanly(tmp_path: Path, capsys) -> None:
    code, _out, err = _run(capsys, "game-update", "--notes", str(tmp_path / "absent.txt"))
    assert code == 2
    assert "notes file not found" in err


# --- fixture-audit / market-health ---------------------------------------------------------------


def test_fixture_audit_without_manifest_fails_cleanly(tmp_path: Path) -> None:
    report = audit_fixture_corpus(root=tmp_path)
    assert report.ok is False
    assert report.error and "fixture_corpus.json" in report.error
    assert report.to_dict()["ok"] is False


def test_fixture_audit_reports_present_and_missing_paths(tmp_path: Path) -> None:
    (tmp_path / "ops").mkdir()
    (tmp_path / "fixtures").mkdir()
    (tmp_path / "fixtures" / "item.txt").write_text("x", encoding="utf-8")
    manifest = {"version": 1, "market": {"query_item": "fixtures/item.txt", "healthy_comparables": "fixtures/none.json"}}
    (tmp_path / "ops" / "fixture_corpus.json").write_text(json.dumps(manifest), encoding="utf-8")
    report = audit_fixture_corpus(root=tmp_path)
    assert report.error is None
    assert report.present == ["market.query_item=fixtures/item.txt"]
    assert report.missing == ["market.healthy_comparables=fixtures/none.json"]
    assert report.ok is False


def test_fixture_audit_cli_exits_cleanly(capsys) -> None:
    code, out, err = _run(capsys, "--json", "fixture-audit")
    payload = json.loads(out)
    if (ROOT / "ops" / "fixture_corpus.json").is_file():
        assert code == (0 if payload["ok"] else 2)
    else:
        assert code == 2
        assert payload["ok"] is False
        assert "fixture corpus manifest not found" in err


def test_market_health_without_manifest_or_inputs_fails_cleanly(capsys) -> None:
    if (ROOT / "ops" / "fixture_corpus.json").is_file():
        pytest.skip("checkout carries a fixture corpus manifest")
    code, _out, err = _run(capsys, "market-health")
    assert code == 2
    assert "--item and --listings" in err


# --- regression-audit ----------------------------------------------------------------------------


def test_regression_audit_accepts_repeated_subsystem(capsys) -> None:
    code, out, err = _run(
        capsys, "--json", "regression-audit", "--subsystem", "pob_import", "--subsystem", "skills_gems"
    )
    assert code == 0, err
    payload = json.loads(out)
    subsystems = {entry["subsystem"] for entry in payload["entries"]}
    assert subsystems == {"pob_import", "skills_gems"}
    assert payload["tests"]


def test_regression_audit_without_filters_lists_all(capsys) -> None:
    code, out, _err = _run(capsys, "--json", "regression-audit")
    assert code == 0
    assert len(json.loads(out)["entries"]) == len(load_registry())


# --- pob-compatibility ---------------------------------------------------------------------------


def test_pob_compat_reports_calc_module_changes() -> None:
    changed = [
        "src/Modules/CalcPerform.lua",
        "src/Modules/CalcOffence.lua",
        "src/Modules/CalcDefence.lua",
        "src/Modules/Calcs.lua",
        "src/Modules/CalcSetup.lua",
        "src/Classes/Item.lua",
        "src/Data/Uniques/ring.lua",
        "src/Classes/CalcsTab.lua",
        "src/Export/Scripts/foo.lua",
        "README.md",
    ]
    relevant = filter_relevant_paths(changed)
    assert relevant == changed[:7]


def test_pob_compat_has_no_stale_classes_calc_paths() -> None:
    assert not [path for path in RELEVANT_PATHS if path.startswith("src/Classes/Calc")]


# --- smoke ---------------------------------------------------------------------------------------


def _module_marks_smoke_without_qt(path: Path) -> tuple[bool, bool]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    smoke = any(
        isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == "pytestmark" for target in node.targets)
        and "smoke" in ast.unparse(node.value)
        for node in tree.body
    )
    imports_qt = any(
        (isinstance(node, ast.Import) and any(alias.name.startswith("PySide6") for alias in node.names))
        or (isinstance(node, ast.ImportFrom) and (node.module or "").startswith("PySide6"))
        for node in ast.walk(tree)
    )
    return smoke, imports_qt


def test_smoke_targets_exist_and_are_smoke_marked() -> None:
    assert SMOKE_TARGETS
    assert missing_smoke_targets(ROOT) == []
    for target in SMOKE_TARGETS:
        smoke, imports_qt = _module_marks_smoke_without_qt(ROOT / target)
        assert smoke, f"{target} has no module-level smoke mark"
        assert not imports_qt, f"{target} imports PySide6; smoke must stay headless"


def test_smoke_with_missing_targets_fails_without_running_pytest(tmp_path: Path) -> None:
    result = run_smoke(root=tmp_path)
    assert result["ok"] is False
    assert result["returncode"] is None
    assert result["missing_targets"] == list(SMOKE_TARGETS)


PASSES = "def test_passes():\n    pass\n"
SKIPS = "import pytest\n\ndef test_skips():\n    pytest.skip('nothing to run on')\n"


@pytest.mark.parametrize("body,ok,passed", [(SKIPS, False, 0), (PASSES, True, 1), (PASSES + SKIPS, True, 1)])
def test_a_run_counts_only_when_something_passed(tmp_path: Path, body: str, ok: bool, passed: int) -> None:
    (tmp_path / "test_sample.py").write_text(body, encoding="utf-8")
    result = run_pytest(["test_sample.py"], root=tmp_path)
    assert result["returncode"] == 0  # pytest itself accepts a run in which everything was skipped
    assert (result["ok"], result["passed"]) == (ok, passed)


def test_smoke_fails_when_every_smoke_test_was_skipped(tmp_path: Path) -> None:
    (tmp_path / "tests").mkdir()
    for target in SMOKE_TARGETS:
        (tmp_path / target).write_text(SKIPS.replace("def ", "@pytest.mark.smoke\ndef "), encoding="utf-8")
    result = run_smoke(root=tmp_path)
    assert result["returncode"] == 0 and result["ok"] is False
