"""Port separating the GPS Epoch UI from V01 GPS track reads."""

from __future__ import annotations

from typing import Protocol

from hmet_analyzer.application.dto.gps import GpsTrackView


class GpsPort(Protocol):
    def get_gps_track(
        self,
        project_id: str,
        recording_id: str,
        analysis_source_id: str = "original_scene",
    ) -> GpsTrackView: ...
