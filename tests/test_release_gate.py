"""Focused release-gate, registry-integrity, and workflow-enforcement contracts."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from exilelens.ops import release_regressions
from exilelens.ops.models import GateVerdict
from exilelens.ops.regression import REQUIRED_P0_IDS, load_registry
from exilelens.ops.release_gate import REQUIRED_PACKAGING, evaluate_release_gate


ROOT = Path(__file__).resolve().parents[1]
EVIDENCE_PATH = "tests/test_pob_import_load_reliability.py"
EVIDENCE_NODEID = f"{EVIDENCE_PATH}::test_ensure_source_ready_skips_reload_until_save"


def _entry(entry_id: str, *, severity: str = "P0", status: str = "covered", tests=None, gap: str = "") -> dict:
    payload = {
        "id": entry_id,
        "title": entry_id,
        "subsystem": "pob_import",
        "trigger": "test trigger",
        "tests": [{"path": EVIDENCE_PATH, "nodeid": EVIDENCE_NODEID}] if tests is None else tests,
        "status": status,
        "severity": severity,
    }
    if status != "covered":
        payload["coverage_gap"] = gap or "explicit test gap"
    return payload


def _valid_registry() -> dict:
    return {"version": 2, "entries": [_entry(entry_id) for entry_id in sorted(REQUIRED_P0_IDS)]}


def _write_registry(root: Path, payload: dict) -> None:
    target = root / "ops" / "regression_registry.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(payload), encoding="utf-8")


def _valid_root(tmp_path: Path) -> Path:
    for relative in (*REQUIRED_PACKAGING, "pyproject.toml"):
        source = ROOT / relative
        target = tmp_path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
    ops = tmp_path / "ops"
    ops.mkdir(parents=True, exist_ok=True)
    shutil.copy2(ROOT / "ops" / "compatibility.json", ops / "compatibility.json")
    target_test = tmp_path / EVIDENCE_PATH
    target_test.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(ROOT / EVIDENCE_PATH, target_test)
    _write_registry(tmp_path, _valid_registry())
    return tmp_path


def _git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "core.autocrlf=false", *args],
        check=True, capture_output=True,
    )


def _committed(root: Path) -> Path:
    _git(root, "init", "-q")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "release inputs")
    return root


def _result(report, name: str):
    return next(
        item for item in (*report.blockers, *report.warnings, *report.passed, *report.not_run) if item.name == name
    )


def test_missing_compatibility_manifest_is_structured_blocker(tmp_path: Path) -> None:
    root = _valid_root(tmp_path)
    (root / "ops" / "compatibility.json").unlink()

    report = evaluate_release_gate(root=root)

    assert report.verdict is GateVerdict.BLOCKED
    assert _result(report, "compatibility_manifest").status is GateVerdict.BLOCKED


def test_empty_registry_is_structured_blocker(tmp_path: Path) -> None:
    root = _valid_root(tmp_path)
    _write_registry(root, {})

    report = evaluate_release_gate(root=root)

    assert report.verdict is GateVerdict.BLOCKED
    assert "version must be 2" in _result(report, "known_p0").detail


def test_missing_required_p0_entries_are_structured_blockers(tmp_path: Path) -> None:
    root = _valid_root(tmp_path)
    _write_registry(root, {"version": 2, "entries": [_entry("stale-pob-build")]})

    report = evaluate_release_gate(root=root)

    assert report.verdict is GateVerdict.BLOCKED
    assert "missing required P0 entries" in _result(report, "known_p0").detail


@pytest.mark.parametrize(
    ("test_ref", "expected"),
    [
        ({"path": "tests/does_not_exist.py", "nodeid": "tests/does_not_exist.py::test_missing"}, "missing test file"),
        ({"path": EVIDENCE_PATH, "nodeid": f"{EVIDENCE_PATH}::not_a_test"}, "nodeid must exactly identify"),
        ({"path": EVIDENCE_PATH, "nodeid": f"{EVIDENCE_PATH}::test_not_present"}, "missing test identity"),
    ],
)
def test_invalid_test_references_are_structured_blockers(tmp_path: Path, test_ref: dict, expected: str) -> None:
    root = _valid_root(tmp_path)
    payload = _valid_registry()
    payload["entries"][0]["tests"] = [test_ref]
    _write_registry(root, payload)

    report = evaluate_release_gate(root=root)

    assert report.verdict is GateVerdict.BLOCKED
    assert expected in _result(report, "known_p0").detail


def test_p0_falsely_marked_covered_without_evidence_is_blocked(tmp_path: Path) -> None:
    root = _valid_root(tmp_path)
    payload = _valid_registry()
    payload["entries"][0]["tests"] = []
    _write_registry(root, payload)

    report = evaluate_release_gate(root=root)

    assert report.verdict is GateVerdict.BLOCKED
    assert "marked covered but has no verified test evidence" in _result(report, "known_p0").detail


def test_valid_registry_with_real_references_passes_prebuild_and_requires_artifact_postbuild(tmp_path: Path) -> None:
    root = _committed(_valid_root(tmp_path))

    prebuild = evaluate_release_gate(root=root)
    postbuild = evaluate_release_gate(root=root, require_artifact=True)

    assert prebuild.verdict is GateVerdict.PASS
    assert _result(prebuild, "known_p0").status is GateVerdict.PASS
    assert "execution is required separately" in _result(prebuild, "known_p0").detail
    assert postbuild.verdict is GateVerdict.BLOCKED
    assert _result(postbuild, "release_artifact").status is GateVerdict.BLOCKED


def test_postbuild_gate_blocks_missing_updater_and_stamp(tmp_path: Path) -> None:
    root = _valid_root(tmp_path)
    dist = root / "dist" / "ExileLens"
    dist.mkdir(parents=True)
    (dist / "ExileLens.exe").write_bytes(b"exe")
    report = evaluate_release_gate(root=root, require_artifact=True)
    assert report.verdict is GateVerdict.BLOCKED
    assert _result(report, "release_updater").status is GateVerdict.BLOCKED


def test_postbuild_gate_blocks_stale_build_stamp_commit(tmp_path: Path) -> None:
    root = _valid_root(tmp_path)
    dist = root / "dist" / "ExileLens"
    internal = dist / "_internal"
    internal.mkdir(parents=True)
    (dist / "ExileLens.exe").write_bytes(b"exe")
    (internal / "ExileLensUpdater.exe").write_bytes(b"upd")
    from exilelens._version import __version__

    stale_commit = "0" * 40
    (dist / "build_stamp.json").write_text(
        f'{{"schema_version":1,"product":"ExileLens","version":"{__version__}","git_commit":"{stale_commit}"}}',
        encoding="utf-8",
    )
    report = evaluate_release_gate(root=root, require_artifact=True)
    assert report.verdict is GateVerdict.BLOCKED
    assert _result(report, "artifact_provenance").status is GateVerdict.BLOCKED


def test_committed_registry_has_complete_executable_mandatory_p0_evidence() -> None:
    entries = load_registry(ROOT / "ops" / "regression_registry.json", root=ROOT)
    mandatory = {entry.id: entry for entry in entries if entry.id in REQUIRED_P0_IDS}

    assert set(mandatory) == REQUIRED_P0_IDS
    assert all(entry.severity == "P0" for entry in mandatory.values())
    covered = [entry for entry in mandatory.values() if entry.status == "covered"]
    assert all(entry.tests for entry in covered)
    # `load_registry` has already parsed each file and AST-verified each exact
    # node ID. Keep this assertion explicit so the committed manifest cannot
    # regress to path-only or declaration-only P0 evidence.
    assert all(test.nodeid.startswith(f"{test.path}::test_") for entry in covered for test in entry.tests)


def test_mandatory_runner_executes_declared_p0_tests_and_reports_failures(tmp_path: Path, monkeypatch) -> None:
    root = _valid_root(tmp_path)
    calls: list[list[str]] = []

    def succeeded(targets, *, root, extra=None):
        calls.append(targets)
        return {"ok": True, "passed": 1, "skipped": 0, "xfailed": 0, "returncode": 0, "stdout": "1 passed", "stderr": ""}

    monkeypatch.setattr(release_regressions, "run_pytest", succeeded)
    passed = release_regressions.run_mandatory_release_regressions(root=root)
    assert passed["status"] == "PASS"
    assert calls == [passed["tests"]]
    assert calls[0] == [EVIDENCE_NODEID]

    monkeypatch.setattr(
        release_regressions,
        "run_pytest",
        lambda targets, *, root, extra=None: {
            "ok": False, "passed": 0, "skipped": 0, "xfailed": 0, "returncode": 1, "stdout": "failed", "stderr": "",
        },
    )
    failed = release_regressions.run_mandatory_release_regressions(root=root)
    assert failed["status"] == "BLOCKED"
    assert failed["test_run"]["returncode"] == 1


@pytest.mark.parametrize(
    "body, word",
    [
        ("import pytest\n@pytest.mark.skip(reason='no desktop')\ndef test_b(): pass\n", "skipped"),
        ("import pytest\ndef test_b(): pytest.skip('no desktop')\n", "skipped"),
        ("import pytest\n@pytest.mark.xfail(reason='known')\ndef test_b(): assert False\n", "failed as expected"),
    ],
)
def test_a_p0_regression_that_did_not_run_is_not_a_pass(tmp_path: Path, body: str, word: str) -> None:
    root = _valid_root(tmp_path)
    (root / "tests" / "test_a.py").write_text("def test_a(): pass\n", encoding="utf-8")
    (root / "tests" / "test_b.py").write_text(body, encoding="utf-8")
    payload = _valid_registry()
    for entry in payload["entries"]:
        entry["tests"] = [{"path": f"tests/test_{n}.py", "nodeid": f"tests/test_{n}.py::test_{n}"} for n in "ab"]
    _write_registry(root, payload)

    result = release_regressions.run_mandatory_release_regressions(root=root)

    assert result["test_run"]["returncode"] == 0 and result["test_run"]["passed"] == 1  # pytest itself is satisfied
    assert result["status"] == "BLOCKED"
    assert word in result["detail"] and "1 of 2" in result["detail"]
    assert "test_b.py" in result["test_run"]["stdout"]  # which one, for the log


ARTIFACT_CHECKS = {
    "artifact_provenance", "artifact_executables", "artifact_leak_scan", "artifact_qt_and_dependencies",
    "packaged_update_trust", "packaged_whats_new",
}


def test_artifact_checks_without_an_artifact_say_not_run(tmp_path: Path) -> None:
    report = evaluate_release_gate(root=_committed(_valid_root(tmp_path)))

    assert {item.name for item in report.not_run} == ARTIFACT_CHECKS
    assert not ARTIFACT_CHECKS & {item.name for item in report.passed}
    assert all(item.status is GateVerdict.NOT_RUN for item in report.not_run)
    assert report.verdict is GateVerdict.PASS  # they are not expected before the build
    text = report.format_text()
    assert "NOT RUN" in text and all(name in text for name in ARTIFACT_CHECKS)
    assert {row["name"] for row in report.to_dict()["not_run"]} == ARTIFACT_CHECKS
    assert "packaged" not in _result(report, "distribution_files").detail


def test_every_artifact_check_runs_when_the_artifact_is_required(tmp_path: Path) -> None:
    report = evaluate_release_gate(root=_committed(_valid_root(tmp_path)), require_artifact=True)
    assert report.not_run == []
    assert ARTIFACT_CHECKS <= {item.name for item in report.blockers}


@pytest.mark.parametrize("allow_dirty", [False, True])
def test_a_failing_git_command_blocks_instead_of_looking_clean(tmp_path: Path, allow_dirty: bool) -> None:
    root = _valid_root(tmp_path)  # not a repository; "dubious ownership" fails the same way
    (root / ".git").write_text("gitdir: ./nowhere\n", encoding="utf-8")
    report = evaluate_release_gate(root=root, allow_dirty=allow_dirty)
    for name in ("git_tree", "release_tag"):
        result = _result(report, name)
        assert result.status is GateVerdict.BLOCKED and "git" in result.detail
    assert report.verdict is GateVerdict.BLOCKED


def test_a_missing_git_program_is_a_blocker_not_a_crash(tmp_path: Path, monkeypatch) -> None:
    from exilelens.ops import release_gate

    def missing(*_args, **_kwargs):
        raise FileNotFoundError("git")

    root = _valid_root(tmp_path)
    monkeypatch.setattr(release_gate.subprocess, "run", missing)
    assert _result(evaluate_release_gate(root=root), "git_tree").status is GateVerdict.BLOCKED


def test_an_artifact_is_not_matched_against_an_unknown_commit(tmp_path: Path) -> None:
    root = _valid_root(tmp_path)
    (root / ".git").write_text("gitdir: ./nowhere\n", encoding="utf-8")
    dist = root / "dist" / "ExileLens"
    dist.mkdir(parents=True)
    (dist / "build_stamp.json").write_text('{"git_commit": ""}', encoding="utf-8")
    (dist / "binary_manifest.json").write_text('{"schema_version": 2, "git_commit": ""}', encoding="utf-8")
    report = evaluate_release_gate(root=root, require_artifact=True)
    assert "git" in _result(report, "artifact_provenance").detail
    assert "git_commit" in _result(report, "artifact_executables").detail


def test_release_tag_check_reads_every_tag_of_the_commit(tmp_path: Path) -> None:
    from exilelens._version import __version__
    from exilelens.ops.release_gate import _release_tag_coherent

    root = _committed(_valid_root(tmp_path))
    assert _release_tag_coherent(root).status is GateVerdict.PASS
    _git(root, "tag", "v9.9.9")
    assert _release_tag_coherent(root).status is GateVerdict.BLOCKED
    _git(root, "tag", "-d", "v9.9.9")
    _git(root, "tag", f"v{__version__}")
    assert _release_tag_coherent(root).status is GateVerdict.PASS


def test_mandatory_runner_blocks_declared_p0_coverage_gaps(tmp_path: Path) -> None:
    root = _valid_root(tmp_path)
    payload = _valid_registry()
    payload["entries"][0]["status"] = "uncovered"
    payload["entries"][0]["coverage_gap"] = "missing real regression"
    _write_registry(root, payload)

    result = release_regressions.run_mandatory_release_regressions(root=root)

    assert result["status"] == "BLOCKED"
    assert "not covered" in result["detail"]
    assert result["test_run"] is None


def test_release_workflow_executes_mandatory_regressions_before_build_and_publication() -> None:
    workflow = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")

    source_gate = workflow.index("Run source release gate")
    reject = workflow.index("Reject dispatches outside main")
    dependencies = workflow.index("Install mandatory release-test dependencies")
    regressions = workflow.index("Run mandatory release regressions")
    build = workflow.index("Build the official Windows onedir distribution")
    artifact_gate = workflow.index("Run packaged-artifact release gate")
    materialize_key = workflow.index("Materialize production update signing key")
    require_prod_key = workflow.index("Require production update signing key")
    package = workflow.index("Package and verify release assets")
    publish = workflow.index("Create published release")
    notes = workflow.index("Validate official release notes")
    assert reject < dependencies < regressions < source_gate < build < artifact_gate < materialize_key < require_prod_key < package < notes < publish
    assert "test_signing_key.pem" not in workflow
    assert "publishing test-signed update metadata" not in workflow
    assert "python -m exilelens.ops.cli release-regressions" in workflow
    # The release regressions run on the release-pinned Qt (packaging/requirements-ci.txt constrains to the release pins).
    assert "python -m pip install --disable-pip-version-check -r packaging/requirements-ci.txt" in workflow
    assert "--notes-file" in workflow
    assert "--generate-notes" not in workflow
    assert "continue-on-error" not in workflow


def test_committed_compatibility_manifest_matches_current_source_version() -> None:
    manifest = json.loads((ROOT / "ops" / "compatibility.json").read_text(encoding="utf-8"))
    from exilelens._version import __version__

    assert manifest["exilelens_version"] == __version__


def test_official_release_notes_heading_matches_canonical_version() -> None:
    from exilelens._version import __version__

    heading = (ROOT / "packaging" / "RELEASE_NOTES.md").read_text(encoding="utf-8").splitlines()[0].strip()
    assert heading == f"# ExileLens {__version__}"


def test_stale_version_resource_blocks_release_gate(tmp_path: Path) -> None:
    from exilelens._version import __version__

    root = _valid_root(tmp_path)
    version_path = root / "packaging" / "version_info.txt"
    version_path.write_text(version_path.read_text(encoding="utf-8").replace(__version__, "9.9.9b9"), encoding="utf-8")

    report = evaluate_release_gate(root=root, allow_dirty=True)

    assert report.verdict is GateVerdict.BLOCKED
    assert _result(report, "version_coherence").status is GateVerdict.BLOCKED


def test_packaging_version_info_matches_generator() -> None:
    from exilelens.ops.packaging_version import render_version_info

    on_disk = (ROOT / "packaging" / "version_info.txt").read_text(encoding="utf-8")
    assert on_disk == render_version_info()


def _notes_root(tmp_path: Path, released: str) -> Path:
    from exilelens import __version__

    source = ROOT / "src" / "exilelens" / "whats_new" / "whats_new.json"
    document = json.loads(source.read_text(encoding="utf-8"))
    entry = next(row for row in document["releases"] if row["version"] == __version__)
    entry["released"] = released
    target = tmp_path / "src" / "exilelens" / "whats_new" / "whats_new.json"
    target.parent.mkdir(parents=True)
    target.write_text(json.dumps(document), encoding="utf-8")
    return tmp_path


def test_whats_new_release_date_in_the_future_warns_before_the_build_and_blocks_the_release(tmp_path):
    from datetime import date

    from exilelens.ops.release_gate import _whats_new_release_date

    root = _notes_root(tmp_path, "2026-12-10")
    # a day ahead is UTC vs local midnight, not a future date
    assert _whats_new_release_date(root, required=True, today=date(2026, 12, 9)).status == GateVerdict.PASS
    today = date(2026, 12, 8)
    assert _whats_new_release_date(root, today=today).status == GateVerdict.WARN
    blocked = _whats_new_release_date(root, required=True, today=today)
    assert blocked.status == GateVerdict.BLOCKED and "2026-12-10" in blocked.detail
    assert _whats_new_release_date(root, required=True, today=date(2026, 12, 10)).status == GateVerdict.PASS
    stale = _whats_new_release_date(root, required=True, today=date(2027, 1, 30))
    assert stale.status == GateVerdict.WARN and "days ago" in stale.detail
