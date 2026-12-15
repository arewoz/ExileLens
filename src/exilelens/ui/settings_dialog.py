from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtGui import QCloseEvent, QMoveEvent, QResizeEvent, QShowEvent
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from exilelens.branding import app_icon, window_title
from exilelens.app.settings import AppSettings, save_settings
from exilelens.config import PobConfig, validate_pob_path
from exilelens.pob_discovery import detect_common_pob_installation
from exilelens.engine import Engine
from exilelens.ui.managed_window import clamp_window_to_screen, recover_window_geometry


class _GeometryLockedDialog(QDialog):
    """Root cause fix: moveEvent previously allowed implicit size growth on DPI clamp."""

    def __init__(self, settings: AppSettings, *, prefix: str = "settings_dialog", parent=None) -> None:
        super().__init__(parent)
        self._settings = settings
        self._prefix = prefix
        self._locked_size = QSize()
        # Top-level dialogs do not reliably inherit QApplication's icon on Windows.
        # Set the canonical icon explicitly so Setup never falls back to Qt's default.
        if (icon := app_icon()) is not None:
            self.setWindowIcon(icon)
        flags = self.windowFlags()
        flags |= Qt.WindowType.Window | Qt.WindowType.WindowCloseButtonHint
        self.setWindowFlags(flags)


    def _center_on_primary_screen(self) -> None:
        screen = QApplication.primaryScreen()
        if screen is None:
            return
        frame = self.frameGeometry()
        frame.moveCenter(screen.availableGeometry().center())
        self.move(frame.topLeft())

    def showEvent(self, event: QShowEvent) -> None:  # noqa: N802
        super().showEvent(event)
        recover_window_geometry(self, cap_size=True)
        self.raise_()
        self.activateWindow()

    def restore_geometry(self) -> None:
        width = int(getattr(self._settings, f"{self._prefix}_width", 560) or 560)
        height = int(getattr(self._settings, f"{self._prefix}_height", 420) or 420)
        self.resize(max(width, self.minimumWidth()), max(height, self.minimumHeight()))
        self._locked_size = self.size()
        x = getattr(self._settings, f"{self._prefix}_x", None)
        y = getattr(self._settings, f"{self._prefix}_y", None)
        if x is not None and y is not None:
            self.move(int(x), int(y))
        else:
            self._center_on_primary_screen()
        clamp_window_to_screen(self)

    def persist_geometry(self) -> None:
        geo = self.geometry()
        setattr(self._settings, f"{self._prefix}_x", geo.x())
        setattr(self._settings, f"{self._prefix}_y", geo.y())
        setattr(self._settings, f"{self._prefix}_width", geo.width())
        setattr(self._settings, f"{self._prefix}_height", geo.height())

    def moveEvent(self, event: QMoveEvent) -> None:  # noqa: N802
        super().moveEvent(event)
        if self._locked_size.isValid() and self.size() != self._locked_size:
            self.resize(self._locked_size)
        clamp_window_to_screen(self)

    def resizeEvent(self, event: QResizeEvent) -> None:  # noqa: N802
        super().resizeEvent(event)
        if not self._locked_size.isValid() or self._locked_size.isEmpty():
            self._locked_size = event.size()
        elif self.isVisible() and event.size() != self._locked_size:
            if event.spontaneous():
                self._locked_size = event.size()

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802
        self.persist_geometry()
        super().closeEvent(event)


@dataclass(frozen=True)
class _ProbeResult:
    ok: bool
    text: str
    #: The resolved folder a worker was started from; empty when none was.
    verified_pob_path: str = ""


