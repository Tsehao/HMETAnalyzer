"""Process-wide "which part of the page is showing" hint for onboarding tours.

A page can show a panel that has its own tour (the Overview page's Data
management drawer).  Its view-model calls
``guide_context().set_context("overview", "overview.data_manager")`` when the
panel opens and ``set_context("overview", "")`` when it closes.  The guide
controller then treats the panel as the page being visited: the panel's tour
opens on first use, and the page's own tour waits until the panel closes.
"""

from __future__ import annotations

from PySide6.QtCore import QObject, Signal


class GuideContext(QObject):
    # (shell page key, tour key now showing on that page or "")
    changed = Signal(str, str)

    def __init__(self) -> None:
        super().__init__()
        self._contexts: dict[str, str] = {}

    def set_context(self, page_key: str, tour_key: str) -> None:
        page, tour = str(page_key or ""), str(tour_key or "")
        if not page or self._contexts.get(page, "") == tour:
            return
        if tour:
            self._contexts[page] = tour
        else:
            self._contexts.pop(page, None)
        self.changed.emit(page, tour)

    def context_for(self, page_key: str) -> str:
        return self._contexts.get(str(page_key or ""), "")

    def resolve(self, page_key: str) -> str:
        """The tour key for ``page_key``: the open panel's tour, else the page's own."""
        return self.context_for(page_key) or str(page_key or "")


_CONTEXT: GuideContext | None = None


def guide_context() -> GuideContext:
    global _CONTEXT
    if _CONTEXT is None:
        _CONTEXT = GuideContext()
    return _CONTEXT
