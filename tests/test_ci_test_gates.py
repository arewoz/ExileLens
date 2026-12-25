"""CI gates: the real-PoB changed-path decision, the skip budget, and the workflows that use them."""

from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _script(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


gate = _script("ci_real_pob_gate")
budget = _script("ci_skip_budget")


# --- changed paths -> are the real-PoB suites needed? ----------------------------------------------------------------


@pytest.mark.parametrize(
    "changed,needed",
    [
        (["runtime/lua/bridge.lua"], True),
        (["src/exilelens/engine.py"], True),
        (["src/exilelens/worker.py"], True),
        (["src/exilelens/build_source.py"], True),
        (["src/exilelens/build_sources.py"], True),
        (["src/exilelens/items/deep/module.py"], True),
        (["src/exilelens/app/controller_worker.py"], True),
        (["docs/PARKED_FEATURES.md", "README.md"], False),
        (["src/exilelens/ui/overlay.py", "cloud/src/index.ts"], False),
        (["src/exilelens/app/sub/controller_x.py"], False),  # `*` stays inside one folder
        (["tests/integration_notes.md"], False),
        ([".github/workflows/real-pob.yml"], True),
        ([".github/workflows/pr-validation.yml"], False),
        (["docs/PARKED_FEATURES.md", "runtime/lua/bridge.lua"], True),
        ([], True),  # nothing found is not a reason to skip
    ],
)
def test_changed_paths_decide_whether_real_pob_is_needed(changed, needed) -> None:
    assert gate.needs_real_pob(changed) is needed


def test_every_listed_path_exists() -> None:
    tracked = [p.relative_to(ROOT).as_posix() for folder in ("runtime", "src", "tests", "fixtures", "scripts", ".github")
               for p in (ROOT / folder).rglob("*") if p.is_file()] + ["pyproject.toml", ".python-version"]
    for glob in gate.REAL_POB_PATHS:
        assert any(gate._pattern(glob).fullmatch(path) for path in tracked), f"{glob} matches no file"


def test_every_file_with_a_real_pob_test_triggers_the_suites() -> None:
    marked = re.compile(r"^(@|pytestmark = .*)pytest\.mark\.(integration|real_pob|build_corpus)\b", re.MULTILINE)
    files = [p.relative_to(ROOT).as_posix() for p in (ROOT / "tests").rglob("test_*.py") if marked.search(p.read_text(encoding="utf-8"))]
    assert len(files) > 30
    assert [path for path in files if not gate.matching_paths([path])] == []


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args], cwd=repo, check=True, capture_output=True)


def test_decide_reads_the_merge_commit_and_sees_both_sides_of_a_rename(tmp_path: Path, monkeypatch) -> None:
    _git(tmp_path, "init", "-q")
    lua = tmp_path / "runtime" / "lua"
    lua.mkdir(parents=True)
    (lua / "bridge.lua").write_text("return 1\n" * 20, encoding="utf-8")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-qm", "base")
    (tmp_path / "old").mkdir()
    (lua / "bridge.lua").rename(tmp_path / "old" / "bridge.lua")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-qm", "move")
    output = tmp_path / "output.txt"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    assert sorted(gate.changed_paths("HEAD^1", "HEAD")) == ["old/bridge.lua", "runtime/lua/bridge.lua"]
    assert gate.main(["decide", "--base", "HEAD^1"]) == 0
    assert output.read_text(encoding="utf-8") == "required=true\n"


def test_decide_runs_the_suites_when_git_cannot_answer(tmp_path: Path, monkeypatch) -> None:
    _git(tmp_path, "init", "-q")
    output = tmp_path / "output.txt"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    assert gate.main(["decide", "--base", "HEAD^1"]) == 0
    assert output.read_text(encoding="utf-8") == "required=true\n"


@pytest.mark.parametrize(
    "decide_result,required,suite_result,passes",
    [
        ("success", "false", "skipped", True),
        ("success", "true", "success", True),
        ("success", "true", "failure", False),
        ("success", "true", "cancelled", False),
        ("success", "true", "skipped", False),
        ("failure", "", "skipped", False),
        ("cancelled", "", "skipped", False),
        ("success", "", "skipped", False),
    ],
)
def test_the_gate_passes_only_when_not_needed_or_passed(decide_result, required, suite_result, passes, monkeypatch) -> None:
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    assert gate.gate_passes(decide_result, required, suite_result)[0] is passes
    args = ["verdict", "--decide-result", decide_result, "--required", required, "--suite-result", suite_result]
    assert gate.main(args) == (0 if passes else 1)


def test_the_real_pob_workflow_always_reports_its_gate() -> None:
    text = (ROOT / ".github/workflows/real-pob.yml").read_text(encoding="utf-8")
    trigger = text.split("\non:\n", 1)[1].split("\npermissions:", 1)[0]
    assert "\n    paths:" not in trigger and "paths-ignore:" not in trigger
    assert "types: [opened, synchronize, reopened, ready_for_review]" in trigger
    assert trigger.count("- cron:") == 2
    job = text.split("\n  gate:\n", 1)[1]
    assert "name: Real PoB gate\n" in job
    assert "needs: [changes, real-pob]" in job
    assert "if: ${{ always() && github.event_name == 'pull_request' }}" in job


