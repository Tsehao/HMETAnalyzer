"""Immutable GUI DTOs for GPS Geofence Epoch segmentation."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class LatLonPointView:
    lat: float
    lon: float


@dataclass(frozen=True)
class GeofenceZoneView:
    zone_id: str
    name: str
    shape: str  # "circle" | "polygon"
    center: Optional[LatLonPointView] = None
    radius_m: Optional[float] = None
    vertices: tuple[LatLonPointView, ...] = ()
    factor_id: str = ""
    level_id: str = ""
    priority: int = 1
    min_dwell_ms: int = 500
    gap_merge_ms: int = 1500
    buffer_m: float = 3.0
    color_hex: str = "#F59E0B"
    enabled: bool = True


@dataclass(frozen=True)
class ProjectGeofenceSetView:
    schema_version: int
    project_id: str
    geofence_revision_id: str
    design_revision_id: Optional[str]
    updated_at_utc: str
    zones: tuple[GeofenceZoneView, ...] = ()


@dataclass(frozen=True)
class GeofencePreviewSpanView:
    candidate_id: str
    zone_id: str
    zone_name: str
    factor_id: str
    level_id: str
    display_name: str
    color_hex: str
    start_frame_idx: int
    end_frame_idx: int
    start_time_us: int
    end_time_exclusive_us: int
    duration_ms: int
    point_count: int
    overlap_trimmed: bool = False


@dataclass(frozen=True)
class GeofenceEpochPreviewView:
    project_id: str
    recording_id: str
    analysis_source_id: str
    aligned: bool
    candidates: tuple[GeofencePreviewSpanView, ...] = ()
    zone_hit_counts: dict[str, int] | None = None
    zone_duration_ms: dict[str, int] | None = None
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class RecordingGeofenceCommitView:
    recording_id: str
    status: str
    epoch_revision_id: Optional[str] = None
    added_count: int = 0
    kept_manual_count: int = 0
    replaced_gps_count: int = 0
    reason: Optional[str] = None


@dataclass(frozen=True)
class CommitGeofenceEpochsResultView:
    project_id: str
    primary_recording_id: str
    results: tuple[RecordingGeofenceCommitView, ...] = ()
    primary_revision: object | None = None
    total_added_count: int = 0
    warnings: tuple[str, ...] = ()
