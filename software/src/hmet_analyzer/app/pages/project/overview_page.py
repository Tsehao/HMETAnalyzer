"""Reference-led Create Project page matching Penpot Page 2 design."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPixmap, QResizeEvent
from PySide6.QtWidgets import (
    QFileDialog,
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedLayout,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from hmet_analyzer.app.widgets.app_combo_box import AppComboBox
from hmet_analyzer.app.widgets.asset_icons import asset_icon
from hmet_analyzer.app.widgets.cover_background import CoverBackground
from hmet_analyzer.app.widgets.resize_scheduler import (
    ResizeUpdateScheduler,
    is_interactive_resize_active,
)
from hmet_analyzer.application.dto.project import CreateProjectDraft, ProjectEditDraft
from hmet_analyzer.application.ports.project_port import ProjectView

_ASSETS_DIR = Path(__file__).resolve().parents[2] / "assets"
_LOGO_ASSET = _ASSETS_DIR / "logo.png"
_HUD_ASSET = _ASSETS_DIR / "hud_graphics.png"


class ProjectOverviewPage(CoverBackground):
    """Collect project metadata before any project data is written."""

    CONTROL_HEIGHT = 44
    BROWSE_BUTTON_WIDTH = 100
    PATH_ROW_GAP = 8
    REFERENCE_PAGE_MARGIN = 64
    REFERENCE_HEADER_RIGHT_MARGIN = 17
    SECONDARY_ACTION_SIZE = QSize(118, 44)
    PRIMARY_ACTION_SIZE = QSize(178, 44)

    enter_analysis_requested = Signal()
    back_requested = Signal()
    settings_requested = Signal()
    quick_check_requested = Signal(object)
    project_edit_submitted = Signal(object)
    create_project_requested = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(image_path="", parent=parent)
        self.setObjectName("createProjectPage")
        self.setProperty("sharedCoverBackground", True)
        self._editing_project_id: str | None = None
        self._editing_workspace_root: Path | None = None
        self._form_mode = "create"
        # Saved default workspace (settings batch A) prefilled into new-create
        # forms; injected by bootstrap via ``set_default_workspace_root``.
        self._default_workspace_root = ""
        self._hud_pixmap = QPixmap(str(_HUD_ASSET)) if _HUD_ASSET.exists() else QPixmap()
        self._resize_update_scheduler = ResizeUpdateScheduler(
            self,
            self._update_page_margins,
        )
        self.setup_ui()

    def set_default_workspace_root(self, root: str) -> None:
        """Set the saved workspace root prefilled into new-create forms."""
        self._default_workspace_root = str(root or "").strip()

    def paintEvent(self, event) -> None:  # noqa: N802
        del event
        if self.width() <= 0 or self.height() <= 0:
            return

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(
            QPainter.RenderHint.SmoothPixmapTransform,
            not is_interactive_resize_active(),
        )

        # Base #FAF8F7 background
        painter.fillRect(self.rect(), QColor("#FAF8F7"))

        # Right background HUD analysis field. Penpot's page board is 1440x900;
        # the returned design coordinates are normalized to that board.
        if not self._hud_pixmap.isNull():
            scale_x = self.width() / 1440.0
            scale_y = self.height() / 900.0
            hud_rect = QRectF(
                371.0 * scale_x,
                237.0 * scale_y,
                982.0 * scale_x,
                655.0 * scale_y,
            )
            painter.drawPixmap(hud_rect.toRect(), self._hud_pixmap)

    def setup_ui(self) -> None:
        page_layout = QVBoxLayout(self)
        page_layout.setContentsMargins(
            self.REFERENCE_PAGE_MARGIN, 28, self.REFERENCE_PAGE_MARGIN, 18
        )
        page_layout.setSpacing(0)

        # Content Shell
        self.content_shell = QWidget()
        self.content_shell.setObjectName("createProjectContentShell")
        self.content_shell.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
        )
        shell_layout = QVBoxLayout(self.content_shell)
        shell_layout.setContentsMargins(0, 0, 0, 0)
        shell_layout.setSpacing(0)

        # Top Header Bar: Back Circle Button + Logo + Settings
        header_bar = QHBoxLayout()
        header_bar.setContentsMargins(0, 0, 0, 0)
        header_bar.setSpacing(14)

        self.circle_back_btn = QPushButton(objectName="createProjectCircleBackButton")
        self.circle_back_btn.setFixedSize(42, 42)
        self.circle_back_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.circle_back_btn.setIcon(asset_icon("back_arrow.png"))
        self.circle_back_btn.setIconSize(QSize(18, 18))
        self._add_penpot_shadow(self.circle_back_btn, blur=6, y=2)
        self.circle_back_btn.clicked.connect(self.back_requested.emit)
        header_bar.addWidget(
            self.circle_back_btn,
            0,
            Qt.AlignmentFlag.AlignVCenter,
        )

        self.header_logo = QLabel(objectName="createProjectHeaderLogo")
        self.header_logo.setFixedSize(183, 62)
        self.header_logo.setAlignment(Qt.AlignmentFlag.AlignCenter)
        if _LOGO_ASSET.exists():
            logo_pix = QPixmap(str(_LOGO_ASSET))
            if not logo_pix.isNull():
                self.header_logo.setPixmap(
                    logo_pix.scaled(
                        # HMET-Logo is a measured 183x62 Penpot image layer;
                        # keep the source asset's aspect ratio inside that box.
                        QSize(183, 62),
                        Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation,
                    )
                )
        header_bar.addWidget(
            self.header_logo,
            0,
            Qt.AlignmentFlag.AlignVCenter,
        )
        header_bar.addStretch()

        self.settings_btn = QPushButton("Settings")
        self.settings_btn.setObjectName("createProjectSettingsButton")
        self.settings_btn.setIcon(asset_icon("CP_E6.png"))
        self.settings_btn.setIconSize(QSize(14, 14))
        self.settings_btn.setFixedSize(80, 30)
        self.settings_btn.clicked.connect(self.settings_requested.emit)
        # Penpot aligns the 80x30 settings surface at y=38 while the
        # 183x62 logo owns the header row at y=28. A fixed, transparent host
        # keeps that offset layout-owned rather than moving the button.
        settings_host = QWidget()
        settings_host.setObjectName("createProjectSettingsHost")
        settings_host.setFixedSize(80, 62)
        settings_layout = QVBoxLayout(settings_host)
        settings_layout.setContentsMargins(0, 10, 0, 22)
        settings_layout.setSpacing(0)
        settings_layout.addWidget(self.settings_btn)
        header_bar.addWidget(settings_host, 0, Qt.AlignmentFlag.AlignVCenter)
        shell_layout.addLayout(header_bar)

        # Penpot Page2 places the hero 47 px below the header and the form
        # 35 px below the hero. Keeping those gaps explicit makes the
        # 1440x900 reference stable while the scroll area handles short views.
        shell_layout.addSpacing(47)

        # Hero title bar with the compact 64 px rounded icon.
        hero_bar = QHBoxLayout()
        hero_bar.setContentsMargins(0, 0, 0, 0)
        hero_bar.setSpacing(20)

        self.hero_icon = QLabel(objectName="createProjectHeroIcon")
        self.hero_icon.setFixedSize(64, 64)
        self.hero_icon.setStyleSheet(
            "background-color: #18181B; border-radius: 18px;"
        )
        self.hero_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        if (_ASSETS_DIR / "create_project_icons" / "CP_E3.png").exists():
            icon_pix = QPixmap(str(_ASSETS_DIR / "create_project_icons" / "CP_E3.png"))
            self.hero_icon.setPixmap(
                icon_pix.scaled(
                    QSize(24, 24),
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            )
        self._add_penpot_shadow(self.hero_icon, blur=24, y=8)
        hero_bar.addWidget(
            self.hero_icon,
            0,
            Qt.AlignmentFlag.AlignVCenter,
        )

        heading = QVBoxLayout()
        # The 63 px title stack is vertically centered in the 64 px hero row;
        # the source title begins one pixel below the hero top.
        heading.setContentsMargins(0, 1, 0, 0)
        heading.setSpacing(7)
        self.title_label = QLabel("Create a new project")
        self.title_label.setObjectName("createProjectTitle")
        self.title_label.setFixedHeight(39)
        self.subtitle_label = QLabel("Configure your eye-tracking analysis workspace.")
        self.subtitle_label.setObjectName("createProjectSubtitle")
        self.subtitle_label.setFixedHeight(17)
        heading.addWidget(self.title_label)
        heading.addWidget(self.subtitle_label)
        hero_bar.addLayout(heading)
        hero_bar.addStretch()

        shell_layout.addLayout(hero_bar)
        shell_layout.addSpacing(35)

        # Scroll Area for main content
        scroll = QScrollArea()
        scroll.setObjectName("createProjectScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        scroll.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

        content = QWidget()
        content.setObjectName("createProjectContent")
        body = QHBoxLayout(content)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)

        # Main form column. The card itself is exactly 820x590 in Penpot;
        # actions remain outside the card so the existing create/edit flow is
        # still visible and keyboard accessible without changing the design.
        form_column = QWidget()
        form_column.setObjectName("createProjectFormColumn")
        form_column.setFixedWidth(820)
        form_column_layout = QVBoxLayout(form_column)
        form_column_layout.setContentsMargins(0, 0, 0, 0)
        form_column_layout.setSpacing(0)

        # Keep the measured card shadow on a background-only sibling. Applying
        # a graphics effect to a parent containing the controls would cast the
        # card shadow around every child control as well.
        card_host = QWidget()
        card_host.setObjectName("createProjectCardHost")
        card_host.setFixedWidth(820)
        card_stack = QStackedLayout(card_host)
        card_stack.setContentsMargins(0, 0, 0, 0)
        card_stack.setStackingMode(QStackedLayout.StackingMode.StackAll)

        card_background = QFrame()
        card_background.setObjectName("projectMainCardShadow")
        card_background.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        card_background.setFixedWidth(820)
        self.form_surface_shadow = card_background
        self._add_card_shadow(card_background)
        card_stack.addWidget(card_background)

        form_surface = QFrame()
        form_surface.setObjectName("projectMainCard")
        form_surface.setFixedWidth(820)
        # Keep the Page 2 card footprint stable after replacing the analysis
        # folder controls with the relative-link location hint.
        form_surface.setMinimumHeight(580)
        self.form_surface = form_surface
        card_stack.addWidget(form_surface)
        card_stack.setCurrentWidget(form_surface)

        form_layout = QVBoxLayout(form_surface)
        # 32px horizontal padding ensures at least 32px safe clearance from outer card edges
        form_layout.setContentsMargins(32, 28, 32, 28)
        form_layout.setSpacing(0)

        # Section 1: Project details / 项目信息
        self.project_details_card = self._section(
            "Project details", "Define the basic information for your new project.",
            "section_info_outline.svg", "projectDetailsIcon",
        )
        details_layout = self.project_details_card.layout()
        
        self.name_input = QLineEdit()
        self.name_input.setFixedHeight(self.CONTROL_HEIGHT)
        self.name_input.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.name_input.setPlaceholderText("Enter project name")
        self.name_input.addAction(
            asset_icon("document_outline.svg"), QLineEdit.ActionPosition.LeadingPosition
        )
        details_layout.addSpacing(12)
        details_layout.addWidget(self._field_label("Project name"))
        details_layout.addSpacing(6)
        details_layout.addWidget(self.name_input)
        details_layout.addSpacing(14)

        self.description_input = QTextEdit()
        self.description_input.setPlaceholderText("Enter a short description of this project…")
        self.description_input.setFixedHeight(84)
        self.description_input.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.description_input.setObjectName("projectDescriptionInput")
        details_layout.addWidget(self._field_label("Description (optional)"))
        details_layout.addSpacing(6)
        details_layout.addWidget(self.description_input)

        form_layout.addWidget(self.project_details_card)

        # Divider line
        form_layout.addSpacing(18)
        divider = QFrame()
        divider.setObjectName("projectDivider")
        divider.setFrameShape(QFrame.Shape.HLine)
        divider.setFixedHeight(1)
        form_layout.addWidget(divider)
        form_layout.addSpacing(18)

        # Section 2: Data configuration / 数据配置
        self.data_configuration_card = self._section(
            "Data configuration",
            "Specify the device and folders used for data input and analysis.",
            "section_config_outline.svg", "dataConfigurationIcon",
        )
        data_layout = self.data_configuration_card.layout()

        self.device_combo = AppComboBox()
        self.device_combo.setObjectName("projectDeviceCombo")
        self.device_combo.setFixedHeight(self.CONTROL_HEIGHT)
        self.device_combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.device_combo.addItem(asset_icon("device_outline.svg"), "Sol Glasses", "sol_glasses")
        self.device_combo.addItem(
            asset_icon("device_outline.svg"), "AIS Glasses (AIS Class 4)", "ais_class4"
        )
        chevron_path = (_ASSETS_DIR / "chevron_down.svg").as_posix()
        self.device_combo.setStyleSheet(
            "QComboBox::down-arrow { "
            f"image: url({chevron_path}); width: 12px; height: 8px; "
            "}"
        )
        self.device_combo.view().setStyleSheet(
            "QAbstractItemView { background-color: #FFFFFF; color: #18181B; "
            "border: 1px solid #E2E8F0; border-radius: 8px; padding: 4px; "
            "outline: 0; selection-background-color: #EFF6FF; "
            "selection-color: #2563EB; }"
            "QAbstractItemView::item { min-height: 34px; padding: 0 12px; "
            "border-radius: 6px; }"
            "QAbstractItemView::item:hover, QAbstractItemView::item:selected "
            "{ background-color: #EFF6FF; color: #2563EB; }"
        )
        data_layout.addSpacing(12)
        data_layout.addWidget(self._field_label("Device type"))
        data_layout.addSpacing(6)
        data_layout.addWidget(self.device_combo)
        data_layout.addSpacing(14)

        self.source_folder_input = QLineEdit()
        self.source_folder_input.setObjectName("projectPathInput")
        self.source_folder_input.setFixedHeight(self.CONTROL_HEIGHT)
        self.source_folder_input.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.source_folder_input.addAction(
            asset_icon("folder_outline.svg"), QLineEdit.ActionPosition.LeadingPosition
        )
        data_layout.addWidget(self._field_label("Data source folder"))
        data_layout.addSpacing(6)
        data_layout.addWidget(
            self._path_row(
                self.source_folder_input,
                "Select the parent folder containing eye-tracking recordings.",
                self._browse_source_parent,
            )
        )
        data_layout.addSpacing(14)

        self.relative_link_hint = QLabel(
            "新建的 projects 将会和 recordings 的文件夹在同一目录下"
        )
        self.relative_link_hint.setObjectName("relativeLinkStorageHint")
        self.relative_link_hint.setWordWrap(True)
        self.relative_link_hint.setStyleSheet("color: #64748B; font-size: 13px;")
        data_layout.addWidget(self.relative_link_hint)
        data_layout.addSpacing(14)

        self.analysis_folder_input = QLineEdit()
        self.analysis_folder_input.setObjectName("projectPathInput")
        self.analysis_folder_input.setFixedHeight(self.CONTROL_HEIGHT)
        self.analysis_folder_input.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.analysis_folder_input.addAction(
            asset_icon("folder_outline.svg"), QLineEdit.ActionPosition.LeadingPosition
        )
        self.analysis_folder_label = self._field_label("Analysis folder")
        data_layout.addWidget(self.analysis_folder_label)
        data_layout.addSpacing(6)
        self.analysis_folder_row = self._path_row(
            self.analysis_folder_input,
            "Choose where processed data and analysis results will be stored.",
            self._browse_analysis_root,
        )
        data_layout.addWidget(self.analysis_folder_row)
        self.analysis_folder_label.hide()
        self.analysis_folder_row.hide()
        form_layout.addWidget(self.data_configuration_card)
        form_column_layout.addWidget(card_host)

        self.validation_label = QLabel("")
        self.validation_label.setObjectName("formMessage")
        self.validation_label.setWordWrap(True)
        self.validation_label.setVisible(False)

        # Bottom actions
        actions_widget = QWidget()
        actions_widget.setObjectName("createProjectActionRow")
        actions_widget.setFixedHeight(44)
        actions = QHBoxLayout(actions_widget)
        actions.setContentsMargins(0, 0, 0, 0)
        actions.setSpacing(12)
        self.back_btn = QPushButton("Back")
        self.back_btn.setObjectName("createProjectBackButton")
        self.back_btn.setFixedSize(self.SECONDARY_ACTION_SIZE)
        self.back_btn.clicked.connect(self.back_requested.emit)
        actions.addWidget(self.back_btn)

        actions.addStretch()

        self.reset_btn = QPushButton("Cancel")
        self.reset_btn.setObjectName("createProjectCancelButton")
        self.reset_btn.setFixedSize(self.SECONDARY_ACTION_SIZE)
        self.reset_btn.clicked.connect(self.reset_form)
        actions.addWidget(self.reset_btn)

        self.confirm_btn = QPushButton("Create Project")
        self.confirm_btn.setObjectName("createProjectConfirmButton")
        self.confirm_btn.setFixedSize(self.PRIMARY_ACTION_SIZE)
        self.confirm_btn.clicked.connect(self._submit)
        actions.addWidget(self.confirm_btn)

        form_column_layout.addWidget(self.validation_label)
        form_column_layout.addSpacing(12)
        form_column_layout.addWidget(actions_widget)
        body.addWidget(form_column, 0, Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        body.addStretch(1)

        # Hidden Help Card container for contract compatibility
        self.help_card = QFrame()
        self.help_card.setObjectName("projectHelpCard")
        self.help_card.setMaximumWidth(268)
        self.help_card.setVisible(False)
        # Keep the legacy page-widget icon names available for existing UI
        # contracts without adding any unmeasured visible layers to Page2.
        compatibility_icons = QVBoxLayout(self.help_card)
        compatibility_icons.setContentsMargins(0, 0, 0, 0)
        for object_name, asset_name in (
            ("gettingStartedIcon", "CP_E1.png"),
            ("chooseDeviceIcon", "CP_E8.png"),
            ("sourceFolderIcon", "CP_E9.png"),
            ("analysisFolderIcon", "CP_E9.png"),
            ("localDataIcon", "CP_E10.png"),
        ):
            compatibility_icon = QLabel(objectName=object_name)
            compatibility_icon.setPixmap(asset_icon(asset_name).pixmap(QSize(18, 18)))
            compatibility_icon.setVisible(False)
            compatibility_icons.addWidget(compatibility_icon)
        body.addWidget(self.help_card)

        scroll.setWidget(content)
        shell_layout.addWidget(scroll, 1)
        page_layout.addWidget(self.content_shell, 1)

        self.project_name_input = self.name_input
        self.create_project_btn = self.confirm_btn
        self._update_page_margins()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._resize_update_scheduler.request()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._update_page_margins()

    def _update_page_margins(self) -> None:
        """Keep the 64 px Page2 inset while allowing narrow-window scrolling."""
        if self.layout() is None:
            return
        margin = min(self.REFERENCE_PAGE_MARGIN, max(24, self.width() // 16))
        right_margin = (
            self.REFERENCE_HEADER_RIGHT_MARGIN
            if self.width() >= 800
            else margin
        )
        margins = self.layout().contentsMargins()
        if (
            margins.left() != margin
            or margins.top() != 28
            or margins.right() != right_margin
            or margins.bottom() != 18
        ):
            self.layout().setContentsMargins(margin, 28, right_margin, 18)

    def _section(
        self, title: str, description: str, asset_name: str, icon_name: str
    ) -> QFrame:
        frame = QFrame()
        frame.setObjectName("projectFormCard")
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        header_row = QHBoxLayout()
        header_row.setContentsMargins(0, 0, 0, 0)
        header_row.setSpacing(10)
        header_row.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        header_host = QWidget()
        header_host.setFixedHeight(36)
        header_host.setLayout(header_row)

        icon_box = QLabel(objectName=icon_name)
        icon_box.setFixedSize(22, 22)
        icon_box.setAlignment(Qt.AlignmentFlag.AlignCenter)
        icon_box.setStyleSheet("background: transparent; border: none;")
        icon_box.setPixmap(
            asset_icon(asset_name).pixmap(QSize(20, 20))
        )
        header_row.addWidget(icon_box, 0, Qt.AlignmentFlag.AlignVCenter)

        text_col = QVBoxLayout()
        text_col.setContentsMargins(0, 0, 0, 0)
        text_col.setSpacing(2)
        title_label = QLabel(title)
        title_label.setObjectName("projectSectionTitle")
        desc_label = QLabel(description)
        desc_label.setObjectName("projectSectionDescription")
        text_col.addWidget(title_label)
        text_col.addWidget(desc_label)
        header_row.addLayout(text_col)
        header_row.addStretch()

        layout.addWidget(header_host)
        return frame

    def _field_label(self, text: str) -> QLabel:
        lbl = QLabel(text)
        lbl.setObjectName("projectFieldLabel")
        lbl.setFixedHeight(16)
        return lbl

    def _path_row(
        self, input_field: QLineEdit, placeholder: str, browse_action
    ) -> QWidget:
        container = QWidget()
        container.setFixedHeight(self.CONTROL_HEIGHT)
        row = QHBoxLayout(container)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(self.PATH_ROW_GAP)
        row.setAlignment(Qt.AlignmentFlag.AlignVCenter)

        input_field.setPlaceholderText(placeholder)
        row.addWidget(input_field, 1)

        btn = QPushButton("Browse…")
        btn.setObjectName("projectBrowseButton")
        btn.setIcon(asset_icon("folder_outline.svg"))
        btn.setIconSize(QSize(16, 16))
        btn.setFixedSize(self.BROWSE_BUTTON_WIDTH, self.CONTROL_HEIGHT)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.clicked.connect(browse_action)
        row.addWidget(btn)
        return container

    def _add_card_shadow(self, card: QWidget) -> None:
        self._add_penpot_shadow(card, blur=32, y=12)

    @staticmethod
    def _add_penpot_shadow(widget: QWidget, *, blur: float, y: float) -> None:
        """Apply a measured Penpot external shadow using Qt's effect API."""
        shadow = QGraphicsDropShadowEffect(widget)
        shadow.setBlurRadius(blur)
        # Penpot's measured effects use #000000 at 20%. Qt has no
        # independent spread control; its default spread is therefore zero.
        shadow.setColor(QColor(0, 0, 0, 51))
        shadow.setOffset(0, y)
        widget.setGraphicsEffect(shadow)

    def _browse_source_parent(self) -> None:
        current = self.source_folder_input.text().strip()
        start = current if current and Path(current).is_dir() else str(Path.home())
        selected = QFileDialog.getExistingDirectory(
            self, "Select Parent Folder of Recordings", start
        )
        if selected:
            self.source_folder_input.setText(selected)

    def _browse_analysis_root(self) -> None:
        current = self.analysis_folder_input.text().strip()
        start = current if current and Path(current).is_dir() else str(Path.home())
        selected = QFileDialog.getExistingDirectory(
            self, "Select Analysis Output Folder", start
        )
        if selected:
            self.analysis_folder_input.setText(selected)

    def load_edit_project(self, project: ProjectView, workspace_root: Path) -> None:
        """Load the existing-project edit state without changing backend data."""
        self._form_mode = "edit"
        self._editing_project_id = project.project_id
        self._editing_workspace_root = Path(workspace_root)
        self.name_input.setText(project.name)
        self.description_input.setText(project.description or "")
        self.source_folder_input.setText("")
        self.analysis_folder_input.setText(str(workspace_root))
        self.relative_link_hint.hide()
        self.analysis_folder_label.show()
        self.analysis_folder_row.show()
        index = self.device_combo.findData(getattr(project, "device_type", "sol_glasses"))
        if index >= 0:
            self.device_combo.setCurrentIndex(index)
        self.title_label.setText("Edit Project")
        self.confirm_btn.setText("Save changes")
        self.name_input.setEnabled(False)

    def reset_form(self) -> None:
        # Keep the active runtime language when clearing the existing form.
        # LanguageManager applies translations once when the page tree is
        # bootstrapped; preserving the currently displayed copy here avoids
        # turning a Chinese production page back to English on Cancel without
        # coupling this page to the application language service.
        use_chinese_copy = self.title_label.text() == "创建新项目" or self.confirm_btn.text() == "创建项目"
        self._form_mode = "create"
        self._editing_project_id = None
        self._editing_workspace_root = None
        self.name_input.setText("")
        self.name_input.setEnabled(True)
        self.description_input.setText("")
        self.source_folder_input.setText("")
        # New-create forms prefill the saved default workspace (settings
        # batch A); editing an existing project never uses this value.
        self.analysis_folder_input.setText(self._default_workspace_root)
        self.relative_link_hint.show()
        self.analysis_folder_label.hide()
        self.analysis_folder_row.hide()
        self.device_combo.setCurrentIndex(0)
        self.title_label.setText(
            "创建新项目" if use_chinese_copy else "Create a new project"
        )
        self.confirm_btn.setText("创建项目" if use_chinese_copy else "Create Project")
        self.validation_label.setText("")

    def _submit(self) -> None:
        name = self.name_input.text().strip()
        if not name:
            self.validation_label.setText("Please enter a project name.")
            return

        source_text = self.source_folder_input.text().strip()
        analysis_text = self.analysis_folder_input.text().strip()
        source_path = Path(source_text).expanduser().resolve() if source_text else Path()
        analysis_path = Path(analysis_text).expanduser().resolve() if analysis_text else Path()

        if self._form_mode == "edit":
            draft = ProjectEditDraft(
                project_id=self._editing_project_id or "",
                name=name,
                description=self.description_input.toPlainText().strip(),
                current_workspace_root=self._editing_workspace_root or Path(),
                destination_workspace_root=analysis_path,
                adapter_id=str(self.device_combo.currentData() or "sol_glasses"),
                source_parent=source_path if source_text else None,
            )
            self.project_edit_submitted.emit(draft)
        else:
            draft = CreateProjectDraft(
                name=name,
                description=self.description_input.toPlainText().strip(),
                analysis_root=analysis_path,
                adapter_id=str(self.device_combo.currentData() or "sol_glasses"),
                source_parent=source_path,
                storage_mode="relative_link",
            )
            self.quick_check_requested.emit(draft)
