"""Execute the P0 regression evidence required for a release."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from exilelens.ops.paths import repo_root
from exilelens.ops.regression import RegressionRegistryError, load_registry, mandatory_p0_test_nodeids
from exilelens.ops.smoke import run_pytest


def _problem(test_run: dict[str, Any], *, declared: int) -> str:
    """Why this run is no evidence, or "". pytest is satisfied with skipped tests; a release is not."""
    if not test_run["ok"]:
        return "mandatory P0 regressions failed"
    for key, outcome in (("skipped", "skipped"), ("xfailed", "failed as expected")):
        if test_run[key]:
            return f"mandatory P0 regressions did not all pass: {test_run[key]} of {declared} {outcome}"
    if test_run["passed"] < declared:
        return f"mandatory P0 regressions did not all run: {test_run['passed']} of {declared} passed"
    return ""


def run_mandatory_release_regressions(*, root: Path | None = None) -> dict[str, Any]:
    """Run declared P0 evidence; declaration alone never counts as a passing test."""
    base = root or repo_root()
    try:
        entries = load_registry(base / "ops" / "regression_registry.json", root=base)
        nodeids = mandatory_p0_test_nodeids(entries)
    except RegressionRegistryError as exc:
        return {
            "status": "BLOCKED",
            "detail": str(exc),
            "tests": [],
            "test_run": None,
        }
    # -rsx: the log names every test that did not run, with its reason.
    test_run = run_pytest(nodeids, root=base, extra=["-rsx"])
    problem = _problem(test_run, declared=len(nodeids))
    return {
        "status": "BLOCKED" if problem else "PASS",
        "detail": problem or "mandatory P0 regressions passed",
        "tests": nodeids,
        "test_run": test_run,
    }
