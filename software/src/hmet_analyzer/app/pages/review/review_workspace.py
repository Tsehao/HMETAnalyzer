"""Risk-driven human review workbench.

This page is intentionally an interface shell.  It visualises only recordings
and review artefacts supplied to it by an application-layer adapter; it never
parses raw files or invents review findings for a recording.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QButtonGroup,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from hmet_analyzer.app.widgets.aoi_frame_canvas import AoiFrameCanvas
from hmet_analyzer.app.widgets.aoi_mapping_timeline import AoiMappingTimeline
from hmet_analyzer.app.widgets.video_playback_icons import set_playback_icon
from hmet_analyzer.application.dto.aoi import AoiFramePresentationView
from hmet_analyzer.application.dto.review import (
    ConfidenceIntervalView,
    CorrectionRequestView,
    EditedSeedMaskView,
    MappingMaskView,
    OverlayConfigView,
    RecomputeProgressView,
    RecomputeResultView,
    ReviewContextView,
    ReviewIssueView,
)


@dataclass(frozen=True)
class ReviewSubject:
    """A compact, application-provided review queue entry."""

    subject_id: str
    label: str
    status: str = "pending"  # passed, warning, blocked, pending
    reviewed_issues: int = 0
    total_issues: int = 0


class ReviewWorkspace(QWidget):
    """One review surface with independent queue, summary, video and AOI areas."""

    subject_changed = Signal(str)
    cursor_changed = Signal(int)
    save_revision_requested = Signal()
    confirm_requested = Signal()
    follow_up_requested = Signal()
    edit_requested = Signal()
    mapping_run_selected = Signal(str)
    version_selected = Signal(str)
    overlay_changed = Signal(object)
    issue_selected = Signal(object)
    run_revisions_requested = Signal()
    comparison_version_selected = Signal(str)
    create_revision_requested = Signal(object)
    mask_preview_requested = Signal(object)
    mask_accept_requested = Signal(object)
    approve_version_requested = Signal(str)
    delete_correction_requested = Signal(str)
    manual_issue_requested = Signal(object)

    _STATUS = {
        "passed": ("✓", "reviewSubjectPassed"),
        "warning": ("!", "reviewSubjectWarning"),
        "blocked": ("×", "reviewSubjectBlocked"),
        "pending": ("—", "reviewSubjectPending"),
    }

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("reviewWorkspace")
        self._subjects: list[ReviewSubject] = []
        self._selected_subject_id: str | None = None
        self._playback_cursor = 0
        self._aoi_selected = False
        self._quality_summaries: dict[str, QLabel] = {}
        self._review_context: tuple[str, str, str | None] | None = None
        self._review_context_view: ReviewContextView | None = None
        self._mapping_batch_project_id: str | None = None
        self._mapping_batch_id: str | None = None
        self._mapping_batch_runs: dict[str, str] = {}
        self._mapping_runs: list[str] = []
        self._preferred_mapping_run_id: str | None = None
        self._issues: list[ReviewIssueView] = []
        self._correction_requests: list[CorrectionRequestView] = []
        self._current_issue_index = -1
        self._overlay_config = OverlayConfigView()
        self._gaze_count = 0
        self._gaze_samples: list[object] = []
        self._event_count = 0
        self._events: list[object] = []
        self._mapping_masks: tuple[MappingMaskView, ...] = ()
        self._current_frame_time_us = 0
        self._comparison_version_id: str | None = None
        self._accepted_seed_reference: str | None = None
        self._mask_points: list[tuple[float, float]] = []
        self._mask_labels: list[int] = []
        self._seed_preview: EditedSeedMaskView | None = None
        self._build_ui()
        self._render_subjects()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self.columns = QWidget(objectName="reviewColumns")
        columns = QHBoxLayout(self.columns)
        columns.setContentsMargins(12, 12, 12, 8)
        columns.setSpacing(12)
        self.subjects_panel = self._subjects_column()
        self.quality_panel = self._quality_column()
        self.video_panel = self._video_column()
        self.aoi_panel = self._aoi_column()
        self.subjects_panel.setMinimumWidth(170)
        self.quality_panel.setMinimumWidth(180)
        self.aoi_panel.setMinimumWidth(240)
        # The stretch values preserve the reference proportions while allowing
        # all columns to remain independently scrollable.
        columns.addWidget(self.subjects_panel, 75)
        columns.addWidget(self.quality_panel, 115)
        columns.addWidget(self.video_panel, 630)
        columns.addWidget(self.aoi_panel, 180)
        root.addWidget(self.columns, 1)
        root.addWidget(self._bottom_bar())

    @staticmethod
    def _scroll(content: QWidget, name: str) -> QScrollArea:
        scroll = QScrollArea(objectName=name)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(content)
        return scroll

    @staticmethod
    def _title(text: str) -> QLabel:
        return QLabel(text, objectName="reviewColumnTitle")

    @staticmethod
    def _button(text: str, name: str, *, enabled: bool = True) -> QPushButton:
        button = QPushButton(text, objectName=name)
        button.setEnabled(enabled)
        return button

    def _subjects_column(self) -> QFrame:
        frame = QFrame(objectName="reviewSubjectsPanel")
        layout = QVBoxLayout(frame)
        # Each review column is a card, not an edge-to-edge canvas.  Keep the
        # heading and its first control clear of the rounded card border.
        layout.setContentsMargins(12, 12, 12, 10)
        layout.setSpacing(8)
        layout.addWidget(self._title("1. Subjects"))
        search = QHBoxLayout()
        self.subject_search = QLineEdit(placeholderText="Search")
        self.subject_search.setObjectName("reviewSearch")
        self.subject_search.setAccessibleName("Search subjects")
        self.subject_search.textChanged.connect(self._render_subjects)
        filter_btn = QToolButton(text="⌄", objectName="reviewFilterButton")
        filter_btn.setAccessibleName("Filter subjects")
        filter_btn.setToolTip("Filtering is unavailable until review data is loaded.")
        filter_btn.setEnabled(False)
        search.addWidget(self.subject_search, 1)
        search.addWidget(filter_btn)
        layout.addLayout(search)
        self.subject_filter = QLabel("All 0     Needs review 0", objectName="reviewFilterSummary")
        layout.addWidget(self.subject_filter)
        layout.addWidget(QLabel("Sort: Risk first", objectName="reviewSortLabel"))
        selection = QFrame(objectName="reviewSelectionCard")
        selection_layout = QVBoxLayout(selection)
        selection_layout.setContentsMargins(8, 8, 8, 8)
        selection_layout.setSpacing(5)
        selection_layout.addWidget(QLabel("Mapping selection", objectName="reviewSelectionTitle"))
        self.mapping_run_combo = QComboBox(objectName="reviewMappingRunCombo")
        self.mapping_run_combo.setAccessibleName("Select mapping run")
        self.mapping_run_combo.setEnabled(False)
        self.mapping_run_combo.currentTextChanged.connect(self._mapping_run_changed)
        selection_layout.addWidget(self.mapping_run_combo)
        self.mapping_branch_combo = QComboBox(objectName="reviewMappingBranchCombo")
        self.mapping_branch_combo.setAccessibleName("Select mapping branch")
        self.mapping_branch_combo.setEnabled(False)
        self.mapping_branch_combo.currentTextChanged.connect(self._mapping_branch_changed)
        selection_layout.addWidget(self.mapping_branch_combo)
        self.mapping_version_combo = QComboBox(objectName="reviewMappingVersionCombo")
        self.mapping_version_combo.setAccessibleName("Select mapping version")
        self.mapping_version_combo.setEnabled(False)
        self.mapping_version_combo.currentTextChanged.connect(self._mapping_version_changed)
        selection_layout.addWidget(self.mapping_version_combo)
        layout.addWidget(selection)
        self.subject_content = QWidget(objectName="reviewSubjectsContent")
        self.subject_list_layout = QVBoxLayout(self.subject_content)
        self.subject_list_layout.setContentsMargins(0, 0, 0, 0)
        self.subject_list_layout.setSpacing(6)
        self.subject_list_layout.addStretch()
        layout.addWidget(self._scroll(self.subject_content, "reviewSubjectsScroll"), 1)
        self.subject_pagination = QLabel("No recordings loaded", objectName="reviewEmptyFooter")
        layout.addWidget(self.subject_pagination)
        return frame

    def _quality_column(self) -> QFrame:
        frame = QFrame(objectName="reviewQualityPanel")
        content = QWidget(objectName="reviewQualityContent")
        layout = QVBoxLayout(content)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)
        layout.addWidget(self._title("2. Quality summary"))
        self.quality_subject = QLabel("No subject selected", objectName="reviewColumnSubtitle")
        layout.addWidget(self.quality_subject)
        self.quality_empty = QLabel(
            "Load a completed review run.\nFindings will appear here.",
            objectName="reviewEmptyState",
        )
        self.quality_empty.setWordWrap(True)
        layout.addWidget(self.quality_empty)
        for title in ("Data integrity", "Event detection", "AOI matching", "Mapping quality", "Manual review"):
            card = QFrame(objectName="reviewQualityCard")
            card_layout = QVBoxLayout(card)
            card_layout.setContentsMargins(10, 9, 10, 9)
            card_layout.setSpacing(5)
            card_layout.addWidget(QLabel(title, objectName="reviewQualityCardTitle"))
            summary = QLabel("No review result loaded", objectName="reviewUnavailableMetric")
            summary.setWordWrap(True)
            card_layout.addWidget(summary)
            self._quality_summaries[title] = summary
            layout.addWidget(card)
        layout.addStretch()
        scroll = self._scroll(content, "reviewQualityScroll")
        outer = QVBoxLayout(frame)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(scroll)
        return frame

    def _video_column(self) -> QFrame:
        frame = QFrame(objectName="reviewVideoPanel")
        content = QWidget(objectName="reviewVideoContent")
        layout = QVBoxLayout(content)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)
        layout.addWidget(self._title("3. Video review & timeline"))
        self.video_placeholder = QFrame(objectName="reviewVideoViewport")
        viewport = QVBoxLayout(self.video_placeholder)
        viewport.setContentsMargins(12, 12, 12, 12)
        top = QHBoxLayout()
        self.video_meta = QLabel("Session time —    Sample ID —    Frame —    fps basis —", objectName="reviewVideoMeta")
        top.addWidget(self.video_meta)
        top.addStretch()
        self.gaze_toggle = QToolButton(text="● Gaze", objectName="reviewOverlayToggle")
        self.aoi_toggle = QToolButton(text="● AOI", objectName="reviewOverlayToggle")
        self.events_toggle = QToolButton(text="● Events", objectName="reviewOverlayToggle")
        self.labels_toggle = QToolButton(text="● Labels", objectName="reviewOverlayToggle")
        self._overlay_toggles = (
            self.gaze_toggle,
            self.aoi_toggle,
            self.events_toggle,
            self.labels_toggle,
        )
        for toggle in self._overlay_toggles:
            toggle.setCheckable(True)
            toggle.setEnabled(False)
            toggle.setToolTip("Enable or hide this overlay after a completed review run is loaded.")
            top.addWidget(toggle)
            toggle.toggled.connect(self._emit_overlay_config)
        self.comparison_version_combo = QComboBox(objectName="reviewComparisonVersionCombo")
        self.comparison_version_combo.setAccessibleName("Select Before or After mapping version")
        self.comparison_version_combo.setEnabled(False)
        self.comparison_version_combo.currentIndexChanged.connect(self._comparison_version_changed)
        top.addWidget(self.comparison_version_combo)
        viewport.addLayout(top)
        self.review_canvas = AoiFrameCanvas()
        self.review_canvas.setObjectName("reviewVideoCanvas")
        self.review_canvas.setVisible(False)
        self.review_canvas.point_clicked.connect(self._add_mask_point)
        viewport.addWidget(self.review_canvas, 1)
        unavailable = QLabel("Video review unavailable\nSelect a completed recording to load video, gaze, events and AOI overlays.", objectName="reviewVideoUnavailable")
        unavailable.setAlignment(Qt.AlignmentFlag.AlignCenter)
        viewport.addWidget(unavailable, 1)
        self.video_unavailable = unavailable
        controls = QHBoxLayout()
        self.video_transport_buttons: dict[str, QToolButton] = {}
        for role, accessible in (
            ("first_frame", "Jump to first frame"),
            ("previous_frame", "Previous frame"),
            ("play", "Play or pause"),
            ("next_frame", "Next frame"),
            ("last_frame", "Jump to last frame"),
        ):
            btn = QToolButton(objectName="reviewPlaybackButton")
            set_playback_icon(btn, role, primary=role == "play")
            btn.setAccessibleName(accessible)
            btn.setEnabled(False)
            controls.addWidget(btn)
            self.video_transport_buttons[role] = btn
        self.video_capture_button = QToolButton(objectName="reviewPlaybackButton")
        set_playback_icon(self.video_capture_button, "capture_frame")
        self.video_capture_button.setAccessibleName("Capture frame")
        self.video_capture_button.setEnabled(False)
        controls.addWidget(self.video_capture_button)
        controls.addStretch()
        controls.addWidget(QLabel("1.0×", objectName="reviewSpeed"))
        viewport.addLayout(controls)
        self.video_placeholder.setMinimumHeight(330)
        layout.addWidget(self.video_placeholder)
        nav = QHBoxLayout()
        prev = self._button("‹  Prev issue", "reviewIssueButton")
        next_issue = self._button("Next issue  ›", "reviewIssueButton")
        prev.clicked.connect(lambda: self._move_cursor(-1))
        next_issue.clicked.connect(lambda: self._move_cursor(1))
        nav.addWidget(prev)
        nav.addWidget(next_issue)
        nav.addStretch()
        self.cursor_label = QLabel("No issue selected", objectName="reviewCursorLabel")
        nav.addWidget(self.cursor_label)
        self.frame_input = QLineEdit(placeholderText="Frame")
        self.frame_input.setObjectName("reviewJumpInput")
        self.frame_input.setMaximumWidth(70)
        nav.addWidget(self.frame_input)
        go_frame = self._button("Go", "reviewGoButton")
        go_frame.clicked.connect(self._seek_input)
        nav.addWidget(go_frame)
        layout.addLayout(nav)
        layout.addWidget(self._timeline_card())
        scroll = self._scroll(content, "reviewVideoScroll")
        outer = QVBoxLayout(frame)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(scroll)
        return frame

    def _timeline_card(self) -> QFrame:
        card = QFrame(objectName="reviewTimelineCard")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(8)
        header = QHBoxLayout()
        header.addWidget(QLabel("Issue overview", objectName="reviewTimelineTitle"))
        header.addStretch()
        for text in ("−", "+", "Fit"):
            b = QToolButton(text=text, objectName="reviewTimelineTool")
            b.setEnabled(False)
            header.addWidget(b)
        layout.addLayout(header)
        self.timeline_empty = QLabel(
            "Issue and confidence tracks are unavailable until review findings are loaded.",
            objectName="reviewTimelineEmpty",
        )
        self.timeline_empty.setWordWrap(True)
        layout.addWidget(self.timeline_empty)
        self.timeline = AoiMappingTimeline(total_frames=1)
        self.timeline.setObjectName("reviewMappingTimeline")
        self.timeline.seek_requested.connect(self._seek_timeline)
        self.timeline.confidence_interval_selected.connect(self._select_confidence_interval)
        self.timeline.issue_selected.connect(self._select_issue)
        layout.addWidget(self.timeline)
        footer = QHBoxLayout()
        footer.addWidget(QLabel("● High   ● Medium   ● Low   ● Missing", objectName="reviewLegend"))
        footer.addStretch()
        auto_pause = QToolButton(text="Auto-pause at issues", objectName="reviewAutoPause")
        auto_pause.setCheckable(True)
        auto_pause.setChecked(True)
        footer.addWidget(auto_pause)
        layout.addLayout(footer)
        return card

    def _aoi_column(self) -> QFrame:
        frame = QFrame(objectName="reviewAoiPanel")
        content = QWidget(objectName="reviewAoiContent")
        layout = QVBoxLayout(content)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)
        head = QHBoxLayout()
        head.addWidget(self._title("4. AOI library"))
        head.addStretch()
        collapse = QToolButton(text="≪", objectName="reviewIconButton")
        collapse.setEnabled(False)
        head.addWidget(collapse)
        layout.addLayout(head)
        tabs = QButtonGroup(self)
        library = QToolButton(text="Library", objectName="reviewAoiTab")
        tools = QToolButton(text="Revisions (0)", objectName="reviewAoiTab")
        self.library_tab = library
        self.revisions_tab = tools
        for button in (library, tools):
            button.setCheckable(True)
            tabs.addButton(button)
        library.setChecked(True)
        library.toggled.connect(lambda checked: self._toggle_aoi_tab("library", checked))
        tools.toggled.connect(lambda checked: self._toggle_aoi_tab("revisions", checked))
        tab_layout = QHBoxLayout()
        tab_layout.addWidget(library)
        tab_layout.addWidget(tools)
        tab_layout.addStretch()
        layout.addLayout(tab_layout)
        search = QHBoxLayout()
        aoi_search = QLineEdit(placeholderText="Search AOI…")
        aoi_search.setObjectName("reviewSearch")
        aoi_search.setEnabled(False)
        search.addWidget(aoi_search, 1)
        filter_btn = QToolButton(text="⌄", objectName="reviewFilterButton")
        filter_btn.setEnabled(False)
        search.addWidget(filter_btn)
        layout.addLayout(search)
        self.aoi_empty = QLabel("No AOI library loaded", objectName="reviewEmptyState")
        self.aoi_empty.setWordWrap(True)
        layout.addWidget(self.aoi_empty)
        self.aoi_rows = QWidget(objectName="reviewAoiRows")
        self.aoi_rows_layout = QVBoxLayout(self.aoi_rows)
        self.aoi_rows_layout.setContentsMargins(0, 0, 0, 0)
        self.aoi_rows_layout.setSpacing(4)
        layout.addWidget(self.aoi_rows)
        detail = QFrame(objectName="reviewAoiDetails")
        detail_layout = QVBoxLayout(detail)
        detail_layout.setContentsMargins(10, 10, 10, 10)
        detail_layout.setSpacing(5)
        detail_layout.addWidget(QLabel("AOI details", objectName="reviewAoiDetailsTitle"))
        self.aoi_detail = QLabel("Select an AOI after a result is loaded.", objectName="reviewUnavailableMetric")
        self.aoi_detail.setWordWrap(True)
        detail_layout.addWidget(self.aoi_detail)
        row = QHBoxLayout()
        history = self._button("History", "reviewDetailButton", enabled=False)
        self.edit_btn = self._button("✎  Edit", "reviewDetailButton", enabled=False)
        self.edit_btn.clicked.connect(self._begin_mask_edit)
        row.addWidget(history)
        row.addWidget(self.edit_btn)
        detail_layout.addLayout(row)
        layout.addWidget(detail)
        self.tools_unavailable = QLabel("Mask editing: select a loaded frame and issue to begin.", objectName="reviewToolsUnavailable")
        self.tools_unavailable.setWordWrap(True)
        layout.addWidget(self.tools_unavailable)
        self.revisions_content = QWidget(objectName="reviewRevisionsContent")
        revisions_layout = QVBoxLayout(self.revisions_content)
        revisions_layout.setContentsMargins(0, 4, 0, 0)
        revisions_layout.setSpacing(6)
        self.revision_list_layout = QVBoxLayout()
        self.revision_list_layout.setContentsMargins(0, 0, 0, 0)
        self.revision_list_layout.setSpacing(5)
        revisions_layout.addLayout(self.revision_list_layout)
        range_card = QFrame(objectName="reviewRevisionRangeCard")
        range_layout = QVBoxLayout(range_card)
        range_layout.setContentsMargins(8, 7, 8, 7)
        range_layout.setSpacing(5)
        range_layout.addWidget(QLabel("Correction range", objectName="reviewRevisionTitle"))
        range_row = QHBoxLayout()
        self.range_start_spin = self._range_spinbox("IN")
        self.anchor_spin = self._range_spinbox("Anchor")
        self.range_end_spin = self._range_spinbox("OUT")
        for spin in (self.range_start_spin, self.anchor_spin, self.range_end_spin):
            range_row.addWidget(spin)
            spin.valueChanged.connect(self._range_control_changed)
        range_layout.addLayout(range_row)
        self.seed_reference_input = QLineEdit(placeholderText="Accepted seed mask reference")
        self.seed_reference_input.setObjectName("reviewSeedReferenceInput")
        self.seed_reference_input.setEnabled(False)
        self.seed_reference_input.textChanged.connect(self._seed_reference_changed)
        range_layout.addWidget(self.seed_reference_input)
        prompt_row = QHBoxLayout()
        self.positive_prompt_btn = self._button(
            "+ Point", "reviewMaskPromptButton", enabled=False
        )
        self.negative_prompt_btn = self._button(
            "− Point", "reviewMaskPromptButton", enabled=False
        )
        self.positive_prompt_btn.setCheckable(True)
        self.negative_prompt_btn.setCheckable(True)
        self.positive_prompt_btn.setChecked(True)
        self.positive_prompt_btn.clicked.connect(lambda: self._set_prompt_label(1))
        self.negative_prompt_btn.clicked.connect(lambda: self._set_prompt_label(0))
        self.preview_mask_btn = self._button(
            "Preview Mask", "reviewPreviewMaskButton", enabled=False
        )
        self.accept_mask_btn = self._button(
            "Accept Mask", "reviewAcceptMaskButton", enabled=False
        )
        self.preview_mask_btn.clicked.connect(self._emit_mask_preview)
        self.accept_mask_btn.clicked.connect(self._emit_mask_accept)
        for button in (
            self.positive_prompt_btn,
            self.negative_prompt_btn,
            self.preview_mask_btn,
            self.accept_mask_btn,
        ):
            prompt_row.addWidget(button)
        range_layout.addLayout(prompt_row)
        self.add_revision_btn = self._button(
            "Add Revision", "reviewAddRevisionButton", enabled=False
        )
        self.add_revision_btn.clicked.connect(self._emit_create_revision)
        range_layout.addWidget(self.add_revision_btn)
        revisions_layout.addWidget(range_card)
        self.run_revisions_btn = self._button("Run 0 revisions", "reviewRunRevisionsButton", enabled=False)
        self.run_revisions_btn.clicked.connect(self.run_revisions_requested.emit)
        revisions_layout.addWidget(self.run_revisions_btn)
        self.revisions_content.setVisible(False)
        layout.addWidget(self.revisions_content)
        layout.addStretch()
        scroll = self._scroll(content, "reviewAoiScroll")
        outer = QVBoxLayout(frame)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(scroll)
        return frame

    def _bottom_bar(self) -> QFrame:
        bar = QFrame(objectName="reviewBottomBar")
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(18, 8, 18, 8)
        layout.setSpacing(16)
        self.bottom_subject = QLabel("No subject selected", objectName="reviewBottomSubject")
        layout.addWidget(self.bottom_subject)
        self.bottom_issue = QLabel("Current issue: unavailable", objectName="reviewBottomMeta")
        layout.addWidget(self.bottom_issue)
        progress_box = QVBoxLayout()
        progress_box.setSpacing(3)
        self.progress_label = QLabel("Review progress: —", objectName="reviewBottomMeta")
        progress_box.addWidget(self.progress_label)
        line = QFrame(objectName="reviewProgressLine")
        line.setFixedHeight(4)
        progress_box.addWidget(line)
        layout.addLayout(progress_box)
        self.revision_status = QLabel("Revision status: no changes", objectName="reviewRevisionStatus")
        layout.addWidget(self.revision_status)
        layout.addStretch()
        confirm = self._button("✓  Mark as confirmed", "reviewActionButton", enabled=False)
        confirm.setToolTip("Confirm the selected Review issue without changing mapping artifacts.")
        follow = self._button("⚑  Mark for follow-up", "reviewActionButton", enabled=False)
        follow.setToolTip("Keep the selected issue visible for follow-up review.")
        save = self._button("⇩  Save revision", "reviewSaveButton", enabled=False)
        save.setToolTip("Use Add Revision to stage an accepted mask and range.")
        next_btn = self._button("Next issue  →", "reviewNextButton", enabled=False)
        next_btn.setToolTip("Navigate among the current Review issues.")
        approve = self._button("Complete Review", "reviewApproveVersionButton", enabled=False)
        approve.setToolTip("Approve the selected mapping version for downstream statistics.")
        add_issue = self._button("＋ Add issue", "reviewAddIssueButton", enabled=False)
        confirm.clicked.connect(self.confirm_requested.emit)
        follow.clicked.connect(self.follow_up_requested.emit)
        save.clicked.connect(self.save_revision_requested.emit)
        approve.clicked.connect(self._emit_approve_version)
        add_issue.clicked.connect(self._emit_manual_issue)

        self.confirm_btn = confirm
        self.follow_up_btn = follow
        self.save_revision_btn = save
        self.next_issue_btn = next_btn
        self.approve_version_btn = approve
        self.add_issue_btn = add_issue


        layout.addWidget(confirm)
        layout.addWidget(follow)
        layout.addWidget(save)
        layout.addWidget(next_btn)
        layout.addWidget(approve)
        return bar

    def set_subjects(self, subjects: list[ReviewSubject]) -> None:
        """Render application-provided review queue entries without inference."""
        self._subjects = subjects
        if self._selected_subject_id not in {subject.subject_id for subject in subjects}:
            self._selected_subject_id = subjects[0].subject_id if subjects else None
        self._render_subjects()
        self._sync_selection()

    def set_mapping_runs(self, mapping_runs: list[str]) -> None:
        """Populate the third level of Subject → Recording → Mapping Run."""
        runs = list(mapping_runs)
        preferred = self._preferred_mapping_run_id
        if preferred and preferred in runs:
            runs = [preferred, *[run_id for run_id in runs if run_id != preferred]]
        self._preferred_mapping_run_id = None
        self._mapping_runs = runs
        self.mapping_run_combo.blockSignals(True)
        self.mapping_run_combo.clear()
        self.mapping_run_combo.addItems(self._mapping_runs)
        self.mapping_run_combo.setEnabled(bool(self._mapping_runs))
        self.mapping_run_combo.blockSignals(False)
        if self._mapping_runs:
            self._mapping_run_changed(self.mapping_run_combo.currentText())

    def set_preferred_mapping_run(self, mapping_run_id: str | None) -> None:
        """Prefer the run produced by the most recent mapping batch."""
        self._preferred_mapping_run_id = str(mapping_run_id) if mapping_run_id else None

    def set_review_context_data(self, context: ReviewContextView) -> None:
        """Bind a selected mapping version and its review data to the page."""
        self._review_context_view = context
        self._issues = list(context.issues)
        self._correction_requests = list(context.correction_requests)
        self.quality_subject.setText(
            f"{context.selected_version.branch_name} · v{context.selected_version.version_number}"
        )
        self._populate_comparison_combo(context)
        self._current_issue_index = 0 if self._issues else -1

        self.mapping_branch_combo.blockSignals(True)
        self.mapping_branch_combo.clear()
        for branch in context.branches:
            label = f"{branch.name}{' (archived)' if branch.archived else ''}"
            self.mapping_branch_combo.addItem(label, branch.name)
        self.mapping_branch_combo.setEnabled(bool(context.branches))
        selected_branch_name = (
            context.selected_branch.name
            if context.selected_branch is not None
            else context.selected_version.branch_name
        )
        branch_index = self.mapping_branch_combo.findData(selected_branch_name)
        self.mapping_branch_combo.setCurrentIndex(max(0, branch_index))
        self.mapping_branch_combo.blockSignals(False)
        self._populate_version_combo(selected_branch_name, context.selected_version.version_id)
        self._render_correction_requests()

        max_frame = max(
            [
                int(getattr(interval, "end_frame", 0))
                for interval in context.confidence_intervals
            ]
            + [int(getattr(issue, "end_frame", 0)) for issue in context.issues]
            + [0]
        )
        self.timeline.set_total_frames(max_frame + 1)
        self._set_range_bounds(max_frame)
        self.timeline.set_confidence_intervals(context.confidence_intervals)
        self.timeline.set_issues(context.issues)
        self.timeline.set_events(self._events)
        self._quality_summaries["AOI matching"].setText(
            f"{len(context.confidence_intervals):,} confidence intervals"
        )
        self.timeline_empty.setVisible(not context.confidence_intervals and not context.issues)
        self.timeline_empty.setText(
            "No confidence or issue intervals were generated for this version."
            if not context.confidence_intervals and not context.issues
            else ""
        )
        for toggle, checked in zip(
            self._overlay_toggles,
            (
                self._overlay_config.show_gaze,
                self._overlay_config.show_mapping_mask,
                self._overlay_config.show_events,
                self._overlay_config.show_aoi_labels,
            ),
        ):
            toggle.setEnabled(True)
            toggle.setChecked(checked)
        self._apply_canvas_overlays()
        self.edit_btn.setEnabled(True)
        self.seed_reference_input.setEnabled(True)
        self.aoi_empty.setText("AOI library is ready for the selected mapping version.")
        self._update_issue_summary()
        self._select_issue(self._issues[0] if self._issues else None)
        for button in (self.confirm_btn, self.follow_up_btn, self.next_issue_btn):
            button.setEnabled(bool(self._issues))
        self.approve_version_btn.setEnabled(
            context.selected_version.status not in {"failed", "superseded"}
            and not any(
                request.status in {"draft", "pending", "running"}
                for request in context.correction_requests
            )
        )
        self.add_issue_btn.setEnabled(True)

    def set_issue_updated(self, issue: ReviewIssueView) -> None:
        existing_index = next(
            (index for index, item in enumerate(self._issues) if item.issue_id == issue.issue_id),
            None,
        )
        if existing_index is None:
            self._issues.append(issue)
        else:
            self._issues[existing_index] = issue
        self.timeline.set_issues(self._issues)
        self._update_issue_summary()

    def set_version_approved(self, version) -> None:
        self.revision_status.setText(f"Version v{version.version_number} approved for statistics")
        self.approve_version_btn.setEnabled(False)

    def _emit_approve_version(self) -> None:
        if self._review_context_view is not None:
            self.approve_version_requested.emit(
                self._review_context_view.selected_version.version_id
            )

    def _emit_manual_issue(self) -> None:
        if self._review_context_view is None:
            return
        current = self.current_issue
        self.manual_issue_requested.emit(
            {
                "review_session_id": self._review_context_view.session.review_session_id,
                "start_frame": self.range_start_spin.value(),
                "end_frame": self.range_end_spin.value(),
                "aoi_id": current.aoi_id if current is not None else None,
                "note": "Manual issue created from Review timeline.",
            }
        )

    def set_recompute_progress(self, progress: RecomputeProgressView) -> None:
        self.revision_status.setText(
            f"Recomputing revisions · {progress.current_correction}/{progress.total_corrections} · "
            f"{progress.aoi_id} · frame {progress.current_frame}/{progress.range_end} · "
            f"{progress.overall_fraction * 100:.1f}%"
        )
        self.run_revisions_btn.setEnabled(False)

    def set_recompute_finished(self, result: RecomputeResultView) -> None:
        self.revision_status.setText(f"Revision complete · child version {result.child_version_id}")
        self.run_revisions_btn.setEnabled(False)

    def _render_correction_requests(self) -> None:
        while self.revision_list_layout.count():
            item = self.revision_list_layout.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
        self.revisions_tab.setText(f"Revisions ({len(self._correction_requests)})")
        pending = 0
        if not self._correction_requests:
            self.revision_list_layout.addWidget(
                QLabel("No staged corrections", objectName="reviewEmptyState")
            )
        else:
            for request in self._correction_requests:
                pending += request.status in {"draft", "pending"}
                card = QFrame(objectName="reviewRevisionCard")
                card_layout = QVBoxLayout(card)
                card_layout.setContentsMargins(8, 7, 8, 7)
                card_layout.setSpacing(3)
                card_layout.addWidget(
                    QLabel(
                        f"{request.aoi_id} · {request.start_frame}–{request.end_frame} · "
                        f"Anchor {request.anchor_frame}",
                        objectName="reviewRevisionTitle",
                    )
                )
                card_layout.addWidget(
                    QLabel(
                        f"{request.method} · {request.status}",
                        objectName="reviewRevisionMeta",
                    )
                )
                if request.status in {"draft", "pending", "failed", "cancelled"}:
                    delete = self._button(
                        "Delete", "reviewDeleteRevisionButton", enabled=True
                    )
                    delete.clicked.connect(
                        lambda _checked=False, correction_id=request.correction_id: self.delete_correction_requested.emit(
                            correction_id
                        )
                    )
                    card_layout.addWidget(delete)
                self.revision_list_layout.addWidget(card)
        self.run_revisions_btn.setText(f"Run {pending} revisions")
        self.run_revisions_btn.setEnabled(pending > 0)

    @property
    def current_issue(self) -> ReviewIssueView | None:
        if 0 <= self._current_issue_index < len(self._issues):
            return self._issues[self._current_issue_index]
        return None

    @property
    def review_session_id(self) -> str | None:
        return self._review_context_view.session.review_session_id if self._review_context_view else None

    def set_review_context(
        self,
        project_id: str,
        recording_id: str,
        event_run_id: str | None = None,
    ) -> None:
        """Set the recording context before controller-provided artefacts arrive."""
        self._review_context = (project_id, recording_id, event_run_id)
        self._review_context_view = None
        self._issues = []
        self._correction_requests = []
        self._gaze_samples = []
        self._mapping_masks = ()
        self._comparison_version_id = None
        self._current_frame_time_us = 0
        self._accepted_seed_reference = None
        self.seed_reference_input.clear()
        self.seed_reference_input.setEnabled(False)
        self.review_canvas.set_prompt_enabled(False)
        self._mask_points.clear()
        self._mask_labels.clear()
        for button in (
            self.positive_prompt_btn,
            self.negative_prompt_btn,
            self.preview_mask_btn,
            self.accept_mask_btn,
        ):
            button.setEnabled(False)
        self._current_issue_index = -1
        self.mapping_run_combo.clear()
        self.mapping_run_combo.setEnabled(False)
        self.mapping_branch_combo.clear()
        self.mapping_branch_combo.setEnabled(False)
        self.mapping_version_combo.clear()
        self.mapping_version_combo.setEnabled(False)
        for toggle in self._overlay_toggles:
            toggle.setEnabled(False)
        self.comparison_version_combo.blockSignals(True)
        self.comparison_version_combo.clear()
        self.comparison_version_combo.setEnabled(False)
        self.comparison_version_combo.blockSignals(False)
        self.edit_btn.setEnabled(False)
        self.approve_version_btn.setEnabled(False)
        self.add_issue_btn.setEnabled(False)
        self.review_canvas.setVisible(False)
        self.video_unavailable.setVisible(True)
        self._set_range_bounds(0)
        self.library_tab.setChecked(True)
        self._render_correction_requests()
        self.set_subjects([ReviewSubject(recording_id, recording_id)])
        self.video_meta.setText(
            f"Session time —    Sample ID —    Frame —    recording {recording_id}"
        )
        self.timeline_empty.setText(
            "Loading review artefacts…\nVideo, version masks, gaze and events will appear when their data is ready."
        )
        self.timeline_empty.setVisible(True)

    def set_mapping_batch_context(
        self,
        project_id: str,
        batch_id: str,
        runs: object,
    ) -> None:
        """Publish a completed mapping batch as a Review subject queue."""
        normalized: list[tuple[str, str]] = []
        seen_recordings: set[str] = set()
        for item in tuple(runs or ()):
            if isinstance(item, dict):
                recording_id = str(item.get("recording_id") or "")
                run_id = str(item.get("run_id") or "")
            else:
                recording_id = str(getattr(item, "recording_id", "") or "")
                run_id = str(getattr(item, "run_id", "") or "")
            if recording_id and run_id and recording_id not in seen_recordings:
                normalized.append((recording_id, run_id))
                seen_recordings.add(recording_id)

        self._mapping_batch_project_id = str(project_id)
        self._mapping_batch_id = str(batch_id)
        self._mapping_batch_runs = dict(normalized)
        self._preferred_mapping_run_id = None
        self._review_context = None
        self._review_context_view = None
        self._issues = []
        self._mapping_masks = ()
        self.mapping_run_combo.clear()
        self.mapping_run_combo.setEnabled(False)
        self.review_canvas.setVisible(False)
        self.video_unavailable.setVisible(True)
        self.set_subjects([
            ReviewSubject(recording_id, recording_id)
            for recording_id, _run_id in normalized
        ])

    def set_mapping_recording_context(
        self,
        project_id: str,
        recording_id: str,
        event_run_id: str | None = None,
    ) -> None:
        """Set one recording context without dropping a mapping batch queue."""
        subjects = list(self._subjects)
        self.set_review_context(project_id, recording_id, event_run_id)
        if subjects:
            self.set_subjects(subjects)

    def mapping_run_for_subject(self, subject_id: str) -> str | None:
        """Return the completed mapping run associated with one subject."""
        return self._mapping_batch_runs.get(str(subject_id))

    def set_gaze_samples(self, samples: list[object]) -> None:
        self._gaze_samples = list(samples)
        self._gaze_count = len(samples)
        self._quality_summaries["Data integrity"].setText(
            f"{self._gaze_count:,} gaze samples loaded"
            if self._gaze_count else "No gaze samples loaded"
        )
        if self._review_context is not None:
            self.video_meta.setText(
                f"Session time —    Sample ID —    Frame —    Gaze samples {self._gaze_count:,}"
            )
        self._apply_canvas_overlays()

    def set_mapping_masks(self, masks: list[MappingMaskView] | tuple[MappingMaskView, ...]) -> None:
        self._mapping_masks = tuple(masks)
        self._apply_canvas_overlays()

    def set_frame_presentation(self, presentation: AoiFramePresentationView) -> None:
        if self._review_context is None:
            return
        self._current_frame_time_us = int(presentation.frame_time_us)
        self.review_canvas.set_frame(presentation.frame)
        self.review_canvas.setVisible(True)
        self.video_unavailable.setVisible(False)
        if presentation.frame.frame_index >= self.timeline.total_frames:
            self.timeline.set_total_frames(presentation.frame.frame_index + 1)
        self.timeline.set_playhead(presentation.frame.frame_index)
        self._playback_cursor = presentation.frame.frame_index
        self._apply_canvas_overlays()
        self.video_meta.setText(
            f"Session time {presentation.frame_time_us / 1000.0:.1f} ms    "
            f"Frame {presentation.frame.frame_index}"
        )

    def set_video_source(self, source) -> None:
        if self._review_context is None:
            return
        total_frames = max(0, int(getattr(source, "total_frames", 0)))
        self.timeline.set_total_frames(total_frames)
        self._set_range_bounds(max(0, total_frames - 1))
        fps = float(getattr(source, "fps", 0.0) or 0.0)
        self.video_meta.setText(
            f"Session time —    Sample ID —    Frame —    {fps:.3g} fps basis"
            if fps > 0
            else "Session time —    Sample ID —    Frame —    fps basis —"
        )

    def _begin_mask_edit(self) -> None:
        if self.review_canvas.current_frame is None or self.current_issue is None:
            self.tools_unavailable.setText(
                "Mask editing requires a loaded video frame and selected AOI issue."
            )
            return
        self._mask_points.clear()
        self._mask_labels.clear()
        self._seed_preview = None
        self.review_canvas.clear_overlay()
        self.review_canvas.set_prompt_enabled(True)
        self.positive_prompt_btn.setEnabled(True)
        self.negative_prompt_btn.setEnabled(True)
        self.preview_mask_btn.setEnabled(False)
        self.accept_mask_btn.setEnabled(False)
        self.tools_unavailable.setText(
            "Mask editing active · click the frame to add SAM prompts, then preview."
        )
        self.edit_requested.emit()

    def _set_prompt_label(self, label: int) -> None:
        self.positive_prompt_btn.setChecked(label == 1)
        self.negative_prompt_btn.setChecked(label == 0)

    def _add_mask_point(self, x: float, y: float) -> None:
        if not self.review_canvas.prompt_enabled:
            return
        self._mask_points.append((float(x), float(y)))
        self._mask_labels.append(1 if self.positive_prompt_btn.isChecked() else 0)
        self.review_canvas.set_points(self._mask_points)
        self.preview_mask_btn.setEnabled(bool(self._mask_points))

    def _emit_mask_preview(self) -> None:
        frame = self.review_canvas.current_frame
        issue = self.current_issue
        if frame is None or issue is None or not self._mask_points:
            return
        bgra = np.frombuffer(frame.bgra_bytes, dtype=np.uint8)
        row_width = max(frame.width_px * 4, frame.bytes_per_line)
        if bgra.size < row_width * frame.height_px:
            self.tools_unavailable.setText(
                "The decoded frame buffer is incomplete; mask preview was not started."
            )
            return
        image = bgra[: row_width * frame.height_px].reshape(frame.height_px, row_width)
        image = image[:, : frame.width_px * 4].reshape(frame.height_px, frame.width_px, 4)
        image_rgb = image[:, :, :3][:, :, ::-1].copy()
        self.mask_preview_requested.emit(
            {
                "frame_index": frame.frame_index,
                "aoi_id": issue.aoi_id,
                "image_rgb": image_rgb,
                "points": tuple(self._mask_points),
                "point_labels": tuple(self._mask_labels),
                "source_method": "sam_point",
            }
        )
        self.preview_mask_btn.setEnabled(False)
        self.tools_unavailable.setText(
            "Previewing mask with the configured SAM/SAM2 adapter…"
        )

    def set_seed_preview(self, seed: EditedSeedMaskView) -> None:
        self._seed_preview = seed
        self.review_canvas.set_prompt_enabled(False)
        self.review_canvas.set_mask(seed.mask_rle, seed.mask_width, seed.mask_height)
        self.accept_mask_btn.setEnabled(not seed.accepted)
        self.preview_mask_btn.setEnabled(False)
        self.tools_unavailable.setText(
            "Mask preview ready · accept it before adding a revision."
        )

    def _emit_mask_accept(self) -> None:
        if self._seed_preview is not None:
            self.mask_accept_requested.emit(self._seed_preview)

    def set_seed_accepted(self, reference: str) -> None:
        self._accepted_seed_reference = reference.strip() or None
        self.accept_mask_btn.setEnabled(False)
        self.seed_reference_input.setText(self._accepted_seed_reference or "")
        self.tools_unavailable.setText(
            "Mask accepted · choose IN/Anchor/OUT and add the revision."
        )
        self._seed_reference_changed(self._accepted_seed_reference or "")

    def set_events(self, events: list[object]) -> None:
        self._events = list(events)
        self._event_count = len(events)
        self.timeline.set_events(self._events)
        self._apply_canvas_overlays()
        self._quality_summaries["Event detection"].setText(
            f"{self._event_count:,} detected events loaded"
            if self._event_count else "No detected events loaded"
        )
        if self._event_count:
            self.timeline_empty.setText(
                f"{self._event_count:,} detected events loaded.\n"
                "Video playback and confidence tracks require the corresponding review adapters."
            )

    def _populate_version_combo(self, branch_name: str, selected_version_id: str | None = None) -> None:
        context = self._review_context_view
        if context is None:
            return
        versions = [item for item in context.versions if item.branch_name == branch_name]
        if not versions:
            versions = list(context.versions)
        self.mapping_version_combo.blockSignals(True)
        self.mapping_version_combo.clear()
        for version in versions:
            marker = " ✓" if version.approved_for_statistics else ""
            self.mapping_version_combo.addItem(
                f"v{version.version_number} · {version.status}{marker}",
                version.version_id,
            )
        self.mapping_version_combo.setEnabled(bool(versions))
        selected_index = self.mapping_version_combo.findData(selected_version_id)
        self.mapping_version_combo.setCurrentIndex(max(0, selected_index))
        self.mapping_version_combo.blockSignals(False)

    def _populate_comparison_combo(self, context: ReviewContextView) -> None:
        selected = context.selected_version
        parent = next(
            (version for version in context.versions if version.version_id == selected.parent_version_id),
            None,
        )
        self.comparison_version_combo.blockSignals(True)
        self.comparison_version_combo.clear()
        self.comparison_version_combo.addItem(
            f"After · v{selected.version_number}",
            selected.version_id,
        )
        if parent is not None:
            self.comparison_version_combo.addItem(
                f"Before · v{parent.version_number}",
                parent.version_id,
            )
        self.comparison_version_combo.setEnabled(parent is not None)
        self.comparison_version_combo.setCurrentIndex(0)
        self.comparison_version_combo.blockSignals(False)
        self._comparison_version_id = selected.version_id

    def _comparison_version_changed(self, index: int) -> None:
        version_id = self.comparison_version_combo.itemData(index)
        if not version_id:
            return
        self._comparison_version_id = str(version_id)
        self.comparison_version_selected.emit(self._comparison_version_id)

    def _apply_canvas_overlays(self) -> None:
        self.review_canvas.set_mapping_masks(self._mapping_masks)
        self.review_canvas.set_overlay_options(
            show_mapping_mask=self._overlay_config.show_mapping_mask,
            show_aoi_labels=self._overlay_config.show_aoi_labels,
            show_gaze=self._overlay_config.show_gaze,
            show_events=self._overlay_config.show_events,
            mask_opacity=self._overlay_config.mask_opacity,
        )
        frame = self.review_canvas.current_frame
        if frame is None:
            self.review_canvas.set_gaze_overlay(None, None)
            self.review_canvas.set_event_overlay(None)
            return
        frame_time_ms = self._current_frame_time_us / 1000.0
        nearest = self._gaze_overlay_sample_for_frame(frame, frame_time_ms)
        if nearest is None:
            self.review_canvas.set_gaze_overlay(None, None)
        else:
            self.review_canvas.set_gaze_overlay(
                getattr(nearest, "x_px", None),
                getattr(nearest, "y_px", None),
                bool(getattr(nearest, "valid", True)),
                candidate_available=bool(
                    getattr(nearest, "candidate_available", False)
                    or (
                        getattr(nearest, "x_px", None) is not None
                        and getattr(nearest, "y_px", None) is not None
                    )
                ),
                mapping_valid=getattr(nearest, "mapping_valid", None),
                manual_review_required=bool(
                    getattr(nearest, "manual_review_required", False)
                ),
                evidence_backed=getattr(nearest, "evidence_backed", None),
                review_reason=getattr(nearest, "mapping_reason", None),
            )
        active_events = [
            event
            for event in self._events
            if getattr(event, "start_frame", None) is not None
            and getattr(event, "end_frame", None) is not None
            and int(event.start_frame) <= frame.frame_index <= int(event.end_frame)
        ]
        self.review_canvas.set_event_overlay(
            str(getattr(active_events[0], "event_type", "")) if active_events else None
        )

    def _gaze_overlay_sample_for_frame(self, frame, frame_time_ms: float):
        """Select a displayable gaze point without bridging mapped frames.

        Synced samples are frame-addressed.  In that case the exact frame is
        authoritative, and finite manual-review candidates remain selectable
        even when their analytical ``valid`` flag is false.  Native samples
        have no action-frame key, so retain nearest-time selection with the
        same 60 ms bound used by the Page6 overlay.
        """
        def displayable(sample: object) -> bool:
            try:
                x = float(getattr(sample, "x_px"))
                y = float(getattr(sample, "y_px"))
            except (AttributeError, TypeError, ValueError):
                return False
            if not np.isfinite(x) or not np.isfinite(y):
                return False
            return bool(
                getattr(sample, "valid", True)
                or getattr(sample, "candidate_available", False)
            )

        frame_index = getattr(frame, "frame_index", None)
        has_frame_addresses = any(
            getattr(sample, "action_frame_index", None) is not None
            for sample in self._gaze_samples
        )
        if has_frame_addresses:
            exact = [
                sample
                for sample in self._gaze_samples
                if getattr(sample, "action_frame_index", None) == frame_index
                and displayable(sample)
            ]
            if exact:
                return next(
                    (sample for sample in exact if not getattr(sample, "is_synthetic", False)),
                    exact[0],
                )
            return None

        nearest = min(
            (sample for sample in self._gaze_samples if displayable(sample)),
            key=lambda sample: abs(
                float(getattr(sample, "timestamp_ms", 0.0)) - frame_time_ms
            ),
            default=None,
        )
        if nearest is not None and abs(
            float(getattr(nearest, "timestamp_ms", 0.0)) - frame_time_ms
        ) > 60.0:
            return None
        return nearest

    def _toggle_aoi_tab(self, tab_name: str, checked: bool) -> None:
        if not checked:
            return
        library_visible = tab_name == "library"
        self.aoi_rows.setVisible(library_visible)
        self.aoi_detail.setVisible(library_visible)
        self.edit_btn.setVisible(library_visible)
        self.tools_unavailable.setVisible(library_visible)
        self.revisions_content.setVisible(not library_visible)

    def _mapping_run_changed(self, mapping_run_id: str) -> None:
        if mapping_run_id and self._review_context is not None:
            self.mapping_run_selected.emit(mapping_run_id)

    def _mapping_branch_changed(self, _label: str) -> None:
        branch_name = self.mapping_branch_combo.currentData()
        if not branch_name:
            return
        self._populate_version_combo(str(branch_name))
        version_id = self.mapping_version_combo.currentData()
        if version_id:
            self.version_selected.emit(str(version_id))

    def _mapping_version_changed(self, _label: str) -> None:
        version_id = self.mapping_version_combo.currentData()
        if version_id:
            self.version_selected.emit(str(version_id))

    def _emit_overlay_config(self, _checked: bool = False) -> None:
        self._overlay_config = OverlayConfigView(
            show_gaze=self.gaze_toggle.isChecked(),
            show_mapping_mask=self.aoi_toggle.isChecked(),
            show_aoi_labels=self.labels_toggle.isChecked(),
            show_events=self.events_toggle.isChecked(),
            selected_aoi_only=self._overlay_config.selected_aoi_only,
            mask_opacity=self._overlay_config.mask_opacity,
        )
        self._apply_canvas_overlays()
        self.overlay_changed.emit(self._overlay_config)

    def _seek_timeline(self, frame_idx: int) -> None:
        self._playback_cursor = max(0, int(frame_idx))
        self.frame_input.setText(str(self._playback_cursor))
        self.cursor_label.setText(f"Local cursor: frame {self._playback_cursor}")
        self.cursor_changed.emit(self._playback_cursor)

    def _select_confidence_interval(self, interval: ConfidenceIntervalView) -> None:
        self._seek_timeline(interval.start_frame)
        self.cursor_label.setText(
            f"{interval.aoi_id} · {interval.level} · {interval.start_frame}–{interval.end_frame}"
        )

    def _select_issue(self, issue: ReviewIssueView | None) -> None:
        if issue is None:
            self.cursor_label.setText("No issue selected")
            return
        self._current_issue_index = next(
            (index for index, item in enumerate(self._issues) if item.issue_id == issue.issue_id),
            self._current_issue_index,
        )
        self._seek_timeline(issue.anchor_frame if issue.anchor_frame is not None else issue.start_frame)
        self.cursor_label.setText(
            f"{issue.issue_type} · {issue.start_frame}–{issue.end_frame} · {issue.status}"
        )
        self.bottom_issue.setText(f"Current issue: {issue.issue_type} · {issue.status}")
        self.issue_selected.emit(issue)
        self._set_correction_range(
            issue.start_frame,
            issue.anchor_frame if issue.anchor_frame is not None else issue.start_frame,
            issue.end_frame,
        )

    @staticmethod
    def _range_spinbox(label: str) -> QSpinBox:
        spin = QSpinBox()
        spin.setObjectName(f"review{label}FrameSpin")
        spin.setPrefix(f"{label} ")
        spin.setRange(0, 0)
        spin.setEnabled(False)
        spin.setToolTip(f"Correction {label} frame")
        return spin

    def _set_range_bounds(self, max_frame: int) -> None:
        upper = max(0, int(max_frame))
        for spin in (self.range_start_spin, self.anchor_spin, self.range_end_spin):
            spin.blockSignals(True)
            spin.setRange(0, upper)
            spin.setEnabled(self._review_context_view is not None)
            spin.blockSignals(False)

    def _set_correction_range(self, start: int, anchor: int, end: int) -> None:
        start, end = sorted((max(0, int(start)), max(0, int(end))))
        anchor = min(max(int(anchor), start), end)
        self.timeline.set_selected_range(start, end)
        self.timeline.set_anchor_frame(anchor)
        for spin, value in (
            (self.range_start_spin, start),
            (self.anchor_spin, anchor),
            (self.range_end_spin, end),
        ):
            spin.blockSignals(True)
            spin.setValue(value)
            spin.blockSignals(False)

    def _range_control_changed(self, _value: int) -> None:
        start = self.range_start_spin.value()
        anchor = self.anchor_spin.value()
        end = self.range_end_spin.value()
        if start > end:
            if self.sender() is self.range_start_spin:
                end = start
            else:
                start = end
        anchor = min(max(anchor, start), end)
        self._set_correction_range(start, anchor, end)

    def _seed_reference_changed(self, value: str) -> None:
        self._accepted_seed_reference = value.strip() or None
        self.add_revision_btn.setEnabled(
            self._review_context_view is not None
            and bool(self._accepted_seed_reference)
            and bool(self._selected_aoi_id())
        )

    def _selected_aoi_id(self) -> str | None:
        issue = self.current_issue
        return issue.aoi_id if issue is not None else None

    def _emit_create_revision(self) -> None:
        if self._accepted_seed_reference is None or self._review_context_view is None:
            return
        issue = self.current_issue
        aoi_id = self._selected_aoi_id()
        if aoi_id is None:
            return
        branch_id = next(
            (
                branch.branch_id
                for branch in self._review_context_view.branches
                if branch.name == (
                    self._review_context_view.selected_branch.name
                    if self._review_context_view.selected_branch is not None
                    else self._review_context_view.selected_version.branch_name
                )
            ),
            None,
        )
        if branch_id is None:
            return
        self.create_revision_requested.emit(
            {
                "mapping_run_id": self._review_context_view.mapping_run_id,
                "branch_id": branch_id,
                "base_version_id": self._review_context_view.selected_version.version_id,
                "aoi_id": aoi_id,
                "start_frame": self.range_start_spin.value(),
                "anchor_frame": self.anchor_spin.value(),
                "end_frame": self.range_end_spin.value(),
                "method": "accepted_mask",
                "seed_mask_reference": self._accepted_seed_reference,
                "issue_id": issue.issue_id if issue is not None else None,
            }
        )

    def _update_issue_summary(self) -> None:
        total = len(self._issues)
        reviewed = sum(item.status in {"confirmed_ok", "resolved"} for item in self._issues)
        follow_up = sum(item.status == "follow_up" for item in self._issues)
        need_revision = sum(item.status == "correction_created" for item in self._issues)
        pending = total - reviewed
        self._quality_summaries["Mapping quality"].setText(
            f"{total:,} issues · {need_revision:,} need revision · {pending:,} remaining"
        )
        self._quality_summaries["Manual review"].setText(
            f"{reviewed:,} reviewed · {follow_up:,} follow-up"
        )
        self.progress_label.setText(f"Review progress: {reviewed} / {total} issues reviewed")

    @property
    def selected_subject_id(self) -> str | None:
        return self._selected_subject_id

    @property
    def review_context_ids(self) -> tuple[str, str, str | None] | None:
        return self._review_context

    @property
    def review_context_view(self) -> ReviewContextView | None:
        return self._review_context_view

    @property
    def display_version_id(self) -> str | None:
        return self._comparison_version_id

    @property
    def pending_correction_ids(self) -> list[str]:
        return [
            request.correction_id
            for request in self._correction_requests
            if request.status in {"draft", "pending"}
        ]

    @property
    def playback_cursor(self) -> int:
        return self._playback_cursor

    def _render_subjects(self) -> None:
        while self.subject_list_layout.count():
            item = self.subject_list_layout.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
        query = self.subject_search.text().strip().lower() if hasattr(self, "subject_search") else ""
        shown = [subject for subject in self._subjects if query in subject.label.lower()]
        self.subject_filter.setText(f"All {len(self._subjects)}     Needs review {sum(s.status in {'warning', 'blocked'} for s in self._subjects)}")
        if not shown:
            empty = QLabel("No recordings loaded" if not self._subjects else "No matching subjects", objectName="reviewEmptyState")
            empty.setWordWrap(True)
            self.subject_list_layout.addWidget(empty)
        else:
            for subject in shown:
                self.subject_list_layout.addWidget(self._subject_row(subject))
        self.subject_list_layout.addStretch()
        self.subject_pagination.setText(f"{len(shown)} of {len(self._subjects)} recordings" if self._subjects else "No recordings loaded")

    def _subject_row(self, subject: ReviewSubject) -> QPushButton:
        icon, status_name = self._STATUS.get(subject.status, self._STATUS["pending"])
        button = QPushButton(objectName="reviewSubjectRow")
        button.setProperty("reviewStatus", status_name)
        button.setCheckable(True)
        button.setChecked(subject.subject_id == self._selected_subject_id)
        button.setAccessibleName(f"Select subject {subject.label}")
        copy = subject.label + "\n"
        copy += f"{icon}  {subject.reviewed_issues} / {subject.total_issues} issues" if subject.total_issues else f"{icon}  Review unavailable"
        button.setText(copy)
        button.clicked.connect(lambda checked=False, sid=subject.subject_id: self._select_subject(sid))
        return button

    def _select_subject(self, subject_id: str) -> None:
        if subject_id == self._selected_subject_id:
            return
        self._selected_subject_id = subject_id
        self._sync_selection()
        self._render_subjects()
        self.subject_changed.emit(subject_id)

    def _sync_selection(self) -> None:
        current = next((subject for subject in self._subjects if subject.subject_id == self._selected_subject_id), None)
        label = current.label if current is not None else "No subject selected"
        self.quality_subject.setText(label)
        self.bottom_subject.setText(label)
        if current is None:
            self.progress_label.setText("Review progress: —")
        else:
            self.progress_label.setText(f"Review progress: {current.reviewed_issues} / {current.total_issues} issues reviewed")

    def _move_cursor(self, delta: int) -> None:
        if self._issues:
            target = max(0, min(len(self._issues) - 1, self._current_issue_index + delta))
            self._select_issue(self._issues[target])
            return
        self._playback_cursor = max(0, self._playback_cursor + delta)
        self.cursor_label.setText(f"Local cursor: issue {self._playback_cursor + 1}")
        self.cursor_changed.emit(self._playback_cursor)

    def _seek_input(self) -> None:
        try:
            self._playback_cursor = max(0, int(self.frame_input.text()))
        except ValueError:
            self.frame_input.setText("")
            return
        self.cursor_label.setText(f"Local cursor: frame {self._playback_cursor}")
        self.timeline.set_playhead(self._playback_cursor)
        self.cursor_changed.emit(self._playback_cursor)

    def get_secondary_tabs_config(self) -> list[tuple[str, str]]:
        """Review is a unified workspace, so it exposes no legacy subpages."""
        return [("Review workspace", "Ready")]

    def switch_sub_page(self, _index: int) -> None:
        """Compatibility no-op for the shell's contextual navigation contract."""
