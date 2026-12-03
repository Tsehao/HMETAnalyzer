from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Mapping, Optional


class PlaybackState(StrEnum):
    EMPTY = "empty"
    LOADING = "loading"
    READY = "ready"
    PLAYING = "playing"
    PAUSED = "paused"
    SEEKING = "seeking"
    ENDED = "ended"
    ERROR = "error"


@dataclass(frozen=True)
class RecordingVideoChoiceView:
    project_id: str
    recording_id: str
    display_label: str
    video_available: bool
    event_run_available: bool
    unavailable_reason: Optional[str] = None
    has_external_video: bool = False
    mapping_available: bool = False
    sync_transfer_available: bool = False


@dataclass(frozen=True)
class SourceIdentityVerificationView:
    project_id: str
    recording_id: str
    total_files: int
    total_bytes: int
    source_hash_sha256: str
    media_files_verified: int
    copied_files_verified: int


@dataclass(frozen=True)
class EventSourceOptionView:
    """One event identity that can be pinned by Sync mapping/save.

    ``event_run`` is a completed local EventService run.  The vendor-native
    option is source-local and therefore deliberately has no ``event_run_id``;
    its immutable lineage is recorded in the transfer/source manifest.
    """

    source_id: str
    source_kind: str
    display_label: str
    event_run_id: Optional[str] = None
    total_events: int = 0
    algorithm_id: str = ""
    created_at_utc: str = ""
    provenance: Optional[str] = None
    available: bool = True
    unavailable_reason: Optional[str] = None


@dataclass(frozen=True)
class SceneVideoDescriptorView:
    project_id: str
    recording_id: str
    display_label: str
    local_video_path: str
    file_name: str
    width_px: int
    height_px: int
    duration_us: int
    fps: float
    total_frames: int
    frame_index_base: int = 0
    video_sha256: str = ""
    video_available: bool = True
    unavailable_reason: Optional[str] = None
    # ``total_frames`` is usable for indexed annotation only when the source
    # reports an exact frame count.  Keep the provenance explicit so callers
    # do not silently fall back to duration * fps.
    frame_count_source: Optional[str] = None
    frame_count_exact: bool = False
    video_fingerprint_source: Optional[str] = None
    video_fingerprint_reliable: bool = False
    storage_mode: str = "copy_all"
    source_identity_status: str = "verified"
    # Stable recording-level analysis source identity.  Legacy callers omit
    # it and therefore retain the original Scene semantics.
    analysis_source_id: str = "original_scene"
    analysis_source_kind: str = "original_scene"
    # Immutable Sync provenance carried with the descriptor so downstream
    # controllers can pin the exact transfer/alignment/event projection
    # without parsing a manifest or deriving IDs from a path.
    transfer_run_id: Optional[str] = None
    event_run_id: Optional[str] = None
    alignment_id: Optional[str] = None
    event_projection_id: Optional[str] = None


@dataclass(frozen=True)
class SyncVideoPairView:
    """Read-only scene/action pair metadata used by the sync task.

    ``scene`` and ``action`` retain their own video frame origins and media
    fingerprints.  The pair is not assumed to be aligned until an
    :class:`AlignmentResultView` is explicitly returned by the backend.
    """

    project_id: str
    recording_id: str
    scene: SceneVideoDescriptorView
    action: SceneVideoDescriptorView | None
    availability: str = "unavailable"  # available, unavailable
    unavailable_reason: Optional[str] = None
    provenance: Optional[str] = None
    has_mapping: bool = False
    has_analysis_source: bool = False
    # "linked": the user chose the external video; "missing": that file is gone.
    external_video_link: str = "none"
    linked_file_name: Optional[str] = None


