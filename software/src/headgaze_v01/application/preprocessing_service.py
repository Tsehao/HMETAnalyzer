from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from collections import Counter
from typing import Callable, Optional
import uuid

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

from headgaze_v01.api.contracts import (
    GetPreprocessingRunRequest,
    ListPreprocessingRunsRequest,
    PreprocessingJobSummary,
    PreprocessingRunDetail,
    PreprocessingRunListResponse,
    ProgressEvent,
    StartPreprocessingRequest,
)
from headgaze_v01.api.errors import ErrorCode, HeadGazeError
from headgaze_v01.application.jobs import CancellationToken, ProgressSink
from headgaze_v01.domain.enums import JobStatus
from headgaze_v01.domain.ids import ProjectId, RecordingId, new_preprocess_run_id
from headgaze_v01.infrastructure.derived_run_store import DerivedRunStore
from headgaze_v01.infrastructure.filesystem_store import FilesystemStore
from headgaze_v01.preprocessing.directions import process_directions
from headgaze_v01.preprocessing.interpolation import reconstruct_short_gaps
from headgaze_v01.preprocessing.method_registry import algorithm_versions
from headgaze_v01.preprocessing.models import (
    PreprocessingQualityMetrics,
)
from headgaze_v01.preprocessing.protocol import GapCarryState, SmoothingCarryState
from headgaze_v01.preprocessing.smoothing import apply_gaze_smoothing
from headgaze_v01.preprocessing.validity import apply_validity_filter


def _whole_recording(parquet_path: Path) -> pa.RecordBatch:
    """Read a recording as one batch, so no result depends on where a batch ends."""
    table = pq.read_table(parquet_path).unify_dictionaries().combine_chunks()
    batches = table.to_batches()
    if not batches:
        return pa.RecordBatch.from_pylist([], schema=table.schema)
    if len(batches) > 1:
        raise HeadGazeError(
            ErrorCode.INTERNAL_ERROR,
            "The recording is too large to process as one batch.",
        )
    return batches[0]


def _changed_rows(before: pa.RecordBatch, after: pa.RecordBatch) -> int:
    """Count rows whose scene coordinates differ between two stages."""
    if before is after:
        return 0
    changed = np.zeros(before.num_rows, dtype=bool)
    for name in ("gaze_x_processed_px", "gaze_y_processed_px"):
        old, new = (
            batch.column(name).to_numpy(zero_copy_only=False) for batch in (before, after)
        )
        changed |= (old != new) & ~(np.isnan(old) & np.isnan(new))
    return int(changed.sum())