class _EngineProbe:
    """One connection test: boots a worker of its own in ``pob_path``, loads ``build_path`` when given, and stops it.

    Runs on its own thread and is deliberately not a Qt object: it knows nothing about the dialog, which polls ``result``.
    So the dialog can be closed or deleted at any moment; ``cancel`` then stops the worker at once.
    """

    def __init__(self, pob_path: str, build_path: str = "") -> None:
        self.result: _ProbeResult | None = None
        self._pob_path = pob_path
        self._build_path = build_path
        self._engine: Engine | None = None
        self._cancelled = False
        threading.Thread(target=self._run, name="exilelens-setup-test", daemon=True).start()

    def cancel(self) -> None:
        self._cancelled = True
        if self._engine is not None:
            self._engine.kill()

    def _run(self) -> None:
        try:
            self.result = self._test_build() if self._build_path else self._test_pob()
        except Exception as exc:  # noqa: BLE001 - shown in the dialog
            self.result = _ProbeResult(False, f"{'Build' if self._build_path else 'PoB'} error: {exc}")

    def _start_engine(self, config: PobConfig) -> Engine:
        self._engine = engine = Engine(config, use_subprocess=True)
        if self._cancelled:
            engine.kill()  # cancelled before there was an engine to kill: it then refuses to start
        return engine

    def _test_pob(self) -> _ProbeResult:
        from exilelens.config import detect_pob_identity

        config = PobConfig(pob_path=Path(self._pob_path))
        info = validate_pob_path(config)
        with self._start_engine(config) as engine:
            engine.ping()
        pob_identity = detect_pob_identity(config.pob_path)
        revision = info.get("head")
        revision_text = f"revision {revision[:8]}" if revision else f"{info['layout']} layout"
        version_text = f"v{pob_identity.version}" if pob_identity.status == "verified" else "version unverified"
        return _ProbeResult(
            True, f"PoB engine ready — {version_text} — {revision_text}", str(config.pob_path.resolve())
        )

    def _test_build(self) -> _ProbeResult:
        config = PobConfig(pob_path=Path(self._pob_path))
        validate_pob_path(config)
        with self._start_engine(config) as engine:
            result = engine.load_build(self._build_path)
        name = (result.get("build") or {}).get("name") or Path(self._build_path).stem
        return _ProbeResult(True, f"Build loaded: {name}", str(config.pob_path.resolve()))


