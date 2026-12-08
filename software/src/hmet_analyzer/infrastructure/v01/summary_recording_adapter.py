"""V01 adapter for the project-level Summary recording read model."""

from __future__ import annotations

from headgaze_v01.api.contracts import ListSummaryRecordingsRequest
from headgaze_v01.api.errors import HeadGazeError

from hmet_analyzer.application.dto.summary_recording import (
    SummaryActivityView,
    SummaryRecordingView,
    SummaryRecordingsView,
)
from hmet_analyzer.application.ports.summary_recording_port import SummaryRecordingPort
from hmet_analyzer.infrastructure.v01.error_mapper import map_v01_error


class V01SummaryRecordingAdapter(SummaryRecordingPort):
    """Keep Summary aggregation and source/media probing inside V01."""

    def __init__(self, engine) -> None:
        self._engine = engine

    @staticmethod
    def _view(item) -> SummaryRecordingView:
        return SummaryRecordingView(
            project_id=item.project_id,
            recording_id=item.recording_id,
            participant_id=item.participant_id,
            status=item.status,
            adapter_id=item.adapter_id,
            created_at_utc=item.created_at_utc,
            gaze_rows_total=item.gaze_rows_total,
            scene_frames_total=item.scene_frames_total,
            data_version=item.data_version,
            size_bytes=item.size_bytes,
            available_source_count=item.available_source_count,
            blocked_source_count=item.blocked_source_count,
            external_video_status=item.external_video_status,
            external_video_file_name=item.external_video_file_name,
            external_video_reason=item.external_video_reason,
            gaze_valid_percent=item.gaze_valid_percent,
            duration_s=item.duration_s,
            native_events_available=item.native_events_available,
            event_run_count=item.event_run_count,
            mapping_status=item.mapping_status,
            epoch_status=item.epoch_status,
            streams=tuple(sorted(item.streams.items())),
            stream_files=tuple(sorted(item.stream_files.items())),
            stale_streams=tuple(item.stale_streams),
        )

    def list_summary_recordings(
        self,
        project_id: str,
        *,
        limit: int | None = None,
        offset: int = 0,
    ) -> SummaryRecordingsView:
        try:
            result = self._engine.list_summary_recordings(
                ListSummaryRecordingsRequest(
                    project_id=project_id,
                    limit=limit,
                    offset=offset,
                )
            )
            return SummaryRecordingsView(
                project_id=result.project_id,
                recordings=tuple(self._view(item) for item in result.recordings),
                total_count=result.total_count,
                source_root=result.source_root,
                recent_activity=tuple(
                    SummaryActivityView(
                        kind=item.kind,
                        recording_id=item.recording_id,
                        participant_id=item.participant_id,
                        at_utc=item.at_utc,
                        status=item.status,
                    )
                    for item in result.recent_activity
                ),
            )
        except HeadGazeError as error:
            raise map_v01_error(error) from error