class PreprocessingService:
    """Runs gaze preprocessing on a whole recording and commits its results atomically."""

    def __init__(self, store: FilesystemStore) -> None:
        self.store = store
        self.derived_store = DerivedRunStore(store)

    def _compute_file_sha256(self, path: Path) -> str:
        h = hashlib.sha256()
        with open(path, "rb") as f:
            while chunk := f.read(65536):
                h.update(chunk)
        return h.hexdigest()

    def start_preprocessing(
        self,
        request: StartPreprocessingRequest,
        cancellation: Optional[CancellationToken] = None,
        progress_callback: Optional[Callable[[ProgressEvent], None]] = None,
    ) -> PreprocessingJobSummary:
        job_id = f"job_prep_{uuid.uuid4().hex[:12]}"
        started_at = datetime.now(timezone.utc)

        project_id = ProjectId(request.project_id)
        recording_id = RecordingId(request.recording_id)
        rec_dir = self.store.recording_path(project_id, recording_id)
        parquet_path = rec_dir / "gaze_samples.parquet"

        if not parquet_path.exists():
            raise HeadGazeError(
                ErrorCode.SOURCE_NOT_FOUND,
                f"gaze_samples.parquet missing for recording '{recording_id}'",
            )

        input_data_sha256 = self._compute_file_sha256(parquet_path)
        config_sha256 = request.config.sha256()
        versions = algorithm_versions(request.config)

        # Handle run reuse if requested
        if request.reuse_existing:
            matched_run_id = self.derived_store.find_matching_preprocessing_run(
                project_id, recording_id, input_data_sha256, config_sha256, versions
            )
            if matched_run_id:
                run_dir = self.derived_store.preprocessing_run_dir(project_id, recording_id, matched_run_id)
                metrics_file = run_dir / "quality_metrics.json"
                metrics = None
                if metrics_file.exists():
                    try:
                        with open(metrics_file, "r", encoding="utf-8") as f:
                            metrics = PreprocessingQualityMetrics(**json.load(f))
                    except Exception:
                        pass

                return PreprocessingJobSummary(
                    job_id=job_id,
                    status=JobStatus.SUCCEEDED,
                    project_id=request.project_id,
                    recording_id=request.recording_id,
                    preprocess_run_id=matched_run_id,
                    started_at_utc=started_at,
                    completed_at_utc=datetime.now(timezone.utc),
                    quality_metrics=metrics,
                )

        # Read recording scene resolution from manifest if available
        scene_res = [0, 0]
        manifest_path = rec_dir / "manifest.json"
        if manifest_path.exists():
            try:
                with open(manifest_path, "r", encoding="utf-8") as f:
                    m_data = json.load(f)
                imp_run = m_data.get("import_run") or {}
                scene_res = [imp_run.get("scene_width_px", 0) or 0, imp_run.get("scene_height_px", 0) or 0]
            except Exception:
                pass

        preprocess_run_id = str(new_preprocess_run_id())
        staging_dir = self.derived_store.create_preprocessing_staging(
            project_id, recording_id, preprocess_run_id
        )

        sink = ProgressSink(job_id, callback=progress_callback)
        sink.emit(
            stage="preprocessing",
            completed_units=0,
            total_units=1,
            unit="recording",
            percent=0.0,
            message_code="PREPROCESSING_STARTED",
        )

        try:
            def cancelled() -> Optional[PreprocessingJobSummary]:
                if not (cancellation and cancellation.is_cancelled()):
                    return None
                self.derived_store.cleanup_preprocessing_staging(
                    project_id, recording_id, preprocess_run_id
                )
                return PreprocessingJobSummary(
                    job_id=job_id,
                    status=JobStatus.CANCELLED,
                    project_id=request.project_id,
                    recording_id=request.recording_id,
                    started_at_utc=started_at,
                    completed_at_utc=datetime.now(timezone.utc),
                    error_code=ErrorCode.JOB_CANCELLED.value,
                    error_message="Preprocessing job cancelled by user",
                )

            if (summary := cancelled()) is not None:
                return summary
            raw = _whole_recording(parquet_path)

            # 1. Validity filtering
            kept, all_exclusions = apply_validity_filter(raw, request.config.validity)
            sample_valid = (
                np.asarray(kept.column("preprocess_valid").to_numpy(zero_copy_only=False)) == 1
            )
            if (summary := cancelled()) is not None:
                return summary

            # 2. Smoothing
            smoothed, _ = apply_gaze_smoothing(
                kept, request.config.smoothing, SmoothingCarryState()
            )
            smoothed_rows = _changed_rows(kept, smoothed)
            if (summary := cancelled()) is not None:
                return summary

            # 3. Interpolation
            processed, _, all_reconstructions = reconstruct_short_gaps(
                smoothed, request.config.interpolation, GapCarryState()
            )
            if (summary := cancelled()) is not None:
                return summary

            # 4. The same smoothing and gap filling for recorded 3D directions
            processed, direction_result = process_directions(
                processed, sample_valid, request.config
            )
            if (summary := cancelled()) is not None:
                return summary

            total_rows = raw.num_rows
            raw_valid = (
                raw.column("gaze_valid").to_pylist()
                if "gaze_valid" in raw.schema.names
                else [1] * total_rows
            )
            valid_before = sum(1 for value in raw_valid if value == 1)
            valid_after = sum(
                1 for value in processed.column("preprocess_valid").to_pylist() if value == 1
            )
            processed_table = pa.Table.from_batches([processed])

            # Metadata for processed parquet
            meta = {
                b"schema_name": b"gaze_samples_processed",
                b"schema_version": b"1.0.0",
                b"input_data_hash": input_data_sha256.encode("utf-8"),
                b"preprocess_run_id": preprocess_run_id.encode("utf-8"),
                b"config_sha256": config_sha256.encode("utf-8"),
                b"coordinate_space": b"scene_pixel",
                b"time_unit": b"us",
            }
            processed_table = processed_table.replace_schema_metadata(meta)

            # Write processed parquet
            pq.write_table(
                processed_table,
                staging_dir / "gaze_samples_processed.parquet",
                compression="snappy",
            )

            # Write exclusions.parquet
            if all_exclusions:
                excl_schema = pa.schema([
                    pa.field("sample_id", pa.int64(), nullable=False),
                    pa.field("t_session_us", pa.int64(), nullable=False),
                    pa.field("reason", pa.string(), nullable=False),
                    pa.field("original_gaze_valid", pa.int8(), nullable=False),
                ])
                excl_table = pa.Table.from_pylist(all_exclusions, schema=excl_schema)
                pq.write_table(excl_table, staging_dir / "exclusions.parquet", compression="snappy")

            # Exclusion reason distribution
            excl_counts: dict[str, int] = {}
            for item in all_exclusions:
                r = item["reason"]
                excl_counts[r] = excl_counts.get(r, 0) + 1

            # Write quality_metrics.json
            metrics_obj = PreprocessingQualityMetrics(
                total_samples=total_rows,
                valid_samples_before=valid_before,
                valid_samples_after=valid_after,
                interpolated_samples=len(all_reconstructions),
                smoothed_samples=smoothed_rows,
                excluded_samples=len(all_exclusions),
                exclusion_reasons=excl_counts,
            )
            with open(staging_dir / "quality_metrics.json", "w", encoding="utf-8") as f:
                f.write(metrics_obj.model_dump_json(indent=2))

            # Write run.json
            run_manifest = {
                "preprocess_run_id": preprocess_run_id,
                "status": "succeeded",
                "input_recording_id": str(recording_id),
                "input_data_sha256": input_data_sha256,
                "config_sha256": config_sha256,
                "config": request.config.to_dict(),
                "algorithm_versions": versions,
                "processed_rows": total_rows,
                "excluded_rows": len(all_exclusions),
                "smoothed_rows": smoothed_rows,
                "reconstructed_rows": len(all_reconstructions),
                # A cubic spline uses a line where it would be unreliable.
                "reconstruction_methods": dict(
                    Counter(item["method"] for item in all_reconstructions)
                ),
                "direction_processing": direction_result,
                "time_unit": "us",
                "coordinate_space": "scene_pixel",
                "scene_resolution_px": scene_res,
                "created_at_utc": datetime.now(timezone.utc).isoformat(),
            }
            with open(staging_dir / "run.json", "w", encoding="utf-8") as f:
                json.dump(run_manifest, f, indent=2)

            # Atomic commit
            self.derived_store.commit_preprocessing_run(project_id, recording_id, preprocess_run_id)

            sink.emit(
                stage="preprocessing",
                completed_units=1,
                total_units=1,
                unit="recording",
                percent=100.0,
                message_code="PREPROCESSING_COMPLETED",
            )

            return PreprocessingJobSummary(
                job_id=job_id,
                status=JobStatus.SUCCEEDED,
                project_id=request.project_id,
                recording_id=request.recording_id,
                preprocess_run_id=preprocess_run_id,
                started_at_utc=started_at,
                completed_at_utc=datetime.now(timezone.utc),
                quality_metrics=metrics_obj,
            )

        except Exception as e:
            self.derived_store.fail_preprocessing_staging(
                project_id, recording_id, preprocess_run_id, reason=str(e)
            )
            if isinstance(e, HeadGazeError):
                raise
            raise HeadGazeError(
                ErrorCode.INTERNAL_ERROR,
                f"Preprocessing failed: {e}",
            ) from e

    def list_runs(self, request: ListPreprocessingRunsRequest) -> PreprocessingRunListResponse:
        project_id = ProjectId(request.project_id)
        recording_id = RecordingId(request.recording_id)
        raw_runs = self.derived_store.list_preprocessing_runs(project_id, recording_id)

        details: list[PreprocessingRunDetail] = []
        for r in raw_runs:
            try:
                details.append(
                    PreprocessingRunDetail(
                        preprocess_run_id=r["preprocess_run_id"],
                        status=r.get("status", "unknown"),
                        created_at_utc=r["created_at_utc"],
                        config_sha256=r["config_sha256"],
                        processed_rows=r.get("processed_rows", 0),
                        excluded_rows=r.get("excluded_rows", 0),
                        reconstructed_rows=r.get("reconstructed_rows", 0),
                        time_unit=r.get("time_unit", "us"),
                        coordinate_space=r.get("coordinate_space", "scene_pixel"),
                    )
                )
            except Exception:
                continue
        return PreprocessingRunListResponse(runs=details)

    def get_run(self, request: GetPreprocessingRunRequest) -> PreprocessingRunDetail:
        project_id = ProjectId(request.project_id)
        recording_id = RecordingId(request.recording_id)
        run_dir = self.derived_store.preprocessing_run_dir(project_id, recording_id, request.preprocess_run_id)
        run_json = run_dir / "run.json"

        if not run_json.exists():
            raise HeadGazeError(
                ErrorCode.RECORDING_NOT_FOUND,
                f"Preprocessing run '{request.preprocess_run_id}' not found",
            )

        with open(run_json, "r", encoding="utf-8") as f:
            r = json.load(f)

        return PreprocessingRunDetail(
            preprocess_run_id=r["preprocess_run_id"],
            status=r.get("status", "unknown"),
            created_at_utc=r["created_at_utc"],
            config_sha256=r["config_sha256"],
            processed_rows=r.get("processed_rows", 0),
            excluded_rows=r.get("excluded_rows", 0),
            reconstructed_rows=r.get("reconstructed_rows", 0),
            time_unit=r.get("time_unit", "us"),
            coordinate_space=r.get("coordinate_space", "scene_pixel"),
        )
