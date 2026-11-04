"""Page Header Widget with capability banner and action slot."""

from __future__ import annotations

from PySide6.QtWidgets import QHBoxLayout, QLabel, QVBoxLayout, QWidget

from hmet_analyzer.application.dto.common import CapabilityState
from hmet_analyzer.app.themes.tokens import StateKind


class PageHeader(QWidget):
    """Header widget displaying title, description, capability badge, and optional action widget."""

    def __init__(
        self,
        title: str,
        description: str,
        capability: CapabilityState = CapabilityState.REAL,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._actions_widget: QWidget | None = None
        self.setup_ui(title, description, capability)

    def setup_ui(self, title: str, description: str, capability: CapabilityState) -> None:
        self.setObjectName("pageHeader")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 16)
        layout.setSpacing(6)

        self.header_row = QHBoxLayout()
        self.title_lbl = QLabel(title)
        self.title_lbl.setObjectName("pageHeaderTitle")
        self.header_row.addWidget(self.title_lbl)

        self.badge_lbl = QLabel()
        self.badge_lbl.setObjectName("pageHeaderBadge")
        self.set_capability(capability)
        self.header_row.addWidget(self.badge_lbl)
        self.header_row.addStretch()

        self._action_slot_layout = QHBoxLayout()
        self._action_slot_layout.setContentsMargins(0, 0, 0, 0)
        self.header_row.addLayout(self._action_slot_layout)

        layout.addLayout(self.header_row)

        self.desc_lbl = QLabel(description)
        self.desc_lbl.setObjectName("pageHeaderDescription")
        self.desc_lbl.setWordWrap(True)
        layout.addWidget(self.desc_lbl)

    def set_capability(self, capability: CapabilityState) -> None:
        if capability == CapabilityState.FAKE:
            self.badge_lbl.setText(" [ DEMO ] ")
            self.badge_lbl.setProperty("stateKind", str(StateKind.WARNING))
        elif capability == CapabilityState.UNAVAILABLE:
            self.badge_lbl.setText(" [ UNAVAILABLE ] ")
            self.badge_lbl.setProperty("stateKind", str(StateKind.ERROR))
        else:
            self.badge_lbl.setText(" [ PRODUCTION ] ")
            self.badge_lbl.setProperty("stateKind", str(StateKind.SUCCESS))
        self.badge_lbl.style().unpolish(self.badge_lbl)
        self.badge_lbl.style().polish(self.badge_lbl)

    def set_actions(self, widget: QWidget | None) -> None:
        if self._actions_widget:
            self._action_slot_layout.removeWidget(self._actions_widget)
            self._actions_widget.deleteLater()
            self._actions_widget = None
        if widget:
            self._actions_widget = widget
            self._action_slot_layout.addWidget(widget)
