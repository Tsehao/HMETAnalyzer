"""Video preview and optional external-camera synchronization page."""

from __future__ import annotations

from dataclasses import replace
from typing import Any, Mapping, Sequence

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QButtonGroup,
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSlider,
    QTableWidget,
    QTableWidgetItem,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from hmet_analyzer.app.pages.analysis.page10_sync_surface import (
    Page10SyncSurface,
    _Page10ComboBox,
)
from hmet_analyzer.app.themes.analysis_light_theme import (
    register_analysis_light_grid_host,
    register_analysis_light_page,
)
from hmet_analyzer.app.themes.tokens import STATUS_ERROR, STATUS_OK
from hmet_analyzer.app.widgets.asset_icons import analysis_asset_label
from hmet_analyzer.app.widgets.toggle_switch import ToggleSwitch
from hmet_analyzer.app.widgets.transport_row import SPEED_STEP_RATE_ITEMS
from hmet_analyzer.app.widgets.unified_video_player_panel import UnifiedVideoPlayerPanel
from hmet_analyzer.app.widgets.video_playback_icons import (
    PlaybackIconRole,
    set_playback_icon,
)
from hmet_analyzer.app.widgets.video_surface import VideoSurface
from hmet_analyzer.application.dto.analysis import EventRunDetailView
from hmet_analyzer.application.dto.common import ProgressView
from hmet_analyzer.application.dto.sync_preview import (
    AlignmentBatchResultView,
    AlignmentResultView,
    EventSourceOptionView,
    ExternalSyncStateView,
    FramePresentationView,
    GazeTransferResultView,
    PlaybackState,
    RecordingVideoChoiceView,
    SceneVideoDescriptorView,
    SyncPreviewSettingsView,
    SyncVideoPairView,
)


