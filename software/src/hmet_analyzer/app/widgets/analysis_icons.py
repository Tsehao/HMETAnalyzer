"""Flat line icons used by the Page4 analysis shell.

The Penpot navigation uses small, single-colour outline marks rather than the
large illustrated PNG assets used by the project-creation surfaces.  Keeping
these marks as deterministic Qt painting makes their size and active-state
colour consistent across the dock, summary metrics, and toolbar controls.
"""

from __future__ import annotations

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QWidget


def _draw_icon(painter: QPainter, kind: str, color: QColor) -> None:
    """Paint one 24 px analysis glyph at the painter's current origin."""
    pen = QPen(color, 1.7)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)

    if kind == "folder":
        path = QPainterPath()
        path.moveTo(3.5, 7.5)
        path.lineTo(3.5, 5.5)
        path.quadTo(3.5, 4.0, 5.2, 4.0)
        path.lineTo(9.2, 4.0)
        path.lineTo(11.2, 6.5)
        path.lineTo(18.8, 6.5)
        path.quadTo(20.5, 6.5, 20.5, 8.2)
        path.lineTo(20.5, 17.5)
        path.quadTo(20.5, 19.5, 18.5, 19.5)
        path.lineTo(5.5, 19.5)
        path.quadTo(3.5, 19.5, 3.5, 17.5)
        path.closeSubpath()
        painter.drawPath(path)
        return

    if kind == "document":
        path = QPainterPath()
        path.moveTo(6.0, 3.5)
        path.lineTo(14.0, 3.5)
        path.lineTo(19.0, 8.5)
        path.lineTo(19.0, 20.5)
        path.lineTo(6.0, 20.5)
        path.closeSubpath()
        painter.drawPath(path)
        painter.drawLine(14.0, 3.5, 14.0, 8.5)
        painter.drawLine(14.0, 8.5, 19.0, 8.5)
        painter.drawLine(9.0, 12.5, 16.0, 12.5)
        painter.drawLine(9.0, 16.0, 16.0, 16.0)
        return

    if kind == "wave":
        path = QPainterPath()
        path.moveTo(2.5, 13.0)
        path.lineTo(6.5, 13.0)
        path.lineTo(8.2, 8.0)
        path.lineTo(10.6, 17.0)
        path.lineTo(13.5, 5.0)
        path.lineTo(16.0, 13.0)
        path.lineTo(21.5, 13.0)
        painter.drawPath(path)
        return

    if kind == "sync":
        # Two compact circular arrows communicate bidirectional camera/time
        # alignment without depending on a platform font or emoji glyph.
        upper = QPainterPath()
        upper.moveTo(4.0, 10.0)
        upper.cubicTo(5.0, 5.0, 9.0, 3.5, 13.0, 4.0)
        upper.cubicTo(16.5, 4.4, 19.0, 6.2, 20.0, 9.0)
        painter.drawPath(upper)
        painter.drawLine(16.5, 6.0, 20.0, 9.0)
        painter.drawLine(16.0, 10.0, 20.0, 9.0)
        lower = QPainterPath()
        lower.moveTo(20.0, 14.0)
        lower.cubicTo(19.0, 19.0, 15.0, 20.5, 11.0, 20.0)
        lower.cubicTo(7.5, 19.6, 5.0, 17.8, 4.0, 15.0)
        painter.drawPath(lower)
        painter.drawLine(7.5, 18.0, 4.0, 15.0)
        painter.drawLine(8.0, 14.0, 4.0, 15.0)
        return

    if kind == "eye":
        path = QPainterPath()
        path.moveTo(2.5, 12.0)
        path.quadTo(12.0, 3.2, 21.5, 12.0)
        path.quadTo(12.0, 20.8, 2.5, 12.0)
        painter.drawPath(path)
        painter.drawEllipse(9.2, 9.2, 5.6, 5.6)
        return

    if kind == "target":
        painter.drawEllipse(5.0, 5.0, 14.0, 14.0)
        painter.drawEllipse(10.0, 10.0, 4.0, 4.0)
        painter.drawLine(12.0, 2.5, 12.0, 5.0)
        painter.drawLine(12.0, 19.0, 12.0, 21.5)
        painter.drawLine(2.5, 12.0, 5.0, 12.0)
        painter.drawLine(19.0, 12.0, 21.5, 12.0)
        return

    if kind == "play":
        path = QPainterPath()
        path.moveTo(8.0, 5.0)
        path.lineTo(8.0, 19.0)
        path.lineTo(19.0, 12.0)
        path.closeSubpath()
        painter.drawPath(path)
        return

    if kind == "stats":
        painter.drawLine(5.0, 19.0, 5.0, 13.0)
        painter.drawLine(12.0, 19.0, 12.0, 8.0)
        painter.drawLine(19.0, 19.0, 19.0, 5.0)
        return

    if kind == "grid":
        for x, y in ((4.0, 4.0), (14.0, 4.0), (4.0, 14.0), (14.0, 14.0)):
            painter.drawRoundedRect(x, y, 6.0, 6.0, 1.0, 1.0)
        return

    if kind == "table":
        painter.drawLine(4.0, 6.0, 20.0, 6.0)
        painter.drawLine(4.0, 12.0, 20.0, 12.0)
        painter.drawLine(4.0, 18.0, 20.0, 18.0)
        return

    if kind == "search":
        painter.drawEllipse(4.0, 4.0, 11.0, 11.0)
        painter.drawLine(13.0, 13.0, 20.0, 20.0)
        return

    if kind == "gear":
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawEllipse(4.0, 4.0, 16.0, 16.0)
        for x, y, width, height in (
            (10.0, 2.0, 4.0, 5.0),
            (10.0, 17.0, 4.0, 5.0),
            (2.0, 10.0, 5.0, 4.0),
            (17.0, 10.0, 5.0, 4.0),
            (4.0, 4.0, 4.0, 4.0),
            (16.0, 4.0, 4.0, 4.0),
            (4.0, 16.0, 4.0, 4.0),
            (16.0, 16.0, 4.0, 4.0),
        ):
            painter.drawRect(x, y, width, height)
        # The settings control sits on a white surface in the reference.
        # Keeping the centre open gives the mark the same compact silhouette.
        painter.setBrush(QColor("#FFFFFF"))
        painter.drawEllipse(9.0, 9.0, 6.0, 6.0)
        return

    if kind in {"chevron_left", "chevron_right"}:
        if kind == "chevron_left":
            painter.drawLine(15.0, 6.5, 9.0, 12.0)
            painter.drawLine(9.0, 12.0, 15.0, 17.5)
        else:
            painter.drawLine(9.0, 6.5, 15.0, 12.0)
            painter.drawLine(15.0, 12.0, 9.0, 17.5)


