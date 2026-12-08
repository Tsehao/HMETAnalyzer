from __future__ import annotations

from datetime import datetime
from typing import Any, List, Literal, Optional, TypeVar, Union
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from headgaze_v01.domain.enums import JobStatus, PackageStatus, Severity
from headgaze_v01.domain.validation import validate_utc_datetime

T = TypeVar("T")

class BaseDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")
    api_version: Literal["v1"] = "v1"

class CreateProjectRequest(BaseDTO):
    project_name: str
    project_slug: Optional[str] = None
    description: Optional[str] = None

class GetProjectRequest(BaseDTO):
    project_id: str

class ListProjectsRequest(BaseDTO):
    limit: int = Field(50, ge=1, le=500)
    offset: int = Field(0, ge=0)


class MoveProjectRequest(BaseDTO):
    """Move one complete project package to another workspace root."""

    project_id: str
    destination_workspace_root: str


class ProjectEditRequest(BaseDTO):
    """Immutable request describing one project edit operation."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    project_id: str
    name: str
    description: str = ""
    destination_workspace_root: str


class MoveProjectReceipt(BaseDTO):
    """Location receipt returned only after a project package has moved."""

    project_id: str
    old_workspace_root: str
    new_workspace_root: str


class ProjectSummary(BaseDTO):
    project_id: str
    name: str
    slug: str
    description: Optional[str] = None
    created_at_utc: datetime
    recording_count: int
    last_active_recording_id: Optional[str] = None

    @field_validator("created_at_utc", mode="before")
    @classmethod
    def validate_utc_datetime(cls, v: datetime | str) -> datetime:
        return validate_utc_datetime(v)

class ProjectListResponse(BaseDTO):
    projects: list[ProjectSummary]
    total_count: int

class InspectSourceRequest(BaseDTO):
    source_dir: str
    adapter_id: Optional[str] = None
    hash_mode: str = "quick"


class QuickInspectSourceFilesRequest(BaseDTO):
    """Read-only filename inventory for one device recording folder."""

    source_dir: str
    adapter_id: str = "sol_glasses"


class QuickSourceFileInspection(BaseDTO):
    """Fast file-level result; no CSV or media contents are parsed."""

    adapter_id: str
    source_dir: str
    required_found: list[str]
    required_missing: list[str]
    optional_found: list[str]
    optional_missing: list[str]
    unreadable_files: list[str]
    import_eligible: bool
    has_warnings: bool
    # Optional data found under the device's usual names: role -> file name
    # (gps, imu, markers, external_video). Others can be bound after import.
    streams_found: dict[str, str] = Field(default_factory=dict)

class SourceFileInspection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    relative_path: str
    size_bytes: int
    exists: bool
    file_kind: str

class InspectionIssueDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str
    severity: Severity
    message: str
    params: dict[str, str] = Field(default_factory=dict)

class SourceInspection(BaseDTO):
    adapter_id: str
    adapter_version: str
    matched: bool
    confidence: float = Field(..., ge=0.0, le=1.0)
    files: list[SourceFileInspection]
    gaze_rows_estimated: Optional[int] = None
    scene_duration_s: Optional[float] = None
    scene_width: Optional[int] = None
    scene_height: Optional[int] = None
    blocking_issues: list[InspectionIssueDTO] = Field(default_factory=list)
    warnings: list[InspectionIssueDTO] = Field(default_factory=list)
    ignored_pii_fields: list[str] = Field(default_factory=list)

class StartImportRequest(BaseDTO):
    project_id: str
    source_dir: str
    adapter_id: Optional[str] = None
    recording_label: Optional[str] = None
    participant_label: Optional[str] = None
    duplicate_policy: str = "keep_all_occurrence_index"
    frame_mapping_policy: str = "video_timestamp_primary"
    # Existing clients retain their historical snapshot behavior unless they
    # explicitly opt into the versioned raw-media link contract.
    storage_mode: Literal["copy_all", "relative_link"] = "copy_all"


class ImportStoragePreflightRequest(BaseDTO):
    """Check destination storage requirements before a project is created."""

    source_dir: str
    storage_mode: Literal["copy_all", "relative_link"] = "copy_all"


class ImportStoragePreflightResponse(BaseDTO):
    storage_mode: Literal["copy_all", "relative_link"]
    ready: bool = True

class ProgressEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    job_id: str
    stage: str
    completed_units: int = Field(..., ge=0)
    total_units: Optional[int] = Field(None, ge=0)
    unit: str
    percent: float = Field(..., ge=0.0, le=100.0)
    message_code: str
    message_params: dict[str, Any] = Field(default_factory=dict)
    severity: Severity = Severity.INFO

class JobSummary(BaseDTO):
    job_id: str
    status: JobStatus
    project_id: str
    recording_id: Optional[str] = None
    started_at_utc: datetime
    completed_at_utc: Optional[datetime] = None
    error_code: Optional[str] = None
    error_message: Optional[str] = None

    @field_validator("started_at_utc", "completed_at_utc", mode="before")
    @classmethod
    def validate_utc_datetime(cls, v: datetime | str | None) -> datetime | None:
        if v is None:
            return None
        return validate_utc_datetime(v)

class EventDetectionJobSummary(JobSummary):
    event_run_id: Optional[str] = None

    @model_validator(mode="after")
    def validate_event_run_id(self) -> "EventDetectionJobSummary":
        if self.status == JobStatus.SUCCEEDED and not self.event_run_id:
            raise ValueError("Succeeded event detection must return event_run_id")
        if self.status != JobStatus.SUCCEEDED and self.event_run_id is not None:
            raise ValueError("Non-succeeded event detection cannot return event_run_id")
        return self

class GetRecordingRequest(BaseDTO):
    project_id: str
    recording_id: str

class RecordingDetail(BaseDTO):
    project_id: str
    recording_id: str
    participant_id: Optional[str] = None
    status: PackageStatus
    adapter_id: str
    created_at_utc: datetime
    gaze_rows_total: int
    scene_frames_total: Optional[int] = None
    data_version: Optional[str] = None
    # Total size of the persisted recording package, including imported and
    # derived files.  The value is calculated by the data service rather than
    # persisted in the recording manifest so it stays current after analysis.
    size_bytes: int = Field(0, ge=0)

    @field_validator("created_at_utc", mode="before")
    @classmethod
    def validate_utc_datetime(cls, v: datetime | str) -> datetime:
        return validate_utc_datetime(v)

class ListRecordingsRequest(BaseDTO):
    project_id: str
    # ``None`` returns every recording in one scan; each page scans them all again.
    limit: Optional[int] = Field(50, ge=1, le=5000)
    offset: int = Field(0, ge=0)

class RecordingListResponse(BaseDTO):
    recordings: list[RecordingDetail]
    total_count: int

class GetGazePageRequest(BaseDTO):
    project_id: str
    recording_id: str
    columns: Optional[list[str]] = None
    start_sample_id: int = Field(0, ge=0)
    limit: int = Field(100, ge=1, le=5000)

class GazePageResponse(BaseDTO):
    project_id: str
    recording_id: str
    sample_id_start: int
    sample_id_end: int
    total_rows_returned: int
    next_cursor: Optional[int] = None
    columns: list[str]
    rows: list[dict[str, Any]]

class GetGazeWindowPageRequest(BaseDTO):
    """Read one bounded page from an exact session-time gaze window."""

    project_id: str
    recording_id: str
    start_us: int
    end_us: int
    columns: Optional[list[str]] = None
    offset: int = Field(0, ge=0, description="0-based cursor among rows matching the time window")
    limit: int = Field(100, ge=1, le=5000)

    @model_validator(mode="after")
    def validate_window(self) -> "GetGazeWindowPageRequest":
        if self.end_us < self.start_us:
            raise ValueError("end_us must be greater than or equal to start_us")
        return self

class GazeWindowPageResponse(BaseDTO):
    project_id: str
    recording_id: str
    start_us: int
    end_us: int
    offset: int
    total_rows_returned: int
    next_cursor: Optional[int] = None
    columns: list[str]
    rows: list[dict[str, Any]]

class GazeBatchRequest(BaseDTO):
    project_id: str
    recording_id: str
    columns: Optional[list[str]] = None
    batch_size: int = Field(10000, ge=1, le=100000)
    batch_index: int = Field(0, ge=0, description="0-based batch index for cursor-style pagination")

class GazeBatchResponse(BaseDTO):
    project_id: str
    recording_id: str
    batch_index: int
    rows_in_batch: int
    columns: list[str]
    rows: list[dict[str, Any]]

class GetGazeSchemaRequest(BaseDTO):
    project_id: str
    recording_id: str

class GazeSchemaSummaryDTO(BaseDTO):
    schema_version: str
    total_fields: int
    field_names: list[str]

class GetImportReportRequest(BaseDTO):
    project_id: str
    recording_id: str

class ImportReport(BaseDTO):
    project_id: str
    recording_id: str
    import_run_id: str
    passed: bool
    status: PackageStatus
    gaze_rows_total: int
    scene_frames_total: Optional[int] = None
    scene_width_px: Optional[int] = None
    scene_height_px: Optional[int] = None
    dimension_source: Optional[str] = None
    frame_index_base: int = 0
    warnings: list[str] = Field(default_factory=list)
    summary_message: str

# Statistics Analysis contracts.  The application service owns the richer
# domain models; these request envelopes keep the public Engine boundary
# versioned and JSON-safe for future non-Qt clients.
class SaveStatisticsDatasetRecipeRequest(BaseDTO):
    recipe: dict[str, Any]


class ValidateStatisticsDatasetRecipeRequest(BaseDTO):
    recipe: dict[str, Any]


class MaterializeStatisticsDatasetRequest(BaseDTO):
    recipe: dict[str, Any]
    validation_id: str


# Dataset-only Page9 contracts.  The legacy envelopes above remain available
# for clients that still use the old result-bundle API; these names make the
# new boundary explicit and prevent a result/inference request from being
# mistaken for dataset construction.
class SaveAnalysisDatasetRecipeRequest(BaseDTO):
    schema_version: Literal["analysis-dataset/v2", "analysis-dataset/v3"] = "analysis-dataset/v2"
    recipe: dict[str, Any]


class ValidateAnalysisDatasetRecipeRequest(BaseDTO):
    schema_version: Literal["analysis-dataset/v2", "analysis-dataset/v3"] = "analysis-dataset/v2"
    recipe: dict[str, Any]


class MaterializeAnalysisDatasetRequest(BaseDTO):
    schema_version: Literal["analysis-dataset/v2", "analysis-dataset/v3"] = "analysis-dataset/v2"
    recipe: dict[str, Any]
    validation_id: str


class GetAnalysisDatasetRecipeRequest(BaseDTO):
    """Load one immutable Page9 recipe revision without exposing file paths."""

    schema_version: Literal["analysis-dataset/v2", "analysis-dataset/v3"] = "analysis-dataset/v2"
    project_id: str
    recipe_id: str
    revision_id: str


class ListAnalysisDatasetRecipesRequest(BaseDTO):
    """List saved recipe revisions for Page9 reopen."""

    schema_version: Literal["analysis-dataset/v2", "analysis-dataset/v3"] = "analysis-dataset/v2"
    project_id: str
    limit: int = Field(50, ge=1, le=500)
    offset: int = Field(0, ge=0)


class GetAnalysisDatasetSummaryRequest(BaseDTO):
    schema_version: Literal["analysis-dataset/v2", "analysis-dataset/v3"] = "analysis-dataset/v2"
    project_id: str
    dataset_id: str


class GetAnalysisDatasetReadinessRequest(BaseDTO):
    """Read-only Page9 shape/QC readiness request."""

    schema_version: Literal["analysis-dataset/v2", "analysis-dataset/v3"] = "analysis-dataset/v2"
    project_id: str
    dataset_id: str


class ListAnalysisDatasetSummariesRequest(BaseDTO):
    schema_version: Literal["analysis-dataset/v2", "analysis-dataset/v3"] = "analysis-dataset/v2"
    project_id: str
    limit: int = Field(50, ge=1, le=500)
    offset: int = Field(0, ge=0)


class GetAnalysisDatasetExportReceiptRequest(BaseDTO):
    """Load one persisted receipt for a dataset-only export bundle."""

    schema_version: Literal["analysis-dataset/v2", "analysis-dataset/v3"] = "analysis-dataset/v2"
    project_id: str
    export_id: str


class ListAnalysisDatasetExportReceiptsRequest(BaseDTO):
    """List immutable export receipts recorded for one project."""

    schema_version: Literal["analysis-dataset/v2", "analysis-dataset/v3"] = "analysis-dataset/v2"
    project_id: str
    dataset_id: Optional[str] = None
    limit: int = Field(50, ge=1, le=500)
    offset: int = Field(0, ge=0)


class GetAnalysisDatasetPreviewRequest(BaseDTO):
    schema_version: Literal["analysis-dataset/v2", "analysis-dataset/v3"] = "analysis-dataset/v2"
    project_id: str
    dataset_id: str
    offset: int = Field(0, ge=0)
    limit: int = Field(100, ge=1, le=1000)
    columns: Optional[list[str]] = None
    # Empty keeps the historical artifact preview; "recording_wide" requests the
    # shared recording-level projection (the same table the export describes).
    representation: str = ""


class ExportAnalysisDatasetRequest(BaseDTO):
    schema_version: Literal["analysis-dataset/v2", "analysis-dataset/v3"] = "analysis-dataset/v2"
    project_id: str
    dataset_id: str
    output_directory: str = Field(..., min_length=1)
    # Explicit researcher-facing layouts; ``long``/``wide`` remain accepted
    # aliases for clients written against the v2 contract.
    layout: Literal["long", "wide", "analysis_ready", "psychology_wide", "fully_long"] = "long"
    include_long: bool = True
    include_wide: bool = False
    include_dictionary: bool = True
    include_exclusions: bool = True
    include_readme: bool = True
    include_manifest: bool = True
    include_rtgct_bundle: bool = False
    missing_encoding: Literal["blank", "NA", "NaN"] = "blank"
    # Export state is explicit and independent from the immutable recipe.
    # ``layout`` remains the v2 compatibility spelling for representation.
    target_software: Optional[str] = None
    target: Optional[str] = None
    representation: Optional[Literal["analysis_ready", "psychology_wide", "fully_long"]] = None
    file_format: Optional[Literal["csv", "sav", "parquet"]] = None
    statistical_use: str = "descriptive"
    include_optional_script: bool = False
    project_name: Optional[str] = None
    profile: Optional[dict[str, Any]] = None


class ComputeStatisticsResultsRequest(BaseDTO):
    computation: dict[str, Any]


class ComputeGroupStatisticsResultsRequest(BaseDTO):
    computation: dict[str, Any]


class ExportStatisticsResultBundleRequest(BaseDTO):
    project_id: str
    dataset_id: str
    result_bundle_id: str
    output_directory: str = ""

class InputValidationReport(BaseDTO):
    valid: bool
    adapter_id: str
    issues: list[InspectionIssueDTO] = Field(default_factory=list)

class ValidateRecordingRequest(BaseDTO):
    project_id: str
    recording_id: str

class QCItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str
    severity: Severity
    blocking: bool
    scope: str
    observed: Any
    count: Optional[int] = None
    suggested_action: Optional[str] = None

class ValidationReport(BaseDTO):
    project_id: str
    recording_id: str
    passed: bool
    is_blocked: bool
    total_issues: int
    items: list[QCItem]

class GetLatestQCRunRequest(BaseDTO):
    project_id: str
    recording_id: str

class QCRunDetail(BaseDTO):
    """Persisted QC run provenance.

    ``data_version`` captures the recording content hash at QC time so a
    stale run can be detected when the underlying data has changed.
    """

    project_id: str
    recording_id: str
    qc_rule_version: str
    data_version: Optional[str] = None
    created_at_utc: datetime
    passed: bool
    is_blocked: bool
    total_issues: int

    @field_validator("created_at_utc", mode="before")
    @classmethod
    def validate_utc_datetime(cls, v: datetime | str) -> datetime:
        return validate_utc_datetime(v)

class ListDetectorsRequest(BaseDTO):
    project_id: Optional[str] = None
    recording_id: Optional[str] = None

class DetectorDescriptorDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")
    algorithm_id: str
    display_name: str
    version: str
    supported_event_types: list[str]
    enabled: bool
    parameter_schema: dict[str, Any] = Field(default_factory=dict)
    detector_kind: Literal["algorithm", "device_native_converter"] = "algorithm"
    requires_columns: tuple[str, ...] = Field(default_factory=tuple)
    availability: Literal["available", "unavailable"] = "available"
    unavailable_reason: Optional[str] = None

class DetectorListResponse(BaseDTO):
    detectors: list[DetectorDescriptorDTO]

class StartDetectionRequest(BaseDTO):
    project_id: str
    recording_id: str
    algorithm_id: str
    parameters: dict[str, Any] = Field(default_factory=dict)
    source_mode: Literal["recompute", "device_native"] = "recompute"
    input_data_kind: Literal["canonical_raw", "preprocessed"] = "canonical_raw"
    input_preprocess_run_id: Optional[str] = None

class ListEventRunsRequest(BaseDTO):
    project_id: str
    recording_id: str

class GetEventRunRequest(BaseDTO):
    project_id: str
    recording_id: str
    event_run_id: str

class EventRunDetail(BaseDTO):
    event_run_id: str
    algorithm_id: str
    created_at_utc: datetime
    total_events: int
    algorithm_version: str = "unknown"
    parameters_sha256: Optional[str] = None
    status: str = "completed"
    input_data_kind: str = "canonical_raw"
    input_preprocess_run_id: Optional[str] = None

    @field_validator("created_at_utc", mode="before")
    @classmethod
    def validate_utc_datetime(cls, v: datetime | str) -> datetime:
        return validate_utc_datetime(v)

class EventRunListResponse(BaseDTO):
    event_runs: list[EventRunDetail]

# Event Timeline Window & QA Contracts
class GetEventTimelineWindowRequest(BaseDTO):
    project_id: str
    recording_id: str
    event_run_id: str
    start_us: int
    duration_us: int
    max_sample_points: int = 5000

class EventSpanDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")
    event_id: str
    event_type: str
    start_us: int
    end_us: int
    duration_ms: float
    confidence: Optional[float] = None

class SamplePointDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sample_id: int
    t_session_us: int
    gaze_x_px: Optional[float] = None
    gaze_y_px: Optional[float] = None
    is_valid: bool = True
    event_type: Optional[str] = None
    event_id: Optional[str] = None

class EventTimelineWindowResponse(BaseDTO):
    project_id: str
    recording_id: str
    event_run_id: str
    start_us: int
    end_us: int
    time_origin: str = "session_start"
    time_unit: str = "us"
    events: list[EventSpanDTO]
    samples: list[SamplePointDTO]
    sample_points_total: int
    sample_points_returned: int
    sampling_strategy: str = "uniform_stratified"
    input_data_kind: str = "canonical_raw"
    input_preprocess_run_id: Optional[str] = None

class QualityMetricItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    metric_name: str
    display_name: str
    value: Optional[float] = None
    unit: Optional[str] = None
    denominator: Optional[int] = None
    source: str
    available: bool = True
    unavailable_reason: Optional[str] = None

class EventRunQASummary(BaseDTO):
    project_id: str
    recording_id: str
    event_run_id: str
    algorithm_id: str
    algorithm_version: str
    input_data_kind: str
    input_preprocess_run_id: Optional[str] = None
    time_origin: str = "session_start"
    time_unit: str = "us"
    total_events: int
    event_counts: dict[str, int] = Field(default_factory=dict)
    duration_summary_ms: dict[str, float] = Field(default_factory=dict)
    quality_metrics: list[QualityMetricItem] = Field(default_factory=list)
    data_availability: dict[str, Any] = Field(default_factory=dict)
    fixation_durations_ms: list[float] = Field(default_factory=list)
    saccade_durations_ms: list[float] = Field(default_factory=list)
    saccade_amplitudes_deg: list[float] = Field(default_factory=list)
    saccade_peak_velocities_deg_s: list[float] = Field(default_factory=list)
    # Kinematics are also available for spatial detectors.  Keep the legacy
    # angular fields above for compatibility, while exposing the actual units
    # instead of silently dropping px / px/s measurements.
    saccade_amplitudes: list[float] = Field(default_factory=list)
    saccade_amplitude_unit: Optional[str] = None
    saccade_peak_velocities: list[float] = Field(default_factory=list)
    saccade_peak_velocity_unit: Optional[str] = None
    # Samples excluded, smoothed and interpolated before detection, if it was preprocessed.
    preprocessing_counts: Optional[dict[str, int]] = None

class GetEventRunQASummaryRequest(BaseDTO):
    project_id: str
    recording_id: str
    event_run_id: str

class DiagnosticLogEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")
    created_at_utc: datetime
    run_id: Optional[str] = None
    stage: str
    level: str
    message_code: str
    message: str

    @field_validator("created_at_utc", mode="before")
    @classmethod
    def validate_utc_datetime(cls, v: datetime | str) -> datetime:
        return validate_utc_datetime(v)

class ListEventRunDiagnosticsRequest(BaseDTO):
    project_id: str
    recording_id: str
    event_run_id: str
    limit: int = 100
    before_utc: Optional[datetime] = None

class EventRunDiagnosticsResponse(BaseDTO):
    entries: list[DiagnosticLogEntry]

class EventArtifactItemAvailability(BaseModel):
    model_config = ConfigDict(extra="forbid")
    artifact_type: str
    display_name: str
    available: bool
    reason: Optional[str] = None
    record_count: Optional[int] = None

class EventArtifactAvailability(BaseDTO):
    project_id: str
    recording_id: str
    event_run_id: str
    items: list[EventArtifactItemAvailability]

class GetEventArtifactAvailabilityRequest(BaseDTO):
    project_id: str
    recording_id: str
    event_run_id: str

class ExportEventArtifactsRequest(BaseDTO):
    project_id: str
    recording_id: str
    event_run_id: str
    output_dir: str
    fixations_csv: bool = False
    fixations_json: bool = False
    saccades_csv: bool = False
    blinks_csv: bool = False
    gaze_labeled_parquet: bool = False
    vendor_events_csv: bool = False
    summary_pdf: bool = False

class EventExportItemReceipt(BaseDTO):
    artifact_type: str
    file_name: str
    requested: bool
    exported: bool
    skipped: bool = False
    reason: Optional[str] = None
    path: Optional[str] = None
    sha256: Optional[str] = None

class EventExportReceipt(BaseDTO):
    project_id: str
    recording_id: str
    event_run_id: str
    output_dir: str
    created_at_utc: datetime
    items: list[EventExportItemReceipt]

# Preprocessing Contracts
from headgaze_v01.preprocessing.config import PreprocessingConfig  # noqa: E402
from headgaze_v01.preprocessing.models import PreprocessingQualityMetrics  # noqa: E402

class StartPreprocessingRequest(BaseDTO):
    project_id: str
    recording_id: str
    config: PreprocessingConfig = Field(default_factory=PreprocessingConfig)
    reuse_existing: bool = True

class PreprocessingJobSummary(JobSummary):
    preprocess_run_id: Optional[str] = None
    quality_metrics: Optional[PreprocessingQualityMetrics] = None

    @model_validator(mode="after")
    def validate_preprocess_run_id(self) -> "PreprocessingJobSummary":
        if self.status == JobStatus.SUCCEEDED and not self.preprocess_run_id:
            raise ValueError("Succeeded preprocessing job must return preprocess_run_id")
        return self

class PreprocessingParameterDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    label: str
    kind: Literal["int", "float"]
    unit: Optional[str] = None
    default: Optional[Union[int, float]] = None
    minimum: Optional[float] = None
    maximum: Optional[float] = None
    required: bool
    description: str = ""

class PreprocessingMethodDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")
    stage: Literal["validity", "smoothing", "interpolation"]
    method_id: str
    display_name: str
    description: str
    parameters: list[PreprocessingParameterDTO] = Field(default_factory=list)
    available: bool
    unavailable_reason: Optional[str] = None
    source: str

class PreprocessingMethodListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    methods: list[PreprocessingMethodDTO]

class ListPreprocessingRunsRequest(BaseDTO):
    project_id: str
    recording_id: str

class GetPreprocessingRunRequest(BaseDTO):
    project_id: str
    recording_id: str
    preprocess_run_id: str

class PreprocessingRunDetail(BaseDTO):
    preprocess_run_id: str
    status: str
    created_at_utc: datetime
    config_sha256: str
    processed_rows: int
    excluded_rows: int
    reconstructed_rows: int
    time_unit: str = "us"
    coordinate_space: str = "scene_pixel"

    @field_validator("created_at_utc", mode="before")
    @classmethod
    def validate_utc_datetime(cls, v: datetime | str) -> datetime:
        return validate_utc_datetime(v)

class PreprocessingRunListResponse(BaseDTO):
    runs: list[PreprocessingRunDetail]


# Sync Preview & Playback Contracts

class ListSyncPreviewSourcesRequest(BaseDTO):
    project_id: str

class ListSyncPreviewRecordingChoicesRequest(BaseDTO):
    """List lightweight recording fields used by recording selectors."""

    project_id: str

class GetSyncPreviewSourceRequest(BaseDTO):
    """Resolve the scene-video descriptor for exactly one recording."""

    project_id: str
    recording_id: str

class SyncPreviewSourceDTO(BaseDTO):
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
    event_run_available: bool = False
    unavailable_reason: Optional[str] = None
    frame_count_source: Optional[str] = None
    frame_count_exact: bool = False
    video_fingerprint_source: Optional[str] = None
    video_fingerprint_reliable: bool = False
    storage_mode: Literal["copy_all", "relative_link"] = "copy_all"
    source_identity_status: Literal["pending", "verified", "failed"] = "verified"

class SyncPreviewSourceListResponse(BaseDTO):
    sources: list[SyncPreviewSourceDTO]

class SyncPreviewRecordingChoiceDTO(BaseDTO):
    """Lightweight recording availability; contains no media metadata."""

    project_id: str
    recording_id: str
    display_label: str
    # ``video_available`` matches the strict scene descriptor path. The
    # broader ``scene_video_present`` preserves legacy picker discovery of
    # aliases that are not resolved by the strict playback API.
    video_available: bool = False
    scene_video_present: bool = False
    event_run_available: bool = False
    has_external_video: bool = False
    mapping_available: bool = False
    sync_transfer_available: bool = False
    unavailable_reason: Optional[str] = None

class SyncPreviewRecordingChoiceListResponse(BaseDTO):
    choices: list[SyncPreviewRecordingChoiceDTO]

class GetSyncOverlayWindowRequest(BaseDTO):
    project_id: str
    recording_id: str
    event_run_id: Optional[str] = None
    start_frame_index: int = 0
    frame_count: int = 300

class SyncOverlaySampleDTO(BaseDTO):
    frame_index: int
    frame_time_us: Optional[int] = None
    sample_id: Optional[int] = None
    gaze_x: Optional[float] = None
    gaze_y: Optional[float] = None
    gaze_valid: bool = True
    coordinate_space: Optional[str] = "scene_px"
    position_unit: Optional[str] = "px"
    event_type: Optional[str] = None
    event_index: Optional[int] = None
    frame_time_source: Optional[str] = None
    frame_time_available: bool = False

class SyncTimelineEntryDTO(BaseDTO):
    frame_index: int
    frame_time_us: Optional[int] = None
    frame_time_source: Optional[str] = None
    frame_time_available: bool = False

class SyncOverlayWindowResponse(BaseDTO):
    project_id: str
    recording_id: str
    event_run_id: Optional[str] = None
    start_frame_index: int
    end_frame_index: int
    timeline: list[SyncTimelineEntryDTO]
    samples: list[SyncOverlaySampleDTO]

class SyncPreviewSettingsDTO(BaseDTO):
    external_camera_enabled: bool = False
    gaze_overlay_enabled: bool = True
    gaze_trail_enabled: bool = True
    invalid_samples_enabled: bool = False
    event_overlay_enabled: bool = True
    trail_duration_ms: int = 250
    selected_event_run_id: Optional[str] = None
    selected_event_source_kind: Optional[Literal["event_run", "vendor_native_fallback"]] = None
    selected_event_source_id: Optional[str] = None
    mapping_phase: Literal["p0", "p2"] = "p0"
    mapping_mode: Literal[
        "samplewise_mast3r",
        "keyframe_mast3r",
        "cross_fixation_keyframe_mast3r",
        "visual_control_cotracker",
        "legacy_anchor_tracking",
    ] = "cross_fixation_keyframe_mast3r"
    mapping_output_profile: Literal["standard", "results_only", "preview"] = "preview"
    enable_cotracker: bool = False
    local_homography_ransac_threshold_norm: float = Field(0.025, gt=0.0, le=0.2)
    # MASt3R matching settings (2026-12-03 defaults: 384 px, FP16 on CUDA).
    mast3r_input_size: Literal[256, 384, 512] = 384
    mast3r_precision: Literal["fp16", "fp32"] = "fp16"

class GetSyncPreviewSettingsRequest(BaseDTO):
    project_id: str
    recording_id: str

class SaveSyncPreviewSettingsRequest(BaseDTO):
    project_id: str
    recording_id: str
    settings: SyncPreviewSettingsDTO


class GetSyncVideoPairRequest(BaseDTO):
    """Resolve the read-only scene/action pair for one recording."""

    project_id: str
    recording_id: str


class SyncVideoPairDTO(BaseDTO):
    project_id: str
    recording_id: str
    scene: SyncPreviewSourceDTO
    action: Optional[SyncPreviewSourceDTO] = None
    availability: Literal["available", "unavailable"] = "unavailable"
    unavailable_reason: Optional[str] = None
    provenance: Optional[str] = None
    # "linked": the external video was chosen by hand; "missing": the chosen
    # file is gone (its name is in ``linked_file_name``).
    external_video_link: Literal["none", "linked", "missing"] = "none"
    linked_file_name: Optional[str] = None


class RunSyncAlignmentRequest(BaseDTO):
    """Run the current verified motion-DTW alignment on a recording pair."""

    project_id: str
    recording_id: str
    method: Literal["motion_dtw"] = "motion_dtw"
    sample_fps: float = Field(10.0, gt=0.0, le=60.0)
    feature_max_side: int = Field(320, ge=32, le=2048)
    max_offset_sec: float = Field(30.0, gt=0.0, le=600.0)
    min_overlap_sec: float = Field(3.0, gt=0.0, le=3600.0)
    dtw_warp_sec: float = Field(2.0, ge=0.05, le=60.0)
    dtw_step_penalty: float = Field(0.05, ge=0.0, le=10.0)
    initial_window_sec: float = Field(15.0, gt=0.0)
    enable_checkpoints: bool = True
    checkpoint_interval_sec: float = Field(120.0, gt=0.0)
    checkpoint_window_sec: float = Field(15.0, gt=0.0)
    min_motion_sigma: float = Field(2.0, ge=0.0)
    output_dir: Optional[str] = None


class SyncAlignmentResultDTO(BaseDTO):
    """Unit-explicit result shared by motion-DTW and future adapters."""

    project_id: str
    recording_id: str
    method: str
    status: Literal["ok", "ambiguous", "failed", "cancelled"]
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
    coarse_lag_sec: Optional[float] = None
    coarse_correlation: Optional[float] = None
    coarse_peak_margin: Optional[float] = None
    dtw_mean_cost: Optional[float] = None
    dtw_path_length: int = 0
    scene_path_coverage: Optional[float] = None
    action_path_coverage: Optional[float] = None
    action_time_per_scene_time: Optional[float] = None
    action_time_at_scene_zero_sec: Optional[float] = None
    action_frame_at_scene_zero: Optional[float] = None
    scene_time_at_action_zero_sec: Optional[float] = None
    scene_frame_at_action_zero: Optional[float] = None
    start_order: str = "ambiguous"
    fit_rmse_sec: Optional[float] = None
    fit_mad_sec: Optional[float] = None
    confidence: Optional[float] = None
    frame_index_base: int = 0
    time_unit: str = "sec"
    coordinate_space: str = "scene_time_to_action_time"
    output_dir: Optional[str] = None
    diagnostic_files: dict[str, str] = Field(default_factory=dict)
    ambiguity_reason: str = ""
    notes: list[str] = Field(default_factory=list)


class RunSyncGazeTransferRequest(BaseDTO):
    """Run the Software local gaze-transfer pipeline on isolated output."""

    project_id: str
    recording_id: str
    alignment: SyncAlignmentResultDTO
    # Explicit output is mandatory at the service boundary so raw/formal
    # recording directories remain read-only during an ML run.
    output_dir: str
    method: Literal["mast3r_local_affine_knn_cotracker"] = "mast3r_local_affine_knn_cotracker"
    device: str = "auto"
    model_root: Optional[str] = None
    mapping_phase: Literal["p0", "p2"] = "p0"
    mapping_mode: Literal[
        "samplewise_mast3r",
        "keyframe_mast3r",
        "cross_fixation_keyframe_mast3r",
        "visual_control_cotracker",
        "legacy_anchor_tracking",
    ] = "cross_fixation_keyframe_mast3r"
    mapping_output_profile: Literal["standard", "results_only", "preview"] = "preview"
    local_homography_ransac_threshold_norm: float = Field(0.025, gt=0.0, le=0.2)
    mast3r_input_size: Literal[256, 384, 512] = 384
    mast3r_precision: Literal["fp16", "fp32"] = "fp16"
    enable_cotracker: bool = False
    # Normal Sync runs keep the result table without generating video or
    # debug-frame artifacts. Callers can explicitly request either output.
    render_videos: bool = False
    save_debug_frames: bool = False
    # The event run is optional because a source-local vendor-native event
    # projection has no EventService run ID.  The UI pins the source kind/id;
    # legacy callers may still omit them and retain the old vendor fallback.
    event_run_id: Optional[str] = None
    event_source_kind: Optional[Literal["event_run", "vendor_native_fallback"]] = None
    event_source_id: Optional[str] = None


class SyncGazeTransferSampleDTO(BaseDTO):
    event_type: Literal["fixation", "saccade", "blink", "unknown"] = "fixation"
    scene_frame_index: Optional[int] = None
    action_frame_index: int
    scene_time_us: Optional[int] = None
    action_time_us: Optional[int] = None
    gaze_x: Optional[float] = None
    gaze_y: Optional[float] = None
    gaze_valid: bool = False
    # Keep source-sample validity distinct from the existence/quality of the
    # mapped action-camera candidate.  Low-confidence finite candidates remain
    # available to review even when ``mapping_valid`` is false.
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
    source_sample_ids: list[int] = Field(default_factory=list)
    display_method: Optional[str] = None
    display_time_us: Optional[int] = None


class SyncGazeTransferResultDTO(BaseDTO):
    project_id: str
    recording_id: str
    status: Literal["completed", "unavailable", "failed", "cancelled"]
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
    fixation_display_points_csv: Optional[str] = None
    display_export_video: Optional[str] = None
    display_export_error: Optional[str] = None
    event_run_id: Optional[str] = None
    event_source_kind: Optional[str] = None
    event_source_id: Optional[str] = None
    event_projection_id: Optional[str] = None
    alignment_id: Optional[str] = None
    unavailable_reason: Optional[str] = None
    provenance: Optional[str] = None
    notes: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Post-Sync analysis-source contracts
# ---------------------------------------------------------------------------


class ListAnalysisSourcesRequest(BaseDTO):
    """List immutable original and published Sync sources for a recording."""

    project_id: str
    recording_id: Optional[str] = None

    def to_sync_request(self) -> "ListSyncPreviewSourcesRequest":
        # Kept as a small compatibility helper for the V01 catalog service;
        # the preview request intentionally remains the canonical recording
        # discovery contract.
        return ListSyncPreviewSourcesRequest(project_id=self.project_id)


class GetAnalysisSourceRequest(BaseDTO):
    project_id: str
    recording_id: str
    source_id: str


class ResolveAnalysisSourceRequest(BaseDTO):
    project_id: str
    recording_id: str
    source_id: Optional[str] = None


class SetActiveAnalysisSourceRequest(BaseDTO):
    project_id: str
    recording_id: str
    source_id: str


class BuildExternalAnalysisSourceRequest(BaseDTO):
    """Immutable descriptor for the explicit Sync -> analysis-source save.

    Paths are accepted only as backend descriptors and are validated again by
    ``ExternalAnalysisSourceBuilder`` against the configured workspace.  In
    particular, ``transfer_output_dir`` is intentionally separate from
    ``transfer_run_id``: a publisher ID must never be guessed from a directory
    name (or vice versa).
    """

    project_id: str
    recording_id: str
    parent_source_id: str = "original_scene"
    alignment_id: str
    transfer_run_id: str
    event_run_id: Optional[str] = None
    event_source_kind: Optional[Literal["event_run", "vendor_native_fallback"]] = None
    event_source_id: Optional[str] = None
    action_video_path: str
    action_video_sha256: str = ""
    transfer_output_dir: str
    alignment_snapshot_path: str = ""
    action_pts_frame_map_path: str = ""
    action_width_px: int = Field(0, ge=0)
    action_height_px: int = Field(0, ge=0)
    action_fps: float = Field(0.0, ge=0.0)
    action_frame_index_base: int = 0
    operator: str = "user"


# Keep the noun-first spelling available to application adapters and external
# callers while retaining one Pydantic schema/validation implementation.
ExternalAnalysisSourceBuildRequest = BuildExternalAnalysisSourceRequest


class AnalysisSourceDTO(BaseDTO):
    """Path-bearing backend view used by adapters to build video descriptors.

    ``video_path`` and ``artifact_paths`` are returned through the V01 API
    only; GUI widgets consume the adapter's stable view and never discover or
    concatenate these paths themselves.
    """

    project_id: str
    recording_id: str
    source_id: str
    kind: Literal["original_scene", "synced_external"]
    display_name: str
    status: str
    available: bool = False
    unavailable_reason: Optional[str] = None
    video_path: Optional[str] = None
    video_file_name: str = ""
    video_sha256: str = ""
    width_px: int = Field(0, ge=0)
    height_px: int = Field(0, ge=0)
    duration_us: int = Field(0, ge=0)
    fps: float = Field(0.0, ge=0.0)
    total_frames: int = Field(0, ge=0)
    frame_index_base: int = 0
    coordinate_space: str = "scene_px"
    gaze_capabilities: list[str] = Field(default_factory=list)
    event_capabilities: list[str] = Field(default_factory=list)
    transfer_run_id: Optional[str] = None
    event_run_id: Optional[str] = None
    alignment_id: Optional[str] = None
    event_projection_id: Optional[str] = None
    manifest_sha256: str = ""
    manifest_path: Optional[str] = None
    artifact_paths: dict[str, str] = Field(default_factory=dict)
    created_at_utc: str = ""
    provenance: dict[str, Any] = Field(default_factory=dict)
    selected: bool = False
    video_identity_key: Optional[str] = None
    # A transfer source names the full source built from the same Sync run.
    # ``selectable`` is False when that full source replaces it in the menus;
    # the transfer source itself stays readable by its ID.
    full_source_id: Optional[str] = None
    selectable: bool = True


class AnalysisSourceListResponse(BaseDTO):
    project_id: str
    recording_id: Optional[str] = None
    sources: list[AnalysisSourceDTO] = Field(default_factory=list)


class AnalysisSourceSelectionDTO(BaseDTO):
    project_id: str
    recording_id: str
    active_source_id: str
    source_kind: Literal["original_scene", "synced_external"]
    source_status: str
    updated_at_utc: str


# ---------------------------------------------------------------------------
# Summary recording management contracts
# ---------------------------------------------------------------------------


class ListSummaryRecordingsRequest(BaseDTO):
    """Return one project-level, source-aware Summary read model."""

    project_id: str
    # ``None`` returns every recording.
    limit: Optional[int] = Field(500, ge=1, le=5000)
    offset: int = Field(0, ge=0)


class SummaryRecordingDTO(BaseDTO):
    """Path-free recording row for the Summary workspace.

    ``external_video_status`` describes media detection only.  It is not a
    claim that a synchronised analysis source is READY/selectable.
    """

    project_id: str
    recording_id: str
    participant_id: Optional[str] = None
    status: str
    adapter_id: str
    created_at_utc: str
    gaze_rows_total: int = Field(0, ge=0)
    # Share of imported gaze rows flagged valid; None when it cannot be read.
    gaze_valid_percent: Optional[float] = Field(None, ge=0, le=100)
    duration_s: Optional[float] = Field(None, ge=0)
    native_events_available: bool = False
    event_run_count: int = Field(0, ge=0)
    mapping_status: Literal["none", "mapped", "published"] = "none"
    epoch_status: Literal["none", "draft", "needs_review", "finalized"] = "none"
    scene_frames_total: Optional[int] = Field(None, ge=0)
    data_version: Optional[str] = None
    size_bytes: int = Field(0, ge=0)
    available_source_count: int = Field(0, ge=0)
    blocked_source_count: int = Field(0, ge=0)
    external_video_status: Literal["detected", "not_detected", "unreadable"] = "not_detected"
    external_video_file_name: Optional[str] = None
    external_video_reason: Optional[str] = None
    # Optional data streams: role (gps, imu, markers, external_video) ->
    # native | bound | missing | detached | broken. Empty when unknown.
    streams: dict[str, str] = Field(default_factory=dict)
    # role -> file the stream uses (or used, when broken).
    stream_files: dict[str, str] = Field(default_factory=dict)
    # Roles whose change left earlier results out of date.
    stale_streams: list[str] = Field(default_factory=list)


class SummaryActivityDTO(BaseDTO):
    """One persisted project milestone, newest first in the Summary response."""

    kind: Literal["import", "events", "aoi", "epoch"]
    recording_id: str
    participant_id: Optional[str] = None
    at_utc: str
    status: str = ""


class SummaryRecordingListResponse(BaseDTO):
    project_id: str
    recordings: list[SummaryRecordingDTO] = Field(default_factory=list)
    total_count: int = Field(0, ge=0)
    # Common raw-data folder of linked recordings; None when it was not recorded.
    source_root: Optional[str] = None
    recent_activity: list[SummaryActivityDTO] = Field(default_factory=list)


class DiscoverImportRecordingsRequest(BaseDTO):
    """Read-only, bounded discovery below a user-selected directory."""

    selection_root: str
    adapter_id: Optional[str] = None
    max_depth: int = Field(8, ge=0, le=32)
    max_directories: int = Field(5000, ge=1, le=50000)
    max_candidates: int = Field(500, ge=1, le=5000)


class ImportRecordingCandidateDTO(BaseDTO):
    """Stable candidate returned by discovery; no import is performed."""

    candidate_id: str
    source_dir: str
    display_name: str
    adapter_id: str
    adapter_version: str = ""
    required_found: list[str] = Field(default_factory=list)
    required_missing: list[str] = Field(default_factory=list)
    optional_found: list[str] = Field(default_factory=list)
    optional_missing: list[str] = Field(default_factory=list)
    unreadable_files: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    import_eligible: bool = False
    fingerprint: str = ""


class DiscoverImportRecordingsResponse(BaseDTO):
    selection_root: str
    candidates: list[ImportRecordingCandidateDTO] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class RecordingDependencyDTO(BaseDTO):
    """One dependency found during a source/recording deletion preview."""

    dependency_id: str
    kind: str
    display_name: str
    source_id: Optional[str] = None
    recording_id: Optional[str] = None
    artifact_count: int = Field(0, ge=0)
    size_bytes: int = Field(0, ge=0)
    source_owned: bool = False
    cleanup_supported: bool = False
    blocking: bool = True
    reason: Optional[str] = None


class AnalysisSourceDeletionItemDTO(BaseDTO):
    """Inventory row used by the management dialog and deletion command."""

    source_id: str
    display_name: str
    kind: str
    status: str
    created_at_utc: str = ""
    available: bool = False
    deletable: bool = False
    # ``size_bytes`` remains the display footprint for compatibility.  The
    # following fields make the accounting explicit: the core bundle and
    # source-owned derived artifacts can be moved together, while shared
    # metadata is diagnostic/protected and is never counted as reclaimable.
    size_bytes: int = Field(0, ge=0)
    core_size_bytes: int = Field(0, ge=0)
    owned_artifact_size_bytes: int = Field(0, ge=0)
    shared_metadata_size_bytes: int = Field(0, ge=0)
    reclaimable_size_bytes: int = Field(0, ge=0)
    dependencies: list[RecordingDependencyDTO] = Field(default_factory=list)
    blocked_reasons: list[str] = Field(default_factory=list)


class AnalysisSourceArtifactDTO(BaseDTO):
    """One source-owned or protected historical artifact.

    ``artifact_id`` is an opaque backend identifier.  The UI must not derive
    filesystem paths from it; the management service revalidates the signed
    inventory before moving anything.
    """

    artifact_id: str
    project_id: str
    recording_id: str
    analysis_source_id: str
    kind: str
    display_name: str
    root_relative_path: str
    created_at_utc: str = ""
    file_count: int = Field(0, ge=0)
    size_bytes: int = Field(0, ge=0)
    deletable: bool = False
    protected_reason: Optional[str] = None
    dependencies: list[str] = Field(default_factory=list)


class GetAnalysisSourceArtifactInventoryRequest(BaseDTO):
    project_id: str
    recording_id: str
    analysis_source_id: str


class AnalysisSourceArtifactInventoryDTO(BaseDTO):
    """Read-only inventory for one complete analysis-source dataset."""

    project_id: str
    recording_id: str
    analysis_source_id: str
    source_display_name: str
    source_kind: str
    source_status: str
    source_created_at_utc: str = ""
    source_root_relative_path: Optional[str] = None
    source_size_bytes: int = Field(0, ge=0)
    source_core_size_bytes: int = Field(0, ge=0)
    source_owned_artifact_size_bytes: int = Field(0, ge=0)
    protected_shared_size_bytes: int = Field(0, ge=0)
    reclaimable_size_bytes: int = Field(0, ge=0)
    source_file_count: int = Field(0, ge=0)
    immutable_source_core: bool = True
    artifacts: list[AnalysisSourceArtifactDTO] = Field(default_factory=list)
    blocked_reasons: list[str] = Field(default_factory=list)
    can_delete_artifacts: bool = False
    confirmation_token: Optional[str] = None


class DeleteAnalysisSourceArtifactsRequest(BaseDTO):
    project_id: str
    recording_id: str
    analysis_source_id: str
    artifact_ids: list[str] = Field(min_length=1)
    confirmation_token: str


class GetRecordingDeletionPreviewRequest(BaseDTO):
    project_id: str
    recording_id: str


class RecordingDeletionPreviewDTO(BaseDTO):
    project_id: str
    recording_id: str
    participant_id: Optional[str] = None
    sources: list[AnalysisSourceDeletionItemDTO] = Field(default_factory=list)
    recording_dependencies: list[RecordingDependencyDTO] = Field(default_factory=list)
    can_delete_sources: bool = False
    can_delete_recording: bool = False
    blocked_reasons: list[str] = Field(default_factory=list)
    confirmation_token: Optional[str] = None
    recoverable: bool = True
    trash_size_bytes: int = Field(0, ge=0)
    trash_item_count: int = Field(0, ge=0)
    can_empty_trash: bool = False
    trash_confirmation_token: Optional[str] = None


class DeleteAnalysisSourcesRequest(BaseDTO):
    project_id: str
    recording_id: str
    source_ids: list[str] = Field(min_length=1)
    cascade_source_artifacts: bool = False


class DeleteRecordingRequest(BaseDTO):
    project_id: str
    recording_id: str
    confirmation_token: str


class EmptyProjectTrashRequest(BaseDTO):
    """Irreversible purge of the current project's recoverable trash only."""

    project_id: str
    confirmation_token: str


