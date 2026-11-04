"""Domain models for experiment markers, rules and segmentation previews.

Markers record a *measured* position on one recording/source; rules assign
*meaning* (START/END/IGNORE + Factor–Level) to marker codes.  The same raw
marker is never rewritten when rules change: rules and projections are
separate immutable revisions, and segmentation previews reference the exact
marker/rule/mapping snapshots they were computed from.
"""

from __future__ import annotations

from enum import Enum
from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field


class MarkerAvailability(str, Enum):
    ABSENT = "ABSENT"
    EMPTY = "EMPTY"
    READY = "READY"
    INVALID = "INVALID"
    PARTIAL = "PARTIAL"


class MarkerOrigin(str, Enum):
    IMPORT = "import"
    MANUAL = "manual"
    BACKFILL = "backfill"


class MarkerClockDomain(str, Enum):
    SOURCE_RELATIVE = "source_relative"
    RECORDING_CLOCK = "recording_clock"
    UTC = "utc"


class MarkerBoundaryPolicy(str, Enum):
    # START included / END excluded, both snapped forward to the next frame
    # start on the target source timeline (plan section 7.3).
    LOWER_BOUND_NEXT_FRAME_START = "LOWER_BOUND_NEXT_FRAME_START"


class MarkerPairingMode(str, Enum):
    START_END = "START_END"


class MarkerSegmentationMode(str, Enum):
    APPEND_NON_OVERLAPPING = "APPEND_NON_OVERLAPPING"
    REPLACE_GENERATED_BATCH = "REPLACE_GENERATED_BATCH"


class MarkerDiagnostic(BaseModel):
    model_config = ConfigDict(extra="forbid")

    severity: str  # "error" | "warning" | "info"
    code: str
    message: str
    marker_id: Optional[str] = None
    row_index: Optional[int] = None


class ExperimentMarker(BaseModel):
    """One measured experiment event on one recording/reference source."""

    model_config = ConfigDict(extra="forbid")

    marker_id: str
    marker_code: str
    marker_label: str = ""
    project_id: str
    recording_id: str
    origin: MarkerOrigin = MarkerOrigin.IMPORT
    # Provenance of the raw measured position.  Never overwritten by a
    # projection; ``source_relative_time_us`` is the normalized value when a
    # reliable anchor exists.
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


class MarkerRevision(BaseModel):
    """Immutable marker table for one recording/reference source."""

    model_config = ConfigDict(extra="forbid")

    schema_version: int = 1
    marker_revision_id: str
    project_id: str
    recording_id: str
    parent_revision_id: Optional[str] = None
    reference_analysis_source_id: str = "original_scene"
    reference_video_sha256: str = ""
    availability: MarkerAvailability = MarkerAvailability.ABSENT
    row_count: int = 0
    valid_row_count: int = 0
    profile_snapshot: dict[str, Any] = Field(default_factory=dict)
    source_files: tuple[dict[str, str], ...] = ()
    diagnostics: tuple[MarkerDiagnostic, ...] = ()
    markers: tuple[ExperimentMarker, ...] = ()
    created_at_utc: str = ""


class MarkerPairRule(BaseModel):
    """One START/END pairing rule bound to exactly one Factor–Level."""

    model_config = ConfigDict(extra="forbid")

    rule_id: str
    start_code: str
    end_code: str
    pair_group: str = "default"
    factor_id: str
    level_id: str
    ignore_codes: tuple[str, ...] = ()


class MarkerRuleSetRevision(BaseModel):
    """Project-level reusable START/END rule set pinned to one design."""

    model_config = ConfigDict(extra="forbid")

    schema_version: int = 1
    rule_revision_id: str
    project_id: str
    design_revision_id: str
    pairing_mode: MarkerPairingMode = MarkerPairingMode.START_END
    boundary_policy: MarkerBoundaryPolicy = MarkerBoundaryPolicy.LOWER_BOUND_NEXT_FRAME_START
    rules: tuple[MarkerPairRule, ...] = ()
    ignore_codes: tuple[str, ...] = ()
    parent_revision_id: Optional[str] = None
    created_at_utc: str = ""


class MarkerProjection(BaseModel):
    """Projection of one marker revision onto one analysis source."""

    model_config = ConfigDict(extra="forbid")

    marker_revision_id: str
    analysis_source_id: str
    analysis_source_kind: str = "original_scene"
    video_sha256: str
    total_frames: int = 0
    frame_index_base: int = 0
    time_quality: str = "time_unresolved"
    time_index_id: Optional[str] = None
    mapping_revision_id: Optional[str] = None
    mapping_sha256: Optional[str] = None
    status: str = "READY"
    unresolved_reason: Optional[str] = None


class SegmentationCandidate(BaseModel):
    """One candidate epoch interval produced by the pure pairing algorithm."""

    model_config = ConfigDict(extra="forbid")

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
    warnings: tuple[str, ...] = ()


class SegmentationSignature(BaseModel):
    """Deterministic generation signature over every segmentation input."""

    model_config = ConfigDict(extra="forbid")

    marker_revision_id: str
    rule_revision_id: str
    design_revision_id: str
    analysis_source_id: str
    video_sha256: str
    total_frames: int
    boundary_policy: str
    segmentation_mode: str
    algorithm_version: str = "1"
    excluded_marker_ids: tuple[str, ...] = ()
    base_epoch_revision_id: Optional[str] = None

    def canonical(self) -> str:
        import json
        import hashlib

        # ``base_epoch_revision_id`` is deliberately excluded: it is a
        # commit-time CAS expectation, not content.  Re-submitting an
        # identical generation after the first commit must still produce the
        # same signature so the idempotent path returns the existing receipt
        # instead of duplicating sections (plan 8.3).
        payload = json.dumps(
            self.model_dump(mode="json", exclude={"base_epoch_revision_id"}),
            ensure_ascii=True, sort_keys=True, separators=(",", ":"),
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()