def analysis_icon(kind: str, size: int, color: str) -> QIcon:
    """Return a single-colour icon suitable for a Qt button or action."""
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    scale = size / 24.0
    painter.scale(scale, scale)
    _draw_icon(painter, kind, QColor(color))
    painter.end()
    return QIcon(pixmap)


class AnalysisLineIcon(QWidget):
    """Small outline glyph with an optional active-state colour."""

    def __init__(
        self,
        kind: str,
        size: int = 24,
        *,
        color: str = "#64748B",
        active_color: str = "#FFFFFF",
        center_on_background: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("analysisLineIcon")
        self.setFixedSize(size, size)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._kind = kind
        self._color = QColor(color)
        self._active_color = QColor(active_color)
        self._active = False
        self._center_on_background = bool(center_on_background)

    def set_active(self, active: bool) -> None:
        self._active = bool(active)
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.save()
        # Penpot keeps the glyph optically compact inside its 48/64 px tile;
        # only the 24 px dock marks use the full drawing scale.
        scale = min(1.6, min(self.width(), self.height()) / 24.0)
        # QRect.center() rounds even-sized widgets toward the upper left.
        # The Page4 metric glyphs sit on a bordered QSS tile, so their opt-in
        # path uses the floating-point background center. Keep the legacy
        # integer center for shared dock and toolbar icons.
        center = (
            QRectF(self.rect()).center()
            if self._center_on_background
            else self.rect().center()
        )
        painter.translate(center)
        painter.scale(scale, scale)
        painter.translate(-12.0, -12.0)
        _draw_icon(
            painter,
            self._kind,
            self._active_color if self._active else self._color,
        )
        painter.restore()
        painter.end()
