"""Domain models for immutable recording-level Epoch annotations."""

from __future__ import annotations

from enum import Enum
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator

from headgaze_v01.domain.validation import utc_now_iso


# ---------------------------------------------------------------------------
# Epoch V2 domain model
# ---------------------------------------------------------------------------
# V2 separates the project-wide experimental design from a recording-level
# section so that a condition is never encoded in a display-name string.


class EpochV2RevisionStatus(str, Enum):
    DRAFT = "DRAFT"
    FINALIZED = "FINALIZED"
    NEEDS_REVIEW = "NEEDS_REVIEW"


class EpochTimeQuality(str, Enum):
    INDEXED = "indexed"
    CFR_DERIVED = "cfr_derived"
    UNRESOLVED = "time_unresolved"


class EpochLevel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    level_id: str
    display_name: str
    order: int = 0
    active: bool = True

    @model_validator(mode="after")
    def validate_name(self) -> "EpochLevel":
        if not self.display_name.strip():
            raise ValueError("Epoch level name must not be empty")
        if self.order < 0:
            raise ValueError("Epoch level order must be non-negative")
        return self


class EpochFactor(BaseModel):
    model_config = ConfigDict(extra="forbid")

    factor_id: str
    display_name: str
    order: int = 0
    active: bool = True
    levels: tuple[EpochLevel, ...] = ()

    @model_validator(mode="after")
    def validate_factor(self) -> "EpochFactor":
        if not self.display_name.strip():
            raise ValueError("Epoch factor name must not be empty")
        if self.order < 0:
            raise ValueError("Epoch factor order must be non-negative")
        names: set[str] = set()
        ids: set[str] = set()
        for level in self.levels:
            normalized = level.display_name.strip().casefold()
            if normalized in names:
                raise ValueError("Epoch level names must be unique within a factor")
            if level.level_id in ids:
                raise ValueError("Epoch level IDs must be unique within a factor")
            names.add(normalized)
            ids.add(level.level_id)
        return self


class ProjectEpochDesign(BaseModel):
    """Immutable project-level factor/level definition."""

    model_config = ConfigDict(extra="forbid")

    schema_version: int = 2
    project_id: str
    design_revision_id: str
    parent_revision_id: Optional[str] = None
    created_at_utc: str = Field(default_factory=utc_now_iso)
    factors: tuple[EpochFactor, ...] = ()

    @model_validator(mode="after")
    def validate_design(self) -> "ProjectEpochDesign":
        if self.schema_version != 2:
            raise ValueError("Project Epoch design schema_version must be 2")
        factor_names: set[str] = set()
        factor_ids: set[str] = set()
        for factor in self.factors:
            normalized = factor.display_name.strip().casefold()
            if normalized in factor_names:
                raise ValueError("Epoch factor names must be unique within a project")
            if factor.factor_id in factor_ids:
                raise ValueError("Epoch factor IDs must be unique within a project")
            factor_names.add(normalized)
            factor_ids.add(factor.factor_id)
        return self

    @property
    def active_factors(self) -> tuple[EpochFactor, ...]:
        return tuple(factor for factor in self.factors if factor.active)

    def factor(self, factor_id: str) -> EpochFactor | None:
        return next((factor for factor in self.factors if factor.factor_id == factor_id), None)


class EpochFactorAssignment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    factor_id: str
    level_id: str


class EpochCondition(BaseModel):
    """One saved Factor-Level pair; historical multi-pair values stay readable."""

    model_config = ConfigDict(extra="forbid")

    condition_id: str
    project_id: str
    design_revision_id: str
    assignments: tuple[EpochFactorAssignment, ...] = ()
    display_name: str
    color_hex: str = "#1769E0"
    created_at_utc: str = Field(default_factory=utc_now_iso)

    @model_validator(mode="after")
    def validate_assignments(self) -> "EpochCondition":
        factor_ids = [assignment.factor_id for assignment in self.assignments]
        if len(factor_ids) != len(set(factor_ids)):
            raise ValueError("Epoch condition assignments must not repeat a factor")
        if not self.display_name.strip():
            raise ValueError("Epoch condition display name must not be empty")
        return self

    def normalized_key(self) -> tuple[str, tuple[tuple[str, str], ...]]:
        return (
            self.design_revision_id,
            tuple(sorted((item.factor_id, item.level_id) for item in self.assignments)),
        )


