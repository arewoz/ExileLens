from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import subprocess
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
import xml.etree.ElementTree as ET

from exilelens import SUPPORTED_POB_HEAD
from exilelens._paths import bridge_lua_path, pob_headless_wrapper_path, pob_simplegraphic_def_path
from exilelens.errors import PobPathInvalid, UnsupportedPobRevision

_log = logging.getLogger(__name__)

_POB_VERSION = re.compile(r"\d+\.\d+\.\d+(?:[A-Za-z0-9.+-]*)?")


@dataclass(frozen=True)
class PobIdentity:
    """Bounded, local metadata about a selected Path of Building installation."""

    version: str = "unknown"
    layout: str = "unknown"
    revision: str = "unknown"
    status: str = "unknown"
    manifest_version: str = "unknown"
    reason: str = ""


_POB2_REPO_MARKER = "PathOfBuildingCommunity/PathOfBuilding-PoE2/"
_POB1_REPO_MARKER = "PathOfBuildingCommunity/PathOfBuilding/"


def _manifest_provenance(root: ET.Element) -> str:
    """Return whether a manifest looks like official PoB2 metadata or mismatches.

    Official PoB2 manifests embed a canonical source URL in a ``Source`` element.
    When present, a mismatch is a stronger signal than a missing version number:
    it indicates stale or unrelated metadata, but it does not prove the runtime is
    invalid. The app keeps using the running PoB2 install while showing the version
    as unverified.
    """
    tags = {"Source", "Repository", "Repo", "RepositoryUrl", "App", "Application"}
    candidates: list[str] = []
    for node in root.iter():
        tag = node.tag.rsplit("}", 1)[-1]
        if tag not in tags:
            continue
        for key in ("url", "href", "value", "name"):
            value = str(node.get(key) or "").strip()
            if value:
                candidates.append(value)
        text = str(node.text or "").strip()
        if text:
            candidates.append(text)
    for value in candidates:
        lower = value.lower()
        if _POB2_REPO_MARKER.lower() in lower:
            return "official"
        if _POB1_REPO_MARKER.lower() in lower:
            return "mismatch"
        if value and ("://" in value or "/" in value or "@" in value or "." in value):
            return "mismatch"
    return "none"


@lru_cache(maxsize=32)
def _manifest_identity(contents: bytes) -> PobIdentity:
    """Parse one bounded manifest body; caching avoids repeated XML parsing."""
    try:
        manifest_root = ET.fromstring(contents)
    except (ET.ParseError, OSError, ValueError):
        return PobIdentity(status="malformed", reason="manifest.xml is malformed or unreadable")

    tag = manifest_root.tag.rsplit("}", 1)[-1]
    if tag != "PoBVersion":
        return PobIdentity(status="malformed", reason="manifest.xml does not contain a PoBVersion root")

    node = manifest_root.find("./Version")
    version = str(node.get("number", "") if node is not None else "").strip()
    if not _POB_VERSION.fullmatch(version):
        return PobIdentity(version="unknown", status="malformed", manifest_version=version or "unknown", reason="manifest.xml version is missing or malformed")

    provenance = _manifest_provenance(manifest_root)
    if provenance != "official":
        return PobIdentity(
            version="unknown",
            status="unverified",
            manifest_version=version,
            reason=(
                "manifest identity does not match a validated PoB2 installation"
                if provenance == "mismatch"
                else "manifest has no trusted PoB2 provenance field"
            ),
        )
    return PobIdentity(version=version, status="verified", manifest_version=version)


def detect_pob_identity(path: Path | str) -> PobIdentity:
    """Read the human-readable PoB version from its root manifest, safely.

    Identity is informational: malformed or absent metadata never prevents PoB
    from being used and no path or manifest content is returned to callers.
    """
    root = Path(path)
    if (root / "src" / "Launch.lua").is_file():
        layout = "source"
    elif (root / "Launch.lua").is_file():
        layout = "installed"
    else:
        layout = "unknown"
    manifest = root / "manifest.xml"
    try:
        stat = manifest.stat()
        if stat.st_size > 1_000_000:
            metadata = PobIdentity(layout=layout, status="unverified", reason="manifest.xml is larger than the safe size limit")
        else:
            metadata = _manifest_identity(manifest.read_bytes())
    except (ET.ParseError, OSError, ValueError):
        metadata = PobIdentity(layout=layout, status="missing", reason="manifest.xml is missing or unreadable")
    return PobIdentity(
        version=metadata.version,
        layout=layout,
        revision="unknown",
        status=metadata.status,
        manifest_version=metadata.manifest_version,
        reason=metadata.reason,
    )


