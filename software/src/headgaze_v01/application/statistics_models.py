"""Versioned domain models for project-level statistics analysis.

The statistics layer deliberately separates a materialized dataset recipe from
the later computation specification.  Source IDs are persisted as opaque IDs;
display labels are never used for compatibility or provenance decisions.
"""

from __future__ import annotations

from enum import StrEnum
import hashlib
import json
from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator

from headgaze_v01.domain.validation import utc_now_iso


def _hash_payload(payload: Any) -> str:
    encoded = json.dumps(payload, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


class AnalysisScope(StrEnum):
    INDIVIDUAL = "INDIVIDUAL"
    GROUP = "GROUP"


# Dataset-shape vocabulary.  ``RECIPE_SCHEMA_VERSION`` marks recipes written
# with the explicit identity/scope contract; recipes without it keep their
# legacy dimension-derived meaning.
RECIPE_SCHEMA_VERSION = 2
ROW_IDENTITIES = frozenset(
    {
        "RECORDING_WIDE",
        "RECORDING_FACTOR",
        "RECORDING_AOI_FACTOR",
        "SUBJECT_FACTOR",
        "SUBJECT_FACTOR_AOI",
        "EVENT",
    }
)
CONDITION_SCOPES = frozenset(
    {
        # Every complete design combination gets a column, whether or not it
        # was annotated for a given recording.
        "ALL_DESIGN_COMBINATIONS",
        # Only conditions that some selected recording actually saved.
        "ANNOTATED_ONLY",
    }
)
AOI_SCOPES = frozenset(
    {
        # Overall condition metrics only; AOI never splits or filters rows.
        "WHOLE_CONDITION",
        # Split rows by the one source-pinned effective AOI assigned to each
        # fixation. Empty assignments remain explicit UNMAPPED rows.
        "EFFECTIVE_FIXATION_AOI",
        # Overall metrics plus the explicitly selected AOIs.
        "SELECTED_AOI",
    }
)


class RecipeValidationStatus(StrEnum):
    VALID = "VALID"
    INVALID = "INVALID"
    STALE = "STALE"


class ValidationSeverity(StrEnum):
    ERROR = "ERROR"
    WARNING = "WARNING"
    INFO = "INFO"


class DatasetExportProfile(BaseModel):
    """Explicit, mutable-at-request-time projection choices for one export.

    A profile is deliberately not part of :class:`StatisticsDatasetRecipe`.
    The recipe describes the immutable source/measure definition; this model
    describes how an already materialised dataset is projected for a target
    consumer.  ``target`` and ``layout`` aliases keep JSON clients written
    against early Page9 prototypes readable while the canonical names make
    the separation unambiguous.
    """

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        populate_by_name=True,
    )

    target_software: str = Field("general_csv", alias="target")
    representation: str = Field("analysis_ready", alias="layout")
    file_format: str = Field("csv", alias="format")
    statistical_use: str = "descriptive"
    missing_encoding: str = "blank"
    include_optional_script: bool = False

    @model_validator(mode="after")
    def normalize_profile(self) -> "DatasetExportProfile":
        # Do not let cosmetic case/whitespace differences produce different
        # manifests or make a repeated export appear semantically different.
        for field in ("target_software", "representation", "file_format", "statistical_use", "missing_encoding"):
            value = str(getattr(self, field) or "").strip()
            if not value:
                raise ValueError(f"{field} must not be empty")
            if field == "missing_encoding":
                value = {"blank": "blank", "na": "NA", "nan": "NaN"}.get(
                    value.casefold(), value
                )
            else:
                value = value.casefold()
            object.__setattr__(self, field, value)
        return self


# Descriptive alias used by some external integrations and hidden contract
# tests.  Keep one implementation so aliases cannot drift.
StatisticsDatasetExportProfile = DatasetExportProfile


class FactorLevel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    level_id: str
    display_name: str
    order: int = Field(ge=0)


