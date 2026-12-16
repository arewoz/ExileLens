"""M4 packaging metadata: dynamic version resolves from canonical source."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


pytestmark = pytest.mark.ops


def test_pyproject_dynamic_version_matches_canonical() -> None:
    from exilelens._version import __version__

    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert "exilelens._version.__version__" in pyproject
    # The release notes, the changelog and the newest What's New entry name the same version, so a version bump
    # changes them together instead of a literal in this test.
    notes = (ROOT / "packaging" / "RELEASE_NOTES.md").read_text(encoding="utf-8").splitlines()[0]
    assert notes == f"# ExileLens {__version__}"
    changelog = (ROOT / "packaging" / "CHANGELOG.txt").read_text(encoding="utf-8").replace("\r\n", "\n")
    assert f"\n{__version__}\n" in changelog


def test_generate_packaging_version_info_check_passes() -> None:
    script = ROOT / "scripts" / "generate_packaging_version_info.py"
    result = subprocess.run(
        [sys.executable, str(script), "--check"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr or result.stdout


def test_generated_version_resources_are_written_with_lf(tmp_path, monkeypatch) -> None:
    # The checkout is LF (.gitattributes); CRLF output made the release build's working tree dirty.
    import importlib.util

    spec = importlib.util.spec_from_file_location("generate_packaging_version_info", ROOT / "scripts" / "generate_packaging_version_info.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "ROOT", tmp_path)
    assert module.main([]) == 0
    written = sorted(tmp_path.rglob("*.txt"))
    assert written and all(b"\r\n" not in path.read_bytes() for path in written)
    assert module.main(["--check"]) == 0
    # A resource that differs only in line endings is stale for --check (PR CI runs it).
    written[0].write_bytes(written[0].read_bytes().replace(b"\n", b"\r\n"))
    assert module.main(["--check"]) == 1


def test_editable_install_exposes_exilelens_distribution(tmp_path, monkeypatch) -> None:
    from exilelens._version import __version__

    env = {"PYTHONPATH": str(ROOT / "src"), **{k: v for k, v in __import__("os").environ.items() if k != "PYTHONPATH"}}
    result = subprocess.run(
        [sys.executable, "-m", "pip", "install", "-e", str(ROOT), "--no-deps", "--target", str(tmp_path / "site")],
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )
    assert result.returncode == 0, result.stderr
    dist_info = next((tmp_path / "site").glob("exilelens-*.dist-info"))
    metadata = dist_info / "METADATA"
    assert f"Version: {__version__}" in metadata.read_text(encoding="utf-8")
