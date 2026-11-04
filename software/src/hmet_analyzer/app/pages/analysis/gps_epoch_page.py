"""GPS-assisted Epoch annotation workspace (Analysis stack page 8).

The page shares the Label Epoch contract — factor/level design, condition
colors, and section persistence all flow through the same Epoch V2 pipeline —
and adds GPS-specific views: a scene-video workspace, a GPS trajectory map,
a three-lane signal timeline (fixation / speed / acceleration), and a compact
epoch-creation panel.  This module owns presentation only; playback and
persistence are delegated to the shared controllers through signals.
"""

from __future__ import annotations

import os
from types import SimpleNamespace
from typing import Any, Optional

from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from hmet_analyzer.app.controllers.gps_acceleration_loader import GpsAccelerationLoader
from hmet_analyzer.app.epoch_source_catalog import (
    build_epoch_source_choices,
    epoch_source_choice_key,
)
from hmet_analyzer.app.pages.analysis.epoch_labeling_page import (
    _EpochSavedConditionComboBox,
    _EpochSourceComboBox,
    _EpochTimelineContent,
    _EpochTimelineLabels,
)
from hmet_analyzer.app.pages.analysis.event_detection_page import (
    _Page5TimelineScrollArea,
)
from hmet_analyzer.app.pages.analysis.playback_shadow_controller import PlaybackShadowController
from hmet_analyzer.app.themes.analysis_light_theme import (
    AnalysisLightGridContent,
    install_analysis_light_card_shadow,
    register_analysis_light_page,
)
from hmet_analyzer.app.themes.page5_tokens import (
    GPS_EPOCH_TIMELINE_EXTRA_HEIGHT,
    GPS_EPOCH_WORKSPACE_MIN_HEIGHT,
    PAGE5_CENTER_MIN_WIDTH,
    PAGE5_HEADER_GAP,
    PAGE5_HEIGHT_HEADER,
    PAGE5_INSPECTOR_WIDTH,
    PAGE5_MARGIN_PAGE,
    PAGE5_RECORDINGS_WIDTH,
    PAGE5_SPACING,
    PAGE5_TIMELINE_GAP,
    PAGE5_TIMELINE_HEIGHT_MIN,
)
from hmet_analyzer.app.widgets.gps_epoch_video_workspace import (
    GpsEpochTransportRow,
    GpsEpochVideoWorkspace,
)
from hmet_analyzer.app.widgets.gps_map_tiles import (
    resolve_basemap_candidate_directories,
    select_covering_basemap,
)
from hmet_analyzer.app.widgets.gps_signal_timeline import _GpsTimelineCanvas
from hmet_analyzer.app.widgets.gps_speed_display import format_gps_speed
from hmet_analyzer.app.widgets.gps_trajectory_map import GpsTrajectoryMap
from hmet_analyzer.app.widgets.recording_list import (
    RecordingAnalysisSourceSelector,
    RecordingListPanel,
)
from hmet_analyzer.app.widgets.resize_scheduler import ResizeUpdateScheduler
from hmet_analyzer.app.widgets.epoch_timeline_card import EpochTimelineCardToolbar
from hmet_analyzer.application.dto.epoch import (
    EpochFactorAssignmentView,
    SaveEpochSectionCommand,
)
from hmet_analyzer.application.dto.gps import GpsTrackView
from hmet_analyzer.application.dto.sync_preview import PlaybackState

# Vertical budget, matched to the Event page (Golden) in window coords.
# Top inset 20 = 12 page inset + 8, so the header sits at y=76.
GPS_EPOCH_TOP_INSET = PAGE5_MARGIN_PAGE + 8
# Only enough room below the bottom cards for their shadow.
GPS_EPOCH_BOTTOM_RESERVE = 4
# Label Epoch timeline height (184) plus the 4-lane extra (50).
GPS_EPOCH_TIMELINE_HEIGHT = PAGE5_TIMELINE_HEIGHT_MIN + GPS_EPOCH_TIMELINE_EXTRA_HEIGHT


