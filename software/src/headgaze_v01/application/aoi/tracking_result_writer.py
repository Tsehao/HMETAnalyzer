"""Writer service for storing AOI tracking results into Parquet and JSON files."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from typing import Sequence
import pyarrow as pa
import pyarrow.parquet as pq

from headgaze_v01.application.aoi.models import (
    AoiMaskRevision,
    AoiReview,
    AoiTrackState,
    RecordingAoiStatus,
    TrackingRun,
    TrackingExecutionState,
    TrackingUnitRun,
)
from headgaze_v01.infrastructure.filesystem_store import FilesystemStore
from headgaze_v01.application.aoi.source_artifact_paths import source_aoi_write_dir, source_namespace_name
from headgaze_v01.infrastructure.path_policy import ensure_path_budget


class TrackingResultBatchSession:
    """Bounded, temporary Parquet writer for one legacy tracking run."""

    def __init__(
        self,
        writer: "TrackingResultWriter",
        project_id: str,
        recording_id: str,
        run: TrackingRun,
    ) -> None:
        self._writer = writer
        # External-camera tracking must never overwrite the original-scene
        # flat artifacts.  The run's immutable source ID selects an isolated
        # artifact namespace; legacy original runs retain their historic
        # paths for compatibility.
        self._aoi_dir = writer._aoi_dir(project_id, recording_id, run)
        self._run = run
        self._track_state_path = self._aoi_dir / f".track_state.{run.run_id}.parquet.tmp"
        self._mask_path = self._aoi_dir / f".masks.{run.run_id}.parquet.tmp"
        self._track_state_writer: pq.ParquetWriter | None = None
        self._mask_writer: pq.ParquetWriter | None = None
        self._closed = False
        self._committed = False
        self._track_state_count = 0
        self._mask_count = 0
        self._track_state_path.unlink(missing_ok=True)
        self._mask_path.unlink(missing_ok=True)
        try:
            self._track_state_writer = pq.ParquetWriter(
                self._track_state_path,
                writer._track_state_schema(),
            )
            self._mask_writer = pq.ParquetWriter(
                self._mask_path,
                writer._mask_schema(),
            )
        except Exception:
            self.abort()
            raise

    def append(
        self,
        track_states: Sequence[AoiTrackState],
        mask_revisions: Sequence[AoiMaskRevision],
    ) -> None:
        if self._closed:
            raise RuntimeError("Tracking result batch session is already closed.")
        if track_states:
            table = pa.Table.from_pylist(
                [state.model_dump(mode="json") for state in track_states],
                schema=self._writer._track_state_schema(),
            )
            assert self._track_state_writer is not None
            self._track_state_writer.write_table(table)
            self._track_state_count += len(track_states)
        if mask_revisions:
            table = pa.Table.from_pylist(
                [mask.model_dump(mode="json") for mask in mask_revisions],
                schema=self._writer._mask_schema(),
            )
            assert self._mask_writer is not None
            self._mask_writer.write_table(table)
            self._mask_count += len(mask_revisions)

    def commit(self) -> None:
        if self._closed:
            raise RuntimeError("Tracking result batch session is already closed.")
        try:
            self._close_parquet_writers()
            run_file = self._aoi_dir / "runs" / f"{self._run.run_id}.json"
            self._writer._write_json(run_file, self._run.model_dump(mode="json"))
            os.replace(
                self._track_state_path,
                self._aoi_dir / "track_state.parquet",
            )
            os.replace(self._mask_path, self._aoi_dir / "masks.parquet")
            review = AoiReview(
                recording_id=self._run.recording_id,
                status=RecordingAoiStatus.TRACKED,
                issue_review_completed=False,
                full_review_completed=False,
                current_data_revision=0,
            )
            self._writer._write_json(
                self._aoi_dir / "review.json",
                review.model_dump(mode="json"),
            )
            self._committed = True
            self._closed = True
        except Exception:
            self.abort()
            raise

    def abort(self) -> None:
        if not self._closed:
            self._close_parquet_writers()
        self._track_state_path.unlink(missing_ok=True)
        self._mask_path.unlink(missing_ok=True)
        self._closed = True

    def _close_parquet_writers(self) -> None:
        if self._track_state_writer is not None:
            self._track_state_writer.close()
            self._track_state_writer = None
        if self._mask_writer is not None:
            self._mask_writer.close()
            self._mask_writer = None


class TrackingResultWriter:
    def __init__(self, store: FilesystemStore) -> None:
        self._store = store

    def _aoi_dir(
        self,
        project_id: str,
        recording_id: str,
        run: TrackingRun | TrackingUnitRun | None = None,
    ) -> Path:
        source_id = str(getattr(run, "analysis_source_id", "original_scene") or "original_scene")
        p = source_aoi_write_dir(
            self._store.recording_path(project_id, recording_id),
            source_id,
        )
        p.mkdir(parents=True, exist_ok=True)
        (p / "runs").mkdir(parents=True, exist_ok=True)
        (p / "tracking_runs").mkdir(parents=True, exist_ok=True)
        return p

    @staticmethod
    def _write_json(path: Path, payload: dict) -> None:
        tmp_path = path.with_suffix(f"{path.suffix}.tmp")
        with open(tmp_path, "w", encoding="utf-8") as file:
            json.dump(payload, file, indent=2, sort_keys=True)
            file.flush()
            os.fsync(file.fileno())
        os.replace(tmp_path, path)

    @staticmethod
    def _write_parquet(path: Path, rows: Sequence[dict], schema: pa.Schema) -> None:
        table = pa.Table.from_pylist(list(rows), schema=schema)
        tmp_path = path.with_suffix(f"{path.suffix}.tmp")
        pq.write_table(table, tmp_path)
        os.replace(tmp_path, path)

    def _preflight_tracking_paths(
        self,
        project_id: str,
        recording_id: str,
        run: TrackingRun | TrackingUnitRun,
        *,
        unit_run: bool,
    ) -> None:
        valid_project_id = self._store._validated_project_id(project_id)
        valid_recording_id = self._store._validated_recording_id(recording_id)
        recording_dir = (
            self._store.workspace_root
            / "projects"
            / valid_project_id
            / "recordings"
            / valid_recording_id
        )
        aoi_root = recording_dir / "derived" / "aoi"
        namespace = source_namespace_name(
            str(getattr(run, "analysis_source_id", "original_scene") or "original_scene")
        )
        if namespace is not None:
            aoi_root = aoi_root / "sources" / namespace
        planned_paths: list[Path] = [
            recording_dir,
            aoi_root,
            aoi_root / "runs",
            aoi_root / "tracking_runs",
            aoi_root / "track_state.parquet",
            aoi_root / "masks.parquet",
            aoi_root / "review.json",
            aoi_root / "active_tracking_runs.json",
        ]
        if namespace is not None:
            planned_paths.append(aoi_root / "source_namespace.json")
        run_id = str(run.run_id)
        if unit_run:
            runs_root = aoi_root / "tracking_runs"
            final_dir = runs_root / run_id
            staging_dir = runs_root / f".{run_id}.tmp"
            planned_paths.extend((final_dir, staging_dir))
            for name in (
                "run.json",
                "track_state.parquet",
                "masks.parquet",
                "review.json",
                "summary.json",
                "manifest.json",
            ):
                target = staging_dir / name
                planned_paths.extend((target, target.with_suffix(f"{target.suffix}.tmp")))
        else:
            planned_paths.extend(
                (
                    aoi_root / "runs" / f"{run_id}.json",
                    aoi_root / "runs" / f"{run_id}.json.tmp",
                    aoi_root / f".track_state.{run_id}.parquet.tmp",
                    aoi_root / f".masks.{run_id}.parquet.tmp",
                )
            )
        for path in (aoi_root / "active_tracking_runs.json",):
            planned_paths.append(path.with_suffix(f"{path.suffix}.tmp"))
        ensure_path_budget(planned_paths, operation="write AOI tracking artifacts")

    @staticmethod
    def _track_state_schema() -> pa.Schema:
        return pa.schema([
            ("recording_id", pa.string()), ("frame_idx", pa.int64()), ("aoi_id", pa.string()),
            ("run_id", pa.string()), ("frame_time_us", pa.int64()), ("frame_pts", pa.int64()),
            ("state", pa.string()), ("active_revision", pa.int64()),
            ("model_score_raw", pa.float64()), ("quality_score", pa.float64()),
            ("review_priority", pa.float64()), ("review_status", pa.string()),
            ("analysis_source_id", pa.string()), ("analysis_source_kind", pa.string()),
            ("source_video_sha256", pa.string()), ("transfer_run_id", pa.string()),
            ("alignment_id", pa.string()), ("event_projection_id", pa.string()),
            ("updated_at_utc", pa.string()),
        ])

    @staticmethod
    def _mask_schema() -> pa.Schema:
        return pa.schema([
            ("recording_id", pa.string()), ("frame_idx", pa.int64()), ("aoi_id", pa.string()),
            ("frame_time_us", pa.int64()), ("frame_pts", pa.int64()),
            ("revision", pa.int64()), ("is_active", pa.bool_()), ("source", pa.string()),
            ("mask_height", pa.int64()), ("mask_width", pa.int64()), ("rle_counts", pa.string()),
            ("bbox_x", pa.int64()), ("bbox_y", pa.int64()), ("bbox_w", pa.int64()),
            ("bbox_h", pa.int64()), ("centroid_x", pa.float64()), ("centroid_y", pa.float64()),
            ("area", pa.int64()), ("model_score_raw", pa.float64()), ("parent_revision", pa.int64()),
            ("run_id", pa.string()), ("analysis_source_id", pa.string()),
            ("analysis_source_kind", pa.string()), ("source_video_sha256", pa.string()),
            ("transfer_run_id", pa.string()), ("alignment_id", pa.string()),
            ("event_projection_id", pa.string()), ("created_at_utc", pa.string()),
        ])

    def begin_tracking_run(
        self,
        project_id: str,
        recording_id: str,
        run: TrackingRun,
    ) -> TrackingResultBatchSession:
        """Start a bounded writer for the legacy flat tracking artifacts."""
        if run.recording_id != recording_id:
            raise ValueError("Tracking run recording_id does not match the artifact target.")
        self._preflight_tracking_paths(project_id, recording_id, run, unit_run=False)
        return TrackingResultBatchSession(self, project_id, recording_id, run)

    def publish_unit_run(
        self,
        project_id: str,
        recording_id: str,
        run: TrackingUnitRun,
        track_states: Sequence[AoiTrackState],
        mask_revisions: Sequence[AoiMaskRevision],
    ) -> TrackingUnitRun:
        """Atomically publish one recording/AOI result without overwriting history."""
        if run.recording_id != recording_id:
            raise ValueError("Tracking run recording_id does not match the artifact target.")
        self._preflight_tracking_paths(project_id, recording_id, run, unit_run=True)
        aoi_dir = self._aoi_dir(project_id, recording_id, run)
        runs_dir = aoi_dir / "tracking_runs"
        final_dir = runs_dir / run.run_id
        if final_dir.exists():
            raise FileExistsError(f"Tracking run already exists: {run.run_id}")
        temp_dir = runs_dir / f".{run.run_id}.tmp"
        if temp_dir.exists():
            shutil.rmtree(temp_dir)
        temp_dir.mkdir(parents=True, exist_ok=False)
        try:
            self._write_json(temp_dir / "run.json", run.model_dump(mode="json"))
            self._write_parquet(
                temp_dir / "track_state.parquet",
                [state.model_dump(mode="json") for state in track_states],
                self._track_state_schema(),
            )
            self._write_parquet(
                temp_dir / "masks.parquet",
                [mask.model_dump(mode="json") for mask in mask_revisions],
                self._mask_schema(),
            )
            self._write_json(
                temp_dir / "review.json",
                {"review_state": run.review_state.value, "run_id": run.run_id},
            )
            self._write_json(
                temp_dir / "summary.json",
                {
                    "run_id": run.run_id,
                    "recording_id": recording_id,
                    "aoi_id": run.aoi_id,
                    "analysis_source_id": run.analysis_source_id,
                    "analysis_source_kind": run.analysis_source_kind,
                    "source_video_sha256": run.source_video_sha256,
                    "transfer_run_id": run.transfer_run_id,
                    "alignment_id": run.alignment_id,
                    "event_projection_id": run.event_projection_id,
                    "execution_state": run.execution_state.value,
                    "track_state_count": len(track_states),
                    "mask_count": len(mask_revisions),
                },
            )
            self._write_json(
                temp_dir / "manifest.json",
                {
                    "run_id": run.run_id,
                    "analysis_source_id": run.analysis_source_id,
                    "analysis_source_kind": run.analysis_source_kind,
                    "source_video_sha256": run.source_video_sha256,
                    "transfer_run_id": run.transfer_run_id,
                    "alignment_id": run.alignment_id,
                    "event_projection_id": run.event_projection_id,
                    "artifacts": [
                        "run.json", "manifest.json", "track_state.parquet", "masks.parquet",
                        "summary.json", "review.json",
                    ],
                },
            )
            os.replace(temp_dir, final_dir)
            self._update_active_pointer(aoi_dir, run)
        except Exception:
            if temp_dir.exists():
                shutil.rmtree(temp_dir, ignore_errors=True)
            raise
        return run

    def _update_active_pointer(self, aoi_dir: Path, run: TrackingUnitRun) -> None:
        if run.execution_state not in {
            TrackingExecutionState.COMPLETED,
            TrackingExecutionState.PARTIAL,
        }:
            return
        pointer_path = aoi_dir / "active_tracking_runs.json"
        if pointer_path.exists():
            with open(pointer_path, "r", encoding="utf-8") as file:
                pointers = json.load(file)
        else:
            pointers = {}
        entry = dict(pointers.get(run.aoi_id, {}))
        entry["active_run_id"] = run.run_id
        if run.review_state.value == "APPROVED":
            entry["approved_run_id"] = run.run_id
        pointers[run.aoi_id] = entry
        self._write_json(pointer_path, pointers)

    def save_tracking_run(
        self,
        project_id: str,
        recording_id: str,
        run: TrackingRun,
        track_states: Sequence[AoiTrackState],
        mask_revisions: Sequence[AoiMaskRevision],
    ) -> None:
        session = self.begin_tracking_run(project_id, recording_id, run)
        try:
            session.append(track_states, mask_revisions)
            session.commit()
        except Exception:
            session.abort()
            raise
