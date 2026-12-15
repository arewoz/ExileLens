#!/usr/bin/env python3
"""Regenerate the hash-locked Windows release dependency lock.

Reads the human-readable direct pins from
`packaging/requirements-release.txt` and writes the fully resolved,
hash-pinned lock to `packaging/requirements-release.lock`, which is what
official release builds install with `pip install --require-hashes`.

Usage:
    py -3.12 scripts/lock_release_deps.py            # refresh the lock (network)
    py -3.12 scripts/lock_release_deps.py --check    # offline drift/hash check
    py -3.12 scripts/lock_release_deps.py --resolve  # re-resolve RESOLVED, then
                                                     # refresh the lock (network)
    py -3.12 scripts/lock_release_deps.py --extract OUT NAME [NAME ...]
                                                     # offline: copy these lock
                                                     # entries to OUT, for a job
                                                     # that needs only them

Design:
    * `packaging/requirements-release.txt` stays the readable set of direct
      `Package==Version` pins. This script never edits it, and the release
      preflight keeps its strict direct-pin parser (no hash syntax there).
    * `RESOLVED` below is the fully resolved closure (direct + transitive)
      for the pinned release Python in `.python-version` on Windows
      (`win_amd64`). Every entry uses an exact version; hashes for ALL PyPI
      files of that version are recorded so pip can verify whichever
      artifact it selects.
    * Release-time drift detection lives in
      `scripts/release_python_preflight.ps1`, which fails the build if any
      direct pin disagrees with the lock. `--check` performs the same
      comparison offline (plus a missing-hash check) for convenience.

Refreshing after a dependency change:
    1. Edit the direct pin(s) in `packaging/requirements-release.txt`.
    2. Run `py -3.12 scripts/lock_release_deps.py --resolve` on Windows with
       the pinned release Python (it refuses any other interpreter). It runs
           python -m pip install --dry-run --ignore-installed ^
               --only-binary=:all: --requirement packaging/requirements-release.txt ^
               --constraint <current transitive RESOLVED pins> --report report.json
       so transitive versions stay where they are while still valid; only if
       that cannot resolve does it retry without the constraints (which may
       move transitive packages to their newest compatible versions). It
       then rewrites `RESOLVED` below and regenerates the lock.
    3. Review the printed RESOLVED diff and commit both files.
    For Dependabot pip PRs `.github/workflows/dependabot-release-lock.yml`
    runs step 2 and pushes the result to the PR branch (see docs/PACKAGING.md).

Only the standard library is used, so refreshing needs no extra tooling.
Do not bump direct versions unless the release itself requires it.
"""

from __future__ import annotations

import json
import platform
import re
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path
from typing import Callable

SCRIPT_FILE = Path(__file__).resolve()
REPO_ROOT = SCRIPT_FILE.parent.parent
DIRECT_REQUIREMENTS = REPO_ROOT / "packaging" / "requirements-release.txt"
LOCK_FILE = REPO_ROOT / "packaging" / "requirements-release.lock"
PYTHON_VERSION_FILE = REPO_ROOT / ".python-version"

# Fully resolved closure for the Windows release environment, as reported
# by `pip install --dry-run` on win_amd64 with the pinned release Python.
# Keep exact versions only. Do not bump direct pins here; edit
# packaging/requirements-release.txt first (see steps above).
RESOLVED: dict[str, str] = {
    "altgraph": "0.17.5",
    "cffi": "2.1.1",
    "cryptography": "50.0.0",
    "packaging": "26.3",
    "pefile": "2024.8.26",
    "pillow": "13.0.0",
    "pycparser": "3.0",
    "pyinstaller": "6.22.2",
    "pyinstaller-hooks-contrib": "2026.7",
    "pyside6": "6.11.2",
    "pyside6-addons": "6.11.2",
    "pyside6-essentials": "6.11.2",
    "pywin32-ctypes": "0.2.3",
    "setuptools": "84.0.0",
    "shiboken6": "6.11.2",
}

