"""Penpot Page3 existing-project selection surface."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import QAction, QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from hmet_analyzer.app.widgets.cover_background import CoverBackground
from hmet_analyzer.app.widgets.resize_scheduler import (
    ResizeUpdateScheduler,
    is_interactive_resize_active,
)
from hmet_analyzer.application.ports.project_port import ProjectView

_ASSETS_DIR = Path(__file__).resolve().parents[2] / "assets"
_HUD_ASSET = _ASSETS_DIR / "hud_graphics.png"
_DESIGN_WIDTH = 1440
_DESIGN_HEIGHT = 900
_CONTENT_MARGIN = 64


def _draw_icon(kind: str, color: str = "#64748B", size: int = 24) -> QPixmap:
    """Draw the small outline glyphs used by Page3 without Unicode fallbacks."""
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.scale(size / 24.0, size / 24.0)
    pen = QPen(QColor(color))
    pen.setWidthF(1.8)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)

    if kind == "search":
        painter.drawEllipse(4, 4, 14, 14)
        painter.drawLine(14, 14, 20, 20)
    elif kind == "plus":
        painter.drawLine(12, 5, 12, 19)
        painter.drawLine(5, 12, 19, 12)
    elif kind == "folder":
        path = QPainterPath()
        path.moveTo(3, 7)
        path.lineTo(9, 7)
        path.lineTo(11, 5)
        path.lineTo(21, 5)
        path.lineTo(21, 19)
        path.lineTo(3, 19)
        path.closeSubpath()
        painter.drawPath(path)
    elif kind == "clock":
        painter.drawEllipse(4, 4, 16, 16)
        painter.drawLine(12, 12, 12, 7)
        painter.drawLine(12, 12, 16, 14)
    elif kind == "database":
        painter.drawEllipse(5, 4, 14, 6)
        painter.drawArc(5, 4, 14, 15, 180 * 16, 180 * 16)
        painter.drawArc(5, 10, 14, 10, 180 * 16, 180 * 16)
    elif kind == "chart":
        painter.drawLine(5, 19, 5, 11)
        painter.drawLine(11, 19, 11, 7)
        painter.drawLine(17, 19, 17, 4)
    elif kind == "chevron":
        painter.drawLine(8, 6, 15, 12)
        painter.drawLine(15, 12, 8, 18)

    painter.end()
    return pixmap


class _ProjectCard(QFrame):
    """Keyboard- and pointer-accessible visual project card."""

    clicked = Signal()

    def __init__(self, project: ProjectView, path_text: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.project_id = project.project_id
        self.search_text = f"{project.name} {project.project_id} {path_text}".lower()
        self.setObjectName("projectSelectionProjectCard")
        self.setFixedSize(820, 96)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName(f"Open project {project.name}")
        self.setToolTip(path_text)

        row = QHBoxLayout(self)
        row.setContentsMargins(20, 0, 40, 0)
        row.setSpacing(0)

        icon_box = QFrame()
        icon_box.setObjectName("projectSelectionIconBox")
        icon_box.setFixedSize(56, 56)
        icon_box_layout = QVBoxLayout(icon_box)
        icon_box_layout.setContentsMargins(0, 0, 0, 0)
        icon_box_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        icon_label = QLabel(icon_box)
        icon_label.setObjectName("projectSelectionFolderIcon")
        icon_label.setFixedSize(24, 24)
        icon_label.setPixmap(_draw_icon("folder", "#6366F1", 24))
        icon_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        icon_box_layout.addWidget(icon_label, 0, Qt.AlignmentFlag.AlignCenter)
        row.addWidget(icon_box, 0, Qt.AlignmentFlag.AlignVCenter)
        row.addSpacing(16)

        details_host = QWidget()
        details_host.setObjectName("projectSelectionCardDetailsHost")
        details_host_layout = QVBoxLayout(details_host)
        details_host_layout.setContentsMargins(0, 18, 0, 13)
        details_host_layout.setSpacing(0)
        details_widget = QWidget()
        details_widget.setFixedHeight(65)
        details = QVBoxLayout()
        details_widget.setLayout(details)
        details.setContentsMargins(0, 0, 0, 0)
        details.setSpacing(0)
        self.name_label = QLabel(project.name)
        self.name_label.setObjectName("projectSelectionCardName")
        self.name_label.setFixedHeight(22)
        self.name_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        details.addWidget(self.name_label)
        details.addSpacing(5)

        metadata = QHBoxLayout()
        metadata.setContentsMargins(0, 0, 0, 0)
        metadata.setSpacing(6)
        metadata.addWidget(self._icon_label("clock", "#64748B", 14))
        metadata.addWidget(
            self._text_label(
                f"最后编辑：{project.created_at_utc.strftime('%Y-%m-%d %H:%M')}"
            )
        )
        metadata.addWidget(self._text_label("•", "#94A3B8"))
        metadata.addWidget(self._icon_label("database", "#64748B", 14))
        metadata.addWidget(self._text_label(f"记录数：{project.recording_count}"))
        metadata.addStretch()
        details.addLayout(metadata)
        details.addSpacing(7)

        self.path_label = QLabel(path_text)
        self.path_label.setObjectName("projectSelectionCardPath")
        self.path_label.setFixedHeight(15)
        self.path_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        details.addWidget(self.path_label)
        details_host_layout.addWidget(details_widget)
        row.addWidget(details_host, 1, Qt.AlignmentFlag.AlignVCenter)

        metric = QWidget()
        metric.setFixedSize(64, 48)
        metric_layout = QVBoxLayout(metric)
        metric_layout.setContentsMargins(0, 0, 0, 0)
        metric_layout.setSpacing(2)
        metric_top = QHBoxLayout()
        metric_top.setContentsMargins(0, 0, 0, 0)
        metric_top.setSpacing(0)
        metric_top.addWidget(self._icon_label("chart", "#6366F1", 24))
        count_label = QLabel(str(project.recording_count))
        count_label.setObjectName("projectSelectionMetricValue")
        count_label.setFixedHeight(22)
        count_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        metric_top.addWidget(count_label)
        metric_layout.addLayout(metric_top)
        metric_caption = QLabel("记录数")
        metric_caption.setObjectName("projectSelectionMetricCaption")
        metric_caption.setAlignment(Qt.AlignmentFlag.AlignCenter)
        metric_caption.setFixedHeight(15)
        metric_caption.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        metric_layout.addWidget(metric_caption)
        row.addWidget(metric, 0, Qt.AlignmentFlag.AlignVCenter)
        row.addSpacing(28)

        arrow_host = QWidget()
        arrow_host.setFixedSize(24, 28)
        arrow_layout = QVBoxLayout(arrow_host)
        arrow_layout.setContentsMargins(0, 4, 0, 0)
        arrow_layout.setSpacing(0)
        self.arrow_btn = QToolButton()
        self.arrow_btn.setObjectName("projectSelectionCardArrow")
        self.arrow_btn.setFixedSize(24, 24)
        self.arrow_btn.setIcon(QIcon(_draw_icon("chevron", "#94A3B8", 24)))
        self.arrow_btn.setIconSize(QSize(24, 24))
        self.arrow_btn.setAutoRaise(True)
        self.arrow_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.arrow_btn.clicked.connect(self.clicked.emit)
        arrow_layout.addWidget(self.arrow_btn)
        row.addWidget(arrow_host, 0, Qt.AlignmentFlag.AlignVCenter)

    @staticmethod
    def _icon_label(kind: str, color: str, size: int) -> QLabel:
        label = QLabel()
        label.setFixedSize(size, size)
        label.setPixmap(_draw_icon(kind, color, size))
        label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        return label

    @staticmethod
    def _text_label(text: str, color: str = "#64748B") -> QLabel:
        label = QLabel(text)
        label.setObjectName(
            "projectSelectionCardMetaMuted"
            if color == "#94A3B8"
            else "projectSelectionCardMeta"
        )
        label.setFixedHeight(16)
        label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        return label

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.clicked.emit()
            event.accept()
            return
        super().keyPressEvent(event)


class ProjectSelectionPage(CoverBackground):
    """List projects in the current V01 workspace using Penpot Page3 cards."""

    project_confirmed = Signal(str)
    project_delete_requested = Signal(str)
    project_rename_requested = Signal(str, str)
    project_edit_requested = Signal(str)
    settings_requested = Signal()
    route_requested = Signal(object)
    open_other_project_requested = Signal()
    # Routed to the existing create-project flow (Welcome's create entry).
    create_project_requested = Signal()

    REFERENCE_PAGE_MARGIN = 64

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(image_path="", parent=parent)
        self.setObjectName("projectSelectionPage")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._hud_pixmap = QPixmap(str(_HUD_ASSET)) if _HUD_ASSET.exists() else QPixmap()
        self._projects: list[ProjectView] = []
        self._card_widgets: list[_ProjectCard] = []
        self._resize_update_scheduler = ResizeUpdateScheduler(
            self,
            self._update_selection_margins,
        )
        self._build_ui()
        self._update_selection_margins()

    def paintEvent(self, event) -> None:  # noqa: N802
        del event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(
            QPainter.RenderHint.SmoothPixmapTransform,
            not is_interactive_resize_active(),
        )
        painter.fillRect(self.rect(), QColor("#FAF8F7"))
        if not self._hud_pixmap.isNull() and self.width() > 0 and self.height() > 0:
            scale_x = self.width() / _DESIGN_WIDTH
            scale_y = self.height() / _DESIGN_HEIGHT
            painter.drawPixmap(
                QRectF(
                    371.0 * scale_x,
                    237.0 * scale_y,
                    982.0 * scale_x,
                    655.0 * scale_y,
                ).toRect(),
                self._hud_pixmap,
            )
        # The structured source specifies elevation for cards only. Controls
        # retain their documented borders without an invented shadow token.
        for card in self._card_widgets:
            self._draw_surface_shadow(painter, card, 16.0, 10)

    def _draw_surface_shadow(
        self,
        painter: QPainter,
        widget: QWidget,
        radius: float,
        max_alpha: int,
    ) -> None:
        """Paint a small stable shadow beneath a child surface."""
        if widget.isHidden() or widget.width() <= 0 or widget.height() <= 0:
            return
        top_left = widget.mapTo(self, widget.rect().topLeft())
        rect = QRectF(
            float(top_left.x()),
            float(top_left.y()),
            float(widget.width()),
            float(widget.height()),
        )
        painter.save()
        outside_path = QPainterPath()
        outside_path.addRect(QRectF(self.rect()))
        outside_path.addRoundedRect(rect, radius, radius)
        outside_path.setFillRule(Qt.FillRule.OddEvenFill)
        painter.setClipPath(outside_path, Qt.ClipOperation.IntersectClip)
        painter.setPen(Qt.PenStyle.NoPen)
        for spread in range(9, 0, -1):
            falloff = 1.0 - spread / 10.0
            shadow_alpha = int(max_alpha * falloff * falloff)
            if shadow_alpha <= 0:
                continue
            shadow_color = QColor("#18181B")
            shadow_color.setAlpha(shadow_alpha)
            painter.setBrush(shadow_color)
            horizontal_spread = spread * 0.7
            shadow_rect = rect.adjusted(
                -horizontal_spread,
                3.0 - spread * 0.15,
                horizontal_spread,
                3.0 + spread * 0.9,
            )
            shadow_radius = radius + spread * 0.2
            painter.drawRoundedRect(shadow_rect, shadow_radius, shadow_radius)
        painter.restore()

    def _build_ui(self) -> None:
        self._root_layout = QVBoxLayout(self)
        # The fixed window-level TopNavigation owns Page3's header.  The
        # 44 px inset starts Page3 content at y=124 beneath its shared 80 px
        # Summary-style chrome, matching the Penpot content grid.
        self._root_layout.setContentsMargins(0, 44, 0, 0)
        self._root_layout.setSpacing(0)

        content = QWidget()
        content.setObjectName("projectSelectionContent")
        self._content_layout = QVBoxLayout(content)
        self._content_layout.setContentsMargins(_CONTENT_MARGIN, 0, _CONTENT_MARGIN, 0)
        self._content_layout.setSpacing(0)
        self._root_layout.addWidget(content, 1)

        title_block = QWidget()
        title_block.setFixedHeight(66)
        title_layout = QVBoxLayout(title_block)
        title_layout.setContentsMargins(0, 0, 0, 0)
        title_layout.setSpacing(9)
        self.title_label = QLabel("Select a project")
        self.title_label.setObjectName("projectSelectionTitle")
        self.title_label.setProperty("i18nSourceText", "Select a project")
        self.title_label.setFixedHeight(39)
        self.subtitle_label = QLabel("Open recent projects and continue analysis.")
        self.subtitle_label.setObjectName("projectSelectionDescription")
        self.subtitle_label.setProperty(
            "i18nSourceText", "Open recent projects and continue analysis."
        )
        self.subtitle_label.setFixedHeight(17)
        title_layout.addWidget(self.title_label)
        title_layout.addWidget(self.subtitle_label)
        self._content_layout.addWidget(title_block)
        self._content_layout.addSpacing(22)

        controls = QWidget()
        controls.setFixedHeight(48)
        controls_layout = QHBoxLayout(controls)
        controls_layout.setContentsMargins(0, 0, 0, 0)
        controls_layout.setSpacing(16)
        self.search_input = QLineEdit()
        self.search_input.setObjectName("projectSelectionSearch")
        self.search_input.setFixedSize(340, 44)
        self.search_input.setPlaceholderText("Search by project name or path")
        self.search_input.setProperty(
            "i18nSourcePlaceholder", "Search by project name or path"
        )
        self.search_input.addAction(
            QIcon(_draw_icon("search", "#94A3B8", 24)),
            QLineEdit.ActionPosition.LeadingPosition,
        )
        self.search_input.textChanged.connect(self._filter_cards)
        controls_layout.addWidget(self.search_input)

        # Primary entry: the workspace can always start a new project, even
        # when the recent list is empty. It routes into the existing create
        # form; both this button and the empty-state twin share one signal.
        self.create_btn = QPushButton("New project")
        self.create_btn.setObjectName("projectSelectionCreateButton")
        self.create_btn.setProperty("i18nSourceText", "New project")
        self.create_btn.setIcon(QIcon(_draw_icon("plus", "#FFFFFF", 24)))
        self.create_btn.setIconSize(QSize(18, 18))
        self.create_btn.setFixedSize(140, 44)
        self.create_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.create_btn.clicked.connect(self.create_project_requested.emit)
        controls_layout.addWidget(self.create_btn)

        self.open_other_btn = QPushButton("Open another project")
        self.open_other_btn.setObjectName("projectSelectionOpenButton")
        self.open_other_btn.setProperty("i18nSourceText", "Open another project")
        self.open_other_btn.setIcon(QIcon(_draw_icon("folder", "#6366F1", 24)))
        self.open_other_btn.setIconSize(QSize(24, 24))
        self.open_other_btn.setFixedSize(150, 44)
        self.open_other_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.open_other_btn.clicked.connect(self.open_other_project_requested.emit)
        open_other_host = QWidget()
        open_other_host.setFixedSize(150, 48)
        open_other_layout = QVBoxLayout(open_other_host)
        open_other_layout.setContentsMargins(0, 0, 0, 0)
        open_other_layout.setSpacing(0)
        open_other_layout.addWidget(self.open_other_btn)
        controls_layout.addWidget(open_other_host)
        controls_layout.addStretch(1)
        self._content_layout.addWidget(controls)
        self._content_layout.addSpacing(20)

        self.list_scroll = QScrollArea()
        self.list_scroll.setObjectName("projectSelectionScroll")
        self.list_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.list_scroll.setWidgetResizable(False)
        self.list_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.list_scroll.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.list_scroll.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

        self.list_content = QWidget()
        self.list_content.setObjectName("projectSelectionListContent")
        self.list_content.setFixedWidth(820)
        self._card_layout = QVBoxLayout(self.list_content)
        self._card_layout.setContentsMargins(0, 0, 0, 0)
        self._card_layout.setSpacing(16)
        self.empty_label = QLabel("No projects are available in this workspace.")
        self.empty_label.setObjectName("projectSelectionEmpty")
        self.empty_label.setProperty(
            "i18nSourceText", "No projects are available in this workspace."
        )
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_label.setFixedHeight(180)
        self.empty_label.hide()
        self._card_layout.addWidget(self.empty_label)

        # Guided empty state for a workspace without any recent project: the
        # two actions emit the same signals as the top controls, so both
        # entries share one create/open path by construction.
        self.empty_state = QWidget()
        self.empty_state.setObjectName("projectSelectionEmptyState")
        empty_layout = QVBoxLayout(self.empty_state)
        empty_layout.setContentsMargins(0, 56, 0, 0)
        empty_layout.setSpacing(0)
        empty_title = QLabel("No recent projects yet")
        empty_title.setObjectName("projectSelectionEmptyTitle")
        empty_title.setProperty("i18nSourceText", "No recent projects yet")
        empty_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty_title.setFixedHeight(24)
        empty_hint = QLabel(
            "Create a new project, or open an existing HMET project."
        )
        empty_hint.setObjectName("projectSelectionEmptyHint")
        empty_hint.setProperty(
            "i18nSourceText",
            "Create a new project, or open an existing HMET project.",
        )
        empty_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty_hint.setFixedHeight(17)
        empty_actions = QWidget()
        empty_actions_layout = QHBoxLayout(empty_actions)
        empty_actions_layout.setContentsMargins(0, 0, 0, 0)
        empty_actions_layout.setSpacing(12)
        empty_actions_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_create_btn = QPushButton("New project")
        self.empty_create_btn.setObjectName("projectSelectionCreateButton")
        self.empty_create_btn.setProperty("i18nSourceText", "New project")
        self.empty_create_btn.setIcon(QIcon(_draw_icon("plus", "#FFFFFF", 24)))
        self.empty_create_btn.setIconSize(QSize(18, 18))
        self.empty_create_btn.setFixedSize(140, 44)
        self.empty_create_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.empty_create_btn.clicked.connect(self.create_project_requested.emit)
        self.empty_open_btn = QPushButton("Open another project")
        self.empty_open_btn.setObjectName("projectSelectionOpenButton")
        self.empty_open_btn.setProperty("i18nSourceText", "Open another project")
        self.empty_open_btn.setIcon(QIcon(_draw_icon("folder", "#6366F1", 24)))
        self.empty_open_btn.setIconSize(QSize(24, 24))
        self.empty_open_btn.setFixedSize(150, 44)
        self.empty_open_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.empty_open_btn.clicked.connect(self.open_other_project_requested.emit)
        empty_actions_layout.addWidget(self.empty_create_btn)
        empty_actions_layout.addWidget(self.empty_open_btn)
        empty_layout.addWidget(empty_title)
        empty_layout.addSpacing(10)
        empty_layout.addWidget(empty_hint)
        empty_layout.addSpacing(24)
        empty_layout.addWidget(empty_actions)
        self.empty_state.hide()
        self._card_layout.addWidget(self.empty_state)
        self.list_scroll.setWidget(self.list_content)
        self._content_layout.addWidget(self.list_scroll, 1)

        # Keep the old table and confirmation button as hidden compatibility
        # surfaces for existing tests and controller-facing code.
        self.table = QTableWidget(0, 4, self)
        self.table.setObjectName("projectSelectionTable")
        self.table.setHorizontalHeaderLabels(
            ["Project name", "Project ID", "Recordings", "Created (UTC)"]
        )
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._show_context_menu)
        self.table.verticalHeader().hide()
        self.table.hide()
        self.table.itemSelectionChanged.connect(self._selection_changed)

        self.confirm_btn = QPushButton("Confirm", self)
        self.confirm_btn.setObjectName("projectSelectionConfirmButton")
        self.confirm_btn.setFixedSize(158, 44)
        self.confirm_btn.setEnabled(False)
        self.confirm_btn.clicked.connect(self._confirm)
        self.confirm_btn.hide()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._resize_update_scheduler.request()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._update_selection_margins()
        # Page3 can be shown before its stacked parent has activated child
        # layouts.  Activate both levels after applying responsive margins so
        # the first visible frame uses the same reference geometry as later
        # resize passes.
        self._root_layout.activate()
        self._content_layout.activate()

    def _update_selection_margins(self) -> None:
        if self.layout() is not None:
            margin = min(self.REFERENCE_PAGE_MARGIN, max(24, self.width() // 16))
            margins = self._content_layout.contentsMargins()
            if (
                margins.left() != margin
                or margins.top() != 0
                or margins.right() != margin
                or margins.bottom() != 0
            ):
                self._content_layout.setContentsMargins(margin, 0, margin, 0)

    @staticmethod
    def _project_path(project: ProjectView) -> str:
        return project.project_path or f".../projects/{project.project_id}"

    def project_path_for_id(self, project_id: str) -> Path | None:
        """Return a selected project's concrete package path when available."""
        for project in self._projects:
            if project.project_id == project_id and project.project_path:
                return Path(project.project_path).expanduser().resolve()
        return None

    def set_projects(
        self,
        projects: list[ProjectView],
        *,
        active_project_id: str | None = None,
    ) -> None:
        self._projects = list(projects)
        self.table.setRowCount(len(self._projects))
        active_row: int | None = None
        for row, project in enumerate(self._projects):
            name = QTableWidgetItem(project.name)
            name.setData(Qt.ItemDataRole.UserRole, project.project_id)
            self.table.setItem(row, 0, name)
            self.table.setItem(row, 1, QTableWidgetItem(project.project_id))
            self.table.setItem(row, 2, QTableWidgetItem(str(project.recording_count)))
            created = project.created_at_utc.isoformat().replace("+00:00", "Z")
            self.table.setItem(row, 3, QTableWidgetItem(created))
            self.table.setRowHeight(row, 52)
            if project.project_id == active_project_id:
                active_row = row

        # Keep both static tails (plain empty label and guided empty state)
        # while removing the previous run's cards from the front.
        while self._card_layout.count() > 2:
            item = self._card_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.hide()
                widget.deleteLater()
        self._card_widgets.clear()
        for index, project in enumerate(self._projects):
            card = _ProjectCard(project, self._project_path(project), self.list_content)
            card.clicked.connect(lambda project_id=project.project_id: self._open_card(project_id))
            card.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            card.customContextMenuRequested.connect(
                lambda pos, project_id=project.project_id, name=project.name, item=card:
                self._open_context_menu(project_id, name, item.mapToGlobal(pos))
            )
            self._card_widgets.append(card)
            self._card_layout.insertWidget(index, card)

        if active_row is not None:
            self.table.selectRow(active_row)
        else:
            self.table.clearSelection()
            self.confirm_btn.setEnabled(False)
        self._filter_cards(self.search_input.text())

    def _filter_cards(self, value: str) -> None:
        query = value.strip().lower()
        visible_count = 0
        for card in self._card_widgets:
            visible = not query or query in card.search_text
            card.setVisible(visible)
            visible_count += int(visible)
        # The guided empty state covers an empty workspace; the plain label
        # only reports an empty search result over existing projects.
        self.empty_state.setVisible(not self._projects)
        self.empty_label.setVisible(bool(self._projects) and visible_count == 0)
        self._card_layout.activate()
        self.list_content.adjustSize()

    def _open_card(self, project_id: str) -> None:
        for row, project in enumerate(self._projects):
            if project.project_id == project_id:
                self.table.selectRow(row)
                break
        self.project_confirmed.emit(project_id)

    def _selected_project_id(self) -> str | None:
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            return None
        item = self.table.item(rows[0].row(), 0)
        return str(item.data(Qt.ItemDataRole.UserRole)) if item is not None else None

    def _selection_changed(self) -> None:
        self.confirm_btn.setEnabled(self._selected_project_id() is not None)

    def _confirm(self) -> None:
        project_id = self._selected_project_id()
        if project_id is not None:
            self.project_confirmed.emit(project_id)

    def _show_context_menu(self, pos) -> None:
        item = self.table.itemAt(pos)
        if item is None:
            return
        row = item.row()
        name_item = self.table.item(row, 0)
        if name_item is None:
            return
        self._open_context_menu(
            str(name_item.data(Qt.ItemDataRole.UserRole)),
            name_item.text(),
            self.table.viewport().mapToGlobal(pos),
        )

    def _open_context_menu(self, project_id: str, current_name: str, global_pos) -> None:
        menu = QMenu(self)
        menu.setStyleSheet("""
            QMenu {
                background-color: #FFFFFF;
                color: #111111;
                border: 1px solid #D4D4D4;
                border-radius: 8px;
                padding: 4px;
            }
            QMenu::item {
                background-color: transparent;
                color: #111111;
                padding: 8px 24px;
                margin: 2px 0px;
                border-radius: 4px;
            }
            QMenu::item:selected {
                background-color: #F0F0EE;
                color: #111111;
            }
            QMenu::separator {
                height: 1px;
                background-color: #D4D4D4;
                margin: 3px 10px;
            }
        """)
        rename_action = QAction("重命名", self)
        edit_action = QAction("编辑", self)
        delete_action = QAction("删除", self)
        rename_action.triggered.connect(lambda: self._prompt_rename(project_id, current_name))
        edit_action.triggered.connect(lambda: self.project_edit_requested.emit(project_id))
        delete_action.triggered.connect(lambda: self._confirm_delete(project_id, current_name))
        menu.addAction(rename_action)
        menu.addAction(edit_action)
        menu.addSeparator()
        menu.addAction(delete_action)
        menu.exec(global_pos)

    def _prompt_rename(self, project_id: str, current_name: str) -> None:
        new_name, ok = QInputDialog.getText(
            self, "重命名项目", "输入新的项目名称:", text=current_name
        )
        if ok and new_name.strip():
            self.project_rename_requested.emit(project_id, new_name.strip())

    def _confirm_delete(self, project_id: str, current_name: str) -> None:
        dialog = QMessageBox(self)
        dialog.setObjectName("projectDeleteConfirmation")
        dialog.setWindowTitle("删除项目")
        dialog.setText(
            f"确定要删除项目 '{current_name}' 吗？\n"
            "删除后项目文件夹及其关联的处理结果将被彻底移除且无法恢复。"
        )
        dialog.setIcon(QMessageBox.Icon.Warning)
        dialog.setStandardButtons(
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )
        dialog.setDefaultButton(QMessageBox.StandardButton.No)
        delete_button = dialog.button(QMessageBox.StandardButton.Yes)
        cancel_button = dialog.button(QMessageBox.StandardButton.No)
        if delete_button is not None:
            delete_button.setText("删除")
        if cancel_button is not None:
            cancel_button.setText("取消")
        dialog.setStyleSheet("""
            QMessageBox#projectDeleteConfirmation {
                background-color: #FFFFFF;
                color: #111111;
            }
            QMessageBox#projectDeleteConfirmation QLabel {
                background-color: transparent;
                color: #111111;
                min-width: 360px;
            }
            QMessageBox#projectDeleteConfirmation QPushButton {
                background-color: #FFFFFF;
                color: #111111;
                border: 1px solid #D4D4D4;
                border-radius: 6px;
                padding: 6px 18px;
                min-width: 72px;
            }
            QMessageBox#projectDeleteConfirmation QPushButton:hover {
                background-color: #F0F0EE;
            }
            QMessageBox#projectDeleteConfirmation QPushButton:default {
                border-color: #A3A3A3;
            }
        """)
        confirm = dialog.exec()
        if confirm == QMessageBox.StandardButton.Yes:
            self.project_delete_requested.emit(project_id)