class ListProjectTrashRequest(BaseDTO):
    project_id: str


class TrashedRecordingDTO(BaseDTO):
    """One whole recording that can be moved back out of project trash."""

    trash_id: str
    recording_id: str
    participant_id: Optional[str] = None
    trashed_at_utc: Optional[str] = None
    size_bytes: int = Field(0, ge=0)
    can_restore: bool = True
    blocked_reason: Optional[str] = None


class ProjectTrashResponse(BaseDTO):
    project_id: str
    recordings: list[TrashedRecordingDTO] = Field(default_factory=list)


class RestoreRecordingRequest(BaseDTO):
    project_id: str
    trash_id: str
    recording_id: str


class RecordingDeletionReceiptDTO(BaseDTO):
    operation_id: str
    project_id: str
    recording_id: str
    status: Literal["trashed", "purged", "restored", "blocked", "failed"]
    deleted_source_ids: list[str] = Field(default_factory=list)
    trashed_paths: list[str] = Field(default_factory=list)
    cleaned_selection_recording_ids: list[str] = Field(default_factory=list)
    cleaned_selection_source_ids: list[str] = Field(default_factory=list)
    deleted_artifact_ids: list[str] = Field(default_factory=list)
    deleted_artifact_count: int = Field(0, ge=0)
    recoverable: bool = True
    reason: Optional[str] = None
    moved_bytes: int = Field(0, ge=0)
    reclaimed_bytes: int = Field(0, ge=0)


