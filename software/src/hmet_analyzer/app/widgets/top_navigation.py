"""Top Navigation Bar Widget."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QButtonGroup,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QWidget,
)

from hmet_analyzer.app.navigation.responsive_policy import LayoutMode
from hmet_analyzer.app.navigation.route_ids import TOP_NAV_ITEMS, PrimaryRoute
from hmet_analyzer.app.themes.tokens import (
    ANALYSIS_TOP_NAV_HEIGHT,
    MIN_BUTTON_HEIGHT,
    PRIMARY_NAV_HEIGHT,
)
from hmet_analyzer.app.widgets.asset_icons import asset_icon
from hmet_analyzer.app.widgets.analysis_icons import analysis_icon
from hmet_analyzer.app.widgets.cover_background import CoverBackground, DEFAULT_BACKGROUND


_LOGO_PATH = Path(__file__).resolve().parents[1] / "assets" / "logo.png"


class TopNavigation(QWidget):
    """Fixed top navigation bar spanning full window width."""

    route_requested = Signal(PrimaryRoute)
    toggle_left_drawer = Signal()
    toggle_right_drawer = Signal()
    current_results_export_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("topNavArea")
        self.setFixedHeight(PRIMARY_NAV_HEIGHT)
        self._buttons: dict[PrimaryRoute, QPushButton] = {}
        self._layout_mode = LayoutMode.EXPANDED
        self._secondary_available = False
        self._creation_mode = False
        self._analysis_reference_mode = False
        self._analysis_card_mode = False
        self._creation_pixmap = QPixmap(str(DEFAULT_BACKGROUND))
        self.setup_ui()

    def setup_ui(self) -> None:
        layout = QHBoxLayout(self)
        self._layout = layout
        # Align the centre of the wordmark's 40 px rounded-square mark with
        # the 56 px analysis rail centre: rail centre x=40, mark half-width
        # x=20, so the wordmark begins at x=20.
        layout.setContentsMargins(20, 0, 12, 0)
        layout.setSpacing(36)

        # Left drawer toggle (Drawer layout mode only)
        self.left_drawer_btn = QPushButton("☰ Menu")
        self.left_drawer_btn.setToolTip("Toggle primary menu drawer")
        self.left_drawer_btn.clicked.connect(self.toggle_left_drawer.emit)
        self.left_drawer_btn.hide()
        layout.addWidget(self.left_drawer_btn)

        # Brand Logo: use the supplied HMET artwork rather than a platform
        # font approximation so the Analysis shell matches the design source.
        self.logo_label = QLabel()
        self.logo_label.setObjectName("brandLogoLabel")
        # Keep wordmark proportional (970x297 aspect ratio ~3.266) matching
        # the 32 px button height and reserved 8 px equal padding.
        self.logo_label.setFixedSize(105, 32)
        self.logo_label.setPixmap(
            QPixmap(str(_LOGO_PATH)).scaled(
                self.logo_label.size(),
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        )
        layout.addWidget(self.logo_label)

        # Center Primary Navigation Menu
        self.nav_menu_container = QWidget()
        self.nav_menu_container.setObjectName("primaryNavMenu")
        nav_menu_layout = QHBoxLayout(self.nav_menu_container)
        nav_menu_layout.setContentsMargins(0, 0, 0, 0)
        nav_menu_layout.setSpacing(4)

        self.btn_group = QButtonGroup(self)
        self.btn_group.setExclusive(True)

        for route, title in TOP_NAV_ITEMS:
            btn = QPushButton(title)
            btn.setCheckable(True)
            btn.setMinimumHeight(MIN_BUTTON_HEIGHT)
            btn.setProperty("class", "primaryNavBtn")
            btn.setToolTip(f"Switch to {title} workspace")
            if route == PrimaryRoute.WELCOME:
                btn.setChecked(True)

            btn.clicked.connect(lambda _, r=route: self.route_requested.emit(r))
            self.btn_group.addButton(btn)
            nav_menu_layout.addWidget(btn)
            self._buttons[route] = btn

        layout.addWidget(self.nav_menu_container)
        layout.addStretch()

        # Right drawer toggle button (Drawer mode only)
        self.right_drawer_btn = QPushButton("📑 Tabs")
        self.right_drawer_btn.setToolTip("Toggle sub-page tabs drawer")
        self.right_drawer_btn.clicked.connect(self.toggle_right_drawer.emit)
        self.right_drawer_btn.hide()
        layout.addWidget(self.right_drawer_btn)

        self.current_results_export_btn = QPushButton("导出当前计算结果")
        self.current_results_export_btn.setObjectName("currentResultsExportButton")
        self.current_results_export_btn.setMinimumHeight(MIN_BUTTON_HEIGHT)
        self.current_results_export_btn.setToolTip("无可以导出项")
        self.current_results_export_btn.setEnabled(False)
        self.current_results_export_btn.hide()
        self.current_results_export_btn.clicked.connect(
            self.current_results_export_requested.emit
        )
        layout.addWidget(self.current_results_export_btn)

        # Settings button (Always visible on right)
        self.settings_btn = QPushButton("Settings")
        self.settings_btn.setObjectName("topSettingsButton")
        self.settings_btn.setIcon(asset_icon("CP_E6.png"))
        self.settings_btn.setIconSize(QSize(18, 18))
        self.settings_btn.setMinimumHeight(MIN_BUTTON_HEIGHT)
        self.settings_btn.setToolTip("Open software settings")
        self.settings_btn.clicked.connect(lambda: self.route_requested.emit(PrimaryRoute.SETTINGS))
        layout.addWidget(self.settings_btn)

    def set_active_route(self, route: PrimaryRoute) -> None:
        """Update checked state of top nav buttons."""
        if route in self._buttons:
            self._buttons[route].setChecked(True)
        else:
            self.btn_group.setExclusive(False)
            for button in self._buttons.values():
                button.setChecked(False)
            self.btn_group.setExclusive(True)

    def set_creation_mode(self, active: bool) -> None:
        """During project creation the top strip contains Settings only."""
        self._creation_mode = active
        self.setProperty("creationChrome", active)
        self.style().unpolish(self)
        self.style().polish(self)
        self.update()
        self.logo_label.setVisible(not active)
        self.nav_menu_container.setVisible(not active and self._layout_mode != LayoutMode.DRAWER)
        self.left_drawer_btn.setVisible(not active and self._layout_mode == LayoutMode.DRAWER)
        self.right_drawer_btn.setVisible(
            not active and self._secondary_available and self._layout_mode == LayoutMode.DRAWER
        )

    def set_analysis_reference_mode(
        self, enabled: bool, *, card_surface: bool = True
    ) -> None:
        """Use the compact reference top band on Analysis surfaces."""
        enabled = bool(enabled)
        card_surface = bool(enabled and card_surface)
        if (
            enabled == self._analysis_reference_mode
            and card_surface == self._analysis_card_mode
        ):
            return
        self._analysis_reference_mode = enabled
        self._analysis_card_mode = card_surface
        self.setProperty("analysisChrome", enabled)
        self.setProperty("analysisCardChrome", card_surface)
        self.setFixedHeight(ANALYSIS_TOP_NAV_HEIGHT if enabled else PRIMARY_NAV_HEIGHT)
        if enabled:
            # Equal 8 px gap inside card:
            # Card outer insets: left=8, top=4, right=8, bottom=4 (card size: W-16, 48)
            # Layout margins: left=16 (8+8), top=12 (4+8), right=16 (8+8), bottom=12 (4+8)
            # Content height: 32 px. Total height: 4 + 8 + 32 + 8 + 4 = 56 px.
            self._layout.setContentsMargins(16, 12, 16, 12)
            self._layout.setSpacing(28)
            self.settings_btn.setFixedSize(80, 32)
            self.settings_btn.setIcon(analysis_icon("gear", 18, "#18181B"))
        else:
            self._layout.setContentsMargins(20, 0, 12, 0)
            self._layout.setSpacing(36)
            self.settings_btn.setMinimumSize(0, MIN_BUTTON_HEIGHT)
            self.settings_btn.setMaximumSize(16777215, 16777215)
            self.settings_btn.setMinimumHeight(MIN_BUTTON_HEIGHT)
            self.settings_btn.setMinimumWidth(0)
            self.settings_btn.setMaximumWidth(16777215)
            self.settings_btn.setIcon(asset_icon("CP_E6.png"))
        style = self.style()
        style.unpolish(self)
        style.polish(self)
        self._repolish_current_results_export_button()
        self.update()

    @property
    def creation_background_enabled(self) -> bool:
        return self._creation_mode

    def paintEvent(self, event) -> None:
        if self._creation_mode and not self._creation_pixmap.isNull():
            painter = QPainter(self)
            host = self.parentWidget()
            target_size = host.size() if host is not None else self.size()
            section = self.geometry() if host is not None else QRect(self.rect())
            source = CoverBackground.source_rect_for_section(
                self._creation_pixmap.size(), target_size, section
            )
            painter.drawPixmap(
                QRectF(self.rect()), self._creation_pixmap,
                source,
            )
        elif self._analysis_card_mode:
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            card = QRectF(self.rect()).adjusted(8.5, 4.0, -8.5, -4.0)
            painter.setPen(QPen(QColor("#DED8CB"), 1))
            painter.setBrush(QColor("#FFFEFA"))
            painter.drawRoundedRect(card, 10, 10)
        super().paintEvent(event)

    def update_responsive_mode(self, mode: LayoutMode) -> None:
        """Adapt top bar for LayoutMode."""
        self._layout_mode = mode
        if mode == LayoutMode.DRAWER:
            self.nav_menu_container.hide()
            self.left_drawer_btn.show()
            self.right_drawer_btn.setVisible(self._secondary_available)
        else:
            self.nav_menu_container.show()
            self.left_drawer_btn.hide()
            self.right_drawer_btn.hide()
        self.set_creation_mode(self._creation_mode)

    def set_secondary_available(self, available: bool) -> None:
        """Control whether the narrow-layout secondary drawer has content."""
        self._secondary_available = available
        self.right_drawer_btn.setVisible(
            available and self._layout_mode == LayoutMode.DRAWER
        )

    def set_current_results_export_state(
        self, *, visible: bool, enabled: bool, tooltip: str
    ) -> None:
        """Show the shared export action only on supported Analysis pages."""
        self.current_results_export_btn.setVisible(bool(visible))
        self.current_results_export_btn.setEnabled(bool(enabled))
        self.current_results_export_btn.setToolTip(str(tooltip or "无可以导出项"))
        self._repolish_current_results_export_button()

    def _repolish_current_results_export_button(self) -> None:
        """Re-evaluate descendant QSS selectors after chrome/state changes.

        The Analysis button rules depend on a dynamic property on this parent
        (``analysisChrome``).  Re-polishing only the parent leaves the child
        button with its previous style on some Qt platform styles, so update
        both levels explicitly.
        """
        button = self.current_results_export_btn
        style = button.style()
        style.unpolish(button)
        style.polish(button)
        button.update()
