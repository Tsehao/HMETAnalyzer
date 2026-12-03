"""Generation-safe controller for frame-indexed Epoch annotation playback."""

from __future__ import annotations

import logging
import math
import queue
import threading
from bisect import bisect_left, bisect_right
from dataclasses import dataclass, replace
from functools import wraps
from time import monotonic, perf_counter, sleep
from typing import Any, Callable, Optional, Sequence

from PySide6.QtCore import QObject, QTimer, Signal, Slot
from hmet_analyzer.app.controllers._qt_emit import safe_emit
from hmet_analyzer.app.workers.task_submission_scope import current_submission_scope

from hmet_analyzer.application.dto.epoch import (
    EpochAnnotationRevisionView,
    EpochDesignView,
    EpochExportResultView,
    EpochFramePresentationView,
    EpochLabelView,
    EpochSectionRevisionView,
    EpochSaveState,
    EpochSpanView,
    EditEpochDesignCommand,
    EpochDesignUsageView,
    SaveEpochDesignCommand,
    SaveEpochSectionCommand,
)
from hmet_analyzer.application.dto.sync_preview import (
    DecodedVideoFrame,
    FrameOverlaySampleView,
    FrameOverlayWindowView,
    PlaybackState,
    SceneVideoDescriptorView,
    SyncPreviewSettingsView,
)
from hmet_analyzer.application.errors import UserError
from hmet_analyzer.application.ports.epoch_port import EpochPort
from hmet_analyzer.application.ports.video_decoder_port import VideoDecoderPort
from hmet_analyzer.infrastructure.observability.review_playback_perf import (
    ReviewPlaybackMetrics,
)
from headgaze_v01.api.media import (
    VideoFrameTimeline,
    fallback_video_frame_timeline,
)
from PySide6.QtCore import QCoreApplication


logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class _EpochAnnotationContext:
    source: SceneVideoDescriptorView
    event_runs: tuple
    settings: SyncPreviewSettingsView
    design: Optional[EpochDesignView] = None
    section_revision: Optional[EpochSectionRevisionView] = None
    section_revision_matches_source: bool = True


@dataclass(frozen=True)
class _FixationOverlayInterval:
    """Display interval for one transferred fixation.

    ``sample`` belongs to the fixation rather than to any single frame:
    the frame index stays the authoritative join key and the interval
    answers which fixation is active on every displayed frame between
    ``start_frame`` and ``end_frame`` (inclusive).
    """

    start_frame: int
    end_frame: int
    sample: FrameOverlaySampleView
    fixation_identity: str
    end_time_us: Optional[int] = None


def _initial_load_callback(method):
    """Propagate the explicitly captured open scope through queued Qt callbacks."""
    @wraps(method)
    def wrapped(self, *args, **kwargs):
        scope = getattr(self, "_initial_load_scope", None)
        if scope is not None:
            return scope.run(method, self, *args, **kwargs)
        return method(self, *args, **kwargs)
    return wrapped


@dataclass(frozen=True)
class PreparedGazeSamples:
    """Gaze samples converted and sorted off the GUI thread."""

    source_id: str
    by_key: dict
    timestamps_us: tuple[int, ...]
    samples: tuple[object, ...]
    overlay_samples: tuple[FrameOverlaySampleView, ...]


