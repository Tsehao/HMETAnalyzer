from __future__ import annotations

import random
from typing import (
    Any,
    Sequence,
)
from PySide6.QtCore import (
    Qt,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QPainter,
    QPen,
)
from PySide6.QtWidgets import (
    QColorDialog,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QStackedLayout,
    QVBoxLayout,
    QWidget,
)

from hmet_analyzer.application.dto.aoi import AoiSemanticSaveRequest
from hmet_analyzer.app.analysis_source_display import analysis_source_display_name
from hmet_analyzer.app.widgets.recording_multi_select_dropdown import (
    RecordingMultiSelectDropdown,
)


class AoiSemanticComboBox(QComboBox):
    """QComboBox aligned with Golden Page popover styling and chevron arrow."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedHeight(34)
        self.setMaxVisibleItems(10)
        view = self.view()
        if view is not None:
            view.setObjectName("aoiSemanticPopupView")
            view.setProperty("analysisLightTheme", True)

    def showPopup(self) -> None:  # noqa: N802 - Qt override
        popup = self.view().window()
        if popup is not None:
            popup.setObjectName("aoiSemanticPopup")
            popup.setProperty("analysisLightTheme", True)
        super().showPopup()
        popup = self.view().window()
        if popup is not None:
            popup.setObjectName("aoiSemanticPopup")
            popup.setProperty("analysisLightTheme", True)

    def paintEvent(self, event: Any) -> None:  # noqa: N802 - Qt override
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor("#77756D"), 1.5))
        center_x = self.width() - 14
        center_y = self.height() / 2.0
        painter.drawLine(int(center_x - 4), int(center_y - 2), int(center_x), int(center_y + 2))
        painter.drawLine(int(center_x), int(center_y + 2), int(center_x + 4), int(center_y - 2))


_DEFAULT_PALETTE = [
    "#3B82F6",
    "#10B981",
    "#F59E0B",
    "#EF4444",
    "#8B5CF6",
    "#EC4899",
    "#06B6D4",
    "#84CC16",
]

# Standard BDD100k categories supported by BDD YOLO26s (including raw labels and common aliases)
BDD100K_CLASSES = (
    "person",
    "pedestrian",
    "rider",
    "car",
    "truck",
    "bus",
    "train",
    "motor",
    "motorcycle",
    "bike",
    "bicycle",
    "traffic light",
    "traffic sign",
)

# Reference semantics mapping: label -> (Default AOI Name, Target Model Classes)
PRESET_CATEGORIES: dict[str, tuple[str, tuple[str, ...]]] = {
    "车辆 (Vehicle)": ("车辆", ("car", "truck", "bus", "motor")),
    "行人 (Pedestrian)": ("行人", ("person", "pedestrian", "rider")),
    "骑行者 (Rider)": ("骑行者", ("rider",)),
    "交通信号灯 (Traffic Light)": ("交通信号灯", ("traffic light",)),
    "交通标志 (Traffic Sign)": ("交通标志", ("traffic sign",)),
    "两轮车 (Two-wheelers)": ("两轮车", ("bike", "bicycle", "motor", "motorcycle", "rider")),
    "卡车 (Truck)": ("卡车", ("truck",)),
    "公交车 (Bus)": ("公交车", ("bus",)),
    "火车 (Train)": ("火车", ("train",)),
    "自定义 (Custom)": ("", ()),
}


class SemanticAoiEditor(QDialog):
    """Modal dialog editor for creating and updating Pretrained YOLO semantic AOIs.

    Provides category preset mappings, scope assignment, and validation against
    supported detector classes without invoking SAM segmentation or training.
    """

    save_requested = Signal(object)
    cancel_requested = Signal()
    model_selection_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("aoiSemanticEditor")
        self.setProperty("analysisLightTheme", True)
        self.setWindowTitle("新建 YOLO 语义 AOI")
        self.setModal(True)
        self.resize(440, 360)
        self.setMinimumWidth(400)
        self.setStyleSheet("QDialog#aoiSemanticEditor { background-color: #F5F0E5; }")

        self._project_id: str | None = None
        self._current_recording_id: str | None = None
        self._recordings: tuple[Any, ...] = ()
        self._analysis_source_id: str = "original_scene"
        self._analysis_source_kind: str = "original_scene"
        self._editing_aoi_id: str | None = None
        self._supported_classes: set[str] = set(BDD100K_CLASSES)
        self._available_models: list[tuple[str, str]] = [
            ("BDD100K YOLO26s (bdd100k_yolo26s_det)", "bdd100k_yolo26s_det"),
        ]

        self._build_ui()

    def _create_field_label(self, text: str) -> QLabel:
        lbl = QLabel(text, self)
        lbl.setObjectName("aoiSemanticFieldLabel")
        return lbl

    def _build_ui(self) -> None:
        dialog_layout = QVBoxLayout(self)
        dialog_layout.setContentsMargins(14, 14, 14, 14)
        dialog_layout.setSpacing(10)

        # Transparent container surface preserving compatibility with existing tests
        self.surface = QWidget(self)
        self.surface.setObjectName("aoiSemanticSurface")
        self.surface.setStyleSheet("QWidget#aoiSemanticSurface { background: transparent; border: none; }")
        dialog_layout.addWidget(self.surface)

        surface_layout = QVBoxLayout(self.surface)
        surface_layout.setContentsMargins(0, 0, 0, 0)
        surface_layout.setSpacing(10)

        # Title label & close button kept for backwards compatibility but styled unobtrusively
        self.title_label = QLabel("新建语义 AOI (YOLO)", self)
        self.title_label.setObjectName("aoiSemanticEditorTitle")
        self.title_label.hide()

        self.close_btn = QPushButton("✕", self)
        self.close_btn.setObjectName("aoiSemanticEditorCloseBtn")
        self.close_btn.setFixedSize(1, 1)
        self.close_btn.setStyleSheet("border: none; background: transparent; color: transparent;")
        self.close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.close_btn.clicked.connect(self._on_cancel_clicked)

        # Error banner
        self.error_label = QLabel("", self.surface)
        self.error_label.setObjectName("aoiSemanticErrorLabel")
        self.error_label.setWordWrap(True)
        self.error_label.hide()
        surface_layout.addWidget(self.error_label)

        # Direct Form layout matching AoiSaveDialog
        form = QFormLayout()
        form.setContentsMargins(0, 0, 0, 0)
        form.setHorizontalSpacing(14)
        form.setVerticalSpacing(8)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        # 1. Model Selector (Top)
        model_row = QWidget(self.surface)
        model_row.setObjectName("aoiSemanticModelRow")
        model_layout = QHBoxLayout(model_row)
        model_layout.setContentsMargins(0, 0, 0, 0)
        model_layout.setSpacing(8)
        self.model_combo = AoiSemanticComboBox(model_row)
        self.model_combo.setObjectName("aoiSemanticModelCombo")
        self.model_combo.setFixedHeight(34)
        for label, val in self._available_models:
            self.model_combo.addItem(label, val)
        model_layout.addWidget(self.model_combo, 1)

        self.model_btn = QPushButton("管理模型", model_row)
        self.model_btn.setObjectName("aoiSemanticModelBtn")
        self.model_btn.setFixedHeight(34)
        self.model_btn.clicked.connect(self.model_selection_requested.emit)
        model_layout.addWidget(self.model_btn)
        form.addRow(self._create_field_label("预训练模型"), model_row)

        # 2. Reference Semantics (Placed near top for direct guidance)
        self.preset_combo = AoiSemanticComboBox(self.surface)
        self.preset_combo.setObjectName("aoiSemanticPresetCombo")
        self.preset_combo.setFixedHeight(34)
        for preset_name in PRESET_CATEGORIES:
            self.preset_combo.addItem(preset_name)
        self.preset_combo.currentIndexChanged.connect(self._on_preset_changed)
        form.addRow(self._create_field_label("参考语义"), self.preset_combo)

        # 3. Name (Auto-populated or freely customizable)
        self.name_edit = QLineEdit(self.surface)
        self.name_edit.setObjectName("aoiSemanticNameEdit")
        self.name_edit.setFixedHeight(34)
        self.name_edit.setPlaceholderText("例如：自车道机动车")
        form.addRow(self._create_field_label("名称 *"), self.name_edit)

        # 4. Target raw classes
        self.classes_edit = QLineEdit(self.surface)
        self.classes_edit.setObjectName("aoiSemanticClassesEdit")
        self.classes_edit.setFixedHeight(34)
        self.classes_edit.setPlaceholderText("例如：car, bus, truck, motor")
        form.addRow(self._create_field_label("模型原始类 *"), self.classes_edit)

        # 5. Color (28x28 compact swatch matching AoiSaveDialog)
        color_row = QWidget(self.surface)
        color_row.setObjectName("aoiSemanticColorRow")
        color_layout = QHBoxLayout(color_row)
        color_layout.setContentsMargins(0, 0, 0, 0)
        color_layout.setSpacing(8)
        self.color_preview = QPushButton(color_row)
        self.color_preview.setObjectName("aoiSemanticColorPreview")
        self.color_preview.setFixedSize(28, 28)
        self.color_preview.setCursor(Qt.CursorShape.PointingHandCursor)
        self.color_preview.setToolTip("点击选择颜色")
        self.color_preview.clicked.connect(self._pick_color)
        self.color_edit = QLineEdit("#3B82F6", color_row)
        self.color_edit.setObjectName("aoiSemanticColorEdit")
        self.color_edit.setFixedHeight(34)
        self.color_edit.textChanged.connect(self._update_color_preview)
        color_layout.addWidget(self.color_preview)
        color_layout.addWidget(self.color_edit, 1)
        form.addRow(self._create_field_label("颜色 *"), color_row)

        # 6. Scope — mirrors the Save AOI dialog: apply to every recording,
        # or pick individual recordings in the multi-select below.
        self.scope_combo = AoiSemanticComboBox(self.surface)
        self.scope_combo.setObjectName("aoiSemanticScopeCombo")
        self.scope_combo.setFixedHeight(34)
        self.scope_combo.addItem("应用全部 recording", "ALL")
        self.scope_combo.addItem("选择单独 recording", "EXPLICIT")
        self.scope_combo.currentIndexChanged.connect(self._scope_changed)
        form.addRow(self._create_field_label("应用范围"), self.scope_combo)

        # Recording selection element (single or multi select).
        self.all_recordings_label = QLabel("全部 recording", self.surface)
        self.all_recordings_label.setObjectName("aoiSemanticAllRecordingsLabel")
        self.all_recordings_label.setFixedHeight(34)
        self.recording_dropdown = RecordingMultiSelectDropdown(
            self._recordings, set(), self.surface
        )
        self.recording_dropdown.setObjectName("aoiSemanticRecordingDropdown")
        self.recording_box = QWidget(self.surface)
        self.recording_box.setObjectName("aoiSemanticRecordingBox")
        self.recording_box.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.recording_box.setFixedHeight(34)
        self.recording_box_layout = QStackedLayout(self.recording_box)
        self.recording_box_layout.setContentsMargins(0, 0, 0, 0)
        self.recording_box_layout.addWidget(self.all_recordings_label)
        self.recording_box_layout.addWidget(self.recording_dropdown)
        form.addRow(self._create_field_label("选择 recording"), self.recording_box)
        self._scope_changed(0)

        # Data source is kept as hidden attribute for context and tests, not shown in UI
        self.source_label = QLabel("原厂视频 + 原厂 Event", self)
        self.source_label.setObjectName("aoiSemanticEditorMeta")
        self.source_label.hide()

        # 7. Confidence
        self.confidence_spin = QDoubleSpinBox(self.surface)
        self.confidence_spin.setObjectName("aoiSemanticConfidenceSpin")
        self.confidence_spin.setFixedHeight(34)
        self.confidence_spin.setRange(0.05, 0.95)
        self.confidence_spin.setSingleStep(0.05)
        self.confidence_spin.setValue(0.25)
        form.addRow(self._create_field_label("置信度阈值"), self.confidence_spin)

        surface_layout.addLayout(form)

        # Action Buttons (Cancel and Save matching AoiSaveDialog proportions)
        btn_layout = QHBoxLayout()
        btn_layout.setContentsMargins(0, 8, 0, 0)
        btn_layout.setSpacing(10)
        btn_layout.addStretch(1)

        self.cancel_btn = QPushButton("取消", self.surface)
        self.cancel_btn.setObjectName("aoiSemanticEditorCancelBtn")
        self.cancel_btn.setFixedHeight(34)
        self.cancel_btn.setMinimumWidth(80)
        self.cancel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.cancel_btn.clicked.connect(self._on_cancel_clicked)
        btn_layout.addWidget(self.cancel_btn)

        self.save_btn = QPushButton("保存 AOI", self.surface)
        self.save_btn.setObjectName("aoiSemanticEditorSaveBtn")
        self.save_btn.setFixedHeight(34)
        self.save_btn.setMinimumWidth(90)
        self.save_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.save_btn.clicked.connect(self._on_save_clicked)
        btn_layout.addWidget(self.save_btn)

        surface_layout.addLayout(btn_layout)
        self._update_color_preview(self.color_edit.text())

    def set_context(self, context: dict[str, Any] | None) -> None:
        """Set active project, recording and analysis source context."""
        ctx = context or {}
        self._project_id = ctx.get("project_id")
        self._current_recording_id = ctx.get("current_recording_id")
        self._analysis_source_id = str(ctx.get("analysis_source_id") or "original_scene")
        self._analysis_source_kind = str(ctx.get("analysis_source_kind") or "original_scene")

        display_name = ctx.get("analysis_source_display")
        if not display_name:
            display_name = analysis_source_display_name(
                source_id=self._analysis_source_id,
                source_kind=self._analysis_source_kind,
                original_label="原厂视频 + 原厂 Event",
            )
        self.source_label.setText(display_name)
        self.source_label.setToolTip(f"数据源 ID: {self._analysis_source_id}")

    def set_recordings(
        self,
        recordings: Sequence[Any],
        current_recording_id: str | None = None,
    ) -> None:
        """Feed the recording multi-select and seed the current recording."""
        self._recordings = tuple(recordings)
        if current_recording_id:
            self._current_recording_id = current_recording_id
        initial = {self._current_recording_id} if self._current_recording_id else set()
        self.recording_dropdown.set_recordings(self._recordings, initial)
        self._scope_changed(self.scope_combo.currentIndex())

    def _scope_changed(self, index: int) -> None:
        is_explicit = str(self.scope_combo.itemData(index)) == "EXPLICIT"
        self.recording_box_layout.setCurrentIndex(1 if is_explicit else 0)
        self.all_recordings_label.setVisible(not is_explicit)
        self.recording_dropdown.setVisible(is_explicit)

    def begin_create(self) -> None:
        """Initialize form for creating a new semantic AOI."""
        self._editing_aoi_id = None
        self.setWindowTitle("新建 YOLO 语义 AOI")
        self.title_label.setText("新建语义 AOI (YOLO)")
        self.name_edit.clear()
        hex_color = random.choice(_DEFAULT_PALETTE)
        self.color_edit.setText(hex_color)
        self.scope_combo.setCurrentIndex(0)
        self.preset_combo.setCurrentIndex(0)
        self._on_preset_changed(0)
        self.confidence_spin.setValue(0.25)
        self.error_label.setText("")
        self.error_label.hide()
        self.set_busy(False)

    def begin_edit(self, definition: Any) -> None:
        """Populate form with existing AOI definition for editing."""
        self._editing_aoi_id = str(getattr(definition, "aoi_id", "")).strip() or None
        self.setWindowTitle("编辑 YOLO 语义 AOI")
        self.title_label.setText("编辑语义 AOI (YOLO)")
        self.name_edit.setText(str(getattr(definition, "name", "")))
        color = str(getattr(definition, "color_hex", "#3B82F6"))
        self.color_edit.setText(color)

        variants = tuple(getattr(definition, "variants", ()) or ())
        target_variant = next((v for v in variants if getattr(v, "semantic_binding", None) is not None), None)
        if target_variant is not None:
            scope_mode = str(getattr(target_variant, "scope_mode", "ALL") or "ALL").upper()
            self.scope_combo.setCurrentIndex(0 if scope_mode == "ALL" else 1)
            binding = getattr(target_variant, "semantic_binding", None)
            if binding is not None:
                classes = (
                    tuple(getattr(binding, "raw_class_names", ()) or ())
                    or tuple(getattr(binding, "target_classes", ()) or ())
                )
                self.classes_edit.setText(", ".join(classes))
                model_id = str(getattr(binding, "model_asset_id", "bdd100k_yolo26s_det"))
                idx = self.model_combo.findData(model_id)
                if idx >= 0:
                    self.model_combo.setCurrentIndex(idx)
                conf = float(getattr(binding, "minimum_confidence", 0.25) or 0.25)
                self.confidence_spin.setValue(conf)
            self.recording_dropdown.set_recordings(
                self._recordings,
                tuple(getattr(target_variant, "recording_ids", ()) or ()),
            )
        else:
            self.scope_combo.setCurrentIndex(0)
            self.preset_combo.setCurrentIndex(0)
            self._on_preset_changed(0)

        self.error_label.setText("")
        self.error_label.hide()
        self.set_busy(False)

    def build_payload(self) -> AoiSemanticSaveRequest:
        """Construct validated save request DTO."""
        classes = tuple(
            c.strip().lower()
            for c in self.classes_edit.text().split(",")
            if c.strip()
        )
        scope_mode = str(self.scope_combo.currentData())
        recording_ids = (
            tuple(self.recording_dropdown.selected_ids())
            if scope_mode == "EXPLICIT"
            else ()
        )
        return AoiSemanticSaveRequest(
            project_id=self._project_id or "",
            aoi_id=self._editing_aoi_id,
            name=self.name_edit.text().strip(),
            target_classes=classes,
            color_hex=self.color_edit.text().strip() or "#3B82F6",
            model_asset_id=str(self.model_combo.currentData() or "bdd100k_yolo26s_det"),
            minimum_confidence=float(self.confidence_spin.value()),
            scope_mode=scope_mode,
            recording_ids=recording_ids,
            analysis_source_id=self._analysis_source_id or "original_scene",
            analysis_source_kind=self._analysis_source_kind or "original_scene",
        )

    def payload(self) -> AoiSemanticSaveRequest:
        """Alias for build_payload for interface compatibility."""
        return self.build_payload()

    def validate_fields(self) -> tuple[bool, str]:
        """Check field constraints: non-empty name, non-empty classes, supported classes."""
        name = self.name_edit.text().strip()
        if not name:
            return False, "AOI 名称不能为空"
        classes = [
            c.strip().lower()
            for c in self.classes_edit.text().split(",")
            if c.strip()
        ]
        if not classes:
            return False, "模型原始类列表不能为空"
        unsupported = [c for c in classes if c not in self._supported_classes]
        if unsupported:
            return False, f"当前模型不支持类别：{', '.join(unsupported)}"
        if (
            str(self.scope_combo.currentData()) == "EXPLICIT"
            and not self.recording_dropdown.selected_ids()
        ):
            return False, "请至少选择一个 recording"
        return True, ""

    def set_busy(self, busy: bool) -> None:
        """Toggle form interaction during background save operations."""
        self.save_btn.setEnabled(not busy)
        self.cancel_btn.setEnabled(not busy)
        if hasattr(self, "close_btn"):
            self.close_btn.setEnabled(not busy)
        self.name_edit.setEnabled(not busy)
        self.color_edit.setEnabled(not busy)
        self.scope_combo.setEnabled(not busy)
        self.preset_combo.setEnabled(not busy)
        self.classes_edit.setEnabled(not busy)
        self.model_combo.setEnabled(not busy)

    def _on_preset_changed(self, index: int) -> None:
        key = self.preset_combo.currentText()
        if key not in PRESET_CATEGORIES:
            return
        default_name, classes = PRESET_CATEGORIES[key]
        if key == "自定义 (Custom)":
            self.name_edit.clear()
            self.name_edit.setPlaceholderText("请输入自定义 AOI 名称，例如：主干道私家车")
            self.classes_edit.clear()
            self.classes_edit.setPlaceholderText("请输入目标模型类别，例如：car, truck")
            self.name_edit.setFocus()
        else:
            self.name_edit.setText(default_name)
            self.name_edit.setPlaceholderText("例如：自车道机动车")
            self.classes_edit.setText(", ".join(classes))
            self.classes_edit.setPlaceholderText("例如：car, bus, truck, motor")

    def _pick_color(self) -> None:
        curr = QColor(self.color_edit.text().strip() or "#3B82F6")
        color = QColorDialog.getColor(curr, self, "选择 AOI 颜色", QColorDialog.ColorDialogOption.DontUseNativeDialog)
        if color.isValid():
            self.color_edit.setText(color.name().upper())

    def _update_color_preview(self, hex_val: str | None = None) -> None:
        if hex_val is None:
            hex_val = self.color_edit.text()
        c = QColor(str(hex_val).strip())
        if c.isValid():
            self.color_preview.setStyleSheet(
                f"QPushButton#aoiSemanticColorPreview {{ background-color: {c.name()}; border: 1px solid #DED8CB; border-radius: 6px; }}"
            )
        else:
            self.color_preview.setStyleSheet(
                "QPushButton#aoiSemanticColorPreview { background-color: transparent; border: 1px dashed #DED8CB; border-radius: 6px; }"
            )

    def _on_save_clicked(self) -> None:
        valid, msg = self.validate_fields()
        if not valid:
            self.error_label.setText(msg)
            self.error_label.show()
            return
        self.error_label.setText("")
        self.error_label.hide()
        payload = self.build_payload()
        self.save_requested.emit(payload)
        self.accept()

    def reject(self) -> None:
        if getattr(self, "_rejecting", False):
            super().reject()
            return
        self._rejecting = True
        try:
            super().reject()
            self.cancel_requested.emit()
        finally:
            self._rejecting = False

    def _on_cancel_clicked(self) -> None:
        self.reject()

    def closeEvent(self, event) -> None:  # noqa: N802
        super().closeEvent(event)


# Aliases for compatibility
SemanticAoiDialog = SemanticAoiEditor
AoiSemanticDialog = SemanticAoiEditor
