"""AOI Data Models, DTOs, and State Enums."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import StrEnum
from typing import Any, Literal, Optional
from pydantic import BaseModel, ConfigDict, Field, model_validator

from headgaze_v01.application.aoi.review_hint import ReviewHint


# Recording-level pointer file written by the AOI Review "review complete"
# step.  Consumers resolve the published mapping record through this single
# schema instead of guessing the latest mapping run.
PUBLISHED_MAPPING_SCHEMA_VERSION = "aoi_published_mapping_v1"
PUBLISHED_MAPPING_FILE_NAME = "published_mapping.json"


class TrackState(StrEnum):
    VISIBLE = "VISIBLE"
    NOT_VISIBLE = "NOT_VISIBLE"
    UNKNOWN = "UNKNOWN"


class ReviewStatus(StrEnum):
    UNREVIEWED = "UNREVIEWED"
    REVIEWED = "REVIEWED"
    VERIFIED = "VERIFIED"


class RecordingAoiStatus(StrEnum):
    NOT_TRACKED = "NOT_TRACKED"
    TRACKING = "TRACKING"
    TRACKED = "TRACKED"
    REVIEWING = "REVIEWING"
    VERIFIED = "VERIFIED"


class MaskSource(StrEnum):
    AUTO = "AUTO"
    MANUAL = "MANUAL"
    SAM_REFINED = "SAM_REFINED"
    RETRACKED = "RETRACKED"


class AoiScopeMode(StrEnum):
    ALL = "ALL"
    EXPLICIT = "EXPLICIT"


class AoiReferenceRole(StrEnum):
    CANONICAL = "CANONICAL"
    OVERRIDE = "OVERRIDE"


class TrackingExecutionState(StrEnum):
    """Lifecycle of one recording/AOI tracking unit."""

    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    PARTIAL = "PARTIAL"
    CANCELLED = "CANCELLED"
    FAILED = "FAILED"


class TrackingReviewState(StrEnum):
    """Independent human-review state for a completed tracking unit."""

    UNREVIEWED = "UNREVIEWED"
    NEEDS_REVIEW = "NEEDS_REVIEW"
    APPROVED = "APPROVED"


class TrackingRangeMode(StrEnum):
    FULL_VIDEO = "FULL_VIDEO"
    ANCHOR_TO_END = "ANCHOR_TO_END"
    CUSTOM = "CUSTOM"


class MappingVersionStatus(StrEnum):
    """Lifecycle state for an immutable mapping snapshot."""

    ORIGINAL = "original"
    RECOMPUTED = "recomputed"
    NEEDS_VERIFICATION = "needs_verification"
    APPROVED = "approved"
    SUPERSEDED = "superseded"
    FAILED = "failed"


class ReviewSessionStatus(StrEnum):
    """Lifecycle state for one review of one mapping version."""

    PENDING = "pending"
    IN_REVIEW = "in_review"
    NEEDS_RECOMPUTE = "needs_recompute"
    RECOMPUTED = "recomputed"
    APPROVED = "approved"


class ReviewIssueStatus(StrEnum):
    """Decision state for one review issue."""

    OPEN = "open"
    CONFIRMED_OK = "confirmed_ok"
    CORRECTION_CREATED = "correction_created"
    FOLLOW_UP = "follow_up"
    RESOLVED = "resolved"


class ConfidenceLevel(StrEnum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"
    MISSING = "missing"


class CorrectionStatus(StrEnum):
    DRAFT = "draft"
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class ReviewEditType(StrEnum):
    """A non-destructive edit recorded by AOI Review."""

    UNASSIGN = "UNASSIGN"
    REBUILD = "REBUILD"
    # Page7 fixation review decisions.  These operations update the
    # fixation-level effective assignment table and never invoke a tracking
    # or segmentation backend.
    ASSIGN_FIXATION_AOI = "ASSIGN_FIXATION_AOI"
    # Fixation-level clear: the fixation keeps existing, but its effective AOI
    # becomes null and it contributes to no AOI hit/dwell count.  This is
    # deliberately distinct from MARK_NON_FIXATION (which removes the fixation
    # itself from AOI attribution) and from the legacy object-level UNASSIGN.
    UNASSIGN_FIXATION_AOI = "UNASSIGN_FIXATION_AOI"
    MARK_NON_FIXATION = "MARK_NON_FIXATION"
    RESTORE_AUTO_DECISION = "RESTORE_AUTO_DECISION"


class ReviewDraftStatus(StrEnum):
    """Lifecycle of a review edit before and after batch execution."""

    DRAFT = "draft"
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    WITHDRAWN = "withdrawn"


class ReviewBatchStatus(StrEnum):
    """Lifecycle of one immutable set of review edit drafts."""

    DRAFT = "draft"
    PENDING = "pending"
    RUNNING = "running"
    # A process restart can leave a persisted batch between the running
    # marker and its per-recording commit.  This is deliberately distinct
    # from FAILED/CANCELLED: recovery has not observed a model or validation
    # failure and the uncommitted items remain retryable.
    INTERRUPTED = "interrupted"
    PARTIAL = "partial"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class MappingAssignmentStatus(StrEnum):
    """AOI assignment state, independent from the existence of a mask object."""

    AUTO = "AUTO"
    MANUAL = "MANUAL"
    MANUAL_UNASSIGNED = "MANUAL_UNASSIGNED"
    MODEL_SUGGESTED = "MODEL_SUGGESTED"
    MANUAL_NON_FIXATION = "MANUAL_NON_FIXATION"


class ReferenceSourceType(StrEnum):
    IMAGE = "IMAGE"
    VIDEO_FRAME = "VIDEO_FRAME"


class AoiPhotoBackend(StrEnum):
    """Photo matching backend selected for a source-pinned photo set."""

    REFERENCE_V3 = "REFERENCE_V3"
    CUSTOM_YOLO_SEG = "CUSTOM_YOLO_SEG"


class AoiModelReadiness(StrEnum):
    """Backend activation state, separate from effect-quality assessment."""

    UNTRAINED = "UNTRAINED"
    NEEDS_VALIDATION = "NEEDS_VALIDATION"
    READY = "READY"
    STALE = "STALE"


class AoiPhotoAssetProvenance(BaseModel):
    """Hashes for the raw input and the exact normalized/photo mask assets."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    raw_source_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    normalized_source_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    mask_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    object_sha256: Optional[str] = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    width_px: int = Field(gt=0)
    height_px: int = Field(gt=0)


