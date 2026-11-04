"""Project data overview shown at the start of the Analysis workspace."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path
from collections.abc import Iterable
from typing import Any

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QFileDialog,
    QScrollArea,
    QSizePolicy,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from hmet_analyzer.application.dto.project import ProjectContext, RecordingDetailView
from hmet_analyzer.application.dto.common import ProgressView, TaskState
from hmet_analyzer.application.dto.summary_recording import (
    ImportRecordingDiscoveryView,
    RecordingDeletionPreviewView,
    RecordingDeletionReceiptView,
    SummaryRecordingView,
)
from hmet_analyzer.application.ports.project_port import ProjectView
from hmet_analyzer.app.i18n import LanguageManager, translate
from hmet_analyzer.app.themes.analysis_light_theme import (
    ANALYSIS_LIGHT_ACCENT,
    AnalysisLightGridContent,
    install_analysis_light_card_shadow,
    register_analysis_light_grid_host,
    register_analysis_light_page,
)
from hmet_analyzer.app.themes.tokens import (
    CARD_HEIGHT_COMPACT,
    ControlHeight,
    HEADER_TO_CONTENT_GAP_COMPACT,
    STATUS_ERROR,
    STATUS_MUTED,
    STATUS_OK,
    TABLE_ROW_HEIGHT_COMPACT,
)
from hmet_analyzer.app.widgets.analysis_icons import AnalysisLineIcon, analysis_icon
from hmet_analyzer.app.pages.analysis.summary_recording_dialog import (
    ImportRecordingCandidateDialog,
    RecordingDeleteConfirmationDialog,
    RecordingManagementDialog,
)


def _summary_wrap_long_tokens(text: object) -> str:
    """Add invisible break opportunities to long IDs without changing their display."""
    raw = "" if text is None else str(text)
    return "".join(
        "\u200b".join(token[index : index + 2] for index in range(0, len(token), 2))
        if not token.isspace() and len(token) > 16
        else token
        for token in re.findall(r"\s+|\S+", raw)
    )


class _RecordingCard(QFrame):
    """Compact recording summary used by the Summary page card view."""

    context_requested = Signal(str, object)

    def __init__(
        self,
        display_name: str,
        metadata: str,
        *,
        recording_id: str,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._recording_id = str(recording_id)
        self.setObjectName("analysisRecordingCard")
        install_analysis_light_card_shadow(self)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        self.setMinimumHeight(86)
        self.setAccessibleName(display_name)
        self.setAccessibleDescription(metadata)
        self.setToolTip(display_name)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 13, 16, 13)
        layout.setSpacing(6)

        name_row = QHBoxLayout()
        name_row.setContentsMargins(0, 0, 0, 0)
        name_row.setSpacing(8)
        name_label = QLabel(_summary_wrap_long_tokens(display_name))
        name_label.setObjectName("analysisRecordingCardName")
        name_label.setToolTip(display_name)
        name_label.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)
        name_label.setWordWrap(True)
        name_label.setMinimumWidth(0)
        name_label.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Minimum
        )
        name_row.addWidget(name_label, 1)
        layout.addLayout(name_row)

        metadata_label = QLabel(_summary_wrap_long_tokens(metadata))
        metadata_label.setObjectName("analysisRecordingCardMeta")
        metadata_label.setWordWrap(True)
        metadata_label.setMinimumWidth(0)
        metadata_label.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Minimum
        )
        metadata_label.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)
        layout.addWidget(metadata_label)

    def contextMenuEvent(self, event) -> None:  # noqa: N802 - Qt override
        self.context_requested.emit(self._recording_id, event.globalPos())
        event.accept()


class AnalysisSummaryPage(QWidget):
    """Reference-led project overview and analysis entry point.

    The page intentionally consumes ``ProjectView`` and ``RecordingDetailView``
    only. It does not inspect project files or infer values that are not part
    of those application-level DTOs.
    """

    page_requested = Signal(int)
    recording_selected = Signal(str)
    edit_requested = Signal(str)
    import_directory_requested = Signal(object)
    import_candidate_requested = Signal(object)
    cancel_import_requested = Signal(str)
    delete_sources_requested = Signal(str, object, bool)
    delete_recording_requested = Signal(str, str)
    recording_delete_menu_requested = Signal(str)
    source_artifact_inventory_requested = Signal(str, str)
    delete_artifacts_requested = Signal(str, str, object, str)
    empty_project_trash_requested = Signal(str, str)

    _LEGACY_TABLE_HEADERS = (
        "Recording name",
        "Gaze CSV",
        "Video",
        "IMU",
        "Markers",
        "Size",
        "Updated",
        "Status",
    )
    _TABLE_HEADERS = (
        "Recording name",
        "Gaze CSV",
        "Video",
        "来源数",
        "外部视频",
        "Size",
        "Updated",
        "Status",
    )
    # Records table sizing: it never shrinks below this many rows (when it
    # has them), and it out-stretches the trailing spacer for free space.
    _TABLE_MIN_VISIBLE_ROWS = 3
    _TABLE_LAYOUT_STRETCH = 1000

    def __init__(
        self,
        parent: QWidget | None = None,
        language_manager: LanguageManager | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("analysisSummaryPage")
        self.setAutoFillBackground(False)
        register_analysis_light_page(self)
        self._language_manager = language_manager or LanguageManager()
        self._recordings: list[Any] = []
        self._visible_recordings: list[Any] = []
        self._recording_cards: list[_RecordingCard] = []
        self._view_mode = "table"
        # Legacy callers still use set_recordings(); the production Summary
        # read model uses set_summary_recordings() and the eight-column table.
        self._summary_mode = False
        self._project_id: str | None = None
        self._management_dialog: RecordingManagementDialog | None = None
        self._delete_confirmation_dialog: RecordingDeleteConfirmationDialog | None = None
        self._pending_delete_recording_id: str | None = None
        self._import_dialog: ImportRecordingCandidateDialog | None = None
        self._import_task_id: str | None = None
        self.pipeline_buttons: list[QPushButton] = []
        self._build_ui()
        self._language_manager.language_changed.connect(self._on_language_changed)

    def _t(self, source: str) -> str:
        return translate(source, self._language_manager.language)

    @staticmethod
    def _set_metric_value(widget: QLabel, value: object) -> None:
        raw = "" if value is None else str(value)
        widget.setText(_summary_wrap_long_tokens(raw))
        widget.setToolTip(raw)
        widget.setAccessibleDescription(raw)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        scroll = QScrollArea()
        scroll.setObjectName("analysisSummaryScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.viewport().setObjectName("analysisSummaryViewport")
        scroll.viewport().setAutoFillBackground(False)

        content = AnalysisLightGridContent()
        content.setObjectName("analysisSummaryContent")
        content.setAutoFillBackground(False)
        register_analysis_light_grid_host(self, content, scroll)
        content_layout = QVBoxLayout(content)
        # Page4 is measured from the left edge of the content stack.  The
        # shell supplies the 60 px dock and 18 px gap; the right side only
        # keeps the 12 px outer breathing margin now that the Gemma4 strip
        # is no longer part of the visible shell.  Vertical margins stay
        # compact so the records table clears the fold earlier.
        content_layout.setContentsMargins(0, 22, 12, 24)
        content_layout.setSpacing(0)

        header = QHBoxLayout()
        header.setSpacing(16)
        header_icon = AnalysisLineIcon(
            "folder",
            size=44,
            color=ANALYSIS_LIGHT_ACCENT,
            active_color=ANALYSIS_LIGHT_ACCENT,
            parent=content,
        )
        header_icon.setObjectName("analysisSummaryHeaderIcon")
        header_icon.setAccessibleName("Project overview")
        header.addWidget(header_icon, 0, Qt.AlignmentFlag.AlignTop)
        header_copy = QVBoxLayout()
        header_copy.setContentsMargins(0, 0, 0, 0)
        header_copy.setSpacing(4)
        self.page_title = QLabel("Project data overview")
        self.page_title.setObjectName("analysisSummaryTitle")
        self.page_title.setWordWrap(True)
        self.page_title.setProperty("i18nSourceText", "Project data overview")
        self.page_subtitle = QLabel(
            "Review imported data and status before continuing with analysis."
        )
        self.page_subtitle.setObjectName("analysisSummarySubtitle")
        self.page_subtitle.setWordWrap(True)
        self.page_subtitle.setProperty(
            "i18nSourceText",
            "Review imported data and status before continuing with analysis.",
        )
        header_copy.addWidget(self.page_title)
        header_copy.addWidget(self.page_subtitle)
        header.addLayout(header_copy, 1)
        content_layout.addLayout(header)
        content_layout.addSpacing(int(HEADER_TO_CONTENT_GAP_COMPACT))

        metrics = QWidget()
        metrics.setObjectName("analysisOverviewMetrics")
        metrics_layout = QHBoxLayout(metrics)
        metrics_layout.setContentsMargins(0, 0, 0, 0)
        metrics_layout.setSpacing(16)
        metrics.setMinimumHeight(int(CARD_HEIGHT_COMPACT))
        self.project_name_value = self._metric(
            metrics_layout, "folder", "Project name", "—"
        )
        self.recording_count_value = self._metric(
            metrics_layout, "wave", "Recording count", "0"
        )
        self.gaze_value = self._metric(
            metrics_layout, "eye", "Gaze data", "Not available"
        )
        self.gaze_value.setProperty("valueKind", "success")
        self.status_value = self._metric(
            metrics_layout, "document", "Status", "Not available"
        )
        self.status_value.setProperty("valueKind", "info")
        content_layout.addWidget(metrics)
        content_layout.addSpacing(20)

        # Compatibility value retained for existing context consumers. The
        # Penpot layout does not show the active recording as a fifth metric.
        self.recording_value = QLabel("Not selected", self)
        self.recording_value.setObjectName("analysisCurrentRecordingCompat")
        self.recording_value.setVisible(False)

        section_header = QHBoxLayout()
        self.project_records_title = QLabel("Project records")
        self.project_records_title.setObjectName("analysisRecordsTitle")
        self.project_records_title.setProperty("i18nSourceText", "Project records")
        self.project_records_title.setMinimumHeight(22)
        section_header.addWidget(self.project_records_title)
        section_header.addStretch(1)
        content_layout.addLayout(section_header)
        content_layout.addSpacing(10)

        toolbar = QHBoxLayout()
        toolbar.setSpacing(0)
        self.recordings_search = QLineEdit()
        self.recordings_search.setObjectName("analysisRecordsSearch")
        self.recordings_search.setPlaceholderText("Search recording name / ID")
        self.recordings_search.setProperty(
            "i18nSourcePlaceholder", "Search recording name / ID"
        )
        self.recordings_search.setClearButtonEnabled(True)
        self.recordings_search.setMinimumWidth(180)
        self.recordings_search.setMaximumWidth(300)
        self.recordings_search.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        self.recordings_search.addAction(
            analysis_icon("search", 18, "#94A3B8"),
            QLineEdit.ActionPosition.LeadingPosition,
        )
        self.recordings_search.textChanged.connect(self._render_recordings)
        toolbar.addWidget(self.recordings_search)
        toolbar.addStretch(1)

        self.card_view_btn = QPushButton("Card view")
        self.card_view_btn.setObjectName("analysisCardViewButton")
        self.card_view_btn.setProperty("i18nSourceText", "Card view")
        self.card_view_btn.setIcon(analysis_icon("grid", 18, "#64748B"))
        self.card_view_btn.setIconSize(QSize(18, 18))
        self.card_view_btn.setCheckable(True)
        self.card_view_btn.setChecked(False)
        self.card_view_btn.setAccessibleName("Card view")
        self.table_view_btn = QPushButton("Table view")
        self.table_view_btn.setObjectName("analysisTableViewButton")
        self.table_view_btn.setProperty("i18nSourceText", "Table view")
        self.table_view_btn.setIcon(analysis_icon("table", 18, "#FFFFFF"))
        self.table_view_btn.setIconSize(QSize(18, 18))
        self.table_view_btn.setCheckable(True)
        self.table_view_btn.setChecked(True)
        self.table_view_btn.setProperty("activeView", True)
        self.card_view_btn.clicked.connect(
            lambda _checked=False: self._set_view_mode("card")
        )
        self.table_view_btn.clicked.connect(
            lambda _checked=False: self._set_view_mode("table")
        )
        toolbar.addWidget(self.card_view_btn)
        toolbar.addWidget(self.table_view_btn)
        content_layout.addLayout(toolbar)
        self.recordings_search.setFixedHeight(int(ControlHeight.DEFAULT))
        self.card_view_btn.setFixedSize(95, 34)
        self.table_view_btn.setFixedSize(95, 34)
        content_layout.addSpacing(10)

        self.recordings_table = QTableWidget(0, len(self._LEGACY_TABLE_HEADERS))
        self.recordings_table.setObjectName("analysisRecordingsTable")
        self.recordings_table.setHorizontalHeaderLabels(list(self._LEGACY_TABLE_HEADERS))
        self.recordings_table.setProperty(
            "i18nSourceHeaders", list(self._LEGACY_TABLE_HEADERS)
        )
        # Height follows the row count: short lists shrink to fit so the
        # action buttons sit right below; long lists grow with the window
        # and scroll inside the table (see _update_recordings_table_height).
        self.recordings_table.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
        )
        self.recordings_table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.recordings_table.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection
        )
        self.recordings_table.setEditTriggers(
            QAbstractItemView.EditTrigger.NoEditTriggers
        )
        self.recordings_table.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.recordings_table.setShowGrid(False)
        self.recordings_table.setAlternatingRowColors(False)
        self.recordings_table.setContextMenuPolicy(
            Qt.ContextMenuPolicy.CustomContextMenu
        )
        self.recordings_table.customContextMenuRequested.connect(
            self._on_table_context_menu
        )
        self.recordings_table.verticalHeader().setVisible(False)
        self.recordings_table.verticalHeader().setDefaultSectionSize(
            int(TABLE_ROW_HEIGHT_COMPACT)
        )
        table_header = self.recordings_table.horizontalHeader()
        table_header.setFixedHeight(34)
        table_header.setDefaultAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        )
        for column in range(1, len(self._LEGACY_TABLE_HEADERS)):
            header_item = self.recordings_table.horizontalHeaderItem(column)
            if header_item is not None:
                header_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        table_header.setStretchLastSection(False)
        table_header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for column in range(1, len(self._TABLE_HEADERS)):
            table_header.setSectionResizeMode(column, QHeaderView.ResizeMode.Interactive)
        for column, width in {
            1: 92,
            2: 72,
            3: 64,
            4: 70,
            5: 78,
            6: 118,
            7: 88,
        }.items():
            self.recordings_table.setColumnWidth(column, width)
        self.recordings_table.cellDoubleClicked.connect(self._on_recording_activated)
        # A large stretch lets the table take the free space first (up to its
        # content height); whatever is left goes to the trailing stretch.
        content_layout.addWidget(self.recordings_table, self._TABLE_LAYOUT_STRETCH)
        self._update_recordings_table_height()

        self.recordings_cards = QWidget()
        self.recordings_cards.setObjectName("analysisRecordingsCards")
        self.recordings_cards.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Minimum,
        )
        self._recordings_cards_layout = QGridLayout(self.recordings_cards)
        self._recordings_cards_layout.setContentsMargins(0, 0, 0, 0)
        self._recordings_cards_layout.setHorizontalSpacing(12)
        self._recordings_cards_layout.setVerticalSpacing(12)
        for column in range(3):
            self._recordings_cards_layout.setColumnStretch(column, 1)
        self.recordings_cards.setVisible(False)
        content_layout.addWidget(self.recordings_cards)
        content_layout.addSpacing(14)

        self.recordings_empty_label = QLabel("No imported recordings yet.")
        self.recordings_empty_label.setObjectName("analysisRecordingsEmpty")
        self.recordings_empty_label.setProperty(
            "i18nSourceText", "No imported recordings yet."
        )
        self.recordings_empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.recordings_empty_label.setVisible(False)
        content_layout.addWidget(self.recordings_empty_label)

        import_status = QHBoxLayout()
        import_status.setContentsMargins(0, 0, 0, 0)
        import_status.setSpacing(8)
        self.import_status_label = QLabel()
        self.import_status_label.setObjectName("analysisSummaryImportStatus")
        self.import_status_label.setWordWrap(True)
        self.import_status_label.setVisible(False)
        import_status.addWidget(self.import_status_label, 1)
        self.import_cancel_btn = QPushButton("Cancel import")
        self.import_cancel_btn.setObjectName("analysisSummaryImportCancelButton")
        self.import_cancel_btn.setFixedHeight(34)
        self.import_cancel_btn.setVisible(False)
        self.import_cancel_btn.clicked.connect(self._cancel_import)
        import_status.addWidget(self.import_cancel_btn, 0, Qt.AlignmentFlag.AlignRight)
        content_layout.addLayout(import_status)
        content_layout.addSpacing(8)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        actions.addStretch(1)
        self.defer_btn = QPushButton("Later")
        self.defer_btn.setObjectName("analysisDeferButton")
        self.defer_btn.setProperty("i18nSourceText", "Later")
        self.import_new_btn = QPushButton("导入新记录")
        self.import_new_btn.setObjectName("analysisSummaryImportButton")
        self.import_new_btn.setProperty("i18nSourceText", "Import new recording")
        self.import_new_btn.setToolTip(
            "Choose a parent folder; eligible deepest recording folders will be discovered before import."
        )
        self.import_new_btn.clicked.connect(self._choose_import_directory)
        self.continue_btn = QPushButton("Enter event detection →")
        self.continue_btn.setObjectName("analysisContinueButton")
        self.continue_btn.setProperty(
            "i18nSourceText", "Enter event detection →"
        )
        self.continue_btn.setDefault(True)
        self.continue_btn.clicked.connect(lambda: self.page_requested.emit(1))
        actions.addWidget(self.defer_btn)
        actions.addWidget(self.import_new_btn)
        actions.addWidget(self.continue_btn)
        content_layout.addLayout(actions)
        for button in (self.defer_btn, self.import_new_btn, self.continue_btn):
            button.setMinimumHeight(40)
            button.setSizePolicy(
                QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed
            )
        content_layout.addStretch(1)

        scroll.setWidget(content)
        root.addWidget(scroll, 1)

        # Keep the old list API for existing callers/tests while the visible
        # pipeline is now represented by the right-hand rail and CTA.
        self.pipeline_buttons = [self.continue_btn]
        for page_index in range(2, 6):
            compatibility_button = QPushButton(self)
            compatibility_button.setObjectName("analysisLegacyPipelineButton")
            compatibility_button.setVisible(False)
            compatibility_button.clicked.connect(
                lambda _checked=False, index=page_index: self.page_requested.emit(index)
            )
            self.pipeline_buttons.append(compatibility_button)

    @staticmethod
    def _metric(
        parent_layout: QHBoxLayout,
        icon_kind: str,
        label: str,
        value: str,
    ) -> QLabel:
        frame = QFrame()
        frame.setObjectName("analysisOverviewMetricCard")
        frame.setMinimumHeight(int(CARD_HEIGHT_COMPACT))
        install_analysis_light_card_shadow(frame)
        frame_layout = QHBoxLayout(frame)
        frame_layout.setContentsMargins(14, 12, 14, 12)
        frame_layout.setSpacing(12)
        icon = AnalysisLineIcon(
            icon_kind,
            size=38,
            color=ANALYSIS_LIGHT_ACCENT,
            active_color=ANALYSIS_LIGHT_ACCENT,
            center_on_background=True,
            parent=frame,
        )
        icon.setObjectName("analysisOverviewMetricIcon")
        icon.setAccessibleName(label)
        copy = QVBoxLayout()
        copy.setContentsMargins(0, 0, 0, 0)
        copy.setSpacing(2)
        label_widget = QLabel(label)
        label_widget.setObjectName("analysisOverviewMetricLabel")
        label_widget.setProperty("i18nSourceText", label)
        label_widget.setWordWrap(True)
        label_widget.setMinimumWidth(0)
        label_widget.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Minimum
        )
        value_widget = QLabel(_summary_wrap_long_tokens(value))
        value_widget.setToolTip(str(value))
        value_widget.setAccessibleDescription(str(value))
        value_widget.setObjectName("analysisOverviewMetricValue")
        value_widget.setWordWrap(True)
        value_widget.setMinimumWidth(0)
        value_widget.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Minimum
        )
        copy.addWidget(label_widget)
        copy.addWidget(value_widget)
        frame_layout.addWidget(icon)
        frame_layout.addLayout(copy, 1)
        parent_layout.addWidget(frame, 1)
        return value_widget

    def _on_language_changed(self, _language) -> None:
        """Refresh dynamic table/status cells after a language switch."""
        self._render_recordings()
        if self._recordings:
            self._refresh_overview_status()

    def set_project(self, project: ProjectView) -> None:
        self._project_id = str(getattr(project, "project_id", "") or "") or None
        self._set_metric_value(self.project_name_value, project.name)
        self._set_metric_value(self.recording_count_value, project.recording_count)
        if not self._recordings:
            self._set_metric_value(
                self.status_value,
                self._t("Can enter event detection")
                if project.recording_count
                else self._t("Not available"),
            )

    def set_context(self, context: ProjectContext) -> None:
        self._set_metric_value(self.project_name_value, context.name)
        self.recording_value.setText(context.recording_id or "Not selected")
        # Preserve the existing context contract for pages that consume this
        # compatibility value before recordings_updated arrives.
        self._set_metric_value(
            self.gaze_value,
            "Available after import" if context.recording_id else "Not available",
        )
        if self._recordings:
            self._refresh_overview_status()

    def set_recordings(self, recordings: list[RecordingDetailView]) -> None:
        """Populate the compatibility view from legacy recording DTOs.

        The production bootstrap uses ``set_summary_recordings`` so that the
        table can expose source-aware management fields.  Keeping this route
        intact avoids breaking project/import pages and focused legacy tests.
        """
        self._set_table_schema(False)
        self._summary_mode = False
        self._recordings = list(recordings or [])
        self._set_metric_value(self.recording_count_value, len(self._recordings))
        self._render_recordings()
        self._refresh_overview_status()

    def set_summary_recordings(self, recordings: Iterable[SummaryRecordingView]) -> None:
        """Render the source-aware Summary projection from the application port."""
        if hasattr(recordings, "recordings"):
            recordings = getattr(recordings, "recordings")
        self._set_table_schema(True)
        self._summary_mode = True
        self._recordings = list(recordings or [])
        if self._recordings:
            self._project_id = str(getattr(self._recordings[0], "project_id", "") or "") or self._project_id
        self._set_metric_value(self.recording_count_value, len(self._recordings))
        self._render_recordings()
        self._refresh_overview_status()

    def _set_table_schema(self, summary: bool) -> None:
        headers = self._TABLE_HEADERS if summary else self._LEGACY_TABLE_HEADERS
        if self.recordings_table.columnCount() == len(headers) and [
            self.recordings_table.horizontalHeaderItem(i).text()
            if self.recordings_table.horizontalHeaderItem(i) is not None
            else ""
            for i in range(len(headers))
        ] == list(headers):
            return
        self.recordings_table.clearContents()
        self.recordings_table.setColumnCount(len(headers))
        self.recordings_table.setHorizontalHeaderLabels(list(headers))
        self.recordings_table.setProperty("i18nSourceHeaders", list(headers))
        table_header = self.recordings_table.horizontalHeader()
        for column in range(len(headers)):
            table_header.setSectionResizeMode(column, QHeaderView.ResizeMode.Interactive)
            header_item = self.recordings_table.horizontalHeaderItem(column)
            if header_item is not None:
                header_item.setTextAlignment(
                    Qt.AlignmentFlag.AlignLeft
                    if column == 0
                    else Qt.AlignmentFlag.AlignCenter
                )
        table_header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        widths = {
            1: 92,
            2: 72,
            3: 74 if summary else 64,
            4: 104 if summary else 70,
            5: 78,
            6: 118,
            7: 88,
            8: 82,
        }
        for column, width in widths.items():
            if column < len(headers):
                self.recordings_table.setColumnWidth(column, width)

    def _refresh_overview_status(self) -> None:
        has_gaze = any(item.gaze_rows_total > 0 for item in self._recordings)
        self._set_metric_value(
            self.gaze_value,
            self._t("Imported") if has_gaze else self._t("Unavailable"),
        )
        self._set_metric_value(
            self.status_value,
            self._t("Can enter event detection")
            if has_gaze
            else self._t("Not available"),
        )

    def _render_recordings(self, _query: str | None = None) -> None:
        query = self.recordings_search.text().strip().lower()
        self._visible_recordings = [
            recording
            for recording in self._recordings
            if not query
            or query in str(recording.recording_id).lower()
            or query in self._display_name(recording).lower()
            or query in str(recording.status).lower()
            or query in str(recording.adapter_id).lower()
        ]

        self.recordings_table.setRowCount(len(self._visible_recordings))
        for row, recording in enumerate(self._visible_recordings):
            values = self._recording_row_values(recording)
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                if column > 0:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if self._summary_mode and column in {3, 4}:
                    item.setToolTip(self._summary_cell_tooltip(recording, column))
                self.recordings_table.setItem(row, column, item)
            self._set_status_cell(row, values[7])
            status_item = self.recordings_table.item(row, 7)
            if status_item is not None:
                status_item.setForeground(
                    QColor(
                        STATUS_OK
                        if values[7] == self._t("Available")
                        else "#6D7890"
                    )
                )
                if values[7] == self._t("Available"):
                    status_item.setBackground(QColor("#E4F6EC"))
            if self._summary_mode:
                self._set_external_cell(row, values[4], recording)

        self._update_recordings_table_height()
        self._render_recording_cards()
        is_empty = not self._visible_recordings
        has_recordings = not is_empty
        self.recordings_table.setVisible(has_recordings and self._view_mode == "table")
        self.recordings_cards.setVisible(has_recordings and self._view_mode == "card")
        self.recordings_empty_label.setVisible(is_empty)
        if is_empty:
            self.recordings_empty_label.setText(
                self._t("No imported recordings yet.")
                if not self._recordings
                else self._t("No recordings match the current search.")
            )

    def _update_recordings_table_height(self) -> None:
        """Cap the table at its content height; keep a few rows as minimum."""
        table = self.recordings_table
        row_count = table.rowCount()
        row_height = table.verticalHeader().defaultSectionSize()
        chrome = table.horizontalHeader().height() + 2 * table.frameWidth()
        scrollbar = table.horizontalScrollBar()
        if scrollbar.maximum() > 0:
            chrome += scrollbar.sizeHint().height()
        content_height = chrome + table.verticalHeader().length()
        visible_min_rows = min(max(row_count, 1), self._TABLE_MIN_VISIBLE_ROWS)
        min_height = min(content_height, chrome + visible_min_rows * row_height)
        table.setMinimumHeight(max(min_height, chrome + row_height))
        table.setMaximumHeight(max(content_height, chrome + row_height))

    def _set_view_mode(self, mode: str) -> None:
        if mode not in {"table", "card"}:
            return
        self._view_mode = mode
        self.card_view_btn.setChecked(mode == "card")
        self.table_view_btn.setChecked(mode == "table")
        self.card_view_btn.setProperty("activeView", mode == "card")
        self.table_view_btn.setProperty("activeView", mode == "table")
        self.card_view_btn.setIcon(
            analysis_icon("grid", 18, "#FFFFFF" if mode == "card" else "#64748B")
        )
        self.table_view_btn.setIcon(
            analysis_icon("table", 18, "#FFFFFF" if mode == "table" else "#64748B")
        )
        self._render_recordings()

    def _render_recording_cards(self) -> None:
        while self._recordings_cards_layout.count():
            item = self._recordings_cards_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        self._recording_cards = []

        for index, recording in enumerate(self._visible_recordings):
            if self._summary_mode:
                metadata = (
                    f"{self._format_size(recording.size_bytes)} · "
                    f"{self._available_data_text(recording)} · "
                    f"{self._source_count_text(recording)} · "
                    f"{self._external_video_text(recording)}"
                )
            else:
                metadata = (
                    f"{self._format_size(recording.size_bytes)} · "
                    f"{self._available_data_text(recording)}"
                )
            card = _RecordingCard(
                self._display_name(recording),
                metadata,
                recording_id=str(recording.recording_id),
                parent=self.recordings_cards,
            )
            card.context_requested.connect(self._on_card_context_menu)
            self._recording_cards.append(card)
            row, column = divmod(index, 3)
            self._recordings_cards_layout.addWidget(card, row, column)

    def _set_status_cell(self, row: int, value: str) -> None:
        wrapper = QWidget()
        wrapper_layout = QHBoxLayout(wrapper)
        wrapper_layout.setContentsMargins(0, 0, 0, 0)
        wrapper_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        chip = QLabel(value)
        chip.setObjectName("analysisStatusChip")
        chip.setProperty(
            "statusKind",
            "available" if value == self._t("Available") else "other",
        )
        chip.setAlignment(Qt.AlignmentFlag.AlignCenter)
        wrapper_layout.addWidget(chip)
        self.recordings_table.setCellWidget(row, 7, wrapper)

    def _set_external_cell(self, row: int, value: str, recording: Any) -> None:
        item = self.recordings_table.item(row, 4)
        if item is None:
            return
        normalized = str(getattr(recording, "external_video_status", "") or "").lower()
        item.setForeground(QColor(STATUS_OK if normalized == "detected" else "#6D7890"))
        if normalized == "detected":
            item.setBackground(QColor("#E4F6EC"))

    def _recording_row_values(self, recording: Any) -> tuple[str, ...]:
        gaze = (
            self._t("Imported")
            if recording.gaze_rows_total > 0
            else self._t("Unavailable")
        )
        video = "1" if recording.scene_frames_total is not None else "—"
        if not self._summary_mode:
            return (
                self._display_name(recording),
                gaze,
                video,
                "—",
                "—",
                self._format_size(recording.size_bytes),
                self._format_timestamp(recording.created_at_utc),
                self._status_text(recording.status),
            )
        return (
            self._display_name(recording),
            gaze,
            video,
            self._source_count_text(recording),
            self._external_video_text(recording),
            self._format_size(recording.size_bytes),
            self._format_timestamp(recording.created_at_utc),
            self._status_text(recording.status),
        )

    @staticmethod
    def _source_count_text(recording: Any) -> str:
        return str(max(0, int(getattr(recording, "available_source_count", 0) or 0)))

    @staticmethod
    def _external_video_text(recording: Any) -> str:
        normalized = str(getattr(recording, "external_video_status", "") or "").lower()
        return {
            "detected": "Detected",
            "unreadable": "Unreadable",
            "blocked": "Blocked",
            "not_detected": "Not detected",
        }.get(normalized, "Not detected")

    def _summary_cell_tooltip(self, recording: Any, column: int) -> str:
        if column == 3:
            available = self._source_count_text(recording)
            blocked = max(0, int(getattr(recording, "blocked_source_count", 0) or 0))
            return (
                f"{available} selectable READY source(s)."
                + (f" {blocked} blocked source(s) are hidden." if blocked else "")
            )
        reason = getattr(recording, "external_video_reason", None)
        file_name = getattr(recording, "external_video_file_name", None)
        details = [part for part in (file_name, reason) if part]
        return "; ".join(details) or "External-video detection only; sync readiness is separate."

    def _available_data_text(self, recording: Any) -> str:
        available: list[str] = []
        if recording.gaze_rows_total > 0:
            available.append(self._t("Gaze CSV"))
        if recording.scene_frames_total is not None:
            available.append(self._t("Video"))
        return " · ".join(available) or self._t("Unavailable")

    @staticmethod
    def _format_size(size_bytes: int | None) -> str:
        if size_bytes is None or size_bytes < 0:
            return "—"
        units = ("B", "KB", "MB", "GB", "TB")
        value = float(size_bytes)
        unit_index = 0
        while value >= 1024.0 and unit_index < len(units) - 1:
            value /= 1024.0
            unit_index += 1
        if unit_index == 0:
            return f"{int(value)} {units[unit_index]}"
        return f"{value:.1f} {units[unit_index]}"

    @staticmethod
    def _display_name(recording: Any) -> str:
        """Show the source-folder label while keeping recording_id internal."""
        return str(recording.participant_id or "").strip() or recording.recording_id

    def _status_text(self, status: str) -> str:
        normalized = str(status or "").strip().lower()
        if normalized in {"ready", "available", "imported", "completed", "ok"}:
            return self._t("Available")
        if normalized in {"failed", "error"}:
            return self._t("Failed")
        if normalized in {"pending", "running", "processing"}:
            return self._t("Processing")
        return status or self._t("Unavailable")

    def _format_timestamp(self, value: str) -> str:
        try:
            timestamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except (TypeError, ValueError):
            return value or "—"
        if timestamp.tzinfo is None:
            timestamp = timestamp.replace(tzinfo=timezone.utc)
        now = datetime.now(timestamp.tzinfo)
        if timestamp.date() == now.date():
            return f"{self._t('Today')} {timestamp:%H:%M}"
        return timestamp.strftime("%Y-%m-%d %H:%M")

    def _on_recording_activated(self, row: int, _column: int) -> None:
        if 0 <= row < len(self._visible_recordings):
            self.recording_selected.emit(self._visible_recordings[row].recording_id)

    def _on_table_context_menu(self, position) -> None:
        index = self.recordings_table.indexAt(position)
        row = index.row()
        if not (0 <= row < len(self._visible_recordings)):
            return
        self.recordings_table.selectRow(row)
        global_position = self.recordings_table.viewport().mapToGlobal(position)
        self._show_recording_context_menu(
            str(self._visible_recordings[row].recording_id), global_position
        )

    def _on_card_context_menu(self, recording_id: str, global_position) -> None:
        self._show_recording_context_menu(str(recording_id), global_position)

    def _show_recording_context_menu(self, recording_id: str, global_position) -> None:
        """Expose the same edit/delete actions for table rows and cards."""

        menu = QMenu(self)
        menu.setObjectName("analysisSummaryRecordingMenu")
        menu.setStyleSheet(
            """
            QMenu#analysisSummaryRecordingMenu {
                background: #FFFEFA; color: #3D3B35; border: 1px solid #DED8CB;
                border-radius: 8px; padding: 6px;
            }
            QMenu#analysisSummaryRecordingMenu::item {
                padding: 8px 28px 8px 12px; border-radius: 6px;
            }
            QMenu#analysisSummaryRecordingMenu::item:selected {
                background: #EAF1FD; color: #3B82F6;
            }
            """
        )
        edit_action = menu.addAction("编辑")
        delete_action = menu.addAction("删除")
        edit_action.triggered.connect(
            lambda _checked=False, rid=str(recording_id): self.edit_requested.emit(rid)
        )
        delete_action.triggered.connect(
            lambda _checked=False, rid=str(recording_id): self.recording_delete_menu_requested.emit(
                rid
            )
        )
        menu.exec(global_position)

    # ------------------------------------------------------------------
    # Backend-owned management/import intents
    # ------------------------------------------------------------------

    def _choose_import_directory(self) -> None:
        selected = QFileDialog.getExistingDirectory(
            self,
            "Select recording folder",
            str(Path.home()),
        )
        if selected:
            self.import_status_label.setVisible(True)
            self.import_status_label.setStyleSheet(f"color: {STATUS_MUTED};")
            self.import_status_label.setText(
                "Inspecting the selected folder for import-eligible recording data…"
            )
            self.import_new_btn.setEnabled(False)
            self.import_directory_requested.emit(Path(selected))

    def bind_import_task(self, task_id: str) -> None:
        self._import_task_id = str(task_id)
        self.import_status_label.setVisible(True)
        self.import_status_label.setStyleSheet(f"color: {STATUS_MUTED};")
        self.import_status_label.setText("Importing recording…")
        self.import_cancel_btn.setVisible(True)
        self.import_cancel_btn.setEnabled(True)
        self.import_new_btn.setEnabled(False)

    def set_import_progress(self, progress: ProgressView) -> None:
        if self._import_task_id and str(progress.task_id) != self._import_task_id:
            return
        if not self._import_task_id:
            self._import_task_id = str(progress.task_id)
        percent = max(0.0, min(100.0, float(progress.percent)))
        message = str(progress.message or progress.stage or "Importing recording…")
        self.import_status_label.setVisible(True)
        self.import_status_label.setStyleSheet(f"color: {STATUS_MUTED};")
        self.import_status_label.setText(f"{message} ({percent:.0f}%)")
        self.import_cancel_btn.setVisible(True)

    def set_import_task_state(self, task_id: str, state: TaskState) -> None:
        if self._import_task_id and str(task_id) != self._import_task_id:
            return
        if self._import_task_id is None and not str(task_id).startswith("import_"):
            return
        normalized = state.value if isinstance(state, TaskState) else str(state)
        self.import_status_label.setVisible(True)
        if normalized == TaskState.SUCCEEDED.value:
            self.import_status_label.setStyleSheet(f"color: {STATUS_OK};")
            self.import_status_label.setText("Import complete. Summary refreshed.")
            self.import_cancel_btn.setVisible(False)
            self.import_new_btn.setEnabled(True)
            self._import_task_id = None
        elif normalized == TaskState.CANCELLED.value:
            self.import_status_label.setStyleSheet(f"color: {STATUS_MUTED};")
            self.import_status_label.setText("Import cancelled; no recording was added.")
            self.import_cancel_btn.setVisible(False)
            self.import_new_btn.setEnabled(True)
            self._import_task_id = None
        elif normalized == TaskState.FAILED.value:
            self.import_status_label.setStyleSheet(f"color: {STATUS_ERROR};")
            self.import_status_label.setText("Import failed. Review the error and retry.")
            self.import_cancel_btn.setVisible(False)
            self.import_new_btn.setEnabled(True)
            self._import_task_id = None
        elif normalized in {TaskState.RUNNING.value, TaskState.CANCELLING.value}:
            self.import_status_label.setStyleSheet(f"color: {STATUS_MUTED};")
            self.import_status_label.setText(
                "Cancelling import…" if normalized == TaskState.CANCELLING.value else "Importing recording…"
            )
            self.import_cancel_btn.setVisible(True)
            self.import_cancel_btn.setEnabled(normalized == TaskState.RUNNING.value)

    def set_import_error(self, task_id: str, error: object) -> None:
        if self._import_task_id and str(task_id) != self._import_task_id:
            return
        message = getattr(error, "message", None) or str(error)
        self.import_status_label.setVisible(True)
        self.import_status_label.setStyleSheet(f"color: {STATUS_ERROR};")
        self.import_status_label.setText(f"Import failed: {message}")
        self.import_cancel_btn.setVisible(False)
        self.import_new_btn.setEnabled(True)
        self._import_task_id = None

    def _cancel_import(self) -> None:
        if self._import_task_id:
            self.cancel_import_requested.emit(self._import_task_id)
            self.set_import_task_state(self._import_task_id, TaskState.CANCELLING)

    def show_import_discovery(self, discovery: ImportRecordingDiscoveryView) -> None:
        if self._import_dialog is not None:
            self._import_dialog.close()
            self._import_dialog.deleteLater()
        self.import_new_btn.setEnabled(True)
        self.import_status_label.setVisible(bool(discovery.warnings or not discovery.candidates))
        self._import_dialog = ImportRecordingCandidateDialog(discovery, self)
        self._import_dialog.candidate_confirmed.connect(self.import_candidate_requested.emit)
        self._import_dialog.finished.connect(self._on_import_dialog_finished)
        self._import_dialog.open()

    def _on_import_dialog_finished(self, _result: int) -> None:
        if self._import_dialog is not None:
            self._import_dialog.deleteLater()
            self._import_dialog = None

    def show_deletion_preview(
        self,
        recording_id: str,
        preview: RecordingDeletionPreviewView,
    ) -> None:
        if self._management_dialog is not None:
            self._management_dialog.close()
            self._management_dialog.deleteLater()
        recording = next(
            (item for item in self._recordings if str(item.recording_id) == str(recording_id)),
            None,
        )
        display_name = self._display_name(recording) if recording is not None else str(recording_id)
        if self._pending_delete_recording_id == str(recording_id):
            dialog = RecordingDeleteConfirmationDialog(preview, display_name, self)
            dialog.confirmed.connect(
                lambda token, rid=str(recording_id): self.delete_recording_requested.emit(
                    rid, token
                )
            )
            dialog.finished.connect(self._on_delete_confirmation_finished)
            self._delete_confirmation_dialog = dialog
            dialog.open()
            return

        dialog = RecordingManagementDialog(preview, display_name, self)
        dialog.source_selected.connect(
            lambda source_id, rid=str(recording_id): self.source_artifact_inventory_requested.emit(
                rid, str(source_id)
            )
        )
        dialog.delete_sources_requested.connect(
            lambda source_ids, cascade, rid=str(recording_id): self.delete_sources_requested.emit(
                rid, source_ids, cascade
            )
        )
        dialog.delete_recording_requested.connect(
            lambda token, rid=str(recording_id): self.delete_recording_requested.emit(rid, token)
        )
        dialog.delete_artifacts_requested.connect(
            lambda source_id, artifact_ids, token, rid=str(recording_id): self.delete_artifacts_requested.emit(
                rid, str(source_id), artifact_ids, token
            )
        )
        dialog.empty_trash_requested.connect(
            lambda token, rid=str(recording_id): self.empty_project_trash_requested.emit(
                rid, str(token)
            )
        )
        dialog.finished.connect(self._on_management_dialog_finished)
        self._management_dialog = dialog
        dialog.emit_initial_source_selection()
        dialog.open()

    def show_source_artifact_inventory(
        self,
        recording_id: str,
        analysis_source_id: str,
        inventory: object,
    ) -> None:
        dialog = self._management_dialog
        if dialog is None or str(dialog.preview.recording_id) != str(recording_id):
            return
        if str(getattr(inventory, "analysis_source_id", "")) != str(analysis_source_id):
            return
        dialog.set_artifact_inventory(inventory)

    def _on_delete_confirmation_finished(self, _result: int) -> None:
        if self._delete_confirmation_dialog is not None:
            self._delete_confirmation_dialog.deleteLater()
            self._delete_confirmation_dialog = None
        self._pending_delete_recording_id = None

    def mark_delete_pending(self, recording_id: str) -> None:
        """Keep a right-click delete intent until its fresh preview arrives."""
        self._pending_delete_recording_id = str(recording_id)

    def _on_management_dialog_finished(self, _result: int) -> None:
        if self._management_dialog is not None:
            self._management_dialog.deleteLater()
            self._management_dialog = None

    def set_management_operation_started(self, _task_id: str, operation: str) -> None:
        if self._management_dialog is not None:
            self._management_dialog.set_busy(True, f"{operation.replace('_', ' ').title()}…")

    def set_management_operation_failed(self, _task_id: str, error: object) -> None:
        if str(_task_id).startswith("summary_deletion_preview_"):
            self._pending_delete_recording_id = None
        if self._management_dialog is not None:
            message = getattr(error, "message", None) or str(error)
            self._management_dialog.set_error(message)

    def set_management_operation_succeeded(
        self,
        _task_id: str,
        receipt: RecordingDeletionReceiptView,
    ) -> None:
        if self._management_dialog is not None:
            self._management_dialog.set_success("Operation complete. Summary refreshed.")
            if str(_task_id).startswith("summary_empty_project_trash_"):
                self._management_dialog.set_busy(False)
                self._management_dialog.set_success(
                    "回收站已永久清空，磁盘空间已释放。"
                )
                return
            if str(_task_id).startswith("summary_delete_artifacts_"):
                self._management_dialog.set_busy(False)
                self._management_dialog.set_success(
                    "History artifact removed. Inventory refreshed."
                )
                return
            self._management_dialog.close()
            self._management_dialog = None

    def set_summary_error(self, error: object) -> None:
        message = getattr(error, "message", None) or str(error)
        self.recordings_empty_label.setText(f"Unable to load Summary: {message}")
        self.recordings_empty_label.setVisible(True)