class EpochLabelingController(QObject):
    """Keep Epoch edits revision-pinned and video playback frame-indexed.

    ``frame_idx`` is the only authoritative video join key.  This controller
    intentionally sends ``-1`` to the decoder's exact-frame API so FFmpeg uses
    index selection rather than an FPS-derived timestamp; no calculated time is
    displayed or persisted.
    """

    _MAX_TRAIL_SAMPLES = 32
    _MAX_MAPPING_CACHE_ENTRIES = 256
    _MAX_MAPPING_INTERVAL_ENTRIES = 1024

    initial_load_finished = Signal(str, str, int, object)
    _initial_overlay_failed_requested = Signal(object, int)
    recordings_loaded = Signal(object)
    source_loaded = Signal(object)
    frame_timeline_loaded = Signal(object)
    labels_loaded = Signal(object)
    revision_loaded = Signal(object)
    design_loaded = Signal(object)
    design_edit_finished = Signal(object)  # EpochDesignEditView, or None when it failed
    # A removal that saved work still uses: (EditEpochDesignCommand, EpochDesignUsageView).
    # Emitted before design_edit_finished(None); the page asks, then resends with cascade.
    design_removal_confirm_requested = Signal(object, object)
    # A confirmed removal released epochs, zone bindings or marker rules (project_id).
    design_items_released = Signal(str)
    section_revision_loaded = Signal(object)
    export_result_loaded = Signal(object)
    frame_ready = Signal(object)
    playback_state_changed = Signal(object)
    draft_state_changed = Signal(object)
    save_state_changed = Signal(object)
    annotation_context_ready_changed = Signal(bool)
    import_capability_loaded = Signal(object)
    event_runs_loaded = Signal(object)
    overlay_window_loaded = Signal(object)
    settings_loaded = Signal(object)
    thumbnail_frames_ready = Signal(object)
    error_occurred = Signal(object)
    # Experiment marker workflow (marker-driven Epoch segmentation).
    markers_loaded = Signal(object)
    marker_candidates_loaded = Signal(tuple)
    marker_rules_loaded = Signal(object)
    segmentation_preview_loaded = Signal(object)
    segmentation_saved = Signal(object)
    marker_error_occurred = Signal(object)
    epoch_batch_started = Signal(object)
    epoch_batch_item_completed = Signal(int, int, object)
    epoch_batch_finished = Signal(object)
    epoch_batch_progress_changed = Signal(int, str)

    _source_resolved_requested = Signal(object, int)
    _frame_timeline_loaded_requested = Signal(object, int)
    _source_load_failed_requested = Signal(object, int)
    _annotation_context_loaded_requested = Signal(object, int)
    _annotation_context_failed_requested = Signal(object, object, int)
    _first_frame_failed_requested = Signal(object, int, int)
    _frame_decoded_requested = Signal(object, int)
    _seek_frame_decoded_requested = Signal(object, int, int, int)
    _seek_failed_requested = Signal(object, int, int, int)
    _decode_finished_requested = Signal(int, int)
    _design_saved_requested = Signal(object, int)
    _design_edit_done_requested = Signal(object, object)
    _section_revision_saved_requested = Signal(object, int)
    _section_context_refreshed_requested = Signal(object, object, int)
    _export_result_requested = Signal(object, int)
    _metadata_loaded_requested = Signal(object, object, int)
    _overlay_loaded_requested = Signal(object, int)
    _dynamic_overlay_result = Signal(object, int, int, object)
    _mapping_frame_loaded_requested = Signal(object, int, int)
    _thumbnail_frames_requested = Signal(object, int)
    _settings_saved_requested = Signal(object, int)
    _state_requested = Signal(object)
    _save_state_requested = Signal(object)
    _error_requested = Signal(object)
    _markers_loaded_requested = Signal(object)
    _marker_candidates_loaded_requested = Signal(tuple)
    _marker_imported_requested = Signal(object)
    _marker_rules_loaded_requested = Signal(object)
    _segmentation_preview_loaded_requested = Signal(object)
    _segmentation_saved_requested = Signal(object)
    _marker_error_requested = Signal(object, int)

    def __init__(
        self,
        epoch_port: EpochPort,
        video_port,
        decoder: VideoDecoderPort,
        mapping_port=None,
        parent: Optional[QObject] = None,
        source_port=None,
        marker_port=None,
    ) -> None:
        super().__init__(parent)
        self._epoch_port = epoch_port
        self._video_port = video_port
        self._source_port = source_port
        self._decoder = decoder
        self._mapping_port = mapping_port
        self._marker_port = marker_port
        self._project_id: Optional[str] = None
        self._recording_id: Optional[str] = None
        self._source: Optional[SceneVideoDescriptorView] = None
        self._frame_timeline: VideoFrameTimeline | None = None
        self._revision: Optional[EpochAnnotationRevisionView] = None
        self._design: Optional[EpochDesignView] = None
        self._section_revision: Optional[EpochSectionRevisionView] = None
        self._labels = ()
        self._annotation_context_complete = False
        self._annotation_context_source_identity = None
        self._section_revision_matches_source = False
        self._generation = 0
        self._initial_load_generation = -1
        self._initial_load_pending: set[str] = set()
        self._initial_load_errors: list[object] = []
        self._initial_load_scope = None
        self._current_frame_index = 0
        self._playback_state = PlaybackState.EMPTY
        self._save_state = EpochSaveState.IDLE
        self._is_playing = False
        self._playback_rate = 1.0
        self._playback_frame_credit = 0.0
        self._playback_last_tick_at: Optional[float] = None
        self._playback_anchor_wall_at: Optional[float] = None
        self._playback_anchor_time_us = 0
        self._playback_pending_frame: DecodedVideoFrame | None = None
        self._resume_after_seek = False
        # Playback uses one continuous FFmpeg pipe.  Seeking remains exact
        # and frame-index based, but opening an FFmpeg process for every
        # displayed frame makes ordinary 1× playback substantially slower
        # than the source video.
        self._frame_queue: queue.Queue[DecodedVideoFrame] = queue.Queue(maxsize=6)
        self._stream_session_id = 0
        self._stream_decoder_active = False
        self._stream_cancel_event: Optional[threading.Event] = None
        self._stream_thread: Optional[threading.Thread] = None
        # FFmpegVideoDecoder has one active request per decoder instance.
        # Serialize the stream and exact-seek owners so a cancelled stream
        # cannot start a new decoder request after a timeline seek has begun.
        self._decoder_use_lock = threading.Lock()
        self._decode_in_flight = False
        self._exact_worker_lock = threading.Lock()
        self._exact_worker_active = False
        self._pending_exact_request: Optional[
            tuple[SceneVideoDescriptorView, int, int, bool, Optional[int], int]
        ] = None
        self._seek_request_id = 0
        self._active_seek_request_id = 0
        # A seek is asynchronous.  Keep the target requested by the step
        # buttons so rapid clicks advance from the user's latest intended
        # frame rather than repeatedly targeting the last completed frame.
        self._pending_step_target: Optional[int] = None
        # Target of the in-flight exact seek; ``capture_frame_index`` reports
        # it until the decoded frame lands so frame capture never returns the
        # previously displayed frame while a seek/step is still decoding.
        self._seek_target_frame: Optional[int] = None
        self._decode_serial = 0
        self._active_decode_serial = 0
        self._last_frame: Optional[DecodedVideoFrame] = None
        self._frame_time_by_index: dict[int, int] = {}
        self._overlay_samples_by_frame: dict[int, tuple[FrameOverlaySampleView, ...]] = {}
        self._overlay_timestamps_us: tuple[int, ...] = ()
        self._overlay_samples_sorted: tuple[FrameOverlaySampleView, ...] = ()
        self._overlay_indexed_frame_count = 0
        # Fixation transfer rows describe a frame interval, not a single
        # frame.  Intervals stay sorted by start so the active fixation for
        # any displayed frame can be found with a binary search.
        self._fixation_overlay_intervals: tuple[_FixationOverlayInterval, ...] = ()
        self._fixation_interval_starts: list[int] = []
        self._fixation_interval_max_ends: list[int] = []
        self._fixation_mapping_layers: dict[
            tuple[object, ...], tuple[tuple[object, ...], tuple[object, ...]]
        ] = {}
        self._fixation_mapping_layers_dirty = False
        self._mapping_interval_starts: list[int] = []
        self._mapping_interval_keys: list[tuple] = []
        self._mapping_interval_max_ends: list[int] = []
        # The source catalog and immutable transfer rows are loaded by two
        # independent workers.  Keep an external overlay pending when its
        # rows arrive before the source-specific decoder descriptor; without
        # this hand-off the first external Epoch frame could silently lose
        # its mapped fixation overlay.
        self._pending_analysis_source_overlay: tuple[str, tuple[dict, ...]] | None = None
        self._pending_gaze_samples_by_source: dict[str, list[tuple[bool, tuple[object, ...]]]] = {}
        self._gaze_samples_source_id: Optional[str] = None
        self._gaze_samples_by_key: dict[tuple[int, str], object] = {}
        self._gaze_samples_prepared: Optional[PreparedGazeSamples] = None
        self._gaze_samples_sorted: tuple[object, ...] = ()
        self._gaze_timestamps_us: tuple[int, ...] = ()
        self._gaze_overlay_samples_sorted: tuple[FrameOverlaySampleView, ...] = ()
        self._analysis_source_overlay_rows: tuple[dict, ...] = ()
        self._analysis_source_input_audit: tuple[dict, ...] = ()
        self._mapping_frame_cache: dict[int, object] = {}
        self._mapping_requested_frames: set[int] = set()
        self._mapping_frame_inflight: Optional[int] = None
        self._mapping_frame_pending: Optional[int] = None
        self._show_mapping_mask = False
        self._show_semantic_overlay = False
        self._mapping_run_ids: tuple[str, ...] = ()
        self._event_runs = ()
        self._selected_event_run_id: Optional[str] = None
        self._dynamic_overlay_serial = 0
        self._dynamic_overlay_pending = None
        self._overlay_range = None
        self._settings = SyncPreviewSettingsView()
        self._thumbnail_cache: dict[int, DecodedVideoFrame] = {}
        self._thumbnail_in_flight = False
        self._thumbnail_cancel_event: Optional[threading.Event] = None
        self._thumbnail_decoder_active = False
        self._perf = ReviewPlaybackMetrics("epoch_playback")
        self._first_frame_decode_ms: float = 0.0
        self._last_decode_frame_ms: float = 0.0
        self._stream_startup_ms: float = 0.0
        self._last_emit_presentation_ms: float = 0.0
        self._last_gaze_trail_ms: float = 0.0
        self._last_perf_log_at: float = 0.0
        self._playback_started_at: Optional[float] = None
        self._playback_frames_presented: int = 0
        self._playback_dropped_frames: int = 0
        self._mapping_requests_dispatched: int = 0
        self._mapping_cache_hits: int = 0
        self._mapping_dropped_requests: int = 0
        self._shutting_down = False
        self._shutdown_complete = False
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._on_play_tick)
        self._source_resolved_requested.connect(self._on_source_resolved)
        self._frame_timeline_loaded_requested.connect(self._on_frame_timeline_loaded)
        self._source_load_failed_requested.connect(self._on_source_load_failed)
        self._annotation_context_loaded_requested.connect(self._on_annotation_context_loaded)
        self._annotation_context_failed_requested.connect(self._on_annotation_context_failed)
        self._first_frame_failed_requested.connect(self._on_first_frame_failed)
        self._frame_decoded_requested.connect(self._on_frame_decoded)
        self._seek_frame_decoded_requested.connect(self._on_seek_frame_decoded)
        self._seek_failed_requested.connect(self._on_seek_failed)
        self._decode_finished_requested.connect(self._on_decode_finished)
        self._design_saved_requested.connect(self._on_design_saved)
        self._design_edit_done_requested.connect(self._on_design_edit_done)
        self._section_revision_saved_requested.connect(self._on_section_revision_saved)
        self._section_context_refreshed_requested.connect(self._on_section_context_refreshed)
        self._export_result_requested.connect(self._on_export_result)
        self._metadata_loaded_requested.connect(self._on_metadata_loaded)
        self._overlay_loaded_requested.connect(self._on_overlay_loaded)
        self._dynamic_overlay_result.connect(self._on_dynamic_overlay_result)
        self._initial_overlay_failed_requested.connect(self._on_initial_overlay_failed)
        self._mapping_frame_loaded_requested.connect(self._on_mapping_frame_loaded)
        self._thumbnail_frames_requested.connect(self._on_thumbnail_frames)
        self._settings_saved_requested.connect(self._on_settings_saved)
        self._state_requested.connect(self._set_state)
        self._save_state_requested.connect(self._set_save_state)
        self._error_requested.connect(self.error_occurred)
        self._markers_loaded_requested.connect(self._on_markers_loaded)
        self._marker_candidates_loaded_requested.connect(self._on_marker_candidates_loaded)
        self._marker_imported_requested.connect(self._on_marker_imported)
        self._marker_rules_loaded_requested.connect(self._on_marker_rules_loaded)
        self._segmentation_preview_loaded_requested.connect(self._on_segmentation_preview_loaded)
        self._segmentation_saved_requested.connect(self._on_segmentation_saved)
        self._marker_error_requested.connect(self._on_marker_error)

    def _safe_emit(self, signal, *args) -> None:
        safe_emit(self, signal, *args)

    def _run_with_generation(
        self,
        fn: Callable[[], Any],
        on_ok: Callable[[Any], None],
        on_err: Callable[[Exception], None],
        generation: Optional[int] = None,
    ) -> None:
        """Run ``fn`` on a daemon thread with both callbacks generation-gated.

        ``on_ok(result)`` / ``on_err(error)`` run only while ``generation``
        still matches the controller generation; ``on_err`` receives the raw
        exception, so callers keep their own ``UserError`` wrapping.  Pass an
        explicit ``generation`` when the caller's scope was captured before the
        thread start (recording/source load flows).
        """
        if generation is None:
            generation = self._generation

        def worker() -> None:
            try:
                result = fn()
            except Exception as error:
                if generation == self._generation:
                    on_err(error)
                return
            if generation == self._generation:
                on_ok(result)

        threading.Thread(target=worker, daemon=True).start()

    @property
    def is_playing(self) -> bool:
        return self._is_playing

    @property
    def generation(self) -> int:
        return self._generation

    @property
    def current_frame_index(self) -> int:
        return self._current_frame_index

    @property
    def capture_frame_index(self) -> int:
        """Frame an In/Out capture should use right now.

        While an exact seek or frame step is still decoding, this is the
        requested target (what the user just asked to see); otherwise it is
        the frame currently presented, including during playback.
        """
        if self._active_seek_request_id and self._seek_target_frame is not None:
            return int(self._seek_target_frame)
        return int(self._current_frame_index)

    @property
    def current_recording_id(self) -> Optional[str]:
        return self._recording_id

    @property
    def design(self) -> Optional[EpochDesignView]:
        return self._design

    @property
    def current_section_revision_id(self) -> Optional[str]:
        return self._section_revision.epoch_revision_id if self._section_revision else None

    @property
    def playback_state(self) -> PlaybackState:
        return self._playback_state

    @property
    def save_state(self) -> EpochSaveState:
        return self._save_state

    @property
    def source(self) -> Optional[SceneVideoDescriptorView]:
        return self._source

    @property
    def revision(self) -> Optional[EpochAnnotationRevisionView]:
        return self._revision

    @property
    def annotation_context_ready(self) -> bool:
        """Whether this source has a complete, source-compatible edit context.

        A missing initial revision is compatible and still permits creating
        the first span.  An old revision from a different source or video is
        kept out of the editor and leaves writes disabled.
        """
        source = self._source
        return bool(
            self._annotation_context_complete
            and source is not None
            and self._annotation_context_source_identity == self._source_identity(source)
            and self._section_revision_matches_source
        )

    def _reset_annotation_context_state(self) -> None:
        self._annotation_context_complete = False
        self._annotation_context_source_identity = None
        self._section_revision_matches_source = False
        self.annotation_context_ready_changed.emit(False)

    @property
    def event_runs(self):
        return self._event_runs

    @property
    def selected_event_run_id(self) -> Optional[str]:
        return self._selected_event_run_id

    @property
    def settings(self) -> SyncPreviewSettingsView:
        return self._settings

    def update_ports(self, epoch_port: EpochPort, video_port, source_port=None, marker_port=None) -> None:
        self.pause()
        self._stop_thumbnail_worker()
        with self._exact_worker_lock:
            self._pending_exact_request = None
        self._decoder.cancel()
        self._generation += 1
        self._seek_request_id += 1
        self._epoch_port = epoch_port
        self._video_port = video_port
        if source_port is not None:
            self._source_port = source_port
        if marker_port is not None:
            self._marker_port = marker_port
        self._project_id = ""
        self._recording_id = ""
        self._source = None
        self._frame_timeline = None
        self._revision = None
        self._design = None
        self._section_revision = None
        self._last_frame = None
        self._decode_in_flight = False
        self._thumbnail_cache.clear()
        self._clear_overlay_state()
        self._clear_gaze_samples_state()
        self._current_frame_index = 0
        self._pending_step_target = None
        self._reset_annotation_context_state()
        self._set_state(PlaybackState.EMPTY)

    def update_source_port(self, source_port) -> None:
        """Rebind the recording-level analysis source resolver."""
        self._source_port = source_port

    @property
    def analysis_source_overlay_rows(self) -> tuple[dict, ...]:
        """Raw source rows retained for provenance/audit, including rejects."""
        return self._analysis_source_overlay_rows

    @property
    def analysis_source_input_audit(self) -> tuple[dict, ...]:
        """Rows rejected from overlay presentation, plus boundary fallbacks.

        Hard rejects (unusable frame or coordinates) and fixation intervals
        that fell back to the start frame (missing/invalid
        ``action_frame_end``) are reported here with distinct
        ``audit_reason`` values.
        """
        return self._analysis_source_input_audit

    def set_analysis_source_overlay(self, source_id: str | None, rows=()) -> None:
        """Install fixation-transfer rows for the currently loaded source.

        The rows are already normalized by ``AnalysisSourcePort``.  This
        method only builds frame-indexed presentation DTOs and fixation
        display intervals; no mapping math or CSV access occurs in the
        controller.
        """
        normalized_source_id = str(source_id or "original_scene")
        normalized_rows = tuple(rows or ())
        if str(getattr(self._source, "analysis_source_id", "original_scene")) != normalized_source_id:
            # ``load_recording`` clears this pending state when a new
            # recording generation starts.  It is therefore safe to retain
            # rows only for the descriptor currently being resolved.
            self._pending_analysis_source_overlay = (
                normalized_source_id,
                normalized_rows,
            )
            return
        self._pending_analysis_source_overlay = None
        self._analysis_source_overlay_rows = tuple(dict(row) for row in normalized_rows)
        input_audit: list[dict] = []
        intervals: list[_FixationOverlayInterval] = []
        self._clear_overlay_state()
        for row_index, row in enumerate(normalized_rows):
            audit_identity = {
                "row_index": row_index,
                "event_id": str(row.get("event_id") or ""),
                "transfer_fixation_id": str(row.get("transfer_fixation_id") or ""),
                "mapping_status": str(row.get("mapping_status") or ""),
                "mapping_reason": str(row.get("mapping_reason") or row.get("reason") or ""),
            }
            try:
                frame_index = int(float(row.get("action_frame_start")))
                frame_time_us = int(float(row.get("action_onset_us")))
                gaze_x = float(row.get("action_gaze_x"))
                gaze_y = float(row.get("action_gaze_y"))
            except (AttributeError, TypeError, ValueError):
                input_audit.append({
                    **audit_identity,
                    "audit_reason": "coordinate_or_frame_unavailable",
                })
                continue
            if not (math.isfinite(gaze_x) and math.isfinite(gaze_y)):
                input_audit.append({
                    **audit_identity,
                    "audit_reason": "coordinate_non_finite",
                })
                continue
            if frame_index < 0:
                input_audit.append({
                    **audit_identity,
                    "audit_reason": "frame_index_out_of_range",
                })
                continue
            end_time_us: Optional[int] = None
            try:
                raw_offset = row.get("action_offset_us")
                if raw_offset not in (None, ""):
                    end_time_us = int(float(raw_offset))
            except (AttributeError, TypeError, ValueError):
                end_time_us = None
            transfer_fixation_id = None
            try:
                raw_transfer_fixation_id = row.get("transfer_fixation_id")
                if raw_transfer_fixation_id not in (None, ""):
                    transfer_fixation_id = int(float(raw_transfer_fixation_id))
            except (AttributeError, TypeError, ValueError):
                # A malformed local fixation identifier must not prevent the
                # mapped point from being displayed.  Frame/time/coordinate
                # fields above are the authoritative presentation join key.
                transfer_fixation_id = None
            try:
                mapping_confidence = float(row.get("mapping_confidence"))
            except (AttributeError, TypeError, ValueError):
                mapping_confidence = None
            confidence_level = str(row.get("confidence_level") or "UNAVAILABLE")
            mapping_reason = str(row.get("mapping_reason") or row.get("reason") or "") or None
            manual_review_required = str(
                row.get("manual_review_required", row.get("mapping_manual_review_required", ""))
            ).strip().casefold() in {
                "1", "true", "yes", "y", "t"
            }
            evidence_backed = str(
                row.get("evidence_backed", row.get("mapping_evidence_backed", ""))
            ).strip().casefold() in {
                "1", "true", "yes", "y", "t"
            }
            if "evidence_backed" not in row and "mapping_evidence_backed" not in row:
                evidence_backed = bool(
                    not manual_review_required and confidence_level.upper() != "VERY_LOW"
                )
            self._frame_time_by_index[frame_index] = frame_time_us
            sample = FrameOverlaySampleView(
                frame_index=frame_index,
                frame_time_us=frame_time_us,
                sample_id=transfer_fixation_id,
                gaze_x=gaze_x,
                gaze_y=gaze_y,
                gaze_valid=True,
                candidate_available=True,
                mapping_valid=(
                    str(row.get("mapping_valid", "")).strip().casefold()
                    in {"1", "true", "yes", "y", "t"}
                    if row.get("mapping_valid") not in (None, "")
                    else None
                ),
                coordinate_space="action_px",
                position_unit="px",
                event_type="fixation",
                event_index=None,
                frame_time_source="fixation_centroid_fallback",
                frame_time_available=True,
                mapping_confidence=mapping_confidence,
                confidence_level=confidence_level,
                mapping_reason=mapping_reason,
                manual_review_required=manual_review_required,
                evidence_backed=evidence_backed,
            )
            self._overlay_samples_by_frame.setdefault(frame_index, ())
            self._overlay_samples_by_frame[frame_index] = (
                *self._overlay_samples_by_frame.get(frame_index, ()),
                sample,
            )
            end_frame = self._resolve_interval_end_frame(
                row, frame_index, audit_identity, input_audit
            )
            fixation_identity = (
                str(transfer_fixation_id) if transfer_fixation_id is not None else f"row:{row_index}"
            )
            intervals.append(
                _FixationOverlayInterval(
                    start_frame=frame_index,
                    end_frame=end_frame,
                    sample=sample,
                    fixation_identity=fixation_identity,
                    end_time_us=end_time_us,
                )
            )
        intervals.sort(key=lambda item: (item.start_frame, item.end_frame, item.fixation_identity))
        self._fixation_overlay_intervals = tuple(intervals)
        self._fixation_interval_starts = [item.start_frame for item in intervals]
        max_ends: list[int] = []
        running_max = -1
        for interval in intervals:
            running_max = max(running_max, interval.end_frame)
            max_ends.append(running_max)
        self._fixation_interval_max_ends = max_ends
        self._rebuild_overlay_trail_index()
        self._analysis_source_input_audit = tuple(input_audit)
        if self._last_frame is not None:
            self._emit_frame_presentation(self._last_frame)

    def set_analysis_source_gaze_samples(
        self,
        source_id: str | None,
        samples=(),
        *,
        replace: bool = True,
    ) -> None:
        """Install per-frame gaze transfer samples for the active analysis source."""
        normalized_source_id = str(source_id or "original_scene")
        normalized_samples = tuple(samples or ())
        if (
            self._source is None
            or self._analysis_source_id(self._source) != normalized_source_id
        ):
            if replace:
                self._pending_gaze_samples_by_source[normalized_source_id] = [
                    (True, normalized_samples)
                ]
            else:
                self._pending_gaze_samples_by_source.setdefault(
                    normalized_source_id, []
                ).append((False, normalized_samples))
            return
        self._pending_gaze_samples_by_source.pop(normalized_source_id, None)
        self._apply_gaze_samples_batch(
            normalized_source_id, normalized_samples, replace=replace
        )
        self._rebuild_gaze_samples_index()
        if self._last_frame is not None:
            self._emit_frame_presentation(self._last_frame, request_mapping=False)

    @classmethod
    def prepare_gaze_samples(
        cls,
        source_id: str,
        batches: Sequence[Sequence[object]],
        fps: float,
    ) -> PreparedGazeSamples:
        """Convert sample batches for ``install_gaze_samples``; safe in a worker.

        The result equals passing the batches to ``set_analysis_source_gaze_samples``
        one by one, the first with ``replace=True``.
        """
        by_key: dict = {}
        for batch in batches:
            cls._add_gaze_samples(by_key, batch, fps, yield_every=250)
        return PreparedGazeSamples(str(source_id), by_key, *cls._sort_gaze_samples(by_key))

    def install_gaze_samples(self, prepared: PreparedGazeSamples) -> None:
        """Show prepared samples if they belong to the loaded source."""
        if (
            self._source is None
            or self._analysis_source_id(self._source) != prepared.source_id
            or self._gaze_samples_prepared is prepared
        ):
            return
        # Waiting batches are older and would replace these samples.
        self._pending_gaze_samples_by_source.pop(prepared.source_id, None)
        self._gaze_samples_source_id = prepared.source_id
        # Label Epoch and GPS Epoch can share one prepared result.
        self._gaze_samples_by_key = dict(prepared.by_key)
        self._gaze_timestamps_us = prepared.timestamps_us
        self._gaze_samples_sorted = prepared.samples
        self._gaze_overlay_samples_sorted = prepared.overlay_samples
        self._gaze_samples_prepared = prepared
        if self._last_frame is not None:
            self._emit_frame_presentation(self._last_frame, request_mapping=False)

    def _apply_gaze_samples_batch(
        self,
        source_id: str,
        samples: tuple[object, ...],
        *,
        replace: bool,
    ) -> None:
        self._gaze_samples_prepared = None
        if replace or self._gaze_samples_source_id != source_id:
            self._gaze_samples_by_key.clear()
            self._gaze_samples_source_id = source_id
        fps = float(getattr(self._source, "fps", 0.0) or 0.0)
        self._add_gaze_samples(self._gaze_samples_by_key, samples, fps)

    @classmethod
    def _add_gaze_samples(
        cls,
        by_key: dict,
        samples: Sequence[object],
        fps: float,
        *,
        yield_every: int = 0,
    ) -> None:
        for index, item in enumerate(samples):
            if yield_every and index and index % yield_every == 0:
                # A worker that never pauses freezes the GUI thread anyway: each
                # GUI call then waits for Python's interpreter lock.
                sleep(0.001)
            normalized = cls._normalize_gaze_sample(item, index=index, fps=fps)
            if normalized is None:
                continue
            key, raw_item, overlay_sample = normalized
            by_key[key] = (raw_item, overlay_sample)

    @staticmethod
    def _sort_gaze_samples(by_key: dict) -> tuple[tuple, tuple, tuple]:
        """Return timestamps, samples and overlay samples in time order."""
        ordered_keys = sorted(by_key)
        return (
            tuple(key[0] for key in ordered_keys),
            tuple(by_key[key][0] for key in ordered_keys),
            tuple(by_key[key][1] for key in ordered_keys),
        )

    @staticmethod
    def _normalize_gaze_sample(
        item: object,
        *,
        index: int,
        fps: float,
    ) -> Optional[tuple[tuple[int, str], object, FrameOverlaySampleView]]:
        if isinstance(item, FrameOverlaySampleView):
            if item.frame_time_us is None:
                return None
            timestamp_us = int(item.frame_time_us)
            sample_id = int(item.sample_id) if item.sample_id is not None else None
            identity = (
                f"sample:{sample_id}"
                if sample_id is not None
                else f"display:{item.event_id}:{item.transfer_fixation_id}:{item.frame_index}:{item.display_method}"
                if item.event_id is not None or item.transfer_fixation_id is not None or item.display_method is not None
                else f"display:{item.frame_index}:{index}"
            )
            overlay_sample = replace(
                item,
                frame_time_us=timestamp_us,
                sample_id=sample_id,
                frame_time_source=item.frame_time_source or "gaze_transfer",
                frame_time_available=True,
            )
            return (timestamp_us, identity), item, overlay_sample

        def _val(*keys: str):
            for key in keys:
                val = item.get(key) if isinstance(item, dict) else getattr(item, key, None)
                if val not in (None, ""):
                    return val
            return None

        raw_ts_us = _val("display_time_us", "frame_time_us", "timestamp_us")
        raw_ts_ms = _val("timestamp_ms")
        raw_ts_sec = _val("action_time_sec")
        try:
            if raw_ts_us is not None:
                timestamp_us = int(round(float(raw_ts_us)))
            elif raw_ts_ms is not None:
                timestamp_us = int(round(float(raw_ts_ms) * 1000.0))
            elif raw_ts_sec is not None:
                timestamp_us = int(round(float(raw_ts_sec) * 1_000_000.0))
            else:
                return None
        except (TypeError, ValueError):
            return None

        raw_sample_id = _val("sample_id")
        try:
            sample_id = int(float(raw_sample_id)) if raw_sample_id is not None else None
        except (TypeError, ValueError):
            sample_id = None

        raw_gaze_valid = _val(
            "source_gaze_valid", "gaze_valid", "raw_gaze_valid", "valid"
        )
        raw_mapping_valid = _val("mapping_valid")

        def _flag(value, default=False):
            if value is None:
                return default
            if isinstance(value, str):
                return value.strip().casefold() not in {"", "0", "false", "no", "n", "f"}
            return bool(value)

        gaze_valid = _flag(
            raw_gaze_valid,
            _flag(raw_mapping_valid, True),
        )

        raw_x = _val("x_px", "gaze_x", "action_gaze_x")
        raw_y = _val("y_px", "gaze_y", "action_gaze_y")
        gaze_x: Optional[float] = None
        gaze_y: Optional[float] = None
        if raw_x is not None and raw_y is not None:
            try:
                gx = float(raw_x)
                gy = float(raw_y)
                if math.isfinite(gx) and math.isfinite(gy):
                    gaze_x = gx
                    gaze_y = gy
                else:
                    gaze_valid = False
            except (TypeError, ValueError):
                gaze_valid = False
        else:
            gaze_valid = False

        raw_candidate_available = _val("candidate_available")
        candidate_available = _flag(
            raw_candidate_available,
            default=(gaze_x is not None and gaze_y is not None and gaze_valid),
        ) and gaze_x is not None and gaze_y is not None
        mapping_valid = (
            _flag(raw_mapping_valid)
            if raw_mapping_valid is not None
            else None
        )

        raw_conf = _val("confidence", "mapping_confidence")
        try:
            mapping_confidence = float(raw_conf) if raw_conf is not None else None
        except (TypeError, ValueError):
            mapping_confidence = None

        coord_space = str(_val("coordinate_space") or "action_px")
        raw_frame_index = _val("action_frame_index", "display_action_frame_index", "frame_index")
        try:
            approx_frame_index = (
                int(float(raw_frame_index))
                if raw_frame_index is not None
                else max(0, int(round((timestamp_us / 1_000_000.0) * fps)))
                if fps > 0
                else 0
            )
        except (TypeError, ValueError):
            approx_frame_index = 0
        event_id = _val("event_id")
        fixation_id = _val("transfer_fixation_id")
        display_method = _val("display_method")
        confidence_level = str(_val("confidence_level") or "UNAVAILABLE")
        mapping_reason = _val("mapping_reason", "mapping_manual_review_reason", "reason")
        manual_review_required = _flag(
            _val("manual_review_required", "mapping_manual_review_required")
        )
        evidence_backed = _flag(
            _val("evidence_backed", "mapping_evidence_backed")
        )
        source_sample_ids = tuple(_val("source_sample_ids") or ())
        synthetic = bool(_val("is_synthetic"))
        display_only = bool(_val("display_only"))
        identity = (
            f"sample:{sample_id}"
            if sample_id is not None
            else f"display:{event_id}:{fixation_id}:{approx_frame_index}:{display_method}"
            if event_id is not None or fixation_id is not None or display_method is not None
            else f"display:{approx_frame_index}:{index}"
        )
        overlay_sample = FrameOverlaySampleView(
            frame_index=approx_frame_index,
            frame_time_us=timestamp_us,
            sample_id=sample_id,
            gaze_x=gaze_x,
            gaze_y=gaze_y,
            gaze_valid=gaze_valid,
            candidate_available=candidate_available,
            mapping_valid=mapping_valid,
            coordinate_space=coord_space,
            position_unit="px",
            event_type="fixation" if synthetic or display_only else None,
            event_index=None,
            frame_time_source=(
                "derived_fixation_display_pts"
                if synthetic or display_only
                else "gaze_transfer"
            ),
            frame_time_available=True,
            mapping_confidence=mapping_confidence,
            confidence_level=confidence_level,
            mapping_reason=str(mapping_reason) if mapping_reason is not None else None,
            manual_review_required=manual_review_required,
            evidence_backed=evidence_backed,
            is_synthetic=synthetic,
            display_only=display_only,
            exclude_from_statistics=(
                display_only
                or synthetic
                or bool(_val("exclude_from_statistics"))
            ),
            source_sample_ids=tuple(int(value) for value in source_sample_ids),
            display_method=str(display_method) if display_method is not None else None,
            event_id=str(event_id) if event_id is not None else None,
            transfer_fixation_id=str(fixation_id) if fixation_id is not None else None,
        )
        return (timestamp_us, identity), item, overlay_sample

    def _clear_gaze_samples_state(self) -> None:
        self._gaze_samples_prepared = None
        self._gaze_samples_source_id = None
        self._gaze_samples_by_key.clear()
        self._gaze_samples_sorted = ()
        self._gaze_timestamps_us = ()
        self._gaze_overlay_samples_sorted = ()

    def _rebuild_gaze_samples_index(self) -> None:
        (
            self._gaze_timestamps_us,
            self._gaze_samples_sorted,
            self._gaze_overlay_samples_sorted,
        ) = self._sort_gaze_samples(self._gaze_samples_by_key)

    def _gaze_sample_for_frame(
        self,
        frame_index: int,
        frame_time_us: Optional[int],
    ) -> Optional[FrameOverlaySampleView]:
        samples = self._gaze_overlay_samples_sorted
        timestamps = self._gaze_timestamps_us
        if not samples or frame_time_us is None:
            return None
        source = self._source
        timeline = self._video_timeline()
        if 0 <= int(frame_index) < len(timeline.frame_durations_us):
            frame_duration_us = int(timeline.frame_durations_us[int(frame_index)])
        else:
            fps = float(getattr(source, "fps", 0.0) or 0.0)
            safe_fps = fps if 0.1 <= fps <= 480.0 else 30.0
            frame_duration_us = round(1_000_000.0 / safe_fps)
        half_frame_us = max(1_000, frame_duration_us // 2)
        tolerance_us = min(half_frame_us, 50_000)

        target_us = int(frame_time_us)
        source_id = str(getattr(source, "analysis_source_id", "original_scene") or "original_scene")
        if source_id.startswith("sync:"):
            exact = [sample for sample in samples if int(sample.frame_index) == int(frame_index)]
            if not exact:
                # The frame sync map sometimes steps two synced frames for one scene
                # frame. A single frame between two frames with gaze shows the
                # previous frame's point instead of the gaze vanishing for a frame.
                frame_index = int(frame_index)
                previous = [sample for sample in samples if int(sample.frame_index) == frame_index - 1]
                if previous and any(int(sample.frame_index) == frame_index + 1 for sample in samples):
                    exact = previous
            if not exact:
                return None
            return next(
                (sample for sample in exact if not sample.is_synthetic),
                exact[0],
            )
        idx = bisect_left(timestamps, target_us)
        best_sample: Optional[FrameOverlaySampleView] = None
        best_diff: Optional[int] = None
        for candidate_idx in (idx - 1, idx):
            if 0 <= candidate_idx < len(samples):
                diff = abs(int(timestamps[candidate_idx]) - target_us)
                if best_diff is None or diff < best_diff:
                    best_diff = diff
                    best_sample = samples[candidate_idx]
        if best_sample is None or best_diff is None or best_diff > tolerance_us:
            return None
        return replace(best_sample, frame_index=int(frame_index))

    @staticmethod
    def _resolve_interval_end_frame(
        row: dict,
        start_frame: int,
        audit_identity: dict,
        input_audit: list[dict],
    ) -> int:
        """Resolve the inclusive display end frame for one transfer row.

        A missing or unusable ``action_frame_end`` degrades the interval to
        the start frame only and records the fallback in the input audit;
        it must never fail the whole page.
        """
        raw_end = row.get("action_frame_end")
        if raw_end is None or str(raw_end).strip() == "":
            input_audit.append({
                **audit_identity,
                "audit_reason": "frame_end_missing_fallback_to_start_frame",
            })
            return start_frame
        try:
            end_frame = int(float(raw_end))
        except (AttributeError, TypeError, ValueError):
            input_audit.append({
                **audit_identity,
                "audit_reason": "frame_end_invalid_fallback_to_start_frame",
            })
            return start_frame
        if end_frame < start_frame:
            input_audit.append({
                **audit_identity,
                "audit_reason": "frame_end_before_start_fallback_to_start_frame",
            })
            return start_frame
        return end_frame

    def set_mapping_overlay_options(self, show_mask: bool, show_semantic: bool) -> None:
        self._show_mapping_mask = bool(show_mask)
        self._show_semantic_overlay = bool(show_semantic)
        if not (self._show_mapping_mask or self._show_semantic_overlay):
            self._mapping_frame_pending = None
        if self._last_frame is not None:
            self._request_mapping_frame_data(self._last_frame.frame_index)
            self._emit_frame_presentation(self._last_frame)

    def set_mapping_run_ids(self, mapping_run_ids) -> None:
        """Bind Epoch overlays to the completed AOI Mapping runs for its recording."""
        normalized = tuple(
            dict.fromkeys(
                str(run_id).strip() for run_id in tuple(mapping_run_ids or ())
                if str(run_id).strip()
            )
        )
        if normalized == self._mapping_run_ids:
            return
        self._mapping_run_ids = normalized
        self._mapping_frame_cache.clear()
        self._mapping_requested_frames.clear()
        self._mapping_frame_inflight = None
        self._mapping_frame_pending = None
        self._fixation_mapping_layers.clear()
        if self._last_frame is not None:
            self._request_mapping_frame_data(self._last_frame.frame_index)
            self._emit_frame_presentation(self._last_frame)

    def set_mapping_frame_data(self, data) -> None:
        """Accept the shared ReviewController's frame-validated Mapping DTO."""
        if self._shutting_down or self._last_frame is None:
            return
        frame_index = getattr(data, "frame_index", None)
        if (
            str(getattr(data, "project_id", "") or "") != str(self._project_id or "")
            or str(getattr(data, "recording_id", "") or "") != str(self._recording_id or "")
            or frame_index is None
        ):
            return
        normalized_index = int(frame_index)
        if self._mapping_frame_cache.get(normalized_index) == data:
            return
        self._store_mapping_frame_cache(normalized_index, data)
        # Register the full fixation interval even when this response no
        # longer matches the presented frame: a merged playback request can
        # skip the fixation's first frame, and this DTO is the only chance
        # to learn the stable ``frame_start/frame_end`` range.
        self._register_fixation_mapping_intervals(data)
        self._mapping_requested_frames.discard(normalized_index)
        if normalized_index != self._last_frame.frame_index:
            self._mapping_dropped_requests += 1
            self._perf.increment("mapping_frame_stale_ignored")
            return
        self._emit_frame_presentation(self._last_frame, request_mapping=False)

    def load_project_recordings(self, project_id: str, active_recording_id: Optional[str] = None) -> None:
        try:
            choices = tuple(self._video_port.list_recording_choices(project_id))
        except UserError as error:
            self._set_state(PlaybackState.ERROR)
            self.error_occurred.emit(error)
            return
        self.set_recording_choices(project_id, choices, active_recording_id)

    def set_recording_choices(
        self,
        project_id: str,
        choices,
        active_recording_id: Optional[str] = None,
    ) -> None:
        """Apply recording metadata that has already been loaded off-thread."""
        self._project_id = project_id
        self._generation += 1
        self._reset_annotation_context_state()
        self.pause()
        self._stop_thumbnail_worker()
        with self._exact_worker_lock:
            self._pending_exact_request = None
        self._decoder.cancel()
        self._decode_in_flight = False
        self._clear_overlay_state()
        self._clear_gaze_samples_state()
        self._analysis_source_overlay_rows = ()
        self._analysis_source_input_audit = ()
        self._pending_analysis_source_overlay = None
        self._pending_gaze_samples_by_source.clear()
        choices = tuple(choices)
        self.recordings_loaded.emit(choices)
        target = active_recording_id or (choices[0].recording_id if choices else None)
        if target is not None:
            self.load_recording(project_id, target)
            return
        self._recording_id = None
        self._source = None
        self._frame_timeline = None
        self._revision = None
        self._design = None
        self._section_revision = None
        self._last_frame = None
        self._event_runs = ()
        self._selected_event_run_id = None
        self._thumbnail_cache.clear()
        self._current_frame_index = 0
        self._pending_step_target = None
        self.source_loaded.emit(None)
        self.frame_timeline_loaded.emit(None)
        self.labels_loaded.emit(())
        self.revision_loaded.emit(None)
        self.design_loaded.emit(None)
        self.section_revision_loaded.emit(None)
        self.import_capability_loaded.emit(None)
        self.event_runs_loaded.emit(())
        self.settings_loaded.emit(SyncPreviewSettingsView())
        self._set_state(PlaybackState.EMPTY)

    def load_recording(self, project_id: str, recording_id: str) -> None:
        self.pause()
        self._stop_thumbnail_worker()
        with self._exact_worker_lock:
            self._pending_exact_request = None
        self._decoder.cancel()
        self._project_id = project_id
        self._recording_id = recording_id
        self._source = None
        self._frame_timeline = None
        self._revision = None
        self._design = None
        self._section_revision = None
        self._last_frame = None
        self._decode_in_flight = False
        self._thumbnail_cache.clear()
        self._clear_overlay_state()
        self._clear_gaze_samples_state()
        self._analysis_source_overlay_rows = ()
        self._analysis_source_input_audit = ()
        self._pending_analysis_source_overlay = None
        self._pending_gaze_samples_by_source.clear()
        self._current_frame_index = 0
        self._pending_step_target = None
        self._seek_target_frame = None
        self._generation += 1
        self._reset_annotation_context_state()
        generation = self._generation
        self._initial_load_generation = generation
        self._initial_load_pending = {"metadata", "decode"}
        self._initial_load_errors = []
        self._initial_load_scope = current_submission_scope()
        self._set_save_state(EpochSaveState.IDLE)
        self._set_state(PlaybackState.LOADING)
        # Clear the previous recording immediately.  A failed load must not
        # leave an old frame or revision looking like it belongs to the new
        # recording while the worker is still resolving its source.
        self.source_loaded.emit(None)
        self.frame_timeline_loaded.emit(None)
        self.labels_loaded.emit(())
        self.revision_loaded.emit(None)
        self.design_loaded.emit(None)
        self.section_revision_loaded.emit(None)
        self.import_capability_loaded.emit(None)
        self.event_runs_loaded.emit(())
        self.settings_loaded.emit(SyncPreviewSettingsView())

        def resolve_source():
            source = self._get_analysis_video(project_id, recording_id)
            if (
                str(getattr(source, "project_id", "")) != project_id
                or str(getattr(source, "recording_id", "")) != recording_id
            ):
                raise UserError(
                    "EPOCH_SOURCE_SCOPE_MISMATCH",
                    self.tr("Epoch source mismatch"),
                    self.tr("The resolved video source belongs to a different project or recording."),
                    False,
                )
            return source

        def on_source_ok(source) -> None:
            self._safe_emit(self._source_resolved_requested, source, generation)

        def on_source_err(error) -> None:
            if isinstance(error, UserError):
                self._safe_emit(self._source_load_failed_requested, error, generation)
            else:
                self._safe_emit(
                    self._source_load_failed_requested,
                    UserError(
                        "EPOCH_SOURCE_LOAD_FAILED",
                        self.tr("Epoch source load failed"),
                        str(error),
                        True,
                    ),
                    generation,
                )

        self._run_with_generation(resolve_source, on_source_ok, on_source_err, generation=generation)

    def _load_annotation_context(
        self,
        source: SceneVideoDescriptorView,
        project_id: str,
        recording_id: str,
        generation: int,
    ) -> None:
        """Load editable metadata independently of resolving/decoding frame 0."""
        try:
            analysis_source_id = self._analysis_source_id(source)
            # Epoch editing is V2-only.  A project design can be loaded before
            # this recording has its first V2 section revision.
            design = None
            section_revision = None
            get_design = getattr(self._epoch_port, "get_design", None)
            if callable(get_design):
                try:
                    candidate_design = get_design(project_id)
                    design = candidate_design if isinstance(candidate_design, EpochDesignView) else None
                except (UserError, RuntimeError) as error:
                    if getattr(error, "code", "") not in {"SOURCE_NOT_FOUND", "EPOCH_SCHEMA_UNSUPPORTED"} and "not found" not in str(error).lower():
                        raise
            get_section_revision = getattr(self._epoch_port, "get_section_revision", None)
            if callable(get_section_revision):
                try:
                    candidate_revision = get_section_revision(
                        project_id,
                        recording_id,
                        analysis_source_id=analysis_source_id,
                    )
                    section_revision = candidate_revision if isinstance(candidate_revision, EpochSectionRevisionView) else None
                except (UserError, RuntimeError) as error:
                    if getattr(error, "code", "") not in {"SOURCE_NOT_FOUND", "EPOCH_SCHEMA_UNSUPPORTED"} and "not found" not in str(error).lower():
                        raise
            section_revision_matches_source = bool(
                section_revision is None
                or (
                    str(getattr(section_revision, "recording_id", "") or "") == recording_id
                    and str(getattr(section_revision, "analysis_source_id", "original_scene") or "original_scene") == analysis_source_id
                    and (
                        not str(getattr(section_revision, "video_sha256", "") or "")
                        or not str(getattr(source, "video_sha256", "") or "")
                        or str(getattr(section_revision, "video_sha256", "")) == str(getattr(source, "video_sha256", ""))
                    )
                )
            )
            if not section_revision_matches_source:
                section_revision = None

            event_runs = ()
            settings = SyncPreviewSettingsView()
            try:
                event_runs = tuple(
                    self._video_port.list_completed_event_runs(project_id, recording_id)
                )
            except (AttributeError, UserError, RuntimeError):
                event_runs = ()
            try:
                candidate_settings = self._video_port.get_settings(project_id, recording_id)
                if isinstance(candidate_settings, SyncPreviewSettingsView):
                    settings = candidate_settings
            except (AttributeError, UserError, RuntimeError):
                settings = SyncPreviewSettingsView()

            context = _EpochAnnotationContext(
                source=source,
                event_runs=event_runs,
                settings=settings,
                design=design,
                section_revision=section_revision,
                section_revision_matches_source=section_revision_matches_source,
            )
            if generation == self._generation:
                self._safe_emit(self._annotation_context_loaded_requested, context, generation)
        except UserError as error:
            if generation == self._generation:
                self._safe_emit(self._annotation_context_failed_requested, source, error, generation)
        except Exception as error:
            if generation == self._generation:
                self._safe_emit(
                    self._annotation_context_failed_requested,
                    source,
                    UserError(
                        "EPOCH_ANNOTATION_CONTEXT_LOAD_FAILED",
                        self.tr("Epoch annotation context load failed"),
                        str(error),
                        True,
                    ),
                    generation,
                )

    def _get_analysis_video(
        self, project_id: str, recording_id: str
    ) -> SceneVideoDescriptorView:
        """Resolve the selected post-Sync source before loading Epoch data."""
        resolver = self._source_port
        if resolver is not None and callable(getattr(resolver, "get_video_descriptor", None)):
            return resolver.get_video_descriptor(project_id, recording_id)
        return self._video_port.get_scene_video(project_id, recording_id)

    def _has_preview_method(self, method_name: str) -> bool:
        if callable(getattr(type(self._decoder), method_name, None)):
            return True
        mock_children = getattr(self._decoder, "_mock_children", None)
        if isinstance(mock_children, dict):
            return (
                method_name in mock_children
                or method_name in getattr(self._decoder, "__dict__", {})
            )
        return method_name in getattr(self._decoder, "__dict__", {}) and callable(
            getattr(self._decoder, method_name, None)
        )

    def _decode_exact_frame(
        self,
        source: SceneVideoDescriptorView,
        frame_index: int,
        frame_time_us: int,
        generation: int,
        *,
        preview: bool = True,
    ) -> DecodedVideoFrame:
        if preview and self._has_preview_method("decode_exact_frame_preview"):
            frame = self._decoder.decode_exact_frame_preview(
                source,
                frame_index,
                frame_time_us,
                generation,
            )
        else:
            frame = self._decoder.decode_exact_frame(
                source,
                frame_index,
                frame_time_us,
                generation,
            )
        return self._retain_source_geometry(source, frame)

    def _decode_stream(
        self,
        source: SceneVideoDescriptorView,
        start_frame_index: int,
        start_time_us: int,
        generation: int,
        *,
        preview: bool = True,
    ):
        if preview and self._has_preview_method("decode_stream_preview"):
            stream = self._decoder.decode_stream_preview(
                source,
                start_frame_index,
                start_time_us,
                generation,
            )
        else:
            stream = self._decoder.decode_stream(
                source,
                start_frame_index,
                start_time_us,
                generation,
            )
        for frame in stream:
            yield self._retain_source_geometry(source, frame)

    @staticmethod
    def _retain_source_geometry(
        source: SceneVideoDescriptorView,
        frame: DecodedVideoFrame,
    ) -> DecodedVideoFrame:
        """Keep source coordinates stable when the decoder downscales pixels."""
        if not isinstance(frame, DecodedVideoFrame):
            return frame
        source_width = int(getattr(source, "width_px", 0) or 0)
        source_height = int(getattr(source, "height_px", 0) or 0)
        if source_width <= 0 or source_height <= 0:
            return frame
        if (
            int(getattr(frame, "source_width_px", 0) or 0) == source_width
            and int(getattr(frame, "source_height_px", 0) or 0) == source_height
        ):
            return frame
        return replace(
            frame,
            source_width_px=source_width,
            source_height_px=source_height,
        )

    def play(self) -> None:
        if self._source is None or self._playback_state in {PlaybackState.EMPTY, PlaybackState.ERROR, PlaybackState.LOADING}:
            return
        if self._active_seek_request_id:
            # The exact seek owns the decoder.  Let it publish the requested
            # frame first, then resume the bounded stream from that frame.
            self._resume_after_seek = True
            return
        if self._is_playing:
            return
        self._pending_step_target = None
        if self._current_frame_index >= self._source.total_frames - 1:
            self.seek_frame(0)
            return
        self._is_playing = True
        self._playback_frame_credit = 0.0
        self._playback_anchor_wall_at = monotonic()
        self._playback_anchor_time_us = self._frame_time_us(self._current_frame_index)
        self._playback_pending_frame = None
        self._playback_last_tick_at = self._playback_anchor_wall_at
        self._playback_started_at = self._playback_anchor_wall_at
        self._playback_frames_presented = 0
        self._set_state(PlaybackState.PLAYING)
        # A filmstrip decode may still own the single FFmpeg process.  It is
        # opportunistic, so stop it before opening the latency-sensitive pipe.
        self._stop_thumbnail_worker()
        self._start_stream_worker(self._current_frame_index + 1)
        self._timer.start(self._interval_ms())

    def pause(self) -> None:
        was_active = bool(
            self._is_playing
            or self._timer.isActive()
            or self._stream_thread is not None
            or self._stream_cancel_event is not None
            or self._playback_state == PlaybackState.PLAYING
        )
        self._is_playing = False
        self._playback_last_tick_at = None
        self._playback_anchor_wall_at = None
        self._playback_pending_frame = None
        self._playback_frame_credit = 0.0
        self._timer.stop()
        self._stop_stream_worker()
        if was_active or self._playback_state not in {
            PlaybackState.EMPTY,
            PlaybackState.ERROR,
        }:
            self._set_state(PlaybackState.PAUSED)

    def deactivate(self) -> None:
        """Stop playback and drop pending background requests when the page hides."""
        self.pause()
        self._mapping_frame_pending = None
        self._stop_thumbnail_worker()

    def seek_frame(self, frame_index: int) -> None:
        self._pending_step_target = None
        self._seek_frame(frame_index, resume_playing=False)

    def seek_and_play(self, frame_index: int) -> None:
        """Seek exactly to a slider target, then resume from that frame."""
        self._pending_step_target = None
        self._seek_frame(frame_index, resume_playing=True)

    def _seek_frame(self, frame_index: int, *, resume_playing: bool) -> None:
        source = self._source
        if source is None or source.total_frames <= 0:
            return
        self.pause()
        self._resume_after_seek = bool(resume_playing)
        self._decoder.cancel()
        target = max(0, min(int(frame_index), source.total_frames - 1))
        self._seek_target_frame = target
        generation = self._generation
        self._seek_request_id += 1
        request_id = self._seek_request_id
        self._active_seek_request_id = request_id
        self._set_state(PlaybackState.SEEKING)
        self._request_exact_frame(source, target, generation, paused_after=True, request_id=request_id)

    def step_frames(self, delta: int) -> None:
        source = self._source
        if source is None or source.total_frames <= 0:
            return
        base = (
            self._pending_step_target
            if self._pending_step_target is not None
            else self._current_frame_index
        )
        target = max(0, min(int(base) + int(delta), source.total_frames - 1))
        self._pending_step_target = target
        self._seek_frame(target, resume_playing=False)

    @staticmethod
    def _is_missing_epoch_record(error: Exception) -> bool:
        return (
            getattr(error, "code", "") in {"SOURCE_NOT_FOUND", "EPOCH_SCHEMA_UNSUPPORTED"}
            or "not found" in str(error).lower()
        )

    def refresh_section_revision(self) -> None:
        """Re-read the project design and V2 section revision without reloading video.

        Another page (Label Epoch) may have saved, deleted, finalized or
        reopened sections of this recording since this controller loaded it.
        Only the annotation metadata is re-read; playback is untouched.
        """
        source = self._source
        if (
            source is None
            or not self._project_id
            or not self._recording_id
            or not self._annotation_context_complete
            or self._save_state is EpochSaveState.SAVING
        ):
            return
        get_section_revision = getattr(self._epoch_port, "get_section_revision", None)
        if not callable(get_section_revision):
            return
        get_design = getattr(self._epoch_port, "get_design", None)
        project_id = str(self._project_id)
        recording_id = str(self._recording_id)
        analysis_source_id = self._analysis_source_id(source)
        generation = self._generation

        def work():
            design = None
            if callable(get_design):
                try:
                    candidate = get_design(project_id)
                    design = candidate if isinstance(candidate, EpochDesignView) else None
                except (UserError, RuntimeError) as error:
                    if not self._is_missing_epoch_record(error):
                        raise
            revision = None
            try:
                candidate = get_section_revision(
                    project_id, recording_id, analysis_source_id=analysis_source_id
                )
                revision = candidate if isinstance(candidate, EpochSectionRevisionView) else None
            except (UserError, RuntimeError) as error:
                if not self._is_missing_epoch_record(error):
                    raise
            return design, revision

        def on_ok(result) -> None:
            self._safe_emit(self._section_context_refreshed_requested, source, result, generation)

        def on_err(error) -> None:
            # Keep the already-loaded revision; a stale view is preferable to
            # wiping the editor because a background re-read failed.
            logger.warning("Epoch section revision refresh failed: %s", error)

        self._run_with_generation(work, on_ok, on_err, generation=generation)

    @Slot(object, object, int)
    def _on_section_context_refreshed(self, source, result, generation: int) -> None:
        if generation != self._generation or source is not self._source:
            return
        if self._save_state is EpochSaveState.SAVING:
            return  # The in-flight save publishes the newer revision itself.
        design, revision = result
        matches = bool(
            revision is None
            or (
                str(getattr(revision, "recording_id", "") or "") == str(self._recording_id or "")
                and str(getattr(revision, "analysis_source_id", "original_scene") or "original_scene")
                == self._analysis_source_id(source)
                and (
                    not str(getattr(revision, "video_sha256", "") or "")
                    or not str(getattr(source, "video_sha256", "") or "")
                    or str(getattr(revision, "video_sha256", "")) == str(getattr(source, "video_sha256", ""))
                )
            )
        )
        if not matches:
            revision = None
        design_changed = design != self._design
        revision_changed = (
            (revision is None) != (self._section_revision is None)
            or getattr(revision, "epoch_revision_id", None)
            != getattr(self._section_revision, "epoch_revision_id", None)
            or str(getattr(revision, "status", "") or "")
            != str(getattr(self._section_revision, "status", "") or "")
        )
        if matches != self._section_revision_matches_source:
            self._section_revision_matches_source = matches
            self.annotation_context_ready_changed.emit(self.annotation_context_ready)
        if design_changed:
            self._design = design
            self.design_loaded.emit(self._design)
        if revision_changed:
            self._section_revision = revision
            self._labels, self._revision = (
                self._timeline_projection_from_v2(revision) if revision is not None else ((), None)
            )
            self.labels_loaded.emit(self._labels)
            self.revision_loaded.emit(self._revision)
            self.section_revision_loaded.emit(self._section_revision)

    def _require_annotation_context_ready(self) -> bool:
        if self.annotation_context_ready:
            return True
        self._save_state_requested.emit(EpochSaveState.IDLE)
        if self._annotation_context_complete and not self._section_revision_matches_source:
            error = UserError(
                "EPOCH_SOURCE_REVISION_MISMATCH",
                self.tr("Epoch save unavailable"),
                self.tr("The saved Epoch V2 sections belong to another analysis source or video. Reload a matching revision before editing."),
                False,
            )
        else:
            error = UserError(
                "EPOCH_ANNOTATION_CONTEXT_NOT_READY",
                self.tr("Epoch save unavailable"),
                self.tr("Wait for the Epoch V2 design and source revision to finish loading before editing or saving."),
                True,
            )
        self._error_requested.emit(error)
        return False

    def sync_external_design(self, design: Any) -> None:
        """Inherit a project-wide Factor/Level design update from a peer Epoch controller."""
        # Factors and levels change without a new revision ID, so compare contents.
        if design == self._design:
            return
        self._design = design
        self._adopt_design_into_revision(design)
        self.design_loaded.emit(design)

    def _adopt_design_into_revision(self, design: Any) -> None:
        """Keep the loaded revision's design current after an in-place edit."""
        revision = self._section_revision
        if (
            revision is not None
            and design is not None
            and getattr(revision.design, "design_revision_id", None) == getattr(design, "design_revision_id", "")
        ):
            from dataclasses import replace

            self._section_revision = replace(revision, design=design)

    def edit_experiment_design(self, command: EditEpochDesignCommand) -> None:
        """Add or remove one factor or level; ``design_edit_finished`` always follows."""
        edit = getattr(self._epoch_port, "edit_design", None)
        pid = str(command.project_id or self._project_id or "").strip()
        if not callable(edit) or not pid or (self._project_id and pid != self._project_id):
            self.design_edit_finished.emit(None)
            return
        if str(command.project_id or "") != pid:
            from dataclasses import replace

            command = replace(command, project_id=pid)

        usage_of = getattr(self._epoch_port, "design_usage", None)
        removing = command.action in ("remove_factor", "remove_level")

        def worker() -> None:
            # Not tied to the recording generation: the design is project-wide,
            # and the page waits for this answer to unlock its menus.
            try:
                if removing and not command.cascade and callable(usage_of):
                    usage = usage_of(pid, command.factor_id, command.level_id)
                    if getattr(usage, "in_use", False):
                        self._design_edit_done_requested.emit(pid, (command, usage))
                        return
                result = edit(command)
            except Exception as error:  # noqa: BLE001 - shown to the user
                self._design_edit_done_requested.emit(pid, error)
                return
            self._design_edit_done_requested.emit(pid, (command, result))

        threading.Thread(target=worker, daemon=True, name="epoch-design-edit").start()

    @Slot(object, object)
    def _on_design_edit_done(self, project_id: Any, result: Any) -> None:
        command = None
        if isinstance(result, tuple):
            command, result = result
            if isinstance(result, EpochDesignUsageView):
                # Still in use: the page asks before anything is released.
                self.design_removal_confirm_requested.emit(command, result)
                self.design_edit_finished.emit(None)
                return
        if isinstance(result, Exception):
            error = result if isinstance(result, UserError) else UserError(
                "EPOCH_DESIGN_SAVE_FAILED", self.tr("Experiment design save failed"), str(result), True
            )
            self.error_occurred.emit(error)
            self.design_edit_finished.emit(None)
            return
        if str(project_id) == str(self._project_id or project_id):
            self._design = result.design
            self._adopt_design_into_revision(result.design)
            self.design_loaded.emit(result.design)
        self.design_edit_finished.emit(result)
        if command is not None and getattr(command, "cascade", False):
            # Saved epochs, zones and marker rules changed on disk. The owner
            # re-reads epochs and zones (design_items_released); rules are here.
            if self._design is not None and self._recording_id:
                self.load_marker_rules(str(getattr(self._design, "design_revision_id", "") or ""))
            self.design_items_released.emit(str(project_id))

    def load_project_design(self, project_id: str) -> None:
        """Load the project's structured Factor/Level design even before selecting a recording."""
        pid = str(project_id or "").strip()
        if not pid:
            return
        self._project_id = pid
        get_design = getattr(self._epoch_port, "get_design", None)
        if not callable(get_design):
            return
        generation = self._generation

        def on_ok(design) -> None:
            if generation != self._generation:
                return
            self._design = design
            self.design_loaded.emit(design)

        def on_err(_error) -> None:
            # No design saved yet for project is valid before user defines Factors/Levels.
            pass

        self._run_with_generation(lambda: get_design(pid), on_ok, on_err, generation=generation)

    def save_experiment_design(self, command: SaveEpochDesignCommand) -> None:
        """Persist the project-wide factor/level design asynchronously."""
        pid = str(getattr(command, "project_id", "") or self._project_id or "").strip()
        if not pid:
            return
        if not self._project_id:
            self._project_id = pid
        elif pid != self._project_id:
            return
        if str(command.project_id or "") != pid:
            from dataclasses import replace

            command = replace(command, project_id=pid)
        save_design = getattr(self._epoch_port, "save_design", None)
        if not callable(save_design):
            self._error_requested.emit(UserError("EPOCH_V2_UNAVAILABLE", self.tr("Structured Epoch design unavailable"), self.tr("The active Epoch adapter does not support structured designs."), False))
            return
        generation = self._generation
        self._set_save_state(EpochSaveState.SAVING)

        def on_design_ok(design) -> None:
            self._safe_emit(self._design_saved_requested, design, generation)

        def on_save_err(error) -> None:
            self._safe_emit(self._save_state_requested, EpochSaveState.IDLE)
            if isinstance(error, UserError):
                self._safe_emit(self._error_requested, error)
            else:
                self._safe_emit(
                    self._error_requested,
                    UserError("EPOCH_DESIGN_SAVE_FAILED", self.tr("Experiment design save failed"), str(error), True),
                )

        self._run_with_generation(lambda: save_design(command), on_design_ok, on_save_err, generation=generation)

    def save_condition_section(self, command: SaveEpochSectionCommand) -> None:
        """Save one complete multi-factor condition section."""
        if not self._project_id or not self._recording_id or not self._source:
            return
        if not self._require_annotation_context_ready():
            return
        source_id = self._analysis_source_id(self._source)
        if (
            str(command.project_id) != str(self._project_id)
            or str(command.recording_id) != str(self._recording_id)
            or str(command.analysis_source_id or "original_scene") != source_id
        ):
            self._error_requested.emit(
                UserError(
                    "EPOCH_SOURCE_SCOPE_MISMATCH",
                    self.tr("Epoch section source mismatch"),
                    self.tr("The section belongs to another project, recording, or analysis source."),
                    False,
                )
            )
            return
        save_section = getattr(self._epoch_port, "save_section", None)
        if not callable(save_section):
            self._error_requested.emit(UserError("EPOCH_V2_UNAVAILABLE", self.tr("Structured Epoch section unavailable"), self.tr("Save the experiment design before adding a condition section."), False))
            return
        generation = self._generation
        self._set_save_state(EpochSaveState.SAVING)

        def on_revision_ok(revision) -> None:
            self._safe_emit(self._section_revision_saved_requested, revision, generation)

        def on_section_err(error) -> None:
            if isinstance(error, UserError):
                state = EpochSaveState.CONFLICT if error.code in {"EPOCH_REVISION_CONFLICT", "EPOCH_VIDEO_CHANGED", "EPOCH_DESIGN_REVISION_CONFLICT"} else EpochSaveState.IDLE
                self._safe_emit(self._save_state_requested, state)
                self._safe_emit(self._error_requested, error)
            else:
                self._safe_emit(self._save_state_requested, EpochSaveState.IDLE)
                self._safe_emit(
                    self._error_requested,
                    UserError("EPOCH_SECTION_SAVE_FAILED", self.tr("Epoch section save failed"), str(error), True),
                )

        self._run_with_generation(lambda: save_section(command), on_revision_ok, on_section_err, generation=generation)

    def finalize_condition_sections(self) -> None:
        if not self._project_id or not self._recording_id or not self._source or self._section_revision is None:
            return
        finalize = getattr(self._epoch_port, "finalize_sections", None)
        if not callable(finalize):
            return
        generation = self._generation
        project_id, recording_id, revision_id = self._project_id, self._recording_id, self._section_revision.epoch_revision_id
        source_id = self._analysis_source_id(self._source)
        self._set_save_state(EpochSaveState.SAVING)

        def on_finalize_ok(revision) -> None:
            self._safe_emit(self._section_revision_saved_requested, revision, generation)

        def on_finalize_err(error) -> None:
            self._safe_emit(self._save_state_requested, EpochSaveState.IDLE)
            if isinstance(error, UserError):
                self._safe_emit(self._error_requested, error)
            else:
                self._safe_emit(
                    self._error_requested,
                    UserError("EPOCH_FINALIZE_FAILED", self.tr("Epoch confirmation failed"), str(error), True),
                )

        self._run_with_generation(
            lambda: finalize(project_id, recording_id, revision_id, source_id),
            on_finalize_ok,
            on_finalize_err,
            generation=generation,
        )

    def reopen_condition_sections(self) -> None:
        if not self._project_id or not self._recording_id or not self._source or self._section_revision is None:
            return
        reopen = getattr(self._epoch_port, "reopen_sections", None)
        if not callable(reopen):
            return
        generation = self._generation
        project_id, recording_id, revision_id = self._project_id, self._recording_id, self._section_revision.epoch_revision_id
        source_id = self._analysis_source_id(self._source)
        self._set_save_state(EpochSaveState.SAVING)

        def on_reopen_ok(revision) -> None:
            self._safe_emit(self._section_revision_saved_requested, revision, generation)

        def on_reopen_err(error) -> None:
            self._safe_emit(self._save_state_requested, EpochSaveState.IDLE)
            if isinstance(error, UserError):
                self._safe_emit(self._error_requested, error)
            else:
                self._safe_emit(
                    self._error_requested,
                    UserError("EPOCH_REOPEN_FAILED", self.tr("Epoch reopen failed"), str(error), True),
                )

        self._run_with_generation(
            lambda: reopen(project_id, recording_id, revision_id, source_id),
            on_reopen_ok,
            on_reopen_err,
            generation=generation,
        )

    def delete_condition_section(self, section_id: str) -> None:
        if not self._project_id or not self._recording_id or not self._source or self._section_revision is None:
            return
        delete_section = getattr(self._epoch_port, "delete_section", None)
        if not callable(delete_section):
            return
        generation = self._generation
        project_id, recording_id = self._project_id, self._recording_id
        source = self._source
        revision_id = self._section_revision.epoch_revision_id
        design_revision_id = self._section_revision.design_revision_id
        source_id = self._analysis_source_id(source)
        self._set_save_state(EpochSaveState.SAVING)

        def on_delete_ok(revision) -> None:
            self._safe_emit(self._section_revision_saved_requested, revision, generation)

        def on_delete_err(error) -> None:
            self._safe_emit(self._save_state_requested, EpochSaveState.IDLE)
            if isinstance(error, UserError):
                self._safe_emit(self._error_requested, error)
            else:
                self._safe_emit(
                    self._error_requested,
                    UserError("EPOCH_SECTION_DELETE_FAILED", self.tr("Epoch section delete failed"), str(error), True),
                )

        self._run_with_generation(
            lambda: delete_section(project_id, recording_id, str(section_id), revision_id, design_revision_id, source.video_sha256, source.total_frames, source_id),
            on_delete_ok,
            on_delete_err,
            generation=generation,
        )

    # ------------------------------------------------------------------
    # Experiment marker workflow
    #
    # Every operation runs on a daemon thread with the controller
    # generation guard: switching project/recording/source invalidates
    # in-flight marker workers exactly like playback/section workers, so a
    # late result can never repaint another recording's marker view.
    # ------------------------------------------------------------------
    def _marker_generation_scope(self) -> tuple[Optional[str], str, str, str, str, int]:
        if not self._project_id or not self._recording_id or self._source is None:
            raise UserError(
                "EPOCH_MARKER_NO_RECORDING",
                self.tr("Markers unavailable"),
                self.tr("Select a recording and wait for the video to load first."),
                False,
            )
        marker_port = getattr(self, "_marker_port", None)
        if marker_port is None:
            raise UserError(
                "EPOCH_MARKER_PORT_UNAVAILABLE",
                self.tr("Markers unavailable"),
                self.tr("The current backend has no experiment marker port."),
                False,
            )
        return (
            marker_port,
            str(self._project_id),
            str(self._recording_id),
            self._analysis_source_id(self._source),
            str(getattr(self._source, "video_sha256", "") or ""),
            int(getattr(self._source, "total_frames", 0) or 0),
        )

    def _marker_worker(self, operation, on_done, *, success_signal=None) -> None:
        generation = self._generation

        def worker() -> None:
            try:
                result = operation()
            except UserError as error:
                if generation == self._generation:
                    self._safe_emit(self._marker_error_requested, error, generation)
                return
            except Exception as error:
                if generation == self._generation:
                    self._safe_emit(
                        self._marker_error_requested,
                        UserError("EPOCH_MARKER_FAILED", self.tr("Marker operation failed"), str(error), True),
                        generation,
                    )
                return
            if generation == self._generation and success_signal is not None:
                self._safe_emit(success_signal, result)

        threading.Thread(target=worker, daemon=True).start()

    def load_markers(self) -> None:
        try:
            marker_port, project_id, recording_id, source_id, _sha, _frames = self._marker_generation_scope()
        except UserError as error:
            self._safe_emit(self._marker_error_requested, error, self._generation)
            return

        def operation():
            return marker_port.get_markers(project_id, recording_id, source_id)

        self._marker_worker(operation, None, success_signal=self._markers_loaded_requested)

    def discover_marker_candidates(self) -> None:
        try:
            marker_port, project_id, recording_id, _source_id, _sha, _frames = self._marker_generation_scope()
        except UserError as error:
            self._safe_emit(self._marker_error_requested, error, self._generation)
            return

        def operation():
            return marker_port.list_marker_candidates(project_id, recording_id)

        self._marker_worker(operation, None, success_signal=self._marker_candidates_loaded_requested)

    def import_marker_file(self, file_path: str, profile=None) -> None:
        try:
            marker_port, project_id, recording_id, source_id, video_sha, _frames = self._marker_generation_scope()
        except UserError as error:
            self._safe_emit(self._marker_error_requested, error, self._generation)
            return

        def operation():
            revision = marker_port.import_markers(
                project_id, recording_id, source_id, video_sha, str(file_path), profile,
            )
            candidates = marker_port.list_marker_candidates(project_id, recording_id)
            return revision, candidates

        self._marker_worker(operation, None, success_signal=self._marker_imported_requested)

    def add_manual_marker(self, marker_code: str, frame_idx: int, *, label: str = "", note: str = "", pair_key: str = "") -> None:
        try:
            marker_port, project_id, recording_id, source_id, video_sha, _frames = self._marker_generation_scope()
            based_on = marker_port.get_markers(project_id, recording_id, source_id).marker_revision_id or None
        except UserError as error:
            self._safe_emit(self._marker_error_requested, error, self._generation)
            return

        def operation():
            # A recording without a marker file starts its chain on first add.
            parent = based_on or marker_port.initialize_markers(
                project_id, recording_id, source_id, video_sha,
            ).marker_revision_id
            revision = marker_port.add_manual_marker(
                project_id, recording_id, source_id, video_sha,
                marker_code=str(marker_code), frame_idx=int(frame_idx),
                marker_label=label, note=note, pair_key=pair_key,
                based_on_revision_id=parent,
            )
            return revision

        self._marker_worker(operation, None, success_signal=self._markers_loaded_requested)

    def update_manual_marker(self, marker_id: str, *, marker_code=None, frame_idx=None, note=None, pair_key=None) -> None:
        try:
            marker_port, project_id, recording_id, source_id, video_sha, _frames = self._marker_generation_scope()
            based_on = marker_port.get_markers(project_id, recording_id, source_id).marker_revision_id or None
        except UserError as error:
            self._safe_emit(self._marker_error_requested, error, self._generation)
            return

        def operation():
            return marker_port.update_manual_marker(
                project_id, recording_id, source_id, video_sha,
                marker_id=str(marker_id), marker_code=marker_code, frame_idx=frame_idx,
                note=note, pair_key=pair_key, based_on_revision_id=based_on,
            )

        self._marker_worker(operation, None, success_signal=self._markers_loaded_requested)

    def delete_manual_marker(self, marker_id: str) -> None:
        try:
            marker_port, project_id, recording_id, source_id, video_sha, _frames = self._marker_generation_scope()
            based_on = marker_port.get_markers(project_id, recording_id, source_id).marker_revision_id or None
        except UserError as error:
            self._safe_emit(self._marker_error_requested, error, self._generation)
            return

        def operation():
            return marker_port.delete_manual_marker(
                project_id, recording_id, source_id, video_sha,
                marker_id=str(marker_id), based_on_revision_id=based_on,
            )

        self._marker_worker(operation, None, success_signal=self._markers_loaded_requested)

    def load_marker_rules(self, design_revision_id: str) -> None:
        try:
            marker_port, project_id, _recording_id, _source_id, _sha, _frames = self._marker_generation_scope()
        except UserError as error:
            self._safe_emit(self._marker_error_requested, error, self._generation)
            return

        def operation():
            return marker_port.get_rule_set(project_id, str(design_revision_id))

        self._marker_worker(operation, None, success_signal=self._marker_rules_loaded_requested)

    def save_marker_rules(self, design_revision_id: str, rules: tuple, ignore_codes: tuple = ()) -> None:
        try:
            marker_port, project_id, _recording_id, _source_id, _sha, _frames = self._marker_generation_scope()
            based_on = (marker_port.get_rule_set(project_id, str(design_revision_id)) or None)
            based_on_id = based_on.rule_revision_id if based_on else None
        except UserError as error:
            self._safe_emit(self._marker_error_requested, error, self._generation)
            return

        def operation():
            return marker_port.save_rule_set(
                project_id, str(design_revision_id), tuple(rules), tuple(ignore_codes), based_on_id,
            )

        self._marker_worker(operation, None, success_signal=self._marker_rules_loaded_requested)

    def preview_segmentation(
        self,
        design_revision_id: str,
        *,
        marker_revision_id: str | None = None,
        rule_revision_id: str | None = None,
        segmentation_mode: str = "APPEND_NON_OVERLAPPING",
        excluded_marker_ids: tuple = (),
    ) -> None:
        """Preview marker-driven segmentation on the current source."""

        from headgaze_v01.api.contracts import GetEpochSegmentationPreviewRequest

        try:
            _marker_port, project_id, recording_id, source_id, video_sha, total_frames = self._marker_generation_scope()
        except UserError as error:
            self._safe_emit(self._marker_error_requested, error, self._generation)
            return
        source_kind = str(getattr(self._source, "analysis_source_kind", "original_scene") or "original_scene")
        frame_index_base = int(getattr(self._source, "frame_index_base", 0) or 0)
        request = GetEpochSegmentationPreviewRequest(
            project_id=project_id,
            recording_id=recording_id,
            analysis_source_id=source_id,
            analysis_source_kind=source_kind,
            video_sha256=video_sha,
            total_frames=total_frames,
            frame_index_base=frame_index_base,
            design_revision_id=str(design_revision_id),
            artifact_paths={},
            marker_revision_id=marker_revision_id,
            rule_revision_id=rule_revision_id,
            segmentation_mode=segmentation_mode,
            excluded_marker_ids=[str(item) for item in excluded_marker_ids],
        )

        def operation():
            return self._marker_port.preview_epoch_segmentation(request)

        self._marker_worker(operation, None, success_signal=self._segmentation_preview_loaded_requested)

    def commit_segmentation(
        self,
        design_revision_id: str,
        signature_sha256: str,
        *,
        preview_id: str = "",
        marker_revision_id: str | None = None,
        rule_revision_id: str | None = None,
        segmentation_mode: str = "APPEND_NON_OVERLAPPING",
        excluded_marker_ids: tuple = (),
        replace_batch_signature: str | None = None,
    ) -> None:
        from headgaze_v01.api.contracts import CommitEpochSegmentationRequest

        try:
            _marker_port, project_id, recording_id, source_id, video_sha, total_frames = self._marker_generation_scope()
        except UserError as error:
            self._safe_emit(self._marker_error_requested, error, self._generation)
            return
        source_kind = str(getattr(self._source, "analysis_source_kind", "original_scene") or "original_scene")
        frame_index_base = int(getattr(self._source, "frame_index_base", 0) or 0)
        request = CommitEpochSegmentationRequest(
            project_id=project_id,
            recording_id=recording_id,
            analysis_source_id=source_id,
            analysis_source_kind=source_kind,
            video_sha256=video_sha,
            total_frames=total_frames,
            frame_index_base=frame_index_base,
            design_revision_id=str(design_revision_id),
            artifact_paths={},
            marker_revision_id=marker_revision_id,
            rule_revision_id=rule_revision_id,
            segmentation_mode=segmentation_mode,
            excluded_marker_ids=[str(item) for item in excluded_marker_ids],
            expected_signature_sha256=str(signature_sha256),
            preview_id=str(preview_id or ""),
            replace_batch_signature=replace_batch_signature,
        )
        self._set_save_state(EpochSaveState.SAVING)

        def operation():
            receipt = self._marker_port.commit_epoch_segmentation(request)
            markers = self._marker_port.get_markers(project_id, recording_id, source_id)
            return receipt, markers

        self._marker_worker(operation, None, success_signal=self._segmentation_saved_requested)

    def commit_batch_segmentation(
        self,
        *,
        target_recording_ids: Sequence[str],
        design_revision_id: str,
        rule_revision_id: str | None = None,
        segmentation_mode: str = "APPEND_NON_OVERLAPPING",
        excluded_marker_ids: tuple = (),
        replace_batch_signature: str | None = None,
        batch_controller: Any | None = None,
        on_item_completed: Callable[[int, int, Any], None] | None = None,
        on_finished: Callable[[Any], None] | None = None,
    ) -> Any:
        """Run marker-driven epoch segmentation serially across multiple recordings."""
        import uuid
        from headgaze_v01.api.contracts import (
            CommitEpochSegmentationRequest,
            GetEpochSegmentationPreviewRequest,
        )
        from hmet_analyzer.app.controllers.recording_batch_controller import RecordingBatchController
        from hmet_analyzer.application.dto.common import ProgressView
        from hmet_analyzer.application.dto.recording_batch import (
            RecordingBatchItemResultView,
            RecordingBatchItemStatus,
            RecordingBatchItemView,
            RecordingBatchJobKind,
            RecordingBatchPlan,
            RecordingBatchSummary,
        )
        from hmet_analyzer.application.ports.cancellation_port import CancellationPort

        clean_project_id = str(self._project_id or "").strip()
        clean_recording_ids = tuple(
            dict.fromkeys(
                str(rid).strip()
                for rid in (target_recording_ids or ())
                if str(rid).strip()
            )
        )
        if not clean_project_id or not clean_recording_ids:
            self.error_occurred.emit(
                UserError(
                    "EPOCH_BATCH_SCOPE_EMPTY",
                    self.tr("No recording selected"),
                    self.tr("Select at least one recording to generate Epochs from markers."),
                    False,
                )
            )
            return None

        batch_ctrl = batch_controller or getattr(self, "_batch_controller", None)
        if batch_ctrl is None:
            batch_ctrl = RecordingBatchController()
            self._batch_controller = batch_ctrl

        plan_id = f"batch_epoch_mkr_{uuid.uuid4().hex[:8]}"
        items = tuple(
            RecordingBatchItemView(
                recording_id=rid,
                display_name=rid,
                eligible=True,
            )
            for rid in clean_recording_ids
        )
        plan = RecordingBatchPlan(
            batch_run_id=plan_id,
            project_id=clean_project_id,
            job_kind=RecordingBatchJobKind.EPOCH_MARKER_GENERATION,
            items=items,
            frozen_parameters={
                "design_revision_id": str(design_revision_id),
                "rule_revision_id": rule_revision_id,
                "segmentation_mode": segmentation_mode,
            },
        )

        def _item_runner(
            item: RecordingBatchItemView,
            progress_sink: Callable[[ProgressView], None],
            cancellation: CancellationPort | None,
        ) -> RecordingBatchItemResultView:
            rid = item.recording_id
            if cancellation is not None and getattr(cancellation, "is_cancel_requested", getattr(cancellation, "is_cancelled", lambda: False))():
                return RecordingBatchItemResultView(
                    recording_id=rid,
                    display_name=item.display_name,
                    status=RecordingBatchItemStatus.NOT_RUN,
                )

            try:
                source_desc = self._get_analysis_video(clean_project_id, rid)
                source_id = self._analysis_source_id(source_desc)
                source_kind = str(
                    getattr(source_desc, "analysis_source_kind", "original_scene") or "original_scene"
                )
                video_sha = str(getattr(source_desc, "video_sha256", "") or "")
                total_frames = int(getattr(source_desc, "total_frames", 0) or 0)
                frame_index_base = int(getattr(source_desc, "frame_index_base", 0) or 0)

                progress_sink(
                    ProgressView(
                        task_id=plan.batch_run_id,
                        stage=self.tr("Recording {display_name} · previewing markers").format(display_name=item.display_name),
                        completed=30,
                        total=100,
                        percent=30.0,
                        message=self.tr("Recording {display_name} · previewing markers").format(display_name=item.display_name),
                    )
                )

                preview_req = GetEpochSegmentationPreviewRequest(
                    project_id=clean_project_id,
                    recording_id=rid,
                    analysis_source_id=source_id,
                    analysis_source_kind=source_kind,
                    video_sha256=video_sha,
                    total_frames=total_frames,
                    frame_index_base=frame_index_base,
                    design_revision_id=str(design_revision_id),
                    artifact_paths={},
                    rule_revision_id=rule_revision_id,
                    segmentation_mode=segmentation_mode,
                    excluded_marker_ids=[str(m) for m in excluded_marker_ids],
                )
                preview = self._marker_port.preview_epoch_segmentation(preview_req)
                if not getattr(preview, "submittable", False):
                    diag = "; ".join(str(d) for d in getattr(preview, "diagnostics", ()) or ())
                    return RecordingBatchItemResultView(
                        recording_id=rid,
                        display_name=item.display_name,
                        status=RecordingBatchItemStatus.FAILED,
                        error_code="EPOCH_MARKER_PREVIEW_NOT_SUBMITTABLE",
                        error_message=self.tr("The marker preview cannot be submitted: {value}").format(value=diag or self.tr("No valid marker interval matched")),
                    )

                progress_sink(
                    ProgressView(
                        task_id=plan.batch_run_id,
                        stage=self.tr("Recording {display_name} · submitting generated intervals").format(display_name=item.display_name),
                        completed=70,
                        total=100,
                        percent=70.0,
                        message=self.tr("Recording {display_name} · submitting generated intervals").format(display_name=item.display_name),
                    )
                )

                commit_req = CommitEpochSegmentationRequest(
                    project_id=clean_project_id,
                    recording_id=rid,
                    analysis_source_id=source_id,
                    analysis_source_kind=source_kind,
                    video_sha256=video_sha,
                    total_frames=total_frames,
                    frame_index_base=frame_index_base,
                    design_revision_id=str(design_revision_id),
                    artifact_paths={},
                    rule_revision_id=rule_revision_id,
                    segmentation_mode=segmentation_mode,
                    excluded_marker_ids=[str(m) for m in excluded_marker_ids],
                    expected_signature_sha256=str(getattr(preview, "signature_sha256", "")),
                    preview_id=str(getattr(preview, "preview_id", "") or ""),
                    replace_batch_signature=replace_batch_signature,
                )
                receipt = self._marker_port.commit_epoch_segmentation(commit_req)
                return RecordingBatchItemResultView(
                    recording_id=rid,
                    display_name=item.display_name,
                    status=RecordingBatchItemStatus.COMPLETED,
                    run_id=str(getattr(receipt, "epoch_revision_id", "") or ""),
                    receipt=receipt,
                )
            except Exception as exc:
                code = str(getattr(exc, "code", "EPOCH_MARKER_COMMIT_FAILED") or "EPOCH_MARKER_COMMIT_FAILED")
                msg = str(getattr(exc, "message", str(exc)) or str(exc))
                return RecordingBatchItemResultView(
                    recording_id=rid,
                    display_name=item.display_name,
                    status=RecordingBatchItemStatus.FAILED,
                    error_code=code,
                    error_message=msg,
                )

        def _on_item_completed_main(
            idx: int, total: int, item_result: RecordingBatchItemResultView
        ) -> None:
            self.epoch_batch_item_completed.emit(idx, total, item_result)
            if (
                item_result.recording_id == self._recording_id
                and getattr(item_result, "receipt", None) is not None
            ):
                receipt = item_result.receipt
                section_rev = getattr(receipt, "revision", None)
                if section_rev is not None:
                    self._on_section_revision_saved(section_rev, self._generation)
                self.segmentation_saved.emit(receipt)
            if on_item_completed is not None:
                on_item_completed(idx, total, item_result)

        def _on_finished_main(summary: RecordingBatchSummary) -> None:
            self._set_save_state(EpochSaveState.SAVED)
            self.epoch_batch_finished.emit(summary)
            if on_finished is not None:
                on_finished(summary)

        def _on_batch_progress(view: ProgressView) -> None:
            self.epoch_batch_progress_changed.emit(
                int(view.completed),
                str(getattr(view, "stage", "") or getattr(view, "message", "") or ""),
            )

        batch_ctrl.batch_progress.connect(_on_batch_progress)
        self._set_save_state(EpochSaveState.SAVING)
        self.epoch_batch_started.emit(plan)
        return batch_ctrl.submit_batch(
            plan,
            item_runner=_item_runner,
            on_item_completed_main_thread=_on_item_completed_main,
            on_finished_main_thread=_on_finished_main,
        )

    def _on_markers_loaded(self, revision) -> None:
        self.markers_loaded.emit(revision)

    def _on_marker_candidates_loaded(self, candidates) -> None:
        self.marker_candidates_loaded.emit(tuple(candidates))

    def _on_marker_imported(self, payload) -> None:
        revision, candidates = payload
        self.markers_loaded.emit(revision)
        self.marker_candidates_loaded.emit(tuple(candidates))

    def _on_marker_rules_loaded(self, rule_set) -> None:
        self.marker_rules_loaded.emit(rule_set)

    def _on_segmentation_preview_loaded(self, preview) -> None:
        self.segmentation_preview_loaded.emit(preview)

    def _on_segmentation_saved(self, payload) -> None:
        receipt, markers = payload
        self.markers_loaded.emit(markers)
        section_revision = getattr(receipt, "revision", None)
        if section_revision is not None:
            # A successful batch produces one DRAFT revision; reuse the same
            # downstream path as a manual section save so the page timeline,
            # cards and revision state all refresh identically.
            self._on_section_revision_saved(section_revision, self._generation)
        self.segmentation_saved.emit(receipt)
        self._set_save_state(EpochSaveState.SAVED)

    def _on_marker_error(self, error, _generation: int = 0) -> None:
        self._set_save_state(EpochSaveState.IDLE)
        self.marker_error_occurred.emit(error)

    def export_current_sections(self) -> None:
        if not self._project_id or not self._recording_id or not self._source or self._section_revision is None:
            return
        export_sections = getattr(self._epoch_port, "export_sections", None)
        if not callable(export_sections):
            self._error_requested.emit(UserError("EPOCH_V2_UNAVAILABLE", self.tr("Epoch export unavailable"), self.tr("The current Epoch adapter does not support structured interval export."), False))
            return
        generation = self._generation
        project_id, recording_id, revision_id = self._project_id, self._recording_id, self._section_revision.epoch_revision_id
        source_id = self._analysis_source_id(self._source)
        self._set_save_state(EpochSaveState.SAVING)

        def on_export_ok(result) -> None:
            self._safe_emit(self._export_result_requested, result, generation)

        def on_export_err(error) -> None:
            self._safe_emit(self._save_state_requested, EpochSaveState.IDLE)
            if isinstance(error, UserError):
                self._safe_emit(self._error_requested, error)
            else:
                self._safe_emit(
                    self._error_requested,
                    UserError("EPOCH_EXPORT_FAILED", self.tr("Exporting Epoch intervals failed"), str(error), True),
                )

        self._run_with_generation(
            lambda: export_sections(project_id, recording_id, revision_id, source_id),
            on_export_ok,
            on_export_err,
            generation=generation,
        )

    def _on_play_tick(self) -> None:
        if not self._is_playing or self._source is None:
            return
        now = monotonic()
        self._playback_last_tick_at = now
        if self._playback_anchor_wall_at is None:
            self._playback_anchor_wall_at = now
            self._playback_anchor_time_us = self._frame_time_us(self._current_frame_index)
        target_time_us = self._playback_anchor_time_us + round(
            max(0.0, now - self._playback_anchor_wall_at)
            * self._playback_rate
            * 1_000_000
        )
        timeline = self._video_timeline()
        latest: DecodedVideoFrame | None = None
        consumed = 0
        while True:
            frame = self._playback_pending_frame
            if frame is None:
                try:
                    frame = self._frame_queue.get_nowait()
                except queue.Empty:
                    break
            self._playback_pending_frame = None
            if frame.generation != self._generation or frame.frame_index <= self._current_frame_index:
                continue
            frame_time_us = self._decoded_frame_time_us(frame)
            if frame_time_us > target_time_us:
                self._playback_pending_frame = frame
                break
            latest = frame
            consumed += 1
        if consumed > 1:
            dropped = consumed - 1
            self._playback_dropped_frames += dropped
            self._perf.increment("playback_dropped_frames", dropped)
        self._playback_frame_credit = 0.0
        self._perf.observe("playback_queue_depth", float(self._frame_queue.qsize()))
        if latest is not None:
            self._last_frame = latest
            self._current_frame_index = latest.frame_index
            self._emit_frame_presentation(latest)
        if (
            self._current_frame_index >= self._source.total_frames - 1
            and target_time_us >= timeline.duration_us
        ):
            self.pause()
            self._set_state(PlaybackState.ENDED)

    def _start_stream_worker(self, start_frame: int) -> None:
        self._stop_thumbnail_worker()
        self._stop_stream_worker()
        source = self._source
        if source is None:
            return
        start_frame = max(0, min(int(start_frame), source.total_frames - 1))
        self._stream_session_id += 1
        session_id = self._stream_session_id
        cancel_event = threading.Event()
        self._stream_cancel_event = cancel_event
        session_queue: queue.Queue[DecodedVideoFrame] = queue.Queue(maxsize=6)
        self._frame_queue = session_queue
        generation = self._generation
        # Frame indices remain authoritative for annotation.  This timestamp
        # merely starts a sequential playback pipe near the current frame; it
        # is never displayed or persisted as annotation timing.
        start_time_us = self._frame_time_us(start_frame)

        def worker() -> None:
            acquired = False
            try:
                # A seek has priority over the stream.  The cancel event and
                # session token are checked while waiting so a rapid timeline
                # click cannot leave a stale stream thread holding the decoder.
                while (
                    not cancel_event.is_set()
                    and generation == self._generation
                    and session_id == self._stream_session_id
                ):
                    acquired = self._decoder_use_lock.acquire(timeout=0.05)
                    if acquired:
                        break
                if (
                    not acquired
                    or cancel_event.is_set()
                    or generation != self._generation
                    or session_id != self._stream_session_id
                ):
                    return
                self._stream_decoder_active = True
                stream_started_at = perf_counter()
                last_yield_at = stream_started_at
                first_yield = True
                for frame in self._decode_stream(
                    source,
                    start_frame,
                    start_time_us,
                    generation,
                    preview=True,
                ):
                    now = perf_counter()
                    decode_ms = (now - last_yield_at) * 1000.0
                    self._last_decode_frame_ms = decode_ms
                    if first_yield:
                        self._stream_startup_ms = (now - stream_started_at) * 1000.0
                        first_yield = False
                    self._perf.observe("decode_frame_ms", decode_ms)
                    last_yield_at = now
                    if (
                        cancel_event.is_set()
                        or generation != self._generation
                        or session_id != self._stream_session_id
                    ):
                        return
                    try:
                        session_queue.put(frame, timeout=0.1)
                        self._perf.observe(
                            "playback_queue_depth", float(session_queue.qsize())
                        )
                    except queue.Full:
                        if (
                            cancel_event.is_set()
                            or generation != self._generation
                            or session_id != self._stream_session_id
                        ):
                            return
            except Exception:
                # A seek or pause can terminate the FFmpeg pipe.  The exact
                # frame path remains responsible for user-visible errors.
                return
            finally:
                self._stream_decoder_active = False
                if acquired:
                    self._decoder_use_lock.release()

        self._stream_thread = threading.Thread(
            target=worker,
            daemon=True,
            name=f"epoch-video-stream-{session_id}",
        )
        self._stream_thread.start()

    def _stop_stream_worker(self) -> None:
        cancel_event = self._stream_cancel_event
        stream_thread = self._stream_thread
        old_queue = self._frame_queue
        had_active_session = (
            cancel_event is not None
            or self._stream_decoder_active
            or (stream_thread is not None and stream_thread.is_alive())
        )
        self._stream_session_id += 1
        self._stream_cancel_event = None
        self._stream_thread = None
        self._frame_queue = queue.Queue(maxsize=6)
        if cancel_event is not None:
            cancel_event.set()
        if had_active_session:
            self._decoder.cancel()
        while True:
            try:
                old_queue.get_nowait()
            except queue.Empty:
                break

    def _stop_thumbnail_worker(self) -> None:
        cancel_event = self._thumbnail_cancel_event
        self._thumbnail_cancel_event = None
        was_active = bool(self._thumbnail_in_flight or self._thumbnail_decoder_active)
        self._thumbnail_in_flight = False
        if cancel_event is not None:
            cancel_event.set()
        if self._thumbnail_decoder_active or (
            was_active
            and not self._stream_decoder_active
            and not self._decode_in_flight
        ):
            self._decoder.cancel()

    def _request_exact_frame(
        self,
        source: SceneVideoDescriptorView,
        target: int,
        generation: int,
        *,
        paused_after: bool,
        request_id: Optional[int] = None,
    ) -> None:
        self._stop_thumbnail_worker()
        self._decode_in_flight = True
        self._decode_serial += 1
        serial = self._decode_serial
        self._active_decode_serial = serial
        spec = (
            source,
            int(target),
            int(generation),
            bool(paused_after),
            request_id,
            serial,
        )
        with self._exact_worker_lock:
            self._pending_exact_request = spec
            if self._exact_worker_active:
                if not self._stream_decoder_active:
                    self._decoder.cancel()
                return
            self._exact_worker_active = True

        def worker() -> None:
            while True:
                with self._exact_worker_lock:
                    next_spec = self._pending_exact_request
                    self._pending_exact_request = None
                    if next_spec is None:
                        self._exact_worker_active = False
                        return
                (
                    req_source,
                    req_target,
                    req_generation,
                    req_paused_after,
                    req_id,
                    req_serial,
                ) = next_spec
                started_at = perf_counter()
                acquired = False
                try:
                    # The stream worker may still be unwinding after cancel().
                    # Wait off the GUI thread, but abandon this request as soon as
                    # a newer seek/generation supersedes it.
                    while True:
                        if (
                            req_generation != self._generation
                            or (
                                req_id is not None
                                and req_id != self._active_seek_request_id
                            )
                            or self._pending_exact_request is not None
                        ):
                            break
                        acquired = self._decoder_use_lock.acquire(timeout=0.05)
                        if acquired:
                            break
                    if (
                        not acquired
                        or req_generation != self._generation
                        or (
                            req_id is not None
                            and req_id != self._active_seek_request_id
                        )
                        or self._pending_exact_request is not None
                    ):
                        continue
                    frame = self._decode_exact_frame(
                        req_source,
                        req_target,
                        -1,
                        req_generation,
                        preview=True,
                    )
                    decode_ms = (perf_counter() - started_at) * 1000.0
                    self._last_decode_frame_ms = decode_ms
                    self._perf.observe("decode_frame_ms", decode_ms)
                    if (
                        req_generation == self._generation
                        and frame.generation == req_generation
                        and (req_id is None or req_id == self._active_seek_request_id)
                        and req_serial == self._active_decode_serial
                        and self._pending_exact_request is None
                    ):
                        if req_id is None:
                            self._safe_emit(self._frame_decoded_requested, frame, req_serial)
                        else:
                            self._safe_emit(
                                self._seek_frame_decoded_requested,
                                frame,
                                req_generation,
                                req_id,
                                req_serial,
                            )
                        if req_paused_after and req_id is None:
                            self._safe_emit(self._state_requested, PlaybackState.PAUSED)
                except UserError as error:
                    if (
                        req_generation == self._generation
                        and req_serial == self._active_decode_serial
                        and self._pending_exact_request is None
                    ):
                        if req_id is not None:
                            self._safe_emit(
                                self._seek_failed_requested,
                                error,
                                req_generation,
                                req_id,
                                req_serial,
                            )
                        else:
                            self._safe_emit(self._state_requested, PlaybackState.ERROR)
                            self._safe_emit(self._error_requested, error)
                except Exception as error:
                    if (
                        req_generation == self._generation
                        and req_serial == self._active_decode_serial
                        and self._pending_exact_request is None
                    ):
                        failure = UserError(
                            "EPOCH_SEEK_FAILED",
                            self.tr("Epoch frame seek failed"),
                            str(error),
                            True,
                        )
                        if req_id is not None:
                            self._safe_emit(
                                self._seek_failed_requested,
                                failure,
                                req_generation,
                                req_id,
                                req_serial,
                            )
                        else:
                            self._safe_emit(self._state_requested, PlaybackState.ERROR)
                            self._safe_emit(self._error_requested, failure)
                finally:
                    if acquired:
                        self._decoder_use_lock.release()
                    if (
                        req_generation == self._generation
                        and req_serial == self._active_decode_serial
                        and self._pending_exact_request is None
                    ):
                        self._safe_emit(
                            self._decode_finished_requested,
                            req_generation,
                            req_serial,
                        )

        threading.Thread(
            target=worker,
            daemon=True,
            name=f"epoch-exact-decode-{serial}",
        ).start()

    def choose_event_run(self, event_run_id: Optional[str]) -> None:
        """Select a real completed event run and refresh the overlay window."""

        candidate = str(event_run_id) if event_run_id else None
        available = {getattr(run, "event_run_id", None) for run in self._event_runs}
        if candidate is not None and candidate not in available:
            return
        self._selected_event_run_id = candidate
        self._settings = SyncPreviewSettingsView(
            external_camera_enabled=self._settings.external_camera_enabled,
            gaze_overlay_enabled=self._settings.gaze_overlay_enabled,
            gaze_trail_enabled=self._settings.gaze_trail_enabled,
            invalid_samples_enabled=self._settings.invalid_samples_enabled,
            event_overlay_enabled=self._settings.event_overlay_enabled,
            trail_duration_ms=self._settings.trail_duration_ms,
            selected_event_run_id=candidate,
        )
        self.settings_loaded.emit(self._settings)
        self._request_overlay_window(candidate)

    def set_overlay_options(
        self,
        settings: Optional[SyncPreviewSettingsView] = None,
        *,
        gaze_overlay_enabled: Optional[bool] = None,
        gaze_trail_enabled: Optional[bool] = None,
        event_overlay_enabled: Optional[bool] = None,
        invalid_samples_enabled: Optional[bool] = None,
        trail_duration_ms: Optional[int] = None,
        persist: bool = False,
    ) -> None:
        """Apply truthful overlay visibility settings without changing data."""

        current = self._settings
        if not isinstance(settings, SyncPreviewSettingsView):
            settings = SyncPreviewSettingsView(
                external_camera_enabled=current.external_camera_enabled,
                gaze_overlay_enabled=current.gaze_overlay_enabled if gaze_overlay_enabled is None else bool(gaze_overlay_enabled),
                gaze_trail_enabled=current.gaze_trail_enabled if gaze_trail_enabled is None else bool(gaze_trail_enabled),
                invalid_samples_enabled=current.invalid_samples_enabled if invalid_samples_enabled is None else bool(invalid_samples_enabled),
                event_overlay_enabled=current.event_overlay_enabled if event_overlay_enabled is None else bool(event_overlay_enabled),
                trail_duration_ms=max(0, int(current.trail_duration_ms if trail_duration_ms is None else trail_duration_ms)),
                selected_event_run_id=self._selected_event_run_id,
            )
        else:
            settings = SyncPreviewSettingsView(
                external_camera_enabled=settings.external_camera_enabled,
                gaze_overlay_enabled=settings.gaze_overlay_enabled,
                gaze_trail_enabled=settings.gaze_trail_enabled,
                invalid_samples_enabled=settings.invalid_samples_enabled,
                event_overlay_enabled=settings.event_overlay_enabled,
                trail_duration_ms=max(0, int(settings.trail_duration_ms)),
                selected_event_run_id=settings.selected_event_run_id,
            )
        self._settings = settings
        self.settings_loaded.emit(settings)
        if persist and self._project_id and self._recording_id:
            project_id, recording_id, generation = self._project_id, self._recording_id, self._generation

            def worker() -> None:
                try:
                    saved = self._video_port.save_settings(project_id, recording_id, settings)
                    if generation == self._generation and isinstance(saved, SyncPreviewSettingsView):
                        self._safe_emit(self._settings_saved_requested, saved, generation)
                except (AttributeError, UserError, RuntimeError):
                    # Settings are auxiliary UI state; an unavailable config
                    # store must not prevent frame playback or annotation.
                    return

            threading.Thread(target=worker, daemon=True).start()

    def set_speed(self, rate: float) -> None:
        try:
            value = float(rate)
        except (TypeError, ValueError):
            value = 1.0
        now = monotonic()
        if self._is_playing and self._playback_anchor_wall_at is not None:
            self._playback_anchor_time_us += round(
                max(0.0, now - self._playback_anchor_wall_at)
                * self._playback_rate
                * 1_000_000
            )
            self._playback_anchor_wall_at = now
        self._playback_rate = max(0.1, min(value, 10.0))
        self._playback_frame_credit = 0.0
        if self._is_playing:
            self._timer.start(self._interval_ms())

    def request_thumbnail_frames(self, frame_indices) -> None:
        """Decode a bounded set of real indexed thumbnails off the GUI thread."""

        source = self._source
        if source is None or not source.video_available or source.total_frames <= 0:
            self.thumbnail_frames_ready.emit({})
            return
        try:
            indices = tuple(sorted({
                max(0, min(int(index), source.total_frames - 1))
                for index in frame_indices
            }))[:48]
        except (TypeError, ValueError):
            self.thumbnail_frames_ready.emit({})
            return
        if not indices:
            self.thumbnail_frames_ready.emit({})
            return
        cached = {index: self._thumbnail_cache[index] for index in indices if index in self._thumbnail_cache}
        missing = tuple(index for index in indices if index not in cached)
        if not missing:
            self.thumbnail_frames_ready.emit(cached)
            return
        # The initial frame and user seeks own the decoder.  Filmstrip work is
        # opportunistic and must never start while loading, seeking, or
        # playing; otherwise a thumbnail can win the decoder race and make
        # the visible frame stale.
        if (
            self._thumbnail_in_flight
            or self._decode_in_flight
            or self._is_playing
            or self._playback_state in {PlaybackState.LOADING, PlaybackState.SEEKING, PlaybackState.PLAYING}
        ):
            self.thumbnail_frames_ready.emit(cached)
            return
        generation = self._generation
        self._thumbnail_in_flight = True
        cancel_event = threading.Event()
        self._thumbnail_cancel_event = cancel_event

        def worker() -> None:
            decoded = dict(cached)
            try:
                for index in missing:
                    if (
                        cancel_event.is_set()
                        or generation != self._generation
                        or self._decode_in_flight
                        or self._is_playing
                        or self._playback_state in {PlaybackState.LOADING, PlaybackState.SEEKING, PlaybackState.PLAYING}
                    ):
                        break
                    acquired = self._decoder_use_lock.acquire(timeout=0.05)
                    if not acquired:
                        break
                    self._thumbnail_decoder_active = True
                    try:
                        if (
                            cancel_event.is_set()
                            or generation != self._generation
                            or self._decode_in_flight
                            or self._is_playing
                            or self._playback_state in {PlaybackState.LOADING, PlaybackState.SEEKING, PlaybackState.PLAYING}
                        ):
                            break
                        frame = self._decode_exact_frame(
                            source,
                            index,
                            -1,
                            generation,
                            preview=True,
                        )
                    except Exception:
                        # A thumbnail is opportunistic; a failed decode must
                        # not put the annotation controller into ERROR.
                        continue
                    finally:
                        self._thumbnail_decoder_active = False
                        self._decoder_use_lock.release()
                    if (
                        not cancel_event.is_set()
                        and generation == self._generation
                        and frame.generation == generation
                    ):
                        decoded[index] = frame
                        self._thumbnail_cache[index] = frame
                        while len(self._thumbnail_cache) > 48:
                            self._thumbnail_cache.pop(next(iter(self._thumbnail_cache)))
            finally:
                if self._thumbnail_cancel_event is cancel_event:
                    self._thumbnail_cancel_event = None
                self._safe_emit(self._thumbnail_frames_requested, decoded, generation)

        threading.Thread(
            target=worker,
            daemon=True,
            name=f"epoch-thumbnail-decode-{generation}",
        ).start()

    def _request_overlay_window(self, event_run_id: Optional[str]) -> None:
        self._dynamic_overlay_serial += 1
        self._dynamic_overlay_pending = None
        self._overlay_range = None
        source = self._source
        project_id = self._project_id
        recording_id = self._recording_id
        generation = self._generation
        if (
            source is None
            or not source.video_available
            or not project_id
            or not recording_id
            or source.total_frames <= 0
            or not hasattr(self._video_port, "get_overlay_window")
        ):
            return
        if (
            str(getattr(source, "analysis_source_id", "original_scene"))
            != "original_scene"
            and self._source_port is not None
        ):
            # Bootstrap installs the immutable fixation-transfer projection
            # through ``set_analysis_source_overlay``.  Do not request the
            # scene-space preview CSV for an external action video.
            return
        frame_count = min(600, source.total_frames)
        if generation == self._initial_load_generation and self._initial_load_pending:
            self._initial_load_pending.add("overlay")

        def load_overlay_window():
            return self._video_port.get_overlay_window(
                project_id,
                recording_id,
                event_run_id,
                0,
                frame_count,
            )

        def on_overlay_ok(window) -> None:
            self._safe_emit(self._overlay_loaded_requested, window, generation)

        def on_overlay_err(error) -> None:
            # Missing artifacts remain unavailable, but terminate the initial
            # read barrier instead of leaving a project open indefinitely.
            self._safe_emit(self._initial_overlay_failed_requested, error, generation)

        self._run_with_generation(
            load_overlay_window,
            on_overlay_ok,
            on_overlay_err,
            generation=generation,
        )

    def _clear_overlay_state(self) -> None:
        self._dynamic_overlay_serial += 1
        self._dynamic_overlay_pending = None
        self._overlay_range = None
        self._frame_time_by_index.clear()
        self._overlay_samples_by_frame.clear()
        self._overlay_timestamps_us = ()
        self._overlay_samples_sorted = ()
        self._overlay_indexed_frame_count = -1
        self._fixation_overlay_intervals = ()
        self._fixation_interval_starts = []
        self._fixation_interval_max_ends = []
        self._mapping_frame_cache.clear()
        self._mapping_requested_frames.clear()
        self._mapping_frame_inflight = None
        self._mapping_frame_pending = None
        self._fixation_mapping_layers.clear()
        self._fixation_mapping_layers_dirty = False

    def _rebuild_overlay_trail_index(self) -> None:
        indexed: list[tuple[int, int, FrameOverlaySampleView]] = []
        for candidates in self._overlay_samples_by_frame.values():
            for sample in candidates:
                if (
                    sample.frame_time_available
                    and sample.frame_time_us is not None
                    and sample.gaze_x is not None
                    and sample.gaze_y is not None
                ):
                    indexed.append(
                        (
                            int(sample.frame_time_us),
                            int(sample.sample_id or 0),
                            sample,
                        )
                    )
        indexed.sort(key=lambda item: (item[0], item[1]))
        self._overlay_timestamps_us = tuple(item[0] for item in indexed)
        self._overlay_samples_sorted = tuple(item[2] for item in indexed)
        self._overlay_indexed_frame_count = len(self._overlay_samples_by_frame)

    def _active_fixation_samples(self, frame_index: int) -> tuple[FrameOverlaySampleView, ...]:
        """Return transfer-row fixation samples whose interval covers the frame.

        Intervals are sorted by ``(start_frame, end_frame, identity)``.  The
        scan walks left from the last interval that starts at or before the
        frame and stops as soon as no earlier interval can still reach the
        frame (tracked with a running maximum of interval ends), so a long
        fixation stays visible without copying its sample onto every frame.
        """
        intervals = self._fixation_overlay_intervals
        if not intervals:
            return ()
        index = bisect_right(self._fixation_interval_starts, frame_index)
        if index <= 0:
            return ()
        active: list[FrameOverlaySampleView] = []
        for position in range(index - 1, -1, -1):
            interval = intervals[position]
            if interval.end_frame >= frame_index:
                active.append(interval.sample)
                continue
            if self._fixation_interval_max_ends[position] < frame_index:
                break
        active.reverse()
        return tuple(active)

    def _on_settings_saved(self, settings: SyncPreviewSettingsView, generation: int) -> None:
        if generation == self._generation:
            self._settings = settings
            self.settings_loaded.emit(settings)

    @staticmethod
    def _analysis_source_id(source) -> str:
        return str(getattr(source, "analysis_source_id", "original_scene") or "original_scene")

    @classmethod
    def _source_identity(cls, source) -> tuple[str, str, str, str, str]:
        return (
            str(getattr(source, "project_id", "") or ""),
            str(getattr(source, "recording_id", "") or ""),
            cls._analysis_source_id(source),
            str(getattr(source, "video_sha256", "") or ""),
            str(getattr(source, "local_video_path", "") or ""),
        )

    @staticmethod
    def _timeline_projection_from_v2(
        revision: EpochSectionRevisionView,
    ) -> tuple[tuple[EpochLabelView, ...], EpochAnnotationRevisionView]:
        """Project V2 conditions into the existing read-only timeline DTO.

        The projection is an internal display DTO for the existing timeline.
        All source data comes from the structured V2 section revision; the
        labels and spans are never persisted through the former V1 API.
        """
        factors = {factor.factor_id: factor for factor in revision.design.factors}
        projected_names: dict[str, str] = {}
        for condition in revision.conditions:
            assignments = tuple(condition.assignments)
            if len(assignments) == 1:
                assignment = assignments[0]
                factor = factors.get(assignment.factor_id)
                level = next(
                    (
                        item for item in (factor.levels if factor is not None else ())
                        if item.level_id == assignment.level_id
                    ),
                    None,
                )
                if factor is not None and level is not None:
                    projected_names[condition.condition_id] = (
                        f"{factor.display_name} {level.display_name}"
                    )
                    continue
            old_name = str(condition.display_name or QCoreApplication.translate("EpochLabelingController", "Old condition"))
            projected_names[condition.condition_id] = QCoreApplication.translate("EpochLabelingController", "Reselect · {old_name}").format(old_name=old_name)
        labels = tuple(
            EpochLabelView(
                condition.condition_id,
                condition.project_id,
                projected_names[condition.condition_id],
                condition.color_hex,
                projected_names[condition.condition_id],
                True,
                condition.created_at_utc,
            )
            for condition in revision.conditions
        )
        spans = tuple(
            EpochSpanView(
                section.section_id,
                section.recording_id,
                section.condition_id,
                section.start_frame_idx,
                section.end_frame_idx,
                section.start_time_us,
                section.end_time_exclusive_us,
                "MANUAL",
                section.note,
                section.supersedes_section_id,
            )
            for section in revision.sections
        )
        projected = EpochAnnotationRevisionView(
            revision.epoch_revision_id,
            revision.recording_id,
            revision.parent_revision_id,
            revision.status,
            revision.video_sha256,
            revision.total_frames,
            0,
            revision.created_at_utc,
            spans,
            revision.analysis_source_id,
            revision.analysis_source_kind,
            None,
        )
        return labels, projected

    def _is_current_source(self, source, generation: int) -> bool:
        return bool(
            generation == self._generation
            and self._source is not None
            and self._source_identity(source) == self._source_identity(self._source)
        )

    @Slot(object, int)
    @_initial_load_callback
    def _on_source_resolved(self, source, generation: int) -> None:
        if generation != self._generation:
            return
        if (
            str(getattr(source, "project_id", "")) != str(self._project_id or "")
            or str(getattr(source, "recording_id", "")) != str(self._recording_id or "")
        ):
            return
        self._source = source
        self._frame_timeline = fallback_video_frame_timeline(source)
        resolved_source_id = self._analysis_source_id(source)
        if self._gaze_samples_source_id is not None and self._gaze_samples_source_id != resolved_source_id:
            self._clear_gaze_samples_state()
        self.source_loaded.emit(source)
        self.frame_timeline_loaded.emit(self._frame_timeline)
        pending = self._pending_analysis_source_overlay
        if pending is not None:
            pending_source_id, pending_rows = pending
            if resolved_source_id == pending_source_id:
                # Re-enter through the normal path so cache invalidation and
                # frame presentation stay identical to an already-loaded
                # descriptor.  ``source_loaded`` is emitted first so the
                # page has the right dimensions before the overlay arrives.
                self.set_analysis_source_overlay(pending_source_id, pending_rows)
        pending_gaze_batches = self._pending_gaze_samples_by_source.pop(resolved_source_id, [])
        if pending_gaze_batches:
            for replace_flag, batch_samples in pending_gaze_batches:
                self._apply_gaze_samples_batch(
                    resolved_source_id,
                    batch_samples,
                    replace=replace_flag,
                )
            self._rebuild_gaze_samples_index()
        threading.Thread(
            target=self._load_annotation_context,
            args=(source, str(self._project_id), str(self._recording_id), generation),
            daemon=True,
        ).start()
        if not source.video_available:
            self._set_state(PlaybackState.EMPTY)
            self._finish_initial_load_part("decode", generation)
            return
        self._decode_in_flight = True
        self._decode_serial += 1
        serial = self._decode_serial
        self._active_decode_serial = serial
        threading.Thread(
            target=self._decode_first_frame,
            args=(source, generation, serial),
            daemon=True,
        ).start()

    def _decode_first_frame(
        self,
        source: SceneVideoDescriptorView,
        generation: int,
        serial: int,
    ) -> None:
        started_at = perf_counter()
        try:
            if not self._decoder.is_available():
                raise UserError(
                    "FFMPEG_UNAVAILABLE",
                    self.tr("FFmpeg unavailable"),
                    self.tr("FFmpeg or ffprobe executable is not available."),
                    False,
                )
            frame = self._decode_exact_frame(
                source,
                0,
                -1,
                generation,
                preview=True,
            )
            decode_ms = (perf_counter() - started_at) * 1000.0
            self._first_frame_decode_ms = decode_ms
            self._last_decode_frame_ms = decode_ms
            self._perf.observe("decode_frame_ms", decode_ms)
            if generation == self._generation and frame.generation == generation:
                if int(frame.frame_index) != 0:
                    raise UserError(
                        "EPOCH_FRAME_INDEX_MISMATCH",
                        self.tr("Epoch first frame unavailable"),
                        self.tr("The decoder did not return exact frame index 0."),
                        False,
                    )
                self._safe_emit(self._frame_decoded_requested, frame, serial)
                self._safe_emit(self._state_requested, PlaybackState.PAUSED)
            try:
                getter = getattr(self._decoder, "get_frame_timeline", None)
                timeline = getter(source) if callable(getter) else None
            except Exception:
                logger.exception("epoch_frame_timeline_probe_failed")
                timeline = None
            if not isinstance(timeline, VideoFrameTimeline):
                timeline = fallback_video_frame_timeline(source)
            if generation == self._generation:
                self._safe_emit(
                    self._frame_timeline_loaded_requested,
                    timeline,
                    generation,
                )
        except UserError as error:
            if generation == self._generation:
                self._safe_emit(self._first_frame_failed_requested, error, generation, serial)
        except Exception as error:
            if generation == self._generation:
                self._safe_emit(
                    self._first_frame_failed_requested,
                    UserError(
                        "EPOCH_DECODE_FAILED",
                        self.tr("Epoch frame load failed"),
                        str(error),
                        True,
                    ),
                    generation,
                    serial,
                )
        finally:
            if generation == self._generation:
                self._safe_emit(self._decode_finished_requested, generation, serial)

    @Slot(object, int)
    @_initial_load_callback
    def _on_frame_timeline_loaded(
        self, timeline: VideoFrameTimeline, generation: int
    ) -> None:
        if generation != self._generation or not isinstance(timeline, VideoFrameTimeline):
            return
        self._frame_timeline = timeline
        self.frame_timeline_loaded.emit(timeline)
        if self._last_frame is not None:
            self._emit_frame_presentation(self._last_frame)

    @Slot(object, int)
    @_initial_load_callback
    def _on_source_load_failed(self, error, generation: int) -> None:
        if generation != self._generation:
            return
        self._set_state(PlaybackState.ERROR)
        self.error_occurred.emit(error)
        self._finish_initial_load_part("decode", generation, error)
        self._finish_initial_load_part("metadata", generation)

    @Slot(object, int, int)
    @_initial_load_callback
    def _on_first_frame_failed(self, error, generation: int, serial: int) -> None:
        if generation != self._generation or serial != self._active_decode_serial:
            return
        self._decode_in_flight = False
        self._set_state(PlaybackState.ERROR)
        self.error_occurred.emit(error)
        if generation == self._initial_load_generation:
            self._initial_load_errors.append(error)

    @Slot(object, int)
    @_initial_load_callback
    def _on_annotation_context_loaded(
        self,
        context: _EpochAnnotationContext,
        generation: int,
    ) -> None:
        if generation != self._generation or not self._is_current_source(context.source, generation):
            return
        self._annotation_context_complete = True
        self._annotation_context_source_identity = self._source_identity(context.source)
        self._section_revision_matches_source = bool(context.section_revision_matches_source)
        self.annotation_context_ready_changed.emit(self.annotation_context_ready)
        self._design = context.design
        self._section_revision = context.section_revision
        self._labels, self._revision = (
            self._timeline_projection_from_v2(self._section_revision)
            if self._section_revision is not None
            else ((), None)
        )
        self.labels_loaded.emit(self._labels)
        self.revision_loaded.emit(self._revision)
        self.design_loaded.emit(self._design)
        self.section_revision_loaded.emit(self._section_revision)
        if not context.section_revision_matches_source:
            self.error_occurred.emit(
                UserError(
                    "EPOCH_SOURCE_REVISION_MISMATCH",
                    self.tr("Epoch structured revision belongs to another source"),
                    self.tr("The saved structured Epoch sections do not match this recording's analysis source and video."),
                    False,
                )
            )
        self._metadata_loaded_requested.emit(context.event_runs, context.settings, generation)

    @Slot(object, object, int)
    @_initial_load_callback
    def _on_annotation_context_failed(self, source, error, generation: int) -> None:
        if generation != self._generation or not self._is_current_source(source, generation):
            return
        self._annotation_context_complete = False
        self._annotation_context_source_identity = None
        self._section_revision_matches_source = False
        self.annotation_context_ready_changed.emit(False)
        self._labels = ()
        self._revision = None
        self._design = None
        self._section_revision = None
        self.labels_loaded.emit(())
        self.import_capability_loaded.emit(None)
        self.revision_loaded.emit(None)
        self.design_loaded.emit(None)
        self.section_revision_loaded.emit(None)
        # Keep the resolved source and any decoded frame intact.  Annotation
        # reads have their own error surface and do not change playback state.
        self.error_occurred.emit(error)
        self._finish_initial_load_part("metadata", generation, error)

    @Slot(object, object, int)
    @_initial_load_callback
    def _on_metadata_loaded(self, event_runs, settings, generation: int) -> None:
        if generation != self._generation:
            return
        self._event_runs = tuple(
            run for run in tuple(event_runs or ())
            if isinstance(getattr(run, "event_run_id", None), str)
        )
        candidate = settings if isinstance(settings, SyncPreviewSettingsView) else SyncPreviewSettingsView()
        available = {run.event_run_id for run in self._event_runs}
        selected = candidate.selected_event_run_id if candidate.selected_event_run_id in available else None
        if selected is None and self._event_runs:
            selected = self._event_runs[0].event_run_id
        self._selected_event_run_id = selected
        self._settings = SyncPreviewSettingsView(
            external_camera_enabled=candidate.external_camera_enabled,
            gaze_overlay_enabled=candidate.gaze_overlay_enabled,
            gaze_trail_enabled=candidate.gaze_trail_enabled,
            invalid_samples_enabled=candidate.invalid_samples_enabled,
            event_overlay_enabled=candidate.event_overlay_enabled,
            trail_duration_ms=candidate.trail_duration_ms,
            selected_event_run_id=selected,
        )
        self.event_runs_loaded.emit(self._event_runs)
        self.settings_loaded.emit(self._settings)
        self._request_overlay_window(selected)
        self._finish_initial_load_part("metadata", generation)

    @Slot(object, int)
    @_initial_load_callback
    def _on_overlay_loaded(self, window, generation: int, *, dynamic: bool = False) -> None:
        if generation != self._generation:
            return
        if not isinstance(window, FrameOverlayWindowView):
            self._finish_initial_load_part(
                "overlay", generation,
                UserError("EPOCH_OVERLAY_INVALID", self.tr("Epoch overlay unavailable"),
                          self.tr("The initial overlay response is invalid."), True),
            )
            return
        if window.project_id != self._project_id or window.recording_id != self._recording_id:
            return
        if window.event_run_id != self._selected_event_run_id:
            return
        if not dynamic:
            self._clear_overlay_state()
            self._clear_gaze_samples_state()
        else:
            self._frame_time_by_index.clear()
            self._overlay_samples_by_frame.clear()
        for entry in window.timeline:
            if entry.frame_time_available and entry.frame_time_us is not None:
                self._frame_time_by_index[int(entry.frame_index)] = int(entry.frame_time_us)
        grouped: dict[int, list[FrameOverlaySampleView]] = {}
        for sample in window.samples:
            grouped.setdefault(int(sample.frame_index), []).append(sample)
            if sample.frame_time_available and sample.frame_time_us is not None:
                self._frame_time_by_index[int(sample.frame_index)] = int(sample.frame_time_us)
        self._overlay_samples_by_frame = {
            frame_index: tuple(sorted(
                values,
                key=lambda sample: (
                    sample.sample_id is None,
                    sample.sample_id if sample.sample_id is not None else 0,
                ),
            ))
            for frame_index, values in grouped.items()
        }
        self._rebuild_overlay_trail_index()
        self._overlay_range = (int(window.start_frame_index), int(window.end_frame_index))
        self.overlay_window_loaded.emit(window)
        if self._last_frame is not None:
            self._emit_frame_presentation(self._last_frame)
        self._finish_initial_load_part("overlay", generation)

    def _ensure_dynamic_overlay(self, frame_index: int) -> None:
        source = self._source
        bounds = self._overlay_range
        if (source is None or bounds is None or self._gaze_overlay_samples_sorted
                or str(getattr(source, "analysis_source_id", "original_scene") or "original_scene") != "original_scene"):
            return
        start, end = bounds
        if start <= frame_index < end and (frame_index < end - 60 or end >= source.total_frames):
            return
        target = max(0, frame_index - 60) if not start <= frame_index < end else max(0, end - 60)
        pending = self._dynamic_overlay_pending
        if pending is not None and pending <= frame_index < pending + 600:
            return
        self._dynamic_overlay_serial += 1
        serial = self._dynamic_overlay_serial
        self._dynamic_overlay_pending = target
        generation, event_run = self._generation, self._selected_event_run_id
        project_id, recording_id = self._project_id, self._recording_id

        def worker():
            try:
                result = self._video_port.get_overlay_window(project_id, recording_id, event_run, target, min(600, source.total_frames - target))
            except Exception as error:
                result = error
            self._safe_emit(self._dynamic_overlay_result, result, generation, serial, event_run)
        threading.Thread(target=worker, daemon=True, name="epoch-overlay-window").start()

    @Slot(object, int, int, object)
    def _on_dynamic_overlay_result(self, window, generation, serial, event_run) -> None:
        if generation != self._generation or serial != self._dynamic_overlay_serial or event_run != self._selected_event_run_id:
            return
        self._dynamic_overlay_pending = None
        if not isinstance(window, FrameOverlayWindowView):
            logger.warning("Epoch overlay window load failed: %s", window)
            return
        self._on_overlay_loaded(window, generation, dynamic=True)

    @Slot(object, int)
    @_initial_load_callback
    def _on_initial_overlay_failed(self, error, generation: int) -> None:
        self._finish_initial_load_part("overlay", generation, error)

    def _finish_initial_load_part(self, part: str, generation: int, error=None) -> None:
        if (
            generation != self._generation
            or generation != self._initial_load_generation
            or part not in self._initial_load_pending
        ):
            return
        if error is not None:
            self._initial_load_errors.append(error)
        self._initial_load_pending.remove(part)
        if not self._initial_load_pending:
            self.initial_load_finished.emit(
                str(self._project_id or ""), str(self._recording_id or ""), generation,
                self._initial_load_errors[0] if self._initial_load_errors else None,
            )

    def _store_mapping_frame_cache(self, frame_index: int, data) -> None:
        self._mapping_frame_cache.pop(frame_index, None)
        self._mapping_frame_cache[frame_index] = data
        while len(self._mapping_frame_cache) > self._MAX_MAPPING_CACHE_ENTRIES:
            self._mapping_frame_cache.pop(next(iter(self._mapping_frame_cache)))

    @Slot(object, int, int)
    def _on_mapping_frame_loaded(self, data, frame_index: int, generation: int) -> None:
        if self._shutting_down:
            return
        self._mapping_requested_frames.discard(frame_index)
        if self._mapping_frame_inflight == frame_index:
            self._mapping_frame_inflight = None
        pending = self._mapping_frame_pending
        self._mapping_frame_pending = None
        if pending is not None and pending != frame_index:
            self._mapping_requested_frames.discard(pending)
        if generation != self._generation:
            return
        self._store_mapping_frame_cache(frame_index, data)
        self._register_fixation_mapping_intervals(data)
        if (
            pending is not None
            and pending != frame_index
            and pending not in self._mapping_frame_cache
        ):
            self._request_mapping_frame_data(pending)
        if self._last_frame is not None and self._last_frame.frame_index == frame_index:
            self._emit_frame_presentation(self._last_frame, request_mapping=False)

    def _request_mapping_frame_data(self, frame_index: int) -> None:
        target_frame = int(frame_index)
        if (
            not (self._show_mapping_mask or self._show_semantic_overlay)
            or self._mapping_port is None
            or not self._project_id
            or not self._recording_id
            or not self._mapping_run_ids
            or target_frame == self._mapping_frame_inflight
        ):
            return
        if target_frame in self._mapping_frame_cache:
            self._mapping_cache_hits += 1
            self._perf.increment("mapping_cache_hits")
            return
        if self._mapping_frame_inflight is not None:
            if self._mapping_frame_pending is not None and self._mapping_frame_pending != target_frame:
                self._mapping_dropped_requests += 1
                self._perf.increment("mapping_pending_overwritten")
            self._mapping_frame_pending = target_frame
            self._mapping_requested_frames.add(target_frame)
            return
        self._mapping_frame_inflight = target_frame
        self._mapping_requested_frames.add(target_frame)
        self._mapping_requests_dispatched += 1
        self._perf.increment("mapping_requests_dispatched")
        project_id, recording_id, generation = self._project_id, self._recording_id, self._generation
        run_ids = self._mapping_run_ids

        def worker() -> None:
            try:
                data = self._mapping_port.get_mapping_frame_data(
                    project_id, recording_id, run_ids, target_frame
                )
            except (AttributeError, UserError, RuntimeError):
                data = None
            self._safe_emit(self._mapping_frame_loaded_requested, data, target_frame, generation)

        threading.Thread(target=worker, daemon=True, name="epoch-mapping-frame").start()

    @Slot(object, int)
    def _on_thumbnail_frames(self, frames, generation: int) -> None:
        self._thumbnail_in_flight = False
        if generation != self._generation:
            return
        if isinstance(frames, dict):
            self.thumbnail_frames_ready.emit(dict(frames))

    @Slot(object, int)
    @_initial_load_callback
    def _on_frame_decoded(self, frame: DecodedVideoFrame, serial: int = 0) -> None:
        if self._shutting_down:
            return
        if frame.generation != self._generation:
            return
        if serial and serial != self._active_decode_serial:
            return
        self._decode_in_flight = False
        self._last_frame = frame
        if frame.generation != self._generation:
            return
        self._current_frame_index = frame.frame_index
        self._emit_frame_presentation(frame)

    @Slot(object, int, int, int)
    def _on_seek_frame_decoded(
        self,
        frame: DecodedVideoFrame,
        generation: int,
        request_id: int,
        serial: int,
    ) -> None:
        if self._shutting_down:
            return
        if generation != self._generation or request_id != self._active_seek_request_id:
            return
        if serial != self._active_decode_serial or frame.generation != generation:
            return
        self._active_seek_request_id = 0
        self._decode_in_flight = False
        self._last_frame = frame
        self._current_frame_index = frame.frame_index
        if self._pending_step_target == frame.frame_index:
            self._pending_step_target = None
        self._emit_frame_presentation(frame)
        self._set_state(PlaybackState.PAUSED)
        if self._resume_after_seek:
            self._resume_after_seek = False
            self.play()

    @Slot(object, int, int, int)
    def _on_seek_failed(self, error, generation: int, request_id: int, serial: int) -> None:
        if generation != self._generation or request_id != self._active_seek_request_id:
            return
        if serial != self._active_decode_serial:
            return
        self._active_seek_request_id = 0
        self._decode_in_flight = False
        resume_after_seek = self._resume_after_seek
        self._resume_after_seek = False
        # FFmpeg uses the same cancellation code when a previous stream is
        # being superseded by a newer seek.  That is normal interaction, not
        # a broken player; keep the transport usable and resume only when the
        # original user action requested it.
        if self._is_cancelled_decode(error):
            self._set_state(PlaybackState.PAUSED)
            if resume_after_seek:
                self.play()
            return
        self._pending_step_target = None
        self._set_state(PlaybackState.ERROR)
        self._error_requested.emit(error)

    @Slot(int, int)
    @_initial_load_callback
    def _on_decode_finished(self, generation: int, serial: int) -> None:
        if generation == self._generation and serial == self._active_decode_serial:
            self._decode_in_flight = False
            self._finish_initial_load_part("decode", generation)

    def _emit_frame_presentation(
        self,
        frame: DecodedVideoFrame,
        *,
        request_mapping: bool = True,
    ) -> None:
        if self._shutting_down:
            return
        self._ensure_dynamic_overlay(frame.frame_index)
        started_at = perf_counter()
        # Presentation time follows the video PTS. Event/fixation rows remain
        # joined by recorded frame identities, with original row timestamps
        # retained on the overlay samples for lineage.
        frame_time_us = self._decoded_frame_time_us(frame)
        frame_samples = self._overlay_samples_by_frame.get(frame.frame_index, ())
        interval_samples = self._active_fixation_samples(frame.frame_index)
        if interval_samples:
            event_samples = frame_samples + tuple(
                sample for sample in interval_samples
                if not any(sample is existing for existing in frame_samples)
            )
        else:
            event_samples = frame_samples
        has_per_frame_gaze = bool(self._gaze_overlay_samples_sorted)
        per_frame_gaze: Optional[FrameOverlaySampleView] = None
        if has_per_frame_gaze:
            per_frame_gaze = self._gaze_sample_for_frame(frame.frame_index, frame_time_us)
            if (
                per_frame_gaze is not None
                and self._settings.gaze_overlay_enabled
                and per_frame_gaze.gaze_x is not None
                and per_frame_gaze.gaze_y is not None
                and (
                    per_frame_gaze.candidate_available
                    or per_frame_gaze.gaze_valid
                    or self._settings.invalid_samples_enabled
                )
            ):
                primary = per_frame_gaze
            else:
                primary = None
        else:
            visible = tuple(
                sample for sample in event_samples
                if (
                    self._settings.gaze_overlay_enabled
                    and sample.gaze_x is not None
                    and sample.gaze_y is not None
                    and (
                        sample.candidate_available
                        or sample.gaze_valid
                        or self._settings.invalid_samples_enabled
                    )
                )
                or (self._settings.event_overlay_enabled and sample.event_type is not None)
            )
            primary = visible[0] if visible else None
        event_labels = tuple(dict.fromkeys(
            str(sample.event_type) for sample in event_samples
            if self._settings.event_overlay_enabled and sample.event_type
        ))
        if request_mapping:
            self._request_mapping_frame_data(frame.frame_index)
        mapping_data = self._mapping_frame_cache.get(frame.frame_index)
        mapping_masks, semantic_annotations = self._mapping_layers_for_frame(
            frame.frame_index, mapping_data
        )
        trail: tuple[FrameOverlaySampleView, ...] = ()
        trail_started_at = perf_counter()
        if self._settings.gaze_trail_enabled and frame_time_us is not None:
            if has_per_frame_gaze:
                trail_anchor_us = (
                    int(per_frame_gaze.frame_time_us)
                    if per_frame_gaze is not None and per_frame_gaze.frame_time_us is not None
                    else int(frame_time_us)
                )
                duration_us = max(0, int(self._settings.trail_duration_ms)) * 1000
                lower_us = trail_anchor_us - duration_us
                start_idx = bisect_left(self._gaze_timestamps_us, lower_us)
                end_idx = bisect_right(self._gaze_timestamps_us, trail_anchor_us)
                window_samples = self._gaze_overlay_samples_sorted[start_idx:end_idx]
            else:
                if self._overlay_indexed_frame_count != len(self._overlay_samples_by_frame):
                    self._rebuild_overlay_trail_index()
                duration_us = max(0, int(self._settings.trail_duration_ms)) * 1000
                lower_us = int(frame_time_us) - duration_us
                start_idx = bisect_left(self._overlay_timestamps_us, lower_us)
                end_idx = bisect_right(self._overlay_timestamps_us, int(frame_time_us))
                window_samples = self._overlay_samples_sorted[start_idx:end_idx]
            if self._settings.invalid_samples_enabled:
                filtered = window_samples
            else:
                filtered = tuple(
                    sample
                    for sample in window_samples
                    if sample.gaze_valid or sample.candidate_available
                )
            trail = filtered[-self._MAX_TRAIL_SAMPLES:]
        self._last_gaze_trail_ms = (perf_counter() - trail_started_at) * 1000.0
        self._perf.observe("gaze_trail_ms", self._last_gaze_trail_ms)
        presentation = EpochFramePresentationView(
            frame=frame,
            frame_time_us=frame_time_us,
            primary_sample=primary,
            trail_samples=trail,
            event_label=" · ".join(event_labels) or None,
            mapping_masks=(
                mapping_masks
                if self._show_mapping_mask else ()
            ),
            semantic_annotations=(
                semantic_annotations
                if self._show_semantic_overlay else ()
            ),
            active_fixation_samples=interval_samples,
        )
        self._safe_emit(self.frame_ready, presentation)
        elapsed_ms = (perf_counter() - started_at) * 1000.0
        self._last_emit_presentation_ms = elapsed_ms
        self._perf.observe("emit_frame_presentation_ms", elapsed_ms)
        self._playback_frames_presented += 1
        self._maybe_log_playback_diagnostics()

    def playback_diagnostics_snapshot(self) -> dict[str, object]:
        elapsed = (
            max(1e-6, monotonic() - self._playback_started_at)
            if self._playback_started_at is not None
            else 0.0
        )
        fps = (
            round(self._playback_frames_presented / elapsed, 2)
            if elapsed > 0.0 and self._playback_frames_presented > 0
            else 0.0
        )
        return {
            "fps": fps,
            "first_frame_decode_ms": round(self._first_frame_decode_ms, 3),
            "stream_startup_ms": round(self._stream_startup_ms, 3),
            "decode_frame_ms_last": round(self._last_decode_frame_ms, 3),
            "presentation_ms_last": round(self._last_emit_presentation_ms, 3),
            "gaze_trail_ms_last": round(self._last_gaze_trail_ms, 3),
            "queue_depth_last": self._frame_queue.qsize(),
            "presented_frames": self._playback_frames_presented,
            "dropped_frames": self._playback_dropped_frames,
            "mapping_cache_size": len(self._mapping_frame_cache),
            "mapping_requests_dispatched": self._mapping_requests_dispatched,
            "mapping_cache_hits": self._mapping_cache_hits,
            "mapping_dropped_requests": self._mapping_dropped_requests,
            "mapping_inflight": self._mapping_frame_inflight,
            "mapping_pending": self._mapping_frame_pending,
        }

    def _maybe_log_playback_diagnostics(self) -> None:
        if not self._is_playing:
            return
        now = monotonic()
        if (
            self._playback_frames_presented not in {30, 120}
            and now - self._last_perf_log_at < 5.0
        ):
            return
        self._last_perf_log_at = now
        snap = self.playback_diagnostics_snapshot()
        logger.debug(
            "Epoch playback telemetry: fps=%.1f decode_ms=%.2f present_ms=%.2f "
            "trail_ms=%.2f queue=%s dropped=%s presented=%s",
            float(snap.get("fps", 0.0) or 0.0),
            float(snap.get("decode_frame_ms_last", 0.0) or 0.0),
            float(snap.get("presentation_ms_last", 0.0) or 0.0),
            float(snap.get("gaze_trail_ms_last", 0.0) or 0.0),
            snap.get("queue_depth_last", 0),
            snap.get("dropped_frames", 0),
            snap.get("presented_frames", 0),
        )

    @staticmethod
    def _mapping_value(item, field: str, default=None):
        return item.get(field, default) if isinstance(item, dict) else getattr(item, field, default)

    def _register_fixation_mapping_intervals(self, data) -> None:
        """Record stable fixation mapping intervals from one frame DTO.

        ``get_mapping_frame_data`` returns the complete fixation
        ``frame_start/frame_end`` range for every covered frame.  Registering
        the whole interval as soon as any DTO arrives keeps AOI names and
        semantic labels alive on frames whose own request was merged away
        during continuous playback.
        """
        if data is None:
            return
        annotations = tuple(getattr(data, "annotations", ()) or ())
        if not annotations:
            return
        masks = tuple(getattr(data, "masks", ()) or ())
        run_identity = (
            str(getattr(data, "mapping_run_id", "") or ""),
            str(getattr(data, "version_id", "") or ""),
        )
        for annotation in annotations:
            try:
                fixation_index = int(self._mapping_value(annotation, "fixation_index"))
                frame_start = int(self._mapping_value(annotation, "frame_start"))
                frame_end = int(self._mapping_value(annotation, "frame_end"))
            except (TypeError, ValueError):
                continue
            fixation_id = self._mapping_value(annotation, "fixation_id")
            fixation_identity = str(fixation_id) if fixation_id else f"index:{fixation_index}"
            aoi_identity = str(self._mapping_value(annotation, "aoi_id") or "")
            if frame_end < frame_start:
                continue
            key = (
                *run_identity,
                fixation_identity,
                aoi_identity,
                frame_start,
                frame_end,
            )
            previous_masks, previous_annotations = self._fixation_mapping_layers.get(
                key, ((), ())
            )
            self._fixation_mapping_layers[key] = (
                masks or previous_masks,
                tuple(dict.fromkeys((*previous_annotations, annotation))),
            )
        while len(self._fixation_mapping_layers) > self._MAX_MAPPING_INTERVAL_ENTRIES:
            self._fixation_mapping_layers.pop(next(iter(self._fixation_mapping_layers)))
        self._fixation_mapping_layers_dirty = True

    def _rebuild_mapping_interval_index(self) -> None:
        ordered = sorted(
            self._fixation_mapping_layers.keys(),
            key=lambda key: (key[-2], key[-1], key),
        )
        self._mapping_interval_starts = [key[-2] for key in ordered]
        self._mapping_interval_keys = ordered
        running_max = -1
        max_ends: list[int] = []
        for key in ordered:
            running_max = max(running_max, int(key[-1]))
            max_ends.append(running_max)
        self._mapping_interval_max_ends = max_ends
        self._fixation_mapping_layers_dirty = False

    def _mapping_intervals_for_frame(
        self, frame_index: int
    ) -> tuple[tuple[tuple[object, ...], tuple[object, ...]], ...]:
        """Return cached ``(masks, annotations)`` for intervals covering the frame.

        Intervals are ordered by ``(frame_start, frame_end, key)``; the scan
        mirrors :meth:`_active_fixation_samples` with a running maximum end so
        a long mapping interval stays reachable without a full scan.
        """
        if not self._fixation_mapping_layers:
            return ()
        if self._fixation_mapping_layers_dirty:
            self._rebuild_mapping_interval_index()
        index = bisect_right(self._mapping_interval_starts, frame_index)
        if index <= 0:
            return ()
        matches: list[tuple[tuple[object, ...], tuple[object, ...]]] = []
        for position in range(index - 1, -1, -1):
            key = self._mapping_interval_keys[position]
            if int(key[-1]) >= frame_index:
                matches.append(self._fixation_mapping_layers[key])
                continue
            if self._mapping_interval_max_ends[position] < frame_index:
                break
        matches.reverse()
        return tuple(matches)

    def _mapping_layers_for_frame(self, frame_index: int, data) -> tuple[tuple[object, ...], tuple[object, ...]]:
        masks = tuple(getattr(data, "masks", ()) or ()) if data is not None else ()
        annotations = tuple(getattr(data, "annotations", ()) or ()) if data is not None else ()
        if masks and annotations:
            return masks, annotations
        visible_masks: list[object] = list(masks)
        visible_annotations: list[object] = list(annotations)
        # Ascending interval order: masks come from the closest covering
        # fixation (the latest-start interval with masks), while every
        # covering fixation's annotations remain available as callouts.
        for cached_masks, cached_annotations in self._mapping_intervals_for_frame(frame_index):
            if cached_masks:
                visible_masks = list(cached_masks)
            visible_annotations.extend(
                annotation for annotation in cached_annotations
                if not any(
                    annotation is existing or annotation == existing
                    for existing in visible_annotations
                )
            )
        return tuple(visible_masks), tuple(visible_annotations)

    @Slot(object, int)
    def _on_design_saved(self, design: EpochDesignView, generation: int) -> None:
        if generation != self._generation:
            return
        self._design = design
        self.design_loaded.emit(design)
        self._set_save_state(EpochSaveState.SAVED)

    @Slot(object, int)
    def _on_section_revision_saved(self, revision: EpochSectionRevisionView, generation: int) -> None:
        if generation != self._generation:
            return
        if self._source is None or str(revision.recording_id) != str(self._recording_id or "") or str(revision.analysis_source_id) != self._analysis_source_id(self._source):
            self._set_save_state(EpochSaveState.CONFLICT)
            self.error_occurred.emit(UserError("EPOCH_SOURCE_REVISION_MISMATCH", self.tr("Epoch section belongs to another source"), self.tr("Reload this recording before editing its sections."), False))
            return
        self._section_revision = revision
        self._design = revision.design
        self._labels, self._revision = self._timeline_projection_from_v2(revision)
        self.design_loaded.emit(self._design)
        self.section_revision_loaded.emit(revision)
        self.labels_loaded.emit(self._labels)
        self.revision_loaded.emit(self._revision)
        self._section_revision_matches_source = True
        self._set_save_state(EpochSaveState.SAVED)

    @Slot(object, int)
    def _on_export_result(self, result: EpochExportResultView, generation: int) -> None:
        if generation != self._generation:
            return
        self.export_result_loaded.emit(result)
        self._set_save_state(EpochSaveState.SAVED)

    @Slot(object, int)
    def _set_state(self, state: PlaybackState) -> None:
        self._playback_state = state
        self.playback_state_changed.emit(state)

    @Slot(object)
    def _set_save_state(self, state: EpochSaveState) -> None:
        self._save_state = state
        self.save_state_changed.emit(state)

    @staticmethod
    def _is_cancelled_decode(error: object) -> bool:
        """Return whether a decoder error only means that work was superseded."""
        return str(getattr(error, "code", "") or "") == "FFMPEG_DECODE_CANCELLED"

    def _interval_ms(self) -> int:
        return max(8, min(32, round(16.0 / max(self._playback_rate, 0.1))))

    def _video_timeline(self) -> VideoFrameTimeline:
        if self._frame_timeline is not None:
            return self._frame_timeline
        if self._source is not None:
            self._frame_timeline = fallback_video_frame_timeline(self._source)
            return self._frame_timeline
        return VideoFrameTimeline.constant_rate(0, 30.0)

    def _frame_time_us(self, frame_index: int) -> int:
        timeline = self._video_timeline()
        if timeline.source == "ffprobe_best_effort_pts":
            value = timeline.time_for_frame(frame_index)
            if value is not None:
                return int(value)
        exact = self._frame_time_by_index.get(int(frame_index))
        if exact is not None:
            return int(exact)
        value = timeline.time_for_frame(frame_index)
        if value is not None:
            return int(value)
        source = self._source
        fps = float(getattr(source, "fps", 0.0) or 0.0) if source is not None else 30.0
        safe_fps = fps if 0.1 <= fps <= 480.0 else 30.0
        return max(0, round(int(frame_index) * 1_000_000 / safe_fps))

    def _decoded_frame_time_us(self, frame: DecodedVideoFrame) -> int:
        if frame.presentation_time_us is not None:
            return int(frame.presentation_time_us)
        timeline = self._video_timeline()
        if timeline.source == "ffprobe_best_effort_pts":
            value = timeline.time_for_frame(frame.frame_index)
            if value is not None:
                return int(value)
        exact = self._frame_time_by_index.get(int(frame.frame_index))
        if exact is not None:
            return int(exact)
        return self._frame_time_us(frame.frame_index)

    def shutdown(self) -> bool:
        """Fully stop playback and background reads before application exit.

        Idempotent: repeated calls neither restart work nor raise.  After
        this returns, background workers may still be finishing a bounded
        operation, but every signal path is closed (``_shutting_down``), the
        generation is advanced so late results are discarded, the playback
        timer and stream worker are stopped, the frame queue is drained, the
        FFmpeg decoder received cancel, and no further mapping or thumbnail
        dispatch can start.
        """
        if self._shutdown_complete:
            return True
        self._shutting_down = True
        self._shutdown_complete = True
        self._generation += 1
        self._reset_annotation_context_state()
        self.pause()
        self._stop_thumbnail_worker()
        with self._exact_worker_lock:
            self._pending_exact_request = None
        self._decoder.cancel()
        self._decode_in_flight = False
        self._pending_step_target = None
        self._mapping_requested_frames.clear()
        self._mapping_frame_inflight = None
        self._mapping_frame_pending = None
        return True