class FactorDefinition(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    factor_id: str
    display_name: str
    source_kind: str
    role: str
    levels: tuple[FactorLevel, ...] = ()

    @model_validator(mode="after")
    def validate_levels(self) -> "FactorDefinition":
        ids = [level.level_id for level in self.levels]
        orders = [level.order for level in self.levels]
        if len(ids) != len(set(ids)):
            raise ValueError(f"factor '{self.factor_id}' has duplicate level IDs")
        if len(orders) != len(set(orders)):
            raise ValueError(f"factor '{self.factor_id}' has duplicate level orders")
        return self


class LabelFactorBinding(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    source_kind: str
    source_id: str
    factor_id: str
    level_id: str


class ExclusionRule(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    rule_id: str
    description: str
    field: str
    operator: str
    value: str | float | int | bool | None = None


class RecordingSourceSnapshot(BaseModel):
    """All source versions needed to reproduce one recording's join."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    recording_id: str
    participant_id: str
    # Human-facing source label pinned with the recipe.  Older recipes omit
    # it and remain readable; stable identity always stays in recording_id.
    recording_name: str = ""
    event_run_id: str
    event_run_state: str = "COMPLETED"
    event_algorithm_hash: str = ""
    event_artifacts_available: bool = True
    # Empty mapping pins mean "this recording carries no AOI mapping yet".  The
    # statistics request decides whether that is fatal: overall event/condition
    # measures need no AOI, while any AOI scope or AOI-dependent measure does.
    mapping_lineage_revision_id: str = ""
    mapping_verification_id: str = ""
    mapping_review_data_hash: str = ""
    mapping_status: str = "VERIFIED"
    # New Review workflow provenance.  These fields are optional so datasets
    # and recipes created before mapping-version review remain readable.
    mapping_version_id: Optional[str] = None
    mapping_run_id: Optional[str] = None
    mapping_version_status: Optional[str] = None
    mapping_approved_for_statistics: bool = False
    mapping_review_enabled: bool = False
    mapping_artifact_ref: Optional[str] = None
    # Hash of the resolved EffectiveMappingSnapshot used for this source.
    # ``mapping_review_data_hash`` remains the immutable artifact hash for
    # backward compatibility; this field prevents a tombstone/delta from
    # being bypassed by a statistics reader that only checks raw files.
    mapping_effective_snapshot_hash: Optional[str] = None
    epoch_revision_id: Optional[str] = None
    epoch_revision_state: Optional[str] = None
    epoch_video_sha256: Optional[str] = None
    epoch_frame_index_base: int = 0
    # Immutable Epoch V2 section-revision pin.  Optional defaults keep recipes
    # written before the V2 statistics workflow readable without migration.
    epoch_v2_revision_id: Optional[str] = None
    epoch_v2_revision_status: Optional[str] = None
    epoch_design_revision_id: Optional[str] = None
    epoch_membership_policy: str = "MAX_OVERLAP"
    video_sha256: str
    total_frames: int = Field(ge=0)
    frame_index_base: int = 0
    source_schema_versions: dict[str, str] = Field(default_factory=dict)
    # Recording-level post-Sync source pin.  These fields are optional for
    # recipes created before the AnalysisSource catalog existed.
    analysis_source_id: str = "original_scene"
    analysis_source_kind: str = "original_scene"
    analysis_source_status: str = "ORIGINAL_READY"
    analysis_source_manifest_sha256: Optional[str] = None
    sync_transfer_run_id: Optional[str] = None
    sync_alignment_id: Optional[str] = None
    sync_event_projection_id: Optional[str] = None

    def has_aoi_mapping(self) -> bool:
        """Whether this snapshot pins a verified AOI mapping at all."""

        return bool(
            str(self.mapping_status or "").strip().upper() == "VERIFIED"
            and str(self.mapping_verification_id or "").strip()
            and str(self.mapping_review_data_hash or "").strip()
        )


class StatisticsDatasetRecipe(BaseModel):
    """Immutable source/data-feature definition for one dataset revision."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    recipe_id: str
    revision_id: str
    scope: AnalysisScope
    project_id: str
    participant_id: str
    recording_ids: tuple[str, ...]
    source_snapshots: tuple[RecordingSourceSnapshot, ...]
    factor_definitions: tuple[FactorDefinition, ...]
    label_bindings: tuple[LabelFactorBinding, ...]
    epoch_assignment_policy: str
    aoi_assignment_policy: str
    epoch_priority_order: tuple[str, ...] = ()
    aoi_priority_order: tuple[str, ...] = ()
    exclusion_rules: tuple[ExclusionRule, ...] = ()
    feature_ids: tuple[str, ...] = ()
    # Epoch V2 workflow pins.  ``epoch_design_revision_id`` fixes the project
    # design the selected conditions come from; an empty ``participant_id``
    # means the recipe spans several participants and every source snapshot
    # carries its own identity.  Defaults keep old recipe JSON readable.
    epoch_design_revision_id: Optional[str] = None
    epoch_condition_ids: tuple[str, ...] = ()
    membership_policy: str = "MAX_OVERLAP"
    group_repeated_sections: bool = True
    # Explicit dataset-shape contract.  Empty strings mean "legacy recipe":
    # those predate this contract, so their identity is still derived from the
    # legacy ``dimensions`` field and their meaning never changes on reload.
    # New recipes always state the row identity, so a default recording-wide
    # table cannot silently fall back to participant-level merging.
    row_identity: str = ""
    condition_scope: str = ""
    aoi_scope: str = ""
    selected_aoi_ids: tuple[str, ...] = ()
    recipe_schema_version: int = 0
    # Legacy Page9 export fields are retained only so old recipe JSON remains
    # readable.  They are *not* part of the immutable recipe identity: export
    # target/representation/file format now live in DatasetExportProfile.
    dimensions: tuple[str, ...] = ()
    filters: dict[str, Any] = Field(default_factory=dict)
    aggregation: dict[str, str] = Field(default_factory=dict)
    validity_policy_id: str = "default"
    export_target: str = "general_csv"
    export_layout: str = "long"
    export_include_long: bool = True
    export_include_wide: bool = False
    export_include_dictionary: bool = True
    export_include_exclusions: bool = True
    export_include_readme: bool = True
    export_include_manifest: bool = True
    analysis_schema_hash: str = ""
    recipe_sha256: str = ""
    parent_revision_id: Optional[str] = None
    created_at_utc: str = Field(default_factory=utc_now_iso)

    @model_validator(mode="after")
    def validate_recipe(self) -> "StatisticsDatasetRecipe":
        if len(self.recording_ids) != len(set(self.recording_ids)):
            raise ValueError("recording_ids must be unique")
        if len(self.source_snapshots) != len({item.recording_id for item in self.source_snapshots}):
            raise ValueError("source_snapshots must contain at most one row per recording")
        factor_ids = [factor.factor_id for factor in self.factor_definitions]
        if len(factor_ids) != len(set(factor_ids)):
            raise ValueError("factor IDs must be unique")
        factor_map = {factor.factor_id: factor for factor in self.factor_definitions}
        seen_bindings: set[tuple[str, str, str, str]] = set()
        for binding in self.label_bindings:
            if binding.factor_id not in factor_map:
                raise ValueError(f"binding references unknown factor '{binding.factor_id}'")
            if binding.level_id not in {level.level_id for level in factor_map[binding.factor_id].levels}:
                raise ValueError(f"binding references unknown level '{binding.level_id}'")
            key = (binding.source_kind, binding.source_id, binding.factor_id, binding.level_id)
            if key in seen_bindings:
                raise ValueError("duplicate label factor binding")
            seen_bindings.add(key)
        if self.epoch_assignment_policy == "PRIORITY" and not self.epoch_priority_order:
            raise ValueError("Epoch PRIORITY policy requires a complete priority order")
        if self.aoi_assignment_policy == "PRIORITY" and not self.aoi_priority_order:
            raise ValueError("AOI PRIORITY policy requires a complete priority order")
        if self.row_identity and self.row_identity not in ROW_IDENTITIES:
            raise ValueError(f"unknown row identity '{self.row_identity}'")
        if self.condition_scope and self.condition_scope not in CONDITION_SCOPES:
            raise ValueError(f"unknown condition scope '{self.condition_scope}'")
        if self.aoi_scope and self.aoi_scope not in AOI_SCOPES:
            raise ValueError(f"unknown AOI scope '{self.aoi_scope}'")
        if self.aoi_scope == "SELECTED_AOI" and not self.selected_aoi_ids:
            raise ValueError("SELECTED_AOI scope requires at least one selected AOI")
        if self.aoi_scope and self.aoi_scope != "SELECTED_AOI" and self.selected_aoi_ids:
            raise ValueError("selected AOI IDs require the SELECTED_AOI scope")
        if len(set(self.selected_aoi_ids)) != len(self.selected_aoi_ids):
            raise ValueError("selected AOI IDs must be unique")
        if not self.analysis_schema_hash:
            object.__setattr__(self, "analysis_schema_hash", self.compute_analysis_schema_hash())
        if not self.recipe_sha256:
            object.__setattr__(self, "recipe_sha256", self.compute_recipe_sha256())
        return self

    def schema_payload(self) -> dict[str, Any]:
        return {
            "factor_definitions": [
                {
                    "factor_id": factor.factor_id,
                    "source_kind": factor.source_kind,
                    "role": factor.role,
                    "levels": [level.model_dump(mode="json") for level in factor.levels],
                }
                for factor in self.factor_definitions
            ],
            "label_bindings": [item.model_dump(mode="json") for item in self.label_bindings],
            "epoch_assignment_policy": self.epoch_assignment_policy,
            "aoi_assignment_policy": self.aoi_assignment_policy,
            "epoch_priority_order": list(self.epoch_priority_order),
            "aoi_priority_order": list(self.aoi_priority_order),
            "exclusion_rules": [item.model_dump(mode="json") for item in self.exclusion_rules],
            "feature_ids": list(self.feature_ids),
            # Epoch V2 identity belongs to the immutable schema.  Leaving the
            # design/condition pin out of the hash could make two different
            # factor catalogs look like the same dataset recipe.
            "epoch_design_revision_id": self.epoch_design_revision_id or "",
            "epoch_condition_ids": list(self.epoch_condition_ids),
            "membership_policy": self.membership_policy,
            "group_repeated_sections": self.group_repeated_sections,
            # The dataset shape is part of the analysis schema: two recipes
            # that disagree about row identity, condition coverage or AOI scope
            # must never share an analysis schema hash.
            "row_identity": self.row_identity,
            "condition_scope": self.condition_scope,
            "aoi_scope": self.aoi_scope,
            "selected_aoi_ids": list(self.selected_aoi_ids),
            "recipe_schema_version": int(self.recipe_schema_version or 0),
            "dimensions": list(self.dimensions),
            "filters": self.filters,
            "aggregation": self.aggregation,
            "validity_policy_id": self.validity_policy_id,
        }

    def compute_analysis_schema_hash(self) -> str:
        return _hash_payload(self.schema_payload())

    def compute_recipe_sha256(self) -> str:
        payload = self.model_dump(
            mode="json",
            exclude={
                "analysis_schema_hash",
                "recipe_sha256",
                # Compatibility-only fields; changing export output must not
                # stale or duplicate an immutable materialised dataset.
                "export_target",
                "export_layout",
                "export_include_long",
                "export_include_wide",
                "export_include_dictionary",
                "export_include_exclusions",
                "export_include_readme",
                "export_include_manifest",
            },
        )
        return _hash_payload(payload)


class ValidationFinding(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    severity: ValidationSeverity
    code: str
    recording_id: Optional[str] = None
    factor_id: Optional[str] = None
    feature_id: Optional[str] = None
    message: str
    resolution_action: str
    navigation_target: Optional[str] = None


class RecipeValidationView(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    validation_id: str
    recipe_id: str
    recipe_revision_id: str
    validated_recipe_sha256: str
    status: RecipeValidationStatus
    findings: tuple[ValidationFinding, ...] = ()
    error_count: int = 0
    warning_count: int = 0
    info_count: int = 0
    can_materialize: bool = False


class StatisticsDatasetReadiness(BaseModel):
    """Read-only statistical-shape/QC findings for a materialised dataset.

    This is intentionally a dataset contract rather than a computation
    contract.  It reports shape and provenance risks; it never runs a test or
    infers a p-value.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    dataset_id: str
    project_id: str
    artifact_schema_version: str
    status: str = "READY"
    can_export_analysis_ready: bool = True
    can_export_wide: bool = True
    participant_count: int = Field(default=0, ge=0)
    recording_count: int = Field(default=0, ge=0)
    observed_cell_count: int = Field(default=0, ge=0)
    expected_cell_count: Optional[int] = Field(default=None, ge=0)
    missing_cell_count: int = Field(default=0, ge=0)
    unmapped_row_count: int = Field(default=0, ge=0)
    duplicate_cell_count: int = Field(default=0, ge=0)
    selected_measure_ids: tuple[str, ...] = ()
    findings: tuple[ValidationFinding, ...] = ()
    error_count: int = Field(default=0, ge=0)
    warning_count: int = Field(default=0, ge=0)
    info_count: int = Field(default=0, ge=0)
    generated_at_utc: str = Field(default_factory=utc_now_iso)


class StatisticsDataset(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    dataset_id: str
    recipe_id: str
    recipe_revision_id: str
    project_id: str
    participant_id: str
    analysis_schema_hash: str
    manifest_path: str
    source_snapshot_path: str
    observations_path: str
    cell_summaries_path: str
    quality_report_path: str
    # Materialisation summaries are part of the immutable manifest so the GUI
    # never has to inspect Parquet files or invent placeholder counts.
    participant_count: Optional[int] = None
    recording_count: Optional[int] = None
    row_count: Optional[int] = None
    excluded_row_count: Optional[int] = None
    missing_count: Optional[int] = None
    missing_ratio: Optional[float] = None
    not_applicable_count: Optional[int] = None
    validity_policy_id: str = "default"
    # Added by the dataset-only compiler.  Optional defaults keep manifests
    # written by the earlier frame/cell implementation readable.
    analysis_long_path: Optional[str] = None
    # Optional immutable RTGCT FigureSpec sidecar. Older datasets omit it.
    figure_specs_path: Optional[str] = None
    # Canonical Page9 cell table (one analysis-unit row with measures as
    # columns).  It is optional so immutable v2 datasets remain readable.
    analysis_cell_path: Optional[str] = None
    unmapped_observations_path: Optional[str] = None
    exclusion_report_path: Optional[str] = None
    data_dictionary_path: Optional[str] = None
    data_dictionary_json_path: Optional[str] = None
    artifact_schema_version: str = "analysis-dataset/v2"
    artifact_checksums: dict[str, str] = Field(default_factory=dict)
    metric_ids: tuple[str, ...] = ()
    quality_status: str = "READY"
    source_versions: tuple[dict[str, str], ...] = ()
    # v3 readiness/QC metadata.  Defaults keep immutable v2 manifests
    # readable without an in-place migration.
    unmapped_row_count: int = Field(default=0, ge=0)
    readiness_status: str = "READY"
    readiness_findings: tuple[ValidationFinding, ...] = ()
    created_at_utc: str = Field(default_factory=utc_now_iso)


# ``StatisticsDataset`` is the persisted identity/manifest returned by the
# dataset-only compiler.  These read-only views intentionally sit beside it
# instead of exposing a Parquet reader or filesystem path to the GUI.  Older
# manifests may still serve a preview from the observations artifact.
class StatisticsDatasetSummary(BaseModel):
    """Bounded, path-free summary of one immutable analysis dataset."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    dataset_id: str
    recipe_id: str
    recipe_revision_id: str
    project_id: str
    participant_id: str
    analysis_schema_hash: str
    participant_count: Optional[int] = Field(default=None, ge=0)
    recording_count: Optional[int] = Field(default=None, ge=0)
    row_count: Optional[int] = Field(default=None, ge=0)
    excluded_row_count: Optional[int] = Field(default=None, ge=0)
    missing_count: Optional[int] = Field(default=None, ge=0)
    missing_ratio: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    not_applicable_count: Optional[int] = Field(default=None, ge=0)
    validity_policy_id: str = "default"
    status: str = "READY"
    artifact_schema_version: str = "analysis-dataset/v2"
    metric_ids: tuple[str, ...] = ()
    quality_status: str = "READY"
    source_versions: tuple[dict[str, str], ...] = ()
    artifact_checksums: dict[str, str] = Field(default_factory=dict)
    unmapped_row_count: int = Field(default=0, ge=0)
    readiness_status: str = "READY"
    readiness_findings: tuple[ValidationFinding, ...] = ()
    created_at_utc: str = Field(default_factory=utc_now_iso)


class StatisticsDatasetPreviewPage(BaseModel):
    """A bounded page of materialized rows for Page9 preview."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    dataset_id: str
    columns: tuple[str, ...] = ()
    rows: tuple[dict[str, Any], ...] = ()
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=100, ge=1, le=1000)
    total_rows: int = Field(default=0, ge=0)
    artifact: str = "observations"
    # Representation contract (P4): the request may ask for a specific table
    # shape, and the response states which one it produced together with the
    # column identity and a fingerprint of that shape.  Defaults keep older
    # callers and manifests readable.
    representation: str = ""
    fingerprint: str = ""
    has_more: bool = False
    column_metadata: tuple[dict[str, Any], ...] = ()
    # Immutable JSON-native plot descriptions; widgets render these on the
    # GUI thread and never inspect project artifacts directly.
    figure_specs: tuple[dict[str, Any], ...] = ()
    figure_message: str = ""


class StatisticsDatasetExportOptions(BaseModel):
    """Semantic options for a dataset-only export operation."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    output_directory: str
    project_name: Optional[str] = None
    # ``profile`` is the canonical request state.  The fields below are
    # compatibility aliases for v2 callers and are merged into profile at
    # validation time; the export service never reads recipe export fields.
    profile: Optional[DatasetExportProfile] = None
    target_software: Optional[str] = None
    target: Optional[str] = None
    representation: Optional[str] = None
    file_format: Optional[str] = None
    statistical_use: Optional[str] = None
    include_optional_script: bool = False
    layout: str = "long"
    include_long: bool = True
    include_wide: bool = False
    include_dictionary: bool = True
    include_exclusions: bool = True
    include_readme: bool = True
    include_manifest: bool = True
    # When selected, export creates a dedicated RTGCT directory bundle in
    # addition to the ordinary dataset export. Default false preserves every
    # existing export layout and file name.
    include_rtgct_bundle: bool = False
    # CSV missing-value encoding is deliberately explicit.  ``blank`` is the
    # default used by the UI; ``NA`` and ``NaN`` are available for downstream
    # software that requires a textual sentinel.
    missing_encoding: str = "blank"

    @model_validator(mode="after")
    def resolve_profile(self) -> "StatisticsDatasetExportOptions":
        supplied = self.profile.model_dump(mode="python", by_alias=False) if self.profile else {}
        # Direct fields win over profile fields.  This allows callers to
        # update one projection choice without rebuilding an entire profile.
        direct_target = self.target_software or self.target
        values = {
            "target_software": direct_target or supplied.get("target_software") or "general_csv",
            "representation": self.representation or supplied.get("representation"),
            "file_format": self.file_format or supplied.get("file_format") or "csv",
            "statistical_use": self.statistical_use or supplied.get("statistical_use") or "descriptive",
            "missing_encoding": (
                self.missing_encoding
                if "missing_encoding" in self.model_fields_set
                else supplied.get("missing_encoding") or "blank"
            ),
            "include_optional_script": bool(
                self.include_optional_script or supplied.get("include_optional_script", False)
            ),
        }
        # Explicit legacy layout remains meaningful; an omitted layout is
        # distinguished by model_fields_set so v2 default exports preserve
        # their historical fully-long compatibility behavior.
        if values["representation"] is None:
            values["representation"] = self.layout if "layout" in self.model_fields_set else "analysis_ready"
        object.__setattr__(self, "profile", DatasetExportProfile.model_validate(values))
        return self

    @property
    def export_profile(self) -> DatasetExportProfile:
        """Return the normalized export request profile."""

        # ``resolve_profile`` always sets this for valid instances.  The
        # fallback keeps the property defensive for unusual model.copy calls.
        return self.profile or DatasetExportProfile()


class StatisticsDatasetExportReceipt(BaseModel):
    """Receipt returned only after an export directory is atomically committed."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    export_id: str
    dataset_id: str
    output_directory: str
    manifest_path: str
    artifact_checksums: dict[str, str] = Field(default_factory=dict)
    created_at_utc: str = Field(default_factory=utc_now_iso)


class StatisticsComputationSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    computation_id: str
    dataset_id: str
    metric_id: str
    group_by_factor_ids: tuple[str, ...] = ()
    analysis_unit: str = "CELL_SUMMARY"
    statistical_test: Optional[dict[str, Any]] = None
    multiplicity_family_id: Optional[str] = None
    correction_method: str = "NONE"
    figure_request: Optional[dict[str, Any]] = None
    computation_sha256: str = ""

    @model_validator(mode="after")
    def set_hash(self) -> "StatisticsComputationSpec":
        if not self.computation_sha256:
            payload = self.model_dump(mode="json", exclude={"computation_sha256"})
            object.__setattr__(self, "computation_sha256", _hash_payload(payload))
        return self


class GroupStatisticsComputationRequest(BaseModel):
    """Computation choices applied to several compatible individual datasets."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    computation_id: str
    dataset_ids: tuple[str, ...]
    metric_id: str
    group_by_factor_ids: tuple[str, ...] = ()
    analysis_unit: str = "CELL_SUMMARY"
    statistical_test: Optional[dict[str, Any]] = None
    multiplicity_family_id: Optional[str] = None
    correction_method: str = "NONE"
    figure_request: Optional[dict[str, Any]] = None
    computation_sha256: str = ""

    @model_validator(mode="after")
    def set_hash(self) -> "GroupStatisticsComputationRequest":
        if not self.dataset_ids:
            raise ValueError("Group computation requires at least one dataset")
        if len(self.dataset_ids) != len(set(self.dataset_ids)):
            raise ValueError("Group computation dataset_ids must be unique")
        if not self.computation_sha256:
            payload = self.model_dump(mode="json", exclude={"computation_sha256"})
            object.__setattr__(self, "computation_sha256", _hash_payload(payload))
        return self


class Assignment(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    source_id: str
    assignment_policy: str
    assignment_count: int
    assignment_weight: float
    is_ambiguous: bool
    excluded: bool = False
    exclusion_reason: Optional[str] = None


class StatisticsResultBundle(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    result_bundle_id: str
    dataset_id: str
    dataset_ids: tuple[str, ...] = ()
    computation_sha256: str
    result_path: str
    descriptive_path: str
    inference_path: str
    figure_specs_path: str
    status: str = "READY"
    descriptive_rows: tuple[dict[str, Any], ...] = ()
    inference_rows: tuple[dict[str, Any], ...] = ()
    figure_specs: tuple[dict[str, Any], ...] = ()
    created_at_utc: str = Field(default_factory=utc_now_iso)
