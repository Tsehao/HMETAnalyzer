from __future__ import annotations

import queue
import threading
import json
import math
from dataclasses import replace
from pathlib import Path
from time import monotonic
from uuid import uuid4
from typing import Any, Callable, Optional, Sequence

from PySide6.QtCore import QObject, QTimer, Qt, Signal, Slot

from hmet_analyzer.application.gaze_display import fixation_key, smoothed_fixation_points
from hmet_analyzer.application.dto.analysis import EventRunDetailView
from hmet_analyzer.application.dto.sync_preview import (
    AlignmentBatchItemResultView,
    AlignmentBatchItemStatus,
    AlignmentBatchResultView,
    AlignmentBatchStatus,
    AlignmentResultView,
    DecodedVideoFrame,
    EventSourceOptionView,
    FrameOverlaySampleView,
    FrameOverlayWindowView,
    FramePresentationView,
    GazeTransferRequestView,
    GazeTransferResultView,
    GazeTransferSampleView,
    ExternalAnalysisSourceDescriptorView,
    PlaybackState,
    SceneVideoDescriptorView,
    SyncAlignmentRequestView,
    SyncVideoPairView,
    SyncPreviewSettingsView,
    SourceIdentityVerificationView,
)
from hmet_analyzer.application.dto.common import ProgressView


from hmet_analyzer.application.ports.sync_preview_port import SyncPreviewPort
from hmet_analyzer.application.ports.video_decoder_port import VideoDecoderPort
from hmet_analyzer.application.errors import UserError
from hmet_analyzer.application.ports.cancellation_port import CancellationPort
from hmet_analyzer.app.workers.task_runner import TaskHandle, TaskRunner
from hmet_analyzer.infrastructure.logging.logger import log_event
from headgaze_v01.api.media import (
    VideoFrameTimeline,
    fallback_video_frame_timeline,
)
from PySide6.QtCore import QCoreApplication