_DIRECT_RE = re.compile(r"^([A-Za-z0-9_.\-]+)==([A-Za-z0-9_.\-+!*]+)$")
_HASH_RE = re.compile(r"^--hash=sha256:([0-9a-fA-F]{64})$")


def normalize(name: str) -> str:
    return name.strip().lower().replace("_", "-")


def read_release_python() -> str:
    value = PYTHON_VERSION_FILE.read_text(encoding="utf-8").strip()
    if not re.fullmatch(r"\d+\.\d+\.\d+", value):
        raise SystemExit(f"{PYTHON_VERSION_FILE} must contain major.minor.patch")
    return value


def parse_direct_pins(path: Path) -> dict[str, str]:
    """Parse the direct requirements file (strict simple `Name==Version`)."""
    pins: dict[str, str] = {}
    for lineno, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        m = _DIRECT_RE.match(line)
        if not m:
            raise SystemExit(
                f"{path}:{lineno}: direct pins must be simple `Name==Version` "
                f"lines (no hashes/options): {raw!r}"
            )
        pins[normalize(m.group(1))] = m.group(2)
    if not pins:
        raise SystemExit(f"{path}: no direct pins found")
    return pins


def parse_lock(path: Path) -> dict[str, dict]:
    """Parse the generated lock into {name: {version, hashes, line}}."""
    entries: dict[str, dict] = {}
    current: str | None = None
    for lineno, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        cont = line.endswith("\\")
        line = line[:-1].strip() if cont else line
        if not line:
            continue
        if current is None:
            m = _DIRECT_RE.match(line)
            if not m:
                raise SystemExit(f"{path}:{lineno}: expected `Name==Version`: {raw!r}")
            current = normalize(m.group(1))
            if current in entries:
                raise SystemExit(f"{path}:{lineno}: duplicate entry for {current}")
            entries[current] = {"version": m.group(2), "hashes": [], "line": lineno}
            if not cont:
                current = None
        else:
            m = _HASH_RE.match(line)
            if not m:
                raise SystemExit(
                    f"{path}:{lineno}: expected `--hash=sha256:<hex>`: {raw!r}"
                )
            entries[current]["hashes"].append(m.group(1).lower())
            if not cont:
                current = None
    if current is not None:
        raise SystemExit(f"{path}: truncated entry for {current}")
    return entries


def check_consistency(direct: dict[str, str], locked: dict[str, dict]) -> list[str]:
    errors: list[str] = []
    for name, version in sorted(direct.items()):
        if name not in locked:
            errors.append(f"direct pin {name}=={version} missing from lock file")
        elif locked[name]["version"] != version:
            errors.append(
                f"drift: direct pin {name}=={version} != "
                f"lock {name}=={locked[name]['version']}"
            )
    for name, entry in sorted(locked.items()):
        if not entry["hashes"]:
            errors.append(f"lock entry {name}=={entry['version']} has no hashes")
    return errors


def fetch_package(package: str, version: str) -> tuple[str, list[tuple[str, str]]]:
    url = f"https://pypi.org/pypi/{package}/{version}/json"
    with urllib.request.urlopen(url, timeout=60) as resp:
        data = json.load(resp)
    info_version = data["info"]["version"]
    if info_version != version:
        raise SystemExit(f"PyPI version mismatch for {package}: {info_version} != {version}")
    files = data.get("urls", [])
    if not files:
        raise SystemExit(f"PyPI returned no files for {package}=={version}")
    out: list[tuple[str, str]] = []
    for f in files:
        digest = f.get("digests", {}).get("sha256", "")
        if not re.fullmatch(r"[0-9a-fA-F]{64}", digest):
            raise SystemExit(f"bad sha256 for {f.get('filename')} ({package}=={version})")
        out.append((f["filename"], digest.lower()))
    out.sort(key=lambda t: t[0].lower())
    return data["info"]["name"], out


