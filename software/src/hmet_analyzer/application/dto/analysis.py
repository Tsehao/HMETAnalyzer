"""Analysis workspace DTOs, enums, and provenance tracking models."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from hmet_analyzer.application.dto.common import CapabilityState
from hmet_analyzer.application.errors import UserError


class StepState(StrEnum):
    """Analysis step state for secondary tab bookmarks."""

    NOT_CONFIGURED = "not_configured"
    READY = "ready"
    RUNNING = "running"
    COMPLETED = "completed"
    STALE = "stale"
    NEEDS_ATTENTION = "needs_attention"


class EventSourceMode(StrEnum):
    """Event generation source mode: recalculate with algorithm vs native device events."""

    RECOMPUTE = "recompute"
    DEVICE_NATIVE = "device_native"


# A non-persisted selector identity used by the UI/review adapter for the
# recording's original vendor event stream.  Native events may be available in
# the imported gaze table before a materialized event run has been created.
NATIVE_EVENT_RUN_ID = "__device_native__"


class ProcessingScopeMode(StrEnum):
    SELECTED = "SELECTED"


@dataclass(frozen=True)
class ProcessingScope:
    mode: ProcessingScopeMode = ProcessingScopeMode.SELECTED
    recording_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class RecordingEligibilityView:
    recording_id: str
    subject_id: str
    is_ready: bool
    gaze_available: bool
    video_duration_str: str = "00:00:00"
    sampling_rate_hz: float = 0.0
    gaze_valid_percent: float = 0.0
    invalid_samples_percent: float = 0.0
    status_reason: str = ""


@dataclass(frozen=True)
class RecordingResultRowView:
    subject_id: str
    recording_id: str
    duration_str: str
    fixations_count: int
    saccades_count: int
    mean_fix_dur_ms: float
    invalid_percent: float
    status: str = "Completed"
    warning_reason: str = ""
    event_run_id: str = ""


@dataclass(frozen=True)
class GroupQASummaryView:
    batch_run_id: str
    created_at_utc: str
    total_recordings: int
    completed_count: int
    warning_count: int
    failed_count: int
    median_fixations: float | None
    fixations_range: tuple[int, int] | None
    fixations_bins: tuple[int, ...]
    median_fix_dur: float | None
    fix_dur_range: tuple[int, int] | None
    fix_dur_bins: tuple[int, ...]
    median_saccades: float | None
    saccades_range: tuple[int, int] | None
    saccades_bins: tuple[int, ...]
    median_invalid_pct: float | None
    invalid_range: tuple[float, float] | None
    invalid_bins: tuple[int, ...]
    recordings_needing_review: tuple[RecordingResultRowView, ...] = ()
    recordings: tuple[RecordingResultRowView, ...] = ()
    latest_event_run: EventRunDetailView | None = None
    is_ready_for_analysis: bool = False
    gatekeeping_reason: str | None = None
    metric_unavailable_reasons: dict[str, str] = field(default_factory=dict)



@dataclass(frozen=True)
class ProvenanceView:
    """Provenance traceability metadata for algorithms and models."""

    project_id: str
    recording_id: str
    run_id: str | None
    algorithm_or_model: str
    version: str
    config_hash: str | None
    capability: CapabilityState


@dataclass(frozen=True)
class DetectorDescriptorView:
    """GUI view model for an event detector algorithm."""

    algorithm_id: str
    display_name: str
    version: str
    supported_event_types: tuple[str, ...]
    enabled: bool
    parameter_schema: dict[str, Any] = field(default_factory=dict)
    detector_kind: str = "algorithm"
    requires_columns: tuple[str, ...] = ()
    availability: str = "available"
    unavailable_reason: str | None = None


@dataclass(frozen=True)
class EventDetectionRequestView:
    """Request payload for starting event detection."""

    project_id: str
    recording_id: str
    algorithm_id: str
    parameters: dict[str, Any] = field(default_factory=dict)
    source_mode: EventSourceMode = EventSourceMode.RECOMPUTE
    input_data_kind: str = "canonical_raw"
    input_preprocess_run_id: str | None = None


@dataclass(frozen=True)
class EventValidationView:
    valid: bool
    issues: tuple[UserError, ...] = ()


@dataclass(frozen=True)
class EventRunDetailView:
    """GUI summary view of an executed event detection run."""

    event_run_id: str
    algorithm_id: str
    created_at_utc: str
    total_events: int
    provenance: ProvenanceView
    status: str = "completed"
    input_data_kind: str = "canonical_raw"
    input_preprocess_run_id: str | None = None


@dataclass(frozen=True)
class PreprocessingParameterView:
    """GUI description of one tunable parameter of a preprocessing method."""

    name: str
    label: str
    kind: str  # "int" | "float"
    unit: str | None = None
    default: float | int | None = None
    minimum: float | None = None
    maximum: float | None = None
    required: bool = False
    description: str = ""


@dataclass(frozen=True)
class PreprocessingMethodView:
    """GUI description of one registered preprocessing method (from the Core catalogue)."""

    stage: str  # "validity" | "smoothing" | "interpolation"
    method_id: str
    display_name: str
    description: str = ""
    parameters: tuple[PreprocessingParameterView, ...] = ()
    available: bool = True
    unavailable_reason: str | None = None


@dataclass(frozen=True)
class PreprocessingConfigView:
    """GUI view model for data preprocessing parameters.

    ``smoothing_params`` / ``interpolation_params`` carry method parameter values
    keyed by the Core config field name (e.g. ``window_ms``, ``max_gap_ms``).
    When a key is absent the legacy scalar field (``smoothing_window_ms`` /
    ``interpolation_max_gap_ms``) is used, so views created before the registry
    existed keep their meaning.
    """

    validity_filter_enabled: bool = True
    validity_filter_method: str = "gaze_valid"
    smoothing_enabled: bool = False
    smoothing_filter: str = "moving_average"
    smoothing_window_ms: int = 20
    interpolation_enabled: bool = False
    interpolation_method: str = "linear"
    interpolation_max_gap_ms: int = 100
    smoothing_params: dict[str, float | int] = field(default_factory=dict)
    interpolation_params: dict[str, float | int] = field(default_factory=dict)
    exclude_blinks: bool = False
    blink_padding_ms: int = 0
    exclude_out_of_frame: bool = False

    def __hash__(self) -> int:
        # The frozen dataclass hash would fail on the dict fields; hash the
        # parameter mappings as sorted item tuples instead.
        return hash((
            self.validity_filter_enabled,
            self.validity_filter_method,
            self.smoothing_enabled,
            self.smoothing_filter,
            self.smoothing_window_ms,
            self.interpolation_enabled,
            self.interpolation_method,
            self.interpolation_max_gap_ms,
            tuple(sorted(self.smoothing_params.items())),
            tuple(sorted(self.interpolation_params.items())),
            self.exclude_blinks,
            self.blink_padding_ms,
            self.exclude_out_of_frame,
        ))


@dataclass(frozen=True)
class PreprocessingRunSummaryView:
    """Summary view model for a completed preprocessing run."""

    preprocess_run_id: str
    status: str
    created_at_utc: str
    config_sha256: str
    processed_rows: int
    excluded_rows: int
    reconstructed_rows: int


@dataclass(frozen=True)
class InputStatusView:
    """Detailed status metadata for input gaze data (raw or preprocessed)."""

    data_kind: str
    row_count: int
    duration_s: float
    time_unit: str
    is_stale: bool
    schema_version: str
    scene_resolution_px: tuple[int, int] | None = None
    processed_rows: int | None = None
    excluded_rows: int | None = None
    reconstructed_rows: int | None = None
    preprocess_run_id: str | None = None


@dataclass(frozen=True)
class EventOutputOptions:
    """Output options for event detection artifact export."""

    fixations_csv: bool = False
    fixations_json: bool = False
    saccades_csv: bool = False
    blinks_csv: bool = False
    gaze_labeled_parquet: bool = False
    vendor_events_csv: bool = False
    summary_pdf: bool = False


@dataclass(frozen=True)
class ExportEventArtifactsCommand:
    """Command payload for exporting event detection artifacts."""

    project_id: str
    recording_id: str
    event_run_id: str
    output_dir: str
    options: EventOutputOptions = field(default_factory=EventOutputOptions)


@dataclass(frozen=True)
class ExportReceipt:
    """Receipt returned after artifact export completion."""

    event_run_id: str
    exported_files: tuple[str, ...]
    output_dir: str
    created_at_utc: str


@dataclass(frozen=True)
class EventExtractionCommand:
    """Frozen command payload for triggering analysis pipeline."""

    project_id: str
    recording_id: str
    source_mode: EventSourceMode
    detector_id: str
    parameters: dict[str, Any] = field(default_factory=dict)
    preprocessing_config: PreprocessingConfigView = field(default_factory=PreprocessingConfigView)
    preprocessing_run_id: str | None = None
    output_options: EventOutputOptions = field(default_factory=EventOutputOptions)
    processing_scope: ProcessingScope = field(default_factory=ProcessingScope)


@dataclass(frozen=True)
class AnalysisPipelineReceipt:
    """Receipt summary returned upon successful completion of an analysis pipeline execution."""

    project_id: str
    recording_id: str
    preprocess_run_id: str | None
    event_run_id: str
    event_detail: EventRunDetailView
    source_mode: EventSourceMode
    total_events: int


@dataclass(frozen=True)
class SamplePointView:
    """Structured gaze sample point within a timeline preview window."""

    sample_id: int
    t_session_us: int
    gaze_x_px: float | None
    gaze_y_px: float | None
    is_valid: bool
    event_type: str | None = None
    event_id: str | None = None


@dataclass(frozen=True)
class EventSpanView:
    """Structured event interval within a timeline preview window."""

    event_id: str
    event_type: str
    start_us: int
    end_us: int
    duration_ms: float
    confidence: float | None = None


@dataclass(frozen=True)
class EventTimelineWindow:
    """Structured window data for detection preview and QA charts."""

    project_id: str
    recording_id: str
    event_run_id: str
    start_us: int
    end_us: int
    time_origin: str
    time_unit: str
    sample_points: tuple[SamplePointView, ...]
    events: tuple[EventSpanView, ...]
    sample_points_total: int = 0
    sample_points_returned: int = 0
    sampling_strategy: str = "uniform_stratified"
    input_data_kind: str = "canonical_raw"
    input_preprocess_run_id: str | None = None


@dataclass(frozen=True)
class EventQualityMetricView:
    """One QA metric with explicit availability."""

    metric_name: str
    display_name: str
    value: float | None
    unit: str | None
    denominator: int | None
    source: str
    available: bool
    unavailable_reason: str | None = None


@dataclass(frozen=True)
class EventQASummaryView:
    """GUI summary of a completed event run's QA metrics."""

    project_id: str
    recording_id: str
    event_run_id: str
    algorithm_id: str
    algorithm_version: str
    input_data_kind: str
    input_preprocess_run_id: str | None
    time_origin: str
    time_unit: str
    total_events: int
    event_counts: dict[str, int]
    duration_summary_ms: dict[str, float]
    quality_metrics: tuple[EventQualityMetricView, ...]
    data_availability: dict[str, object]
    fixation_durations_ms: tuple[float, ...] = ()
    saccade_durations_ms: tuple[float, ...] = ()
    saccade_amplitudes_deg: tuple[float, ...] = ()
    saccade_peak_velocities_deg_s: tuple[float, ...] = ()
    saccade_amplitudes: tuple[float, ...] = ()
    saccade_amplitude_unit: str | None = None
    saccade_peak_velocities: tuple[float, ...] = ()
    saccade_peak_velocity_unit: str | None = None
    # Keys: excluded, interpolated and, for newer runs, smoothed.
    preprocessing_counts: dict[str, int] | None = None