class GetSyncGazeTransferWindowRequest(BaseDTO):
    project_id: str
    recording_id: str
    output_dir: str
    start_frame_index: int = Field(ge=0)
    frame_count: int = Field(default=300, ge=1, le=5000)


class SyncGazeTransferWindowResponse(BaseDTO):
    project_id: str
    recording_id: str
    start_frame_index: int
    end_frame_index: int
    samples: list[SyncGazeTransferSampleDTO] = Field(default_factory=list)


# AOI Contracts
# Epoch V2 contracts. The former V1 label/span API contracts are removed;
# V2 carries a complete structured design and recording section in every
# write request.
class EpochLevelDTO(BaseDTO):
    level_id: str
    display_name: str
    order: int = 0
    active: bool = True


class EpochFactorDTO(BaseDTO):
    factor_id: str
    display_name: str
    order: int = 0
    active: bool = True
    levels: list[EpochLevelDTO] = Field(default_factory=list)


class ProjectEpochDesignDTO(BaseDTO):
    schema_version: int = 2
    project_id: str
    design_revision_id: str
    parent_revision_id: Optional[str] = None
    created_at_utc: str
    factors: list[EpochFactorDTO] = Field(default_factory=list)


class EpochFactorAssignmentDTO(BaseDTO):
    factor_id: str
    level_id: str


