"""Immutable GUI-facing views for the Statistics Analysis workspace."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from hmet_analyzer.application.dto.aoi import AoiDefinitionView
from hmet_analyzer.application.dto.analysis_source import AnalysisSourceView
from hmet_analyzer.application.dto.common import CapabilityState
from headgaze_v01.api.statistics import (
    RecordingSourceSnapshot,
    StatisticsDataset,
    StatisticsDatasetExportOptions,
    StatisticsDatasetRecipe,
)


@dataclass(frozen=True)
class ParticipantChoiceView:
    participant_id: str
    display_name: str
    recording_count: int


@dataclass(frozen=True)
class SourceCandidateView:
    source_id: str
    status: str
    created_at_utc: str = ""
    display_summary: str = ""
    algorithm_hash: str = ""
    suggested: bool = False


@dataclass(frozen=True)
class AoiMappingSourceView:
    recording_id: str
    mapping_lineage_revision_id: str
    mapping_verification_id: str
    mapping_review_data_hash: str
    status: str
    verified_at_utc: Optional[str] = None
    verified_by: Optional[str] = None
    coverage_ratio: Optional[float] = None
    mapping_run_id: Optional[str] = None
    mapping_version_id: Optional[str] = None
    mapping_version_status: Optional[str] = None
    approved_for_statistics: bool = False
    review_enabled: bool = False
    mapping_effective_snapshot_hash: Optional[str] = None
    analysis_source_id: str = "original_scene"
    analysis_source_kind: str = "original_scene"
    source_video_sha256: Optional[str] = None
    transfer_run_id: Optional[str] = None
    alignment_id: Optional[str] = None
    event_projection_id: Optional[str] = None


@dataclass(frozen=True)
class EpochV2LevelView:
    """One immutable level of a project Epoch V2 design factor."""

    level_id: str
    display_name: str
    order: int = 0
    active: bool = True


@dataclass(frozen=True)
class EpochV2FactorView:
    """One immutable factor of the project Epoch V2 design."""

    factor_id: str
    display_name: str
    order: int = 0
    active: bool = True
    levels: tuple[EpochV2LevelView, ...] = ()


@dataclass(frozen=True)
class EpochV2ConditionView:
    """One Factor-Level pair resolved on the Epoch page.

    ``assignments`` contains exactly one ``factor_id -> level_id`` pair for new
    revisions. Historical composite assignments remain readable for review;
    display names are provenance only and never the join key.
    """

    condition_id: str
    display_name: str
    color_hex: str = ""
    assignments: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class EpochV2SectionView:
    """One finalized section interval in the recording's V2 revision."""

    section_id: str
    condition_id: str
    start_frame_idx: int
    end_frame_idx: int
    start_time_us: Optional[int] = None
    end_time_exclusive_us: Optional[int] = None
    time_quality: str = "time_unresolved"


@dataclass(frozen=True)
class EpochV2CatalogView:
    """Read-only Epoch V2 design/condition/section catalog for one recording.

    The catalog is the presentation projection of the immutable V2 store.
    ``status`` mirrors the section revision status; Statistics consumes only
    FINALIZED revisions and reports the real status otherwise.

    ``design_revision_id`` and ``revision_id`` are deliberately separate
    identities: a project may have a design before (or without) a finalized
    section revision for this recording/source.
    """

    recording_id: str
    analysis_source_id: str
    revision_id: str = ""
    design_revision_id: str = ""
    status: str = ""
    finalized: bool = False
    # Why the section revision is missing/unusable.  ``reason_code`` is a
    # stable machine token (NOT_FOUND / SOURCE_MISMATCH / READ_ERROR /
    # DRAFT / DESIGN_UNAVAILABLE / ...); ``unavailable_reason`` stays the
    # human-readable message.  A read failure must never look like "this
    # recording has no intervals".
    reason_code: str = ""
    factors: tuple[EpochV2FactorView, ...] = ()
    conditions: tuple[EpochV2ConditionView, ...] = ()
    sections: tuple[EpochV2SectionView, ...] = ()
    unavailable_reason: Optional[str] = None

    def sections_usable(self) -> bool:
        """Whether this catalog can drive condition statistics today."""

        return bool(self.finalized and self.revision_id)