class AoiPhotoReferenceSet(BaseModel):
    """Immutable photo references bound to one AOI variant and source."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal[1] = 1
    reference_set_id: str
    revision: int = Field(ge=1)
    reference_ids: tuple[str, ...] = Field(min_length=1)
    canonical_reference_id: str
    backend: AoiPhotoBackend
    backend_revision: str
    model_revision_id: Optional[str] = None
    model_status: AoiModelReadiness
    model_sha256: Optional[str] = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    analysis_source_id: str = "original_scene"
    analysis_source_kind: str = "original_scene"
    training_image_count: int = Field(ge=1)

    @model_validator(mode="after")
    def validate_reference_set(self) -> "AoiPhotoReferenceSet":
        if len(set(self.reference_ids)) != len(self.reference_ids):
            raise ValueError("photo reference_set contains duplicate reference ids")
        if self.canonical_reference_id not in self.reference_ids:
            raise ValueError("canonical reference must belong to reference_set")
        if self.training_image_count != len(self.reference_ids):
            raise ValueError("training image count must match the bound reference ids")
        return self


class SemanticAoiBinding(BaseModel):
    """Binding of an AOI variant to a pretrained semantic detection model."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal[1] = 1
    binding_id: str
    model_asset_id: str
    model_revision: str = "main"
    canonical_semantic_key: str
    raw_class_names: tuple[str, ...] = Field(default_factory=tuple)
    mapping_version: str = "v1"
    status: str = "READY"


class AoiLibraryMigrationRecord(BaseModel):
    """One explicit persisted schema transition for the AOI Library."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    from_schema_version: int = Field(ge=1)
    to_schema_version: int = Field(ge=1)
    migrated_at_utc: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    migration_id: str


class AoiLibraryEnvelope(BaseModel):
    """Versioned, strict top-level AOI Library document."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[2, 3] = 3
    migration_history: list[AoiLibraryMigrationRecord] = Field(default_factory=list)
    aois: list["AoiDefinition"] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_unique_aoi_ids(self) -> "AoiLibraryEnvelope":
        identifiers = [item.aoi_id for item in self.aois]
        if len(set(identifiers)) != len(identifiers):
            raise ValueError("AOI library contains duplicate AOI ids")
        return self

    @model_validator(mode="after")
    def validate_parent_hierarchy(self) -> "AoiLibraryEnvelope":
        by_id = {item.aoi_id: item for item in self.aois}
        for item in self.aois:
            if not item.parent_aoi_id:
                continue
            if item.parent_aoi_id not in by_id:
                raise ValueError(
                    f"AOI '{item.aoi_id}' references unknown parent_aoi_id '{item.parent_aoi_id}'."
                )
            visited = {item.aoi_id}
            curr = item.parent_aoi_id
            while curr:
                if curr in visited:
                    raise ValueError(
                        f"Cycle detected in AOI parent hierarchy involving '{curr}'."
                    )
                visited.add(curr)
                parent = by_id.get(curr)
                curr = parent.parent_aoi_id if parent else None
        return self


