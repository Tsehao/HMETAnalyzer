"""Analysis Workspace Container Page embedding summary and pipeline pages."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QStackedWidget, QVBoxLayout, QWidget

from hmet_analyzer.application.dto.analysis import StepState
from hmet_analyzer.app.pages.analysis.aoi_page import AOIPage
from hmet_analyzer.app.pages.analysis.aoi_review_page import AOIReviewPage
from hmet_analyzer.app.pages.analysis.event_detection_page import EventDetectionPage
from hmet_analyzer.app.pages.analysis.epoch_labeling_page import EpochLabelingPage
from hmet_analyzer.app.pages.analysis.gps_epoch_page import GpsEpochPage
from hmet_analyzer.app.pages.analysis.external_camera_page import ExternalCameraPage
from hmet_analyzer.app.pages.analysis.run_monitor_page import RunMonitorPage
from hmet_analyzer.app.pages.analysis.sync_preview_page import SyncPreviewPage
from hmet_analyzer.app.pages.analysis.summary_page import AnalysisSummaryPage


from hmet_analyzer.app.i18n import LanguageManager, translate


class AnalysisWorkspace(QWidget):
    """Container workspace for the project summary and Analysis pipeline pages."""

    _EVENT_CONTEXT_PAGES = frozenset({1, 3, 6, 7})

    secondary_tabs_changed = Signal()
    sub_page_changed = Signal(int)

    def __init__(
        self,
        parent: QWidget | None = None,
        language_manager: LanguageManager | None = None,
    ) -> None:
        super().__init__(parent)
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

        self.summary_page = AnalysisSummaryPage(language_manager=self._language_manager)
        self.event_detection_page = EventDetectionPage()
        # Compatibility alias: preprocessing and event detection now share
        # one composite page and one navigation entry.
        self.preprocessing_page = self.event_detection_page
        self.sync_preview_page = SyncPreviewPage()
        self.aoi_page = AOIPage()
        self.aoi_review_page = AOIReviewPage()
        self.aoi_page.enable_deferred_projection(True)
        self.aoi_review_page.enable_deferred_projection(True)
        # The former VIS and AOI screens now share one user-facing workspace.
        # Keep this alias temporarily so non-navigation callers can migrate
        # without displaying a second page.
        self.visual_recognition_page = self.aoi_page
        self.external_camera_page = ExternalCameraPage()
        self.run_monitor_page = RunMonitorPage()
        self.epoch_labeling_page = EpochLabelingPage()
        # GPS Epoch shares the Label Epoch contract but is entered from the
        # Epoch page header button, not from the left navigation (the AOI
        # Define -> Review transition uses the same hidden-stack pattern).
        self.gps_epoch_page = GpsEpochPage()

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
        self.stack.addWidget(self.gps_epoch_page)           # Index 8 (no left-nav entry)

        self.summary_page.page_requested.connect(self.switch_sub_page)
        self.event_detection_page.scene_recording_selected.connect(self.select_recording)
        self.sync_preview_page.subject_selected.connect(self.select_recording)
        self.sync_preview_page.external_camera_mapping_requested.connect(
            lambda: self.switch_sub_page(4)
        )
        self.sync_preview_page.aoi_navigation_requested.connect(
            lambda: self.switch_sub_page(3)
        )
        self.sync_preview_page.external_camera_changed.connect(
            self.external_camera_page.set_external_camera_enabled
        )
        self.sync_preview_page.external_camera_changed.connect(
            self.run_monitor_page.set_external_camera_enabled
        )
        self.external_camera_page.back_to_sync_requested.connect(
            lambda: self.switch_sub_page(2)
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
            lambda: self.switch_sub_page(8)
        )
        self.gps_epoch_page.back_to_epoch_requested.connect(
            lambda: self.switch_sub_page(6)
        )

        main_layout.addWidget(self.stack)

    def _show_aoi_review_from_definition(self) -> None:
        """Switch to Review with toggle indicator perfectly synchronized."""
        if hasattr(self.aoi_review_page, "page6_mode_toggle"):
            self.aoi_review_page.page6_mode_toggle.set_mode("review", animated=False)
        self.switch_sub_page(7)

    def _show_aoi_definition_from_review(self) -> None:
        """Restore AOI Define's selected tab before returning from Review."""
        if hasattr(self.aoi_page, "page6_mode_toggle"):
            self.aoi_page.page6_mode_toggle.set_mode("define", animated=False)
        self.aoi_page.show_aoi_definition()
        self.switch_sub_page(3)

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

    def set_summary_recordings(self, recordings: Sequence[Any]) -> None:
        """Paint the source-aware Summary projection without changing other pages."""
        if hasattr(self, "summary_page"):
            self.summary_page.set_summary_recordings(recordings)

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
                if self.stack.currentIndex() == 2:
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

    def get_secondary_tabs_config(self) -> list[tuple[str, str]]:
        """Return (title, state_text) for SecondaryTabRail."""
        lang = self._language_manager.language
        labels = [
            (translate("Project summary", lang), translate("ready", lang)),
            (translate("Event detection", lang), translate(self.step_states.get("event_detection", StepState.READY).value, lang)),
            (translate("Sync & preview", lang), translate(self.step_states.get("sync_preview", StepState.READY).value, lang)),
            (translate("AOI & visual recognition", lang), translate(self.step_states.get("aoi_visual", StepState.NOT_CONFIGURED).value, lang)),
            (translate("External camera", lang), translate(self.step_states.get("external_camera", StepState.NOT_CONFIGURED).value, lang)),
            (translate("Run monitor", lang), translate(self.step_states.get("run_monitor", StepState.READY).value, lang)),
            (translate("Epoch labeling", lang), translate(self.step_states.get("epoch_labeling", StepState.READY).value, lang)),
        ]
        return labels

    def update_step_states(self, states: dict[str, StepState]) -> None:
        self.step_states.update({
            name: state if isinstance(state, StepState) else StepState(state)
            for name, state in states.items()
        })
        self.run_monitor_page.update_step_states(self.step_states)
        self.secondary_tabs_changed.emit()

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
        if index == 3 and hasattr(self, "aoi_page"):
            self.aoi_page.flush_deferred_projection()
        elif index == 7 and hasattr(self, "aoi_review_page"):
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
        self.secondary_tabs_changed.emit()
        self.sub_page_changed.emit(index)
