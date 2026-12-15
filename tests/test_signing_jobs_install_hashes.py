"""No job that can reach the production signing key installs a package whose hash is not checked.

Covers every workflow, and the PowerShell scripts such a job runs. Static text checks, plus the offline `--extract` option of
`scripts/lock_release_deps.py` that gives a signing job its part of the release lock."""

from __future__ import annotations

import importlib.util
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"
LOCK = ROOT / "packaging" / "requirements-release.lock"
VALIDATION = "update-signing-validation.yml"

_INSTALL = re.compile(r"\b(?:pip3?(?:\.exe)?|uv|pipx|poetry|conda|easy_install)\b[^\n]*?\b(?:install|sync|add|wheel|download)\b")
_KEY_ACCESS = re.compile(r"EXILELENS_UPDATE_SIGNING_KEY_B64|environment:\s*(?:name:\s*)?production-release|toJSON\(secrets\)|secrets: inherit")


def _code(path: Path) -> str:
    """The file without comment lines, with continued command lines joined."""
    text = path.read_text(encoding="utf-8-sig").replace("\r\n", "\n")
    text = re.sub(r"(?m)^\s*#.*\n?", "", text)
    return re.sub(r"[`\\]\n\s*", " ", text)


def _jobs(path: Path) -> dict[str, str]:
    parts = re.split(r"(?m)^  ([A-Za-z0-9_-]+):\n", _code(path).split("\njobs:\n", 1)[1])
    return {parts[i]: parts[i + 1] for i in range(1, len(parts) - 1, 2)}


def _with_scripts(text: str) -> str:
    """The job's text and that of every repository PowerShell script it runs, directly or through another script."""
    seen: set[str] = set()
    todo = [text]
    out = []
    while todo:
        current = todo.pop()
        out.append(current)
        for name in set(re.findall(r"[\w-]+\.ps1", current)) - seen:
            seen.add(name)
            if (ROOT / "scripts" / name).is_file():
                todo.append(_code(ROOT / "scripts" / name))
    return "\n".join(out)


def _unhashed_installs(text: str) -> list[str]:
    return [line.strip() for line in text.splitlines() if _INSTALL.search(line) and "--require-hashes" not in line]


SIGNING_JOBS = [
    pytest.param(path, job, id=f"{path.name}:{job}")
    for path in sorted([*WORKFLOWS.glob("*.yml"), *WORKFLOWS.glob("*.yaml")])
    for job, text in _jobs(path).items()
    if _KEY_ACCESS.search(text)
]


def test_the_jobs_with_the_production_key_are_found():
    assert {p.id for p in SIGNING_JOBS} >= {"release.yml:release", f"{VALIDATION}:validate-production-signing"}


@pytest.mark.parametrize("path,job", SIGNING_JOBS)
def test_a_job_with_the_production_key_installs_only_hash_checked_packages(path, job):
    text = _with_scripts(_jobs(path)[job])
    assert _INSTALL.search(text), "no install found: has the way this job installs packages changed?"
    assert _unhashed_installs(text) == []


@pytest.mark.parametrize("line,bad", [
    ('run: python -m pip install "cryptography==50.0.0"', True),
    ("python -m pip install -r packaging/requirements-ci.txt", True),
    ("uv pip install cryptography", True),
    ("python -m pip install --require-hashes -r x.lock", False),
    ("python scripts/lock_release_deps.py --check", False),
])
def test_the_install_check_recognises(line, bad):
    assert bool(_unhashed_installs(line)) is bad


# --- the signing check installs its part of the release lock ------------------------------------------------------------


def _lock_tool():
    spec = importlib.util.spec_from_file_location("lock_release_deps_extract", ROOT / "scripts" / "lock_release_deps.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_both_signing_checks_install_the_same_part_of_the_release_lock(tmp_path):
    jobs = _jobs(WORKFLOWS / VALIDATION)
    assert set(jobs) == {"validate-test-signing", "validate-production-signing"}
    commands = set()
    for text in jobs.values():
        assert _unhashed_installs(text) == []
        assert "--only-binary=:all:" in text  # a source build would fetch its build tools without hashes
        commands.update(re.findall(r"lock_release_deps\.py --extract \$\w+ ([^\n]+)", text))
    assert len(commands) == 1

    tool = _lock_tool()
    names = commands.pop().split()
    out = tmp_path / "signing.lock"
    assert tool.main(["--extract", str(out), *names]) == 0
    extracted, locked = tool.parse_lock(out), tool.parse_lock(LOCK)
    assert "cryptography" in extracted and set(extracted) == set(names)
    for name, entry in extracted.items():
        assert entry["version"] == locked[name]["version"]
        assert entry["hashes"] == locked[name]["hashes"] != []


@pytest.mark.parametrize("names", [["cryptography", "not-in-the-lock"], []])
def test_extract_refuses_an_unknown_or_missing_name(tmp_path, names, capsys):
    out = tmp_path / "signing.lock"
    assert _lock_tool().main(["--extract", str(out), *names]) != 0
    assert not out.exists()
    assert capsys.readouterr().err


# --- the test-key check ends green although its last command is meant to fail -------------------------------------------

# What GitHub puts around a `shell: pwsh` step: stop on errors, and end with the last exit code.
_PWSH_STEP = "$ErrorActionPreference = 'stop'\n{body}\nif ((Test-Path -LiteralPath variable:\\LASTEXITCODE)) {{ exit $LASTEXITCODE }}\n"


def _test_key_step() -> str:
    text = (WORKFLOWS / VALIDATION).read_text(encoding="utf-8").replace("\r\n", "\n")
    step = text.split("      - name: Sign and verify sample update manifest with the TEST key\n", 1)[1]
    body = re.split(r"(?m)^ {0,9}\S", step.split("        run: |\n", 1)[1])[0]
    return re.sub(r"(?m)^ {10}", "", body)


@pytest.mark.skipif(not (shutil.which("pwsh") or shutil.which("powershell")), reason="needs PowerShell")
@pytest.mark.parametrize("production_exit_code,step_passes", [(1, True), (0, False)])
def test_the_test_key_step_passes_only_if_the_production_profile_refuses(tmp_path, production_exit_code, step_passes):
    fake_python = (
        "function python { $global:LASTEXITCODE = $(if ($args -contains 'production') "
        f"{{ {production_exit_code} }} else {{ 0 }}) }}\n"
    )
    script = tmp_path / "step.ps1"
    script.write_text(_PWSH_STEP.format(body=fake_python + _test_key_step()), encoding="utf-8-sig")
    result = subprocess.run(
        [shutil.which("pwsh") or shutil.which("powershell"), "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],
        env={**os.environ, "GITHUB_WORKSPACE": str(ROOT), "RUNNER_TEMP": str(tmp_path)},
        capture_output=True, text=True, timeout=120, check=False,
    )
    assert (result.returncode == 0) is step_passes, result.stdout + result.stderr
    if not step_passes:
        assert "Production trust profile accepted" in result.stdout + result.stderr