class GpsEpochPage(QWidget):
    """Frame-indexed GPS Epoch workspace using the shared Analysis shell."""

    back_to_epoch_requested = Signal()
    recording_context_requested = Signal()
    recording_selected = Signal(str)
    analysis_source_changed = Signal(str, str)
    event_source_selected = Signal(str, str, str)
    finalize_sections_requested = Signal()
    reopen_sections_requested = Signal()
    statistics_navigation_requested = Signal()
    play_requested = Signal()
    pause_requested = Signal()
    seek_frame_requested = Signal(int)
    seek_and_play_requested = Signal(int)
    step_frames_requested = Signal(int)
    playback_rate_changed = Signal(float)
    save_section_requested = Signal(object)
    delete_section_requested = Signal(str)
    page_deactivated = Signal()
    # Emitted with the lock kind ("design" / "finalized") whenever a click on
    # a locked annotation control explains why it is locked.
    annotation_lock_prompted = Signal(str)

    # Errors from section save/delete/finalize/reopen belong to the annotation
    # card; they must not replace the video frame with a placeholder.
    _ANNOTATION_ERROR_KEYWORDS = (
        "SECTION", "REVISION", "DESIGN", "FINALIZE", "REOPEN", "DELETE",
        "FRAME_RANGE", "ANNOTATION", "V2", "VIDEO_CHANGED", "CONDITION",
    )
    _ANNOTATION_ERROR_TEXT = {
        "EPOCH_REVISION_CONFLICT": "保存冲突：区间版本已更新或本记录已确认，请稍后重试",
        "EPOCH_VIDEO_CHANGED": "视频/分析源与已保存区间不一致，请重新载入本记录",
        "EPOCH_DESIGN_REVISION_CONFLICT": "因子设计已更新，请先在 Label Epoch 页确认设计",
        "EPOCH_ANNOTATION_CONTEXT_NOT_READY": "标注信息尚未就绪，请稍候再操作",
        "EPOCH_SOURCE_REVISION_MISMATCH": "已保存区间属于其他视频源，当前不可编辑",
        "EPOCH_FRAME_RANGE_INVALID": "结束帧超出视频范围",
    }

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("gpsEpochPage")
        self._playback_shadow_controller = PlaybackShadowController(self)
        register_analysis_light_page(self)
        self._source: Any = None
        self._frame_timeline: Any = None
        self._design: Any = None
        self._section_revision: Any = None
        self._labels: tuple[Any, ...] = ()
        self._event_runs: tuple[Any, ...] = ()
        self._gps_track: Optional[GpsTrackView] = None
        self._gps_error_message: Optional[str] = None
        self._playback_state: Any = None
        self._last_presentation: Any = None
        self._frame_index_provider: Any = None
        self._peer_source_notice: tuple[str, str] = ("", "")
        self._lock_watch_objects: tuple[Any, ...] = ()
        self._annotation_context_ready = False
        self._total_frames = 0
        self._initial_selection_emitted = False
        self._analysis_sources_by_recording: dict[str, tuple[Any, ...]] = {}
        self._event_runs_by_recording: dict[str, tuple[Any, ...]] = {}
        self._event_catalog_errors: set[str] = set()
        self._selected_event_runs: dict[str, str] = {}
        self._event_catalog_project_id = ""
        self._source_choices = {}
        self._save_state = "IDLE"
        self._resize_scheduler = ResizeUpdateScheduler(
            self,
            self._update_gps_viewport_metrics,
        )
        self._build_ui()
        self._acceleration_loader = GpsAccelerationLoader(self)
        self._acceleration_loader.status_changed.connect(self._set_acceleration_status)
        self._acceleration_loader.series_ready.connect(self.timeline.set_acceleration_series)

    @property
    def gps_track_loaded(self) -> bool:
        """Whether a GPS projection (even an unavailable/degraded one) is set."""
        return self._gps_track is not None

    # ------------------------------------------------------------------
    # Layout
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(0, 0, 0, 12)
        root_layout.setSpacing(0)

        self.scroll = QScrollArea(self)
        self.scroll.setObjectName("gpsEpochScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.scroll.viewport().setObjectName("gpsEpochViewport")
        self.scroll.viewport().setAutoFillBackground(False)
        self.scroll.viewport().installEventFilter(self)

        content = AnalysisLightGridContent()
        content.setObjectName("gpsEpochContent")
        content.setAutoFillBackground(False)
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(0, GPS_EPOCH_TOP_INSET, PAGE5_MARGIN_PAGE, 0)
        content_layout.setSpacing(0)
        content_layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        # GPS Epoch Workspace Grid:
        # Col 0: Recordings rail (spans Row 0..1)
        # Row 0: Header across Col 1..2
        # Row 1: Video (Col 1), GPS Card (Col 2)
        # Row 2: Timeline card (Col 0..1), Epoch workspace (Col 2, under GPS)
        body = QWidget()
        body.setObjectName("gpsEpochWorkspace")
        body.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Fixed)
        self._gps_workspace = body

        body_min_w = (
            PAGE5_RECORDINGS_WIDTH
            + PAGE5_SPACING
            + PAGE5_CENTER_MIN_WIDTH
            + PAGE5_SPACING
            + PAGE5_INSPECTOR_WIDTH
        )
        body.setMinimumWidth(body_min_w)

        body_layout = QGridLayout(body)
        body_layout.setContentsMargins(0, 0, 0, 0)
        body_layout.setHorizontalSpacing(PAGE5_SPACING)
        body_layout.setVerticalSpacing(0)
        body_layout.setRowMinimumHeight(0, PAGE5_HEIGHT_HEADER + 6)
        self._gps_body_grid = body_layout

        recordings = self._build_recordings_panel()
        self._header_widget = self._build_header()
        self.video_workspace = GpsEpochVideoWorkspace()
        self.video_workspace.setMinimumWidth(360)
        self.gps_card = self._build_gps_map_card()
        self.gps_card.setMinimumWidth(360)
        self.timeline_card = self._build_timeline_card()
        self.epoch_workspace = self._build_epoch_workspace()
        self.epoch_workspace.setFixedWidth(PAGE5_INSPECTOR_WIDTH)

        # Row 0: Header across middle and right columns (Col 1..2)
        body_layout.addWidget(self._header_widget, 0, 1, 1, 2, Qt.AlignmentFlag.AlignTop)
        # Col 0: Recordings rail spans Row 0 and Row 1
        body_layout.addWidget(recordings, 0, 0, 2, 1, Qt.AlignmentFlag.AlignTop)
        # Row 1: Video (Col 1) and GPS Map (Col 2)
        body_layout.addWidget(self.video_workspace, 1, 1)
        body_layout.addWidget(self.gps_card, 1, 2)
        # Match Label Epoch's inspector budget so both timeline cards span
        # the same width, independently of the map/video split above.
        self.bottom_workspace = QWidget()
        self.bottom_workspace.setObjectName("gpsEpochBottomWorkspace")
        bottom_layout = QHBoxLayout(self.bottom_workspace)
        bottom_layout.setContentsMargins(0, 0, 0, 0)
        bottom_layout.setSpacing(PAGE5_SPACING)
        bottom_layout.addWidget(self.timeline_card, 1)
        bottom_layout.addWidget(self.epoch_workspace)
        self._timeline_gap = QWidget()
        self._timeline_gap.setFixedHeight(PAGE5_TIMELINE_GAP)
        body_layout.addWidget(self._timeline_gap, 2, 0, 1, 3)
        body_layout.addWidget(self.bottom_workspace, 3, 0, 1, 3)
        body_layout.setRowMinimumHeight(4, GPS_EPOCH_BOTTOM_RESERVE)

        body_layout.setColumnStretch(0, 0)
        body_layout.setColumnStretch(1, 1)
        body_layout.setColumnStretch(2, 1)
        body_layout.setRowStretch(0, 0)
        body_layout.setRowStretch(1, 1)
        body_layout.setRowStretch(2, 0)
        body_layout.setRowStretch(3, 0)
        content_layout.addWidget(body, 0)

        for transport in (self.video_workspace.transport, self.mirror_transport):
            transport.play_requested.connect(self.play_requested.emit)
            transport.pause_requested.connect(self.pause_requested.emit)
            transport.seek_frame_requested.connect(self.seek_frame_requested.emit)
            transport.step_frames_requested.connect(self.step_frames_requested.emit)
            transport.rate_changed.connect(self.playback_rate_changed.emit)

        self.scroll.setWidget(content)
        root_layout.addWidget(self.scroll)
        self._refresh_meta_badge()

    def _build_recordings_panel(self) -> QWidget:
        """Recording rail in the exact Label Epoch visual language."""
        self.recording_browser = RecordingListPanel(
            self,
            show_analysis_source_selector=False,
            panel_mode="epoch",
            enable_shadow=False,
            golden_geometry=True,
            event_style=True,
        )
        self.recording_browser.setObjectName("eventPage5RecordingsCard")
        self.recording_browser.recording_selected.connect(
            self._on_recording_selected
        )
        return self.recording_browser

    def _on_recording_selected(self, recording_id: str) -> None:
        self.recording_selected.emit(str(recording_id or ""))
        self._refresh_source_selector()

    def _source_recording_id(self) -> str:
        return str(getattr(self._source, "recording_id", "")
                   or self.recording_browser.current_recording_id() or "")

    def _on_analysis_source_changed(self, choice_key: str) -> None:
        recording_id = self._source_recording_id()
        choice = self._source_choices.get(choice_key)
        if recording_id and choice is not None and choice.available:
            self._selected_event_runs[recording_id] = choice.event_run_id
            self.event_source_selected.emit(recording_id, choice.source_id, choice.event_run_id)

    def set_analysis_sources_by_recording(self, sources_by_recording, selected_by_recording=None) -> None:
        self._analysis_sources_by_recording = {
            str(rid): tuple(sources or ()) for rid, sources in dict(sources_by_recording or {}).items()
        }
        self._refresh_source_selector()

    def set_event_run_options_for_recording(self, project_id, recording_id, runs, preferred_run_id=None) -> None:
        if self._event_catalog_project_id and self._event_catalog_project_id != str(project_id):
            self.clear_event_run_catalog()
        self._event_catalog_project_id = str(project_id)
        self._event_runs_by_recording[str(recording_id)] = tuple(runs or ())
        self._event_catalog_errors.discard(str(recording_id))
        if preferred_run_id is not None:
            self._selected_event_runs[str(recording_id)] = str(preferred_run_id)
        if str(recording_id) == self._source_recording_id():
            self._refresh_source_selector()

    def set_event_run_context(self, project_id, recording_id, event_run_id) -> None:
        if self._event_catalog_project_id and self._event_catalog_project_id != str(project_id):
            return
        self._selected_event_runs[str(recording_id)] = str(event_run_id or "")
        if str(recording_id) == self._source_recording_id():
            self._refresh_source_selector()

    def set_event_run_catalog_error(self, project_id, recording_id, error=None) -> None:
        if self._event_catalog_project_id and self._event_catalog_project_id != str(project_id):
            return
        self._event_catalog_errors.add(str(recording_id))
        if str(recording_id) == self._source_recording_id():
            self._refresh_source_selector()

    def clear_event_run_catalog(self) -> None:
        self._event_runs_by_recording.clear()
        self._selected_event_runs.clear()
        self._event_catalog_errors.clear()
        self._event_catalog_project_id = ""
        self._refresh_source_selector()

    def _refresh_source_selector(self) -> None:
        recording_id = self._source_recording_id()
        choices = build_epoch_source_choices(
            recording_id, self._analysis_sources_by_recording.get(recording_id, ()),
            self._event_runs_by_recording.get(recording_id, ()),
            catalog_failed=recording_id in self._event_catalog_errors,
        ) if recording_id else ()
        source_id = str(getattr(self._source, "analysis_source_id", "original_scene") or "original_scene")
        preferred_key = epoch_source_choice_key(source_id, self._selected_event_runs.get(recording_id))
        self._source_choices = {choice.key: choice for choice in choices}
        combo = self.source_combo
        combo.blockSignals(True)
        combo.clear()
        for choice in choices:
            combo.addItem(choice.label, choice.key)
            index = combo.count() - 1
            combo.setItemData(index, choice.tooltip, Qt.ItemDataRole.ToolTipRole)
            item = combo.model().item(index)
            if item is not None:
                item.setEnabled(choice.available)
        index = combo.findData(preferred_key)
        combo.setCurrentIndex(index if index >= 0 and choices[index].available else (0 if choices else -1))
        combo.setEnabled(bool(choices))
        combo.setToolTip(str(combo.currentData(Qt.ItemDataRole.ToolTipRole) or "选择视频与事件来源"))
        combo.blockSignals(False)

    def _build_header(self) -> QWidget:
        header = QWidget()
        header.setObjectName("gpsEpochHeader")
        header.setFixedHeight(PAGE5_HEIGHT_HEADER)
        header.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(0, 0, 0, 0)
        header_layout.setSpacing(8)

        self.back_button = QPushButton("← 返回 Label Epoch")
        self.back_button.setObjectName("gpsEpochBackButton")
        self.back_button.setFixedHeight(28)
        self.back_button.setToolTip("返回标准 Label Epoch 页面")
        self.back_button.clicked.connect(self.back_to_epoch_requested.emit)
        header_layout.addWidget(self.back_button)

        title = QLabel("GPS Epoch")
        title.setObjectName("gpsEpochTitle")
        header_layout.addWidget(title)
        header_layout.addWidget(QLabel("数据源：", objectName="gpsEpochMutedLabel"))
        self.source_combo = _EpochSourceComboBox()
        self.source_combo.setMinimumWidth(0)
        self.source_combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.source_selector = RecordingAnalysisSourceSelector(
            header, show_label=False, combo=self.source_combo,
        )
        self.source_selector.setObjectName("gpsEpochSourceSelector")
        self.source_selector.set_sources(())
        self.source_selector.source_changed.connect(self._on_analysis_source_changed)
        self.source_selector.setMinimumWidth(180)
        self.source_selector.setMaximumWidth(300)
        header_layout.addWidget(self.source_selector)
        header_layout.addStretch(1)

        self.meta_badge = QLabel("未选择记录")
        self.meta_badge.setObjectName("gpsEpochMetaBadge")
        self.meta_badge.setSizePolicy(
            QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed
        )
        self.meta_badge.setMinimumWidth(96)
        self.meta_badge.setMaximumWidth(160)
        header_layout.addWidget(self.meta_badge)
        self.acceleration_status_lbl = QLabel("加速度：待加载")
        self.acceleration_status_lbl.setObjectName("gpsEpochMutedLabel")
        self.acceleration_status_lbl.setToolTip("GPS 速度相邻有效样本差分，单位 m/s²；缺测或间隔超过 5 秒断开；未经平滑")
        self.acceleration_status_lbl.setMaximumWidth(160)
        header_layout.addWidget(self.acceleration_status_lbl)
        return header

    def _build_gps_map_card(self) -> QFrame:
        card = QFrame()
        card.setObjectName("gpsEpochMapCard")
        card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        install_analysis_light_card_shadow(card)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(8, 8, 8, 6)
        layout.setSpacing(6)

        title = QLabel("GPS 轨迹")
        title.setObjectName("gpsEpochSectionTitle")
        map_tools = QHBoxLayout()
        map_tools.setContentsMargins(0, 0, 0, 0)
        map_tools.setSpacing(6)
        map_tools.addWidget(title)
        map_tools.addStretch(1)
        self.basemap_combo = _EpochSourceComboBox()
        self.basemap_combo.setObjectName("epochSourceCombo")
        self.basemap_combo.setFixedHeight(28)
        self.basemap_combo.setFixedWidth(112)
        self.basemap_combo.setAccessibleName("地图底图模式")
        self.basemap_combo.addItem("道路", "road")
        self.basemap_combo.addItem("卫星", "satellite")
        self.basemap_combo.setCurrentIndex(1)
        self.basemap_combo.currentIndexChanged.connect(self._on_basemap_mode_changed)
        map_tools.addWidget(self.basemap_combo)
        self.map_zoom_in_btn = self._map_tool_button("＋", "放大地图")
        self.map_zoom_in_btn.clicked.connect(lambda: self.trajectory_map.zoom_by(1.5))
        self.map_zoom_out_btn = self._map_tool_button("－", "缩小地图")
        self.map_zoom_out_btn.clicked.connect(
            lambda: self.trajectory_map.zoom_by(1.0 / 1.5)
        )
        self.map_fit_btn = self._map_tool_button("适配", "适配全轨迹")
        self.map_fit_btn.clicked.connect(lambda: self.trajectory_map.reset_view())
        for button in (
            self.map_zoom_in_btn,
            self.map_zoom_out_btn,
            self.map_fit_btn,
        ):
            map_tools.addWidget(button)
        layout.addLayout(map_tools)

        self.trajectory_map = GpsTrajectoryMap()
        self.trajectory_map.setMinimumHeight(96)
        self.trajectory_map.setProperty("analysisLightTheme", True)
        self.trajectory_map.current_point_changed.connect(
            self._on_map_current_point_changed
        )
        layout.addWidget(self.trajectory_map, 1)

        self.map_speed_lbl = self._readout_label("速度 — km/h")
        self.map_bearing_lbl = self._readout_label("朝向 —")
        self.map_accuracy_lbl = self._readout_label("精度 —")
        self.map_coord_lbl = self._readout_label("坐标 —")
        self._map_readout_layout = QGridLayout()
        self._map_readout_layout.setContentsMargins(0, 0, 0, 0)
        self._map_readout_layout.setHorizontalSpacing(8)
        self._map_readout_layout.setVerticalSpacing(2)
        for index, label in enumerate((self.map_speed_lbl, self.map_bearing_lbl, self.map_accuracy_lbl)):
            self._map_readout_layout.addWidget(label, 0, index)
        self._map_readout_layout.addWidget(self.map_coord_lbl, 0, 3)
        layout.addLayout(self._map_readout_layout)

        # Mirror transport: same playback session as the video card; both
        # rows display-sync from controller state and never re-emit loops.
        self.mirror_transport = GpsEpochTransportRow()
        layout.addWidget(self.mirror_transport)
        return card

    @staticmethod
    def _map_tool_button(text: str, tip: str) -> QPushButton:
        button = QPushButton(text)
        button.setObjectName("gpsEpochMapToolButton")
        button.setFixedHeight(28)
        button.setMinimumWidth(28)
        button.setToolTip(tip)
        button.setAccessibleName(tip)
        return button

    @staticmethod
    def _readout_label(text: str) -> QLabel:
        label = QLabel(text)
        label.setObjectName("gpsEpochReadout")
        return label

    def _on_map_current_point_changed(self, point) -> None:
        if point is None:
            self.map_speed_lbl.setText("速度 — km/h")
            self.map_bearing_lbl.setText("朝向 —")
            self.map_accuracy_lbl.setText("精度 —")
            self.map_coord_lbl.setText("坐标 —")
            return
        self.map_speed_lbl.setText(
            f"速度 {format_gps_speed(point.speed_mps)}"
        )
        self.map_bearing_lbl.setText(
            f"朝向 {point.bearing_deg:.0f}°"
            if point.bearing_deg is not None
            else "朝向 —"
        )
        self.map_accuracy_lbl.setText(
            f"精度 {point.accuracy_m:.1f} m"
            if point.accuracy_m is not None
            else "精度 —"
        )
        self.map_coord_lbl.setText(
            f"{point.latitude:.5f}, {point.longitude:.5f}"
        )

    # ------------------------------------------------------------------
    # Timeline card (AOI Mapping / Golden card geometry, epoch-page twin)
    # ------------------------------------------------------------------
    def _build_epoch_workspace(self) -> QWidget:
        card = QFrame()
        card.setObjectName("gpsEpochAnnotationCard")
        install_analysis_light_card_shadow(card)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(8, 6, 8, 6)
        layout.setSpacing(4)
        header = QHBoxLayout()
        header.setSpacing(4)
        header.addWidget(QLabel("区间标注", objectName="gpsEpochSectionTitle"))
        self.condition_swatch = QLabel()
        self.condition_swatch.setFixedSize(10, 10)
        header.addWidget(self.condition_swatch)
        self.condition_name_lbl = QLabel("条件 —", objectName="gpsEpochReadout")
        self.condition_name_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        header.addWidget(self.condition_name_lbl, 1)
        self.save_btn = QPushButton("保存区间", objectName="gpsEpochSaveButton")
        self.save_btn.setFixedHeight(26)
        self.save_btn.clicked.connect(self._on_save_clicked)
        header.addWidget(self.save_btn)
        layout.addLayout(header)
        self.design_hint_lbl = QLabel("请先在 Label Epoch 页定义并保存因子与水平", objectName="gpsEpochMutedLabel")
        self.design_hint_lbl.setWordWrap(False)
        self.design_hint_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.design_hint_lbl.setToolTip(self.design_hint_lbl.text())
        layout.addWidget(self.design_hint_lbl)
        selectors = QHBoxLayout()
        selectors.setSpacing(4)
        self.factor_combo = _EpochSavedConditionComboBox()
        self.factor_combo.setObjectName("gpsEpochFactorCombo")
        self.level_combo = _EpochSavedConditionComboBox()
        self.level_combo.setObjectName("gpsEpochLevelCombo")
        for combo in (self.factor_combo, self.level_combo):
            combo.setFixedHeight(26)
            combo.setMinimumWidth(0)
        self.factor_combo.setToolTip("选择实验因子（定义于 Label Epoch 页）")
        self.level_combo.setToolTip("选择因子水平")
        self.factor_combo.currentIndexChanged.connect(self._on_factor_changed)
        self.level_combo.currentIndexChanged.connect(lambda _index: self._refresh_condition_preview())
        selectors.addWidget(self.factor_combo, 1)
        selectors.addWidget(self.level_combo, 1)
        layout.addLayout(selectors)
        ranges = QGridLayout()
        ranges.setHorizontalSpacing(4)
        ranges.setVerticalSpacing(4)
        self.draft_start_spin = QSpinBox(objectName="gpsEpochRangeSpin")
        self.draft_end_spin = QSpinBox(objectName="gpsEpochRangeSpin")
        self.take_start_btn = QPushButton("[ 取起始帧", objectName="gpsEpochRangeTool")
        self.take_end_btn = QPushButton("取结束帧 ]", objectName="gpsEpochRangeTool")
        for row, (spin, button) in enumerate(((self.draft_start_spin, self.take_start_btn), (self.draft_end_spin, self.take_end_btn))):
            spin.setRange(0, 0)
            spin.setButtonSymbols(QSpinBox.ButtonSymbols.NoButtons)
            spin.setFixedHeight(24)
            button.setFixedHeight(24)
            ranges.addWidget(spin, row, 0)
            ranges.addWidget(button, row, 1)
        ranges.setColumnStretch(0, 1)
        self.take_start_btn.clicked.connect(self._on_take_start)
        self.take_end_btn.clicked.connect(self._on_take_end)
        ranges_host = QWidget()
        ranges_host.setObjectName("gpsEpochRangeFields")
        ranges_host.setFixedHeight(52)
        ranges.setContentsMargins(0, 0, 0, 0)
        ranges_host.setLayout(ranges)
        layout.addWidget(ranges_host)
        self.save_state_lbl = QLabel("", objectName="gpsEpochMutedLabel")
        self.save_state_lbl.setWordWrap(False)
        self.save_state_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.save_state_lbl.hide()
        layout.addWidget(self.save_state_lbl)
        self.saved_list_scroll = QScrollArea(objectName="gpsEpochSavedListScroll")
        self.saved_list_scroll.setAccessibleName("本记录已建区间")
        self.saved_list_scroll.setWidgetResizable(True)
        self.saved_list_scroll.setMinimumHeight(0)
        self.saved_list_scroll.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Ignored)
        self.saved_list_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.saved_list_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.saved_list_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.saved_list_host = QWidget(objectName="gpsEpochSavedList")
        self.saved_list_layout = QVBoxLayout(self.saved_list_host)
        self.saved_list_layout.setContentsMargins(0, 0, 0, 0)
        self.saved_list_layout.setSpacing(3)
        self.saved_list_layout.addStretch(1)
        self.saved_list_scroll.setWidget(self.saved_list_host)
        layout.addWidget(self.saved_list_scroll, 1)
        self.save_recording_epochs_button = QPushButton("确认本记录完成", objectName="epochConfirmRecordingButton")
        self.save_recording_epochs_button.setToolTip("确认当前 recording 的 source 和 Epoch revision 已核对完成")
        self.save_recording_epochs_button.clicked.connect(self._on_save_recording_epochs_clicked)
        self.statistics_export_button = QPushButton("进入统计导出", objectName="epochStatisticsExportButton")
        self.statistics_export_button.clicked.connect(self.statistics_navigation_requested.emit)
        actions = QHBoxLayout()
        actions.setSpacing(4)
        actions.addWidget(self.save_recording_epochs_button, 1)
        actions.addWidget(self.statistics_export_button, 1)
        layout.addLayout(actions)
        # Disabled widgets swallow clicks silently.  Watch the lockable
        # controls so a click explains why they are locked (no room on the
        # card for a permanent explanation).
        watched: list[Any] = []
        for widget in (
            self.factor_combo, self.level_combo, self.draft_start_spin,
            self.draft_end_spin, self.take_start_btn, self.take_end_btn, self.save_btn,
        ):
            watched.append(widget)
            if isinstance(widget, QSpinBox) and widget.lineEdit() is not None:
                watched.append(widget.lineEdit())
        self._lock_watch_objects = tuple(watched)
        for widget in self._lock_watch_objects:
            widget.installEventFilter(self)
        self._refresh_annotation_gating()
        return card

    def _on_save_recording_epochs_clicked(self) -> None:
        if not self._annotation_context_ready:
            self._set_save_state_text("标注信息尚未就绪，暂时不能保存")
            return
        if self._design is None or self._section_revision is None:
            self._set_save_state_text("请先保存至少一个 V2 条件区间")
            return
        if str(getattr(self._section_revision, "status", "")) == "FINALIZED":
            self.reopen_sections_requested.emit()
        else:
            self.finalize_sections_requested.emit()

    def _sync_recording_actions(self) -> None:
        if not hasattr(self, "save_recording_epochs_button"):
            return
        finalized = str(getattr(self._section_revision, "status", "")) == "FINALIZED"
        button = self.save_recording_epochs_button
        button.setText("重新标记记录" if finalized else "确认本记录完成")
        button.setProperty("recordingConfirmed", finalized)
        source = self._source
        available = bool(source is not None and self._total_frames > 0
            and (getattr(source, "frame_count_exact", True) or getattr(source, "frame_count_source", None) is None)
            and (getattr(source, "video_fingerprint_reliable", True) or getattr(source, "video_fingerprint_source", None) is None
                 or not getattr(source, "video_sha256", "")))
        button.setEnabled(available and self._annotation_context_ready and self._section_revision is not None
                          and str(getattr(self._save_state, "value", self._save_state)).upper() != "SAVING")
        button.style().unpolish(button)
        button.style().polish(button)

    def _set_acceleration_status(self, text: str) -> None:
        self.acceleration_status_lbl.setText(text.replace("计算完成", "完成"))
        self.acceleration_status_lbl.setToolTip(text + "\nGPS 速度差分，单位 m/s²；缺测或超过 5 秒的间隔断开；未经平滑")

    # ------------------------------------------------------------------
    # Draft interaction (mirrors Label Epoch semantics)
    # ------------------------------------------------------------------
    def set_frame_index_provider(self, provider: Any) -> None:
        """Use the playback controller's capture frame for In/Out buttons."""
        self._frame_index_provider = provider

    def _current_frame_index(self) -> int:
        upper = max(0, self._total_frames - 1)
        provider = self._frame_index_provider
        if callable(provider) and self._source is not None:
            try:
                value = provider()
            except Exception:  # noqa: BLE001 - fall back to the shown frame
                value = None
            if value is not None:
                return max(0, min(int(value), upper))
        frame = getattr(getattr(self, "_last_presentation", None), "frame", None)
        return max(0, min(int(getattr(frame, "frame_index", 0) or 0), upper))

    def _on_take_start(self) -> None:
        self.draft_start_spin.setValue(self._current_frame_index())

    def _on_take_end(self) -> None:
        self.draft_end_spin.setValue(self._current_frame_index())

    def _active_design(self):
        design = self._design
        if design is None:
            return None
        factors = tuple(
            factor for factor in getattr(design, "factors", ()) if factor.active
        )
        if not factors or not str(getattr(design, "design_revision_id", "") or ""):
            return None
        return design

    def _design_has_active_levels(self) -> bool:
        active_design = self._active_design()
        return active_design is not None and any(
            f.active and any(l.active for l in f.levels)
            for f in getattr(active_design, "factors", ())
        )

    def _is_section_revision_finalized(self) -> bool:
        return str(getattr(self._section_revision, "status", "") or "") == "FINALIZED"

    def _annotation_lock_reason(self) -> tuple[str, str, str] | None:
        """Return ``(kind, title, guidance)`` when the annotation card is locked."""
        if not self._design_has_active_levels():
            return (
                "design",
                "需要定义因子与水平",
                "当前项目还没有可用的因子与水平设计，所以区间标注暂不可用。\n\n"
                "请先回到 Label Epoch 页，定义并保存实验因子与水平，再回到本页标注区间。",
            )
        if self._is_section_revision_finalized():
            return (
                "finalized",
                "本记录已确认完成",
                "本记录的区间已点击“确认本记录完成”并被锁定，"
                "因此暂时不能选择因子/水平、取起始帧/结束帧或保存区间。\n\n"
                "如需修改：点击区间标注卡片底部的“重新标记记录”解除锁定；"
                "修改完成后，再点击“确认本记录完成”。",
            )
        return None

    def _show_annotation_lock_prompt(self, kind: str, title: str, text: str) -> None:
        self.annotation_lock_prompted.emit(kind)
        if os.environ.get("PYTEST_CURRENT_TEST"):
            return
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Information)
        box.setWindowTitle(title)
        box.setText(title)
        box.setInformativeText(text)
        action_button = None
        if kind == "finalized" and self.save_recording_epochs_button.isEnabled():
            action_button = box.addButton("重新标记记录", QMessageBox.ButtonRole.AcceptRole)
        elif kind == "design":
            action_button = box.addButton("前往 Label Epoch", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("知道了", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        if action_button is None or box.clickedButton() is not action_button:
            return
        if kind == "finalized":
            self._on_save_recording_epochs_clicked()
        else:
            self.back_to_epoch_requested.emit()

    def set_peer_source_notice(self, text: str, detail: str = "") -> None:
        """Show a one-line notice (e.g. Label Epoch uses another video source)."""
        self._peer_source_notice = (str(text or "").strip(), str(detail or "").strip())
        self._refresh_annotation_gating()

    def _refresh_annotation_gating(self) -> None:
        has_design = self._design is not None
        active_design = self._active_design()
        ready = active_design is not None
        has_active = self._design_has_active_levels()
        finalized = self._is_section_revision_finalized()
        design_issue = not ready or not has_active
        notice_text, notice_detail = self._peer_source_notice
        self.design_hint_lbl.setVisible(design_issue or bool(notice_text))
        if not has_design:
            self.design_hint_lbl.setText("请先在 Label Epoch 页定义并保存因子与水平")
        elif design_issue:
            self.design_hint_lbl.setText("当前实验设计无可用因子或水平")
        elif notice_text:
            self.design_hint_lbl.setText(notice_text)
        self.design_hint_lbl.setToolTip(
            notice_detail if (not design_issue and notice_text and notice_detail)
            else self.design_hint_lbl.text()
        )

        can_edit = ready and has_active and not finalized
        for widget in (
            self.factor_combo,
            self.level_combo,
            self.draft_start_spin,
            self.draft_end_spin,
            self.take_start_btn,
            self.take_end_btn,
        ):
            widget.setEnabled(can_edit)
        self.save_btn.setEnabled(can_edit)
        if finalized:
            self.save_btn.setToolTip("本记录已确认（FINALIZED）；请点击“重新标记记录”")
        elif not ready:
            self.save_btn.setToolTip("请先在 Label Epoch 页定义并保存实验设计")
        elif not has_active:
            self.save_btn.setToolTip("当前实验设计无可用因子或水平")
        else:
            self.save_btn.setToolTip("保存当前区间到当前录制")
        self._refresh_condition_preview()
        self._sync_recording_actions()

    def _on_factor_changed(self, _index: int) -> None:
        factor = self._selected_factor()
        self.level_combo.blockSignals(True)
        self.level_combo.clear()
        if factor is not None:
            for level in factor.levels:
                if level.active:
                    self.level_combo.addItem(level.display_name, level.level_id)
        if self.level_combo.count() > 0:
            self.level_combo.setCurrentIndex(0)
        self.level_combo.blockSignals(False)
        self._refresh_condition_preview()

    def _selected_factor(self):
        design = self._active_design()
        if design is None:
            return None
        factor_id = self.factor_combo.currentData()
        return next(
            (f for f in design.factors if f.active and f.factor_id == factor_id),
            None,
        )

    def _selected_assignment(self):
        factor = self._selected_factor()
        level_id = self.level_combo.currentData()
        if factor is None or not level_id:
            return None
        return factor, level_id

    def _lookup_condition(self, factor_id: str, level_id: str):
        revision = self._section_revision
        for condition in getattr(revision, "conditions", ()) or ():
            assignments = {
                item.factor_id: item.level_id for item in condition.assignments
            }
            if assignments.get(factor_id) == level_id:
                return condition
        return None

    def _refresh_condition_preview(self) -> None:
        selection = self._selected_assignment()
        if selection is None:
            self.condition_swatch.setStyleSheet("background:#CBD5E1; border-radius:3px;")
            self.condition_name_lbl.setText("条件 —")
            return
        factor, level_id = selection
        condition = self._lookup_condition(factor.factor_id, level_id)
        color = getattr(condition, "color_hex", None) if condition else None
        name = getattr(condition, "display_name", None) if condition else (
            f"{factor.display_name} · 待保存解析"
        )
        self.condition_swatch.setStyleSheet(
            f"background:{color or '#CBD5E1'}; border-radius:3px;"
        )
        self.condition_name_lbl.setText(str(name))
        self.condition_name_lbl.setToolTip(str(name))

    # ------------------------------------------------------------------
    # Save (same command contract as Label Epoch _on_save_clicked)
    # ------------------------------------------------------------------
    def _epoch_time_bounds(self, start: int, end: int):
        if self._frame_timeline is not None:
            start_time = self._frame_timeline.time_for_frame(start)
            end_time = self._frame_timeline.time_for_frame(end)
            if (
                start_time is not None
                and end_time is not None
                and end < len(self._frame_timeline.frame_durations_us)
            ):
                end_exclusive = end_time + self._frame_timeline.frame_durations_us[end]
                quality = (
                    "indexed"
                    if self._frame_timeline.source == "ffprobe_best_effort_pts"
                    else "cfr_derived"
                )
                return int(start_time), int(end_exclusive), quality
        fps = float(getattr(self._source, "fps", 0.0) or 0.0) if self._source else 0.0
        if not 0.1 <= fps <= 480.0:
            duration_us = int(getattr(self._source, "duration_us", 0) or 0)
            if self._source and duration_us > 0 and self._total_frames > 0:
                fps = self._total_frames * 1_000_000.0 / duration_us
            else:
                return None, None, "time_unresolved"
        if fps <= 0:
            return None, None, "time_unresolved"
        return (
            int(round(start * 1_000_000 / fps)),
            int(round((end + 1) * 1_000_000 / fps)),
            "cfr_derived",
        )

    def _on_save_clicked(self) -> None:
        if self._active_design() is None:
            self._set_save_state_text("请先在 Label Epoch 页保存因子与水平设计")
            return
        if self._source is None or self._total_frames <= 0:
            self._set_save_state_text("请先加载可用视频")
            return
        if str(getattr(self._section_revision, "status", "") or "") == "FINALIZED":
            self._set_save_state_text("本记录已确认，请先点击“重新标记记录”")
            return
        selection = self._selected_assignment()
        if selection is None:
            self._set_save_state_text("请选择一个有效的因子和对应水平")
            return
        factor, level_id = selection
        start = self.draft_start_spin.value()
        end = self.draft_end_spin.value()
        if start > end:
            self._set_save_state_text("起始帧不能晚于结束帧")
            return
        source_id = str(
            getattr(self._source, "analysis_source_id", "original_scene")
            or "original_scene"
        )
        start_time_us, end_time_us, time_quality = self._epoch_time_bounds(start, end)
        self.save_section_requested.emit(
            SaveEpochSectionCommand(
                project_id=str(getattr(self._source, "project_id", "") or ""),
                recording_id=str(getattr(self._source, "recording_id", "") or ""),
                based_on_revision_id=getattr(
                    self._section_revision, "epoch_revision_id", None
                ),
                design_revision_id=self._design.design_revision_id,
                assignments=(EpochFactorAssignmentView(factor.factor_id, level_id),),
                start_frame_idx=start,
                end_frame_idx=end,
                start_time_us=start_time_us,
                end_time_exclusive_us=end_time_us,
                time_quality=time_quality,
                frame_rate=float(getattr(self._source, "fps", 0.0) or 0.0),
                video_sha256=str(getattr(self._source, "video_sha256", "") or ""),
                total_frames=self._total_frames,
                note=None,
                analysis_source_id=source_id,
                analysis_source_kind=(
                    "synced_external" if source_id != "original_scene" else "original_scene"
                ),
                event_projection_id=getattr(self._source, "event_projection_id", None),
            )
        )
        self._set_save_state_text("正在保存条件区间…")

    def _set_save_state_text(self, text: str) -> None:
        self.save_state_lbl.setText(text)
        self.save_state_lbl.setToolTip(text)
        self.save_state_lbl.setVisible(bool(text))

    # ------------------------------------------------------------------
    # Saved-section list from the loaded revision
    # ------------------------------------------------------------------
    def _render_saved_sections(self) -> None:
        while self.saved_list_layout.count() > 1:
            item = self.saved_list_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        revision = self._section_revision
        sections = tuple(getattr(revision, "sections", ()) or ())
        for section in sections:
            condition = None
            for candidate in getattr(revision, "conditions", ()) or ():
                if candidate.condition_id == section.condition_id:
                    condition = candidate
                    break
            name = (
                getattr(condition, "display_name", None)
                if condition is not None
                else section.condition_id
            )
            color = (
                getattr(condition, "color_hex", "#7658F5")
                if condition is not None
                else "#7658F5"
            )
            self.saved_list_layout.insertWidget(
                max(0, self.saved_list_layout.count() - 1),
                self._saved_section_row(section, str(name), str(color)),
            )
        self._refresh_condition_preview()

    def _saved_section_row(self, section, name: str, color: str) -> QWidget:
        row = QFrame()
        row.setObjectName("gpsEpochSavedRow")
        row_layout = QHBoxLayout(row)
        row_layout.setContentsMargins(4, 2, 4, 2)
        row_layout.setSpacing(6)
        swatch = QLabel("  ")
        swatch.setFixedSize(10, 10)
        swatch.setStyleSheet(f"background:{color}; border-radius:3px;")
        label = QLabel(
            f"{name}  [{section.start_frame_idx}–{section.end_frame_idx}]"
        )
        label.setObjectName("gpsEpochReadout")
        label.setMinimumWidth(0)
        label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        label.setToolTip(label.text())
        locate_btn = QPushButton("定位")
        locate_btn.setObjectName("gpsEpochRangeTool")
        locate_btn.setFixedHeight(22)
        locate_btn.setFixedWidth(40)
        locate_btn.clicked.connect(
            lambda _checked=False, start=int(section.start_frame_idx):
            self.seek_frame_requested.emit(start)
        )
        delete_btn = QPushButton("删除")
        delete_btn.setObjectName("gpsEpochRangeTool")
        delete_btn.setFixedHeight(22)
        delete_btn.setFixedWidth(40)
        finalized = str(getattr(self._section_revision, "status", "") or "") == "FINALIZED"
        delete_btn.setEnabled(not finalized)
        if finalized:
            delete_btn.setToolTip("本记录已确认，不可删除")
        delete_btn.clicked.connect(
            lambda _checked=False, sid=str(section.section_id):
            self.delete_section_requested.emit(sid)
        )
        row_layout.addWidget(swatch)
        row_layout.addWidget(label, 1)
        row_layout.addWidget(locate_btn)
        row_layout.addWidget(delete_btn)
        return row

    # ------------------------------------------------------------------
    # Timeline card (AOI Mapping / Golden card geometry, epoch-page twin)
    # ------------------------------------------------------------------
    def _build_timeline_card(self) -> QWidget:
        timeline_card = QFrame()
        timeline_card.setObjectName("gpsEpochTimelineCard")
        timeline_card.setProperty("epochTimeline", True)
        install_analysis_light_card_shadow(timeline_card)
        timeline_card.setFixedHeight(GPS_EPOCH_TIMELINE_HEIGHT)
        # Two EXTRA units: the GPS canvas is 24 px taller than the epoch
        # canvas, and the lane label column mirrors the canvas height, so the
        # card needs both extra rows to keep the epoch page's body offset
        # (and therefore the label geometry shared by both pages).
        timeline_layout = QVBoxLayout(timeline_card)
        timeline_layout.setContentsMargins(12, 4, 12, 4)
        timeline_layout.setSpacing(2)

        timeline_toolbar = EpochTimelineCardToolbar(
            toolbar_object_name="gpsEpochTimelineToolbar",
            title_object_name="gpsEpochTimelineTitle",
            slider_object_name="gpsEpochTimelineZoomSlider",
            parent=timeline_card,
        )
        self._timeline_toolbar = timeline_toolbar
        self.timeline_zoom_in_btn = timeline_toolbar.zoom_in_btn
        self.timeline_zoom_out_btn = timeline_toolbar.zoom_out_btn
        self.timeline_fit_btn = timeline_toolbar.fit_btn
        self.timeline_zoom = timeline_toolbar.zoom_slider
        self.timeline_current_lbl = timeline_toolbar.current_lbl
        self.timeline_range_lbl = timeline_toolbar.range_lbl
        self.timeline_visible_lbl = timeline_toolbar.visible_lbl
        timeline_toolbar.zoom_value_changed.connect(self._on_timeline_zoom_changed)
        timeline_toolbar.zoom_in_requested.connect(
            lambda: self._zoom_timeline(1.0 / 1.5)
        )
        timeline_toolbar.zoom_out_requested.connect(
            lambda: self._zoom_timeline(1.5)
        )
        timeline_toolbar.fit_requested.connect(self._on_timeline_fit)
        timeline_layout.addWidget(timeline_toolbar)

        self.timeline = _GpsTimelineCanvas()
        self.timeline.seek_requested.connect(
            lambda frame_idx: self.seek_frame_requested.emit(int(frame_idx))
        )
        self.timeline_content = _EpochTimelineContent(self.timeline)
        self.timeline_content.sync_width()
        self.timeline_scroll = _Page5TimelineScrollArea()
        self.timeline_scroll.setObjectName("gpsEpochTimelineScrollArea")
        self.timeline_scroll.setWidget(self.timeline_content)
        self.timeline_scroll.viewport_width_changed.connect(
            self.timeline.set_viewport_width
        )
        self.timeline_scroll.viewport_width_changed.connect(
            self._sync_timeline_visible_window
        )
        self.timeline_scroll.horizontalScrollBar().valueChanged.connect(
            self._sync_timeline_visible_window
        )
        self.timeline.width_changed.connect(self.timeline_content.sync_width)
        self.timeline.width_changed.connect(self._sync_timeline_visible_window)
        for signal_name in (
            "time_range_changed",
            "viewport_us_changed",
            "playhead_timestamp_changed",
        ):
            signal = getattr(self.timeline, signal_name, None)
            connect = getattr(signal, "connect", None)
            if callable(connect):
                try:
                    connect(self._sync_timeline_visible_window)
                except TypeError:
                    # Not every name in the chain is a Qt signal; skip safely.
                    continue

        timeline_body = QWidget()
        timeline_body.setObjectName("gpsEpochTimelineBody")
        timeline_body.setFixedHeight(self.timeline_content.height())
        timeline_body_layout = QHBoxLayout(timeline_body)
        timeline_body_layout.setContentsMargins(0, 0, 0, 0)
        timeline_body_layout.setSpacing(0)
        label_column = QWidget()
        label_column.setObjectName("gpsEpochTimelineLabelColumn")
        label_column.setFixedSize(
            _GpsTimelineCanvas.TRACK_LABEL_WIDTH,
            self.timeline_content.height(),
        )
        label_layout = QVBoxLayout(label_column)
        label_layout.setContentsMargins(0, 0, 0, 0)
        label_layout.setSpacing(0)
        label_layout.addSpacing(self.timeline_content.ruler.height())
        self.timeline_labels = _EpochTimelineLabels()
        self.timeline_labels._labels = _GpsTimelineCanvas.LANES
        self.timeline_labels.setObjectName("gpsEpochTimelineLabels")
        self.timeline_labels.setToolTip(
            "速度：km/h；加速度：m/s²，按 GPS 相邻有效速度样本差分计算；"
            "Epoch：本记录已保存的条件区间"
        )
        self.timeline_labels.setProperty("page5Theme", True)
        self.timeline_labels.setProperty("page5Golden", True)
        self.timeline_labels.LANE_ROW_HEIGHT = self.timeline.LANE_ROW_HEIGHT
        self.timeline_labels.setFixedSize(
            _GpsTimelineCanvas.TRACK_LABEL_WIDTH,
            self.timeline.height(),
        )
        label_layout.addWidget(self.timeline_labels)
        timeline_body_layout.addWidget(label_column)
        timeline_body_layout.addWidget(self.timeline_scroll, 1)
        timeline_layout.addWidget(timeline_body, 1)
        self._sync_timeline_visible_window()
        return timeline_card

    def _on_timeline_zoom_changed(self, value: int) -> None:
        val = max(0, min(100, int(value)))
        if val <= 25:
            target_us = 12_000_000 - val * 240_000
        else:
            target_us = 6_000_000 - round((val - 25) * (5_000_000 / 75))
        self.timeline.set_viewport_us(target_us * 5)
        self.timeline_content.sync_width()
        playhead = self.timeline.playhead_us
        if playhead is not None:
            self.timeline_scroll.follow_x(self.timeline.x_for_timestamp(playhead))
        self._sync_timeline_visible_window()

    def _zoom_timeline(self, factor: float) -> None:
        if not self.timeline.zoom_viewport(float(factor)):
            return
        self._sync_zoom_slider()
        self.timeline_content.sync_width()
        playhead = self.timeline.playhead_us
        if playhead is not None:
            self.timeline_scroll.follow_x(self.timeline.x_for_timestamp(playhead))
        self._sync_timeline_visible_window()

    def _on_timeline_fit(self) -> None:
        if not self.timeline.fit_viewport():
            self._sync_timeline_visible_window()
            return
        self._sync_zoom_slider()
        self.timeline_content.sync_width()
        self._sync_timeline_visible_window()

    def _sync_zoom_slider(self) -> None:
        viewport_us = max(1, int(getattr(self.timeline, "_viewport_us", 0) or 0) // 5)
        if viewport_us >= 6_000_000:
            value = round((12_000_000 - min(12_000_000, viewport_us)) / 240_000)
        else:
            value = 25 + round(
                (6_000_000 - max(1_000_000, viewport_us)) / (5_000_000 / 75)
            )
        self._timeline_toolbar.set_zoom_value_silent(value)

    def _sync_timeline_visible_window(self, *_args) -> None:
        if not hasattr(self, "timeline"):
            return
        scroll = self.timeline_scroll
        scroll_x = scroll.horizontalScrollBar().value()
        viewport_width = scroll.viewport().width()
        self.timeline.set_visible_window(scroll_x, viewport_width)
        self.timeline_content.ruler.set_visible_window(scroll_x, viewport_width)
        self.timeline_content.ruler.update_playhead(self.timeline.playhead_us)
        start_us, end_us = self.timeline.time_range_us
        viewport_us = int(getattr(self.timeline, "_viewport_us", 0) or 0)
        format_tick = _GpsTimelineCanvas._format_tick
        playhead = self.timeline.playhead_us
        self._timeline_toolbar.set_readouts(
            f"当前 {format_tick(int(playhead)) if playhead is not None else '—'}",
            f"总长 {format_tick(max(0, int(end_us - start_us)))}",
            f"可视 {format_tick(viewport_us)}",
        )

    # ------------------------------------------------------------------
    # State setters (controller signal targets)
    # ------------------------------------------------------------------
    def reset_project_context(self) -> None:
        """Clear local project state and selection flags when switching projects."""
        self._playback_shadow_controller.restore()
        self._initial_selection_emitted = False
        self._analysis_sources_by_recording.clear()
        self.clear_event_run_catalog()
        self.source_selector.set_sources(())
        self._acceleration_loader.clear()
        self._source = None
        self._frame_timeline = None
        self._design = None
        self._section_revision = None
        self._labels = ()
        self._event_runs = ()
        self._gps_track = None
        self._gps_error_message = None
        self._playback_state = None
        self._last_presentation = None
        self._annotation_context_ready = False
        self._total_frames = 0
        if hasattr(self, "video_workspace"):
            self.video_workspace.set_source_meta(0)
            self.video_workspace.show_placeholder("选择记录后加载场景视频")
        if hasattr(self, "mirror_transport"):
            self.mirror_transport.set_frame_range(0)
            self.mirror_transport.sync_frame(0, "当前帧 —")
            self.mirror_transport.sync_playing(False)
            self.mirror_transport.set_enabled_state(False)
        if hasattr(self, "trajectory_map"):
            self.trajectory_map.set_track(None)
            self.trajectory_map.set_basemap(None)
        if hasattr(self, "timeline"):
            self.timeline.set_source(None)
            self.timeline.set_gps_track(None)
            self.timeline.set_fixations(())
        if hasattr(self, "recording_browser"):
            self.recording_browser.set_recordings(())
        if hasattr(self, "factor_combo"):
            self.factor_combo.blockSignals(True)
            self.factor_combo.clear()
            self.factor_combo.blockSignals(False)
        if hasattr(self, "level_combo"):
            self.level_combo.blockSignals(True)
            self.level_combo.clear()
            self.level_combo.blockSignals(False)
        self._render_saved_sections()
        self._sync_timeline_epoch_lane()
        self._refresh_annotation_gating()
        self._refresh_meta_badge()

    def set_recordings(self, recordings: Any) -> None:
        # Feed the shared recording rail; a first auto-selected recording
        # with nothing loaded yet triggers the initial GPS context load.
        self._raw_recordings = tuple(recordings or ())
        self.recording_browser.set_recordings(self._raw_recordings)
        if self._source is None and not self._initial_selection_emitted:
            current = str(self.recording_browser.current_recording_id() or "")
            if current:
                self._initial_selection_emitted = True
                self.recording_selected.emit(current)
        self._refresh_meta_badge()
        self._refresh_source_selector()

    def select_recording(self, recording_id: str) -> None:
        """Mirror a cross-page recording selection into the rail (visual)."""
        target = str(recording_id or "").strip()
        if target:
            self.recording_browser.set_current_recording(target)
            self._refresh_source_selector()

    def set_source(self, source: Any) -> None:
        self._source = source
        # A frame of the previous recording/source must never be captured
        # as an In/Out point of this one.
        self._last_presentation = None
        self._refresh_meta_badge()
        self._refresh_source_selector()
        if source is None:
            self._playback_shadow_controller.restore()
            self.video_workspace.set_source_meta(0)
            self.video_workspace.show_placeholder("选择记录后加载场景视频")
            if hasattr(self, "mirror_transport"):
                self.mirror_transport.set_frame_range(0)
                self.mirror_transport.set_enabled_state(False)
            self.timeline.set_source(None)
            self._total_frames = 0
            self._sync_draft_spin_ranges()
            self._sync_recording_actions()
            return
        total_frames = int(getattr(source, "total_frames", 0) or 0)
        self._total_frames = max(0, total_frames)
        self.video_workspace.set_source_meta(total_frames)
        if hasattr(self, "mirror_transport"):
            self.mirror_transport.set_frame_range(max(0, self._total_frames - 1))
            self.mirror_transport.set_enabled_state(self._total_frames > 0)
            self.mirror_transport.sync_frame(0, "当前帧 000000" if self._total_frames > 0 else "当前帧 —")
        self.timeline.set_source(source)
        self._sync_draft_spin_ranges()
        self._sync_recording_actions()

    def _sync_draft_spin_ranges(self) -> None:
        upper = max(0, self._total_frames - 1)
        for spin in (self.draft_start_spin, self.draft_end_spin):
            spin.setRange(0, upper)

    def set_frame_timeline(self, timeline: Any) -> None:
        self._frame_timeline = timeline
        self.timeline.set_frame_timeline(timeline)
        self._sync_timeline_visible_window()

    def set_annotation_context_ready(self, ready: bool) -> None:
        self._annotation_context_ready = bool(ready)
        self._sync_recording_actions()

    def set_experiment_design(self, design: Any) -> None:
        self._design = design
        self.factor_combo.blockSignals(True)
        self.factor_combo.clear()
        active = self._active_design()
        if active is not None:
            for factor in active.factors:
                if factor.active:
                    self.factor_combo.addItem(factor.display_name, factor.factor_id)
        if self.factor_combo.count() > 0:
            self.factor_combo.setCurrentIndex(0)
        self.factor_combo.blockSignals(False)
        self._on_factor_changed(self.factor_combo.currentIndex())
        self._refresh_annotation_gating()

    def set_section_revision(self, revision: Any) -> None:
        self._section_revision = revision
        self._render_saved_sections()
        self._sync_timeline_epoch_lane()
        self._refresh_annotation_gating()

    def _sync_timeline_epoch_lane(self) -> None:
        """Project the loaded section revision onto the timeline Epoch lane.

        Uses the same ``label_id`` / ``epoch_id`` shape Label Epoch feeds its
        lane, so the shared span layout and painter render it identically.
        """
        if not hasattr(self, "timeline"):
            return
        revision = self._section_revision
        conditions = tuple(getattr(revision, "conditions", ()) or ())
        sections = tuple(getattr(revision, "sections", ()) or ())
        labels = tuple(
            SimpleNamespace(
                label_id=str(getattr(condition, "condition_id", "") or ""),
                name=str(
                    getattr(condition, "display_name", None)
                    or getattr(condition, "condition_id", "")
                ),
                color_hex=str(getattr(condition, "color_hex", None) or "#7658F5"),
            )
            for condition in conditions
        )
        spans = tuple(
            SimpleNamespace(
                epoch_id=str(getattr(section, "section_id", "") or ""),
                label_id=str(getattr(section, "condition_id", "") or ""),
                start_frame_idx=int(getattr(section, "start_frame_idx", 0) or 0),
                end_frame_idx=int(getattr(section, "end_frame_idx", 0) or 0),
            )
            for section in sections
        )
        self.timeline.set_epoch_labels(labels)
        self.timeline.set_epoch_spans(spans)

    def set_labels(self, labels: Any) -> None:
        self._labels = tuple(labels or ())

    def set_event_runs(self, runs: Any) -> None:
        self._event_runs = tuple(runs or ())

    def set_presentation(self, presentation: Any) -> None:
        frame = getattr(presentation, "frame", None)
        if frame is None:
            return
        frame_index = max(0, int(getattr(frame, "frame_index", 0)))
        self.video_workspace.present(presentation)
        self.mirror_transport.sync_frame(frame_index, f"当前帧 {frame_index:06d}")
        self.trajectory_map.set_current_session_us(
            getattr(presentation, "frame_time_us", None)
        )
        self.timeline.set_playhead(frame_index)
        target_x = self.timeline.x_for_frame(frame_index)
        if getattr(self, "_playback_state", None) is PlaybackState.PLAYING:
            bar = self.timeline_scroll.horizontalScrollBar()
            if bar.maximum() > 0:
                vw = max(1, self.timeline_scroll.viewport().width())
                if (
                    target_x < bar.value() + vw * 0.15
                    or target_x > bar.value() + vw * 0.85
                ):
                    self.timeline_scroll.follow_x(target_x)
        else:
            self.timeline_scroll.follow_x(target_x)
        self._last_presentation = presentation

    def set_playback_state(self, state: Any) -> None:
        value = getattr(state, "value", state)
        try:
            normalized = PlaybackState(str(value).lower())
        except ValueError:
            normalized = PlaybackState.EMPTY
        self._playback_state = normalized
        playing = normalized is PlaybackState.PLAYING
        self._playback_shadow_controller.set_playing(playing)
        self.video_workspace.set_playback_state(playing)
        self.mirror_transport.sync_playing(playing)

    def set_save_state(self, state: Any) -> None:
        self._save_state = state
        value = str(getattr(state, "value", state) or "").upper()
        text = {
            "SAVING": "正在保存…",
            "SAVED": "已保存",
            "CONFLICT": "保存冲突：修订已更新，请重试",
        }.get(value, "")
        self._set_save_state_text(text)
        self._sync_recording_actions()

    def _is_annotation_error(self, code: str) -> bool:
        code = str(code or "").upper()
        return code.startswith("EPOCH_") and any(
            keyword in code for keyword in self._ANNOTATION_ERROR_KEYWORDS
        )

    def set_error(self, error: Any) -> None:
        message = str(getattr(error, "message", "") or error or "").strip()
        code = str(getattr(error, "code", "") or "")
        if self._is_annotation_error(code):
            text = self._ANNOTATION_ERROR_TEXT.get(code) or f"区间操作失败：{message or code}"
            self._set_save_state_text(text)
            self.save_state_lbl.setToolTip(f"{text}\n\n{code}: {message}".strip())
            return
        self.meta_badge.setText(message or "载入出错")
        if message:
            self.video_workspace.show_placeholder(message)

    def set_gps_track(
        self, track: Optional[GpsTrackView], error_message: Optional[str] = None
    ) -> None:
        self._gps_track = track
        self._gps_error_message = error_message
        self.trajectory_map.set_track(track, error_message)
        self.timeline.set_gps_track(track)
        self._acceleration_loader.clear()
        if self.isVisible():
            self._acceleration_loader.request(track)
        else:
            self.acceleration_status_lbl.setText("加速度：进入页面后计算")
        self._apply_basemap_for_track(track)
        self._refresh_meta_badge()

    def set_timeline_events(self, events: Any) -> None:
        """Render only the source-scoped event stream supplied by bootstrap."""
        duration = int(getattr(self._source, "duration_us", 0) or 0)
        self.timeline.set_events(tuple(events or ()), start_us=0, end_us=duration or None)

    def set_timeline_fixations(self, fixations: Any) -> None:
        """Populate the shared Review-canvas fixation lane."""
        self.timeline.set_fixations(tuple(fixations or ()))

    def set_basemap_root_provider(self, provider: Any) -> None:
        """Provide a callable returning the configured basemap directory string."""
        self._basemap_root_provider = provider
        if self._gps_track is not None:
            self._apply_basemap_for_track(self._gps_track)

    def _apply_basemap_for_track(self, track: Optional[GpsTrackView]) -> None:
        """Match a local MBTiles catalog against the active track bounds.

        Searches candidate directories in order: user-configured settings root,
        HMET_GPS_BASEMAP_DIR environment variable, and built-in software defaults.
        """
        if track is None or not track.aligned or not track.points:
            self.trajectory_map.set_basemap(None)
            return
        lats = [point.latitude for point in track.points]
        lons = [point.longitude for point in track.points]
        configured_root = ""
        provider = getattr(self, "_basemap_root_provider", None)
        if callable(provider):
            try:
                configured_root = str(provider() or "")
            except Exception:
                configured_root = ""
        candidates = resolve_basemap_candidate_directories(
            configured_root=configured_root,
            env_value=os.environ.get("HMET_GPS_BASEMAP_DIR"),
        )
        source = select_covering_basemap(
            candidates, min(lats), min(lons), max(lats), max(lons),
            map_type=self.basemap_combo.currentData(),
        )
        message = (
            None if source is not None
            else f"当前区域无{self.basemap_combo.currentText()}地图离线底图"
        )
        tooltip = message
        if source is not None:
            tooltip = "\n".join(filter(None, (source.metadata.name, source.metadata.attribution)))
        self.basemap_combo.setToolTip(tooltip)
        self.trajectory_map.set_basemap(source, unavailable_message=message)

    def _on_basemap_mode_changed(self, _index: int) -> None:
        self._apply_basemap_for_track(self._gps_track)

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def _refresh_meta_badge(self) -> None:
        text = "未选择记录"
        if self._source is not None:
            recording_id = str(getattr(self._source, "recording_id", "") or "")
            if recording_id:
                text = recording_id
        track = self._gps_track
        if track is not None and not track.available:
            text = f"{text} · 无 GPS 数据"
        elif track is not None and track.available and not track.aligned:
            text = f"{text} · GPS 对齐失败"
        elif track is not None and track.aligned:
            text = f"{text} · GPS {track.alignment_quality}"
        elif self._gps_error_message:
            text = f"{text} · GPS 读取失败"
        if track is not None:
            visible_text = "GPS 已对齐" if track.aligned else ("GPS 对齐失败" if track.available else "无 GPS 数据")
        elif self._gps_error_message:
            visible_text = "GPS 读取失败"
        else:
            visible_text = "GPS 待加载" if self._source is not None else "未选择记录"
        self.meta_badge.setText(visible_text)
        self.meta_badge.setToolTip(text)

    def _update_gps_viewport_metrics(self) -> None:
        scroll = getattr(self, "scroll", None)
        if scroll is None:
            return
        self._update_gps_horizontal_scroll_policy()
        viewport_height = int(scroll.viewport().height())
        if viewport_height <= 0:
            return

        # Records card and video/map row share the space above the timeline.
        # The workspace floor keeps the old minimum so small windows scroll.
        bottom_row_height = GPS_EPOCH_TIMELINE_HEIGHT
        top_row_height = max(
            GPS_EPOCH_WORKSPACE_MIN_HEIGHT - bottom_row_height - PAGE5_TIMELINE_GAP,
            viewport_height - GPS_EPOCH_TOP_INSET - PAGE5_TIMELINE_GAP
            - bottom_row_height - GPS_EPOCH_BOTTOM_RESERVE,
        )
        header_height = PAGE5_HEIGHT_HEADER
        video_height = top_row_height - header_height - PAGE5_HEADER_GAP
        body_height = top_row_height + PAGE5_TIMELINE_GAP + bottom_row_height + GPS_EPOCH_BOTTOM_RESERVE
        content_height = GPS_EPOCH_TOP_INSET + body_height
        self._gps_body_grid.setRowMinimumHeight(0, header_height + PAGE5_HEADER_GAP)
        self._timeline_gap.setFixedHeight(PAGE5_TIMELINE_GAP)

        content = scroll.widget()
        if content is not None:
            if content.minimumHeight() != content_height:
                content.setMinimumHeight(content_height)
            if content.height() != content_height:
                content.setFixedHeight(content_height)
            body_min_w = self._gps_workspace.minimumWidth()
            content.setMinimumWidth(body_min_w + PAGE5_MARGIN_PAGE)

        if self._gps_workspace.height() != body_height:
            self._gps_workspace.setFixedHeight(body_height)

        self.recording_browser.resize_to_height(top_row_height)

        if hasattr(self, "_header_widget") and self._header_widget.height() != header_height:
            self._header_widget.setFixedHeight(header_height)

        if self.video_workspace.height() != video_height:
            self.video_workspace.setFixedHeight(video_height)

        compact_video = self.video_workspace.width() < 520
        self.video_workspace.transport.set_compact(compact_video)
        compact_map = self.gps_card.width() < 520
        self.mirror_transport.set_compact(compact_map)
        self._map_readout_layout.removeWidget(self.map_coord_lbl)
        if compact_map:
            self._map_readout_layout.addWidget(self.map_coord_lbl, 1, 0, 1, 3)
        else:
            self._map_readout_layout.addWidget(self.map_coord_lbl, 0, 3)
        self._map_readout_layout.invalidate()
        overhead = self.video_workspace.transport.sizeHint().height() + 18
        canvas_height = max(96, video_height - overhead)
        panel = getattr(self.video_workspace, "panel", None)
        if panel is not None and hasattr(panel, "_viewport_host"):
            panel._viewport_host.setMinimumHeight(canvas_height)
            panel._viewport_host.setMaximumHeight(canvas_height)
            panel._viewport_host.setFixedHeight(canvas_height)
        if hasattr(self.video_workspace, "canvas"):
            self.video_workspace.canvas.setMinimumHeight(canvas_height)
            self.video_workspace.canvas.setMaximumHeight(canvas_height)
            self.video_workspace.canvas.setFixedHeight(canvas_height)

        if self.gps_card.height() != video_height:
            self.gps_card.setFixedHeight(video_height)

        if self.timeline_card.height() != bottom_row_height:
            self.timeline_card.setFixedHeight(bottom_row_height)

        if self.epoch_workspace.height() != bottom_row_height:
            self.epoch_workspace.setFixedHeight(bottom_row_height)

        self._gps_body_grid.invalidate()
        self._gps_body_grid.activate()
        self.bottom_workspace.setFixedHeight(bottom_row_height)
        self.bottom_workspace.layout().invalidate()
        self.bottom_workspace.layout().activate()

    def _update_gps_horizontal_scroll_policy(self) -> None:
        body = getattr(self, "_gps_workspace", None)
        scroll = getattr(self, "scroll", None)
        if body is None or scroll is None:
            return
        viewport_w = scroll.viewport().width()
        required_width = body.minimumWidth() + PAGE5_MARGIN_PAGE
        if 0 < viewport_w < required_width:
            policy = Qt.ScrollBarPolicy.ScrollBarAsNeeded
        else:
            policy = Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        scroll.setHorizontalScrollBarPolicy(policy)

    def eventFilter(self, watched, event) -> bool:  # noqa: N802 - Qt override
        if (
            event.type() == QEvent.Type.MouseButtonPress
            and any(watched is item for item in self._lock_watch_objects)
            and not watched.isEnabled()
        ):
            lock = self._annotation_lock_reason()
            if lock is not None:
                self._show_annotation_lock_prompt(*lock)
                return True
        if (
            hasattr(self, "scroll")
            and watched == self.scroll.viewport()
            and event.type() == QEvent.Type.Resize
        ):
            self._resize_scheduler.request()
        return super().eventFilter(watched, event)

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt override
        super().resizeEvent(event)
        self._update_gps_horizontal_scroll_policy()
        self._resize_scheduler.request()

    def showEvent(self, event) -> None:  # noqa: N802 - Qt override
        super().showEvent(event)
        self._update_gps_horizontal_scroll_policy()
        self._update_gps_viewport_metrics()
        self.recording_context_requested.emit()
        self._acceleration_loader.request(self._gps_track)

    def hideEvent(self, event) -> None:  # noqa: N802 - Qt override
        super().hideEvent(event)
        self._playback_shadow_controller.restore()
        self.page_deactivated.emit()


