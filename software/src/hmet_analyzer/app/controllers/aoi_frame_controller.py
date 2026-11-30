"""Generation-safe video controller for the AOI frame editor."""

from __future__ import annotations

import logging
import os
import queue
import threading
from collections import OrderedDict
from collections.abc import Iterator
from dataclasses import dataclass, replace
from time import monotonic
from typing import Optional

from PySide6.QtCore import QObject, QTimer, Signal, Slot

from hmet_analyzer.application.dto.aoi import (
    AoiFramePlaybackSnapshotView,
    AoiFramePresentationView,
)
from hmet_analyzer.application.dto.sync_preview import (
    DecodedVideoFrame,
    PlaybackState,
    SceneVideoDescriptorView,
)
from hmet_analyzer.application.errors import UserError
from hmet_analyzer.application.ports.video_decoder_port import VideoDecoderPort
from headgaze_v01.api.media import (
    VideoFrameTimeline,
    fallback_video_frame_timeline,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class _RecordingLoadRequest:
    request_id: int
    project_id: str
    recording_id: str
    requested_source_id: Optional[str]
    generation: Optional[int]


class AoiFrameController(QObject):
    """Own AOI playback independently from SYN preview state."""

    recordings_loaded = Signal(object)
    source_loaded = Signal(object)
    # A scoped snapshot path lets a newly activated page repaint the current
    # player state without replaying source_loaded/frame_ready side effects
    # that also load source-specific event, gaze, and mapping overlays.
    current_snapshot_reused = Signal(object)
    # Pixel reuse and overlay lineage have different identities.  This signal
    # is emitted only when the current decoded pixels still match but their
    # source-scoped events/fixations/mapping data need to be rebound.
    source_overlay_scope_changed = Signal(object, object)
    playback_state_changed = Signal(object)
    frame_ready = Signal(object)
    frame_timeline_loaded = Signal(object)
    thumbnail_frames_ready = Signal(object)
    error_occurred = Signal(object)

    # Background decoders emit requests; the connected slots run on this
    # QObject's Qt thread and are the only place that mutates UI-bound state.
    _frame_decoded_requested = Signal(object)
    _source_loaded_requested = Signal(object, int)
    _frame_timeline_loaded_requested = Signal(object, int)
    _source_resolved_requested = Signal(object)
    _source_resolution_failed_requested = Signal(object)
    _state_requested = Signal(object, int)
    _error_requested = Signal(object, int)
    _resume_requested = Signal(int)
    _thumbnail_frames_ready_requested = Signal(object, int)
    _thumbnail_flush_requested = Signal(int)

    _THUMBNAIL_CACHE_LIMIT_BYTES = 64 * 1024 * 1024
    # A seek waits for the decoder instead of cancelling the request that
    # currently owns it.  The bound only guards against a wedged FFmpeg stream.
    _DECODER_USE_TIMEOUT_S = 5.0
    _THUMBNAIL_LOCK_TIMEOUT_S = 0.05


    def __init__(
        self,
        port,
        decoder: VideoDecoderPort,
        parent: Optional[QObject] = None,
        source_port=None,
    ) -> None:
        super().__init__(parent)
        self._port = port
        self._source_port = source_port
        self._decoder = decoder
        self._project_id: Optional[str] = None
        self._recording_id: Optional[str] = None
        self._requested_source_id: Optional[str] = None
        self._source: Optional[SceneVideoDescriptorView] = None
        self._generation = 0
        self._load_request_id = 0
        self._source_reuse_scope: Optional[tuple[object, ...]] = None
        self._last_presentation: Optional[AoiFramePresentationView] = None
        self._frame_timeline: VideoFrameTimeline | None = None
        self._playback_anchor_time_us = 0
        self._playback_anchor_wall_at: Optional[float] = None
        self._playback_pending_frame: Optional[DecodedVideoFrame] = None
        self._playback_state = PlaybackState.EMPTY
        self._playback_rate = 1.0
        self._playback_frame_credit = 0.0
        self._playback_last_tick_at: Optional[float] = None
        self._playback_dropped_frames = 0
        self._current_frame_index = 0
        self._is_playing = False
        # One shared FFmpeg decoder serves source loading, seeking, filmstrip
        # prefetch and playback.  ``_decode_intent_id`` names the newest owner
        # of that decoder so a superseded decode can be reported as stale
        # instead of as a playback failure, and ``_decoder_use_lock``
        # serializes the decode calls themselves: seeks wait for the decoder,
        # filmstrip prefetch skips while a seek is in flight, and playback
        # holds it for the lifetime of the stream.
        self._decode_intent_id = 0
        self._decode_intent_kind = ""
        self._active_seek_intent: Optional[int] = None
        self._play_after_seek = False
        self._pending_step_target: Optional[int] = None
        self._decode_intent_lock = threading.Lock()
        self._decoder_use_lock = threading.Lock()
        self._seek_worker_lock = threading.Lock()
        self._seek_worker_active = False
        self._pending_seek_spec: Optional[
            tuple[SceneVideoDescriptorView, int, int, int, bool]
        ] = None
        # Each FFmpeg stream gets its own cancellation token.  Reusing and
        # clearing one shared token lets an old worker become active again
        # when a new stream starts while the old process is being reaped.
        self._stream_cancel_event: Optional[threading.Event] = None
        self._worker_thread: Optional[threading.Thread] = None
        self._frame_queue: queue.Queue[DecodedVideoFrame] = queue.Queue(maxsize=4)
        self._thumbnail_cancel_event: Optional[threading.Event] = None
        self._thumbnail_thread: Optional[threading.Thread] = None
        self._thumbnail_decoder_active = False
        self._thumbnail_cache: OrderedDict[int, DecodedVideoFrame] = OrderedDict()
        self._thumbnail_cache_bytes = 0
        self._thumbnail_cache_scope: Optional[tuple[object, ...]] = None
        self._thumbnail_requested_frames: tuple[int, ...] = ()
        self._thumbnail_cache_lock = threading.Lock()
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._on_play_tick)
        self._frame_decoded_requested.connect(self._on_frame_decoded)
        self._source_loaded_requested.connect(self._on_source_loaded)
        self._frame_timeline_loaded_requested.connect(self._on_frame_timeline_loaded)
        self._source_resolved_requested.connect(self._on_source_resolved)
        self._source_resolution_failed_requested.connect(
            self._on_source_resolution_failed
        )
        self._state_requested.connect(self._on_state_requested)
        self._error_requested.connect(self._on_error_requested)
        self._resume_requested.connect(self._resume_playback)
        self._thumbnail_frames_ready_requested.connect(self._on_thumbnail_frames_ready)
        self._thumbnail_flush_requested.connect(self._on_thumbnail_flush_requested)

    @property
    def generation(self) -> int:
        return self._generation

    @property
    def current_recording_id(self) -> Optional[str]:
        return self._recording_id

    @property
    def current_frame_index(self) -> int:
        return self._current_frame_index

    @property
    def playback_state(self) -> PlaybackState:
        return self._playback_state

    @property
    def playback_rate(self) -> float:
        return self._playback_rate

    @property
    def is_playing(self) -> bool:
        return self._is_playing

    @property
    def source(self) -> Optional[SceneVideoDescriptorView]:
        return self._source

    @property
    def current_presentation(self) -> Optional[AoiFramePresentationView]:
        return self._last_presentation

    @property
    def current_source_id(self) -> Optional[str]:
        if self._source is not None:
            return getattr(self._source, "analysis_source_id", None)
        return self._requested_source_id

    def update_port(self, port) -> None:
        self._port = port

    def update_source_port(self, source_port) -> None:
        """Rebind the post-Sync source resolver with the active project."""
        self._source_port = source_port

    def load_project_recordings(self, project_id: str, active_recording_id: Optional[str] = None) -> None:
        try:
            choices = tuple(self._port.list_recording_choices(project_id))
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
        """Apply already-loaded recording metadata without another disk scan."""
        self.recordings_loaded.emit(choices)
        target = active_recording_id or (choices[0].recording_id if choices else None)
        if target is None:
            self._load_request_id += 1
            self._project_id = project_id
            self._recording_id = None
            self._requested_source_id = None
            self._source = None
            self._frame_timeline = None
            self._source_reuse_scope = None
            self._last_presentation = None
            self._current_frame_index = 0
            self._generation += 1
            self._stop_playback()
            self._clear_thumbnail_cache()
            self._set_state(PlaybackState.EMPTY)
            return
        self.load_recording(project_id, target)

    def load_recording(
        self,
        project_id: str,
        recording_id: str,
        source_id: Optional[str] = None,
    ) -> None:
        self._load_request_id += 1
        request_id = self._load_request_id
        can_still_reuse = self._request_matches_loaded_source_context(
            project_id, recording_id, source_id
        )
        generation = (
            None
            if can_still_reuse
            else self._begin_source_load(project_id, recording_id, source_id)
        )
        request = _RecordingLoadRequest(
            request_id=request_id,
            project_id=str(project_id),
            recording_id=str(recording_id),
            requested_source_id=source_id,
            generation=generation,
        )

        def worker() -> None:
            try:
                source = self._get_analysis_video(
                    project_id, recording_id, source_id=source_id
                )
                self._source_resolved_requested.emit((request, source))
            except UserError as error:
                self._source_resolution_failed_requested.emit((request, error))
            except Exception as error:
                self._source_resolution_failed_requested.emit(
                    (
                        request,
                        UserError(
                            code="AOI_VIDEO_LOAD_FAILED",
                            title=self.tr("AOI video load failed"),
                            message=str(error),
                            retryable=True,
                        ),
                    )
                )

        threading.Thread(
            target=worker,
            daemon=True,
            name="aoi-video-source-resolution",
        ).start()

    def replay_current_snapshot(self) -> bool:
        """Send the current pixels and transport state to the active page.

        This signal deliberately does not fan out through ``source_loaded`` or
        ``frame_ready``. Those signals also start source/version-scoped
        overlay work and must not be replayed for a pixel-cache hit.
        """
        source = self._source
        if source is None:
            return False
        if self._frame_timeline is not None:
            self.frame_timeline_loaded.emit(self._frame_timeline)
        self.current_snapshot_reused.emit(
            AoiFramePlaybackSnapshotView(
                source=source,
                presentation=self._last_presentation,
                playback_state=self._playback_state,
                current_frame_index=self._current_frame_index,
                is_playing=self._is_playing,
                playback_rate=self._playback_rate,
            )
        )
        return True

    def _request_matches_loaded_source_context(
        self,
        project_id: str,
        recording_id: str,
        source_id: Optional[str],
    ) -> bool:
        source = self._source
        if source is None:
            return False
        if str(project_id) != str(self._project_id or ""):
            return False
        if str(recording_id) != str(self._recording_id or ""):
            return False
        if str(getattr(source, "project_id", "")) != str(project_id):
            return False
        if str(getattr(source, "recording_id", "")) != str(recording_id):
            return False
        active_source_id = str(
            getattr(source, "analysis_source_id", "original_scene")
            or "original_scene"
        )
        return source_id is None or str(source_id) == active_source_id

    def _begin_source_load(
        self,
        project_id: str,
        recording_id: str,
        source_id: Optional[str],
    ) -> int:
        """Invalidate the previous media generation before resolving a new source."""
        self._project_id = str(project_id)
        self._recording_id = str(recording_id)
        self._requested_source_id = source_id
        self._generation += 1
        self._pending_step_target = None
        with self._seek_worker_lock:
            self._pending_seek_spec = None
        self._stop_playback()
        self._clear_thumbnail_cache()
        self._source = None
        self._frame_timeline = None
        self._source_reuse_scope = None
        self._last_presentation = None
        self._current_frame_index = 0
        self._set_state(PlaybackState.LOADING)
        return self._generation

    def _can_reuse_loaded_source(
        self,
        request: _RecordingLoadRequest,
        source: SceneVideoDescriptorView,
    ) -> bool:
        if request.generation is not None or self._source is None:
            return False
        if self._playback_state in {
            PlaybackState.EMPTY,
            PlaybackState.LOADING,
            PlaybackState.ERROR,
        }:
            return False
        if self._last_presentation is None:
            return False
        current_frame = self._last_presentation.frame
        if (
            current_frame.generation != self._generation
            or current_frame.frame_index != self._current_frame_index
        ):
            return False
        if (
            request.requested_source_id is not None
            and str(request.requested_source_id)
            != str(getattr(source, "analysis_source_id", "original_scene"))
        ):
            return False
        candidate_scope = self._source_reuse_key(source)
        return (
            candidate_scope is not None
            and candidate_scope == self._source_reuse_scope
            and str(request.project_id) == str(self._project_id or "")
            and str(request.recording_id) == str(self._recording_id or "")
        )

    @staticmethod
    def _source_reuse_key(
        source: Optional[SceneVideoDescriptorView],
    ) -> Optional[tuple[object, ...]]:
        if source is None:
            return None
        fingerprint = str(getattr(source, "video_sha256", "") or "").strip().lower()
        if not bool(getattr(source, "video_fingerprint_reliable", False)) or not fingerprint:
            return None
        if not bool(getattr(source, "video_available", False)):
            return None
        path = os.path.normcase(
            os.path.normpath(str(getattr(source, "local_video_path", "") or ""))
        )
        return (
            str(getattr(source, "project_id", "")),
            str(getattr(source, "recording_id", "")),
            str(getattr(source, "analysis_source_id", "original_scene") or "original_scene"),
            path,
            fingerprint,
            int(getattr(source, "width_px", 0) or 0),
            int(getattr(source, "height_px", 0) or 0),
            int(getattr(source, "duration_us", 0) or 0),
            float(getattr(source, "fps", 0.0) or 0.0),
            int(getattr(source, "total_frames", 0) or 0),
            int(getattr(source, "frame_index_base", 0) or 0),
        )

    @staticmethod
    def _overlay_scope_key(source: Optional[SceneVideoDescriptorView]) -> Optional[tuple[object, ...]]:
        if source is None:
            return None
        return (
            str(getattr(source, "project_id", "")),
            str(getattr(source, "recording_id", "")),
            str(getattr(source, "analysis_source_id", "original_scene") or "original_scene"),
            str(getattr(source, "analysis_source_kind", "original_scene") or "original_scene"),
            getattr(source, "transfer_run_id", None),
            getattr(source, "event_run_id", None),
            getattr(source, "alignment_id", None),
            getattr(source, "event_projection_id", None),
        )

    @staticmethod
    def _thumbnail_scope_key(source: SceneVideoDescriptorView) -> tuple[object, ...]:
        """Identify the one active source whose bounded filmstrip cache is retained."""
        return (
            str(getattr(source, "project_id", "")),
            str(getattr(source, "recording_id", "")),
            str(getattr(source, "analysis_source_id", "original_scene") or "original_scene"),
            os.path.normcase(
                os.path.normpath(str(getattr(source, "local_video_path", "") or ""))
            ),
            str(getattr(source, "video_sha256", "") or "").strip().lower(),
            int(getattr(source, "width_px", 0) or 0),
            int(getattr(source, "height_px", 0) or 0),
            int(getattr(source, "duration_us", 0) or 0),
            float(getattr(source, "fps", 0.0) or 0.0),
            int(getattr(source, "total_frames", 0) or 0),
            int(getattr(source, "frame_index_base", 0) or 0),
        )

    @Slot(object)
    def _on_source_resolved(self, payload) -> None:
        try:
            request, source = payload
        except (TypeError, ValueError):
            return
        if request.request_id != self._load_request_id:
            return
        if self._can_reuse_loaded_source(request, source):
            previous_source = self._source
            overlay_scope_changed = (
                self._overlay_scope_key(previous_source)
                != self._overlay_scope_key(source)
            )
            self._source = source
            self._source_reuse_scope = self._source_reuse_key(source)
            self._thumbnail_cache_scope = self._thumbnail_scope_key(source)
            if overlay_scope_changed:
                self.source_overlay_scope_changed.emit(previous_source, source)
            self.replay_current_snapshot()
            return

        generation = request.generation
        if generation is None:
            generation = self._begin_source_load(
                request.project_id,
                request.recording_id,
                request.requested_source_id,
            )
        self._decode_resolved_source(request, source, generation)

    def _decode_resolved_source(
        self,
        request: _RecordingLoadRequest,
        source: SceneVideoDescriptorView,
        generation: int,
    ) -> None:
        def worker() -> None:
            try:
                if generation != self._generation or request.request_id != self._load_request_id:
                    return
                if not source.video_available:
                    self._source_loaded_requested.emit(source, generation)
                    self._state_requested.emit(PlaybackState.EMPTY, generation)
                    return
                if not self._decoder.is_available():
                    raise UserError(
                        code="FFMPEG_UNAVAILABLE",
                        title=self.tr("FFmpeg unavailable"),
                        message=self.tr("FFmpeg or ffprobe executable is not available."),
                        retryable=False,
                    )
                self._source_loaded_requested.emit(source, generation)
                timeline_getter = getattr(self._decoder, "get_frame_timeline", None)
                timeline = (
                    timeline_getter(source)
                    if callable(timeline_getter)
                    else fallback_video_frame_timeline(source)
                )
                if generation != self._generation or request.request_id != self._load_request_id:
                    return
                self._frame_timeline_loaded_requested.emit(timeline, generation)
                # The first frame is the lowest-priority decode after a new
                # selection: it waits for the shared decoder and never claims
                # an intent, so a Review seek that starts meanwhile supersedes
                # it instead of being cancelled by it.
                if not self._decoder_use_lock.acquire(
                    timeout=self._DECODER_USE_TIMEOUT_S
                ):
                    logger.warning(
                        "aoi_frame_source_decode_busy recording=%s timeout_s=%.1f",
                        request.recording_id,
                        self._DECODER_USE_TIMEOUT_S,
                    )
                    return
                try:
                    frame = self._decode_exact_frame(source, 0, 0, generation)
                finally:
                    self._decoder_use_lock.release()
                if (
                    generation != self._generation
                    or request.request_id != self._load_request_id
                    or frame.generation != self._generation
                ):
                    return
                self._state_requested.emit(PlaybackState.PAUSED, generation)
                self._frame_decoded_requested.emit(frame)
            except UserError as error:
                if self._is_cancelled_decode(error):
                    logger.info(
                        "aoi_frame_source_decode_superseded recording=%s code=%s",
                        request.recording_id,
                        getattr(error, "code", ""),
                    )
                    return
                if generation == self._generation and request.request_id == self._load_request_id:
                    self._state_requested.emit(PlaybackState.ERROR, generation)
                    self._error_requested.emit(error, generation)
            except Exception as error:
                if generation == self._generation and request.request_id == self._load_request_id:
                    self._state_requested.emit(PlaybackState.ERROR, generation)
                    self._error_requested.emit(
                        UserError(
                            code="AOI_VIDEO_LOAD_FAILED",
                            title=self.tr("AOI video load failed"),
                            message=str(error),
                            retryable=True,
                        ),
                        generation,
                    )

        threading.Thread(
            target=worker,
            daemon=True,
            name="aoi-video-first-frame",
        ).start()

    @Slot(object)
    def _on_source_resolution_failed(self, payload) -> None:
        try:
            request, error = payload
        except (TypeError, ValueError):
            return
        if request.request_id != self._load_request_id:
            return
        generation = request.generation
        if generation is None:
            generation = self._begin_source_load(
                request.project_id,
                request.recording_id,
                request.requested_source_id,
            )
        self._set_state(PlaybackState.ERROR)
        self.error_occurred.emit(error)

    def _get_analysis_video(
        self,
        project_id: str,
        recording_id: str,
        source_id: Optional[str] = None,
    ) -> SceneVideoDescriptorView:
        """Resolve the persisted analysis source before touching the decoder.

        The fallback is intentionally limited to legacy/fake ports used by
        older integrations.  Production wiring always supplies the
        ``AnalysisSourcePort`` so AOI Define/Review and Epoch share one
        recording-level source selection.
        """
        resolver = self._source_port
        if resolver is not None and callable(getattr(resolver, "get_video_descriptor", None)):
            return resolver.get_video_descriptor(
                project_id, recording_id, source_id=source_id
            )
        return self._port.get_scene_video(project_id, recording_id)

    def _decode_exact_frame(
        self,
        source: SceneVideoDescriptorView,
        frame_index: int,
        frame_time_us: int,
        generation: int,
    ) -> DecodedVideoFrame:
        """Decode one frame through the same bounded preview path as Sync.

        The source descriptor can carry incomplete or stale dimensions while a
        real video is still available.  Gating preview dispatch on those
        fields therefore lets Review fall back to a full-raster 4K decode.
        Sync treats the preview methods as the decoder's UI path and only
        falls back for lightweight decoders that do not implement them; keep
        the AOI player on that same contract.
        """
        preview_method = getattr(type(self._decoder), "decode_exact_frame_preview", None)
        if callable(preview_method):
            frame = self._decoder.decode_exact_frame_preview(
                source, frame_index, frame_time_us, generation
            )
        else:
            frame = self._decoder.decode_exact_frame(
                source, frame_index, frame_time_us, generation
            )
        return self._retain_source_geometry(source, frame)

    def _decode_stream(
        self,
        source: SceneVideoDescriptorView,
        start_frame: int,
        start_time_us: int,
        generation: int,
    ) -> Iterator[DecodedVideoFrame]:
        """Decode playback through the same bounded preview path as Sync."""
        preview_method = getattr(type(self._decoder), "decode_stream_preview", None)
        if callable(preview_method):
            frames = self._decoder.decode_stream_preview(
                source, start_frame, start_time_us, generation
            )
        else:
            frames = self._decoder.decode_stream(
                source, start_frame, start_time_us, generation
            )
        for frame in frames:
            yield self._retain_source_geometry(source, frame)

    @staticmethod
    def _retain_source_geometry(
        source: SceneVideoDescriptorView,
        frame: DecodedVideoFrame,
    ) -> DecodedVideoFrame:
        """Keep source-space coordinates when the preview raster is reduced.

        Sync preview decoders normally populate these fields themselves, but
        lightweight/external decoder adapters may only return the display
        raster.  The source descriptor is the authoritative geometry for
        gaze, mask labels, and mapping annotations, so fill (or repair) the
        optional frame metadata before it reaches Review.
        """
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
        source = self._source
        if source is None or self._playback_state in {PlaybackState.LOADING, PlaybackState.ERROR, PlaybackState.EMPTY}:
            return
        if self._seek_in_flight():
            # A seek already owns the decoder.  Starting the stream now would
            # cancel that seek request (shared request slot) and leave the page
            # on a stale frame, so begin playback when the seek lands.
            self._play_after_seek = True
            logger.info("aoi_frame_play_deferred reason=seek_in_flight")
            return
        self._pending_step_target = None
        if self._current_frame_index >= max(0, source.total_frames - 1):
            self.seek_frame(0)
            return
        self._stop_thumbnail_worker()
        self._is_playing = True
        self._playback_frame_credit = 0.0
        self._playback_last_tick_at = monotonic()
        self._playback_anchor_wall_at = self._playback_last_tick_at
        self._playback_anchor_time_us = self._frame_time_us(self._current_frame_index)
        self._playback_pending_frame = None
        self._set_state(PlaybackState.PLAYING)
        self._start_stream_worker(self._current_frame_index)
        self._timer.start(self._interval_ms(source))

    def pause(self) -> None:
        self._is_playing = False
        self._playback_last_tick_at = None
        self._playback_anchor_wall_at = None
        self._playback_pending_frame = None
        self._playback_frame_credit = 0.0
        self._play_after_seek = False
        self._timer.stop()
        self._stop_stream_worker()
        if self._playback_state == PlaybackState.PLAYING:
            self._set_state(PlaybackState.PAUSED)
        if self._source is not None and self._thumbnail_requested_frames:
            self.request_thumbnail_frames(self._thumbnail_requested_frames)

    def request_thumbnail_frames(self, frame_indices) -> None:
        """Decode a bounded set of exact frames for the Review filmstrip.

        Thumbnail work is deliberately separate from playback.  It only runs
        while paused, uses indexed seeks (``frame_time_us=-1``), and stops as
        soon as playback or a recording generation changes.  Failures are
        non-fatal because the selector can retain its visual fallback.

        Filmstrip prefetch is the lowest-priority decoder user: while a seek
        owns the decoder the request is only remembered and replayed once that
        seek completes.  Prefetch must never cancel a seek request, because the
        shared FFmpeg decoder invalidates the previous request on every new
        one.
        """
        source = self._source
        if source is None or not source.video_available or self._is_playing:
            return
        if int(source.total_frames or 0) <= 0:
            self._thumbnail_requested_frames = ()
            return
        try:
            requested = tuple(
                sorted(
                    {
                        max(0, min(int(index), max(0, source.total_frames - 1)))
                        for index in tuple(frame_indices or ())
                    }
                )
            )
        except (TypeError, ValueError):
            return
        requested = tuple(index for index in requested if index < source.total_frames)
        if not requested:
            self._thumbnail_requested_frames = ()
            return
        scope = self._thumbnail_scope_key(source)
        if self._thumbnail_cache_scope != scope:
            self._clear_thumbnail_cache()
            self._thumbnail_cache_scope = scope
        self._thumbnail_requested_frames = requested

        if self._seek_in_flight():
            logger.info(
                "aoi_frame_thumbnail_deferred reason=seek_in_flight frames=%s",
                requested,
            )
            return

        with self._thumbnail_cache_lock:
            cached = {}
            missing = []
            for index in requested:
                frame = self._thumbnail_cache.get(index)
                if frame is None:
                    missing.append(index)
                else:
                    self._thumbnail_cache.move_to_end(index)
                    cached[index] = frame
        if cached:
            self.thumbnail_frames_ready.emit(cached)
        if not missing or not self._decoder.is_available():
            return

        self._stop_thumbnail_worker()
        cancel_event = threading.Event()
        self._thumbnail_cancel_event = cancel_event
        generation = self._generation

        def worker() -> None:
            decoded: dict[int, DecodedVideoFrame] = {}
            for index in missing:
                if cancel_event.is_set() or generation != self._generation:
                    break
                if self._seek_in_flight():
                    # A seek became the newest decoder intent; stop prefetch
                    # here so it cannot cancel that seek request.
                    logger.info(
                        "aoi_frame_thumbnail_yield reason=seek_started index=%s",
                        index,
                    )
                    break
                if not self._decoder_use_lock.acquire(
                    timeout=self._THUMBNAIL_LOCK_TIMEOUT_S
                ):
                    # Playback or another decode owns the decoder; the request
                    # stays remembered and is replayed when the player idles.
                    logger.info(
                        "aoi_frame_thumbnail_yield reason=decoder_busy index=%s",
                        index,
                    )
                    break
                self._thumbnail_decoder_active = True
                try:
                    if (
                        cancel_event.is_set()
                        or generation != self._generation
                        or self._seek_in_flight()
                        or self._is_playing
                    ):
                        break
                    frame = self._decode_exact_frame(
                        source,
                        index,
                        -1,
                        generation,
                    )
                except Exception as error:
                    # Filmstrip decoding is optional: a failed or superseded
                    # frame keeps the selector's visual fallback.
                    logger.debug(
                        "aoi_frame_thumbnail_decode_failed index=%s error=%s",
                        index,
                        error,
                    )
                    continue
                finally:
                    self._thumbnail_decoder_active = False
                    self._decoder_use_lock.release()
                if cancel_event.is_set() or generation != self._generation:
                    break
                decoded[index] = frame
            if decoded and generation == self._generation:
                self._thumbnail_frames_ready_requested.emit(decoded, generation)

        self._thumbnail_thread = threading.Thread(
            target=worker,
            daemon=True,
            name="aoi-review-thumbnails",
        )
        self._thumbnail_thread.start()

    def set_playback_rate(self, rate: float) -> None:
        now = monotonic()
        if self._is_playing:
            if self._playback_anchor_wall_at is not None:
                self._playback_anchor_time_us += round(
                    max(0.0, now - self._playback_anchor_wall_at)
                    * self._playback_rate
                    * 1_000_000
                )
            self._playback_anchor_wall_at = now
        self._playback_rate = max(0.25, min(2.0, float(rate)))
        self._playback_frame_credit = 0.0
        if self._is_playing and self._source is not None:
            self._timer.setInterval(self._interval_ms(self._source))

    def seek_frame(self, frame_index: int) -> None:
        self._pending_step_target = None
        self._seek_frame(frame_index)

    def _seek_frame(self, frame_index: int) -> None:
        source = self._source
        if source is None or source.total_frames <= 0:
            return
        target = max(0, min(int(frame_index), source.total_frames - 1))
        self._playback_pending_frame = None
        was_playing = self._is_playing
        if was_playing:
            self.pause()
        # A seek is priority work: stop the filmstrip prefetch so it cannot
        # open a decoder request of its own while this seek runs.
        self._stop_thumbnail_worker()
        generation = self._generation
        intent = self._begin_decode_intent("seek", frame_index=target)
        self._set_state(PlaybackState.SEEKING)
        logger.info(
            "aoi_frame_seek_started frame=%s intent=%d was_playing=%s",
            target,
            intent,
            was_playing,
        )
        with self._seek_worker_lock:
            prev_was_playing = (
                bool(self._pending_seek_spec[4])
                if self._pending_seek_spec is not None
                else False
            )
            self._pending_seek_spec = (
                source,
                target,
                generation,
                intent,
                was_playing or prev_was_playing,
            )
            if self._seek_worker_active:
                if self._stream_cancel_event is None:
                    self._decoder.cancel()
                return
            self._seek_worker_active = True

        def worker() -> None:
            while True:
                with self._seek_worker_lock:
                    spec = self._pending_seek_spec
                    self._pending_seek_spec = None
                    if spec is None:
                        self._seek_worker_active = False
                        return
                req_source, req_target, req_generation, req_intent, req_was_playing = spec
                if (
                    req_generation != self._generation
                    or not self._is_latest_decode_intent(req_intent)
                ):
                    self._clear_active_seek(req_intent)
                    continue
                acquired = self._decoder_use_lock.acquire(
                    timeout=self._DECODER_USE_TIMEOUT_S
                )
                if not acquired:
                    logger.warning(
                        "aoi_frame_seek_decoder_busy frame=%s intent=%d timeout_s=%.1f",
                        req_target,
                        req_intent,
                        self._DECODER_USE_TIMEOUT_S,
                    )
                    if self._pending_seek_spec is None:
                        self._finish_seek_without_result(
                            req_generation, req_intent, req_target
                        )
                    else:
                        self._clear_active_seek(req_intent)
                    continue
                try:
                    if (
                        req_generation != self._generation
                        or not self._is_latest_decode_intent(req_intent)
                        or self._pending_seek_spec is not None
                    ):
                        self._clear_active_seek(req_intent)
                        continue
                    frame = self._decode_exact_frame(
                        req_source,
                        req_target,
                        # An explicit seek targets a frame index.  Passing an
                        # estimated timestamp here can point past short/VFR
                        # media when metadata FPS and duration disagree.
                        # _accept_frame computes presentation timing separately.
                        -1,
                        req_generation,
                    )
                except UserError as error:
                    if self._pending_seek_spec is not None:
                        self._clear_active_seek(req_intent)
                        continue
                    self._handle_seek_failure(
                        error, req_generation, req_intent, req_target
                    )
                    continue
                except Exception as error:
                    if self._pending_seek_spec is not None:
                        self._clear_active_seek(req_intent)
                        continue
                    self._handle_seek_failure(
                        UserError(
                            code="AOI_SEEK_FAILED",
                            title=self.tr("AOI frame seek failed"),
                            message=str(error),
                            retryable=True,
                        ),
                        req_generation,
                        req_intent,
                        req_target,
                    )
                    continue
                finally:
                    if acquired:
                        self._decoder_use_lock.release()
                if (
                    req_generation != self._generation
                    or frame.generation != self._generation
                    or self._pending_seek_spec is not None
                ):
                    self._clear_active_seek(req_intent)
                    continue
                if not self._is_latest_decode_intent(req_intent):
                    # A newer intent (another seek, playback or a reload) already
                    # owns the player; this frame must not publish state.
                    logger.info(
                        "aoi_frame_seek_superseded frame=%s intent=%d",
                        req_target,
                        req_intent,
                    )
                    self._clear_active_seek(req_intent)
                    continue
                self._clear_active_seek(req_intent)
                if self._pending_step_target == req_target:
                    self._pending_step_target = None
                logger.info(
                    "aoi_frame_seek_completed frame=%s intent=%d",
                    req_target,
                    req_intent,
                )
                self._frame_decoded_requested.emit(frame)
                resume_playback = req_was_playing or self._play_after_seek
                self._play_after_seek = False
                if resume_playback:
                    self._resume_requested.emit(req_generation)
                else:
                    self._state_requested.emit(
                        PlaybackState.PAUSED, req_generation
                    )
                    # Replay the filmstrip request that was deferred while this
                    # seek owned the decoder.
                    self._thumbnail_flush_requested.emit(req_generation)

        threading.Thread(
            target=worker,
            daemon=True,
            name="aoi-frame-seek",
        ).start()

    def _handle_seek_failure(
        self,
        error: UserError,
        generation: int,
        intent: int,
        target: int,
    ) -> None:
        """Route a failed or superseded seek without poisoning the player.

        The shared decoder invalidates an in-flight request whenever another
        request starts, so ``FFMPEG_DECODE_CANCELLED`` means "superseded", not
        "playback is broken".  Turning it into ``PlaybackState.ERROR`` disabled
        the Review transport and left the page on a stale frame.
        """
        if generation != self._generation:
            self._clear_active_seek(intent)
            self._play_after_seek = False
            return
        latest = self._is_latest_decode_intent(intent)
        if self._is_cancelled_decode(error) or not latest:
            self._clear_active_seek(intent)
            logger.info(
                "aoi_frame_seek_superseded frame=%s intent=%d code=%s latest=%s",
                target,
                intent,
                getattr(error, "code", ""),
                latest,
            )
            if latest:
                self._finish_seek_without_result(generation, intent, target)
            return
        self._clear_active_seek(intent)
        self._pending_step_target = None
        logger.warning(
            "aoi_frame_seek_failed frame=%s intent=%d code=%s message=%s",
            target,
            intent,
            getattr(error, "code", ""),
            getattr(error, "message", ""),
        )
        self._state_requested.emit(PlaybackState.ERROR, generation)
        self._error_requested.emit(error, generation)

    def _finish_seek_without_result(
        self, generation: int, intent: int, target: int
    ) -> None:
        """Never leave the transport stuck in SEEKING after a cancelled seek."""
        self._clear_active_seek(intent)
        resume_playback = self._play_after_seek
        self._play_after_seek = False
        logger.info(
            "aoi_frame_seek_cancelled_restore frame=%s intent=%d resume=%s",
            target,
            intent,
            resume_playback,
        )
        if resume_playback:
            self._resume_requested.emit(generation)
            return
        if self._is_playing:
            self._state_requested.emit(PlaybackState.PLAYING, generation)
        elif self._source is not None:
            self._state_requested.emit(PlaybackState.PAUSED, generation)
        else:
            self._state_requested.emit(PlaybackState.EMPTY, generation)
        self._thumbnail_flush_requested.emit(generation)

    def step_frames(self, delta: int) -> None:
        source = self._source
        if source is None or source.total_frames <= 0:
            return
        # A frame step is an inspection action.  Stop the continuous stream
        # before queueing the exact target, while retaining the pending target
        # so rapid repeated clicks still advance one frame each.
        if self._is_playing:
            self.pause()
        base = (
            self._pending_step_target
            if self._pending_step_target is not None
            else self._current_frame_index
        )
        target = max(0, min(base + int(delta), source.total_frames - 1))
        self._pending_step_target = target
        self._seek_frame(target)

    def _start_stream_worker(self, start_frame: int) -> None:
        self._stop_stream_worker()
        cancel_event = threading.Event()
        self._stream_cancel_event = cancel_event
        source = self._source
        if source is None:
            return
        generation = self._generation
        intent = self._begin_decode_intent("stream", frame_index=start_frame)
        logger.info("aoi_frame_stream_started frame=%s intent=%d", start_frame, intent)

        def worker() -> None:
            # Playback owns the shared decoder for the lifetime of the stream.
            # A seek cancels this stream first and then waits for this lock, so
            # the two never invalidate each other's FFmpeg request.
            if not self._decoder_use_lock.acquire(
                timeout=self._DECODER_USE_TIMEOUT_S
            ):
                logger.warning(
                    "aoi_frame_stream_decoder_busy intent=%d timeout_s=%.1f",
                    intent,
                    self._DECODER_USE_TIMEOUT_S,
                )
                return
            try:
                for frame in self._decode_stream(
                    source,
                    start_frame,
                    self._frame_time_us(start_frame),
                    generation,
                ):
                    if cancel_event.is_set() or generation != self._generation:
                        return
                    try:
                        self._frame_queue.put(frame, timeout=0.1)
                    except queue.Full:
                        if cancel_event.is_set():
                            return
            except Exception as error:
                logger.debug(
                    "aoi_frame_stream_worker_failed intent=%d error=%s", intent, error
                )
                return
            finally:
                self._decoder_use_lock.release()
                logger.info(
                    "aoi_frame_stream_stopped intent=%d cancelled=%s",
                    intent,
                    cancel_event.is_set(),
                )

        self._worker_thread = threading.Thread(target=worker, daemon=True)
        self._worker_thread.start()

    def _stop_stream_worker(self) -> None:
        cancel_event = self._stream_cancel_event
        if cancel_event is not None:
            cancel_event.set()
            # Only a real playback stream owns the decoder's shared request
            # slot here.  Cancelling unconditionally would kill an in-flight
            # seek or filmstrip decode and surface it as a playback failure.
            self._decoder.cancel()
        self._stream_cancel_event = None
        self._worker_thread = None
        while True:
            try:
                self._frame_queue.get_nowait()
            except queue.Empty:
                break

    def _stop_thumbnail_worker(self) -> None:
        cancel_event = self._thumbnail_cancel_event
        was_decoding = self._thumbnail_decoder_active
        if cancel_event is not None:
            cancel_event.set()
        self._thumbnail_cancel_event = None
        self._thumbnail_thread = None
        if was_decoding and self._stream_cancel_event is None and not self._seek_in_flight():
            self._decoder.cancel()

    def _clear_thumbnail_cache(self) -> None:
        self._stop_thumbnail_worker()
        with self._thumbnail_cache_lock:
            self._thumbnail_cache.clear()
            self._thumbnail_cache_bytes = 0
        self._thumbnail_cache_scope = None
        self._thumbnail_requested_frames = ()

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
        latest: Optional[DecodedVideoFrame] = None
        consumed = 0
        while True:
            frame = self._playback_pending_frame
            if frame is None:
                try:
                    frame = self._frame_queue.get_nowait()
                except queue.Empty:
                    break
            self._playback_pending_frame = None
            if frame.generation != self._generation:
                continue
            if frame.frame_index <= self._current_frame_index:
                continue
            frame_time_us = self._decoded_frame_time_us(frame)
            if frame_time_us is not None and frame_time_us > target_time_us:
                self._playback_pending_frame = frame
                break
            latest = frame
            consumed += 1
        if consumed > 1:
            self._playback_dropped_frames += consumed - 1
        if latest is None:
            if (
                self._frame_timeline is not None
                and self._current_frame_index >= self._source.total_frames - 1
                and target_time_us >= self._frame_timeline.duration_us
            ):
                self.pause()
                self._set_state(PlaybackState.ENDED)
            return
        self._accept_frame(latest)
        if (
            latest.frame_index >= self._source.total_frames - 1
            and (
                self._frame_timeline is None
                or target_time_us >= self._frame_timeline.duration_us
            )
        ):
            self.pause()
            self._set_state(PlaybackState.ENDED)

    def _accept_frame(self, frame: DecodedVideoFrame) -> None:
        if frame.generation != self._generation:
            return
        self._current_frame_index = frame.frame_index
        self._last_presentation = AoiFramePresentationView(
            frame,
            self._decoded_frame_time_us(frame) or self._frame_time_us(frame.frame_index),
        )
        self.frame_ready.emit(self._last_presentation)

    @Slot(object)
    def _on_frame_decoded(self, frame: DecodedVideoFrame) -> None:
        if frame.generation == self._generation:
            self._accept_frame(frame)

    @Slot(object, int)
    def _on_source_loaded(self, source: SceneVideoDescriptorView, generation: int) -> None:
        if generation != self._generation:
            return
        self._source = source
        self._source_reuse_scope = self._source_reuse_key(source)
        self._thumbnail_cache_scope = self._thumbnail_scope_key(source)
        self.source_loaded.emit(source)

    @Slot(object, int)
    def _on_frame_timeline_loaded(
        self, timeline: VideoFrameTimeline, generation: int
    ) -> None:
        if generation != self._generation or not isinstance(timeline, VideoFrameTimeline):
            return
        self._frame_timeline = timeline
        self.frame_timeline_loaded.emit(timeline)

    @Slot(object, int)
    def _on_state_requested(self, state: PlaybackState, generation: int) -> None:
        if generation != self._generation:
            return
        self._set_state(state)

    @Slot(object, int)
    def _on_error_requested(self, error: UserError, generation: int) -> None:
        if generation != self._generation:
            return
        self.error_occurred.emit(error)

    @Slot(object, int)
    def _on_thumbnail_frames_ready(self, frames, generation: int) -> None:
        if generation != self._generation or self._source is None:
            return
        with self._thumbnail_cache_lock:
            for raw_index, frame in dict(frames or {}).items():
                try:
                    index = int(raw_index)
                except (TypeError, ValueError):
                    continue
                previous = self._thumbnail_cache.pop(index, None)
                if previous is not None:
                    self._thumbnail_cache_bytes -= len(previous.bgra_bytes)
                self._thumbnail_cache[index] = frame
                self._thumbnail_cache_bytes += len(frame.bgra_bytes)
            while (
                self._thumbnail_cache
                and self._thumbnail_cache_bytes > self._THUMBNAIL_CACHE_LIMIT_BYTES
            ):
                _index, evicted = self._thumbnail_cache.popitem(last=False)
                self._thumbnail_cache_bytes -= len(evicted.bgra_bytes)
            payload = dict(self._thumbnail_cache)
        if payload:
            self.thumbnail_frames_ready.emit(payload)

    @Slot(int)
    def _resume_playback(self, generation: int) -> None:
        if generation != self._generation:
            return
        self.play()

    @Slot(int)
    def _on_thumbnail_flush_requested(self, generation: int) -> None:
        """Replay the filmstrip request deferred while a seek owned the decoder."""
        if generation != self._generation:
            return
        if not self._thumbnail_requested_frames:
            return
        self.request_thumbnail_frames(self._thumbnail_requested_frames)

    def _begin_decode_intent(self, kind: str, *, frame_index=None) -> int:
        """Register the newest decoder intent and return its request number.

        Only source loading, seeking and playback claim an intent; filmstrip
        prefetch is deliberately excluded because it must never supersede a
       seek or a playback stream.
        """
        with self._decode_intent_lock:
            self._decode_intent_id += 1
            intent = self._decode_intent_id
            self._decode_intent_kind = str(kind)
            self._active_seek_intent = intent if kind == "seek" else None
        logger.info(
            "aoi_frame_decode_intent kind=%s id=%d frame=%s",
            kind,
            intent,
            frame_index,
        )
        return intent

    def _is_latest_decode_intent(self, intent: int) -> bool:
        with self._decode_intent_lock:
            return intent == self._decode_intent_id

    def _clear_active_seek(self, intent: int) -> None:
        with self._decode_intent_lock:
            if self._active_seek_intent == intent:
                self._active_seek_intent = None

    def _seek_in_flight(self) -> bool:
        with self._decode_intent_lock:
            active = self._active_seek_intent
            return active is not None and active == self._decode_intent_id

    @staticmethod
    def _is_cancelled_decode(error: object) -> bool:
        """Return True when a decode error only means "superseded"."""
        return str(getattr(error, "code", "") or "") == "FFMPEG_DECODE_CANCELLED"

    def _set_state(self, state: PlaybackState) -> None:
        self._playback_state = state
        self.playback_state_changed.emit(state)

    def _interval_ms(self, source: SceneVideoDescriptorView) -> int:
        rate = self._playback_rate if self._playback_rate and self._playback_rate > 0 else 1.0
        return max(8, min(32, round(16.0 / rate)))

    def _frame_time_us(self, frame_index: int, fps: float | None = None) -> int:
        if self._frame_timeline is not None:
            value = self._frame_timeline.time_for_frame(frame_index)
            if value is not None:
                return value
        source = self._source
        if source is not None:
            return int(fallback_video_frame_timeline(source).time_for_frame(frame_index) or 0)
        safe_fps = fps if fps and 0.1 <= fps <= 480.0 else 30.0
        return max(0, round(int(frame_index) * 1_000_000 / safe_fps))

    def _decoded_frame_time_us(self, frame: DecodedVideoFrame) -> int | None:
        if frame.presentation_time_us is not None:
            return int(frame.presentation_time_us)
        return self._frame_time_us(frame.frame_index)

    def _stop_playback(self) -> None:
        self._is_playing = False
        self._playback_last_tick_at = None
        self._playback_frame_credit = 0.0
        self._timer.stop()
        self._stop_stream_worker()

    def shutdown(self) -> bool:
        self._load_request_id += 1
        self._generation += 1
        self._play_after_seek = False
        self._pending_step_target = None
        with self._seek_worker_lock:
            self._pending_seek_spec = None
        with self._decode_intent_lock:
            self._active_seek_intent = None
        self._stop_playback()
        self._clear_thumbnail_cache()
        self._source = None
        self._source_reuse_scope = None
        self._last_presentation = None
        self._decoder.cancel()
        return True