class EpochConditionDTO(BaseDTO):
    condition_id: str
    project_id: str
    design_revision_id: str
    assignments: list[EpochFactorAssignmentDTO] = Field(default_factory=list)
    display_name: str
    color_hex: str = "#1769E0"
    created_at_utc: str


class EpochSectionDTO(BaseDTO):
    project_id: str
    recording_id: str
    section_id: str
    condition_id: str
    design_revision_id: str
    analysis_source_id: str = "original_scene"
    analysis_source_kind: str = "original_scene"
    video_sha256: str
    event_projection_id: Optional[str] = None
    start_frame_idx: int = Field(ge=0)
    end_frame_idx: int = Field(ge=0)
    frame_index_base: int = 0
    frame_end_inclusive: bool = True
    start_time_us: Optional[int] = None
    end_time_exclusive_us: Optional[int] = None
    time_domain: str = "source_relative"
    time_quality: str = "time_unresolved"
    time_index_id: Optional[str] = None
    epoch_revision_id: str = ""
    created_at_utc: str
    supersedes_section_id: Optional[str] = None
    note: Optional[str] = None
    origin: str = "manual"
    review_status: str = "unreviewed"
    source_zone_id: Optional[str] = None
    source_zone_name: Optional[str] = None
    overlap_trimmed: bool = False
    can_restore_gps: bool = False

    @model_validator(mode="after")
    def validate_range(self) -> "EpochSectionDTO":
        if self.end_frame_idx < self.start_frame_idx:
            raise ValueError("end_frame_idx must not precede start_frame_idx")
        return self


