"""Add Photo AOI dialog: compact definition form expanding into a photo editor.

The dialog owns the full two-step interaction from the implementation plan
(TMP/tasks/2026-10-21-photo-aoi-plan):

* a small definition form (name, color, recording scope, reference photo
  multi-select) sized ~480-560 DIP wide;
* the same dialog instance expanding with one linear 240-300 ms geometry
  animation into an editor whose content is ~75% of the main window, with a
  4:1 left image area / right reference thumbnail rail.

Phase 1 delivers the UI shell only.  The SAM2 segmentation backend is not
wired yet, so the editor shows an explicit unfinished notice and keeps the
confirm/save actions disabled instead of pretending they can succeed.  The
dialog never fabricates video provenance for the photos: the canvas is a
pure image component, not the frame canvas fed by ``DecodedVideoFrame``.
"""

from __future__ import annotations

import hashlib
import os
import uuid
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Sequence

from PySide6.QtCore import (
    QAbstractAnimation,
    QEasingCurve,
    QPointF,
    QPropertyAnimation,
    QRect,
    QSize,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import QColor, QImage, QImageReader, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QColorDialog,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedLayout,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from hmet_analyzer.app.pages.analysis.aoi_save_dialog import (
    _get_next_random_color,
)
from hmet_analyzer.app.widgets.aoi_frame_canvas import _get_bold_crosshair_cursor
from hmet_analyzer.app.themes.analysis_light_theme import (
    ANALYSIS_LIGHT_ACCENT,
    ANALYSIS_LIGHT_BORDER,
    ANALYSIS_LIGHT_CARD,
    ANALYSIS_LIGHT_MUTED,
    ANALYSIS_LIGHT_SECONDARY,
    ANALYSIS_LIGHT_TEXT,
    is_analysis_light_widget,
)
from hmet_analyzer.app.themes.tokens import Radius
from hmet_analyzer.app.widgets.recording_multi_select_dropdown import (
    RecordingMultiSelectDropdown,
)
from hmet_analyzer.app.widgets.rounded_shadow_effect import RoundedShadowEffect

# First release accepts locally decodable PNG/JPEG only.  Other formats are
# opened only after real decode capability is verified (plan section 4.1).
_PHOTO_NAME_FILTER = "参考图片 (*.png *.jpg *.jpeg *.PNG *.JPG *.JPEG);;所有文件 (*)"
_SUPPORTED_SUFFIXES = {".png", ".jpg", ".jpeg"}

# Interpretable Phase-1 decode guards.  The full background decode/EXIF
# normalization pipeline with recorded limits belongs to the Phase-2 service;
# these only keep the UI from freezing on pathological files.
_MAX_IMAGE_SIDE_PX = 12_000
_MAX_IMAGE_PIXELS = 48_000_000

# Transparent margin around the opaque rounded card, reserved for the shadow.
_SHADOW_GUTTER = 28
# One linear 240-300 ms transition per the frozen interaction requirement.
_EXPAND_ANIMATION_MS = 260
_EDITOR_CONTENT_FRACTION = 0.75
_DEFINE_FORM_WIDTH = 520


class PhotoReferenceStatus(StrEnum):
    """Per-photo editing status shared by the rail rows and the canvas."""

    UNEDITED = "UNEDITED"
    DIRTY = "DIRTY"
    SEGMENTING = "SEGMENTING"
    CANDIDATE = "CANDIDATE"
    VALIDATING = "VALIDATING"
    CONFIRMED = "CONFIRMED"
    FAILED = "FAILED"

    @property
    def display_text(self) -> str:
        return {
            PhotoReferenceStatus.UNEDITED: "未编辑",
            PhotoReferenceStatus.DIRTY: "有修改",
            PhotoReferenceStatus.SEGMENTING: "处理中",
            PhotoReferenceStatus.CANDIDATE: "待确认",
            PhotoReferenceStatus.VALIDATING: "校验中",
            PhotoReferenceStatus.CONFIRMED: "已确认",
            PhotoReferenceStatus.FAILED: "失败",
        }[self]


_STATUS_TEXT_COLOR = {
    PhotoReferenceStatus.UNEDITED: ANALYSIS_LIGHT_MUTED,
    PhotoReferenceStatus.DIRTY: "#B45309",
    PhotoReferenceStatus.SEGMENTING: "#1D4ED8",
    PhotoReferenceStatus.CANDIDATE: "#B45309",
    PhotoReferenceStatus.VALIDATING: "#1D4ED8",
    PhotoReferenceStatus.CONFIRMED: "#047857",
    PhotoReferenceStatus.FAILED: "#B91C1C",
}


@dataclass
class PhotoDraftItem:
    """One selected reference photo inside the dialog's own draft state."""

    reference_draft_id: str
    file_name: str
    file_path: str
    source_sha256: str
    image: QImage | None
    width_px: int
    height_px: int
    status: PhotoReferenceStatus = PhotoReferenceStatus.UNEDITED
    error: str | None = None
    points: list[tuple[float, float]] = field(default_factory=list)
    point_labels: list[int] = field(default_factory=list)
    confirmed_mask_rle: str | None = None
    confirmed_points: tuple[tuple[float, float, int], ...] = ()
    # Phase-2 controller mode: the unconfirmed candidate mask, kept so the
    # overlay survives switching between photos without re-running SAM.
    candidate_mask_rle: str | None = None
    candidate_mask_width: int = 0
    candidate_mask_height: int = 0


def _file_sha256(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _decode_photo(path: str) -> QImage:
    """Decode one photo with EXIF orientation applied (read-only on disk)."""
    reader = QImageReader(path)
    reader.setAutoTransform(True)
    image = reader.read()
    if image.isNull():
        raise ValueError(reader.errorString() or "无法解码图片")
    return image


class AoiPhotoCanvas(QWidget):
    """Aspect-preserving pure-image canvas for photo point prompts.

    This is deliberately not :class:`AoiFrameCanvas`: that component is fed by
    ``DecodedVideoFrame`` DTOs whose frame identity/generation are video
    provenance.  Photos have none, so a static image component keeps the
    coordinate mapping honest while reusing the same interaction rules
    (letterbox mapping, clamped pixel emission, prompt enable state).
    """

    point_clicked = Signal(float, float)  # Kept for the Phase-1 UI contract.
    point_prompted = Signal(float, float, int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("aoiPhotoCanvas")
        self.setMinimumSize(320, 220)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMouseTracking(True)
        self._image: QImage | None = None
        self._pixmap: QPixmap | None = None
        self._image_rect: QRect | None = None
        self._points: tuple[tuple[float, float], ...] = ()
        self._point_labels: tuple[int, ...] = ()
        self._prompt_enabled = False
        self._mask_overlay: QImage | None = None
        self._placeholder_text = "未选择参考图片"

    @property
    def image_rect(self) -> QRect | None:
        return self._image_rect

    @property
    def prompt_enabled(self) -> bool:
        return self._prompt_enabled

    def set_image(self, image: QImage | None) -> None:
        self._image = image
        self._pixmap = QPixmap.fromImage(image) if image is not None else None
        self._mask_overlay = None
        self._image_rect = None
        self.updateGeometry()
        self.update()

    def set_placeholder_text(self, text: str) -> None:
        self._placeholder_text = str(text)
        self.update()

    def set_points(
        self, points: Sequence[tuple[float, float]], labels: Sequence[int] | None = None
    ) -> None:
        self._points = tuple((float(x), float(y)) for x, y in points)
        self._point_labels = tuple(
            int(labels[index]) if labels is not None and index < len(labels) else 1
            for index in range(len(self._points))
        )
        self.update()

    def set_mask_overlay(self, overlay: QImage | None) -> None:
        """Install an RGBA overlay sized to the image (Phase 2 candidate mask)."""
        self._mask_overlay = overlay
        self.update()

    def set_prompt_enabled(self, enabled: bool) -> None:
        self._prompt_enabled = bool(enabled)
        if self._prompt_enabled:
            self.setCursor(_get_bold_crosshair_cursor())
        else:
            self.unsetCursor()

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() not in (Qt.MouseButton.LeftButton, Qt.MouseButton.RightButton) or not self._prompt_enabled:
            super().mousePressEvent(event)
            return
        rect = self._image_rect
        if rect is None or self._image is None or rect.width() <= 0 or rect.height() <= 0:
            return
        if not rect.contains(event.position().toPoint()):
            return
        x = (event.position().x() - rect.x()) * self._image.width() / rect.width()
        y = (event.position().y() - rect.y()) * self._image.height() / rect.height()
        mapped_x = max(0.0, min(self._image.width() - 1.0, x))
        mapped_y = max(0.0, min(self._image.height() - 1.0, y))
        label = 1 if event.button() == Qt.MouseButton.LeftButton else 0
        self.point_prompted.emit(mapped_x, mapped_y, label)
        if label == 1:
            self.point_clicked.emit(mapped_x, mapped_y)

    def hasHeightForWidth(self) -> bool:  # noqa: N802
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802
        if self._image is None or self._image.width() <= 0:
            return max(220, round(width * 9 / 16))
        return max(220, round(width * self._image.height() / self._image.width()))

    def sizeHint(self) -> QSize:  # noqa: N802
        if self._image is None or self._image.width() <= 0:
            return QSize(960, 540)
        return QSize(960, self.heightForWidth(960))

    def paintEvent(self, _event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("#1A1A1A"))
        if self._pixmap is None or self._image is None:
            painter.setPen(QColor("#9CA3AF"))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self._placeholder_text)
            return

        source_size = self._pixmap.size()
        target = self.rect().adjusted(8, 8, -8, -8)
        scaled = source_size.scaled(target.size(), Qt.AspectRatioMode.KeepAspectRatio)
        x = target.x() + (target.width() - scaled.width()) / 2
        y = target.y() + (target.height() - scaled.height()) / 2
        self._image_rect = QRect(int(x), int(y), scaled.width(), scaled.height())
        painter.drawPixmap(self._image_rect, self._pixmap)

        if self._mask_overlay is not None:
            painter.drawImage(self._image_rect, self._mask_overlay)

        for index, (x_px, y_px) in enumerate(self._points):
            point = self._to_widget(x_px, y_px)
            label = self._point_labels[index] if index < len(self._point_labels) else 1
            # Outer dark outline / shadow for the crosshair
            painter.setPen(QPen(QColor(0, 0, 0, 220), 4))
            painter.drawLine(QPointF(point.x() - 8, point.y()), QPointF(point.x() + 8, point.y()))
            painter.drawLine(QPointF(point.x(), point.y() - 8), QPointF(point.x(), point.y() + 8))
            # Bold crosshair '+' lines
            painter.setPen(QPen(QColor("#FFFFFF"), 2.2))
            painter.drawLine(QPointF(point.x() - 8, point.y()), QPointF(point.x() + 8, point.y()))
            painter.drawLine(QPointF(point.x(), point.y() - 8), QPointF(point.x(), point.y() + 8))
            # Center target circle
            painter.setPen(QPen(QColor("#FFFFFF"), 2))
            painter.setBrush(QColor("#2563EB" if label == 1 else "#DC2626"))
            painter.drawEllipse(point, 5, 5)

    def _to_widget(self, x_px: float, y_px: float) -> QPointF:
        rect = self._image_rect
        if rect is None or self._image is None:
            return QPointF(x_px, y_px)
        if self._image.width() <= 0 or self._image.height() <= 0:
            return QPointF(x_px, y_px)
        x = rect.x() + x_px * rect.width() / self._image.width()
        y = rect.y() + y_px * rect.height() / self._image.height()
        return QPointF(x, y)


class _PhotoRailRow(QFrame):
    """One reference thumbnail row: thumbnail, short name, text status."""

    clicked = Signal(str)

    def __init__(self, item: PhotoDraftItem, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("aoiPhotoRailRow")
        self._reference_id = item.reference_draft_id
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(item.file_name)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(10)

        self.thumbnail_label = QLabel()
        self.thumbnail_label.setObjectName("aoiPhotoRailThumb")
        self.thumbnail_label.setFixedSize(64, 48)
        self.thumbnail_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        thumb = QPixmap.fromImage(item.image).scaled(
            64,
            48,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        self.thumbnail_label.setPixmap(thumb)
        layout.addWidget(self.thumbnail_label)

        text_column = QVBoxLayout()
        text_column.setContentsMargins(0, 0, 0, 0)
        text_column.setSpacing(2)
        self.name_label = QLabel(item.file_name)
        self.name_label.setObjectName("aoiPhotoRailName")
        metrics = self.name_label.fontMetrics()
        self.name_label.setText(metrics.elidedText(item.file_name, Qt.TextElideMode.ElideMiddle, 120))
        text_column.addWidget(self.name_label)
        self.status_label = QLabel(item.status.display_text)
        self.status_label.setObjectName("aoiPhotoRailStatus")
        text_column.addWidget(self.status_label)
        layout.addLayout(text_column, 1)

        self.set_status(item.status)

    @property
    def reference_id(self) -> str:
        return self._reference_id

    def set_status(self, status: PhotoReferenceStatus) -> None:
        self.status_label.setText(status.display_text)
        self.status_label.setStyleSheet(
            f"color: {_STATUS_TEXT_COLOR.get(status, ANALYSIS_LIGHT_TEXT)};"
            " font-size: 12px;"
        )
        self.setProperty("photoRowStatus", status.value)

    def set_selected(self, selected: bool) -> None:
        self.setProperty("photoRowSelected", bool(selected))
        self.style().unpolish(self)
        self.style().polish(self)
        self.update()

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self._reference_id)
            event.accept()
            return
        super().mousePressEvent(event)


class _DynamicSizeStack(QStackedWidget):
    """Stack whose size hints follow the current page only.

    QStackedWidget aggregates the size hints of ALL pages, so the larger
    editor page would inflate the minimum of the small definition form and
    Windows min-track clamping would keep the form permanently oversized.
    Both pages remain individually bounded when they are visible.
    """

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt override
        widget = self.currentWidget()
        if widget is None:
            return super().sizeHint()
        return widget.sizeHint()

    def minimumSizeHint(self) -> QSize:  # noqa: N802 - Qt override
        widget = self.currentWidget()
        if widget is None:
            return super().minimumSizeHint()
        return widget.minimumSizeHint()


class AoiPhotoDialog(QDialog):
    """Two-step Add Photo AOI dialog with a linearly expanding editor."""

    #: Emitted when the Phase-3 save flow is wired (never in Phase 1).
    save_requested = Signal(object)

    def __init__(
        self,
        recordings: Sequence[Any],
        current_recording_id: str | None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("aoiPhotoDialog")
        self.setProperty("analysisLightTheme", is_analysis_light_widget(parent))
        self.setWindowTitle("添加照片 AOI")
        self.setWindowModality(Qt.WindowModality.WindowModal)
        self.setWindowFlag(Qt.WindowType.FramelessWindowHint, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

        self._recordings = tuple(recordings)
        self._initial_recording_id = str(current_recording_id) if current_recording_id else None
        self._items: list[PhotoDraftItem] = []
        self._current_reference_id: str | None = None
        self._phase1_backend_attached = False
        # Phase-2 controller bridge: None keeps the pure-dialog Phase-1
        # behaviour (tests rely on it); attach_controller() flips the dialog
        # into the real SAM-backed session mode.
        self._controller = None
        self._controller_context: dict[str, Any] = {}
        self._controller_binding: tuple[str, ...] | None = None
        self._recovery_prompt_open = False
        self._recovery_scan_pending = False
        self._pending_editor_enter = False
        self._match_refreshing = False
        self._close_authorized = False
        self._saved_photo_aoi: Any = None
        self._saving_control_states: list[tuple[QWidget, bool]] | None = None
        self._pending_close_action: str | None = None
        self._pending_close_draft_id: str | None = None
        self._pending_close_checkpoint_token: str | None = None
        self._sam_prompt_active = False
        self._animating = False
        self._geometry_animation: QPropertyAnimation | None = None
        self._animation_target = QRect()
        self._skipped_duplicates = 0
        self._failed_files: list[tuple[str, str]] = []

        self._build_ui()
        self._apply_dialog_qss()
        self._position_define_form()

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(
            _SHADOW_GUTTER,
            _SHADOW_GUTTER,
            _SHADOW_GUTTER,
            _SHADOW_GUTTER,
        )
        root.setSpacing(0)

        self.card = QFrame()
        self.card.setObjectName("aoiPhotoCard")
        card_layout = QVBoxLayout(self.card)
        card_layout.setContentsMargins(0, 0, 0, 0)
        card_layout.setSpacing(0)
        # Vector layered shadow keeps fractional-DPR corners clean on Windows.
        self.card.setGraphicsEffect(
            RoundedShadowEffect(
                Radius.ELEVATED,
                grow=22,
                offset_y=8,
                color=QColor(40, 34, 22, 78),
                edge_inset=0.5,
                parent=self.card,
            )
        )
        root.addWidget(self.card)

        header = QWidget()
        header.setObjectName("aoiPhotoHeader")
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(20, 14, 14, 8)
        header_layout.setSpacing(8)
        self.header_title = QLabel("添加照片 AOI")
        self.header_title.setObjectName("aoiPhotoHeaderTitle")
        header_layout.addWidget(self.header_title)
        header_layout.addStretch(1)
        self.close_button = QPushButton("✕ 关闭")
        self.close_button.setObjectName("aoiPhotoCloseButton")
        self.close_button.setAutoDefault(False)
        self.close_button.clicked.connect(self._request_close)
        header_layout.addWidget(self.close_button)
        card_layout.addWidget(header)

        self.stack = _DynamicSizeStack()
        self.stack.setObjectName("aoiPhotoStack")
        self.stack.addWidget(self._build_define_page())
        self.stack.addWidget(self._build_edit_page())
        card_layout.addWidget(self.stack, 1)

    def _build_define_page(self) -> QWidget:
        page = QWidget()
        page.setObjectName("aoiPhotoDefinePage")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(20, 4, 20, 16)
        layout.setSpacing(12)

        form = QFormLayout()
        form.setSpacing(8)

        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("请输入 AOI 名称")
        self.name_edit.setMinimumHeight(32)
        form.addRow("名称", self.name_edit)

        self.description_edit = QLineEdit()
        self.description_edit.setPlaceholderText("请输入描述（可选）")
        self.description_edit.setMinimumHeight(32)
        form.addRow("描述", self.description_edit)

        initial_color = _get_next_random_color()
        self.color_edit = QLineEdit(initial_color)
        self.color_preview = QPushButton()
        self.color_preview.setObjectName("aoiPhotoColorPreview")
        self.color_preview.setFixedSize(28, 28)
        self.color_preview.setCursor(Qt.CursorShape.PointingHandCursor)
        self.color_preview.setToolTip("点击选择颜色")
        self.color_preview.setAutoDefault(False)
        self.color_preview.clicked.connect(self._pick_color)
        self.color_edit.textChanged.connect(self._update_color_preview)
        color_container = QWidget()
        color_layout = QHBoxLayout(color_container)
        color_layout.setContentsMargins(0, 0, 0, 0)
        color_layout.setSpacing(8)
        color_layout.addWidget(self.color_preview)
        color_layout.addWidget(self.color_edit, 1)
        self._update_color_preview(initial_color)
        form.addRow("颜色", color_container)

        self.scope_combo = QComboBox()
        self.scope_combo.addItem("全部被试（所有录制均包含此 AOI）", "ALL")
        self.scope_combo.addItem("仅用于所选录制", "EXPLICIT")
        self.scope_combo.currentIndexChanged.connect(self._scope_changed)
        form.addRow("应用范围", self.scope_combo)

        initial_selected = {self._initial_recording_id} if self._initial_recording_id else set()
        self.recording_dropdown = RecordingMultiSelectDropdown(
            self._recordings, initial_selected, self
        )
        self.all_recordings_label = QLabel("全部被试")
        self.all_recordings_label.setObjectName("aoiPhotoAllRecordingsLabel")
        self.all_recordings_label.setFixedHeight(34)
        self.recording_box = QWidget()
        self.recording_box.setFixedHeight(34)
        recording_stack = QStackedLayout(self.recording_box)
        recording_stack.setContentsMargins(0, 0, 0, 0)
        recording_stack.addWidget(self.all_recordings_label)
        recording_stack.addWidget(self.recording_dropdown)
        form.addRow("选择录制", self.recording_box)
        layout.addLayout(form)

        photo_row = QHBoxLayout()
        photo_row.setSpacing(10)
        self.select_photos_button = QPushButton("选择参考图片")
        self.select_photos_button.setObjectName("aoiPhotoSelectButton")
        self.select_photos_button.setAutoDefault(False)
        self.select_photos_button.setToolTip("可多选 PNG/JPEG；按内容去重")
        self.select_photos_button.clicked.connect(self._choose_photos)
        photo_row.addWidget(self.select_photos_button)
        self.photo_count_label = QLabel("未选择参考图片")
        self.photo_count_label.setObjectName("aoiPhotoCountLabel")
        photo_row.addWidget(self.photo_count_label, 1)
        layout.addLayout(photo_row)

        self.photo_status_label = QLabel("")
        self.photo_status_label.setObjectName("aoiPhotoStatus")
        self.photo_status_label.setWordWrap(True)
        layout.addWidget(self.photo_status_label)

        layout.addStretch(1)

        actions = QHBoxLayout()
        actions.setSpacing(10)
        actions.addStretch(1)
        self.cancel_button = QPushButton("取消")
        self.cancel_button.setObjectName("aoiPhotoCancelButton")
        self.cancel_button.setAutoDefault(False)
        self.cancel_button.clicked.connect(self._request_close)
        actions.addWidget(self.cancel_button)
        self.enter_edit_button = QPushButton("进行 AOI 物体编辑")
        self.enter_edit_button.setObjectName("aoiPhotoEnterEditButton")
        self.enter_edit_button.setAutoDefault(True)
        self.enter_edit_button.setEnabled(False)
        self.enter_edit_button.setToolTip("至少选择一张可解码的参考图片后可用")
        self.enter_edit_button.clicked.connect(self._enter_edit_page)
        actions.addWidget(self.enter_edit_button)
        layout.addLayout(actions)

        self._scope_changed(0)
        return page

    def _build_edit_page(self) -> QWidget:
        page = QWidget()
        page.setObjectName("aoiPhotoEditPage")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(20, 4, 20, 16)
        layout.setSpacing(10)

        self.phase_notice_label = QLabel(
            "阶段一：SAM2 分割与保存后端尚未接入。可切换参考图并预览点选，"
            "但不能确认物体 mask 或保存 AOI。"
        )
        self.phase_notice_label.setObjectName("aoiPhotoPhaseNotice")
        self.phase_notice_label.setWordWrap(True)
        layout.addWidget(self.phase_notice_label)

        body = QHBoxLayout()
        body.setSpacing(12)
        body.addWidget(self._build_editor_area(), 4)
        body.addWidget(self._build_reference_rail(), 1)
        layout.addLayout(body, 1)

        self.confirm_progress_label = QLabel("已确认 0/0")
        self.confirm_progress_label.setObjectName("aoiPhotoConfirmProgress")
        layout.addWidget(self.confirm_progress_label)

        # §5.4 match-mode panel: visible only after every photo is confirmed.
        self._match_panel = QWidget()
        self._match_panel.setObjectName("aoiPhotoMatchPanel")
        self._match_panel.setVisible(False)
        match_layout = QVBoxLayout(self._match_panel)
        match_layout.setContentsMargins(0, 0, 0, 0)
        match_layout.setSpacing(4)
        match_row = QHBoxLayout()
        match_row.addWidget(QLabel("匹配方式："))
        from PySide6.QtWidgets import QRadioButton

        self.existing_match_radio = QRadioButton("现有匹配（单参考）")
        self.existing_match_radio.setChecked(True)
        self.yolo_match_radio = QRadioButton("YOLO 专用模型")
        match_row.addWidget(self.existing_match_radio)
        match_row.addWidget(self.yolo_match_radio)
        match_row.addStretch(1)
        self.primary_photo_combo = QComboBox()
        self.primary_photo_combo.setToolTip("多张参考图使用现有匹配时的唯一生效图片")
        match_row.addWidget(self.primary_photo_combo)
        match_layout.addLayout(match_row)
        self.match_hint_label = QLabel("")
        self.match_hint_label.setObjectName("aoiPhotoMatchHint")
        self.match_hint_label.setWordWrap(True)
        match_layout.addWidget(self.match_hint_label)
        layout.addWidget(self._match_panel)
        self.existing_match_radio.toggled.connect(self._on_match_mode_changed)
        self.yolo_match_radio.toggled.connect(self._on_match_mode_changed)
        self.primary_photo_combo.currentIndexChanged.connect(self._on_match_mode_changed)

        footer = QHBoxLayout()
        footer.setSpacing(10)
        self.back_to_define_button = QPushButton("返回定义")
        self.back_to_define_button.setObjectName("aoiPhotoBackButton")
        self.back_to_define_button.setAutoDefault(False)
        self.back_to_define_button.clicked.connect(self._return_to_define_page)
        footer.addWidget(self.back_to_define_button)
        footer.addStretch(1)
        self.save_button = QPushButton("保存 AOI")
        self.save_button.setObjectName("aoiPhotoSaveButton")
        self.save_button.setAutoDefault(False)
        self.save_button.setEnabled(False)
        self.save_button.setToolTip(
            "全部参考图确认并接入保存后端后可用（当前阶段一未接入）"
        )
        self.save_button.clicked.connect(self._request_save)
        footer.addWidget(self.save_button)
        layout.addLayout(footer)
        return page

    def _build_editor_area(self) -> QWidget:
        area = QWidget()
        area.setObjectName("aoiPhotoEditorArea")
        layout = QVBoxLayout(area)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        self.photo_canvas = AoiPhotoCanvas()
        self.photo_canvas.set_placeholder_text("未加载参考图片")
        self.photo_canvas.point_prompted.connect(self._on_canvas_point)
        layout.addWidget(self.photo_canvas, 1)

        self.canvas_status_label = QLabel("选择右侧参考图开始编辑")
        self.canvas_status_label.setObjectName("aoiPhotoCanvasStatus")
        self.canvas_status_label.setWordWrap(True)
        layout.addWidget(self.canvas_status_label)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.activate_sam_button = QPushButton("激活 SAM")
        self.activate_sam_button.setObjectName("aoiPhotoActivateSamButton")
        self.activate_sam_button.setCheckable(True)
        self.activate_sam_button.setAutoDefault(False)
        self.activate_sam_button.setToolTip("开启当前图点提示；再次点击退出点选，不删除结果")
        self.activate_sam_button.clicked.connect(self._toggle_sam_prompt)
        actions.addWidget(self.activate_sam_button)
        self.reset_points_button = QPushButton("重置已有点")
        self.reset_points_button.setObjectName("aoiPhotoResetPointsButton")
        self.reset_points_button.setAutoDefault(False)
        self.reset_points_button.setToolTip("清空当前图提示点与未确认候选 mask")
        self.reset_points_button.clicked.connect(self._reset_current_points)
        actions.addWidget(self.reset_points_button)
        self.confirm_button = QPushButton("确认")
        self.confirm_button.setObjectName("aoiPhotoConfirmButton")
        self.confirm_button.setAutoDefault(False)
        self.confirm_button.setEnabled(False)
        self.confirm_button.setToolTip("需要已完成的非空分割结果（阶段一未接入后端）")
        self.confirm_button.clicked.connect(self._confirm_current_photo)
        actions.addWidget(self.confirm_button)
        self.cancel_photo_button = QPushButton("取消")
        self.cancel_photo_button.setObjectName("aoiPhotoCancelPhotoButton")
        self.cancel_photo_button.setAutoDefault(False)
        self.cancel_photo_button.setToolTip("丢弃当前图未确认修改，恢复上一次确认版本")
        self.cancel_photo_button.clicked.connect(self._cancel_current_photo)
        actions.addWidget(self.cancel_photo_button)
        actions.addStretch(1)
        layout.addLayout(actions)
        return area

    def _build_reference_rail(self) -> QWidget:
        rail = QFrame()
        rail.setObjectName("aoiPhotoRail")
        rail.setMinimumWidth(160)
        rail.setMaximumWidth(280)
        rail_layout = QVBoxLayout(rail)
        rail_layout.setContentsMargins(0, 0, 0, 0)
        rail_layout.setSpacing(6)

        rail_title = QLabel("参考图")
        rail_title.setObjectName("aoiPhotoRailTitle")
        rail_layout.addWidget(rail_title)

        self.rail_scroll = QScrollArea()
        self.rail_scroll.setObjectName("aoiPhotoRailScroll")
        self.rail_scroll.setWidgetResizable(True)
        self.rail_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.rail_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        rail_content = QWidget()
        self.rail_rows_layout = QVBoxLayout(rail_content)
        self.rail_rows_layout.setContentsMargins(0, 0, 0, 0)
        self.rail_rows_layout.setSpacing(6)
        self.rail_rows_layout.addStretch(1)
        self.rail_scroll.setWidget(rail_content)
        rail_layout.addWidget(self.rail_scroll, 1)
        return rail

    def _apply_dialog_qss(self) -> None:
        # Locally scoped rules only: the shared application stylesheet keeps
        # providing the standard QPushButton/QLineEdit hover/focus/disabled
        # behaviour, and nothing here overrides QWidget/QPushButton globally.
        self.setStyleSheet(
            f"""
            QFrame#aoiPhotoCard {{
                background-color: {ANALYSIS_LIGHT_CARD};
                border: 1px solid {ANALYSIS_LIGHT_BORDER};
                border-radius: {Radius.ELEVATED}px;
            }}
            QLabel#aoiPhotoHeaderTitle {{
                color: {ANALYSIS_LIGHT_TEXT};
                font-size: 17px;
                font-weight: 700;
            }}
            QPushButton#aoiPhotoCloseButton {{
                background-color: transparent;
                border: none;
                color: {ANALYSIS_LIGHT_MUTED};
                padding: 4px 8px;
            }}
            QPushButton#aoiPhotoCloseButton:hover {{
                background-color: {ANALYSIS_LIGHT_SECONDARY};
                border: 1px solid {ANALYSIS_LIGHT_BORDER};
            }}
            QLabel#aoiPhotoCountLabel, QLabel#aoiPhotoStatus,
            QLabel#aoiPhotoCanvasStatus, QLabel#aoiPhotoConfirmProgress {{
                color: {ANALYSIS_LIGHT_MUTED};
                font-size: 13px;
            }}
            QLabel#aoiPhotoPhaseNotice {{
                color: #92400E;
                background-color: #FEF3C7;
                border: 1px solid #FDE68A;
                border-radius: {Radius.CONTROL}px;
                padding: 8px 10px;
            }}
            QPushButton#aoiPhotoEnterEditButton, QPushButton#aoiPhotoSaveButton {{
                background-color: {ANALYSIS_LIGHT_ACCENT};
                color: #FFFFFF;
                border: 1px solid {ANALYSIS_LIGHT_ACCENT};
                font-weight: 600;
            }}
            QPushButton#aoiPhotoEnterEditButton:hover:enabled,
            QPushButton#aoiPhotoSaveButton:hover:enabled {{
                background-color: #2563EB;
                border-color: #2563EB;
            }}
            QFrame#aoiPhotoRail {{
                background-color: {ANALYSIS_LIGHT_SECONDARY};
                border: 1px solid {ANALYSIS_LIGHT_BORDER};
                border-radius: {Radius.CARD}px;
            }}
            QLabel#aoiPhotoRailTitle {{
                color: {ANALYSIS_LIGHT_TEXT};
                font-weight: 600;
                padding: 2px 4px;
            }}
            QFrame#aoiPhotoRailRow {{
                background-color: {ANALYSIS_LIGHT_CARD};
                border: 1px solid {ANALYSIS_LIGHT_BORDER};
                border-radius: {Radius.CONTROL}px;
            }}
            QFrame#aoiPhotoRailRow[photoRowSelected="true"] {{
                border: 2px solid {ANALYSIS_LIGHT_ACCENT};
                background-color: #EAF1FD;
            }}
            QLabel#aoiPhotoRailName {{
                color: {ANALYSIS_LIGHT_TEXT};
                font-size: 12px;
            }}
            QLabel#aoiPhotoRailStatus {{
                font-size: 12px;
            }}
            """
        )

    # ------------------------------------------------------------------
    # Definition-form behaviour
    # ------------------------------------------------------------------

    def _pick_color(self) -> None:
        curr_text = self.color_edit.text().strip()
        color = QColor(curr_text)
        if not color.isValid():
            color = QColor("#3B82F6")
        chosen = QColorDialog.getColor(color, self, "选择 AOI 颜色")
        if chosen.isValid():
            self.color_edit.setText(chosen.name().upper())

    def _update_color_preview(self, hex_text: str | None = None) -> None:
        if hex_text is None:
            hex_text = self.color_edit.text().strip()
        color = QColor(hex_text)
        if color.isValid():
            self.color_preview.setStyleSheet(
                f"QPushButton#aoiPhotoColorPreview {{ background-color: {color.name()}; border: 1px solid #CBD5E1; border-radius: 6px; }}"
            )
        else:
            self.color_preview.setStyleSheet(
                "QPushButton#aoiPhotoColorPreview { background-color: transparent;"
                " border: 1px dashed #CBD5E1; border-radius: 6px; }"
            )

    def _scope_changed(self, index: int) -> None:
        is_explicit = str(self.scope_combo.itemData(index)) == "EXPLICIT"
        stack = self.recording_box.layout()
        if isinstance(stack, QStackedLayout):
            stack.setCurrentIndex(1 if is_explicit else 0)

    def _choose_photos(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(
            self,
            "选择参考图片（可多选）",
            "",
            _PHOTO_NAME_FILTER,
        )
        if not paths:
            return
        self._load_photo_paths(paths, defer_decode=self._controller is not None)

    def _load_photo_paths(
        self, paths: Sequence[str], defer_decode: bool = False
    ) -> None:
        """Replace the current selection; dedupe by content hash, not name.

        In controller mode, even content hashing and file decoding happen in
        the worker. The define page only collects paths and format suffixes.
        """
        items: list[PhotoDraftItem] = []
        seen_hashes: set[str] = set()
        seen_paths: set[str] = set()
        skipped_duplicates = 0
        failed: list[tuple[str, str]] = []
        for raw_path in paths:
            path = os.path.abspath(str(raw_path))
            name = os.path.basename(path)
            suffix = os.path.splitext(path)[1].lower()
            if suffix not in _SUPPORTED_SUFFIXES:
                failed.append((name, "首版仅支持 PNG/JPEG"))
                continue
            if defer_decode:
                normalized_path = os.path.normcase(path)
                if normalized_path in seen_paths:
                    skipped_duplicates += 1
                    continue
                seen_paths.add(normalized_path)
                items.append(
                    PhotoDraftItem(
                        reference_draft_id=f"PHOTO_{uuid.uuid4().hex[:8].upper()}",
                        file_name=name,
                        file_path=path,
                        source_sha256="",
                        image=None,
                        width_px=0,
                        height_px=0,
                    )
                )
                continue
            try:
                sha = _file_sha256(path)
            except OSError as error:
                failed.append((name, f"无法读取文件：{error}"))
                continue
            if sha in seen_hashes:
                skipped_duplicates += 1
                continue
            seen_hashes.add(sha)
            image: QImage | None = None
            if not defer_decode:
                try:
                    image = _decode_photo(path)
                except ValueError as error:
                    failed.append((name, str(error)))
                    continue
                if (
                    image.width() > _MAX_IMAGE_SIDE_PX
                    or image.height() > _MAX_IMAGE_SIDE_PX
                ):
                    failed.append((name, f"图片边长超过 {_MAX_IMAGE_SIDE_PX}px 上限"))
                    continue
                if image.width() * image.height() > _MAX_IMAGE_PIXELS:
                    failed.append((name, "图片像素总数超过解码上限"))
                    continue
            items.append(
                PhotoDraftItem(
                    reference_draft_id=f"PHOTO_{uuid.uuid4().hex[:8].upper()}",
                    file_name=name,
                    file_path=path,
                    source_sha256=sha,
                    image=image,
                    width_px=image.width() if image is not None else 0,
                    height_px=image.height() if image is not None else 0,
                )
            )
        self._items = items
        self._skipped_duplicates = skipped_duplicates
        self._failed_files = failed
        self._current_reference_id = None
        self._refresh_photo_selection_status()

    def _refresh_photo_selection_status(self) -> None:
        count = len(self._items)
        if count == 0 and not self._failed_files and not self._skipped_duplicates:
            self.photo_count_label.setText("未选择参考图片")
            self.photo_status_label.setText("")
        else:
            self.photo_count_label.setText(f"已选择 {count} 张参考图")
            notes: list[str] = []
            if self._controller is not None and count and not self._failed_files:
                notes.append("图片尺寸、EXIF 方向和内容去重将在后台检查")
            if self._skipped_duplicates:
                notes.append(f"按内容去重跳过 {self._skipped_duplicates} 张重复图片")
            if self._failed_files:
                details = "；".join(f"{name}（{reason}）" for name, reason in self._failed_files[:3])
                more = "" if len(self._failed_files) <= 3 else f" 等 {len(self._failed_files)} 张"
                notes.append(f"无法使用：{details}{more}")
            self.photo_status_label.setText("；".join(notes))
        self.enter_edit_button.setEnabled(count > 0)

    # ------------------------------------------------------------------
    # Editor behaviour (Phase 1: UI only, backend explicitly not attached)
    # ------------------------------------------------------------------

    def _enter_edit_page(self) -> None:
        if self._animating or not self._items:
            return
        if self._controller is not None and self._recovery_scan_pending:
            self._pending_editor_enter = True
            return
        self._pending_editor_enter = False
        self.header_title.setText("照片 AOI 物体编辑")
        if self._controller is not None:
            self._start_controller_session()
            self.photo_canvas.set_placeholder_text("参考图片后台读取中（EXIF 方向归一化）…")
        self._rebuild_rail()
        first = self._items[0]
        self._select_reference(first.reference_draft_id)
        self.stack.setCurrentIndex(1)
        self._animate_geometry(self._editor_target_rect())
        self._refresh_editor_states()

    def _return_to_define_page(self) -> None:
        if self._animating:
            return
        self.activate_sam_button.setChecked(False)
        self._sam_prompt_active = False
        self.photo_canvas.set_prompt_enabled(False)
        self.header_title.setText("添加照片 AOI")
        self.stack.setCurrentIndex(0)
        self._animate_geometry(self._define_form_rect())

    def _rebuild_rail(self) -> None:
        while self.rail_rows_layout.count() > 1:
            item = self.rail_rows_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        for photo_item in self._items:
            row = _PhotoRailRow(photo_item, self)
            row.clicked.connect(self._select_reference)
            self.rail_rows_layout.insertWidget(self.rail_rows_layout.count() - 1, row)

    def _select_reference(self, reference_id: str) -> None:
        target = next(
            (item for item in self._items if item.reference_draft_id == reference_id),
            None,
        )
        if target is None:
            return
        # Switching photos keeps each photo's own unconfirmed points; it is
        # never an implicit confirmation of anything.
        self._current_reference_id = reference_id
        if self._controller is not None:
            self._controller.select_reference(reference_id)
        self.photo_canvas.set_image(target.image)
        self.photo_canvas.set_points(target.points, target.point_labels)
        self.photo_canvas.set_placeholder_text(
            "参考图片后台读取中…" if target.image is None else "未加载参考图片"
        )
        overlay = self._render_item_mask_overlay(target)
        self.photo_canvas.set_mask_overlay(overlay)
        for index in range(self.rail_rows_layout.count() - 1):
            widget = self.rail_rows_layout.itemAt(index).widget()
            if isinstance(widget, _PhotoRailRow):
                widget.set_selected(widget.reference_id == reference_id)
        self._refresh_editor_states()

    def _current_item(self) -> PhotoDraftItem | None:
        if self._current_reference_id is None:
            return None
        return next(
            (item for item in self._items if item.reference_draft_id == self._current_reference_id),
            None,
        )

    def _toggle_sam_prompt(self, checked: bool) -> None:
        self._sam_prompt_active = bool(checked)
        self.photo_canvas.set_prompt_enabled(bool(checked))
        if checked and self._controller is None:
            self.canvas_status_label.setText(
                "SAM2 未接入（阶段一）：点选仅作为提示预览，不产生物体 mask。"
            )
        elif checked:
            self.canvas_status_label.setText(
                "点提示已开启：左键添加目标点，右键添加排除点；模型是否可用以实际分割结果为准。"
            )
        else:
            self._refresh_editor_states()

    def _on_canvas_point(self, x_px: float, y_px: float, label: int = 1) -> None:
        item = self._current_item()
        if item is None:
            return
        item.points.append((float(x_px), float(y_px)))
        item.point_labels.append(int(label))
        # A new prompt on an untouched or already-confirmed photo makes the
        # photo dirty again; the earlier confirmation stays restorable only
        # via the per-photo cancel action.
        if item.status in (PhotoReferenceStatus.UNEDITED, PhotoReferenceStatus.CONFIRMED):
            item.status = PhotoReferenceStatus.DIRTY
        self.photo_canvas.set_points(item.points, item.point_labels)
        self._update_row_status(item)
        self._refresh_editor_states()
        controller = self._controller
        if controller is not None:
            # The controller owns the real edit state; the local append above
            # is only instant visual feedback while SAM runs in the background.
            controller.add_point(
                item.reference_draft_id, float(x_px), float(y_px), label=int(label)
            )

    def _reset_current_points(self) -> None:
        item = self._current_item()
        if item is None:
            return
        controller = self._controller
        if controller is not None:
            controller.reset_points(item.reference_draft_id)
            return
        item.points = []
        item.point_labels = []
        item.status = (
            PhotoReferenceStatus.DIRTY
            if item.confirmed_mask_rle is not None
            else PhotoReferenceStatus.UNEDITED
        )
        self.photo_canvas.set_points(item.points, item.point_labels)
        self.photo_canvas.set_mask_overlay(None)
        self._update_row_status(item)
        self._refresh_editor_states()

    def _cancel_current_photo(self) -> None:
        """Discard unconfirmed edits of the current photo only."""
        item = self._current_item()
        if item is None:
            return
        controller = self._controller
        if controller is not None:
            controller.cancel_edits(item.reference_draft_id)
            return
        if item.confirmed_mask_rle is not None:
            item.points = [(x, y) for x, y, _label in item.confirmed_points]
            item.point_labels = [label for _x, _y, label in item.confirmed_points]
            item.status = PhotoReferenceStatus.CONFIRMED
        else:
            item.points = []
            item.point_labels = []
            item.status = PhotoReferenceStatus.UNEDITED
        self.photo_canvas.set_points(item.points, item.point_labels)
        self.photo_canvas.set_mask_overlay(None)
        self._update_row_status(item)
        self._refresh_editor_states()

    def _confirm_current_photo(self) -> None:
        item = self._current_item()
        if item is None:
            return
        controller = self._controller
        if controller is not None:
            controller.confirm_reference(item.reference_draft_id)
            return
        # Phase 1: the confirm action stays disabled until the Phase-2 SAM
        # controller can supply a non-empty candidate mask.
        if not self._phase1_backend_attached:
            return

    def _request_save(self) -> None:
        controller = self._controller
        if controller is None or not self._phase1_backend_attached:
            return
        session = controller.session
        session_state = getattr(session, "state", None) if session is not None else None
        if session is None or getattr(session_state, "value", session_state) == "SAVING":
            return
        self._start_controller_session()
        session = controller.session
        if session is None or not session.all_confirmed():
            self._refresh_editor_states()
            return
        controller.save_to_library()

    def _update_row_status(self, item: PhotoDraftItem) -> None:
        for index in range(self.rail_rows_layout.count() - 1):
            widget = self.rail_rows_layout.itemAt(index).widget()
            if isinstance(widget, _PhotoRailRow) and widget.reference_id == item.reference_draft_id:
                widget.set_status(item.status)

    def _refresh_editor_states(self) -> None:
        item = self._current_item()
        confirmed = sum(
            1 for photo in self._items if photo.status == PhotoReferenceStatus.CONFIRMED
        )
        total = len(self._items)
        self.confirm_progress_label.setText(f"已确认 {confirmed}/{total}")
        if item is None:
            self.canvas_status_label.setText("选择右侧参考图开始编辑")
        elif not self._sam_prompt_active:
            self.canvas_status_label.setText(
                f"当前：{item.file_name}（{item.width_px}×{item.height_px}）· "
                f"状态 {item.status.display_text}"
                + (f" · {item.error}" if item.error else "")
            )
        if self._controller is not None:
            can_confirm = (
                item is not None
                and item.status is PhotoReferenceStatus.CANDIDATE
                and bool(item.candidate_mask_rle)
            )
        else:
            can_confirm = bool(self._phase1_backend_attached and item is not None)
        self.confirm_button.setEnabled(can_confirm)
        all_confirmed = total > 0 and confirmed == total
        session = self._controller.session if self._controller is not None else None
        session_state = getattr(session, "state", None) if session is not None else None
        saving = bool(
            session_state is not None
            and getattr(session_state, "value", session_state) == "SAVING"
        )
        self._set_saving_controls(saving)
        if self._controller is not None:
            # Phase 2: real confirm, Library save still deferred to Phase 3.
            self.save_button.setEnabled(bool(all_confirmed and not saving))
            self.save_button.setToolTip("Library 持久化在阶段三接入后可用")
            self.save_button.setText("\u4fdd\u5b58\u4e2d\u2026" if saving else "\u4fdd\u5b58 AOI")
            self.save_button.setToolTip("\u6b63\u5728\u4fdd\u5b58\u5df2\u786e\u8ba4\u7684\u53c2\u8003\u7167\u7247\u5230 AOI \u5e93\u3002" if saving else "\u786e\u8ba4\u5168\u90e8\u53c2\u8003\u7167\u7247\u7684 mask \u540e\u4fdd\u5b58\u5230 AOI \u5e93\u3002")
            self.phase_notice_label.setVisible(saving or not all_confirmed)
            self.phase_notice_label.setText("\u6b63\u5728\u4fdd\u5b58\u5df2\u786e\u8ba4\u7684\u53c2\u8003\u7167\u7247 mask\uff0c\u8bf7\u4e0d\u8981\u5173\u95ed\u7a97\u53e3\u3002" if saving else self._phase2_notice())
            if self._match_panel is not None:
                self._match_panel.setVisible(all_confirmed)
                if all_confirmed and not saving:
                    self._refresh_match_panel()
        else:
            self.save_button.setEnabled(
                bool(self._phase1_backend_attached and all_confirmed)
            )

    def _set_saving_controls(self, saving: bool) -> None:
        """Lock photo and metadata controls while the Library save commits."""
        inputs = (
            self.name_edit,
            self.description_edit,
            self.color_edit,
            self.color_preview,
            self.scope_combo,
            self.recording_dropdown,
            self.select_photos_button,
            self.cancel_button,
            self.enter_edit_button,
            self.back_to_define_button,
            self.activate_sam_button,
            self.reset_points_button,
            self.confirm_button,
            self.cancel_photo_button,
            self.existing_match_radio,
            self.yolo_match_radio,
            self.primary_photo_combo,
            self.photo_canvas,
        )
        controls = list(inputs)
        for index in range(self.rail_rows_layout.count() - 1):
            widget = self.rail_rows_layout.itemAt(index).widget()
            if isinstance(widget, _PhotoRailRow):
                controls.append(widget)
        if saving:
            if self._saving_control_states is None:
                self._saving_control_states = [
                    (widget, widget.isEnabled()) for widget in controls
                ]
            for widget, _was_enabled in self._saving_control_states:
                widget.setEnabled(False)
        elif self._saving_control_states is not None:
            for widget, was_enabled in self._saving_control_states:
                try:
                    widget.setEnabled(was_enabled)
                except RuntimeError:
                    pass
            self._saving_control_states = None
        self.close_button.setEnabled(True)

    # ------------------------------------------------------------------
    # Phase-2 controller bridge (real SAM session)
    # ------------------------------------------------------------------

    def attach_controller(self, controller: Any, context: dict[str, Any] | None = None) -> None:
        """Switch the dialog into the controller-backed editing mode.

        ``context`` supplies what only the host window knows: project id,
        pinned analysis source, canonical recording id and a draft
        checkpoint directory callback (Phase 3 may refine the location).
        """
        self._controller = controller
        self._controller_context = dict(context or {})
        controller.photos_loaded.connect(self._on_photos_loaded)
        controller.photo_state_changed.connect(self._on_photo_state_changed)
        controller.candidate_changed.connect(self._on_candidate_changed)
        controller.photo_confirmed.connect(self._on_photo_confirmed)
        controller.confirm_progress_changed.connect(self._on_confirm_progress)
        controller.session_state_changed.connect(self._on_session_state_changed)
        controller.mask_warning.connect(self._on_mask_warning)
        controller.error_occurred.connect(self._on_controller_error)
        controller.checkpoint_saved.connect(self._on_checkpoint_saved)
        controller.checkpoint_discarded.connect(self._on_checkpoint_discarded)
        controller.draft_recovery_scan_completed.connect(self._on_recovery_scan_completed)
        controller.draft_restored.connect(self._on_draft_restored)
        controller.photo_aoi_saved.connect(self._on_photo_aoi_saved)
        self.phase_notice_label.setText(self._phase2_notice())
        self.save_button.setToolTip("Library 持久化在阶段三接入后可用")
        expected = self._recovery_context()
        if expected.get("project_id") and expected.get("canonical_recording_id"):
            self._recovery_scan_pending = True
            controller.find_recovery_draft(
                project_id=expected["project_id"],
                analysis_source_id=expected["analysis_source_id"],
                canonical_recording_id=expected["canonical_recording_id"],
                available_recording_ids=expected["available_recording_ids"],
            )

    def _start_controller_session(self) -> None:
        controller = self._controller
        if controller is None:
            return
        payload = self.payload()
        context = self._controller_context
        paths = tuple(item.file_path for item in self._items)
        scope_mode = str(payload.get("scope_mode", "ALL"))
        recording_ids = tuple(payload.get("recording_ids", ()))
        canonical_recording_id = str(
            context.get("canonical_recording_id", payload.get("current_recording_id", ""))
        )
        if controller.session is not None and self._controller_binding == paths:
            controller.update_session_metadata(
                scope_mode=scope_mode,
                recording_ids=recording_ids,
                canonical_recording_id=canonical_recording_id,
                name=str(payload.get("name", "")),
                description=str(payload.get("description", "")),
                color_hex=str(payload.get("color_hex", "#3B82F6")),
            )
            return
        try:
            controller.start_session(
                project_id=str(context.get("project_id", "")),
                analysis_source_id=str(context.get("analysis_source_id", "original_scene")),
                scope_mode=scope_mode,
                recording_ids=recording_ids,
                canonical_recording_id=canonical_recording_id,
                name=str(payload.get("name", "")),
                description=str(payload.get("description", "")),
                color_hex=str(payload.get("color_hex", "#3B82F6")),
                photo_paths=paths,
            )
            self._controller_binding = paths
        except Exception as error:  # Session start must never take the dialog down.
            self._on_controller_error(error)

    def _on_photos_loaded(self, photos: Any, failures: Any) -> None:
        if not self._controller or self._controller.session is None:
            return
        self._sync_items_from_drafts(list(photos), list(failures or []))

    def _phase2_notice(self) -> str:
        return (
            "\u6240\u6709\u53c2\u8003\u7167\u7247\u7684 mask \u5747\u5df2\u786e\u8ba4\uff0c\u4fdd\u5b58\u540e\u53ef\u5728 AOI \u5e93\u4e2d\u67e5\u770b\u3002"
        )
    def _recovery_context(self) -> dict[str, Any]:
        context = self._controller_context
        available = context.get("available_recording_ids")
        if available is None:
            available = tuple(
                str(getattr(item, "recording_id", ""))
                for item in self._recordings
                if getattr(item, "recording_id", "")
            )
        return {
            "project_id": str(context.get("project_id", "")),
            "analysis_source_id": str(context.get("analysis_source_id", "original_scene")),
            "canonical_recording_id": str(context.get("canonical_recording_id", "")),
            "available_recording_ids": tuple(str(item) for item in available),
        }

    def _on_recovery_scan_completed(self, result: Any) -> None:
        self._recovery_scan_pending = False
        if result is not None:
            path, name, count = result
            self._recovery_prompt_open = True
            box = QMessageBox(self)
            box.setWindowTitle("发现照片 AOI 草稿")
            box.setText(f"找到“{name}”的可恢复草稿，共 {count} 张参考图。")
            box.setInformativeText("是否按当前项目、分析源和 recording 上下文恢复？")
            restore = box.addButton("恢复草稿", QMessageBox.ButtonRole.AcceptRole)
            skip = box.addButton("暂不恢复", QMessageBox.ButtonRole.RejectRole)
            box.setDefaultButton(restore)
            box.exec()
            self._recovery_prompt_open = False
            if box.clickedButton() is restore:
                controller = self._controller
                if controller is not None:
                    controller.restore_draft(
                        str(path), expected_context=self._recovery_context()
                    )
                return
            if box.clickedButton() is skip and self._pending_editor_enter:
                self._enter_edit_page()
            return
        if self._pending_editor_enter:
            self._enter_edit_page()

    def _on_draft_restored(self, _draft_id: str) -> None:
        controller = self._controller
        session = controller.session if controller is not None else None
        if session is None:
            return
        self._controller_binding = tuple(photo.source_path for photo in session.photos)
        self.name_edit.setText(session.name)
        self.description_edit.setText(session.description)
        self.color_edit.setText(session.color_hex)
        self.color_preview.setStyleSheet(
            f"background-color: {session.color_hex}; border: 1px solid {ANALYSIS_LIGHT_BORDER};"
        )
        scope_index = self.scope_combo.findData(session.scope_mode)
        if scope_index >= 0:
            self.scope_combo.setCurrentIndex(scope_index)
        if session.scope_mode == "EXPLICIT":
            self.recording_dropdown.set_selected_ids(session.recording_ids)
        if session.match_mode is not None:
            self.existing_match_radio.blockSignals(True)
            self.yolo_match_radio.blockSignals(True)
            self.existing_match_radio.setChecked(session.match_mode.value == "EXISTING_REFERENCE")
            self.yolo_match_radio.setChecked(session.match_mode.value == "YOLO_MODEL")
            self.existing_match_radio.blockSignals(False)
            self.yolo_match_radio.blockSignals(False)
        self._refresh_photo_selection_status()
        if session.all_confirmed():
            self._refresh_match_panel()
            index = self.primary_photo_combo.findData(session.primary_reference_id)
            if index >= 0:
                self.primary_photo_combo.setCurrentIndex(index)
        if self._pending_editor_enter:
            self._enter_edit_page()

    def _sync_items_from_drafts(self, drafts: list[Any], failures: list[Any]) -> None:
        items: list[PhotoDraftItem] = []
        for draft in drafts:
            image = self._qimage_from_rgb(draft.image) if draft.image is not None else None
            candidate = draft.candidate
            items.append(
                PhotoDraftItem(
                    reference_draft_id=draft.reference_draft_id,
                    file_name=draft.original_file_name,
                    file_path=draft.source_path,
                    source_sha256=draft.source_sha256,
                    image=image,
                    width_px=draft.width_px,
                    height_px=draft.height_px,
                    status=PhotoReferenceStatus(draft.state.value),
                    error=draft.error,
                    points=[(p.x_px, p.y_px) for p in draft.points],
                    point_labels=[int(p.label) for p in draft.points],
                    confirmed_mask_rle=draft.confirmed_mask_rle,
                    confirmed_points=tuple(draft.confirmed_points),
                    candidate_mask_rle=(
                        candidate.mask_rle if candidate is not None else None
                    ),
                    candidate_mask_width=(
                        candidate.mask_width if candidate is not None else 0
                    ),
                    candidate_mask_height=(
                        candidate.mask_height if candidate is not None else 0
                    ),
                )
            )
        self._items = items
        self._failed_files = list(failures)
        self._skipped_duplicates = sum(
            1 for _name, reason in failures if "重复" in str(reason)
        )
        notes = "；".join(f"{name}（{reason}）" for name, reason in failures[:3])
        self.photo_count_label.setText(f"已选择 {len(items)} 张参考图")
        self.photo_status_label.setText(notes)
        if notes:
            self.canvas_status_label.setText(f"部分参考图无法使用：{notes}")
        self._rebuild_rail()
        session = self._controller.session if self._controller else None
        target_id = (
            session.active_reference_id
            if session and session.active_reference_id
            else (items[0].reference_draft_id if items else None)
        )
        if target_id:
            self._current_reference_id = None  # Force a full re-select.
            self._select_reference(target_id)
        if session is not None:
            self._on_confirm_progress(session.confirmed_count(), len(session.photos))
        self._refresh_photo_selection_status()
        self._refresh_editor_states()

    def _on_photo_state_changed(self, reference_id: str, state: str, error: str) -> None:
        item = next(
            (entry for entry in self._items if entry.reference_draft_id == reference_id),
            None,
        )
        if item is None:
            return
        item.status = PhotoReferenceStatus(state)
        item.error = error or None
        controller = self._controller
        session = controller.session if controller is not None else None
        draft = session.photo(reference_id) if session is not None else None
        if draft is not None:
            item.points = [(point.x_px, point.y_px) for point in draft.points]
            item.point_labels = [int(point.label) for point in draft.points]
            item.confirmed_mask_rle = draft.confirmed_mask_rle
            item.confirmed_points = tuple(draft.confirmed_points)
            candidate = draft.candidate
            item.candidate_mask_rle = candidate.mask_rle if candidate is not None else None
            item.candidate_mask_width = candidate.mask_width if candidate is not None else 0
            item.candidate_mask_height = candidate.mask_height if candidate is not None else 0
        if item.status not in (PhotoReferenceStatus.CANDIDATE, PhotoReferenceStatus.VALIDATING):
            item.candidate_mask_rle = None
            item.candidate_mask_width = 0
            item.candidate_mask_height = 0
        self._update_row_status(item)
        if reference_id == self._current_reference_id:
            self.photo_canvas.set_points(item.points, item.point_labels)
            self.photo_canvas.set_mask_overlay(self._render_item_mask_overlay(item))
            if item.status is PhotoReferenceStatus.SEGMENTING:
                self.canvas_status_label.setText("SAM2 分割中…")
            elif item.status is PhotoReferenceStatus.VALIDATING:
                self.canvas_status_label.setText("正在后台检查 mask 尺寸、面积和连通区域…")
            elif item.error:
                self.canvas_status_label.setText(item.error)
            self._refresh_editor_states()

    def _on_candidate_changed(self, reference_id: str, candidate: Any, points: Any) -> None:
        item = next(
            (entry for entry in self._items if entry.reference_draft_id == reference_id),
            None,
        )
        if item is None:
            return
        if candidate is None:
            item.candidate_mask_rle = None
            item.candidate_mask_width = 0
            item.candidate_mask_height = 0
        else:
            item.candidate_mask_rle = str(candidate.get("mask_rle", ""))
            item.candidate_mask_width = int(candidate.get("mask_width", 0))
            item.candidate_mask_height = int(candidate.get("mask_height", 0))
        if points is not None:
            item.points = [
                (float(point.x_px), float(point.y_px))
                if hasattr(point, "x_px")
                else (float(point[0]), float(point[1]))
                for point in points
            ]
            item.point_labels = [
                int(point.label) if hasattr(point, "label")
                else int(point[2]) if len(point) > 2
                else 1
                for point in points
            ]
        if reference_id == self._current_reference_id:
            self.photo_canvas.set_points(item.points, item.point_labels)
            self.photo_canvas.set_mask_overlay(self._render_item_mask_overlay(item))
            if candidate is not None:
                self.canvas_status_label.setText(
                    "SAM2 已给出候选 mask：检查范围后点击“确认”。"
                )
        self._refresh_editor_states()

    def _on_photo_confirmed(self, reference_id: str, _candidate_payload: Any) -> None:
        controller = self._controller
        session = controller.session if controller is not None else None
        draft = session.photo(reference_id) if session is not None else None
        item = next(
            (entry for entry in self._items if entry.reference_draft_id == reference_id),
            None,
        )
        if item is None or draft is None:
            return
        item.confirmed_mask_rle = draft.confirmed_mask_rle
        item.confirmed_points = tuple(draft.confirmed_points)
        item.points = [(x, y) for x, y, _label in draft.confirmed_points]
        item.point_labels = [label for _x, _y, label in draft.confirmed_points]
        item.candidate_mask_rle = None
        item.candidate_mask_width = 0
        item.candidate_mask_height = 0
        item.status = PhotoReferenceStatus.CONFIRMED
        item.error = None
        self._update_row_status(item)
        if reference_id == self._current_reference_id:
            self.photo_canvas.set_points(item.points, item.point_labels)
            self.photo_canvas.set_mask_overlay(self._render_item_mask_overlay(item))
        self._refresh_editor_states()

    def _on_confirm_progress(self, confirmed: int, total: int) -> None:
        self.confirm_progress_label.setText(f"已确认 {confirmed}/{total}")
        self._refresh_editor_states()

    def _on_session_state_changed(self, _draft_id: str, state: str) -> None:
        all_confirmed = state in {"ALL_CONFIRMED", "SAVING"}
        self._match_panel.setVisible(all_confirmed)
        if all_confirmed:
            self._refresh_match_panel()
        self._refresh_editor_states()

    def _on_photo_aoi_saved(self, draft_id: str, result: Any, _operation_id: str) -> None:
        controller = self._controller
        session = controller.session if controller is not None else None
        if session is None or session.draft_id != draft_id:
            return
        self._saved_photo_aoi = result
        self._close_authorized = True
        self._shutdown_controller_session()
        super().accept()

    def _on_mask_warning(self, reference_id: str, warning: str) -> None:
        if reference_id == self._current_reference_id:
            self.canvas_status_label.setText(warning)

    def _on_controller_error(self, error: Any) -> None:
        message = str(getattr(error, "message", error))
        self.canvas_status_label.setText(message)
        error_code = str(getattr(error, "code", ""))
        if self._pending_close_action is not None and error_code in {
            "PHOTO_CHECKPOINT_FAILED",
            "PHOTO_CHECKPOINT_DELETE_FAILED",
        }:
            self._pending_close_action = None
            self._pending_close_draft_id = None
            self._pending_close_checkpoint_token = None
            self.setEnabled(True)
            self._refresh_editor_states()

    def _on_checkpoint_saved(self, draft_id: str, _path: str, request_token: str) -> None:
        if (
            self._pending_close_action == "keep"
            and draft_id == self._pending_close_draft_id
            and request_token == self._pending_close_checkpoint_token
        ):
            self._pending_close_action = None
            self._pending_close_draft_id = None
            self._pending_close_checkpoint_token = None
            self._finish_close()

    def _on_checkpoint_discarded(self, draft_id: str) -> None:
        if (
            self._pending_close_action == "discard"
            and draft_id == self._pending_close_draft_id
        ):
            self._pending_close_action = None
            self._pending_close_draft_id = None
            self._pending_close_checkpoint_token = None
            self._finish_close()

    # ------------------------------------------------------------------
    # Match-mode panel (§5.4)
    # ------------------------------------------------------------------

    def _refresh_match_panel(self) -> None:
        controller = self._controller
        if controller is None:
            return
        try:
            rules = controller.match_rules()
        except Exception:
            return
        confirmed = [
            item for item in self._items if item.status == PhotoReferenceStatus.CONFIRMED
        ]
        combo = self.primary_photo_combo
        if self._match_refreshing:
            return
        self._match_refreshing = True
        combo.blockSignals(True)
        combo.clear()
        for item in confirmed:
            combo.addItem(item.file_name, item.reference_draft_id)
        session = controller.session
        primary_id = session.primary_reference_id if session is not None else None
        primary_index = combo.findData(primary_id) if primary_id else -1
        combo.setCurrentIndex(primary_index)
        needs_primary = bool(rules.get("existing_requires_primary"))
        combo.setVisible(needs_primary)
        if session is not None and session.match_mode is not None:
            selected_mode = session.match_mode.value
        else:
            # First completion defaults to the established single-reference
            # path for one photo and the dedicated model for a photo group.
            # A restored or user-selected mode lives in the session and is
            # therefore kept on subsequent refreshes.
            selected_mode = (
                "EXISTING_REFERENCE"
                if session is None or len(session.photos) == 1
                else "YOLO_MODEL"
            )
        if session is not None:
            self.existing_match_radio.blockSignals(True)
            self.yolo_match_radio.blockSignals(True)
            self.existing_match_radio.setChecked(selected_mode == "EXISTING_REFERENCE")
            self.yolo_match_radio.setChecked(selected_mode == "YOLO_MODEL")
            self.existing_match_radio.blockSignals(False)
            self.yolo_match_radio.blockSignals(False)
        combo.blockSignals(False)
        single_photo = len(confirmed) == 1
        self.yolo_match_radio.setEnabled(not single_photo)
        hint = str(rules.get("small_sample_hint", ""))
        if not hint:
            hint = (
                "仅一张确认图：保持现有单参考匹配策略。"
                if single_photo
                else f"已确认 {len(confirmed)} 张；数量较多不代表训练效果已有保证。"
            )
        self.match_hint_label.setText(hint)
        self._match_refreshing = False
        self._apply_match_mode()

    def _on_match_mode_changed(self, *_args: Any) -> None:
        self._apply_match_mode()

    def _apply_match_mode(self) -> None:
        controller = self._controller
        if controller is None or not self._match_panel.isVisible():
            return
        from hmet_analyzer.application.aoi_photo_models import PhotoMatchMode

        mode = (
            PhotoMatchMode.YOLO_MODEL
            if self.yolo_match_radio.isChecked()
            else PhotoMatchMode.EXISTING_REFERENCE
        )
        primary = self.primary_photo_combo.currentData()
        if mode is PhotoMatchMode.EXISTING_REFERENCE and self.primary_photo_combo.isVisible():
            if primary is None:
                return
        session = controller.session
        if (
            session is not None
            and session.match_mode is mode
            and session.primary_reference_id == (primary if mode is PhotoMatchMode.EXISTING_REFERENCE and self.primary_photo_combo.isVisible() else None)
        ):
            return
        if mode is PhotoMatchMode.EXISTING_REFERENCE and self.primary_photo_combo.isVisible():
            controller.set_match_mode(mode, primary)
        else:
            controller.set_match_mode(mode)

    # ------------------------------------------------------------------
    # Rendering helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _qimage_from_rgb(array: Any) -> QImage | None:
        """numpy (H, W, 3) RGB uint8 → QImage (copies pixel data)."""
        import numpy as np

        if array is None:
            return None
        height, width = array.shape[:2]
        image = QImage(width, height, QImage.Format.Format_RGB888)
        row_stride = int(image.bytesPerLine())
        buffer = np.frombuffer(
            image.bits(), dtype=np.uint8, count=int(image.sizeInBytes())
        ).reshape((height, row_stride))
        buffer[:, : width * 3] = np.asarray(array, dtype=np.uint8).reshape(height, width * 3)
        return image

    def _render_item_mask_overlay(self, item: PhotoDraftItem) -> QImage | None:
        rle = None
        width = height = 0
        if item.candidate_mask_rle:
            rle, width, height = (
                item.candidate_mask_rle,
                item.candidate_mask_width,
                item.candidate_mask_height,
            )
        elif item.confirmed_mask_rle and item.image is not None:
            rle, width, height = (
                item.confirmed_mask_rle,
                item.image.width(),
                item.image.height(),
            )
        if not rle or width <= 0 or height <= 0:
            return None
        return self._render_mask_overlay_rle(rle, width, height)

    @staticmethod
    def _render_mask_overlay_rle(mask_rle: str, width: int, height: int) -> QImage | None:
        from hmet_analyzer.app.widgets.aoi_frame_canvas import AoiFrameCanvas

        mask = AoiFrameCanvas._decode_rle_array(mask_rle, width, height)
        if mask is None:
            return None
        return AoiFrameCanvas._render_mask_overlay_array(
            mask.astype("uint8"), width, height, QColor("#3B82F6"), round(255 * 0.45)
        )

    # ------------------------------------------------------------------
    # Geometry, animation and close handling
    # ------------------------------------------------------------------

    def _parent_window_rect(self) -> QRect:
        """Client-area rect of the parent window (75% targets exclude chrome)."""
        parent = self.parentWidget()
        if parent is not None and parent.isVisible():
            return parent.window().geometry()
        window = QApplication.activeWindow()
        if window is not None and window.isVisible():
            return window.geometry()
        screen = QApplication.primaryScreen()
        if screen is not None:
            return screen.availableGeometry()
        return QRect(0, 0, 1280, 800)

    def _available_geometry(self) -> QRect:
        parent_center = self._parent_window_rect().center()
        screen = QApplication.screenAt(parent_center)
        if screen is None:
            screen = QApplication.primaryScreen()
        if screen is None:
            return QRect(0, 0, 1280, 800)
        return screen.availableGeometry()

    def _define_form_rect(self) -> QRect:
        available = self._available_geometry()
        content_width = min(_DEFINE_FORM_WIDTH, max(320, available.width() - 2 * _SHADOW_GUTTER))
        content_height = min(
            max(360, self.stack.currentWidget().sizeHint().height() + 96),
            max(320, available.height() - 2 * _SHADOW_GUTTER),
        )
        width = content_width + 2 * _SHADOW_GUTTER
        height = content_height + 2 * _SHADOW_GUTTER
        parent = self._parent_window_rect()
        x = parent.center().x() - width // 2
        y = parent.center().y() - height // 2
        x = max(available.x(), min(x, available.right() - width + 1))
        y = max(available.y(), min(y, available.bottom() - height + 1))
        return QRect(x, y, width, height)

    def _editor_target_rect(self) -> QRect:
        available = self._available_geometry()
        parent = self._parent_window_rect()
        content_width = int(parent.width() * _EDITOR_CONTENT_FRACTION)
        content_height = int(parent.height() * _EDITOR_CONTENT_FRACTION)
        width = content_width + 2 * _SHADOW_GUTTER
        height = content_height + 2 * _SHADOW_GUTTER
        width = min(width, available.width())
        height = min(height, available.height())
        x = parent.center().x() - width // 2
        y = parent.center().y() - height // 2
        x = max(available.x(), min(x, available.right() - width + 1))
        y = max(available.y(), min(y, available.bottom() - height + 1))
        return QRect(x, y, width, height)

    def _position_define_form(self) -> None:
        self._geometry_animation = None
        self.setGeometry(self._define_form_rect())

    def _animate_geometry(self, target: QRect) -> None:
        """One linear 240-300 ms top-level transition; no re-entry meanwhile.

        A watchdog timer force-completes the transition when the Windows
        window manager delays the animation's final tick (observed with
        clamped minimum-track geometry on high-DPI screens), so the dialog
        can never stay stuck in the animating state.
        """
        if self.geometry() == target:
            return
        self._animation_target = QRect(target)
        animation = QPropertyAnimation(self, b"geometry", self)
        animation.setDuration(_EXPAND_ANIMATION_MS)
        animation.setEasingCurve(QEasingCurve.Type.Linear)
        animation.setStartValue(self.geometry())
        animation.setEndValue(target)
        self._animating = True
        self._set_interaction_enabled(False)
        animation.finished.connect(self._finish_geometry_animation)
        self._geometry_animation = animation
        animation.start(QPropertyAnimation.DeletionPolicy.DeleteWhenStopped)
        QTimer.singleShot(
            _EXPAND_ANIMATION_MS + 250,
            self,
            self._finish_geometry_animation,
        )

    def _finish_geometry_animation(self) -> None:
        if not self._animating:
            return
        animation = self._geometry_animation
        self._geometry_animation = None
        if animation is not None:
            try:
                animation.finished.disconnect(self._finish_geometry_animation)
            except (RuntimeError, TypeError):
                pass
            try:
                if animation.state() != QAbstractAnimation.State.Stopped:
                    animation.stop()
            except RuntimeError:
                # DeleteWhenStopped may already have destroyed the C++ object.
                pass
        self.setGeometry(QRect(self._animation_target))
        self._animating = False
        self._set_interaction_enabled(True)

    def _set_interaction_enabled(self, enabled: bool) -> None:
        # Animation only moves the top-level geometry; never decode images,
        # run SAM, or regenerate thumbnails inside resize handling.
        for button in (
            self.enter_edit_button,
            self.back_to_define_button,
            self.save_button,
            self.activate_sam_button,
            self.reset_points_button,
            self.confirm_button,
            self.cancel_photo_button,
            self.close_button,
            self.cancel_button,
        ):
            button.setEnabled(False)
        if enabled:
            self._refresh_photo_selection_status()
            self._refresh_editor_states()
            self.close_button.setEnabled(True)
            self.cancel_button.setEnabled(True)
            self.activate_sam_button.setEnabled(True)
            self.reset_points_button.setEnabled(True)
            self.cancel_photo_button.setEnabled(True)

    def _has_unsaved_changes(self) -> bool:
        controller = self._controller
        if controller is not None and controller.session is not None:
            return True
        return any(item.points or item.confirmed_mask_rle for item in self._items)

    def _request_close(self) -> None:
        if self._animating or self._pending_close_action is not None:
            return
        controller = self._controller
        session = controller.session if controller is not None else None
        session_state = getattr(session, "state", None) if session is not None else None
        if session_state is not None and getattr(session_state, "value", session_state) == "SAVING":
            self.canvas_status_label.setText("\u6b63\u5728\u4fdd\u5b58\uff0c\u8bf7\u7b49\u5f85\u5b8c\u6210\u540e\u518d\u5173\u95ed\u3002")
            self.phase_notice_label.setVisible(True)
            self.phase_notice_label.setText("\u6b63\u5728\u4fdd\u5b58\u5df2\u786e\u8ba4\u7684\u53c2\u8003\u7167\u7247 mask\uff0c\u8bf7\u4e0d\u8981\u5173\u95ed\u7a97\u53e3\u3002")
            return
        if self._has_unsaved_changes():
            box = QMessageBox(self)
            box.setWindowTitle("关闭照片 AOI 编辑")
            box.setText("当前照片编辑存在未保存的修改。")
            keep_editing = box.addButton("继续编辑", QMessageBox.ButtonRole.RejectRole)
            if self._controller is not None:
                box.setInformativeText(
                    "保留草稿会先完成最新原子 checkpoint；放弃草稿会删除当前照片编辑草稿。"
                )
                keep_draft = box.addButton("保留草稿并关闭", QMessageBox.ButtonRole.AcceptRole)
                discard = box.addButton("放弃草稿并关闭", QMessageBox.ButtonRole.DestructiveRole)
            else:
                box.setInformativeText(
                    "放弃修改将直接关闭，不创建半成品 AOI。（草稿保留将在后续阶段接入）"
                )
                keep_draft = None
                discard = box.addButton("放弃修改并关闭", QMessageBox.ButtonRole.DestructiveRole)
            box.setDefaultButton(keep_editing)
            box.exec()
            choice = box.clickedButton()
            if choice is discard:
                if self._controller is not None:
                    self._begin_discard_draft_close()
                else:
                    self._finish_close()
            elif keep_draft is not None and choice is keep_draft:
                self._begin_keep_draft_close()
            return
        self._finish_close()

    def _begin_keep_draft_close(self) -> None:
        controller = self._controller
        if controller is None:
            self._finish_close()
            return
        session = controller.session
        request_token = controller.request_draft_checkpoint(require_completion=True)
        if request_token is None or session is None:
            self.canvas_status_label.setText("无法开始保存照片草稿；请检查项目目录后重试。")
            return
        self._pending_close_action = "keep"
        self._pending_close_draft_id = session.draft_id
        self._pending_close_checkpoint_token = request_token
        self.canvas_status_label.setText("正在保存最新照片草稿…")
        self.setEnabled(False)

    def _begin_discard_draft_close(self) -> None:
        controller = self._controller
        if controller is None:
            self._finish_close()
            return
        draft_id = controller.discard_draft_checkpoint()
        if draft_id is None:
            self.canvas_status_label.setText("无法定位当前照片草稿；请重试或保留草稿。")
            return
        self._pending_close_action = "discard"
        self._pending_close_draft_id = draft_id
        self.canvas_status_label.setText("正在删除当前照片草稿…")
        self.setEnabled(False)

    def _finish_close(self) -> None:
        self._shutdown_controller_session()
        self._close_authorized = True
        super().reject()

    def _shutdown_controller_session(self) -> None:
        """Cancel session work after the chosen draft action has completed."""
        controller = self._controller
        if controller is None:
            return
        controller.close_session()

    def reject(self) -> None:  # noqa: N802 - Qt override
        if self._animating:
            return
        if self._close_authorized:
            super().reject()
        else:
            self._request_close()

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt override
        if self._close_authorized:
            event.accept()
            return
        event.ignore()
        self._request_close()

    # ------------------------------------------------------------------
    # Public API (used by tests and by later phases)
    # ------------------------------------------------------------------

    @property
    def photo_items(self) -> tuple[PhotoDraftItem, ...]:
        return tuple(self._items)

    @property
    def current_reference_id(self) -> str | None:
        return self._current_reference_id

    def payload(self) -> dict:
        """Definition payload consumed by the Phase-3 persistence flow."""
        scope_mode = str(self.scope_combo.currentData())
        if scope_mode == "EXPLICIT":
            selected = tuple(self.recording_dropdown.selected_ids())
        else:
            selected = ()
        return {
            "name": self.name_edit.text().strip(),
            "description": self.description_edit.text().strip(),
            "color_hex": self.color_edit.text().strip() or "#3B82F6",
            "scope_mode": scope_mode,
            "recording_ids": selected,
            "photos": [
                {
                    "reference_draft_id": item.reference_draft_id,
                    "file_path": item.file_path,
                    "file_name": item.file_name,
                    "source_sha256": item.source_sha256,
                    "width_px": item.width_px,
                    "height_px": item.height_px,
                    "status": item.status.value,
                }
                for item in self._items
            ],
        }
