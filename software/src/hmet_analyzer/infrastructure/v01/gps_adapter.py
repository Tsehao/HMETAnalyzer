"""V01 adapter for the read-only GPS track projection.

Caches the projected track per (project, recording): the underlying read is
three small CSV snapshots, so a repeat page entry must not re-parse them.
The cache lives for the engine binding's lifetime; keys carry the project
identity, so cross-project stale entries cannot collide.
"""

from __future__ import annotations

from typing import Optional

from headgaze_v01.api.contracts import GetGpsTrackRequest
from headgaze_v01.api.engine import HeadGazeEngine
from headgaze_v01.api.errors import ErrorCode, HeadGazeError

from hmet_analyzer.application.dto.gps import (
    GpsTrackPointView,
    GpsTrackView,
)
from hmet_analyzer.application.ports.gps_port import GpsPort


class V01GpsAdapter(GpsPort):
    """Map HeadGazeEngine GPS track DTOs to GUI-side immutable views."""

    def __init__(self, engine: HeadGazeEngine) -> None:
        self._engine = engine
        self._cache: dict[tuple[str, str, str], GpsTrackView] = {}

    def get_gps_track(
        self,
        project_id: str,
        recording_id: str,
        analysis_source_id: str = "original_scene",
    ) -> GpsTrackView:
        key = (str(project_id), str(recording_id), str(analysis_source_id or "original_scene"))
        cached = self._cache.get(key)
        if cached is not None:
            return cached
        view = self._read_track(key)
        self._cache[key] = view
        return view

    def invalidate_cache(self, project_id: Optional[str] = None) -> None:
        if project_id is None:
            self._cache.clear()
            return
        prefix = str(project_id)
        for key in [k for k in self._cache if k[0] == prefix]:
            del self._cache[key]

    def _read_track(self, key: tuple[str, str, str]) -> GpsTrackView:
        try:
            response = self._engine.get_gps_track(
                GetGpsTrackRequest(
                    project_id=key[0], recording_id=key[1], analysis_source_id=key[2]
                )
            )
        except HeadGazeError as error:
            if error.code == ErrorCode.SOURCE_NOT_FOUND:
                return GpsTrackView(available=False, aligned=False)
            message = str(getattr(error, "message", "") or error)
            return GpsTrackView(
                available=True,
                aligned=False,
                alignment_quality="failed",
                failure_reason=message,
            )
        points = tuple(
            GpsTrackPointView(
                t_session_us=point.t_session_us,
                latitude=point.latitude,
                longitude=point.longitude,
                altitude_m=point.altitude_m,
                accuracy_m=point.accuracy_m,
                speed_mps=point.speed_mps,
                bearing_deg=point.bearing_deg,
                source_time_us=point.source_time_us,
            )
            for point in response.points
        )
        return GpsTrackView(
            points=points,
            available=True,
            aligned=bool(response.aligned),
            alignment_quality=str(response.alignment_quality),
            failure_reason=response.failure_reason,
            analysis_source_id=key[2],
            source_time_basis=str(response.source_time_basis),
        )