class AoiReference(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reference_id: str
    source_type: ReferenceSourceType
    image_rel_path: str
    mask_rle: Optional[str] = None
    created_at_utc: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    # A reference is source-scoped.  Legacy records omit these fields and are
    # interpreted as original_scene by the resolver; external references must
    # carry the immutable Sync source identity and its input lineage.
    analysis_source_id: str = "original_scene"
    analysis_source_kind: str = "original_scene"
    source_video_sha256: Optional[str] = None
    transfer_run_id: Optional[str] = None
    alignment_id: Optional[str] = None
    event_projection_id: Optional[str] = None
    video_identity_key: Optional[str] = None
    derived_from_reference_id: Optional[str] = None
    reference_origin_source_id: Optional[str] = None
    reuse_reason: Optional[str] = None
    rebound_at_utc: Optional[str] = None
    rebound_frame_method: Optional[str] = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    photo_asset: Optional[AoiPhotoAssetProvenance] = None


class AoiRecordingOverride(BaseModel):
    model_config = ConfigDict(extra="forbid")

    recording_id: str
    reference_id: str
    anchor_id: Optional[str] = None
    frame_idx: int
    active: bool = True
    parent_reference_id: Optional[str] = None
    parent_revision: Optional[int] = None


class AoiVariant(BaseModel):
    model_config = ConfigDict(extra="forbid")

    variant_id: str
    scope_mode: AoiScopeMode = AoiScopeMode.ALL
    recording_ids: list[str] = Field(default_factory=list)
    canonical_recording_id: Optional[str] = None
    canonical_reference_id: Optional[str] = None
    active: bool = True
    overrides: list[AoiRecordingOverride] = Field(default_factory=list)
    # Variants are independently resolved per analysis source.  Keeping the
    # source pin on the variant prevents an external source from falling back
    # to an original-scene canonical reference.
    analysis_source_id: str = "original_scene"
    analysis_source_kind: str = "original_scene"
    photo_reference_set: Optional[AoiPhotoReferenceSet] = None
    semantic_binding: Optional[SemanticAoiBinding] = None

    @model_validator(mode="after")
    def validate_variant_bindings(self) -> "AoiVariant":
        photo_set = self.photo_reference_set
        if photo_set is not None and (
            photo_set.analysis_source_id != self.analysis_source_id
            or photo_set.analysis_source_kind != self.analysis_source_kind
        ):
            raise ValueError("photo reference set source must match its variant source")
        if self.photo_reference_set is not None and self.semantic_binding is not None:
            raise ValueError(
                "A variant cannot have both a photo reference set and a semantic binding."
            )
        if self.semantic_binding is not None:
            if self.canonical_reference_id is not None:
                raise ValueError("Semantic variants cannot have a canonical reference id.")
            if self.overrides:
                raise ValueError("Semantic variants cannot have overrides.")
        return self


class AoiDefinition(BaseModel):
    model_config = ConfigDict(extra="forbid")

    aoi_id: str
    name: str
    description: str = ""
    color_hex: str = "#3B82F6"
    enabled: bool = True
    parent_aoi_id: Optional[str] = None
    # A semantic-only AOI is a project-level user taxonomy entry.  It has no
    # visual reference or recording group until a later semantic pipeline
    # resolves fixation candidates against it.
    semantic_label: Optional[str] = None
    references: list[AoiReference] = Field(default_factory=list)
    variants: list[AoiVariant] = Field(default_factory=list)
    created_at_utc: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    updated_at_utc: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )

    @model_validator(mode="after")
    def validate_parent_self(self) -> "AoiDefinition":
        if self.parent_aoi_id is not None and self.parent_aoi_id == self.aoi_id:
            raise ValueError(f"AOI '{self.aoi_id}' cannot reference itself as parent_aoi_id.")
        return self

    @model_validator(mode="after")
    def validate_photo_reference_sets(self) -> "AoiDefinition":
        references = {item.reference_id: item for item in self.references}
        for variant in self.variants:
            photo_set = variant.photo_reference_set
            if photo_set is None:
                continue
            if len(references) != len(self.references):
                raise ValueError("photo AOI reference ids must be unique")
            if variant.canonical_reference_id != photo_set.canonical_reference_id:
                raise ValueError("variant canonical reference must match photo reference set")
            for reference_id in photo_set.reference_ids:
                reference = references.get(reference_id)
                if reference is None:
                    raise ValueError("photo reference set contains a missing reference")
                if reference.source_type is not ReferenceSourceType.IMAGE:
                    raise ValueError("photo reference set may only contain IMAGE references")
                if reference.photo_asset is None:
                    raise ValueError("photo references require asset provenance")
                if (
                    reference.analysis_source_id != photo_set.analysis_source_id
                    or reference.analysis_source_kind != photo_set.analysis_source_kind
                ):
                    raise ValueError("photo reference source must match its set source")
        return self


AoiLibraryEnvelope.model_rebuild()


class AoiAnchor(BaseModel):
    model_config = ConfigDict(extra="forbid")

    aoi_id: str
    recording_id: str
    frame_idx: int
    mask_rle: str
    anchor_id: Optional[str] = None
    frame_time_us: Optional[int] = None
    variant_id: Optional[str] = None
    reference_id: Optional[str] = None
    reference_role: Optional[AoiReferenceRole] = None
    localization_method: Optional[str] = None
    localization_score: Optional[float] = None
    source_recording_id: Optional[str] = None
    source_frame_idx: Optional[int] = None
    analysis_source_id: str = "original_scene"
    analysis_source_kind: str = "original_scene"
    source_video_sha256: Optional[str] = None
    transfer_run_id: Optional[str] = None
    alignment_id: Optional[str] = None
    event_projection_id: Optional[str] = None
    video_identity_key: Optional[str] = None
    derived_from_anchor_id: Optional[str] = None
    reference_origin_source_id: Optional[str] = None
    reuse_reason: Optional[str] = None
    rebound_at_utc: Optional[str] = None
    created_at_utc: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )


class AoiTrackState(BaseModel):
    model_config = ConfigDict(extra="forbid")

    recording_id: str
    frame_idx: int
    aoi_id: str
    run_id: Optional[str] = None
    frame_time_us: Optional[int] = None
    frame_pts: Optional[int] = None
    state: TrackState
    active_revision: Optional[int] = None
    model_score_raw: Optional[float] = None
    quality_score: Optional[float] = None
    review_priority: float = 0.0
    review_status: ReviewStatus = ReviewStatus.UNREVIEWED
    # Tracking output is source-scoped.  These fields are optional for
    # legacy original-scene artifacts, but are mandatory in practice for a
    # synced external run so a consumer cannot mistake action-frame masks
    # for scene-frame masks.
    analysis_source_id: str = "original_scene"
    analysis_source_kind: str = "original_scene"
    source_video_sha256: Optional[str] = None
    transfer_run_id: Optional[str] = None
    alignment_id: Optional[str] = None
    event_projection_id: Optional[str] = None
    updated_at_utc: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )


