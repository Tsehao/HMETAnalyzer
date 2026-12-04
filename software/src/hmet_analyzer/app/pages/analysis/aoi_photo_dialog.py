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
from pathlib import Path
from dataclasses import dataclass, field
from enum import StrEnum
from collections.abc import Mapping
from typing import Any, Sequence

from PySide6.QtCore import (
    QAbstractAnimation,
    QEasingCurve,
    QEvent,
    QObject,
    QPoint,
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

from hmet_analyzer.app.pages.analysis.photo_aoi_tour import DialogTour
from hmet_analyzer.app.viewmodels.guide.photo_aoi import PHOTO_AOI_GUIDES
from hmet_analyzer.app.widgets.aoi_frame_canvas import _get_bold_crosshair_cursor
from hmet_analyzer.app.themes.analysis_light_theme import is_analysis_light_widget
from hmet_analyzer.app.theme.generated_tokens import COLORS as _TOKEN_COLORS
from hmet_analyzer.app.theme.palette import next_aoi_color
from hmet_analyzer.app.theme.qss import apply_tokens
from hmet_analyzer.app.themes.tokens import Radius
from hmet_analyzer.app.widgets.recording_multi_select_dropdown import (
    RecordingMultiSelectDropdown,
)
from hmet_analyzer.app.widgets.orbit_loader import BusyOverlay
from hmet_analyzer.app.widgets.rounded_shadow_effect import RoundedShadowEffect
from hmet_analyzer.app.widgets.style_state import set_style_property
from PySide6.QtCore import QT_TRANSLATE_NOOP, QCoreApplication
from hmet_analyzer.application.aoi_photo_models import PHOTO_YOLO_AVAILABLE, PhotoMatchMode, default_match_mode

# First release accepts locally decodable PNG/JPEG only.  Other formats are
# opened only after real decode capability is verified (plan section 4.1).
_PHOTO_NAME_FILTER = QT_TRANSLATE_NOOP(
    "PhotoReferenceStatus", "Reference images (*.png *.jpg *.jpeg *.PNG *.JPG *.JPEG);;All files (*)"
)
_SUPPORTED_SUFFIXES = {".png", ".jpg", ".jpeg"}


def _recording_id_of(item: Any) -> str:
    """Recording id of a recording row (a mapping from the AOI page) or a recording object."""
    value = item.get("recording_id", "") if isinstance(item, Mapping) else getattr(item, "recording_id", "")
    return str(value or "").strip()

# Interpretable Phase-1 decode guards.  The full background decode/EXIF
# normalization pipeline with recorded limits belongs to the Phase-2 service;
# these only keep the UI from freezing on pathological files.
_MAX_IMAGE_SIDE_PX = 12_000
_MAX_IMAGE_PIXELS = 48_000_000

# Transparent margin around the opaque rounded card, reserved for the shadow.
_SHADOW_GUTTER = 28

# Dialog-scoped stylesheet on the shared design tokens (``@{token}``, see
# app/theme/tokens.json): white card with rLg corners, 20 px title, 36 px
# inputs, secondary buttons by default, dark primary for the main action and a
# grey footer bar, the same as the QML Dialog, Input and Button components.
_DIALOG_QSS = """
QFrame#aoiPhotoCard {
    background-color: @{bg-surface};
    border: 1px solid @{border-default};
    border-radius: 12px;
}
QFrame#aoiPhotoCard QWidget {
    font-family: @{font-sans};
}
QWidget#aoiPhotoHeader, QWidget#aoiPhotoBody, QStackedWidget#aoiPhotoStack,
QWidget#aoiPhotoDefinePage, QWidget#aoiPhotoEditPage, QWidget#aoiPhotoEditorArea,
QWidget#aoiPhotoMatchPanel {
    background: transparent;
}
QLabel {
    color: @{text-secondary};
    font-size: 13px;
    background: transparent;
}
QLabel#aoiPhotoHeaderTitle {
    color: @{text-primary};
    font-size: 20px;
    font-weight: 600;
}
QFrame#aoiPhotoFooter {
    background-color: @{bg-canvas};
    border: none;
    border-top: 1px solid @{border-default};
    border-bottom-left-radius: 12px;
    border-bottom-right-radius: 12px;
}
QLineEdit, QComboBox {
    background-color: @{bg-surface};
    color: @{text-primary};
    border: 1px solid @{border-default};
    border-radius: 6px;
    padding: 0 10px;
    min-height: 34px;
    font-size: 13px;
    selection-background-color: @{primary-subtle};
    selection-color: @{text-primary};
}
QLineEdit:hover, QComboBox:hover {
    border-color: @{border-strong};
}
QLineEdit:focus, QComboBox:focus, QComboBox:on {
    border: 1px solid @{primary};
}
QLineEdit:disabled, QComboBox:disabled {
    background-color: @{bg-subtle};
    color: @{text-muted};
}
QComboBox::drop-down {
    width: 28px;
    border: none;
    background: transparent;
}
QComboBox::down-arrow {
    image: url(%CHEVRON%);
    width: 10px;
    height: 7px;
}
QComboBox QAbstractItemView {
    background-color: @{bg-surface};
    color: @{text-primary};
    border: 1px solid @{border-default};
    outline: none;
    padding: 4px;
    selection-background-color: @{bg-hover};
    selection-color: @{text-primary};
}
QPushButton {
    background-color: @{bg-surface};
    color: @{text-primary};
    border: 1px solid @{border-default};
    border-radius: 6px;
    padding: 0 12px;
    min-height: 30px;
    font-size: 13px;
    font-weight: 500;
}
QPushButton:hover {
    background-color: @{bg-hover};
    border-color: @{border-strong};
}
QPushButton:pressed {
    background-color: @{bg-subtle};
}
QPushButton:disabled {
    background-color: @{bg-subtle};
    color: @{text-muted};
    border-color: @{border-default};
}
QPushButton#aoiPhotoEnterEditButton, QPushButton#aoiPhotoSaveButton,
QPushButton#aoiPhotoActivateSamButton:checked {
    background-color: @{primary};
    color: @{text-on-primary};
    border: 1px solid @{primary};
    border-radius: 8px;
    padding: 0 14px;
    min-height: 34px;
    font-weight: 600;
}
QPushButton#aoiPhotoEnterEditButton:hover, QPushButton#aoiPhotoSaveButton:hover,
QPushButton#aoiPhotoActivateSamButton:checked:hover {
    background-color: @{primary-hover};
    border-color: @{primary-hover};
}
QPushButton#aoiPhotoEnterEditButton:pressed, QPushButton#aoiPhotoSaveButton:pressed {
    background-color: @{text-primary};
}
QPushButton#aoiPhotoEnterEditButton:disabled, QPushButton#aoiPhotoSaveButton:disabled {
    background-color: @{bg-subtle};
    color: @{text-muted};
    border-color: @{border-default};
}
QPushButton#aoiPhotoActivateSamButton:checked {
    border-radius: 6px;
    min-height: 30px;
    padding: 0 12px;
}
QPushButton#aoiPhotoCancelButton, QPushButton#aoiPhotoBackButton {
    border-radius: 8px;
    padding: 0 14px;
    min-height: 34px;
}
QPushButton#aoiPhotoCloseButton, QPushButton#aoiPhotoTourButton {
    background-color: transparent;
    border: none;
    color: @{text-secondary};
    padding: 0 10px;
    min-height: 30px;
}
QPushButton#aoiPhotoCloseButton:hover, QPushButton#aoiPhotoTourButton:hover {
    background-color: @{bg-hover};
    color: @{text-primary};
}
QPushButton#aoiPhotoColorPreview {
    padding: 0;
    min-height: 0;
}
QLabel#aoiPhotoCountLabel, QLabel#aoiPhotoCanvasStatus, QLabel#aoiPhotoConfirmProgress,
QLabel#aoiPhotoMatchHint, QLabel#aoiPhotoHint {
    color: @{text-secondary};
    font-size: 12px;
}
QLabel#aoiPhotoStatus {
    color: @{text-secondary};
    background-color: @{bg-subtle};
    border-radius: 6px;
    padding: 6px 10px;
    font-size: 12px;
}
QLabel#aoiPhotoAllRecordingsLabel {
    color: @{text-primary};
    background-color: @{bg-subtle};
    border: 1px solid @{border-default};
    border-radius: 6px;
    padding: 0 10px;
}
QLabel#aoiPhotoPhaseNotice {
    color: @{text-secondary};
    background-color: @{bg-subtle};
    border: none;
    border-radius: 8px;
    padding: 8px 12px;
}
QRadioButton {
    color: @{text-primary};
    font-size: 13px;
    spacing: 6px;
    background: transparent;
}
QRadioButton:disabled {
    color: @{text-muted};
}
QRadioButton::indicator {
    width: 14px;
    height: 14px;
    border-radius: 8px;
    border: 1px solid @{border-strong};
    background: @{bg-surface};
}
QRadioButton::indicator:checked {
    border: 5px solid @{primary};
    background: @{bg-surface};
    width: 6px;
    height: 6px;
}
QFrame#aoiPhotoRail {
    background-color: @{bg-subtle};
    border: none;
    border-radius: 8px;
}
QScrollArea#aoiPhotoRailScroll, QScrollArea#aoiPhotoRailScroll > QWidget > QWidget {
    background: transparent;
}
QLabel#aoiPhotoRailTitle {
    color: @{text-primary};
    font-size: 13px;
    font-weight: 600;
    padding: 0 2px 2px 2px;
}
QFrame#aoiPhotoRailRow {
    background-color: @{bg-surface};
    border: 1px solid @{border-default};
    border-radius: 8px;
}
QFrame#aoiPhotoRailRow:hover {
    border-color: @{border-strong};
}
QFrame#aoiPhotoRailRow[photoRowSelected="true"] {
    border: 1px solid @{primary};
    background-color: @{primary-subtle};
}
QLabel#aoiPhotoRailName {
    color: @{text-primary};
    font-size: 12px;
    font-weight: 500;
}
QLabel#aoiPhotoRailStatus {
    font-size: 12px;
}
"""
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
            PhotoReferenceStatus.UNEDITED: QCoreApplication.translate("PhotoReferenceStatus", "Not edited"),
            PhotoReferenceStatus.DIRTY: QCoreApplication.translate("PhotoReferenceStatus", "Modified"),
            PhotoReferenceStatus.SEGMENTING: QCoreApplication.translate("PhotoReferenceStatus", "Processing"),
            PhotoReferenceStatus.CANDIDATE: QCoreApplication.translate("PhotoReferenceStatus", "To confirm"),
            PhotoReferenceStatus.VALIDATING: QCoreApplication.translate("PhotoReferenceStatus", "Validating"),
            PhotoReferenceStatus.CONFIRMED: QCoreApplication.translate("PhotoReferenceStatus", "Confirmed"),
            PhotoReferenceStatus.FAILED: QCoreApplication.translate("PhotoReferenceStatus", "Failed"),
        }[self]


