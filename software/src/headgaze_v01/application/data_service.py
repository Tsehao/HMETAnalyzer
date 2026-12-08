from __future__ import annotations

import os
from pathlib import Path
from typing import Iterator, Optional
import pyarrow as pa

from headgaze_v01.api.contracts import (
    GazeBatchRequest,
    GazeBatchResponse,
    GazePageResponse,
    GazeWindowPageResponse,
    GazeSchemaSummaryDTO,
    GetGazeWindowPageRequest,
    GetGazePageRequest,
    GetGazeSchemaRequest,
    GetImportReportRequest,
    GetRecordingRequest,
    ImportReport,
    RecordingDetail,
    ListRecordingsRequest,
    RecordingListResponse,
)
from headgaze_v01.api.errors import HeadGazeError, ErrorCode
from headgaze_v01.domain.gaze_schema import build_gaze_samples_schema
from headgaze_v01.domain.ids import ProjectId, RecordingId
from headgaze_v01.domain.manifests import ImportRunRecord, RecordingManifest
from headgaze_v01.infrastructure.filesystem_store import FilesystemStore
from headgaze_v01.infrastructure.parquet_store import ParquetStore

class DataService:
    def __init__(self, store: FilesystemStore) -> None:
        self.store = store
        self.parquet_store = ParquetStore()

    def get_gaze_schema(self, request: GetGazeSchemaRequest) -> GazeSchemaSummaryDTO:
        schema = build_gaze_samples_schema()
        return GazeSchemaSummaryDTO(
            schema_version="v1",
            total_fields=len(schema.names),
            field_names=list(schema.names),
        )

    def get_gaze_page(self, request: GetGazePageRequest) -> GazePageResponse:
        project_id = ProjectId(request.project_id)
        recording_id = RecordingId(request.recording_id)
        
        recording_dir = self.store.recording_path(project_id, recording_id)
        parquet_path = recording_dir / "gaze_samples.parquet"
        
        if not parquet_path.exists():
            raise HeadGazeError(
                ErrorCode.SOURCE_NOT_FOUND,
                f"gaze_samples.parquet not found for recording '{recording_id}' in project '{project_id}'",
            )

        page_data = self.parquet_store.read_gaze_page(
            parquet_path=parquet_path,
            columns=request.columns,
            start_sample_id=request.start_sample_id,
            limit=request.limit,
        )

        return GazePageResponse(
            project_id=request.project_id,
            recording_id=request.recording_id,
            sample_id_start=page_data["sample_id_start"],
            sample_id_end=page_data["sample_id_end"],
            total_rows_returned=page_data["total_rows_returned"],
            next_cursor=page_data["next_cursor"],
            columns=page_data["columns"],
            rows=page_data["rows"],
        )

    def get_gaze_window_page(
        self, request: GetGazeWindowPageRequest
    ) -> GazeWindowPageResponse:
        """Return one bounded page from an exact time-filtered gaze window."""
        project_id = ProjectId(request.project_id)
        recording_id = RecordingId(request.recording_id)
        recording_dir = self.store.recording_path(project_id, recording_id)
        parquet_path = recording_dir / "gaze_samples.parquet"
        if not parquet_path.exists():
            raise HeadGazeError(
                ErrorCode.SOURCE_NOT_FOUND,
                f"gaze_samples.parquet not found for recording '{recording_id}' in project '{project_id}'",
            )

        page_data = self.parquet_store.read_gaze_time_window_page(
            parquet_path=parquet_path,
            start_us=request.start_us,
            end_us=request.end_us,
            offset=request.offset,
            limit=request.limit,
            columns=request.columns,
        )
        return GazeWindowPageResponse(
            project_id=request.project_id,
            recording_id=request.recording_id,
            start_us=request.start_us,
            end_us=request.end_us,
            offset=request.offset,
            total_rows_returned=page_data["total_rows_returned"],
            next_cursor=page_data["next_cursor"],
            columns=page_data["columns"],
            rows=page_data["rows"],
        )

    def get_gaze_batch(self, request: GazeBatchRequest) -> GazeBatchResponse:
        project_id = ProjectId(request.project_id)
        recording_id = RecordingId(request.recording_id)
        
        recording_dir = self.store.recording_path(project_id, recording_id)
        parquet_path = recording_dir / "gaze_samples.parquet"
        if not parquet_path.exists():
            raise HeadGazeError(
                ErrorCode.SOURCE_NOT_FOUND,
                f"gaze_samples.parquet not found for recording '{recording_id}' in project '{project_id}'",
            )

        # batch_index 0-based; start_sample_id = batch_index * batch_size
        start_sid = request.batch_index * request.batch_size if hasattr(request, "batch_index") else 0
        page_data = self.parquet_store.read_gaze_page(
            parquet_path=parquet_path,
            columns=request.columns,
            start_sample_id=start_sid,
            limit=request.batch_size,
        )

        return GazeBatchResponse(
            project_id=request.project_id,
            recording_id=request.recording_id,
            batch_index=getattr(request, "batch_index", 0),
            rows_in_batch=page_data["total_rows_returned"],
            columns=page_data["columns"],
            rows=page_data["rows"],
        )

    def iter_gaze_batches(
        self,
        project_id: str,
        recording_id: str,
        columns: Optional[list[str]] = None,
        batch_size: int = 10000,
    ) -> Iterator[pa.RecordBatch]:
        rec_dir = self.store.recording_path(ProjectId(project_id), RecordingId(recording_id))
        parquet_path = rec_dir / "gaze_samples.parquet"
        yield from self.parquet_store.iter_gaze_batches(
            parquet_path=parquet_path,
            columns=columns,
            batch_size=batch_size,
        )

    @staticmethod
    def _directory_size_bytes(recording_dir: Path) -> int:
        """Return the on-disk size of a recording package without following links."""
        total = 0
        if not recording_dir.exists():
            return total

        # ``os.scandir`` entries carry their stat data on Windows, so this
        # costs one directory read per folder instead of one call per file.
        # It runs in a worker while a project opens; less Python here leaves
        # more time for the GUI thread.
        pending = [os.fspath(recording_dir)]
        while pending:
            try:
                with os.scandir(pending.pop()) as entries:
                    for entry in entries:
                        try:
                            if entry.is_symlink():
                                # A recording package is owned by the workspace.
                                # Count a link itself, never what it points to.
                                total += entry.stat(follow_symlinks=False).st_size
                            elif entry.is_dir(follow_symlinks=False):
                                pending.append(entry.path)
                            else:
                                total += entry.stat(follow_symlinks=False).st_size
                        except OSError:
                            # A partially written or concurrently removed artifact
                            # should not make the entire recording list unavailable.
                            continue
            except OSError:
                continue
        return total

    def _manifest_to_detail(
        self,
        manifest: RecordingManifest,
        recording_dir: Path | None = None,
    ) -> RecordingDetail:
        gaze_rows = 0
        scene_frames = None
        if manifest.import_run:
            gaze_rows = manifest.import_run.gaze_rows_total
            scene_frames = manifest.import_run.scene_frames_total

        data_version = manifest.source_summary.source_hash_sha256 if manifest.source_summary else None
        package_dir = recording_dir or self.store.recording_path(
            manifest.project_id,
            manifest.recording_id,
        )

        return RecordingDetail(
            project_id=manifest.project_id,
            recording_id=manifest.recording_id,
            participant_id=manifest.participant_id,
            status=manifest.status,
            adapter_id=manifest.adapter_id,
            created_at_utc=manifest.created_at_utc,
            gaze_rows_total=gaze_rows,
            scene_frames_total=scene_frames,
            data_version=data_version,
            size_bytes=self._directory_size_bytes(package_dir),
        )

    def get_recording_detail(self, request: GetRecordingRequest) -> RecordingDetail:
        project_id = ProjectId(request.project_id)
        recording_id = RecordingId(request.recording_id)
        
        manifest_path = self.store.recording_manifest_path(project_id, recording_id)
        if not manifest_path.exists():
            raise HeadGazeError(
                ErrorCode.SOURCE_NOT_FOUND,
                f"Recording manifest not found for '{recording_id}'",
            )

        manifest = self.store.read_json_model(manifest_path, RecordingManifest)
        return self._manifest_to_detail(manifest)

    def list_recordings(self, request: ListRecordingsRequest) -> RecordingListResponse:
        project_id = ProjectId(request.project_id)
        project_dir = self.store.project_path(project_id)
        if not project_dir.exists():
            raise HeadGazeError(
                ErrorCode.PROJECT_NOT_FOUND,
                f"Project not found: '{project_id}'",
            )
            
        recordings_dir = project_dir / "recordings"
        if not recordings_dir.exists():
            return RecordingListResponse(recordings=[], total_count=0)
            
        recordings = []
        for rec_dir in recordings_dir.iterdir():
            if not rec_dir.is_dir():
                continue
            manifest_path = rec_dir / "manifest.json"
            if manifest_path.exists():
                try:
                    manifest = self.store.read_json_model(manifest_path, RecordingManifest)
                    recordings.append(self._manifest_to_detail(manifest, rec_dir))
                except Exception as e:
                    raise HeadGazeError(
                        ErrorCode.INTERNAL_ERROR,
                        f"Corrupted manifest found in '{rec_dir.name}': {e}",
                    )
        
        recordings.sort(key=lambda x: x.created_at_utc, reverse=True)
        
        total_count = len(recordings)
        end = None if request.limit is None else request.offset + request.limit
        paginated_list = recordings[request.offset : end]
        
        return RecordingListResponse(recordings=paginated_list, total_count=total_count)

    def get_import_report(self, request: GetImportReportRequest) -> ImportReport:
        project_id = ProjectId(request.project_id)
        recording_id = RecordingId(request.recording_id)
        
        manifest_path = self.store.recording_manifest_path(project_id, recording_id)
        if not manifest_path.exists():
            raise HeadGazeError(
                ErrorCode.SOURCE_NOT_FOUND,
                f"Recording manifest not found for '{recording_id}'",
            )

        manifest = self.store.read_json_model(manifest_path, RecordingManifest)
        import_run_path = self.store.recording_path(project_id, recording_id) / "import_run.json"
        
        import_run: Optional[ImportRunRecord] = None
        if import_run_path.exists():
            import_run = self.store.read_json_model(import_run_path, ImportRunRecord)

        gaze_rows = import_run.gaze_rows_total if import_run else 0
        scene_frames = import_run.scene_frames_total if import_run else None
        imp_id = import_run.import_run_id if import_run else "imp_none"
        scene_width = import_run.scene_width_px if import_run else None
        scene_height = import_run.scene_height_px if import_run else None
        dim_source = import_run.dimension_source if import_run else None
        frame_base = import_run.frame_index_base if import_run else 0
        import_warnings = list(import_run.import_warnings) if import_run else []

        # Derive passed from manifest status: only READY means a successful import
        from headgaze_v01.domain.enums import PackageStatus
        passed = manifest.status == PackageStatus.READY
        summary = "Import completed successfully" if passed else f"Recording status: {manifest.status}"

        return ImportReport(
            project_id=manifest.project_id,
            recording_id=manifest.recording_id,
            import_run_id=imp_id,
            passed=passed,
            status=manifest.status,
            gaze_rows_total=gaze_rows,
            scene_frames_total=scene_frames,
            scene_width_px=scene_width,
            scene_height_px=scene_height,
            dimension_source=dim_source,
            frame_index_base=frame_base,
            warnings=import_warnings,
            summary_message=summary,
        )