@dataclass(frozen=True)
class SyncAlignmentRequestView:
    """Immutable request for one background temporal-alignment task."""

    project_id: str
    recording_id: str
    method: str = "motion_dtw"
    sample_fps: float = 10.0
    feature_max_side: int = 320
    max_offset_sec: float = 30.0
    min_overlap_sec: float = 3.0
    dtw_warp_sec: float = 2.0
    dtw_step_penalty: float = 0.05
    initial_window_sec: float = 15.0
    enable_checkpoints: bool = True
    checkpoint_interval_sec: float = 120.0
    checkpoint_window_sec: float = 15.0
    min_motion_sigma: float = 2.0
    output_dir: Optional[str] = None
    recording_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class AlignmentResultView:
    """Stable, unit-explicit result shared by sync methods and consumers."""

    project_id: str
    recording_id: str
    method: str
    status: str
    scene_video: str
    action_video: str
    scene_fps: float
    action_fps: float
    scene_frame_count: int
    action_frame_count: int
    scene_duration_sec: float
    action_duration_sec: float
    sample_fps: float
    direction: str
    coarse_lag_sec: Optional[float]
    coarse_correlation: Optional[float]
    coarse_peak_margin: Optional[float]
    dtw_mean_cost: Optional[float]
    dtw_path_length: int
    scene_path_coverage: Optional[float]
    action_path_coverage: Optional[float]
    action_time_per_scene_time: Optional[float]
    action_time_at_scene_zero_sec: Optional[float]
    action_frame_at_scene_zero: Optional[float]
    scene_time_at_action_zero_sec: Optional[float]
    scene_frame_at_action_zero: Optional[float]
    start_order: str
    fit_rmse_sec: Optional[float]
    fit_mad_sec: Optional[float]
    confidence: Optional[float]
    frame_index_base: int = 0
    time_unit: str = "sec"
    coordinate_space: str = "scene_time_to_action_time"
    output_dir: Optional[str] = None
    diagnostic_files: Mapping[str, str] = field(default_factory=dict)
    ambiguity_reason: str = ""
    notes: tuple[str, ...] = ()
    # Validated exact lookup populated by the V01 adapter only when the
    # selected alignment explicitly declares frame_sync_map. Older fixtures
    # and affine-only alignments keep the default None value.
    frame_sync_map: Mapping[int, tuple[int, float]] | None = None
    frame_sync_map_declared: bool = False
    frame_sync_map_error: Optional[str] = None
    # Scene spans (seconds) backed by motion matching; the rest of the map is estimated.
    frame_sync_supported_intervals: tuple[tuple[float, float], ...] = ()
    accepted: bool = False


class AlignmentBatchItemStatus(StrEnum):
    SUCCESS = "success"
    FAILED = "failed"
    CANCELLED = "cancelled"
    NOT_RUN = "not_run"


class AlignmentBatchStatus(StrEnum):
    SUCCESS = "success"
    PARTIAL = "partial"
    FAILED = "failed"
    CANCELLED = "cancelled"


@dataclass(frozen=True)
class AlignmentBatchItemResultView:
    """Receipt for one requested recording alignment."""

    recording_id: str
    status: AlignmentBatchItemStatus
    alignment: AlignmentResultView | None = None
    error_code: str | None = None
    error_title: str | None = None
    error_message: str | None = None
    suggested_action: str | None = None
    retryable: bool = False
    failed_phase: str | None = None
    source_identity: SourceIdentityVerificationView | None = None


@dataclass(frozen=True)
class AlignmentBatchResultView:
    """Frozen request scope and per-recording outcomes for Sync alignment."""

    project_id: str
    requested_recording_ids: tuple[str, ...]
    active_recording_id: str | None
    status: AlignmentBatchStatus
    items: tuple[AlignmentBatchItemResultView, ...]

    @property
    def success_count(self) -> int:
        return sum(item.status is AlignmentBatchItemStatus.SUCCESS for item in self.items)

    @property
    def failed_count(self) -> int:
        return sum(item.status is AlignmentBatchItemStatus.FAILED for item in self.items)

    @property
    def cancelled_count(self) -> int:
        return sum(item.status is AlignmentBatchItemStatus.CANCELLED for item in self.items)

    @property
    def not_run_count(self) -> int:
        return sum(item.status is AlignmentBatchItemStatus.NOT_RUN for item in self.items)



@dataclass(frozen=True)
class ExternalSyncStateView:
    availability: str = "unavailable"  # available, unconfigured, unavailable
    status: str = "Not configured"
    source_file: Optional[str] = None
    sync_method: Optional[str] = None
    time_offset_us: Optional[int] = None
    qa_status: Optional[str] = None
    alignment_error_ms: Optional[float] = None
    matched_landmarks: Optional[str] = None
    drift_percent: Optional[float] = None
    last_updated: Optional[str] = None
    source_time_at_frame: Optional[str] = None
    provenance: Optional[str] = None



