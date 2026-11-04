"""Primary route list used inside the narrow-window left drawer."""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QButtonGroup, QPushButton, QVBoxLayout, QWidget

from hmet_analyzer.app.navigation.route_ids import PRIMARY_NAV_ITEMS, PrimaryRoute


class PrimaryNavigationList(QWidget):
    """Vertical primary navigation sharing the top-navigation route model."""

    route_requested = Signal(PrimaryRoute)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._buttons: dict[PrimaryRoute, QPushButton] = {}
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        for route, title in PRIMARY_NAV_ITEMS:
            button = QPushButton(title)
            button.setCheckable(True)
            button.setMinimumHeight(44)
            button.setProperty("class", "drawerNavBtn")
            button.clicked.connect(
                lambda _checked=False, selected=route: self.route_requested.emit(selected)
            )
            self._group.addButton(button)
            self._buttons[route] = button
            layout.addWidget(button)
        layout.addStretch()
        self.set_active_route(PrimaryRoute.WELCOME)

    def set_active_route(self, route: PrimaryRoute) -> None:
        button = self._buttons.get(route)
        if button is not None:
            button.setChecked(True)
        else:
            self._group.setExclusive(False)
            for candidate in self._buttons.values():
                candidate.setChecked(False)
            self._group.setExclusive(True)
