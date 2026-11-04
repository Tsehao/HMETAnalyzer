"""Interactive, aspect-preserving canvas for AOI frame prompts and masks."""

from __future__ import annotations

from typing import Any, Sequence

import numpy as np
from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QCursor, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QSizePolicy, QWidget

from hmet_analyzer.application.dto.sync_preview import DecodedVideoFrame
from hmet_analyzer.infrastructure.observability.review_playback_perf import (
    ReviewPlaybackMetrics,
)

class _BoldCrosshairCursor(QCursor):
    def shape(self) -> Qt.CursorShape:
        return Qt.CursorShape.CrossCursor


_BOLD_CROSSHAIR_CURSOR: _BoldCrosshairCursor | None = None


def _get_bold_crosshair_cursor() -> _BoldCrosshairCursor:
    """Construct a high-visibility, bold crosshair cursor.

    On Windows desktop, standard Qt.CursorShape.CrossCursor is a 1-pixel hairline
    that is difficult to see against video backgrounds. This cursor provides
    a bold 3px dark outer stroke with a bright white inner crosshair for maximum
    contrast and precision targeting.
    """
    global _BOLD_CROSSHAIR_CURSOR
    if _BOLD_CROSSHAIR_CURSOR is not None:
        return _BOLD_CROSSHAIR_CURSOR

    size = 33
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)

    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)

    mid = 16
    # Outer dark stroke for contrast against light frames (3px wide)
    pen_dark = QPen(QColor(0, 0, 0, 220), 3)
    painter.setPen(pen_dark)
    painter.drawLine(mid, 3, mid, 29)
    painter.drawLine(3, mid, 29, mid)

    # Inner bright white stroke for contrast against dark frames (1px wide)
    pen_light = QPen(QColor(255, 255, 255, 255), 1)
    painter.setPen(pen_light)
    painter.drawLine(mid, 4, mid, 28)
    painter.drawLine(4, mid, 28, mid)

    # Center blue precision accent
    painter.setPen(QPen(QColor(37, 99, 235), 1))
    painter.drawPoint(mid, mid)

    painter.end()

    _BOLD_CROSSHAIR_CURSOR = QCursor(pixmap, mid, mid)
    return _BOLD_CROSSHAIR_CURSOR


