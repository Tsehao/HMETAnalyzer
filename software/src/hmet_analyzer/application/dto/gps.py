"""Immutable GUI models for the GPS Epoch page."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class GpsTrackPointView:
    """One aligned GPS fix projected onto the canonical session clock."""

    t_session_us: int
    latitude: float
    longitude: float
    altitude_m: Optional[float] = None
    accuracy_m: Optional[float] = None
    speed_mps: Optional[float] = None
    bearing_deg: Optional[float] = None
    # Time of this fix on the track's video source (None: no matching frame).
    source_time_us: Optional[int] = None


@dataclass(frozen=True)
class GpsTrackView:
    """Read-only GPS track projection for one recording.

    ``available`` distinguishes "no gps.csv snapshot at all" (entry gating,
    page shows a plain unavailable state) from "snapshot exists but the
    clock bridge could not align it" (degraded banner; the rest of the page
    keeps working).
    """

    points: tuple[GpsTrackPointView, ...] = ()
    available: bool = False
    aligned: bool = False
    alignment_quality: str = ""
    failure_reason: Optional[str] = None
    # The video source the points' source_time_us belong to, and how they were
    # found: scene | frame_sync_map | unavailable.
    analysis_source_id: str = "original_scene"
    source_time_basis: str = "scene"

    @property
    def first_session_us(self) -> Optional[int]:
        return self.points[0].t_session_us if self.points else None

    @property
    def last_session_us(self) -> Optional[int]:
        return self.points[-1].t_session_us if self.points else None