@dataclass(frozen=True)
class PobConfig:
    pob_path: Path
    supported_head: str = SUPPORTED_POB_HEAD

    @property
    def layout(self) -> str:
        return detect_pob_identity(self.pob_path).layout

    @property
    def program_path(self) -> Path:
        return self.pob_path / "src" if self.layout == "source" else self.pob_path

    @property
    def src_path(self) -> Path:
        """Compatibility alias for the directory containing PoB's Lua program."""
        return self.program_path

    @property
    def runtime_path(self) -> Path:
        return self.pob_path / "runtime" if self.layout == "source" else self.pob_path

    @property
    def lua_modules_path(self) -> Path:
        return self.runtime_path / "lua"

    @property
    def lua_dll(self) -> Path:
        return self.runtime_path / "lua51.dll"

    @property
    def headless_wrapper(self) -> Path:
        return pob_headless_wrapper_path()

    @property
    def simplegraphic_def(self) -> Path:
        return pob_simplegraphic_def_path()

    @property
    def bridge_lua(self) -> Path:
        return bridge_lua_path()


def load_config() -> PobConfig:
    raw = (os.environ.get("POB2_PATH") or "").strip()
    return PobConfig(pob_path=Path(raw).resolve() if raw else Path())


@dataclass(frozen=True)
class _PinnedLayoutConfig(PobConfig):
    """A PobConfig whose layout was probed once. Every derived path depends on the layout, and the plain
    property re-reads Launch.lua / manifest.xml on each access."""

    pinned_layout: str = "unknown"

    @property
    def layout(self) -> str:
        return self.pinned_layout


def required_pob_files(config: PobConfig) -> dict[str, Path]:
    """Files supplied by PoB and ExileLens that the headless worker needs."""
    # PERF-01: one layout probe instead of one per path (a dozen per call, per refresh of every status widget).
    config = _PinnedLayoutConfig(
        pob_path=config.pob_path, supported_head=config.supported_head, pinned_layout=config.layout
    )
    return {
        "pob_root": config.pob_path,
        "Launch.lua": config.program_path / "Launch.lua",
        "Modules/Main.lua": config.program_path / "Modules" / "Main.lua",
        "Modules/Build.lua": config.program_path / "Modules" / "Build.lua",
        "Data/ModItem.lua": config.program_path / "Data" / "ModItem.lua",
        "lua51.dll": config.lua_dll,
        "lua/xml.lua": config.lua_modules_path / "xml.lua",
        "ExileLens bridge.lua": config.bridge_lua,
        "ExileLens headless wrapper": config.headless_wrapper,
        "ExileLens SimpleGraphic definitions": config.simplegraphic_def,
    }


_POB_INSTALL_DIRECTORY_NAMES = (
    "Path of Building Community (PoE2)",
    "PathOfBuilding-PoE2",
)


def pob_installation_candidates(environ: Mapping[str, str] | None = None) -> tuple[Path, ...]:
    """Return bounded PoB2 candidates in deterministic preference order.

    This intentionally checks exact paths only. ``POB2_PATH`` is the supported
    custom-location override; the remaining entries cover normal installers and
    common places where a portable archive is extracted without recursively
    walking user folders.
    """
    env = os.environ if environ is None else environ
    candidates: list[Path] = []

    explicit = str(env.get("POB2_PATH") or "").strip()
    if explicit:
        candidates.append(Path(explicit).expanduser())

    standard_name = _POB_INSTALL_DIRECTORY_NAMES[0]
    for variable, suffix in (
        ("APPDATA", standard_name),
        ("LOCALAPPDATA", standard_name),
        ("LOCALAPPDATA", f"Programs/{standard_name}"),
        ("ProgramFiles", standard_name),
        ("ProgramFiles(x86)", standard_name),
    ):
        base = str(env.get(variable) or "").strip()
        if base:
            candidates.append(Path(base) / suffix)

    portable_roots: list[Path] = []
    user_profile = str(env.get("USERPROFILE") or "").strip()
    if user_profile:
        profile = Path(user_profile)
        portable_roots.extend((profile / "Documents", profile, profile / "Downloads", profile / "Desktop"))
    for variable in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
        base = str(env.get(variable) or "").strip()
        if base:
            portable_roots.append(Path(base) / "Documents")

    for root in portable_roots:
        for directory_name in _POB_INSTALL_DIRECTORY_NAMES:
            candidates.append(root / directory_name)

    # Windows paths are case-insensitive. Deduplication also prevents OneDrive
    # aliases from probing the same directory repeatedly.
    unique: list[Path] = []
    seen: set[str] = set()
    for candidate in candidates:
        key = os.path.normcase(os.path.normpath(str(candidate)))
        if key not in seen:
            seen.add(key)
            unique.append(candidate)
    return tuple(unique)


def _is_discoverable_pob2(candidate: Path) -> bool:
    try:
        config = PobConfig(candidate)
        validate_pob_path(config)
        identity = detect_pob_identity(candidate)
    except (OSError, PobPathInvalid, UnsupportedPobRevision):
        return False

    # A missing manifest remains compatible with older PoB2 packages. A
    # manifest that explicitly identifies another repository is stronger
    # evidence and must not make a PoB1/untrusted lookalike auto-selectable.
    if identity.status == "unverified" and "does not match" in identity.reason:
        return False
    try:
        if (candidate / "Path of Building.exe").is_file() and not (
            candidate / "Path of Building-PoE2.exe"
        ).is_file():
            return False
    except OSError:
        return False
    return True