class AoiFrameCanvas(QWidget):
    point_clicked = Signal(float, float)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumSize(320, 220)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setObjectName("aoiFrameCanvas")
        self.setMouseTracking(True)
        self._frame: DecodedVideoFrame | None = None
        self._pixmap: QPixmap | None = None
        # Keep the same detached-image compatibility surface as VideoSurface
        # so pages can consume either a raw decoded frame or a presentation
        # DTO without replacing the AOI renderer.
        self._current_image: QImage | None = None
        self._placeholder_text = "No frame loaded"
        self._mask: list[list[int]] | None = None
        self._mask_width = 0
        self._mask_height = 0
        self._points: tuple[tuple[float, float], ...] = ()
        self._prompt_enabled = False
        self._image_rect = None
        self._mapping_masks: tuple[Any, ...] = ()
        # Frame-local overlays are only paintable when this identity matches
        # the decoded frame.  This keeps a late async response from painting
        # an old mask over a new video frame while allowing a cached payload
        # to be installed atomically in the same Qt turn as the frame.
        self._overlay_frame_index: int | None = None
        # Mapping masks arrive with each decoded Review frame.  Keep their
        # source DTOs for the public API, but prepare the expensive pixel
        # images and label anchors once when the payload changes.  Rendering
        # them inside paintEvent caused a full RLE decode plus a Python
        # setPixelColor loop on every repaint (including repaints triggered by
        # unrelated controls).
        self._mapping_overlay_images: tuple[QImage, ...] = ()
        self._mapping_label_anchors: tuple[tuple[float, float, str], ...] = ()
        self._mapping_overlay_cache: dict[
            tuple[object, ...], tuple[tuple[QImage, ...], tuple[tuple[float, float, str], ...]]
        ] = {}
        self._mapping_frame_states: tuple[Any, ...] = ()
        self._mapping_annotations: tuple[Any, ...] = ()
        self._semantic_annotations: tuple[Any, ...] = ()
        # Generic AOI Define integrations may opt into semantic annotation
        # text.  Review sets this policy to false while retaining the DTOs in
        # page-level state for persistence/audit; semantic text must never
        # leak onto the Review video surface.
        self._semantic_overlay_allowed = True
        self._show_semantic_overlay = False
        self._show_mapping_mask = True
        self._show_aoi_labels = True
        self._show_gaze = True
        self._show_events = True
        self._mask_opacity = 0.45
        self._gaze_overlay: tuple[float, float, bool] | None = None
        self._gaze_candidate_available = False
        self._gaze_manual_review_required = False
        self._gaze_evidence_backed: bool | None = None
        self._gaze_mapping_valid: bool | None = None
        self._gaze_review_reason: str | None = None
        self._gaze_trail: tuple[tuple[float, float, bool], ...] = ()
        self._show_gaze_trail = True
        self._event_overlay: str | None = None
        self._batching_update = False
        # Disabled by default.  When HMET_REVIEW_PERF=1 is set this records
        # bounded timing buckets without ever serializing pixels or masks.
        self._perf = ReviewPlaybackMetrics("aoi_frame_canvas")

    def _request_update(self) -> None:
        if not self._batching_update:
            self.update()

    @property
    def image_rect(self):
        return self._image_rect

    @property
    def mask(self):
        return self._mask

    @property
    def current_frame(self) -> DecodedVideoFrame | None:
        return self._frame

    def clear_frame(self) -> None:
        """Remove the current frame before a new recording is loaded."""
        self._frame = None
        self._pixmap = None
        self._current_image = None
        self._image_rect = None
        self.clear_overlay()
        self.updateGeometry()
        self.update()

    def set_placeholder_text(self, text: str) -> None:
        """Set the message shown while no decoded frame is available."""
        self._placeholder_text = str(text)
        self.update()

    @property
    def prompt_enabled(self) -> bool:
        return self._prompt_enabled

    @property
    def mapping_masks(self) -> tuple[Any, ...]:
        return self._mapping_masks

    @property
    def mapping_frame_states(self) -> tuple[Any, ...]:
        """Return canonical state rows for the currently displayed frame."""
        return self._mapping_frame_states

    @property
    def mapping_annotations(self) -> tuple[Any, ...]:
        """Return Review callouts for fixation-level mapping results."""
        return self._mapping_annotations

    @property
    def semantic_annotations(self) -> tuple[Any, ...]:
        return self._semantic_annotations

    @property
    def mapping_mask_visible(self) -> bool:
        return self._show_mapping_mask

    @property
    def aoi_labels_visible(self) -> bool:
        return self._show_aoi_labels

    @property
    def gaze_overlay_visible(self) -> bool:
        return self._show_gaze

    @property
    def event_overlay_visible(self) -> bool:
        return self._show_events

    def set_frame(self, frame: DecodedVideoFrame) -> None:
        presentation_started = self._perf.begin()
        previous_frame = self._frame
        if previous_frame is not None and (
            previous_frame.frame_index != frame.frame_index
            or previous_frame.generation != frame.generation
        ):
            # A new frame invalidates all frame-local overlays.  Clear the
            # state without scheduling an intermediate repaint; callers apply
            # the current frame's overlays immediately after this method.
            self._clear_overlay_state()
        self._frame = frame
        geometry_changed = (
            previous_frame is None
            or previous_frame.width_px != frame.width_px
            or previous_frame.height_px != frame.height_px
            or previous_frame.bytes_per_line != frame.bytes_per_line
        )
        image = QImage(
            frame.bgra_bytes,
            frame.width_px,
            frame.height_px,
            frame.bytes_per_line,
            QImage.Format.Format_ARGB32,
        )
        # ``frame`` is retained by ``self._frame``, so the immutable decoder
        # buffer remains alive for the lifetime of this detached QImage.  The
        # previous deep copy doubled memory bandwidth for every playback
        # frame before QPixmap conversion.
        self._current_image = image
        pixmap_started = self._perf.begin()
        self._pixmap = QPixmap.fromImage(self._current_image)
        self._perf.end(
            "frame_pixmap_conversion_ms",
            pixmap_started,
            details={
                "width": int(frame.width_px),
                "height": int(frame.height_px),
            },
        )
        # The frame dimensions are stable during playback.  Re-emitting a
        # layout request for every frame needlessly competes with the pause
        # button event in the GUI thread; only request relayout for a source
        # geometry change.
        if geometry_changed:
            self.updateGeometry()
        self._request_update()
        self._perf.end(
            "frame_presentation_ms",
            presentation_started,
            details={
                "width": int(frame.width_px),
                "height": int(frame.height_px),
            },
        )

    def present_frame(self, presentation: Any) -> None:
        """Accept a page presentation DTO through the shared player port."""
        self._batching_update = True
        try:
            frame = getattr(presentation, "frame", None)
            if isinstance(frame, DecodedVideoFrame):
                self.set_frame(frame)
            sample = getattr(presentation, "primary_sample", None)
            self.set_gaze_overlay(
                getattr(sample, "gaze_x", None),
                getattr(sample, "gaze_y", None),
                bool(getattr(sample, "gaze_valid", True)),
                candidate_available=bool(
                    getattr(sample, "candidate_available", False)
                    or (
                        getattr(sample, "gaze_x", None) is not None
                        and getattr(sample, "gaze_y", None) is not None
                    )
                ),
                mapping_valid=getattr(sample, "mapping_valid", None),
                manual_review_required=bool(
                    getattr(sample, "manual_review_required", False)
                ),
                evidence_backed=getattr(sample, "evidence_backed", None),
                review_reason=getattr(sample, "mapping_reason", None),
            )
            trail = getattr(presentation, "trail_samples", ())
            self.set_gaze_trail(
                tuple(
                    (
                        getattr(item, "gaze_x", None),
                        getattr(item, "gaze_y", None),
                        bool(getattr(item, "gaze_valid", True)),
                    )
                    for item in trail
                    if getattr(item, "gaze_x", None) is not None and getattr(item, "gaze_y", None) is not None
                )
            )
            event = getattr(presentation, "event_label", None) or getattr(sample, "event_type", None)
            self.set_event_overlay(event)
            self.set_mapping_masks(getattr(presentation, "mapping_masks", ()))
            self.set_mapping_frame_states(
                getattr(presentation, "mapping_frame_states", ())
                or getattr(presentation, "frame_states", ())
            )
            self.set_semantic_annotations(getattr(presentation, "semantic_annotations", ()))
        finally:
            self._batching_update = False
        self.update()

    def hasHeightForWidth(self) -> bool:  # noqa: N802
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802
        if self._frame is None or self._frame.width_px <= 0:
            return max(220, round(width * 9 / 16))
        return max(220, round(width * self._frame.height_px / self._frame.width_px))

    def sizeHint(self) -> QSize:  # noqa: N802
        if self._frame is None or self._frame.width_px <= 0:
            return QSize(960, 540)
        return QSize(960, self.heightForWidth(960))

    def set_mask(self, mask_rle: str | None, mask_width: int, mask_height: int) -> None:
        self._mask_width = int(mask_width)
        self._mask_height = int(mask_height)
        self._mask = self._decode_rle(mask_rle, self._mask_width, self._mask_height)
        self._request_update()

    def set_mapping_masks(self, masks: Sequence[Any]) -> None:
        """Set immutable version masks for the current frame."""
        next_masks = tuple(masks)
        if next_masks == self._mapping_masks and (
            not next_masks or not self._show_mapping_mask or self._mapping_overlay_images
        ):
            return
        self._mapping_masks = next_masks
        self._overlay_frame_index = (
            int(self._frame.frame_index) if self._frame is not None else None
        )
        if self._show_mapping_mask:
            self._prepare_mapping_overlays()
        else:
            self._mapping_overlay_images = ()
            self._mapping_label_anchors = ()
        self._request_update()

    def set_mapping_frame_states(self, states: Sequence[Any]) -> None:
        """Set frame diagnostics without using confidence to hide a mask."""
        next_states = tuple(states or ())
        if next_states != self._mapping_frame_states:
            self._mapping_frame_states = next_states
            self._overlay_frame_index = (
                int(self._frame.frame_index) if self._frame is not None else None
            )
            self._request_update()

    def set_mapping_annotations(self, annotations: Sequence[Any]) -> None:
        """Set fixation-level AOI/match callouts beside their gaze positions."""
        next_annotations = tuple(annotations or ())
        if next_annotations != self._mapping_annotations:
            self._mapping_annotations = next_annotations
            self._overlay_frame_index = (
                int(self._frame.frame_index) if self._frame is not None else None
            )
            self._request_update()

    def set_semantic_annotations(self, annotations: Sequence[Any]) -> None:
        next_annotations = tuple(annotations)
        if next_annotations != self._semantic_annotations:
            self._semantic_annotations = next_annotations
            self._overlay_frame_index = (
                int(self._frame.frame_index) if self._frame is not None else None
            )
            self._request_update()

    @property
    def frame_overlay_current(self) -> bool:
        """Whether frame-local mapping/annotation state belongs to the frame."""
        return self._frame is not None and self._overlay_frame_index == int(
            self._frame.frame_index
        )

    def set_show_semantic_overlay(self, visible: bool) -> None:
        visible = bool(visible) and self._semantic_overlay_allowed
        if visible != self._show_semantic_overlay:
            self._show_semantic_overlay = visible
            self._request_update()

    @property
    def semantic_overlay_allowed(self) -> bool:
        return self._semantic_overlay_allowed

    def set_semantic_overlay_allowed(self, allowed: bool) -> None:
        """Set the presentation policy without discarding semantic DTOs."""
        next_allowed = bool(allowed)
        changed = next_allowed != self._semantic_overlay_allowed
        self._semantic_overlay_allowed = next_allowed
        if not next_allowed and self._show_semantic_overlay:
            self._show_semantic_overlay = False
            changed = True
        if changed:
            self._request_update()

    def set_overlay_options(
        self,
        *,
        show_mapping_mask: bool,
        show_aoi_labels: bool,
        show_gaze: bool,
        show_events: bool,
        mask_opacity: float,
    ) -> None:
        """Apply independent Review overlay visibility without changing the frame."""
        previous_show_mapping = self._show_mapping_mask
        previous_opacity = self._mask_opacity
        next_show_mapping = bool(show_mapping_mask)
        next_show_aoi_labels = bool(show_aoi_labels)
        next_show_gaze = bool(show_gaze)
        next_show_events = bool(show_events)
        next_opacity = max(0.0, min(1.0, float(mask_opacity)))
        changed = (
            next_show_mapping != self._show_mapping_mask
            or next_show_aoi_labels != self._show_aoi_labels
            or next_show_gaze != self._show_gaze
            or next_show_events != self._show_events
            or next_opacity != self._mask_opacity
        )
        self._show_mapping_mask = next_show_mapping
        self._show_aoi_labels = next_show_aoi_labels
        self._show_gaze = next_show_gaze
        self._show_events = next_show_events
        self._mask_opacity = next_opacity
        if self._show_mapping_mask and (
            not previous_show_mapping
            or self._mask_opacity != previous_opacity
        ):
            self._prepare_mapping_overlays()
        elif not self._show_mapping_mask:
            self._mapping_overlay_images = ()
            self._mapping_label_anchors = ()
        if changed:
            self._request_update()

    def set_gaze_overlay(
        self,
        x_px: float | None,
        y_px: float | None,
        valid: bool = True,
        *,
        candidate_available: bool | None = None,
        mapping_valid: bool | None = None,
        manual_review_required: bool = False,
        evidence_backed: bool | None = None,
        review_reason: str | None = None,
    ) -> None:
        try:
            x_value = float(x_px) if x_px is not None else None
            y_value = float(y_px) if y_px is not None else None
        except (TypeError, ValueError):
            x_value = y_value = None
        has_finite_coords = bool(
            x_value is not None
            and y_value is not None
            and np.isfinite(x_value)
            and np.isfinite(y_value)
        )
        candidate = (
            has_finite_coords
            if candidate_available is None
            else bool(candidate_available) and has_finite_coords
        )
        next_overlay = (x_value, y_value, bool(valid)) if candidate else None
        next_provenance = (
            candidate,
            bool(manual_review_required),
            evidence_backed,
            mapping_valid,
            str(review_reason).strip() if review_reason else None,
        )
        previous_provenance = (
            self._gaze_candidate_available,
            self._gaze_manual_review_required,
            self._gaze_evidence_backed,
            self._gaze_mapping_valid,
            self._gaze_review_reason,
        )
        if next_overlay != self._gaze_overlay or next_provenance != previous_provenance:
            self._gaze_overlay = next_overlay
            (
                self._gaze_candidate_available,
                self._gaze_manual_review_required,
                self._gaze_evidence_backed,
                self._gaze_mapping_valid,
                self._gaze_review_reason,
            ) = next_provenance
            tooltip_parts = []
            if candidate:
                tooltip_parts.append("注视映射候选")
                if manual_review_required:
                    tooltip_parts.append("需人工复核")
                if mapping_valid is False:
                    tooltip_parts.append("映射有效性：未通过")
                if evidence_backed is False:
                    tooltip_parts.append("证据支持：否")
                if review_reason:
                    tooltip_parts.append(str(review_reason))
            self.setToolTip(" · ".join(tooltip_parts))
            self._request_update()

    def set_event_overlay(self, label: str | None) -> None:
        next_label = label.strip() if label and label.strip() else None
        if next_label != self._event_overlay:
            self._event_overlay = next_label
            self._request_update()

    def set_gaze_trail(self, points: Sequence[Any]) -> None:
        normalized: list[tuple[float, float, bool]] = []
        for point in points:
            try:
                if hasattr(point, "gaze_x"):
                    x_px = getattr(point, "gaze_x")
                    y_px = getattr(point, "gaze_y")
                    valid = getattr(point, "gaze_valid", True)
                else:
                    x_px, y_px, *rest = point
                    valid = rest[0] if rest else True
                if x_px is None or y_px is None:
                    continue
                normalized.append((float(x_px), float(y_px), bool(valid)))
            except (TypeError, ValueError):
                continue
        next_trail = tuple(normalized[-120:])
        if next_trail != self._gaze_trail:
            self._gaze_trail = next_trail
            self._request_update()

    def set_show_gaze_trail(self, visible: bool) -> None:
        value = bool(visible)
        if value != self._show_gaze_trail:
            self._show_gaze_trail = value
            self.update()

    def set_points(self, points: Sequence[tuple[float, float]]) -> None:
        self._points = tuple((float(x), float(y)) for x, y in points)
        self.update()

    def set_prompt_enabled(self, enabled: bool) -> None:
        self._prompt_enabled = bool(enabled)
        if self._prompt_enabled:
            self.setCursor(_get_bold_crosshair_cursor())
        else:
            # Let the parent/video surface provide its normal cursor again.
            # This also prevents a stale crosshair after leaving SAM mode.
            self.unsetCursor()

    def enterEvent(self, event) -> None:  # noqa: N802
        if self._prompt_enabled:
            self.setCursor(_get_bold_crosshair_cursor())
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self.unsetCursor()
        super().leaveEvent(event)

    def clear_overlay(self) -> None:
        self._clear_overlay_state()
        self.update()

    def _clear_overlay_state(self) -> None:
        """Clear frame-local overlay state without scheduling a repaint."""
        self._mask = None
        self._points = ()
        self._mapping_masks = ()
        self._overlay_frame_index = None
        self._mapping_overlay_images = ()
        self._mapping_label_anchors = ()
        self._mapping_frame_states = ()
        self._mapping_annotations = ()
        self._semantic_annotations = ()
        self._gaze_overlay = None
        self._gaze_candidate_available = False
        self._gaze_manual_review_required = False
        self._gaze_evidence_backed = None
        self._gaze_mapping_valid = None
        self._gaze_review_reason = None
        self._gaze_trail = ()
        self._event_overlay = None
        self.setToolTip("")

    def mousePressEvent(self, event) -> None:
        if event.button() != Qt.MouseButton.LeftButton or not self._prompt_enabled:
            super().mousePressEvent(event)
            return
        rect = self._image_rect
        if rect is None or not rect.contains(event.position().toPoint()):
            return
        if self._frame is None or rect.width() <= 0 or rect.height() <= 0:
            return
        x = (event.position().x() - rect.x()) * self._frame.width_px / rect.width()
        y = (event.position().y() - rect.y()) * self._frame.height_px / rect.height()
        self.point_clicked.emit(max(0.0, min(self._frame.width_px - 1.0, x)), max(0.0, min(self._frame.height_px - 1.0, y)))

    def paintEvent(self, _event) -> None:
        with self._perf.measure("paint_event_ms"):
            self._paint_event_impl()

    def _paint_event_impl(self) -> None:
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("#1A1A1A"))
        if self._pixmap is None or self._frame is None:
            painter.setPen(QColor("#9CA3AF"))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self._placeholder_text)
            return

        source_size = self._pixmap.size()
        target = self.rect().adjusted(8, 8, -8, -8)
        scaled = source_size.scaled(target.size(), Qt.AspectRatioMode.KeepAspectRatio)
        x = target.x() + (target.width() - scaled.width()) / 2
        y = target.y() + (target.height() - scaled.height()) / 2
        self._image_rect = target.__class__(int(x), int(y), scaled.width(), scaled.height())
        painter.drawPixmap(self._image_rect, self._pixmap)

        if self._show_mapping_mask and self.frame_overlay_current:
            for overlay in self._mapping_overlay_images:
                painter.drawImage(self._image_rect, overlay)

        if self._mask:
            overlay = self._mask_overlay()
            if not overlay.isNull():
                painter.drawImage(self._image_rect, overlay)

        if (
            self._show_aoi_labels
            and self._show_mapping_mask
            and self.frame_overlay_current
        ):
            self._draw_mapping_labels(painter)

        if self._show_gaze:
            if self._show_gaze_trail:
                self._draw_gaze_trail(painter)
            if self._gaze_overlay is not None:
                self._draw_gaze_overlay(painter)

        if self._show_mapping_mask and self.frame_overlay_current:
            self._draw_mapping_result_annotations(painter)

        if self._show_events and self._event_overlay:
            painter.setPen(QColor("#F8FAFC"))
            painter.drawText(
                self._image_rect.adjusted(8, 8, -8, -8),
                Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft,
                self._event_overlay,
            )

        if (
            self._semantic_overlay_allowed
            and self._show_semantic_overlay
            and self.frame_overlay_current
        ):
            self._draw_semantic_annotations(painter)

        if (
            self._show_mapping_mask
            and self._show_aoi_labels
            and self._mapping_frame_states
            and self.frame_overlay_current
        ):
            self._draw_mapping_state_hint(painter)

        for x_px, y_px in self._points:
            point = self._to_widget(x_px, y_px)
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
            painter.setBrush(QColor("#2563EB"))
            painter.drawEllipse(point, 5, 5)

    def _to_widget(self, x_px: float, y_px: float, *, use_source_geometry: bool = False) -> QPointF:
        rect = self._image_rect
        if rect is None or self._frame is None:
            return QPointF(x_px, y_px)
        w = (
            getattr(self._frame, "source_width_px", 0) or self._frame.width_px
            if use_source_geometry
            else self._frame.width_px
        )
        h = (
            getattr(self._frame, "source_height_px", 0) or self._frame.height_px
            if use_source_geometry
            else self._frame.height_px
        )
        if w <= 0 or h <= 0:
            return QPointF(x_px, y_px)
        return QPointF(
            rect.x() + x_px * rect.width() / w,
            rect.y() + y_px * rect.height() / h,
        )

    def _mask_overlay(self) -> QImage:
        if not self._mask or self._mask_width <= 0 or self._mask_height <= 0:
            return QImage()
        return self._render_mask_overlay(
            self._mask,
            self._mask_width,
            self._mask_height,
            "#2563EB",
            105,
        )

    def _draw_mapping_state_hint(self, painter: QPainter) -> None:
        """Show low-confidence/unavailable state without hiding its mask."""
        text = self._mapping_state_hint_text()
        if not text:
            return
        painter.setPen(QColor("#FDE68A"))
        painter.drawText(
            self._image_rect.adjusted(8, 8, -8, -8),
            Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignRight,
            text,
        )

    def _mapping_state_hint_text(self) -> str | None:
        """Return a persisted frame hint, keeping mixed AOI states local."""
        unavailable = False
        has_available_mapping = bool(self._mapping_masks)
        has_loading = False
        has_error = False
        confidences: list[float] = []
        for state in self._mapping_frame_states:
            overlay_state = str(
                self._overlay_value(state, "overlay_state", "")
            ).strip().upper()
            mask_available = bool(self._overlay_value(state, "mask_available", False))
            if mask_available or overlay_state in {
                "AVAILABLE",
                "MATCHED",
                "MATCHED_LOW",
                "AMBIGUOUS",
            }:
                has_available_mapping = True
            if overlay_state in {"LOADING", "PENDING"}:
                has_loading = True
            elif overlay_state in {"ERROR", "FAILED"}:
                has_error = True
            elif overlay_state == "UNAVAILABLE":
                unavailable = True
            confidence = self._overlay_value(state, "propagation_confidence")
            try:
                value = float(confidence)
            except (TypeError, ValueError, OverflowError):
                continue
            if np.isfinite(value):
                confidences.append(max(0.0, min(1.0, value)))
        # An AOI-level gap must not turn a frame that has another valid mask
        # into a global "Mapping unavailable" banner.  Only paint that
        # message when every persisted state for the frame is unavailable and
        # no valid mask is present.  LOADING/empty DTOs intentionally render
        # no state hint at all.
        if unavailable and not has_available_mapping and not has_loading and not has_error:
            text = "Mapping unavailable"
        elif has_error and not has_available_mapping:
            text = "Mapping error"
        elif confidences and min(confidences) < 0.5:
            text = f"Mapping confidence {min(confidences):.2f}"
        else:
            return
        return text

    @staticmethod
    def _overlay_value(mapping_mask: Any, name: str, default: Any = None) -> Any:
        if isinstance(mapping_mask, dict):
            return mapping_mask.get(name, default)
        return getattr(mapping_mask, name, default)

    def _prepare_mapping_overlays(self) -> None:
        """Prepare mapping images and labels outside the hot paint loop."""
        started_at = self._perf.begin()
        preview_max_side = self._overlay_preview_max_side()
        cache_key = tuple(
            (
                self._overlay_value(mapping_mask, "aoi_id", ""),
                self._overlay_value(mapping_mask, "mask_rle", ""),
                int(self._overlay_value(mapping_mask, "mask_width", 0) or 0),
                int(self._overlay_value(mapping_mask, "mask_height", 0) or 0),
                self._overlay_value(mapping_mask, "label", ""),
                self._overlay_value(mapping_mask, "color_hex", "#3B82F6"),
                round(160 * self._mask_opacity),
                *self._preview_mask_dimensions(
                    int(self._overlay_value(mapping_mask, "mask_width", 0) or 0),
                    int(self._overlay_value(mapping_mask, "mask_height", 0) or 0),
                    max_side=preview_max_side,
                ),
            )
            for mapping_mask in self._mapping_masks
        )
        cached = self._mapping_overlay_cache.get(cache_key)
        if cached is not None:
            self._mapping_overlay_images, self._mapping_label_anchors = cached
            self._perf.end(
                "mapping_overlay_cache_hit_ms",
                started_at,
                details={"mask_count": len(self._mapping_masks), "cache_hit": True},
            )
            return
        images: list[QImage] = []
        anchors: list[tuple[float, float, str]] = []
        for mapping_mask in self._mapping_masks:
            mask_rle = self._overlay_value(mapping_mask, "mask_rle")
            width = int(self._overlay_value(mapping_mask, "mask_width", 0) or 0)
            height = int(self._overlay_value(mapping_mask, "mask_height", 0) or 0)
            color = str(self._overlay_value(mapping_mask, "color_hex", "#3B82F6"))
            rendered = self._decode_rle_preview(
                mask_rle,
                width,
                height,
                max_side=preview_max_side,
            )
            if rendered is None:
                continue
            preview, anchor = rendered
            overlay = self._render_preview_mask_overlay(
                preview,
                preview.shape[1],
                preview.shape[0],
                color,
                round(160 * self._mask_opacity),
            )
            if not overlay.isNull():
                images.append(overlay)

            label = self._overlay_value(mapping_mask, "label") or self._overlay_value(
                mapping_mask, "aoi_id"
            )
            if not label:
                continue
            if anchor is not None:
                anchors.append((float(anchor[0]), float(anchor[1]), str(label)))
        prepared = (tuple(images), tuple(anchors))
        self._mapping_overlay_cache[cache_key] = prepared
        if len(self._mapping_overlay_cache) > 32:
            self._mapping_overlay_cache.pop(next(iter(self._mapping_overlay_cache)))
        self._mapping_overlay_images, self._mapping_label_anchors = prepared
        self._perf.end(
            "mapping_overlay_rle_preview_ms",
            started_at,
            details={
                "mask_count": len(self._mapping_masks),
                "cache_hit": False,
                "native_max_side": max(
                    (
                        max(
                            int(self._overlay_value(item, "mask_width", 0) or 0),
                            int(self._overlay_value(item, "mask_height", 0) or 0),
                        )
                        for item in self._mapping_masks
                    ),
                    default=0,
                ),
            },
        )

    @classmethod
    def _decode_rle_preview(
        cls,
        mask_rle: str | None,
        width: int,
        height: int,
        *,
        max_side: int = 1024,
    ) -> tuple[np.ndarray, tuple[float, float] | None] | None:
        """Decode RLE directly into a bounded preview raster.

        Mapping RLE is column-major.  The previous Review path first rebuilt
        the complete source mask (up to 2160x3840) and only then selected a
        1024px preview.  That work happened on Qt's thread whenever a new
        frame arrived.  This method samples the source coordinates needed by
        the preview and classifies them against the RLE run boundaries, so
        the largest raster allocated here is the preview raster itself.
        """
        if not mask_rle or width <= 0 or height <= 0 or ":" not in mask_rle:
            return None
        try:
            counts = [
                int(item)
                for item in mask_rle.split(":", 1)[1].split(",")
                if item.strip()
            ]
        except (TypeError, ValueError):
            return None
        if not counts:
            return None

        preview_width, preview_height = cls._preview_mask_dimensions(
            width,
            height,
            max_side=max_side,
        )
        if preview_width <= 0 or preview_height <= 0:
            return None

        # The source RLE stream is flattened by source column.  One nearest
        # source sample is selected per preview pixel; these arrays are
        # bounded by max_side and never by the native 4K raster dimensions.
        x_indices = np.minimum(
            (np.arange(preview_width, dtype=np.float64) * width / preview_width).astype(
                np.int64
            ),
            max(0, width - 1),
        )
        y_indices = np.minimum(
            (np.arange(preview_height, dtype=np.float64) * height / preview_height).astype(
                np.int64
            ),
            max(0, height - 1),
        )
        source_indices = x_indices[None, :] * height + y_indices[:, None]

        # Negative counts are ignored by the persisted decoder.  Keep zero
        # runs in the cumulative boundaries because their run parity is part
        # of the column-major alternating RLE contract.
        positive_counts = np.asarray(
            [max(0, int(count)) for count in counts],
            dtype=np.int64,
        )
        decoded_length = min(int(width * height), int(positive_counts.sum()))
        run_ends = np.minimum(
            np.cumsum(positive_counts, dtype=np.int64),
            int(width * height),
        )
        run_indices = np.searchsorted(run_ends, source_indices, side="right")
        visible = (
            (source_indices < decoded_length)
            & (run_indices < len(counts))
            & ((run_indices % 2) == 1)
        )
        preview = visible.astype(np.uint8, copy=False)

        anchor: tuple[float, float] | None = None
        visible_indices = np.flatnonzero(visible)
        if visible_indices.size:
            preview_y, preview_x = divmod(int(visible_indices[0]), preview_width)
            anchor = (
                float(x_indices[preview_x]),
                float(y_indices[preview_y]),
            )
        return preview, anchor

    @staticmethod
    def _render_mask_overlay(
        mask: list[list[int]],
        width: int,
        height: int,
        color_hex: str,
        alpha: int,
    ) -> QImage:
        if not mask or width <= 0 or height <= 0:
            return QImage()
        try:
            mask_array = np.asarray(mask, dtype=np.uint8)
        except (TypeError, ValueError):
            return QImage()
        return AoiFrameCanvas._render_mask_overlay_array(
            mask_array,
            width,
            height,
            color_hex,
            alpha,
        )

    @staticmethod
    def _render_mask_overlay_array(
        mask: np.ndarray,
        width: int,
        height: int,
        color_hex: str,
        alpha: int,
    ) -> QImage:
        if mask.size == 0 or width <= 0 or height <= 0 or mask.ndim != 2:
            return QImage()
        color = QColor(color_hex)
        if not color.isValid():
            color = QColor("#3B82F6")
        color.setAlpha(max(0, min(255, int(alpha))))
        overlay = QImage(width, height, QImage.Format.Format_ARGB32)
        overlay.fill(Qt.GlobalColor.transparent)
        pixels = np.frombuffer(overlay.bits(), dtype=np.uint8).reshape(
            (height, overlay.bytesPerLine() // 4, 4)
        )
        visible = mask[:height, :width] > 0
        if visible.shape != (height, width):
            normalized = np.zeros((height, width), dtype=np.uint8)
            copy_height = min(height, visible.shape[0])
            copy_width = min(width, visible.shape[1])
            normalized[:copy_height, :copy_width] = visible[:copy_height, :copy_width]
            visible = normalized.astype(bool)
        # QImage.Format_ARGB32 is stored as BGRA bytes on the supported
        # little-endian desktop targets.  One vectorized assignment replaces
        # millions of Python-level setPixelColor calls.
        pixels[:height, :width][visible] = (
            color.blue(),
            color.green(),
            color.red(),
            color.alpha(),
        )
        return overlay

    @staticmethod
    def _preview_mask_dimensions(
        width: int,
        height: int,
        *,
        max_side: int = 1024,
    ) -> tuple[int, int]:
        """Return a bounded raster size while preserving source geometry."""
        width = max(0, int(width))
        height = max(0, int(height))
        if width <= 0 or height <= 0:
            return 0, 0
        scale = min(1.0, float(max_side) / max(width, height))
        return max(1, round(width * scale)), max(1, round(height * scale))

    def _overlay_preview_max_side(self) -> int:
        """Use the decoded display raster as the mask preview ceiling.

        Review video frames are already bounded to 405x720 for the sync-4
        portrait source.  Rendering a 576x1024 mask and asking QPainter to
        shrink it again only adds work; the source geometry remains carried by
        ``DecodedVideoFrame.source_*`` and is not changed here.
        """
        frame = self._frame
        if frame is None:
            return 1024
        return max(1, min(1024, max(int(frame.width_px), int(frame.height_px))))

    @classmethod
    def _render_preview_mask_overlay(
        cls,
        mask: np.ndarray,
        width: int,
        height: int,
        color_hex: str,
        alpha: int,
    ) -> QImage:
        """Render a mask to a bounded preview QImage.

        The persisted RLE and its full geometry stay untouched.  Only the
        detached paint raster is reduced (nearest-neighbour) before creating a
        QImage, avoiding repeated 4K QImage allocation while the final draw
        still stretches the same aspect-preserving source rectangle.
        """
        preview_width, preview_height = cls._preview_mask_dimensions(width, height)
        if preview_width <= 0 or preview_height <= 0:
            return QImage()
        if preview_width == width and preview_height == height:
            return cls._render_mask_overlay_array(
                mask,
                width,
                height,
                color_hex,
                alpha,
            )
        y_indices = np.minimum(
            (np.arange(preview_height, dtype=np.float64) * height / preview_height).astype(
                np.int64
            ),
            max(0, height - 1),
        )
        x_indices = np.minimum(
            (np.arange(preview_width, dtype=np.float64) * width / preview_width).astype(
                np.int64
            ),
            max(0, width - 1),
        )
        try:
            preview = mask[np.ix_(y_indices, x_indices)]
        except (IndexError, TypeError, ValueError):
            return QImage()
        return cls._render_mask_overlay_array(
            preview,
            preview_width,
            preview_height,
            color_hex,
            alpha,
        )

    def _draw_mapping_labels(self, painter: QPainter) -> None:
        painter.setPen(QColor("#F8FAFC"))
        for x_px, y_px, label in self._mapping_label_anchors:
            painter.drawText(
                self._to_widget(x_px, y_px, use_source_geometry=True),
                label,
            )

    def _draw_semantic_annotations(self, painter: QPainter) -> None:
        painter.setPen(QColor("#F8FAFC"))
        for annotation in self._semantic_annotations:
            value = self._overlay_value
            semantic = value(annotation, "semantic_label") or value(
                annotation, "observed_label"
            )
            aoi_id = value(annotation, "aoi_id")
            aoi_name = value(annotation, "aoi_name")
            aoi_label = aoi_name or aoi_id
            if aoi_name and aoi_id and str(aoi_id) not in str(aoi_name):
                aoi_label = f"{aoi_name} ({aoi_id})"
            label_parts = [str(item) for item in (aoi_label, semantic) if item]
            label = " · ".join(dict.fromkeys(label_parts))
            x_px, y_px = value(annotation, "x_px"), value(annotation, "y_px")
            if not label or x_px is None or y_px is None:
                continue
            # Review annotations are persisted in the source video coordinate
            # space.  Preview decoding may expose a 405x720 raster for a
            # 2160x3840 source, so use the shared source geometry just like
            # gaze/trail overlays instead of scaling against the preview size.
            point = self._to_widget(
                float(x_px),
                float(y_px),
                use_source_geometry=True,
            )
            painter.drawText(point + QPointF(8, -8), str(label))

    def _draw_mapping_result_annotations(self, painter: QPainter) -> None:
        """Render Test Mapping-style result cards beside active fixation points."""
        image_rect = self._image_rect
        if image_rect is None or not self._mapping_annotations:
            return
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        metrics = painter.fontMetrics()
        max_width = min(320, max(60, int(image_rect.width()) - 16))
        for annotation in self._mapping_annotations:
            value = self._overlay_value
            # Card rows: fixation position, AOI result (display name), match
            # degree.  When the mapping run stores no fixation position the
            # card is anchored at the live gaze point and the row shows "—".
            try:
                x_px = float(value(annotation, "x_px"))
                y_px = float(value(annotation, "y_px"))
                position_text = f"({x_px:.0f}, {y_px:.0f})"
            except (TypeError, ValueError):
                if self._gaze_overlay is None:
                    continue
                x_px, y_px = float(self._gaze_overlay[0]), float(self._gaze_overlay[1])
                position_text = "—"
            aoi_name = str(value(annotation, "aoi_name") or "").strip()
            aoi_id = str(value(annotation, "aoi_id") or "").strip()
            status = str(
                value(annotation, "aoi_status")
                or value(annotation, "match_status")
                or value(annotation, "semantic_status")
                or ""
            ).strip().upper()
            unmatched_label = {
                "AMBIGUOUS": "候选不唯一",
                "UNMATCHED": "未匹配",
                "NO_MATCH": "未匹配",
                "UNASSIGNED": "未分配",
                "MANUAL_UNASSIGNED": "已解除",
                "NON_FIXATION": "非 fixation",
            }.get(status, "未匹配")
            # Show the AOI's display name; the internal AOI id is only a
            # fallback for an AOI that is no longer in the library.
            target_label = aoi_name or aoi_id or unmatched_label
            confidence = value(annotation, "match_confidence")
            confidence_label = "—"
            if confidence is not None:
                try:
                    confidence_value = max(0.0, min(1.0, float(confidence)))
                except (TypeError, ValueError):
                    confidence_value = None
                if confidence_value is not None:
                    confidence_label = f"{confidence_value:.0%}"
            if status in {"MATCHED", "AUTO", "ASSIGNED"}:
                accent = QColor("#22C55E")
            elif status in {"MATCHED_LOW", "AMBIGUOUS"}:
                accent = QColor("#F59E0B")
            elif status in {"UNMATCHED", "NO_MATCH", "UNASSIGNED", "MANUAL_UNASSIGNED"}:
                accent = QColor("#F87171")
            else:
                accent = QColor("#94A3B8")
            # The result row and the card border use the Test Mapping status
            # palette; the position and match-degree rows stay neutral.
            result_row = 1
            lines = (
                (f"Fixation 位置：{position_text}", QColor("#E2E8F0")),
                (f"结果：{target_label}", accent),
                (f"匹配度：{confidence_label}", QColor("#E2E8F0")),
            )
            available_text_width = max(40, max_width - 20)
            display_lines = tuple(
                metrics.elidedText(
                    text,
                    Qt.TextElideMode.ElideRight,
                    available_text_width,
                )
                for text, _color in lines
            )
            box_width = min(
                max_width,
                max(metrics.horizontalAdvance(text) for text in display_lines) + 20,
            )
            line_height = metrics.height() + 2
            box_height = line_height * len(display_lines) + 12
            point = self._to_widget(x_px, y_px, use_source_geometry=True)
            preferred_x = (
                point.x() + 12
                if point.x() + 12 + box_width <= image_rect.right() - 4
                else point.x() - box_width - 12
            )
            min_x = image_rect.left() + 4
            max_x = image_rect.right() - box_width - 4
            box_x = min_x if max_x < min_x else max(min_x, min(preferred_x, max_x))
            box_y = point.y() - box_height - 10
            if box_y < image_rect.top() + 4:
                box_y = point.y() + 10
            min_y = image_rect.top() + 4
            max_y = image_rect.bottom() - box_height - 4
            box_y = min_y if max_y < min_y else max(min_y, min(box_y, max_y))
            box = QRectF(box_x, box_y, box_width, box_height)
            painter.setPen(QPen(QColor(accent.red(), accent.green(), accent.blue(), 220), 1.2))
            painter.setBrush(QColor(15, 23, 42, 225))
            painter.drawRoundedRect(box, 7, 7)
            base_font = painter.font()
            for index, ((_, color), text) in enumerate(zip(lines, display_lines)):
                line_font = painter.font()
                line_font.setBold(index == result_row)
                painter.setFont(line_font)
                painter.setPen(color)
                painter.drawText(
                    QPointF(
                        box.left() + 10,
                        box.top() + 6 + (index + 1) * line_height - metrics.descent(),
                    ),
                    text,
                )
            painter.setFont(base_font)
        painter.restore()

    def _draw_gaze_overlay(self, painter: QPainter) -> None:
        if self._gaze_overlay is None:
            return
        x_px, y_px, valid = self._gaze_overlay
        point = self._to_widget(x_px, y_px, use_source_geometry=True)
        color = QColor(
            "#F59E0B"
            if self._gaze_manual_review_required
            else "#22C55E" if valid else "#EF4444"
        )
        painter.setPen(QPen(color, 2))
        painter.setBrush(QColor(color.red(), color.green(), color.blue(), 90))
        painter.drawEllipse(point, 10, 10)
        painter.setBrush(color)
        painter.drawEllipse(point, 3, 3)
        if self._gaze_manual_review_required:
            painter.setPen(QPen(QColor("#1F1F1F"), 1))
            painter.drawText(point + QPointF(8, -8), "!")

    def _draw_gaze_trail(self, painter: QPainter) -> None:
        if len(self._gaze_trail) < 2 or self._image_rect is None or self._frame is None:
            return
        for index in range(1, len(self._gaze_trail)):
            item0 = self._gaze_trail[index - 1]
            item1 = self._gaze_trail[index]
            try:
                x0, y0 = float(item0[0]), float(item0[1])
                valid0 = bool(item0[2]) if len(item0) > 2 else True
                x1, y1 = float(item1[0]), float(item1[1])
                valid1 = bool(item1[2]) if len(item1) > 2 else True
            except (IndexError, TypeError, ValueError):
                continue
            alpha = max(24, min(150, round(150 * index / len(self._gaze_trail))))
            color = QColor("#22C55E" if valid0 and valid1 else "#EF4444")
            color.setAlpha(alpha)
            painter.setPen(QPen(color, 2))
            painter.drawLine(
                self._to_widget(x0, y0, use_source_geometry=True),
                self._to_widget(x1, y1, use_source_geometry=True),
            )

    @staticmethod
    def _decode_rle(mask_rle: str | None, width: int, height: int) -> list[list[int]] | None:
        if not mask_rle or width <= 0 or height <= 0 or ":" not in mask_rle:
            return None
        _, counts_text = mask_rle.split(":", 1)
        counts = [int(item) for item in counts_text.split(",") if item.strip()]
        values: list[int] = []
        value = 0
        for count in counts:
            values.extend([value] * count)
            value = 1 - value
        values.extend([0] * max(0, width * height - len(values)))
        values = values[: width * height]
        # The project RLE codec is column-major (Fortran order), so rebuild
        # rows from columns instead of treating the flat stream as row-major.
        return [
            [values[column * height + row] for column in range(width)]
            for row in range(height)
        ]

    @staticmethod
    def _decode_rle_array(
        mask_rle: str | None,
        width: int,
        height: int,
    ) -> np.ndarray | None:
        """Decode project column-major RLE to a NumPy row-major view."""
        if not mask_rle or width <= 0 or height <= 0 or ":" not in mask_rle:
            return None
        try:
            counts = [
                int(item)
                for item in mask_rle.split(":", 1)[1].split(",")
                if item.strip()
            ]
        except (TypeError, ValueError):
            return None
        total = width * height
        values = np.zeros(total, dtype=np.uint8)
        cursor = 0
        for run_index, count in enumerate(counts):
            if count <= 0:
                continue
            end = min(total, cursor + count)
            if run_index % 2:
                values[cursor:end] = 1
            cursor = end
            if cursor >= total:
                break
        return values.reshape((width, height), order="C").T