def test_the_real_pob_workflow_fetches_the_pinned_commit() -> None:
    """PoB2 0.28.1 reached players from `master` without a release tag, so CI must not depend on one."""
    text = (ROOT / ".github/workflows/real-pob.yml").read_text(encoding="utf-8")
    assert "from exilelens import SUPPORTED_POB_HEAD; print(SUPPORTED_POB_HEAD)" in text
    assert "fetch --quiet --depth 1 --no-tags origin $env:POB_COMMIT" in text
    assert "$version -ne $env:POB_TESTED" in text and "refs/tags" not in text and "releases/latest" not in text


# --- skip budget ------------------------------------------------------------------------------------------------------


SUITE = """\
import pytest

def test_runs():
    pass

class TestGroup:
    @pytest.mark.parametrize("n", [1, 2])
    def test_skips(self, n):
        pytest.skip("why")

@pytest.mark.xfail
def test_known_bug():
    assert False
"""


@pytest.fixture(scope="module")
def report(tmp_path_factory) -> Path:
    """A real pytest report, so the test notices when pytest names skipped tests differently."""
    root = tmp_path_factory.mktemp("suite")
    (root / "tests").mkdir()
    (root / "tests" / "test_sample.py").write_text(SUITE, encoding="utf-8")
    (root / "tests" / "test_module.py").write_text("import pytest\npytest.skip('whole module', allow_module_level=True)\n", encoding="utf-8")
    (root / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--junitxml=report.xml", "tests"], cwd=root, check=True, capture_output=True)
    return root / "report.xml"


SAMPLE_SKIPS = ("tests/test_sample.py::TestGroup::test_skips[1]", "tests/test_sample.py::TestGroup::test_skips[2]", "tests/test_module.py")


def _allowlist(path: Path, *tests: str, reason: str = "because") -> Path:
    path.write_text(json.dumps({"suites": {"unit": [{"test": test, "reason": reason} for test in tests]}}), encoding="utf-8")
    return path


def _check(report: Path, allowlist: Path) -> int:
    return budget.main(["--suite", "unit", "--junit", str(report), "--allowlist", str(allowlist)])


def test_budget_passes_when_every_skip_is_allowed(report, tmp_path, capsys) -> None:
    assert _check(report, _allowlist(tmp_path / "allow.json", *SAMPLE_SKIPS)) == 0
    assert "5 tests, 3 skipped, 0 of them" in capsys.readouterr().out


@pytest.mark.parametrize("missing", SAMPLE_SKIPS)
def test_budget_fails_on_a_skip_nobody_allowed(report, tmp_path, missing, capsys) -> None:
    allowed = [test for test in SAMPLE_SKIPS if test != missing]
    assert _check(report, _allowlist(tmp_path / "allow.json", *allowed)) == 1
    assert f"unexpected skip: {budget.report_id(missing)}" in capsys.readouterr().out


def test_budget_reports_an_allowed_test_that_no_longer_skips(report, tmp_path, capsys) -> None:
    assert _check(report, _allowlist(tmp_path / "allow.json", *SAMPLE_SKIPS, "tests/test_sample.py::test_runs")) == 0
    assert "allowed but not skipped" in capsys.readouterr().out


def test_budget_fails_without_evidence(report, tmp_path) -> None:
    allowlist = _allowlist(tmp_path / "allow.json", *SAMPLE_SKIPS)
    empty = tmp_path / "empty.xml"
    empty.write_text("<testsuites><testsuite tests='0'/></testsuites>", encoding="utf-8")
    assert _check(tmp_path / "missing.xml", allowlist) == 1
    assert _check(empty, allowlist) == 1
    assert _check(report, tmp_path / "missing.json") == 1
    assert _check(report, _allowlist(tmp_path / "no-reason.json", *SAMPLE_SKIPS, reason=" ")) == 1
    assert budget.main(["--suite", "other", "--junit", str(report), "--allowlist", str(allowlist)]) == 1


def test_the_checked_in_allowlist_names_existing_tests() -> None:
    for suite in ("unit", "real-pob"):
        for nodeid in budget.read_allowlist(budget.ALLOWLIST, suite).values():
            path, name = nodeid.split("::", 1)
            assert f"def {name.split('[')[0]}(" in (ROOT / path).read_text(encoding="utf-8"), nodeid


def test_ci_runs_the_skip_budget_and_has_a_lua_interpreter() -> None:
    unit_job = (ROOT / ".github/workflows/pr-validation.yml").read_text(encoding="utf-8").split("\n  unit-tests:\n", 1)[1]
    assert unit_job.index("Put LuaJIT on PATH") < unit_job.index("Run every test that needs no PoB")
    assert "pytest tests public_tests " in unit_job and "-rs" in unit_job
    assert "ci_skip_budget.py --suite unit" in unit_job
    assert "ci_skip_budget.py --suite real-pob" in (ROOT / ".github/workflows/real-pob.yml").read_text(encoding="utf-8")


def test_slow_tests_stay_out_of_pull_requests_and_pushes_but_run_at_night() -> None:
    text = (ROOT / ".github/workflows/pr-validation.yml").read_text(encoding="utf-8")
    assert "\n  schedule:\n" in text.split("\npermissions:", 1)[0]
    command = next(line for line in text.splitlines() if "pytest tests public_tests " in line)
    assert "-n auto" in command
    assert "(github.event_name == 'pull_request' || github.event_name == 'push') && ' and not slow' || ''" in command