@dataclass(frozen=True)
class RecordingStatisticsSourceView:
    recording_id: str
    participant_id: str
    # Human-facing source-folder/participant label.  The recording UUID stays
    # in ``recording_id`` for recipe identity and provenance only.
    display_label: str = ""
    event_candidates: tuple[SourceCandidateView, ...] = ()
    aoi_mapping: Optional[AoiMappingSourceView] = None
    video_sha256: str = ""
    total_frames: int = 0
    frame_index_base: int = 0
    status: str = "BLOCKED"
    default_snapshot: Optional[RecordingSourceSnapshot] = None
    # Project-level AOI definitions are included as display metadata only.
    # ``aoi_id`` remains the stable identity in the dataset; Page9 uses this
    # catalog to render names such as ``phone`` in the bounded preview.
    aoi_definitions: tuple[AoiDefinitionView, ...] = ()
    # Capability names are derived by the V01 adapter from the pinned
    # artifacts.  They let the controller re-project metric/preset
    # availability after the participant source list has loaded.
    capabilities: tuple[str, ...] = ()
    # Shared recording-level source catalog used by the Results recipe.  The
    # table keeps source selection separate from event/AOI/Epoch pinning so a
    # dataset can explicitly record original vs synced provenance.
    analysis_sources: tuple[AnalysisSourceView, ...] = ()
    active_analysis_source_id: str = "original_scene"
    active_analysis_source_kind: str = "original_scene"
    # Read-only Epoch V2 design/condition/section catalog for the active
    # source.  A project design may be present before this recording has a
    # V2 section revision; only a finalized recording revision is eligible
    # for Epoch-driven statistics.
    epoch_v2: Optional[EpochV2CatalogView] = None
    # Specific per-recording readiness finding for the current source.
    # ``readiness_code`` is a stable machine token (NO_EVENTS /
    # SOURCE_UNAVAILABLE / SOURCE_INCOMPATIBLE / EPOCH_*); ``""`` means "no
    # finding".  ``readiness_reason`` is the matching one-line human message.
    # These are informational in this step: ``status`` keeps its existing
    # coarse READY/BLOCKED semantics, so a caller must not infer readiness
    # from the code alone.
    readiness_code: str = ""
    readiness_reason: str = ""
    # Whether the AOI mapping for this recording is verified.  Informational
    # only: an unverified mapping never overwrites the primary readiness code;
    # the GUI decides how to render that non-blocking hint.
    aoi_ready: bool = True
    # Another source of this recording that holds the published AOI review,
    # set only when the active source has none.
    aoi_reviewed_source_id: str = ""


@dataclass(frozen=True)
class MetricDescriptorView:
    metric_id: str
    display_name: str
    category: str
    unit: str
    value_type: str
    required_features: tuple[str, ...] = ()
    supported_analysis_units: tuple[str, ...] = ()
    definition: str = ""
    denominator_semantics: str = ""
    availability: bool = True
    unavailable_reason: Optional[str] = None
    version: str = "1"
    producer_version: str = "1"
    zero_semantics: str = "A measured zero is preserved as 0."
    missing_semantics: str = "No valid source observations is represented as MISSING."
    not_applicable_semantics: str = "A cell without the required source is represented as NOT_APPLICABLE."
    analysis_role: str = "dependent"
    dimension_scope: str = "global"
    supported_representations: tuple[str, ...] = (
        "analysis_ready", "psychology_wide", "fully_long"
    )
    default_aggregation: str = "mean"
    measure_level: str = "scale"
    output_kind: str = "scalar"


@dataclass(frozen=True)
class StatisticsPresetView:
    """A versioned recipe template; applying it never persists or runs analysis."""

    preset_id: str
    display_name: str
    description: str
    scope: str = "INDIVIDUAL"
    metric_ids: tuple[str, ...] = ()
    recommended_analysis_unit: str = "CELL_SUMMARY"
    figure_type: str = "bar"
    required_features: tuple[str, ...] = ()
    availability: bool = True
    unavailable_reason: Optional[str] = None
    version: str = "1"


@dataclass(frozen=True)
class GroupCompatibilityView:
    dataset_ids: tuple[str, ...]
    compatible_dataset_ids: tuple[str, ...]
    conflicts: dict[str, tuple[str, ...]] = field(default_factory=dict)
    schema_hash: Optional[str] = None
    can_compute: bool = False
    membership_ready: bool = False
    model_ready: bool = True
    model_block_reason: Optional[str] = None
    participant_contribution_counts: dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class StatisticsDatasetView:
    dataset: StatisticsDataset
    capability: CapabilityState = CapabilityState.REAL


@dataclass(frozen=True)
class StatisticsRecipeView:
    recipe: StatisticsDatasetRecipe
    capability: CapabilityState = CapabilityState.REAL


@dataclass(frozen=True)
class StatisticsExportRequestView:
    project_id: str
    dataset_id: str
    result_bundle_id: str
    output_directory: str
    include_descriptive: bool = True
    include_inference: bool = True
    include_figures: bool = True
    include_audit_report: bool = True


@dataclass(frozen=True)
class StatisticsExportReceiptView:
    export_id: str
    output_directory: str
    manifest_path: str


@dataclass(frozen=True)
class AnalysisDatasetPreviewRequestView:
    """GUI-safe request for a bounded immutable dataset preview.

    The widget carries IDs and pagination only.  It never receives a V01
    ``Path`` or a Parquet reader; the controller resolves this request through
    ``StatisticsPort`` on the worker thread.
    """

    project_id: str
    dataset_id: str
    offset: int = 0
    limit: int = 100
    columns: tuple[str, ...] | None = None
    # Empty keeps the historical artifact preview; explicit Page9 values ask
    # for the canonical recording/factor cell rows, including AOI rows when
    # that grain was materialized. "recording_wide" remains a legacy view.
    representation: str = ""


@dataclass(frozen=True)
class AnalysisDatasetExportRequestView:
    """GUI-safe dataset export command, independent of legacy result bundles."""

    project_id: str
    dataset_id: str
    options: StatisticsDatasetExportOptions


@dataclass(frozen=True)
class AnalysisDatasetExportReceiptView:
    """Receipt that may be rendered after a Page9 export or project reopen.

    The output directory is intentionally retained: it is the user-selected
    destination and is needed for an actionable "open/reuse this bundle"
    message.  No internal project artifact paths cross this DTO boundary.
    """

    export_id: str
    dataset_id: str
    output_directory: str
    manifest_path: str
    artifact_checksums: dict[str, str] = field(default_factory=dict)
    created_at_utc: str = ""