class SetupDialog(_GeometryLockedDialog):
    """First-run setup: PoB path + build file."""

    def __init__(self, settings: AppSettings, parent=None) -> None:
        super().__init__(settings, prefix="settings_dialog", parent=parent)
        self.settings = settings
        self._verified_pob_path = ""
        self._probe: _EngineProbe | None = None
        self._probe_done: Callable[[_ProbeResult], None] = lambda _result: None
        self._probe_timer = QTimer(self)
        self._probe_timer.setInterval(50)
        self._probe_timer.timeout.connect(self._poll_probe)
        self.setWindowTitle(window_title("Setup"))
        self.setMinimumSize(480, 360)
        self.restore_geometry()

        content = QWidget()
        layout = QVBoxLayout(content)
        layout.addWidget(QLabel("Configure your Path of Building Community (PoE2) installation and build file."))

        form = QFormLayout()
        detected = detect_common_pob_installation() if not settings.pob_path else None
        self._pob_edit = QLineEdit(settings.pob_path or (str(detected) if detected else ""))
        pob_row = QHBoxLayout()
        pob_row.addWidget(self._pob_edit)
        pob_browse = QPushButton("Browse…")
        pob_browse.clicked.connect(self._browse_pob)
        pob_test = QPushButton("Test")
        pob_test.clicked.connect(lambda: self._test_pob())
        pob_row.addWidget(pob_browse)
        pob_row.addWidget(pob_test)
        form.addRow("Path of Building installation:", pob_row)

        self._build_edit = QLineEdit(settings.build_path)
        build_row = QHBoxLayout()
        build_row.addWidget(self._build_edit)
        build_browse = QPushButton("Browse…")
        build_browse.clicked.connect(self._browse_build)
        build_test = QPushButton("Load")
        build_test.clicked.connect(self._test_build)
        build_row.addWidget(build_browse)
        build_row.addWidget(build_test)
        form.addRow("Build XML:", build_row)

        if detected:
            initial_status = "Path of Building detected automatically. Use Browse… to choose a different folder."
        elif not settings.pob_path:
            initial_status = (
                "Path of Building was not detected automatically (or several installations were found). "
                "Use Browse… to select its installation folder."
            )
        else:
            initial_status = ""
        self._status = QLabel(initial_status)
        form.addRow("Status:", self._status)
        layout.addLayout(form)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(content)

        root = QVBoxLayout(self)
        root.addWidget(scroll, 1)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)
        #: Off while a connection test runs: it is about what these show now. Cancel stays available.
        self._locked_during_test = (
            self._pob_edit, pob_browse, pob_test, self._build_edit, build_browse, build_test,
            buttons.button(QDialogButtonBox.StandardButton.Ok),
        )

    def _browse_pob(self) -> None:
        from exilelens.ui.setup_dialog import pick_pob_directory

        path = pick_pob_directory(self._pob_edit.text())
        if path:
            self._pob_edit.setText(path)
            from exilelens.app.setup_status import check_pob_folder

            self._status.setText(check_pob_folder(path).text())

    def _browse_build(self) -> None:
        from exilelens.ui.setup_dialog import pick_build_file

        path = pick_build_file(self._build_edit.text(), pob_path=self._pob_edit.text().strip())
        if path:
            self._build_edit.setText(path)

    # --- connection test (off the GUI thread) -------------------------------------------------------------------------

    def _start_probe(self, probe: _EngineProbe, done: Callable[[_ProbeResult], None]) -> None:
        self._probe = probe
        self._probe_done = done
        self._status.setText("Testing… this can take a few seconds.")
        self._set_testing(True)
        self._probe_timer.start()

    def _set_testing(self, testing: bool) -> None:
        for widget in self._locked_during_test:
            widget.setEnabled(not testing)

    def _poll_probe(self) -> None:
        probe = self._probe
        if probe is None or probe.result is None:
            return
        result, done = probe.result, self._probe_done
        self._stop_probe()
        self._status.setText(result.text)
        done(result)

    def _stop_probe(self) -> None:
        self._probe_timer.stop()
        probe, self._probe = self._probe, None
        if probe is not None:
            probe.cancel()  # does nothing to a test that has finished
            self._set_testing(False)

    def done(self, result: int) -> None:
        """OK, Cancel and the close button all end here: a running test is stopped and its result dropped."""
        self._stop_probe()
        super().done(result)

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802
        self._stop_probe()
        super().closeEvent(event)

    def _test_pob(self, then: Callable[[bool], None] | None = None) -> None:
        def tested(result: _ProbeResult) -> None:
            self._verified_pob_path = result.verified_pob_path
            if then is not None:
                then(result.ok)

        self._start_probe(_EngineProbe(self._pob_edit.text().strip()), tested)

    def _test_build(self) -> None:
        build_path = self._build_edit.text().strip()
        if not build_path:
            self._status.setText("Select a build file first.")
            return

        def tested(result: _ProbeResult) -> None:
            if result.ok:
                self._verified_pob_path = result.verified_pob_path

        self._start_probe(_EngineProbe(self._pob_edit.text().strip(), build_path), tested)

    def _accept(self) -> None:
        pob = self._pob_edit.text().strip()
        build = self._build_edit.text().strip()
        if not pob or not build:
            QMessageBox.warning(self, "Setup", "Both PoB path and build file are required.")
            return
        if self._verified_pob_path == str(Path(pob).resolve()):
            self._finish_accept(pob, build)
            return

        def tested(ok: bool) -> None:
            if ok:
                self._finish_accept(pob, build)
                return
            QMessageBox.warning(
                self,
                "Setup",
                "Path of Building could not start. Choose the installation folder containing Launch.lua and lua51.dll.",
            )

        self._test_pob(tested)

    def _finish_accept(self, pob: str, build: str) -> None:
        from exilelens.app.setup_status import check_build_file

        build_check = check_build_file(build)
        if not build_check.ok:
            QMessageBox.warning(self, "Setup", build_check.detail)
            return
        self.settings.pob_path = pob
        self.settings.build_path = build
        # Legacy dialog remains available to integrations, but completion uses the
        # versioned onboarding marker rather than implying a merely configured path
        # is a ready runtime/build.
        from exilelens.app.settings import complete_onboarding
        complete_onboarding(self.settings)
        self.persist_geometry()
        self.accept()
