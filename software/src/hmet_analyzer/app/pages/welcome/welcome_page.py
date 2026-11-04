"""Welcome / Project Launch Page Widget strictly matching Penpot design."""

from __future__ import annotations

import json
from datetime import datetime
from math import ceil
from pathlib import Path

from PySide6.QtCore import (
    QRectF,
    QSettings,
    QSize,
    Qt,
    Signal,
)
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPixmap, QResizeEvent
from PySide6.QtWidgets import (
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpacerItem,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from hmet_analyzer.app.workspace_paths import resolve_recent_project_path

from hmet_analyzer.app.widgets.cover_background import CoverBackground
from hmet_analyzer.app.widgets.hmet_brand_widget import HMETBrandWidget
from hmet_analyzer.app.widgets.resize_scheduler import ResizeUpdateScheduler
from hmet_analyzer.app.widgets.rounded_shadow_effect import RoundedShadowEffect
from hmet_analyzer.app.widgets.welcome_background import WelcomeBackground

_ASSETS_DIR = Path(__file__).resolve().parents[2] / "assets"
_LOGO_ASSET = _ASSETS_DIR / "logo.png"


_DESIGN_WIDTH = 1440.0
_DESIGN_HEIGHT = 900.0
_DESIGN_SIDEBAR_WIDTH = 640
_DESIGN_HEADER = (183, 62)
_DESIGN_HERO_HEIGHT = 184
_DESIGN_BUTTONS = ((244, 74), (259, 74))
_DESIGN_CARD = (538, 306)
_DESIGN_ROW = (504, 59)
_UNNAMED_PROJECT = "未命名项目"


def _read_project_manifest(project_path: Path) -> dict[str, object] | None:
    manifest_path = project_path / "project.json"
    try:
        payload = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    project_id = payload.get("project_id")
    if not isinstance(project_id, str) or not project_id.strip():
        return None
    return payload


def _single_project_directory(projects_dir: Path) -> Path | None:
    """Return the one valid project package below a workspace projects folder."""
    try:
        children = tuple(child for child in projects_dir.iterdir() if child.is_dir())
    except OSError:
        return None
    candidates = [
        child
        for child in children
        if (manifest := _read_project_manifest(child)) is not None
        and str(manifest.get("project_id") or "") == child.name
    ]
    return candidates[0] if len(candidates) == 1 else None


def _project_display_name(selected_path: Path) -> str:
    """Resolve recent project paths like the project opener and show manifest name."""
    selected = Path(selected_path).expanduser().resolve()
    if selected.parent.name == "projects":
        project_dir = selected
    else:
        projects_dir = selected if selected.name == "projects" else selected / "projects"
        project_dir = _single_project_directory(projects_dir)

    if project_dir is None:
        fallback = selected.name or str(selected)
        return _UNNAMED_PROJECT if fallback.casefold().startswith("prj_") else fallback

    manifest = _read_project_manifest(project_dir)
    if (
        selected.parent.name == "projects"
        and manifest is not None
        and str(manifest.get("project_id") or "") != selected.name
    ):
        manifest = None
    if manifest is None:
        fallback = project_dir.name or str(project_dir)
        return _UNNAMED_PROJECT if fallback.casefold().startswith("prj_") else fallback
    name = manifest.get("name")
    return name.strip() if isinstance(name, str) and name.strip() else _UNNAMED_PROJECT


class WelcomePillButton(QPushButton):
    """Welcome CTA with an antialiased Penpot pill independent of native style."""

    CORNER_RADIUS = 27.0

    # The pill is inset from the widget edge by this many logical px. A
    # shape that touches the widget boundary makes QGraphicsDropShadowEffect
    # bleed a square halo along the bitmap border on high-DPI Windows
    # (fractional scale factors); a small transparent margin around the
    # painted shape keeps the shadow following the rounded outline.
    EDGE_INSET = 2.0

    def paintEvent(self, event) -> None:  # noqa: N802
        del event
        if self.width() <= 0 or self.height() <= 0:
            return

        primary = self.property("uiRole") == "primary"
        if primary:
            fill = QColor("#334155" if self.isDown() else "#1E293B" if self.underMouse() else "#18181B")
            text_color = QColor("#FFFFFF")
        else:
            fill = QColor("#D1D5DB" if self.isDown() else "#E5E7EB" if self.underMouse() else "#F3F4F5")
            text_color = QColor("#000000")

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        scale = float(getattr(self, "_visual_scale", 1.0))
        inset = self.EDGE_INSET * scale
        rect = QRectF(self.rect()).adjusted(inset, inset, -inset - 1.0, -inset - 1.0)
        radius = min(self.CORNER_RADIUS * scale, rect.height() / 2.0)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(fill)
        painter.drawRoundedRect(rect, radius, radius)

        if self.hasFocus():
            focus_rect = rect.adjusted(1.0, 1.0, -1.0, -1.0)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QColor("#5D4EE4"))
            painter.drawRoundedRect(focus_rect, max(0.0, radius - 1.0), max(0.0, radius - 1.0))

        painter.setPen(text_color)
        painter.setFont(self.font())
        painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self.text())

    def set_visual_scale(self, scale: float) -> None:
        self._visual_scale = max(0.1, float(scale))
        self.update()


