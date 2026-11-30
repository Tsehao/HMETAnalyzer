"""Domain models for project-level GPS geofences and auto-computed Epoch candidates."""

from __future__ import annotations

from enum import Enum
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator

from headgaze_v01.domain.validation import utc_now_iso


class GeofenceShape(str, Enum):
    CIRCLE = "circle"
    POLYGON = "polygon"


class LatLonPoint(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lat: float = Field(ge=-90.0, le=90.0)
    lon: float = Field(ge=-180.0, le=180.0)


class GeofenceZone(BaseModel):
    """Project-shared GPS geofence zone bound to one (Factor, Level)."""

    model_config = ConfigDict(extra="forbid")

    zone_id: str
    name: str
    shape: GeofenceShape
    center: Optional[LatLonPoint] = None
    radius_m: Optional[float] = None
    vertices: tuple[LatLonPoint, ...] = ()
    factor_id: str = ""
    level_id: str = ""
    priority: int = Field(1, ge=1)
    min_dwell_ms: int = Field(500, ge=0)
    gap_merge_ms: int = Field(1500, ge=0)
    buffer_m: float = Field(3.0, ge=0.0)
    color_hex: str = "#F59E0B"
    enabled: bool = True

    @model_validator(mode="after")
    def validate_geometry(self) -> "GeofenceZone":
        if not self.name.strip():
            raise ValueError("Geofence zone name must not be empty")
        if self.shape == GeofenceShape.CIRCLE:
            if self.center is None:
                raise ValueError("Circle geofence requires a center coordinate")
            if self.radius_m is None or float(self.radius_m) <= 0.0:
                raise ValueError("Circle geofence radius_m must be positive")
        elif self.shape == GeofenceShape.POLYGON:
            if len(self.vertices) < 3:
                raise ValueError("Polygon geofence requires at least 3 vertices")
        return self


class ProjectGeofenceSet(BaseModel):
    """Project-level reusable geofence library stored under derived/e2/geofences.json."""

    model_config = ConfigDict(extra="forbid")

    schema_version: int = 1
    project_id: str
    geofence_revision_id: str
    design_revision_id: Optional[str] = None
    updated_at_utc: str = Field(default_factory=utc_now_iso)
    zones: tuple[GeofenceZone, ...] = ()


class GeofenceIntervalCandidate(BaseModel):
    """One session-aligned Epoch candidate derived from a GPS trajectory crossing a geofence."""

    model_config = ConfigDict(extra="forbid")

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