class EpochSection(BaseModel):
    """One inclusive frame range assigned to a single Factor-Level pair."""

    model_config = ConfigDict(extra="forbid")

    project_id: str
    recording_id: str
    section_id: str
    condition_id: str
    design_revision_id: str
    analysis_source_id: str = "original_scene"
    analysis_source_kind: str = "original_scene"
    video_sha256: str
    event_projection_id: Optional[str] = None
    start_frame_idx: int
    end_frame_idx: int
    frame_index_base: int = 0
    frame_end_inclusive: bool = True
    start_time_us: Optional[int] = None
    end_time_exclusive_us: Optional[int] = None
    time_domain: str = "source_relative"
    time_quality: EpochTimeQuality = EpochTimeQuality.UNRESOLVED
    time_index_id: Optional[str] = None
    epoch_revision_id: str = ""
    created_at_utc: str = Field(default_factory=utc_now_iso)
    supersedes_section_id: Optional[str] = None
    note: Optional[str] = None

    @model_validator(mode="after")
    def validate_section(self) -> "EpochSection":
        if self.start_frame_idx < 0 or self.end_frame_idx < self.start_frame_idx:
            raise ValueError("Epoch section must have an inclusive non-negative frame range")
        if self.frame_index_base != 0 or not self.frame_end_inclusive:
            raise ValueError("Epoch V2 sections use zero-based inclusive frame ranges")
        if self.start_time_us is not None and self.end_time_exclusive_us is not None:
            if self.end_time_exclusive_us < self.start_time_us:
                raise ValueError("Epoch section end time must not precede start time")
        return self


class EpochSectionRevision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: int = 2
    epoch_revision_id: str
    project_id: str
    recording_id: str
    parent_revision_id: Optional[str] = None
    status: EpochV2RevisionStatus = EpochV2RevisionStatus.DRAFT
    design_revision_id: str
    analysis_source_id: str = "original_scene"
    analysis_source_kind: str = "original_scene"
    video_sha256: str
    total_frames: int
    created_at_utc: str = Field(default_factory=utc_now_iso)
    sections: tuple[EpochSection, ...] = ()
    conditions: tuple[EpochCondition, ...] = ()
    design: ProjectEpochDesign
    finalized_at_utc: Optional[str] = None
    # Optional marker-generation provenance sidecar checksums.  Revisions
    # created before marker-driven segmentation leave both None; the sidecar
    # JSON files live beside the manifest in the revision directory.
    generation_sha256: Optional[str] = None
    section_origins_sha256: Optional[str] = None

    @model_validator(mode="after")
    def validate_revision(self) -> "EpochSectionRevision":
        if self.schema_version != 2:
            raise ValueError("Epoch section revision schema_version must be 2")
        if self.total_frames < 0:
            raise ValueError("Epoch section revision total_frames must be non-negative")
        if self.design.project_id != self.project_id:
            raise ValueError("Epoch section design belongs to a different project")
        condition_ids = {condition.condition_id for condition in self.conditions}
        for section in self.sections:
            if section.project_id != self.project_id or section.recording_id != self.recording_id:
                raise ValueError("Epoch section belongs to a different project or recording")
            if section.condition_id not in condition_ids:
                raise ValueError("Epoch section references an unknown condition")
            if section.end_frame_idx >= self.total_frames and self.total_frames > 0:
                raise ValueError("Epoch section end frame is outside the recording")
        return self


class EpochExportFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    relative_path: str
    sha256: str
    row_count: int = 0


class EpochExportManifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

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
    generated_at_utc: str = Field(default_factory=utc_now_iso)
    files: tuple[EpochExportFile, ...] = ()
    integrity: str = "complete"