class WelcomeShadowCard(QFrame):
    """Self-painted rounded card for the welcome surface.

    The card outline is inset by :attr:`EDGE_INSET` and painted here instead
    of through a stylesheet background: a shape that touches the widget edge
    makes QGraphicsDropShadowEffect bleed a square halo along the bitmap
    border on high-DPI Windows (fractional scale factors).  Painting the
    rounded outline with a transparent margin keeps its drop shadow
    following the rounded corners.
    """

    EDGE_INSET = 2.0

    def __init__(
        self,
        *,
        corner_radius: float,
        border_color: str,
        object_name: str,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._corner_radius = float(corner_radius)
        self._border_color = QColor(border_color)
        self._visual_scale = 1.0
        self.setObjectName(object_name)
        # QSS keeps only transparent background/border for this object name;
        # the visible surface is painted below.
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)

    def paintEvent(self, event) -> None:  # noqa: N802
        del event
        if self.width() <= 0 or self.height() <= 0:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        inset = self.EDGE_INSET * self._visual_scale
        rect = QRectF(self.rect()).adjusted(inset, inset, -inset - 1.0, -inset - 1.0)
        radius = min(self._corner_radius * self._visual_scale, rect.height() / 2.0)
        path = QPainterPath()
        path.addRoundedRect(rect, radius, radius)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#FFFFFF"))
        painter.drawPath(path)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        border_path = QPainterPath()
        half_border = 0.75
        border_rect = rect.adjusted(half_border, half_border, -half_border, -half_border)
        border_path.addRoundedRect(
            border_rect,
            max(0.0, radius - half_border),
            max(0.0, radius - half_border),
        )
        painter.setPen(self._border_color)
        painter.drawPath(border_path)

    def set_visual_scale(self, scale: float) -> None:
        self._visual_scale = max(0.1, float(scale))
        self.update()