class EpochSectionRevisionDTO(BaseDTO):
    schema_version: int = 2
    epoch_revision_id: str
    project_id: str
    recording_id: str
    parent_revision_id: Optional[str] = None
    status: str
    design_revision_id: str
    analysis_source_id: str = "original_scene"
    analysis_source_kind: str = "original_scene"
    video_sha256: str
    total_frames: int = Field(ge=0)
    created_at_utc: str
    sections: list[EpochSectionDTO] = Field(default_factory=list)
    conditions: list[EpochConditionDTO] = Field(default_factory=list)
    design: ProjectEpochDesignDTO
    finalized_at_utc: Optional[str] = None
    # The project's current design when this recording can be labelled with it;
    # ``design`` stays the snapshot this revision was saved with.
    labelling_design: Optional[ProjectEpochDesignDTO] = None


class EpochExportFileDTO(BaseDTO):
    relative_path: str
    sha256: str
    row_count: int = Field(ge=0)


class EpochExportManifestDTO(BaseDTO):
    schema_version: int = 2
    export_id: str
    project_id: str
    recording_id: str
    analysis_source_id: str
    epoch_revision_id: str
    design_revision_id: str
    video_sha256: str
    time_unit: str = "us"
    time_domain: str = "source_relative"
    frame_end_inclusive: bool = True
    generated_at_utc: str
    files: list[EpochExportFileDTO] = Field(default_factory=list)
    integrity: str = "complete"


