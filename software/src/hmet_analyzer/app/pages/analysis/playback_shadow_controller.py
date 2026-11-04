"""Temporarily suspend page-card drop shadows during video playback."""

from __future__ import annotations

import weakref

from PySide6.QtWidgets import QGraphicsDropShadowEffect, QWidget


class PlaybackShadowController:
    """Disable page-local drop shadows while playing and restore exact states."""

    def __init__(self, page: QWidget) -> None:
        self._page_ref = weakref.ref(page)
        self._suspended = False
        self._snapshots: list[
            tuple[weakref.ReferenceType[QWidget], QGraphicsDropShadowEffect, bool]
        ] = []

    def set_playing(self, playing: bool) -> None:
        if playing:
            self._suspend()
        else:
            self.restore()

    def _suspend(self) -> None:
        if self._suspended:
            return
        page = self._page_ref()
        if page is None:
            return

        snapshots: list[
            tuple[weakref.ReferenceType[QWidget], QGraphicsDropShadowEffect, bool]
        ] = []
        try:
            page_window = page.window()
            widgets = (page, *page.findChildren(QWidget))
        except RuntimeError:
            return
        for widget in widgets:
            try:
                # Child popup/dialog surfaces may be parented to the page but
                # own separate top-level windows and retain their own effects.
                if widget.window() is not page_window:
                    continue
                effect = widget.graphicsEffect()
                if not isinstance(effect, QGraphicsDropShadowEffect):
                    continue
                enabled = bool(effect.isEnabled())
                snapshots.append((weakref.ref(widget), effect, enabled))
                if enabled:
                    effect.setEnabled(False)
            except RuntimeError:
                # A page child can be deleted while Qt is delivering a state
                # change. Ignore only that dead wrapper and keep processing.
                continue
        self._snapshots = snapshots
        self._suspended = True

    def restore(self) -> None:
        if not self._suspended:
            return
        snapshots, self._snapshots = self._snapshots, []
        self._suspended = False
        for widget_ref, effect, enabled in snapshots:
            if widget_ref() is None:
                continue
            try:
                effect.setEnabled(enabled)
            except RuntimeError:
                # The child or its effect was deleted while playback ran.
                continue
