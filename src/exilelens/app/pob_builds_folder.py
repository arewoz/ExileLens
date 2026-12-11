"""Where Path of Building 2 saves builds, so the build picker opens there.

PoB saves builds (``Save`` / ``Save As``) as ``.xml`` files in ``<user folder>/Builds/`` unless the user set
"Build save path" in PoB's options (stored as ``<Misc buildPath="..."/>`` in ``Settings.xml``). The user folder is
``Documents/Path of Building (PoE2)/`` for the installed app and the PoB folder itself for a portable or developer
copy (PoB ``Main.lua``). The game's own Build Planner writes ``.build`` files to
``Documents/My Games/Path of Exile 2/BuildPlanner``; those are not PoB builds, and the picker used to open there
once one had been chosen. Only reads the filesystem.
"""

from __future__ import annotations

import os
import xml.etree.ElementTree as ET
from pathlib import Path

POB_USER_FOLDER_NAME = "Path of Building (PoE2)"
GAME_BUILD_PLANNER_SUFFIX = ".build"
_SETTINGS_MAX_BYTES = 4 * 1024 * 1024


def documents_folder() -> Path | None:
    """The user's Documents folder (redirected / OneDrive aware on Windows)."""
    if os.name == "nt":
        try:
            from exilelens.platform.windows.poe2_paths import get_documents_folder

            found = get_documents_folder()
            if found is not None:
                return found
        except (ImportError, OSError, AttributeError, ValueError):
            pass
    home = Path.home()
    return home / "Documents"


def _custom_build_path(settings_xml: Path) -> Path | None:
    """PoB's "Build save path" override, when set and present."""
    try:
        if not settings_xml.is_file() or settings_xml.stat().st_size > _SETTINGS_MAX_BYTES:
            return None
        root = ET.parse(settings_xml).getroot()
    except (ET.ParseError, OSError):
        return None
    for misc in root.iter("Misc"):
        raw = str(misc.get("buildPath") or "").strip()
        if raw and Path(raw).is_dir():
            return Path(raw)
    return None


def pob_builds_folder(pob_path: str = "", *, documents: Path | None = None) -> Path | None:
    """The folder PoB saves builds to, or None when none of the candidates exists."""
    user_folders: list[Path] = []
    docs = documents if documents is not None else documents_folder()
    if docs is not None:
        user_folders.append(docs / POB_USER_FOLDER_NAME)
    if str(pob_path or "").strip():
        user_folders.append(Path(pob_path))  # portable / developer copy keeps user data next to Launch.lua
    for folder in user_folders:
        custom = _custom_build_path(folder / "Settings.xml")
        if custom is not None:
            return custom
    for folder in user_folders:
        builds = folder / "Builds"
        if builds.is_dir():
            return builds
    return None


def is_game_build_planner_file(path: str) -> bool:
    """A Path of Exile 2 Build Planner file (``.build``), not a Path of Building build."""
    return Path(str(path or "")).suffix.lower() == GAME_BUILD_PLANNER_SUFFIX


def build_picker_start_folder(current: str = "", pob_path: str = "", *, documents: Path | None = None) -> str:
    """Folder the build picker opens in.

    The folder of the current build when it is a PoB build (``.xml``) that still exists; otherwise the folder PoB
    saves builds to, so a wrong earlier choice (a game Build Planner file, a deleted file) is not where the picker
    keeps opening.
    """
    raw = str(current or "").strip()
    if raw:
        candidate = Path(raw)
        if candidate.suffix.lower() == ".xml" and candidate.is_file():
            return str(candidate.parent)
    builds = pob_builds_folder(pob_path, documents=documents)
    if builds is not None:
        return str(builds)
    if raw and not is_game_build_planner_file(raw) and Path(raw).parent.is_dir():
        return str(Path(raw).parent)
    return ""