def render_lock(python_version: str,
                hashed: dict[str, tuple[str, list[tuple[str, str]]]]) -> str:
    lines = [
        "# Generated by `py -3.12 scripts/lock_release_deps.py` — DO NOT EDIT.",
        "# Source: packaging/requirements-release.txt (direct pins).",
        f"# Release Python: {python_version} (see .python-version) on windows-latest (win_amd64).",
        "# Install (official release builds):",
        "#   pip install --require-hashes --requirement packaging/requirements-release.lock",
        "# Refresh after changing direct pins: see scripts/lock_release_deps.py.",
        "",
    ]
    for name in sorted(hashed, key=lambda n: n.lower()):
        version, files = hashed[name]
        lines.append(f"{name}=={version} \\")
        for i, (_, digest) in enumerate(files):
            sep = " \\" if i < len(files) - 1 else ""
            lines.append(f"    --hash=sha256:{digest}{sep}")
    lines.append("")
    return "\n".join(lines)


def extract(out: Path, names: list[str]) -> int:
    """Copy the named lock entries, with all their hashes, to `out`. Dependencies are not added: pip's
    --require-hashes refuses to install one that is missing."""
    locked = parse_lock(LOCK_FILE)
    wanted = [normalize(n) for n in names]
    unusable = sorted(n for n in wanted if not locked.get(n, {}).get("hashes"))
    if unusable or not wanted:
        print(f"lock extract FAILED: no hash-locked entry for {unusable or 'an empty list'}", file=sys.stderr)
        return 1
    lines = [" \\\n    ".join([f"{n}=={locked[n]['version']}", *(f"--hash=sha256:{h}" for h in locked[n]["hashes"])])
             for n in wanted]
    out.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    print(f"wrote {out} ({len(wanted)} packages)")
    return 0


# --- --resolve: recompute RESOLVED from `pip install --dry-run --report` ------------------

_EXACT_VERSION_RE = re.compile(r"^[A-Za-z0-9_.\-+!]+$")
_RESOLVED_BLOCK_RE = re.compile(r"(?ms)^RESOLVED: dict\[str, str\] = \{\n.*?^\}\n")

# A pip runner takes (direct requirements file, optional constraints text) and
# returns the parsed `--report` JSON, or None when pip could not resolve.
PipRunner = Callable[[Path, "str | None"], "dict | None"]


def canonical(name: str) -> str:
    """PEP 503 name normalisation (pip reports e.g. `PySide6_Addons`)."""
    return re.sub(r"[-_.]+", "-", name.strip()).lower()


def assert_release_interpreter(python_version: str) -> None:
    """--resolve is only meaningful for the exact release environment: the
    closure depends on environment markers (Windows-only dependencies)."""
    running = "{}.{}.{}".format(*sys.version_info[:3])
    problems = []
    if running != python_version:
        problems.append(f"Python {running} != .python-version {python_version}")
    if sys.platform != "win32":
        problems.append(f"platform {sys.platform} is not win32")
    if sys.maxsize <= 2**32 or platform.machine().upper() not in ("AMD64", "X86_64"):
        problems.append(f"interpreter is not 64-bit x86 ({platform.machine()})")
    if problems:
        raise SystemExit("--resolve must run with the pinned release Python on Windows x64: "
                         + "; ".join(problems))


def check_report_environment(report: dict, python_version: str) -> None:
    """Fail closed if the report was produced for another environment."""
    env = report.get("environment") or {}
    found = (env.get("python_full_version"), env.get("sys_platform"),
             str(env.get("platform_machine", "")).upper())
    if found[0] != python_version or found[1] != "win32" or found[2] not in ("AMD64", "X86_64"):
        raise SystemExit(f"pip report environment {found} is not "
                         f"({python_version!r}, 'win32', 'AMD64')")


def parse_pip_report(report: dict) -> dict[str, str]:
    """{canonical name: exact version} from a `pip install --report` document."""
    if str(report.get("version")) != "1":
        raise SystemExit(f"unsupported pip report version: {report.get('version')!r}")
    install = report.get("install")
    if not isinstance(install, list) or not install:
        raise SystemExit("pip report has no `install` entries")
    closure: dict[str, str] = {}
    for item in install:
        meta = item.get("metadata") or {}
        name, version = meta.get("name"), meta.get("version")
        if not isinstance(name, str) or not isinstance(version, str) \
                or not _EXACT_VERSION_RE.match(version):
            raise SystemExit(f"pip report entry without a usable name/version: {meta!r}")
        key = canonical(name)
        if key in closure and closure[key] != version:
            raise SystemExit(f"pip report lists {key} twice ({closure[key]}, {version})")
        closure[key] = version
    return closure


