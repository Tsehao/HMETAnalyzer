"""Compact timeline actions with a page-scoped light floating tooltip."""

from __future__ import annotations

from PySide6.QtCore import QEvent, QPoint, Qt
from PySide6.QtGui import QColor, QGuiApplication
from PySide6.QtWidgets import (
    QFrame,
    QGraphicsDropShadowEffect,
    QLabel,
    QToolButton,
    QVBoxLayout,
    QWidget,
)


class TimelineToolButton(QToolButton):
    """A toolbar button whose tooltip stays light under the app-wide dark QSS."""

    def __init__(
        self,
        text: str,
        tooltip: str,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setText(text)
        self.setToolTip(tooltip)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._owner_window: QWidget | None = None

        self.floating_tooltip = QFrame(
            self,
            Qt.WindowType.ToolTip | Qt.WindowType.FramelessWindowHint,
        )
        self.floating_tooltip.setObjectName("analysisTimelineTooltipWindow")
        self.floating_tooltip.setAttribute(
            Qt.WidgetAttribute.WA_TranslucentBackground, True
        )
        self.floating_tooltip.setAttribute(
            Qt.WidgetAttribute.WA_ShowWithoutActivating, True
        )
        self.floating_tooltip.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True
        )
        self.floating_tooltip.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        popup_layout = QVBoxLayout(self.floating_tooltip)
        popup_layout.setContentsMargins(8, 8, 8, 8)
        popup_layout.setSpacing(0)
        self.tooltip_card = QFrame(self.floating_tooltip)
        self.tooltip_card.setObjectName("analysisTimelineActionTooltipCard")
        card_layout = QVBoxLayout(self.tooltip_card)
        card_layout.setContentsMargins(8, 5, 8, 5)
        card_layout.setSpacing(0)
        self.tooltip_label = QLabel(tooltip, self.tooltip_card)
        self.tooltip_label.setObjectName("analysisTimelineActionTooltipLabel")
        self.tooltip_label.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        card_layout.addWidget(self.tooltip_label)
        shadow = QGraphicsDropShadowEffect(self.tooltip_card)
        shadow.setBlurRadius(12)
        shadow.setOffset(0, 2)
        shadow.setColor(QColor(61, 59, 53, 44))
        self.tooltip_card.setGraphicsEffect(shadow)
        popup_layout.addWidget(self.tooltip_card)
        self.floating_tooltip.adjustSize()

    def setToolTip(self, text: str) -> None:  # noqa: N802 - Qt API spelling
        super().setToolTip(text)
        tooltip_label = getattr(self, "tooltip_label", None)
        if tooltip_label is not None:
            tooltip_label.setText(text)
            tooltip_label.adjustSize()
            self.floating_tooltip.adjustSize()

    def event(self, event) -> bool:
        event_type = event.type()
        if event_type == QEvent.Type.ToolTip:
            self._show_floating_tooltip()
            event.accept()
            return True
        if event_type in (
            QEvent.Type.Leave,
            QEvent.Type.Hide,
            QEvent.Type.WindowDeactivate,
            QEvent.Type.FocusOut,
            QEvent.Type.MouseButtonPress,
        ):
            self.floating_tooltip.hide()
        elif event_type in (QEvent.Type.Move, QEvent.Type.Resize):
            if self.floating_tooltip.isVisible():
                self._position_floating_tooltip()
        return super().event(event)

    def showEvent(self, event) -> None:  # noqa: N802 - Qt API spelling
        super().showEvent(event)
        owner_window = self.window()
        if owner_window is self._owner_window:
            return
        if self._owner_window is not None:
            self._owner_window.removeEventFilter(self)
        self._owner_window = owner_window
        if owner_window is not self:
            owner_window.installEventFilter(self)

    def hideEvent(self, event) -> None:  # noqa: N802 - Qt API spelling
        self.floating_tooltip.hide()
        if self._owner_window is not None:
            self._owner_window.removeEventFilter(self)
            self._owner_window = None
        super().hideEvent(event)

    def eventFilter(self, watched, event) -> bool:  # noqa: N802 - Qt API spelling
        if watched is self._owner_window:
            event_type = event.type()
            if event_type in (QEvent.Type.Hide, QEvent.Type.WindowDeactivate):
                self.floating_tooltip.hide()
            elif event_type in (QEvent.Type.Move, QEvent.Type.Resize):
                if self.floating_tooltip.isVisible():
                    self._position_floating_tooltip()
        return super().eventFilter(watched, event)

    def _show_floating_tooltip(self) -> None:
        if not self.toolTip():
            return
        self.tooltip_label.setText(self.toolTip())
        self.tooltip_label.adjustSize()
        self.floating_tooltip.adjustSize()
        self._position_floating_tooltip()
        self.floating_tooltip.show()
        self.floating_tooltip.raise_()

    def _position_floating_tooltip(self) -> None:
        tooltip = self.floating_tooltip
        anchor = self.mapToGlobal(QPoint(0, 0))
        screen = QGuiApplication.screenAt(
            self.mapToGlobal(self.rect().center())
        ) or self.screen()
        available = screen.availableGeometry() if screen is not None else None

        x = anchor.x() + (self.width() - tooltip.width()) // 2
        y = anchor.y() - tooltip.height() - 6
        if available is not None:
            if y < available.top():
                below = anchor.y() + self.height() + 6
                y = below if below + tooltip.height() <= available.bottom() + 1 else y
            max_x = max(available.left(), available.right() - tooltip.width() + 1)
            max_y = max(available.top(), available.bottom() - tooltip.height() + 1)
            x = max(available.left(), min(x, max_x))
            y = max(available.top(), min(y, max_y))
        tooltip.move(x, y)
