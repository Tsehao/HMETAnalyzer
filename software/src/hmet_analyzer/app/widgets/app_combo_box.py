"""Unified AppComboBox implementation for HMET Analyzer UI.

Replaces separate SafeComboBox and ChevronComboBox implementations with a single,
robust, accessibility-tested combo box compliant with the design system.
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFontMetrics
from PySide6.QtWidgets import QComboBox, QGraphicsDropShadowEffect, QListView, QSizePolicy, QWidget

from hmet_analyzer.app.themes.tokens import ControlHeight, ControlSize


class AppComboBox(QComboBox):
    """Standardized design system combo box with popup shadow and content-aware width."""

    def __init__(self, parent: QWidget | None = None, size: ControlSize = ControlSize.DEFAULT) -> None:
        super().__init__(parent)
        self.setProperty("uiSize", str(size))
        min_h = ControlHeight.COMPACT if size == ControlSize.COMPACT else ControlHeight.DEFAULT
        self.setMinimumHeight(int(min_h))
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        view = QListView(self)
        view.setTextElideMode(Qt.TextElideMode.ElideRight)
        view.setUniformItemSizes(True)
        self.setView(view)
        self.setMaxVisibleItems(10)
        self.setMinimumContentsLength(10)

    def showPopup(self) -> None:  # noqa: N802
        font_metrics = QFontMetrics(self.font())
        popup_width = self.width()
        for index in range(self.count()):
            popup_width = max(popup_width, font_metrics.horizontalAdvance(self.itemText(index)) + 56)
        self.view().setMinimumWidth(min(popup_width, 460))
        popup = self.view().window()
        if popup and popup.graphicsEffect() is None:
            shadow = QGraphicsDropShadowEffect(popup)
            shadow.setBlurRadius(18)
            shadow.setOffset(0, 5)
            shadow.setColor(QColor(24, 48, 84, 46))
            popup.setGraphicsEffect(shadow)
        super().showPopup()
