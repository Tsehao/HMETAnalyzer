"""Dialogs used by the Summary recording-management workflow."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from hmet_analyzer.application.dto.summary_recording import (
    AnalysisSourceArtifactInventoryView,
    AnalysisSourceDeletionItemView,
    ImportRecordingDiscoveryView,
    RecordingDeletionPreviewView,
)
from hmet_analyzer.app.analysis_source_display import analysis_source_display_name
from hmet_analyzer.app.themes.analysis_light_theme import (
    install_analysis_light_card_shadow,
)
from hmet_analyzer.app.themes.tokens import STATUS_ERROR, STATUS_OK


def _dialog_style() -> str:
    return """
    QDialog#recordingManagementDialog,
    QDialog#recordingDeleteConfirmationDialog,
    QDialog#importRecordingCandidateDialog {
        background: #FFFEFA;
        color: #3D3B35;
    }
    QFrame#recordingManagementSurface,
    QFrame#recordingDeleteConfirmationSurface,
    QFrame#importRecordingSurface {
        background: #FFFEFA;
        border: 1px solid #DED8CB;
        border-radius: 8px;
    }

    QDialog#recordingManagementDialog QLabel#summaryDialogTitle,
    QDialog#recordingDeleteConfirmationDialog QLabel#summaryDialogTitle,
    QDialog#importRecordingCandidateDialog QLabel#summaryDialogTitle {
        color: #3D3B35; font-size: 20px; font-weight: 700;
    }
    QDialog#recordingManagementDialog QLabel#summaryDialogSubtitle,
    QDialog#recordingDeleteConfirmationDialog QLabel#summaryDialogSubtitle,
    QDialog#importRecordingCandidateDialog QLabel#summaryDialogSubtitle {
        color: #77756D; font-size: 12px;
    }
    QDialog#recordingManagementDialog QLabel#summaryDialogSectionTitle,
    QDialog#recordingDeleteConfirmationDialog QLabel#summaryDialogSectionTitle,
    QDialog#importRecordingCandidateDialog QLabel#summaryDialogSectionTitle {
        color: #3D3B35; font-size: 13px; font-weight: 700;
    }
    QDialog#recordingManagementDialog QLabel#summaryDialogBody,
    QDialog#recordingDeleteConfirmationDialog QLabel#summaryDialogBody,
    QDialog#importRecordingCandidateDialog QLabel#summaryDialogBody {
        color: #77756D; font-size: 12px;
    }
    QDialog#recordingManagementDialog QLabel#summaryDialogDependency,
    QDialog#recordingDeleteConfirmationDialog QLabel#summaryDialogDependency {
        background: #FFF7ED; color: #9A3412; border: 1px solid #FED7AA;
        border-radius: 6px; padding: 7px 9px;
    }

    /* Keep source and history content inside the dialog's scroll viewport. */
    QDialog#recordingManagementDialog QScrollArea#summarySourceScroll {
        background: transparent; border: none;
    }
    QDialog#recordingManagementDialog QScrollArea#summarySourceScroll QWidget#summaryDialogContent {
        background: #FFFEFA;
    }
    QDialog#recordingManagementDialog QFrame#summarySourceList,
    QDialog#recordingManagementDialog QFrame#summarySourceRow,
    QDialog#recordingManagementDialog QFrame#summaryDangerZone {
        background: #FFFEFA; border: none;
    }
    QDialog#recordingManagementDialog QCheckBox#summarySourceCheck {
        color: #3D3B35; spacing: 8px; min-height: 34px; max-height: 34px;
    }
    QDialog#recordingManagementDialog QCheckBox#summarySourceCheck:hover { color: #3B82F6; }
    QDialog#recordingManagementDialog QCheckBox#summarySourceCheck:disabled { color: #77756D; }
    QDialog#recordingManagementDialog QCheckBox#summaryCascadeCheck {
        color: #77756D; spacing: 8px; min-height: 34px;
    }
    QDialog#recordingManagementDialog QLabel#summarySourceName {
        color: #3D3B35; font-size: 13px; font-weight: 650;
    }
    QDialog#recordingManagementDialog QLabel#summarySourceMeta,
    QDialog#recordingManagementDialog QLabel#summarySourceDependency {
        color: #77756D; font-size: 12px;
    }
    QDialog#recordingManagementDialog QLabel#summarySourceDependency { color: #8A4B08; }

    QDialog#recordingManagementDialog QTableWidget#summaryArtifactTable,
    QDialog#importRecordingCandidateDialog QTableWidget#summaryImportCandidates {
        background: #FFFEFA; color: #3D3B35; border: 1px solid #DED8CB;
        border-radius: 8px; gridline-color: #DED8CB;
        selection-background-color: #EAF1FD; selection-color: #3D3B35;
        alternate-background-color: #F7F5EF;
    }
    QDialog#recordingManagementDialog QTableWidget#summaryArtifactTable::item,
    QDialog#importRecordingCandidateDialog QTableWidget#summaryImportCandidates::item {
        padding: 6px;
    }
    QDialog#recordingManagementDialog QTableWidget#summaryArtifactTable::item:selected,
    QDialog#importRecordingCandidateDialog QTableWidget#summaryImportCandidates::item:selected {
        background: #EAF1FD; color: #3D3B35;
    }
    QDialog#recordingManagementDialog QHeaderView#summaryArtifactHeader::section,
    QDialog#importRecordingCandidateDialog QHeaderView#summaryImportCandidatesHeader::section {
        background: #F7F5EF; color: #77756D; border: none;
        border-bottom: 1px solid #DED8CB; padding: 0 8px; min-height: 34px;
    }
    QDialog#recordingManagementDialog QCheckBox#summaryArtifactCheck {
        spacing: 0; min-width: 20px; min-height: 20px;
    }

    /* This selector intentionally outranks the application-wide QPushButton rule. */
    QDialog#recordingManagementDialog QPushButton,
    QDialog#recordingDeleteConfirmationDialog QPushButton,
    QDialog#importRecordingCandidateDialog QPushButton {
        min-width: 0; min-height: 42px; max-height: 56px;
        padding: 0 12px; border-radius: 8px;
        font-size: 12px; font-weight: 650;
    }
    QDialog#recordingManagementDialog QFrame#summaryDialogFooter {
        background: #FFFEFA; border-top: 1px solid #DED8CB;
    }
    QDialog#recordingManagementDialog QPushButton#summarySecondaryButton,
    QDialog#recordingManagementDialog QPushButton#summaryCancelButton,
    QDialog#recordingDeleteConfirmationDialog QPushButton#summaryCancelButton,
    QDialog#importRecordingCandidateDialog QPushButton#summaryCancelButton {
        background: #FFFEFA; color: #3D3B35; border: 1px solid #DED8CB;
    }
    QDialog#recordingManagementDialog QPushButton#summarySecondaryButton:hover,
    QDialog#recordingManagementDialog QPushButton#summaryCancelButton:hover,
    QDialog#recordingDeleteConfirmationDialog QPushButton#summaryCancelButton:hover,
    QDialog#importRecordingCandidateDialog QPushButton#summaryCancelButton:hover {
        background: #F7F5EF; border-color: #DED8CB;
    }
    QDialog#recordingManagementDialog QPushButton#summaryDangerButton,
    QDialog#recordingDeleteConfirmationDialog QPushButton#summaryDangerButton {
        background: #FFFEFA; color: #B42318; border: 1px solid #F0A7A1;
    }
    QDialog#recordingManagementDialog QPushButton#summaryDangerButton:hover,
    QDialog#recordingDeleteConfirmationDialog QPushButton#summaryDangerButton:hover {
        background: #FFF4F2; border-color: #D92D20;
    }
    QDialog#recordingManagementDialog QPushButton#summaryDangerButton:disabled,
    QDialog#recordingManagementDialog QPushButton#summarySecondaryButton:disabled,
    QDialog#recordingManagementDialog QPushButton#summaryArtifactDeleteButton:disabled {
        background: #F7F5EF; color: #9B988F; border-color: #DED8CB;
    }
    QDialog#recordingManagementDialog QPushButton#summaryArtifactDeleteButton {
        background: #FFF8F0; color: #B54708; border: 1px solid #F4C27A;
    }
    QDialog#recordingManagementDialog QPushButton#summaryArtifactDeleteButton:hover {
        background: #FFF1DF; border-color: #D97706;
    }
    """


class RecordingManagementDialog(QDialog):
    """Review dependencies and emit backend deletion intents."""

    delete_sources_requested = Signal(tuple, bool)
    delete_recording_requested = Signal(str)
    source_selected = Signal(str)
    delete_artifacts_requested = Signal(str, tuple, str)
    empty_trash_requested = Signal(str)

    def __init__(
        self,
        preview: RecordingDeletionPreviewView,
        display_name: str,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.preview = preview
        self.display_name = display_name
        self._source_checks: dict[str, QCheckBox] = {}
        self._artifact_inventory: AnalysisSourceArtifactInventoryView | None = None
        self._artifact_checks: dict[str, QCheckBox] = {}
        self.setObjectName("recordingManagementDialog")
        self.setWindowTitle(f"管理记录 · {display_name}")
        self.setModal(True)
        self.setMinimumSize(620, 560)
        self.resize(720, 760)
        self.setStyleSheet(_dialog_style())
        self._build_ui()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(24, 24, 24, 24)
        outer.setSpacing(0)

        surface = QFrame()
        surface.setObjectName("recordingManagementSurface")
        install_analysis_light_card_shadow(surface)
        root = QVBoxLayout(surface)
        root.setContentsMargins(20, 18, 20, 18)
        root.setSpacing(12)

        title = QLabel(f"管理记录 · {self.display_name}")
        title.setObjectName("summaryDialogTitle")
        title.setWordWrap(True)
        root.addWidget(title)
        subtitle = QLabel(
            f"记录 ID：{self.preview.recording_id} · "
            f"{len(self.preview.sources)} 个数据源"
        )
        subtitle.setObjectName("summaryDialogSubtitle")
        subtitle.setWordWrap(True)
        root.addWidget(subtitle)

        # One scroll viewport owns every variable-height section.  Keeping the
        # source rows, history table and danger copy in the same layout means
        # wrapped dependency text can only increase the scrollable content
        # height; it can never paint over the next section or the footer.
        source_scroll = QScrollArea()
        source_scroll.setObjectName("summarySourceScroll")
        source_scroll.setWidgetResizable(True)
        source_scroll.setFrameShape(QFrame.Shape.NoFrame)
        source_scroll.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
        )
        self.source_scroll = source_scroll
        source_content = QWidget()
        source_content.setObjectName("summaryDialogContent")
        source_layout = QVBoxLayout(source_content)
        source_layout.setContentsMargins(0, 0, 6, 0)
        source_layout.setSpacing(10)
        source_layout.addWidget(self._section_title("数据源"))
        source_list = QFrame()
        source_list.setObjectName("summarySourceList")
        source_list_layout = QVBoxLayout(source_list)
        source_list_layout.setContentsMargins(0, 0, 0, 0)
        source_list_layout.setSpacing(8)
        for item in self.preview.sources:
            source_list_layout.addWidget(self._source_row(item))
        if not self.preview.sources:
            empty_sources = QLabel("当前记录没有可用的数据源。")
            empty_sources.setObjectName("summaryDialogBody")
            empty_sources.setWordWrap(True)
            source_list_layout.addWidget(empty_sources)
        source_layout.addWidget(source_list)

        self.dependency_label = QLabel()
        self.dependency_label.setObjectName("summaryDialogDependency")
        self.dependency_label.setWordWrap(True)
        self.dependency_label.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum
        )
        self._set_dependency_text()
        source_layout.addWidget(self.dependency_label)

        source_layout.addWidget(self._section_title("分析历史"))
        self.artifact_status_label = QLabel(
            "请选择上方的数据源，查看其历史分析产物。"
        )
        self.artifact_status_label.setObjectName("summaryDialogBody")
        self.artifact_status_label.setWordWrap(True)
        source_layout.addWidget(self.artifact_status_label)
        self.footprint_label = QLabel()
        self.footprint_label.setObjectName("summaryDialogBody")
        self.footprint_label.setWordWrap(True)
        self.footprint_label.setText(
            "项目回收站："
            f"{self._format_size(self.preview.trash_size_bytes)} · "
            f"{self.preview.trash_item_count} 个文件。"
            "移至回收站不会立即释放磁盘空间；可在确认后永久清空。"
        )
        source_layout.addWidget(self.footprint_label)
        self.artifact_table = QTableWidget(0, 5)
        self.artifact_table.setObjectName("summaryArtifactTable")
        self.artifact_table.setHorizontalHeaderLabels(
            ["历史产物", "类型", "文件数", "大小", "选择"]
        )
        self.artifact_table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.artifact_table.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection
        )
        self.artifact_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.artifact_table.setWordWrap(False)
        self.artifact_table.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.artifact_table.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded
        )
        self.artifact_table.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.artifact_table.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        self.artifact_table.setMinimumHeight(150)
        self.artifact_table.setMaximumHeight(260)
        self.artifact_table.verticalHeader().setVisible(False)
        self.artifact_table.verticalHeader().setDefaultSectionSize(40)
        artifact_header = self.artifact_table.horizontalHeader()
        artifact_header.setObjectName("summaryArtifactHeader")
        artifact_header.setMinimumSectionSize(42)
        artifact_header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for column in (1, 2, 3, 4):
            artifact_header.setSectionResizeMode(
                column, QHeaderView.ResizeMode.ResizeToContents
            )
        source_layout.addWidget(self.artifact_table)

        # Retain this compatibility property for callers that still inspect
        # the cascade state; the new artifact table is the explicit selection
        # UI and therefore this legacy checkbox stays hidden.
        self.cascade_check = QCheckBox(
            "同时移除明确属于所选数据源的派生产物"
        )
        self.cascade_check.setObjectName("summaryCascadeCheck")
        self.cascade_check.setToolTip(
            "只允许移动明确属于所选数据源的产物；共享或跨记录依赖仍会被阻止。"
        )
        self.cascade_check.setChecked(True)
        self.cascade_check.toggled.connect(self._refresh_actions)
        self.cascade_check.setVisible(False)

        danger_zone = QFrame()
        danger_zone.setObjectName("summaryDangerZone")
        danger_layout = QVBoxLayout(danger_zone)
        danger_layout.setContentsMargins(0, 0, 0, 0)
        danger_layout.setSpacing(8)
        danger_layout.addWidget(self._section_title("危险操作"))
        danger_copy = QLabel(
            "删除记录会将完整数据包移入可恢复回收站，并清理项目选择。"
        )
        danger_copy.setObjectName("summaryDialogBody")
        danger_copy.setWordWrap(True)
        danger_layout.addWidget(danger_copy)
        source_layout.addWidget(danger_zone)
        source_layout.addStretch(1)
        source_scroll.setWidget(source_content)
        root.addWidget(source_scroll, 1)

        self.status_label = QLabel()
        self.status_label.setObjectName("summaryDialogBody")
        self.status_label.setWordWrap(True)
        self.status_label.setMinimumHeight(22)
        self.status_label.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum
        )
        root.addWidget(self.status_label)

        footer = QFrame()
        footer.setObjectName("summaryDialogFooter")
        actions = QGridLayout(footer)
        actions.setContentsMargins(0, 12, 0, 0)
        actions.setHorizontalSpacing(8)
        actions.setVerticalSpacing(8)
        self.delete_artifacts_button = QPushButton("删除选中历史产物")
        self.delete_artifacts_button.setObjectName("summaryArtifactDeleteButton")
        self.delete_artifacts_button.setToolTip(
            "只可删除具有明确记录/数据源归属的已选历史产物。"
        )
        self.delete_artifacts_button.clicked.connect(self._emit_delete_artifacts)
        self.delete_sources_button = QPushButton("移至可恢复回收站")
        self.delete_sources_button.setObjectName("summaryDangerButton")
        self.delete_sources_button.clicked.connect(self._emit_delete_sources)
        self.delete_recording_button = QPushButton("删除整个记录")
        self.delete_recording_button.setObjectName("summaryDangerButton")
        self.delete_recording_button.clicked.connect(self._confirm_delete_recording)
        self.empty_trash_button = QPushButton("永久清空回收站")
        self.empty_trash_button.setObjectName("summaryDangerButton")
        self.empty_trash_button.setToolTip(
            "永久删除当前项目 .trash 中的可恢复数据，释放磁盘空间。"
        )
        self.empty_trash_button.clicked.connect(self._confirm_empty_trash)
        self.cancel_button = QPushButton("关闭")
        self.cancel_button.setObjectName("summaryCancelButton")
        self.cancel_button.clicked.connect(self.reject)
        for button in (
            self.delete_artifacts_button,
            self.delete_sources_button,
            self.delete_recording_button,
            self.empty_trash_button,
            self.cancel_button,
        ):
            button.setSizePolicy(
                QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
            )
            button.setMinimumHeight(42)
        actions.setColumnStretch(0, 1)
        actions.setColumnStretch(1, 1)
        actions.addWidget(self.delete_artifacts_button, 0, 0)
        actions.addWidget(self.delete_sources_button, 0, 1)
        actions.addWidget(self.delete_recording_button, 1, 0)
        actions.addWidget(self.empty_trash_button, 1, 1)
        actions.addWidget(self.cancel_button, 2, 0, 1, 2)
        root.addWidget(footer)
        outer.addWidget(surface)
        self._refresh_actions()

    @staticmethod
    def _section_title(text: str) -> QLabel:
        label = QLabel(text)
        label.setObjectName("summaryDialogSectionTitle")
        return label

    @staticmethod
    def _source_name(item: AnalysisSourceDeletionItemView) -> str:
        """Return a short operator-facing name while retaining raw IDs in tooltips."""
        return analysis_source_display_name(
            source_id=item.source_id,
            source_kind=item.kind,
            created_at_utc=item.created_at_utc,
            fallback=item.display_name,
        )

    @staticmethod
    def _kind_label(kind: str) -> str:
        labels = {
            "source_core": "数据集核心",
            "original_scene": "原始 Scene",
            "synced_external": "外部同步",
            "external_sync": "外部同步",
            "aoi_tracking_run": "AOI 跟踪运行",
            "aoi_mapping_run": "AOI 映射运行",
            "mapping_run": "映射运行",
            "event_run": "事件检测运行",
            "epoch_revision": "Epoch 标注版本",
            "aoi_library_reference": "AOI Library 专属引用",
            "review_revision": "审核修订版本",
            "statistics_run": "统计运行",
        }
        raw = str(kind or "")
        return labels.get(raw, raw or "未标记")

    @classmethod
    def _artifact_name(cls, item: object) -> str:
        """Translate stable artifact labels but keep run IDs readable."""

        raw = str(getattr(item, "display_name", "") or "")
        exact_labels = {
            "Immutable source core": "不可变数据集核心",
            "Source core": "数据集核心",
            "Event history": "事件检测历史",
            "Mapping history": "映射历史",
            "Epoch history": "Epoch 标注历史",
            "Review history": "审核历史",
        }
        if raw in exact_labels:
            return exact_labels[raw]
        if any("\u4e00" <= char <= "\u9fff" for char in raw):
            return raw
        kind_label = cls._kind_label(str(getattr(item, "kind", "")))
        return f"{kind_label} · {raw}" if raw else kind_label

    @staticmethod
    def _reason_label(reason: str) -> str:
        """Shorten known technical reasons for the visible UI."""

        raw = str(reason or "")
        known = {
            "original_scene is protected. Delete the whole recording to remove the original package.":
                "原始 Scene 数据集受保护，请删除整个记录。",
            "Diagnostic-only rows do not own a source package.":
                "仅诊断行不拥有可删除的数据集包。",
            "No safe source-owned package was found for this source.":
                "未找到可安全清理的该数据源数据包。",
            "Immutable source package": "不可变数据集包。",
        }
        return known.get(raw, raw)

    @classmethod
    def _status_text(cls, message: object) -> str:
        """Translate known UI operation statuses without altering backend errors."""

        raw = str(message or "")
        known = {
            "Working…": "处理中…",
            "Operation complete. Summary refreshed.": "操作完成，Summary 已刷新。",
            "History artifact removed. Inventory refreshed.": "历史产物已删除，清单已刷新。",
            "Source deletion completed. Summary refreshed.": "数据源已删除，Summary 已刷新。",
            "Recording deletion completed. Summary refreshed.": "记录已删除，Summary 已刷新。",
            "Recording deletion is currently blocked. Resolve the listed dependencies and reopen this dialog.":
                "当前记录删除被阻止，请解决列出的依赖后重新打开此弹窗。",
            "Recording deletion is blocked by the current backend preview.":
                "当前后端预览阻止删除该记录。",
        }
        if raw in known:
            return known[raw]
        if raw.startswith("Delete ") and raw.endswith("…"):
            return "正在删除…"
        return raw

    def _source_row(self, item: AnalysisSourceDeletionItemView) -> QWidget:
        row = QFrame()
        row.setObjectName("summarySourceRow")
        layout = QVBoxLayout(row)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(3)
        name = self._source_name(item)
        checkbox = QCheckBox()
        checkbox.setObjectName("summarySourceCheck")
        checkbox.setAccessibleName(name)
        checkbox.setToolTip(
            f"数据源 ID：{item.source_id}\n"
            f"原始名称：{item.display_name}\n"
            f"创建时间（UTC）：{item.created_at_utc or '—'}"
        )
        checkbox.setProperty("sourceId", item.source_id)
        checkbox.setProperty("deletable", bool(item.deletable))
        if item.source_id == "original_scene":
            checkbox.setChecked(True)
            checkbox.setEnabled(False)
            checkbox.setToolTip(
                "原始 Scene 数据集受保护，请删除整个记录以移除原始数据包。"
            )
        elif not item.deletable:
            checkbox.setEnabled(False)
        else:
            checkbox.stateChanged.connect(self._refresh_actions)
            checkbox.clicked.connect(
                lambda _checked=False, source_id=item.source_id: self.source_selected.emit(
                    source_id
                )
            )
            self._source_checks[item.source_id] = checkbox
        heading = QHBoxLayout()
        heading.setContentsMargins(0, 0, 0, 0)
        heading.setSpacing(8)
        heading.addWidget(checkbox)
        name_label = QLabel(name)
        name_label.setObjectName("summarySourceName")
        name_label.setWordWrap(True)
        name_label.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum
        )
        heading.addWidget(name_label, 1)
        layout.addLayout(heading)
        metadata = QLabel(
            f"状态：{item.status} · 完整足迹：{self._format_size(item.size_bytes)} · "
            f"核心：{self._format_size(item.core_size_bytes)} · "
            f"专属产物：{self._format_size(item.owned_artifact_size_bytes)}\n"
            f"共享元数据：{self._format_size(item.shared_metadata_size_bytes)}（不计入可回收）· "
            f"预计移至回收站：{self._format_size(item.reclaimable_size_bytes)}"
        )
        metadata.setObjectName("summarySourceMeta")
        metadata.setWordWrap(True)
        layout.addWidget(metadata)
        if item.dependencies or item.blocked_reasons:
            reasons = [dependency.display_name for dependency in item.dependencies]
            reasons.extend(item.blocked_reasons)
            visible_reasons = [self._reason_label(value) for value in reasons]
            detail = QLabel("依赖项：" + "；".join(dict.fromkeys(visible_reasons)))
            detail.setObjectName("summarySourceDependency")
            detail.setWordWrap(True)
            detail.setToolTip(
                "技术详情：" + "; ".join(dict.fromkeys(str(value) for value in reasons))
            )
            layout.addWidget(detail)
        return row

    def emit_initial_source_selection(self) -> None:
        """Request the first source inventory after the dialog is wired."""

        for item in self.preview.sources:
            if item.source_id and item.deletable:
                self.source_selected.emit(str(item.source_id))
                return
        for item in self.preview.sources:
            if item.source_id:
                self.source_selected.emit(str(item.source_id))
                return

    def set_artifact_inventory(
        self, inventory: AnalysisSourceArtifactInventoryView
    ) -> None:
        """Render a backend-owned inventory; protected rows remain visible."""

        self._artifact_inventory = inventory
        self._artifact_checks.clear()
        self.artifact_table.setRowCount(0)
        source_name = self._source_name(
            AnalysisSourceDeletionItemView(
                source_id=inventory.analysis_source_id,
                display_name=inventory.source_display_name,
                kind=inventory.source_kind,
                status=inventory.source_status,
                created_at_utc=inventory.source_created_at_utc,
            )
        )
        source_label = (
            f"数据集：{source_name}\n"
            f"状态：{inventory.source_status} · "
            f"文件数：{inventory.source_file_count} · "
            f"完整足迹：{self._format_size(inventory.source_size_bytes)}\n"
            f"核心：{self._format_size(inventory.source_core_size_bytes)} · "
            f"专属产物：{self._format_size(inventory.source_owned_artifact_size_bytes)} · "
            f"预计移至回收站：{self._format_size(inventory.reclaimable_size_bytes)}"
        )
        if inventory.blocked_reasons:
            source_label += "\n保护原因：" + "；".join(
                self._reason_label(value) for value in inventory.blocked_reasons
            )
        self.artifact_status_label.setText(source_label)
        self.artifact_status_label.setToolTip(
            "数据源 ID：" + str(inventory.analysis_source_id)
        )
        for row, item in enumerate(inventory.artifacts):
            self.artifact_table.insertRow(row)
            values = (
                self._artifact_name(item),
                self._kind_label(item.kind),
                str(item.file_count),
                self._format_size(item.size_bytes),
            )
            for column, value in enumerate(values):
                cell = QTableWidgetItem(value)
                cell.setToolTip(
                    value
                    if column != 0
                    else f"原始名称：{item.display_name}\n路径：{item.root_relative_path}"
                )
                if column > 1:
                    cell.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.artifact_table.setItem(row, column, cell)
            checkbox = QCheckBox()
            checkbox.setObjectName("summaryArtifactCheck")
            checkbox.setAccessibleName(item.display_name)
            checkbox.setChecked(False)
            checkbox.setEnabled(bool(item.deletable))
            if item.protected_reason:
                reason = self._reason_label(item.protected_reason)
                checkbox.setToolTip(reason)
                self.artifact_table.item(row, 0).setToolTip(
                    f"保护原因：{reason}\n路径：{item.root_relative_path}"
                )
            elif item.dependencies:
                checkbox.setToolTip("依赖项：" + "；".join(item.dependencies))
            checkbox.stateChanged.connect(self._refresh_actions)
            wrapper = QWidget()
            wrapper_layout = QHBoxLayout(wrapper)
            wrapper_layout.setContentsMargins(0, 0, 0, 0)
            wrapper_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
            wrapper_layout.addWidget(checkbox)
            self.artifact_table.setCellWidget(row, 4, wrapper)
            self._artifact_checks[item.artifact_id] = checkbox
        self.artifact_table.resizeRowsToContents()
        self._refresh_actions()

    def selected_artifact_ids(self) -> tuple[str, ...]:
        return tuple(
            artifact_id
            for artifact_id, checkbox in self._artifact_checks.items()
            if checkbox.isEnabled() and checkbox.isChecked()
        )

    def _set_dependency_text(self) -> None:
        dependencies = list(self.preview.recording_dependencies)
        for item in self.preview.sources:
            dependencies.extend(
                dependency
                for dependency in item.dependencies
                if dependency.blocking and not dependency.cleanup_supported
            )
        blocking = [item for item in dependencies if item.blocking]
        if blocking:
            names = "; ".join(
                dict.fromkeys(
                    f"{item.display_name}（{item.reason or '需要明确处理'}）"
                    for item in blocking
                )
            )
            self.dependency_label.setText("部分数据源删除受到以下依赖阻止：" + names)
            self.dependency_label.setToolTip(
                "技术详情：" + "; ".join(dict.fromkeys(item.dependency_id for item in blocking))
            )
        else:
            self.dependency_label.setText(
                "未发现跨记录依赖。数据源专属依赖需要明确级联。"
            )
            self.dependency_label.setToolTip(
                "当前预览未发现跨记录阻塞项；删除数据源时仍会校验其专属依赖。"
            )

    def selected_source_ids(self) -> tuple[str, ...]:
        return tuple(
            source_id
            for source_id, checkbox in self._source_checks.items()
            if checkbox.isChecked()
        )

    def _selected_items(self) -> tuple[AnalysisSourceDeletionItemView, ...]:
        selected = set(self.selected_source_ids())
        return tuple(item for item in self.preview.sources if item.source_id in selected)

    def _refresh_actions(self, *_args: object) -> None:
        selected = self._selected_items()
        has_selected = bool(selected)
        blocking = any(
            item.blocked_reasons
            or any(dependency.blocking for dependency in item.dependencies)
            for item in selected
        )
        unsupported = any(
            dependency.blocking and not dependency.cleanup_supported
            for item in selected
            for dependency in item.dependencies
        )
        self.delete_sources_button.setEnabled(
            has_selected
            and all(item.deletable for item in selected)
            and (not blocking or (self.cascade_check.isChecked() and not unsupported))
        )
        self.cascade_check.setEnabled(has_selected and blocking and not unsupported)
        self.delete_recording_button.setEnabled(bool(self.preview.can_delete_recording))
        self.delete_artifacts_button.setEnabled(
            bool(self._artifact_inventory)
            and bool(self._artifact_inventory.confirmation_token)
            and bool(self.selected_artifact_ids())
        )
        self.empty_trash_button.setVisible(bool(self.preview.can_empty_trash))
        self.empty_trash_button.setEnabled(
            bool(self.preview.can_empty_trash and self.preview.trash_confirmation_token)
        )

    def _emit_delete_sources(self) -> None:
        source_ids = self.selected_source_ids()
        if not source_ids:
            return
        answer = QMessageBox.warning(
            self,
            "移至可恢复回收站",
            "确定将选中的完整分析数据集（包括其所属的专属产物）移至可恢复回收站吗？\n\n"
            "此操作不会立即释放磁盘空间；需要之后显式清空回收站。\n"
            "原始 Scene 数据集受保护，不能在此处选择。",
            QMessageBox.StandardButton.Cancel | QMessageBox.StandardButton.Yes,
            QMessageBox.StandardButton.Cancel,
        )
        if answer == QMessageBox.StandardButton.Yes:
            self.delete_sources_requested.emit(source_ids, True)

    def _confirm_empty_trash(self) -> None:
        token = self.preview.trash_confirmation_token
        if not self.preview.can_empty_trash or not token:
            return
        answer = QMessageBox.warning(
            self,
            "永久清空回收站",
            "这将永久删除当前项目回收站中的所有数据，无法恢复，并释放对应磁盘空间。\n\n"
            "确定继续吗？",
            QMessageBox.StandardButton.Cancel | QMessageBox.StandardButton.Yes,
            QMessageBox.StandardButton.Cancel,
        )
        if answer == QMessageBox.StandardButton.Yes:
            self.empty_trash_requested.emit(token)

    def _emit_delete_artifacts(self) -> None:
        inventory = self._artifact_inventory
        artifact_ids = self.selected_artifact_ids()
        if inventory is None or not artifact_ids or not inventory.confirmation_token:
            return
        answer = QMessageBox.warning(
            self,
            "删除分析历史",
            "确定删除选中的数据源历史产物吗？\n\n"
            "不可变数据集核心以及受保护/共享的历史产物不会改变。",
            QMessageBox.StandardButton.Cancel | QMessageBox.StandardButton.Yes,
            QMessageBox.StandardButton.Cancel,
        )
        if answer == QMessageBox.StandardButton.Yes:
            self.delete_artifacts_requested.emit(
                inventory.analysis_source_id,
                artifact_ids,
                inventory.confirmation_token,
            )

    def _confirm_delete_recording(self) -> None:
        if not self.preview.confirmation_token or not self.preview.can_delete_recording:
            self.set_error(
                "当前记录删除被阻止，请解决列出的依赖后重新打开此弹窗。"
            )
            return
        answer = QMessageBox.warning(
            self,
            "删除记录",
            f"确定删除“{self.display_name}”的完整记录数据包吗？\n\n"
            "应用内无法撤销此操作，但数据包会先移入可恢复回收站。",
            QMessageBox.StandardButton.Cancel | QMessageBox.StandardButton.Yes,
            QMessageBox.StandardButton.Cancel,
        )
        if answer == QMessageBox.StandardButton.Yes:
            self.delete_recording_requested.emit(self.preview.confirmation_token)

    def set_busy(self, busy: bool, message: str = "") -> None:
        self.status_label.setText(
            self._status_text(message or ("Working…" if busy else ""))
        )
        for button in (
            self.delete_artifacts_button,
            self.delete_sources_button,
            self.delete_recording_button,
            self.empty_trash_button,
            self.cancel_button,
        ):
            button.setEnabled(not busy)
        if not busy:
            self._refresh_actions()

    def set_error(self, message: str) -> None:
        self.status_label.setText(self._status_text(message))
        self.status_label.setStyleSheet(f"color: {STATUS_ERROR};")
        self.set_busy(False)

    def set_success(self, message: str) -> None:
        self.status_label.setText(self._status_text(message))
        self.status_label.setStyleSheet(f"color: {STATUS_OK};")

    @staticmethod
    def _format_size(size_bytes: int) -> str:
        value = max(0, int(size_bytes or 0))
        units = ("B", "KB", "MB", "GB", "TB")
        index = 0
        amount = float(value)
        while amount >= 1024 and index < len(units) - 1:
            amount /= 1024
            index += 1
        return f"{int(amount)} {units[index]}" if index == 0 else f"{amount:.1f} {units[index]}"


class RecordingDeleteConfirmationDialog(QDialog):
    """Second-step confirmation used by the Summary recording context menu."""

    confirmed = Signal(str)

    def __init__(
        self,
        preview: RecordingDeletionPreviewView,
        display_name: str,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.preview = preview
        self.display_name = display_name
        self.setObjectName("recordingDeleteConfirmationDialog")
        self.setWindowTitle(f"删除记录 · {display_name}")
        self.setModal(True)
        self.setMinimumSize(560, 320)
        self.resize(620, 380)
        self.setStyleSheet(_dialog_style())
        self._build_ui()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(24, 24, 24, 24)
        outer.setSpacing(0)
        surface = QFrame()
        surface.setObjectName("recordingDeleteConfirmationSurface")
        install_analysis_light_card_shadow(surface)
        root = QVBoxLayout(surface)
        root.setContentsMargins(20, 18, 20, 18)
        root.setSpacing(12)

        title = QLabel(f"删除记录 · {self.display_name}")
        title.setObjectName("summaryDialogTitle")
        title.setWordWrap(True)
        root.addWidget(title)
        description = QLabel(
            "这将删除完整的记录数据包，包括原始 Scene 数据源、所有派生数据源及项目选择引用。"
            "数据包会先移入可恢复回收站。"
        )
        description.setObjectName("summaryDialogBody")
        description.setWordWrap(True)
        root.addWidget(description)
        if self.preview.blocked_reasons:
            blockers = QLabel(
                "无法删除："
                + "；".join(
                    RecordingManagementDialog._reason_label(value)
                    for value in self.preview.blocked_reasons
                )
            )
            blockers.setObjectName("summaryDialogDependency")
            blockers.setWordWrap(True)
            blockers.setToolTip(
                "技术详情：" + "; ".join(self.preview.blocked_reasons)
            )
            root.addWidget(blockers)
        self.status_label = QLabel()
        self.status_label.setObjectName("summaryDialogBody")
        self.status_label.setWordWrap(True)
        root.addWidget(self.status_label)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        actions.addStretch(1)
        cancel = QPushButton("取消")
        cancel.setObjectName("summaryCancelButton")
        cancel.clicked.connect(self.reject)
        self.confirm_button = QPushButton("删除记录")
        self.confirm_button.setObjectName("summaryDangerButton")
        cancel.setMinimumHeight(42)
        self.confirm_button.setMinimumHeight(42)
        cancel.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.confirm_button.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        self.confirm_button.setEnabled(
            bool(self.preview.can_delete_recording and self.preview.confirmation_token)
        )
        self.confirm_button.clicked.connect(self._confirm)
        actions.addWidget(cancel)
        actions.addWidget(self.confirm_button)
        root.addLayout(actions)
        outer.addWidget(surface)

    def _confirm(self) -> None:
        token = self.preview.confirmation_token
        if not self.preview.can_delete_recording or not token:
            self.status_label.setStyleSheet(f"color: {STATUS_ERROR};")
            self.status_label.setText(
                "当前后端预览阻止删除该记录。"
            )
            return
        self.confirmed.emit(token)
        self.accept()


class ImportRecordingCandidateDialog(QDialog):
    """Show discovery candidates and require one explicit import choice."""

    candidate_confirmed = Signal(object)

    def __init__(
        self,
        discovery: ImportRecordingDiscoveryView,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.discovery = discovery
        self.setObjectName("importRecordingCandidateDialog")
        self.setWindowTitle("导入新记录")
        self.setModal(True)
        self.setMinimumSize(720, 430)
        self.resize(860, 540)
        self.setStyleSheet(_dialog_style())
        self._build_ui()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(24, 24, 24, 24)
        surface = QFrame()
        surface.setObjectName("importRecordingSurface")
        install_analysis_light_card_shadow(surface)
        layout = QVBoxLayout(surface)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(12)
        title = QLabel("导入新记录")
        title.setObjectName("summaryDialogTitle")
        layout.addWidget(title)
        subtitle = QLabel(
            f"请从 {self.discovery.selection_root} 下方的候选项中选择一个可导入的记录。"
        )
        subtitle.setObjectName("summaryDialogSubtitle")
        subtitle.setWordWrap(True)
        layout.addWidget(subtitle)
        self.table = QTableWidget(0, 3)
        self.table.setObjectName("summaryImportCandidates")
        self.table.setHorizontalHeaderLabels(["记录", "适配器", "路径"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setWordWrap(False)
        self.table.setMinimumHeight(180)
        header = self.table.horizontalHeader()
        header.setObjectName("summaryImportCandidatesHeader")
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self._candidates = tuple(
            candidate for candidate in self.discovery.candidates if candidate.import_eligible
        )
        for row, candidate in enumerate(self._candidates):
            self.table.insertRow(row)
            values = (candidate.display_name, candidate.adapter_id, str(candidate.source_dir))
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setToolTip(value)
                self.table.setItem(row, column, item)
        if self._candidates:
            self.table.selectRow(0)
        layout.addWidget(self.table, 1)
        self.status_label = QLabel()
        self.status_label.setObjectName("summaryDialogBody")
        self.status_label.setWordWrap(True)
        if self.discovery.warnings:
            self.status_label.setText(
                "警告：" + "；".join(self.discovery.warnings)
            )
        elif not self._candidates:
            self.status_label.setText(
                "未找到可导入的记录文件夹。请选择一个包含原始设备文件的上级文件夹。"
            )
        layout.addWidget(self.status_label)
        actions = QHBoxLayout()
        actions.addStretch(1)
        cancel = QPushButton("取消")
        cancel.setObjectName("summaryCancelButton")
        cancel.clicked.connect(self.reject)
        self.confirm = QPushButton("导入所选记录")
        self.confirm.setObjectName("summarySecondaryButton")
        self.confirm.clicked.connect(self._confirm)
        self.confirm.setEnabled(bool(self._candidates))
        cancel.setMinimumHeight(42)
        self.confirm.setMinimumHeight(42)
        cancel.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.confirm.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        actions.addWidget(cancel)
        actions.addWidget(self.confirm)
        layout.addLayout(actions)
        outer.addWidget(surface)

    def _confirm(self) -> None:
        row = self.table.currentRow()
        if not (0 <= row < len(self._candidates)):
            return
        self.candidate_confirmed.emit(self._candidates[row])
        self.accept()