class AoiMaskRevision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    recording_id: str
    frame_idx: int
    aoi_id: str
    # Object identity is deliberately independent from AOI classification.
    # Legacy artifacts omit this field and are normalized with a stable
    # event/fixation/candidate identity by the Review resolver.
    object_id: Optional[str] = None
    frame_time_us: Optional[int] = None
    frame_pts: Optional[int] = None
    revision: int
    is_active: bool
    source: MaskSource
    mask_height: int
    mask_width: int
    rle_counts: str
    bbox_x: Optional[int] = None
    bbox_y: Optional[int] = None
    bbox_w: Optional[int] = None
    bbox_h: Optional[int] = None
    centroid_x: Optional[float] = None
    centroid_y: Optional[float] = None
    area: int = 0
    model_score_raw: Optional[float] = None
    parent_revision: Optional[int] = None
    run_id: Optional[str] = None
    analysis_source_id: str = "original_scene"
    analysis_source_kind: str = "original_scene"
    source_video_sha256: Optional[str] = None
    transfer_run_id: Optional[str] = None
    alignment_id: Optional[str] = None
    event_projection_id: Optional[str] = None
    created_at_utc: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )


class AoiCorrection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    correction_id: str
    recording_id: str
    aoi_id: str
    mode: str  # FRAME_MANUAL, FRAME_SAM, RANGE_RETRACK, ROLLBACK
    anchor_frame: int
    range_start: int
    range_end: int
    old_run_id: Optional[str] = None
    new_run_id: Optional[str] = None
    created_at_utc: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )


class MappingVersion(BaseModel):
    """Immutable metadata for one mapping snapshot in a version lineage."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    version_id: str
    mapping_run_id: str
    parent_version_id: Optional[str] = None
    branch_name: str = "main"
    version_number: int = 0
    status: MappingVersionStatus = MappingVersionStatus.ORIGINAL
    created_at_utc: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    created_by: Optional[str] = None
    source: str = "legacy_mapping"
    approved_for_statistics: bool = False
    artifact_ref: Optional[str] = None
    # A commit idempotency key is part of the immutable version metadata.  It
    # prevents a retry after a process crash from creating a second child.
    idempotency_key: Optional[str] = None
    commit_payload_hash: Optional[str] = None
    artifact_content_hashes: dict[str, str] = Field(default_factory=dict)
    source_bundle_hash: Optional[str] = None
    operation_manifest_ref: Optional[str] = None
    # A mapping version may be published independently for the original scene
    # and for a Sync-derived external source.  Keep the source pin on the
    # immutable graph node, not only in a mutable active-source selector.
    analysis_source_id: str = "original_scene"
    analysis_source_kind: str = "original_scene"
    source_video_sha256: Optional[str] = None
    transfer_run_id: Optional[str] = None
    alignment_id: Optional[str] = None
    event_projection_id: Optional[str] = None

    @model_validator(mode="after")
    def validate_lineage(self) -> "MappingVersion":
        if self.version_number < 0:
            raise ValueError("version_number must be non-negative")
        if self.version_number == 0 and self.parent_version_id is not None:
            raise ValueError("version zero cannot have a parent_version_id")
        if self.version_number > 0 and not self.parent_version_id:
            raise ValueError("child versions require parent_version_id")
        if self.approved_for_statistics and self.status is not MappingVersionStatus.APPROVED:
            raise ValueError("approved versions must have APPROVED status")
        return self


class MappingBranch(BaseModel):
    """Named, non-destructive head pointer over a mapping version lineage."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    branch_id: str
    mapping_run_id: str
    name: str
    base_version_id: str
    head_version_id: str
    created_at_utc: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    created_by: Optional[str] = None
    archived: bool = False


class ReviewSession(BaseModel):
    """Persisted review context for one mapping run and selected version."""

    model_config = ConfigDict(extra="forbid")

    review_session_id: str
    mapping_run_id: str
    version_id: str
    reviewer: Optional[str] = None
    status: ReviewSessionStatus = ReviewSessionStatus.PENDING
    started_at_utc: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    completed_at_utc: Optional[str] = None


class PublishedMappingPointer(BaseModel):
    """Recording-level pointer to the published Review mapping record.

    Written only by the AOI Review "confirm review complete" step, after the
    head version has been approved.  Epoch, statistics and the default mapping
    load resolve their version through this file, so a published Review result
    becomes the single default source without rewriting history.
    """

    model_config = ConfigDict(extra="forbid")

    schema_version: str = PUBLISHED_MAPPING_SCHEMA_VERSION
    analysis_source_id: str = "original_scene"
    analysis_source_kind: str = "original_scene"
    mapping_run_id: str
    version_id: str
    parent_version_id: Optional[str] = None
    review_session_id: Optional[str] = None
    published_at_utc: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    published_by: Optional[str] = None
    total_fixation_count: int = 0
    confirmed_fixation_count: int = 0
    effective_fixation_count: int = 0
    artifact_index_sha256: Optional[str] = None
    manifest_sha256: Optional[str] = None

    @model_validator(mode="after")
    def validate_pointer(self) -> "PublishedMappingPointer":
        if not str(self.mapping_run_id).strip():
            raise ValueError("published mapping pointer requires mapping_run_id")
        if not str(self.version_id).strip():
            raise ValueError("published mapping pointer requires version_id")
        if self.total_fixation_count < 0 or self.confirmed_fixation_count < 0:
            raise ValueError("published mapping counts must not be negative")
        if self.confirmed_fixation_count > max(self.total_fixation_count, 0):
            raise ValueError("confirmed fixations cannot exceed total fixations")
        return self