class RecentProjectRow(QToolButton):
    """Keyboard-accessible row for a persisted recent project path in Penpot card style."""

    def __init__(self, project_path: Path, position: int, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.project_path = project_path
        self.setObjectName("welcomeRecentRow")
        self.setProperty("recentKind", position)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAutoRaise(True)
        self.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        name_text = _project_display_name(project_path)
        self.setAccessibleName(f"Open recent project {name_text}")
        self.setToolTip(str(project_path))
        self.setFixedHeight(_DESIGN_ROW[1])
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(17, 9, 25, 9)
        layout.setSpacing(12)

        # Left project info (Title + description/path)
        info_layout = QVBoxLayout()
        info_layout.setContentsMargins(0, 0, 0, 0)
        info_layout.setSpacing(6)

        self.name_label = QLabel(name_text, objectName="welcomeRecentName")
        self.name_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.name_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

        desc_text = str(project_path)
        if len(desc_text) > 42:
            desc_text = "..." + desc_text[-39:]
        self.desc_label = QLabel(desc_text, objectName="welcomeRecentDesc")
        self.desc_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.desc_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

        info_layout.addWidget(self.name_label)
        info_layout.addWidget(self.desc_label)

        # Right date
        self.date_label = QLabel(self._date_label(project_path), objectName="welcomeRecentDate")
        # Penpot allocates a 71 px date text box.  Keep that width as the
        # minimum contract while allowing Qt's installed fallback font to
        # request a few extra pixels instead of clipping the first digit.
        self.date_label.setMinimumWidth(71)
        self.date_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.date_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

        layout.addLayout(info_layout, 1)
        layout.addWidget(self.date_label)

    @staticmethod
    def _date_label(project_path: Path) -> str:
        try:
            timestamp = project_path.stat().st_mtime
        except OSError:
            timestamp = datetime.now().timestamp()
        return datetime.fromtimestamp(timestamp).strftime("%Y-%m-%d")


class WelcomeLoadingCard(WelcomeShadowCard):
    """Golden Page styled loading card displayed during project launch."""

    def __init__(self, parent: QWidget | None = None) -> None:
        # Self-painted rounded surface (no stylesheet background): a shape
        # touching the widget edge bleeds a square halo into the drop
        # shadow on high-DPI Windows.
        super().__init__(
            corner_radius=16.0,
            border_color="#E2E8F0",
            object_name="welcomeLoadingCard",
            parent=parent,
        )
        self.setFixedSize(360, 160)

        # Drop shadow: 0px 14px 36px -10px rgba(15, 23, 42, 0.12).  The
        # vector effect keeps the shadow on the rounded outline — the
        # bitmap QGraphicsDropShadowEffect bleeds a square halo at high DPI.
        shadow = RoundedShadowEffect(
            16.0,
            grow=16,
            offset_y=14,
            color=QColor(15, 23, 42, 32),
            layers=8,
            parent=self,
        )
        self.setGraphicsEffect(shadow)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 24, 28, 24)
        layout.setSpacing(10)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.title_label = QLabel("正在打开项目…", self)
        self.title_label.setObjectName("welcomeLoadingTitle")
        title_font = self.title_label.font()
        title_font.setFamily("sans-serif")
        title_font.setPixelSize(16)
        title_font.setWeight(QFont.Weight.DemiBold)
        self.title_label.setFont(title_font)
        self.title_label.setStyleSheet("color: #18181B; border: none; background: transparent;")
        self.title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.progress_bar = QProgressBar(self)
        self.progress_bar.setObjectName("welcomeLoadingProgress")
        self.progress_bar.setRange(0, 0)  # Indeterminate spinner/marquee
        self.progress_bar.setFixedHeight(4)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setStyleSheet("""
            #welcomeLoadingProgress {
                border: none;
                border-radius: 2px;
                background-color: #F1F5F9;
            }
            #welcomeLoadingProgress::chunk {
                border-radius: 2px;
                background-color: #5D4EE4;
            }
        """)

        self.subtitle_label = QLabel("正在读取项目元数据…", self)
        self.subtitle_label.setObjectName("welcomeLoadingSubtitle")
        sub_font = self.subtitle_label.font()
        sub_font.setFamily("sans-serif")
        sub_font.setPixelSize(13)
        self.subtitle_label.setFont(sub_font)
        self.subtitle_label.setStyleSheet("color: #64748B; border: none; background: transparent;")
        self.subtitle_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.subtitle_label.setWordWrap(True)

        layout.addWidget(self.title_label)
        layout.addWidget(self.progress_bar)
        layout.addWidget(self.subtitle_label)

    def set_stage_text(self, text: str) -> None:
        self.subtitle_label.setText(text)

    def set_stage_busy(self, text: str) -> None:
        """Show the indeterminate bar with one stage's description."""
        self.progress_bar.setRange(0, 0)
        self.subtitle_label.setText(text)

    def set_stage_progress(self, completed: int, total: int, text: str) -> None:
        """Show counted progress: completed stages out of the real total.

        The ratio counts finished work units (stages with their own
        completion events) — it is never a time estimate and stages are
        never weighted by guesswork.
        """
        total = max(1, int(total))
        self.progress_bar.setRange(0, total)
        self.progress_bar.setValue(max(0, min(int(completed), total)))
        if 0 < completed < total:
            self.subtitle_label.setText(f"阶段 {completed}/{total} · {text}")
        else:
            self.subtitle_label.setText(text)


