"""View-model for the QML Sync page (Q5.2), merging SyncPreviewPage + Page10SyncSurface."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import replace
from typing import Any

import os

from PySide6.QtCore import Property, QObject, QTimer, Signal, Slot
from PySide6.QtWidgets import QFileDialog

from hmet_analyzer.app.analysis_source_display import event_run_option, vendor_events_option
from hmet_analyzer.app.viewmodels._base import GUARD_SELECT_RECORDS, PageViewModel
from hmet_analyzer.app.viewmodels._data_manager import request_data_manager
from hmet_analyzer.app.viewmodels.recording_list_model import build_recording_rows
from hmet_analyzer.app.viewmodels.sync_alignment_model import (
    REVIEW_KINDS,
    aligned_external_frame,
    finite_positive,
    frame_map_problem,
    next_trust_review_time,
    sync_trust_segments,
)
from hmet_analyzer.application.dto.sync_preview import (
    AlignmentResultView,
    EventSourceOptionView,
    PlaybackState,
    SyncAlignmentRequestView,
    SyncPreviewSettingsView,
)
from hmet_analyzer.application.services.hardware_profile_service import (
    describe_slow_run_warning,
)
from PySide6.QtCore import QT_TRANSLATE_NOOP

MATCH_WINDOWS_SEC: tuple[float, ...] = (30.0, 60.0, 120.0, -1.0)
_FULL_VIDEO_INDEX = 3
CHECKPOINT_INTERVALS_SEC: tuple[float, ...] = (120.0, 300.0, 600.0)
CHECKPOINT_WINDOWS_SEC: tuple[float, ...] = (15.0, 10.0, 25.0)
MOTION_SIGMAS: tuple[float, ...] = (2.0, 1.5, 2.5)
MAX_OFFSETS_SEC: tuple[float, ...] = (30.0, 60.0, 120.0)
MAPPING_MODES: tuple[str, ...] = (
    "cross_fixation_keyframe_mast3r",
    "keyframe_mast3r",
    "samplewise_mast3r",
    "visual_control_cotracker",
    "legacy_anchor_tracking",
)
_COTRACKER_MODES = frozenset({"visual_control_cotracker", "legacy_anchor_tracking"})
OUTPUT_PROFILES: tuple[str, ...] = ("preview", "results_only", "standard")
# Order matches the Sync page selectors; 384 px and FP16 are the defaults.
MAST3R_INPUT_SIZES: tuple[int, ...] = (256, 384, 512)
MAST3R_PRECISIONS: tuple[str, ...] = ("fp16", "fp32")
# Longer than any recording, so a run without checkpoints matches the whole video.
_WHOLE_VIDEO_WINDOW_SEC = 1_000_000.0
_RANSAC_MIN = 0.010
_RANSAC_MAX = 0.050
_SYNC_SEEK_TIMEOUT_MS = 5_000
_DRIFT_CORRECT_FRAMES = 15
_DRIFT_SETTLED_FRAMES = 5
_NOT_READY_STATES = frozenset(
    {PlaybackState.EMPTY, PlaybackState.LOADING, PlaybackState.ERROR}
)
# Gaze-transfer states are kept as these canonical English values (they are
# compared) and translated only in gazeTransferStateText.
_GAZE_TRANSFER_STATE_TEXT = (
    QT_TRANSLATE_NOOP("SyncViewModel", "Not run"),
    QT_TRANSLATE_NOOP("SyncViewModel", "Running"),
    QT_TRANSLATE_NOOP("SyncViewModel", "Completed"),
    QT_TRANSLATE_NOOP("SyncViewModel", "Failed"),
    QT_TRANSLATE_NOOP("SyncViewModel", "Cancelled"),
    QT_TRANSLATE_NOOP("SyncViewModel", "Unavailable"),
)
_MAPPING_PROGRESS_TEXT = {
    "sync.gaze_transfer_preflight": QT_TRANSLATE_NOOP("SyncViewModel", "Checking the transfer environment…"),
    "sync.gaze_transfer_load_inputs": QT_TRANSLATE_NOOP("SyncViewModel", "Reading gaze, events and timestamps…"),
    "sync.gaze_transfer_temporal_mapping": QT_TRANSLATE_NOOP("SyncViewModel", "Applying the confirmed time map…"),
    "sync.gaze_transfer_model_ready": QT_TRANSLATE_NOOP("SyncViewModel", "Mapping models are ready…"),
    "sync.gaze_transfer_transfer": QT_TRANSLATE_NOOP("SyncViewModel", "Transferring gaze coordinates…"),
    "sync.gaze_transfer_post_fixation": QT_TRANSLATE_NOOP("SyncViewModel", "Post-processing fixation control points…"),
    "sync.gaze_transfer_fixation_only": QT_TRANSLATE_NOOP("SyncViewModel", "Generating fixation-stage samples…"),
    "sync.gaze_transfer_publish": QT_TRANSLATE_NOOP("SyncViewModel", "Publishing the synced external source…"),
    "sync.gaze_transfer_result_table": QT_TRANSLATE_NOOP("SyncViewModel", "Writing the transfer result table…"),
    "sync.gaze_transfer_render_scene": QT_TRANSLATE_NOOP("SyncViewModel", "Rendering the scene overlay video…"),
    "sync.gaze_transfer_render_action": QT_TRANSLATE_NOOP("SyncViewModel", "Rendering the external overlay video…"),
    "sync.gaze_transfer_qa": QT_TRANSLATE_NOOP("SyncViewModel", "Writing the transfer quality report…"),
    "sync.gaze_transfer_completed": QT_TRANSLATE_NOOP("SyncViewModel", "External gaze transfer completed"),
    "sync.gaze_transfer_unavailable": QT_TRANSLATE_NOOP("SyncViewModel", "The mapping environment is unavailable."),
}


def _val(item: Any, key: str, default: Any = None) -> Any:
    if isinstance(item, Mapping):
        return item.get(key, default)
    return getattr(item, key, default)


def _error_text(error: Any) -> str:
    return str(getattr(error, "message", error) or "")


def _index_of(values: tuple[Any, ...], value: Any, default: int = 0) -> int:
    return values.index(value) if value in values else default


class SyncViewModel(PageViewModel):
    """Pure Python + QtCore view-model preserving ``SyncPreviewPage`` + ``Page10SyncSurface``."""

    hold_notifies_when_hidden = True

    # --- Original SyncPreviewPage + Page10SyncSurface signals ---
    external_camera_changed = Signal(bool)
    external_camera_mapping_requested = Signal()
    subject_selected = Signal(str)
    recording_selected = Signal(str)
    play_requested = Signal()
    pause_requested = Signal()
    seek_frame_requested = Signal(int)
    step_frames_requested = Signal(int)
    external_play_requested = Signal()
    external_pause_requested = Signal()
    external_seek_frame_requested = Signal(int)
    external_step_frames_requested = Signal(int)
    speed_changed = Signal(float)
    gaze_overlay_changed = Signal(bool)
    mapping_requested = Signal()
    batch_mapping_requested = Signal(object)
    mapping_cancel_requested = Signal()
    MAPPING_CANCEL_SLOW_MS = 10_000
    alignment_requested = Signal(object)
    alignment_cancel_requested = Signal()
    batch_alignment_requested = Signal(object, object)
    alignment_confirmed = Signal(object)
    alignment_batch_finished = Signal(object)
    save_dataset_requested = Signal()
    event_run_selected = Signal(object)
    event_source_selected = Signal(object)
    settings_changed = Signal(object)
    retry_requested = Signal()
    aoi_navigation_requested = Signal()
    source_identity_verification_requested = Signal()
    source_identity_verification_cancel_requested = Signal()

    # --- Deep-access replacement signal (§4.3) ---
    refresh_subjects_requested = Signal()
    # A hand-picked external video for the selected recording ("" removes it).
    external_video_link_requested = Signal(str)

    # --- QML notify signals ---
    recordingsChanged = Signal()
    playbackChanged = Signal()
    frameChanged = Signal()
    runsChanged = Signal()
    alignmentChanged = Signal()
    mappingChanged = Signal()
    overlayChanged = Signal()
    trustChanged = Signal()
    statusChanged = Signal()
    stepChanged = Signal()
    capabilityChanged = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._errors: dict[str, str] = {"task": "", "video": "", "overlay": ""}
        self._scene_video_item: Any = None
        self._external_video_item: Any = None
        self._external_link_busy = False
        self._last_external_video_dir = ""
        self._last_scene_presentation: Any = None
        self._last_external_presentation: Any = None

        self._recordings: list[dict[str, Any]] = []
        self._selected_recording_id = ""
        self._selected_recording_index = -1
        self._checked_indexes: list[int] = []
        self._checked_recording_ids: set[str] = set()
        self._alignment_run_ids: tuple[str, ...] = ()

        self._source: Any = None
        self._sync_pair: Any = None
        self._external_videos_by_recording: dict[str, Any] = {}
        self._mapping_runs_by_recording: dict[str, Any] = {}
        self._sync_statuses: dict[str, Any] = {}
        self._stage_summary_by_recording: dict[str, dict[str, Any]] = {}
        self._event_ready_by_recording: dict[str, bool] = {}
        self._event_runs: list[Any] = []
        self._event_sources: tuple[Any, ...] = ()
        self._event_sources_recording_id: str | None = None
        self._selected_event_source_index = -1
        self._settings = SyncPreviewSettingsView()

        self._total_frames = 0
        self._fps = 30.0
        self._duration_s = 0.0
        self._current_frame = 0
        self._current_time_s = 0.0
        self._external_frame = 0
        self._external_total_frames = 0
        self._playback_state = PlaybackState.EMPTY
        self._external_playback_state = PlaybackState.EMPTY
        self._playback_rate = 1.0

        self._lock_sync = True
        self._sync_lock_active = False
        self._sync_start_pending = False
        self._sync_correcting = False
        self._sync_target_scene_frame: int | None = None
        self._sync_target_external_frame: int | None = None
        self._sync_scene_seek_pending = False
        self._sync_external_seek_pending = False
        self._sync_seek_timeout = QTimer(self)
        self._sync_seek_timeout.setSingleShot(True)
        self._sync_seek_timeout.setInterval(_SYNC_SEEK_TIMEOUT_MS)
        self._sync_seek_timeout.timeout.connect(self._on_sync_seek_timeout)

        self._alignment_running = False
        self._alignment_cancelling = False
        self._alignment_stage = ""
        self._alignment_confirming = False
        self._alignments_by_recording: dict[str, Any] = {}
        self._confirmed_alignments: dict[str, Any] = {}
        self._calculated_display_frames: tuple[int, int] | None = None
        self._scene_start_frame = 0
        self._external_start_frame = 0
        self._alignment_state = "none"
        self._alignment_problem = ""
        self._alignment_confidence = 0.0
        self._alignment_confidence_known = False
        self._alignment_result_text = self.tr("Not aligned yet")
        self._time_offset_text = "—"
        self._match_range_index = _FULL_VIDEO_INDEX
        self._drift_compensation = True
        self._checkpoint_interval_index = 0
        self._checkpoint_window_index = 0
        self._motion_sigma_index = 0
        self._max_offset_index = 0

        self._mapping_running = False
        self._mapping_cancelling = False
        self._mapping_cancel_timer = QTimer(self)
        self._mapping_cancel_timer.setSingleShot(True)
        self._mapping_cancel_timer.setInterval(self.MAPPING_CANCEL_SLOW_MS)
        self._mapping_cancel_timer.timeout.connect(self._on_mapping_cancel_slow)
        self._mapping_progress = 0.0
        self._has_mapping = False
        self._has_analysis_source = False
        self._dataset_saving = False
        self._gaze_transfer_state: Any = None
        self._gaze_transfer_state_text = "Not run"
        self._dataset_materialized_text = ""
        self._status_text = self.tr("Select a recording with an external video")
        self._task_progress = -1.0

        self._trust_segments: list[dict[str, Any]] = []

        # Workflow: 1 time alignment, 2 gaze mapping.
        self._active_step = 1
        self._step_collapsed = False
        self._advance_after_confirm = False
        # Recordings mapped in this session whose analysis source is still to
        # be built; the source is created without a manual click.
        self._auto_source_ids: set[str] = set()
        self._mapping_requested_ids: set[str] = set()
        self._mapping_skipped: tuple[str, ...] = ()

        # Adaptive hardware slow-run guard
        self._adaptive_profile: Any = None
        self._adaptive_tier = "full"
        self._hardware_slow_warning = False
        self._slow_warning_open = False
        self._slow_warning_title = ""
        self._slow_warning_message = ""

    @property
    def page10_surface(self) -> SyncViewModel:
        return self

    @Slot(QObject)
    def attach_scene_video_item(self, item: QObject | None) -> None:
        self._scene_video_item = item
        self._paint_scene()

    @Slot(QObject)
    def attach_external_video_item(self, item: QObject | None) -> None:
        self._external_video_item = item
        self._paint_external()

    # ------------------------------------------------------------------
    # Contract methods (union of SyncPreviewPage + Page10SyncSurface)
    # ------------------------------------------------------------------
    def resizeEvent(self, *_args: Any) -> None:  # noqa: N802
        pass

    def eventFilter(self, *_args: Any) -> bool:  # noqa: N802
        return False

    # --- Messages, kept per source: one success never hides another problem ---
    def _set_source_error(self, source: str, message: Any) -> None:
        self._errors[source] = _error_text(message) if message else ""
        super().set_error(next((text for text in self._errors.values() if text), ""))

    def set_error(self, message: Any) -> None:
        """Set the alignment, mapping or dataset message; an empty one clears it."""
        self._set_source_error("task", message)

    def forget_sync_results(self, recording_id: str, *, alignment_deleted: bool) -> None:
        """Drop deleted results; the controller reads what is left."""
        rec_id = str(recording_id or "")
        if alignment_deleted:
            self._alignments_by_recording.pop(rec_id, None)
            self._confirmed_alignments.pop(rec_id, None)
        else:
            self._auto_source_ids.discard(rec_id)
            if rec_id in self._sync_statuses:
                self._sync_statuses[rec_id] = {**self._sync_statuses[rec_id], "has_mapping": False}
        if rec_id == self._selected_recording_id:
            self.clear_error()
            if not alignment_deleted and not self._mapping_running:
                self._has_mapping = False
                self._has_analysis_source = False
                self._gaze_transfer_state = None
                self._gaze_transfer_state_text = "Not run"
                self._paint_external()
            if not self._alignment_running:
                self._render_active_alignment()
                if self._alignment_state == "none":
                    self._set_status(self.tr("Both videos are ready. Run time alignment."))
        self._apply_sync_status_rows()
        self._emit_run_scope_changed()

    def select_recording(self, recording_id: str | None) -> None:
        target = str(recording_id or "")
        if target:
            if target != self._selected_recording_id:
                for source in tuple(self._errors):
                    self._set_source_error(source, "")
            self._selected_recording_id = target
            self._sync_selected_index()
            self._emit_run_scope_changed()

    def selected_recording_ids(self) -> tuple[str, ...]:
        """Only checked recordings run; the highlighted row is just the preview."""
        return tuple(
            row["id"] for row in self._recordings if row["id"] in self._checked_recording_ids
        )

    def set_selected_recording_ids(self, recording_ids: Iterable[str]) -> None:
        self._checked_recording_ids = {str(x) for x in (recording_ids or ()) if x}
        self._sync_checked_indexes()
        self._emit_run_scope_changed()

    def _sync_checked_indexes(self) -> None:
        """Rows can be reordered by a refresh; the recording id owns the check."""
        known = {row["id"] for row in self._recordings}
        self._checked_recording_ids &= known
        self._checked_indexes = [
            i for i, row in enumerate(self._recordings) if row["id"] in self._checked_recording_ids
        ]

    def _emit_run_scope_changed(self) -> None:
        if self._checked_recording_ids or not self._recordings:
            self._set_selection_hint(False)
        self.recordingsChanged.emit()
        self.alignmentChanged.emit()
        self.mappingChanged.emit()
        self._keep_step_valid()

    def mapping_target_ids(self) -> tuple[str, ...]:
        """Checked recordings that have a confirmed alignment."""
        return tuple(
            rec_id for rec_id in self.selected_recording_ids() if rec_id in self._confirmed_alignments
        )

    def _mapping_skipped_ids(self) -> tuple[str, ...]:
        return tuple(
            rec_id
            for rec_id in self.selected_recording_ids()
            if rec_id not in self._confirmed_alignments
        )

    def _names_text(self, recording_ids: tuple[str, ...]) -> str:
        names = [self._recording_label(rec_id) for rec_id in recording_ids[:2]]
        extra = len(recording_ids) - len(names)
        return ", ".join(names) + (f" +{extra}" if extra > 0 else "")

    def _open_step(self, step: int) -> None:
        if (self._active_step, self._step_collapsed) != (step, False):
            self._active_step = step
            self._step_collapsed = False
            self.stepChanged.emit()

    def _keep_step_valid(self) -> None:
        if self._active_step == 2 and not self._mapping_running and not self.mappingStepUnlocked:
            self._open_step(1)

    def page_entered(self) -> None:
        """Every visit starts at time alignment unless mapping is running."""
        self._open_step(2 if self._mapping_running else 1)
        self._keep_step_valid()

    def _recording_label(self, recording_id: str) -> str:
        return next(
            (str(row["name"]) for row in self._recordings if row["id"] == recording_id),
            recording_id,
        )

    def set_recordings(
        self,
        recordings: Iterable[Any],
        selected_recording_id: str | None = None,
    ) -> None:
        items = list(recordings or ())
        for item in items:
            rec_id = str(_val(item, "recording_id") or _val(item, "id") or "")
            if not rec_id:
                continue
            ev_avail = _val(item, "event_run_available")
            if ev_avail is not None:
                self._event_ready_by_recording[rec_id] = bool(ev_avail)
            if _val(item, "has_external_video") is not None:
                sync_transfer = _val(item, "sync_transfer_available")
                self._sync_statuses[rec_id] = {
                    "has_external": bool(_val(item, "has_external_video")),
                    "has_mapping": bool(
                        sync_transfer
                        if sync_transfer is not None
                        else _val(item, "mapping_available", False)
                    ),
                }
            if any(
                _val(item, k) is not None
                for k in ("event_run_count", "native_events_available", "available_source_count", "external_video_status")
            ):
                self._stage_summary_by_recording[rec_id] = {
                    "event_run_count": int(_val(item, "event_run_count") or 0),
                    "native_events_available": bool(_val(item, "native_events_available")),
                    "available_source_count": int(_val(item, "available_source_count") or 0),
                    "external_video_status": str(_val(item, "external_video_status") or ""),
                }
        self._recordings = build_recording_rows(
            items,
            line_builder=lambda r: str(
                _val(r, "sync_summary") or _val(r, "line") or _val(r, "status_text") or ""
            ),
            status_builder=lambda r: str(
                _val(r, "sync_status") or _val(r, "status") or "none"
            ),
        )
        self._apply_sync_status_rows()
        if selected_recording_id is not None:
            self._selected_recording_id = str(selected_recording_id or "")
        elif not self._selected_recording_id and self._recordings:
            self._selected_recording_id = self._recordings[0]["id"]
        self._sync_checked_indexes()
        self._sync_selected_index()
        self._emit_run_scope_changed()

    def set_recording_stage_statuses(self, summary_recordings: Iterable[Any]) -> None:
        """Update per-recording Eye-Event and External-Video status from Summary rows."""
        items = list(summary_recordings or ())
        if not items:
            self._stage_summary_by_recording.clear()
            self._apply_sync_status_rows()
            self.recordingsChanged.emit()
            return
        for item in items:
            rec_id = str(_val(item, "recording_id") or _val(item, "id") or "").strip()
            if not rec_id:
                continue
            ext_st = str(_val(item, "external_video_status") or "").strip().lower()
            avail_sources = int(_val(item, "available_source_count") or 0)
            self._stage_summary_by_recording[rec_id] = {
                "event_run_count": int(_val(item, "event_run_count") or 0),
                "native_events_available": bool(_val(item, "native_events_available")),
                "available_source_count": avail_sources,
                "external_video_status": ext_st,
            }
            if rec_id not in self._sync_statuses:
                self._sync_statuses[rec_id] = {
                    "has_external": ext_st == "detected",
                    "has_mapping": avail_sources > 1,
                }
            elif avail_sources > 1:
                self._sync_statuses[rec_id] = {
                    **dict(self._sync_statuses[rec_id]),
                    "has_external": True if ext_st == "detected" else bool(self._sync_statuses[rec_id].get("has_external")),
                    "has_mapping": True,
                }
        self._apply_sync_status_rows()
        self.recordingsChanged.emit()

    def _apply_sync_status_rows(self) -> None:
        for row in self._recordings:
            rec_id = row["id"]
            status = self._sync_statuses.get(rec_id)
            summary = self._stage_summary_by_recording.get(rec_id)
            if not isinstance(status, Mapping) and not isinstance(summary, Mapping):
                continue
            status_map = status if isinstance(status, Mapping) else {}
            summary_map = summary if isinstance(summary, Mapping) else {}
            has_ext = bool(status_map.get("has_external")) or (
                str(summary_map.get("external_video_status") or "").strip().lower() == "detected"
            )
            has_mapping = bool(status_map.get("has_mapping")) or (
                int(summary_map.get("available_source_count") or 0) > 1
            )
            has_events = bool(
                int(summary_map.get("event_run_count") or 0) > 0
                or summary_map.get("native_events_available")
                or self._event_ready_by_recording.get(rec_id)
            )
            if has_mapping:
                row["line"] = self.tr("Ext synced")
                row["status"] = "done"
                row["detail"] = self.tr("External video synced & gaze transferred") + (self.tr(" · Eye events ready") if has_events else "")
            elif rec_id in self._confirmed_alignments:
                row["line"] = self.tr("Aligned · ready")
                row["status"] = "ready"
                row["detail"] = self.tr("Time alignment confirmed · Ready for gaze transfer")
            elif has_ext:
                if has_events:
                    row["line"] = self.tr("Ext + Events")
                    row["status"] = "ready"
                    row["detail"] = self.tr("External video detected · Eye events ready for sync")
                else:
                    row["line"] = self.tr("Ext video")
                    row["status"] = "none"
                    row["detail"] = self.tr("External video detected · Run time alignment")
            else:
                row["line"] = self.tr("No ext video")
                row["status"] = "attention"
                row["detail"] = self.tr("No external video detected") + (self.tr(" · Eye events ready") if has_events else "")

    def set_source(self, source: Any) -> None:
        self._clear_sync_pending()
        self._sync_lock_active = False
        self._source = source
        self._last_scene_presentation = None
        self._current_frame = 0
        self._current_time_s = 0.0
        if source is not None:
            self._total_frames = max(0, int(getattr(source, "total_frames", 0) or 0))
            fps = float(getattr(source, "fps", 0.0) or 0.0)
            self._fps = fps if fps > 0 else 30.0
            dur_us = int(getattr(source, "duration_us", 0) or 0)
            self._duration_s = dur_us / 1_000_000.0 if dur_us > 0 else (self._total_frames / self._fps if self._total_frames else 0.0)
            rec_id = str(getattr(source, "recording_id", "") or "")
            if rec_id:
                self.select_recording(rec_id)
            # A frozen batch keeps running while the user browses recordings.
            task_active = self._alignment_running or self._mapping_running
            self._dataset_saving = False
            self._has_mapping = False
            self._has_analysis_source = False
            if not task_active:
                self._gaze_transfer_state = None
                self._gaze_transfer_state_text = "Not run"
                self._task_progress = -1.0
            if self._event_sources_recording_id != rec_id:
                self._event_sources = ()
                self._event_sources_recording_id = None
                self._selected_event_source_index = -1
                self.runsChanged.emit()
            self._render_active_alignment()
            pair = self._sync_pair
            if pair is not None and str(getattr(pair, "recording_id", "")) == rec_id:
                self._apply_sync_pair(pair)
        else:
            self._total_frames = 0
            self._duration_s = 0.0
        self._rebuild_trust_segments()
        self.frameChanged.emit()
        self.mappingChanged.emit()

    def set_sync_pair(self, sync_pair: Any) -> None:
        self._clear_sync_pending()
        self._sync_lock_active = False
        self._sync_pair = sync_pair
        self._last_external_presentation = None
        self._external_frame = 0
        self._apply_sync_pair(sync_pair)
        self._rebuild_trust_segments()
        self.alignmentChanged.emit()
        self.mappingChanged.emit()
        self.frameChanged.emit()

    def _action(self) -> Any:
        return getattr(self._sync_pair, "action", None)

    def _pair_ready(self) -> bool:
        return bool(
            self._action() is not None
            and getattr(self._sync_pair, "availability", "") == "available"
        )

    def _apply_sync_pair(self, pair: Any) -> None:
        if pair is None:
            self._external_total_frames = 0
            return
        action = getattr(pair, "action", None)
        self._external_total_frames = max(0, int(getattr(action, "total_frames", 0) or 0))
        self._has_mapping = bool(getattr(pair, "has_mapping", self._has_mapping))
        self._has_analysis_source = bool(getattr(pair, "has_analysis_source", self._has_analysis_source))
        if not self._mapping_running and self._gaze_transfer_state is None:
            self._gaze_transfer_state_text = (
                "Completed"
                if (self._has_mapping or self._has_analysis_source)
                else "Not run"
            )
        rec_id = str(getattr(pair, "recording_id", "") or "")
        if rec_id:
            self._external_videos_by_recording[rec_id] = self._pair_ready()
            status = dict(self._sync_statuses.get(rec_id) or {})
            status.update(has_external=self._pair_ready(), has_mapping=self._has_mapping)
            self._sync_statuses[rec_id] = status
            self._apply_sync_status_rows()
            self.recordingsChanged.emit()
        if not self._alignment_running:
            self._render_active_alignment()
        if not self._pair_ready():
            if not self._alignment_running:
                self._set_status(str(getattr(pair, "unavailable_reason", "") or self.tr("External video not found")))
        elif self._alignment_state == "none":
            if self._has_analysis_source:
                self._set_status(self.tr("External analysis source is ready"))
            elif self._has_mapping:
                self._set_status(self.tr("External gaze transfer completed"))
            else:
                self._set_status(self.tr("Both videos are ready. Run time alignment."))

    def set_external_videos_by_recording(self, mapping: Mapping[str, Any]) -> None:
        self._external_videos_by_recording = dict(mapping or {})
        self.recordingsChanged.emit()

    def set_mapping_runs_by_recording(self, mapping: Mapping[str, Any]) -> None:
        self._mapping_runs_by_recording = dict(mapping or {})
        self.mappingChanged.emit()

    def set_sync_statuses(self, statuses: Mapping[str, Any]) -> None:
        self._sync_statuses = dict(statuses or {})
        self._apply_sync_status_rows()
        self.recordingsChanged.emit()

    def set_event_runs(self, runs: Iterable[Any], selected_id: str | None = None) -> None:
        self._event_runs = list(runs or ())
        if selected_id is not None:
            self._settings = replace(self._settings, selected_event_run_id=str(selected_id))
        self.runsChanged.emit()

    def set_event_sources(self, sources: Iterable[Any], recording_id: str | None = None) -> None:
        self._event_sources = tuple(sources or ())
        self._event_sources_recording_id = (
            str(recording_id or self._selected_recording_id or "").strip() or None
        )
        self._restore_event_source_selection()
        self.runsChanged.emit()
        self.mappingChanged.emit()

    def _restore_event_source_selection(self) -> None:
        settings = self._settings
        index = next(
            (
                i
                for i, source in enumerate(self._event_sources)
                if _val(source, "source_kind") == settings.selected_event_source_kind
                and _val(source, "source_id") == settings.selected_event_source_id
            ),
            -1,
        )
        if index < 0 and settings.selected_event_run_id:
            index = next(
                (
                    i
                    for i, source in enumerate(self._event_sources)
                    if _val(source, "event_run_id") == settings.selected_event_run_id
                ),
                -1,
            )
        self._selected_event_source_index = (
            index if index >= 0 else (0 if self._event_sources else -1)
        )

    def _selected_event_source(self) -> Any:
        if (
            self._event_sources_recording_id
            and self._event_sources_recording_id != self._selected_recording_id
        ):
            return None
        index = self._selected_event_source_index
        return self._event_sources[index] if 0 <= index < len(self._event_sources) else None

    # --- Frames and overlays ------------------------------------------
    @staticmethod
    def _sample_point(sample: Any) -> tuple[float, float, bool] | None:
        x, y = getattr(sample, "gaze_x", None), getattr(sample, "gaze_y", None)
        if x is None or y is None:
            return None
        try:
            return (float(x), float(y), bool(getattr(sample, "gaze_valid", True)))
        except (TypeError, ValueError):
            return None

    def _overlays_for(self, presentation: Any) -> dict[str, Any]:
        overlays: dict[str, Any] = {}
        sample = getattr(presentation, "primary_sample", None)
        gaze = self._sample_point(sample) if sample is not None else getattr(presentation, "gaze", None)
        if self._settings.gaze_overlay_enabled and gaze is not None:
            overlays["gaze"] = gaze
            if bool(getattr(sample, "manual_review_required", False)):
                overlays["gaze_manual_review_required"] = True
        if self._settings.gaze_trail_enabled:
            samples = getattr(presentation, "trail_samples", None)
            if samples is not None:
                trail = [point for point in map(self._sample_point, samples) if point is not None]
            else:
                trail = list(getattr(presentation, "gaze_trail", None) or ())
            if trail:
                overlays["gaze_trail"] = trail
        return overlays

    def _paint_scene(self) -> None:
        presentation = self._last_scene_presentation
        if self._scene_video_item is None or presentation is None:
            return
        self._scene_video_item.set_frame(presentation.frame)
        self._scene_video_item.set_overlays(self._overlays_for(presentation))

    def _paint_external(self) -> None:
        presentation = self._last_external_presentation
        if self._external_video_item is None or presentation is None:
            return
        self._external_video_item.set_frame(presentation.frame)
        self._external_video_item.set_overlays(
            self._overlays_for(presentation) if self._external_gaze_available() else {}
        )

    def _external_gaze_available(self) -> bool:
        state = self._gaze_transfer_state
        if (
            state is not None
            and getattr(state, "alignment_accepted", False)
            and getattr(state, "external_gaze_available", False)
            and getattr(state, "status", "") == "completed"
        ):
            return True
        return self._active_confirmed_alignment() is not None

    def set_presentation(self, presentation: Any) -> None:
        frame = getattr(presentation, "frame", None)
        if frame is None:
            return
        self._last_scene_presentation = presentation
        frame_index = max(0, int(getattr(frame, "frame_index", 0)))
        self._current_frame = frame_index
        time_us = getattr(presentation, "frame_time_us", None)
        self._current_time_s = (
            float(time_us) / 1_000_000.0
            if time_us is not None
            else frame_index / max(1.0, self._fps)
        )
        self._paint_scene()
        self.frameChanged.emit()
        self._maybe_start_sync_playback()
        self._correct_external_drift(frame_index)

    def set_external_presentation(self, presentation: Any) -> None:
        frame = getattr(presentation, "frame", None)
        if frame is None:
            return
        self._set_source_error("video", "")
        self._last_external_presentation = presentation
        self._external_frame = max(0, int(getattr(frame, "frame_index", 0)))
        self._paint_external()
        self.frameChanged.emit()
        self._maybe_start_sync_playback()

    def set_playback_state(self, state: Any) -> None:
        self._playback_state = self._parse_state(state)
        self.playbackChanged.emit()
        self._maybe_start_sync_playback()

    def set_external_playback_state(self, state: Any) -> None:
        self._external_playback_state = self._parse_state(state)
        self.playbackChanged.emit()
        self._maybe_start_sync_playback()

    @staticmethod
    def _parse_state(state: Any) -> PlaybackState:
        value = getattr(state, "value", state)
        try:
            return PlaybackState(str(value).lower())
        except ValueError:
            return PlaybackState.EMPTY

    # --- Synchronized playback ----------------------------------------
    def _current_alignment_for_playback(self) -> Any:
        rec_id = str(getattr(self._sync_pair, "recording_id", "") or self._selected_recording_id)
        return self._confirmed_alignments.get(rec_id) or self._alignments_by_recording.get(rec_id)

    def _aligned_external_frame(self, scene_frame: int) -> int | None:
        action = self._action()
        frame = aligned_external_frame(
            self._current_alignment_for_playback(), scene_frame, self._source, action
        )
        if frame is None:
            return None
        total = max(0, int(getattr(action, "total_frames", 0) or 0))
        return min(max(0, frame), total - 1) if total else max(0, frame)

    def _begin_sync_playback(self) -> bool:
        """Seek external to the frame aligned with the scene, then play both."""
        if (
            not self._pair_ready()
            or self._playback_state in _NOT_READY_STATES
            or self._external_playback_state in _NOT_READY_STATES
        ):
            return False
        scene_frame = max(0, self._current_frame)
        if self._total_frames:
            scene_frame = min(scene_frame, self._total_frames - 1)
        action_frame = self._aligned_external_frame(scene_frame)
        if action_frame is None:
            return False
        self._clear_sync_pending()
        self._sync_lock_active = True
        self.playbackChanged.emit()
        self._sync_start_pending = True
        self._sync_target_scene_frame = scene_frame
        self._sync_target_external_frame = action_frame
        if self._external_playback_state == PlaybackState.PLAYING:
            self.external_pause_requested.emit()
        self._sync_external_seek_pending = self._external_frame != action_frame
        if self._sync_external_seek_pending:
            self.external_seek_frame_requested.emit(action_frame)
        self._set_status(self.tr("Aligning scene frame {scene_frame} to external frame {action_frame}…").format(scene_frame=scene_frame, action_frame=action_frame))
        self._maybe_start_sync_playback()
        if self._sync_start_pending:
            self._sync_seek_timeout.start()
        return True

    def _maybe_start_sync_playback(self) -> None:
        if not self._sync_start_pending:
            return
        blocked = _NOT_READY_STATES | {PlaybackState.SEEKING}
        if self._playback_state in blocked or self._external_playback_state in blocked:
            return
        target = self._sync_target_external_frame
        if target is None:
            self._clear_sync_pending()
            return
        if self._sync_external_seek_pending and abs(self._external_frame - target) > 1:
            return
        self._clear_sync_pending()
        self._set_status(self.tr("Synchronized playback"))
        self.play_requested.emit()
        self.external_play_requested.emit()

    def _correct_external_drift(self, scene_frame: int) -> None:
        if not (
            self._sync_lock_active
            and not self._sync_start_pending
            and self._playback_state == PlaybackState.PLAYING
            and self._external_playback_state == PlaybackState.PLAYING
        ):
            return
        expected = self._aligned_external_frame(scene_frame)
        if expected is None:
            return
        drift = abs(expected - self._external_frame)
        if drift >= _DRIFT_CORRECT_FRAMES and not self._sync_correcting:
            self._sync_correcting = True
            self.external_seek_frame_requested.emit(expected)
        elif drift < _DRIFT_SETTLED_FRAMES:
            self._sync_correcting = False

    def _clear_sync_pending(self) -> None:
        self._sync_start_pending = False
        self._sync_correcting = False
        self._sync_target_scene_frame = None
        self._sync_target_external_frame = None
        self._sync_scene_seek_pending = False
        self._sync_external_seek_pending = False
        self._sync_seek_timeout.stop()

    def _on_sync_seek_timeout(self) -> None:
        if self._sync_start_pending:
            self._clear_sync_pending()
            self._sync_lock_active = False
            self.playbackChanged.emit()
            self._set_status(self.tr("Synchronized seek timed out. Check that both videos are readable."))

    def _stop_dual_playback(self) -> None:
        """Pause both streams before a manual seek or step."""
        if not self._sync_lock_active:
            return
        self._sync_lock_active = False
        self._clear_sync_pending()
        self.pause_requested.emit()
        self.external_pause_requested.emit()
        self.playbackChanged.emit()

    def _seek_external_to_scene(self, scene_frame: int) -> None:
        if not self._lock_sync:
            return
        target = self._aligned_external_frame(scene_frame)
        if target is not None:
            self.external_seek_frame_requested.emit(target)

    # --- Settings and task state ---------------------------------------
    def set_gaze_transfer_state(self, state: Any) -> None:
        self._set_source_error("overlay", "")
        self._gaze_transfer_state = state
        if state is None:
            self._gaze_transfer_state_text = "Not run"
        elif isinstance(state, str):
            self._gaze_transfer_state_text = state
        else:
            status = str(getattr(state, "status", "") or "")
            if status == "completed" and getattr(state, "external_gaze_available", False):
                self._has_mapping = True
                self._gaze_transfer_state_text = "Completed"
                if self._selected_recording_id in self._auto_source_ids:
                    QTimer.singleShot(0, self._maybe_auto_create_source)
            else:
                self._gaze_transfer_state_text = (
                    str(getattr(state, "status_text", "") or status or "Unavailable").capitalize()
                )
        self._paint_external()
        self.mappingChanged.emit()

    def _maybe_auto_create_source(self) -> None:
        """Build the analysis source for a recording that was just mapped."""
        rec_id = self._selected_recording_id
        if rec_id not in self._auto_source_ids or self._mapping_running:
            return
        if not self.canCreateSource:
            return
        self._auto_source_ids.discard(rec_id)
        self.createFullExternalSource()

    def set_external_error(self, message: Any) -> None:
        # A video frame that arrives later says nothing about the gaze overlay.
        overlay = getattr(message, "code", "") == "EXTERNAL_GAZE_LOAD_FAILED"
        self._set_source_error("overlay" if overlay else "video", message)

    def set_settings(self, settings: Any) -> None:
        if settings is None:
            return
        self._settings = settings
        self._restore_event_source_selection()
        self._paint_scene()
        self._paint_external()
        self.overlayChanged.emit()
        self.mappingChanged.emit()
        self.runsChanged.emit()

    def _update_settings(self, **changes: Any) -> None:
        self._settings = replace(self._settings, **changes)
        self.settings_changed.emit(self._settings)
        self.mappingChanged.emit()

    def set_mapping_started(self, *_args: Any) -> None:
        self.clear_error()
        self._mapping_running = True
        self._mapping_cancelling = False
        self._mapping_progress = 0.0
        self._task_progress = 0.0
        self._gaze_transfer_state = None
        self._gaze_transfer_state_text = "Running"
        self._set_status(self.tr("Running spatial gaze transfer…"))
        self.mappingChanged.emit()

    def set_mapping_progress(self, progress: Any) -> None:
        if not self._mapping_running:
            return
        pct = getattr(progress, "percent", None)
        self._mapping_progress = float(pct) / 100.0 if pct is not None else float(getattr(progress, "fraction", 0.0) or 0.0)
        self._task_progress = self._mapping_progress
        message = str(getattr(progress, "message", "") or "")
        prefix = ""
        if message.startswith("[") and "] " in message:
            # Batch progress is "[index/total recording_id] message_code".
            head, message = message.split("] ", 1)
            prefix = head + "] "
            for rec_id in self.selected_recording_ids():
                prefix = prefix.replace(rec_id, self._recording_label(rec_id))
        text = self.tr(
            _MAPPING_PROGRESS_TEXT.get(
                message, message or str(getattr(progress, "stage", "") or "Running…")
            )
        )
        if not self._mapping_cancelling:  # Late progress must not hide the cancel message.
            self._set_status(f"{prefix}{text} · {self._mapping_progress * 100.0:.0f}%")
        self.mappingChanged.emit()

    def _on_mapping_cancel_slow(self) -> None:
        if self._mapping_running and self._mapping_cancelling:
            self._set_status(self.tr(
                "Still cancelling: the current step has not returned. Loading a model can take a minute; "
                "a slow or disconnected drive can also cause this. You can keep waiting or close the app."
            ))

    def set_mapping_finished(self, result: Any = None) -> None:
        self._mapping_running = False
        self._mapping_cancelling = False
        self._mapping_progress = 1.0
        self._task_progress = -1.0
        status = str(getattr(result, "status", "completed") or "").lower()
        rec_id = str(getattr(result, "recording_id", "") or self._selected_recording_id)
        is_current = rec_id == self._selected_recording_id
        if is_current and getattr(result, "external_gaze_available", None) is not None:
            self.set_gaze_transfer_state(result)
        if status == "completed":
            if is_current:
                self.clear_error()
                self._has_mapping = True
                self._gaze_transfer_state_text = "Completed"
            if rec_id in self._mapping_requested_ids:
                self._mapping_requested_ids.discard(rec_id)
                self._auto_source_ids.add(rec_id)
                QTimer.singleShot(0, self._maybe_auto_create_source)
            if rec_id:
                entry = dict(self._sync_statuses.get(rec_id) or {"has_external": True})
                entry["has_mapping"] = True
                self._sync_statuses[rec_id] = entry
                self._apply_sync_status_rows()
                self.recordingsChanged.emit()
            suffix = (
                self.tr(" · skipped (not aligned): {value}").format(value=self._names_text(self._mapping_skipped))
                if self._mapping_skipped
                else ""
            )
            self._set_status(self.tr("External gaze transfer completed{suffix}").format(suffix=suffix))
        elif status == "cancelled":
            self._set_status(self.tr("Mapping cancelled"))
        else:
            reason = getattr(result, "unavailable_reason", None) or status or self.tr("unknown reason")
            self._gaze_transfer_state_text = "Failed"
            self._set_status(self.tr("Mapping failed: {reason}").format(reason=reason))
        self.mappingChanged.emit()

    def set_mapping_error(self, message: Any = None) -> None:
        self._mapping_running = False
        self._mapping_cancelling = False
        self._task_progress = -1.0
        if not self._has_analysis_source:
            self._has_mapping = False
        self._gaze_transfer_state = None
        self._gaze_transfer_state_text = "Failed"
        if message:
            text = _error_text(message)
            self.set_error(text)
            self._set_status(self.tr("Mapping failed: {text}").format(text=text))
        self.mappingChanged.emit()

    def set_mapping_cancelled(self, *_args: Any) -> None:
        self._mapping_running = False
        self._mapping_cancelling = False
        self._task_progress = -1.0
        if not self._has_analysis_source and self._gaze_transfer_state is None:
            self._has_mapping = False
        self._gaze_transfer_state_text = "Cancelled"
        self._set_status(self.tr("Mapping cancelled"))
        self.mappingChanged.emit()

    def set_dataset_save_error(self, message: Any = None) -> None:
        self._dataset_saving = False
        self._task_progress = -1.0
        if message:
            text = _error_text(message)
            self.set_error(text)
            self._set_status(self.tr("Could not create the analysis source: {text}").format(text=text))
        self.mappingChanged.emit()

    def set_dataset_save_progress(self, progress: Any = None, *_args: Any) -> None:
        # A queued update after completion must not re-lock the page.
        if not self._dataset_saving:
            return
        pct = getattr(progress, "percent", None)
        if pct is not None:
            self._task_progress = float(pct) / 100.0
        self._set_status(str(getattr(progress, "message", "") or self.tr("Building the external analysis source…")))
        self.mappingChanged.emit()

    def set_dataset_materialized(self, result: Any) -> None:
        self._dataset_saving = False
        self._task_progress = -1.0
        status = _val(result, "status")
        if status == "success" or (status is None and result is not None):
            self.clear_error()
            self._has_analysis_source = True
            self._has_mapping = True
            self._dataset_materialized_text = str(
                _val(result, "source_id") or _val(result, "analysis_source_id") or self.tr("Created")
            )
            self.set_notice(self.tr("Full external analysis source created"))
            self._set_status(self.tr("External analysis source is ready"))
        else:
            self._set_status(self.tr("External analysis source is not ready"))
        self.mappingChanged.emit()

    # --- Alignment -----------------------------------------------------
    def _active_confirmed_alignment(self) -> Any:
        return self._confirmed_alignments.get(self._selected_recording_id)

    def _render_active_alignment(self) -> None:
        rec_id = self._selected_recording_id
        alignment = self._confirmed_alignments.get(rec_id) or self._alignments_by_recording.get(rec_id)
        if alignment is None:
            self._alignment_state = "none"
            self._alignment_problem = ""
            self._alignment_confidence = 0.0
            self._alignment_confidence_known = False
            self._alignment_result_text = self.tr("Not aligned yet")
            self._time_offset_text = "—"
            self._calculated_display_frames = None
            self._scene_start_frame = 0
            self._external_start_frame = 0
        else:
            self._show_alignment(alignment)
        self._rebuild_trust_segments()
        self.alignmentChanged.emit()
        self.mappingChanged.emit()
        self._keep_step_valid()

    def _show_alignment(self, result: Any) -> None:
        conf = getattr(result, "confidence", None)
        self._alignment_confidence_known = conf is not None
        self._alignment_confidence = max(0.0, min(1.0, float(conf))) if conf is not None else 0.0
        offset_s = getattr(result, "action_time_at_scene_zero_sec", None)
        self._time_offset_text = f"{float(offset_s):+.3f} s" if offset_s is not None else "—"
        scene_frame = max(0, int(round(getattr(result, "scene_frame_at_action_zero", 0) or 0)))
        action_frame = max(0, int(round(getattr(result, "action_frame_at_scene_zero", 0) or 0)))
        self._calculated_display_frames = (scene_frame, action_frame)
        self._scene_start_frame = scene_frame
        self._external_start_frame = action_frame

        shift = float(getattr(result, "action_frame_at_scene_zero", 0.0) or 0.0)
        slope = float(getattr(result, "action_time_per_scene_time", 1.0) or 1.0)
        duration = float(getattr(result, "scene_duration_sec", 0.0) or 0.0)
        action_fps = float(getattr(result, "action_fps", 0.0) or 0.0)
        drift = (slope - 1.0) * duration * action_fps
        self._alignment_result_text = self.tr("Start shift {shift:+.2f} frames · drift {drift:+.2f} frames").format(shift=shift, drift=drift)

        problem = frame_map_problem(result, self._source, self._action())
        self._alignment_problem = problem
        rec_id = str(getattr(result, "recording_id", "") or "")
        ambiguity = str(getattr(result, "ambiguity_reason", "") or "").strip()
        status = str(getattr(result, "status", "") or "").casefold()
        if problem:
            self._alignment_state = "review"
            self._set_status(self.tr("Alignment needs review: {problem}").format(problem=problem))
        elif (
            rec_id in self._confirmed_alignments
            or getattr(result, "accepted", False)
            or "confirmed_" in str(getattr(result, "output_dir", "") or "")
        ):
            self._confirmed_alignments[rec_id] = result
            self._alignment_state = "confirmed"
            self._apply_sync_status_rows()
            self._set_status(self.tr("Alignment saved. Gaze mapping can run."))
        elif status in {"ok", "accepted", "completed"}:
            # The controller saves finished results and reports confirmation
            # next; an ambiguity is only a warning.
            self._alignment_state = "saving"
            note = f" ({ambiguity})" if ambiguity else ""
            self._set_status(self.tr("Alignment finished{note}. Saving the frame correspondence…").format(note=note))
        else:
            self._alignment_state = "review"
            suffix = f": {ambiguity}" if ambiguity else ""
            self._set_status(self.tr("Review the alignment, then confirm it{suffix}").format(suffix=suffix))

    def set_alignment_started(self, *_args: Any) -> None:
        self.clear_error()
        self._alignment_running = True
        self._alignment_cancelling = False
        self._alignment_stage = "prepare"
        if not self._alignment_run_ids or self._selected_recording_id in self._alignment_run_ids:
            self._alignment_state = "running"
        self._task_progress = 0.0
        self.set_busy(True)
        self._set_status(self.tr("Running video feature alignment…"))
        self.alignmentChanged.emit()

    def set_alignment_progress(self, progress: Any = None, *_args: Any) -> None:
        # Worker progress is queued and can arrive after the task has finished.
        if not self._alignment_running:
            return
        self._alignment_stage = str(getattr(progress, "stage", "") or "")
        pct = getattr(progress, "percent", None)
        if pct is not None:
            self._task_progress = float(pct) / 100.0
        message = str(getattr(progress, "message", "") or self._alignment_stage)
        for rec_id in self.selected_recording_ids():
            message = message.replace(rec_id, self._recording_label(rec_id))
        if self._alignment_cancelling:
            message = self.tr("Cancelling alignment…")
        elif self.taskIndeterminate:
            message = self.tr("{message} The first read of a long video can take a few minutes").format(message=message)
        elif pct is not None:
            message = f"{message} · {float(pct):.0f}%"
        if message:
            self._set_status(message)
        self.statusChanged.emit()

    def set_alignment_finished(self, result: Any = None) -> None:
        self._alignment_running = False
        self._alignment_cancelling = False
        self._task_progress = -1.0
        self.set_busy(False)
        if result is not None:
            recording_id = str(getattr(result, "recording_id", "") or "")
            if recording_id:
                self._alignments_by_recording[recording_id] = result
            if not recording_id or recording_id == self._selected_recording_id:
                self.clear_error()
                self._show_alignment(result)
        elif self._alignment_state == "running":
            self._render_active_alignment()
        self._rebuild_trust_segments()
        self._paint_external()
        self.alignmentChanged.emit()
        self.mappingChanged.emit()

    def set_alignment_batch_finished(self, batch: Any = None) -> None:
        self._alignment_running = False
        self._alignment_cancelling = False
        self._task_progress = -1.0
        self.set_busy(False)
        items = tuple(getattr(batch, "items", ()) or ())
        for item in items:
            alignment = getattr(item, "alignment", None)
            rec_id = str(getattr(alignment, "recording_id", "") or "")
            if rec_id:
                self._alignments_by_recording[rec_id] = alignment
        if self._alignment_state == "running":
            self._render_active_alignment()
        requested = tuple(getattr(batch, "requested_recording_ids", ()) or ())
        if len(items) > 1 or (requested and self._selected_recording_id not in requested):
            success = int(getattr(batch, "success_count", 0) or 0)
            failed = [
                self._recording_label(str(getattr(item, "recording_id", "")))
                for item in items
                if str(getattr(getattr(item, "status", ""), "value", getattr(item, "status", ""))) == "failed"
            ]
            suffix = self.tr(" · failed: {value}").format(value=', '.join(failed)) if failed else ""
            self._set_status(self.tr("Alignment finished · {success}/{items} succeeded{suffix}").format(success=success, items=len(items), suffix=suffix))
        self.alignmentChanged.emit()
        self.mappingChanged.emit()
        self.alignment_batch_finished.emit(batch)

    def set_alignment_confirmation_finished(self, result: Any = None, *_args: Any) -> None:
        self._alignment_confirming = False
        recording_id = str(getattr(result, "recording_id", "") or "")
        if recording_id:
            self._alignments_by_recording[recording_id] = result
            self._confirmed_alignments[recording_id] = result
            self._apply_sync_status_rows()
            self.recordingsChanged.emit()
            if recording_id == self._selected_recording_id:
                self.clear_error()
                self._show_alignment(result)
                self._rebuild_trust_segments()
                self._paint_external()
                scene_frame, action_frame = self._calculated_display_frames or (0, 0)
                self.seek_frame_requested.emit(scene_frame)
                self.external_seek_frame_requested.emit(action_frame)
                if self._advance_after_confirm:
                    self._advance_after_confirm = False
                    self._open_step(2)
        self.alignmentChanged.emit()
        self.mappingChanged.emit()

    def set_alignment_confirmation_error(self, message: Any = None) -> None:
        self._alignment_confirming = False
        self._advance_after_confirm = False
        self._alignment_state = "review"
        if message:
            text = _error_text(message)
            self.set_error(text)
            self._set_status(self.tr("Could not confirm the alignment: {text}").format(text=text))
        self.alignmentChanged.emit()
        self.mappingChanged.emit()

    def set_alignment_error(self, message: Any = None) -> None:
        self._advance_after_confirm = False
        self._alignment_running = False
        self._alignment_cancelling = False
        self._task_progress = -1.0
        self.set_busy(False)
        self._render_active_alignment()
        if message:
            text = _error_text(message)
            self.set_error(text)
            self._set_status(self.tr("Alignment failed: {text}").format(text=text))
        self.alignmentChanged.emit()

    def set_alignment_cancelled(self, *_args: Any) -> None:
        self._advance_after_confirm = False
        self._alignment_running = False
        self._alignment_cancelling = False
        self._task_progress = -1.0
        self.set_busy(False)
        self._render_active_alignment()
        self._set_status(self.tr("Alignment cancelled"))
        self.alignmentChanged.emit()

    # Source identity is not a gate for Sync; these remain contract no-ops.
    def set_source_identity_verification_started(self, *_args: Any) -> None:
        pass

    def set_source_identity_verification_progress(self, *_args: Any) -> None:
        pass

    def set_source_identity_verification_finished(self, *_args: Any) -> None:
        pass

    def set_source_identity_verification_error(self, *_args: Any) -> None:
        pass

    def set_source_identity_verification_cancelled(self, *_args: Any) -> None:
        pass

    def set_confirmed_alignment_for_recording(
        self,
        recording_id: str | None = None,
        alignment: Any = None,
    ) -> None:
        rec_id = str(recording_id or "").strip()
        if not rec_id:
            return
        if alignment is not None and str(getattr(alignment, "status", "")).casefold() == "ok":
            self._confirmed_alignments[rec_id] = alignment
        else:
            self._confirmed_alignments.pop(rec_id, None)
        self._apply_sync_status_rows()
        self.recordingsChanged.emit()
        self.alignmentChanged.emit()
        self.mappingChanged.emit()

    def set_external_sync_state(self, *_args: Any) -> None:
        self.alignmentChanged.emit()

    def set_mapping_available(self, *_args: Any) -> None:
        self.mappingChanged.emit()

    def set_external_camera_enabled(self, *_args: Any) -> None:
        pass

    def set_backend_connected(self, *_args: Any) -> None:
        pass

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------
    def _set_status(self, text: str) -> None:
        self._status_text = str(text)
        self.statusChanged.emit()

    def _sync_selected_index(self) -> None:
        idx = -1
        for i, row in enumerate(self._recordings):
            if row["id"] == self._selected_recording_id:
                idx = i
                break
        self._selected_recording_index = idx

    def _rebuild_trust_segments(self) -> None:
        """Show which scene spans the selected alignment actually verified."""
        if self._defer_until_shown("trust_segments", self._rebuild_trust_segments):
            return
        action = self._action()
        alignment = self._current_alignment_for_playback() if action is not None else None
        action_duration = int(getattr(action, "duration_us", 0) or 0) / 1_000_000.0
        self._trust_segments = sync_trust_segments(alignment, self._duration_s, action_duration)
        self.trustChanged.emit()

    # ------------------------------------------------------------------
    # Qt Properties for QML
    # ------------------------------------------------------------------
    @Property("QVariantList", notify=recordingsChanged)
    def recordings(self) -> list[dict[str, Any]]:
        return self._recordings

    @Property(int, notify=recordingsChanged)
    def selectedRecordingIndex(self) -> int:
        return self._selected_recording_index

    @Property("QVariantList", notify=recordingsChanged)
    def checkedIndexes(self) -> list[int]:
        return self._checked_indexes

    @Property(bool, notify=playbackChanged)
    def playing(self) -> bool:
        return self._playback_state == PlaybackState.PLAYING

    @Property(bool, notify=playbackChanged)
    def canPlay(self) -> bool:
        return self._playback_state not in {
            PlaybackState.EMPTY,
            PlaybackState.ERROR,
            PlaybackState.LOADING,
            PlaybackState.SEEKING,
        }

    @Property(int, notify=playbackChanged)
    def speedIndex(self) -> int:
        rates = (0.5, 1.0, 2.0)
        return min(range(len(rates)), key=lambda i: abs(self._playback_rate - rates[i]))

    @Property(int, notify=frameChanged)
    def currentFrame(self) -> int:
        return self._current_frame

    @Property(float, notify=frameChanged)
    def currentTimeSeconds(self) -> float:
        return self._current_time_s

    @Property(float, notify=frameChanged)
    def durationSeconds(self) -> float:
        return self._duration_s

    @Property(int, notify=frameChanged)
    def externalFrame(self) -> int:
        return self._external_frame

    @Property(int, notify=frameChanged)
    def sceneTotalFrames(self) -> int:
        return self._total_frames

    @Property(float, notify=frameChanged)
    def scenePosition(self) -> float:
        total = self._total_frames
        return self._current_frame / (total - 1) if total > 1 else 0.0

    # Per-video controls under each pane: each plays, steps and seeks only its own video.
    @Property(bool, notify=playbackChanged)
    def scenePlaying(self) -> bool:
        return not self._sync_lock_active and self._playback_state == PlaybackState.PLAYING

    @Property(bool, notify=playbackChanged)
    def externalPlaying(self) -> bool:
        return not self._sync_lock_active and self._external_playback_state == PlaybackState.PLAYING

    @Property(bool, notify=playbackChanged)
    def canPlayExternal(self) -> bool:
        return self._pair_ready() and self._external_playback_state not in {
            PlaybackState.EMPTY,
            PlaybackState.ERROR,
            PlaybackState.LOADING,
            PlaybackState.SEEKING,
        }

    # The long transport under both videos plays them together. It needs an alignment
    # result (calculated or confirmed); before that each video is moved on its own.
    @Property(bool, notify=alignmentChanged)
    def syncPlaybackReady(self) -> bool:
        return self._pair_ready() and self._current_alignment_for_playback() is not None

    @Property(bool, notify=playbackChanged)
    def syncPlaying(self) -> bool:
        return self._sync_lock_active

    @Property(int, notify=frameChanged)
    def externalTotalFrames(self) -> int:
        return self._external_total_frames

    @Property(float, notify=frameChanged)
    def externalPosition(self) -> float:
        total = self._external_total_frames
        return self._external_frame / (total - 1) if total > 1 else 0.0

    @Property(bool, notify=alignmentChanged)
    def externalReady(self) -> bool:
        return self._pair_ready()

    # --- Hand-picked external video ----------------------------------
    def _current_pair(self) -> Any:
        pair = self._sync_pair
        if pair is None or str(getattr(pair, "recording_id", "") or "") != self._selected_recording_id:
            return None
        return pair

    @Property(str, notify=alignmentChanged)
    def externalLinkState(self) -> str:
        """none, linked (chosen by hand) or missing (the chosen file is gone)."""
        pair = self._current_pair()
        return str(getattr(pair, "external_video_link", "none") or "none") if pair else "none"

    @Property(str, notify=alignmentChanged)
    def externalLinkedName(self) -> str:
        pair = self._current_pair()
        return str(getattr(pair, "linked_file_name", "") or "") if pair else ""

    @Property(bool, notify=alignmentChanged)
    def externalPickerVisible(self) -> bool:
        """Offer the picker once this recording's videos are known and the external one is missing."""
        pair = self._current_pair()
        scene = getattr(pair, "scene", None)
        return bool(
            pair is not None
            and not self._pair_ready()
            and (scene is None or bool(getattr(scene, "video_available", True)))
        )

    @Property(bool, notify=alignmentChanged)
    def externalLinkBusy(self) -> bool:
        return self._external_link_busy or self._alignment_running or self._mapping_running

    def _start_dir_for_external_video(self) -> str:
        if self._last_external_video_dir and os.path.isdir(self._last_external_video_dir):
            return self._last_external_video_dir
        scene = getattr(self._current_pair(), "scene", None)
        path = str(getattr(scene, "local_video_path", "") or "")
        # Imported videos are links to the raw recording folder, where the
        # external video usually sits as well.
        return os.path.dirname(os.path.realpath(path)) if path else ""

    @Slot()
    def chooseExternalVideo(self) -> None:
        if self.externalLinkBusy or self._current_pair() is None:
            return
        path, _ = QFileDialog.getOpenFileName(
            None,
            self.tr("Choose the external camera video"),
            self._start_dir_for_external_video(),
            self.tr("Videos (*.mp4 *.mov *.m4v *.avi *.mkv *.webm *.mpg *.mpeg *.ts);;All files (*.*)"),
        )
        if not path:
            return
        self._last_external_video_dir = os.path.dirname(path)
        self._external_link_busy = True
        self._set_source_error("video", "")
        self.alignmentChanged.emit()
        self.external_video_link_requested.emit(path)

    @Slot()
    def removeExternalVideo(self) -> None:
        if self.externalLinkBusy or self.externalLinkState == "none":
            return
        self._external_link_busy = True
        self._set_source_error("video", "")
        self.alignmentChanged.emit()
        self.external_video_link_requested.emit("")

    def set_external_video_link_finished(self, _recording_id: str, _ok: bool) -> None:
        self._external_link_busy = False
        self.alignmentChanged.emit()

    @Property("QVariantList", notify=runsChanged)
    def eventSourceOptions(self) -> list[dict[str, Any]]:
        options = []
        for s in self._event_sources:
            total = int(_val(s, "total_events") or 0)
            if _val(s, "event_run_id"):
                option = event_run_option(
                    str(_val(s, "event_run_id")),
                    algorithm=str(_val(s, "algorithm_id") or "event"),
                    created_at_utc=_val(s, "created_at_utc") or "",
                    total_events=total,
                )
            else:
                option = vendor_events_option(str(_val(s, "source_id") or ""), total_events=total)
            option["disabled"] = _val(s, "available", True) is False
            options.append(option)
        return options

    @Property(int, notify=runsChanged)
    def selectedEventSourceIndex(self) -> int:
        return self._selected_event_source_index

    @Property("QVariantList", notify=runsChanged)
    def eventRunOptions(self) -> list[dict[str, str]]:
        return [
            event_run_option(
                str(_val(r, "event_run_id") or _val(r, "id") or ""),
                algorithm=str(_val(r, "algorithm_id") or "event"),
                created_at_utc=_val(r, "created_at_utc") or "",
                label=str(_val(r, "label") or ""),
                total_events=int(_val(r, "total_events") or 0),
            )
            for r in self._event_runs
        ]

    @Property(str, notify=runsChanged)
    def selectedEventRunId(self) -> str:
        return str(self._settings.selected_event_run_id or "")

    @Property(bool, notify=overlayChanged)
    def showGaze(self) -> bool:
        return self._settings.gaze_overlay_enabled

    @Property(bool, notify=overlayChanged)
    def showGazeTrail(self) -> bool:
        return self._settings.gaze_trail_enabled

    @Property(bool, notify=overlayChanged)
    def lockSync(self) -> bool:
        return self._lock_sync

    @Property(str, notify=alignmentChanged)
    def timeOffsetText(self) -> str:
        return self._time_offset_text

    @Property(float, notify=alignmentChanged)
    def alignmentConfidence(self) -> float:
        return self._alignment_confidence

    @Property(str, notify=alignmentChanged)
    def alignmentConfidenceText(self) -> str:
        if not self._alignment_confidence_known:
            return "—"
        return f"{self._alignment_confidence * 100.0:.1f}%"

    @Property(str, notify=alignmentChanged)
    def alignmentStateText(self) -> str:
        return {
            "running": self.tr("Aligning"),
            "saving": self.tr("Saving"),
            "review": self.tr("Needs review"),
            "confirmed": self.tr("Confirmed"),
        }.get(self._alignment_state, self.tr("Not aligned"))

    @Property(str, notify=alignmentChanged)
    def alignmentStateTone(self) -> str:
        return {
            "running": "info",
            "saving": "info",
            "review": "warning",
            "confirmed": "success",
        }.get(self._alignment_state, "neutral")

    @Property(str, notify=alignmentChanged)
    def alignmentResultText(self) -> str:
        return self._alignment_result_text

    @Property(bool, notify=alignmentChanged)
    def alignmentRunning(self) -> bool:
        return self._alignment_running

    @Property(bool, notify=alignmentChanged)
    def canRunAlignment(self) -> bool:
        if self._alignment_running:
            return not self._alignment_cancelling
        if self._mapping_running:
            return False
        targets = self.selected_recording_ids()
        if not targets:
            # Stay clickable so an empty selection can show where to check.
            return bool(self._recordings)
        if targets != (self._selected_recording_id,):
            return True
        # A missing external video is fixable: the button stays clickable and shows the guard hint.
        return self._pair_ready() or bool(self._alignment_block_reason())

    @Property(bool, notify=alignmentChanged)
    def alignmentBlocked(self) -> bool:
        return bool(self._alignment_block_reason())

    def _alignment_block_reason(self) -> str:
        """Guard key when alignment waits for this recording's external video, else ""."""
        if self._alignment_running or self._mapping_running or self._pair_ready():
            return ""
        if self.selected_recording_ids() != (self._selected_recording_id,):
            return ""
        pair = self._sync_pair
        if pair is None or str(getattr(pair, "recording_id", "") or "") != self._selected_recording_id:
            return ""  # this recording's pair is still loading: a plain disabled state
        scene = getattr(pair, "scene", None)
        if scene is not None and not bool(getattr(scene, "video_available", True)):
            return ""  # the scene video itself is missing; nothing on this page frames it
        return "no_external_video"

    @Property(str, notify=alignmentChanged)
    def alignmentButtonText(self) -> str:
        if self._alignment_cancelling:
            return self.tr("Cancelling…")
        if self._alignment_running:
            return self.tr("Cancel")
        targets = self.selected_recording_ids()
        has_result = len(targets) == 1 and self._recording_has_alignment(targets[0])
        label = self.tr("Re-run") if has_result else self.tr("Run alignment")
        return f"{label} ({len(targets)})" if len(targets) > 1 else label

    def _recording_has_alignment(self, recording_id: str) -> bool:
        """The checked recording, not the previewed one, decides Run or Re-run."""
        if recording_id == self._selected_recording_id:
            return self._has_alignment_result()
        return recording_id in self._confirmed_alignments or recording_id in self._alignments_by_recording

    def _recording_has_mapping(self, recording_id: str) -> bool:
        if recording_id == self._selected_recording_id and self._has_mapping:
            return True
        return bool(self._sync_statuses.get(recording_id, {}).get("has_mapping"))

    def _has_alignment_result(self) -> bool:
        return self._alignment_state in {"review", "saving", "confirmed"}

    @Property(bool, notify=alignmentChanged)
    def hasAlignmentResult(self) -> bool:
        return self._has_alignment_result()

    @Property(bool, notify=alignmentChanged)
    def alignmentNextVisible(self) -> bool:
        if self._alignment_running:
            return False
        edited = bool(self._scene_start_frame or self._external_start_frame)
        return self._has_alignment_result() or (edited and self._pair_ready())

    @Property(bool, notify=alignmentChanged)
    def alignmentNextEnabled(self) -> bool:
        return self.canConfirmAlignment or self.alignmentConfirmed

    @Property(str, notify=alignmentChanged)
    def alignmentNextText(self) -> str:
        if self._alignment_confirming:
            return self.tr("Saving…")
        if not self.canConfirmAlignment:
            return self.tr("Next: mapping")
        if self.manualFramesPending:
            return self.tr("Confirm manual frames & next")
        return self.tr("Confirm & next")

    @Property(bool, notify=alignmentChanged)
    def alignmentSaving(self) -> bool:
        return self._alignment_confirming

    @Property(bool, notify=alignmentChanged)
    def manualFramesPending(self) -> bool:
        """The start frames were set by hand and differ from the calculated result."""
        if not self._pair_ready() or self._alignment_running or self._alignment_confirming:
            return False
        frames = (self._scene_start_frame, self._external_start_frame)
        if self._calculated_display_frames is None:
            return frames != (0, 0) and self._active_confirmed_alignment() is None
        return frames != self._calculated_display_frames

    @Property(int, notify=stepChanged)
    def activeStep(self) -> int:
        return self._active_step

    @Property(int, notify=stepChanged)
    def expandedStep(self) -> int:
        return 0 if self._step_collapsed else self._active_step

    @Property(bool, notify=alignmentChanged)
    def mappingStepUnlocked(self) -> bool:
        return (
            self._mapping_running
            or self._active_confirmed_alignment() is not None
            or bool(self.mapping_target_ids())
        )

    @Property(str, notify=alignmentChanged)
    def alignmentStepSummary(self) -> str:
        if self._alignment_state == "none":
            return self.tr("Not run")
        parts = [self.alignmentStateText]
        if self._time_offset_text != "—":
            parts.append(self._time_offset_text)
        if self._alignment_confidence_known:
            parts.append(self.alignmentConfidenceText)
        return " · ".join(parts)

    @Property(str, notify=mappingChanged)
    def mappingStepSummary(self) -> str:
        if self._mapping_running:
            return self.tr("Running · {value:.0f}%").format(value=self._mapping_progress * 100.0)
        if not self.mappingStepUnlocked:
            return self.tr("Run time alignment first")
        if self._has_mapping:
            return self.tr("Completed")
        is_recommended = self._settings.mapping_mode == MAPPING_MODES[0]
        return self.tr("Ready · Full-sample mapping") if is_recommended else self.tr("Ready · Other method")

    @Property(str, notify=mappingChanged)
    def mappingScopeText(self) -> str:
        targets = self.mapping_target_ids()
        if not self.selected_recording_ids():
            return self.tr("No recordings checked")
        if not targets:
            return self.tr("No checked recording has a time alignment yet")
        if len(targets) == 1:
            return self.tr("Will map: {value}").format(value=self._recording_label(targets[0]))
        return self.tr("Will map {targets} aligned recordings").format(targets=len(targets))

    @Property(str, notify=mappingChanged)
    def mappingSkipText(self) -> str:
        skipped = self._mapping_skipped_ids()
        if not skipped:
            return ""
        return self.tr("Skips {skipped} not aligned: {value}").format(skipped=len(skipped), value=self._names_text(skipped))

    @Property(str, notify=recordingsChanged)
    def runScopeText(self) -> str:
        targets = self.selected_recording_ids()
        if not targets:
            return self.tr("No recordings checked")
        if len(targets) == 1:
            return self.tr("Will run checked: {value}").format(value=self._recording_label(targets[0]))
        return self.tr("Will run {targets} checked recordings").format(targets=len(targets))

    @Property(bool, notify=alignmentChanged)
    def canConfirmAlignment(self) -> bool:
        if not self._pair_ready() or self._alignment_running or self._alignment_confirming:
            return False
        if self._alignment_state == "saving":
            return False
        if self._active_confirmed_alignment() is None:
            return True
        return (self._scene_start_frame, self._external_start_frame) != self._calculated_display_frames

    @Property(bool, notify=alignmentChanged)
    def alignmentConfirmed(self) -> bool:
        return self._active_confirmed_alignment() is not None

    @Property(int, notify=alignmentChanged)
    def sceneStartFrame(self) -> int:
        return self._scene_start_frame

    @Property(int, notify=alignmentChanged)
    def externalStartFrame(self) -> int:
        return self._external_start_frame

    @Property(int, notify=alignmentChanged)
    def matchRangeIndex(self) -> int:
        return self._match_range_index

    @Property(bool, notify=alignmentChanged)
    def driftCompensation(self) -> bool:
        return self._drift_compensation

    @Property(int, notify=alignmentChanged)
    def checkpointIntervalIndex(self) -> int:
        return self._checkpoint_interval_index

    @Property(int, notify=alignmentChanged)
    def checkpointWindowIndex(self) -> int:
        return self._checkpoint_window_index

    @Property(int, notify=alignmentChanged)
    def motionSigmaIndex(self) -> int:
        return self._motion_sigma_index

    @Property(int, notify=alignmentChanged)
    def maxOffsetIndex(self) -> int:
        return self._max_offset_index

    @Property(int, notify=mappingChanged)
    def mappingModeIndex(self) -> int:
        return _index_of(MAPPING_MODES, self._settings.mapping_mode)

    @Property(int, notify=mappingChanged)
    def outputProfileIndex(self) -> int:
        return _index_of(OUTPUT_PROFILES, self._settings.mapping_output_profile)

    @Property(float, notify=mappingChanged)
    def ransacThreshold(self) -> float:
        return float(self._settings.local_homography_ransac_threshold_norm)

    @Property(int, notify=mappingChanged)
    def mast3rInputSizeIndex(self) -> int:
        return _index_of(MAST3R_INPUT_SIZES, int(self._settings.mast3r_input_size), default=1)

    @Property(int, notify=mappingChanged)
    def mast3rPrecisionIndex(self) -> int:
        return _index_of(MAST3R_PRECISIONS, str(self._settings.mast3r_precision))

    @Property(bool, notify=mappingChanged)
    def mappingRunning(self) -> bool:
        return self._mapping_running

    @Property(bool, notify=mappingChanged)
    def canRunMapping(self) -> bool:
        if self._mapping_running:
            return not self._mapping_cancelling
        if self._dataset_saving or self._alignment_running:
            return False
        if not self.selected_recording_ids():
            # Stay clickable so an empty selection can show where to check.
            return bool(self._recordings)
        targets = self.mapping_target_ids()
        if not targets:
            return False
        if targets != (self._selected_recording_id,):
            # The controller validates each target's events.
            return True
        # A fixable block stays clickable: the click shows the guard hint.
        return self._selected_event_source() is not None or bool(self._mapping_block_reason())

    def _mapping_block_reason(self) -> str:
        """Guard key when mapping cannot start for a reason the user can fix, else ""."""
        if self._mapping_running or not self.selected_recording_ids():
            return ""
        if self.mapping_target_ids() != (self._selected_recording_id,):
            return ""
        if self._event_sources_recording_id != self._selected_recording_id:
            return ""  # event sources still loading: a plain disabled state
        if not self._event_sources:
            return "no_events"
        if self._selected_event_source() is None:
            return "pick_events"
        return ""

    @Property(bool, notify=mappingChanged)
    def mappingBlocked(self) -> bool:
        return bool(self._mapping_block_reason())

    @Property(str, notify=mappingChanged)
    def mappingButtonText(self) -> str:
        if self._mapping_cancelling:
            return self.tr("Cancelling…")
        if self._mapping_running:
            return self.tr("Cancel mapping")
        targets = self.mapping_target_ids()
        if len(targets) > 1:
            return self.tr("Start mapping ({targets})").format(targets=len(targets))
        if len(targets) == 1 and self._recording_has_mapping(targets[0]):
            return self.tr("Re-run mapping")
        return self.tr("Start mapping")

    def _active_transfer_ready_for_source(self) -> bool:
        if self._mapping_running:
            return False
        if self._has_analysis_source:
            return True
        state = self._gaze_transfer_state
        if state is not None and not isinstance(state, str):
            return (
                str(getattr(state, "status", "")).casefold() == "completed"
                and bool(getattr(state, "external_gaze_available", False))
            )
        return bool(self._has_mapping and self._gaze_transfer_state_text == "Completed")

    @Property(bool, notify=mappingChanged)
    def canCreateSource(self) -> bool:
        return self._active_transfer_ready_for_source() and not self._dataset_saving

    @Property(bool, notify=mappingChanged)
    def showCreateSource(self) -> bool:
        return self._active_transfer_ready_for_source()

    @Property(str, notify=mappingChanged)
    def createSourceText(self) -> str:
        if self._dataset_saving:
            return self.tr("Building…")
        return self.tr("Rebuild source") if self._has_analysis_source else self.tr("Create source")

    @Property(bool, notify=mappingChanged)
    def datasetSaving(self) -> bool:
        return self._dataset_saving

    @Property(str, notify=mappingChanged)
    def gazeTransferStateText(self) -> str:
        return self.tr(self._gaze_transfer_state_text)

    @Property(bool, notify=mappingChanged)
    def gazeTransferCompleted(self) -> bool:
        return self._gaze_transfer_state_text == "Completed"

    @Property(str, notify=statusChanged)
    def statusText(self) -> str:
        return self._status_text

    @Property(float, notify=statusChanged)
    def taskProgress(self) -> float:
        return self._task_progress

    @Property(bool, notify=statusChanged)
    def taskIndeterminate(self) -> bool:
        # Reading a video's frame timestamps is one opaque ffprobe step.
        return self._alignment_running and self._alignment_stage.startswith("prepare")

    @Property("QVariantList", notify=trustChanged)
    def trustSegments(self) -> list[dict[str, Any]]:
        return self._trust_segments

    @Property(bool, notify=trustChanged)
    def trustVisible(self) -> bool:
        return bool(self._trust_segments)

    @Property(bool, notify=trustChanged)
    def canReviewTrust(self) -> bool:
        return any(segment["kind"] in REVIEW_KINDS for segment in self._trust_segments)

    @Property(str, notify=trustChanged)
    def trustSummary(self) -> str:
        if self._duration_s <= 0 or not self._trust_segments:
            return ""
        totals = {"verified": 0.0, "estimated": 0.0, "frozen": 0.0, "outside": 0.0}
        for segment in self._trust_segments:
            totals[segment["kind"]] += segment["end"] - segment["start"]
        share = {kind: value / self._duration_s * 100.0 for kind, value in totals.items()}
        parts = [self.tr("Verified {value:.1f}%").format(value=share['verified']), self.tr("Estimated {value:.1f}%").format(value=share['estimated'])]
        if totals["frozen"] > 0:
            parts.append(self.tr("Frozen {value:.1f}%").format(value=share['frozen']))
        if totals["outside"] > 0:
            parts.append(self.tr("No external {value:.1f}%").format(value=share['outside']))
        return " · ".join(parts)

    # ------------------------------------------------------------------
    # Slots called from QML
    # ------------------------------------------------------------------
    @Slot(int)
    def activateRecording(self, index: int) -> None:
        if 0 <= index < len(self._recordings):
            rec_id = self._recordings[index]["id"]
            self.select_recording(rec_id)
            self.subject_selected.emit(rec_id)
            self.recording_selected.emit(rec_id)

    @Slot("QVariantList")
    def setCheckedIndexes(self, indexes: list[int]) -> None:
        self._checked_indexes = [int(i) for i in (indexes or ())]
        self._checked_recording_ids = {
            self._recordings[i]["id"]
            for i in self._checked_indexes
            if 0 <= i < len(self._recordings)
        }
        self._sync_checked_indexes()
        self._emit_run_scope_changed()

    @Slot(int)
    def explainLockedStep(self, step: int) -> None:
        """A click on the locked mapping step: point at time alignment instead."""
        if step == 2 and not self.mappingStepUnlocked:
            self._show_guard("mapping_locked")

    def _guard_text(self, key: str) -> tuple[str, str]:
        if key == "mapping_locked":
            return (
                self.tr("Finish time alignment first"),
                self.tr(
                    "Gaze mapping needs the time offset between the two cameras. "
                    "Run the alignment in step 1 and confirm the result; step 2 then unlocks."
                ),
            )
        if key == GUARD_SELECT_RECORDS:
            return self.tr("Check the recordings to sync"), super()._guard_text(key)[1]
        if key == "no_events":
            return (
                self.tr("Detect events first"),
                self.tr(
                    "Gaze mapping moves this recording's fixations to the external video, "
                    "and it has no event results yet. Run event detection on the Events page, "
                    "then come back."
                ),
            )
        if key == "pick_events":
            return (
                self.tr("Choose the input events"),
                self.tr("Pick the event result whose fixations the mapping should use."),
            )
        if key == "no_external_video":
            return (
                self.tr("Find the external camera video"),
                self.tr(
                    "No external camera video was found for this recording. Choose the video "
                    "file for it, or check the external video naming in Settings, then run the "
                    "alignment again."
                ),
            )
        return super()._guard_text(key)

    def _guard_action(self, key: str) -> tuple[str, str]:
        if key == "no_events":
            return self.tr("Go to Events"), "events"
        if key == "no_external_video":
            return self.tr("Choose video…"), "#choose-external-video"
        return super()._guard_action(key)

    @Slot(int)
    def toggleStep(self, step: int) -> None:
        if step == 2 and not self.mappingStepUnlocked:
            return
        if step == self._active_step:
            self._step_collapsed = not self._step_collapsed
            self.stepChanged.emit()
        else:
            self._open_step(step)

    @Slot()
    def alignmentNext(self) -> None:
        """Confirm the shown alignment if needed, then move on to mapping."""
        if self.canConfirmAlignment:
            self._advance_after_confirm = True
            self.confirmAlignment()
            if not self._alignment_confirming:
                self._advance_after_confirm = False
        elif self.alignmentConfirmed:
            self._open_step(2)

    @Slot()
    def togglePlayPause(self) -> None:
        if self._sync_lock_active:
            self._stop_dual_playback()
            return
        if self._playback_state == PlaybackState.PLAYING or self._external_playback_state == PlaybackState.PLAYING:
            # A video started from its own controls: pause whatever plays.
            self.pause_requested.emit()
            self.external_pause_requested.emit()
            return
        if self._lock_sync and self._begin_sync_playback():
            return
        if self._lock_sync and self._pair_ready():
            self._set_status(self.tr("No alignment yet. Playing the scene video only."))
        self.play_requested.emit()

    @Slot(int)
    def stepFrames(self, delta: int) -> None:
        self._stop_dual_playback()
        self.step_frames_requested.emit(int(delta))
        target = max(0, self._current_frame + int(delta))
        if self._total_frames:
            target = min(target, self._total_frames - 1)
        self._seek_external_to_scene(target)

    @Slot(float)
    def seekSeconds(self, seconds: float) -> None:
        self._stop_dual_playback()
        frame = int(round(max(0.0, seconds) * max(1.0, self._fps)))
        if self._total_frames > 0:
            frame = min(frame, self._total_frames - 1)
        self.seek_frame_requested.emit(frame)
        self._seek_external_to_scene(frame)

    @Slot(float)
    def seekAligned(self, seconds: float) -> None:
        """Move both videos to one moment so the match can be checked by eye."""
        self.seekSeconds(seconds)
        if self._lock_sync:
            return
        frame = int(round(max(0.0, seconds) * max(1.0, self._fps)))
        if self._total_frames > 0:
            frame = min(frame, self._total_frames - 1)
        target = self._aligned_external_frame(frame)
        if target is not None:
            self.external_seek_frame_requested.emit(target)

    @Slot()
    def seekNextTrustReview(self) -> None:
        target = next_trust_review_time(self._trust_segments, self._current_time_s)
        if target is not None:
            self.seekAligned(target)

    @Slot(float)
    def seekExternalPosition(self, position: float) -> None:
        self._stop_dual_playback()
        total = self._external_total_frames
        if total > 0:
            frame = int(round(max(0.0, min(1.0, float(position))) * (total - 1)))
            self.external_seek_frame_requested.emit(frame)

    @Slot(int)
    def stepExternalFrames(self, delta: int) -> None:
        self._stop_dual_playback()
        self.external_step_frames_requested.emit(int(delta))

    @Slot()
    def toggleExternalPlay(self) -> None:
        """Play or pause only the external video (its own controls)."""
        self._stop_dual_playback()
        if self._external_playback_state == PlaybackState.PLAYING:
            self.external_pause_requested.emit()
        elif self._pair_ready():
            self.external_play_requested.emit()

    @Slot()
    def toggleScenePlay(self) -> None:
        """Play or pause only the scene video (its own controls)."""
        self._stop_dual_playback()
        if self._playback_state == PlaybackState.PLAYING:
            self.pause_requested.emit()
        else:
            self.play_requested.emit()

    @Slot(int)
    def stepSceneFrames(self, delta: int) -> None:
        """Step only the scene video; the external video stays where it is."""
        self._stop_dual_playback()
        self.step_frames_requested.emit(int(delta))

    @Slot(float)
    def seekScenePosition(self, position: float) -> None:
        self._stop_dual_playback()
        total = self._total_frames
        if total > 0:
            frame = int(round(max(0.0, min(1.0, float(position))) * (total - 1)))
            self.seek_frame_requested.emit(frame)

    @Slot(float)
    def setPlaybackRate(self, rate: float) -> None:
        self._playback_rate = float(rate)
        self.playbackChanged.emit()
        self.speed_changed.emit(self._playback_rate)

    @Slot(int)
    def selectEventSource(self, index: int) -> None:
        if not 0 <= index < len(self._event_sources):
            return
        source = self._event_sources[index]
        self._selected_event_source_index = index
        self._settings = replace(
            self._settings,
            selected_event_run_id=_val(source, "event_run_id"),
            selected_event_source_kind=_val(source, "source_kind"),
            selected_event_source_id=_val(source, "source_id"),
        )
        self.runsChanged.emit()
        self.mappingChanged.emit()
        if isinstance(source, EventSourceOptionView):
            self.event_source_selected.emit(source)

    @Slot(str)
    def selectEventRun(self, run_id: str) -> None:
        self._settings = replace(self._settings, selected_event_run_id=str(run_id or "") or None)
        self.event_run_selected.emit(self._settings.selected_event_run_id)
        self.runsChanged.emit()

    @Slot()
    def toggleGaze(self) -> None:
        enabled = not self._settings.gaze_overlay_enabled
        self._update_settings(gaze_overlay_enabled=enabled)
        self.gaze_overlay_changed.emit(enabled)
        self._paint_scene()
        self._paint_external()
        self.overlayChanged.emit()

    @Slot()
    def toggleGazeTrail(self) -> None:
        self._update_settings(gaze_trail_enabled=not self._settings.gaze_trail_enabled)
        self._paint_scene()
        self._paint_external()
        self.overlayChanged.emit()

    @Slot()
    def toggleLockSync(self) -> None:
        self._lock_sync = not self._lock_sync
        if not self._lock_sync:
            self._stop_dual_playback()
        self.overlayChanged.emit()

    @Slot(int)
    def setMatchRangeIndex(self, index: int) -> None:
        self._match_range_index = max(0, min(len(MATCH_WINDOWS_SEC) - 1, int(index)))
        self.alignmentChanged.emit()

    @Slot(bool)
    def setDriftCompensation(self, enabled: bool) -> None:
        self._drift_compensation = bool(enabled)
        self.alignmentChanged.emit()

    @Slot(int)
    def setCheckpointIntervalIndex(self, index: int) -> None:
        self._checkpoint_interval_index = max(0, min(len(CHECKPOINT_INTERVALS_SEC) - 1, int(index)))
        self.alignmentChanged.emit()

    @Slot(int)
    def setCheckpointWindowIndex(self, index: int) -> None:
        self._checkpoint_window_index = max(0, min(len(CHECKPOINT_WINDOWS_SEC) - 1, int(index)))
        self.alignmentChanged.emit()

    @Slot(int)
    def setMotionSigmaIndex(self, index: int) -> None:
        self._motion_sigma_index = max(0, min(len(MOTION_SIGMAS) - 1, int(index)))
        self.alignmentChanged.emit()

    @Slot(int)
    def setMaxOffsetIndex(self, index: int) -> None:
        self._max_offset_index = max(0, min(len(MAX_OFFSETS_SEC) - 1, int(index)))
        self.alignmentChanged.emit()

    @Slot(str)
    def setSceneStartFrame(self, text: str) -> None:
        self._set_start_frame("_scene_start_frame", text)

    @Slot(str)
    def setExternalStartFrame(self, text: str) -> None:
        self._set_start_frame("_external_start_frame", text)

    def _set_start_frame(self, attr: str, text: str) -> None:
        try:
            value = max(0, int(str(text).strip()))
        except ValueError:
            self.alignmentChanged.emit()
            return
        if value != getattr(self, attr):
            setattr(self, attr, value)
            self.alignmentChanged.emit()

    @Property(str, notify=alignmentChanged)
    def manualFramesPreview(self) -> str:
        """How the hand-set pair will be saved: as an offset that starts at frame 0."""
        if not self.manualFramesPending:
            return ""
        pair = self._sync_pair
        action = self._action()
        scene = self._source or getattr(pair, "scene", None)
        scene_fps = finite_positive(getattr(scene, "fps", None))
        action_fps = finite_positive(getattr(action, "fps", None))
        if scene_fps is None or action_fps is None:
            return ""
        scene_frame = self._scene_start_frame
        action_frame = self._external_start_frame
        offset_sec = action_frame / action_fps - scene_frame / scene_fps
        if offset_sec >= 0:
            scene_zero, action_zero = 0, int(round(offset_sec * action_fps))
        else:
            scene_zero, action_zero = int(round(-offset_sec * scene_fps)), 0
        return self.tr(
            "Scene frame {scene} matches external frame {external} (offset {offset:+.3f} s). "
            "Saved from the start as scene {scene_zero} ↔ external {action_zero}, "
            "with a frame-by-frame map for every scene frame."
        ).format(
            scene=scene_frame,
            external=action_frame,
            offset=offset_sec,
            scene_zero=scene_zero,
            action_zero=action_zero,
        )

    @Slot()
    def confirmManualFrames(self) -> None:
        """Save the hand-set start frames as this recording's alignment (stays on step 1)."""
        if self.manualFramesPending and self.canConfirmAlignment:
            self.confirmAlignment()

    @Slot()
    def useCurrentFramesAsStart(self) -> None:
        self._scene_start_frame = self._current_frame
        self._external_start_frame = self._external_frame
        self.alignmentChanged.emit()

    @Slot(int)
    def setMappingModeIndex(self, index: int) -> None:
        mode = MAPPING_MODES[max(0, min(len(MAPPING_MODES) - 1, int(index)))]
        self._update_settings(
            mapping_mode=mode, mapping_phase="p0", enable_cotracker=mode in _COTRACKER_MODES
        )

    @Slot(int)
    def setOutputProfileIndex(self, index: int) -> None:
        profile = OUTPUT_PROFILES[max(0, min(len(OUTPUT_PROFILES) - 1, int(index)))]
        self._update_settings(mapping_output_profile=profile)

    @Slot(float)
    def setRansacThreshold(self, value: float) -> None:
        threshold = round(max(_RANSAC_MIN, min(_RANSAC_MAX, float(value))), 3)
        if threshold != self._settings.local_homography_ransac_threshold_norm:
            self._update_settings(local_homography_ransac_threshold_norm=threshold)

    @Slot(int)
    def setMast3rInputSizeIndex(self, index: int) -> None:
        if 0 <= int(index) < len(MAST3R_INPUT_SIZES):
            size = MAST3R_INPUT_SIZES[int(index)]
            if size != int(self._settings.mast3r_input_size):
                self._update_settings(mast3r_input_size=size)

    @Slot(int)
    def setMast3rPrecisionIndex(self, index: int) -> None:
        if 0 <= int(index) < len(MAST3R_PRECISIONS):
            precision = MAST3R_PRECISIONS[int(index)]
            if precision != str(self._settings.mast3r_precision):
                self._update_settings(mast3r_precision=precision)

    @Slot()
    def runAlignment(self) -> None:
        """Start temporal alignment, or cancel the one that is running."""
        if self._alignment_running:
            if not self._alignment_cancelling:
                self._alignment_cancelling = True
                self._set_status(self.tr("Cancelling alignment…"))
                self.alignmentChanged.emit()
                self.alignment_cancel_requested.emit()
            return
        target_ids = self.selected_recording_ids()
        if not target_ids:
            self._set_selection_hint(bool(self._recordings))
            return
        if reason := self._alignment_block_reason():
            self._show_guard(reason)
            return
        project_id = str(
            getattr(self._sync_pair, "project_id", "")
            or getattr(self._source, "project_id", "")
            or ""
        )
        if not project_id:
            self.set_error(self.tr("Open a recording with an external video before aligning."))
            return
        check_window = CHECKPOINT_WINDOWS_SEC[self._checkpoint_window_index]
        match_window = MATCH_WINDOWS_SEC[self._match_range_index]
        full_video = match_window < 0
        checkpoints = full_video and self._drift_compensation
        if checkpoints:
            initial_window = check_window
        else:
            initial_window = _WHOLE_VIDEO_WINDOW_SEC if full_video else match_window
        request = SyncAlignmentRequestView(
            project_id=project_id,
            recording_id=target_ids[0],
            recording_ids=tuple(target_ids),
            method="motion_dtw",
            initial_window_sec=initial_window,
            enable_checkpoints=checkpoints,
            checkpoint_interval_sec=CHECKPOINT_INTERVALS_SEC[self._checkpoint_interval_index],
            checkpoint_window_sec=check_window,
            min_motion_sigma=MOTION_SIGMAS[self._motion_sigma_index],
            max_offset_sec=MAX_OFFSETS_SEC[self._max_offset_index],
        )
        for rec_id in target_ids:
            self._confirmed_alignments.pop(rec_id, None)
        self._alignment_run_ids = tuple(target_ids)
        self._alignment_running = True
        # The result is saved automatically; then step 2 opens.
        self._advance_after_confirm = self._selected_recording_id in target_ids
        if self._selected_recording_id in target_ids:
            self._alignment_state = "running"
        self._apply_sync_status_rows()
        self._open_step(1)
        self.alignmentChanged.emit()
        self.mappingChanged.emit()
        self.alignment_requested.emit(request)

    def _effective_alignment(self) -> Any:
        """Keep the exact fit unless the operator edited the start frames."""
        pair = self._sync_pair
        action = self._action()
        scene = self._source or getattr(pair, "scene", None)
        if pair is None or action is None or scene is None:
            return None
        scene_fps = finite_positive(getattr(scene, "fps", None))
        action_fps = finite_positive(getattr(action, "fps", None))
        if scene_fps is None or action_fps is None:
            self._set_status(self.tr("Cannot confirm: the actual FPS of both videos is required."))
            return None
        scene_frame = self._scene_start_frame
        action_frame = self._external_start_frame
        recording_id = str(pair.recording_id)
        base = self._alignments_by_recording.get(recording_id)
        if base is not None:
            if (scene_frame, action_frame) == self._calculated_display_frames:
                return replace(base, status="ok")
            slope = base.action_time_per_scene_time or 1.0
            beta = action_frame / action_fps - slope * scene_frame / scene_fps
            return replace(
                base,
                status="ok",
                project_id=pair.project_id,
                recording_id=recording_id,
                action_time_at_scene_zero_sec=beta,
                action_frame_at_scene_zero=beta * action_fps,
                scene_time_at_action_zero_sec=-beta / slope,
                scene_frame_at_action_zero=-beta / slope * scene_fps,
            )
        shift = float(action_frame) - float(scene_frame) * (action_fps / scene_fps)
        shift_sec = shift / action_fps
        return AlignmentResultView(
            project_id=pair.project_id,
            recording_id=recording_id,
            method="manual_or_dtw",
            status="ok",
            scene_video="sceneview.mp4",
            action_video=str(getattr(action, "file_name", "") or "sceneaction.mp4"),
            scene_fps=scene_fps,
            action_fps=action_fps,
            scene_frame_count=int(getattr(scene, "total_frames", 0) or 0),
            action_frame_count=int(getattr(action, "total_frames", 0) or 0),
            scene_duration_sec=int(getattr(scene, "duration_us", 0) or 0) / 1_000_000.0,
            action_duration_sec=int(getattr(action, "duration_us", 0) or 0) / 1_000_000.0,
            sample_fps=10.0,
            direction="scene_to_action",
            coarse_lag_sec=shift_sec,
            coarse_correlation=1.0,
            coarse_peak_margin=1.0,
            dtw_mean_cost=0.0,
            dtw_path_length=0,
            scene_path_coverage=1.0,
            action_path_coverage=1.0,
            action_time_per_scene_time=1.0,
            action_time_at_scene_zero_sec=shift_sec,
            action_frame_at_scene_zero=shift,
            # Scene time when the external video starts: the inverse of the
            # offset above (slope 1), so one of the two start frames is 0.
            scene_time_at_action_zero_sec=-shift_sec,
            scene_frame_at_action_zero=-shift_sec * scene_fps,
            start_order="action_first" if action_frame >= scene_frame else "scene_first",
            fit_rmse_sec=0.0,
            fit_mad_sec=0.0,
            confidence=1.0,
        )

    @Slot()
    def confirmAlignment(self) -> None:
        if not self.canConfirmAlignment:
            return
        alignment = self._effective_alignment()
        if alignment is None:
            return
        self.clear_error()
        self._alignment_confirming = True
        self._alignment_state = "saving"
        self._set_status(self.tr("Saving the confirmed frame correspondence…"))
        self.alignmentChanged.emit()
        self.mappingChanged.emit()
        self.alignment_confirmed.emit(alignment)

    def set_adaptive_capability_profile(self, profile: Any) -> None:
        if profile is None:
            return
        tier_obj = getattr(profile, "detected_tier", "full")
        tier = str(getattr(tier_obj, "value", tier_obj) or "full").strip().lower()
        slow = bool(getattr(profile, "frame_aoi_slow_warning", tier != "full"))
        self._adaptive_profile = profile
        self._adaptive_tier = tier
        self._hardware_slow_warning = slow
        if slow:
            title, message = describe_slow_run_warning(profile, action="run")
            self._slow_warning_title = title
            self._slow_warning_message = message
        else:
            self._slow_warning_open = False
            self._slow_warning_title = ""
            self._slow_warning_message = ""
        self.capabilityChanged.emit()

    @Property(str, notify=capabilityChanged)
    def adaptiveTier(self) -> str:
        return self._adaptive_tier

    @Property(bool, notify=capabilityChanged)
    def slowWarningOpen(self) -> bool:
        return self._slow_warning_open

    @Property(str, notify=capabilityChanged)
    def slowWarningTitle(self) -> str:
        return self._slow_warning_title

    @Property(str, notify=capabilityChanged)
    def slowWarningMessage(self) -> str:
        return self._slow_warning_message

    def _start_mapping_now(self) -> None:
        self._mapping_skipped = self._mapping_skipped_ids()
        # Only runs started here build their source on completion; the
        # controller also replays saved "finished" results on load.
        self._mapping_requested_ids = set(self.mapping_target_ids())
        self.mapping_requested.emit()

    @Slot()
    def runMapping(self) -> None:
        if self._mapping_running:
            if not self._mapping_cancelling:
                self._mapping_cancelling = True
                self._set_status(self.tr("Cancelling after the current model step…"))
                self._mapping_cancel_timer.start()
                self.mappingChanged.emit()
                self.mapping_cancel_requested.emit()
        elif not self.selected_recording_ids():
            self._set_selection_hint(bool(self._recordings))
        elif reason := self._mapping_block_reason():
            self._show_guard(reason)
        elif self.canRunMapping:
            if self._hardware_slow_warning:
                if self._adaptive_profile is not None:
                    title, message = describe_slow_run_warning(
                        self._adaptive_profile, action="run"
                    )
                else:
                    title = self.tr("Performance notice")
                    message = self.tr(
                        "Current hardware does not meet the requirements; running will be very slow."
                    )
                self._slow_warning_title = title
                self._slow_warning_message = message
                self._slow_warning_open = True
                self.capabilityChanged.emit()
                return
            self._start_mapping_now()

    @Slot()
    def confirmSlowMapping(self) -> None:
        if self._slow_warning_open:
            self._slow_warning_open = False
            self.capabilityChanged.emit()
        if self.canRunMapping and not self._mapping_running and not self._mapping_block_reason():
            self._start_mapping_now()

    @Slot()
    def dismissSlowWarning(self) -> None:
        if self._slow_warning_open:
            self._slow_warning_open = False
            self.capabilityChanged.emit()

    @Slot()
    def createFullExternalSource(self) -> None:
        if self.canCreateSource:
            self.clear_error()
            self._dataset_saving = True
            self._task_progress = 0.0
            self._set_status(self.tr("Building the external analysis source…"))
            self.mappingChanged.emit()
            self.save_dataset_requested.emit()

    @Slot()
    def refreshSubjects(self) -> None:
        self.refresh_subjects_requested.emit()

    @Slot()
    def manageVersions(self) -> None:
        """Open the data panel, which lists the time alignment and synced datasets."""
        request_data_manager(self._selected_recording_id)
