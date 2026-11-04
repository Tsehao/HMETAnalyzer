"""Small, consistent vector icons for video transport controls."""

from __future__ import annotations

from typing import Literal

from PySide6.QtCore import QPointF, QRectF, QSize, QSizeF, Qt
from PySide6.QtGui import (
    QColor,
    QIcon,
    QIconEngine,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QPolygonF,
)
from PySide6.QtWidgets import QAbstractButton, QToolButton

PlaybackIconRole = Literal[
    "play",
    "pause",
    "first_frame",
    "previous_frame",
    "next_frame",
    "last_frame",
    "rewind",
    "fast_forward",
    "chevron_left",
    "chevron_right",
    "capture_frame",
    "fullscreen",
    "volume",
]


class _PlaybackIconEngine(QIconEngine):
    """Paint crisp transport symbols in the same colors as their controls."""

    _BASE = QColor("#58708D")
    _ACTIVE = QColor("#2563EB")
    _DISABLED = QColor("#94A3B8")
    _PRIMARY = QColor("#FFFFFF")

    def __init__(self, role: PlaybackIconRole, primary: bool) -> None:
        super().__init__()
        self._role = role
        self._primary = primary

    def clone(self) -> _PlaybackIconEngine:
        return _PlaybackIconEngine(self._role, self._primary)

    def pixmap(self, size: QSize, mode: QIcon.Mode, state: QIcon.State) -> QPixmap:
        pixmap = QPixmap(size)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        self.paint(painter, QRectF(QPointF(0.0, 0.0), QSizeF(size)), mode, state)
        painter.end()
        return pixmap

    def paint(
        self,
        painter: QPainter,
        rect: QRectF,
        mode: QIcon.Mode,
        _state: QIcon.State,
    ) -> None:
        if mode == QIcon.Mode.Disabled:
            color = self._DISABLED
        elif self._primary:
            color = self._PRIMARY
        elif mode in {QIcon.Mode.Active, QIcon.Mode.Selected}:
            color = self._ACTIVE
        else:
            color = self._BASE

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(rect)
        side = min(rect.width(), rect.height())
        left = rect.center().x() - side / 2
        top = rect.center().y() - side / 2
        scale = side / 16.0

        def point(x: float, y: float) -> QPointF:
            return QPointF(left + x * scale, top + y * scale)

        def bounds(x: float, y: float, width: float, height: float) -> QRectF:
            top_left = point(x, y)
            return QRectF(top_left.x(), top_left.y(), width * scale, height * scale)

        def polygon(*coordinates: tuple[float, float]) -> QPolygonF:
            return QPolygonF([point(x, y) for x, y in coordinates])

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)

        # Shared geometry (16-unit grid): every glyph spans y 3.0–13.0 and
        # keeps a ~1.6-unit margin, mirroring the uniform optical box used
        # by mainstream player iconography (Material media symbols).
        if self._role == "play":
            # Slim play triangle, optically centred (mass sits left of the
            # geometric centre, so the glyph shifts right of dead-centre).
            painter.drawPolygon(polygon((5.7, 3.0), (13.3, 8.0), (5.7, 13.0)))
        elif self._role == "pause":
            radius = 1.1 * scale
            painter.drawRoundedRect(bounds(4.4, 3.0, 2.6, 10.0), radius, radius)
            painter.drawRoundedRect(bounds(9.0, 3.0, 2.6, 10.0), radius, radius)
        elif self._role in {"first_frame", "last_frame"}:
            painter.setPen(QPen(color, max(1.5, side * 0.10), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            if self._role == "first_frame":
                painter.drawLine(point(3.2, 3.0), point(3.2, 13.0))
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(color)
                painter.drawPolygon(polygon((12.8, 3.0), (5.0, 8.0), (12.8, 13.0)))
            else:
                painter.drawLine(point(12.8, 3.0), point(12.8, 13.0))
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(color)
                painter.drawPolygon(polygon((3.2, 3.0), (11.0, 8.0), (3.2, 13.0)))
        elif self._role in {"previous_frame", "next_frame"}:
            painter.setPen(QPen(color, max(1.5, side * 0.10), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            if self._role == "previous_frame":
                # Lucide's step-back shape: the bar sits at the triangle's
                # tail, distinguishing a one-frame step from a jump to start.
                painter.drawLine(point(14.5, 3.0), point(14.5, 13.0))
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(color)
                painter.drawPolygon(polygon((12.8, 3.0), (5.0, 8.0), (12.8, 13.0)))
            else:
                # Mirror the step-back shape for the next-frame action.
                painter.drawLine(point(1.5, 3.0), point(1.5, 13.0))
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(color)
                painter.drawPolygon(polygon((3.2, 3.0), (11.0, 8.0), (3.2, 13.0)))
        elif self._role in {"rewind", "fast_forward"}:
            if self._role == "rewind":
                triangles = (
                    [(8.0, 3.0), (2.8, 8.0), (8.0, 13.0)],
                    [(14.2, 3.0), (9.0, 8.0), (14.2, 13.0)],
                )
            else:
                triangles = (
                    [(1.8, 3.0), (7.0, 8.0), (1.8, 13.0)],
                    [(8.0, 3.0), (13.2, 8.0), (8.0, 13.0)],
                )
            for triangle in triangles:
                painter.drawPolygon(polygon(*triangle))
        elif self._role in {"chevron_left", "chevron_right"}:
            pen = QPen(color, max(1.55, side * 0.11), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            path = QPainterPath()
            if self._role == "chevron_left":
                path.moveTo(point(10.0, 3.0))
                path.lineTo(point(5.2, 8.0))
                path.lineTo(point(10.0, 13.0))
            else:
                path.moveTo(point(6.0, 3.0))
                path.lineTo(point(10.8, 8.0))
                path.lineTo(point(6.0, 13.0))
            painter.drawPath(path)
        elif self._role == "capture_frame":
            pen = QPen(color, max(1.35, side * 0.09), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(bounds(2.5, 4.0, 11.0, 8.5), 1.4 * scale, 1.4 * scale)
            painter.drawEllipse(bounds(6.0, 6.0, 4.0, 4.0))
            painter.drawLine(point(5.0, 3.0), point(7.0, 3.0))
        elif self._role == "fullscreen":
            pen = QPen(color, max(1.3, side * 0.09), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            for start, end in (
                ((2.5, 6.0), (2.5, 2.5)), ((2.5, 2.5), (6.0, 2.5)),
                ((10.0, 2.5), (13.5, 2.5)), ((13.5, 2.5), (13.5, 6.0)),
                ((2.5, 10.0), (2.5, 13.5)), ((2.5, 13.5), (6.0, 13.5)),
                ((10.0, 13.5), (13.5, 13.5)), ((13.5, 13.5), (13.5, 10.0)),
            ):
                painter.drawLine(point(*start), point(*end))
        elif self._role == "volume":
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(color)
            painter.drawPolygon(
                polygon(
                    (2.5, 6.0), (5.0, 6.0), (8.0, 3.5),
                    (8.0, 12.5), (5.0, 10.0), (2.5, 10.0),
                )
            )
            pen = QPen(color, max(1.2, side * 0.08), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawArc(bounds(6.5, 4.0, 6.5, 8.0), -55 * 16, 110 * 16)

        painter.restore()


def playback_icon(role: PlaybackIconRole, *, primary: bool = False) -> QIcon:
    """Return a theme-colored vector icon for one transport action."""
    return QIcon(_PlaybackIconEngine(role, primary))


def set_playback_icon(
    button: QAbstractButton,
    role: PlaybackIconRole,
    *,
    primary: bool = False,
    text: str = "",
    icon_size: int = 22,
) -> None:
    """Replace Unicode artwork while keeping labels and outer size policies.

    The 22 px default keeps the glyph visually dominant inside the fixed
    30 px transport buttons (uniform ~4 px optical margin) without
    changing any button's outer size.
    """
    button.setText(text)
    button.setIcon(playback_icon(role, primary=primary))
    button.setIconSize(QSize(icon_size, icon_size))
    button.setProperty("playbackIconRole", role)
    if isinstance(button, QToolButton):
        button.setToolButtonStyle(
            Qt.ToolButtonStyle.ToolButtonTextBesideIcon
            if text
            else Qt.ToolButtonStyle.ToolButtonIconOnly
        )
