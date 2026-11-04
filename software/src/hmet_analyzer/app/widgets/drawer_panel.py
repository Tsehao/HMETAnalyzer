"""Drawer Panel for narrow-width (< 1200 px) overlay popups.

Key design constraint:
- DrawerPanel must be a FLOATING OVERLAY over the workspace, not a layout member.
  It is positioned absolutely inside the workspace_container using setGeometry(),
  so it never pushes or compresses the central stack widget.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)


class DrawerPanel(QWidget):
    """Floating overlay drawer. Must be a child of the workspace container widget
    so it can position itself absolutely on top of the content without compressing it."""

    closed = Signal()

    def __init__(
        self,
        title: str,
        *,
        edge: str,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        if edge not in {"left", "right"}:
            raise ValueError("edge must be 'left' or 'right'")
        self.setObjectName("drawerPanel")
        # WA_StyledBackground allows QSS to paint this widget
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        # Critical: raise above siblings but don't occupy layout space
        self.setFixedWidth(260)
        self.title_text = title
        self.edge = edge
        self.setup_ui()
        self.hide()

    def setup_ui(self) -> None:
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(12, 12, 12, 12)
        main_layout.setSpacing(12)

        # Header bar
        header_layout = QHBoxLayout()
        self.title_label = QLabel(self.title_text)
        self.title_label.setStyleSheet("font-size: 16px; font-weight: bold; color: #111111;")
        header_layout.addWidget(self.title_label)
        header_layout.addStretch()

        close_btn = QPushButton("✕")
        close_btn.setToolTip("Close drawer")
        close_btn.setFixedSize(28, 28)
        close_btn.setStyleSheet("border: none; color: #666666; font-size: 14px;")
        close_btn.clicked.connect(self.close_drawer)
        header_layout.addWidget(close_btn)

        main_layout.addLayout(header_layout)

        # Scrollable content area
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self.content_container = QWidget()
        self.content_layout = QVBoxLayout(self.content_container)
        self.content_layout.setContentsMargins(0, 0, 0, 0)
        self.content_layout.setSpacing(4)
        scroll.setWidget(self.content_container)
        main_layout.addWidget(scroll, stretch=1)

    def set_content(self, widget: QWidget) -> None:
        """Embed content widget into drawer, replacing any previous content."""
        while self.content_layout.count():
            item = self.content_layout.takeAt(0)
            if item.widget():
                item.widget().setParent(None)
        self.content_layout.addWidget(widget)

    def open_drawer(self) -> None:
        self._reposition()
        self.show()
        self.raise_()

    def close_drawer(self) -> None:
        self.hide()
        self.closed.emit()

    def _reposition(self) -> None:
        """Position drawer at the top of its parent container, full height."""
        par = self.parent()
        if par is not None:
            x = 0 if self.edge == "left" else max(0, par.width() - self.width())
            self.setGeometry(x, 0, self.width(), par.height())


class DrawerCoordinator:
    """Ensures left and right side drawers are strictly mutually exclusive."""

    def __init__(self, left_drawer: DrawerPanel, right_drawer: DrawerPanel) -> None:
        self._left = left_drawer
        self._right = right_drawer

    def toggle_left(self) -> None:
        if self._left.isVisible():
            self._left.close_drawer()
        else:
            self._right.close_drawer()
            self._left.open_drawer()

    def toggle_right(self) -> None:
        if self._right.isVisible():
            self._right.close_drawer()
        else:
            self._left.close_drawer()
            self._right.open_drawer()

    def close_all(self) -> None:
        self._left.close_drawer()
        self._right.close_drawer()
