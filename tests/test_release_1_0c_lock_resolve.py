"""1.0-C: `scripts/lock_release_deps.py --resolve` and the Dependabot lock workflow. Pure parts only: fake pip reports and an injected
pip runner, never pip or the network."""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.itemcheck

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "lock_release_deps.py"


def _load():
    spec = importlib.util.spec_from_file_location("lock_release_deps_under_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


lock = _load()

PY = "3.12.10"
DIRECT = {"pyinstaller": "6.22.2", "pillow": "13.0.0"}
CURRENT = {"altgraph": "0.17.5", "pefile": "2024.8.26", "pillow": "12.3.0", "pyinstaller": "6.22.2", "setuptools": "84.0.0"}


def _report(packages: dict[str, str], *, python: str = PY, platform: str = "win32", machine: str = "AMD64") -> dict:
    return {
        "version": "1",
        "pip_version": "25.0.1",
        "install": [{"metadata": {"name": n, "version": v}, "requested": n.lower() in DIRECT} for n, v in packages.items()],
        "environment": {"python_full_version": python, "sys_platform": platform, "platform_machine": machine},
    }


# --- report parsing ------------------------------------------------------------------------------------------------------


def test_parse_pip_report_canonicalises_names():
    closure = lock.parse_pip_report(_report({"PySide6_Addons": "6.11.2", "pywin32-ctypes": "0.2.3", "zope.interface": "7.0"}))
    assert closure == {"pyside6-addons": "6.11.2", "pywin32-ctypes": "0.2.3", "zope-interface": "7.0"}


@pytest.mark.parametrize("report", [
    {"version": "2", "install": [{"metadata": {"name": "a", "version": "1"}}]},
    {"version": "1", "install": []},
    {"version": "1"},
    {"version": "1", "install": [{"metadata": {"name": "a"}}]},
    {"version": "1", "install": [{"metadata": {"name": "a", "version": "1 ; junk"}}]},
    {"version": "1", "install": [{"metadata": {"name": "A_b", "version": "1"}}, {"metadata": {"name": "a-b", "version": "2"}}]},
])
def test_parse_pip_report_fails_closed(report):
    with pytest.raises(SystemExit):
        lock.parse_pip_report(report)


def test_report_environment_must_be_the_pinned_windows_x64_python():
    lock.check_report_environment(_report({"a": "1"}), PY)
    for bad in (_report({"a": "1"}, python="3.12.9"), _report({"a": "1"}, platform="linux"), _report({"a": "1"}, machine="ARM64"), {}):
        with pytest.raises(SystemExit):
            lock.check_report_environment(bad, PY)


# --- constraint selection and resolution ---------------------------------------------------------------------------------


def test_constraints_hold_only_transitive_versions():
    constraints = lock.transitive_constraints(CURRENT, {"PyInstaller": "6.22.2", "Pillow": "13.0.0"})
    assert constraints == {"altgraph": "0.17.5", "pefile": "2024.8.26", "setuptools": "84.0.0"}
    assert lock.render_constraints(constraints) == "altgraph==0.17.5\npefile==2024.8.26\nsetuptools==84.0.0\n"


def test_resolution_keeps_transitive_pins_when_they_still_resolve():
    calls = []

    def runner(requirements, constraints):
        calls.append(constraints)
        return _report({"pyinstaller": "6.22.2", "Pillow": "13.0.0", "altgraph": "0.17.5", "pefile": "2024.8.26", "setuptools": "84.0.0"})

    closure, mode = lock.resolve_closure(DIRECT, CURRENT, runner, Path("req.txt"))
    assert mode == "constrained"
    assert calls == ["altgraph==0.17.5\npefile==2024.8.26\nsetuptools==84.0.0\n"]
    assert closure["pillow"] == "13.0.0" and closure["setuptools"] == "84.0.0"


def test_resolution_falls_back_to_unconstrained_when_the_old_pins_conflict():
    calls = []

    def runner(requirements, constraints):
        calls.append(constraints)
        if constraints is not None:
            return None  # e.g. the new pillow needs a newer setuptools
        return _report({"pyinstaller": "6.22.2", "pillow": "13.0.0", "altgraph": "0.17.5", "pefile": "2024.8.26", "setuptools": "85.0.0"})

    closure, mode = lock.resolve_closure(DIRECT, CURRENT, runner, Path("req.txt"))
    assert mode == "unconstrained" and len(calls) == 2 and calls[1] is None
    assert closure["setuptools"] == "85.0.0"


def test_resolution_fails_when_pip_cannot_resolve_at_all():
    with pytest.raises(SystemExit):
        lock.resolve_closure(DIRECT, CURRENT, lambda requirements, constraints: None, Path("req.txt"))


def test_resolution_rejects_a_report_that_ignores_a_direct_pin():
    report = _report({"pyinstaller": "6.22.2", "pillow": "12.3.0"})
    with pytest.raises(SystemExit):
        lock.resolve_closure(DIRECT, CURRENT, lambda requirements, constraints: report, Path("req.txt"))


def test_diff_resolved_lists_added_removed_and_changed():
    assert lock.diff_resolved({"a": "1", "b": "1", "c": "1"}, {"a": "1", "b": "2", "d": "1"}) == ["~ b: 1 -> 2", "- c==1", "+ d==1"]


# --- RESOLVED rewriting --------------------------------------------------------------------------------------------------


def _script_source() -> str:
    return SCRIPT.read_bytes().decode("utf-8")


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_rewriting_with_the_current_resolved_is_a_no_op(newline):
    source = _script_source().replace("\r\n", "\n").replace("\n", newline)
    assert lock.replace_resolved_block(source, dict(lock.RESOLVED)) == source


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_rewriting_changes_only_the_resolved_block_and_keeps_line_endings(newline):
    source = _script_source().replace("\r\n", "\n").replace("\n", newline)
    new = dict(lock.RESOLVED, pillow="99.0.0", newdep="1.0")
    del new["altgraph"]
    rewritten = lock.replace_resolved_block(source, new)
    if newline == "\r\n":
        assert "\n" not in rewritten.replace("\r\n", "")
    else:
        assert "\r" not in rewritten
    namespace: dict = {}
    block = re.search(r"(?ms)^RESOLVED: dict\[str, str\] = \{.*?^\}", rewritten.replace("\r\n", "\n")).group(0)
    exec(block, namespace)  # noqa: S102 - our own generated literal
    assert namespace["RESOLVED"] == new
    assert list(namespace["RESOLVED"]) == sorted(new)
    outside_old = lock._RESOLVED_BLOCK_RE.sub("", source.replace("\r\n", "\n"))
    outside_new = lock._RESOLVED_BLOCK_RE.sub("", rewritten.replace("\r\n", "\n"))
    assert outside_old == outside_new


def test_rewriting_refuses_an_ambiguous_or_missing_block():
    block = lock.render_resolved_block({"a": "1"})
    for source in ("x = 1\n", block + block):
        with pytest.raises(SystemExit):
            lock.replace_resolved_block(source, {"a": "2"})


def test_resolve_rewrites_a_copy_of_the_script(tmp_path, monkeypatch):
    copy = tmp_path / "lock_release_deps.py"
    copy.write_bytes(SCRIPT.read_bytes())
    monkeypatch.setattr(lock, "SCRIPT_FILE", copy)
    monkeypatch.setattr(lock, "assert_release_interpreter", lambda python_version: None)
    current = dict(lock.RESOLVED)
    direct = lock.parse_direct_pins(lock.DIRECT_REQUIREMENTS)
    bumped = dict(current, setuptools="99.0.0")

    closure = lock.resolve(PY, direct, current, runner=lambda requirements, constraints: _report(bumped))
    assert closure == bumped
    assert '"setuptools": "99.0.0",' in copy.read_text(encoding="utf-8")
    assert SCRIPT.read_bytes() != copy.read_bytes()


def test_resolve_rejects_a_report_for_another_environment(tmp_path, monkeypatch):
    copy = tmp_path / "lock_release_deps.py"
    copy.write_bytes(SCRIPT.read_bytes())
    monkeypatch.setattr(lock, "SCRIPT_FILE", copy)
    monkeypatch.setattr(lock, "assert_release_interpreter", lambda python_version: None)
    direct = lock.parse_direct_pins(lock.DIRECT_REQUIREMENTS)
    with pytest.raises(SystemExit):
        lock.resolve(PY, direct, dict(lock.RESOLVED), runner=lambda r, c: _report(dict(lock.RESOLVED), platform="linux"))
    assert copy.read_bytes() == SCRIPT.read_bytes()


def test_resolve_and_check_are_mutually_exclusive():
    assert lock.main(["--check", "--resolve"]) == 2
    assert lock.main(["--bogus"]) == 2


# --- the Dependabot workflow ---------------------------------------------------------------------------------------------


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8").replace("\r\n", "\n")


WORKFLOW = _read(".github/workflows/dependabot-release-lock.yml")


def test_dependabot_workflow_only_acts_on_dependabot_pip_prs_from_this_repo():
    assert re.search(r"(?m)^  pull_request:\n    branches: \[main\]\n    paths:\n      - packaging/requirements-release.txt\n", WORKFLOW)
    assert "pull_request_target" not in WORKFLOW
    for condition in ("github.event.pull_request.user.login == 'dependabot[bot]'", "github.actor == 'dependabot[bot]'",
                      "github.event.pull_request.head.repo.full_name == github.repository", "startsWith(github.head_ref, 'dependabot/pip/')"):
        assert condition in WORKFLOW


def test_dependabot_workflow_scopes_its_token_and_pins_actions():
    assert re.search(r"(?m)^permissions:\n  contents: read\n", WORKFLOW)
    job_permissions = re.search(r"(?m)^    permissions:\n((?:      .+\n)+)", WORKFLOW).group(1)
    assert sorted(re.findall(r"(?m)^      ([a-z-]+): (\w+)", job_permissions)) == [("contents", "write"), ("pull-requests", "write")]
    assert "persist-credentials: false" in WORKFLOW
    for uses in re.findall(r"uses: (\S+)", WORKFLOW):
        assert re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", uses), uses
    assert "python-version-file: .python-version" in WORKFLOW


def test_dependabot_workflow_resolves_checks_and_commits_without_force():
    assert "scripts/lock_release_deps.py --resolve" in WORKFLOW and "scripts/lock_release_deps.py --check" in WORKFLOW
    assert "[dependabot skip]" in WORKFLOW  # lets Dependabot keep rebasing over the lock commit
    assert "github-actions[bot]" in WORKFLOW
    assert "Co-Authored-By" not in WORKFLOW and "Generated with" not in WORKFLOW
    assert "--force" not in WORKFLOW and "push -f" not in WORKFLOW


def test_the_required_checks_can_run_on_the_pushed_lock_commit():
    # workflow_dispatch runs never count as PR checks, so the pushed commit gets its checks either from a push made with the
    # optional Dependabot secret or from the owner's "Ready for review" (a pull_request event) after the job drafts the PR.
    assert "secrets.RELEASE_LOCK_PUSH_TOKEN" in WORKFLOW
    assert "gh pr ready $env:PR_NUMBER --undo" in WORKFLOW
    assert "steps.push.outputs.via == 'github-token'" in WORKFLOW
    assert "gh workflow run" not in WORKFLOW
    for workflow in ("public-source-smoke.yml", "pr-validation.yml"):
        text = _read(f".github/workflows/{workflow}")
        assert "    types: [opened, synchronize, reopened, ready_for_review]\n" in text, workflow
        assert "workflow_dispatch" not in text, workflow
