"""Compact status-light and active-project footer widgets."""

from __future__ import annotations

from PySide6.QtWidgets import QHBoxLayout, QLabel, QWidget


class FooterStatus(QWidget):
    COLORS = {
        "idle": "#9A9A9A",
        "running": "#2E9B57",
        "warning": "#D5A11E",
        "error": "#C83A3A",
    }

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 0, 8, 0)
        layout.setSpacing(16)
        self.state_label = QLabel()
        self.project_label = QLabel()
        layout.addWidget(self.state_label)
        layout.addWidget(self.project_label)
        self.set_state("idle")
        self.set_project_name(None)

    def set_state(self, state: str) -> None:
        normalized = state if state in self.COLORS else "idle"
        text = normalized.title()
        color = self.COLORS[normalized]
        self.state_label.setText(f"●  {text}")
        self.state_label.setStyleSheet(f"color: {color}; font-weight: 600;")
        self.state_label.setAccessibleName(f"Run status: {text}")

    def set_project_name(self, name: str | None) -> None:
        self.project_label.setText(name or "")
        self.project_label.setVisible(bool(name))
