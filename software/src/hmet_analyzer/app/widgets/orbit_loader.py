"""QWidget twin of ``OrbitLoader.qml`` and a dim busy overlay built on it.

The QML orbit (12 dots on a tilted ellipse, depth sets size and opacity) is the
app's waiting animation. Widget dialogs use this copy so a save looks the same
as a project load.
"""

from __future__ import annotations

import math

from PySide6.QtCore import QEvent, QObject, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

_DOT_COUNT = 12
_RX = 44.0
_RY = 17.0
_TILT = -0.30
# One revolution every 3.2 s, as in the QML (two loopPulse cycles).
_REVOLUTION_MS = 3200
_TICK_MS = 16


class OrbitLoaderWidget(QWidget):
    """The project-loading orbit, painted with QPainter."""

    def __init__(self, color: QColor | str = "#FFFFFF", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._color = QColor(color)
        self._phase = 0.0
        self.setFixedSize(124, 82)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._timer = QTimer(self)
        self._timer.setInterval(_TICK_MS)
        self._timer.timeout.connect(self._tick)

    def phase(self) -> float:
        return self._phase

    def _tick(self) -> None:
        self._phase = (self._phase + 2 * math.pi * _TICK_MS / _REVOLUTION_MS) % (2 * math.pi)
        self.update()

    def showEvent(self, event) -> None:  # noqa: N802 - Qt override
        self._timer.start()
        super().showEvent(event)

    def hideEvent(self, event) -> None:  # noqa: N802 - Qt override
        self._timer.stop()
        super().hideEvent(event)

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt override
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)
        cx, cy = self.width() / 2.0, self.height() / 2.0
        dots = []
        for index in range(_DOT_COUNT):
            angle = self._phase + index * 2 * math.pi / _DOT_COUNT
            depth = (math.sin(angle) + 1) / 2
            ex, ey = math.cos(angle) * _RX, math.sin(angle) * _RY
            px = ex * math.cos(_TILT) - ey * math.sin(_TILT)
            py = ex * math.sin(_TILT) + ey * math.cos(_TILT)
            dots.append((depth, px, py))
        # Far dots first, near dots on top.
        for depth, px, py in sorted(dots):
            size = 4 + depth * 6.5
            color = QColor(self._color)
            color.setAlphaF(0.18 + depth * 0.82)
            painter.setBrush(color)
            painter.drawEllipse(QRectF(cx + px - size / 2, cy + py - size / 2, size, size))
        painter.end()


class BusyOverlay(QWidget):
    """Dims its parent, takes its clicks and shows the orbit with a caption.

    It follows the parent's size; call :meth:`show_busy` / :meth:`hide`.
    """

    def __init__(self, parent: QWidget, *, radius: float = 0.0, show_loader: bool = True) -> None:
        super().__init__(parent)
        self.setObjectName("busyOverlay")
        self._radius = float(radius)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        layout.addStretch(1)
        self.loader = OrbitLoaderWidget("#FFFFFF", self)
        layout.addWidget(self.loader, 0, Qt.AlignmentFlag.AlignHCenter)
        self.loader.setVisible(show_loader)
        self.caption = QLabel(self)
        self.caption.setObjectName("busyOverlayCaption")
        self.caption.setStyleSheet("color: rgba(255, 255, 255, 230); font-size: 14px; background: transparent;")
        self.caption.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.caption, 0, Qt.AlignmentFlag.AlignHCenter)
        layout.addStretch(1)
        parent.installEventFilter(self)
        self.hide()

    def show_busy(self, text: str = "") -> None:
        self.caption.setText(text)
        self.caption.setVisible(bool(text) and self.loader.isVisibleTo(self))
        self.setGeometry(self.parentWidget().rect())
        self.raise_()
        self.show()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802 - Qt override
        if watched is self.parentWidget() and event.type() == QEvent.Type.Resize:
            self.setGeometry(self.parentWidget().rect())
        return False

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt override
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(0, 0, 0, 140))
        painter.drawRoundedRect(QRectF(self.rect()), self._radius, self._radius)
        painter.end()

    # Swallow input so nothing behind the overlay is edited mid-save.
    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt override
        event.accept()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt override
        event.accept()

    def wheelEvent(self, event) -> None:  # noqa: N802 - Qt override
        event.accept()
