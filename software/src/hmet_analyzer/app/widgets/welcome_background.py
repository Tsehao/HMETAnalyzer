"""Responsive painted background for the HMET Welcome page strictly matching Penpot."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QPainter,
    QPixmap,
)
from PySide6.QtWidgets import QWidget

from hmet_analyzer.app.widgets.resize_scheduler import (
    is_interactive_resize_active,
    register_resize_sensitive_widget,
)

_HUD_ASSET = Path(__file__).resolve().parents[1] / "assets" / "hud_graphics.png"
_GLASSES_ASSET = Path(__file__).resolve().parents[1] / "assets" / "glasses.png"


class WelcomeBackground(QWidget):
    """Paint the warm, modern Welcome surface with high-tech HUD & glasses artwork."""

    DESIGN_WIDTH = 1440.0
    DESIGN_HEIGHT = 900.0

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("welcomeBackground")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._hud_pixmap = QPixmap(str(_HUD_ASSET)) if _HUD_ASSET.exists() else QPixmap()
        self._glasses_pixmap = QPixmap(str(_GLASSES_ASSET)) if _GLASSES_ASSET.exists() else QPixmap()
        register_resize_sensitive_widget(self)

    def paintEvent(self, event) -> None:  # noqa: N802
        del event
        if self.width() <= 0 or self.height() <= 0:
            return

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(
            QPainter.RenderHint.SmoothPixmapTransform,
            not is_interactive_resize_active(),
        )
        # The flat warm canvas covers the whole widget so the centered
        # artwork canvas below blends into it without visible seams.
        self._paint_base(painter)
        # One uniform scale (min of the X/Y fits) keeps the HUD/glasses
        # artwork distortion-free at any window shape; independent X/Y
        # factors used to squash it vertically on wide, short windows.
        scale = min(
            self.width() / self.DESIGN_WIDTH,
            self.height() / self.DESIGN_HEIGHT,
        )
        painter.save()
        painter.translate(
            (self.width() - self.DESIGN_WIDTH * scale) / 2.0,
            (self.height() - self.DESIGN_HEIGHT * scale) / 2.0,
        )
        painter.scale(scale, scale)
        self._paint_visual_elements(painter)
        painter.restore()

    def _paint_base(self, painter: QPainter) -> None:
        # Base #FAF8F7 warm neutral canvas matching Penpot (flat: every
        # gradient stop shares this single colour).
        painter.fillRect(self.rect(), QColor("#FAF8F7"))

    def _paint_visual_elements(self, painter: QPainter) -> None:
        # HUD Analysis diagram (x: 371, y: 237, w: 982, h: 655 in Penpot 1440x900)
        if not self._hud_pixmap.isNull():
            hud_rect = QRectF(371.0, 237.0, 982.0, 655.0)
            painter.drawPixmap(hud_rect.toRect(), self._hud_pixmap)

        # Smart Glasses rendering (x: 642, y: 15, w: 610, h: 304 in Penpot 1440x900)
        if not self._glasses_pixmap.isNull():
            glasses_rect = QRectF(642.0, 15.0, 610.0, 304.0)
            painter.drawPixmap(glasses_rect.toRect(), self._glasses_pixmap)
