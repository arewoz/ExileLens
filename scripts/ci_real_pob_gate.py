#!/usr/bin/env python3
"""Decide whether a pull request needs the real-PoB suites, and turn their result into one required check.

Used by `.github/workflows/real-pob.yml`. A workflow skipped by a `paths:` filter never reports, so a required check
behind such a filter blocks every unrelated pull request forever. The workflow therefore always starts, and:

    decide   prints (and writes to $GITHUB_OUTPUT) `required=true|false` from the paths the pull request changes;
    verdict  is the required check: it passes when the suites were not needed, or ran and passed, and nothing else.

Anything unclear (no changed path found, git failed) means the suites are needed. Standard library only: both run on a
runner with nothing installed.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from collections.abc import Iterable

# Changes that can move what PoB measures, or the tests and fixtures that measure it. `**` crosses folders, `*` does not.
REAL_POB_PATHS = (
    "runtime/lua/**",
    "src/exilelens/__init__.py",
    "src/exilelens/_paths.py",
    "src/exilelens/config.py",
    "src/exilelens/build_source.py",
    "src/exilelens/build_sources.py",
    "src/exilelens/engine.py",
    "src/exilelens/worker.py",
    "src/exilelens/errors.py",
    "src/exilelens/metrics.py",
    "src/exilelens/baseline.py",
    "src/exilelens/pob/**",
    "src/exilelens/items/**",
    "src/exilelens/analysis/**",
    "src/exilelens/upgrade/**",
    "src/exilelens/gear/**",
    "src/exilelens/app/controller*.py",
    "src/exilelens/app/build_*.py",
    "src/exilelens/app/baseline_capture.py",
    "src/exilelens/app/engine_preboot.py",
    "src/exilelens/app/scheduler.py",
    "src/exilelens/app/settings.py",
    "tests/integration/**",
    "tests/conftest.py",
    "tests/gem_effect_audit.py",
    "tests/test_perf01_async_build_load.py",
    # Unit test files that also hold `integration` tests.
    "tests/test_filter08b_intelligence.py",
    "tests/test_filter08d_data.py",
    "tests/test_filter08e_adapter.py",
    "fixtures/**",
    "pyproject.toml",
    ".python-version",
    # The gate itself.
    ".github/workflows/real-pob.yml",
    "scripts/ci_real_pob_gate.py",
    "scripts/ci_skip_budget.py",
    "tests/ci_skip_allowlist.json",
)


def _pattern(glob: str) -> re.Pattern[str]:
    parts = (".*" if part == "**" else "[^/]*" if part == "*" else re.escape(part) for part in re.split(r"(\*\*|\*)", glob))
    return re.compile("".join(parts))


_PATTERNS = tuple(_pattern(glob) for glob in REAL_POB_PATHS)


def matching_paths(changed: Iterable[str]) -> list[str]:
    return [path for path in changed if any(pattern.fullmatch(path) for pattern in _PATTERNS)]


def needs_real_pob(changed: Iterable[str]) -> bool:
    """True when a changed path can move a measurement. No changed path at all is not a reason to skip the suites."""
    paths = list(changed)
    return not paths or bool(matching_paths(paths))


def changed_paths(base: str, head: str) -> list[str]:
    """Paths that differ between two commits. A rename counts as both its old and its new path."""
    output = subprocess.run(
        ["git", "diff", "--name-only", "--no-renames", "-z", base, head], check=True, capture_output=True
    ).stdout.decode("utf-8")
    return [path for path in output.split("\0") if path]


def gate_passes(decide_result: str, required: str, suite_result: str) -> tuple[bool, str]:
    """The verdict of the required check, from the results of the two jobs before it."""
    if decide_result != "success":
        return False, f"the changed-path decision did not finish (result: {decide_result or 'none'})"
    if required == "false":
        return True, "no changed path can move a PoB measurement; the real-PoB suites were not needed"
    if required != "true":
        return False, f"the changed-path decision gave no answer ({required!r})"
    if suite_result == "success":
        return True, "the real-PoB suites passed"
    return False, f"the real-PoB suites are needed and did not pass (result: {suite_result or 'none'})"


def _decide(base: str, head: str) -> int:
    try:
        changed = changed_paths(base, head)
    except (OSError, subprocess.CalledProcessError) as exc:
        print(f"Could not list the changed paths ({exc}); running the real-PoB suites.")
        changed = []
    required = needs_real_pob(changed)
    matched = matching_paths(changed)
    print(f"{len(changed)} changed path(s), {len(matched)} that can move a PoB measurement:")
    for path in matched:
        print(f"  {path}")
    print(f"required={str(required).lower()}")
    output = os.environ.get("GITHUB_OUTPUT")
    if output:
        with open(output, "a", encoding="utf-8") as handle:
            handle.write(f"required={str(required).lower()}\n")
    return 0


def _verdict(decide_result: str, required: str, suite_result: str) -> int:
    passed, detail = gate_passes(decide_result, required, suite_result)
    line = f"{'PASS' if passed else 'FAIL'}: {detail}"
    print(line)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write(f"## Real PoB gate\n\n{line}\n")
    return 0 if passed else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    decide = commands.add_parser("decide")
    decide.add_argument("--base", required=True)
    decide.add_argument("--head", default="HEAD")
    verdict = commands.add_parser("verdict")
    verdict.add_argument("--decide-result", required=True)
    verdict.add_argument("--required", required=True)
    verdict.add_argument("--suite-result", required=True)
    args = parser.parse_args(argv)
    if args.command == "decide":
        return _decide(args.base, args.head)
    return _verdict(args.decide_result, args.required, args.suite_result)


if __name__ == "__main__":
    sys.exit(main())
