"""Keeping a managed window on the screen ends, also when the system does not put it where it was asked to go."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QSize
from PySide6.QtWidgets import QApplication

from exilelens.ui.managed_window import ManagedToolWindow

pytestmark = pytest.mark.itemcheck


@pytest.fixture(scope="module")
def app() -> QApplication:
    return QApplication.instance() or QApplication([])


class _MisplacedWindow(ManagedToolWindow):
    """Every move lands one or two pixels past the place asked for, so the position never settles."""

    def __init__(self) -> None:
        super().__init__(minimum_size=QSize(300, 200))
        self.moves = 0

    def move(self, x: int, y: int) -> None:
        self.moves += 1
        super().move(x + 1 + self.moves % 2, y)


def _show(window: ManagedToolWindow, app: QApplication) -> None:
    window.resizable = True
    window.resize(400, 300)
    window.show()
    app.processEvents()


def test_a_window_the_system_keeps_misplacing_does_not_move_forever(app, monkeypatch) -> None:
    errors: list[str] = []
    monkeypatch.setattr("sys.excepthook", lambda kind, *_: errors.append(kind.__name__))
    window = _MisplacedWindow()
    _show(window, app)
    window.moves = 0

    window.move(20_000, 100)
    app.processEvents()

    assert errors == []
    assert window.moves <= 6
    assert window.screen().availableGeometry().intersects(window.frameGeometry())
    window.hide()


@pytest.mark.parametrize("target", [(20_000, 100), (-20_000, 100), (100, 20_000), (100, -20_000)])
def test_a_window_moved_off_the_screen_comes_back_every_time(app, target) -> None:
    window = ManagedToolWindow(minimum_size=QSize(300, 200))
    _show(window, app)
    for _ in range(2):  # the guard is released after each correction
        window.move(*target)
        app.processEvents()
        assert window.screen().availableGeometry().contains(window.frameGeometry())
    window.hide()
