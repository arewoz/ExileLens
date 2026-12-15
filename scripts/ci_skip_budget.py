#!/usr/bin/env python3
"""Fail CI when a test is skipped that the checked-in allow list does not name.

A skipped test looks like a passing run. The Lua contract tests of the bridge were skipped in every CI run because no
job had a Lua interpreter, and nobody saw it. `tests/ci_skip_allowlist.json` lists, per suite, the tests that may skip
there and why; any other skip fails the job.

    python -m pytest ... --junitxml=report.xml
    python scripts/ci_skip_budget.py --suite unit --junit report.xml

Expected failures (xfail) are not skips. An allowed test that no longer skips is reported, not failed.
"""

from __future__ import annotations

import argparse
import json
import sys
import xml.etree.ElementTree as ElementTree
from dataclasses import dataclass, field
from pathlib import Path

ALLOWLIST = Path(__file__).resolve().parents[1] / "tests" / "ci_skip_allowlist.json"


class BudgetError(Exception):
    """The report or the allow list cannot be used, so nothing is proven."""


@dataclass
class Budget:
    total: int
    skipped: dict[str, str] = field(default_factory=dict)      # test -> reason pytest gave
    unexpected: dict[str, str] = field(default_factory=dict)
    stale: list[str] = field(default_factory=list)             # allowed, but did not skip

    @property
    def ok(self) -> bool:
        return not self.unexpected


def report_id(nodeid: str) -> str:
    """`tests/test_x.py::TestA::test_b` as the JUnit report names it: `tests.test_x.TestA::test_b`."""
    path, *names = nodeid.split("::")
    module = path.removesuffix(".py").replace("/", ".")
    return f"{'.'.join([module, *names[:-1]])}::{names[-1]}" if names else f"::{module}"


def read_report(path: Path) -> tuple[int, dict[str, str]]:
    """Number of reported tests, and the skipped ones with their reason."""
    try:
        root = ElementTree.parse(path).getroot()
    except (OSError, ElementTree.ParseError) as exc:
        raise BudgetError(f"cannot read the JUnit report {path}: {exc}") from exc
    cases = list(root.iter("testcase"))
    if not cases:
        raise BudgetError(f"the JUnit report {path} contains no test")
    skipped = {}
    for case in cases:
        for element in case.findall("skipped"):
            if element.get("type") != "pytest.xfail":
                # A module skipped while it is collected has an empty classname and the module as its name.
                skipped[f"{case.get('classname') or ''}::{case.get('name')}"] = element.get("message") or ""
    return len(cases), skipped


def read_allowlist(path: Path, suite: str) -> dict[str, str]:
    """Allowed tests of one suite (report id -> node id). Every entry must say why."""
    try:
        entries = json.loads(path.read_text(encoding="utf-8"))["suites"][suite]
    except (OSError, ValueError, KeyError) as exc:
        raise BudgetError(f"no usable allow list for suite {suite!r} in {path}: {exc!r}") from exc
    for entry in entries:
        if not str(entry.get("test") or "").strip() or not str(entry.get("reason") or "").strip():
            raise BudgetError(f"allow list entry without a test or a reason: {entry}")
    return {report_id(entry["test"]): entry["test"] for entry in entries}


def check(total: int, skipped: dict[str, str], allowed: dict[str, str]) -> Budget:
    return Budget(
        total=total,
        skipped=skipped,
        unexpected={test: reason for test, reason in skipped.items() if test not in allowed},
        stale=[nodeid for test, nodeid in allowed.items() if test not in skipped],
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--suite", required=True)
    parser.add_argument("--junit", type=Path, required=True)
    parser.add_argument("--allowlist", type=Path, default=ALLOWLIST)
    args = parser.parse_args(argv)
    try:
        budget = check(*read_report(args.junit), read_allowlist(args.allowlist, args.suite))
    except BudgetError as exc:
        print(f"SKIP BUDGET: FAIL - {exc}")
        return 1
    for nodeid in budget.stale:
        print(f"note: allowed but not skipped, remove it from the allow list if that is permanent: {nodeid}")
    for test, reason in budget.unexpected.items():
        print(f"unexpected skip: {test} ({reason})")
    print(
        f"SKIP BUDGET: {'PASS' if budget.ok else 'FAIL'} - {budget.total} tests, {len(budget.skipped)} skipped, "
        f"{len(budget.unexpected)} of them not in the allow list ({args.suite})"
    )
    return 0 if budget.ok else 1


if __name__ == "__main__":
    sys.exit(main())