class GetEpochDesignRequest(BaseDTO):
    project_id: str
    design_revision_id: Optional[str] = None


class SaveEpochDesignRequest(BaseDTO):
    project_id: str
    expected_design_revision_id: Optional[str] = None
    factors: list[EpochFactorDTO] = Field(default_factory=list)


class EditEpochDesignRequest(BaseDTO):
    """Add or remove one factor or level of the project's current design.

    The design keeps its revision ID, so saved intervals, condition IDs and
    Statistics stay comparable between recordings.
    """

    project_id: str
    action: Literal["add_factor", "add_level", "remove_factor", "remove_level"]
    factor_id: str = ""
    level_id: str = ""
    name: str = ""
    expected_design_revision_id: Optional[str] = None
    # Removing only: also delete the saved epochs that use the item, unbind the
    # GPS zones bound to it and drop the marker rules that use it. Without it,
    # a removal that something still uses is refused.
    cascade: bool = False


class GetEpochDesignUsageRequest(BaseDTO):
    """What still uses one factor (``level_id`` empty) or one level."""

    project_id: str
    factor_id: str
    level_id: str = ""


class EpochDesignUsageDTO(BaseDTO):
    sections: int = 0
    recordings: int = 0
    # Recordings marked complete among ``recordings``; a cascade reopens them.
    finalized_recordings: int = 0
    zones: int = 0
    rules: int = 0

    @property
    def in_use(self) -> bool:
        return bool(self.sections or self.zones or self.rules)


class EditEpochDesignResponse(BaseDTO):
    design: ProjectEpochDesignDTO
    # The factor/level the edit created, brought back or removed.
    factor_id: str = ""
    level_id: str = ""


class ResolveEpochConditionRequest(BaseDTO):
    project_id: str
    design_revision_id: str
    assignments: list[EpochFactorAssignmentDTO] = Field(default_factory=list)
    color_hex: Optional[str] = None


class GetEpochSectionRevisionRequest(BaseDTO):
    project_id: str
    recording_id: str
    epoch_revision_id: Optional[str] = None
    analysis_source_id: str = "original_scene"


class SaveEpochSectionRequest(BaseDTO):
    project_id: str
    recording_id: str
    based_on_revision_id: Optional[str] = None
    design_revision_id: str
    assignments: list[EpochFactorAssignmentDTO] = Field(default_factory=list)
    start_frame_idx: int = Field(ge=0)
    end_frame_idx: int = Field(ge=0)
    start_time_us: Optional[int] = None
    end_time_exclusive_us: Optional[int] = None
    time_quality: str = "time_unresolved"
    frame_rate: Optional[float] = None
    time_index_id: Optional[str] = None
    video_sha256: str
    total_frames: int = Field(ge=0)
    edited_section_id: Optional[str] = None
    note: Optional[str] = None
    analysis_source_id: str = "original_scene"
    analysis_source_kind: str = "original_scene"
    event_projection_id: Optional[str] = None

    @model_validator(mode="after")
    def validate_range(self) -> "SaveEpochSectionRequest":
        if self.end_frame_idx < self.start_frame_idx:
            raise ValueError("end_frame_idx must not precede start_frame_idx")
        return self