class ReviewIssue(BaseModel):
    """A system- or reviewer-created issue that does not mutate mapping data."""

    model_config = ConfigDict(extra="forbid")

    issue_id: str
    review_session_id: str
    aoi_id: Optional[str] = None
    start_frame: int
    end_frame: int
    anchor_frame: Optional[int] = None
    issue_type: str
    severity: str
    source: str
    confidence_min: Optional[float] = None
    status: ReviewIssueStatus = ReviewIssueStatus.OPEN
    note: Optional[str] = None
    correction_request_id: Optional[str] = None
    created_at_utc: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    updated_at_utc: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )

    @model_validator(mode="after")
    def validate_frame_range(self) -> "ReviewIssue":
        if self.start_frame < 0 or self.end_frame < 0:
            raise ValueError("start_frame and end_frame must be non-negative")
        if self.start_frame > self.end_frame:
            raise ValueError("start_frame must be less than or equal to end_frame")
        if self.anchor_frame is not None and not self.start_frame <= self.anchor_frame <= self.end_frame:
            raise ValueError("anchor_frame must be inside the issue frame range")
        if self.confidence_min is not None and not 0.0 <= self.confidence_min <= 1.0:
            raise ValueError("confidence_min must be between 0.0 and 1.0")
        return self


class ConfidenceSample(BaseModel):
    """One normalized frame-level confidence value for timeline use."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    frame_index: int
    aoi_id: str
    confidence: Optional[float] = None
    level: ConfidenceLevel


class ConfidenceInterval(BaseModel):
    """A contiguous confidence run suitable for a zoomed-out timeline."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    start_frame: int
    end_frame: int
    aoi_id: str
    level: ConfidenceLevel
    min_confidence: Optional[float] = None

    @model_validator(mode="after")
    def validate_range(self) -> "ConfidenceInterval":
        if self.start_frame < 0 or self.end_frame < self.start_frame:
            raise ValueError("confidence interval frame range is invalid")
        return self


class CorrectionRange(BaseModel):
    """Inclusive IN/Anchor/OUT range for one correction request."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    start_frame: int
    anchor_frame: int
    end_frame: int

    @model_validator(mode="after")
    def validate_order(self) -> "CorrectionRange":
        if self.start_frame < 0 or self.anchor_frame < 0:
            raise ValueError("start_frame and anchor_frame must be non-negative")
        if self.end_frame < 0:
            raise ValueError("end_frame must be non-negative")
        if self.start_frame > self.anchor_frame:
            raise ValueError("start_frame must be less than or equal to anchor_frame")
        if self.anchor_frame > self.end_frame:
            raise ValueError("anchor_frame must be less than or equal to end_frame")
        return self


class CorrectionRequest(BaseModel):
    """Persisted correction intent; creating it never runs inference."""

    model_config = ConfigDict(extra="forbid")

    correction_id: str
    mapping_run_id: str
    branch_id: str
    base_version_id: str
    issue_id: Optional[str] = None
    aoi_id: str
    start_frame: int
    anchor_frame: int
    end_frame: int
    method: str
    seed_mask_reference: str
    status: CorrectionStatus = CorrectionStatus.PENDING
    created_at_utc: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    updated_at_utc: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    error_message: Optional[str] = None
    new_version_id: Optional[str] = None

    @property
    def parent_version_id(self) -> str:
        """Compatibility alias used by lineage-oriented callers."""
        return self.base_version_id

    @model_validator(mode="after")
    def validate_request_range(self) -> "CorrectionRequest":
        CorrectionRange(
            start_frame=self.start_frame,
            anchor_frame=self.anchor_frame,
            end_frame=self.end_frame,
        )
        if not self.aoi_id.strip():
            raise ValueError("aoi_id must not be empty")
        if not self.method.strip():
            raise ValueError("method must not be empty")
        if not self.seed_mask_reference.strip():
            raise ValueError("seed_mask_reference must not be empty")
        return self


class ReviewSourceArtifact(BaseModel):
    """One immutable input artifact included in a Review source snapshot."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    relative_path: str
    sha256: str = ""
    size_bytes: int = 0
    file_kind: str = "source"


