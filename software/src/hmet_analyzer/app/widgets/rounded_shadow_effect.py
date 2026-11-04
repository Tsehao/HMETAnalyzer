"""DPR-safe rounded shadow for inset-painted Qt widgets."""

from __future__ import annotations

from math import exp

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath
from PySide6.QtWidgets import QGraphicsEffect


class RoundedShadowEffect(QGraphicsEffect):
    """Paint a gently fading shadow that follows the widget's rounded outline."""

    def __init__(
        self,
        corner_radius: float,
        *,
        grow: float,
        offset_y: float,
        color: QColor,
        offset_x: float = 0.0,
        edge_inset: float = 2.0,
        layers: int = 48,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._base_radius = max(0.0, float(corner_radius))
        self._base_grow = max(0.0, float(grow))
        self._base_offset_x = float(offset_x)
        self._base_offset_y = float(offset_y)
        self._base_inset = max(0.0, float(edge_inset))
        self._color = QColor(color)
        self._layers = max(32, int(layers))
        self._scale = 1.0
        self._apply_scale()

    def _apply_scale(self) -> None:
        self._radius = self._base_radius * self._scale
        self._grow = self._base_grow * self._scale
        self._offset_x = self._base_offset_x * self._scale
        self._offset_y = self._base_offset_y * self._scale
        self._edge_inset = self._base_inset * self._scale

    def set_scale(self, scale: float) -> None:
        """Scale shadow dimensions with the responsive Welcome layout."""
        scale = max(0.1, float(scale))
        if scale == self._scale:
            return
        self._scale = scale
        self._apply_scale()
        self.updateBoundingRect()
        self.update()

    def _outside_extents(self) -> tuple[float, float, float, float]:
        # The source rectangle is inset on the left/top and by inset+1 on
        # right/bottom, matching the Welcome widgets' painted QPainterPath.
        inset = self._edge_inset
        guard = 1.0
        return (
            max(0.0, self._grow - self._offset_x - inset) + guard,
            max(0.0, self._grow - self._offset_y - inset) + guard,
            max(0.0, self._grow + self._offset_x - inset - 1.0) + guard,
            max(0.0, self._grow + self._offset_y - inset - 1.0) + guard,
        )

    def boundingRectFor(self, source_rect: QRectF) -> QRectF:
        left, top, right, bottom = self._outside_extents()
        return source_rect.adjusted(-left, -top, right, bottom)

    def draw(self, painter: QPainter) -> None:
        source = QRectF(self.sourceBoundingRect())
        inset = self._edge_inset
        shape = source.adjusted(inset, inset, -inset - 1.0, -inset - 1.0)
        if shape.width() <= 0.0 or shape.height() <= 0.0:
            self.drawSource(painter)
            return

        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        base_radius = min(self._radius, shape.height() / 2.0)
        previous_target = 0.0
        # Composite many thin rounded paths to approximate a Gaussian falloff
        # without the visible bands produced by a handful of equal-alpha layers.
        for layer in range(self._layers + 1):
            distance = self._grow * (1.0 - layer / self._layers)
            sigma = max(self._grow * 0.45, 0.25)
            target = self._color.alphaF() * exp(-0.5 * (distance / sigma) ** 2)
            alpha = (target - previous_target) / max(1e-9, 1.0 - previous_target)
            previous_target = target
            if alpha <= 0.0:
                continue

            rect = shape.adjusted(
                -distance + self._offset_x,
                -distance + self._offset_y,
                distance + self._offset_x,
                distance + self._offset_y,
            )
            radius = min(base_radius + distance, rect.height() / 2.0)
            path = QPainterPath()
            path.addRoundedRect(rect, radius, radius)
            color = QColor(self._color)
            color.setAlphaF(min(1.0, alpha))
            painter.setBrush(color)
            painter.drawPath(path)

        self.drawSource(painter)