class SyncPreviewController(QObject):
    """Controller managing active project/recording, FFmpeg streaming, overlay caches, and playback scheduling."""

    recordings_loaded = Signal(object)        # tuple[RecordingVideoChoiceView, ...]
    source_loaded = Signal(object)            # SceneVideoDescriptorView
    frame_timeline_loaded = Signal(object)     # VideoFrameTimeline for the scene pane
    event_runs_loaded = Signal(object)        # tuple[EventRunDetailView, ...]
    event_sources_loaded = Signal(str, object)  # recording_id, tuple[EventSourceOptionView, ...]
    settings_loaded = Signal(object)          # SyncPreviewSettingsView
    playback_state_changed = Signal(object)   # PlaybackState
    frame_ready = Signal(object)              # FramePresentationView
    external_frame_ready = Signal(object)     # FramePresentationView
    external_playback_state_changed = Signal(object)  # PlaybackState
    external_source_loaded = Signal(object)   # SceneVideoDescriptorView
    external_frame_timeline_loaded = Signal(object)  # independent action-video timeline
    overlay_window_loaded = Signal(object)    # FrameOverlayWindowView
    error_occurred = Signal(object)           # UserError
    recording_change_requested = Signal(str)  # recording_id for global project switch
    sync_pair_loaded = Signal(object)         # SyncVideoPairView
    external_error = Signal(object)           # UserError scoped to action pane
    alignment_started = Signal(str)           # task id
    alignment_progress = Signal(object)       # ProgressView
    alignment_finished = Signal(object)       # AlignmentResultView
    alignment_confirmation_finished = Signal(object)
    alignment_confirmation_error = Signal(object)
    alignment_batch_finished = Signal(object) # AlignmentBatchResultView
    alignment_error = Signal(object)          # UserError
    alignment_cancelled = Signal(str)         # task id
    gaze_transfer_started = Signal(str)
    gaze_transfer_progress = Signal(object)
    gaze_transfer_finished = Signal(object)
    gaze_transfer_error = Signal(object)
    gaze_transfer_cancelled = Signal(str)
    gaze_transfer_state_changed = Signal(object)
    action_dataset_saved = Signal(object)
    action_dataset_save_error = Signal(object)
    action_dataset_save_progress = Signal(object)  # ProgressView
    progress_changed = Signal(object)         # ProgressView for the global activity bar
    source_identity_verification_started = Signal(str)  # recording_id
    source_identity_verification_progress = Signal(str, object)  # recording_id, ProgressView
    source_identity_verification_finished = Signal(object)  # SourceIdentityVerificationView
    source_identity_verification_error = Signal(str, object)  # recording_id, UserError
    source_identity_verification_cancelled = Signal(str)  # recording_id
    external_video_link_finished = Signal(str, bool)  # recording_id, ok

    # Decode/port workers emit these requests; all QObject and QTimer state is
    # applied by slots on the controller's Qt owner thread.
    _frame_decoded_requested = Signal(object)
    _external_frame_decoded_requested = Signal(object)
    _external_source_loaded_requested = Signal(object, int)
    _frame_timeline_loaded_requested = Signal(object, int)
    _external_frame_timeline_loaded_requested = Signal(object, int)
    _external_state_requested = Signal(object, int)
    _source_loaded_requested = Signal(object, int)
    _sync_pair_loaded_requested = Signal(object, int)
    _alignment_finished_requested = Signal(object, object)
    _alignment_confirmation_finished_requested = Signal(object, object)
    _alignment_confirmation_error_requested = Signal(object, object)
    _alignment_error_requested = Signal(object, object)
    _alignment_cancelled_requested = Signal(object)
    _gaze_transfer_finished_requested = Signal(object, object)
    _gaze_transfer_error_requested = Signal(object, object)
    _dataset_materialize_finished_requested = Signal(object)
    _dataset_materialize_error_requested = Signal(object)
    _dataset_materialize_progress_requested = Signal(object)
    _source_identity_finished_requested = Signal(object, object)
    _source_identity_error_requested = Signal(object, object)
    _existing_sync_artifacts_loaded_requested = Signal(object, object, int)
    _settings_loaded_requested = Signal(object, int)
    _external_link_error_requested = Signal(object)
    _external_link_finished_requested = Signal(str, str, bool)
    _event_runs_loaded_requested = Signal(object, int)
    _event_sources_loaded_requested = Signal(str, object, int)
    _overlay_window_requested = Signal(object, int)
    _state_requested = Signal(object, int)
    _error_requested = Signal(object, int)
    _external_error_requested = Signal(object, int)
    _overlay_fetch_finished_requested = Signal(int)
    _resume_requested = Signal(int)
    _resume_external_requested = Signal(int)
    _alignment_auto_confirm_done_requested = Signal(object, object)
    _alignment_restore_done_requested = Signal(object, object)

    def __init__(
        self,
        port: SyncPreviewPort,
        decoder: VideoDecoderPort,
        external_decoder: VideoDecoderPort | None = None,
        task_runner: TaskRunner | None = None,
        cancellation_factory=None,
        default_settings_factory: Callable[[], SyncPreviewSettingsView] | None = None,
        parent: Optional[QObject] = None,
    ) -> None:
        super().__init__(parent)
        self._port = port
        self._decoder = decoder
        # Production bootstrap supplies a second FFmpeg decoder because one
        # decoder owns one active ffmpeg pipe.  Keeping the fallback makes the
        # controller convenient for focused tests and still preserves separate
        # queues/timers/state for each pane.
        self._external_decoder = external_decoder or decoder
        self._task_runner = task_runner
        self._cancellation_factory = cancellation_factory
        # Settings batch B: when a recording has no saved sync settings, the
        # controller falls back to the saved application defaults instead of
        # the bare DTO defaults.  Already-saved recording settings always win.
        self._default_settings_factory = default_settings_factory
        self._alignment_handle: TaskHandle | None = None
        self._alignment_task_id: str | None = None
        self._alignment_cancel: CancellationPort | None = None
        self._alignment_context: tuple[str, str | None, int, SyncPreviewPort] | None = None
        self._alignment_batch_snapshot: Callable[[bool], AlignmentBatchResultView] | None = None
        self._alignment_batch_size = 0
        self._alignment_confirmation_task_id: str | None = None
        self._alignment_confirmation_context = None
        self._gaze_transfer_handle: TaskHandle | None = None
        self._gaze_transfer_task_id: str | None = None
        self._gaze_transfer_cancel: CancellationPort | None = None
        self._source_identity_handle: TaskHandle | None = None
        self._source_identity_task_id: str | None = None
        self._source_identity_cancel: CancellationPort | None = None
        self._source_identity_context: tuple[str, str, int] | None = None

        self._active_project_id: Optional[str] = None
        self._active_recording_id: Optional[str] = None
        self._recording_choices: tuple[object, ...] = ()
        self._generation: int = 0

        self._current_source: Optional[SceneVideoDescriptorView] = None
        self._current_action: Optional[SceneVideoDescriptorView] = None
        self._frame_timeline: VideoFrameTimeline | None = None
        self._external_frame_timeline: VideoFrameTimeline | None = None
        # Newest frame request per player. A cancelled decode is only out of date
        # when a newer request exists; a pause cancels without asking for a frame.
        self._decode_intents = {"scene": 0, "external": 0}
        self._load_intents = dict(self._decode_intents)
        self._dataset_saving = False
        self._current_alignment: AlignmentResultView | None = None
        self._confirmed_alignments: dict[str, AlignmentResultView] = {}
        # Auto-confirmation of clean alignment results: one token per
        # recording so a later manual confirmation or a re-run always wins.
        self._auto_confirm_tokens: dict[str, str] = {}
        self._alignment_restore_key: tuple | None = None
        self._alignment_restore_token: str | None = None
        self._current_gaze_transfer: GazeTransferResultView | None = None
        self._current_settings = self._default_settings()
        self._current_event_runs: tuple[EventRunDetailView, ...] = ()
        self._current_event_sources: tuple[EventSourceOptionView, ...] = ()
        self._event_sources_known = False
        self._playback_state = PlaybackState.EMPTY
        self._speed = 1.0

        # Overlay cache: mapping from frame_index -> list of samples
        self._overlay_cache: dict[int, list[FrameOverlaySampleView]] = {}
        self._overlay_window_start: int = -1
        self._overlay_window_end: int = -1
        self._overlay_fetching: bool = False
        self._frame_time_by_index: dict[int, int] = {}

        # Playback scheduler
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._on_play_tick)
        self._current_frame_index: int = 0
        self._is_playing: bool = False
        self._playback_frame_credit: float = 0.0
        self._playback_last_tick_at: Optional[float] = None
        self._playback_anchor_wall_at: Optional[float] = None
        self._playback_anchor_time_us = 0
        self._playback_pending_frame: DecodedVideoFrame | None = None
        self._playback_dropped_frames: int = 0

        # Action/external stream state is intentionally independent from the
        # scene stream.  Temporal alignment only provides a mapping; it never
        # couples these playback controls.
        self._external_playback_state = PlaybackState.EMPTY
        self._external_timer = QTimer(self)
        # Video-rate timers are sensitive to the early-fire allowance of
        # Qt's default coarse timer.  A precise timer keeps the external
        # action camera clock close to its probed FPS, especially at 1.0×.
        self._external_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._external_timer.timeout.connect(self._on_external_play_tick)
        self._external_current_frame_index: int = 0
        self._last_external_frame: DecodedVideoFrame | None = None
        self._external_is_playing: bool = False
        self._external_playback_anchor_wall_at: Optional[float] = None
        self._external_playback_anchor_time_us = 0
        self._external_playback_pending_frame: DecodedVideoFrame | None = None
        self._external_frame_queue: queue.Queue[Optional[DecodedVideoFrame]] = queue.Queue(maxsize=4)
        self._external_worker_thread: Optional[threading.Thread] = None
        self._external_stream_cancel_event: Optional[threading.Event] = None
        self._external_frame_time_by_index: dict[int, int] = {}
        self._external_overlay_cache: dict[int, list[FrameOverlaySampleView]] = {}
        self._external_overlay_window_start = -1
        self._external_overlay_window_end = -1
        self._external_overlay_fetching: bool = False

        # Frame queue & background decode worker
        self._frame_queue: queue.Queue[Optional[DecodedVideoFrame]] = queue.Queue(maxsize=4)
        self._worker_thread: Optional[threading.Thread] = None
        # Cancellation belongs to one stream instance.  A shared event that is
        # cleared by the next play request can accidentally revive an old
        # worker while FFmpeg is still being reaped in the background.
        self._stream_cancel_event: Optional[threading.Event] = None
        self._frame_decoded_requested.connect(self._on_frame_decoded)
        self._external_frame_decoded_requested.connect(self._on_external_frame_decoded)
        self._external_source_loaded_requested.connect(self._on_external_source_loaded)
        self._frame_timeline_loaded_requested.connect(self._on_frame_timeline_loaded)
        self._external_frame_timeline_loaded_requested.connect(self._on_external_frame_timeline_loaded)
        self._external_state_requested.connect(self._on_external_state_requested)
        self._source_loaded_requested.connect(self._on_source_loaded)
        self._sync_pair_loaded_requested.connect(self._on_sync_pair_loaded)
        self._alignment_finished_requested.connect(self._on_alignment_succeeded)
        self._alignment_confirmation_finished_requested.connect(self._on_alignment_confirmation_succeeded)
        self._alignment_confirmation_error_requested.connect(self._on_alignment_confirmation_failed)
        self._alignment_error_requested.connect(self._on_alignment_failed)
        self._alignment_cancelled_requested.connect(self._on_alignment_cancelled)
        self._gaze_transfer_finished_requested.connect(self._on_gaze_transfer_succeeded)
        self._gaze_transfer_error_requested.connect(self._on_gaze_transfer_failed)
        self._dataset_materialize_finished_requested.connect(self._on_dataset_materialize_finished)
        self._dataset_materialize_error_requested.connect(self._on_dataset_materialize_error)
        self._dataset_materialize_progress_requested.connect(self._on_dataset_materialize_progress)
        self._source_identity_finished_requested.connect(
            self._on_source_identity_verification_succeeded
        )
        self._source_identity_error_requested.connect(
            self._on_source_identity_verification_failed
        )
        self._existing_sync_artifacts_loaded_requested.connect(self._on_existing_sync_artifacts_loaded)
        self._settings_loaded_requested.connect(self._on_settings_loaded)
        self._event_runs_loaded_requested.connect(self._on_event_runs_loaded)
        self._event_sources_loaded_requested.connect(self._on_event_sources_loaded)
        self._overlay_window_requested.connect(self._on_overlay_window)
        self._state_requested.connect(self._on_state_requested)
        self._error_requested.connect(self._on_error_requested)
        self._external_error_requested.connect(self._on_external_error_requested)
        self._overlay_fetch_finished_requested.connect(self._on_overlay_fetch_finished)
        self._resume_requested.connect(self._resume_playback)
        self._resume_external_requested.connect(self._resume_external_playback)
        self._external_link_error_requested.connect(self._on_external_link_error)
        self._external_link_finished_requested.connect(self._on_external_link_finished)
        self._alignment_auto_confirm_done_requested.connect(
            self._on_alignment_auto_confirm_done
        )
        self._alignment_restore_done_requested.connect(self._on_alignment_restore_done)

    @property
    def generation(self) -> int:
        return self._generation

    def update_port(self, port: SyncPreviewPort) -> None:
        self._port = port

    def load_project_recordings(self, project_id: str, active_recording_id: Optional[str] = None) -> None:
        try:
            choices = self._port.list_recording_choices(project_id)
            self.set_recording_choices(project_id, tuple(choices), active_recording_id)
        except UserError as err:
            self._set_playback_state(PlaybackState.ERROR)
            self.error_occurred.emit(err)

    def set_recording_choices(
        self,
        project_id: str,
        choices,
        active_recording_id: Optional[str] = None,
    ) -> None:
        """Apply metadata supplied by a background project-context preload."""
        choices = tuple(choices)
        target_rec = active_recording_id
        if not target_rec and choices:
            target_rec = choices[0].recording_id

        # The fast preload, the Sync-page refresh, and the full analysis
        # snapshot can all publish the same choices.  Keep the page metadata
        # current, but do not reset the decoder/generation for an unchanged
        # project + recording selection.
        same_selection = (
            self._active_project_id == project_id
            and self._active_recording_id == target_rec
        )
        previous_choices = self._recording_choices
        self._recording_choices = choices
        self._restore_saved_alignments(project_id, choices, target_rec)
        if same_selection:
            if choices != previous_choices:
                self.recordings_loaded.emit(choices)
            if target_rec and self._playback_state in {
                PlaybackState.EMPTY,
                PlaybackState.ERROR,
            }:
                self.load_recording(project_id, target_rec)
            return

        if self._active_project_id != project_id:
            self._confirmed_alignments.clear()
            self._auto_confirm_tokens.clear()
        self._active_project_id = project_id
        self._active_recording_id = target_rec
        self._generation += 1
        self._stop_playback()
        self._stop_external_playback()
        self.recordings_loaded.emit(choices)

        if target_rec:
            self.load_recording(project_id, target_rec)
            return

        self._active_recording_id = None
        self._current_source = None
        self._current_action = None
        self._frame_timeline = None
        self._external_frame_timeline = None
        self._current_alignment = None
        self._current_gaze_transfer = None
        self._event_sources_known = False
        self._current_frame_index = 0
        self._external_current_frame_index = 0
        self._set_playback_state(PlaybackState.EMPTY)
        self._set_external_playback_state(PlaybackState.EMPTY)

    def set_external_video(self, video_path: str) -> None:
        """Use a hand-picked file as the external video; an empty path removes it."""
        project_id, recording_id = self._active_project_id, self._active_recording_id
        if not project_id or not recording_id:
            return
        link = getattr(self._port, "link_external_video", None)
        unlink = getattr(self._port, "unlink_external_video", None)
        if not callable(link) or not callable(unlink):
            return

        def worker() -> None:
            try:
                if video_path:
                    link(project_id, recording_id, video_path)
                else:
                    unlink(project_id, recording_id)
                ok = True
            except Exception as error:  # noqa: BLE001 - shown on the external pane
                ok = False
                self._external_link_error_requested.emit(
                    error
                    if isinstance(error, UserError)
                    else UserError(
                        code="EXTERNAL_VIDEO_LINK_FAILED",
                        title=self.tr("External video not changed"),
                        message=str(error),
                        retryable=True,
                    )
                )
            self._external_link_finished_requested.emit(project_id, recording_id, ok)

        threading.Thread(target=worker, daemon=True, name="sync-external-link").start()

    @Slot(object)
    def _on_external_link_error(self, error: UserError) -> None:
        self.external_error.emit(error)

    @Slot(str, str, bool)
    def _on_external_link_finished(self, project_id: str, recording_id: str, ok: bool) -> None:
        if ok and (project_id, recording_id) == (self._active_project_id, self._active_recording_id):
            self.load_recording(project_id, recording_id)
        self.external_video_link_finished.emit(recording_id, ok)

    def load_recording(self, project_id: str, recording_id: str) -> None:
        self._active_project_id = project_id
        self._active_recording_id = recording_id
        self._generation += 1
        gen = self._generation
        self._load_intents = {
            player: self._new_decode_intent(player) for player in self._decode_intents
        }
        self._stop_playback()
        self._stop_external_playback()
        self._overlay_cache.clear()
        self._overlay_window_start = -1
        self._overlay_window_end = -1
        self._overlay_fetching = False
        self._frame_time_by_index.clear()
        self._external_overlay_cache.clear()
        self._external_overlay_window_start = -1
        self._external_overlay_window_end = -1
        self._external_overlay_fetching = False
        self._external_frame_time_by_index.clear()
        self._current_source = None
        self._current_action = None
        self._current_alignment = None
        self._current_gaze_transfer = None
        self._current_settings = self._default_settings()
        self._current_event_runs = ()
        self._current_event_sources = ()
        self._event_sources_known = False
        self._current_frame_index = 0
        self._external_current_frame_index = 0

        self._set_playback_state(PlaybackState.LOADING)
        self._set_external_playback_state(PlaybackState.LOADING)

        # Each stream and optional metadata now has its own worker.  The scene
        # first frame can reach the page without waiting for source pairing,
        # the external camera decode, or artifact/settings lookups.
        for name, target in (
            ("sync-scene-load", self._load_scene_preview),
            ("sync-external-load", self._load_external_preview),
            ("sync-recording-metadata", self._load_optional_recording_metadata),
        ):
            threading.Thread(
                target=target,
                args=(project_id, recording_id, gen),
                daemon=True,
                name=f"{name}-{gen}",
            ).start()

    def _new_decode_intent(self, player: str) -> int:
        self._decode_intents[player] += 1
        return self._decode_intents[player]

    def _decode_unless_replaced(
        self,
        player: str,
        intent: int,
        generation: int,
        decode: Callable[[], DecodedVideoFrame],
    ) -> DecodedVideoFrame | None:
        """Decode one frame, or return None when a newer request took over.

        A pause also cancels the decoder but asks for no other frame, so the
        frame is read again instead of leaving the player loading forever.
        """
        attempts = 5
        for attempt in range(attempts):
            try:
                return decode()
            except Exception as error:
                if str(getattr(error, "code", "") or "") != "FFMPEG_DECODE_CANCELLED":
                    raise
                if intent != self._decode_intents[player] or generation != self._generation:
                    return None
                if attempt == attempts - 1:
                    raise
        return None

    def forget_sync_results(self, recording_id: str) -> None:
        """Drop a recording's deleted sync results; the files left are read again."""
        self._confirmed_alignments.pop(recording_id, None)
        self._auto_confirm_tokens.pop(recording_id, None)
        # A restore that is still running may have read the deleted files.
        self._alignment_restore_token = None
        self._alignment_restore_key = None
        if recording_id == self._active_recording_id and self._active_project_id:
            self.load_recording(self._active_project_id, recording_id)
        if self._active_project_id:
            self._restore_saved_alignments(
                self._active_project_id, self._recording_choices, self._active_recording_id
            )

    def sync_task_running(self) -> bool:
        """Whether a task may be reading or writing alignment files."""
        return bool(
            self._alignment_task_id
            or self._alignment_confirmation_task_id
            or self._auto_confirm_tokens
            or self._gaze_transfer_task_id
            or self._dataset_saving
        )

    def _load_scene_preview(
        self, project_id: str, recording_id: str, generation: int
    ) -> None:
        """Load and publish the scene source and first frame independently."""
        try:
            source = self._port.get_scene_video(project_id, recording_id)
            if generation != self._generation:
                return
            self._source_loaded_requested.emit(source, generation)
            if not getattr(source, "video_available", True):
                self._state_requested.emit(PlaybackState.EMPTY, generation)
                return
            if not self._decoder.is_available():
                raise UserError(
                    code="FFMPEG_UNAVAILABLE",
                    title=self.tr("FFmpeg unavailable"),
                    message=self.tr("FFmpeg or ffprobe executable is not installed or configured."),
                    retryable=False,
                )

            frame = self._decode_unless_replaced(
                "scene",
                self._load_intents["scene"],
                generation,
                lambda: self._decode_scene_exact_frame(source, 0, 0, generation),
            )
            if frame is None or generation != self._generation:
                return
            self._frame_decoded_requested.emit(frame)
            self._state_requested.emit(PlaybackState.READY, generation)
        except UserError as err:
            if generation == self._generation:
                self._state_requested.emit(PlaybackState.ERROR, generation)
                self._error_requested.emit(err, generation)
        except Exception as ex:
            if generation == self._generation:
                self._state_requested.emit(PlaybackState.ERROR, generation)
                self._error_requested.emit(UserError(
                    code="LOAD_RECORDING_FAILED",
                    title=self.tr("Failed to load recording"),
                    message=str(ex),
                    retryable=True,
                ), generation)

    def _load_external_preview(
        self, project_id: str, recording_id: str, generation: int
    ) -> None:
        """Load the optional action video without coupling it to scene decode."""
        try:
            pair = self._port.get_video_pair(project_id, recording_id)
        except Exception as error:
            # The action player only falls back to an EMPTY state here, so the
            # missing external video is otherwise invisible to the user.
            log_event(
                "sync_preview.video_pair_load_failed",
                "External/scene video pair could not be loaded; action preview stays empty",
                level="WARNING",
                exc=error,
                project_id=project_id,
                recording_id=recording_id,
                generation=generation,
            )
            if generation == self._generation:
                self._external_state_requested.emit(PlaybackState.EMPTY, generation)
            return

        if generation != self._generation:
            return

        self._sync_pair_loaded_requested.emit(pair, generation)
        action = pair.action
        if action is None or pair.availability != "available":
            self._external_state_requested.emit(PlaybackState.EMPTY, generation)
            return

        # Publish the descriptor as soon as the source lookup finishes. The
        # external state remains LOADING until its own first frame is decoded.
        self._external_source_loaded_requested.emit(action, generation)
        try:
            if not self._external_decoder.is_available():
                raise UserError(
                    code="EXTERNAL_FFMPEG_UNAVAILABLE",
                    title=self.tr("External video unavailable"),
                    message=self.tr("FFmpeg is unavailable for the external/action video."),
                    retryable=False,
                )
            frame = self._decode_unless_replaced(
                "external",
                self._load_intents["external"],
                generation,
                lambda: self._decode_external_exact_frame(action, 0, 0, generation),
            )
            if frame is None or generation != self._generation:
                return
            self._external_frame_decoded_requested.emit(frame)
            self._external_state_requested.emit(PlaybackState.READY, generation)
        except Exception as ex:
            if generation == self._generation:
                self._external_state_requested.emit(PlaybackState.ERROR, generation)
                self._external_error_requested.emit(UserError(
                    code="EXTERNAL_VIDEO_LOAD_FAILED",
                    title=self.tr("External video preview unavailable"),
                    message=str(getattr(ex, "message", ex)),
                    retryable=True,
                ), generation)

    def _load_frame_timeline(
        self,
        decoder: VideoDecoderPort,
        source: SceneVideoDescriptorView,
        generation: int,
        external: bool,
    ) -> None:
        """Probe display PTS away from the GUI thread and publish atomically."""
        try:
            getter = getattr(decoder, "get_frame_timeline", None)
            timeline = getter(source) if callable(getter) else None
            if not isinstance(timeline, VideoFrameTimeline):
                timeline = fallback_video_frame_timeline(source)
        except Exception as error:
            # A timestamp probe is an enhancement. Keep the player usable with
            # an explicit, validated CFR estimate when the media tool fails;
            # the accuracy loss is only recorded, never surfaced.
            log_event(
                "sync_preview.frame_timeline_probe_failed",
                "Display-PTS probe failed; falling back to the CFR frame timeline estimate",
                level="DEBUG",
                exc=error,
                video_file=str(getattr(source, "file_name", "") or ""),
                external=external,
                generation=generation,
            )
            timeline = fallback_video_frame_timeline(source)
        signal = (
            self._external_frame_timeline_loaded_requested
            if external
            else self._frame_timeline_loaded_requested
        )
        if generation == self._generation:
            signal.emit(timeline, generation)

    def _default_settings(self) -> SyncPreviewSettingsView:
        """Settings fallback for recordings without a saved configuration."""
        factory = self._default_settings_factory
        if factory is not None:
            try:
                return factory()
            except Exception as error:
                # Saved preview settings silently degrade to bare defaults.
                log_event(
                    "sync_preview.default_settings_factory_failed",
                    "Injected default-settings factory failed; using bare defaults",
                    level="WARNING",
                    exc=error,
                )
        return SyncPreviewSettingsView()

    def _load_optional_recording_metadata(
        self, project_id: str, recording_id: str, generation: int
    ) -> None:
        """Load settings, event choices, overlays, and saved sync results."""
        try:
            try:
                settings = self._port.get_settings(project_id, recording_id)
            except Exception as error:
                # Saved preview settings silently fall back to defaults.
                log_event(
                    "sync_preview.settings_load_failed",
                    "Saved sync preview settings could not be loaded; defaults are used",
                    level="WARNING",
                    exc=error,
                    project_id=project_id,
                    recording_id=recording_id,
                    generation=generation,
                )
                settings = self._default_settings()
            if generation != self._generation:
                return
            try:
                event_runs = tuple(
                    self._port.list_completed_event_runs(project_id, recording_id)
                )
            except Exception as error:
                # Completed event runs disappearing from the selectors is a
                # real catalog failure, not an empty recording.
                log_event(
                    "sync_preview.event_runs_load_failed",
                    "Completed event runs could not be listed for sync preview",
                    level="WARNING",
                    exc=error,
                    project_id=project_id,
                    recording_id=recording_id,
                    generation=generation,
                )
                event_runs = ()
            if generation != self._generation:
                return

            list_sources = getattr(self._port, "list_event_sources", None)
            if callable(list_sources):
                try:
                    event_sources = tuple(list_sources(project_id, recording_id))
                except Exception as error:
                    log_event(
                        "sync_preview.event_sources_load_failed",
                        "Event sources could not be listed for sync preview",
                        level="WARNING",
                        exc=error,
                        project_id=project_id,
                        recording_id=recording_id,
                        generation=generation,
                    )
                    event_sources = ()
            else:
                event_sources = ()
            if not event_sources and event_runs:
                event_sources = tuple(
                    EventSourceOptionView(
                        source_id=str(run.event_run_id),
                        source_kind="event_run",
                        display_label=self.tr("Event Run ({value})").format(value=str(run.event_run_id)[:8]),
                        event_run_id=str(run.event_run_id),
                        total_events=int(getattr(run, "total_events", 0) or 0),
                        algorithm_id=str(getattr(run, "algorithm_id", "") or ""),
                    )
                    for run in event_runs
                    if str(getattr(run, "event_run_id", "") or "").strip()
                )

            selected_source = self._normalise_event_source(
                settings, event_sources, event_runs
            )
            selected_run_id = (
                selected_source.event_run_id if selected_source is not None else None
            )
            if selected_source is not None and (
                selected_source.source_kind != settings.selected_event_source_kind
                or selected_source.source_id != settings.selected_event_source_id
                or selected_run_id != settings.selected_event_run_id
            ):
                settings = replace(
                    settings,
                    selected_event_run_id=selected_run_id,
                    selected_event_source_kind=selected_source.source_kind,
                    selected_event_source_id=selected_source.source_id,
                )

            if generation != self._generation:
                return
            self._settings_loaded_requested.emit(settings, generation)
            self._event_runs_loaded_requested.emit(event_runs, generation)
            self._event_sources_loaded_requested.emit(
                recording_id, event_sources, generation
            )

            try:
                window = self._port.get_overlay_window(
                    project_id, recording_id, selected_run_id, 0, 300
                )
            except Exception as error:
                # Unlike the explicit overlay fetch, this initial-window miss
                # would only show as a gaze overlay that never appears.
                log_event(
                    "sync_preview.initial_overlay_window_failed",
                    "Initial gaze overlay window could not be loaded",
                    level="WARNING",
                    exc=error,
                    project_id=project_id,
                    recording_id=recording_id,
                    event_run_id=selected_run_id,
                    generation=generation,
                )
                window = None
            if generation != self._generation:
                return
            if window is not None:
                self._overlay_window_requested.emit(window, generation)

            existing_alignment = None
            getter_align = getattr(self._port, "get_alignment", None)
            if callable(getter_align):
                try:
                    existing_alignment = getter_align(project_id, recording_id)
                except Exception as error:
                    log_event(
                        "sync_preview.saved_alignment_load_failed",
                        "Saved alignment result could not be loaded",
                        level="WARNING",
                        exc=error,
                        project_id=project_id,
                        recording_id=recording_id,
                        generation=generation,
                    )
                    existing_alignment = None
            if generation != self._generation:
                return

            existing_gaze_transfer = None
            getter_gaze = getattr(self._port, "get_gaze_transfer", None)
            if callable(getter_gaze):
                try:
                    existing_gaze_transfer = getter_gaze(project_id, recording_id)
                except Exception as error:
                    log_event(
                        "sync_preview.saved_gaze_transfer_load_failed",
                        "Saved gaze transfer result could not be loaded",
                        level="WARNING",
                        exc=error,
                        project_id=project_id,
                        recording_id=recording_id,
                        generation=generation,
                    )
                    existing_gaze_transfer = None
            if generation == self._generation and (
                existing_alignment is not None or existing_gaze_transfer is not None
            ):
                self._existing_sync_artifacts_loaded_requested.emit(
                    existing_alignment, existing_gaze_transfer, generation
                )
        except Exception as error:
            # Settings and analysis artifacts are supplementary. Their failure
            # must not change the independent scene or external player state;
            # the individual reads above already log their own failures.
            log_event(
                "sync_preview.optional_metadata_load_aborted",
                "Supplementary sync metadata load aborted before completion",
                level="DEBUG",
                exc=error,
                project_id=project_id,
                recording_id=recording_id,
                generation=generation,
            )
            return

    def _fetch_overlay_window(self, start_frame: int, count: int, event_run_id: Optional[str]) -> None:
        if not self._active_project_id or not self._active_recording_id:
            return
        if self._overlay_fetching:
            return
        self._overlay_fetching = True
        p_id = self._active_project_id
        r_id = self._active_recording_id
        gen = self._generation

        def worker():
            try:
                window = self._port.get_overlay_window(
                    p_id,
                    r_id,
                    event_run_id,
                    start_frame,
                    count,
                )
                if gen == self._generation:
                    self._overlay_window_requested.emit(window, gen)
            except Exception as ex:
                if gen == self._generation:
                    self._error_requested.emit(UserError(
                        code="OVERLAY_LOAD_FAILED",
                        title=self.tr("Failed to load gaze overlay"),
                        message=str(ex),
                        retryable=True,
                    ), gen)
            finally:
                self._overlay_fetch_finished_requested.emit(gen)

        threading.Thread(target=worker, daemon=True).start()

    @Slot(object, int)
    def _on_source_loaded(self, source: SceneVideoDescriptorView, generation: int) -> None:
        if generation != self._generation:
            return
        self._current_source = source
        self._frame_timeline = fallback_video_frame_timeline(source)
        self.source_loaded.emit(source)
        if getattr(source, "video_available", True):
            threading.Thread(
                target=self._load_frame_timeline,
                args=(self._decoder, source, generation, False),
                daemon=True,
                name=f"sync-scene-pts-{generation}",
            ).start()

    @Slot(object, int)
    def _on_frame_timeline_loaded(
        self, timeline: VideoFrameTimeline, generation: int
    ) -> None:
        if generation != self._generation or not isinstance(timeline, VideoFrameTimeline):
            return
        self._frame_timeline = timeline
        self.frame_timeline_loaded.emit(timeline)

    @Slot(object, int)
    def _on_sync_pair_loaded(self, pair: SyncVideoPairView, generation: int) -> None:
        if generation != self._generation:
            return
        self._current_action = pair.action
        self._set_external_playback_state(
            PlaybackState.LOADING if pair.action is not None and pair.availability == "available"
            else PlaybackState.EMPTY
        )
        self.sync_pair_loaded.emit(pair)

    @Slot(object, int)
    def _on_external_source_loaded(
        self, source: SceneVideoDescriptorView, generation: int
    ) -> None:
        if generation != self._generation:
            return
        self._current_action = source
        self._external_frame_timeline = fallback_video_frame_timeline(source)
        self.external_source_loaded.emit(source)
        if getattr(source, "video_available", True):
            threading.Thread(
                target=self._load_frame_timeline,
                args=(self._external_decoder, source, generation, True),
                daemon=True,
                name=f"sync-action-pts-{generation}",
            ).start()

    @Slot(object, int)
    def _on_external_frame_timeline_loaded(
        self, timeline: VideoFrameTimeline, generation: int
    ) -> None:
        if generation != self._generation or not isinstance(timeline, VideoFrameTimeline):
            return
        self._external_frame_timeline = timeline
        self.external_frame_timeline_loaded.emit(timeline)

    @Slot(object, int)
    def _on_external_state_requested(self, state: PlaybackState, generation: int) -> None:
        if generation == self._generation:
            self._set_external_playback_state(state)

    def verify_active_source_identity(self) -> None:
        """Hash the active relative-link source in a cancellable worker."""
        if self._alignment_task_id is not None:
            recording_id = str(self._active_recording_id or "")
            self.source_identity_verification_error.emit(
                recording_id,
                UserError(
                    code="SYNC_ALIGNMENT_ACTIVE",
                    title=self.tr("Sync alignment is running"),
                    message=self.tr("Sync alignment is running the source preflight; wait for the current task to finish."),
                    retryable=True,
                ),
            )
            return
        if self._source_identity_task_id is not None:
            return
        project_id = self._active_project_id
        recording_id = self._active_recording_id
        if not project_id or not recording_id:
            self.source_identity_verification_error.emit(
                str(recording_id or ""),
                UserError(
                    code="SOURCE_IDENTITY_RECORDING_REQUIRED",
                    title=self.tr("Select a recording first"),
                    message=self.tr("Select a recording before checking the source."),
                    retryable=False,
                ),
            )
            return

        task_id = f"relative_identity_{uuid4().hex[:12]}"
        generation = self._generation
        self._source_identity_task_id = task_id
        self._source_identity_context = (project_id, recording_id, generation)
        self._source_identity_cancel = (
            self._cancellation_factory() if self._cancellation_factory else None
        )
        cancellation = self._source_identity_cancel
        self.source_identity_verification_started.emit(recording_id)

        def report_progress(view: ProgressView) -> None:
            if task_id != self._source_identity_task_id:
                return
            normalized = ProgressView(
                task_id=task_id,
                stage=view.stage,
                completed=view.completed,
                total=view.total,
                percent=view.percent,
                message=view.message,
            )
            self.progress_changed.emit(normalized)
            if (
                self._active_project_id == project_id
                and self._active_recording_id == recording_id
                and self._generation == generation
            ):
                self.source_identity_verification_progress.emit(recording_id, normalized)

        def work() -> SourceIdentityVerificationView:
            return self._port.verify_source_identity(
                project_id,
                recording_id,
                report_progress,
                cancellation,
            )

        if self._task_runner is None:
            def fallback() -> None:
                try:
                    result = work()
                except Exception as error:
                    if self._source_identity_task_id == task_id:
                        self._source_identity_error_requested.emit(task_id, error)
                else:
                    if self._source_identity_task_id == task_id:
                        self._source_identity_finished_requested.emit(task_id, result)

            threading.Thread(
                target=fallback,
                daemon=True,
                name=f"source-identity-{recording_id}",
            ).start()
            return

        self._source_identity_handle = self._task_runner.submit(
            work,
            task_id=task_id,
            cancellation=self._source_identity_cancel,
            on_succeeded=self._on_source_identity_verification_succeeded,
            on_failed=self._on_source_identity_verification_failed,
            on_cancelled=self._on_source_identity_verification_cancelled,
        )

    def _on_source_identity_verification_succeeded(
        self, task_id: str, result: SourceIdentityVerificationView
    ) -> None:
        if task_id != self._source_identity_task_id:
            return
        context = self._source_identity_context
        self._source_identity_handle = None
        self._source_identity_cancel = None
        self._source_identity_task_id = None
        self._source_identity_context = None
        if context is not None:
            project_id, recording_id, generation = context
            if (
                self._active_project_id == project_id
                and self._active_recording_id == recording_id
                and self._generation == generation
            ):
                self.source_identity_verification_finished.emit(result)
                # The metadata cache consults the verified per-link digest on
                # reload, avoiding a second full video read on the GUI path.
                self.load_recording(project_id, recording_id)

    def _on_source_identity_verification_failed(self, task_id: str, error: object) -> None:
        if task_id != self._source_identity_task_id:
            return
        context = self._source_identity_context
        self._source_identity_handle = None
        self._source_identity_cancel = None
        self._source_identity_task_id = None
        self._source_identity_context = None
        recording_id = context[1] if context else str(self._active_recording_id or "")
        mapped = error if isinstance(error, UserError) else UserError(
            code=str(getattr(error, "code", "SOURCE_IDENTITY_VERIFICATION_FAILED")),
            title=self.tr("Source check failed"),
            message=str(getattr(error, "message", error)),
            retryable=bool(getattr(error, "recoverable", True)),
            suggested_action=getattr(error, "suggested_action", None),
        )
        if context is None or (
            self._active_project_id == context[0]
            and self._active_recording_id == context[1]
            and self._generation == context[2]
        ):
            if mapped.code == "JOB_CANCELLED":
                self.source_identity_verification_cancelled.emit(recording_id)
            else:
                self.source_identity_verification_error.emit(recording_id, mapped)

    def _on_source_identity_verification_cancelled(self, task_id: str) -> None:
        if task_id != self._source_identity_task_id:
            return
        context = self._source_identity_context
        self._source_identity_handle = None
        self._source_identity_cancel = None
        self._source_identity_task_id = None
        self._source_identity_context = None
        if context is not None and (
            self._active_project_id == context[0]
            and self._active_recording_id == context[1]
            and self._generation == context[2]
        ):
            self.source_identity_verification_cancelled.emit(context[1])

    def cancel_source_identity_verification(self) -> None:
        if self._source_identity_handle is not None:
            self._source_identity_handle.cancel()
        elif self._source_identity_cancel is not None:
            self._source_identity_cancel.request_cancel()

    def run_alignment(
        self,
        request: SyncAlignmentRequestView,
        recording_ids: Sequence[str] | None = None,
    ) -> None:
        """Run temporal alignment through the shared TaskRunner boundary."""
        if self._alignment_handle is not None:
            self.alignment_error.emit(UserError(
                code="SYNC_ALIGNMENT_ACTIVE",
                title=self.tr("A sync task is running"),
                message=self.tr("Wait for the current sync task to finish before starting a new one."),
                retryable=False,
            ))
            return
        if self._source_identity_task_id is not None:
            self.alignment_error.emit(UserError(
                code="SOURCE_IDENTITY_VERIFICATION_ACTIVE",
                title=self.tr("Source check is running"),
                message=self.tr("Wait for the current source check to finish before running sync alignment."),
                retryable=True,
            ))
            return

        raw_ids = (
            recording_ids
            or getattr(request, "recording_ids", ())
            or (request.recording_id,)
        )
        ids = tuple(
            dict.fromkeys(
                str(rid).strip() for rid in raw_ids if str(rid).strip()
            )
        )
        if not ids:
            ids = (request.recording_id,)

        # Freeze every dependency used by this worker. Project switches may
        # update the controller's port while a large media identity pass is
        # running; the submitted request must keep using its original port and
        # its original result context.
        project_id = str(request.project_id)
        for rid in ids:
            self._confirmed_alignments.pop(rid, None)
            self._auto_confirm_tokens.pop(rid, None)
        active_recording_id = self._active_recording_id
        generation = self._generation
        port = self._port
        task_id = f"sync_alignment_{uuid4().hex[:12]}"
        self._alignment_task_id = task_id
        self._alignment_cancel = self._cancellation_factory() if self._cancellation_factory else None
        cancellation = self._alignment_cancel
        self._alignment_context = (project_id, active_recording_id, generation, port)
        self._alignment_batch_size = len(ids)
        self.alignment_started.emit(task_id)

        receipts: list[dict[str, Any]] = [
            {
                "recording_id": rid,
                "status": AlignmentBatchItemStatus.NOT_RUN,
                "alignment": None,
                "error_code": None,
                "error_title": None,
                "error_message": None,
                "suggested_action": None,
                "retryable": False,
                "failed_phase": None,
                "source_identity": None,
            }
            for rid in ids
        ]
        receipts_lock = threading.Lock()
        current: dict[str, int | None] = {"index": None}
        last_progress = {"percent": 0.0}

        def cancellation_requested() -> bool:
            if cancellation is None:
                return False
            checker = getattr(cancellation, "is_cancel_requested", None)
            if not callable(checker):
                checker = getattr(cancellation, "is_cancelled", None)
            return bool(checker()) if callable(checker) else False

        def make_summary(mark_cancelled: bool = False) -> AlignmentBatchResultView:
            with receipts_lock:
                if mark_cancelled:
                    active_index = current["index"]
                    if (
                        active_index is not None
                        and receipts[active_index]["status"] is AlignmentBatchItemStatus.NOT_RUN
                    ):
                        receipts[active_index]["status"] = AlignmentBatchItemStatus.CANCELLED
                    elif active_index is None and not any(
                        item["status"] is AlignmentBatchItemStatus.CANCELLED
                        for item in receipts
                    ):
                        next_index = next(
                            (
                                index
                                for index, item in enumerate(receipts)
                                if item["status"] is AlignmentBatchItemStatus.NOT_RUN
                            ),
                            None,
                        )
                        if next_index is not None:
                            receipts[next_index]["status"] = AlignmentBatchItemStatus.CANCELLED
                items = tuple(
                    AlignmentBatchItemResultView(**item)
                    for item in receipts
                )

            statuses = tuple(item.status for item in items)
            if any(
                status in {AlignmentBatchItemStatus.CANCELLED, AlignmentBatchItemStatus.NOT_RUN}
                for status in statuses
            ):
                batch_status = AlignmentBatchStatus.CANCELLED
            elif all(status is AlignmentBatchItemStatus.SUCCESS for status in statuses):
                batch_status = AlignmentBatchStatus.SUCCESS
            elif any(status is AlignmentBatchItemStatus.SUCCESS for status in statuses):
                batch_status = AlignmentBatchStatus.PARTIAL
            else:
                batch_status = AlignmentBatchStatus.FAILED
            return AlignmentBatchResultView(
                project_id=project_id,
                requested_recording_ids=ids,
                active_recording_id=active_recording_id,
                status=batch_status,
                items=items,
            )

        # Retain a task-scoped snapshot outside the worker return value. The
        # generic TaskWorker intentionally discards that value when its final
        # cancellation check wins, so on_cancelled must still be able to
        # publish completed item receipts.
        self._alignment_batch_snapshot = make_summary

        def report_progress(
            index: int,
            recording_id: str,
            stage: str,
            percent: float,
            message: str,
            *,
            phase_start: float = 0.0,
            phase_span: float = 1.0,
        ) -> None:
            item_percent = max(0.0, min(100.0, float(percent)))
            item_percent = phase_start + phase_span * item_percent
            overall = ((index + item_percent / 100.0) / len(ids)) * 100.0
            overall = max(last_progress["percent"], min(100.0, overall))
            last_progress["percent"] = overall
            self._on_alignment_progress(
                task_id,
                ProgressView(
                    task_id=task_id,
                    stage=stage,
                    completed=int(overall),
                    total=100,
                    percent=overall,
                    message=f"[{index + 1}/{len(ids)} {recording_id}] {message}",
                ),
            )

        def work() -> AlignmentBatchResultView:
            for index, recording_id in enumerate(ids):
                with receipts_lock:
                    current["index"] = index
                if cancellation_requested():
                    with receipts_lock:
                        receipts[index]["status"] = AlignmentBatchItemStatus.CANCELLED
                        current["index"] = None
                    break

                phase = "source_preflight"
                item_req = replace(
                    request,
                    project_id=project_id,
                    recording_id=recording_id,
                    recording_ids=(recording_id,),
                )
                try:
                    phase = "alignment"

                    def alignment_sink(view: ProgressView) -> None:
                        report_progress(
                            index,
                            recording_id,
                            view.stage,
                            view.percent,
                            view.message or view.stage,
                        )

                    alignment = port.run_alignment(item_req, alignment_sink, cancellation)
                    if (
                        str(getattr(alignment, "project_id", "")) != project_id
                        or str(getattr(alignment, "recording_id", "")) != recording_id
                    ):
                        raise UserError(
                            code="SYNC_ALIGNMENT_RESULT_SCOPE_MISMATCH",
                            title=self.tr("Sync result does not match the recording"),
                            message=self.tr("The alignment result returned by the backend does not match the current batch request; it was not applied."),
                            retryable=False,
                        )
                    with receipts_lock:
                        receipts[index]["status"] = AlignmentBatchItemStatus.SUCCESS
                        receipts[index]["alignment"] = alignment
                        current["index"] = None
                    report_progress(
                        index,
                        recording_id,
                        self.tr("Done"),
                        100.0,
                        self.tr("Video alignment computed."),
                    )
                except Exception as error:
                    error_code = str(getattr(error, "code", ""))
                    cancelled_error = error_code.casefold() in {"job_cancelled", "cancelled", "task_cancelled"}
                    if cancelled_error:
                        with receipts_lock:
                            receipts[index]["status"] = AlignmentBatchItemStatus.CANCELLED
                            receipts[index]["failed_phase"] = phase
                            current["index"] = None
                        break

                    message = str(getattr(error, "message", error)) or self.tr("An unknown error occurred")
                    with receipts_lock:
                        receipts[index]["status"] = AlignmentBatchItemStatus.FAILED
                        receipts[index]["error_code"] = error_code or "SYNC_ALIGNMENT_FAILED"
                        receipts[index]["error_title"] = str(
                            getattr(error, "title", "") or self.tr("Video sync failed")
                        )
                        receipts[index]["error_message"] = message
                        receipts[index]["suggested_action"] = getattr(
                            error, "suggested_action", None
                        )
                        receipts[index]["retryable"] = bool(
                            getattr(error, "retryable", getattr(error, "recoverable", True))
                        )
                        receipts[index]["failed_phase"] = phase
                        current["index"] = None
                    report_progress(
                        index,
                        recording_id,
                        self.tr("Recording failed"),
                        100.0,
                        self.tr("Alignment not finished: {message}").format(message=message),
                    )
                    # A normal item failure is isolated. Continue with the
                    # remaining frozen IDs unless cancellation was requested.
                    if cancellation_requested():
                        break

            return make_summary()

        if self._task_runner is None:
            # Compatibility fallback for focused controller tests.  Production
            # bootstrap always supplies the shared TaskRunner.
            def fallback() -> None:
                try:
                    result = work()
                except Exception as exc:
                    if self._alignment_task_id == task_id:
                        self._alignment_error_requested.emit(task_id, exc)
                else:
                    if self._alignment_task_id == task_id:
                        if cancellation_requested():
                            self._alignment_cancelled_requested.emit(task_id)
                        else:
                            self._alignment_finished_requested.emit(task_id, result)
            threading.Thread(target=fallback, daemon=True).start()
            return

        self._alignment_handle = self._task_runner.submit(
            work,
            task_id=task_id,
            cancellation=self._alignment_cancel,
            on_succeeded=self._on_alignment_succeeded,
            on_failed=self._on_alignment_failed,
            on_cancelled=self._on_alignment_cancelled,
        )

    def _alignment_context_is_current(
        self, context: tuple[str, str | None, int, SyncPreviewPort] | None
    ) -> bool:
        return bool(
            context is not None
            and self._active_project_id == context[0]
            and self._port is context[3]
        )

    def _on_alignment_progress(self, task_id: str, view: ProgressView) -> None:
        if (
            task_id != self._alignment_task_id
            or not self._alignment_context_is_current(self._alignment_context)
        ):
            return
        normalized = ProgressView(
            task_id=task_id,
            stage=view.stage,
            completed=view.completed,
            total=view.total,
            percent=view.percent,
            message=view.message,
        )
        self.alignment_progress.emit(normalized)
        self.progress_changed.emit(normalized)

    def _clear_alignment_task(self) -> None:
        self._alignment_handle = None
        self._alignment_cancel = None
        self._alignment_task_id = None
        self._alignment_context = None
        self._alignment_batch_snapshot = None
        self._alignment_batch_size = 0

    @staticmethod
    def _alignment_item_error(item: AlignmentBatchItemResultView) -> UserError:
        return UserError(
            code=item.error_code or "SYNC_ALIGNMENT_FAILED",
            title=item.error_title or QCoreApplication.translate("SyncPreviewController", "Video sync failed"),
            message=item.error_message or QCoreApplication.translate("SyncPreviewController", "Sync alignment of this recording did not finish."),
            retryable=item.retryable,
            suggested_action=item.suggested_action,
        )

    def _finish_alignment_batch(
        self, task_id: str, result: AlignmentBatchResultView
    ) -> None:
        if task_id != self._alignment_task_id:
            return
        context = self._alignment_context
        self._clear_alignment_task()
        if not self._alignment_context_is_current(context):
            return

        # Recording selection can change while a frozen batch is running. Keep
        # its summary, but apply an alignment only when it belongs to the page's
        # currently selected recording. Never fall back to another batch item.
        active_recording_id = self._active_recording_id
        active_item = next(
            (
                item
                for item in result.items
                if item.recording_id == active_recording_id
            ),
            None,
        )
        if active_item is None and len(result.items) == 1:
            active_item = result.items[0]
            if not self._active_recording_id:
                self._active_recording_id = active_item.recording_id

        if active_item is not None:
            if active_item.source_identity is not None:
                self.source_identity_verification_finished.emit(
                    active_item.source_identity
                )
            if active_item.status is AlignmentBatchItemStatus.SUCCESS:
                alignment = active_item.alignment
                if alignment is not None:
                    self._current_alignment = alignment
                    self.alignment_finished.emit(alignment)
            elif active_item.status is AlignmentBatchItemStatus.FAILED:
                error = self._alignment_item_error(active_item)
                if active_item.failed_phase == "source_identity":
                    self.source_identity_verification_error.emit(
                        active_item.recording_id, error
                    )
                self.alignment_error.emit(error)
            elif active_item.status in {
                AlignmentBatchItemStatus.CANCELLED,
                AlignmentBatchItemStatus.NOT_RUN,
            }:
                if active_item.failed_phase == "source_identity":
                    self.source_identity_verification_cancelled.emit(
                        active_item.recording_id
                    )
                self.alignment_cancelled.emit(task_id)
        elif result.status is AlignmentBatchStatus.CANCELLED:
            self.alignment_cancelled.emit(task_id)

        self.alignment_batch_finished.emit(result)
        self._auto_confirm_alignments(
            item.alignment
            for item in result.items
            if item.status is AlignmentBatchItemStatus.SUCCESS
            and item.alignment is not None
        )

    def _on_alignment_succeeded(self, task_id: str, result: object) -> None:
        if isinstance(result, AlignmentBatchResultView):
            self._finish_alignment_batch(task_id, result)
            return
        if task_id != self._alignment_task_id:
            return
        context = self._alignment_context
        self._clear_alignment_task()
        if not self._alignment_context_is_current(context):
            return
        if (
            isinstance(result, AlignmentResultView)
            and result.project_id == self._active_project_id
            and result.recording_id == self._active_recording_id
        ):
            self._current_alignment = result
            self.alignment_finished.emit(result)
            self._auto_confirm_alignments((result,))

    def _on_existing_sync_artifacts_loaded(
        self, alignment: AlignmentResultView | None, gaze_transfer: GazeTransferResultView | None, gen: int
    ) -> None:
        if gen != self._generation:
            return
        if alignment is not None:
            self._current_alignment = alignment
            is_accepted = bool(getattr(alignment, "accepted", False) or "confirmed_" in (alignment.output_dir or ""))
            if is_accepted:
                self._confirmed_alignments[alignment.recording_id] = alignment
                self.alignment_finished.emit(alignment)
                self.alignment_confirmation_finished.emit(alignment)
            else:
                self.alignment_finished.emit(alignment)
                self._auto_confirm_alignments((alignment,))
        if gaze_transfer is not None:
            self._current_gaze_transfer = gaze_transfer
            self._pin_event_run_from_transfer(gaze_transfer)
            self.gaze_transfer_finished.emit(gaze_transfer)
            self.gaze_transfer_state_changed.emit(gaze_transfer)
            if (
                gaze_transfer.external_gaze_available
                and gaze_transfer.result_csv
                and gaze_transfer.output_dir
            ):
                self._fetch_external_gaze_window(
                    self._external_current_frame_index,
                    500,
                    gaze_transfer.output_dir,
                )

    @staticmethod
    def _is_synthetic_event_run_id(value: str | None) -> bool:
        """Return whether an ID names a derived source rather than an EVT run.

        ``sync:action_external`` was used by the earlier visible-source
        selector.  It is an analysis-source ID and cannot be passed to the
        event-run service, so Save/Mapping must translate it through the
        immutable transfer manifest first.
        """
        normalized = str(value or "").strip().casefold()
        return normalized.startswith(("sync:", "external:")) or normalized in {
            "action_external",
            "external",
        }

    @classmethod
    def _normalise_event_run_id(
        cls,
        selected_event_run_id: str | None,
        event_runs: tuple[EventRunDetailView, ...] | list[EventRunDetailView] | tuple[object, ...],
    ) -> str | None:
        """Choose a real completed EVT run for overlays and new transfers."""
        selected = str(selected_event_run_id or "").strip() or None
        available = tuple(
            str(getattr(run, "event_run_id", "") or "").strip()
            for run in (event_runs or ())
        )
        available = tuple(run_id for run_id in available if run_id)
        if selected and selected in available:
            return selected
        if available:
            # A synthetic source ID or a stale setting must never be sent to
            # the event-run backend.  The first completed run is deterministic
            # because the adapter returns runs in backend order.
            return available[0]
        if selected and not cls._is_synthetic_event_run_id(selected):
            # Preserve an explicit ID when the event index is temporarily
            # unavailable; the backend/source builder remains the final
            # authority on whether that run is readable.
            return selected
        return None

    @classmethod
    def _normalise_event_source(
        cls,
        settings: SyncPreviewSettingsView,
        event_sources: tuple[EventSourceOptionView, ...] | list[EventSourceOptionView],
        event_runs: tuple[EventRunDetailView, ...] | list[EventRunDetailView] | tuple[object, ...] = (),
    ) -> EventSourceOptionView | None:
        """Resolve a persisted source selection against the current recording."""
        sources = tuple(
            source for source in (event_sources or ())
            if getattr(source, "available", True)
        )
        selected_kind = str(settings.selected_event_source_kind or "").strip()
        selected_id = str(settings.selected_event_source_id or "").strip()
        if selected_kind and selected_id:
            match = next(
                (
                    source
                    for source in sources
                    if str(getattr(source, "source_kind", "")) == selected_kind
                    and str(getattr(source, "source_id", "")) == selected_id
                ),
                None,
            )
            if match is not None:
                return match

        selected_run_id = str(settings.selected_event_run_id or "").strip()
        if selected_run_id:
            match = next(
                (
                    source
                    for source in sources
                    if str(getattr(source, "event_run_id", "") or "") == selected_run_id
                ),
                None,
            )
            if match is not None:
                return match

        if sources:
            return sources[0]

        # Legacy ports expose only completed Event Runs. Do not infer a
        # newest run; preserve their backend order and make that run explicit.
        for run in event_runs or ():
            run_id = str(getattr(run, "event_run_id", "") or "").strip()
            if run_id:
                return EventSourceOptionView(
                    source_id=run_id,
                    source_kind="event_run",
                    display_label=QCoreApplication.translate("SyncPreviewController", "Event Run ({value})").format(value=run_id[:8]),
                    event_run_id=run_id,
                    total_events=int(getattr(run, "total_events", 0) or 0),
                    algorithm_id=str(getattr(run, "algorithm_id", "") or ""),
                )
        return None

    def _selected_event_source(self) -> EventSourceOptionView | None:
        """Return the currently pinned source, if source discovery is ready."""
        if self._event_sources_known:
            return self._normalise_event_source(
                self._current_settings,
                self._current_event_sources,
                self._current_event_runs,
            )
        if self._current_event_runs:
            return self._normalise_event_source(
                self._current_settings,
                (),
                self._current_event_runs,
            )
        return None

    @staticmethod
    def _transfer_manifest_payload(
        transfer: GazeTransferResultView | object | None,
    ) -> tuple[dict[str, Any], Path | None]:
        """Read the immutable transfer manifest from a result or output dir."""
        candidates: list[Path] = []
        raw_manifest = getattr(transfer, "manifest_path", None)
        raw_output = getattr(transfer, "output_dir", None)
        for raw in (raw_manifest,):
            if isinstance(raw, (str, Path)) and str(raw).strip():
                candidates.append(Path(raw))
        if isinstance(raw_output, (str, Path)) and str(raw_output).strip():
            candidates.append(Path(raw_output) / "manifest.json")
        seen: set[str] = set()
        for candidate in candidates:
            try:
                resolved = candidate.expanduser()
                key = str(resolved)
                if key in seen or not resolved.is_file():
                    continue
                seen.add(key)
                payload = json.loads(resolved.read_text(encoding="utf-8"))
            except (OSError, TypeError, ValueError):
                continue
            if isinstance(payload, dict):
                return payload, resolved
        return {}, None

    def _resolve_event_source_for_save(
        self,
        transfer: GazeTransferResultView | object,
    ) -> tuple[str | None, str | None, str | None, dict[str, Any]]:
        """Resolve the exact event source pinned by transfer/manifest lineage."""
        manifest, _manifest_path = self._transfer_manifest_payload(transfer)
        manifest_kind = str(
            manifest.get("event_source")
            or manifest.get("event_source_kind")
            or ""
        ).strip()
        if manifest_kind == "local_event_run":
            manifest_kind = "event_run"
        transfer_kind = str(getattr(transfer, "event_source_kind", "") or "").strip()
        if transfer_kind == "local_event_run":
            transfer_kind = "event_run"
        source_kind = manifest_kind or transfer_kind or None
        manifest_event = str(manifest.get("event_run_id") or "").strip() or None
        transfer_event = str(getattr(transfer, "event_run_id", "") or "").strip() or None
        event_run_id = manifest_event or transfer_event
        source_id = (
            str(manifest.get("event_source_id") or "").strip() or None
        ) or (
            str(getattr(transfer, "event_source_id", "") or "").strip() or None
        )
        selected_source = self._selected_event_source()
        if source_kind is None and selected_source is not None:
            source_kind = selected_source.source_kind
        if source_id is None and selected_source is not None:
            source_id = selected_source.source_id
        if source_kind is None:
            source_kind = "event_run" if event_run_id else None
        if source_kind == "event_run" and source_id is None:
            source_id = event_run_id
        if source_kind == "vendor_native_fallback":
            event_run_id = None
            source_id = source_id or "vendor_native"
        return source_kind, source_id, event_run_id, manifest

    def _pin_event_source_from_transfer(self, transfer: GazeTransferResultView | object) -> None:
        kind, source_id, event_run_id, _manifest = self._resolve_event_source_for_save(transfer)
        if kind and (
            kind != self._current_settings.selected_event_source_kind
            or source_id != self._current_settings.selected_event_source_id
            or event_run_id != self._current_settings.selected_event_run_id
        ):
            self._current_settings = replace(
                self._current_settings,
                selected_event_run_id=event_run_id,
                selected_event_source_kind=kind,
                selected_event_source_id=source_id,
            )
            self.settings_loaded.emit(self._current_settings)

    def _pin_event_run_from_transfer(self, transfer: GazeTransferResultView | object) -> None:
        """Compatibility alias retained for existing signal flow."""
        self._pin_event_source_from_transfer(transfer)

    def _alignment_id_from_transfer(
        self,
        transfer: GazeTransferResultView | object,
        manifest: dict[str, Any],
    ) -> str:
        alignment_id = str(getattr(transfer, "alignment_id", "") or "").strip()
        if not alignment_id:
            alignment_id = str(manifest.get("alignment_id") or "").strip()
        if alignment_id:
            return alignment_id

        raw_output = getattr(transfer, "output_dir", None)
        candidates: list[Path] = []
        if isinstance(raw_output, (str, Path)) and str(raw_output).strip():
            output_dir = Path(raw_output)
            candidates.append(output_dir / "temporal_alignment_snapshot.json")
        _payload, manifest_path = self._transfer_manifest_payload(transfer)
        if manifest_path is not None:
            candidates.append(manifest_path.parent / "temporal_alignment_snapshot.json")
        for candidate in candidates:
            try:
                snapshot = json.loads(candidate.read_text(encoding="utf-8"))
            except (OSError, TypeError, ValueError):
                continue
            if not isinstance(snapshot, dict):
                continue
            candidate_id = str(snapshot.get("alignment_id") or "").strip()
            if candidate_id:
                return candidate_id
        return ""

    def _transfer_alignment_is_accepted(
        self,
        transfer: GazeTransferResultView | object,
        manifest: dict[str, Any],
    ) -> bool:
        """Allow Save after reload when only the transfer snapshot is loaded."""
        candidates: list[Path] = []
        raw_output = getattr(transfer, "output_dir", None)
        if isinstance(raw_output, (str, Path)) and str(raw_output).strip():
            candidates.append(Path(raw_output) / "temporal_alignment_snapshot.json")
        _payload, manifest_path = self._transfer_manifest_payload(transfer)
        if manifest_path is not None:
            candidates.append(manifest_path.parent / "temporal_alignment_snapshot.json")
        expected_id = str(manifest.get("alignment_id") or "").strip()
        for candidate in candidates:
            try:
                snapshot = json.loads(candidate.read_text(encoding="utf-8"))
            except (OSError, TypeError, ValueError):
                continue
            if not isinstance(snapshot, dict):
                continue
            accepted = snapshot.get("accepted") is True or str(
                snapshot.get("accepted") or ""
            ).strip().casefold() in {"1", "true", "yes", "y", "t"}
            status = str(snapshot.get("status") or "").strip().casefold()
            snapshot_id = str(snapshot.get("alignment_id") or "").strip()
            if accepted and status in {"ok", "accepted", "completed"} and (
                not expected_id or not snapshot_id or snapshot_id == expected_id
            ):
                return True
        return False

    def set_alignment_confirmed(self, alignment: AlignmentResultView) -> None:
        """Persist the user's choice before making it available to transfer."""
        if self._alignment_confirmation_task_id is not None:
            return
        if (
            alignment.project_id != self._active_project_id
            or alignment.recording_id != self._active_recording_id
            or self._alignment_task_id is not None
        ):
            self.alignment_confirmation_error.emit(UserError(
                code="SYNC_CONFIRMATION_SCOPE_INVALID", title=self.tr("Cannot confirm the alignment"),
                message=self.tr("Wait for the current computation to finish and confirm the alignment in the matching recording."), retryable=False,
            ))
            return
        confirmer = getattr(self._port, "confirm_alignment", None)
        task_id = f"sync_confirm_{uuid4().hex[:12]}"
        self._alignment_confirmation_task_id = task_id
        self._alignment_confirmation_context = (
            self._active_project_id, self._active_recording_id, self._generation, self._port
        )
        self._confirmed_alignments.pop(alignment.recording_id, None)
        self._auto_confirm_tokens.pop(alignment.recording_id, None)

        def work():
            if not callable(confirmer):
                raise UserError(
                    code="SYNC_CONFIRMATION_UNAVAILABLE", title=self.tr("Cannot save the confirmation"),
                    message=self.tr("The current service does not support saving frame-by-frame confirmations."), retryable=False,
                )
            result = confirmer(alignment)
            if not isinstance(result, AlignmentResultView) or (
                result.project_id != alignment.project_id
                or result.recording_id != alignment.recording_id
            ):
                raise UserError(
                    code="SYNC_CONFIRMATION_RESULT_INVALID", title=self.tr("Confirmation does not match"),
                    message=self.tr("The confirmation does not match the current recording; it was not applied."), retryable=False,
                )
            return result

        if self._task_runner is not None:
            self._task_runner.submit(
                work, task_id=task_id,
                on_succeeded=self._on_alignment_confirmation_succeeded,
                on_failed=self._on_alignment_confirmation_failed,
            )
        else:
            def fallback():
                try:
                    result = work()
                except Exception as error:
                    self._alignment_confirmation_error_requested.emit(task_id, error)
                else:
                    self._alignment_confirmation_finished_requested.emit(task_id, result)
            threading.Thread(target=fallback, daemon=True, name=task_id).start()

    def _on_alignment_confirmation_succeeded(self, task_id: str, result: AlignmentResultView) -> None:
        if task_id != self._alignment_confirmation_task_id:
            return
        context = self._alignment_confirmation_context
        self._alignment_confirmation_task_id = None
        self._alignment_confirmation_context = None
        if context is None or context[0] != self._active_project_id or context[3] is not self._port:
            return
        self._confirmed_alignments[result.recording_id] = result
        if context[1] == self._active_recording_id and context[2] == self._generation:
            self._current_alignment = result
            self.alignment_confirmation_finished.emit(result)

    def _on_alignment_confirmation_failed(self, task_id: str, error: object) -> None:
        if task_id != self._alignment_confirmation_task_id:
            return
        context = self._alignment_confirmation_context
        self._alignment_confirmation_task_id = None
        self._alignment_confirmation_context = None
        if context is None or context[:3] != (
            self._active_project_id, self._active_recording_id, self._generation
        ):
            return
        mapped = error if isinstance(error, UserError) else UserError(
            code="SYNC_CONFIRMATION_FAILED", title=self.tr("Saving the confirmation failed"),
            message=str(getattr(error, "message", error)), retryable=True,
        )
        self.alignment_confirmation_error.emit(mapped)

    # ------------------------------------------------------------------
    # Completed alignment == ready for mapping
    # ------------------------------------------------------------------
    @staticmethod
    def _alignment_is_accepted(alignment: AlignmentResultView | None) -> bool:
        return bool(
            alignment is not None
            and (
                getattr(alignment, "accepted", False)
                or "confirmed_" in (alignment.output_dir or "")
            )
        )

    @classmethod
    def _alignment_auto_confirmable(cls, alignment: AlignmentResultView | None) -> bool:
        """A finished alignment is persisted without a manual click.

        An ambiguity (for example low checkpoint coverage) is shown as a
        warning but no longer blocks saving; only an unusable frame map does.
        """
        if alignment is None or not str(alignment.recording_id or "").strip():
            return False
        if cls._alignment_is_accepted(alignment):
            return False
        status = str(getattr(alignment, "status", "") or "").strip().casefold()
        if status not in {"ok", "accepted", "completed"}:
            return False
        if getattr(alignment, "frame_sync_map_error", None):
            return False
        return True

    def _auto_confirm_alignments(self, alignments) -> None:
        confirmer = getattr(self._port, "confirm_alignment", None)
        if not callable(confirmer):
            return
        pending: list[AlignmentResultView] = []
        for alignment in alignments:
            if not self._alignment_auto_confirmable(alignment):
                continue
            if alignment.project_id != self._active_project_id:
                continue
            if (
                alignment.recording_id in self._confirmed_alignments
                or alignment.recording_id in self._auto_confirm_tokens
            ):
                continue
            pending.append(alignment)
        if not pending:
            return
        task_id = f"sync_auto_confirm_{uuid4().hex[:12]}"
        for alignment in pending:
            self._auto_confirm_tokens[alignment.recording_id] = task_id
        project_id = self._active_project_id
        port = self._port

        def work():
            confirmed: list[AlignmentResultView] = []
            failures: list[tuple[str, str]] = []
            for alignment in pending:
                try:
                    result = confirmer(alignment)
                except Exception as error:  # keep the rest of the batch going
                    failures.append(
                        (alignment.recording_id, str(getattr(error, "message", error)))
                    )
                    continue
                if (
                    isinstance(result, AlignmentResultView)
                    and result.project_id == alignment.project_id
                    and result.recording_id == alignment.recording_id
                ):
                    confirmed.append(result)
            return (project_id, port, tuple(confirmed), tuple(failures))

        self._run_background(
            work, task_id, self._alignment_auto_confirm_done_requested
        )

    def _run_background(self, work, task_id: str, done_signal) -> None:
        """Run *work* off the UI thread and deliver ``(task_id, result)``."""
        def fallback() -> None:
            try:
                result = work()
            except Exception as error:
                log_event(
                    "sync_preview.background_task_failed",
                    "Background sync bookkeeping task failed",
                    level="WARNING",
                    exc=error,
                    task_id=task_id,
                )
                return
            done_signal.emit(task_id, result)

        threading.Thread(target=fallback, daemon=True, name=task_id).start()

    def _on_alignment_auto_confirm_done(self, task_id: str, payload: object) -> None:
        project_id, port, confirmed, failures = payload
        if project_id != self._active_project_id or port is not self._port:
            return
        for rid, message in failures:
            if self._auto_confirm_tokens.get(rid) == task_id:
                self._auto_confirm_tokens.pop(rid, None)
            log_event(
                "sync_preview.alignment_auto_confirm_failed",
                "Completed alignment could not be saved automatically",
                level="WARNING",
                project_id=project_id,
                recording_id=rid,
                detail=message,
            )
            if rid == self._active_recording_id:
                self.alignment_confirmation_error.emit(UserError(
                    code="SYNC_AUTO_CONFIRMATION_FAILED",
                    title=self.tr("Auto-saving the alignment failed"),
                    message=self.tr("{message} (click “Confirm & apply” to retry)").format(message=message),
                    retryable=True,
                ))
        for result in confirmed:
            rid = result.recording_id
            if self._auto_confirm_tokens.get(rid) != task_id:
                continue  # a re-run or manual confirmation superseded it
            self._auto_confirm_tokens.pop(rid, None)
            self._confirmed_alignments[rid] = result
            if rid == self._active_recording_id:
                self._current_alignment = result
            self.alignment_confirmation_finished.emit(result)

    def _restore_saved_alignments(
        self, project_id: str, choices, active_recording_id: Optional[str]
    ) -> None:
        """Load saved alignments for the other recordings of the project.

        Only the active recording's artifacts are loaded with the player, so
        after a restart every other recording looked un-aligned and stayed
        locked in the mapping selector.
        """
        getter = getattr(self._port, "get_alignment", None)
        if not callable(getter) or not project_id:
            return
        rids = tuple(
            str(choice.recording_id)
            for choice in choices
            if str(getattr(choice, "recording_id", "") or "").strip()
            and bool(getattr(choice, "has_external_video", True))
        )
        key = (project_id, rids, id(self._port))
        if not rids or key == self._alignment_restore_key:
            return
        self._alignment_restore_key = key
        task_id = f"sync_alignment_restore_{uuid4().hex[:12]}"
        self._alignment_restore_token = task_id
        port = self._port

        def work():
            found: list[AlignmentResultView] = []
            for rid in rids:
                try:
                    alignment = getter(project_id, rid)
                except Exception as error:
                    log_event(
                        "sync_preview.saved_alignment_restore_failed",
                        "Saved alignment could not be restored",
                        level="WARNING",
                        exc=error,
                        project_id=project_id,
                        recording_id=rid,
                    )
                    continue
                if isinstance(alignment, AlignmentResultView):
                    found.append(alignment)
            return (project_id, port, tuple(found))

        self._run_background(work, task_id, self._alignment_restore_done_requested)

    def _on_alignment_restore_done(self, task_id: str, payload: object) -> None:
        if task_id != self._alignment_restore_token:
            return
        self._alignment_restore_token = None
        project_id, port, found = payload
        if project_id != self._active_project_id or port is not self._port:
            return
        to_confirm: list[AlignmentResultView] = []
        for alignment in found:
            rid = alignment.recording_id
            # The active recording is restored by the player load path.
            if rid == self._active_recording_id or rid in self._confirmed_alignments:
                continue
            if self._alignment_task_id is not None or rid in self._auto_confirm_tokens:
                continue
            if self._alignment_is_accepted(alignment):
                self._confirmed_alignments[rid] = alignment
                self.alignment_confirmation_finished.emit(alignment)
            else:
                to_confirm.append(alignment)
        self._auto_confirm_alignments(to_confirm)

    def _resolve_alignment_for_recording(
        self, recording_id: str
    ) -> AlignmentResultView | None:
        rid = str(recording_id or "").strip()
        if not rid:
            return None
        confirmed = self._confirmed_alignments.get(rid)
        if confirmed is not None:
            return confirmed
        if (
            self._current_alignment is not None
            and self._current_alignment.recording_id == rid
            and str(getattr(self._current_alignment, "status", "")).strip().casefold()
            in {"ok", "accepted", "completed"}
        ):
            return self._current_alignment
        return None

    def _resolve_event_source_for_recording(
        self, recording_id: str
    ) -> tuple[EventSourceOptionView | None, bool]:
        rid = str(recording_id or "").strip()
        if not rid or rid == self._active_recording_id:
            return self._selected_event_source(), self._event_sources_known
        if not self._active_project_id:
            return None, False

        settings = self._current_settings
        getter_settings = getattr(self._port, "get_settings", None)
        if callable(getter_settings):
            try:
                loaded_settings = getter_settings(self._active_project_id, rid)
                if loaded_settings is not None:
                    settings = loaded_settings
            except Exception as error:
                log_event(
                    "sync_preview.settings_load_failed",
                    "Saved sync preview settings could not be loaded; defaults are used",
                    level="WARNING",
                    exc=error,
                    project_id=self._active_project_id,
                    recording_id=rid,
                )
                settings = self._default_settings()

        event_runs: tuple[EventRunDetailView, ...] = ()
        list_runs = getattr(self._port, "list_completed_event_runs", None)
        if callable(list_runs):
            try:
                event_runs = tuple(list_runs(self._active_project_id, rid))
            except Exception as error:
                log_event(
                    "sync_preview.event_runs_load_failed",
                    "Completed event runs could not be listed for sync preview",
                    level="WARNING",
                    exc=error,
                    project_id=self._active_project_id,
                    recording_id=rid,
                )
                event_runs = ()

        event_sources: tuple[EventSourceOptionView, ...] = ()
        sources_known = False
        list_sources = getattr(self._port, "list_event_sources", None)
        if callable(list_sources):
            try:
                event_sources = tuple(list_sources(self._active_project_id, rid))
                sources_known = True
            except Exception as error:
                log_event(
                    "sync_preview.event_sources_load_failed",
                    "Event sources could not be listed for sync preview",
                    level="WARNING",
                    exc=error,
                    project_id=self._active_project_id,
                    recording_id=rid,
                )
                event_sources = ()
        if not event_sources and event_runs:
            event_sources = tuple(
                EventSourceOptionView(
                    source_id=str(run.event_run_id),
                    source_kind="event_run",
                    display_label=self.tr("Event Run ({value})").format(value=str(run.event_run_id)[:8]),
                    event_run_id=str(run.event_run_id),
                    total_events=int(getattr(run, "total_events", 0) or 0),
                    algorithm_id=str(getattr(run, "algorithm_id", "") or ""),
                )
                for run in event_runs
                if str(getattr(run, "event_run_id", "") or "").strip()
            )
            sources_known = True

        return (
            self._normalise_event_source(settings, event_sources, event_runs),
            sources_known,
        )

    def _build_gaze_transfer_request(
        self,
        alignment: AlignmentResultView,
        selected_source: EventSourceOptionView | None,
    ) -> GazeTransferRequestView:
        output_dir = self._gaze_transfer_output_dir(alignment)
        settings = self._current_settings
        output_profile = settings.mapping_output_profile
        return GazeTransferRequestView(
            project_id=alignment.project_id,
            recording_id=alignment.recording_id,
            alignment=alignment,
            output_dir=output_dir,
            # The P0/P2 choice is retired from the app; Core keeps it for old runs.
            mapping_phase="p0",
            mapping_mode=settings.mapping_mode,
            mapping_output_profile=output_profile,
            enable_cotracker=(
                settings.mapping_mode
                in {"visual_control_cotracker", "legacy_anchor_tracking"}
            ),
            render_videos=output_profile == "standard",
            save_debug_frames=output_profile in {"standard", "results_only"},
            local_homography_ransac_threshold_norm=(
                settings.local_homography_ransac_threshold_norm
            ),
            mast3r_input_size=int(settings.mast3r_input_size),
            mast3r_precision=str(settings.mast3r_precision),
            event_run_id=selected_source.event_run_id if selected_source else None,
            event_source_kind=selected_source.source_kind if selected_source else None,
            event_source_id=selected_source.source_id if selected_source else None,
        )

    def run_gaze_transfer(
        self,
        request: GazeTransferRequestView | None = None,
        recording_ids: Sequence[str] | None = None,
    ) -> None:
        """Run spatial transfer only from a completed temporal alignment."""
        if self._gaze_transfer_handle is not None:
            self.gaze_transfer_error.emit(UserError(
                code="GAZE_TRANSFER_ACTIVE",
                title=self.tr("A gaze transfer task is running"),
                message=self.tr("Wait for the current gaze transfer task to finish."),
                retryable=False,
            ))
            return

        requests_to_run: list[GazeTransferRequestView] = []
        if request is not None:
            alignment = request.alignment
            confirmed = self._resolve_alignment_for_recording(request.recording_id)
            if alignment is None or confirmed is None or alignment != confirmed:
                self.gaze_transfer_error.emit(UserError(
                    code="GAZE_TRANSFER_ALIGNMENT_REQUIRED",
                    title=self.tr("Time alignment required first"),
                    message=self.tr("Showing external gaze requires a confirmed time map whose video metadata still matches."),
                    retryable=False,
                ))
                return
            selected_source = self._selected_event_source()
            if self._event_sources_known and selected_source is None and not request.event_source_kind:
                self.gaze_transfer_error.emit(UserError(
                    code="GAZE_TRANSFER_EVENT_SOURCE_REQUIRED",
                    title=self.tr("Select an event source"),
                    message=self.tr("The current recording has no vendor events or finished event run, so mapping cannot run."),
                    retryable=False,
                ))
                return
            if selected_source and not request.event_source_kind:
                request = replace(
                    request,
                    event_run_id=selected_source.event_run_id,
                    event_source_kind=selected_source.source_kind,
                    event_source_id=selected_source.source_id,
                )
            requests_to_run.append(request)
        else:
            raw_ids = recording_ids or (
                (self._active_recording_id,)
                if self._active_recording_id
                else (
                    (self._current_alignment.recording_id,)
                    if self._current_alignment is not None
                    else ()
                )
            )
            ids = tuple(
                dict.fromkeys(
                    str(rid).strip() for rid in raw_ids if str(rid).strip()
                )
            )
            if not ids:
                self.gaze_transfer_error.emit(UserError(
                    code="GAZE_TRANSFER_ALIGNMENT_REQUIRED",
                    title=self.tr("Time alignment required first"),
                    message=self.tr("Showing external gaze requires a confirmed time map whose video metadata still matches."),
                    retryable=False,
                ))
                return

            for rid in ids:
                alignment = self._resolve_alignment_for_recording(rid)
                if alignment is None:
                    self.gaze_transfer_error.emit(UserError(
                        code="GAZE_TRANSFER_ALIGNMENT_REQUIRED",
                        title=self.tr("Time alignment required first"),
                        message=self.tr("Showing external gaze requires a confirmed time map whose video metadata still matches."),
                        retryable=False,
                    ))
                    return
                selected_source, sources_known = self._resolve_event_source_for_recording(rid)
                if sources_known and selected_source is None:
                    self.gaze_transfer_error.emit(UserError(
                        code="GAZE_TRANSFER_EVENT_SOURCE_REQUIRED",
                        title=self.tr("Select an event source"),
                        message=self.tr("The current recording has no vendor events or finished event run, so mapping cannot run."),
                        retryable=False,
                    ))
                    return
                requests_to_run.append(
                    self._build_gaze_transfer_request(alignment, selected_source)
                )

        if self._is_playing:
            self.pause()
        if self._external_is_playing:
            self.pause_external()

        task_id = f"sync_gaze_transfer_{uuid4().hex[:12]}"
        self._gaze_transfer_task_id = task_id
        self._gaze_transfer_cancel = self._cancellation_factory() if self._cancellation_factory else None
        self.gaze_transfer_started.emit(task_id)

        def work():
            if len(requests_to_run) == 1:
                return self._port.run_gaze_transfer(
                    requests_to_run[0],
                    self._gaze_transfer_progress_sink(task_id),
                    self._gaze_transfer_cancel,
                )

            results: dict[str, GazeTransferResultView] = {}
            total_items = len(requests_to_run)
            base_sink = self._gaze_transfer_progress_sink(task_id)
            for idx, item_req in enumerate(requests_to_run):
                if (
                    self._gaze_transfer_cancel is not None
                    and self._gaze_transfer_cancel.is_cancelled()
                ):
                    break
                rid = item_req.recording_id

                def item_sink(
                    view: ProgressView, _idx: int = idx, _rid: str = rid
                ) -> None:
                    overall_pct = ((_idx * 100.0) + float(view.percent)) / float(total_items)
                    base_sink(
                        ProgressView(
                            task_id=task_id,
                            stage=view.stage,
                            completed=_idx + (1 if view.percent >= 100.0 else 0),
                            total=total_items,
                            percent=overall_pct,
                            message=f"[{_idx + 1}/{total_items} {_rid}] {view.message}",
                        )
                    )

                results[rid] = self._port.run_gaze_transfer(
                    item_req,
                    item_sink,
                    self._gaze_transfer_cancel,
                )

            if not results:
                raise RuntimeError(self.tr("Gaze transfer cancelled before any recording completed."))
            if self._active_recording_id and self._active_recording_id in results:
                return results[self._active_recording_id]
            return next(reversed(results.values()))

        if self._task_runner is None:
            def fallback() -> None:
                try:
                    result = work()
                except Exception as exc:
                    if self._gaze_transfer_task_id == task_id:
                        self._gaze_transfer_error_requested.emit(task_id, exc)
                else:
                    if self._gaze_transfer_task_id == task_id:
                        self._gaze_transfer_finished_requested.emit(task_id, result)
            threading.Thread(target=fallback, daemon=True).start()
            return

        self._gaze_transfer_handle = self._task_runner.submit(
            work,
            task_id=task_id,
            cancellation=self._gaze_transfer_cancel,
            on_succeeded=self._on_gaze_transfer_succeeded,
            on_failed=self._on_gaze_transfer_failed,
            on_cancelled=self._on_gaze_transfer_cancelled,
        )

    @staticmethod
    def _gaze_transfer_output_dir(alignment: AlignmentResultView) -> str:
        """Resolve gaze-transfer output under the project's canonical package.

        The canonical layout is ``<project>/derived_runs/<recording_id>/sync/...``
        and the project directory may carry any name (e.g. ``My_Project``), so
        project discovery must not depend on the project id or an outer
        ``recordings`` folder. Older alignment artifacts may point at a
        recording-local derived directory or either historical workspace-level
        ``derived_runs`` tree; their transfer output is redirected to the
        project-local recording artifact tree.
        """
        if not alignment.output_dir:
            return ""
        candidate = Path(alignment.output_dir).expanduser().resolve()
        method = Path(alignment.method).name or "motion_dtw"

        # 1) Canonical derived-runs layout: the recording directory sits
        #    directly under an ancestor named ``derived_runs``.
        for rec_dir in (candidate, *candidate.parents):
            if rec_dir.name != alignment.recording_id:
                continue
            derived_root = rec_dir.parent
            if derived_root.name == "derived_runs":
                return str(
                    derived_root
                    / alignment.recording_id
                    / "sync"
                    / method
                    / "gaze_transfer"
                )

        project_root: Path | None = None
        parents = (candidate, *candidate.parents)
        recording_dir = next(
            (parent for parent in parents if parent.name == alignment.recording_id),
            None,
        )
        if recording_dir is not None:
            recordings_dir = next(
                (parent for parent in (recording_dir, *recording_dir.parents)
                 if parent.name == "recordings"),
                None,
            )
            if recordings_dir is not None:
                project_root = recordings_dir.parent

        if project_root is None:
            for parent in parents:
                if parent.name != alignment.project_id:
                    continue
                if parent.parent.name == "projects":
                    project_root = parent
                    break
                if parent.parent.name == "derived_runs":
                    legacy_parent = parent.parent.parent
                    workspace_root = (
                        legacy_parent.parent
                        if legacy_parent.name == "projects"
                        else legacy_parent
                    )
                    project_root = workspace_root / "projects" / alignment.project_id
                    break

        if project_root is None:
            # Retain support for injected adapters that provide a standalone
            # alignment directory rather than a workspace-owned path.
            return str(candidate / "gaze_transfer")
        return str(
            project_root
            / "derived_runs"
            / alignment.recording_id
            / "sync"
            / method
            / "gaze_transfer"
        )

    def _gaze_transfer_progress_sink(self, task_id: str):
        def sink(view: ProgressView) -> None:
            if task_id != self._gaze_transfer_task_id:
                return
            normalized = ProgressView(
                task_id=task_id,
                stage=view.stage,
                completed=view.completed,
                total=view.total,
                percent=view.percent,
                message=view.message,
            )
            self.gaze_transfer_progress.emit(normalized)
            self.progress_changed.emit(normalized)
        return sink

    def _on_gaze_transfer_succeeded(self, task_id: str, result: GazeTransferResultView) -> None:
        if task_id != self._gaze_transfer_task_id:
            return
        self._gaze_transfer_handle = None
        self._gaze_transfer_cancel = None
        self._gaze_transfer_task_id = None
        is_active = (
            not self._active_recording_id
            or result.recording_id == self._active_recording_id
        )
        if is_active:
            self._current_gaze_transfer = result
            self._pin_event_run_from_transfer(result)
        self.gaze_transfer_finished.emit(result)
        self.gaze_transfer_state_changed.emit(result)
        if is_active and result.external_gaze_available and result.result_csv and result.output_dir:
            self._fetch_external_gaze_window(0, 500, result.output_dir)

    def _on_gaze_transfer_failed(self, task_id: str, error: object) -> None:
        if task_id != self._gaze_transfer_task_id:
            return
        self._gaze_transfer_handle = None
        self._gaze_transfer_cancel = None
        self._gaze_transfer_task_id = None
        mapped = error if isinstance(error, UserError) else UserError(
            code="GAZE_TRANSFER_FAILED",
            title=self.tr("Gaze transfer failed"),
            message=str(getattr(error, "message", error)),
            retryable=True,
        )
        self.gaze_transfer_error.emit(mapped)

    def _on_gaze_transfer_cancelled(self, task_id: str) -> None:
        if task_id != self._gaze_transfer_task_id:
            return
        self._gaze_transfer_handle = None
        self._gaze_transfer_cancel = None
        self._gaze_transfer_task_id = None
        self.gaze_transfer_cancelled.emit(task_id)

    def cancel_gaze_transfer(self) -> None:
        if self._gaze_transfer_handle is not None:
            self._gaze_transfer_handle.cancel()
        elif self._gaze_transfer_cancel is not None:
            self._gaze_transfer_cancel.request_cancel()

    def save_materialized_action_dataset(self, operator: str = "user") -> None:
        """Publish one complete immutable external analysis source.

        The old method name is retained as a UI compatibility seam, but Save
        no longer calls the legacy fixed ``views/action_external`` materializer.
        Every input below is pinned from the currently displayed source,
        accepted alignment, completed transfer and the selected event source
        recorded by that transfer.  The selected source may be a local Event
        Run or the recording's vendor-native event projection; missing pins
        fail before a worker is started and the backend builder performs the
        final staging/READY gate.
        """
        project_id = self._active_project_id
        recording_id = self._active_recording_id
        if not project_id or not recording_id:
            self.action_dataset_save_error.emit(UserError(
                code="NO_ACTIVE_RECORDING",
                title=self.tr("No recording selected"),
                message=self.tr("Select and load a recording before saving the dataset."),
                retryable=False,
            ))
            return

        source = self._current_source
        action = self._current_action
        alignment = self._current_alignment or self._confirmed_alignments.get(recording_id)
        if alignment is None:
            getter_align = getattr(self._port, "get_alignment", None)
            if callable(getter_align):
                try:
                    alignment = getter_align(project_id, recording_id)
                    if alignment is not None:
                        self._current_alignment = alignment
                except Exception:
                    alignment = None
        transfer = self._current_gaze_transfer
        if transfer is None:
            getter_gaze = getattr(self._port, "get_gaze_transfer", None)
            if callable(getter_gaze):
                try:
                    transfer = getter_gaze(project_id, recording_id)
                    if transfer is not None:
                        self._current_gaze_transfer = transfer
                        self._pin_event_run_from_transfer(transfer)
                except Exception:
                    transfer = None
        event_source_kind, event_source_id, event_run_id, transfer_manifest = (
            self._resolve_event_source_for_save(transfer)
        )
        missing: list[str] = []
        if source is None:
            missing.append(self.tr("parent scene source"))
        elif getattr(source, "analysis_source_id", "original_scene") != "original_scene":
            missing.append("parent_source_id=original_scene")
        if action is None or not action.local_video_path:
            missing.append(self.tr("action video"))
        alignment_ready = (
            alignment is not None
            and str(alignment.status).casefold() in {"ok", "accepted", "completed"}
        )
        if not alignment_ready and not self._transfer_alignment_is_accepted(
            transfer,
            transfer_manifest,
        ):
            missing.append(self.tr("accepted alignment"))
        if transfer is None or str(transfer.status).casefold() != "completed":
            missing.append(self.tr("completed gaze transfer"))
        elif not transfer.output_dir or not transfer.transfer_run_id:
            missing.append(self.tr("pinned transfer run"))
        if not event_source_kind:
            missing.append(self.tr("event source selection"))
        elif event_source_kind not in {"event_run", "vendor_native_fallback"}:
            missing.append(self.tr("supported event source"))
        elif event_source_kind == "event_run" and not event_run_id:
            missing.append(self.tr("selected Event Run"))
        elif event_source_kind == "event_run" and self._current_event_runs and not any(
            run.event_run_id == event_run_id for run in self._current_event_runs
        ):
            missing.append(self.tr("selected Event Run is not in the loaded run list"))
        elif event_source_kind == "vendor_native_fallback" and event_run_id:
            missing.append(self.tr("vendor-native source must not carry event_run_id"))
        action_sha256 = str(getattr(action, "video_sha256", "") or "").strip() if action else ""
        if not action_sha256:
            manifest_video = (
                transfer_manifest.get("video")
                if isinstance(transfer_manifest.get("video"), dict)
                else {}
            )
            action_sha256 = str(
                manifest_video.get("sha256")
                or transfer_manifest.get("action_video_sha256")
                or ""
            ).strip()
        if not action_sha256:
            missing.append(self.tr("action video fingerprint"))

        if missing:
            self.action_dataset_save_error.emit(UserError(
                code="EXTERNAL_SOURCE_DESCRIPTOR_INCOMPLETE",
                title=self.tr("Cannot create the full external analysis source"),
                message=self.tr("Fixed inputs required for saving are incomplete:") + "、".join(missing),
                retryable=False,
            ))
            return

        assert source is not None
        assert action is not None
        assert transfer is not None
        alignment_id = self._alignment_id_from_transfer(transfer, transfer_manifest)
        if not alignment_id:
            self.action_dataset_save_error.emit(UserError(
                code="EXTERNAL_SOURCE_ALIGNMENT_PIN_MISSING",
                title=self.tr("Cannot pin the time alignment"),
                message=self.tr("The current transfer has no alignment_id of an accepted alignment snapshot."),
                retryable=False,
            ))
            return

        descriptor = ExternalAnalysisSourceDescriptorView(
            project_id=project_id,
            recording_id=recording_id,
            parent_source_id=getattr(source, "analysis_source_id", "original_scene"),
            alignment_id=alignment_id,
            transfer_run_id=str(transfer.transfer_run_id),
            action_video_path=action.local_video_path,
            event_run_id=str(event_run_id) if event_run_id else None,
            event_source_kind=event_source_kind,
            event_source_id=event_source_id,
            action_video_sha256=action_sha256,
            transfer_output_dir=str(transfer.output_dir),
            alignment_snapshot_path=str(
                Path(transfer.output_dir) / "temporal_alignment_snapshot.json"
            ),
            action_pts_frame_map_path=str(
                Path(transfer.output_dir) / "action_pts_frame_map.csv"
            )
            if (Path(transfer.output_dir) / "action_pts_frame_map.csv").is_file()
            else "",
            action_width_px=int(action.width_px or 0),
            action_height_px=int(action.height_px or 0),
            action_fps=float(action.fps or 0.0),
            action_frame_index_base=int(action.frame_index_base or 0),
        )

        task_id = f"build-source-{project_id}-{recording_id}"
        initial_progress = ProgressView(
            task_id=task_id,
            stage=self.tr("Build analysis source"),
            completed=0,
            total=100,
            percent=0.0,
            message=self.tr("Preparing to build the full external analysis source…"),
        )
        self._dataset_saving = True
        self.action_dataset_save_progress.emit(initial_progress)
        self.progress_changed.emit(initial_progress)

        def worker() -> None:
            try:
                builder = getattr(self._port, "build_external_analysis_source", None)
                if not callable(builder):
                    raise RuntimeError(self.tr("Sync port does not expose immutable external-source publishing"))

                def progress_sink(pv: ProgressView) -> None:
                    self._dataset_materialize_progress_requested.emit(pv)

                res = builder(descriptor, operator=operator, progress=progress_sink)
                if not isinstance(res, dict) or res.get("status") != "success":
                    reason = (
                        res.get("reason") if isinstance(res, dict) else None
                    ) or self.tr("The full external analysis source failed the publishing check.")
                    self._dataset_materialize_error_requested.emit(
                        UserError(
                            code="EXTERNAL_SOURCE_BLOCKED",
                            title=self.tr("Full external analysis source not published"),
                            message=str(reason),
                            retryable=False,
                        )
                    )
                    return
                self._dataset_materialize_finished_requested.emit(res)
            except Exception as exc:
                self._dataset_materialize_error_requested.emit(exc)

        threading.Thread(target=worker, daemon=True).start()

    def _on_dataset_materialize_progress(self, progress: ProgressView) -> None:
        self.action_dataset_save_progress.emit(progress)
        self.progress_changed.emit(progress)

    def _on_dataset_materialize_finished(self, result: object) -> None:
        self._dataset_saving = False
        task_id = f"build-source-{self._active_project_id}-{self._active_recording_id}"
        done_progress = ProgressView(
            task_id=task_id,
            stage=self.tr("Ready"),
            completed=100,
            total=100,
            percent=100.0,
            message=self.tr("Full external analysis source ready"),
        )
        self.action_dataset_save_progress.emit(done_progress)
        self.progress_changed.emit(done_progress)
        self.action_dataset_saved.emit(result)

    def _on_dataset_materialize_error(self, exc: object) -> None:
        self._dataset_saving = False
        task_id = f"build-source-{self._active_project_id}-{self._active_recording_id}"
        err_msg = str(getattr(exc, "message", exc))
        err_progress = ProgressView(
            task_id=task_id,
            stage=self.tr("Failed"),
            completed=0,
            total=100,
            percent=0.0,
            message=self.tr("Build failed: {err_msg}").format(err_msg=err_msg),
        )
        self.action_dataset_save_progress.emit(err_progress)
        self.progress_changed.emit(err_progress)
        self.action_dataset_save_error.emit(UserError(
            code="DATASET_MATERIALIZATION_FAILED",
            title=self.tr("Saving the external-view dataset failed"),
            message=err_msg,
            retryable=True,
        ))


    def _on_alignment_failed(self, task_id: str, error: object) -> None:
        if task_id != self._alignment_task_id:
            return
        context = self._alignment_context
        snapshot = self._alignment_batch_snapshot
        batch_size = self._alignment_batch_size
        self._clear_alignment_task()
        if not self._alignment_context_is_current(context):
            return
        if isinstance(error, UserError):
            mapped = error
        else:
            mapped = UserError(
                code=str(getattr(error, "code", "SYNC_ALIGNMENT_FAILED")),
                title=self.tr("Video sync failed"),
                message=str(getattr(error, "message", error)),
                retryable=bool(getattr(error, "recoverable", True)),
                suggested_action=getattr(error, "suggested_action", None),
            )
        self.alignment_error.emit(mapped)
        if snapshot is not None and batch_size > 1:
            self.alignment_batch_finished.emit(snapshot(False))

    def _on_alignment_cancelled(self, task_id: str) -> None:
        if task_id != self._alignment_task_id:
            return
        snapshot = self._alignment_batch_snapshot
        if snapshot is not None:
            result = snapshot(True)
            if result.cancelled_count == 0 and result.not_run_count == 0:
                # TaskWorker can observe cancellation after work has already
                # completed. Its return payload is then discarded, but all
                # terminal receipts still represent completed work.
                self._finish_alignment_batch(task_id, result)
                return
            self._finish_alignment_batch(task_id, result)
            return
        if task_id != self._alignment_task_id:
            return
        context = self._alignment_context
        self._clear_alignment_task()
        if self._alignment_context_is_current(context):
            self.alignment_cancelled.emit(task_id)

    def cancel_alignment(self) -> None:
        if self._alignment_handle is not None:
            self._alignment_handle.cancel()
        elif self._alignment_cancel is not None:
            self._alignment_cancel.request_cancel()

    @Slot(object, int)
    def _on_settings_loaded(
        self, settings: SyncPreviewSettingsView, generation: int
    ) -> None:
        if generation != self._generation:
            return
        self._current_settings = settings
        self.settings_loaded.emit(settings)

    @Slot(object, int)
    def _on_event_runs_loaded(
        self, event_runs: tuple[EventRunDetailView, ...], generation: int
    ) -> None:
        if generation != self._generation:
            return
        self._current_event_runs = tuple(event_runs)
        self.event_runs_loaded.emit(self._current_event_runs)

    @Slot(str, object, int)
    def _on_event_sources_loaded(
        self,
        recording_id: str,
        event_sources: tuple[EventSourceOptionView, ...],
        generation: int,
    ) -> None:
        if (
            generation != self._generation
            or recording_id != self._active_recording_id
        ):
            return
        self._current_event_sources = tuple(event_sources)
        self._event_sources_known = True
        self.event_sources_loaded.emit(recording_id, self._current_event_sources)

    @Slot(object, int)
    def _on_overlay_window(
        self, window: FrameOverlayWindowView, generation: int
    ) -> None:
        if generation != self._generation:
            return
        self._handle_overlay_window(window)

    @Slot(int)
    def _on_overlay_fetch_finished(self, generation: int) -> None:
        if generation == self._generation:
            self._overlay_fetching = False

    @Slot(object)
    def _on_frame_decoded(self, frame: DecodedVideoFrame) -> None:
        if frame.generation == self._generation:
            self._accept_decoded_frame(frame)

    @Slot(object)
    def _on_external_frame_decoded(self, frame: DecodedVideoFrame) -> None:
        if frame.generation == self._generation:
            self._accept_external_decoded_frame(frame)

    @Slot(object, int)
    def _on_state_requested(self, state: PlaybackState, generation: int) -> None:
        if generation == self._generation:
            self._set_playback_state(state)

    @Slot(object, int)
    def _on_error_requested(self, error: UserError, generation: int) -> None:
        if generation == self._generation:
            self.error_occurred.emit(error)

    @Slot(object, int)
    def _on_external_error_requested(
        self, error: UserError, generation: int
    ) -> None:
        if generation == self._generation:
            self.external_error.emit(error)

    @Slot(int)
    def _resume_playback(self, generation: int) -> None:
        if generation == self._generation:
            self.play()

    @Slot(int)
    def _resume_external_playback(self, generation: int) -> None:
        if generation == self._generation:
            self.play_external()

    def _handle_overlay_window(self, window: FrameOverlayWindowView) -> None:
        self._overlay_window_start = window.start_frame_index
        self._overlay_window_end = window.end_frame_index
        self._frame_time_by_index.update(
            {entry.frame_index: entry.frame_time_us for entry in window.timeline}
        )
        for f in range(window.start_frame_index, window.end_frame_index):
            self._overlay_cache.pop(f, None)
        for s in window.samples:
            self._overlay_cache.setdefault(s.frame_index, []).append(s)
        self.overlay_window_loaded.emit(window)

    def _set_playback_state(self, state: PlaybackState) -> None:
        self._playback_state = state
        self.playback_state_changed.emit(state)

    def _set_external_playback_state(self, state: PlaybackState) -> None:
        self._external_playback_state = state
        self.external_playback_state_changed.emit(state)

    def play(self) -> None:
        if not self._current_source or self._playback_state in {PlaybackState.PLAYING, PlaybackState.LOADING, PlaybackState.ERROR}:
            return
        self._is_playing = True
        self._playback_frame_credit = 0.0
        self._playback_anchor_wall_at = monotonic()
        self._playback_anchor_time_us = self._frame_time_us(self._current_frame_index, self._current_source.fps)
        self._playback_last_tick_at = self._playback_anchor_wall_at
        self._playback_pending_frame = None
        self._set_playback_state(PlaybackState.PLAYING)
        self._new_decode_intent("scene")

        # Start stream worker thread
        self._start_stream_worker(self._current_frame_index)
        self._timer.start(self._playback_interval_ms())

    def pause(self) -> None:
        self._is_playing = False
        self._playback_last_tick_at = None
        self._playback_anchor_wall_at = None
        self._playback_frame_credit = 0.0
        self._playback_pending_frame = None
        self._timer.stop()
        self._stop_stream_worker()
        if self._playback_state == PlaybackState.PLAYING:
            self._set_playback_state(PlaybackState.PAUSED)

    def play_external(self) -> None:
        """Start the external/action stream without changing scene playback."""
        source = self._current_action
        if source is None or self._external_playback_state in {
            PlaybackState.PLAYING,
            PlaybackState.LOADING,
            PlaybackState.ERROR,
        }:
            return
        self._external_is_playing = True
        self._external_playback_anchor_wall_at = monotonic()
        self._external_playback_anchor_time_us = self._external_frame_time_us(
            self._external_current_frame_index,
            source.fps,
        )
        self._external_playback_pending_frame = None
        self._set_external_playback_state(PlaybackState.PLAYING)
        self._new_decode_intent("external")
        self._start_external_stream_worker(self._external_current_frame_index)
        self._external_timer.start(self._external_playback_interval_ms())

    def pause_external(self) -> None:
        self._external_is_playing = False
        self._external_playback_anchor_wall_at = None
        self._external_playback_pending_frame = None
        self._external_timer.stop()
        self._stop_external_stream_worker()
        if self._external_playback_state == PlaybackState.PLAYING:
            self._set_external_playback_state(PlaybackState.PAUSED)

    def _stop_playback(self) -> None:
        self._is_playing = False
        self._playback_last_tick_at = None
        self._playback_frame_credit = 0.0
        self._timer.stop()
        self._stop_stream_worker()

    def _stop_external_playback(self) -> None:
        self._external_is_playing = False
        self._external_playback_anchor_wall_at = None
        self._external_playback_pending_frame = None
        self._external_timer.stop()
        self._stop_external_stream_worker()

    def _decode_scene_stream(
        self,
        source: SceneVideoDescriptorView,
        start_frame: int,
        start_time_us: int,
        generation: int,
    ):
        """Prefer the bounded preview stream for the scene pane as well.

        The external/action stream already uses ``decode_stream_preview`` so a
        4K camera does not saturate the GUI.  The scene pane kept the full
        raster; route it through the same bounded preview when the decoder
        supports it.  The protocol's ``decode_stream`` contract remains the
        fallback for lightweight/fake decoders, and decoded frames retain
        ``source_width_px``/``source_height_px`` so the page keeps normalizing
        gaze overlays against the source size.
        """
        preview_method = getattr(type(self._decoder), "decode_stream_preview", None)
        if preview_method is not None:
            return self._decoder.decode_stream_preview(
                source, start_frame, start_time_us, generation
            )
        return self._decoder.decode_stream(
            source, start_frame, start_time_us, generation
        )

    def _decode_scene_exact_frame(
        self,
        source: SceneVideoDescriptorView,
        frame_index: int,
        frame_time_us: int,
        generation: int,
    ) -> DecodedVideoFrame:
        """Decode one scene frame using the same bounded raster as playback."""
        preview_method = getattr(type(self._decoder), "decode_exact_frame_preview", None)
        if preview_method is not None:
            return self._decoder.decode_exact_frame_preview(
                source, frame_index, frame_time_us, generation
            )
        return self._decoder.decode_exact_frame(
            source, frame_index, frame_time_us, generation
        )

    def _start_stream_worker(self, start_frame: int) -> None:
        self._stop_stream_worker()
        cancel_event = threading.Event()
        self._stream_cancel_event = cancel_event
        
        source = self._current_source
        if not source:
            return
        gen = self._generation
        start_time_us = self._frame_time_us(start_frame, source.fps)

        def worker():
            try:
                for frame in self._decode_scene_stream(source, start_frame, start_time_us, gen):
                    if cancel_event.is_set():
                        break
                    try:
                        self._frame_queue.put(frame, timeout=0.1)
                    except queue.Full:
                        if cancel_event.is_set():
                            break
            except Exception as error:
                # A mid-stream decode failure leaves the last frame (or a black
                # frame) with no error dialog; the log is the only attribution.
                log_event(
                    "sync_preview.scene_stream_failed",
                    "Scene video stream decoding failed mid-stream",
                    level="WARNING",
                    exc=error,
                    video_file=str(getattr(source, "file_name", "") or ""),
                    start_frame=start_frame,
                    generation=gen,
                )

        self._worker_thread = threading.Thread(target=worker, daemon=True)
        self._worker_thread.start()

    def _stop_stream_worker(self) -> None:
        cancel_event = self._stream_cancel_event
        if cancel_event is not None:
            cancel_event.set()
        self._stream_cancel_event = None
        self._decoder.cancel()
        self._worker_thread = None
        while not self._frame_queue.empty():
            try:
                self._frame_queue.get_nowait()
            except Exception:
                break

    def _on_play_tick(self) -> None:
        if not self._is_playing or not self._current_source:
            return
        now = monotonic()
        if self._playback_anchor_wall_at is None:
            self._playback_anchor_wall_at = now
            self._playback_anchor_time_us = self._frame_time_us(
                self._current_frame_index, self._current_source.fps
            )
        target_time_us = self._playback_anchor_time_us + round(
            max(0.0, now - self._playback_anchor_wall_at)
            * max(0.25, float(self._speed))
            * 1_000_000
        )
        timeline = self._scene_timeline()
        latest: Optional[DecodedVideoFrame] = None
        consumed = 0
        while True:
            candidate = self._playback_pending_frame
            if candidate is None:
                try:
                    candidate = self._frame_queue.get_nowait()
                except queue.Empty:
                    break
            self._playback_pending_frame = None
            if candidate.generation != self._generation or candidate.frame_index <= self._current_frame_index:
                continue
            candidate_time = self._decoded_time(candidate, timeline, self._current_source.fps)
            if candidate_time > target_time_us:
                self._playback_pending_frame = candidate
                break
            latest = candidate
            consumed += 1
        if consumed > 1:
            self._playback_dropped_frames += consumed - 1
        if latest is not None:
            self._accept_decoded_frame(latest)
        if (
            self._current_frame_index >= self._current_source.total_frames - 1
            and target_time_us >= timeline.duration_us
        ):
            self.pause()
            self._set_playback_state(PlaybackState.ENDED)

    def _decode_external_stream(
        self,
        source: SceneVideoDescriptorView,
        start_frame: int,
        start_time_us: int,
        generation: int,
    ):
        """Prefer the bounded preview stream when the decoder supports it.

        The protocol's original ``decode_stream`` contract remains intact for
        lightweight/fake decoders.  Production FFmpeg decoding additionally
        exposes ``decode_stream_preview`` so a 4K action camera does not
        saturate the GUI with full-resolution BGRA frames.
        """
        preview_method = getattr(type(self._external_decoder), "decode_stream_preview", None)
        if preview_method is not None:
            return self._external_decoder.decode_stream_preview(
                source, start_frame, start_time_us, generation
            )
        return self._external_decoder.decode_stream(
            source, start_frame, start_time_us, generation
        )

    def _decode_external_exact_frame(
        self,
        source: SceneVideoDescriptorView,
        frame_index: int,
        frame_time_us: int,
        generation: int,
    ) -> DecodedVideoFrame:
        """Decode external preview frames without changing source metadata."""
        preview_method = getattr(type(self._external_decoder), "decode_exact_frame_preview", None)
        if preview_method is not None:
            return self._external_decoder.decode_exact_frame_preview(
                source, frame_index, frame_time_us, generation
            )
        return self._external_decoder.decode_exact_frame(
            source, frame_index, frame_time_us, generation
        )

    def _start_external_stream_worker(self, start_frame: int) -> None:
        self._stop_external_stream_worker()
        cancel_event = threading.Event()
        self._external_stream_cancel_event = cancel_event
        source = self._current_action
        if source is None:
            return
        gen = self._generation
        start_time_us = self._external_frame_time_us(start_frame, source.fps)

        def worker():
            try:
                for frame in self._decode_external_stream(
                    source, start_frame, start_time_us, gen
                ):
                    if cancel_event.is_set():
                        break
                    try:
                        self._external_frame_queue.put(frame, timeout=0.1)
                    except queue.Full:
                        if cancel_event.is_set():
                            break
            except Exception as error:
                # A stream failure is reported by the next scoped seek/load
                # operation; never turn it into a scene-player failure. The
                # log keeps the swallowed decoder error attributable.
                log_event(
                    "sync_preview.external_stream_failed",
                    "External/action video stream decoding failed mid-stream",
                    level="WARNING",
                    exc=error,
                    video_file=str(getattr(source, "file_name", "") or ""),
                    start_frame=start_frame,
                    generation=gen,
                )

        self._external_worker_thread = threading.Thread(target=worker, daemon=True)
        self._external_worker_thread.start()

    def _stop_external_stream_worker(self) -> None:
        cancel_event = self._external_stream_cancel_event
        if cancel_event is not None:
            cancel_event.set()
        self._external_stream_cancel_event = None
        if self._external_decoder is not self._decoder:
            self._external_decoder.cancel()
        self._external_worker_thread = None
        while not self._external_frame_queue.empty():
            try:
                self._external_frame_queue.get_nowait()
            except Exception:
                break

    def _expected_aligned_external_frame(self, scene_frame: int) -> int | None:
        alignment = self._current_alignment
        if alignment is None:
            return None
        status = str(getattr(alignment, "status", "")).strip().casefold()
        if status in {"failed", "cancelled"}:
            return None
        map_declared = bool(getattr(alignment, "frame_sync_map_declared", False))
        scene_fps = self._finite(getattr(alignment, "scene_fps", None))
        action_fps = self._finite(getattr(alignment, "action_fps", None))
        scene_count = self._positive_int(getattr(alignment, "scene_frame_count", None))
        action_count = self._positive_int(getattr(alignment, "action_frame_count", None))
        current_scene = self._current_source
        current_action = self._current_action
        if (
            scene_count is None
            or action_count is None
            or current_scene is None
            or current_action is None
            or not self._alignment_video_metadata_matches(
                scene_fps,
                action_fps,
                scene_count,
                action_count,
                current_scene,
                current_action,
                compare_fps=not map_declared,
            )
        ):
            return None

        # 1. Exact 1-to-1 frame sync map lookup
        if map_declared:
            if getattr(alignment, "frame_sync_map_error", None):
                return None
            frame_map = getattr(alignment, "frame_sync_map", None)
            if frame_map is None:
                return None
            mapped = frame_map.get(int(scene_frame))
            if mapped is None:
                return None
            try:
                action_frame = int(getattr(mapped, "action_frame", mapped[0]))
            except (IndexError, TypeError, ValueError, OverflowError):
                return None
            if action_frame < 0 or action_frame >= current_action.total_frames:
                return None
            return action_frame

        frame_map = getattr(alignment, "frame_sync_map", None)
        if frame_map:
            mapped = frame_map.get(int(scene_frame))
            if mapped is not None:
                try:
                    action_frame = int(getattr(mapped, "action_frame", mapped[0]))
                    if 0 <= action_frame < current_action.total_frames:
                        return action_frame
                except (IndexError, TypeError, ValueError, OverflowError):
                    pass

        alpha = getattr(alignment, "action_time_per_scene_time", None)
        beta = getattr(alignment, "action_time_at_scene_zero_sec", None)
        if alpha is not None and beta is not None:
            try:
                alpha_value = float(alpha)
                beta_value = float(beta)
            except (TypeError, ValueError):
                return None
            if not math.isfinite(alpha_value) or alpha_value <= 0 or not math.isfinite(beta_value):
                return None
            scene_time = self._scene_timeline().time_for_frame(scene_frame)
            if scene_time is None:
                return None
            action_time_us = int(
                round((alpha_value * (scene_time / 1_000_000.0) + beta_value) * 1_000_000)
            )
            if action_time_us < 0:
                return None
            action_frame = self._external_timeline().frame_at_time(action_time_us)
            return action_frame if action_frame is not None else None
        shift = getattr(alignment, "action_frame_at_scene_zero", None)
        if shift is not None:
            try:
                shift_value = float(shift)
            except (TypeError, ValueError):
                return None
            if not math.isfinite(shift_value):
                return None
            scene_time = self._scene_timeline().time_for_frame(scene_frame)
            action_timeline = self._external_timeline()
            if scene_time is None or not action_timeline.frame_durations_us:
                return None
            # The stored intercept is expressed in old action-frame units.
            # Convert it with that source's own measured frame duration, then
            # map the scene PTS into the action timeline.
            action_period_us = int(round(sum(action_timeline.frame_durations_us) / len(action_timeline.frame_durations_us)))
            action_time_us = int(round(scene_time + shift_value * action_period_us))
            if action_time_us < 0:
                return None
            return action_timeline.frame_at_time(action_time_us)
        return None

    @staticmethod
    def _finite(value) -> float | None:
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None
        return number if math.isfinite(number) else None

    @staticmethod
    def _positive_int(value) -> int | None:
        try:
            number = int(value)
        except (TypeError, ValueError, OverflowError):
            return None
        return number if number > 0 else None

    @classmethod
    def _alignment_video_metadata_matches(
        cls,
        expected_scene_fps: float | None,
        expected_action_fps: float | None,
        expected_scene_count: int,
        expected_action_count: int,
        current_scene,
        current_action,
        *,
        compare_fps: bool = True,
    ) -> bool:
        current_scene_fps = cls._finite(getattr(current_scene, "fps", None))
        current_action_fps = cls._finite(getattr(current_action, "fps", None))
        try:
            current_scene_count = int(current_scene.total_frames)
            current_action_count = int(current_action.total_frames)
        except (TypeError, ValueError, OverflowError):
            return False
        if current_scene_count <= 0 or current_action_count <= 0:
            return False
        counts_match = (
            abs(expected_scene_count - current_scene_count) <= max(15, int(round((expected_scene_fps or current_scene_fps or 30.0) * 0.5)))
            and abs(expected_action_count - current_action_count) <= max(15, int(round((expected_action_fps or current_action_fps or 30.0) * 0.5)))
        )
        if not counts_match or not compare_fps:
            return counts_match
        return bool(
            expected_scene_fps is not None
            and expected_action_fps is not None
            and current_scene_fps is not None
            and current_action_fps is not None
            and current_scene_fps > 0
            and current_action_fps > 0
            and (math.isclose(expected_scene_fps, current_scene_fps, rel_tol=0.05, abs_tol=1.0)
                 or abs(expected_scene_fps - current_scene_fps) <= 1.0)
            and (math.isclose(expected_action_fps, current_action_fps, rel_tol=0.05, abs_tol=1.0)
                 or abs(expected_action_fps - current_action_fps) <= 1.0)
        )

    def _on_external_play_tick(self) -> None:
        if not self._external_is_playing or not self._current_action:
            return
        now = monotonic()
        if self._external_playback_anchor_wall_at is None:
            self._external_playback_anchor_wall_at = now
            self._external_playback_anchor_time_us = self._external_frame_time_us(
                self._external_current_frame_index, self._current_action.fps
            )
        target_time_us = self._external_playback_anchor_time_us + round(
            max(0.0, now - self._external_playback_anchor_wall_at)
            * max(0.25, float(self._speed))
            * 1_000_000
        )
        timeline = self._external_timeline()
        mapped_frame = (
            self._expected_aligned_external_frame(self._current_frame_index)
            if self._is_playing and self._current_alignment
            else None
        )
        latest: DecodedVideoFrame | None = None
        while True:
            frame = self._external_playback_pending_frame
            if frame is None:
                try:
                    frame = self._external_frame_queue.get_nowait()
                except queue.Empty:
                    break
            self._external_playback_pending_frame = None
            if frame.generation != self._generation or frame.frame_index <= self._external_current_frame_index:
                continue
            frame_time = self._decoded_time(frame, timeline, self._current_action.fps, external=True)
            if mapped_frame is None and frame_time > target_time_us:
                self._external_playback_pending_frame = frame
                break
            if mapped_frame is not None and frame.frame_index > mapped_frame:
                self._external_playback_pending_frame = frame
                break
            latest = frame
            # Alignment maps are frame-identity maps. Consume due frames only
            # through the mapped target when both players are running.
            if mapped_frame is not None and frame.frame_index >= mapped_frame:
                break
        if latest is not None:
            self._accept_external_decoded_frame(latest)
        if (
            self._external_current_frame_index >= self._current_action.total_frames - 1
            and target_time_us >= timeline.duration_us
        ):
            self.pause_external()
            self._set_external_playback_state(PlaybackState.ENDED)

    def seek_frame(self, frame_index: int) -> None:
        if not self._current_source:
            return
        total = self._current_source.total_frames
        target = max(0, min(frame_index, total - 1))

        was_playing = self._is_playing
        if was_playing:
            self.pause()

        self._set_playback_state(PlaybackState.SEEKING)
        gen = self._generation
        intent = self._new_decode_intent("scene")
        source = self._current_source
        # Check if prefetch needed
        if target < self._overlay_window_start or target > self._overlay_window_end - 60:
            self._fetch_overlay_window(target, 300, self._current_settings.selected_event_run_id)

        def worker():
            try:
                # Explicit frame navigation is index-based.  A timestamp seek
                # can miss the requested frame when reported FPS and actual
                # video duration disagree (especially on the final frame).
                # Presentation timing is still derived separately when the
                # decoded frame is accepted.
                frame = self._decode_unless_replaced(
                    "scene",
                    intent,
                    gen,
                    lambda: self._decode_scene_exact_frame(source, target, -1, gen),
                )
                if frame is not None and frame.generation == self._generation:
                    self._frame_decoded_requested.emit(frame)
                    if was_playing:
                        self._resume_requested.emit(gen)
                    else:
                        self._state_requested.emit(PlaybackState.PAUSED, gen)
            except UserError as err:
                if gen == self._generation:
                    self._state_requested.emit(PlaybackState.ERROR, gen)
                    self._error_requested.emit(err, gen)
            except Exception as ex:
                if gen == self._generation:
                    self._state_requested.emit(PlaybackState.ERROR, gen)
                    self._error_requested.emit(UserError(
                        code="SEEK_FAILED",
                        title=self.tr("Seek frame failed"),
                        message=str(ex),
                        retryable=True,
                    ), gen)

        threading.Thread(target=worker, daemon=True).start()

    def step_frames(self, delta: int) -> None:
        if self._is_playing:
            self.pause()
        self.seek_frame(self._current_frame_index + int(delta))

    def seek_external_frame(self, frame_index: int) -> None:
        """Seek only the external/action player."""
        source = self._current_action
        if source is None or not source.video_available:
            return
        total = source.total_frames
        target = max(0, min(int(frame_index), max(0, total - 1)))
        was_playing = self._external_is_playing
        if was_playing:
            self.pause_external()
        self._set_external_playback_state(PlaybackState.SEEKING)
        gen = self._generation
        intent = self._new_decode_intent("external")
        def worker():
            try:
                frame = self._decode_unless_replaced(
                    "external",
                    intent,
                    gen,
                    lambda: self._decode_external_exact_frame(source, target, -1, gen),
                )
                if frame is not None and frame.generation == self._generation:
                    self._external_frame_decoded_requested.emit(frame)
                    if was_playing:
                        self._resume_external_requested.emit(gen)
                    else:
                        self._external_state_requested.emit(PlaybackState.PAUSED, gen)
            except UserError as err:
                if gen == self._generation:
                    self._external_state_requested.emit(PlaybackState.ERROR, gen)
                    self._external_error_requested.emit(err, gen)
            except Exception as ex:
                if gen == self._generation:
                    self._external_state_requested.emit(PlaybackState.ERROR, gen)
                    self._external_error_requested.emit(UserError(
                        code="EXTERNAL_SEEK_FAILED",
                        title=self.tr("External video seek failed"),
                        message=str(ex),
                        retryable=True,
                    ), gen)

        threading.Thread(target=worker, daemon=True).start()

    def step_external_frames(self, delta: int) -> None:
        if self._external_is_playing:
            self.pause_external()
        self.seek_external_frame(self._external_current_frame_index + int(delta))

    def set_speed(self, speed: float) -> None:
        now = monotonic()
        if self._is_playing:
            self._playback_anchor_time_us = self._playback_clock_time_us(
                now,
                self._playback_anchor_wall_at,
                self._playback_anchor_time_us,
                self._speed,
            )
            self._playback_anchor_wall_at = now
        if self._external_is_playing:
            self._external_playback_anchor_time_us = self._playback_clock_time_us(
                now,
                self._external_playback_anchor_wall_at,
                self._external_playback_anchor_time_us,
                self._speed,
            )
            self._external_playback_anchor_wall_at = now
        self._speed = max(0.25, min(4.0, float(speed)))
        self._playback_frame_credit = 0.0
        if self._is_playing and self._current_source:
            self._timer.setInterval(self._playback_interval_ms())
        if self._external_is_playing and self._current_action:
            self._external_timer.setInterval(self._external_playback_interval_ms())

    def _accept_decoded_frame(self, frame: DecodedVideoFrame) -> None:
        if frame.generation != self._generation:
            return

        self._current_frame_index = frame.frame_index
        if (
            self._current_source is not None
            and self._overlay_window_end > 0
            and self._overlay_window_end < (self._current_source.total_frames or 0)
            and (
                (self._overlay_window_start >= 0 and frame.frame_index < self._overlay_window_start)
                or frame.frame_index >= self._overlay_window_end - 30
            )
        ):
            self._fetch_overlay_window(
                frame.frame_index,
                300,
                self._current_settings.selected_event_run_id,
            )
        source = self._current_source
        fps = source.fps if source else 30.0
        frame_time_us = self._decoded_time(frame, self._scene_timeline(), fps)

        # Overlay primary sample & trail samples. Like the synced pane and the
        # Epoch pages, an invalid sample (blink, eye closed, lost tracking) is
        # drawn only when "show invalid samples" is on; otherwise the original
        # pane showed a point where the synced pane rightly has none.
        samples_at_frame = self._overlay_cache.get(frame.frame_index, [])
        primary_sample = next(
            (
                sample
                for sample in samples_at_frame
                if sample.gaze_valid and sample.gaze_x is not None and sample.gaze_y is not None
            ),
            None,
        )
        if primary_sample is None and samples_at_frame and self._current_settings.invalid_samples_enabled:
            primary_sample = samples_at_frame[0]

        # Build trail within trail_duration_ms
        trail: list[FrameOverlaySampleView] = []
        if self._current_settings.gaze_trail_enabled:
            timeline = self._scene_timeline()
            trail_start = (
                timeline.first_frame_at_or_after(
                    frame_time_us - int(self._current_settings.trail_duration_ms * 1000)
                )
                if timeline.frame_count
                else max(0, frame.frame_index - int(self._current_settings.trail_duration_ms * fps / 1000.0))
            )
            for f in range(trail_start, frame.frame_index):
                for s in self._overlay_cache.get(f, []):
                    if (
                        (s.gaze_valid or s.candidate_available)
                        and s.gaze_x is not None
                        and s.gaze_y is not None
                    ):
                        trail.append(s)

        presentation = FramePresentationView(
            frame=frame,
            frame_time_us=frame_time_us,
            primary_sample=primary_sample,
            trail_samples=tuple(trail),
        )
        self.frame_ready.emit(presentation)


    def _accept_external_decoded_frame(self, frame: DecodedVideoFrame) -> None:
        if frame.generation != self._generation:
            return
        self._external_current_frame_index = frame.frame_index
        self._last_external_frame = frame
        if (
            self._current_gaze_transfer is not None
            and self._current_gaze_transfer.external_gaze_available
            and self._current_gaze_transfer.output_dir
            and (
                frame.frame_index < self._external_overlay_window_start
                or frame.frame_index >= self._external_overlay_window_end - 30
            )
        ):
            self._fetch_external_gaze_window(
                frame.frame_index,
                500,
                self._current_gaze_transfer.output_dir,
            )
        source = self._current_action
        fps = source.fps if source else 30.0
        frame_time_us = self._decoded_time(frame, self._external_timeline(), fps, external=True)
        primary_sample = _drawable_synced_sample(
            self._external_overlay_cache, frame.frame_index
        )
        trail: list[FrameOverlaySampleView] = []
        if self._current_settings.gaze_trail_enabled:
            timeline = self._external_timeline()
            trail_start = (
                timeline.first_frame_at_or_after(
                    frame_time_us - int(self._current_settings.trail_duration_ms * 1000)
                )
                if timeline.frame_count
                else max(0, frame.frame_index - int(self._current_settings.trail_duration_ms * fps / 1000.0))
            )
            for index in range(trail_start, frame.frame_index):
                for sample in self._external_overlay_cache.get(index, []):
                    if (
                        (sample.gaze_valid or sample.candidate_available)
                        and sample.gaze_x is not None
                        and sample.gaze_y is not None
                    ):
                        trail.append(sample)
        self.external_frame_ready.emit(FramePresentationView(
            frame=frame,
            frame_time_us=frame_time_us,
            primary_sample=primary_sample,
            trail_samples=tuple(trail),
        ))

    def _fetch_external_gaze_window(
        self, start_frame: int, count: int, transfer_output_dir: str
    ) -> None:
        if not self._active_project_id or not self._active_recording_id:
            return
        if self._external_overlay_fetching:
            return
        self._external_overlay_fetching = True
        project_id = self._active_project_id
        recording_id = self._active_recording_id
        generation = self._generation

        def worker() -> None:
            try:
                samples = self._port.get_external_gaze_window(
                    project_id,
                    recording_id,
                    start_frame,
                    count,
                    transfer_output_dir,
                )
                if generation != self._generation:
                    return
                self._external_overlay_cache.clear()
                self._external_overlay_window_start = start_frame
                self._external_overlay_window_end = start_frame + count
                transfer_samples = [s for s in samples if isinstance(s, GazeTransferSampleView)]
                # Display only: steady the drawn point inside each fixation.
                steadied = smoothed_fixation_points(
                    transfer_samples,
                    key=_synced_fixation_key,
                    xy=lambda s: (s.gaze_x, s.gaze_y),
                    order=_synced_sample_order,
                )
                for sample, point in zip(transfer_samples, steadied):
                    if point is not None:
                        sample = replace(sample, gaze_x=point[0], gaze_y=point[1])
                    self._external_overlay_cache.setdefault(
                        sample.action_frame_index, []
                    ).append(FrameOverlaySampleView(
                        frame_index=sample.action_frame_index,
                        frame_time_us=(sample.display_time_us if sample.display_time_us is not None else sample.action_time_us),
                        sample_id=sample.sample_id,
                        gaze_x=sample.gaze_x,
                        gaze_y=sample.gaze_y,
                        gaze_valid=sample.gaze_valid,
                        candidate_available=sample.candidate_available,
                        mapping_valid=sample.mapping_valid,
                        coordinate_space="action_px",
                        position_unit="px",
                        event_type=sample.event_type,
                        event_index=sample.sample_id,
                        frame_time_source=(
                            "derived_fixation_display_pts"
                            if sample.is_synthetic
                            else "action_video_pts"
                            if sample.display_time_us is not None
                            else "gaze_transfer_results.csv"
                        ),
                        frame_time_available=(
                            sample.display_time_us is not None
                            or sample.action_time_us is not None
                        ),
                        mapping_confidence=sample.mapping_confidence,
                        confidence_level=sample.confidence_level,
                        mapping_reason=sample.mapping_reason,
                        manual_review_required=sample.manual_review_required,
                        evidence_backed=sample.evidence_backed,
                        is_synthetic=sample.is_synthetic,
                        display_only=sample.display_only,
                        exclude_from_statistics=sample.exclude_from_statistics,
                        source_sample_ids=sample.source_sample_ids,
                        display_method=sample.display_method,
                        event_id=sample.event_id,
                        transfer_fixation_id=sample.transfer_fixation_id,
                    ))
                # Re-emit the current frame so the external marker appears as
                # soon as the derived window is available.
                if self._current_action and self._last_external_frame is not None:
                    self._external_frame_decoded_requested.emit(self._last_external_frame)
                    self.gaze_transfer_state_changed.emit(self._current_gaze_transfer)
            except Exception as ex:
                if generation == self._generation:
                    self._external_error_requested.emit(UserError(
                        code="EXTERNAL_GAZE_LOAD_FAILED",
                        title=self.tr("External gaze overlay unavailable"),
                        message=str(ex),
                        retryable=True,
                    ), generation)
            finally:
                self._external_overlay_fetching = False

        threading.Thread(target=worker, daemon=True).start()

    def save_settings(self, settings: SyncPreviewSettingsView) -> None:
        self._current_settings = settings
        if self._active_project_id and self._active_recording_id:
            try:
                saved = self._port.save_settings(self._active_project_id, self._active_recording_id, settings)
                self._current_settings = saved
                self.settings_loaded.emit(saved)
            except Exception as ex:
                self.error_occurred.emit(UserError(
                    code="SYNC_SETTINGS_SAVE_FAILED",
                    title=self.tr("Failed to save preview settings"),
                    message=str(ex),
                    retryable=True,
                ))

    def _scene_timeline(self) -> VideoFrameTimeline:
        if self._frame_timeline is not None:
            return self._frame_timeline
        if self._current_source is not None:
            self._frame_timeline = fallback_video_frame_timeline(self._current_source)
            return self._frame_timeline
        return VideoFrameTimeline.constant_rate(0, 30.0)

    def _external_timeline(self) -> VideoFrameTimeline:
        if self._external_frame_timeline is not None:
            return self._external_frame_timeline
        if self._current_action is not None:
            self._external_frame_timeline = fallback_video_frame_timeline(self._current_action)
            return self._external_frame_timeline
        return VideoFrameTimeline.constant_rate(0, 30.0)

    def _decoded_time(
        self,
        frame: DecodedVideoFrame,
        timeline: VideoFrameTimeline,
        fps: float,
        *,
        external: bool = False,
    ) -> int:
        if frame.presentation_time_us is not None:
            return int(frame.presentation_time_us)
        if timeline.source == "ffprobe_best_effort_pts":
            value = timeline.time_for_frame(frame.frame_index)
            if value is not None:
                return int(value)
        exact_times = (
            self._external_frame_time_by_index
            if external
            else self._frame_time_by_index
        )
        exact = exact_times.get(frame.frame_index)
        if exact is not None:
            return int(exact)
        value = timeline.time_for_frame(frame.frame_index)
        if value is not None:
            return int(value)
        safe_fps = fps if 0.1 <= fps <= 480.0 else 30.0
        return max(0, round(frame.frame_index * 1_000_000 / safe_fps))

    def _frame_time_us(self, frame_index: int, fps: float) -> int:
        timeline = self._scene_timeline()
        if timeline.source == "ffprobe_best_effort_pts":
            value = timeline.time_for_frame(frame_index)
            if value is not None:
                return int(value)
        exact = self._frame_time_by_index.get(frame_index)
        if exact is not None:
            return exact
        value = timeline.time_for_frame(frame_index)
        if value is not None:
            return int(value)
        safe_fps = fps if 0.1 <= fps <= 480.0 else 30.0
        return max(0, round(frame_index * 1_000_000 / safe_fps))

    def _external_frame_time_us(self, frame_index: int, fps: float) -> int:
        timeline = self._external_timeline()
        if timeline.source == "ffprobe_best_effort_pts":
            value = timeline.time_for_frame(frame_index)
            if value is not None:
                return int(value)
        exact = self._external_frame_time_by_index.get(frame_index)
        if exact is not None:
            return exact
        value = timeline.time_for_frame(frame_index)
        if value is not None:
            return int(value)
        safe_fps = fps if 0.1 <= fps <= 480.0 else 30.0
        return max(0, round(frame_index * 1_000_000 / safe_fps))

    @staticmethod
    def _playback_clock_time_us(
        now: float,
        anchor_wall_at: float | None,
        anchor_time_us: int,
        speed: float,
    ) -> int:
        if anchor_wall_at is None:
            return int(anchor_time_us)
        return int(anchor_time_us + max(0.0, now - anchor_wall_at) * speed * 1_000_000)

    def _playback_interval_ms(self) -> int:
        return max(8, min(32, round(16.0 / max(0.25, self._speed))))

    def _external_playback_interval_ms(self) -> int:
        return max(8, min(32, round(16.0 / max(0.25, self._speed))))

    def choose_event_run(self, event_run_id: Optional[str]) -> None:
        event_run_id = self._normalise_event_run_id(event_run_id, self._current_event_runs)
        source = next(
            (
                candidate
                for candidate in self._current_event_sources
                if candidate.event_run_id == event_run_id
            ),
            None,
        )
        if source is None and event_run_id:
            source = EventSourceOptionView(
                source_id=event_run_id,
                source_kind="event_run",
                display_label=self.tr("Event Run ({value})").format(value=event_run_id[:8]),
                event_run_id=event_run_id,
            )
        self.choose_event_source(source)

    def choose_event_source(self, source: EventSourceOptionView | str | dict[str, Any] | None) -> None:
        """Persist and apply one explicit event source for the active recording."""
        selected: EventSourceOptionView | None
        if isinstance(source, EventSourceOptionView):
            selected = source
        elif isinstance(source, str):
            selected = next(
                (candidate for candidate in self._current_event_sources if candidate.source_id == source),
                None,
            )
        elif isinstance(source, dict):
            selected = EventSourceOptionView(
                source_id=str(source.get("source_id") or ""),
                source_kind=str(source.get("source_kind") or ""),
                display_label=str(source.get("display_label") or source.get("source_id") or ""),
                event_run_id=source.get("event_run_id"),
                total_events=int(source.get("total_events") or 0),
            )
        else:
            selected = None

        if selected is not None:
            kind = "event_run" if selected.source_kind == "local_event_run" else selected.source_kind
            if kind not in {"event_run", "vendor_native_fallback"} or not selected.source_id:
                selected = None
            else:
                selected = replace(selected, source_kind=kind)
        if selected is None and self._event_sources_known:
            self.error_occurred.emit(UserError(
                code="SYNC_EVENT_SOURCE_INVALID",
                title=self.tr("Event source unavailable"),
                message=self.tr("The selected event source is not in this recording's list of available sources."),
                retryable=False,
            ))
            return

        new_settings = replace(
            self._current_settings,
            selected_event_run_id=selected.event_run_id if selected else None,
            selected_event_source_kind=selected.source_kind if selected else None,
            selected_event_source_id=selected.source_id if selected else None,
        )
        self.save_settings(new_settings)
        self._overlay_cache.clear()
        self._overlay_window_start = -1
        self._overlay_window_end = -1
        self._overlay_fetching = False
        self._fetch_overlay_window(
            self._current_frame_index,
            300,
            selected.event_run_id if selected else None,
        )

    def shutdown(self) -> bool:
        self.cancel_source_identity_verification()
        self.cancel_alignment()
        self.cancel_gaze_transfer()
        for player in self._decode_intents:
            self._new_decode_intent(player)  # Cancelled frames must not be read again.
        self._stop_playback()
        self._stop_external_playback()
        self._decoder.cancel()
        if self._external_decoder is not self._decoder:
            self._external_decoder.cancel()
        return True