def transitive_constraints(resolved: dict[str, str], direct: dict[str, str]) -> dict[str, str]:
    """Current RESOLVED pins that are NOT direct pins. Direct pins come from
    requirements-release.txt itself (a changed one would conflict), so only the
    transitive versions are held in place."""
    direct_keys = {canonical(n) for n in direct}
    return {canonical(n): v for n, v in sorted(resolved.items()) if canonical(n) not in direct_keys}


def render_constraints(constraints: dict[str, str]) -> str:
    return "".join(f"{n}=={v}\n" for n, v in sorted(constraints.items()))


def resolve_closure(direct: dict[str, str], current: dict[str, str],
                    runner: PipRunner, requirements: Path) -> tuple[dict[str, str], str]:
    """Resolve the new closure. Returns (closure, mode) where mode is
    `constrained` (transitive versions kept) or `unconstrained` (fallback)."""
    constraints = transitive_constraints(current, direct)
    attempts: list[tuple[str, str | None]] = []
    if constraints:
        attempts.append(("constrained", render_constraints(constraints)))
    attempts.append(("unconstrained", None))
    for mode, text in attempts:
        report = runner(requirements, text)
        if report is None:
            print(f"pip could not resolve ({mode})", file=sys.stderr)
            continue
        closure = parse_pip_report(report)
        missing = [f"{n}=={v} (got {closure.get(canonical(n), 'missing')})"
                   for n, v in sorted(direct.items()) if closure.get(canonical(n)) != v]
        if missing:
            raise SystemExit("pip report does not honour the direct pins: " + ", ".join(missing))
        return closure, mode
    raise SystemExit("pip could not resolve packaging/requirements-release.txt "
                     "(with or without the current transitive pins)")


def diff_resolved(old: dict[str, str], new: dict[str, str]) -> list[str]:
    lines: list[str] = []
    for name in sorted(set(old) | set(new)):
        before, after = old.get(name), new.get(name)
        if before == after:
            continue
        if before is None:
            lines.append(f"+ {name}=={after}")
        elif after is None:
            lines.append(f"- {name}=={before}")
        else:
            lines.append(f"~ {name}: {before} -> {after}")
    return lines


def render_resolved_block(resolved: dict[str, str]) -> str:
    body = "".join(f'    "{n}": "{v}",\n' for n, v in sorted(resolved.items()))
    return "RESOLVED: dict[str, str] = {\n" + body + "}\n"


def replace_resolved_block(source: str, resolved: dict[str, str]) -> str:
    """Rewrite the RESOLVED literal in this script's source, keeping its line endings."""
    newline = "\r\n" if "\r\n" in source else "\n"
    text = source.replace("\r\n", "\n")
    matches = _RESOLVED_BLOCK_RE.findall(text)
    if len(matches) != 1:
        raise SystemExit(f"expected exactly one RESOLVED block in the script, found {len(matches)}")
    text = _RESOLVED_BLOCK_RE.sub(lambda _m: render_resolved_block(resolved), text, count=1)
    return text.replace("\n", newline)


def run_pip_report(requirements: Path, constraints: str | None) -> dict | None:
    """`pip install --dry-run --report` with the running (release) Python. Wheels
    only, so no third-party build code runs while resolving; isolated from
    user/env pip configuration."""
    with tempfile.TemporaryDirectory(prefix="exilelens-lock-") as tmp:
        report_path = Path(tmp) / "report.json"
        cmd = [sys.executable, "-m", "pip", "install", "--isolated", "--disable-pip-version-check",
               "--quiet", "--dry-run", "--ignore-installed", "--only-binary=:all:",
               "--report", str(report_path), "--requirement", str(requirements)]
        if constraints is not None:
            constraints_path = Path(tmp) / "constraints.txt"
            constraints_path.write_text(constraints, encoding="utf-8")
            cmd += ["--constraint", str(constraints_path)]
        result = subprocess.run(cmd, check=False)
        if result.returncode != 0 or not report_path.is_file():
            return None
        return json.loads(report_path.read_text(encoding="utf-8"))