def detect_common_pob_installation(environ: Mapping[str, str] | None = None) -> Path | None:
    """Return the first validated PoB2 installation from the bounded candidates."""
    for candidate in pob_installation_candidates(environ):
        if _is_discoverable_pob2(candidate):
            return candidate
    return None


def _pob_checkout_head(pob_path: Path) -> str | None:
    """The commit of a PoB folder that is itself a git checkout (a developer's pinned clone), else None.

    PB-09: ``git -C`` walks up to any enclosing repository, so a portable PoB inside a folder kept in git (dotfiles,
    a synced profile) used to be refused for that repository's HEAD. And an installed PoB has no git at all: the probe
    only spent up to 10 s per call. Only a folder with its own ``.git`` is asked, and git must agree it is the root.
    """
    if not (pob_path / ".git").exists():
        return None
    try:
        result = subprocess.run(
            ["git", "-C", str(pob_path), "rev-parse", "--show-toplevel", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
            # The frozen app is windowed; without this every probe flashes a console.
            creationflags=0x08000000 if sys.platform == "win32" else 0,
        )
    except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired):
        return None
    lines = result.stdout.strip().splitlines()
    if len(lines) != 2:
        return None
    try:
        if Path(lines[0]).resolve() != pob_path.resolve():
            return None
    except OSError:
        return None
    return lines[1].strip() or None


_untested_version_logged: set[str] = set()


def _note_untested_pob_version(version: str) -> None:
    """An installed PoB has no commit to compare: its manifest version is what says it is not the tested release.

    Logged once per version. Owner decision (N4): such a PoB is never refused; the player is told, without blocking
    anything, by ``pob_version_mismatch_note`` (Overview, Settings and the header while connected; the start error if
    it does not start).
    """
    from exilelens import TESTED_POB_VERSION

    tested = str(TESTED_POB_VERSION or "").strip()
    if not tested or not version or version == "unknown" or version == tested or version in _untested_version_logged:
        return
    _untested_version_logged.add(version)
    _log.warning("pob_version_untested installed=%s tested=%s", version, tested)


def pob_manifest_digest(pob_path: Path | str) -> str:
    """Identifies the installed PoB files: a digest of ``manifest.xml``, which lists every file with its hash.

    PoB's own updater replaces the manifest last, so a new digest means that the new files are all in place.
    Returns "" when it cannot be read (no manifest, or locked right now).
    """
    try:
        return hashlib.sha256((Path(pob_path) / "manifest.xml").read_bytes()).hexdigest()
    except OSError:
        return ""


def validate_pob_path(config: PobConfig) -> dict:
    missing = []
    for label, path in required_pob_files(config).items():
        if not path.exists():
            missing.append(label)
    if missing:
        looks_like_pob = any((config.pob_path / name).exists() for name in ("Data", "Modules", "Assets", "Launch.lua"))
        if looks_like_pob:
            message = (
                "This folder looks like a Path of Building installation, but required runtime files "
                f"could not be found: {', '.join(missing)}"
            )
        else:
            message = (
                "Path of Building files could not be found. Choose the installation folder "
                f"that contains Launch.lua and lua51.dll (missing: {', '.join(missing)})."
            )
        raise PobPathInvalid(message, {"missing": missing, "pob_path": str(config.pob_path), "layout": config.layout})

    head = _pob_checkout_head(config.pob_path)
    if head and head != config.supported_head:
        raise UnsupportedPobRevision(
            f"PoB HEAD {head} is not the tested revision {config.supported_head}",
            {"actual_head": head, "supported_head": config.supported_head},
        )

    version = detect_pob_identity(config.pob_path).version
    _note_untested_pob_version(version)
    return {
        "pob_path": str(config.pob_path),
        "layout": config.layout,
        "program_path": str(config.program_path),
        "runtime_path": str(config.runtime_path),
        "head": head,
        "version": version,
        "supported_head": config.supported_head,
        "bridge_lua": str(config.bridge_lua),
    }


def pob_version_mismatch_note(pob_path: Path | str | None, *, tested_version: str | None = None) -> str:
    """One sentence for a failed PoB start when the installed PoB is not the release ExileLens was tested with.

    Returns "" when the installed version is unknown or equals the tested one, so an unrelated boot failure keeps
    its plain message. Never raises: this only enriches an error that is already being reported.
    """
    from exilelens import TESTED_POB_VERSION

    tested = str(tested_version or TESTED_POB_VERSION or "").strip()
    if not pob_path or not tested:
        return ""
    try:
        installed = detect_pob_identity(pob_path).version
    except Exception:  # noqa: BLE001 - informational enrichment only
        return ""
    if not installed or installed == "unknown" or installed == tested:
        return ""
    return (
        f"Your Path of Building is version {installed}; this ExileLens release was tested with {tested}. "
        "If you updated Path of Building recently, check for an ExileLens update."
    )


def fingerprint_hash(components: dict) -> str:
    payload = json.dumps(components, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()
