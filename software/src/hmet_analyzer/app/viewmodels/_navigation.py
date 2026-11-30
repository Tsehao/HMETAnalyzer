"""Process-wide request to switch the shell to another page.

View-models (guard hint "Go to …" buttons) emit ``page_navigator().requested``
with a shell page key (``ShellController.currentKey`` values, e.g. ``"events"``).
The main window / UI sandbox connects it to ``ShellController.activate``.
"""

from __future__ import annotations

from PySide6.QtCore import QObject, Signal


class PageNavigator(QObject):
    requested = Signal(str)


_NAVIGATOR: PageNavigator | None = None


def page_navigator() -> PageNavigator:
    global _NAVIGATOR
    if _NAVIGATOR is None:
        _NAVIGATOR = PageNavigator()
    return _NAVIGATOR
