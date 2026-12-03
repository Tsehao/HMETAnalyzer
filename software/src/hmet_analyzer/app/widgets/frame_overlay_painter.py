"""Pure QPainter overlay helpers shared by AoiFrameCanvas and VideoFrameItem."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPen
from PySide6.QtCore import QCoreApplication

# Valid gaze on video: the light tone of the fixation green (Theme dataFixation #1F7A63),
# bright enough to read on dark footage while matching the fixation lanes and charts.
_GAZE_VALID = "#3FBF9B"


def overlay_value(item: Any, key: str, default: Any = None) -> Any:
    """Read an attribute or mapping key uniformly from an overlay item."""
    if isinstance(item, Mapping):
        return item.get(key, default)
    return getattr(item, key, default)


def to_target_point(
    x_px: float,
    y_px: float,
    target_rect: QRectF,
    frame_width: int,
    frame_height: int,
) -> QPointF:
    """Map frame/source pixel coordinates into ``target_rect``."""
    if frame_width <= 0 or frame_height <= 0:
        return QPointF(x_px, y_px)
    return QPointF(
        target_rect.x() + x_px * target_rect.width() / frame_width,
        target_rect.y() + y_px * target_rect.height() / frame_height,
    )


def draw_gaze_overlay(
    painter: QPainter,
    gaze_overlay: tuple[float, float, bool] | None,
    target_rect: QRectF,
    source_width: int,
    source_height: int,
    *,
    manual_review_required: bool = False,
) -> None:
    """Paint the active gaze marker onto ``target_rect``.

    ``manual_review_required`` no longer changes the marker: a synced point that
    needs review is drawn like any other gaze point, and the review status is
    shown in the timeline lanes instead. The argument stays for callers.
    """
    del manual_review_required
    if gaze_overlay is None:
        return
    x_px, y_px, valid = gaze_overlay
    point = to_target_point(x_px, y_px, target_rect, source_width, source_height)
    color = QColor(_GAZE_VALID if valid else "#EF4444")
    painter.setPen(QPen(color, 2))
    painter.setBrush(QColor(color.red(), color.green(), color.blue(), 90))
    painter.drawEllipse(point, 10, 10)
    painter.setBrush(color)
    painter.drawEllipse(point, 3, 3)


def draw_gaze_trail(
    painter: QPainter,
    gaze_trail: list[tuple[Any, ...]],
    target_rect: QRectF,
    source_width: int,
    source_height: int,
) -> None:
    """Paint the recent gaze trail polyline onto ``target_rect``."""
    if len(gaze_trail) < 2 or source_width <= 0 or source_height <= 0:
        return
    for index in range(1, len(gaze_trail)):
        item0 = gaze_trail[index - 1]
        item1 = gaze_trail[index]
        try:
            x0, y0 = float(item0[0]), float(item0[1])
            valid0 = bool(item0[2]) if len(item0) > 2 else True
            x1, y1 = float(item1[0]), float(item1[1])
            valid1 = bool(item1[2]) if len(item1) > 2 else True
        except (IndexError, TypeError, ValueError):
            continue
        alpha = max(24, min(150, round(150 * index / len(gaze_trail))))
        color = QColor(_GAZE_VALID if valid0 and valid1 else "#EF4444")
        color.setAlpha(alpha)
        painter.setPen(QPen(color, 2))
        painter.drawLine(
            to_target_point(x0, y0, target_rect, source_width, source_height),
            to_target_point(x1, y1, target_rect, source_width, source_height),
        )


def draw_semantic_annotations(
    painter: QPainter,
    annotations: Iterable[Any],
    target_rect: QRectF,
    source_width: int,
    source_height: int,
) -> None:
    """Paint semantic/AOI text labels anchored at their source coordinates."""
    painter.setPen(QColor("#F8FAFC"))
    for annotation in annotations:
        semantic = overlay_value(annotation, "semantic_label") or overlay_value(
            annotation, "observed_label"
        )
        aoi_id = overlay_value(annotation, "aoi_id")
        aoi_name = overlay_value(annotation, "aoi_name")
        aoi_label = aoi_name or aoi_id
        if aoi_name and aoi_id and str(aoi_id) not in str(aoi_name):
            aoi_label = f"{aoi_name} ({aoi_id})"
        label_parts = [str(item) for item in (aoi_label, semantic) if item]
        label = " · ".join(dict.fromkeys(label_parts))
        x_px, y_px = overlay_value(annotation, "x_px"), overlay_value(annotation, "y_px")
        if not label or x_px is None or y_px is None:
            continue
        point = to_target_point(float(x_px), float(y_px), target_rect, source_width, source_height)
        painter.drawText(point + QPointF(8, -8), str(label))


# A reviewer made these decisions, so the automatic match score no longer applies.
_MANUAL_AOI_STATUSES = frozenset({"MANUAL", "MANUAL_AOI", "MANUAL_ASSIGNED"})
_MANUAL_STATUSES = _MANUAL_AOI_STATUSES | {"MANUAL_UNASSIGNED", "NON_FIXATION", "MANUAL_NON_FIXATION"}


def draw_mapping_result_annotations(
    painter: QPainter,
    annotations: Iterable[Any],
    target_rect: QRectF,
    source_width: int,
    source_height: int,
    *,
    gaze_overlay: tuple[float, float, bool] | None = None,
) -> None:
    """Render mapping result cards beside active fixation points."""
    annotations_list = list(annotations)
    if not annotations_list:
        return
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    metrics = painter.fontMetrics()
    max_width = min(320, max(60, int(target_rect.width()) - 16))
    for annotation in annotations_list:
        try:
            x_px = float(overlay_value(annotation, "x_px"))
            y_px = float(overlay_value(annotation, "y_px"))
            position_text = f"({x_px:.0f}, {y_px:.0f})"
        except (TypeError, ValueError):
            if gaze_overlay is None:
                continue
            x_px, y_px = float(gaze_overlay[0]), float(gaze_overlay[1])
            position_text = "—"
        aoi_name = str(overlay_value(annotation, "aoi_name") or "").strip()
        aoi_id = str(overlay_value(annotation, "aoi_id") or "").strip()
        status = str(
            overlay_value(annotation, "aoi_status")
            or overlay_value(annotation, "match_status")
            or overlay_value(annotation, "semantic_status")
            or ""
        ).strip().upper()
        unmatched_label = {
            "AMBIGUOUS": QCoreApplication.translate("FrameOverlayPainter", "Candidate not unique"),
            "UNMATCHED": QCoreApplication.translate("FrameOverlayPainter", "Unmatched"),
            "NO_MATCH": QCoreApplication.translate("FrameOverlayPainter", "Unmatched"),
            "UNASSIGNED": QCoreApplication.translate("FrameOverlayPainter", "Unassigned"),
            "MANUAL_UNASSIGNED": QCoreApplication.translate("FrameOverlayPainter", "Unlinked"),
            "NON_FIXATION": QCoreApplication.translate("FrameOverlayPainter", "Non-fixation"),
        }.get(status) or QCoreApplication.translate("FrameOverlayPainter", "Unmatched")
        target_label = aoi_name or aoi_id or unmatched_label
        confidence = overlay_value(annotation, "match_confidence")
        confidence_label = "—"
        if confidence is not None:
            try:
                confidence_value = max(0.0, min(1.0, float(confidence)))
            except (TypeError, ValueError):
                confidence_value = None
            if confidence_value is not None:
                confidence_label = f"{confidence_value:.0%}"
        if status in _MANUAL_STATUSES:
            confidence_label = QCoreApplication.translate("FrameOverlayPainter", "Manually confirmed")
        if status in {"MATCHED", "AUTO", "ASSIGNED"} or status in _MANUAL_AOI_STATUSES:
            accent = QColor("#22C55E")
        elif status in {"MATCHED_LOW", "AMBIGUOUS"}:
            accent = QColor("#F59E0B")
        elif status in {"UNMATCHED", "NO_MATCH", "UNASSIGNED", "MANUAL_UNASSIGNED"}:
            accent = QColor("#F87171")
        else:
            accent = QColor("#94A3B8")
        result_row = 1
        lines = (
            (QCoreApplication.translate("FrameOverlayPainter", "Fixation position: {position_text}").format(position_text=position_text), QColor("#E2E8F0")),
            (QCoreApplication.translate("FrameOverlayPainter", "Result: {target_label}").format(target_label=target_label), accent),
            (QCoreApplication.translate("FrameOverlayPainter", "Match score: {confidence_label}").format(confidence_label=confidence_label), QColor("#E2E8F0")),
        )
        available_text_width = max(40, max_width - 20)
        display_lines = tuple(
            metrics.elidedText(text, Qt.TextElideMode.ElideRight, available_text_width)
            for text, _color in lines
        )
        box_width = min(
            max_width,
            max(metrics.horizontalAdvance(text) for text in display_lines) + 20,
        )
        line_height = metrics.height() + 2
        box_height = line_height * len(display_lines) + 12
        point = to_target_point(x_px, y_px, target_rect, source_width, source_height)
        preferred_x = (
            point.x() + 12
            if point.x() + 12 + box_width <= target_rect.right() - 4
            else point.x() - box_width - 12
        )
        min_x = target_rect.left() + 4
        max_x = target_rect.right() - box_width - 4
        box_x = min_x if max_x < min_x else max(min_x, min(preferred_x, max_x))
        box_y = point.y() - box_height - 10
        if box_y < target_rect.top() + 4:
            box_y = point.y() + 10
        min_y = target_rect.top() + 4
        max_y = target_rect.bottom() - box_height - 4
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


def draw_mask_image(painter: QPainter, mask_image: QImage | None, target_rect: QRectF) -> None:
    """Draw a pre-rendered mask overlay image onto ``target_rect``."""
    if mask_image is not None and not mask_image.isNull():
        painter.drawImage(target_rect, mask_image)
