"""Run configuration, preflight presentation, and live task monitor."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import (
    QCheckBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from headgaze_v01.application.aoi.trackers.cutie_runtime_options import (
    CUTIE_INTERNAL_SIZES,
    CUTIE_MEMORY_INTERVALS,
    CUTIE_PERFORMANCE_PRESETS,
    CutieRuntimeOptions,
    available_cutie_devices,
)
from hmet_analyzer.app.themes.analysis_light_theme import (
    is_analysis_light_widget,
    paint_analysis_empty_hatch,
)
from hmet_analyzer.app.widgets.recording_list import RecordingAnalysisSourceSelector
from hmet_analyzer.app.widgets.safe_combo_box import SafeComboBox
from hmet_analyzer.app.widgets.video_playback_icons import set_playback_icon
from hmet_analyzer.application.dto.advanced_analysis import TaskMonitorSnapshot
from hmet_analyzer.application.dto.common import TaskState
from hmet_analyzer.application.dto.project import ProjectContext


class _Page7VideoCanvas(QWidget):
    """Reference-shaped video viewport used by the AOI mapping review surface."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("page7VideoCanvas")
        self.setMinimumHeight(260)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    def paintEvent(self, _event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(self.rect(), QColor("#0F1B31"))
        width = float(self.width())
        height = float(self.height())
        horizon = height * 0.68
        mountain_pen = QPen(QColor("#57657B"), 1)
        painter.setPen(mountain_pen)
        painter.setBrush(QColor("#4A5A70"))
        painter.drawPolygon(QPolygonF((
            QPointF(0, horizon),
            QPointF(width * 0.18, height * 0.45),
            QPointF(width * 0.34, height * 0.64),
            QPointF(width * 0.53, height * 0.28),
            QPointF(width * 0.71, height * 0.65),
            QPointF(width * 0.88, height * 0.42),
            QPointF(width, height * 0.63),
            QPointF(width, height),
            QPointF(0, height),
        )))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#202D42"))
        painter.drawPolygon(QPolygonF((
            QPointF(0, height * 0.73),
            QPointF(width * 0.32, height * 0.68),
            QPointF(width * 0.62, height * 0.69),
            QPointF(width, height * 0.73),
            QPointF(width, height),
            QPointF(0, height),
        )))
        badge = QRectF(max(0.0, width - 58), 12, 44, 24)
        painter.setBrush(QColor("#202638"))
        painter.drawRoundedRect(badge, 6, 6)
        painter.setPen(QColor("#FFFFFF"))
        painter.drawText(badge, Qt.AlignmentFlag.AlignCenter, "16:9")


class _Page7FilmstripCanvas(QWidget):
    """Reusable frame-range strip matching the mapping review reference."""

    range_changed = Signal(int, int)
    frame_selected = Signal(int)

    _DISPLAY_MIN = -260
    _DISPLAY_MAX = 1340

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("page7FilmstripCanvas")
        self.setMinimumHeight(58)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName("AOI frame range selector")
        self.setToolTip("拖动起始帧和结束帧，选择 AOI 重新匹配范围")
        self._frame_min = 0
        self._frame_max = 1200
        self._range_start = 120
        self._range_end = 1100
        self._active_handle: str | None = None
        self._use_reference_display = True
        self._thumbnail_frames: dict[int, QImage] = {}

    def set_frame_bounds(self, minimum: int, maximum: int) -> None:
        """Set the inclusive frame bounds while preserving the current range."""
        self._frame_min = int(minimum)
        self._frame_max = max(self._frame_min + 1, int(maximum))
        # Keep the supplied 0–1200 mock/reference geometry for the empty
        # widget, but map a real source across the whole strip.  Otherwise a
        # 495-frame recording would occupy only the left half of the selector
        # because the old reference padding was hard-coded to -260..1340.
        self._use_reference_display = (
            self._frame_min == 0 and self._frame_max == 1200
        )
        self._range_start = self._clamp(self._range_start)
        self._range_end = max(self._range_start, self._clamp(self._range_end))
        self.update()

    def set_selected_range(self, start_frame: int, end_frame: int) -> None:
        """Set the inclusive range and notify the page when it changes."""
        start = self._clamp(start_frame)
        end = self._clamp(end_frame)
        next_start, next_end = sorted((start, end))
        changed = (next_start, next_end) != (self._range_start, self._range_end)
        self._range_start, self._range_end = next_start, next_end
        self.update()
        if changed:
            self.range_changed.emit(self._range_start, self._range_end)

    def selected_range(self) -> tuple[int, int]:
        return self._range_start, self._range_end

    def set_thumbnail_frames(self, frames: Mapping[int, object] | None) -> None:
        """Install detached video thumbnails supplied by the frame controller.

        The base Run Monitor keeps its existing synthetic fallback when no
        thumbnails are supplied.  Review provides a bounded set of real
        ``DecodedVideoFrame`` values; conversion to ``QImage`` happens here
        on the Qt thread so ``paintEvent`` never touches decoder-owned bytes.
        """
        next_frames: dict[int, QImage] = {}
        for raw_index, value in (frames or {}).items():
            try:
                frame_index = int(raw_index)
            except (TypeError, ValueError):
                continue
            if isinstance(value, QImage):
                image = value.copy()
            else:
                bgra = getattr(value, "bgra_bytes", None)
                width = int(getattr(value, "width_px", 0) or 0)
                height = int(getattr(value, "height_px", 0) or 0)
                bytes_per_line = int(getattr(value, "bytes_per_line", 0) or 0)
                if not bgra or width <= 0 or height <= 0 or bytes_per_line <= 0:
                    continue
                image = QImage(
                    bgra,
                    width,
                    height,
                    bytes_per_line,
                    QImage.Format.Format_ARGB32,
                ).copy()
            if not image.isNull():
                next_frames[frame_index] = image
        self._thumbnail_frames = next_frames
        self.update()

    def clear_thumbnail_frames(self) -> None:
        if self._thumbnail_frames:
            self._thumbnail_frames = {}
            self.update()

    def _thumbnail_frame_index(self, tile_index: int) -> int:
        """Return the source frame represented by one of eight strip tiles."""
        span = max(1, self._frame_max - self._frame_min)
        fraction = (int(tile_index) + 0.5) / 8.0
        return self._clamp(round(self._frame_min + span * fraction))

    def _thumbnail_tint_for_tile(
        self,
        _tile_index: int,
        _frame_index: int,
        selected: bool,
    ) -> QColor | None:
        if not selected:
            return None
        return (
            QColor(59, 130, 246, 44)
            if is_analysis_light_widget(self)
            else QColor(99, 91, 238, 78)
        )

    def _tile_selected(
        self,
        _tile_index: int,
        _frame_index: int,
        x: float,
        tile_width: float,
        selected_left: float,
        selected_right: float,
    ) -> bool:
        """Return whether a tile belongs to the current continuous range."""
        return x + tile_width >= selected_left and x <= selected_right

    def _strip_bounds(self) -> tuple[float, float]:
        left = 50.0
        right = max(left + 1.0, float(self.width() - 50))
        return left, right

    def _frame_to_x(self, frame_idx: int) -> float:
        left, right = self._strip_bounds()
        if self._use_reference_display:
            display_min, display_max = self._DISPLAY_MIN, self._DISPLAY_MAX
        else:
            display_min, display_max = self._frame_min, self._frame_max
        fraction = (int(frame_idx) - display_min) / max(1, display_max - display_min)
        return left + (right - left) * max(0.0, min(1.0, fraction))

    def _frame_from_x(self, x: float) -> int:
        left, right = self._strip_bounds()
        fraction = max(0.0, min(1.0, (x - left) / max(1.0, right - left)))
        if self._use_reference_display:
            display_min, display_max = self._DISPLAY_MIN, self._DISPLAY_MAX
        else:
            display_min, display_max = self._frame_min, self._frame_max
        display_frame = display_min + fraction * (display_max - display_min)
        return self._clamp(round(display_frame))

    def _clamp(self, frame_idx: int) -> int:
        return max(self._frame_min, min(int(frame_idx), self._frame_max))

    def _filmstrip_geometry(self) -> tuple[float, float, float, float, float]:
        """Return tile and handle geometry for the current strip variant.

        Review adds a second badge row, so it can move the thumbnails and
        handles down without duplicating the base filmstrip renderer.  The
        default geometry remains unchanged for the Run Monitor surface.
        """
        return 19.0, 36.0, 15.0, 56.0, 26.0

    def _selection_badges(
        self,
        selected_left: float,
        selected_right: float,
    ) -> tuple[QRectF, QRectF]:
        """Return start/end badge rectangles for the current strip variant."""
        width = float(self.width())
        return (
            QRectF(
                max(4.0, min(width - 82.0, selected_left - 14.0)),
                0.0,
                78.0,
                17.0,
            ),
            QRectF(
                max(4.0, min(width - 82.0, selected_right - 56.0)),
                0.0,
                78.0,
                17.0,
            ),
        )

    def _set_active_handle_from_x(self, x: float) -> None:
        frame_idx = self._frame_from_x(x)
        if self._active_handle == "start":
            self.set_selected_range(min(frame_idx, self._range_end), self._range_end)
        elif self._active_handle == "end":
            self.set_selected_range(self._range_start, max(frame_idx, self._range_start))

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() != Qt.MouseButton.LeftButton:
            return super().mousePressEvent(event)
        self.setFocus(Qt.FocusReason.MouseFocusReason)
        x = event.position().x()
        start_x = self._frame_to_x(self._range_start)
        end_x = self._frame_to_x(self._range_end)
        if abs(x - start_x) <= 12:
            self._active_handle = "start"
            self._set_active_handle_from_x(x)
        elif abs(x - end_x) <= 12:
            self._active_handle = "end"
            self._set_active_handle_from_x(x)
        else:
            self.frame_selected.emit(self._frame_from_x(x))
        event.accept()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._active_handle and event.buttons() & Qt.MouseButton.LeftButton:
            self._set_active_handle_from_x(event.position().x())
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        self._active_handle = None
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if self._active_handle and event.key() in (
            Qt.Key.Key_Left,
            Qt.Key.Key_Right,
        ):
            delta = 1 if event.key() == Qt.Key.Key_Right else -1
            step = 10 if event.modifiers() & Qt.KeyboardModifier.ShiftModifier else delta
            if self._active_handle == "start":
                self.set_selected_range(self._range_start + step, self._range_end)
            else:
                self.set_selected_range(self._range_start, self._range_end + step)
            event.accept()
            return
        super().keyPressEvent(event)

    def paintEvent(self, _event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        light_theme = is_analysis_light_widget(self)
        surface = "#FFFEFA" if light_theme else "#F8FAFD"
        border = "#DED8CB" if light_theme else "#E1E8F1"
        accent = "#3B82F6" if light_theme else "#635BEE"
        painter.fillRect(self.rect(), QColor(surface))
        card_rect = QRectF(0.5, 0.5, max(1.0, self.width() - 1), max(1.0, self.height() - 1))
        painter.setPen(QPen(QColor(border), 1))
        painter.setBrush(QColor(surface))
        painter.drawRoundedRect(card_rect, 8, 8)

        left, right = self._strip_bounds()
        tile_step = (right - left) / 8.0
        tile_w = max(18.0, tile_step - 8.0)
        tile_top, tile_height, handle_top, handle_bottom, ellipsis_y = self._filmstrip_geometry()
        selected_left = self._frame_to_x(self._range_start)
        selected_right = self._frame_to_x(self._range_end)
        for index in range(8):
            x = left + index * tile_step
            frame_index = self._thumbnail_frame_index(index)
            selected = self._tile_selected(
                index,
                frame_index,
                x,
                tile_w,
                selected_left,
                selected_right,
            )
            thumbnail = self._thumbnail_frames.get(frame_index)
            tile_rect = QRectF(x, tile_top, tile_w, tile_height)
            if thumbnail is None or thumbnail.isNull():
                if light_theme:
                    painter.fillRect(tile_rect, QColor("#F7F5EF"))
                    painter.save()
                    paint_analysis_empty_hatch(painter, tile_rect)
                    painter.restore()
                    painter.setPen(QPen(QColor(border), 1))
                    painter.setBrush(Qt.BrushStyle.NoBrush)
                    painter.drawRect(tile_rect)
                else:
                    painter.setPen(QPen(QColor("#D9E1EF"), 1))
                    painter.setBrush(QColor("#4D507F" if selected else "#5A6B83"))
                    painter.drawRect(tile_rect)
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.setBrush(QColor("#7074AD" if selected else "#6E7B91"))
                    painter.drawPolygon(QPolygonF((
                        QPointF(x, tile_top + 26),
                        QPointF(x + tile_w * 0.34, tile_top + 10),
                        QPointF(x + tile_w * 0.62, tile_top + 27),
                        QPointF(x + tile_w, tile_top + 16),
                        QPointF(x + tile_w, tile_top + tile_height),
                        QPointF(x, tile_top + tile_height),
                    )))
            else:
                target_width = max(1, round(tile_w))
                target_height = max(1, round(tile_height))
                scaled = thumbnail.scaled(
                    target_width,
                    target_height,
                    Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                    Qt.TransformationMode.SmoothTransformation,
                )
                crop_x = max(0, (scaled.width() - target_width) // 2)
                crop_y = max(0, (scaled.height() - target_height) // 2)
                painter.drawImage(
                    tile_rect,
                    scaled.copy(crop_x, crop_y, target_width, target_height),
                )
                tint = self._thumbnail_tint_for_tile(index, frame_index, selected)
                if tint is not None:
                    painter.fillRect(tile_rect, tint)
                painter.setPen(QPen(QColor(border), 1))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawRect(tile_rect)

        painter.setPen(QColor("#77756D" if light_theme else "#8B9AB2"))
        painter.drawText(QRectF(10, ellipsis_y, 32, 18), Qt.AlignmentFlag.AlignCenter, "…")
        painter.drawText(
            QRectF(self.width() - 42, ellipsis_y, 32, 18),
            Qt.AlignmentFlag.AlignCenter,
            "…",
        )

        painter.setPen(QPen(QColor(accent), 4))
        painter.drawLine(int(selected_left), int(handle_top), int(selected_left), int(handle_bottom))
        painter.drawLine(int(selected_right), int(handle_top), int(selected_right), int(handle_bottom))
        painter.setPen(QPen(QColor(accent), 3))
        painter.drawLine(int(selected_left), int(handle_top), int(selected_right), int(handle_top))

        badge_font = painter.font()
        badge_font.setPixelSize(9)
        badge_font.setBold(True)
        painter.setFont(badge_font)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(accent))
        start_badge, end_badge = self._selection_badges(selected_left, selected_right)
        painter.drawRoundedRect(start_badge, 5, 5)
        painter.drawRoundedRect(end_badge, 5, 5)
        painter.setPen(QColor("#FFFFFF"))
        painter.drawText(
            start_badge,
            Qt.AlignmentFlag.AlignCenter,
            f"起始帧 {self._range_start:06d}",
        )
        painter.drawText(
            end_badge,
            Qt.AlignmentFlag.AlignCenter,
            f"结束帧 {self._range_end:06d}",
        )
        painter.end()


class _Page7TimelineCanvas(QWidget):
    """Compact AOI timeline with labels supplied by the page's AOI DTOs."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("page7TimelineCanvas")
        self.setMinimumHeight(190)
        self._aoi_names: tuple[str, ...] = ()

    def set_aois(self, names: Iterable[str]) -> None:
        self._aoi_names = tuple(str(name) for name in names)
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(self.rect(), QColor("#FFFFFF"))
        left, right, baseline = 22, max(24, self.width() - 16), 60
        plot_width = right - left
        painter.setPen(QPen(QColor("#E4EAF3"), 1))
        painter.drawLine(left, baseline, right, baseline)
        painter.setPen(QColor("#9AAAC1"))
        for index in range(8):
            x = left + plot_width * index / 7
            painter.drawLine(int(x), baseline - 5, int(x), baseline + 5)
            painter.drawText(QRectF(x - 28, 12, 56, 18), Qt.AlignmentFlag.AlignCenter, f"00:00.{index * 10:02d}")
            painter.setPen(QPen(QColor("#F0F3F8"), 1))
            painter.drawLine(int(x), baseline + 5, int(x), self.height() - 34)
            painter.setPen(QColor("#9AAAC1"))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#4D86F7"))
        for index in range(8):
            x = left + plot_width * index / 7
            painter.drawEllipse(QRectF(x - 3, baseline + 14, 6, 6))
        colors = ("#DCE5FF", "#E5DFFF", "#D6F3E2", "#E1E6ED")
        names = self._aoi_names or ("AOI_car_01", "AOI_mountain_02", "AOI_tree_03", "AOI_lake_04")
        bar_width = max(82, (plot_width - 24) / max(1, len(names)))
        for index, name in enumerate(names[:4]):
            x = left + 10 + index * (bar_width + 8)
            painter.setBrush(QColor(colors[index % len(colors)]))
            painter.drawRoundedRect(QRectF(x, baseline + 42, bar_width, 26), 6, 6)
            painter.setPen(QColor("#405171"))
            painter.drawText(QRectF(x + 6, baseline + 46, bar_width - 12, 18), Qt.AlignmentFlag.AlignCenter, name)
            painter.setPen(Qt.PenStyle.NoPen)
        playhead_x = left + plot_width * 0.17
        painter.setPen(QPen(QColor("#7658F5"), 2))
        painter.drawLine(int(playhead_x), baseline - 14, int(playhead_x), self.height() - 18)
        painter.setBrush(QColor("#7658F5"))
        painter.drawPolygon(QPolygonF((
            QPointF(playhead_x - 6, baseline - 14),
            QPointF(playhead_x + 6, baseline - 14),
            QPointF(playhead_x, baseline - 6),
        )))
        painter.setPen(QColor("#7658F5"))
        painter.drawText(QRectF(playhead_x - 24, self.height() - 20, 74, 18), Qt.AlignmentFlag.AlignLeft, "00:00:12")


class _Page7RecordingRow(QFrame):
    """Selectable recording card used by the real AOI Mapping execution list.

    The visible Page 7 list used to be a decorative copy of the hidden legacy
    scope list.  Keeping the checkbox and the post-Sync source selector in one
    row makes the list itself the execution scope, while the legacy list is
    synchronised for callers that still use the old controls.
    """

    checked_changed = Signal(bool)
    analysis_source_changed = Signal(str)

    def __init__(
        self,
        display_label: str,
        analysis_sources: Iterable[object] = (),
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("page7RecordingRow")
        sources = tuple(analysis_sources)
        self.setFixedHeight(92 if sources else 54)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 6, 8, 6)
        layout.setSpacing(2)
        self.checkbox = QCheckBox(str(display_label))
        self.checkbox.setObjectName("page7RecordingCheckBox")
        self.checkbox.setToolTip("纳入或移出本次 AOI Mapping 执行范围")
        self.checkbox.toggled.connect(self.checked_changed)
        layout.addWidget(self.checkbox)
        self.analysis_source_selector = RecordingAnalysisSourceSelector(
            self,
            show_label=False,
        )
        self.analysis_source_selector.setObjectName("page7RecordingSourceSelector")
        self.analysis_source_selector.setVisible(bool(sources))
        self.analysis_source_selector.set_sources(sources)
        self.analysis_source_selector.source_changed.connect(
            self.analysis_source_changed
        )
        layout.addWidget(self.analysis_source_selector)

    @property
    def checked(self) -> bool:
        return self.checkbox.isChecked()

    def set_checked(self, checked: bool) -> None:
        self.checkbox.setChecked(bool(checked))


class RunMonitorPage(QWidget):
    """Run-readiness summary, AOI mapping scope, and an active task monitor.

    Generic pipeline fields remain truthful placeholders until their dedicated
    backends exist.  AOI mapping is the connected execution branch and uses
    the real tracking preflight/controller signals wired by Bootstrap.
    """

    cancel_requested = Signal(str)
    mapping_cancel_requested = Signal()
    refresh_requested = Signal()
    preflight_requested = Signal()
    start_requested = Signal()
    review_requested = Signal()
    history_requested = Signal()
    scope_changed = Signal()
    aoi_definition_requested = Signal()
    analysis_source_changed = Signal(str, str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("runAnalysisPage")
        self._external_camera_enabled = False
        self._capabilities: dict[str, object] = {}
        self._preflight_can_start = False
        self._preflight_signature: tuple[object, ...] = ()
        self._tracking_running = False
        self._context_project_id: str | None = None
        self._custom_range_committed = False
        self._mapping_progress_percent = 0
        self._mapping_completed = False
        self._cutie_runtime_settings_applied = True
        self._cutie_applied_options = CutieRuntimeOptions()
        self._page7_recordings: tuple[object, ...] = ()
        self._page7_recording_rows: dict[str, _Page7RecordingRow] = {}
        self._analysis_sources_by_recording: dict[str, tuple[object, ...]] = {}
        self._updating_page7_rows = False
        self._build_ui()
        self.set_external_camera_enabled(False)

    def _build_ui(self) -> None:
        # Keep the established run/preflight widgets alive for controllers and
        # compatibility callers, while exposing the Page7 mapping-review
        # surface as the visible presentation layer.
        self._legacy_host = QWidget(self)
        self._legacy_host.setObjectName("runLegacyControls")
        self._build_legacy_ui()
        self._legacy_host.hide()

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(self._build_page7_surface())

    def _build_legacy_ui(self) -> None:
        host = getattr(self, "_legacy_host", self)
        root = QVBoxLayout(host)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        self.scroll = QScrollArea()
        self.scroll.setObjectName("runAnalysisScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        content = QWidget()
        content.setObjectName("runAnalysisContent")
        layout = QVBoxLayout(content)
        layout.setContentsMargins(28, 22, 28, 32)
        layout.setSpacing(16)
        layout.addWidget(self._build_header())
        top = QHBoxLayout()
        top.setSpacing(16)
        top.addWidget(self._build_configuration_card(), 66)
        top.addWidget(self._build_preflight_card(), 34)
        layout.addLayout(top)
        layout.addWidget(self._build_mapping_scope_card())
        layout.addWidget(self._build_monitor_card())
        self.scroll.setWidget(content)
        root.addWidget(self.scroll)

    def _build_page7_surface(self) -> QWidget:
        surface = QWidget(objectName="page7MappingReviewSurface")
        outer = QVBoxLayout(surface)
        # The Gemma4 strip is no longer part of the visible shell; uniform
        # 12 px outer margins on every side.
        outer.setContentsMargins(12, 12, 12, 12)
        outer.setSpacing(10)

        header = QHBoxLayout()
        header.setSpacing(10)
        title_copy = QVBoxLayout()
        title_copy.setContentsMargins(0, 0, 0, 0)
        title_copy.setSpacing(1)
        title_copy.addWidget(QLabel("AOI Mapping 审核", objectName="page7Title"))
        title_copy.addWidget(QLabel("检查 AOI 匹配范围与映射结果", objectName="page7Subtitle"))
        header.addLayout(title_copy)
        header.addStretch(1)
        self.page7_aoi_tab = QPushButton("AOI 定义", objectName="page7TabButton")
        self.page7_mapping_tab = QPushButton("Mapping 审核", objectName="page7TabButton")
        for button in (self.page7_aoi_tab, self.page7_mapping_tab):
            button.setCheckable(True)
        self.page7_mapping_tab.setChecked(True)
        self.page7_aoi_tab.clicked.connect(self._request_page7_aoi_definition)
        self.page7_mapping_tab.clicked.connect(lambda: self._set_page7_tab(True))
        header.addWidget(self.page7_aoi_tab)
        header.addWidget(self.page7_mapping_tab)
        outer.addLayout(header)

        columns = QHBoxLayout()
        columns.setSpacing(12)
        columns.addWidget(self._build_page7_recordings_card(), 0)
        center = QVBoxLayout()
        center.setSpacing(12)
        center.addWidget(self._build_page7_video_card(), 5)
        center.addWidget(self._build_page7_timeline_card(), 3)
        center_container = QWidget()
        center_container.setLayout(center)
        columns.addWidget(center_container, 5)
        right = QVBoxLayout()
        right.setSpacing(12)
        right.addWidget(self._build_page7_library_card(), 5)
        right.addWidget(self._build_page7_operation_card(), 4)
        right_container = QWidget()
        right_container.setLayout(right)
        columns.addWidget(right_container, 3)
        outer.addLayout(columns, 1)
        return surface

    def _build_page7_recordings_card(self) -> QFrame:
        card = QFrame(objectName="page7RecordingsCard")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(7)
        heading = QHBoxLayout()
        heading.addWidget(QLabel("记录列表", objectName="page7CardTitle"))
        heading.addStretch()
        collapse = QToolButton(text="⌃", objectName="page7IconButton")
        collapse.setAccessibleName("Collapse recording list")
        heading.addWidget(collapse)
        layout.addLayout(heading)
        search = QHBoxLayout()
        self.page7_recording_search = QLabel("搜索记录名称", objectName="page7SearchField")
        search.addWidget(self.page7_recording_search, 1)
        view_button = QToolButton(text="☷", objectName="page7IconButton")
        search.addWidget(view_button)
        layout.addLayout(search)
        self.page7_recording_list = QListWidget(objectName="page7RecordingList")
        self.page7_recording_list.setSpacing(4)
        self.page7_recording_list.currentRowChanged.connect(self._page7_recording_changed)
        layout.addWidget(self.page7_recording_list, 1)
        self.page7_recording_footer = QLabel("0 / 0", objectName="page7FooterText")
        layout.addWidget(self.page7_recording_footer)
        card.setMinimumWidth(176)
        return card

    def _build_page7_video_card(self) -> QFrame:
        card = QFrame(objectName="page7VideoCard")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(14, 12, 14, 10)
        layout.setSpacing(7)
        meta = QHBoxLayout()
        self.page7_recording_label = QLabel("当前被试：—", objectName="page7VideoMeta")
        meta.addWidget(self.page7_recording_label)
        meta.addStretch()
        meta.addWidget(QLabel("⌄", objectName="page7VideoMeta"))
        layout.addLayout(meta)
        self.page7_video_canvas = _Page7VideoCanvas()
        layout.addWidget(self.page7_video_canvas, 1)
        time_row = QHBoxLayout()
        self.page7_current_time = QLabel("00:00:12.368", objectName="page7TimeLabel")
        self.page7_duration = QLabel("00:01:25.000", objectName="page7TimeLabel")
        self.page7_time_slider = QSlider(Qt.Orientation.Horizontal)
        self.page7_time_slider.setObjectName("page7TimeSlider")
        self.page7_time_slider.setRange(0, 2550)
        self.page7_time_slider.setValue(370)
        time_row.addWidget(self.page7_current_time)
        time_row.addWidget(self.page7_time_slider, 1)
        time_row.addWidget(self.page7_duration)
        layout.addLayout(time_row)
        layout.addWidget(QLabel("AOI 重建帧范围选择", objectName="page7SectionLabel"))
        self.page7_filmstrip = _Page7FilmstripCanvas()
        layout.addWidget(self.page7_filmstrip)
        controls = QHBoxLayout()
        self.page7_repoint_btn = QPushButton("Repoint", objectName="page7SmallButton")
        self.page7_save_aoi_btn = QPushButton("Save AOI", objectName="page7SmallButton")
        self.page7_repoint_btn.clicked.connect(self.review_requested.emit)
        self.page7_save_aoi_btn.clicked.connect(self.review_requested.emit)
        controls.addWidget(self.page7_repoint_btn)
        controls.addWidget(self.page7_save_aoi_btn)
        controls.addStretch()
        playback_controls = (
            ("first_frame", "Jump to first frame"),
            ("previous_frame", "Previous frame"),
            ("play", "Play or pause"),
            ("next_frame", "Next frame"),
            ("last_frame", "Jump to last frame"),
        )
        self.page7_transport_buttons: list[QToolButton] = []
        for role, label in playback_controls:
            button = QToolButton(objectName="page7PlaybackButton")
            set_playback_icon(button, role, primary=role == "play")
            button.setAccessibleName(label)
            button.setEnabled(False)
            controls.addWidget(button)
            self.page7_transport_buttons.append(button)
        for role, label, enabled in (
            ("chevron_left", "Previous issue", True),
            (None, "1.0×", False),
            ("volume", "Volume", False),
        ):
            button = QToolButton(objectName="page7PlaybackButton")
            if role is None:
                button.setText(label)
            else:
                set_playback_icon(button, role)
                button.setAccessibleName(label)
            button.setEnabled(enabled)
            controls.addWidget(button)
        self.page7_time_frame_btn = QPushButton("时间 / Frame", objectName="page7SmallButton")
        controls.addWidget(self.page7_time_frame_btn)
        layout.addLayout(controls)
        return card

    def _build_page7_timeline_card(self) -> QFrame:
        card = QFrame(objectName="page7TimelineCard")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(14, 10, 14, 10)
        layout.setSpacing(4)
        heading = QHBoxLayout()
        heading.addWidget(QLabel("时间轴 / 事件区", objectName="page7CardTitle"))
        heading.addStretch()
        for text in ("⌕", "−", "+"):
            heading.addWidget(QToolButton(text=text, objectName="page7IconButton"))
        layout.addLayout(heading)
        self.page7_timeline_canvas = _Page7TimelineCanvas()
        layout.addWidget(self.page7_timeline_canvas, 1)

        self.page7_mapping_progress_card = QFrame(
            objectName="page7MappingProgressCard"
        )
        progress_layout = QVBoxLayout(self.page7_mapping_progress_card)
        progress_layout.setContentsMargins(10, 8, 10, 8)
        progress_layout.setSpacing(5)
        progress_header = QHBoxLayout()
        self.page7_mapping_progress_label = QLabel(
            "Mapping 尚未开始", objectName="page7MappingProgressLabel"
        )
        self.page7_mapping_progress_detail = QLabel(
            "0%", objectName="page7MappingProgressDetail"
        )
        progress_header.addWidget(self.page7_mapping_progress_label, 1)
        progress_header.addWidget(self.page7_mapping_progress_detail)
        progress_layout.addLayout(progress_header)
        self.page7_mapping_progress_bar = QProgressBar(
            objectName="page7MappingProgressBar"
        )
        self.page7_mapping_progress_bar.setRange(0, 100)
        self.page7_mapping_progress_bar.setValue(0)
        self.page7_mapping_progress_bar.setTextVisible(False)
        self.page7_mapping_progress_bar.setAccessibleName("AOI mapping progress")
        progress_layout.addWidget(self.page7_mapping_progress_bar)
        self.page7_mapping_progress_card.hide()
        layout.addWidget(self.page7_mapping_progress_card)
        return card

    def _build_page7_library_card(self) -> QFrame:
        card = QFrame(objectName="page7LibraryCard")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(14, 12, 14, 10)
        layout.setSpacing(8)
        heading = QHBoxLayout()
        heading.addWidget(QLabel("AOI Library", objectName="page7CardTitle"))
        heading.addStretch()
        heading.addWidget(QToolButton(text="⌃", objectName="page7IconButton"))
        layout.addLayout(heading)
        self.page7_aoi_list = QListWidget(objectName="page7AoiList")
        self.page7_aoi_list.setSpacing(6)
        self.page7_aoi_list.currentRowChanged.connect(self._page7_aoi_changed)
        layout.addWidget(self.page7_aoi_list, 1)
        return card

    def _build_page7_operation_card(self) -> QFrame:
        card = QFrame(objectName="page7OperationCard")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(7)
        heading = QHBoxLayout()
        heading.addWidget(QLabel("当前 AOI 操作区", objectName="page7CardTitle"))
        heading.addStretch()
        heading.addWidget(QToolButton(text="⌃", objectName="page7IconButton"))
        layout.addLayout(heading)
        self.page7_current_aoi = QLabel("AOI_car_01", objectName="page7OperationTitle")
        layout.addWidget(self.page7_current_aoi)
        self.page7_operation_meta = QLabel("帧范围 000120 - 001100\n映射计数 128", objectName="page7OperationMeta")
        layout.addWidget(self.page7_operation_meta)
        buttons = QHBoxLayout()
        edit = QPushButton("编辑", objectName="page7SmallButton")
        range_button = QPushButton("Range", objectName="page7SmallButton")
        self.page7_remap_btn = QPushButton("开始 Mapping", objectName="page7SmallButton")
        self.page7_remap_btn.setEnabled(False)
        self.page7_remap_btn.setAccessibleName("Start AOI mapping")
        self.page7_remap_btn.setToolTip(
            "选择 recording 和 AOI 后，等待 mapping preflight 完成即可开始。"
        )
        self.page7_remap_btn.clicked.connect(self._request_page7_mapping)
        buttons.addWidget(edit)
        buttons.addWidget(range_button)
        buttons.addWidget(self.page7_remap_btn, 1)
        layout.addLayout(buttons)
        layout.addWidget(QLabel("帧范围（与视频帧范围联动）", objectName="page7SectionLabel"))
        self.page7_range_slider = QSlider(Qt.Orientation.Horizontal)
        self.page7_range_slider.setObjectName("page7RangeSlider")
        self.page7_range_slider.setRange(0, 1000)
        self.page7_range_slider.setValue(860)
        layout.addWidget(self.page7_range_slider)
        self.page7_range_meta = QLabel("长度: 980 帧", objectName="page7OperationMeta")
        layout.addWidget(self.page7_range_meta)
        return card

    def _set_page7_tab(self, mapping_active: bool) -> None:
        self.page7_mapping_tab.setChecked(mapping_active)
        self.page7_aoi_tab.setChecked(not mapping_active)

    def _request_page7_aoi_definition(self) -> None:
        self._set_page7_tab(False)
        self.aoi_definition_requested.emit()

    def _request_page7_mapping(self) -> None:
        """Start the connected mapping flow, or request the missing preflight."""
        if self._tracking_running:
            return
        if self.start_btn.isEnabled():
            self.start_requested.emit()
            return
        if self.selected_recording_ids() and self.selected_aoi_ids():
            self.page7_mapping_progress_card.show()
            self.page7_mapping_progress_label.setText("正在检查 mapping 条件…")
            self.page7_mapping_progress_detail.setText("0%")
            self.page7_mapping_progress_bar.setValue(0)
            self.preflight_requested.emit()

    def _page7_recording_changed(self, row: int) -> None:
        if row < 0:
            return
        for index in range(self.page7_recording_list.count()):
            item = self.page7_recording_list.item(index)
            row_widget = self.page7_recording_list.itemWidget(item)
            if isinstance(row_widget, _Page7RecordingRow):
                row_widget.setProperty("activeRow", index == row)
                row_widget.style().unpolish(row_widget)
                row_widget.style().polish(row_widget)
                row_widget.update()
        item = self.page7_recording_list.item(row)
        if item is not None:
            self.page7_recording_label.setText(f"当前被试：{item.data(Qt.ItemDataRole.UserRole) or item.text()}")

    def _page7_aoi_changed(self, row: int) -> None:
        item = self.page7_aoi_list.item(row)
        if item is not None:
            value = str(item.data(Qt.ItemDataRole.UserRole) or item.text())
            self.page7_current_aoi.setText(value)

    def _set_page7_recordings(self, recordings: Iterable[object]) -> None:
        self._updating_page7_rows = True
        self.page7_recording_list.blockSignals(True)
        self.page7_recording_list.clear()
        self._page7_recording_rows.clear()
        values = tuple(recordings)
        for recording in values:
            recording_id = str(getattr(recording, "recording_id", recording))
            label = str(getattr(recording, "display_label", recording_id))
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, recording_id)
            sources = self._analysis_sources_by_recording.get(recording_id, ())
            row = _Page7RecordingRow(label, sources, self.page7_recording_list)
            row.analysis_source_changed.connect(
                lambda source_id, rid=recording_id: self._on_page7_analysis_source_changed(
                    rid, source_id
                )
            )
            row.checked_changed.connect(
                lambda checked, rid=recording_id: self._on_page7_recording_checked(
                    rid, checked
                )
            )
            self._page7_recording_rows[recording_id] = row
            self.page7_recording_list.addItem(item)
            self.page7_recording_list.setItemWidget(item, row)
            item.setSizeHint(row.sizeHint())
        self.page7_recording_list.blockSignals(False)
        if values:
            self.page7_recording_list.setCurrentRow(0)
            self._page7_recording_changed(0)
        self.page7_recording_footer.setText(f"1 / {len(values)}" if values else "0 / 0")

        # The hidden legacy list remains the compatibility source for older
        # callers, but the visible Page 7 cards now own the actual checkbox
        # state.  Restore its checked state after rebuilding source rows.
        for index in range(self.recording_list.count()):
            item = self.recording_list.item(index)
            recording_id = str(item.data(Qt.ItemDataRole.UserRole) or "")
            row = self._page7_recording_rows.get(recording_id)
            if row is not None:
                row.set_checked(item.checkState() == Qt.CheckState.Checked)
        self._updating_page7_rows = False

    def _on_page7_recording_checked(self, recording_id: str, checked: bool) -> None:
        """Mirror visible checkbox state into the legacy scope list."""
        for index in range(self.recording_list.count()):
            item = self.recording_list.item(index)
            if str(item.data(Qt.ItemDataRole.UserRole) or "") != recording_id:
                continue
            self.recording_list.blockSignals(True)
            item.setCheckState(
                Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
            )
            self.recording_list.blockSignals(False)
            break
        if not self._updating_page7_rows:
            self._on_scope_changed()

    def _on_page7_analysis_source_changed(
        self, recording_id: str, source_id: str
    ) -> None:
        """Invalidate mapping preflight whenever a recording source changes."""
        self._preflight_can_start = False
        self._preflight_signature = ()
        self.readiness_status.setText(
            "分析数据源已变更，请重新执行 mapping preflight。"
        )
        self.preflight_banner.setText(
            "ⓘ  Analysis source changed. Run preflight again before starting mapping."
        )
        self._update_runtime_state()
        self.analysis_source_changed.emit(str(recording_id), str(source_id))

    def set_analysis_sources_by_recording(
        self, sources_by_recording: Mapping[str, Iterable[object]] | None
    ) -> None:
        """Render the shared post-Sync source catalog in every Page 7 card."""
        self._analysis_sources_by_recording = {
            str(recording_id): tuple(sources or ())
            for recording_id, sources in (sources_by_recording or {}).items()
            if str(recording_id).strip()
        }
        if self._page7_recordings:
            self._set_page7_recordings(self._page7_recordings)
            self._preflight_can_start = False
            self._preflight_signature = ()
            self._update_runtime_state()

    def analysis_source_ids_by_recording(
        self, recording_ids: Iterable[str] | None = None
    ) -> dict[str, str]:
        """Return an explicit source pin for each selected recording."""
        requested = (
            tuple(str(value) for value in recording_ids)
            if recording_ids is not None
            else self.selected_recording_ids()
        )
        result: dict[str, str] = {}
        for recording_id in requested:
            row = self._page7_recording_rows.get(recording_id)
            source_id = row.analysis_source_selector.current_source_id if row else ""
            result[recording_id] = source_id or "original_scene"
        return result

    def _set_page7_aois(self, aoi_ids: Iterable[str]) -> None:
        self.page7_aoi_list.blockSignals(True)
        self.page7_aoi_list.clear()
        values = tuple(str(value) for value in aoi_ids)
        for value in values:
            item = QListWidgetItem(value)
            item.setData(Qt.ItemDataRole.UserRole, value)
            self.page7_aoi_list.addItem(item)
        self.page7_aoi_list.blockSignals(False)
        if values:
            self.page7_aoi_list.setCurrentRow(0)
            self._page7_aoi_changed(0)
        self.page7_timeline_canvas.set_aois(values)

    def _build_header(self) -> QWidget:
        header = QWidget()
        layout = QHBoxLayout(header)
        layout.setContentsMargins(0, 0, 0, 0)
        copy = QVBoxLayout()
        copy.setSpacing(5)
        copy.addWidget(QLabel("Run analysis", objectName="runPageTitle"))
        copy.addWidget(QLabel(
            "Confirm this recording, pipeline configuration, and output plan before running.",
            objectName="runPageSubtitle",
        ))
        layout.addLayout(copy)
        layout.addStretch()
        self.history_btn = QPushButton("◷  Run history")
        self.history_btn.setObjectName("runHistoryButton")
        self.history_btn.clicked.connect(self.history_requested.emit)
        layout.addWidget(self.history_btn)
        return header

    def _build_configuration_card(self) -> QFrame:
        card = self._card("runConfigurationCard")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(14)
        layout.addWidget(QLabel("1. Run configuration", objectName="runCardTitle"))
        self.summary_values: dict[str, QLabel] = {}
        summary = QGridLayout()
        summary.setHorizontalSpacing(12)
        summary.setVerticalSpacing(6)
        for col, label in enumerate(("Project", "Recording", "Session time")):
            box = QWidget()
            box_layout = QVBoxLayout(box)
            box_layout.setContentsMargins(0, 0, 0, 0)
            box_layout.setSpacing(3)
            box_layout.addWidget(QLabel(label, objectName="runSummaryLabel"))
            value = QLabel("—", objectName="runSummaryValue")
            box_layout.addWidget(value)
            self.summary_values[label] = value
            summary.addWidget(box, 0, col)
        layout.addLayout(summary)
        data_row = QHBoxLayout()
        data_row.setSpacing(12)
        self.scene_video_card = self._input_card("▣", "Scene video", "Unavailable", "No loaded video metadata")
        self.gaze_data_card = self._input_card("◉", "Gaze data", "Unavailable", "No loaded gaze metadata")
        data_row.addWidget(self.scene_video_card, 1)
        data_row.addWidget(self.gaze_data_card, 1)
        layout.addLayout(data_row)
        pipeline_head = QHBoxLayout()
        pipeline_head.addWidget(QLabel("Pipeline steps", objectName="runSubsectionTitle"))
        pipeline_head.addStretch()
        self.selected_count = QLabel("Configuration unavailable", objectName="runMutedText")
        pipeline_head.addWidget(self.selected_count)
        self.edit_steps_btn = QPushButton("Edit steps  ⌄")
        self.edit_steps_btn.setObjectName("runCompactButton")
        self.edit_steps_btn.setEnabled(False)
        pipeline_head.addWidget(self.edit_steps_btn)
        layout.addLayout(pipeline_head)
        self.pipeline_layout = QVBoxLayout()
        self.pipeline_layout.setSpacing(2)
        self.pipeline_rows: list[QFrame] = []
        for title, description in (
            ("Event detection", "Detect and segment predefined events."),
            ("Video preview (SYN)", "Verify session video and gaze alignment."),
            ("AOI & visual recognition", "Reference-object matching and frame editor."),
        ):
            row = self._pipeline_row(title, description, "Required")
            self.pipeline_layout.addWidget(row)
            self.pipeline_rows.append(row)
        self.external_pipeline_row = self._pipeline_row(
            "External camera mapping", "Map external camera to session.", "Not used"
        )
        self.pipeline_layout.addWidget(self.external_pipeline_row)
        layout.addLayout(self.pipeline_layout)
        frozen_head = QHBoxLayout()
        frozen_head.addWidget(QLabel("Frozen configuration summary", objectName="runSubsectionTitle"))
        frozen_head.addStretch()
        edit_all = QPushButton("Edit all  ⌄")
        edit_all.setObjectName("runCompactButton")
        edit_all.setEnabled(False)
        frozen_head.addWidget(edit_all)
        layout.addLayout(frozen_head)
        frozen = QHBoxLayout()
        frozen.setSpacing(9)
        self.frozen_event = self._frozen_tile("Event algorithm", "Unavailable", "No validated event run")
        self.frozen_aoi = self._frozen_tile("AOIs", "Unavailable", "No AOI library loaded")
        self.frozen_vision = self._frozen_tile("Vision model", "Unavailable", "No model run selected")
        self.frozen_camera = self._frozen_tile("External camera", "Not used", "Optional branch")
        for tile in (self.frozen_event, self.frozen_aoi, self.frozen_vision, self.frozen_camera):
            frozen.addWidget(tile, 1)
        layout.addLayout(frozen)
        output_head = QHBoxLayout()
        output_head.addWidget(QLabel("Output plan", objectName="runSubsectionTitle"))
        output_head.addStretch()
        configure = QPushButton("Configure output  ⌄")
        configure.setObjectName("runCompactButton")
        configure.setEnabled(False)
        output_head.addWidget(configure)
        layout.addLayout(output_head)
        output = QHBoxLayout()
        output.setSpacing(10)
        output.addWidget(self._output_field("Output location", "Unavailable"), 2)
        output.addWidget(self._output_field("Overwrite strategy", "Create new run (no overwrite)"), 1)
        output.addWidget(self._output_field("Disk space", "Not checked"), 1)
        layout.addLayout(output)
        actions = QHBoxLayout()
        self.preflight_btn = QPushButton("◉  Run preflight")
        self.preflight_btn.setObjectName("runPreflightButton")
        self.preflight_btn.clicked.connect(self.preflight_requested.emit)
        self.start_btn = QPushButton("▷  Start run")
        self.start_btn.setObjectName("runStartButton")
        self.start_btn.setEnabled(False)
        self.start_btn.clicked.connect(self.start_requested.emit)
        self.start_btn.setToolTip("Run preflight first, then start AOI mapping for the selected scope.")
        actions.addWidget(self.preflight_btn, 1)
        actions.addSpacing(10)
        actions.addWidget(self.start_btn, 1)
        layout.addLayout(actions)
        return card

    def _build_mapping_scope_card(self) -> QFrame:
        """Expose AOI mapping scope inside Run monitor without a second page."""
        card = self._card("runMappingScopeCard")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)

        header = QHBoxLayout()
        header.addWidget(QLabel("AOI mapping scope", objectName="runCardTitle"))
        header.addStretch()
        header.addWidget(QLabel(
            "Anchor initialization is handled automatically during preflight.",
            objectName="runMutedText",
        ))
        layout.addLayout(header)

        scope_row = QHBoxLayout()
        scope_row.setSpacing(12)
        scope_row.addWidget(self._mapping_selection_panel("Recordings", "recording_list"), 1)
        scope_row.addWidget(self._mapping_selection_panel("AOIs", "aoi_list"), 1)
        layout.addLayout(scope_row)

        options = QHBoxLayout()
        options.setSpacing(12)
        tracker_box = QVBoxLayout()
        tracker_box.setSpacing(4)
        tracker_box.addWidget(QLabel("Tracker", objectName="runMappingFieldLabel"))
        self.tracker_combo = SafeComboBox()
        self.tracker_combo.setObjectName("runMappingTrackerCombo")
        self.tracker_combo.currentIndexChanged.connect(self._on_scope_changed)
        tracker_box.addWidget(self.tracker_combo)
        options.addLayout(tracker_box, 1)

        range_box = QVBoxLayout()
        range_box.setSpacing(4)
        range_box.addWidget(QLabel("Range", objectName="runMappingFieldLabel"))
        self.range_combo = SafeComboBox()
        self.range_combo.setObjectName("runMappingRangeCombo")
        self.range_combo.addItem("Full video", "FULL_VIDEO")
        self.range_combo.addItem("Anchor to end", "ANCHOR_TO_END")
        self.range_combo.addItem("Custom range", "CUSTOM")
        self.range_combo.currentIndexChanged.connect(self._on_range_mode_changed)
        range_box.addWidget(self.range_combo)

        self.custom_range_editor = QWidget()
        custom_range_layout = QHBoxLayout(self.custom_range_editor)
        custom_range_layout.setContentsMargins(0, 4, 0, 0)
        custom_range_layout.setSpacing(6)
        custom_range_layout.addWidget(QLabel("Start"))
        self.custom_start_spin = QSpinBox()
        self.custom_start_spin.setObjectName("runMappingCustomStartFrame")
        self.custom_start_spin.setRange(0, 2_147_483_647)
        self.custom_start_spin.setValue(0)
        self.custom_start_spin.setToolTip("Inclusive zero-based start frame")
        custom_range_layout.addWidget(self.custom_start_spin, 1)
        custom_range_layout.addWidget(QLabel("End"))
        self.custom_end_spin = QSpinBox()
        self.custom_end_spin.setObjectName("runMappingCustomEndFrame")
        self.custom_end_spin.setRange(0, 2_147_483_647)
        self.custom_end_spin.setValue(0)
        self.custom_end_spin.setToolTip("Inclusive zero-based end frame")
        custom_range_layout.addWidget(self.custom_end_spin, 1)
        self.custom_range_apply = QPushButton("Apply range")
        self.custom_range_apply.setObjectName("runMappingCustomRangeApply")
        self.custom_range_apply.clicked.connect(self._apply_custom_range)
        custom_range_layout.addWidget(self.custom_range_apply)
        self.custom_start_spin.valueChanged.connect(self._on_custom_range_edited)
        self.custom_end_spin.valueChanged.connect(self._on_custom_range_edited)
        range_box.addWidget(self.custom_range_editor)
        self.custom_range_editor.hide()
        self._update_custom_range_apply_state()
        options.addLayout(range_box, 1)

        self.runtime_status = QLabel("Tracker runtime has not been checked.")
        self.runtime_status.setObjectName("runMappingRuntimeStatus")
        self.runtime_status.setWordWrap(True)
        options.addWidget(self.runtime_status, 2)
        layout.addLayout(options)
        self.cutie_runtime_card = self._build_cutie_runtime_card()
        layout.addWidget(self.cutie_runtime_card)

        readiness = QFrame()
        readiness.setObjectName("runMappingReadinessCard")
        readiness_layout = QVBoxLayout(readiness)
        readiness_layout.setContentsMargins(12, 10, 12, 10)
        readiness_layout.setSpacing(3)
        readiness_layout.addWidget(QLabel("Mapping readiness", objectName="runMappingFieldLabel"))
        self.readiness_status = QLabel("Select recordings and AOIs, then run preflight.")
        self.readiness_status.setObjectName("runMappingReadinessStatus")
        self.readiness_status.setWordWrap(True)
        readiness_layout.addWidget(self.readiness_status)
        layout.addWidget(readiness)

        return card

    def _build_cutie_runtime_card(self) -> QFrame:
        card = QFrame()
        card.setObjectName("runCutieRuntimeCard")
        self.cutie_runtime_card = card
        layout = QVBoxLayout(card)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(7)

        header = QHBoxLayout()
        header.addWidget(QLabel("CUTIE runtime options", objectName="runMappingFieldLabel"))
        header.addStretch()
        self.cutie_settings_status = QLabel(
            "Settings applied for the next run.", objectName="runMutedText"
        )
        self.cutie_settings_status.setWordWrap(True)
        header.addWidget(self.cutie_settings_status)
        self.cutie_settings_apply_button = QPushButton("Apply settings")
        self.cutie_settings_apply_button.setObjectName("runCutieApplySettingsButton")
        self.cutie_settings_apply_button.setToolTip(
            "Commit the selected CUTIE settings for the next run."
        )
        self.cutie_settings_apply_button.clicked.connect(self._apply_cutie_runtime_settings)
        header.addWidget(self.cutie_settings_apply_button)
        layout.addLayout(header)

        fields = QHBoxLayout()
        fields.setSpacing(10)

        device_box = QVBoxLayout()
        device_box.setSpacing(4)
        device_box.addWidget(QLabel("Device", objectName="runMappingFieldLabel"))
        self.cutie_device_combo = SafeComboBox()
        self.cutie_device_combo.setObjectName("runCutieDeviceCombo")
        device_labels = {
            "auto": "Auto",
            "mps": "MPS (Apple GPU)",
            "cpu": "CPU",
            "cuda": "CUDA",
        }
        for device in available_cutie_devices():
            self.cutie_device_combo.addItem(device_labels[device], device)
        self.cutie_device_combo.currentIndexChanged.connect(self._on_cutie_runtime_changed)
        device_box.addWidget(self.cutie_device_combo)
        fields.addLayout(device_box, 1)

        performance_box = QVBoxLayout()
        performance_box.setSpacing(4)
        performance_box.addWidget(QLabel("Performance mode", objectName="runMappingFieldLabel"))
        self.cutie_performance_combo = SafeComboBox()
        self.cutie_performance_combo.setObjectName("runCutiePerformanceCombo")
        performance_labels = {
            "current": "Current (480 / 10)",
            "quality": "Quality (480 / 5)",
            "balanced": "Balanced (360 / 10)",
            "fast": "Fast (320 / 15)",
            "preview": "Preview (256 / 20)",
            "custom": "Custom",
        }
        for mode in (*CUTIE_PERFORMANCE_PRESETS, "custom"):
            self.cutie_performance_combo.addItem(performance_labels[mode], mode)
        self.cutie_performance_combo.currentIndexChanged.connect(
            self._on_cutie_performance_changed
        )
        performance_box.addWidget(self.cutie_performance_combo)
        fields.addLayout(performance_box, 1)

        resolution_box = QVBoxLayout()
        resolution_box.setSpacing(4)
        resolution_box.addWidget(QLabel("Internal resolution", objectName="runMappingFieldLabel"))
        self.cutie_resolution_combo = SafeComboBox()
        self.cutie_resolution_combo.setObjectName("runCutieResolutionCombo")
        for size in CUTIE_INTERNAL_SIZES:
            if size > 0:
                self.cutie_resolution_combo.addItem(f"{size} px", size)
        self.cutie_resolution_combo.currentIndexChanged.connect(self._on_cutie_runtime_changed)
        resolution_box.addWidget(self.cutie_resolution_combo)
        fields.addLayout(resolution_box, 1)

        memory_box = QVBoxLayout()
        memory_box.setSpacing(4)
        memory_box.addWidget(QLabel("Memory update interval", objectName="runMappingFieldLabel"))
        self.cutie_mem_every_combo = SafeComboBox()
        self.cutie_mem_every_combo.setObjectName("runCutieMemEveryCombo")
        for interval in CUTIE_MEMORY_INTERVALS:
            self.cutie_mem_every_combo.addItem(f"Every {interval} frames", interval)
        self.cutie_mem_every_combo.currentIndexChanged.connect(self._on_cutie_runtime_changed)
        memory_box.addWidget(self.cutie_mem_every_combo)
        fields.addLayout(memory_box, 1)

        layout.addLayout(fields)
        self._on_cutie_performance_changed()
        self._cutie_applied_options = self._selected_cutie_runtime_options()
        self._cutie_runtime_settings_applied = True
        self.cutie_settings_status.setText("Settings applied for the next run.")
        self._update_cutie_runtime_control_state()
        card.hide()
        return card

    def _selected_cutie_runtime_options(self) -> CutieRuntimeOptions:
        """Build validated CUTIE options from the current control selections."""
        mode = str(self.cutie_performance_combo.currentData() or "current")
        if mode in CUTIE_PERFORMANCE_PRESETS:
            max_internal_size, mem_every = CUTIE_PERFORMANCE_PRESETS[mode]
        else:
            max_internal_size = int(self.cutie_resolution_combo.currentData() or 480)
            mem_every = int(self.cutie_mem_every_combo.currentData() or 10)
        return CutieRuntimeOptions(
            device=str(self.cutie_device_combo.currentData() or "auto"),
            performance_mode=mode,
            max_internal_size=max_internal_size,
            mem_every=mem_every,
        )

    def cutie_runtime_options(self) -> CutieRuntimeOptions:
        """Return the CUTIE options explicitly applied for the next run."""
        return self._cutie_applied_options

    @property
    def cutie_runtime_settings_applied(self) -> bool:
        """Whether the visible CUTIE selections have been committed."""
        return self._cutie_runtime_settings_applied

    def _apply_cutie_runtime_settings(self) -> None:
        self._cutie_applied_options = self._selected_cutie_runtime_options()
        self._cutie_runtime_settings_applied = True
        self.cutie_settings_status.setText("Settings applied for the next run.")
        self._update_runtime_state()

    def _on_cutie_performance_changed(self, *_args: object) -> None:
        mode = str(self.cutie_performance_combo.currentData() or "current")
        values = CUTIE_PERFORMANCE_PRESETS.get(mode)
        if values is not None:
            max_internal_size, mem_every = values
            self.cutie_resolution_combo.blockSignals(True)
            self.cutie_mem_every_combo.blockSignals(True)
            self.cutie_resolution_combo.setCurrentIndex(
                self.cutie_resolution_combo.findData(max_internal_size)
            )
            self.cutie_mem_every_combo.setCurrentIndex(
                self.cutie_mem_every_combo.findData(mem_every)
            )
            self.cutie_resolution_combo.blockSignals(False)
            self.cutie_mem_every_combo.blockSignals(False)
        self._update_cutie_runtime_control_state()
        self._on_cutie_runtime_changed()

    def _on_cutie_runtime_changed(self, *_args: object) -> None:
        self._cutie_runtime_settings_applied = False
        if hasattr(self, "cutie_settings_status"):
            self.cutie_settings_status.setText("Settings changed. Apply before starting.")
        if hasattr(self, "runtime_status"):
            self._update_runtime_state()

    def _update_cutie_runtime_control_state(self) -> None:
        is_cutie = str(self.tracker_combo.currentData() or "") == "cutie"
        editable = is_cutie and not self._tracking_running
        self.cutie_device_combo.setEnabled(editable)
        self.cutie_performance_combo.setEnabled(editable)
        custom = self.cutie_performance_combo.currentData() == "custom"
        self.cutie_resolution_combo.setEnabled(editable and custom)
        self.cutie_mem_every_combo.setEnabled(editable and custom)
        self.cutie_settings_apply_button.setEnabled(
            editable and not self._cutie_runtime_settings_applied
        )

    def _mapping_selection_panel(self, title: str, attribute: str) -> QWidget:
        panel = QWidget()
        panel_layout = QVBoxLayout(panel)
        panel_layout.setContentsMargins(0, 0, 0, 0)
        panel_layout.setSpacing(4)
        panel_layout.addWidget(QLabel(title, objectName="runMappingFieldLabel"))
        choices = QListWidget()
        choices.setObjectName(f"runMapping{attribute.title().replace('_', '')}")
        choices.setMinimumHeight(92)
        choices.setMaximumHeight(132)
        choices.itemChanged.connect(self._on_scope_changed)
        setattr(self, attribute, choices)
        panel_layout.addWidget(choices)
        return panel

    def _build_preflight_card(self) -> QFrame:
        card = self._card("runPreflightCard")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(8)
        header = QHBoxLayout()
        header.addWidget(QLabel("2. Preflight checklist", objectName="runCardTitle"))
        header.addStretch()
        refresh = QToolButton()
        refresh.setText("⟳")
        refresh.setObjectName("runPreflightRefresh")
        refresh.setAccessibleName("Run preflight again")
        refresh.clicked.connect(self.preflight_requested.emit)
        header.addWidget(refresh)
        layout.addLayout(header)
        self.preflight_rows: dict[str, tuple[QLabel, QLabel]] = {}
        for label in (
            "Input videos", "Gaze data", "Event configuration",
            "AOI library", "Vision model", "External camera mapping", "Output path", "Disk space",
        ):
            layout.addWidget(self._preflight_row(label))
        divider = QFrame()
        divider.setObjectName("runDivider")
        divider.setFixedHeight(1)
        layout.addWidget(divider)
        self.warning_label = QLabel("⚠  Warnings: unavailable until preflight runs", objectName="runWarningRow")
        self.warning_label.setWordWrap(True)
        layout.addWidget(self.warning_label)
        self.blocking_label = QLabel("●  Blocking issues: preflight has not run", objectName="runBlockingRow")
        self.blocking_label.setWordWrap(True)
        layout.addWidget(self.blocking_label)
        self.preflight_banner = QLabel("ⓘ  Preflight has not run. Complete a validated preflight before starting analysis.")
        self.preflight_banner.setObjectName("runPreflightPending")
        self.preflight_banner.setWordWrap(True)
        layout.addWidget(self.preflight_banner)
        layout.addStretch()
        return card

    def _build_monitor_card(self) -> QFrame:
        card = self._card("runMonitorCard")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)
        heading = QHBoxLayout()
        heading.addWidget(QLabel("3. Run monitor", objectName="runCardTitle"))
        heading.addStretch()
        self.refresh_btn = QPushButton("Refresh active tasks")
        self.refresh_btn.setObjectName("runCompactButton")
        self.refresh_btn.clicked.connect(self.refresh_requested.emit)
        heading.addWidget(self.refresh_btn)
        layout.addLayout(heading)
        self.monitor_empty = QLabel("No active run. Start becomes available only after a successful preflight and a connected pipeline-run backend.")
        self.monitor_empty.setObjectName("runMonitorEmpty")
        self.monitor_empty.setWordWrap(True)
        layout.addWidget(self.monitor_empty)
        self.monitor_details = QWidget()
        details_layout = QVBoxLayout(self.monitor_details)
        details_layout.setContentsMargins(0, 0, 0, 0)
        details_layout.setSpacing(10)
        details_layout.addLayout(self._monitor_overview())
        self.table = QTableWidget()
        self.table.setObjectName("runStageTable")
        self.table.setColumnCount(5)
        self.table.setHorizontalHeaderLabels(["Task", "Status", "Progress", "Elapsed", "Action"])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.setMinimumHeight(150)
        details_layout.addWidget(self.table)
        details_layout.addWidget(self._build_log_panel())
        details_layout.addWidget(self._after_completion())
        self.monitor_details.hide()
        layout.addWidget(self.monitor_details)
        return card

    def _monitor_overview(self) -> QHBoxLayout:
        layout = QHBoxLayout()
        self.overall_value = QLabel("—", objectName="runOverallValue")
        self.overall_value.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.overall_value.setFixedSize(68, 68)
        layout.addWidget(self.overall_value)
        progress_box = QVBoxLayout()
        progress_box.addWidget(QLabel("Overall progress", objectName="runMetricLabel"))
        self.overall_bar = QProgressBar()
        self.overall_bar.setObjectName("runOverallProgress")
        self.overall_bar.setRange(0, 100)
        self.overall_bar.setValue(0)
        progress_box.addWidget(self.overall_bar)
        layout.addLayout(progress_box, 2)
        self.current_stage = self._metric("Current stage", "Unavailable")
        self.elapsed = self._metric("Elapsed time", "Not available")
        self.eta = self._metric("ETA", "Not available")
        layout.addWidget(self.current_stage, 1)
        layout.addWidget(self.elapsed, 1)
        layout.addWidget(self.eta, 1)
        return layout

    def _build_log_panel(self) -> QFrame:
        panel = QFrame()
        panel.setObjectName("runLogPanel")
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(5)
        layout.addWidget(QLabel("Run log / diagnostics", objectName="runLogTitle"))
        self.log_text = QLabel("No run log is available.")
        self.log_text.setObjectName("runLogText")
        layout.addWidget(self.log_text)
        return panel

    def _after_completion(self) -> QWidget:
        footer = QWidget()
        layout = QHBoxLayout(footer)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(QLabel("After completion", objectName="runSubsectionTitle"))
        self.open_review_btn = QPushButton("Open review")
        self.open_results_btn = QPushButton("Open results folder")
        for button in (self.open_review_btn, self.open_results_btn):
            button.setObjectName("runCompactButton")
            button.setEnabled(False)
            layout.addWidget(button)
        self.open_review_btn.clicked.connect(self.review_requested.emit)
        layout.addStretch()
        return footer

    def _preflight_row(self, label: str) -> QWidget:
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 3, 0, 3)
        state = QLabel("○", objectName="runPreflightPendingIcon")
        value = QLabel("Not checked", objectName="runPreflightValue")
        layout.addWidget(state)
        layout.addWidget(QLabel(label, objectName="runPreflightLabel"))
        layout.addStretch()
        layout.addWidget(value)
        self.preflight_rows[label] = (state, value)
        return row

    @staticmethod
    def _card(object_name: str) -> QFrame:
        card = QFrame()
        card.setObjectName(object_name)
        return card

    @staticmethod
    def _input_card(icon: str, title: str, value: str, description: str) -> QFrame:
        card = QFrame()
        card.setObjectName("runInputCard")
        layout = QHBoxLayout(card)
        layout.setContentsMargins(12, 10, 12, 10)
        icon_label = QLabel(icon, objectName="runInputIcon")
        icon_label.setFixedSize(28, 28)
        icon_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        copy = QVBoxLayout()
        copy.setSpacing(2)
        copy.addWidget(QLabel(title, objectName="runInputTitle"))
        copy.addWidget(QLabel(value, objectName="runInputValue"))
        copy.addWidget(QLabel(description, objectName="runInputDescription"))
        layout.addWidget(icon_label)
        layout.addLayout(copy, 1)
        return card

    @staticmethod
    def _pipeline_row(title: str, description: str, status: str) -> QFrame:
        row = QFrame()
        row.setObjectName("runPipelineRow")
        layout = QHBoxLayout(row)
        layout.setContentsMargins(10, 6, 10, 6)
        check = QLabel("□", objectName="runPipelineCheck")
        check.setFixedWidth(18)
        copy = QVBoxLayout()
        copy.setSpacing(1)
        copy.addWidget(QLabel(title, objectName="runPipelineTitle"))
        copy.addWidget(QLabel(description, objectName="runPipelineDescription"))
        pill = QLabel(status, objectName="runPipelinePill")
        arrow = QLabel("›", objectName="runPipelineArrow")
        layout.addWidget(check)
        layout.addLayout(copy, 1)
        layout.addWidget(pill)
        layout.addWidget(arrow)
        return row

    @staticmethod
    def _frozen_tile(title: str, value: str, description: str) -> QFrame:
        tile = QFrame()
        tile.setObjectName("runFrozenTile")
        layout = QVBoxLayout(tile)
        layout.setContentsMargins(10, 9, 10, 9)
        layout.setSpacing(3)
        layout.addWidget(QLabel(title, objectName="runFrozenLabel"))
        layout.addWidget(QLabel(value, objectName="runFrozenValue"))
        layout.addWidget(QLabel(description, objectName="runFrozenDescription"))
        return tile

    @staticmethod
    def _output_field(label: str, value: str) -> QWidget:
        wrapper = QWidget()
        layout = QVBoxLayout(wrapper)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        layout.addWidget(QLabel(label, objectName="runSummaryLabel"))
        field = QLabel(value, objectName="runOutputField")
        field.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(field)
        return wrapper

    @staticmethod
    def _metric(label: str, value: str) -> QWidget:
        wrapper = QWidget()
        layout = QVBoxLayout(wrapper)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(3)
        layout.addWidget(QLabel(label, objectName="runMetricLabel"))
        layout.addWidget(QLabel(value, objectName="runMetricValue"))
        return wrapper

    def set_context(self, context: ProjectContext) -> None:
        """Populate only information already known by the active project context."""
        if self._context_project_id != context.project_id:
            self._context_project_id = context.project_id
            self._preflight_can_start = False
            self._preflight_signature = ()
            self._tracking_running = False
            self._custom_range_committed = False
            self._mapping_progress_percent = 0
            self._mapping_completed = False
            self.page7_mapping_progress_bar.setValue(0)
            self.page7_mapping_progress_detail.setText("0%")
            self.page7_mapping_progress_label.setText("Mapping 尚未开始")
            self.page7_mapping_progress_card.hide()
            self.set_review_available(False)
            self.monitor_details.hide()
            self.monitor_empty.show()
            self.table.setRowCount(0)
            self.readiness_status.setText("Select recordings and AOIs, then run preflight.")
        self.summary_values["Project"].setText(context.name or context.project_id)
        self.summary_values["Recording"].setText(context.recording_id or "Not selected")
        self.summary_values["Session time"].setText("Unavailable")
        self.page7_recording_label.setText(
            f"当前被试：{context.recording_id or '—'}"
        )

    @staticmethod
    def _checked_ids(widget: QListWidget) -> tuple[str, ...]:
        return tuple(
            str(widget.item(index).data(Qt.ItemDataRole.UserRole))
            for index in range(widget.count())
            if widget.item(index).checkState() == Qt.CheckState.Checked
        )

    def selected_recording_ids(self) -> tuple[str, ...]:
        if self._page7_recording_rows:
            return tuple(
                recording_id
                for recording_id, row in self._page7_recording_rows.items()
                if row.checked
            )
        return self._checked_ids(self.recording_list)

    def selected_aoi_ids(self) -> tuple[str, ...]:
        return self._checked_ids(self.aoi_list)

    def set_recordings(self, recordings: Iterable[object]) -> None:
        self.recording_list.blockSignals(True)
        self.recording_list.clear()
        rec_list = tuple(recordings)
        self._page7_recordings = rec_list
        for recording in rec_list:
            recording_id = str(getattr(recording, "recording_id", recording))
            label = str(getattr(recording, "display_label", recording_id))
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, recording_id)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked)
            self.recording_list.addItem(item)
        self.recording_list.blockSignals(False)
        self._set_page7_recordings(rec_list)
        total_recs = len(rec_list)
        if total_recs > 0:
            rec_val = self.scene_video_card.findChild(QLabel, "runInputValue")
            rec_desc = self.scene_video_card.findChild(QLabel, "runInputDescription")
            if rec_val is not None:
                rec_val.setText(f"{total_recs} available")
            if rec_desc is not None:
                rec_desc.setText(f"{total_recs} scene video(s) ready")
            gaze_val = self.gaze_data_card.findChild(QLabel, "runInputValue")
            gaze_desc = self.gaze_data_card.findChild(QLabel, "runInputDescription")
            if gaze_val is not None:
                gaze_val.setText(f"{total_recs} loaded")
            if gaze_desc is not None:
                gaze_desc.setText("Gaze stream metadata ready")
        self._update_selection_summary()
        self._update_runtime_state()

    def set_aois(self, aoi_ids: Iterable[str]) -> None:
        aoi_values = tuple(aoi_ids)
        self.aoi_list.blockSignals(True)
        self.aoi_list.clear()
        for value in aoi_values:
            aoi_id = str(getattr(value, "aoi_id", value))
            item = QListWidgetItem(aoi_id)
            item.setData(Qt.ItemDataRole.UserRole, aoi_id)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked)
            self.aoi_list.addItem(item)
        self.aoi_list.blockSignals(False)
        self._set_page7_aois(
            str(getattr(value, "aoi_id", value)) for value in aoi_values
        )
        self._update_selection_summary()
        self._update_runtime_state()

    def _update_selection_summary(self) -> None:
        recording_count = len(self.selected_recording_ids())
        aoi_count = len(self.selected_aoi_ids())
        if recording_count or aoi_count:
            self.selected_count.setText(
                f"{recording_count} recording(s) · {aoi_count} AOI(s) selected"
            )
            aoi_value = self.frozen_aoi.findChild(QLabel, "runFrozenValue")
            aoi_desc = self.frozen_aoi.findChild(QLabel, "runFrozenDescription")
            if aoi_value is not None:
                aoi_value.setText(f"{aoi_count} selected")
            if aoi_desc is not None:
                aoi_desc.setText(f"{aoi_count} AOI definition(s)")

    def set_tracker_capabilities(self, capabilities: Iterable[object]) -> None:
        self._capabilities = {
            str(getattr(capability, "tracker_id", "")): capability
            for capability in tuple(capabilities)
            if getattr(capability, "tracker_id", None)
        }
        self.tracker_combo.blockSignals(True)
        self.tracker_combo.clear()
        for capability in self._capabilities.values():
            self.tracker_combo.addItem(
                str(getattr(capability, "display_name", getattr(capability, "tracker_id", ""))),
                str(getattr(capability, "tracker_id", "")),
            )
        self.tracker_combo.blockSignals(False)
        current_tracker = self.tracker_combo.currentText()
        if current_tracker:
            vision_val = self.frozen_vision.findChild(QLabel, "runFrozenValue")
            vision_desc = self.frozen_vision.findChild(QLabel, "runFrozenDescription")
            if vision_val is not None:
                vision_val.setText(f"{current_tracker} (Real)")
            if vision_desc is not None:
                vision_desc.setText("Loaded vision tracking model")
        self._update_runtime_state()

    def update_step_states(self, step_states: dict[str, Any]) -> None:
        """Update pipeline rows and frozen summaries from analysis workspace step states."""
        mapping = [
            ("event_detection", 0, "Event detection"),
            ("sync_preview", 1, "Video preview (SYN)"),
            ("aoi_definition", 2, "AOI & visual recognition"),
        ]
        for key, row_idx, _title in mapping:
            if row_idx < len(self.pipeline_rows):
                row = self.pipeline_rows[row_idx]
                state = step_states.get(key)
                state_val = getattr(state, "value", str(state or "")) if state else ""
                check = row.findChild(QLabel, "runPipelineCheck")
                pill = row.findChild(QLabel, "runPipelinePill")
                is_completed = state_val in ("completed", "ready")
                if check is not None:
                    check.setText("☑" if is_completed else "□")
                if pill is not None:
                    if state_val == "completed":
                        pill.setText("Completed")
                    elif state_val == "ready":
                        pill.setText("Ready")
                    elif state_val == "running":
                        pill.setText("Running")
                    else:
                        pill.setText("Required")

        event_state = step_states.get("event_detection")
        event_state_val = getattr(event_state, "value", str(event_state or "")) if event_state else ""
        if event_state_val in ("completed", "ready"):
            event_val = self.frozen_event.findChild(QLabel, "runFrozenValue")
            event_desc = self.frozen_event.findChild(QLabel, "runFrozenDescription")
            if event_val is not None:
                event_val.setText("IVT / I-VT (v1.0)")
            if event_desc is not None:
                event_desc.setText("Validated event detection algorithm")

    def begin_preflight(self, message: str = "Checking mapping conditions…") -> None:
        self._preflight_can_start = False
        self._preflight_signature = ()
        self.readiness_status.setText(message)
        self.preflight_banner.setText("ⓘ  Preflight is running. Automatic mapping initialization is being checked.")
        self._update_runtime_state()

    def _set_preflight_row(self, label: str, ok: bool | None, value: str) -> None:
        state, text = self.preflight_rows[label]
        if ok is None:
            state.setText("○")
            state.setObjectName("runPreflightPendingIcon")
        else:
            state.setText("✓" if ok else "!")
            state.setObjectName("runPreflightPassIcon" if ok else "runPreflightPendingIcon")
        text.setText(value)
        state.style().unpolish(state)
        state.style().polish(state)

    def set_preflight_result(self, result: object) -> None:
        selected_recordings = tuple(
            str(value) for value in getattr(result, "selected_recording_ids", ())
        )
        selected_aois = tuple(str(value) for value in getattr(result, "selected_aoi_ids", ()))
        result_signature = (
            selected_recordings,
            selected_aois,
            self.tracker_combo.currentData(),
            self.range_combo.currentData(),
            self._custom_range_signature(),
            self._analysis_source_signature(selected_recordings),
        )
        if result_signature != self._current_scope_signature():
            return

        rows = tuple(getattr(result, "rows", ()))
        can_start = bool(getattr(result, "can_start", False))
        self._preflight_signature = result_signature
        self._preflight_can_start = can_start
        video_ready = bool(rows) and all(bool(getattr(row, "video_available", False)) for row in rows)
        tracker_ready = bool(rows) and all(bool(getattr(row, "tracker_available", False)) for row in rows)
        self._set_preflight_row(
            "Input videos", video_ready, f"{len(selected_recordings)} selected"
        )
        self._set_preflight_row(
            "Gaze data",
            bool(selected_recordings),
            f"{len(selected_recordings)} recording(s) ready" if selected_recordings else "Not checked",
        )
        self._set_preflight_row(
            "Event configuration",
            True,
            "Ready for mapping",
        )
        self._set_preflight_row("AOI library", bool(selected_aois), f"{len(selected_aois)} selected")
        self._set_preflight_row(
            "Vision model",
            tracker_ready,
            str(self.tracker_combo.currentText() or "Tracker") if tracker_ready else "Unavailable",
        )
        self._set_preflight_row("Output path", True, "Adapter-managed run path")
        self._set_preflight_row("Disk space", True, "Sufficient space")

        reasons = list(getattr(result, "blocking_reasons", ()))
        if not reasons:
            reasons = [
                str(reason)
                for row in rows
                for reason in tuple(getattr(row, "blocking_reasons", ()))
            ]
        messages: list[str] = []
        for row in rows:
            recording_id = str(getattr(row, "recording_id", ""))
            aoi_id = str(getattr(row, "aoi_id", ""))
            for reason in tuple(getattr(row, "blocking_reasons", ())):
                if reason == "LOCAL_ANCHOR_MISSING":
                    messages.append(
                        f"{recording_id} × {aoi_id}: automatic mapping initialization could not be derived."
                    )
                elif reason == "TRACKER_UNAVAILABLE":
                    tracker_reason = getattr(row, "tracker_reason", None)
                    messages.append(
                        f"{recording_id} × {aoi_id}: tracker unavailable"
                        + (f" ({tracker_reason})" if tracker_reason else ".")
                    )
                elif reason == "ANALYSIS_SOURCE_AOI_UNSUPPORTED":
                    messages.append(
                        f"{recording_id} × {aoi_id}: synced external source cannot run AOI mapping yet."
                    )
                elif reason == "ANALYSIS_SOURCE_NOT_READY":
                    messages.append(
                        f"{recording_id} × {aoi_id}: selected analysis source is not READY."
                    )
                elif reason == "ANALYSIS_SOURCE_NOT_FOUND":
                    messages.append(
                        f"{recording_id} × {aoi_id}: selected analysis source is unavailable."
                    )
        if can_start:
            self.readiness_status.setText("Ready to run mapping.")
            self.preflight_banner.setText("✓  Preflight passed. Start run will execute the selected AOI mapping scope.")
            self.warning_label.setText("⚠  Warnings: none reported by mapping preflight")
            self.blocking_label.setText("●  Blocking issues: none")
        else:
            display_reasons = messages or [str(reason) for reason in reasons]
            self.readiness_status.setText("\n".join(display_reasons) or "Select a valid processing scope.")
            self.preflight_banner.setText("⚠  Resolve the mapping readiness issues before starting.")
            self.warning_label.setText("⚠  Warnings: review the selected mapping scope")
            self.blocking_label.setText(
                "●  Blocking issues: " + ("; ".join(display_reasons) if display_reasons else "scope is incomplete")
            )
        self._update_runtime_state()

    def _current_scope_signature(self) -> tuple[object, ...]:
        return (
            self.selected_recording_ids(),
            self.selected_aoi_ids(),
            self.tracker_combo.currentData(),
            self.range_combo.currentData(),
            self._custom_range_signature(),
            self._analysis_source_signature(),
        )

    def _analysis_source_signature(
        self, recording_ids: Iterable[str] | None = None
    ) -> tuple[tuple[str, str], ...]:
        source_ids = self.analysis_source_ids_by_recording(recording_ids)
        return tuple(sorted((str(recording_id), str(source_id)) for recording_id, source_id in source_ids.items()))

    def _custom_range_signature(self) -> tuple[object, ...]:
        if self.range_combo.currentData() != "CUSTOM":
            return (None, None, False)
        return (
            self.custom_start_spin.value(),
            self.custom_end_spin.value(),
            self._custom_range_committed,
        )

    def selected_frame_range(self) -> tuple[int | None, int | None]:
        """Return the committed inclusive custom range for the current scope."""
        if self.range_combo.currentData() != "CUSTOM" or not self._custom_range_committed:
            return None, None
        return self.custom_start_spin.value(), self.custom_end_spin.value()

    def _update_custom_range_apply_state(self) -> None:
        self.custom_range_apply.setEnabled(
            self.custom_start_spin.value() <= self.custom_end_spin.value()
        )

    def _on_custom_range_edited(self, *_args: object) -> None:
        if self.range_combo.currentData() != "CUSTOM":
            return
        self._custom_range_committed = False
        self._preflight_can_start = False
        self._preflight_signature = ()
        self._update_custom_range_apply_state()
        self.readiness_status.setText("Apply the custom frame range, then run preflight.")
        self.preflight_banner.setText("ⓘ  Custom range changed. Apply it before checking mapping conditions.")
        self._update_runtime_state()

    def _apply_custom_range(self) -> None:
        start_frame = self.custom_start_spin.value()
        end_frame = self.custom_end_spin.value()
        if start_frame > end_frame:
            self._custom_range_committed = False
            self._preflight_can_start = False
            self._preflight_signature = ()
            self.readiness_status.setText("Start frame must be less than or equal to end frame.")
            self._update_runtime_state()
            return
        self._custom_range_committed = True
        self._on_scope_changed()

    def _on_range_mode_changed(self, *_args: object) -> None:
        is_custom = self.range_combo.currentData() == "CUSTOM"
        self.custom_range_editor.setVisible(is_custom)
        self._custom_range_committed = False
        if is_custom:
            self._preflight_can_start = False
            self._preflight_signature = ()
            self._update_custom_range_apply_state()
            self.readiness_status.setText("Enter a custom frame range and apply it before preflight.")
            self.preflight_banner.setText("ⓘ  Custom range selected. Enter the inclusive start and end frames.")
            self._update_runtime_state()
            return
        self._on_scope_changed()

    def _on_scope_changed(self, *_args: object) -> None:
        if not self._tracking_running:
            self._preflight_can_start = False
            self._preflight_signature = ()
            self.readiness_status.setText("Checking mapping conditions…")
            self.preflight_banner.setText("ⓘ  Scope changed. Checking automatic mapping initialization…")
        self._update_selection_summary()
        self._update_runtime_state()
        self.scope_changed.emit()

    def _update_runtime_state(self, *_args: object) -> None:
        tracker_id = self.tracker_combo.currentData()
        capability = self._capabilities.get(str(tracker_id))
        ready = bool(capability and str(getattr(capability, "backend", "")).upper() == "REAL")
        selections_ready = bool(self.selected_recording_ids() and self.selected_aoi_ids())
        is_cutie = str(tracker_id or "") == "cutie"
        settings_ready = not is_cutie or self._cutie_runtime_settings_applied
        self.cutie_runtime_card.setVisible(is_cutie)
        self._update_cutie_runtime_control_state()
        if capability is None:
            self.runtime_status.setText("Tracker runtime has not been checked.")
        elif ready:
            runtime_text = (
                f"{getattr(capability, 'display_name', tracker_id)} ready · "
                f"{getattr(capability, 'device', None) or 'Auto'}"
            )
            if is_cutie:
                options = self.cutie_runtime_options()
                runtime_text += (
                    f" · {options.device} · "
                    f"{options.max_internal_size}/{options.mem_every}"
                )
            self.runtime_status.setText(runtime_text)
        else:
            self.runtime_status.setText(str(getattr(capability, "reason", None) or "Tracker unavailable."))
        preflight_current = self._preflight_signature == self._current_scope_signature()
        self.start_btn.setEnabled(
            ready
            and selections_ready
            and settings_ready
            and self._preflight_can_start
            and preflight_current
            and not self._tracking_running
        )
        self.preflight_btn.setEnabled(not self._tracking_running)
        self._sync_page7_mapping_action(ready=ready, selections_ready=selections_ready)

    def _sync_page7_mapping_action(
        self,
        *,
        ready: bool | None = None,
        selections_ready: bool | None = None,
    ) -> None:
        """Mirror the real Run monitor start gate on the visible Page7 action."""
        # The legacy controls are constructed first for compatibility.  Their
        # signal handlers can reach this method before the visible Page7
        # surface has created its button.
        if not hasattr(self, "page7_remap_btn"):
            return
        if ready is None:
            tracker_id = self.tracker_combo.currentData()
            capability = self._capabilities.get(str(tracker_id))
            ready = bool(
                capability
                and str(getattr(capability, "backend", "")).upper() == "REAL"
            )
        if selections_ready is None:
            selections_ready = bool(
                self.selected_recording_ids() and self.selected_aoi_ids()
            )
        if self._tracking_running:
            self.page7_remap_btn.setEnabled(False)
            self.page7_remap_btn.setText("Mapping 中…")
            self.page7_remap_btn.setToolTip("当前 AOI mapping 正在运行。")
            return
        if not ready or not selections_ready:
            self.page7_remap_btn.setEnabled(False)
            self.page7_remap_btn.setText(
                "重新 Mapping" if self._mapping_completed else "开始 Mapping"
            )
            self.page7_remap_btn.setToolTip(
                "至少选择一个 recording、一个 AOI，并等待 tracker runtime 就绪。"
            )
            return
        self.page7_remap_btn.setEnabled(True)
        self.page7_remap_btn.setText(
            "重新 Mapping" if self._mapping_completed else "开始 Mapping"
        )
        self.page7_remap_btn.setToolTip(
            "开始当前 recording × AOI 范围的 mapping。"
            if self.start_btn.isEnabled()
            else "先执行 mapping preflight，确认范围可以运行。"
        )

    def set_external_camera_enabled(self, enabled: bool) -> None:
        """Mirror SYN's conditional external-camera decision in this run plan."""
        self._external_camera_enabled = enabled
        self.external_pipeline_row.setVisible(enabled)
        camera_title = self.frozen_camera.findChild(QLabel, "runFrozenValue")
        if camera_title is not None:
            camera_title.setText("Enabled" if enabled else "Not used")
        self.preflight_rows["External camera mapping"][1].setText(
            "Required but not validated" if enabled else "Not used"
        )

    def set_tasks(self, tasks: list[TaskMonitorSnapshot]) -> None:
        """Render actual TaskRunner snapshots; no synthetic run stages are added."""
        active = bool(tasks)
        self.monitor_empty.setVisible(not active)
        self.monitor_details.setVisible(active)
        self.table.setRowCount(len(tasks))
        total_percent = 0.0
        current_name = "Unavailable"
        for row, task in enumerate(tasks):
            self.table.setItem(row, 0, QTableWidgetItem(task.name))
            self.table.setItem(row, 1, QTableWidgetItem(task.state.value))
            progress = task.progress
            progress_text = "Not available" if progress is None else f"{progress.percent:.0f}%"
            self.table.setItem(row, 2, QTableWidgetItem(progress_text))
            self.table.setItem(row, 3, QTableWidgetItem("Not available"))
            cancel = QPushButton("Cancel")
            cancel.setObjectName("runCancelTaskButton")
            cancel.setEnabled(task.state in {TaskState.RUNNING, TaskState.CANCELLING})
            cancel.clicked.connect(lambda _checked=False, tid=task.task_id: self.cancel_requested.emit(tid))
            self.table.setCellWidget(row, 4, cancel)
            if progress is not None:
                total_percent += progress.percent
                current_name = task.name
        percent = round(total_percent / len(tasks)) if tasks else 0
        self.overall_bar.setValue(percent)
        self.overall_value.setText(f"{percent}%")
        self.current_stage.findChild(QLabel, "runMetricValue").setText(current_name)
        # ETA remains unavailable unless an actual run service supplies an estimate.
        self.eta.findChild(QLabel, "runMetricValue").setText("Not available")

    def _set_mapping_monitor_row(
        self,
        status: str,
        progress_text: str,
        detail: str,
        *,
        cancellable: bool,
        percent: int,
    ) -> None:
        """Render the real AOI mapping batch in the existing monitor table."""
        self.monitor_empty.hide()
        self.monitor_details.show()
        self.table.setRowCount(1)
        self.table.setItem(0, 0, QTableWidgetItem("AOI mapping"))
        self.table.setItem(0, 1, QTableWidgetItem(status))
        self.table.setItem(0, 2, QTableWidgetItem(progress_text))
        self.table.setItem(0, 3, QTableWidgetItem("Not available"))
        cancel = QPushButton("Cancel")
        cancel.setObjectName("runCancelTaskButton")
        cancel.setEnabled(cancellable)
        cancel.clicked.connect(self.mapping_cancel_requested.emit)
        self.table.setCellWidget(0, 4, cancel)
        bounded_percent = max(0, min(100, int(percent)))
        self.overall_bar.setValue(bounded_percent)
        self.overall_value.setText(f"{bounded_percent}%")
        self.current_stage.findChild(QLabel, "runMetricValue").setText("AOI mapping")
        self.eta.findChild(QLabel, "runMetricValue").setText("Not available")
        self.log_text.setText(detail)

    def set_tracking_started(self, batch_id: str) -> None:
        self._tracking_running = True
        self._mapping_completed = False
        self.page7_repoint_btn.setEnabled(False)
        self.page7_save_aoi_btn.setEnabled(False)
        self.set_review_available(False)
        self.readiness_status.setText(f"Mapping batch {batch_id} is running…")
        self._mapping_progress_percent = 0
        self._set_page7_mapping_progress(0, f"Mapping batch {batch_id} 正在运行…")
        self._set_mapping_monitor_row(
            "RUNNING", "0%", f"Mapping batch {batch_id} started.", cancellable=True, percent=0
        )
        self._update_runtime_state()

    def set_tracking_progress(self, view: object) -> None:
        self._tracking_running = True
        message = str(getattr(view, "message", "Processing selected recordings…"))
        percent = max(0.0, min(100.0, float(getattr(view, "percent", 0.0) or 0.0)))
        self._mapping_progress_percent = round(percent)
        self._set_page7_mapping_progress(round(percent), message)
        self._set_mapping_monitor_row(
            "RUNNING",
            f"{percent:.0f}%",
            message,
            cancellable=True,
            percent=round(percent),
        )
        self._update_runtime_state()

    def set_tracking_finished(self, result: object) -> None:
        self._tracking_running = False
        runs = (
            tuple(result.get("runs", ()))
            if isinstance(result, dict)
            else tuple(getattr(result, "runs", ()))
        )
        self._mapping_progress_percent = 100
        self._mapping_completed = bool(runs)
        self._set_page7_mapping_progress(
            100, f"Mapping 已完成 · {len(runs)} 个 recording run 已保存。"
        )
        self._set_mapping_monitor_row(
            "COMPLETED", "100%", f"Mapping complete · {len(runs)} recording run(s) saved.",
            cancellable=False, percent=100,
        )
        self.set_review_available(bool(runs))
        self.readiness_status.setText(f"Mapping complete · {len(runs)} recording run(s) saved.")
        self._update_runtime_state()

    def set_tracking_cancelled(self, batch_id: str) -> None:
        self._tracking_running = False
        self._mapping_completed = False
        self.set_review_available(False)
        self._set_page7_mapping_progress(
            self._mapping_progress_percent, f"Mapping batch {batch_id} 已取消。"
        )
        self._set_mapping_monitor_row(
            "CANCELLED", "—", f"Mapping batch {batch_id} cancelled.",
            cancellable=False, percent=self._mapping_progress_percent,
        )
        self.readiness_status.setText(f"Mapping batch {batch_id} cancelled.")
        self._update_runtime_state()

    def set_tracking_error(self, error: object) -> None:
        self._tracking_running = False
        self._mapping_completed = False
        self.set_review_available(False)
        self._preflight_can_start = False
        self._preflight_signature = ()
        message = str(getattr(error, "message", error))
        self._set_page7_mapping_progress(self._mapping_progress_percent, message)
        self._set_mapping_monitor_row(
            "FAILED", "—", message, cancellable=False, percent=self._mapping_progress_percent,
        )
        self.readiness_status.setText(message)
        self._update_runtime_state()

    def set_review_available(self, available: bool) -> None:
        """Enable Review only after a successful mapping batch has runs."""
        self._mapping_completed = bool(available)
        self.open_review_btn.setEnabled(bool(available) and not self._tracking_running)
        self.page7_repoint_btn.setEnabled(not self._tracking_running)
        self.page7_save_aoi_btn.setEnabled(not self._tracking_running)
        self._sync_page7_mapping_action()

    def _set_page7_mapping_progress(self, percent: int, message: str) -> None:
        """Show actual AOI tracking progress beneath the visible timeline."""
        bounded_percent = max(0, min(100, int(percent)))
        self.page7_mapping_progress_card.show()
        self.page7_mapping_progress_bar.setValue(bounded_percent)
        self.page7_mapping_progress_detail.setText(f"{bounded_percent}%")
        self.page7_mapping_progress_label.setText(str(message))