def _synced_fixation_key(sample: GazeTransferSampleView) -> str | None:
    if sample.is_synthetic or str(sample.event_type or "").casefold() != "fixation":
        return None
    return fixation_key(sample.transfer_fixation_id)


def _synced_sample_order(sample: GazeTransferSampleView) -> tuple[int, int]:
    time_us = sample.action_time_us if sample.action_time_us is not None else sample.display_time_us
    return (
        int(sample.sample_id) if sample.sample_id is not None else -1,
        int(time_us) if time_us is not None else -1,
    )


def _drawable_synced_sample(cache: dict, frame_index: int):
    """The synced point to draw on a frame.

    The frame sync map sometimes steps two action frames for one scene frame, so
    the frame in between has no sample and the gaze would vanish for one frame.
    A single empty frame between two frames with gaze shows the previous
    frame's point; the end of a gaze stretch is not extended.
    """
    def drawable(index: int):
        return next(
            (
                sample
                for sample in cache.get(index, [])
                if (sample.gaze_valid or sample.candidate_available)
                and sample.gaze_x is not None
                and sample.gaze_y is not None
            ),
            None,
        )

    own = cache.get(frame_index, [])
    sample = drawable(frame_index)
    if sample is not None:
        return sample
    if not own and drawable(frame_index + 1) is not None:
        held = drawable(frame_index - 1)
        if held is not None:
            return held
    return own[0] if own else None