_TOKENS = _TOKEN_COLORS["light"]
_TEXT_PRIMARY = _TOKENS["text-primary"]
_BORDER_STRONG = _TOKENS["border-strong"]

_STATUS_TEXT_COLOR = {
    PhotoReferenceStatus.UNEDITED: _TOKENS["text-muted"],
    PhotoReferenceStatus.DIRTY: "#B45309",
    PhotoReferenceStatus.SEGMENTING: _TOKENS["success"],
    PhotoReferenceStatus.CANDIDATE: "#B45309",
    PhotoReferenceStatus.VALIDATING: _TOKENS["success"],
    PhotoReferenceStatus.CONFIRMED: _TOKENS["data-fixation"],
    PhotoReferenceStatus.FAILED: _TOKENS["danger"],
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
        raise ValueError(reader.errorString() or QCoreApplication.translate("PhotoReferenceStatus", "Cannot decode the image"))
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
        self._placeholder_text = QCoreApplication.translate("PhotoReferenceStatus", "No reference image selected")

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
        painter.fillRect(self.rect(), QColor(_TOKENS["stage-bg"]))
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


def _elide_file_name(name: str, metrics, width: int) -> str:
    """Shorten the stem of a file name with an ellipsis and keep the whole extension, when it fits."""
    if metrics.horizontalAdvance(name) <= width:
        return name
    stem, dot, extension = name.rpartition(".")
    suffix = f".{extension}" if dot else ""
    head = stem if dot else name
    while head and metrics.horizontalAdvance(head + "…" + suffix) > width:
        head = head[:-1]
    if head and suffix:
        return head + "…" + suffix
    return metrics.elidedText(name, Qt.TextElideMode.ElideRight, width)


class _PhotoRailRow(QFrame):
    """One reference thumbnail row: thumbnail, short name, text status."""

    clicked = Signal(str)

    def __init__(self, item: PhotoDraftItem, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("aoiPhotoRailRow")
        self._reference_id = item.reference_draft_id
        self._file_name = item.file_name
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(item.file_name)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(10)

        self.thumbnail_label = QLabel()
        self.thumbnail_label.setObjectName("aoiPhotoRailThumb")
        self.thumbnail_label.setFixedSize(64, 48)
        self.thumbnail_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        # In controller mode the photos are read in the background, so the
        # rail is first built without images and rebuilt once they arrive.
        if item.image is not None and not item.image.isNull():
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
        # The name is elided to the label's real width (see _elide_name); the full name is in the tooltip.
        self.name_label.setToolTip(item.file_name)
        self.name_label.setMinimumWidth(0)
        self.name_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        text_column.addWidget(self.name_label)
        self.status_label = QLabel(item.status.display_text)
        self.status_label.setMinimumWidth(0)
        self.status_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.status_label.setObjectName("aoiPhotoRailStatus")
        text_column.addWidget(self.status_label)
        layout.addLayout(text_column, 1)

        self.set_status(item.status)

    @property
    def reference_id(self) -> str:
        return self._reference_id

    def displayed_name(self) -> str:
        return self.name_label.text()

    def _elide_name(self) -> None:
        """Middle-elide the file name to the width the layout gave the label, so the extension stays visible."""
        width = self.name_label.width()
        if width <= 0:
            return
        text = _elide_file_name(self._file_name, self.name_label.fontMetrics(), max(0, width - 2))
        if text != self.name_label.text():
            self.name_label.setText(text)

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt override
        super().resizeEvent(event)
        self._elide_name()

    def showEvent(self, event) -> None:  # noqa: N802 - Qt override
        super().showEvent(event)
        self._elide_name()

    def set_status(self, status: PhotoReferenceStatus) -> None:
        self.status_label.setText(status.display_text)
        self.status_label.setStyleSheet(
            f"color: {_STATUS_TEXT_COLOR.get(status, _TEXT_PRIMARY)};"
            " font-size: 12px;"
        )
        self.setProperty("photoRowStatus", status.value)

    def set_selected(self, selected: bool) -> None:
        set_style_property(self, "photoRowSelected", bool(selected))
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


# Step tours open once per app run each, a moment after the window settles.
_TOURS_SHOWN_THIS_RUN: set[str] = set()
_TOUR_DELAY_MS = 350
_TOUR_MAX_ATTEMPTS = 40


def reset_photo_tours_shown() -> None:
    """Tours were turned back on: show the dialog's tours again in this run."""
    _TOURS_SHOWN_THIS_RUN.clear()


class AoiPhotoDialog(QDialog):
    """Two-step Add Photo AOI dialog with a linearly expanding editor."""

    #: Emitted when the Phase-3 save flow is wired (never in Phase 1).
    save_requested = Signal(object)

    def __init__(
        self,
        recordings: Sequence[Any],
        current_recording_id: str | None,
        parent: QWidget | None = None,
        *,
        used_colors: Sequence[str] = (),
    ) -> None:
        super().__init__(parent)
        self.setObjectName("aoiPhotoDialog")
        self._used_colors = tuple(used_colors)
        self.setProperty("analysisLightTheme", is_analysis_light_widget(parent))
        self.setWindowTitle(QCoreApplication.translate("PhotoReferenceStatus", "Add photo AOI"))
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
        # Step tours (see photo_aoi_tour). Without a store (tests, other
        # openers) they open only from the Tips button.
        self._onboarding_store: Any = None
        self._tour_attempts = 0
        # Header drag: once the user moves the dialog, later resizes keep its
        # centre instead of snapping back to the middle of the main window.
        self._user_moved = False
        self._drag_offset: QPoint | None = None
        self._main_window_scrim: BusyOverlay | None = None

        self._build_ui()
        self._apply_dialog_qss()
        self._position_define_form()
        self._tour = DialogTour(self.card, self._tour_anchor)
        self._tour.finished.connect(self._on_tour_finished)
        self._saving_overlay = BusyOverlay(self.card, radius=Radius.ELEVATED)
        for handle in (self._header_widget, self.header_title):
            handle.installEventFilter(self)
        self._header_widget.setCursor(Qt.CursorShape.SizeAllCursor)
        for button in (self.tour_button, self.close_button):
            button.setCursor(Qt.CursorShape.PointingHandCursor)
        self._header_widget.setToolTip(
            QCoreApplication.translate("PhotoReferenceStatus", "Drag here to move the window")
        )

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
                color=QColor(15, 23, 42, 46),
                edge_inset=0.5,
                parent=self.card,
            )
        )
        root.addWidget(self.card)

        header = QWidget()
        header.setObjectName("aoiPhotoHeader")
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(24, 16, 16, 8)
        header_layout.setSpacing(8)
        self.header_title = QLabel(QCoreApplication.translate("PhotoReferenceStatus", "Add photo AOI"))
        self.header_title.setObjectName("aoiPhotoHeaderTitle")
        header_layout.addWidget(self.header_title)
        header_layout.addStretch(1)
        self.tour_button = QPushButton(QCoreApplication.translate("PhotoReferenceStatus", "Tips"))
        self.tour_button.setObjectName("aoiPhotoTourButton")
        self.tour_button.setAutoDefault(False)
        self.tour_button.setToolTip(QCoreApplication.translate("PhotoReferenceStatus", "Show the tips for this step again"))
        self.tour_button.clicked.connect(self._replay_tour)
        header_layout.addWidget(self.tour_button)
        self.close_button = QPushButton(QCoreApplication.translate("PhotoReferenceStatus", "Close"))
        self.close_button.setObjectName("aoiPhotoCloseButton")
        self.close_button.setAutoDefault(False)
        self.close_button.clicked.connect(self._request_close)
        header_layout.addWidget(self.close_button)
        card_layout.addWidget(header)
        self._header_widget = header

        self.stack = _DynamicSizeStack()
        self.stack.setObjectName("aoiPhotoStack")
        self.stack.addWidget(self._build_define_page())
        self.stack.addWidget(self._build_edit_page())
        card_layout.addWidget(self.stack, 1)

    def _build_define_page(self) -> QWidget:
        page = QWidget()
        page.setObjectName("aoiPhotoDefinePage")
        page_layout = QVBoxLayout(page)
        page_layout.setContentsMargins(0, 0, 0, 0)
        page_layout.setSpacing(0)
        body = QWidget()
        body.setObjectName("aoiPhotoBody")
        layout = QVBoxLayout(body)
        layout.setContentsMargins(24, 8, 24, 20)
        layout.setSpacing(12)
        page_layout.addWidget(body)

        form = QFormLayout()
        form.setHorizontalSpacing(16)
        form.setVerticalSpacing(10)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)

        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText(QCoreApplication.translate("PhotoReferenceStatus", "Enter an AOI name"))
        self.name_edit.setMinimumHeight(36)
        form.addRow(QCoreApplication.translate("PhotoReferenceStatus", "Name"), self.name_edit)

        self.description_edit = QLineEdit()
        self.description_edit.setPlaceholderText(QCoreApplication.translate("PhotoReferenceStatus", "Enter a description (optional)"))
        self.description_edit.setMinimumHeight(36)
        form.addRow(QCoreApplication.translate("PhotoReferenceStatus", "Description"), self.description_edit)

        initial_color = next_aoi_color(self._used_colors)
        self.color_edit = QLineEdit(initial_color)
        self.color_preview = QPushButton()
        self.color_preview.setObjectName("aoiPhotoColorPreview")
        self.color_preview.setFixedSize(36, 36)
        self.color_preview.setCursor(Qt.CursorShape.PointingHandCursor)
        self.color_preview.setToolTip(QCoreApplication.translate("PhotoReferenceStatus", "Click to pick a colour"))
        self.color_preview.setAutoDefault(False)
        self.color_preview.clicked.connect(self._pick_color)
        self.color_edit.textChanged.connect(self._update_color_preview)
        color_container = QWidget()
        color_container.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        color_layout = QHBoxLayout(color_container)
        color_layout.setContentsMargins(0, 0, 0, 0)
        color_layout.setSpacing(8)
        self.color_edit.setMinimumHeight(36)
        color_layout.addWidget(self.color_preview)
        color_layout.addWidget(self.color_edit, 1)
        self._update_color_preview(initial_color)
        form.addRow(QCoreApplication.translate("PhotoReferenceStatus", "Colour"), color_container)
        self.color_container = color_container

        self.scope_combo = QComboBox()
        self.scope_combo.addItem(QCoreApplication.translate("PhotoReferenceStatus", "All participants (every recording contains this AOI)"), "ALL")
        self.scope_combo.addItem(QCoreApplication.translate("PhotoReferenceStatus", "Only the selected recordings"), "EXPLICIT")
        self.scope_combo.setMinimumHeight(36)
        self.scope_combo.currentIndexChanged.connect(self._scope_changed)
        form.addRow(QCoreApplication.translate("PhotoReferenceStatus", "Applies to"), self.scope_combo)

        initial_selected = {self._initial_recording_id} if self._initial_recording_id else set()
        self.recording_dropdown = RecordingMultiSelectDropdown(
            self._recordings, initial_selected, self
        )
        self.all_recordings_label = QLabel(QCoreApplication.translate("PhotoReferenceStatus", "All participants"))
        self.all_recordings_label.setObjectName("aoiPhotoAllRecordingsLabel")
        self.all_recordings_label.setFixedHeight(36)
        self.recording_box = QWidget()
        self.recording_box.setFixedHeight(36)
        recording_stack = QStackedLayout(self.recording_box)
        recording_stack.setContentsMargins(0, 0, 0, 0)
        recording_stack.addWidget(self.all_recordings_label)
        recording_stack.addWidget(self.recording_dropdown)
        form.addRow(QCoreApplication.translate("PhotoReferenceStatus", "Select recordings"), self.recording_box)
        layout.addLayout(form)

        photo_row = QHBoxLayout()
        photo_row.setContentsMargins(0, 4, 0, 0)
        photo_row.setSpacing(12)
        self.select_photos_button = QPushButton(QCoreApplication.translate("PhotoReferenceStatus", "Select reference images"))
        self.select_photos_button.setObjectName("aoiPhotoSelectButton")
        self.select_photos_button.setAutoDefault(False)
        self.select_photos_button.setToolTip(QCoreApplication.translate("PhotoReferenceStatus", "Several PNG/JPEG files allowed; duplicates are removed by content"))
        self.select_photos_button.clicked.connect(self._choose_photos)
        photo_row.addWidget(self.select_photos_button)
        self.photo_count_label = QLabel(QCoreApplication.translate("PhotoReferenceStatus", "No reference image selected"))
        self.photo_count_label.setObjectName("aoiPhotoCountLabel")
        photo_row.addWidget(self.photo_count_label, 1)
        layout.addLayout(photo_row)

        self.photo_hint_label = QLabel(
            QCoreApplication.translate(
                "PhotoReferenceStatus",
                "Choose several clear photos of the same object, taken from different angles and "
                "distances (PNG or JPEG). In the next step you mark the object in each photo with SAM2.",
            )
        )
        self.photo_hint_label.setObjectName("aoiPhotoHint")
        self.photo_hint_label.setWordWrap(True)
        layout.addWidget(self.photo_hint_label)

        self.photo_status_label = QLabel("")
        self.photo_status_label.setObjectName("aoiPhotoStatus")
        self.photo_status_label.setWordWrap(True)
        # Hidden while empty so it adds no blank row above the footer.
        self.photo_status_label.setVisible(False)
        # Any rounding slack goes below the last line, never between form rows.
        layout.addStretch(1)
        layout.addWidget(self.photo_status_label)

        # Footer bar (same look as the QML Dialog footer). No stretch above it:
        # the form's height follows its content (see _define_form_rect).
        footer_bar = QFrame()
        footer_bar.setObjectName("aoiPhotoFooter")
        actions = QHBoxLayout(footer_bar)
        actions.setContentsMargins(24, 11, 24, 11)
        actions.setSpacing(8)
        actions.addStretch(1)
        page_layout.addWidget(footer_bar)
        self.cancel_button = QPushButton(QCoreApplication.translate("PhotoReferenceStatus", "Cancel"))
        self.cancel_button.setObjectName("aoiPhotoCancelButton")
        self.cancel_button.setAutoDefault(False)
        self.cancel_button.clicked.connect(self._request_close)
        actions.addWidget(self.cancel_button)
        self.enter_edit_button = QPushButton(QCoreApplication.translate("PhotoReferenceStatus", "Edit AOI object"))
        self.enter_edit_button.setObjectName("aoiPhotoEnterEditButton")
        self.enter_edit_button.setAutoDefault(True)
        self.enter_edit_button.setEnabled(False)
        self.enter_edit_button.setToolTip(QCoreApplication.translate("PhotoReferenceStatus", "Available after selecting at least one decodable reference image"))
        self.enter_edit_button.clicked.connect(self._enter_edit_page)
        actions.addWidget(self.enter_edit_button)

        self._scope_changed(0)
        return page

    def _build_edit_page(self) -> QWidget:
        page = QWidget()
        page.setObjectName("aoiPhotoEditPage")
        page_layout = QVBoxLayout(page)
        page_layout.setContentsMargins(0, 0, 0, 0)
        page_layout.setSpacing(0)
        body_widget = QWidget()
        body_widget.setObjectName("aoiPhotoBody")
        layout = QVBoxLayout(body_widget)
        layout.setContentsMargins(24, 4, 24, 16)
        layout.setSpacing(10)
        page_layout.addWidget(body_widget, 1)

        self.phase_notice_label = QLabel(
            QCoreApplication.translate("PhotoReferenceStatus", "Mark the object on each photo, confirm its mask, then save the AOI.")
        )
        self.phase_notice_label.setObjectName("aoiPhotoPhaseNotice")
        self.phase_notice_label.setWordWrap(True)
        layout.addWidget(self.phase_notice_label)

        body = QHBoxLayout()
        body.setSpacing(12)
        body.addWidget(self._build_editor_area(), 4)
        body.addWidget(self._build_reference_rail(), 1)
        layout.addLayout(body, 1)

        self.confirm_progress_label = QLabel(QCoreApplication.translate("PhotoReferenceStatus", "Confirmed 0/0"))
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
        match_row.addWidget(QLabel(QCoreApplication.translate("PhotoReferenceStatus", "Matching:")))
        from PySide6.QtWidgets import QRadioButton

        self.existing_match_radio = QRadioButton(QCoreApplication.translate("PhotoReferenceStatus", "Existing matching (single reference)"))
        self.existing_match_radio.setChecked(True)
        self.yolo_match_radio = QRadioButton(
            QCoreApplication.translate("PhotoReferenceStatus", "Photo-trained YOLO")
            if PHOTO_YOLO_AVAILABLE
            else QCoreApplication.translate("PhotoReferenceStatus", "Photo-trained YOLO (not available yet)")
        )
        self.yolo_match_radio.setToolTip(
            QCoreApplication.translate(
                "PhotoReferenceStatus",
                "Saving does not train the model. Training starts before mapping, when you run the mapping.",
            )
            if PHOTO_YOLO_AVAILABLE
            else QCoreApplication.translate("PhotoReferenceStatus", "Training a small YOLO model from these photos is planned for a later version.")
        )
        self.yolo_match_radio.setEnabled(False)
        match_row.addWidget(self.existing_match_radio)
        match_row.addWidget(self.yolo_match_radio)
        match_row.addStretch(1)
        self.primary_photo_combo = QComboBox()
        self.primary_photo_combo.setToolTip(QCoreApplication.translate("PhotoReferenceStatus", "The single effective image when several reference images use existing matching"))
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

        footer_bar = QFrame()
        footer_bar.setObjectName("aoiPhotoFooter")
        footer = QHBoxLayout(footer_bar)
        footer.setContentsMargins(24, 11, 24, 11)
        footer.setSpacing(8)
        page_layout.addWidget(footer_bar)
        self.back_to_define_button = QPushButton(QCoreApplication.translate("PhotoReferenceStatus", "Back to Define"))
        self.back_to_define_button.setObjectName("aoiPhotoBackButton")
        self.back_to_define_button.setAutoDefault(False)
        self.back_to_define_button.clicked.connect(self._return_to_define_page)
        footer.addWidget(self.back_to_define_button)
        footer.addStretch(1)
        self.save_button = QPushButton(QCoreApplication.translate("PhotoReferenceStatus", "Save AOI"))
        self.save_button.setObjectName("aoiPhotoSaveButton")
        self.save_button.setAutoDefault(False)
        self.save_button.setEnabled(False)
        self.save_button.setToolTip(
            QCoreApplication.translate("PhotoReferenceStatus", "Available once all reference images are confirmed and the save backend is connected (not connected in stage 1)")
        )
        self.save_button.clicked.connect(self._request_save)
        footer.addWidget(self.save_button)
        return page

    def _build_editor_area(self) -> QWidget:
        area = QWidget()
        area.setObjectName("aoiPhotoEditorArea")
        layout = QVBoxLayout(area)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        self.photo_canvas = AoiPhotoCanvas()
        self.photo_canvas.set_placeholder_text(QCoreApplication.translate("PhotoReferenceStatus", "No reference image loaded"))
        self.photo_canvas.point_prompted.connect(self._on_canvas_point)
        layout.addWidget(self.photo_canvas, 1)

        self.canvas_status_label = QLabel(QCoreApplication.translate("PhotoReferenceStatus", "Select a reference image on the right to start editing"))
        self.canvas_status_label.setObjectName("aoiPhotoCanvasStatus")
        self.canvas_status_label.setWordWrap(True)
        layout.addWidget(self.canvas_status_label)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.activate_sam_button = QPushButton(QCoreApplication.translate("PhotoReferenceStatus", "Activate SAM"))
        self.activate_sam_button.setObjectName("aoiPhotoActivateSamButton")
        self.activate_sam_button.setCheckable(True)
        self.activate_sam_button.setAutoDefault(False)
        self.activate_sam_button.setToolTip(QCoreApplication.translate("PhotoReferenceStatus", "Turn on point prompts for the current image; click again to leave point mode without deleting results"))
        self.activate_sam_button.clicked.connect(self._toggle_sam_prompt)
        # Point prompts are switched on when the editor opens, so the toggle is
        # hidden; it stays as an object for the saving/animation lock lists.
        self.activate_sam_button.setVisible(False)
        actions.addWidget(self.activate_sam_button)
        self.reset_points_button = QPushButton(QCoreApplication.translate("PhotoReferenceStatus", "Reset points"))
        self.reset_points_button.setObjectName("aoiPhotoResetPointsButton")
        self.reset_points_button.setAutoDefault(False)
        self.reset_points_button.setToolTip(QCoreApplication.translate("PhotoReferenceStatus", "Clear the current image's prompt points and unconfirmed candidate mask"))
        self.reset_points_button.clicked.connect(self._reset_current_points)
        actions.addWidget(self.reset_points_button)
        self.confirm_button = QPushButton(QCoreApplication.translate("PhotoReferenceStatus", "Confirm"))
        self.confirm_button.setObjectName("aoiPhotoConfirmButton")
        self.confirm_button.setAutoDefault(False)
        self.confirm_button.setEnabled(False)
        self.confirm_button.setToolTip(QCoreApplication.translate("PhotoReferenceStatus", "Accept the current mask and open the next photo"))
        self.confirm_button.clicked.connect(self._confirm_current_photo)
        actions.addWidget(self.confirm_button)
        self.cancel_photo_button = QPushButton(QCoreApplication.translate("PhotoReferenceStatus", "Cancel"))
        self.cancel_photo_button.setObjectName("aoiPhotoCancelPhotoButton")
        self.cancel_photo_button.setAutoDefault(False)
        self.cancel_photo_button.setToolTip(QCoreApplication.translate("PhotoReferenceStatus", "Discard unconfirmed changes to the current image and restore the last confirmed version"))
        self.cancel_photo_button.clicked.connect(self._cancel_current_photo)
        actions.addWidget(self.cancel_photo_button)
        actions.addStretch(1)
        layout.addLayout(actions)
        return area

    def _build_reference_rail(self) -> QWidget:
        rail = QFrame()
        rail.setObjectName("aoiPhotoRail")
        self.reference_rail = rail
        rail.setMinimumWidth(208)
        rail.setMaximumWidth(280)
        rail_layout = QVBoxLayout(rail)
        rail_layout.setContentsMargins(8, 8, 8, 8)
        rail_layout.setSpacing(6)

        rail_title = QLabel(QCoreApplication.translate("PhotoReferenceStatus", "Reference images"))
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
        # Colours, radii and type come from the same design tokens as the QML
        # Dialog/Button/Input components, so this window matches the QML pages.
        chevron = (Path(__file__).resolve().parents[2] / "assets" / "chevron_down.svg").as_posix()
        self.setStyleSheet(apply_tokens(_DIALOG_QSS.replace("%CHEVRON%", chevron)))

    # ------------------------------------------------------------------
    # Definition-form behaviour
    # ------------------------------------------------------------------

    def _pick_color(self) -> None:
        curr_text = self.color_edit.text().strip()
        color = QColor(curr_text)
        if not color.isValid():
            color = QColor("#3B82F6")
        chosen = QColorDialog.getColor(color, self, QCoreApplication.translate("PhotoReferenceStatus", "Select AOI colour"))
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
            QCoreApplication.translate("PhotoReferenceStatus", "Select reference images (several allowed)"),
            "",
            QCoreApplication.translate("PhotoReferenceStatus", _PHOTO_NAME_FILTER),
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
                failed.append((name, QCoreApplication.translate("PhotoReferenceStatus", "Only PNG/JPEG are supported in this version")))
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
                failed.append((name, QCoreApplication.translate("PhotoReferenceStatus", "Cannot read the file: {error}").format(error=error)))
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
                    failed.append((name, QCoreApplication.translate("PhotoReferenceStatus", "An image side exceeds the {MAX_IMAGE_SIDE_PX} px limit").format(MAX_IMAGE_SIDE_PX=_MAX_IMAGE_SIDE_PX)))
                    continue
                if image.width() * image.height() > _MAX_IMAGE_PIXELS:
                    failed.append((name, QCoreApplication.translate("PhotoReferenceStatus", "The image has more pixels than the decoding limit")))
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
            self.photo_count_label.setText(QCoreApplication.translate("PhotoReferenceStatus", "No reference image selected"))
            self.photo_status_label.setText("")
        else:
            self.photo_count_label.setText(QCoreApplication.translate("PhotoReferenceStatus", "{count} reference image(s) selected").format(count=count))
            notes: list[str] = []
            if self._controller is not None and count and not self._failed_files:
                notes.append(QCoreApplication.translate("PhotoReferenceStatus", "Image size, EXIF orientation and duplicate content are checked in the background"))
            if self._skipped_duplicates:
                notes.append(QCoreApplication.translate("PhotoReferenceStatus", "Skipped {skipped_duplicates} duplicate image(s) by content").format(skipped_duplicates=self._skipped_duplicates))
            if self._failed_files:
                details = "；".join(f"{name}（{reason}）" for name, reason in self._failed_files[:3])
                more = "" if len(self._failed_files) <= 3 else QCoreApplication.translate("PhotoReferenceStatus", " and {failed_files} more").format(failed_files=len(self._failed_files))
                notes.append(QCoreApplication.translate("PhotoReferenceStatus", "Unusable: {details}{more}").format(details=details, more=more))
            self.photo_status_label.setText("；".join(notes))
        self.photo_status_label.setVisible(bool(self.photo_status_label.text()))
        self.enter_edit_button.setEnabled(count > 0)
        if self.stack.currentIndex() == 0 and not self._animating and self.isVisible():
            target = self._define_form_rect()
            if target.height() != self.height():
                self.setGeometry(target)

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
        self.header_title.setText(QCoreApplication.translate("PhotoReferenceStatus", "Photo AOI object editing"))
        if self._controller is not None:
            self._start_controller_session()
            self.photo_canvas.set_placeholder_text(QCoreApplication.translate("PhotoReferenceStatus", "Reading reference images in the background (normalizing EXIF orientation)…"))
        self._rebuild_rail()
        if self._controller is not None:
            self.activate_sam_button.setChecked(True)
            self._sam_prompt_active = True
            self.photo_canvas.set_prompt_enabled(True)
        first = self._items[0]
        self._select_reference(first.reference_draft_id)
        self.stack.setCurrentIndex(1)
        self._animate_geometry(self._editor_target_rect())
        self._refresh_editor_states()

    def _return_to_define_page(self) -> None:
        if self._animating:
            return
        self._tour.stop()
        self.activate_sam_button.setChecked(False)
        self._sam_prompt_active = False
        self.photo_canvas.set_prompt_enabled(False)
        self.header_title.setText(QCoreApplication.translate("PhotoReferenceStatus", "Add photo AOI"))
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
            QCoreApplication.translate("PhotoReferenceStatus", "Reading reference images in the background…") if target.image is None else QCoreApplication.translate("PhotoReferenceStatus", "No reference image loaded")
        )
        overlay = self._render_item_mask_overlay(target)
        self.photo_canvas.set_mask_overlay(overlay)
        for index in range(self.rail_rows_layout.count() - 1):
            widget = self.rail_rows_layout.itemAt(index).widget()
            if isinstance(widget, _PhotoRailRow):
                widget.set_selected(widget.reference_id == reference_id)
        self._refresh_editor_states()
        if self._sam_prompt_active and self._controller is not None:
            self.canvas_status_label.setText(self._photo_hint(target))

    def _photo_hint(self, item: PhotoDraftItem) -> str:
        if item.image is None:
            return QCoreApplication.translate("PhotoReferenceStatus", "Reading reference images in the background…")
        if item.status is PhotoReferenceStatus.CONFIRMED:
            return QCoreApplication.translate("PhotoReferenceStatus", "{file_name}: confirmed. Click the photo again only if you want to change the mask.").format(file_name=item.file_name)
        return QCoreApplication.translate("PhotoReferenceStatus", "{file_name}: left-click the object (right-click marks background), then click Confirm.").format(file_name=item.file_name)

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
                QCoreApplication.translate("PhotoReferenceStatus", "SAM2 is not connected (stage 1): clicks are only a prompt preview and produce no object mask.")
            )
        elif checked:
            self.canvas_status_label.setText(
                QCoreApplication.translate("PhotoReferenceStatus", "Point prompts on: left-click adds a target point, right-click adds an exclusion point; whether the model is available shows in the actual segmentation result.")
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
        if controller is None:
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
        self.confirm_progress_label.setText(QCoreApplication.translate("PhotoReferenceStatus", "Confirmed {confirmed}/{total}").format(confirmed=confirmed, total=total))
        if item is None:
            self.canvas_status_label.setText(QCoreApplication.translate("PhotoReferenceStatus", "Select a reference image on the right to start editing"))
        elif not self._sam_prompt_active:
            self.canvas_status_label.setText(
                QCoreApplication.translate("PhotoReferenceStatus", "Current: {file_name} ({width_px}×{height_px}) · status {display_text}").format(file_name=item.file_name, width_px=item.width_px, height_px=item.height_px, display_text=item.status.display_text)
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
        self._set_saving_overlay(saving)
        if self._controller is not None:
            self.save_button.setEnabled(bool(all_confirmed and not saving))
            self.save_button.setText(QCoreApplication.translate("PhotoReferenceStatus", "Saving…") if saving else QCoreApplication.translate("PhotoReferenceStatus", "Save AOI"))
            self.save_button.setToolTip(QCoreApplication.translate("PhotoReferenceStatus", "Saving the confirmed reference photos to the AOI library.") if saving else QCoreApplication.translate("PhotoReferenceStatus", "Confirm the masks of all reference photos, then save to the AOI library."))
            self.phase_notice_label.setVisible(saving or not all_confirmed)
            self.phase_notice_label.setText(QCoreApplication.translate("PhotoReferenceStatus", "Saving the confirmed reference photo masks; do not close the window.") if saving else self._phase2_notice())
            if self._match_panel is not None:
                self._match_panel.setVisible(all_confirmed)
                if all_confirmed and not saving:
                    self._refresh_match_panel()
        else:
            self.save_button.setEnabled(
                bool(self._phase1_backend_attached and all_confirmed)
            )

    def _set_saving_overlay(self, saving: bool) -> None:
        """Saving: dim the main window and the dialog, orbit in the dialog's centre."""
        if saving:
            if not self._saving_overlay.isVisible():
                self._saving_overlay.show_busy(
                    QCoreApplication.translate("PhotoReferenceStatus", "Saving…")
                )
            host = self._main_window()
            if host is not None and self._main_window_scrim is None:
                self._main_window_scrim = BusyOverlay(host, show_loader=False)
                self._main_window_scrim.show_busy()
            return
        self._saving_overlay.hide()
        self._remove_main_window_scrim()

    def _main_window(self) -> QWidget | None:
        parent = self.parentWidget()
        return parent.window() if parent is not None else None

    def _remove_main_window_scrim(self) -> None:
        scrim = self._main_window_scrim
        self._main_window_scrim = None
        if scrim is None:
            return
        try:
            parent = scrim.parentWidget()
            if parent is not None:
                parent.removeEventFilter(scrim)
            scrim.hide()
            scrim.deleteLater()
        except RuntimeError:
            pass

    def hideEvent(self, event) -> None:  # noqa: N802 - Qt override
        self._remove_main_window_scrim()
        super().hideEvent(event)

    # ------------------------------------------------------------------
    # Moving the frameless dialog by its header
    # ------------------------------------------------------------------

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802 - Qt override
        if watched in (self._header_widget, self.header_title):
            kind = event.type()
            if kind == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
                if self._animating or self._saving_overlay.isVisible():
                    return True
                self._user_moved = True
                handle = self.windowHandle()
                if handle is not None and handle.startSystemMove():
                    return True
                self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
                return True
            if kind == QEvent.Type.MouseMove and self._drag_offset is not None:
                self.move(event.globalPosition().toPoint() - self._drag_offset)
                return True
            if kind == QEvent.Type.MouseButtonRelease and self._drag_offset is not None:
                self._drag_offset = None
                return True
        return super().eventFilter(watched, event)

    def _placement_center(self) -> QPoint:
        """Centre for a resize: the dialog's own once dragged, else the main window's."""
        if self._user_moved and self.isVisible():
            return self.geometry().center()
        return self._parent_window_rect().center()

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
        # Shown while some photos are still unconfirmed (see _refresh_editor_states).
        return QCoreApplication.translate(
            "PhotoReferenceStatus",
            "1. Left-click the object in the photo (right-click marks background).  "
            "2. When the mask covers the object, click Confirm; the next photo opens.  "
            "3. When every photo is confirmed, click Save AOI.",
        )

    def _recovery_context(self) -> dict[str, Any]:
        context = self._controller_context
        available = context.get("available_recording_ids")
        if available is None:
            available = tuple(
                rec_id for rec_id in (_recording_id_of(item) for item in self._recordings) if rec_id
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
            box.setWindowTitle(QCoreApplication.translate("PhotoReferenceStatus", "Photo AOI draft found"))
            box.setText(QCoreApplication.translate("PhotoReferenceStatus", "Found a recoverable draft of “{name}” with {count} reference image(s).").format(name=name, count=count))
            box.setInformativeText(QCoreApplication.translate("PhotoReferenceStatus", "Restore it with the current project, analysis source and recording context?"))
            restore = box.addButton(QCoreApplication.translate("PhotoReferenceStatus", "Restore draft"), QMessageBox.ButtonRole.AcceptRole)
            skip = box.addButton(QCoreApplication.translate("PhotoReferenceStatus", "Not now"), QMessageBox.ButtonRole.RejectRole)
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
            f"background-color: {session.color_hex}; border: 1px solid {_BORDER_STRONG};"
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
            1
            for _name, reason in failures
            # the controller's duplicate reason, in either UI language
            if "重复" in str(reason) or "duplicate" in str(reason).casefold()
        )
        notes = "；".join(f"{name}（{reason}）" for name, reason in failures[:3])
        self.photo_count_label.setText(QCoreApplication.translate("PhotoReferenceStatus", "{items} reference image(s) selected").format(items=len(items)))
        self.photo_status_label.setText(notes)
        if notes:
            self.canvas_status_label.setText(QCoreApplication.translate("PhotoReferenceStatus", "Some reference images cannot be used: {notes}").format(notes=notes))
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
                self.canvas_status_label.setText(QCoreApplication.translate("PhotoReferenceStatus", "SAM2 is segmenting…"))
            elif item.status is PhotoReferenceStatus.VALIDATING:
                self.canvas_status_label.setText(QCoreApplication.translate("PhotoReferenceStatus", "Checking mask size, area and connected regions in the background…"))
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
                    QCoreApplication.translate("PhotoReferenceStatus", "SAM2 returned a candidate mask: check its extent, then click “Confirm”.")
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
            self._advance_after_confirm(reference_id)
        self._refresh_editor_states()

    def _advance_after_confirm(self, reference_id: str) -> None:
        """Open the next photo that still needs a mask, or say that all are done."""
        ids = [entry.reference_draft_id for entry in self._items]
        if reference_id not in ids:
            return
        start = ids.index(reference_id)
        ordered = self._items[start + 1:] + self._items[:start]
        following = next(
            (entry for entry in ordered if entry.status is not PhotoReferenceStatus.CONFIRMED),
            None,
        )
        if following is not None:
            self._select_reference(following.reference_draft_id)
            return
        self.canvas_status_label.setText(
            QCoreApplication.translate("PhotoReferenceStatus", "All photos are confirmed. Choose how the AOI is matched below, then click Save AOI.")
        )

    def _on_confirm_progress(self, confirmed: int, total: int) -> None:
        self.confirm_progress_label.setText(QCoreApplication.translate("PhotoReferenceStatus", "Confirmed {confirmed}/{total}").format(confirmed=confirmed, total=total))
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
        if self._saving_overlay.isVisible():
            # A failed save leaves SAVING; drop the overlay so the error is readable.
            self._refresh_editor_states()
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
        primary_index = combo.findData(primary_id) if primary_id else (0 if confirmed else -1)
        combo.setCurrentIndex(primary_index)
        needs_primary = bool(rules.get("existing_requires_primary"))
        if session is not None and session.match_mode is not None:
            selected_mode = session.match_mode.value
        else:
            # A session that has not chosen a mode gets the default for these photos.
            # A restored or user-selected mode lives in the session and is kept on refreshes.
            selected_mode = default_match_mode(len(confirmed)).value
        if session is not None:
            self.existing_match_radio.blockSignals(True)
            self.yolo_match_radio.blockSignals(True)
            self.existing_match_radio.setChecked(selected_mode == "EXISTING_REFERENCE")
            self.yolo_match_radio.setChecked(selected_mode == "YOLO_MODEL")
            self.existing_match_radio.blockSignals(False)
            self.yolo_match_radio.blockSignals(False)
        combo.blockSignals(False)
        # The main-photo choice only matters for reference matching.
        combo.setVisible(needs_primary and selected_mode == "EXISTING_REFERENCE")
        single_photo = len(confirmed) == 1
        yolo_allowed = bool(rules.get("allow_yolo_training"))
        self.yolo_match_radio.setEnabled(yolo_allowed)
        if PHOTO_YOLO_AVAILABLE and yolo_allowed and selected_mode == "YOLO_MODEL":
            hint = QCoreApplication.translate(
                "PhotoReferenceStatus",
                "Saving does not train the model. Training starts before mapping. Photos taken from more different angles and under more lighting help the model.",
            )
        elif selected_mode == "YOLO_MODEL":
            # A draft from an earlier version: keep its choice until the user changes it.
            hint = QCoreApplication.translate("PhotoReferenceStatus", "This draft uses photo-trained YOLO, which is not available yet. Choose existing matching and check the main photo before saving.")
        elif single_photo:
            hint = QCoreApplication.translate("PhotoReferenceStatus", "Only one confirmed image: the existing single-reference matching is kept.")
        else:
            hint = QCoreApplication.translate("PhotoReferenceStatus", "{confirmed} images confirmed. Matching uses only the main photo selected here; the others are just saved.").format(confirmed=len(confirmed))
        self.match_hint_label.setText(hint)
        self._match_refreshing = False
        self._apply_match_mode()

    def _on_match_mode_changed(self, *_args: Any) -> None:
        self._apply_match_mode()

    def _apply_match_mode(self) -> None:
        controller = self._controller
        if controller is None or not self._match_panel.isVisible():
            return
        mode = (
            PhotoMatchMode.YOLO_MODEL
            if self.yolo_match_radio.isChecked()
            else PhotoMatchMode.EXISTING_REFERENCE
        )
        primary = self.primary_photo_combo.currentData()
        # The main-photo choice is hidden under YOLO, but reference matching still needs it.
        needs_primary = bool(controller.match_rules().get("existing_requires_primary"))
        if mode is PhotoMatchMode.EXISTING_REFERENCE and needs_primary:
            if primary is None:
                return
        session = controller.session
        if (
            session is not None
            and session.match_mode is mode
            and session.primary_reference_id == (primary if mode is PhotoMatchMode.EXISTING_REFERENCE and needs_primary else None)
        ):
            return
        previous_mode = session.match_mode if session is not None else None
        if mode is PhotoMatchMode.EXISTING_REFERENCE and needs_primary:
            controller.set_match_mode(mode, primary)
        else:
            controller.set_match_mode(mode)
        if session is not None and session.match_mode is not previous_mode:
            self._refresh_match_panel()  # the hint depends on the mode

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
        # Measure the define page alone: QStackedLayout's height-for-width
        # takes the tallest page, which would be the (hidden) editor.
        page_layout = self.stack.widget(0).layout()
        page_layout.activate()
        inner_width = content_width - 2  # card border
        page_height = (
            page_layout.totalHeightForWidth(inner_width)
            if page_layout.hasHeightForWidth()
            else page_layout.totalSizeHint().height()
        )
        natural_height = self._header_widget.sizeHint().height() + page_height + 2
        content_height = min(
            natural_height,
            max(320, available.height() - 2 * _SHADOW_GUTTER),
        )
        width = content_width + 2 * _SHADOW_GUTTER
        height = content_height + 2 * _SHADOW_GUTTER
        center = self._placement_center()
        x = center.x() - width // 2
        y = center.y() - height // 2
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
        center = self._placement_center()
        x = center.x() - width // 2
        y = center.y() - height // 2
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
        if self._tour.is_active():
            self._tour.relayout()
        elif self.stack.currentIndex() == 1:
            self._schedule_tour("photo-aoi-edit")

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
            self.back_to_define_button.setEnabled(True)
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
            self.canvas_status_label.setText(QCoreApplication.translate("PhotoReferenceStatus", "Saving; wait until it finishes before closing."))
            self.phase_notice_label.setVisible(True)
            self.phase_notice_label.setText(QCoreApplication.translate("PhotoReferenceStatus", "Saving the confirmed reference photo masks; do not close the window."))
            return
        if self._has_unsaved_changes():
            box = QMessageBox(self)
            box.setWindowTitle(QCoreApplication.translate("PhotoReferenceStatus", "Close photo AOI editing"))
            box.setText(QCoreApplication.translate("PhotoReferenceStatus", "The current photo edit has unsaved changes."))
            keep_editing = box.addButton(QCoreApplication.translate("PhotoReferenceStatus", "Keep editing"), QMessageBox.ButtonRole.RejectRole)
            if self._controller is not None:
                box.setInformativeText(
                    QCoreApplication.translate("PhotoReferenceStatus", "Keeping the draft first writes the latest atomic checkpoint; discarding deletes the current photo edit draft.")
                )
                keep_draft = box.addButton(QCoreApplication.translate("PhotoReferenceStatus", "Keep draft and close"), QMessageBox.ButtonRole.AcceptRole)
                discard = box.addButton(QCoreApplication.translate("PhotoReferenceStatus", "Discard draft and close"), QMessageBox.ButtonRole.DestructiveRole)
            else:
                box.setInformativeText(
                    QCoreApplication.translate("PhotoReferenceStatus", "Discarding closes directly without creating a half-finished AOI. (Keeping drafts will be added in a later stage)")
                )
                keep_draft = None
                discard = box.addButton(QCoreApplication.translate("PhotoReferenceStatus", "Discard changes and close"), QMessageBox.ButtonRole.DestructiveRole)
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
            self.canvas_status_label.setText(QCoreApplication.translate("PhotoReferenceStatus", "Cannot start saving the photo draft. Check the project folder and try again."))
            return
        self._pending_close_action = "keep"
        self._pending_close_draft_id = session.draft_id
        self._pending_close_checkpoint_token = request_token
        self.canvas_status_label.setText(QCoreApplication.translate("PhotoReferenceStatus", "Saving the latest photo draft…"))
        self.setEnabled(False)

    def _begin_discard_draft_close(self) -> None:
        controller = self._controller
        if controller is None:
            self._finish_close()
            return
        draft_id = controller.discard_draft_checkpoint()
        if draft_id is None:
            self.canvas_status_label.setText(QCoreApplication.translate("PhotoReferenceStatus", "Cannot locate the current photo draft. Try again or keep the draft."))
            return
        self._pending_close_action = "discard"
        self._pending_close_draft_id = draft_id
        self.canvas_status_label.setText(QCoreApplication.translate("PhotoReferenceStatus", "Deleting the current photo draft…"))
        self.setEnabled(False)

    def _finish_close(self) -> None:
        self._tour.stop()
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
    # Step tours
    # ------------------------------------------------------------------

    def set_onboarding_store(self, store: Any) -> None:
        """Use the shell tours' store: tours open on their own and honour its choices."""
        self._onboarding_store = store

    def showEvent(self, event) -> None:  # noqa: N802 - Qt override
        super().showEvent(event)
        if self.stack.currentIndex() == 0:
            self._schedule_tour("photo-aoi-define")

    def _tour_anchor(self, name: str) -> QWidget | None:
        widget = getattr(self, name, None)
        return widget if isinstance(widget, QWidget) else None

    def _current_tour_key(self) -> str:
        return "photo-aoi-edit" if self.stack.currentIndex() == 1 else "photo-aoi-define"

    def _schedule_tour(self, page_key: str) -> None:
        store = self._onboarding_store
        guide = PHOTO_AOI_GUIDES.get(page_key)
        if store is None or guide is None or page_key in _TOURS_SHOWN_THIS_RUN:
            return
        try:
            if store.is_all_disabled() or store.is_dismissed(page_key, guide.version):
                return
        except Exception:
            return
        self._tour_attempts = 0
        QTimer.singleShot(_TOUR_DELAY_MS, self, lambda key=page_key: self._open_scheduled_tour(key))

    def _open_scheduled_tour(self, page_key: str) -> None:
        if (
            not self.isVisible()
            or self._tour.is_active()
            or self._current_tour_key() != page_key
            or page_key in _TOURS_SHOWN_THIS_RUN
            or self._close_authorized
        ):
            return
        if self._animating or self._recovery_prompt_open:
            # The window is still moving, or the draft-recovery question is up.
            self._tour_attempts += 1
            if self._tour_attempts < _TOUR_MAX_ATTEMPTS:
                QTimer.singleShot(_TOUR_DELAY_MS, self, lambda key=page_key: self._open_scheduled_tour(key))
            return
        self._start_tour(page_key)

    def _start_tour(self, page_key: str) -> None:
        guide = PHOTO_AOI_GUIDES.get(page_key)
        if guide is None:
            return
        _TOURS_SHOWN_THIS_RUN.add(page_key)
        self._tour.start(guide)

    def _replay_tour(self) -> None:
        if self._animating:
            return
        self._start_tour(self._current_tour_key())

    def _on_tour_finished(self, page_key: str, dont_show_again: bool) -> None:
        store = self._onboarding_store
        guide = PHOTO_AOI_GUIDES.get(page_key)
        if dont_show_again and store is not None and guide is not None:
            try:
                store.set_dismissed(page_key, guide.version)
            except Exception:
                pass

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
