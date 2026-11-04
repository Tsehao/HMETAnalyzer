"""Reusable preferences-style toggle switch."""

from __future__ import annotations

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QCheckBox, QWidget


class ToggleSwitch(QCheckBox):
    """Accessible binary switch painted consistently across the desktop UI.

    When ``show_state_text`` is enabled the switch also draws an ON/OFF
    label so the checked state is visible beyond the track color alone.
    """

    def __init__(
        self,
        text: str = "",
        parent: QWidget | None = None,
        *,
        show_state_text: bool = False,
    ) -> None:
        super().__init__(text, parent)
        self._show_state_text = show_state_text
        self.setFixedSize(self._preferred_width(), 30)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.toggled.connect(self.update)

    def hitButton(self, pos) -> bool:  # noqa: N802 - Qt override
        """Treat the whole custom-painted switch as the clickable area."""
        return self.rect().contains(pos)

    def _preferred_width(self) -> int:
        if self.text():
            return 74
        if self._show_state_text:
            return 66
        return 42

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt override
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        track = QRectF(0, 3, 42, 24)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#1670C9" if self.isChecked() else "#D8DDE5"))
        painter.drawRoundedRect(track, 12, 12)
        painter.setBrush(QColor("#FFFFFF"))
        painter.drawEllipse(QRectF(21 if self.isChecked() else 3, 6, 18, 18))
        if self._show_state_text:
            painter.setPen(QColor("#1670C9" if self.isChecked() else "#8A93A0"))
            label = "ON" if self.isChecked() else "OFF"
            painter.drawText(
                47, 3, 20, 24,
                Qt.AlignmentFlag.AlignVCenter,
                label,
            )
        elif self.text():
            painter.setPen(QColor("#555A60"))
            painter.drawText(48, 3, 26, 24, Qt.AlignmentFlag.AlignVCenter, self.text())
        painter.end()