"""Gaze pages/batches, recording reads and derived-artifact read helpers."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Iterator, Optional
import pyarrow as pa
from headgaze_v01.api.contracts import (
    GazePageResponse,
    GazeWindowPageResponse,
    GetGazePageRequest,
    GetGazeWindowPageRequest,
    GetRecordingRequest,
    ListRecordingsRequest,
    RecordingDetail,
    RecordingListResponse,
)
from headgaze_v01.application.artifact_queries import (
    GazeSampleSummary,
    PreprocessingRunCounts,
    read_parquet_field_names,
    read_parquet_row_count,
    read_parquet_rows,
    read_participant_label,
    read_preprocessing_run_counts,
    read_scene_resolution_px,
    read_session_duration_seconds,
    summarize_gaze_samples,
)
from headgaze_v01.application.statistics_video_identity import resolve_scene_video_fingerprint


class DataFacade:
    """Mixin for ``HeadGazeEngine``: Gaze pages/batches, recording reads and derived-artifact read helpers. Methods use the engine's ``self.<service>`` attributes."""

    # Data Access
    def get_gaze_page(self, request: GetGazePageRequest) -> GazePageResponse:
        return self.data_service.get_gaze_page(request)

    def get_gaze_window_page(
        self, request: GetGazeWindowPageRequest
    ) -> GazeWindowPageResponse:
        return self.data_service.get_gaze_window_page(request)

    def iter_gaze_batches(
        self,
        project_id: str,
        recording_id: str,
        columns: Optional[list[str]] = None,
        batch_size: int = 10000,
    ) -> Iterator[pa.RecordBatch]:
        return self.data_service.iter_gaze_batches(
            project_id=project_id,
            recording_id=recording_id,
            columns=columns,
            batch_size=batch_size,
        )

    def get_recording_detail(self, request: GetRecordingRequest) -> RecordingDetail:
        return self.data_service.get_recording_detail(request)

    def list_recordings(self, request: ListRecordingsRequest) -> RecordingListResponse:
        return self.data_service.list_recordings(request)

    # Derived-artifact reads (plain data; logic lives in application.artifact_queries)
    def read_parquet_rows(self, path: Path, columns: Optional[list[str]] = None) -> list[dict[str, Any]]:
        """Read a Parquet table (optionally a column subset) as a list of row dicts."""
        return read_parquet_rows(path, columns)

    def read_parquet_row_count(self, path: Path) -> int:
        """Return the row count of a Parquet file from its metadata."""
        return read_parquet_row_count(path)

    def read_session_duration_seconds(self, parquet_path: Path, row_count: int) -> float:
        """Return the session duration in seconds derived from ``t_session_us``."""
        return read_session_duration_seconds(parquet_path, row_count)

    def read_preprocessing_run_counts(self, run_json_path: Path) -> PreprocessingRunCounts:
        """Return the row counters recorded in a preprocessing ``run.json``."""
        return read_preprocessing_run_counts(run_json_path)

    def read_scene_resolution_px(self, manifest_path: Path) -> Optional[tuple[int, int]]:
        """Return the scene resolution recorded in a recording ``manifest.json``."""
        return read_scene_resolution_px(manifest_path)

    def summarize_gaze_samples(self, gaze_path: Path) -> GazeSampleSummary:
        """Return the eligibility summary of a ``gaze_samples.parquet`` file."""
        return summarize_gaze_samples(gaze_path)

    def read_participant_label(self, path: Path) -> str:
        """Return the stripped ``participant_label`` of the first row, or ``""``."""
        return read_participant_label(path)

    def read_parquet_field_names(self, path: Path) -> list[str]:
        """Return the column names of a Parquet file from its schema."""
        return read_parquet_field_names(path)

    def statistics_scene_video_fingerprint(self, recording_dir: Path) -> str:
        """Return the trusted scene-video SHA-256 for a recording, or ``""``."""
        return resolve_scene_video_fingerprint(recording_dir)