class DeleteEpochSectionRequest(BaseDTO):
    project_id: str
    recording_id: str
    based_on_revision_id: Optional[str] = None
    section_id: str
    design_revision_id: str
    video_sha256: str
    total_frames: int = Field(ge=0)
    analysis_source_id: str = "original_scene"


class FinalizeEpochSectionsRequest(BaseDTO):
    project_id: str
    recording_id: str
    epoch_revision_id: str
    analysis_source_id: str = "original_scene"


class SetEpochSectionReviewStatusRequest(BaseDTO):
    project_id: str
    recording_id: str
    epoch_revision_id: str
    section_id: str
    review_status: Literal["unreviewed", "confirmed"]
    analysis_source_id: str = "original_scene"


class RestoreGpsEpochSectionRequest(BaseDTO):
    project_id: str
    recording_id: str
    based_on_revision_id: str
    section_id: str
    video_sha256: str
    total_frames: int = Field(ge=0)
    frame_rate: float = Field(30.0, gt=0.0)
    analysis_source_id: str = "original_scene"


class PublishEpochReviewRequest(BaseDTO):
    project_id: str
    recording_id: str
    epoch_revision_id: str
    analysis_source_id: str = "original_scene"


class ReopenEpochSectionsRequest(BaseDTO):
    project_id: str
    recording_id: str
    epoch_revision_id: str
    analysis_source_id: str = "original_scene"


class ExportEpochSectionsRequest(BaseDTO):
    project_id: str
    recording_id: str
    epoch_revision_id: str
    analysis_source_id: str = "original_scene"


class EpochExportResultDTO(BaseDTO):
    export_dir: str
    manifest: EpochExportManifestDTO


# Experiment marker contracts.  Markers record measured positions; rules and
# segmentation previews carry the meaning.  Availability distinguishes a
# missing file (ABSENT), a legal empty table (EMPTY), usable markers (READY),
# a rejected schema (INVALID) and a partly-valid table (PARTIAL).
class MarkerDiagnosticDTO(BaseDTO):
    severity: str
    code: str
    message: str
    marker_id: Optional[str] = None
    row_index: Optional[int] = None


class ExperimentMarkerDTO(BaseDTO):
    marker_id: str
    marker_code: str
    marker_label: str = ""
    project_id: str
    recording_id: str
    origin: str = "import"
    source_file_sha256: str = ""
    source_row_index: Optional[int] = None
    raw_time_value: Optional[str] = None
    raw_time_unit: Optional[str] = None
    raw_clock_domain: Optional[str] = None
    reference_analysis_source_id: str = "original_scene"
    frame_idx: Optional[int] = None
    source_relative_time_us: Optional[int] = None
    pair_key: str = ""
    note: str = ""
    supersedes_marker_id: Optional[str] = None
    tombstone: bool = False
    created_at_utc: str = ""


class MarkerRevisionDTO(BaseDTO):
    schema_version: int = 1
    marker_revision_id: str
    project_id: str
    recording_id: str
    parent_revision_id: Optional[str] = None
    reference_analysis_source_id: str = "original_scene"
    reference_video_sha256: str = ""
    availability: str = "ABSENT"
    row_count: int = Field(0, ge=0)
    valid_row_count: int = Field(0, ge=0)
    profile_snapshot: dict[str, Any] = Field(default_factory=dict)
    source_files: list[dict[str, str]] = Field(default_factory=list)
    diagnostics: list[MarkerDiagnosticDTO] = Field(default_factory=list)
    markers: list[ExperimentMarkerDTO] = Field(default_factory=list)
    created_at_utc: str = ""


class MarkerCandidateDTO(BaseDTO):
    file_name: str
    relative_path: str
    size_bytes: int = Field(0, ge=0)
    sha256: str = ""


class GetExperimentMarkersRequest(BaseDTO):
    project_id: str
    recording_id: str
    analysis_source_id: str = "original_scene"


class GetExperimentMarkersResponse(BaseDTO):
    revision: MarkerRevisionDTO


class ListMarkerCandidatesRequest(BaseDTO):
    project_id: str
    recording_id: str


class ListMarkerCandidatesResponse(BaseDTO):
    candidates: list[MarkerCandidateDTO] = Field(default_factory=list)


class ImportExperimentMarkersRequest(BaseDTO):
    project_id: str
    recording_id: str
    analysis_source_id: str = "original_scene"
    video_sha256: str = ""
    file_path: str
    profile: Optional[dict[str, Any]] = None


class InitializeExperimentMarkersRequest(BaseDTO):
    project_id: str
    recording_id: str
    analysis_source_id: str = "original_scene"
    video_sha256: str = ""


class AddManualMarkerRequest(BaseDTO):
    project_id: str
    recording_id: str
    analysis_source_id: str = "original_scene"
    video_sha256: str = ""
    marker_code: str
    frame_idx: int = Field(ge=0)
    marker_label: str = ""
    note: str = ""
    pair_key: str = ""
    based_on_revision_id: Optional[str] = None


class UpdateManualMarkerRequest(BaseDTO):
    project_id: str
    recording_id: str
    analysis_source_id: str = "original_scene"
    video_sha256: str = ""
    marker_id: str
    marker_code: Optional[str] = None
    frame_idx: Optional[int] = Field(None, ge=0)
    note: Optional[str] = None
    pair_key: Optional[str] = None
    based_on_revision_id: Optional[str] = None


class DeleteManualMarkerRequest(BaseDTO):
    project_id: str
    recording_id: str
    analysis_source_id: str = "original_scene"
    video_sha256: str = ""
    marker_id: str
    based_on_revision_id: Optional[str] = None


class MarkerPairRuleDTO(BaseDTO):
    rule_id: str
    start_code: str
    end_code: str
    pair_group: str = "default"
    factor_id: str
    level_id: str
    ignore_codes: list[str] = Field(default_factory=list)


class MarkerRuleSetDTO(BaseDTO):
    schema_version: int = 1
    rule_revision_id: str
    project_id: str
    design_revision_id: str
    pairing_mode: str = "START_END"
    boundary_policy: str = "LOWER_BOUND_NEXT_FRAME_START"
    rules: list[MarkerPairRuleDTO] = Field(default_factory=list)
    ignore_codes: list[str] = Field(default_factory=list)
    parent_revision_id: Optional[str] = None
    created_at_utc: str = ""


class GetMarkerRuleSetRequest(BaseDTO):
    project_id: str
    design_revision_id: str


class GetMarkerRuleSetResponse(BaseDTO):
    rule_set: Optional[MarkerRuleSetDTO] = None


class SaveMarkerRuleSetRequest(BaseDTO):
    project_id: str
    design_revision_id: str
    rules: list[MarkerPairRuleDTO] = Field(default_factory=list)
    ignore_codes: list[str] = Field(default_factory=list)
    based_on_rule_revision_id: Optional[str] = None


class MarkerProjectionDTO(BaseDTO):
    marker_revision_id: str
    analysis_source_id: str
    analysis_source_kind: str = "original_scene"
    video_sha256: str
    total_frames: int = Field(0, ge=0)
    frame_index_base: int = 0
    time_quality: str = "time_unresolved"
    time_index_id: Optional[str] = None
    mapping_revision_id: Optional[str] = None
    mapping_sha256: Optional[str] = None
    status: str = "READY"
    unresolved_reason: Optional[str] = None


class EpochSegmentationCandidateDTO(BaseDTO):
    candidate_id: str
    rule_id: str
    condition_id: str = ""
    factor_id: str
    level_id: str
    start_marker_id: str
    end_marker_id: Optional[str] = None
    start_frame_idx: int = Field(ge=0)
    end_frame_idx: int = Field(ge=0)
    start_time_us: Optional[int] = None
    end_time_exclusive_us: Optional[int] = None
    time_quality: str = "time_unresolved"
    start_residual_us: Optional[int] = None
    end_residual_us: Optional[int] = None
    warnings: list[str] = Field(default_factory=list)


class GetEpochSegmentationPreviewRequest(BaseDTO):
    project_id: str
    recording_id: str
    analysis_source_id: str = "original_scene"
    analysis_source_kind: str = "original_scene"
    video_sha256: str
    total_frames: int = Field(ge=0)
    frame_index_base: int = 0
    design_revision_id: str
    artifact_paths: dict[str, str] = Field(default_factory=dict)
    marker_revision_id: Optional[str] = None
    rule_revision_id: Optional[str] = None
    segmentation_mode: str = "APPEND_NON_OVERLAPPING"
    excluded_marker_ids: list[str] = Field(default_factory=list)


class EpochSegmentationPreviewDTO(BaseDTO):
    preview_id: str
    project_id: str
    recording_id: str
    analysis_source_id: str
    signature_sha256: str
    projection: MarkerProjectionDTO
    candidates: list[EpochSegmentationCandidateDTO] = Field(default_factory=list)
    warnings: list[MarkerDiagnosticDTO] = Field(default_factory=list)
    errors: list[MarkerDiagnosticDTO] = Field(default_factory=list)
    submittable: bool = False
    existing_section_count: int = Field(0, ge=0)
    overlapping_existing_count: int = Field(0, ge=0)
    created_at_utc: str


class CommitEpochSegmentationRequest(GetEpochSegmentationPreviewRequest):
    expected_signature_sha256: str
    preview_id: str = ""
    replace_batch_signature: Optional[str] = None


class EpochSegmentationReceiptDTO(BaseDTO):
    epoch_revision_id: str
    signature_sha256: str
    created_revision: bool
    kept_section_count: int = Field(0, ge=0)
    replaced_section_count: int = Field(0, ge=0)
    added_section_count: int = Field(0, ge=0)
    revision: EpochSectionRevisionDTO


