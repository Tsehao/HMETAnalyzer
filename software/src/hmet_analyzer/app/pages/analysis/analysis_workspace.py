"""Analysis Workspace Container Page embedding summary and pipeline pages."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QStackedWidget, QVBoxLayout, QWidget

from hmet_analyzer.application.dto.analysis import StepState
from hmet_analyzer.app.qml.page_host import QML_PAGES_DIR, QmlPageHost
from hmet_analyzer.app.viewmodels.aoi_define_vm import AoiDefineViewModel
from hmet_analyzer.app.viewmodels.aoi_review_vm import AoiReviewViewModel
from hmet_analyzer.app.viewmodels.epoch_labels_vm import EpochLabelsViewModel
from hmet_analyzer.app.viewmodels.epoch_review_vm import EpochReviewViewModel
from hmet_analyzer.app.viewmodels.events_vm import EventsViewModel
from hmet_analyzer.app.viewmodels.gps_epoch_vm import GpsEpochViewModel
from hmet_analyzer.app.viewmodels.overview_vm import OverviewViewModel
from hmet_analyzer.app.viewmodels.run_monitor_vm import RunMonitorViewModel
from hmet_analyzer.app.viewmodels.sync_vm import SyncViewModel


from hmet_analyzer.app.i18n import LanguageManager
from hmet_analyzer.app.pages.analysis.analysis_pages import AnalysisPage


class AnalysisWorkspace(QWidget):
    """Container workspace for the project summary and Analysis pipeline pages."""

    _EVENT_CONTEXT_PAGES = frozenset({AnalysisPage.EVENTS, AnalysisPage.AOI_DEFINE, AnalysisPage.EPOCH, AnalysisPage.AOI_REVIEW})

    sub_page_changed = Signal(int)

    def __init__(
        self,
        parent: QWidget | None = None,
        language_manager: LanguageManager | None = None,
        summary_view_model: OverviewViewModel | None = None,
    ) -> None:
        super().__init__(parent)
        # Project and Analysis each host an Overview view; sharing one VM keeps
        # both showing the same project data.
        self._summary_view_model = summary_view_model or OverviewViewModel()
        self._language_manager = language_manager or LanguageManager()
        self.step_states: dict[str, StepState] = {
            "preprocessing": StepState.NOT_CONFIGURED,
            "event_detection": StepState.NOT_CONFIGURED,
            "sync_preview": StepState.NOT_CONFIGURED,
            "aoi_visual": StepState.NOT_CONFIGURED,
            "aoi_tracking": StepState.NOT_CONFIGURED,
            "external_camera": StepState.NOT_CONFIGURED,
            "run_monitor": StepState.READY,
            "epoch_labeling": StepState.READY,
        }
        self._active_sub_page_index: int | None = None
        self._pending_event_recording_id: str | None = None
        self._recordings_project_id: str | None = None
        self.setup_ui()

    def setup_ui(self) -> None:
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

        self.stack = QStackedWidget()

        self.summary_page = QmlPageHost(
            None,
            QML_PAGES_DIR / "OverviewPage.qml",
            self._summary_view_model,
        )
        self.event_detection_page = QmlPageHost(
            None,
            QML_PAGES_DIR / "EventsPage.qml",
            EventsViewModel(),
        )
        self.preprocessing_page = self.event_detection_page
        self.sync_preview_page = QmlPageHost(
            None,
            QML_PAGES_DIR / "SyncPage.qml",
            SyncViewModel(),
        )
        self.aoi_page = QmlPageHost(
            None,
            QML_PAGES_DIR / "AoiDefinePage.qml",
            AoiDefineViewModel(),
        )
        self.aoi_review_page = QmlPageHost(
            None,
            QML_PAGES_DIR / "AoiReviewPage.qml",
            AoiReviewViewModel(),
        )
        self.aoi_page.enable_deferred_projection(True)
        self.aoi_review_page.enable_deferred_projection(True)
        self.visual_recognition_page = self.aoi_page
        self.external_camera_page = QWidget()
        self.run_monitor_page = QmlPageHost(
            None,
            QML_PAGES_DIR / "RunMonitorPage.qml",
            RunMonitorViewModel(),
        )
        self.epoch_labeling_page = QmlPageHost(
            None,
            QML_PAGES_DIR / "EpochLabelsPage.qml",
            EpochLabelsViewModel(),
        )
        self.gps_epoch_page = QmlPageHost(
            None,
            QML_PAGES_DIR / "GpsEpochPage.qml",
            GpsEpochViewModel(),
        )
        self.epoch_review_page = QmlPageHost(
            None,
            QML_PAGES_DIR / "EpochReviewPage.qml",
            EpochReviewViewModel(),
        )

        self.stack.addWidget(self.summary_page)             # Index 0
        self.stack.addWidget(self.event_detection_page)     # Index 1
        self.stack.addWidget(self.sync_preview_page)        # Index 2
        self.stack.addWidget(self.aoi_page)                 # Index 3
        self.stack.addWidget(self.external_camera_page)     # Index 4
        # Run monitor is the single host for pipeline execution and AOI mapping
        # scope.
        self.stack.addWidget(self.run_monitor_page)         # Index 5
        self.stack.addWidget(self.epoch_labeling_page)      # Index 6
        self.stack.addWidget(self.aoi_review_page)          # Index 7
        self.stack.addWidget(self.gps_epoch_page)           # Index 8
        self.stack.addWidget(self.epoch_review_page)        # Index 9

        self.summary_page.page_requested.connect(self.switch_sub_page)
        self.event_detection_page.scene_recording_selected.connect(self.select_recording)
        self.sync_preview_page.subject_selected.connect(self.select_recording)
        self.sync_preview_page.aoi_navigation_requested.connect(
            lambda: self.switch_sub_page(AnalysisPage.AOI_DEFINE)
        )
        self.sync_preview_page.external_camera_changed.connect(
            self.run_monitor_page.set_external_camera_enabled
        )
        # Bidirectional transition between AOI Define (Page 6) and AOI Mapping Review (Page 7)
        self.aoi_page.review_requested.connect(
            self._show_aoi_review_from_definition
        )
        self.aoi_review_page.define_requested.connect(
            self._show_aoi_definition_from_review
        )
        # GPS Epoch is entered from the Label Epoch header button and returns
        # there; the left navigation keeps highlighting the Epoch entry.
        self.epoch_labeling_page.gps_entry_requested.connect(
            lambda: self.switch_sub_page(AnalysisPage.GPS_EPOCH)
        )
        self.epoch_labeling_page.epoch_review_requested.connect(
            lambda: self.switch_sub_page(AnalysisPage.EPOCH_REVIEW)
        )
        self.gps_epoch_page.back_to_epoch_requested.connect(
            lambda: self.switch_sub_page(AnalysisPage.EPOCH)
        )
        self.gps_epoch_page.epoch_review_requested.connect(
            lambda: self.switch_sub_page(AnalysisPage.EPOCH_REVIEW)
        )
        self.epoch_review_page.back_to_epoch_requested.connect(
            lambda: self.switch_sub_page(AnalysisPage.EPOCH)
        )
        self.epoch_review_page.gps_entry_requested.connect(
            lambda: self.switch_sub_page(AnalysisPage.GPS_EPOCH)
        )

        main_layout.addWidget(self.stack)

    def _show_aoi_review_from_definition(self) -> None:
        """Switch to Review with toggle indicator perfectly synchronized."""
        if hasattr(self.aoi_review_page, "page6_mode_toggle"):
            self.aoi_review_page.page6_mode_toggle.set_mode("review", animated=False)
        self.switch_sub_page(AnalysisPage.AOI_REVIEW)

    def _show_aoi_definition_from_review(self) -> None:
        """Restore AOI Define's selected tab before returning from Review."""
        if hasattr(self.aoi_page, "page6_mode_toggle"):
            self.aoi_page.page6_mode_toggle.set_mode("define", animated=False)
        self.aoi_page.show_aoi_definition()
        self.switch_sub_page(AnalysisPage.AOI_DEFINE)

    def set_recordings(self, recordings: Sequence[Any]) -> None:
        """Propagate unified project recording/eligibility items to all analysis pages."""
        self._recordings = tuple(recordings)
        recording_ids = {
            str(getattr(recording, "recording_id", "") or "").strip()
            for recording in self._recordings
        }
        project_ids = {
            str(getattr(recording, "project_id", "") or "").strip()
            for recording in self._recordings
            if str(getattr(recording, "project_id", "") or "").strip()
        }
        project_id = next(iter(project_ids)) if len(project_ids) == 1 else None
        if (
            not self._recordings
            or (
                self._pending_event_recording_id
                and self._pending_event_recording_id not in recording_ids
            )
            or (
                self._recordings_project_id
                and project_id
                and self._recordings_project_id != project_id
            )
        ):
            self._pending_event_recording_id = None
        self._recordings_project_id = project_id
        if hasattr(self, "summary_page") and self._recordings:
            first = self._recordings[0]
            if hasattr(first, "gaze_rows_total"):
                self.summary_page.set_recordings(self._recordings)
        if hasattr(self, "sync_preview_page"):
            self.sync_preview_page.set_recordings(self._recordings)
        if hasattr(self, "event_detection_page"):
            self.event_detection_page.set_eligibility(list(self._recordings))
        if hasattr(self, "aoi_page") and hasattr(self.aoi_page, "set_recordings"):
            self.aoi_page.set_recordings(self._recordings)
        if hasattr(self, "epoch_labeling_page") and hasattr(self.epoch_labeling_page, "set_recordings"):
            self.epoch_labeling_page.set_recordings(self._recordings)
        if hasattr(self, "gps_epoch_page") and hasattr(self.gps_epoch_page, "set_recordings"):
            self.gps_epoch_page.set_recordings(self._recordings)
        if hasattr(self, "epoch_review_page") and hasattr(self.epoch_review_page, "set_recordings"):
            self.epoch_review_page.set_recordings(self._recordings)

    def set_summary_recordings(self, recordings: Sequence[Any]) -> None:
        """Paint the source-aware Summary projection and sync stage status onto analysis pages."""
        if hasattr(self, "summary_page"):
            self.summary_page.set_summary_recordings(recordings)
        for page_name in (
            "event_detection_page",
            "sync_preview_page",
            "aoi_page",
            "aoi_review_page",
            "epoch_labeling_page",
            "gps_epoch_page",
            "epoch_review_page",
        ):
            page = getattr(self, page_name, None)
            setter = getattr(page, "set_recording_stage_statuses", None)
            if callable(setter):
                setter(recordings)

    def select_recording(self, recording_id: str) -> None:
        """Select a recording across all active analysis pages."""
        target = str(recording_id or "").strip()
        if not target or getattr(self, "_selecting_recording", False):
            return
        self._selecting_recording = True
        try:
            self._selected_recording_id = target
            if hasattr(self, "shared_recording_rail"):
                self.shared_recording_rail.set_current_recording(target)
            if hasattr(self, "event_detection_page"):
                if self.stack.currentIndex() == AnalysisPage.SYNC:
                    # Sync keeps its visible selector/player current while
                    # Event's scene, run catalog, and QA work stay deferred.
                    self._pending_event_recording_id = target
                else:
                    self._pending_event_recording_id = None
                    self.event_detection_page.select_recording(target)
            if hasattr(self, "sync_preview_page"):
                self.sync_preview_page.select_recording(target)
            if hasattr(self, "aoi_page") and hasattr(self.aoi_page, "select_recording"):
                self.aoi_page.select_recording(target)
            if hasattr(self, "epoch_labeling_page") and hasattr(self.epoch_labeling_page, "select_recording"):
                self.epoch_labeling_page.select_recording(target)
            if hasattr(self, "gps_epoch_page") and hasattr(self.gps_epoch_page, "select_recording"):
                self.gps_epoch_page.select_recording(target)
            if hasattr(self, "epoch_review_page") and hasattr(self.epoch_review_page, "select_recording"):
                self.epoch_review_page.select_recording(target)
        finally:
            self._selecting_recording = False

    def _flush_pending_event_selection(self) -> None:
        target = str(self._pending_event_recording_id or "").strip()
        page = getattr(self, "event_detection_page", None)
        select_recording = getattr(page, "select_recording", None)
        if not target or not callable(select_recording):
            return
        self._pending_event_recording_id = None
        was_selecting = bool(getattr(self, "_selecting_recording", False))
        self._selecting_recording = True
        try:
            select_recording(target)
        finally:
            self._selecting_recording = was_selecting

    def update_step_states(self, states: dict[str, StepState]) -> None:
        self.step_states.update({
            name: state if isinstance(state, StepState) else StepState(state)
            for name, state in states.items()
        })
        self.run_monitor_page.update_step_states(self.step_states)

    def _sync_nav_selection(self, index: int) -> None:
        nav = getattr(self, "nav_rail", None) or getattr(self, "secondary_rail", None)
        set_idx = getattr(nav, "set_active_index", None) or getattr(nav, "setCurrentRow", None)
        if callable(set_idx):
            try:
                set_idx(index)
            except Exception:
                pass

    def switch_sub_page(self, index: int, *, force: bool = False) -> None:
        if not (0 <= index < self.stack.count()):
            return
        if index in self._EVENT_CONTEXT_PAGES:
            self._flush_pending_event_selection()
        if index == AnalysisPage.AOI_DEFINE and hasattr(self, "aoi_page"):
            self.aoi_page.flush_deferred_projection()
        elif index == AnalysisPage.AOI_REVIEW and hasattr(self, "aoi_review_page"):
            self.aoi_review_page.flush_deferred_projection()
        if (
            not force
            and self._active_sub_page_index == index
            and self.stack.currentIndex() == index
        ):
            self._sync_nav_selection(index)
            return
        self._active_sub_page_index = index
        if self.stack.currentIndex() != index:
            self.stack.setCurrentIndex(index)
        self._sync_nav_selection(index)
        self.sub_page_changed.emit(index)
