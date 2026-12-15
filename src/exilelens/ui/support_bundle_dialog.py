"""Review dialog before exporting a local support bundle, or before sending it to the developer."""

from __future__ import annotations

from PySide6.QtWidgets import QDialog, QDialogButtonBox, QLabel, QVBoxLayout

_INCLUDED = (
    "Included:\n"
    "• Extended diagnostic summary (versions, health, update status)\n"
    "• Sanitized diagnostic event history\n"
    "• Optional reproduction notes you entered\n"
    "• Sanitized tail of the application log\n\n"
)

EXPORT_TEXT = (
    "This ZIP stays on your computer until you choose to share it.\n\n"
    + _INCLUDED
    + "Not included: clipboard text, build XML, raw paths, tokens, or automatic uploads."
)

SEND_TEXT = (
    "This sends the support package once, now, to the ExileLens developer through the ExileLens service. "
    "It arrives as a file in the developer's private Discord channel, with the start of your note. "
    "On a busy day the service keeps the package until it can pass it on, for 7 days at most.\n\n"
    + _INCLUDED
    + "Not included: clipboard text, build XML, raw paths or tokens. Paths and user names in the log are removed "
    "before sending. Keep anything private out of your note."
)


class SupportBundleReviewDialog(QDialog):
    def __init__(self, parent=None, *, send: bool = False) -> None:
        super().__init__(parent)
        self.setWindowTitle("Send to developer" if send else "Export Support Bundle")
        layout = QVBoxLayout(self)
        body = QLabel(SEND_TEXT if send else EXPORT_TEXT)
        body.setWordWrap(True)
        layout.addWidget(body)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        if send:
            buttons.addButton("Send", QDialogButtonBox.ButtonRole.AcceptRole)
        else:
            buttons.addButton(QDialogButtonBox.StandardButton.Save)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
