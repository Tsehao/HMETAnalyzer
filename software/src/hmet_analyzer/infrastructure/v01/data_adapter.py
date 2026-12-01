"""V01 Data Adapter implementing DataPort."""

from __future__ import annotations

from headgaze_v01 import HeadGazeEngine
from headgaze_v01.api.contracts import GetRecordingRequest, ListRecordingsRequest
from headgaze_v01.api.errors import HeadGazeError

from hmet_analyzer.application.dto.project import RecordingDetailView
from hmet_analyzer.application.ports.data_port import DataPort
from hmet_analyzer.infrastructure.v01.error_mapper import map_v01_error


class V01DataAdapter(DataPort):
    """Adapts HeadGazeEngine data services to DataPort."""

    def __init__(self, engine: HeadGazeEngine) -> None:
        self._engine = engine

    def _sync_info(self, project_id: str, recording_id: str) -> tuple[bool, str | None]:
        try:
            from headgaze_v01.api.contracts import ListAnalysisSourcesRequest
            sources = self._engine.list_analysis_sources(
                ListAnalysisSourcesRequest(project_id=project_id, recording_id=recording_id)
            ).sources
            synced = next((s for s in sources if getattr(s, "kind", "") == "synced_external" and getattr(s, "available", False)), None)
            if synced is not None:
                return True, synced.video_path
        except Exception:
            pass
        return False, None

    def list_recordings(
        self,
        project_id: str,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[RecordingDetailView]:
        try:
            req = ListRecordingsRequest(project_id=project_id, limit=limit, offset=offset)
            res = self._engine.list_recordings(req)
            result = []
            for r in res.recordings:
                is_synced, primary_path = self._sync_info(project_id, r.recording_id)
                result.append(
                    RecordingDetailView(
                        project_id=r.project_id,
                        recording_id=r.recording_id,
                        participant_id=r.participant_id,
                        status=r.status.value,
                        adapter_id=r.adapter_id,
                        created_at_utc=r.created_at_utc.isoformat(),
                        gaze_rows_total=r.gaze_rows_total,
                        scene_frames_total=r.scene_frames_total,
                        data_version=r.data_version,
                        size_bytes=r.size_bytes,
                        is_synced=is_synced,
                        primary_video_path=primary_path,
                    )
                )
            return result
        except HeadGazeError as e:
            raise map_v01_error(e) from e

    def list_recordings_lightweight(
        self,
        project_id: str,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[RecordingDetailView]:
        """Fast manifest-only listing for project activation without source scanning."""
        try:
            req = ListRecordingsRequest(project_id=project_id, limit=limit, offset=offset)
            res = self._engine.list_recordings(req)
            return [
                RecordingDetailView(
                    project_id=r.project_id,
                    recording_id=r.recording_id,
                    participant_id=r.participant_id,
                    status=r.status.value,
                    adapter_id=r.adapter_id,
                    created_at_utc=r.created_at_utc.isoformat(),
                    gaze_rows_total=r.gaze_rows_total,
                    scene_frames_total=r.scene_frames_total,
                    data_version=r.data_version,
                    size_bytes=r.size_bytes,
                    is_synced=False,
                    primary_video_path=None,
                )
                for r in res.recordings
            ]
        except HeadGazeError as e:
            raise map_v01_error(e) from e


    def get_recording_detail(
        self,
        project_id: str,
        recording_id: str,
    ) -> RecordingDetailView:
        try:
            req = GetRecordingRequest(project_id=project_id, recording_id=recording_id)
            r = self._engine.get_recording_detail(req)
            is_synced, primary_path = self._sync_info(project_id, recording_id)
            return RecordingDetailView(
                project_id=r.project_id,
                recording_id=r.recording_id,
                participant_id=r.participant_id,
                status=r.status.value,
                adapter_id=r.adapter_id,
                created_at_utc=r.created_at_utc.isoformat(),
                gaze_rows_total=r.gaze_rows_total,
                scene_frames_total=r.scene_frames_total,
                data_version=r.data_version,
                size_bytes=r.size_bytes,
                is_synced=is_synced,
                primary_video_path=primary_path,
            )
        except HeadGazeError as e:
            raise map_v01_error(e) from e