class ReviewSourceSnapshot(BaseModel):
    """The exact source lineage used by one Review session."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: str = "1.0"
    project_id: str
    recording_id: str
    video_sha256: str
    analysis_source_id: str = "original_scene"
    analysis_source_kind: str = "original_scene"
    source_status: str = "ORIGINAL_READY"
    source_manifest_sha256: str = ""
    transfer_run_id: str = ""
    alignment_id: str = ""
    event_projection_id: str = ""
    source_bundle_hash: str = ""
    source_bundle: tuple[ReviewSourceArtifact, ...] = ()
    video_width: int = 0
    video_height: int = 0
    total_frames: int = 0
    frame_index_base: int = 0
    event_run_id: str = ""
    base_fixation_run_id: str = ""
    mapping_run_id: str = ""
    matching_run_ids: tuple[str, ...] = ()
    # The V3 writer stores fixation attribution and AOI matches in one
    # immutable run bundle and may not have a separate event/fixation run.
    # Keep its real pipeline and artifact-index digest on the snapshot rather
    # than inventing legacy run identities.
    mapping_pipeline: str = ""
    mapping_artifact_index_sha256: str = ""
    original_version_id: str | None = None
    current_version_id: str | None = None
    snapshot_hash: str = ""

    @model_validator(mode="after")
    def validate_snapshot(self) -> "ReviewSourceSnapshot":
        if not self.project_id.strip() or not self.recording_id.strip():
            raise ValueError("Review source snapshot requires project and recording IDs")
        if self.video_width < 0 or self.video_height < 0 or self.total_frames < 0:
            raise ValueError("Review source dimensions and frame count must be non-negative")
        if self.frame_index_base != 0:
            raise ValueError("frame_index_base must be 0")
        return self


class MappingAssignment(BaseModel):
    """AOI assignment for a mask object on one frame.

    The object key is stable across Review revisions while ``aoi_id`` may be
    cleared by an UNASSIGN tombstone.  This avoids recreating the parent AOI
    match when an operator removes only its classification.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    object_id: str
    frame_index: int
    aoi_id: str | None = None
    assignment_status: MappingAssignmentStatus = MappingAssignmentStatus.AUTO
    fixation_id: str | None = None
    event_run_id: str | None = None
    candidate_aoi_ids: tuple[str, ...] = ()
    semantic_label: str | None = None
    source: str = "legacy_mapping"
    supersedes_object_id: str | None = None

    @model_validator(mode="after")
    def validate_assignment(self) -> "MappingAssignment":
        # V3 fixation results intentionally have no selected candidate track.
        # An empty object key is valid only when the stable fixation identity
        # is present; legacy object edits still require their object key.
        if not self.object_id.strip() and not self.fixation_id:
            raise ValueError("object_id or fixation_id must not be empty")
        if self.frame_index < 0:
            raise ValueError("frame_index must be non-negative")
        return self


class ReviewFixationView(BaseModel):
    """Complete fixation membership used by the Page7 frame selector."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    fixation_id: str
    event_run_id: str
    start_frame: int
    end_frame: int
    onset_us: int | None = None
    offset_us: int | None = None
    x_px: float | None = None
    y_px: float | None = None
    object_ids: tuple[str, ...] = ()
    assignments: tuple[MappingAssignment, ...] = ()
    # Immutable V3 result and the current effective Review decision are kept
    # side by side so manual edits never erase model evidence.
    automatic_aoi_id: str | None = None
    automatic_status: str | None = None
    automatic_confidence: float | None = None
    # V3's confidence category (HIGH/MEDIUM/LOW), kept apart from the numeric
    # match score.  ``None`` means the source carries no category; consumers
    # must not infer one from the score.
    automatic_confidence_class: str | None = None
    automatic_reason: str | None = None
    # Derived from the saved run on read and left out of the snapshot hash.
    # ``None``: the run has no saved cutoffs or evidence (see review_hint.py).
    review_hint: ReviewHint | None = None
    effective_decision: str = "AUTO"
    effective_aoi_id: str | None = None
    effective_reason: str | None = None
    decision_source: str = "AUTO_V3"
    decision_version_id: str | None = None

    @model_validator(mode="after")
    def validate_fixation(self) -> "ReviewFixationView":
        # Stable fixation identity is sufficient for V3 results.  V3 maps
        # synced action fixations directly and legitimately has no event-run
        # ID; consumers must not synthesize one from a mapping or projection.
        if not self.fixation_id.strip():
            raise ValueError("fixation ID must not be empty")
        if self.start_frame < 0 or self.end_frame < self.start_frame:
            raise ValueError("fixation frame range is invalid")
        return self


class FrameRangeSelection(BaseModel):
    """Canonical, possibly non-contiguous inclusive frame selection."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    ranges: tuple[tuple[int, int], ...] = ()
    fixation_ids: tuple[str, ...] = ()
    event_run_id: str = ""
    source_fingerprint: str = ""
    generation: int = 0
    frame_index_base: int = 0
    total_frames: int | None = None

    @model_validator(mode="after")
    def normalize_selection(self) -> "FrameRangeSelection":
        normalized: list[tuple[int, int]] = []
        parsed_ranges: list[tuple[int, int]] = []
        for raw_start, raw_end in self.ranges:
            start, end = int(raw_start), int(raw_end)
            if start < 0 or end < start:
                raise ValueError("frame selection contains an invalid inclusive range")
            if self.total_frames is not None and end >= self.total_frames:
                raise ValueError("frame selection exceeds total_frames")
            parsed_ranges.append((start, end))
        for start, end in sorted(parsed_ranges):
            if normalized and start <= normalized[-1][1] + 1:
                normalized[-1] = (normalized[-1][0], max(normalized[-1][1], end))
            else:
                normalized.append((start, end))
        if self.generation < 0 or self.frame_index_base != 0:
            raise ValueError("selection generation must be non-negative and frame_index_base must be 0")
        object.__setattr__(self, "ranges", tuple(normalized))
        object.__setattr__(
            self,
            "fixation_ids",
            tuple(dict.fromkeys(str(item).strip() for item in self.fixation_ids if str(item).strip())),
        )
        return self

    @property
    def frame_count(self) -> int:
        return sum(end - start + 1 for start, end in self.ranges)

    def contains(self, frame_index: int) -> bool:
        return any(start <= int(frame_index) <= end for start, end in self.ranges)