def resolve(release_python: str, direct: dict[str, str], current: dict[str, str],
            runner: PipRunner = run_pip_report) -> dict[str, str]:
    """Recompute RESOLVED and rewrite it in this script when it changed."""
    assert_release_interpreter(release_python)

    def checked_runner(requirements: Path, constraints: str | None) -> dict | None:
        report = runner(requirements, constraints)
        if report is not None:
            check_report_environment(report, release_python)
        return report

    closure, mode = resolve_closure(direct, current, checked_runner, DIRECT_REQUIREMENTS)
    changes = diff_resolved(current, closure)
    print(f"resolved {len(closure)} packages ({mode}); RESOLVED changes:")
    for line in changes or ["(none)"]:
        print(f"  {line}")
    if changes:
        source = SCRIPT_FILE.read_bytes().decode("utf-8")
        SCRIPT_FILE.write_bytes(replace_resolved_block(source, closure).encode("utf-8"))
        print(f"rewrote RESOLVED in {SCRIPT_FILE.name}")
    return closure


def main(argv: list[str]) -> int:
    if argv[:1] == ["--extract"] and len(argv) >= 2:
        return extract(Path(argv[1]), argv[2:])
    check_only = "--check" in argv
    resolve_first = "--resolve" in argv
    unknown = [a for a in argv if a not in ("--check", "--resolve")]
    if unknown or (check_only and resolve_first):
        print("usage: lock_release_deps.py [--check | --resolve | --extract OUT NAME...]", file=sys.stderr)
        return 2
    release_python = read_release_python()
    direct = parse_direct_pins(DIRECT_REQUIREMENTS)
    resolved = {normalize(k): v for k, v in RESOLVED.items()}
    if resolve_first:
        resolved = resolve(release_python, direct, resolved)

    drift = [
        f"direct pin {n}=={v} not reflected in RESOLVED ({resolved.get(n, 'missing')})"
        for n, v in sorted(direct.items())
        if resolved.get(n) != v
    ]
    if drift:
        print("Direct pins disagree with RESOLVED in scripts/lock_release_deps.py:",
              file=sys.stderr)
        for d in drift:
            print(f"  - {d}", file=sys.stderr)
        print("Update RESOLVED (see `pip install --dry-run` steps above) and rerun.",
              file=sys.stderr)
        return 1

    if check_only:
        if not LOCK_FILE.exists():
            print(f"missing lock file: {LOCK_FILE}", file=sys.stderr)
            return 1
        locked = parse_lock(LOCK_FILE)
        errors = check_consistency(direct, locked)
        extra = sorted(set(locked) - set(resolved))
        if extra:
            errors.append(f"lock has unexpected entries not in RESOLVED: {extra}")
        missing = sorted(set(resolved) - set(locked))
        if missing:
            errors.append(f"lock missing resolved packages: {missing}")
        for name in sorted(set(resolved) & set(locked)):
            if locked[name]["version"] != resolved[name]:
                errors.append(
                    f"lock {name}=={locked[name]['version']} != "
                    f"RESOLVED {name}=={resolved[name]}"
                )
        if errors:
            for e in errors:
                print(f"lock check FAILED: {e}", file=sys.stderr)
            return 1
        print(f"lock check OK: {len(locked)} packages, "
              f"{sum(len(e['hashes']) for e in locked.values())} hashes")
        return 0

    hashed: dict[str, tuple[str, list[tuple[str, str]]]] = {}
    for name in sorted(resolved, key=lambda n: n.lower()):
        display, files = fetch_package(name, resolved[name])
        hashed[display] = (resolved[name], files)
        print(f"{display}=={resolved[name]}: {len(files)} file(s) hashed")
    LOCK_FILE.write_text(render_lock(release_python, hashed), encoding="utf-8",
                         newline="\n")
    print(f"wrote {LOCK_FILE} ({len(hashed)} packages)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
