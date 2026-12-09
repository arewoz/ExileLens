"""The "How ExileLens works with Path of Exile 2" dialog.

Two uses of one page (text in ``exilelens.app.input_notice``):

* first run and after the statement changed: the player confirms it before the keyboard hook, the shortcuts and the
  clipboard features start. **Quit**, Esc and the title-bar close button leave ExileLens without starting them.
* from Settings: the same page, read-only, with a plain **Close**.
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QWidget

from exilelens.app import input_notice
from exilelens.ui.components import make_button
from exilelens.ui.info_dialog import InfoDialog

FULL_PRIVACY = "Full privacy details"


class InputNoticeDialog(InfoDialog):
    max_height_share = 0.92  # a statement the player must confirm should be readable without scrolling where it fits

    def __init__(self, settings=None, *, confirm: bool = False, parent: QWidget | None = None) -> None:
        from exilelens.ui.recovery_actions import open_privacy_details

        super().__init__(
            input_notice.TITLE,
            input_notice.INTRO if confirm else "",
            close_text=input_notice.CONFIRM_LABEL if confirm else "Close",
            link_text=FULL_PRIVACY,
            link_icon="github",
            on_link=open_privacy_details,
            parent=parent,
        )
        self.confirm = bool(confirm)
        for heading, bullets in input_notice.input_notice_sections(settings):
            self.add_section(heading, bullets=bullets)
        self.add_note(input_notice.NON_AFFILIATION_NOTICE)
        self.quit_button = None
        if self.confirm:
            self.quit_button = make_button(input_notice.QUIT_LABEL, "secondary", compact=True)
            self.quit_button.setAutoDefault(False)
            self.quit_button.clicked.connect(self.reject)
            footer = self._footer.layout()
            footer.insertWidget(footer.indexOf(self.close_button), self.quit_button, 0, Qt.AlignmentFlag.AlignVCenter)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        if self.confirm:
            # Enter must not confirm a statement nobody read: nothing is focused until the player chooses.
            self.close_button.setDefault(False)
            self.close_button.setAutoDefault(False)
            self.close_button.clearFocus()
            self.setFocus(Qt.FocusReason.OtherFocusReason)


def confirm_input_notice(settings, parent: QWidget | None = None) -> bool:
    """Show the statement and return whether the player confirmed it. Saves nothing."""
    return InputNoticeDialog(settings, confirm=True, parent=parent).exec() == QDialog.DialogCode.Accepted


def open_input_notice(settings, parent: QWidget | None = None) -> None:
    InputNoticeDialog(settings, confirm=False, parent=parent).exec()
