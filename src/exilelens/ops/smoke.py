"""Run the deterministic offline smoke suite via pytest."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

from exilelens.ops.paths import repo_root

# Limit collection to smoke-bearing modules (module-level `pytestmark = pytest.mark.smoke`) that do not
# import PySide6, so the suite stays fast and headless. Every target must exist (see run_smoke).
SMOKE_TARGETS = (
    "tests/test_m4_2_update_system.py",
    "tests/test_r2_p0_updater_transaction.py",
    "tests/test_r2_p0_update_trust.py",
    "tests/test_r2_security_review.py",
)


def _count(stdout: str, outcome: str) -> int:
    """How many tests ended as `outcome`, from pytest's closing line (`3 passed, 1 skipped in 0.12s`)."""
    lines = [line for line in stdout.splitlines() if line.strip()]
    match = re.search(rf"(\d+) {outcome}\b", lines[-1]) if lines else None
    return int(match.group(1)) if match else 0


def run_pytest(targets: list[str] | None = None, *, root: Path | None = None, extra: list[str] | None = None) -> dict[str, Any]:
    base = root or repo_root()
    env = os.environ.copy()
    src = str(base / "src")
    env["PYTHONPATH"] = src + os.pathsep + env.get("PYTHONPATH", "")
    args = [sys.executable, "-m", "pytest", "-o", "addopts=", "-q", *(extra or [])]
    args.extend(targets or ["-m", "smoke"])
    completed = subprocess.run(args, cwd=str(base), env=env, capture_output=True, text=True)
    # pytest exits 0 when every test was skipped. Nothing passed, so nothing is proven.
    passed = _count(completed.stdout, "passed")
    return {
        "ok": completed.returncode == 0 and passed > 0,
        "passed": passed,
        "skipped": _count(completed.stdout, "skipped"),
        "xfailed": _count(completed.stdout, "xfailed"),
        "returncode": completed.returncode,
        "args": args[3:],
        "stdout": completed.stdout[-4000:],
        "stderr": completed.stderr[-2000:],
    }


def missing_smoke_targets(root: Path | None = None) -> list[str]:
    base = root or repo_root()
    return [target for target in SMOKE_TARGETS if not (base / target).exists()]


def run_smoke(*, root: Path | None = None) -> dict[str, Any]:
    missing = missing_smoke_targets(root)
    if missing:
        return {
            "ok": False,
            "returncode": None,
            "args": [],
            "stdout": "",
            "stderr": "smoke targets missing from checkout: " + ", ".join(missing),
            "missing_targets": missing,
        }
    return run_pytest(["-m", "smoke", *SMOKE_TARGETS], root=root)