class ReviewReference(BaseModel):
    """Accepted SAM2 reference with enough provenance for a later rebuild."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    reference_id: str
    target_aoi_id: str
    source_project_id: str
    source_recording_id: str
    source_frame_index: int
    source_video_sha256: str
    frame_width: int
    frame_height: int
    mask_rle: str
    mask_sha256: str
    source_method: str = "SAM2"
    model_name: str = "SAM2"
    model_version: str = ""
    checkpoint: str = ""
    prompt_points: tuple[tuple[float, float], ...] = ()
    point_labels: tuple[int, ...] = ()
    scope_recording_ids: tuple[str, ...] = ()
    created_at_utc: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    @model_validator(mode="after")
    def validate_reference(self) -> "ReviewReference":
        if not self.target_aoi_id.strip() or not self.source_recording_id.strip():
            raise ValueError("Review reference requires target AOI and source recording")
        if self.source_frame_index < 0 or self.frame_width <= 0 or self.frame_height <= 0:
            raise ValueError("Review reference frame metadata is invalid")
        if not self.mask_rle.strip() or not self.mask_sha256.strip():
            raise ValueError("Review reference requires a non-empty mask and hash")
        if len(self.prompt_points) != len(self.point_labels):
            raise ValueError("SAM prompt points and labels must have the same length")
        return self


class ReviewEditDraft(BaseModel):
    """Persisted manual edit intent; creating it never mutates mapping data."""

    model_config = ConfigDict(extra="forbid")

    draft_id: str
    operation: ReviewEditType
    status: ReviewDraftStatus = ReviewDraftStatus.DRAFT
    project_id: str
    recording_id: str
    mapping_run_id: str
    branch_id: str
    parent_version_id: str
    object_id: str = ""
    fixation_id: str | None = None
    source_aoi_id: str | None = None
    target_aoi_id: str | None = None
    fixation_ids: tuple[str, ...] = ()
    selection: FrameRangeSelection
    reference: ReviewReference | None = None
    reason: str = ""
    operator: str | None = None
    idempotency_key: str = ""
    created_at_utc: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    updated_at_utc: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    error_message: str | None = None
    committed_version_id: str | None = None
    automatic_aoi_id: str | None = None
    automatic_status: str | None = None

    @model_validator(mode="after")
    def validate_draft(self) -> "ReviewEditDraft":
        required = (self.project_id, self.recording_id, self.mapping_run_id, self.branch_id, self.parent_version_id)
        if any(not str(value).strip() for value in required):
            raise ValueError("Review draft identity fields must not be empty")
        fixation_operation = self.operation in {
            ReviewEditType.ASSIGN_FIXATION_AOI,
            ReviewEditType.UNASSIGN_FIXATION_AOI,
            ReviewEditType.MARK_NON_FIXATION,
            ReviewEditType.RESTORE_AUTO_DECISION,
        }
        if fixation_operation and not str(self.fixation_id or "").strip():
            raise ValueError("fixation decision draft requires fixation_id")
        if not fixation_operation and not self.object_id.strip():
            raise ValueError("legacy Review draft requires object_id")
        if not self.selection.ranges:
            raise ValueError("Review draft requires at least one selected frame range")
        if self.operation is ReviewEditType.UNASSIGN:
            if self.target_aoi_id is not None or self.reference is not None:
                raise ValueError("UNASSIGN draft cannot carry a target AOI or reference")
        elif self.operation is ReviewEditType.REBUILD:
            if not self.target_aoi_id or self.reference is None:
                raise ValueError("REBUILD draft requires target AOI and accepted reference")
        elif self.operation is ReviewEditType.ASSIGN_FIXATION_AOI:
            if not self.target_aoi_id:
                raise ValueError("fixation AOI assignment requires target AOI")
            if self.reference is not None:
                raise ValueError("fixation AOI assignment cannot carry a reference")
        elif self.operation is ReviewEditType.UNASSIGN_FIXATION_AOI:
            if self.target_aoi_id is not None:
                raise ValueError("fixation AOI clear cannot carry a target AOI")
            if self.reference is not None:
                raise ValueError("fixation AOI clear cannot carry a reference")
        elif self.operation in {
            ReviewEditType.MARK_NON_FIXATION,
            ReviewEditType.RESTORE_AUTO_DECISION,
        }:
            if self.reference is not None:
                raise ValueError("fixation decision cannot carry a reference")
        return self


class ReviewBatch(BaseModel):
    """Frozen cross-recording batch of drafts and their parent heads."""

    model_config = ConfigDict(extra="forbid")

    batch_id: str
    project_id: str
    draft_ids: tuple[str, ...] = ()
    recording_parent_versions: dict[str, str] = Field(default_factory=dict)
    publish_for_statistics: bool = True
    status: ReviewBatchStatus = ReviewBatchStatus.DRAFT
    job_id: str | None = None
    idempotency_key: str = ""
    created_at_utc: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    updated_at_utc: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    item_statuses: dict[str, str] = Field(default_factory=dict)
    committed_version_ids: dict[str, str] = Field(default_factory=dict)
    errors: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_batch(self) -> "ReviewBatch":
        if not self.project_id.strip() or not self.batch_id.strip():
            raise ValueError("Review batch requires project and batch IDs")
        if len(set(self.draft_ids)) != len(self.draft_ids):
            raise ValueError("Review batch draft IDs must be unique")
        return self


class EffectiveMappingSnapshot(BaseModel):
    """Resolved mapping after applying every delta in one version lineage."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: str = "1.0"
    source: ReviewSourceSnapshot
    version_id: str
    mapping_run_id: str
    masks: tuple[AoiMaskRevision, ...] = ()
    track_states: tuple[AoiTrackState, ...] = ()
    assignments: tuple[MappingAssignment, ...] = ()
    fixations: tuple[ReviewFixationView, ...] = ()
    published_for_statistics: bool = False
    snapshot_hash: str = ""


