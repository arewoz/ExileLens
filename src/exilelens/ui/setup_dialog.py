from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import QFileDialog, QMessageBox, QWidget


def pick_build_file(current: str = "", *, pob_path: str = "") -> str:
    """Ask for a PoB build file; returns "" when cancelled or when the choice is not a PoB build.

    Opens in the current build's folder only while that is a PoB build that exists, otherwise in the folder Path of
    Building saves builds to. A file that is not a PoB build (e.g. the game's Build Planner ``.build``) is explained
    here, for every caller, instead of failing later in the load.
    """
    from exilelens.app.pob_builds_folder import build_picker_start_folder
    from exilelens.app.setup_status import check_build_file

    start = build_picker_start_folder(current, pob_path)
    path, _ = QFileDialog.getOpenFileName(
        None,
        "Select Path of Building 2 build XML",
        start,
        "PoB Build (*.xml);;All Files (*)",
    )
    if not path:
        return ""
    check = check_build_file(path)
    if not check.ok:
        QMessageBox.warning(None, "Build file", check.detail or check.text())
        return ""
    return path


def pick_pob_directory(current: str = "") -> str:
    path = QFileDialog.getExistingDirectory(
        None,
        "Select Path of Building Community (PoE2) installation",
        current or "",
    )
    return path or ""