@dataclass(frozen=True)
class FrameOverlaySampleView:
    frame_index: int
    frame_time_us: Optional[int]
    sample_id: Optional[int]
    gaze_x: Optional[float]
    gaze_y: Optional[float]
    gaze_valid: bool
    coordinate_space: Optional[str]
    position_unit: Optional[str]
    event_type: Optional[str]
    event_index: Optional[int]
    candidate_available: bool = False
    mapping_valid: Optional[bool] = None
    frame_time_source: Optional[str] = None
    frame_time_available: bool = False
    # Mapping provenance is optional for the original-scene overlay and is
    # populated for external-camera transfer samples.  Keeping it on the
    # presentation DTO lets review UI show low-confidence candidates without
    # filtering them out.
    mapping_confidence: Optional[float] = None
    confidence_level: str = "UNAVAILABLE"
    mapping_reason: Optional[str] = None
    manual_review_required: bool = False
    evidence_backed: bool = False
    is_synthetic: bool = False
    display_only: bool = False
    exclude_from_statistics: bool = False
    source_sample_ids: tuple[int, ...] = ()
    display_method: Optional[str] = None
    event_id: Optional[str] = None
    transfer_fixation_id: Optional[str] = None


@dataclass(frozen=True)
class FrameTimelineEntryView:
    frame_index: int
    frame_time_us: Optional[int]
    frame_time_source: Optional[str] = None
    frame_time_available: bool = False


@dataclass(frozen=True)
class FrameOverlayWindowView:
    project_id: str
    recording_id: str
    event_run_id: Optional[str]
    start_frame_index: int
    end_frame_index: int
    timeline: tuple[FrameTimelineEntryView, ...]
    samples: tuple[FrameOverlaySampleView, ...]


@dataclass(frozen=True)
class SyncPreviewSettingsView:
    external_camera_enabled: bool = False
    gaze_overlay_enabled: bool = True
    gaze_trail_enabled: bool = True
    invalid_samples_enabled: bool = False
    event_overlay_enabled: bool = True
    trail_duration_ms: int = 250
    selected_event_run_id: Optional[str] = None
    selected_event_source_kind: Optional[str] = None
    selected_event_source_id: Optional[str] = None
    # These controls are persisted as part of the sync-page contract and are
    # consumed by the V2 transfer service.  Preview overlay/trail settings
    # remain presentation-only and must not be confused with mapping inputs.
    mapping_phase: str = "p0"
    # Cross-fixation keyframe reuse is the recommended default (fastest).
    mapping_mode: str = "cross_fixation_keyframe_mast3r"
    mapping_output_profile: str = "preview"
    enable_cotracker: bool = False
    local_homography_ransac_threshold_norm: float = 0.025
    mast3r_input_size: int = 384
    mast3r_precision: str = "fp16"


@dataclass(frozen=True)
class DecodedVideoFrame:
    generation: int
    frame_index: int
    width_px: int
    height_px: int
    bytes_per_line: int
    bgra_bytes: bytes
    # Preview decoders may reduce the raster sent to the UI while retaining
    # the source geometry needed to normalize gaze coordinates correctly.
    # Keep these optional so existing decoders/tests remain source-compatible.
    source_width_px: int = 0
    source_height_px: int = 0
    # Presentation time is media-relative and normalized to the first video
    # frame.  ``None`` means the active decoder could not supply a source
    # timeline; callers may then use their explicitly marked CFR fallback.
    presentation_time_us: Optional[int] = None
    presentation_time_source: Optional[str] = None


@dataclass(frozen=True)
class FramePresentationView:
    frame: DecodedVideoFrame
    frame_time_us: int
    primary_sample: Optional[FrameOverlaySampleView]
    trail_samples: tuple[FrameOverlaySampleView, ...]