class EditedSeedMask(BaseModel):
    """Accepted binary mask preview used as a CorrectionRequest seed."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    seed_id: str
    frame_index: int
    aoi_id: str
    mask_rle: str
    mask_width: int
    mask_height: int
    source_method: str
    accepted: bool = False
    created_at_utc: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )

    @model_validator(mode="after")
    def validate_seed(self) -> "EditedSeedMask":
        if self.frame_index < 0:
            raise ValueError("frame_index must be non-negative")
        if self.mask_width <= 0 or self.mask_height <= 0:
            raise ValueError("mask dimensions must be positive")
        if not self.mask_rle.strip():
            raise ValueError("mask_rle must not be empty")
        if not self.source_method.strip():
            raise ValueError("source_method must not be empty")
        return self


class AoiReview(BaseModel):
    model_config = ConfigDict(extra="forbid")

    recording_id: str
    status: RecordingAoiStatus = RecordingAoiStatus.NOT_TRACKED
    issue_review_completed: bool = False
    full_review_completed: bool = False
    verified_at_utc: Optional[str] = None
    verified_by: Optional[str] = None
    verified_data_hash: Optional[str] = None
    # Stable pins consumed by Statistics Analysis.  They are optional so old
    # review.json files remain readable and are upgraded on the next verify.
    mapping_lineage_revision_id: Optional[str] = None
    verification_id: Optional[str] = None
    current_data_revision: int = 0


class TrackingRun(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str
    recording_id: str
    tracker: str = "cutie"
    checkpoint: str = "default"
    start_frame: int
    end_frame: int
    anchor_frame: int
    aoi_ids: list[str]
    created_at_utc: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    software_version: str = "0.1.0"
    analysis_source_id: str = "original_scene"
    analysis_source_kind: str = "original_scene"
    source_video_sha256: Optional[str] = None
    transfer_run_id: Optional[str] = None
    alignment_id: Optional[str] = None
    event_projection_id: Optional[str] = None


class TrackingUnitRun(BaseModel):
    """The formal tracking result for exactly one recording and one AOI."""

    model_config = ConfigDict(extra="forbid")

    run_id: str
    batch_id: str
    recording_id: str
    aoi_id: str
    variant_id: str
    reference_id: str
    reference_role: AoiReferenceRole
    anchor_id: str
    anchor_frame_idx: int
    anchor_frame_time_us: int
    tracker: str
    model_version: str
    checkpoint: str
    device: str
    start_frame: int
    end_frame: int
    execution_state: TrackingExecutionState = TrackingExecutionState.QUEUED
    review_state: TrackingReviewState = TrackingReviewState.UNREVIEWED
    last_processed_frame: Optional[int] = None
    error_message: Optional[str] = None
    created_at_utc: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    started_at_utc: Optional[str] = None
    finished_at_utc: Optional[str] = None
    software_version: str = "0.1.0"
    analysis_source_id: str = "original_scene"
    analysis_source_kind: str = "original_scene"
    source_video_sha256: Optional[str] = None
    transfer_run_id: Optional[str] = None
    alignment_id: Optional[str] = None
    event_projection_id: Optional[str] = None


class TrackingReadiness(BaseModel):
    """Preflight result for one selected recording/AOI pair."""

    model_config = ConfigDict(extra="forbid")

    recording_id: str
    aoi_id: str
    reference_type: Optional[str] = None
    reference_id: Optional[str] = None
    variant_id: Optional[str] = None
    anchor_id: Optional[str] = None
    anchor_frame_idx: Optional[int] = None
    anchor_frame_time_us: Optional[int] = None
    video_available: bool = False
    frame_count: Optional[int] = None
    tracker_available: bool = False
    tracker_reason: Optional[str] = None
    status: str = "NOT_READY"
    blocking_reasons: list[str] = Field(default_factory=list)
    analysis_source_id: str = "original_scene"
    analysis_source_kind: str = "original_scene"
    source_video_sha256: Optional[str] = None
    transfer_run_id: Optional[str] = None
    alignment_id: Optional[str] = None
    event_projection_id: Optional[str] = None


class TrackingPreflight(BaseModel):
    """A complete, explicit readiness report for a user batch selection."""

    model_config = ConfigDict(extra="forbid")

    batch_id: str
    selected_recording_ids: list[str]
    selected_aoi_ids: list[str]
    rows: list[TrackingReadiness] = Field(default_factory=list)
    can_start: bool = False
    blocking_reasons: list[str] = Field(default_factory=list)
    analysis_source_ids_by_recording: list[tuple[str, str]] = Field(default_factory=list)