# GPS track projection (GPS-assisted Epoch annotation).  Read-only: the GPS
# snapshot stays in source/gps.csv and is never rewritten into canonical
# tables; alignment quality is reported instead of guessed.
class GpsTrackPointDTO(BaseDTO):
    t_session_us: int
    timestamp_monotonic_ns: int
    latitude: float
    longitude: float
    altitude_m: Optional[float] = None
    accuracy_m: Optional[float] = None
    speed_mps: Optional[float] = None
    bearing_deg: Optional[float] = None
    provider: Optional[str] = None
    # Time of this fix on the requested analysis source's video. Equal to
    # t_session_us for the original scene; mapped through the frame sync map
    # for a synced source; None where that video has no matching frame.
    source_time_us: Optional[int] = None


class GetGpsTrackRequest(BaseDTO):
    project_id: str
    recording_id: str
    # Fill each point's source_time_us for this source (default: original scene).
    analysis_source_id: Optional[str] = None


class GpsTrackResponse(BaseDTO):
    points: List[GpsTrackPointDTO] = Field(default_factory=list)
    point_count: int = Field(0, ge=0)
    aligned: bool
    # clock_sync_verified | utc_mismatch | failed
    alignment_quality: str
    clock_offset_ns: Optional[int] = None
    origin_ns: Optional[int] = None
    failure_reason: Optional[str] = None
    skipped_rows: int = Field(0, ge=0)
    # scene (original video) | frame_sync_map | unavailable (synced source
    # without a frame sync map: source_time_us is None for every point)
    source_time_basis: str = "scene"


# GPS Geofence-driven Epoch segmentation contracts.
class LatLonPointDTO(BaseDTO):
    lat: float = Field(ge=-90.0, le=90.0)
    lon: float = Field(ge=-180.0, le=180.0)


class GeofenceZoneDTO(BaseDTO):
    zone_id: str = ""
    name: str
    shape: Literal["circle", "polygon"]
    center: Optional[LatLonPointDTO] = None
    radius_m: Optional[float] = None
    vertices: list[LatLonPointDTO] = Field(default_factory=list)
    factor_id: str = ""
    level_id: str = ""
    priority: int = Field(1, ge=1)
    min_dwell_ms: int = Field(500, ge=0)
    gap_merge_ms: int = Field(1500, ge=0)
    buffer_m: float = Field(3.0, ge=0.0)
    color_hex: str = "#F59E0B"
    enabled: bool = True


class ProjectGeofenceSetDTO(BaseDTO):
    schema_version: int = 1
    project_id: str
    geofence_revision_id: str = ""
    design_revision_id: Optional[str] = None
    updated_at_utc: str = ""
    zones: list[GeofenceZoneDTO] = Field(default_factory=list)


class GetGeofenceSetRequest(BaseDTO):
    project_id: str


class SaveGeofenceSetRequest(BaseDTO):
    project_id: str
    design_revision_id: Optional[str] = None
    zones: list[GeofenceZoneDTO] = Field(default_factory=list)


class GeofenceIntervalCandidateDTO(BaseDTO):
    candidate_id: str
    zone_id: str
    zone_name: str
    factor_id: str
    level_id: str
    display_name: str
    color_hex: str = "#F59E0B"
    start_frame_idx: int = Field(ge=0)
    end_frame_idx: int = Field(ge=0)
    start_time_us: int = Field(ge=0)
    end_time_exclusive_us: int = Field(ge=0)
    duration_ms: int = Field(ge=0)
    point_count: int = Field(ge=0)
    overlap_trimmed: bool = False


class PreviewGeofenceEpochsRequest(BaseDTO):
    project_id: str
    recording_id: str
    analysis_source_id: str = "original_scene"
    total_frames: int = Field(0, ge=0)
    frame_rate: Optional[float] = None
    zones: Optional[list[GeofenceZoneDTO]] = None


class GeofenceEpochPreviewDTO(BaseDTO):
    project_id: str
    recording_id: str
    analysis_source_id: str = "original_scene"
    aligned: bool = True
    candidates: list[GeofenceIntervalCandidateDTO] = Field(default_factory=list)
    zone_hit_counts: dict[str, int] = Field(default_factory=dict)
    zone_duration_ms: dict[str, int] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)


class CommitGeofenceEpochsRequest(BaseDTO):
    project_id: str
    recording_id: str = ""
    recording_ids: list[str] = Field(default_factory=list)
    analysis_source_id: str = "original_scene"
    design_revision_id: Optional[str] = None
    replace_previous_gps: bool = True
    zones: Optional[list[GeofenceZoneDTO]] = None


class RecordingGeofenceCommitDTO(BaseDTO):
    recording_id: str
    status: Literal["committed", "skipped", "failed"]
    epoch_revision_id: Optional[str] = None
    added_count: int = Field(0, ge=0)
    kept_manual_count: int = Field(0, ge=0)
    replaced_gps_count: int = Field(0, ge=0)
    reason: Optional[str] = None


class CommitGeofenceEpochsResultDTO(BaseDTO):
    project_id: str
    primary_recording_id: str
    results: list[RecordingGeofenceCommitDTO] = Field(default_factory=list)
    primary_revision: Optional[EpochSectionRevisionDTO] = None
    total_added_count: int = Field(0, ge=0)
    warnings: list[str] = Field(default_factory=list)


# Optional data streams of a recording (GPS, IMU, markers, external video):
# bind a file under any name, unbind, and check it against the recording time.
class StreamStateDTO(BaseDTO):
    role: str  # gps | imu | markers | external_video
    status: str  # native | bound | missing | detached | broken
    origin: Optional[str] = None  # device | binding | legacy_link
    file_name: Optional[str] = None
    reason: Optional[str] = None  # broken: missing | changed | standard_missing
    stale_kinds: list[str] = Field(default_factory=list)
    can_unbind: bool = False


class StreamColumnDTO(BaseDTO):
    name: str
    inferred_type: str
    sample_values: list[str] = Field(default_factory=list)


class StreamFieldDTO(BaseDTO):
    key: str
    required: bool
    kind: str  # time | number | text
    units: list[str] = Field(default_factory=list)
    column: Optional[str] = None
    unit: Optional[str] = None
    confidence: str = "low"  # high | medium | low


class StreamProfileDTO(BaseDTO):
    # Table reader settings, passed back unchanged.
    reader: dict[str, Any]
    columns: dict[str, str] = Field(default_factory=dict)
    units: dict[str, str] = Field(default_factory=dict)


class ClockAlignmentDTO(BaseDTO):
    mode: Literal["same_clock", "utc", "manual"]
    offset_ms: float = 0.0
    session_start_utc: Optional[str] = None


class StreamFileInspectionDTO(BaseDTO):
    role: str
    file_name: str
    columns: list[StreamColumnDTO] = Field(default_factory=list)
    fields: list[StreamFieldDTO] = Field(default_factory=list)
    profile: Optional[StreamProfileDTO] = None
    timeline_available: bool = False
    recording_duration_s: Optional[float] = None
    # The recording records its start in UTC, so "utc" needs no start time.
    recording_start_utc_known: bool = False
    video_width: Optional[int] = None
    video_height: Optional[int] = None
    video_duration_s: Optional[float] = None


class StreamCheckIssueDTO(BaseDTO):
    code: str
    severity: str  # blocking | warning


class StreamPreviewDTO(BaseDTO):
    rows_read: int
    rows_written: int
    skipped: dict[str, int] = Field(default_factory=dict)
    rows_in_recording: int
    inside_ratio: float
    recording_coverage: float
    rate_hz: Optional[float] = None
    issues: list[StreamCheckIssueDTO] = Field(default_factory=list)
    blocking: bool = False
    dependents: list[str] = Field(default_factory=list)
    sample_rows: list[dict[str, str]] = Field(default_factory=list)
    # Recording seconds: the converted rows' span and the recording's own span.
    stream_first_s: Optional[float] = None
    stream_last_s: Optional[float] = None
    recording_start_s: Optional[float] = None
    recording_end_s: Optional[float] = None


class StreamCandidateFileDTO(BaseDTO):
    """A file in the recording's source folder that a stream could use."""

    path: str
    file_name: str
    size_bytes: int = 0
    likeness: Optional[float] = None
    looks_like: Optional[str] = None
    detached_role: Optional[str] = None


class StreamRuleDTO(BaseDTO):
    """A project rule that finds one stream's file in every recording (B5)."""

    role: str
    # "recording": pattern inside each recording folder; "workspace": below the data folder.
    base: Literal["recording", "workspace"] = "recording"
    # POSIX pattern; {participant} and {recording} are replaced per recording.
    pattern: str
    profile: Optional[StreamProfileDTO] = None
    alignment: Optional[ClockAlignmentDTO] = None
    auto_apply: bool = True
    saved_at_utc: Optional[str] = None


class StreamRuleCheckDTO(BaseDTO):
    """One recording in a rule preview."""

    recording_id: str
    participant_id: str = ""
    current_status: str
    # no_match | ambiguous | unchanged | found | ready | warning | blocked | error
    status: str
    files: list[str] = Field(default_factory=list)
    file: Optional[str] = None
    issues: list[str] = Field(default_factory=list)
    dependents: list[str] = Field(default_factory=list)
    rows_in_recording: Optional[int] = None
    inside_ratio: Optional[float] = None
    error_code: Optional[str] = None


class StreamRuleOutcomeDTO(BaseDTO):
    recording_id: str
    status: str  # bound | skipped | failed
    file: Optional[str] = None
    reason: Optional[str] = None
    message: Optional[str] = None
