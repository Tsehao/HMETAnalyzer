"""Project-level Summary read model aggregation.

The service deliberately performs the source catalog and external-media
checks in one backend request.  Summary widgets therefore consume immutable
rows instead of issuing per-cell filesystem scans.
"""

from __future__ import annotations

from typing import Any

from headgaze_v01.api.contracts import (
    ListAnalysisSourcesRequest,
    ListRecordingsRequest,
    ListSummaryRecordingsRequest,
    SummaryRecordingDTO,
    SummaryRecordingListResponse,
)
from headgaze_v01.application.analysis_source_service import AnalysisSourceService
from headgaze_v01.application.data_service import DataService


class SummaryRecordingService:
    """Build the source-aware project Summary read model."""

    def __init__(
        self,
        data_service: DataService,
        analysis_source_service: AnalysisSourceService,
    ) -> None:
        self._data = data_service
        self._sources = analysis_source_service

    def list_recordings(
        self,
        request: ListSummaryRecordingsRequest,
    ) -> SummaryRecordingListResponse:
        """Aggregate recording details, source counts and media status once."""

        recordings_response = self._data.list_recordings(
            ListRecordingsRequest(
                project_id=request.project_id,
                limit=request.limit,
                offset=request.offset,
            )
        )
        # One source-catalog request covers the project.  Do not call the
        # source service from each table cell or from each recording row.
        source_response = self._sources.list_sources(
            ListAnalysisSourcesRequest(project_id=request.project_id)
        )
        source_by_recording: dict[str, list[Any]] = {}
        for source in source_response.sources:
            source_by_recording.setdefault(str(source.recording_id), []).append(source)

        rows: list[SummaryRecordingDTO] = []
        for recording in recordings_response.recordings:
            recording_id = str(recording.recording_id)
            sources = source_by_recording.get(recording_id, [])
            ready_count = sum(1 for source in sources if bool(source.available))
            blocked_count = sum(
                1
                for source in sources
                if str(getattr(source, "kind", "")) == "synced_external"
                and not bool(getattr(source, "available", False))
            )
            video = self._external_video_status(request.project_id, recording_id)
            rows.append(
                SummaryRecordingDTO(
                    project_id=str(recording.project_id),
                    recording_id=recording_id,
                    participant_id=getattr(recording, "participant_id", None),
                    status=str(getattr(recording.status, "value", recording.status)),
                    adapter_id=str(recording.adapter_id),
                    created_at_utc=str(recording.created_at_utc),
                    gaze_rows_total=int(recording.gaze_rows_total),
                    scene_frames_total=getattr(recording, "scene_frames_total", None),
                    data_version=getattr(recording, "data_version", None),
                    size_bytes=int(getattr(recording, "size_bytes", 0) or 0),
                    available_source_count=ready_count,
                    blocked_source_count=blocked_count,
                    external_video_status=video["status"],
                    external_video_file_name=video.get("file_name"),
                    external_video_reason=video.get("reason"),
                )
            )
        return SummaryRecordingListResponse(
            project_id=request.project_id,
            recordings=rows,
            total_count=int(recordings_response.total_count),
        )

    def _external_video_status(
        self,
        project_id: str,
        recording_id: str,
    ) -> dict[str, str | None]:
        checker = getattr(self._sources, "external_video_status", None)
        if callable(checker):
            result = checker(project_id, recording_id)
            if isinstance(result, dict):
                status = str(result.get("status") or "not_detected")
                if status not in {"detected", "not_detected", "unreadable"}:
                    status = "unreadable"
                return {
                    "status": status,
                    "file_name": result.get("file_name"),
                    "reason": result.get("reason"),
                }
        # A test/future source catalog that does not yet implement media
        # inspection must not infer detection from a source's READY state.
        return {
            "status": "not_detected",
            "file_name": None,
            "reason": "External/action video inspection is unavailable.",
        }

