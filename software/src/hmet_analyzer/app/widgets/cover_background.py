"""Reusable aspect-fill painted background surface."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QPoint, QRect, QRectF, QSize
from PySide6.QtGui import QPainter, QPixmap
from PySide6.QtWidgets import QWidget

from hmet_analyzer.app.widgets.resize_scheduler import (
    is_interactive_resize_active,
    register_resize_sensitive_widget,
)

DEFAULT_BACKGROUND = (
    Path(__file__).resolve().parents[1] / "assets" / "create_project_bg.png"
)


class CoverBackground(QWidget):
    """Paint an image with top-centred cover cropping and no distortion."""

    def __init__(
        self,
        image_path: Path | str = DEFAULT_BACKGROUND,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("coverBackground")
        self._pixmap = QPixmap(str(image_path))
        register_resize_sensitive_widget(self)

    @staticmethod
    def cover_source_rect(image: QSize, target: QSize) -> QRectF:
        if image.isEmpty() or target.isEmpty():
            return QRectF()
        image_ratio = image.width() / image.height()
        target_ratio = target.width() / target.height()
        if image_ratio > target_ratio:
            source_width = image.height() * target_ratio
            left = (image.width() - source_width) / 2.0
            return QRectF(left, 0.0, source_width, float(image.height()))
        source_height = image.width() / target_ratio
        return QRectF(0.0, 0.0, float(image.width()), source_height)

    @classmethod
    def source_rect_for_section(
        cls, image: QSize, target: QSize, section: QRect
    ) -> QRectF:
        """Return source pixels for one section of a shared cover image."""
        source = cls.cover_source_rect(image, target)
        if source.isEmpty() or target.isEmpty():
            return QRectF()
        return QRectF(
            source.left() + source.width() * section.x() / target.width(),
            source.top() + source.height() * section.y() / target.height(),
            source.width() * section.width() / target.width(),
            source.height() * section.height() / target.height(),
        )

    def _shared_background_host(self) -> QWidget | None:
        if not self.property("sharedCoverBackground"):
            return None
        ancestor = self.parentWidget()
        while ancestor is not None:
            if ancestor.objectName() == "appCentralWidget":
                return ancestor
            ancestor = ancestor.parentWidget()
        return None

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        if not self._pixmap.isNull():
            painter.setRenderHint(
                QPainter.RenderHint.SmoothPixmapTransform,
                not is_interactive_resize_active(),
            )
            host = self._shared_background_host()
            if host is not None:
                section = QRect(self.mapTo(host, QPoint(0, 0)), self.size())
                source = self.source_rect_for_section(
                    self._pixmap.size(), host.size(), section
                )
            else:
                source = self.cover_source_rect(self._pixmap.size(), self.size())
            painter.drawPixmap(
                QRectF(self.rect()),
                self._pixmap,
                source,
            )
        super().paintEvent(event)