class WelcomePage(CoverBackground):
    """Welcome / Launch Page displayed when no project is open."""

    create_requested = Signal()
    open_requested = Signal(Path)  # selected project directory path

    LAST_PROJECT_DIR_KEY = "recent/last_opened_project_directory"
    RECENT_PROJECTS_KEY = "recent/opened_project_paths"
    MAX_RECENT_PROJECTS = 3

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        settings: QSettings | None = None,
        project_path_map_file: Path | None = None,
        repository_root: Path | None = None,
    ) -> None:
        super().__init__(image_path="", parent=parent)
        self._settings = settings or QSettings("HMET", "HMET Analyzer")
        self._project_path_map_file = project_path_map_file
        self._repository_root = repository_root
        self._recent_project_paths = self._load_recent_project_paths()
        self.recent_project_buttons: list[RecentProjectRow] = []
        self._intro_started = False
        self._layout_scale = 1.0
        self._last_responsive_metrics: tuple[int, ...] | None = None
        self._header_pixmap_size: QSize | None = None
        self._logo_pixmap = QPixmap()
        self.setObjectName("welcomePage")
        self._resize_update_scheduler = ResizeUpdateScheduler(
            self,
            self._apply_scheduled_responsive_metrics,
        )
        self.setup_ui()

    def setup_ui(self) -> None:
        # All three layers share one layout cell.  The layout owns their full
        # page geometry; no coordinate patches are needed when the window is
        # resized.
        page_layers = QGridLayout(self)
        page_layers.setContentsMargins(0, 0, 0, 0)
        page_layers.setSpacing(0)

        # Painted background layer with warm canvas (#FAF8F7), glasses and HUD
        self.background_layer = WelcomeBackground(self)
        page_layers.addWidget(self.background_layer, 0, 0)

        # Dynamic animated typography layer
        self.animation_widget = HMETBrandWidget(self)
        page_layers.addWidget(self.animation_widget, 0, 0)
        self.brand_layer = self.animation_widget

        content_root = QWidget(self)
        content_root.setObjectName("welcomeContentRoot")
        content_root.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        page_layers.addWidget(content_root, 0, 0)

        # 4. Golden Page Loading overlay (centered, parented directly to self, shown when opening a project)
        self.loading_overlay = QWidget(self)
        self.loading_overlay.setObjectName("welcomeLoadingOverlay")
        self.loading_overlay.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        overlay_layout = QVBoxLayout(self.loading_overlay)
        overlay_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.loading_card = WelcomeLoadingCard(self.loading_overlay)
        overlay_layout.addWidget(self.loading_card)
        self.loading_overlay.setVisible(False)

        main_layout = QHBoxLayout(content_root)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

        # Left Column: Interactive content area strictly following Penpot layout
        self.sidebar = QFrame()
        self.sidebar.setObjectName("welcomeSidebar")
        self.sidebar.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.sidebar.setMinimumWidth(_DESIGN_SIDEBAR_WIDTH)
        self.sidebar.setMaximumWidth(_DESIGN_SIDEBAR_WIDTH)
        sidebar_layout = QVBoxLayout(self.sidebar)
        sidebar_layout.setContentsMargins(64, 30, 0, 30)
        sidebar_layout.setSpacing(0)

        # 1. Top Header Logo (x: 64, y: 30, w: 183, h: 62)
        self.header_logo = QLabel(objectName="welcomeHeaderLogo")
        self._logo_pixmap = QPixmap(str(_LOGO_ASSET)) if _LOGO_ASSET.exists() else QPixmap()
        self.header_logo.setFixedSize(*_DESIGN_HEADER)
        self._set_header_pixmap(1.0)
        sidebar_layout.addWidget(self.header_logo)

        self._hero_gap = QSpacerItem(
            1, 74, QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed
        )
        sidebar_layout.addItem(self._hero_gap)

        # 2. Hero Title geometry spacer / contract label
        self.title_container = QWidget(objectName="welcomeTitleContainer")
        title_layout = QVBoxLayout(self.title_container)
        title_layout.setContentsMargins(19, 0, 0, 0)
        title_layout.setSpacing(0)
        self.app_logo = QLabel(objectName="welcomeTitle")
        self.app_logo.setTextFormat(Qt.TextFormat.RichText)
        # This QLabel is a transparent i18n contract.  HMETBrandWidget paints
        # the Page1 hero; retaining the source copy keeps the existing language
        # service and tests functional without duplicating visible glyphs.
        self.app_logo.setText("Head-Mounted Eye-Tracking Analysis Platform")
        self.app_logo.setProperty(
            "i18nSourceText", "Head-Mounted Eye-Tracking Analysis Platform"
        )
        self.app_logo.setWordWrap(True)
        title_font = self.app_logo.font()
        title_font.setFamily("sans-serif")
        title_font.setPixelSize(76)
        title_font.setWeight(QFont.Weight.ExtraBold)
        self.app_logo.setFont(title_font)
        self.app_logo.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.app_logo.setFixedHeight(_DESIGN_HERO_HEIGHT)
        # Transparent text so animation_widget renders the dynamic typography cleanly
        self.app_logo.setStyleSheet("color: transparent;")
        title_layout.addWidget(self.app_logo)
        sidebar_layout.addWidget(self.title_container)

        # Subtitle description label
        self.app_desc = QLabel(
            "Professional workspace for gaze data processing, fixation mapping, "
            "and semantic scene analysis.",
            objectName="welcomeDescription",
        )
        self.app_desc.setVisible(False)
        title_layout.addWidget(self.app_desc)

        self._action_gap = QSpacerItem(
            1, 55, QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed
        )
        sidebar_layout.addItem(self._action_gap)

        # 3. CTA Action Buttons (y: 405)
        self.action_container = QWidget(objectName="welcomeActionContainer")
        action_container_layout = QHBoxLayout(self.action_container)
        action_container_layout.setContentsMargins(16, 0, 0, 0)
        action_container_layout.setSpacing(0)
        self.action_row = QHBoxLayout()
        self.action_row.setContentsMargins(0, 0, 0, 0)
        self.action_row.setSpacing(35)
        action_container_layout.addLayout(self.action_row)

        self.createProjectButton = WelcomePillButton("Create New Project", objectName="welcomePrimaryButton")
        self.createProjectButton.setFixedSize(*_DESIGN_BUTTONS[0])
        self.createProjectButton.setProperty("uiRole", "primary")
        self.createProjectButton.setCursor(Qt.CursorShape.PointingHandCursor)
        self.createProjectButton.clicked.connect(self.create_requested.emit)
        
        # A small down/left lift follows the same inset rounded pill path.
        self.create_button_shadow = RoundedShadowEffect(
            27.0,
            grow=6,
            offset_x=-3,
            offset_y=4,
            edge_inset=WelcomePillButton.EDGE_INSET,
            color=QColor(15, 23, 42, 34),
            layers=48,
            parent=self.createProjectButton,
        )
        self.createProjectButton.setGraphicsEffect(self.create_button_shadow)
        self.action_row.addWidget(self.createProjectButton)

        self.openProjectButton = WelcomePillButton("Open recent Project", objectName="welcomeSecondaryButton")
        self.openProjectButton.setProperty("i18nSourceText", "Open recent Project")
        self.openProjectButton.setFixedSize(*_DESIGN_BUTTONS[1])
        self.openProjectButton.setProperty("uiRole", "secondary")
        self.openProjectButton.setCursor(Qt.CursorShape.PointingHandCursor)
        self.openProjectButton.clicked.connect(self._on_open_clicked)
        self.action_row.addWidget(self.openProjectButton)

        sidebar_layout.addWidget(self.action_container)

        self._card_gap = QSpacerItem(
            1, 54, QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed
        )
        sidebar_layout.addItem(self._card_gap)

        # 4. Recent Projects Card (x: 81, y: 533, w: 538, h: 306)
        self.card_container = QWidget(objectName="welcomeCardContainer")
        card_container_layout = QHBoxLayout(self.card_container)
        card_container_layout.setContentsMargins(17, 0, 0, 0)
        card_container_layout.setSpacing(0)
        self.recent_card = WelcomeShadowCard(
            corner_radius=24.0,
            border_color="#F1F5F9",
            object_name="welcomeRecentCard",
        )
        self.recent_card.setFixedSize(*_DESIGN_CARD)
        card_container_layout.addWidget(self.recent_card)
        
        # A low-opacity rounded lift keeps the card edges soft and visible.
        self.recent_card_shadow = RoundedShadowEffect(
            24.0,
            grow=7,
            offset_x=-3,
            offset_y=5,
            edge_inset=WelcomeShadowCard.EDGE_INSET,
            color=QColor(15, 23, 42, 24),
            layers=48,
            parent=self.recent_card,
        )
        self.recent_card.setGraphicsEffect(self.recent_card_shadow)

        card_layout = QVBoxLayout(self.recent_card)
        card_layout.setContentsMargins(15, 14, 15, 19)
        card_layout.setSpacing(0)

        self.card_header = QWidget(objectName="welcomeRecentHeader")
        self.card_header.setFixedHeight(49)
        card_header_layout = QVBoxLayout(self.card_header)
        card_header_layout.setContentsMargins(10, 0, 0, 0)
        card_header_layout.setSpacing(9)
        card_header_layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        self.recent_title = QLabel("Recent Project", objectName="welcomeRecentTitle")
        self.recent_subtitle = QLabel("Active Sprint & Project Tracker", objectName="welcomeRecentSubtitle")
        for label in (self.recent_title, self.recent_subtitle):
            label.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)

        card_header_layout.addWidget(self.recent_title)
        card_header_layout.addWidget(self.recent_subtitle)
        card_layout.addWidget(self.card_header)

        self._list_gap = QSpacerItem(
            1, 15, QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed
        )
        card_layout.addItem(self._list_gap)

        self.recent_empty = QLabel("No recent projects yet.", objectName="welcomeRecentEmpty")
        self.recent_empty.setWordWrap(True)
        self.recent_project_list = QWidget(objectName="welcomeRecentList")
        self.recent_project_list_layout = QVBoxLayout(self.recent_project_list)
        self.recent_project_list_layout.setContentsMargins(0, 0, 0, 0)
        self.recent_project_list_layout.setSpacing(16)
        self.recent_project_list_layout.setAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop
        )

        card_layout.addWidget(self.recent_empty)
        card_layout.addWidget(self.recent_project_list)
        sidebar_layout.addWidget(self.card_container)
        sidebar_layout.addStretch(1)

        # Scroll Area for responsive height
        self.sidebar_scroll = QScrollArea(objectName="welcomeSidebarScroll")
        self.sidebar_scroll.setWidgetResizable(True)
        self.sidebar_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.sidebar_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.sidebar_scroll.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.sidebar_scroll.viewport().setObjectName("welcomeContentViewport")
        self.sidebar_scroll.viewport().setAutoFillBackground(False)
        self.sidebar_scroll.viewport().setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.sidebar_scroll.setWidget(self.sidebar)
        self.sidebar_scroll.setMinimumWidth(_DESIGN_SIDEBAR_WIDTH)
        self.sidebar_scroll.setMaximumWidth(_DESIGN_SIDEBAR_WIDTH)
        self.content_layer = self.sidebar_scroll

        # Right Column placeholder
        self.visual_area = QFrame()
        self.visual_area.setObjectName("welcomeRightArea")
        self.visual_area.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

        # Left content + Right artwork area
        main_layout.addWidget(self.sidebar_scroll, stretch=0)
        main_layout.addWidget(self.visual_area, stretch=1)
        self._render_recent_projects()
        self._apply_responsive_metrics(1.0)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self.animation_widget.raise_()
        self._apply_responsive_metrics(self._responsive_scale())
        if self._intro_started:
            return
        self._intro_started = True
        self.animation_widget.start()

    def resizeEvent(self, event: QResizeEvent) -> None:  # noqa: N802
        super().resizeEvent(event)
        if (
            hasattr(self, "loading_overlay")
            and self.loading_overlay is not None
            and self.loading_overlay.geometry() != self.rect()
        ):
            self.loading_overlay.setGeometry(self.rect())
        self._resize_update_scheduler.request()

    def _apply_scheduled_responsive_metrics(self) -> None:
        self._apply_responsive_metrics(self._responsive_scale())


    def _responsive_scale(self) -> float:
        """Fit Page1's 1440×900 design grid into narrower production windows."""
        if self.width() <= 0 or self.height() <= 0:
            return 1.0
        return max(0.5, min(1.0, self.width() / _DESIGN_WIDTH, self.height() / _DESIGN_HEIGHT))

    @staticmethod
    def _px(value: float, scale: float) -> int:
        return max(1, round(value * scale))

    def _set_header_pixmap(self, scale: float) -> None:
        if self._logo_pixmap.isNull():
            return
        size = QSize(self._px(_DESIGN_HEADER[0], scale), self._px(_DESIGN_HEADER[1], scale))
        if self._header_pixmap_size == size:
            return
        self.header_logo.setPixmap(
            self._logo_pixmap.scaled(
                size,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        )
        self._header_pixmap_size = size

    def _apply_responsive_metrics(self, scale: float) -> None:
        """Update layout-owned metrics while preserving the Page1 grid at 1×."""
        metric_bases = (
            _DESIGN_SIDEBAR_WIDTH,
            *_DESIGN_HEADER,
            _DESIGN_HERO_HEIGHT,
            76, 74, 55, 54, 16, 35, 18,
            *_DESIGN_BUTTONS[0],
            *_DESIGN_BUTTONS[1],
            17, *_DESIGN_CARD, 15, 14, 19, 20, 13, 14, 49, 15, 16,
            *_DESIGN_ROW, 71, 14, 13, 13,
        )
        signature = tuple(self._px(value, scale) for value in metric_bases)
        self._layout_scale = scale
        if signature == self._last_responsive_metrics:
            return
        self._last_responsive_metrics = signature
        sidebar_width = self._px(_DESIGN_SIDEBAR_WIDTH, scale)
        self.sidebar_scroll.setMinimumWidth(sidebar_width)
        self.sidebar_scroll.setMaximumWidth(sidebar_width)
        self.sidebar.setMinimumWidth(sidebar_width)
        self.sidebar.setMaximumWidth(sidebar_width)

        sidebar_layout = self.sidebar.layout()
        if isinstance(sidebar_layout, QVBoxLayout):
            sidebar_layout.setContentsMargins(
                self._px(64, scale),
                self._px(30, scale),
                0,
                self._px(30, scale),
            )
        self.header_logo.setFixedSize(
            self._px(_DESIGN_HEADER[0], scale),
            self._px(_DESIGN_HEADER[1], scale),
        )
        self._set_header_pixmap(scale)
        self.title_container.layout().setContentsMargins(self._px(19, scale), 0, 0, 0)
        self.app_logo.setFixedHeight(self._px(_DESIGN_HERO_HEIGHT, scale))
        title_font = self.app_logo.font()
        title_font.setPixelSize(self._px(76, scale))
        self.app_logo.setFont(title_font)

        self._hero_gap.changeSize(1, self._px(74, scale), QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
        self._action_gap.changeSize(1, self._px(55, scale), QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
        button_bottom_pad = ceil(7.0 * scale + 1.0)
        card_bottom_pad = ceil(9.0 * scale + 1.0)
        self._card_gap.changeSize(
            1,
            max(0, self._px(54, scale) - button_bottom_pad),
            QSizePolicy.Policy.Minimum,
            QSizePolicy.Policy.Fixed,
        )
        self.action_container.layout().setContentsMargins(
            self._px(16, scale), 0, 0, button_bottom_pad
        )
        self.action_row.setSpacing(self._px(35, scale))
        for button in (self.createProjectButton, self.openProjectButton):
            self._set_font_size(button, 18, scale)
        self.createProjectButton.setFixedSize(
            self._px(_DESIGN_BUTTONS[0][0], scale), self._px(_DESIGN_BUTTONS[0][1], scale)
        )
        self.createProjectButton.set_visual_scale(scale)
        self.create_button_shadow.set_scale(scale)
        self.openProjectButton.setFixedSize(
            self._px(_DESIGN_BUTTONS[1][0], scale), self._px(_DESIGN_BUTTONS[1][1], scale)
        )
        self.action_container.setFixedHeight(
            self._px(_DESIGN_BUTTONS[0][1], scale) + button_bottom_pad
        )

        self.card_container.layout().setContentsMargins(
            self._px(17, scale), 0, 0, card_bottom_pad
        )
        self.recent_card.setFixedSize(
            self._px(_DESIGN_CARD[0], scale), self._px(_DESIGN_CARD[1], scale)
        )
        self.recent_card.set_visual_scale(scale)
        self.recent_card_shadow.set_scale(scale)
        self.recent_card.layout().setContentsMargins(
            self._px(15, scale), self._px(14, scale), self._px(15, scale), self._px(19, scale)
        )
        self._set_font_size(self.recent_title, 20, scale)
        self._set_font_size(self.recent_subtitle, 13, scale)
        self._set_font_size(self.recent_empty, 14, scale)
        self.card_header.setFixedHeight(self._px(49, scale))
        self._list_gap.changeSize(1, self._px(15, scale), QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
        self.recent_project_list_layout.setSpacing(self._px(16, scale))
        for row in self.recent_project_buttons:
            row.setFixedSize(self._px(_DESIGN_ROW[0], scale), self._px(_DESIGN_ROW[1], scale))
            row.date_label.setMinimumWidth(self._px(71, scale))
            self._set_font_size(row.name_label, 14, scale)
            self._set_font_size(row.desc_label, 13, scale)
            self._set_font_size(row.date_label, 13, scale)

    @staticmethod
    def _set_font_size(widget: QWidget, base_size: int, scale: float) -> None:
        font = widget.font()
        pixel_size = max(1, round(base_size * scale))
        if font.pixelSize() == pixel_size:
            return
        font.setPixelSize(pixel_size)
        widget.setFont(font)

    @property
    def recent_project_entries(self) -> tuple[Path, ...]:
        return tuple(self._recent_project_paths)

    def _load_recent_project_paths(self) -> list[Path]:
        raw = self._settings.value(self.RECENT_PROJECTS_KEY, [])
        if isinstance(raw, str):
            raw = [raw]
        paths: list[Path] = []
        for value in raw or []:
            candidate = resolve_recent_project_path(
                str(value),
                mapping_file=self._project_path_map_file,
                repository_root=self._repository_root,
            )
            if candidate.is_dir() and candidate not in paths:
                paths.append(candidate)
            if len(paths) >= self.MAX_RECENT_PROJECTS:
                break
        return paths

    def _render_recent_projects(self) -> None:
        while self.recent_project_list_layout.count():
            item = self.recent_project_list_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()
        self.recent_project_buttons.clear()
        self.recent_empty.setVisible(not self._recent_project_paths)
        self.recent_project_list.setVisible(bool(self._recent_project_paths))
        for index, project_path in enumerate(self._recent_project_paths):
            row = RecentProjectRow(project_path, index, self.recent_project_list)
            row.clicked.connect(
                lambda _checked=False, path=project_path: self.open_requested.emit(path)
            )
            self.recent_project_list_layout.addWidget(row)
            self.recent_project_buttons.append(row)

    def _on_open_clicked(self) -> None:
        initial_dir = str(self._settings.value(self.LAST_PROJECT_DIR_KEY, ""))
        if not initial_dir or not Path(initial_dir).is_dir():
            initial_dir = str(Path.home())
        dir_path = QFileDialog.getExistingDirectory(
            self, "Open Project Directory", initial_dir
        )
        if dir_path:
            self.open_requested.emit(Path(dir_path))

    def remember_opened_project(self, selected_path: Path) -> None:
        """Persist only a successfully opened project location."""
        resolved = Path(selected_path).expanduser().resolve()
        if resolved.parent.name == "projects":
            resolved = resolved.parent.parent
        elif resolved.name == "projects":
            resolved = resolved.parent
        self._settings.setValue(self.LAST_PROJECT_DIR_KEY, str(resolved))
        project_path = Path(selected_path).expanduser().resolve()
        self._recent_project_paths = [
            project_path,
            *[path for path in self._recent_project_paths if path != project_path],
        ][: self.MAX_RECENT_PROJECTS]
        self._settings.setValue(
            self.RECENT_PROJECTS_KEY,
            [str(path) for path in self._recent_project_paths],
        )
        self._settings.sync()
        self._render_recent_projects()
        self._apply_responsive_metrics(self._layout_scale)

    def forget_project_path(self, selected_path: Path) -> None:
        """Remove a deleted project from the persisted recent-project list."""
        project_path = Path(selected_path).expanduser().resolve()
        filtered_paths = [
            path
            for path in self._recent_project_paths
            if path.expanduser().resolve() != project_path
        ]
        if len(filtered_paths) == len(self._recent_project_paths):
            return
        self._recent_project_paths = filtered_paths
        self._settings.setValue(
            self.RECENT_PROJECTS_KEY,
            [str(path) for path in self._recent_project_paths],
        )
        self._settings.sync()
        self._render_recent_projects()
        self._apply_responsive_metrics(self._layout_scale)

    def set_project_opening(self, opening: bool, stage_text: str | None = None) -> None:
        """Prevent duplicate launch requests while the project snapshot loads, and show loading overlay."""
        enabled = not opening
        self.createProjectButton.setEnabled(enabled)
        self.openProjectButton.setEnabled(enabled)
        for row in self.recent_project_buttons:
            row.setEnabled(enabled)

        if opening:
            if stage_text:
                self.loading_card.set_stage_text(stage_text)
            self.loading_overlay.setGeometry(self.rect())
            self.loading_overlay.setVisible(True)
            self.loading_overlay.raise_()
        else:
            self.loading_overlay.setVisible(False)

    def set_loading_stage(self, stage_text: str) -> None:
        """Update the loading stage text on the card."""
        self.loading_card.set_stage_text(stage_text)

    def set_stage_busy(self, stage_text: str) -> None:
        """Show an indeterminate stage description on the loading card."""
        self.loading_card.set_stage_busy(stage_text)

    def set_stage_progress(self, completed: int, total: int, stage_text: str) -> None:
        """Forward counted stage progress (completed work units) to the card."""
        self.loading_card.set_stage_progress(completed, total, stage_text)