@dataclass(frozen=True)
class GazeTransferRequestView:
    """Request for the spatial gaze-transfer pipeline.

    Temporal alignment is deliberately passed as a complete result instead of
    a bare offset.  This keeps the local camera-transfer task from silently
    falling back to the old fixed-offset MVP implementation.
    """

    project_id: str
    recording_id: str
    alignment: AlignmentResultView
    output_dir: Optional[str] = None
    method: str = "mast3r_local_affine_knn_cotracker"
    model_root: Optional[str] = None
    # New runs retain their result table without generating video or debug
    # frame artifacts; callers can explicitly request either output.
    device: str = "auto"
    enable_cotracker: bool = False
    render_videos: bool = False
    save_debug_frames: bool = False
    mapping_phase: str = "p0"
    # Cross-fixation keyframe reuse is the recommended default (fastest).
    mapping_mode: str = "cross_fixation_keyframe_mast3r"
    mapping_output_profile: str = "preview"
    local_homography_ransac_threshold_norm: float = 0.025
    mast3r_input_size: int = 384
    mast3r_precision: str = "fp16"
    event_run_id: Optional[str] = None
    event_source_kind: Optional[str] = None
    event_source_id: Optional[str] = None


@dataclass(frozen=True)
class ExternalAnalysisSourceDescriptorView:
    """All immutable inputs pinned by the external-source Save action."""

    project_id: str
    recording_id: str
    parent_source_id: str
    alignment_id: str
    transfer_run_id: str
    action_video_path: str
    event_run_id: Optional[str] = None
    event_source_kind: Optional[str] = None
    event_source_id: Optional[str] = None
    action_video_sha256: str = ""
    transfer_output_dir: str = ""
    alignment_snapshot_path: str = ""
    action_pts_frame_map_path: str = ""
    action_width_px: int = 0
    action_height_px: int = 0
    action_fps: float = 0.0
    action_frame_index_base: int = 0


@dataclass(frozen=True)
class GazeTransferSampleView:
    """One validated scene-to-action gaze transfer sample."""

    scene_frame_index: Optional[int]
    action_frame_index: int
    scene_time_us: Optional[int]
    action_time_us: Optional[int]
    gaze_x: Optional[float]
    gaze_y: Optional[float]
    gaze_valid: bool
    event_type: str = "fixation"
    candidate_available: bool = False
    mapping_valid: Optional[bool] = None
    method: str = "invalid"
    match_confidence: Optional[float] = None
    track_confidence: Optional[float] = None
    mapping_confidence: Optional[float] = None
    confidence_level: str = "UNAVAILABLE"
    manual_review_required: bool = False
    evidence_backed: bool = False
    mapping_reason: Optional[str] = None
    rejection_reason: Optional[str] = None
    sample_id: Optional[int] = None
    event_id: Optional[str] = None
    transfer_fixation_id: Optional[str] = None
    is_synthetic: bool = False
    display_only: bool = False
    exclude_from_statistics: bool = False
    source_sample_ids: tuple[int, ...] = ()
    display_method: Optional[str] = None
    display_time_us: Optional[int] = None


@dataclass(frozen=True)
class GazeTransferResultView:
    """Structured result/state for optional external gaze rendering.

    ``external_gaze_available`` is true only after a completed transfer with
    at least one valid sample.  A missing MASt3R/CoTracker runtime is exposed
    as ``status='unavailable'`` and never converted into a centered marker.
    """

    project_id: str
    recording_id: str
    status: str
    alignment_accepted: bool
    external_gaze_available: bool
    method: str = "mast3r_local_affine_knn_cotracker"
    model_version: Optional[str] = None
    valid_sample_count: int = 0
    total_sample_count: int = 0
    output_dir: Optional[str] = None
    result_csv: Optional[str] = None
    transfer_run_id: Optional[str] = None
    source_id: Optional[str] = None
    source_ready: bool = False
    manifest_path: Optional[str] = None
    fixation_transfer_csv: Optional[str] = None
    event_time_projection_csv: Optional[str] = None
    event_run_id: Optional[str] = None
    event_source_kind: Optional[str] = None
    event_source_id: Optional[str] = None
    event_projection_id: Optional[str] = None
    alignment_id: Optional[str] = None
    unavailable_reason: Optional[str] = None
    provenance: Optional[str] = None
    notes: tuple[str, ...] = ()
    fixation_display_points_csv: Optional[str] = None
    display_export_video: Optional[str] = None
    display_export_error: Optional[str] = None
    samples: tuple[GazeTransferSampleView, ...] = ()
