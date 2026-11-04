"""Small, bounded static paint layers for standalone timeline widgets."""

from __future__ import annotations

from collections.abc import Callable, Hashable

from PySide6.QtCore import Qt
from PySide6.QtGui import QPainter, QPixmap
from PySide6.QtWidgets import QWidget

_MAX_PIXMAP_BYTES = 24 * 1024 * 1024


class StaticTimelinePixmap:
    """Keep at most one device-pixel-ratio-aware static layer per widget."""

    def __init__(self) -> None:
        self._pixmap: QPixmap | None = None
        self._signature: tuple[Hashable, ...] | None = None

    def invalidate(self) -> None:
        self._pixmap = None
        self._signature = None

    def draw(
        self,
        widget: QWidget,
        painter: QPainter,
        render_static: Callable[[QPainter], None],
        *,
        extra_signature: tuple[Hashable, ...] = (),
    ) -> bool:
        """Draw the cached layer, building it once when its inputs change.

        Returns ``True`` when a pixmap was used. Very large high-DPI widgets
        paint directly so a resize cannot grow this cache beyond its budget.
        """
        width, height = max(0, widget.width()), max(0, widget.height())
        dpr = max(0.1, float(widget.devicePixelRatioF()))
        signature: tuple[Hashable, ...] = (
            width,
            height,
            dpr,
            widget.font().key(),
            int(widget.palette().cacheKey()),
            widget.styleSheet(),
            *extra_signature,
        )

        if self._pixmap is not None and signature == self._signature:
            painter.drawPixmap(0, 0, self._pixmap)
            return True

        self.invalidate()
        pixel_width = max(1, round(width * dpr))
        pixel_height = max(1, round(height * dpr))
        if pixel_width * pixel_height * 4 > _MAX_PIXMAP_BYTES:
            render_static(painter)
            return False

        pixmap = QPixmap(pixel_width, pixel_height)
        if pixmap.isNull():
            render_static(painter)
            return False
        pixmap.setDevicePixelRatio(dpr)
        pixmap.fill(Qt.GlobalColor.transparent)
        cache_painter = QPainter(pixmap)
        if not cache_painter.isActive():
            render_static(painter)
            return False
        cache_painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        try:
            render_static(cache_painter)
        finally:
            cache_painter.end()
        self._pixmap = pixmap
        self._signature = signature
        painter.drawPixmap(0, 0, pixmap)
        return True