@dataclass(frozen=True)
class EventArtifactAvailabilityItemView:
    """Availability of a single export artifact for a selected run."""

    artifact_type: str
    display_name: str
    available: bool
    reason: str | None = None
    record_count: int | None = None


@dataclass(frozen=True)
class EventArtifactAvailabilityView:
    """Availability of all export artifacts for a selected run."""

    project_id: str
    recording_id: str
    event_run_id: str
    items: tuple[EventArtifactAvailabilityItemView, ...]


@dataclass(frozen=True)
class DiagnosticLogEntryView:
    """Structured diagnostic event log entry."""

    created_at_utc: str
    task_id: str
    run_id: str | None
    stage: str
    level: str
    message_code: str
    message: str


@dataclass(frozen=True)
class RunNoteView:
    """User note attached to a specific run or recording."""

    note_id: str
    project_id: str
    recording_id: str
    run_id: str | None
    text: str
    updated_at_utc: str

@dataclass(frozen=True)
class RecordingEventRunResultView:
    """Outcome of a single recording within a batch."""
    recording_id: str
    status: str  # "RUNNING", "COMPLETED", "WARNING", "FAILED", "CANCELLED", "PENDING"
    error_code: str | None = None
    error_message: str | None = None
    event_run_id: str | None = None
    start_time_utc: str | None = None
    end_time_utc: str | None = None


@dataclass(frozen=True)
class BatchEventRunView:
    """Project-level batch execution record."""
    batch_run_id: str
    project_id: str
    command_hash: str
    detector_id: str
    parameters: dict
    preprocessing_config: PreprocessingConfigView
    source_mode: str
    start_time_utc: str
    end_time_utc: str | None
    status: str  # "RUNNING", "COMPLETED", "COMPLETED_WITH_ISSUES", "FAILED", "CANCELLED"
    recording_results: list[RecordingEventRunResultView]