class SyncPreviewPage(QWidget):
    """Inspect a scene-video stream, select recordings, and manage external camera synchronization."""

    external_camera_changed = Signal(bool)
    external_camera_mapping_requested = Signal()
    subject_selected = Signal(str)

    # Playback & User Intent Signals
    play_requested = Signal()
    pause_requested = Signal()
    seek_frame_requested = Signal(int)
    step_frames_requested = Signal(int)
    external_play_requested = Signal()
    external_pause_requested = Signal()
    external_seek_frame_requested = Signal(int)
    external_step_frames_requested = Signal(int)
    speed_changed = Signal(float)
    mapping_requested = Signal()
    batch_mapping_requested = Signal(object)  # tuple[str, ...]
    mapping_cancel_requested = Signal()
    alignment_requested = Signal(object)  # SyncAlignmentRequestView
    batch_alignment_requested = Signal(object, object)  # (SyncAlignmentRequestView, tuple[str, ...])
    alignment_confirmed = Signal(object)  # AlignmentResultView
    alignment_batch_finished = Signal(object)  # AlignmentBatchResultView
    save_dataset_requested = Signal()
    event_run_selected = Signal(object)  # Optional[str]
    event_source_selected = Signal(object)  # EventSourceOptionView
    settings_changed = Signal(object)    # SyncPreviewSettingsView
    retry_requested = Signal()
    aoi_navigation_requested = Signal()
    source_identity_verification_requested = Signal()
    source_identity_verification_cancel_requested = Signal()


    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("syncPreviewPage")
        register_analysis_light_page(self)
        self._selected_subject_id = "—"
        self._active_recording_id: str | None = None
        self._recording_choices: tuple[RecordingVideoChoiceView, ...] = ()
        self._recording_capabilities: dict[str, RecordingVideoChoiceView] = {}
        self._gaze_availability_by_recording: dict[str, bool] = {}
        self._external_videos_by_recording: dict[str, bool] = {}
        self._mapping_runs_by_recording: dict[str, Sequence[Any]] = {}
        self._settings = SyncPreviewSettingsView()
        self._scene_playback_state = PlaybackState.EMPTY
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Keep the established widgets alive for controller/test compatibility
        # while the Page10 surface becomes the only visible presentation.
        self._legacy_host = QWidget()
        self._legacy_host.setObjectName("page10LegacyHost")
        self._legacy_host.hide()
        self._build_legacy_ui(self._legacy_host)
        root.addWidget(self._legacy_host)

        self.page10_surface = Page10SyncSurface()
        register_analysis_light_grid_host(
            self,
            self.page10_surface._analysis_light_grid_content,
            self.page10_surface.scroll,
        )
        self.page10_surface.recording_selected.connect(self._on_page10_recording_selected)
        self.page10_surface.play_requested.connect(self.play_requested.emit)
        self.page10_surface.pause_requested.connect(self.pause_requested.emit)
        self.page10_surface.seek_frame_requested.connect(self.seek_frame_requested.emit)
        self.page10_surface.step_frames_requested.connect(self.step_frames_requested.emit)
        self.page10_surface.external_play_requested.connect(self.external_play_requested.emit)
        self.page10_surface.external_pause_requested.connect(self.external_pause_requested.emit)
        self.page10_surface.external_seek_frame_requested.connect(self.external_seek_frame_requested.emit)
        self.page10_surface.external_step_frames_requested.connect(self.external_step_frames_requested.emit)
        self.page10_surface.speed_changed.connect(self.speed_changed.emit)
        self.page10_surface.mapping_requested.connect(self.mapping_requested.emit)
        self.page10_surface.batch_mapping_requested.connect(self.batch_mapping_requested.emit)
        self.page10_surface.event_source_selected.connect(self.event_source_selected.emit)
        self.page10_surface.mapping_cancel_requested.connect(
            self.mapping_cancel_requested.emit
        )
        self.page10_surface.alignment_requested.connect(self.alignment_requested.emit)
        self.page10_surface.batch_alignment_requested.connect(self.batch_alignment_requested.emit)
        self.page10_surface.alignment_confirmed.connect(self.alignment_confirmed.emit)
        self.page10_surface.save_dataset_requested.connect(self.save_dataset_requested.emit)
        self.page10_surface.settings_changed.connect(self.settings_changed.emit)
        self.page10_surface.source_identity_verification_requested.connect(
            self.source_identity_verification_requested.emit
        )
        self.page10_surface.source_identity_verification_cancel_requested.connect(
            self.source_identity_verification_cancel_requested.emit
        )
        self.page10_source_identity_button = (
            self.page10_surface.page10_source_identity_button
        )
        self.page10_source_identity_status = (
            self.page10_surface.page10_source_identity_status
        )
        root.addWidget(self.page10_surface, 1)

        # Public aliases make the new surface easy to inspect without changing
        # the existing SyncPreviewPage ownership boundary.
        for name in (
            "page10_recordings_list",
            "page10_recordings_search",
            "page10_current_subject_label",
            "page10_linked_badge",
            "page10_scene_video_canvas",
            "page10_external_video_canvas",
            "page10_scene_transport_row",
            "page10_external_transport_row",
            "page10_scene_timeline",
            "page10_external_timeline",
            "page10_sync_play_button",
            "page10_ransac_slider",
            "page10_ransac_value",
            "page10_transform_combo",
            "page10_sampling_group",
            "page10_mapping_mode_combo",
            "page10_external_play_button",
            "page10_external_step_back_button",
            "page10_external_step_forward_button",
            "page10_gaze_overlay_toggle",
            "page10_gaze_overlay_status",
            "page10_scene_frame_edit",
            "page10_external_frame_edit",
            "page10_auto_align_button",
            "page10_confirm_align_button",
            "page10_match_confidence_label",
            "page10_run_mapping_button",
            "page10_event_source_combo",
            "page10_mapping_progress",
            "page10_cancel_mapping_button",
            "page10_save_dataset_button",
            "page10_action_status",
            "page10_pending_badge",
        ):
            setattr(self, name, getattr(self.page10_surface, name))
        self._set_external_camera_enabled(False, emit_signal=False)

    def _build_legacy_ui(self, host: QWidget) -> None:
        root = QVBoxLayout(host)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self.scroll = QScrollArea()
        self.scroll.setObjectName("syncPreviewScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        content = QWidget()
        content.setObjectName("syncPreviewContent")
        layout = QVBoxLayout(content)
        layout.setContentsMargins(30, 24, 30, 40)
        layout.setSpacing(16)

        # 1. Header
        layout.addWidget(self._build_header())

        # 2. Metadata summary strip
        layout.addWidget(self._build_metadata_strip())

        # 3. Subject / recording selector card
        layout.addWidget(self._build_subject_card())

        # 4. Scene video player & Gaze display section
        layout.addWidget(self._build_video_section())

        # 5. Connecting transition indicator
        layout.addWidget(self._build_scroll_transition())

        # 6. External camera sync & mapping section
        layout.addWidget(self._build_external_sync_section())

        # 7. Bottom footer notice
        layout.addWidget(self._build_bottom_footer())

        layout.addStretch()

        self.scroll.setWidget(content)
        root.addWidget(self.scroll)

    def _build_header(self) -> QWidget:
        header = QWidget()
        header.setObjectName("syncPreviewHeader")
        layout = QVBoxLayout(header)
        layout.setContentsMargins(0, 0, 0, 2)
        layout.setSpacing(5)

        row = QHBoxLayout()
        row.setSpacing(12)
        self.title_lbl = QLabel("3.1 SYN: Video preview & sync")
        self.title_lbl.setObjectName("syncPreviewTitle")
        row.addWidget(self.title_lbl)

        self.backend_badge = QLabel("Preview backend unavailable")
        self.backend_badge.setObjectName("syncPreviewCapability")
        self.backend_badge.setToolTip("Scene-video player and synchronization backend are not connected.")
        row.addWidget(self.backend_badge)
        row.addStretch()
        layout.addLayout(row)

        subtitle = QLabel("Verify scene video, gaze overlay, and optional external-camera use.")
        subtitle.setObjectName("syncPreviewSubtitle")
        layout.addWidget(subtitle)
        return header


    def _build_metadata_strip(self) -> QFrame:
        strip = QFrame()
        strip.setObjectName("syncMetadataStrip")
        layout = QHBoxLayout(strip)
        layout.setContentsMargins(20, 14, 20, 14)
        layout.setSpacing(16)

        self.recording_value = self._metadata_item(
            layout, "An_E1.png", "Recording", "—"
        )
        self._divider(layout)
        self.scene_video_value = self._metadata_item(
            layout, "An_E5.png", "Scene video", "—"
        )
        self._divider(layout)
        self.gaze_value = self._metadata_item(
            layout, "An_E4.png", "Gaze", "—"
        )
        self._divider(layout)
        self.session_length_value = self._metadata_item(
            layout, "An_E10.png", "Session length", "—"
        )
        return strip

    @staticmethod
    def _metadata_item(
        layout: QHBoxLayout,
        asset_name: str,
        label: str,
        value: str,
        value_color: str | None = None,
    ) -> QLabel:
        item = QWidget()
        item_layout = QHBoxLayout(item)
        item_layout.setContentsMargins(0, 0, 0, 0)
        item_layout.setSpacing(12)

        icon_label = analysis_asset_label(asset_name, size=32, object_name="syncMetadataIcon")
        copy = QVBoxLayout()
        copy.setSpacing(2)
        label_widget = QLabel(label)
        label_widget.setObjectName("syncMetadataLabel")
        value_widget = QLabel(value)
        value_widget.setObjectName("syncMetadataValue")
        if value_color:
            value_widget.setStyleSheet(f"color: {value_color}; font-weight: 700;")
        value_widget.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        copy.addWidget(label_widget)
        copy.addWidget(value_widget)
        item_layout.addWidget(icon_label)
        item_layout.addLayout(copy)
        layout.addWidget(item, 1)
        return value_widget

    @staticmethod
    def _divider(layout: QHBoxLayout) -> None:
        divider = QFrame()
        divider.setObjectName("syncMetadataDivider")
        divider.setFixedSize(1, 36)
        layout.addWidget(divider)

    def _build_subject_card(self) -> QFrame:
        card = QFrame()
        card.setObjectName("syncSubjectCard")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(14)

        # Card header row
        header_row = QHBoxLayout()
        header_left = QVBoxLayout()
        header_left.setSpacing(2)

        title = QLabel("Select subject / recording")
        title.setObjectName("syncSubjectCardTitle")
        subtitle = QLabel("Choose a subject (folder) to load the matching video and events.")
        subtitle.setObjectName("syncSubjectCardSubtitle")
        header_left.addWidget(title)
        header_left.addWidget(subtitle)
        header_row.addLayout(header_left)
        header_row.addStretch()

        self.refresh_subjects_btn = QPushButton("Refresh")
        self.refresh_subjects_btn.setObjectName("syncRefreshButton")
        self.refresh_subjects_btn.setFixedSize(90, 36)
        self.refresh_subjects_btn.setCursor(Qt.CursorShape.PointingHandCursor)

        self.open_folder_btn = QPushButton("Open folder")
        self.open_folder_btn.setObjectName("syncOpenFolderButton")
        self.open_folder_btn.setFixedHeight(36)
        self.open_folder_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.open_folder_btn.setEnabled(False)
        self.open_folder_btn.setToolTip("Select recordings from the active project.")

        header_row.addWidget(self.refresh_subjects_btn)
        header_row.addWidget(self.open_folder_btn)
        layout.addLayout(header_row)

        # Subjects Table
        self.subject_table = QTableWidget()
        self.subject_table.setObjectName("syncSubjectTable")
        self.subject_table.setColumnCount(6)
        self.subject_table.setHorizontalHeaderLabels([
            "Subject ID", "Date", "Session length", "Video", "Events", "Last modified"
        ])
        self.subject_table.verticalHeader().setVisible(False)
        self.subject_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.subject_table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.subject_table.setShowGrid(False)
        self.subject_table.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        header = self.subject_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        self.subject_table.setColumnWidth(0, 160)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        self.subject_table.setColumnWidth(2, 130)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Interactive)
        self.subject_table.setColumnWidth(3, 90)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.Interactive)
        self.subject_table.setColumnWidth(4, 90)
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)

        layout.addWidget(self.subject_table)

        # Table Footer
        self.subject_footer_lbl = QLabel("No subjects loaded")
        self.subject_footer_lbl.setObjectName("syncSubjectFooter")
        layout.addWidget(self.subject_footer_lbl)

        return card


    def _select_subject(self, radio: QRadioButton, subject_id: str) -> None:
        radio.setChecked(True)
        self._on_subject_toggled(subject_id)

    def _on_subject_toggled(self, subject_id: str) -> None:
        self._selected_subject_id = subject_id
        self.subject_selected.emit(subject_id)
        if hasattr(self, "sample_lbl"):
            self.sample_lbl.setText(subject_id)

    @staticmethod
    def _status_badge_widget(ok: bool, ok_text: str, fail_text: str) -> QWidget:
        w = QWidget()
        lay = QHBoxLayout(w)
        lay.setContentsMargins(4, 0, 4, 0)
        lay.setSpacing(4)
        icon = QLabel("✔" if ok else "✘")
        icon.setObjectName("syncBadgeIconOk" if ok else "syncBadgeIconFail")
        lbl = QLabel(ok_text if ok else fail_text)
        lbl.setObjectName("syncBadgeTextOk" if ok else "syncBadgeTextFail")
        lay.addWidget(icon)
        lay.addWidget(lbl)
        lay.addStretch()
        return w


    def _build_video_section(self) -> QWidget:
        section = QWidget()
        layout = QHBoxLayout(section)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(16)

        # Left player uses the shared shell; renderer and controls remain SYN-owned.
        self.video_player_panel = UnifiedVideoPlayerPanel("Scene video player")
        self.video_placeholder = VideoSurface()
        self.video_placeholder.setObjectName("syncVideoPlaceholder")
        self.video_placeholder.setAccessibleName("Scene video preview")
        self.video_player_panel.set_status_widget(self.backend_badge)
        self.video_player_panel.set_viewport(self.video_placeholder)
        self.video_controls = QWidget()
        self.video_controls.setObjectName("syncVideoControls")
        controls_layout = QVBoxLayout(self.video_controls)
        controls_layout.setContentsMargins(0, 0, 0, 0)
        controls_layout.setSpacing(8)
        controls_layout.addLayout(self._build_playback_controls())
        controls_layout.addWidget(self._build_player_footer())
        self.video_player_panel.set_controls_widget(self.video_controls)
        layout.addWidget(self.video_player_panel, 75)

        # Right Gaze & Playback Info Card
        info = QFrame()
        info.setObjectName("syncGazeInfoCard")
        info.setMinimumWidth(230)
        info.setMaximumWidth(280)
        info_layout = QVBoxLayout(info)
        info_layout.setContentsMargins(16, 16, 16, 16)
        info_layout.setSpacing(12)

        self.gaze_overlay_toggle = self._toggle_row(info_layout, "Gaze overlay", True)
        self.gaze_trail_toggle = self._toggle_row(info_layout, "Gaze trail", True)
        self.invalid_samples_toggle = self._toggle_row(info_layout, "Invalid samples", False)
        self.event_overlay_toggle = self._toggle_row(info_layout, "Event overlay", True)

        self.gaze_overlay_toggle.toggled.connect(self._emit_settings_change)
        self.gaze_trail_toggle.toggled.connect(self._emit_settings_change)
        self.invalid_samples_toggle.toggled.connect(self._emit_settings_change)
        self.event_overlay_toggle.toggled.connect(self._emit_settings_change)

        info_layout.addSpacing(4)
        self.coord_combo = self._selector("Coordinate space", "—")
        self.res_combo = self._selector("Resolution", "—")
        info_layout.addWidget(self.coord_combo)
        info_layout.addWidget(self.res_combo)

        # Event run selector
        self.event_run_selector = QComboBox()
        self.event_run_selector.setObjectName("syncEventRunSelector")
        self.event_run_selector.currentIndexChanged.connect(self._on_event_run_combo_changed)
        event_run_wrap = QWidget()
        er_lay = QVBoxLayout(event_run_wrap)
        er_lay.setContentsMargins(0, 0, 0, 0)
        er_lay.setSpacing(4)
        er_lbl = QLabel("Selected event run")
        er_lbl.setObjectName("syncSelectorLabel")
        er_lay.addWidget(er_lbl)
        er_lay.addWidget(self.event_run_selector)
        info_layout.addWidget(event_run_wrap)

        info_layout.addSpacing(6)
        info_layout.addWidget(self._build_mini_metadata())
        info_layout.addStretch()
        layout.addWidget(info, 25)

        return section


    @staticmethod
    def _section_heading(asset_icon_name: str, text: str) -> QWidget:
        heading = QWidget()
        layout = QHBoxLayout(heading)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        icon_label = analysis_asset_label(asset_icon_name, size=24, object_name="syncSectionIcon")
        label = QLabel(text)
        label.setObjectName("syncSectionTitle")
        layout.addWidget(icon_label)
        layout.addWidget(label)
        return heading


    def _build_playback_controls(self) -> QHBoxLayout:

        controls = QHBoxLayout()
        controls.setSpacing(8)

        self.jump_start_btn = self._control_button("first_frame", "跳到开头")
        self.jump_start_btn.setEnabled(False)
        self.jump_start_btn.clicked.connect(lambda: self.seek_frame_requested.emit(0))
        controls.addWidget(self.jump_start_btn)

        self.prev_btn = self._control_button("previous_frame", "Previous frame")
        self.prev_btn.setEnabled(False)
        self.prev_btn.clicked.connect(lambda: self.step_frames_requested.emit(-1))
        controls.addWidget(self.prev_btn)

        self.play_btn = QPushButton()
        self.play_btn.setObjectName("syncPlayButton")
        set_playback_icon(self.play_btn, "play", primary=True)
        self.play_btn.setAccessibleName("Play or pause scene video")
        self.play_btn.setToolTip("Play / Pause")
        self.play_btn.setEnabled(False)
        self.play_btn.setFixedSize(36, 36)
        self.play_btn.clicked.connect(self._handle_play_pause_click)
        controls.addWidget(self.play_btn)

        self.step_btn = self._control_button("next_frame", "Next frame")
        self.step_btn.setEnabled(False)
        self.step_btn.clicked.connect(lambda: self.step_frames_requested.emit(1))
        controls.addWidget(self.step_btn)

        self.jump_end_btn = self._control_button("last_frame", "跳到结尾")
        self.jump_end_btn.setEnabled(False)
        self.jump_end_btn.clicked.connect(
            lambda: self.seek_frame_requested.emit(max(0, self.timeline.maximum()))
        )
        controls.addWidget(self.jump_end_btn)

        # Timeline Slider with timestamps
        timeline_box = QHBoxLayout()
        timeline_box.setSpacing(10)
        self.timeline = QSlider(Qt.Orientation.Horizontal)
        self.timeline.setObjectName("syncTimeline")
        self.timeline.setEnabled(False)
        self.timeline.setRange(0, 1000)
        self.timeline.setValue(0)
        self.timeline.sliderReleased.connect(self._handle_slider_released)

        self.time_lbl = QLabel("00:00:00.000 / 00:00:00.000")
        self.time_lbl.setObjectName("syncTimelineTime")

        timeline_box.addWidget(self.time_lbl)
        timeline_box.addWidget(self.timeline, 1)
        controls.addLayout(timeline_box, 1)

        # Keep the hidden compatibility presentation on the same Golden Page
        # speed-control implementation as the visible Page10 surface.
        self.speed_combo = _Page10ComboBox()
        self.speed_combo.setObjectName("syncSpeedCombo")
        self.speed_combo.setAccessibleName("播放速度")
        self.speed_combo.addItems(SPEED_STEP_RATE_ITEMS)
        self.speed_combo.setCurrentText("1.0×")
        self.speed_combo.setFixedWidth(72)
        self.speed_combo.currentTextChanged.connect(self._handle_speed_changed)

        self.fullscreen_btn = self._control_button("fullscreen", "Fullscreen preview")
        self.fullscreen_btn.setEnabled(False)
        self.fullscreen_btn.setToolTip("Fullscreen playback is reserved for a later release.")
        controls.addWidget(self.speed_combo)
        controls.addWidget(self.fullscreen_btn)
        return controls

    def _build_player_footer(self) -> QFrame:
        footer = QFrame()
        footer.setObjectName("syncPlayerFooter")
        footer.hide()
        layout = QHBoxLayout(footer)
        layout.setContentsMargins(0, 0, 0, 0)
        self.coord_lbl = QLabel("Unavailable")
        layout.addWidget(self.coord_lbl)
        return footer

    def _toggle_row(self, layout: QVBoxLayout, text: str, checked: bool) -> ToggleSwitch:
        row = QWidget()
        row_layout = QHBoxLayout(row)
        row_layout.setContentsMargins(0, 0, 0, 0)
        row_layout.setSpacing(8)
        label = QLabel(text)
        label.setObjectName("syncGazeToggleLabel")
        toggle = ToggleSwitch()
        toggle.setObjectName("syncGazeToggle")
        toggle.setChecked(checked)
        toggle.setAccessibleName(text)
        row_layout.addWidget(label)
        row_layout.addStretch()
        row_layout.addWidget(toggle)
        layout.addWidget(row)
        return toggle

    @staticmethod
    def _selector(label: str, placeholder: str) -> QWidget:
        wrapper = QWidget()
        layout = QVBoxLayout(wrapper)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        title = QLabel(label)
        title.setObjectName("syncSelectorLabel")
        combo = QComboBox()
        combo.setObjectName("syncSelector")
        combo.addItem(placeholder)
        combo.setEnabled(False)
        layout.addWidget(title)
        layout.addWidget(combo)
        return wrapper

    def _build_mini_metadata(self) -> QFrame:
        card = QFrame()
        card.setObjectName("syncMiniMetadata")
        layout = QGridLayout(card)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setHorizontalSpacing(10)
        layout.setVerticalSpacing(8)

        items = [
            ("Frame", "— / —"),
            ("Session time", "—"),
            ("Sample ID", "—"),
            ("Video resolution", "—"),
        ]

        for row, (label, val) in enumerate(items):
            left = QLabel(label)
            left.setObjectName("syncMiniMetadataLabel")
            right = QLabel(val)
            right.setObjectName("syncMiniMetadataValue")
            right.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            if label == "Sample ID":
                self.sample_lbl = right
            elif label == "Frame":
                self.frame_lbl = right
            elif label == "Session time":
                self.session_time_lbl = right
            layout.addWidget(left, row, 0)
            layout.addWidget(right, row, 1)
        return card

    def _control_button(self, role: PlaybackIconRole, accessible_name: str) -> QToolButton:

        button = QToolButton()
        button.setObjectName("syncControlButton")
        set_playback_icon(button, role)
        button.setAccessibleName(accessible_name)
        button.setFixedSize(30, 30)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        return button



    def _handle_play_pause_click(self) -> None:

        if self._scene_playback_state == PlaybackState.PLAYING:
            self.pause_requested.emit()
        else:
            self.play_requested.emit()

    def _handle_slider_released(self) -> None:
        self.seek_frame_requested.emit(self.timeline.value())

    def _handle_speed_changed(self, text: str) -> None:
        try:
            val = float(text.replace("×", "").replace("x", ""))
            self.speed_changed.emit(val)
        except ValueError:
            pass

    def _emit_settings_change(self) -> None:
        sett = replace(
            self._settings,
            external_camera_enabled=(
                self.external_camera_toggle.isChecked()
                if hasattr(self, "external_camera_toggle")
                else self._settings.external_camera_enabled
            ),
            gaze_overlay_enabled=self.gaze_overlay_toggle.isChecked(),
            gaze_trail_enabled=self.gaze_trail_toggle.isChecked(),
            invalid_samples_enabled=self.invalid_samples_toggle.isChecked(),
            event_overlay_enabled=self.event_overlay_toggle.isChecked(),
        )
        self._settings = sett
        if hasattr(self, "video_placeholder"):
            self.video_placeholder.update_settings(sett)
        self.settings_changed.emit(sett)

    def _on_event_run_combo_changed(self, index: int) -> None:
        run_id = self.event_run_selector.currentData()
        self.event_run_selected.emit(run_id)

    def _on_page10_recording_selected(self, recording_id: str) -> None:
        """Forward Page10's data-bound list selection through the old signal."""
        self._selected_subject_id = recording_id
        self.subject_selected.emit(recording_id)
        if hasattr(self, "sample_lbl"):
            self.sample_lbl.setText(recording_id)

    def select_recording(self, recording_id: str) -> None:
        """Select active recording on Page 10 surface."""
        target = str(recording_id or "").strip()
        if not target or target == getattr(self, "_active_recording_id", None):
            return
        self._active_recording_id = target
        if hasattr(self, "page10_surface"):
            self.page10_surface.select_recording(target)

    def selected_recording_ids(self) -> list[str]:
        if hasattr(self, "page10_surface"):
            return self.page10_surface.selected_recording_ids()
        return [self._active_recording_id] if self._active_recording_id else []

    def set_selected_recording_ids(
        self, recording_ids: Sequence[str], *, emit_signal: bool = False
    ) -> None:
        if hasattr(self, "page10_surface"):
            self.page10_surface.set_selected_recording_ids(
                recording_ids, emit_signal=emit_signal
            )

    def set_confirmed_alignment_for_recording(
        self, recording_id: str, alignment: AlignmentResultView | None
    ) -> None:
        if hasattr(self, "page10_surface"):
            self.page10_surface.set_confirmed_alignment_for_recording(
                recording_id, alignment
            )

    @staticmethod
    def _explicit_gaze_availability(recording: Any) -> bool | None:
        """Read source-level gaze availability without using local-run status."""
        gaze_available = getattr(recording, "gaze_available", None)
        if gaze_available is not None:
            return bool(gaze_available)
        gaze_rows_total = getattr(recording, "gaze_rows_total", None)
        if gaze_rows_total is None:
            return None
        try:
            return int(gaze_rows_total) > 0
        except (TypeError, ValueError):
            return None

    def set_recordings(self, choices: Sequence[Any]) -> None:
        # Two bootstrap paths publish this page's recording list: the sync
        # controller sends ``RecordingVideoChoiceView`` capability rows, while
        # the shared analysis workspace sends project ``RecordingDetailView``
        # summaries.  Normalize both into the sync-specific view so the legacy
        # compatibility table and the visible Page10 browser consume one
        # stable shape instead of dereferencing fields absent from details.
        normalized: list[RecordingVideoChoiceView] = []
        current_recording_ids: set[str] = set()
        for item in choices:
            recording_id = str(getattr(item, "recording_id", "") or "").strip()
            if not recording_id:
                continue
            current_recording_ids.add(recording_id)
            explicit_gaze_available = self._explicit_gaze_availability(item)
            if explicit_gaze_available is not None:
                self._gaze_availability_by_recording[recording_id] = (
                    explicit_gaze_available
                )
            if all(
                hasattr(item, field)
                for field in ("project_id", "display_label", "video_available", "event_run_available")
            ):
                choice = RecordingVideoChoiceView(
                    project_id=str(getattr(item, "project_id", "") or ""),
                    recording_id=recording_id,
                    display_label=str(getattr(item, "display_label", "") or recording_id),
                    video_available=bool(getattr(item, "video_available", False)),
                    event_run_available=bool(getattr(item, "event_run_available", False)),
                    unavailable_reason=getattr(item, "unavailable_reason", None),
                    has_external_video=bool(getattr(item, "has_external_video", False)),
                    mapping_available=bool(getattr(item, "mapping_available", False)),
                )
                self._recording_capabilities[recording_id] = choice
            else:
                choice = self._recording_capabilities.get(recording_id)
                if choice is None:
                    choice = RecordingVideoChoiceView(
                        project_id=str(getattr(item, "project_id", "") or ""),
                        recording_id=recording_id,
                        display_label=str(
                            getattr(item, "display_label", None)
                            or getattr(item, "participant_id", None)
                            or getattr(item, "subject_id", None)
                            or recording_id
                        ),
                        video_available=bool(
                            getattr(item, "scene_frames_total", None) not in (None, 0)
                        ),
                        event_run_available=bool(
                            getattr(item, "event_run_available", False)
                        ),
                        has_external_video=bool(
                            getattr(item, "has_external_video", False)
                            or self._external_videos_by_recording.get(recording_id, False)
                        ),
                        mapping_available=bool(
                            getattr(item, "mapping_available", False)
                            or bool(self._mapping_runs_by_recording.get(recording_id))
                        ),
                    )
            normalized.append(choice)
        self._gaze_availability_by_recording = {
            recording_id: available
            for recording_id, available in self._gaze_availability_by_recording.items()
            if recording_id in current_recording_ids
        }
        self._recording_choices = tuple(normalized)
        if hasattr(self, "page10_surface"):
            self.page10_surface.set_recordings(self._recording_choices)
            self.page10_surface.set_gaze_availability_by_recording(
                self._gaze_availability_by_recording
            )
        self.subject_table.setRowCount(len(self._recording_choices))
        self._radio_group = QButtonGroup(self)
        self._radio_group.setExclusive(True)

        for row, item in enumerate(self._recording_choices):
            self.subject_table.setRowHeight(row, 40)
            radio_cell = QWidget()
            radio_layout = QHBoxLayout(radio_cell)
            radio_layout.setContentsMargins(8, 0, 8, 0)
            radio_layout.setSpacing(6)
            rb = QRadioButton()
            rb.setObjectName("syncSubjectRadio")
            rb.setChecked(row == 0)
            self._radio_group.addButton(rb, row)

            display_name = str(getattr(item, "display_label", None) or getattr(item, "subject_id", None) or getattr(item, "recording_id", "") or "")
            id_btn = QPushButton(display_name)
            id_btn.setObjectName("syncSubjectIdLink")
            id_btn.setFlat(True)
            id_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            id_btn.clicked.connect(lambda _, r=rb, sid=item.recording_id: self._select_subject(r, sid))
            rb.toggled.connect(lambda chk, sid=item.recording_id: chk and self._on_subject_toggled(sid))

            radio_layout.addWidget(rb)
            radio_layout.addWidget(id_btn)
            radio_layout.addStretch()
            self.subject_table.setCellWidget(row, 0, radio_cell)

            # Date col
            self.subject_table.setItem(row, 1, QTableWidgetItem("—"))
            # Length col
            self.subject_table.setItem(row, 2, QTableWidgetItem("—"))
            # Video status
            self.subject_table.setCellWidget(row, 3, self._status_badge_widget(item.video_available, "Found", "Missing"))
            # Event status
            self.subject_table.setCellWidget(row, 4, self._status_badge_widget(item.event_run_available, "Found", "Missing"))
            # Mod col
            self.subject_table.setItem(row, 5, QTableWidgetItem("—"))

        total_h = 36 + len(self._recording_choices) * 40 + 4 if self._recording_choices else 80
        self.subject_table.setFixedHeight(total_h)
        if hasattr(self, "subject_footer_lbl"):
            self.subject_footer_lbl.setText(f"Showing {len(choices)} subject{'s' if len(choices) != 1 else ''}")


    def set_source(self, source: SceneVideoDescriptorView) -> None:
        self._active_recording_id = source.recording_id
        self._current_source = source
        if hasattr(self, "page10_surface"):
            self.page10_surface.set_source(source)
        self.recording_value.setText(f"{source.display_label} ({source.recording_id[:8]})")
        if getattr(source, "video_available", True):
            self.scene_video_value.setText("loaded")
            self.scene_video_value.setStyleSheet(f"color: {STATUS_OK}; font-weight: 700;")
            self.play_btn.setEnabled(True)
            self.step_btn.setEnabled(True)
            self.prev_btn.setEnabled(True)
            self.jump_start_btn.setEnabled(True)
            self.jump_end_btn.setEnabled(True)
            self.timeline.setEnabled(True)
        else:
            reason = getattr(source, "unavailable_reason", None) or "sceneview.mp4 missing"
            self.scene_video_value.setText(f"unavailable ({reason})")
            self.scene_video_value.setStyleSheet(f"color: {STATUS_ERROR}; font-weight: 700;")
            self.play_btn.setEnabled(False)
            self.step_btn.setEnabled(False)
            self.prev_btn.setEnabled(False)
            self.jump_start_btn.setEnabled(False)
            self.jump_end_btn.setEnabled(False)
            self.timeline.setEnabled(False)
        
        dur_s = source.duration_us / 1_000_000
        mins, secs = divmod(int(dur_s), 60)
        hrs, mins = divmod(mins, 60)
        self.session_length_value.setText(f"{hrs:02d}:{mins:02d}:{secs:02d}")

        self.timeline.setRange(0, max(0, source.total_frames - 1))
        self.sample_lbl.setText(source.recording_id)
        coord_combo = self.coord_combo.findChild(QComboBox)
        resolution_combo = self.res_combo.findChild(QComboBox)
        if coord_combo is not None:
            coord_combo.setCurrentText("Unified (scene)")
        if resolution_combo is not None:
            aspect = "16:9" if source.width_px * 9 == source.height_px * 16 else "source"
            resolution_combo.setCurrentText(
                f"{source.width_px} × {source.height_px} ({aspect})"
                if source.width_px and source.height_px else "—"
            )
            resolution_combo.setToolTip(source.file_name or "Scene video source")

    def set_sync_pair(self, pair: SyncVideoPairView) -> None:
        if hasattr(self, "page10_surface"):
            self.page10_surface.set_sync_pair(pair)

    def set_external_videos_by_recording(
        self, external_videos: Mapping[str, bool] | None
    ) -> None:
        self._external_videos_by_recording = {
            str(k): bool(v)
            for k, v in (external_videos or {}).items()
            if str(k).strip()
        }
        if hasattr(self, "page10_surface"):
            self.page10_surface.set_external_videos_by_recording(external_videos)

    def set_mapping_runs_by_recording(
        self, mapping_runs: Mapping[str, Sequence[Any]] | None
    ) -> None:
        self._mapping_runs_by_recording = {
            str(k): tuple(v or ())
            for k, v in (mapping_runs or {}).items()
            if str(k).strip()
        }
        if hasattr(self, "page10_surface"):
            self.page10_surface.set_mapping_runs_by_recording(mapping_runs)

    def set_sync_statuses(
        self, statuses: Mapping[str, Mapping[str, bool]] | None
    ) -> None:
        for recording_id, stat in (statuses or {}).items():
            rid = str(recording_id).strip()
            if not rid:
                continue
            if "has_external" in stat or "has_external_video" in stat:
                has_ext = bool(stat.get("has_external", stat.get("has_external_video", False)))
                self._external_videos_by_recording[rid] = has_ext
            if "has_mapping" in stat or "mapping_available" in stat:
                has_map = bool(stat.get("has_mapping", stat.get("mapping_available", False)))
                self._mapping_runs_by_recording[rid] = ("completed",) if has_map else ()
        if hasattr(self, "page10_surface"):
            self.page10_surface.set_sync_statuses(statuses)

    def set_event_runs(self, runs: tuple[EventRunDetailView, ...] | list[EventRunDetailView]) -> None:
        recording_id = self._active_recording_id
        if runs:
            recording_id = (
                getattr(getattr(runs[0], "provenance", None), "recording_id", None)
                or recording_id
            )
        self._update_event_status(recording_id, bool(runs))
        self.event_run_selector.blockSignals(True)
        self.event_run_selector.clear()
        if not runs:
            self.event_run_selector.addItem("No completed event runs", None)
            self.event_overlay_toggle.setEnabled(False)
            self.gaze_value.setText("gaze only")
        else:
            for r in runs:
                algo_name = getattr(r, "algorithm_id", None) or "Unknown algorithm"
                run_id = r.event_run_id
                self.event_run_selector.addItem(f"{algo_name} ({run_id[:8]})", run_id)
            self.event_overlay_toggle.setEnabled(True)
            self.gaze_value.setText("ready")
            self.gaze_value.setStyleSheet(f"color: {STATUS_OK}; font-weight: 700;")
            selected = self._settings.selected_event_run_id
            selected_index = next(
                (i for i in range(self.event_run_selector.count())
                 if self.event_run_selector.itemData(i) == selected),
                0,
            )
            self.event_run_selector.setCurrentIndex(selected_index)
        self.event_run_selector.blockSignals(False)

    def set_event_sources(
        self,
        sources: tuple[EventSourceOptionView, ...] | list[EventSourceOptionView],
        *,
        recording_id: str | None = None,
    ) -> None:
        source_options = tuple(sources or ())
        target_recording_id = str(
            recording_id
            or self._active_recording_id
            or self._selected_subject_id
            or ""
        ).strip()
        current_recording_ids = {
            choice.recording_id for choice in self._recording_choices
        }
        if (
            target_recording_id in current_recording_ids
            and target_recording_id not in self._gaze_availability_by_recording
            and any(bool(getattr(source, "available", False)) for source in source_options)
        ):
            self._gaze_availability_by_recording[target_recording_id] = True
        if hasattr(self, "page10_surface"):
            self.page10_surface.set_event_sources(
                source_options, recording_id=recording_id
            )
            self.page10_surface.set_gaze_availability_by_recording(
                self._gaze_availability_by_recording
            )

    def _update_event_status(self, recording_id: str | None, available: bool) -> None:
        """Reflect the loaded run list in the matching subject row."""
        if not recording_id:
            return
        for row, choice in enumerate(self._recording_choices):
            if choice.recording_id == recording_id:
                self.subject_table.setCellWidget(
                    row,
                    4,
                    self._status_badge_widget(available, "Found", "Missing"),
                )
                return


    def set_presentation(self, presentation: FramePresentationView) -> None:
        self.video_placeholder.present_frame(presentation)
        if hasattr(self, "page10_surface"):
            self.page10_surface.set_presentation(
                presentation,
                getattr(self, "_current_source", None),
            )
        # During playback FFmpeg delivers frames continuously.  Do not let a
        # presentation callback overwrite the value the user is currently
        # dragging; the released slider still performs the authoritative seek.
        if not self.timeline.isSliderDown():
            self.timeline.blockSignals(True)
            self.timeline.setValue(presentation.frame.frame_index)
            self.timeline.blockSignals(False)

        # Update time label
        cur_us = presentation.frame_time_us
        cur_s = cur_us / 1_000_000
        c_mins, c_secs = divmod(int(cur_s), 60)
        c_hrs, c_mins = divmod(c_mins, 60)
        c_ms = int((cur_s - int(cur_s)) * 1000)

        tot_us = self._current_source.duration_us if hasattr(self, "_current_source") and self._current_source else 0
        tot_s = tot_us / 1_000_000
        t_mins, t_secs = divmod(int(tot_s), 60)
        t_hrs, t_mins = divmod(t_mins, 60)
        t_ms = int((tot_s - int(tot_s)) * 1000)

        self.time_lbl.setText(f"{c_hrs:02d}:{c_mins:02d}:{c_secs:02d}.{c_ms:03d} / {t_hrs:02d}:{t_mins:02d}:{t_secs:02d}.{t_ms:03d}")
        
        tot_f = self._current_source.total_frames if hasattr(self, "_current_source") and self._current_source else 0
        self.frame_lbl.setText(f"{presentation.frame.frame_index:,} / {tot_f:,}")
        self.session_time_lbl.setText(f"{c_hrs:02d}:{c_mins:02d}:{c_secs:02d}.{c_ms:03d}")

    def set_external_presentation(self, presentation: FramePresentationView) -> None:
        if hasattr(self, "page10_surface"):
            self.page10_surface.set_external_presentation(presentation)

    def set_external_playback_state(self, state: PlaybackState) -> None:
        if hasattr(self, "page10_surface"):
            self.page10_surface.set_external_playback_state(state)

    def set_gaze_transfer_state(self, state: GazeTransferResultView | None) -> None:
        if hasattr(self, "page10_surface"):
            self.page10_surface.set_gaze_transfer_state(state)

    def set_external_error(self, error: object) -> None:
        if hasattr(self, "page10_surface"):
            self.page10_surface.page10_external_video_canvas.set_external_availability(
                False,
                str(getattr(error, "message", error)),
            )
            self.page10_surface.page10_action_status.setText(
                f"外部视频不可用：{getattr(error, 'message', error)}"
            )

    def set_playback_state(self, state: PlaybackState) -> None:
        self._scene_playback_state = state
        if hasattr(self, "page10_surface"):
            self.page10_surface.set_playback_state(state)
        set_playback_icon(
            self.play_btn,
            "pause" if state == PlaybackState.PLAYING else "play",
            primary=True,
        )
        if state in {
            PlaybackState.READY,
            PlaybackState.PAUSED,
            PlaybackState.PLAYING,
            PlaybackState.ENDED,
        }:
            self.play_btn.setEnabled(True)
            self.step_btn.setEnabled(True)
            self.prev_btn.setEnabled(True)
            self.jump_start_btn.setEnabled(True)
            self.jump_end_btn.setEnabled(True)
            self.timeline.setEnabled(True)
            self.backend_badge.setText("FFmpeg ready")
            self.backend_badge.setProperty("backendState", "connected")
        elif state == PlaybackState.LOADING:
            self.play_btn.setEnabled(False)
            self.step_btn.setEnabled(False)
            self.prev_btn.setEnabled(False)
            self.jump_start_btn.setEnabled(False)
            self.jump_end_btn.setEnabled(False)
            self.timeline.setEnabled(False)
            self.backend_badge.setText("Loading")
            self.backend_badge.setProperty("backendState", "loading")
        else:
            self.play_btn.setEnabled(False)
            self.step_btn.setEnabled(False)
            self.prev_btn.setEnabled(False)
            self.jump_start_btn.setEnabled(False)
            self.jump_end_btn.setEnabled(False)
            self.timeline.setEnabled(False)
            self.backend_badge.setText("Preview backend unavailable")
            self.backend_badge.setProperty("backendState", "unavailable")

        self.backend_badge.style().unpolish(self.backend_badge)
        self.backend_badge.style().polish(self.backend_badge)

    def set_settings(self, settings: SyncPreviewSettingsView) -> None:
        self._settings = settings
        if hasattr(self, "page10_surface"):
            self.page10_surface.set_settings(settings)
            self.page10_surface.set_external_camera_enabled(settings.external_camera_enabled)
        self.external_camera_toggle.blockSignals(True)
        self.gaze_overlay_toggle.blockSignals(True)
        self.gaze_trail_toggle.blockSignals(True)
        self.invalid_samples_toggle.blockSignals(True)
        self.event_overlay_toggle.blockSignals(True)

        self._set_external_camera_enabled(settings.external_camera_enabled, emit_signal=False)
        self.gaze_overlay_toggle.setChecked(settings.gaze_overlay_enabled)
        self.gaze_trail_toggle.setChecked(settings.gaze_trail_enabled)
        self.invalid_samples_toggle.setChecked(settings.invalid_samples_enabled)
        self.event_overlay_toggle.setChecked(settings.event_overlay_enabled)

        self.external_camera_toggle.blockSignals(False)
        self.gaze_overlay_toggle.blockSignals(False)
        self.gaze_trail_toggle.blockSignals(False)
        self.invalid_samples_toggle.blockSignals(False)
        self.event_overlay_toggle.blockSignals(False)

        if hasattr(self, "video_placeholder"):
            self.video_placeholder.update_settings(settings)

    @staticmethod
    def _build_scroll_transition() -> QWidget:
        transition = QWidget()
        transition.setObjectName("syncScrollTransition")
        layout = QVBoxLayout(transition)
        layout.setContentsMargins(0, 8, 0, 8)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        arrow = QLabel("⋮\n˯")
        arrow.setObjectName("syncScrollArrow")
        arrow.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(arrow)
        return transition

    def _build_external_sync_section(self) -> QFrame:
        self.external_sync_card = QFrame()
        self.external_sync_card.setObjectName("syncExternalMappingCard")
        layout = QVBoxLayout(self.external_sync_card)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(16)

        # Header with toggle and action button
        header = QHBoxLayout()
        header.addWidget(self._section_heading("An_E8.png", "External camera sync & mapping"))

        self.external_status_badge = QLabel("External camera is enabled")
        self.external_status_badge.setObjectName("syncExternalStatus")
        header.addWidget(self.external_status_badge)

        self.external_camera_toggle = ToggleSwitch("On")
        self.external_camera_toggle.setObjectName("syncExternalCameraToggle")
        self.external_camera_toggle.setChecked(True)
        self.external_camera_toggle.setAccessibleName("Enable external camera sync & mapping")
        self.external_camera_toggle.toggled.connect(self._set_external_camera_enabled)
        header.addWidget(self.external_camera_toggle)

        header.addStretch()

        self.open_mapping_btn = QPushButton("⎘  Open external camera mapping")
        self.open_mapping_btn.setObjectName("syncOpenMappingButton")
        self.open_mapping_btn.setEnabled(True)
        self.open_mapping_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.open_mapping_btn.clicked.connect(self.external_camera_mapping_requested.emit)
        header.addWidget(self.open_mapping_btn)
        layout.addLayout(header)

        # External Summary & Metrics
        self.external_sync_content = QWidget()
        content_layout = QVBoxLayout(self.external_sync_content)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(14)
        content_layout.addWidget(self._external_summary_row())
        content_layout.addWidget(self._external_metrics_row())

        self.external_banner = QLabel(
            "ℹ  External camera mapping is not configured. When enabled, calibration data will be verified before RUN."
        )
        self.external_banner.setObjectName("syncExternalBanner")
        self.external_banner.setProperty("cameraState", "neutral")
        self.external_banner.setWordWrap(True)
        content_layout.addWidget(self.external_banner)
        layout.addWidget(self.external_sync_content)

        self.external_disabled_note = QLabel(
            "When external camera is disabled, sync settings are collapsed and CAM is marked Not required."
        )
        self.external_disabled_note.setObjectName("syncExternalDisabledNote")
        self.external_disabled_note.setWordWrap(True)
        layout.addWidget(self.external_disabled_note)
        return self.external_sync_card

    def _external_summary_row(self) -> QFrame:
        row = QFrame()
        row.setObjectName("syncExternalSummaryRow")
        layout = QGridLayout(row)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setHorizontalSpacing(16)
        entries = (
            ("Source file", "—", None),
            ("Sync method", "—", None),
            ("Time offset (session time)", "—", None),
            ("QA status", "Not configured", "#6B7280"),
            ("Calibration source", "—", None),
        )
        self._ext_summary_labels = {}
        for col, (label, value, color) in enumerate(entries):
            label_widget = QLabel(label)
            label_widget.setObjectName("syncExternalLabel")
            value_widget = QLabel(value)
            value_widget.setObjectName("syncExternalValue")
            if color:
                value_widget.setStyleSheet(f"color: {color}; font-weight: 700;")
            layout.addWidget(label_widget, 0, col)
            layout.addWidget(value_widget, 1, col)
            self._ext_summary_labels[label] = value_widget
        return row

    def _external_metrics_row(self) -> QFrame:
        row = QFrame()
        row.setObjectName("syncExternalMetricsRow")
        layout = QGridLayout(row)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setHorizontalSpacing(16)
        entries = (
            ("Alignment error (session time)", "—", None),
            ("Matched landmarks", "—", None),
            ("Drift (session time)", "—", None),
            ("Last updated", "—", None),
            ("Source time at current frame (source video time)", "—", None),
        )
        self._ext_metrics_labels = {}
        for col, (label, value, color) in enumerate(entries):
            label_widget = QLabel(label)
            label_widget.setObjectName("syncExternalLabel")
            value_widget = QLabel(value)
            value_widget.setObjectName("syncExternalValue")
            if color:
                value_widget.setStyleSheet(f"color: {color}; font-weight: 700;")
            layout.addWidget(label_widget, 0, col)
            layout.addWidget(value_widget, 1, col)
            self._ext_metrics_labels[label] = value_widget
        return row

    def set_external_sync_state(self, state: ExternalSyncStateView | None) -> None:
        if hasattr(self, "page10_surface"):
            self.page10_surface.set_external_sync_state(state)
        if state is None or state.availability == "unavailable":
            if hasattr(self, "external_banner"):
                self.external_banner.setText("ℹ  External camera mapping is not configured or unavailable.")
                self.external_banner.setProperty("cameraState", "neutral")
                self.external_banner.style().unpolish(self.external_banner)
                self.external_banner.style().polish(self.external_banner)
            return

        if state.status.lower() in {"passed", "configured", "ready"}:
            self.external_banner.setText("✔  External sync is configured and ready.")
            self.external_banner.setProperty("cameraState", "passed")
        else:
            self.external_banner.setText(f"ℹ  External sync status: {state.status}")
            self.external_banner.setProperty("cameraState", "neutral")
        self.external_banner.style().unpolish(self.external_banner)
        self.external_banner.style().polish(self.external_banner)

    def set_mapping_available(self, available: bool, message: str = "") -> None:
        self.page10_surface.set_mapping_available(available, message)

    def set_mapping_started(self, task_id: str) -> None:
        self.page10_surface.set_mapping_started(task_id)

    def set_mapping_progress(self, view: ProgressView) -> None:
        self.page10_surface.set_mapping_progress(view)

    def set_mapping_finished(self, result: object) -> None:
        self.page10_surface.set_mapping_finished(result)

    def set_mapping_error(self, error: object) -> None:
        self.page10_surface.set_mapping_error(error)

    def set_mapping_cancelled(self, task_id: str) -> None:
        self.page10_surface.set_mapping_cancelled(task_id)

    def set_dataset_save_error(self, error: object) -> None:
        """Forward the immutable-source Save error to the visible Page10 card."""
        self.page10_surface.set_dataset_save_error(error)

    def set_dataset_save_progress(self, view: ProgressView) -> None:
        """Forward the immutable-source Save progress to the visible Page10 card."""
        self.page10_surface.set_dataset_save_progress(view)

    def set_dataset_materialized(self, result: dict[str, Any] | None) -> None:
        """Forward successful immutable-source materialization to the visible Page10 card."""
        self.page10_surface.set_dataset_materialized(result)

    def set_alignment_started(self, task_id: str) -> None:
        self.page10_surface.set_alignment_started(task_id)

    def set_alignment_progress(self, view: ProgressView) -> None:
        self.page10_surface.set_alignment_progress(view)

    def set_alignment_finished(self, result: AlignmentResultView) -> None:
        self.page10_surface.set_alignment_finished(result)

    def set_alignment_batch_finished(self, result: AlignmentBatchResultView) -> None:
        self.page10_surface.set_alignment_batch_finished(result)

    def set_alignment_confirmation_finished(self, result: AlignmentResultView) -> None:
        self.page10_surface.set_alignment_confirmation_finished(result)

    def set_alignment_confirmation_error(self, error: object) -> None:
        self.page10_surface.set_alignment_confirmation_error(error)

    def set_alignment_error(self, error: object) -> None:
        self.page10_surface.set_alignment_error(error)

    def set_alignment_cancelled(self, task_id: str) -> None:
        self.page10_surface.set_alignment_cancelled(task_id)

    def set_source_identity_verification_started(self, recording_id: str) -> None:
        self.page10_surface.set_source_identity_verification_started(recording_id)

    def set_source_identity_verification_progress(
        self, recording_id: str, progress: ProgressView
    ) -> None:
        self.page10_surface.set_source_identity_verification_progress(
            recording_id, progress
        )

    def set_source_identity_verification_finished(self, result: object) -> None:
        self.page10_surface.set_source_identity_verification_finished(result)

    def set_source_identity_verification_error(
        self, recording_id: str, error: object
    ) -> None:
        self.page10_surface.set_source_identity_verification_error(recording_id, error)

    def set_source_identity_verification_cancelled(self, recording_id: str) -> None:
        self.page10_surface.set_source_identity_verification_cancelled(recording_id)

    def _build_bottom_footer(self) -> QWidget:
        footer = QWidget()
        footer.setObjectName("syncBottomFooter")
        layout = QHBoxLayout(footer)
        layout.setContentsMargins(0, 10, 0, 0)
        lbl = QLabel("© 2025 HMET. All rights reserved.    v1.4.0")
        lbl.setObjectName("syncBottomFooterText")
        layout.addWidget(lbl)
        layout.addStretch()
        self.next_aoi_btn = QPushButton("Next: AOI Analysis  →")
        self.next_aoi_btn.setObjectName("syncNextAoiButton")
        self.next_aoi_btn.setAccessibleName("Continue to AOI analysis")
        self.next_aoi_btn.setMinimumHeight(40)
        self.next_aoi_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.next_aoi_btn.clicked.connect(self.aoi_navigation_requested.emit)
        layout.addWidget(self.next_aoi_btn)
        return footer

    def _set_external_camera_enabled(self, enabled: bool, *, emit_signal: bool = True) -> None:
        self._settings = replace(self._settings, external_camera_enabled=enabled)
        if hasattr(self, "page10_surface"):
            self.page10_surface.set_external_camera_enabled(enabled)
        if hasattr(self, "external_camera_toggle"):
            self.external_camera_toggle.blockSignals(True)
            self.external_camera_toggle.setChecked(enabled)
            self.external_camera_toggle.setText("On" if enabled else "Off")
            self.external_camera_toggle.blockSignals(False)
        if enabled:
            self.external_status_badge.setText("External camera is enabled")
            self.external_sync_content.show()
            self.external_disabled_note.hide()
            self.open_mapping_btn.setEnabled(True)
        else:
            self.external_status_badge.setText("Not required")
            self.external_sync_content.hide()
            self.external_disabled_note.show()
            self.open_mapping_btn.setEnabled(False)
        self.external_sync_card.style().unpolish(self.external_sync_card)
        self.external_sync_card.style().polish(self.external_sync_card)
        if emit_signal:
            self.settings_changed.emit(self._settings)
            self.external_camera_changed.emit(enabled)

    def set_external_camera_enabled(self, enabled: bool) -> None:
        """Update the external-camera decision from a controller/view model."""
        self._set_external_camera_enabled(enabled)

    def set_backend_connected(self, connected: bool) -> None:
        """Update the connection status of the preview player backend."""
        if hasattr(self, "page10_surface"):
            self.page10_surface.set_backend_connected(connected)
        if connected:
            self.backend_badge.setText("Backend: connected")
            self.backend_badge.setProperty("backendState", "connected")
            self.play_btn.setEnabled(True)
            self.step_btn.setEnabled(True)
            self.prev_btn.setEnabled(True)
            self.timeline.setEnabled(True)
        else:
            self.backend_badge.setText("Preview backend unavailable")
            self.backend_badge.setProperty("backendState", "unavailable")
            self.play_btn.setEnabled(False)
            self.step_btn.setEnabled(False)
            self.prev_btn.setEnabled(False)
            self.timeline.setEnabled(False)
        self.backend_badge.style().unpolish(self.backend_badge)
        self.backend_badge.style().polish(self.backend_badge)
