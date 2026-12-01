"""GUI-safe projections for the optional post-Sync analysis source."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional


@dataclass(frozen=True)
class AnalysisSourceView:
    project_id: str
    recording_id: str
    source_id: str
    kind: str
    display_name: str
    status: str
    available: bool
    unavailable_reason: Optional[str] = None
    video_path: Optional[str] = None
    video_file_name: str = ""
    video_sha256: str = ""
    width_px: int = 0
    height_px: int = 0
    duration_us: int = 0
    fps: float = 0.0
    total_frames: int = 0
    frame_index_base: int = 0
    coordinate_space: str = "scene_px"
    gaze_capabilities: tuple[str, ...] = ()
    event_capabilities: tuple[str, ...] = ()
    transfer_run_id: Optional[str] = None
    event_run_id: Optional[str] = None
    alignment_id: Optional[str] = None
    event_projection_id: Optional[str] = None
    manifest_sha256: str = ""
    # Opaque backend references.  The widget must not use these to read files.
    artifact_ref: Optional[str] = None
    created_at_utc: str = ""
    provenance: dict[str, Any] = field(default_factory=dict)
    selected: bool = False
    video_identity_key: Optional[str] = None
    # Set on a transfer source: the full source built from the same Sync run.
    full_source_id: Optional[str] = None
    selectable: bool = True


@dataclass(frozen=True)
class AnalysisSourceSelectionView:
    project_id: str
    recording_id: str
    active_source_id: str
    source_kind: str
    source_status: str
    updated_at_utc: str
