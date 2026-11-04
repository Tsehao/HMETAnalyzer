"""Conditional external-camera mapping workspace."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from hmet_analyzer.app.widgets.video_playback_icons import set_playback_icon
from hmet_analyzer.application.dto.advanced_analysis import ExternalCameraConfigView


class ExternalCameraPage(QWidget):
    """Configure the optional external-camera branch without fabricating data."""

    save_requested = Signal(object)  # ExternalCameraConfigView
    external_video_requested = Signal()
    back_to_sync_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("externalCameraPage")
        self._external_camera_enabled = False
        self._build_ui()
        self.set_external_camera_enabled(False)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        header = QWidget()
        header.setObjectName("camPageHeader")
        header_layout = QVBoxLayout(header)
        header_layout.setContentsMargins(28, 22, 28, 12)
        header_layout.setSpacing(6)
        title_row = QHBoxLayout()
        self.title_lbl = QLabel("External camera mapping")
        self.title_lbl.setObjectName("camPageTitle")
        self.required_badge = QLabel()
        self.required_badge.setObjectName("camRequiredBadge")
        title_row.addWidget(self.title_lbl)
        title_row.addWidget(self.required_badge)
        title_row.addStretch()
        header_layout.addLayout(title_row)
        header_layout.addWidget(QLabel(
            "Optional high-resolution camera mapping for the current recording.",
            objectName="camPageSubtitle",
        ))
        self.requirement_banner = QFrame()
        self.requirement_banner.setObjectName("camRequirementBanner")
        banner_layout = QHBoxLayout(self.requirement_banner)
        banner_layout.setContentsMargins(14, 11, 14, 11)
        banner_layout.setSpacing(10)
        banner_icon = QLabel("ⓘ", objectName="camBannerIcon")
        banner_icon.setFixedWidth(18)
        self.banner_text = QLabel()
        self.banner_text.setObjectName("camBannerText")
        self.banner_text.setWordWrap(True)
        banner_layout.addWidget(banner_icon)
        banner_layout.addWidget(self.banner_text, 1)
        header_layout.addWidget(self.requirement_banner)
        root.addWidget(header)

        body = QWidget()
        body.setObjectName("camPageBody")
        body_layout = QHBoxLayout(body)
        body_layout.setContentsMargins(28, 0, 28, 24)
        body_layout.setSpacing(16)
        self.main_scroll = QScrollArea()
        self.main_scroll.setObjectName("camMainScroll")
        self.main_scroll.setWidgetResizable(True)
        self.main_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.main_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        content = QWidget()
        content.setObjectName("camMainContent")
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(16)
        content_layout.addWidget(self._build_video_card())
        content_layout.addWidget(self._build_temporal_card())
        content_layout.addWidget(self._build_calibration_card())
        content_layout.addWidget(self._build_qa_card())
        content_layout.addWidget(self._build_footer_actions())
        content_layout.addStretch()
        self.main_scroll.setWidget(content)
        body_layout.addWidget(self.main_scroll, 1)
        self.summary = self._build_summary()
        body_layout.addWidget(self.summary)
        root.addWidget(body, 1)

    def _build_video_card(self) -> QFrame:
        card = self._card("camExternalVideoCard")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)
        layout.addWidget(self._step_heading("1. External video", "Select the external camera video used in this recording."))
        self.file_row = QFrame()
        self.file_row.setObjectName("camFileRow")
        file_layout = QHBoxLayout(self.file_row)
        file_layout.setContentsMargins(10, 7, 10, 7)
        file_layout.setSpacing(10)
        file_layout.addWidget(QLabel("▧", objectName="camFileIcon"))
        self.file_name = QLabel("No external video selected", objectName="camFileName")
        file_layout.addWidget(self.file_name, 1)
        self.file_duration = QLabel("Unavailable", objectName="camFileMeta")
        self.file_resolution = QLabel("Unavailable", objectName="camFileMeta")
        self.file_fps = QLabel("Unavailable", objectName="camFileMeta")
        file_layout.addWidget(self.file_duration)
        file_layout.addWidget(self.file_resolution)
        file_layout.addWidget(self.file_fps)
        remove = QToolButton()
        remove.setText("×")
        remove.setObjectName("camRemoveFile")
        remove.setEnabled(False)
        file_layout.addWidget(remove)
        layout.addWidget(self.file_row)
        self.replace_file_btn = QPushButton("Replace file")
        self.replace_file_btn.setObjectName("camSecondaryButton")
        self.replace_file_btn.clicked.connect(self.external_video_requested.emit)
        layout.addWidget(self.replace_file_btn, alignment=Qt.AlignmentFlag.AlignLeft)
        self.external_video_placeholder = QLabel("External camera preview unavailable")
        self.external_video_placeholder.setObjectName("camVideoPlaceholder")
        self.external_video_placeholder.setMinimumHeight(300)
        self.external_video_placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.external_video_placeholder)
        controls = QHBoxLayout()
        self.video_timeline = QToolButton()
        self.video_timeline.setObjectName("camTimeline")
        self.video_timeline.setText("○────────────────────────────────────")
        self.video_timeline.setEnabled(False)
        controls.addWidget(self.video_timeline, 1)
        transport_controls = (
            ("first_frame", "Jump to first external frame"),
            ("previous_frame", "Previous external frame"),
            ("play", "Play external video"),
            ("next_frame", "Next external frame"),
            ("last_frame", "Jump to last external frame"),
        )
        self.video_transport_buttons: list[QToolButton] = []
        for role, name in transport_controls:
            btn = QToolButton()
            btn.setObjectName("camPlaybackControl")
            set_playback_icon(
                btn,
                role,
                primary=role == "play",
            )
            btn.setAccessibleName(name)
            btn.setEnabled(False)
            controls.addWidget(btn)
            self.video_transport_buttons.append(btn)
        self.video_capture_button = QToolButton()
        self.video_capture_button.setObjectName("camPlaybackControl")
        set_playback_icon(self.video_capture_button, "capture_frame")
        self.video_capture_button.setAccessibleName("Capture external frame")
        self.video_capture_button.setEnabled(False)
        controls.addWidget(self.video_capture_button)
        layout.addLayout(controls)
        metadata = QToolButton()
        metadata.setObjectName("camMetadataAccordion")
        metadata.setText("⌄  Video metadata")
        metadata.setEnabled(False)
        metadata.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        layout.addWidget(metadata)
        return card

    def _build_temporal_card(self) -> QFrame:
        card = self._card("camTemporalSyncCard")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)
        layout.addWidget(self._step_heading("2. Temporal synchronization", "Align external camera time to the head-mounted system (session time)."))
        grid = QGridLayout()
        grid.setHorizontalSpacing(18)
        grid.setVerticalSpacing(10)
        self.sync_method_combo = QComboBox()
        self.sync_method_combo.addItem("Sync backend unavailable")
        self.sync_method_combo.setEnabled(False)
        self.offset_input = QLineEdit("Unavailable")
        self.offset_input.setReadOnly(True)
        self.confidence_value = QLineEdit("Unavailable")
        self.confidence_value.setReadOnly(True)
        self.interval_input = QLineEdit("Unavailable")
        self.interval_input.setReadOnly(True)
        entries = (
            ("Sync method", self.sync_method_combo, None),
            ("Detected time offset (external → session)", self.offset_input, "Refine"),
            ("Confidence", self.confidence_value, None),
            ("Matched interval", self.interval_input, "Change interval"),
        )
        for idx, (label, widget, action) in enumerate(entries):
            row, col = divmod(idx, 2)
            field = QWidget()
            field_layout = QVBoxLayout(field)
            field_layout.setContentsMargins(0, 0, 0, 0)
            field_layout.setSpacing(4)
            field_layout.addWidget(QLabel(label, objectName="camFieldLabel"))
            input_row = QHBoxLayout()
            input_row.setSpacing(8)
            input_row.addWidget(widget, 1)
            if action:
                button = QPushButton(action)
                button.setObjectName("camCompactButton")
                button.setEnabled(False)
                input_row.addWidget(button)
            field_layout.addLayout(input_row)
            grid.addWidget(field, row, col)
        layout.addLayout(grid)
        paired_label = QLabel("Paired-frame preview", objectName="camSubsectionTitle")
        layout.addWidget(paired_label)
        pair = QHBoxLayout()
        pair.setSpacing(10)
        pair.addWidget(self._paired_preview("Head-mounted scene", "Session time: Unavailable"), 1)
        arrow = QLabel("↔", objectName="camPairArrow")
        arrow.setAlignment(Qt.AlignmentFlag.AlignCenter)
        pair.addWidget(arrow)
        pair.addWidget(self._paired_preview("External camera", "Source-video time: Unavailable"), 1)
        layout.addLayout(pair)
        return card

    def _build_calibration_card(self) -> QFrame:
        card = self._card("camCalibrationCard")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)
        layout.addWidget(self._step_heading("3. Mapping & calibration", "Establish a spatial mapping between cameras."))
        top = QHBoxLayout()
        self.mapping_method = QComboBox()
        self.mapping_method.addItem("Mapping backend unavailable")
        self.mapping_method.setEnabled(False)
        self.calibration_combo = QComboBox()
        self.calibration_combo.addItem("No calibration session")
        self.calibration_combo.setEnabled(False)
        top.addWidget(self._labelled_field("Mapping method", self.mapping_method), 1)
        top.addWidget(self._labelled_field("Calibration session", self.calibration_combo), 1)
        manage = QPushButton("Manage")
        manage.setObjectName("camCompactButton")
        manage.setEnabled(False)
        top.addWidget(manage, alignment=Qt.AlignmentFlag.AlignBottom)
        layout.addLayout(top)
        workspace = QHBoxLayout()
        workspace.setSpacing(12)
        workspace.addWidget(self._calibration_tile("Correspondence points", "Unavailable", "Edit points"), 1)
        workspace.addWidget(self._calibration_tile("Mapping matrix", "Unavailable", "View details"), 1)
        layout.addLayout(workspace)
        advanced = QToolButton()
        advanced.setObjectName("camAdvancedOptions")
        advanced.setText("⌄  Advanced options")
        advanced.setEnabled(False)
        advanced.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        layout.addWidget(advanced)
        return card

    def _build_qa_card(self) -> QFrame:
        card = self._card("camQualityCard")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)
        layout.addWidget(self._step_heading("4. Quality assurance", "Evaluate mapping quality before saving."))
        metrics = QHBoxLayout()
        metrics.setSpacing(12)
        for title, description in (
            ("Reprojection error (px)", "Unavailable\nThreshold: ≤ 2.00"),
            ("Coverage", "Unavailable\nThreshold: ≥ 80%"),
            ("Overall status", "Not validated\nQuality checks have not run."),
        ):
            tile = QFrame()
            tile.setObjectName("camQATile")
            tile_layout = QVBoxLayout(tile)
            tile_layout.setContentsMargins(12, 10, 12, 10)
            tile_layout.setSpacing(5)
            tile_layout.addWidget(QLabel(title, objectName="camQATitle"))
            tile_layout.addWidget(QLabel(description, objectName="camQAValue"))
            metrics.addWidget(tile, 1)
        layout.addLayout(metrics)
        return card

    def _build_footer_actions(self) -> QWidget:
        bar = QWidget()
        bar.setObjectName("camFooterActions")
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(0, 4, 0, 4)
        self.back_btn = QPushButton("Back to video preview (SYN)")
        self.back_btn.setObjectName("camSecondaryButton")
        self.back_btn.clicked.connect(self.back_to_sync_requested.emit)
        self.save_btn = QPushButton("Save mapping draft")
        self.save_btn.setObjectName("camSecondaryButton")
        self.save_btn.clicked.connect(self._on_save)
        self.validate_btn = QPushButton("Validate mapping")
        self.validate_btn.setObjectName("camPrimaryButton")
        self.validate_btn.setEnabled(False)
        self.apply_btn = QPushButton("Apply & continue")
        self.apply_btn.setObjectName("camApplyButton")
        self.apply_btn.setEnabled(False)
        layout.addWidget(self.back_btn)
        layout.addStretch()
        layout.addWidget(self.save_btn)
        layout.addWidget(self.validate_btn)
        layout.addWidget(self.apply_btn)
        return bar

    def _build_summary(self) -> QFrame:
        summary = QFrame()
        summary.setObjectName("camMappingSummary")
        summary.setMinimumWidth(300)
        summary.setMaximumWidth(340)
        layout = QVBoxLayout(summary)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)
        layout.addWidget(QLabel("Mapping summary", objectName="camSummaryTitle"))
        self.summary_values: dict[str, QLabel] = {}
        for label in ("Status", "External camera", "Last updated", "Updated by"):
            row = QHBoxLayout()
            left = QLabel(label, objectName="camSummaryLabel")
            value = QLabel("—", objectName="camSummaryValue")
            value.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            row.addWidget(left)
            row.addWidget(value, 1)
            layout.addLayout(row)
            self.summary_values[label] = value
        divider = QFrame()
        divider.setObjectName("camSummaryDivider")
        divider.setFixedHeight(1)
        layout.addWidget(divider)
        layout.addWidget(QLabel("Steps overview", objectName="camSummarySectionTitle"))
        self.step_labels: list[QLabel] = []
        for index, text in enumerate(("External video", "Temporal sync", "Mapping & calibration", "Quality assurance"), start=1):
            row = QWidget()
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(0, 0, 0, 0)
            circle = QLabel(str(index))
            circle.setObjectName("camStepPending")
            circle.setAlignment(Qt.AlignmentFlag.AlignCenter)
            circle.setFixedSize(24, 24)
            label = QLabel(text, objectName="camStepText")
            state = QLabel("○", objectName="camStepState")
            row_layout.addWidget(circle)
            row_layout.addWidget(label, 1)
            row_layout.addWidget(state)
            layout.addWidget(row)
            self.step_labels.append(circle)
        guidance = QFrame()
        guidance.setObjectName("camGuidance")
        guidance_layout = QVBoxLayout(guidance)
        guidance_layout.setContentsMargins(12, 10, 12, 10)
        guidance_layout.setSpacing(4)
        guidance_layout.addWidget(QLabel("ⓘ  Guidance", objectName="camGuidanceTitle"))
        for text in (
            "• Use a calibration target visible to both cameras.",
            "• Ensure the target covers the shared field of view.",
            "• Validate mapping before using camera results in RUN.",
        ):
            label = QLabel(text, objectName="camGuidanceText")
            label.setWordWrap(True)
            guidance_layout.addWidget(label)
        layout.addWidget(guidance)
        layout.addWidget(QLabel("Provenance", objectName="camSummarySectionTitle"))
        provenance = QLabel("Mapping provenance will be recorded after validation.")
        provenance.setObjectName("camProvenanceText")
        provenance.setWordWrap(True)
        layout.addWidget(provenance)
        provenance_btn = QPushButton("View provenance preview")
        provenance_btn.setObjectName("camSecondaryButton")
        provenance_btn.setEnabled(False)
        layout.addWidget(provenance_btn)
        layout.addStretch()
        return summary

    @staticmethod
    def _card(object_name: str) -> QFrame:
        card = QFrame()
        card.setObjectName(object_name)
        return card

    @staticmethod
    def _step_heading(title: str, description: str) -> QWidget:
        wrapper = QWidget()
        layout = QVBoxLayout(wrapper)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(3)
        layout.addWidget(QLabel(title, objectName="camCardTitle"))
        layout.addWidget(QLabel(description, objectName="camCardDescription"))
        return wrapper

    @staticmethod
    def _labelled_field(label: str, widget: QWidget) -> QWidget:
        wrapper = QWidget()
        layout = QVBoxLayout(wrapper)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        layout.addWidget(QLabel(label, objectName="camFieldLabel"))
        layout.addWidget(widget)
        return wrapper

    @staticmethod
    def _paired_preview(title: str, time_basis: str) -> QWidget:
        wrapper = QWidget()
        layout = QVBoxLayout(wrapper)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        layout.addWidget(QLabel(title, objectName="camPairTitle"))
        preview = QLabel("Preview unavailable")
        preview.setObjectName("camPairPlaceholder")
        preview.setMinimumHeight(145)
        preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(preview)
        layout.addWidget(QLabel(time_basis, objectName="camPairTime"))
        return wrapper

    @staticmethod
    def _calibration_tile(title: str, value: str, action: str) -> QFrame:
        tile = QFrame()
        tile.setObjectName("camCalibrationTile")
        layout = QVBoxLayout(tile)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(5)
        layout.addWidget(QLabel(title, objectName="camQATitle"))
        layout.addWidget(QLabel(value, objectName="camCalibrationValue"))
        canvas = QLabel("Calibration workspace unavailable")
        canvas.setObjectName("camCalibrationCanvas")
        canvas.setAlignment(Qt.AlignmentFlag.AlignCenter)
        canvas.setMinimumHeight(105)
        layout.addWidget(canvas)
        button = QPushButton(action)
        button.setObjectName("camCompactButton")
        button.setEnabled(False)
        layout.addWidget(button, alignment=Qt.AlignmentFlag.AlignLeft)
        return tile

    def set_external_camera_enabled(self, enabled: bool) -> None:
        """Reflect the user decision made in SYN without inventing a mapping."""
        self._external_camera_enabled = enabled
        if enabled:
            self.required_badge.setText("Required")
            self.banner_text.setText(
                "External camera is enabled for this recording. Complete mapping and pass quality checks before running analysis."
            )
            self.summary_values["Status"].setText("Required")
            self.summary_values["External camera"].setText("On")
            self.save_btn.setEnabled(True)
            self.replace_file_btn.setEnabled(True)
        else:
            self.required_badge.setText("Not used")
            self.banner_text.setText(
                "External camera is not enabled for this recording. This optional mapping draft will not be used by RUN."
            )
            self.summary_values["Status"].setText("Not required")
            self.summary_values["External camera"].setText("Off")
            self.save_btn.setEnabled(False)
            self.replace_file_btn.setEnabled(False)
        self.summary_values["Last updated"].setText("—")
        self.summary_values["Updated by"].setText("—")
        self.style().unpolish(self)
        self.style().polish(self)

    def _on_save(self) -> None:
        self.save_requested.emit(ExternalCameraConfigView(camera_name="External camera pending selection"))
