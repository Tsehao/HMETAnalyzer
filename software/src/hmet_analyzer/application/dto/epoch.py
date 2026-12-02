"""Immutable GUI models for Epoch editing and timeline rendering.

The label/span/revision views are internal projections of V2 sections used by
the existing timeline renderer; they are not persistence or API compatibility
contracts. Structured designs and sections use the V2 models below.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Optional

from hmet_analyzer.application.dto.sync_preview import DecodedVideoFrame, FrameOverlaySampleView


class EpochSaveState(StrEnum):
    IDLE = "IDLE"
    SAVING = "SAVING"
    SAVED = "SAVED"
    CONFLICT = "CONFLICT"


@dataclass(frozen=True)
class EpochLabelView:
    label_id: str
    project_id: str
    name: str
    color_hex: str
    description: Optional[str]
    active: bool
    created_at_utc: str


@dataclass(frozen=True)
class EpochSpanView:
    epoch_id: str
    recording_id: str
    label_id: str
    start_frame_idx: int
    end_frame_idx: int
    start_frame_time_us: Optional[int]
    end_frame_time_us: Optional[int]
    source_kind: str
    note: Optional[str]
    supersedes_epoch_id: Optional[str] = None


@dataclass(frozen=True)
class EpochAnnotationRevisionView:
    revision_id: str
    recording_id: str
    parent_revision_id: Optional[str]
    status: str
    video_sha256: str
    total_frames: int
    frame_index_base: int
    created_at_utc: str
    spans: tuple[EpochSpanView, ...]
    analysis_source_id: str = "original_scene"
    analysis_source_kind: str = "original_scene"
    event_projection_id: Optional[str] = None


@dataclass(frozen=True)
class EpochFramePresentationView:
    """Decoded Epoch frame without a synthesized wall-clock timestamp."""

    frame: DecodedVideoFrame
    frame_time_us: Optional[int] = None
    primary_sample: Optional[FrameOverlaySampleView] = None
    trail_samples: tuple[FrameOverlaySampleView, ...] = ()
    event_label: Optional[str] = None
    mapping_masks: tuple[object, ...] = ()
    semantic_annotations: tuple[object, ...] = ()
    active_fixation_samples: tuple[FrameOverlaySampleView, ...] = ()


# Structured Epoch V2 design and section views.
@dataclass(frozen=True)
class EpochLevelView:
    level_id: str
    display_name: str
    order: int
    active: bool


@dataclass(frozen=True)
class EpochFactorView:
    factor_id: str
    display_name: str
    order: int
    active: bool
    levels: tuple[EpochLevelView, ...]


@dataclass(frozen=True)
class EpochDesignView:
    schema_version: int
    project_id: str
    design_revision_id: str
    parent_revision_id: Optional[str]
    created_at_utc: str
    factors: tuple[EpochFactorView, ...]


@dataclass(frozen=True)
class EpochFactorAssignmentView:
    factor_id: str
    level_id: str


@dataclass(frozen=True)
class EpochConditionView:
    condition_id: str
    project_id: str
    design_revision_id: str
    assignments: tuple[EpochFactorAssignmentView, ...]
    display_name: str
    color_hex: str
    created_at_utc: str


@dataclass(frozen=True)
class EpochSectionView:
    project_id: str
    recording_id: str
    section_id: str
    condition_id: str
    design_revision_id: str
    analysis_source_id: str
    analysis_source_kind: str
    video_sha256: str
    start_frame_idx: int
    end_frame_idx: int
    start_time_us: Optional[int]
    end_time_exclusive_us: Optional[int]
    time_quality: str
    created_at_utc: str
    supersedes_section_id: Optional[str] = None
    note: Optional[str] = None
    event_projection_id: Optional[str] = None
    origin: str = "manual"
    review_status: str = "unreviewed"
    source_zone_id: Optional[str] = None
    source_zone_name: Optional[str] = None
    overlap_trimmed: bool = False
    can_restore_gps: bool = False


@dataclass(frozen=True)
class EpochSectionRevisionView:
    schema_version: int
    epoch_revision_id: str
    project_id: str
    recording_id: str
    parent_revision_id: Optional[str]
    status: str
    design_revision_id: str
    analysis_source_id: str
    analysis_source_kind: str
    video_sha256: str
    total_frames: int
    created_at_utc: str
    sections: tuple[EpochSectionView, ...]
    conditions: tuple[EpochConditionView, ...]
    design: EpochDesignView
    finalized_at_utc: Optional[str] = None


@dataclass(frozen=True)
class SaveEpochDesignCommand:
    project_id: str
    expected_design_revision_id: Optional[str]
    factors: tuple[EpochFactorView, ...]


@dataclass(frozen=True)
class EditEpochDesignCommand:
    """Add or remove one factor or level of the project's current design."""

    project_id: str
    action: str  # add_factor | add_level | remove_factor | remove_level
    factor_id: str = ""
    level_id: str = ""
    name: str = ""
    expected_design_revision_id: Optional[str] = None
    # Removing only: also delete the epochs that use it, unbind its GPS zones
    # and drop its marker rules (the user confirmed the usage first).
    cascade: bool = False


@dataclass(frozen=True)
class EpochDesignUsageView:
    """What still uses one factor or level; a removal would release all of it."""

    sections: int = 0
    recordings: int = 0
    finalized_recordings: int = 0
    zones: int = 0
    rules: int = 0

    @property
    def in_use(self) -> bool:
        return bool(self.sections or self.zones or self.rules)


@dataclass(frozen=True)
class EpochDesignEditView:
    design: EpochDesignView
    factor_id: str = ""
    level_id: str = ""


@dataclass(frozen=True)
class SaveEpochSectionCommand:
    project_id: str
    recording_id: str
    based_on_revision_id: Optional[str]
    design_revision_id: str
    assignments: tuple[EpochFactorAssignmentView, ...]
    start_frame_idx: int
    end_frame_idx: int
    start_time_us: Optional[int]
    end_time_exclusive_us: Optional[int]
    time_quality: str
    video_sha256: str
    total_frames: int
    frame_rate: Optional[float] = None
    edited_section_id: Optional[str] = None
    note: Optional[str] = None
    analysis_source_id: str = "original_scene"
    analysis_source_kind: str = "original_scene"
    event_projection_id: Optional[str] = None


@dataclass(frozen=True)
class EpochExportResultView:
    export_dir: str
    manifest: dict
