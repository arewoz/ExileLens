"""What ExileLens reads and what it sends to the game, in the words the player confirms (no Qt).

Shown once before the keyboard hook, the shortcuts and the clipboard features start (ui/input_notice_dialog.py), and
again on request from Settings. Every sentence here describes what the code does today; change the code and this text
together, and bump ``settings.INPUT_NOTICE_VERSION`` so the player sees the new statement.
"""

from __future__ import annotations

from typing import Any

from exilelens.platform.windows.hotkey_binding import hotkey_display

NON_AFFILIATION_NOTICE = "This product isn't affiliated with or endorsed by Grinding Gear Games in any way."

TITLE = "How ExileLens works with Path of Exile 2"
INTRO = "ExileLens reads an item only when you ask it to. Please read this once before it starts."
CONFIRM_LABEL = "I understand, start ExileLens"
QUIT_LABEL = "Quit"
SETTINGS_LINK = "What ExileLens reads"


def _chord(settings: Any, field: str, fallback: str) -> str:
    return hotkey_display(str(getattr(settings, field, "") or "")) or fallback


def input_notice_sections(settings: Any = None) -> list[tuple[str, tuple[str, ...]]]:
    """(heading, bullets) for the dialog and for Settings."""
    item_check = _chord(settings, "price_check_hotkey", "Shift + C")
    copied = _chord(settings, "copied_item_hotkey", "Alt + Shift + C")
    automatic = bool(getattr(settings, "passive_clipboard_capture", False))
    return [
        (
            f"Item Check ({item_check})",
            (
                "Works only while Path of Exile 2 is the active window.",
                "One press sends one Ctrl+C to the game, so the game copies the item under your cursor. "
                "ExileLens then reads the clipboard once.",
                "To notice the shortcut, ExileLens uses a Windows keyboard hook while it runs. Other keys are "
                "not recorded, stored or sent anywhere.",
            ),
        ),
        (
            f"Check copied item ({copied})",
            (
                "For Copy Item on the trade site: one press reads the clipboard once, in any window.",
                "Nothing is sent to the game.",
            ),
        ),
        (
            "Automatic checks of copied items",
            (
                ("On: ExileLens reads the clipboard each time it changes and checks it if it is an item. "
                 "You can turn this off in Settings."
                 if automatic else
                 "Off. You can turn this on in Settings; ExileLens then reads the clipboard each time it changes."),
            ),
        ),
        (
            "What ExileLens does not do",
            (
                "It does not read the game's memory, screen or log files.",
                "It does not click, move items or type for you. The one Ctrl+C per Item Check press is the only "
                "input it sends.",
                "It does not contact the trade site or use your Path of Exile account.",
                "Items are evaluated on this PC with Path of Building.",
            ),
        ),
    ]


def input_notice_text(settings: Any = None) -> str:
    """Plain text of the whole notice (tests, diagnostics)."""
    lines = [TITLE, "", INTRO]
    for heading, bullets in input_notice_sections(settings):
        lines += ["", heading, *[f"- {bullet}" for bullet in bullets]]
    lines += ["", NON_AFFILIATION_NOTICE]
    return "\n".join(lines)
