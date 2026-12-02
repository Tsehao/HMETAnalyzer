"""Materialize synchronized external-camera gaze and events into a full dataset view.

When an external camera (e.g. Action Cam) is temporally aligned via motion-DTW
and spatially mapped via point/fixation transfer, this service constructs a
complete, first-class dataset package under ``recordings/<id>/views/action_external/``
(with a compatibility metadata copy under the project's ``derived_runs`` tree).

The output dataset mirrors the exact schema of a primary eye-tracker recording:
- ``dataset_meta.json``: Video metadata, resolution, FPS, total frames, alignment source, status.
- ``gaze_samples.parquet`` & ``gaze.csv``: Re-projected gaze points on the Action camera canvas.
- ``fixations.csv``: Spatial centroids & durations mapped to Action camera frame indices and timestamps.
- ``saccades.csv``: Mapped start/end positions & DTW-projected timeline intervals.
- ``blinks.csv``: Physiological eye states mapped to Action video timestamps and frame indices.
- ``events.csv``: Consolidated chronological event sequence.
"""

from __future__ import annotations

import csv
from datetime import datetime, timezone
import hashlib
import json
import logging
import math
from pathlib import Path
import shutil
from typing import Any, Iterable, Optional

import pyarrow as pa
import pyarrow.parquet as pq

from headgaze_v01.domain.ids import ProjectId, RecordingId
from headgaze_v01.application.external_video_link import linked_external_video
from headgaze_v01.application.media_resolver import (
    resolve_external_video,
    stems_from_provider,
)
from headgaze_v01.application.sync_frame_map import FrameSyncMap, load_frame_sync_map
from headgaze_v01.infrastructure.filesystem_store import FilesystemStore
from headgaze_v01.infrastructure.media_probe import display_dimensions, probe_media_file

logger = logging.getLogger(__name__)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _finite(value: Any, default: float | None = None) -> float | None:
    try:
        val = float(value)
        return val if math.isfinite(val) else default
    except (TypeError, ValueError):
        return default


def _nullable_int(value: Any) -> int | None:
    number = _finite(value)
    if number is None or not number.is_integer():
        return None
    return int(number)


def _first_coordinate(row: dict[str, Any], *aliases: str) -> float | None:
    """Read the first finite action-coordinate alias without dropping zero."""

    for alias in aliases:
        value = _finite(row.get(alias))
        if value is not None:
            return value
    return None


def _truthy(value: Any) -> bool:
    return str(value or "").strip().casefold() in {"1", "true", "yes", "y", "t"}


def _write_csv(path: Path, rows: list[dict[str, Any]], fieldnames: Iterable[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = list(fieldnames)
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            clean = {}
            for f in fields:
                val = row.get(f, "")
                if isinstance(val, float) and not math.isfinite(val):
                    val = ""
                clean[f] = val
            writer.writerow(clean)


def _read_csv(path: Path) -> list[dict[str, str]]:
    if not path.is_file():
        return []
    try:
        with path.open("r", encoding="utf-8", newline="") as stream:
            return list(csv.DictReader(stream))
    except (OSError, UnicodeError):
        return []


class ActionDatasetMaterializer:
    """Service to construct and persist a full dataset package for external camera views."""

    def __init__(self, store: FilesystemStore) -> None:
        self.store = store

    def materialize(
        self,
        project_id: str,
        recording_id: str,
        transfer_run_id: Optional[str] = None,
        operator: str = "user",
    ) -> dict[str, Any]:
        """Convert sync output into a complete, standalone view dataset."""
        rec_dir = self.store.recording_path(ProjectId(project_id), RecordingId(recording_id))
        if not rec_dir.exists():
            raise FileNotFoundError(f"Recording not found: {rec_dir}")

        self.store.prepare_project_derived_runs(project_id)
        canonical_recording_runs_dir = self.store.project_derived_runs_recording_dir(
            project_id, recording_id
        )
        derived_view_dir = self.store.project_derived_runs_recording_path(
            project_id, recording_id, "views", "action_external"
        )
        if derived_view_dir.parent.is_symlink() or derived_view_dir.is_symlink():
            raise ValueError(
                f"Unsafe project-local action view path: {derived_view_dir}"
            )
        legacy_recording_roots = tuple(
            root / recording_id
            for root in self.store.legacy_project_derived_runs_roots(project_id)
        )

        # 1. Discover the sync transfer output
        derived_root = canonical_recording_runs_dir
        transfer_dir = self._find_transfer_dir(derived_root, transfer_run_id)
        if transfer_dir is None:
            for legacy_root in legacy_recording_roots:
                transfer_dir = self._find_transfer_dir(legacy_root, transfer_run_id)
                if transfer_dir is not None:
                    derived_root = legacy_root
                    break
        if transfer_dir is None:
            raise FileNotFoundError(
                f"No completed gaze transfer run found for recording '{recording_id}' in project '{project_id}'"
            )

        # 2. Discover and probe the action video
        action_video_path = self._find_action_video(rec_dir, derived_root, transfer_dir)
        if not action_video_path or not action_video_path.is_file():
            raise FileNotFoundError(f"Action video not found for recording '{recording_id}'")

        media_info = probe_media_file(action_video_path)
        action_width, action_height = display_dimensions(media_info)
        action_fps = _finite(getattr(media_info, "fps", None), default=29.97)
        total_frames = getattr(media_info, "total_frames", None) or 0

        # 3. Read DTW alignment parameters
        alpha, beta = self._read_alignment_params(derived_root, transfer_dir)
        frame_map_path = transfer_dir / "frame_sync_map.csv"
        frame_sync_map: FrameSyncMap | None = None
        if frame_map_path.is_file():
            relation_path = transfer_dir / "frame_sync_relations.csv"
            metadata_path = transfer_dir / "frame_sync_map_metadata.json"
            frame_sync_map = load_frame_sync_map(
                frame_map_path,
                relation_path=relation_path if relation_path.is_file() else None,
                metadata_path=metadata_path if metadata_path.is_file() else None,
            )

        # 4. Load & convert Gaze samples
        gaze_results_path = transfer_dir / "gaze_transfer_results.csv"
        gaze_rows = _read_csv(gaze_results_path)
        if not gaze_rows:
            raise ValueError(f"No gaze samples in {gaze_results_path}")

        converted_gaze = self._convert_gaze_samples(
            gaze_rows,
            action_width,
            action_height,
            action_fps,
            alpha,
            beta,
            frame_sync_map=frame_sync_map,
        )

        # 5. Load & convert Fixations
        fixation_transfer_path = transfer_dir / "fixation_transfer.csv"
        fixation_rows = _read_csv(fixation_transfer_path)
        self._validate_canonical_transfer_rows(gaze_rows, fixation_rows)
        event_projection_rows = _read_csv(transfer_dir / "event_time_projection.csv")
        converted_fixations = self._convert_fixations(
            fixation_rows,
            converted_gaze,
            action_fps,
            event_projection_rows=event_projection_rows,
            exact_frame_map_available=frame_sync_map is not None,
        )

        # 6. Extract & project Blinks & Saccades
        converted_blinks, converted_saccades = self._project_blinks_and_saccades(
            rec_dir,
            derived_root,
            alpha,
            beta,
            action_fps,
            converted_gaze,
            event_projection_rows=event_projection_rows,
            exact_frame_map_available=frame_sync_map is not None,
        )

        # 7. Merge all into events.csv
        all_events = self._merge_events(
            converted_fixations, converted_saccades, converted_blinks
        )

        # 8. Define target dataset view directory
        # Primary location: recordings/<id>/views/action_external/
        view_dir = rec_dir / "views" / "action_external"
        view_dir.mkdir(parents=True, exist_ok=True)
        temporal_map_provenance = self._copy_temporal_map_provenance(
            transfer_dir, view_dir, frame_sync_map
        )

        # 9. Write out files
        # A. gaze.csv
        gaze_csv_path = view_dir / "gaze.csv"
        _write_csv(
            gaze_csv_path,
            converted_gaze,
            [
                "sample_id",
                "source_sample_id",
                "source_frame_index",
                "source_time_sec",
                "source_timestamp_value",
                "timestamp_us",
                "action_time_sec",
                "action_projected_time_sec",
                "frame_index",
                "gaze_x",
                "gaze_y",
                "gaze_valid",
                "source_valid",
                "source_gaze_valid",
                "confidence",
                "confidence_level",
                "mapping_reason",
                "manual_review_required",
                "evidence_backed",
                "mapping_method",
                "coordinate_space",
                "target_time_basis",
                "temporal_mapping_status",
                "time_map_status",
                "dtw_support_status",
                "temporal_mapping_review_required",
            ],
        )

        # B. gaze_samples.parquet
        self._write_gaze_parquet(view_dir / "gaze_samples.parquet", converted_gaze)

        # C. fixations.csv
        _write_csv(
            view_dir / "fixations.csv",
            converted_fixations,
            [
                "event_id",
                "transfer_fixation_id",
                "fixation_index",
                "source_onset_us",
                "source_offset_us",
                "source_duration_us",
                "source_duration_ms",
                "source_time_basis",
                "source_frame_start",
                "source_frame_end",
                "source_sample_ids",
                "onset_us",
                "offset_us",
                "duration_ms",
                "action_onset_us",
                "action_offset_us",
                "action_duration_ms",
                "position_x",
                "position_y",
                "position_coordinate_space",
                "position_unit",
                "position_method",
                "mapping_confidence",
                "mapping_status",
                "confidence_level",
                "mapping_reason",
                "manual_review_required",
                "evidence_backed",
                "action_frame_start",
                "action_frame_end",
                "temporal_mapping_status",
                "temporal_mapping_review_required",
            ],
        )

        # D. saccades.csv
        _write_csv(
            view_dir / "saccades.csv",
            converted_saccades,
            [
                "event_id",
                "saccade_index",
                "onset_us",
                "offset_us",
                "duration_ms",
                "source_onset_us",
                "source_offset_us",
                "source_duration_us",
                "source_duration_ms",
                "source_time_basis",
                "action_projected_onset_us",
                "action_projected_offset_us",
                "projection_status",
                "start_x",
                "start_y",
                "end_x",
                "end_y",
                "amplitude",
                "amplitude_unit",
                "peak_velocity",
                "peak_velocity_unit",
                "kinematics_source",
                "action_duration_ms",
                "action_frame_start",
                "action_frame_end",
                "temporal_mapping_status",
            ],
        )

        # E. blinks.csv
        _write_csv(
            view_dir / "blinks.csv",
            converted_blinks,
            [
                "event_id",
                "blink_index",
                "onset_us",
                "offset_us",
                "duration_ms",
                "source_onset_us",
                "source_offset_us",
                "source_duration_us",
                "source_duration_ms",
                "source_time_basis",
                "action_projected_onset_us",
                "action_projected_offset_us",
                "projection_status",
                "action_duration_ms",
                "action_frame_start",
                "action_frame_end",
                "temporal_mapping_status",
            ],
        )

        # F. events.csv
        _write_csv(
            view_dir / "events.csv",
            all_events,
            [
                "event_id",
                "event_type",
                "onset_us",
                "offset_us",
                "duration_ms",
                "action_duration_ms",
                "source_onset_us",
                "source_offset_us",
                "source_duration_us",
                "source_duration_ms",
                "source_time_basis",
                "action_projected_onset_us",
                "action_projected_offset_us",
                "frame_start",
                "frame_end",
                "action_frame_start",
                "action_frame_end",
                "position_x",
                "position_y",
                "confidence",
                "confidence_level",
                "mapping_reason",
                "manual_review_required",
                "evidence_backed",
            ],
        )

        # G. dataset_meta.json
        meta = {
            "schema_version": "view-dataset/v1",
            "view_id": "action_external",
            "view_kind": "synced_external",
            "project_id": project_id,
            "recording_id": recording_id,
            "video_file": action_video_path.name,
            "video_path": str(action_video_path),
            "width_px": action_width,
            "height_px": action_height,
            "fps": action_fps,
            "total_frames": total_frames,
            "total_samples": len(converted_gaze),
            "valid_samples": sum(1 for g in converted_gaze if g.get("gaze_valid")),
            "low_confidence_samples": sum(
                1 for g in converted_gaze if g.get("manual_review_required")
            ),
            "evidence_backed_samples": sum(
                1 for g in converted_gaze if g.get("evidence_backed")
            ),
            "total_fixations": len(converted_fixations),
            "low_confidence_fixations": sum(
                1 for f in converted_fixations if f.get("manual_review_required")
            ),
            "evidence_backed_fixations": sum(
                1 for f in converted_fixations if f.get("evidence_backed")
            ),
            "total_saccades": len(converted_saccades),
            "total_blinks": len(converted_blinks),
            "total_events": len(all_events),
            "transfer_run_id": transfer_dir.name,
            "temporal_mapping": temporal_map_provenance,
            "verified_by": operator,
            "created_at_utc": _utc_now(),
            "status": "VERIFIED",
        }
        with (view_dir / "dataset_meta.json").open("w", encoding="utf-8") as f:
            json.dump(meta, f, indent=2, ensure_ascii=False)

        # Keep the compatibility metadata copy inside the canonical project
        # package, even when the transfer itself was read from a legacy tree.
        derived_view_dir.mkdir(parents=True, exist_ok=True)
        with (derived_view_dir / "dataset_meta.json").open("w", encoding="utf-8") as f:
            json.dump(meta, f, indent=2, ensure_ascii=False)

        logger.info(
            "Materialized full action dataset for recording '%s' into %s: %d samples, %d fixations, %d saccades, %d blinks",
            recording_id,
            view_dir,
            len(converted_gaze),
            len(converted_fixations),
            len(converted_saccades),
            len(converted_blinks),
        )

        return {
            "status": "success",
            "view_id": "action_external",
            "view_dir": str(view_dir),
            "video_path": str(action_video_path),
            "total_samples": len(converted_gaze),
            "total_fixations": len(converted_fixations),
            "total_saccades": len(converted_saccades),
            "total_blinks": len(converted_blinks),
            "total_events": len(all_events),
            "dataset_meta": meta,
        }

    def _find_transfer_dir(self, derived_root: Path, transfer_run_id: Optional[str]) -> Optional[Path]:
        gaze_transfer_root = derived_root / "sync" / "motion_dtw" / "gaze_transfer"
        if not gaze_transfer_root.is_dir():
            return None
        if transfer_run_id:
            specific = gaze_transfer_root / transfer_run_id
            if specific.is_dir():
                return specific
            for candidate in gaze_transfer_root.iterdir():
                if not candidate.is_dir() or not (candidate / "gaze_transfer_results.csv").is_file():
                    continue
                try:
                    manifest = json.loads((candidate / "manifest.json").read_text(encoding="utf-8"))
                except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                    continue
                if str(manifest.get("transfer_run_id") or "") == str(transfer_run_id):
                    return candidate
            # A requested immutable run is a pin, not a hint to choose the
            # newest attempt when the identity cannot be resolved.
            return None
        candidates = [
            d for d in gaze_transfer_root.iterdir()
            if d.is_dir() and (d / "gaze_transfer_results.csv").is_file()
        ]
        if not candidates:
            return None
        candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        return candidates[0]

    @staticmethod
    def _copy_temporal_map_provenance(
        transfer_dir: Path,
        view_dir: Path,
        frame_sync_map: FrameSyncMap | None,
    ) -> dict[str, Any]:
        artifact_names = (
            "frame_sync_map.csv",
            "frame_sync_map_metadata.json",
            "frame_sync_map_lineage.json",
            "frame_sync_relations.csv",
            "frame_sync_relations_lineage.json",
            "event_time_projection.csv",
            "temporal_alignment_snapshot.json",
        )
        artifact_hashes: dict[str, str] = {}
        for name in artifact_names:
            source = transfer_dir / name
            if not source.is_file():
                continue
            target = view_dir / name
            shutil.copyfile(source, target)
            artifact_hashes[name] = hashlib.sha256(target.read_bytes()).hexdigest()

        event_projection_rows = _read_csv(transfer_dir / "event_time_projection.csv")
        event_projection_counts: dict[str, int] = {}
        for row in event_projection_rows:
            event_type = str(row.get("event_type") or "unknown").strip().casefold() or "unknown"
            event_projection_counts[event_type] = event_projection_counts.get(event_type, 0) + 1
        event_projection = (
            {
                "artifact": "event_time_projection.csv",
                "sha256": artifact_hashes.get("event_time_projection.csv"),
                "row_count": len(event_projection_rows),
                "event_type_counts": event_projection_counts,
            }
            if (transfer_dir / "event_time_projection.csv").is_file()
            else None
        )
        if frame_sync_map is None:
            return {
                "status": "legacy_unverified",
                "time_basis": "legacy_unspecified",
                "primary_map": None,
                "relation_map": None,
                "event_projection": event_projection,
                "artifacts": artifact_hashes,
            }
        time_basis = next(
            (row.time_basis for row in frame_sync_map.rows.values() if row.time_basis != "legacy_unspecified"),
            "legacy_unspecified",
        )
        return {
            "status": "exact_frame_map" if time_basis == "per_video_presentation_timestamp" else "legacy_unverified",
            "time_basis": time_basis,
            "primary_map": {
                "artifact": "frame_sync_map.csv",
                "sha256": frame_sync_map.sha256,
                "schema_version": "frame-sync-map/v2" if any(row.scene_pts_us is not None for row in frame_sync_map.rows.values()) else "frame-sync-map/v1-legacy",
                "row_count": len(frame_sync_map.rows),
            },
            "relation_map": (
                {
                    "artifact": "frame_sync_relations.csv",
                    "sha256": frame_sync_map.relation_sha256,
                    "schema_version": "frame-sync-relations/v1",
                    "row_count": len(frame_sync_map.relation_rows),
                }
                if frame_sync_map.relation_rows
                else None
            ),
            "metadata_sha256": frame_sync_map.metadata_sha256,
            "event_projection": event_projection,
            "artifacts": artifact_hashes,
        }

    @staticmethod
    def _validate_canonical_transfer_rows(
        gaze_rows: list[dict[str, str]], fixation_rows: list[dict[str, str]]
    ) -> None:
        """Reject legacy shapes that would force a lossy compatibility view."""

        if not fixation_rows:
            raise ValueError(
                "Canonical fixation_transfer.csv is missing or empty; refusing to recluster gaze samples."
            )
        sample_ids = [
            str(row.get("sample_id") if row.get("sample_id") is not None else "").strip()
            for row in gaze_rows
        ]
        if any(not value for value in sample_ids):
            raise ValueError(
                "Canonical gaze transfer rows require a stable sample_id; legacy input is structurally inadequate."
            )
        if len(sample_ids) != len(set(sample_ids)):
            raise ValueError("Canonical gaze transfer rows contain duplicate sample_id values.")

        fixation_ids: list[str] = []
        for row in fixation_rows:
            raw_fixation_id = row.get("transfer_fixation_id")
            if raw_fixation_id in (None, ""):
                raw_fixation_id = row.get("fixation_id")
            fixation_id = str(raw_fixation_id if raw_fixation_id is not None else "").strip()
            raw_event_id = row.get("event_id")
            event_id = str(raw_event_id if raw_event_id is not None else "").strip()
            if not fixation_id or not event_id:
                raise ValueError(
                    "Canonical fixation rows require transfer_fixation_id and event_id; "
                    "legacy input is structurally inadequate."
                )
            fixation_ids.append(fixation_id)
        if len(fixation_ids) != len(set(fixation_ids)):
            raise ValueError("Canonical fixation transfer rows contain duplicate fixation IDs.")

    def _find_action_video(
        self, rec_dir: Path, derived_root: Path, transfer_dir: Path
    ) -> Optional[Path]:
        linked = linked_external_video(rec_dir)
        if linked is not None:
            return linked
        source_action = rec_dir / "source" / "sceneaction.mp4"
        if source_action.is_file():
            return source_action

        snapshot = transfer_dir / "source_video_snapshot.json"
        if snapshot.is_file():
            try:
                with snapshot.open("r", encoding="utf-8") as f:
                    data = json.load(f)
                    path = Path(data.get("action_video_path", ""))
                    if path.is_file():
                        return path
            except Exception:
                pass

        # Settings batch B: last-resort fallback walks the shared external
        # video resolver (one basename list, case-insensitive) instead of the
        # old fuzzy "action anywhere in the name" scan, so every consumer
        # agrees on which file is the external action video.  A wired stem
        # provider decides the list and whether discovery is enabled.
        return resolve_external_video(
            rec_dir,
            stems_from_provider(
                getattr(self, "external_video_stems_provider", None)
            ),
        )

    def _read_alignment_params(self, derived_root: Path, transfer_dir: Path) -> tuple[float, float]:
        snapshot = transfer_dir / "temporal_alignment_snapshot.json"
        if snapshot.is_file():
            try:
                with snapshot.open("r", encoding="utf-8") as f:
                    data = json.load(f)
                    alpha = _finite(data.get("action_time_per_scene_time"), 1.0) or 1.0
                    beta = _finite(data.get("action_time_at_scene_zero_sec"), 0.0) or 0.0
                    return alpha, beta
            except Exception:
                pass

        align_file = derived_root / "sync" / "motion_dtw" / "alignment_result.json"
        if align_file.is_file():
            try:
                with align_file.open("r", encoding="utf-8") as f:
                    data = json.load(f)
                    alpha = _finite(data.get("action_time_per_scene_time"), 1.0) or 1.0
                    beta = _finite(data.get("action_time_at_scene_zero_sec"), 0.0) or 0.0
                    return alpha, beta
            except Exception:
                pass

        return 1.0, 0.0

    def _convert_gaze_samples(
        self,
        rows: list[dict[str, str]],
        action_w: Optional[int],
        action_h: Optional[int],
        fps: float,
        alpha: float,
        beta: float,
        *,
        frame_sync_map: FrameSyncMap | None = None,
    ) -> list[dict[str, Any]]:
        out = []
        for idx, row in enumerate(rows):
            sample_id = int(row["sample_id"])
            source_frame_raw = _finite(row.get("source_frame_index", row.get("scene_frame")))
            source_frame = (
                int(source_frame_raw)
                if source_frame_raw is not None and source_frame_raw.is_integer()
                else None
            )
            source_time_sec = _finite(row.get("source_time_sec", row.get("scene_time_sec")))
            map_row = frame_sync_map.lookup(source_frame) if frame_sync_map is not None and source_frame is not None else None
            if frame_sync_map is not None:
                if map_row is None:
                    time_sec = None
                    projected_time_sec = None
                    frame_idx = None
                    temporal_status = "MISSING_PRIMARY_MAP_ROW"
                    time_map_status = "UNAVAILABLE"
                    dtw_support_status = "UNAVAILABLE"
                    target_time_basis = "frame_sync_map_unavailable"
                    temporal_review_required = True
                else:
                    temporal_status = map_row.mapping_status
                    time_map_status = map_row.time_map_status
                    dtw_support_status = map_row.dtw_support_status
                    target_time_basis = map_row.time_basis
                    temporal_review_required = bool(
                        map_row.review_required
                        or map_row.mapping_status != "MAPPED"
                        or map_row.time_map_status == "EXTRAPOLATED"
                        or map_row.dtw_support_status == "EXTRAPOLATED"
                    )
                    if map_row.mapping_status == "MAPPED" and map_row.action_frame >= 0:
                        frame_idx = int(map_row.action_frame)
                        time_sec = float(map_row.action_time_sec)
                    else:
                        frame_idx = None
                        time_sec = None
                    projected_time_sec = map_row.action_projected_time_sec
            else:
                time_sec = _finite(row.get("action_time_sec"))
                if time_sec is None:
                    if source_time_sec is not None:
                        time_sec = source_time_sec * alpha + beta
                    else:
                        time_sec = idx / max(1.0, fps)
                action_frame = row.get("action_frame")
                frame_idx = (
                    int(float(action_frame))
                    if action_frame and action_frame.strip()
                    else round(time_sec * fps)
                )
                projected_time_sec = _finite(row.get("action_projected_time_sec"))
                temporal_status = "LEGACY_AFFINE"
                time_map_status = "LEGACY_UNSPECIFIED"
                dtw_support_status = "UNVERIFIED"
                target_time_basis = "legacy_affine_or_nominal_fps"
                temporal_review_required = True
            time_us = round(time_sec * 1_000_000) if time_sec is not None else None

            gx = _first_coordinate(
                row,
                "action_gaze_x",
                "position_x",
                "gaze_x",
                "action_gaze_x_px",
            )
            gy = _first_coordinate(
                row,
                "action_gaze_y",
                "position_y",
                "gaze_y",
                "action_gaze_y_px",
            )
            valid_flag = _truthy(row.get("valid")) if "valid" in row else True
            gaze_flag = _truthy(row.get("gaze_valid")) if "gaze_valid" in row else True
            coordinate_available = gx is not None and gy is not None
            strict_valid = bool(valid_flag and gaze_flag and coordinate_available)
            # A finite action coordinate remains consumable even when the
            # transfer pipeline's strict quality flags reject its evidence.
            # Keep those flags as diagnostics instead of hiding the candidate.
            if "valid" in row:
                source_valid = valid_flag
            else:
                source_valid = None
            if "gaze_valid" in row:
                source_gaze_valid = gaze_flag
            else:
                source_gaze_valid = None

            conf = _finite(row.get("mapping_confidence"))
            if conf is None:
                conf = _finite(row.get("match_confidence"))
            if conf is None:
                conf = _finite(row.get("track_confidence"))
            if conf is None:
                conf = 0.0
            confidence_level = str(row.get("confidence_level") or "").strip() or (
                "HIGH" if conf >= 0.8 else "MEDIUM" if conf >= 0.5 else "LOW"
            )
            mapping_reason = str(
                row.get("mapping_reason")
                or row.get("tracking_rejection_reason")
                or row.get("rejection_reason")
                or ""
            ).strip()
            # Temporal-map review is reported separately so an older,
            # unverified time basis does not rewrite the spatial transfer's
            # confidence/evidence decision.
            manual_review_required = _truthy(row.get("manual_review_required"))
            evidence_backed = _truthy(row.get("evidence_backed"))
            if "evidence_backed" not in row and not manual_review_required:
                evidence_backed = bool(strict_valid and confidence_level != "VERY_LOW")

            out.append({
                "sample_id": sample_id,
                "source_sample_id": sample_id,
                "source_frame_index": source_frame if source_frame is not None else "",
                "source_time_sec": source_time_sec if source_time_sec is not None else "",
                "source_timestamp_value": str(row.get("timestamp", row.get("source_timestamp_value", "")) or ""),
                "timestamp_us": time_us,
                "action_time_sec": time_sec,
                "action_projected_time_sec": projected_time_sec if projected_time_sec is not None else "",
                "frame_index": frame_idx if frame_idx is not None else "",
                "gaze_x": gx if gx is not None else "",
                "gaze_y": gy if gy is not None else "",
                "gaze_valid": coordinate_available,
                "source_valid": source_valid,
                "source_gaze_valid": source_gaze_valid,
                "confidence": conf,
                "confidence_level": confidence_level,
                "mapping_reason": mapping_reason,
                "manual_review_required": manual_review_required,
                "evidence_backed": evidence_backed,
                "mapping_method": row.get("mapping_method") or row.get("transfer_source") or "",
                "coordinate_space": "action_camera_pixel",
                "target_time_basis": target_time_basis,
                "temporal_mapping_status": temporal_status,
                "time_map_status": time_map_status,
                "dtw_support_status": dtw_support_status,
                "temporal_mapping_review_required": temporal_review_required,
            })
        return out

    def _convert_fixations(
        self,
        fixation_rows: list[dict[str, str]],
        converted_gaze: list[dict[str, Any]],
        fps: float,
        *,
        event_projection_rows: list[dict[str, str]] | None = None,
        exact_frame_map_available: bool = False,
    ) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        projections = {
            str(row.get("event_id") or "").strip(): row
            for row in (event_projection_rows or [])
            if str(row.get("event_id") or "").strip()
        }
        for ordinal, row in enumerate(fixation_rows, start=1):
            event_id = str(row.get("event_id") or "")
            projection = projections.get(event_id)
            temporal_status = (
                str(projection.get("projection_status") or "UNAVAILABLE").upper()
                if projection
                else ("UNMAPPED" if exact_frame_map_available else "LEGACY_UNSPECIFIED")
            )
            if projection and temporal_status == "MAPPED":
                onset = _finite(projection.get("action_onset_us"))
                offset = _finite(projection.get("action_offset_us"))
                frame_start = _finite(projection.get("action_frame_start"))
                frame_end = _finite(projection.get("action_frame_end"))
            elif exact_frame_map_available:
                onset = offset = None
                frame_start = frame_end = None
            else:
                onset = _finite(row.get("action_onset_us"))
                offset = _finite(row.get("action_offset_us"))
                frame_start = _finite(row.get("action_frame_start"))
                frame_end = _finite(row.get("action_frame_end"))
            onset_us = int(onset) if onset is not None else ""
            offset_us = int(offset) if offset is not None else ""
            action_duration_ms = (
                round((offset - onset) / 1000.0, 1)
                if onset is not None and offset is not None
                else ""
            )
            source_onset = _finite(row.get("source_onset_us"))
            source_offset = _finite(row.get("source_offset_us"))
            source_duration = _finite(row.get("source_duration_us"))
            if source_duration is None and source_onset is not None and source_offset is not None:
                source_duration = source_offset - source_onset
            duration_ms = (
                round(source_duration / 1000.0, 1)
                if source_duration is not None
                else action_duration_ms
            )
            x = _first_coordinate(
                row, "action_gaze_x", "position_x", "gaze_x", "action_gaze_x_px"
            )
            y = _first_coordinate(
                row, "action_gaze_y", "position_y", "gaze_y", "action_gaze_y_px"
            )
            raw_fixation_id = row.get("transfer_fixation_id") or row.get("fixation_id")
            fixation_index = _finite(row.get("fixation_index"))
            if fixation_index is None:
                fixation_index = _finite(raw_fixation_id)
            if fixation_index is None:
                fixation_index = ordinal
            confidence = _finite(row.get("mapping_confidence"))
            manual_review = _truthy(row.get("manual_review_required"))
            temporal_review = temporal_status not in {"MAPPED", "LEGACY_UNSPECIFIED"}
            evidence = (
                _truthy(row.get("evidence_backed"))
                if "evidence_backed" in row
                else bool(x is not None and y is not None and not manual_review)
            )
            out.append(
                {
                    "event_id": event_id,
                    "transfer_fixation_id": str(raw_fixation_id or ""),
                    "fixation_index": int(fixation_index),
                    "source_onset_us": int(source_onset) if source_onset is not None else "",
                    "source_offset_us": int(source_offset) if source_offset is not None else "",
                    "source_duration_us": int(source_duration) if source_duration is not None else "",
                    "source_duration_ms": round(source_duration / 1000.0, 1) if source_duration is not None else "",
                    "source_time_basis": row.get("source_time_basis") or "unavailable",
                    "source_frame_start": row.get("source_frame_start") or row.get("scene_frame_start") or "",
                    "source_frame_end": row.get("source_frame_end") or row.get("scene_frame_end") or "",
                    "source_sample_ids": row.get("source_sample_ids") or "",
                    "onset_us": onset_us,
                    "offset_us": offset_us,
                    "duration_ms": duration_ms,
                    "action_onset_us": onset_us,
                    "action_offset_us": offset_us,
                    "action_duration_ms": action_duration_ms,
                    "position_x": x if x is not None else "",
                    "position_y": y if y is not None else "",
                    "position_coordinate_space": row.get("coordinate_space") or "action_camera_pixel",
                    "position_unit": "px",
                    "position_method": row.get("mapping_method") or "",
                    "mapping_confidence": confidence if confidence is not None else "",
                    "mapping_status": str(row.get("mapping_status") or "UNMAPPED"),
                    "confidence_level": str(row.get("confidence_level") or "UNAVAILABLE"),
                    "mapping_reason": str(row.get("mapping_reason") or row.get("reason") or ""),
                    "manual_review_required": manual_review,
                    "evidence_backed": evidence,
                    "action_frame_start": int(frame_start) if frame_start is not None else "",
                    "action_frame_end": int(frame_end) if frame_end is not None else "",
                    "temporal_mapping_status": temporal_status,
                    "temporal_mapping_review_required": temporal_review,
                }
            )
        return out

    def _project_blinks_and_saccades(
        self,
        rec_dir: Path,
        derived_root: Path,
        alpha: float,
        beta: float,
        action_fps: float,
        converted_gaze: list[dict[str, Any]],
        *,
        event_projection_rows: list[dict[str, str]] | None = None,
        exact_frame_map_available: bool = False,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        blinks: list[dict[str, Any]] = []
        saccades: list[dict[str, Any]] = []

        events_root = derived_root / "events"
        event_run_dir = None
        if events_root.is_dir():
            for child in sorted(events_root.iterdir(), reverse=True):
                if child.is_dir() and (child / "blinks.csv").is_file():
                    event_run_dir = child
                    break

        projection_by_id = {
            str(row.get("event_id") or "").strip(): row
            for row in (event_projection_rows or [])
            if str(row.get("event_id") or "").strip()
        }
        has_event_projection = bool(event_projection_rows)
        has_blink_projection = any(
            str(row.get("event_type") or "").strip().casefold() == "blink"
            for row in (event_projection_rows or [])
        )

        def project_event(raw: dict[str, str], fallback_id: str) -> dict[str, Any]:
            event_id = str(raw.get("event_id") or fallback_id)
            projection = projection_by_id.get(event_id)
            source_onset = _finite(raw.get("onset_us"))
            source_offset = _finite(raw.get("offset_us"))
            if projection is not None:
                if source_onset is None:
                    source_onset = _finite(projection.get("source_onset_us"))
                if source_offset is None:
                    source_offset = _finite(projection.get("source_offset_us"))
            source_duration = (
                _finite(raw.get("duration_us"))
                if raw.get("duration_us") not in (None, "")
                else (source_offset - source_onset if source_onset is not None and source_offset is not None else None)
            )
            if source_duration is None and projection is not None:
                source_duration = _finite(projection.get("source_duration_us"))
            projected_onset = _finite(projection.get("action_onset_us")) if projection else None
            projected_offset = _finite(projection.get("action_offset_us")) if projection else None
            projection_status = str(projection.get("projection_status") or "") if projection else ""
            if projection and projection_status == "MAPPED":
                target_onset = projected_onset
                target_offset = projected_offset
                target_frame_start = _finite(projection.get("action_frame_start"))
                target_frame_end = _finite(projection.get("action_frame_end"))
                temporal_status = "MAPPED_FROM_EVENT_PROJECTION"
            elif exact_frame_map_available:
                # The source may still be reviewed, but no affine/FPS estimate
                # can stand in for an exact frame-map event projection.
                target_onset = target_offset = None
                target_frame_start = target_frame_end = None
                temporal_status = projection_status or "UNMAPPED_NO_EVENT_PROJECTION"
            else:
                target_onset = (
                    round((source_onset / 1e6 * alpha + beta) * 1e6)
                    if source_onset is not None else None
                )
                target_offset = (
                    round((source_offset / 1e6 * alpha + beta) * 1e6)
                    if source_offset is not None else None
                )
                target_frame_start = (
                    round(target_onset / 1e6 * action_fps)
                    if target_onset is not None else None
                )
                target_frame_end = (
                    round(target_offset / 1e6 * action_fps)
                    if target_offset is not None else None
                )
                temporal_status = "LEGACY_AFFINE"
            target_duration = (
                target_offset - target_onset
                if target_onset is not None and target_offset is not None
                else None
            )
            return {
                "event_id": event_id,
                "source_onset_us": int(source_onset) if source_onset is not None else "",
                "source_offset_us": int(source_offset) if source_offset is not None else "",
                "source_duration_us": int(source_duration) if source_duration is not None else "",
                "source_duration_ms": round(source_duration / 1000.0, 1) if source_duration is not None else "",
                "source_time_basis": (
                    str(projection.get("source_time_basis") or "t_session_us")
                    if projection is not None and (source_onset is not None or source_offset is not None)
                    else "t_session_us" if source_onset is not None or source_offset is not None else "unavailable"
                ),
                "onset_us": int(target_onset) if target_onset is not None else "",
                "offset_us": int(target_offset) if target_offset is not None else "",
                "duration_ms": round(source_duration / 1000.0, 1) if source_duration is not None else (
                    round(target_duration / 1000.0, 1) if target_duration is not None else ""
                ),
                "action_duration_ms": round(target_duration / 1000.0, 1) if target_duration is not None else "",
                "action_projected_onset_us": int(projected_onset) if projected_onset is not None else "",
                "action_projected_offset_us": int(projected_offset) if projected_offset is not None else "",
                "projection_status": projection_status or temporal_status,
                "temporal_mapping_status": temporal_status,
                "action_frame_start": int(target_frame_start) if target_frame_start is not None else "",
                "action_frame_end": int(target_frame_end) if target_frame_end is not None else "",
            }

        if event_run_dir is not None:
            raw_blinks = _read_csv(event_run_dir / "blinks.csv")
            for idx, b in enumerate(raw_blinks):
                projected = project_event(b, f"blink_{idx + 1:04d}")
                blinks.append({
                    **projected,
                    "blink_index": idx + 1,
                })

            raw_saccades = _read_csv(event_run_dir / "saccades.csv")
            for idx, s in enumerate(raw_saccades):
                projected = project_event(s, f"saccade_{idx + 1:04d}")
                saccades.append({
                    **projected,
                    "saccade_index": idx + 1,
                    "start_x": "",
                    "start_y": "",
                    "end_x": "",
                    "end_y": "",
                    "amplitude": _finite(s.get("amplitude"), 0.0) or 0.0,
                    "amplitude_unit": s.get("amplitude_unit") or "deg",
                    "peak_velocity": _finite(s.get("peak_velocity"), 0.0) or 0.0,
                    "peak_velocity_unit": s.get("peak_velocity_unit") or "deg/s",
                    "kinematics_source": "dtw_projected",
                })

        # The selected projection can be the only published event source for
        # vendor-native runs, which do not have a local saccades.csv. Use its
        # selected Saccade rows by exact event_id rather than dropping them or
        # synthesizing events from gaze gaps.
        existing_saccade_ids = {str(row.get("event_id") or "") for row in saccades}
        for projected_row in event_projection_rows or []:
            if str(projected_row.get("event_type") or "").strip().casefold() != "saccade":
                continue
            event_id = str(projected_row.get("event_id") or "").strip()
            if not event_id or event_id in existing_saccade_ids:
                continue
            source_row = {
                "event_id": event_id,
                "onset_us": projected_row.get("source_onset_us"),
                "offset_us": projected_row.get("source_offset_us"),
                "duration_us": projected_row.get("source_duration_us"),
            }
            saccades.append({
                **project_event(source_row, event_id),
                "saccade_index": len(saccades) + 1,
                "start_x": "",
                "start_y": "",
                "end_x": "",
                "end_y": "",
                "amplitude": "",
                "amplitude_unit": "",
                "peak_velocity": "",
                "peak_velocity_unit": "",
                "kinematics_source": "event_projection",
            })
            existing_saccade_ids.add(event_id)

        if not blinks and converted_gaze and not (
            exact_frame_map_available and has_event_projection and not has_blink_projection
        ):
            in_blink = False
            b_start = 0
            b_start_frame = None
            b_idx = 1
            for g in converted_gaze:
                if not g["gaze_valid"] and not in_blink:
                    in_blink = True
                    b_start = g["timestamp_us"]
                    b_start_frame = g.get("frame_index")
                elif g["gaze_valid"] and in_blink:
                    in_blink = False
                    b_end = g["timestamp_us"]
                    dur = (b_end - b_start) / 1000.0
                    if 40.0 <= dur <= 600.0:
                        b_end_frame = g.get("frame_index")
                        blinks.append({
                            "event_id": f"blink_{b_idx:04d}",
                            "blink_index": b_idx,
                            "onset_us": b_start,
                            "offset_us": b_end,
                            "duration_ms": round(dur, 1),
                            "action_duration_ms": round(dur, 1),
                            "action_frame_start": b_start_frame if b_start_frame is not None else "",
                            "action_frame_end": b_end_frame if b_end_frame is not None else "",
                            "source_time_basis": "unavailable",
                            "projection_status": "DERIVED_FROM_GAZE_TARGET_TIMES",
                            "temporal_mapping_status": "DERIVED_FROM_GAZE_TARGET_TIMES",
                        })
                        b_idx += 1

        return blinks, saccades

    def _merge_events(
        self,
        fixations: list[dict[str, Any]],
        saccades: list[dict[str, Any]],
        blinks: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        merged = []
        for f in fixations:
            merged.append({
                "event_id": f["event_id"],
                "event_type": "Fixation",
                "onset_us": f["onset_us"],
                "offset_us": f["offset_us"],
                "duration_ms": f["duration_ms"],
                "action_duration_ms": f.get("action_duration_ms", ""),
                "source_onset_us": f.get("source_onset_us", ""),
                "source_offset_us": f.get("source_offset_us", ""),
                "source_duration_us": f.get("source_duration_us", ""),
                "source_duration_ms": f.get("source_duration_ms", ""),
                "source_time_basis": f.get("source_time_basis", ""),
                "action_projected_onset_us": f.get("action_onset_us", ""),
                "action_projected_offset_us": f.get("action_offset_us", ""),
                "action_frame_start": f.get("action_frame_start", ""),
                "action_frame_end": f.get("action_frame_end", ""),
                "frame_start": f["action_frame_start"],
                "frame_end": f["action_frame_end"],
                "temporal_mapping_status": f.get("temporal_mapping_status", ""),
                "position_x": f["position_x"],
                "position_y": f["position_y"],
                "confidence": f.get("mapping_confidence", 1.0),
                "confidence_level": f.get("confidence_level", "MEDIUM"),
                "mapping_reason": f.get("mapping_reason", ""),
                "manual_review_required": f.get("manual_review_required", False),
                "evidence_backed": f.get("evidence_backed", not f.get("manual_review_required", False)),
            })
        for s in saccades:
            merged.append({
                "event_id": s["event_id"],
                "event_type": "Saccade",
                "onset_us": s["onset_us"],
                "offset_us": s["offset_us"],
                "duration_ms": s["duration_ms"],
                "action_duration_ms": s.get("action_duration_ms", ""),
                "source_onset_us": s.get("source_onset_us", ""),
                "source_offset_us": s.get("source_offset_us", ""),
                "source_duration_us": s.get("source_duration_us", ""),
                "source_duration_ms": s.get("source_duration_ms", ""),
                "source_time_basis": s.get("source_time_basis", ""),
                "action_projected_onset_us": s.get("action_projected_onset_us", ""),
                "action_projected_offset_us": s.get("action_projected_offset_us", ""),
                "frame_start": s["action_frame_start"],
                "frame_end": s["action_frame_end"],
                "action_frame_start": s["action_frame_start"],
                "action_frame_end": s["action_frame_end"],
                "temporal_mapping_status": s.get("temporal_mapping_status", ""),
                "position_x": s.get("start_x", ""),
                "position_y": s.get("start_y", ""),
                "confidence": 0.9,
            })
        for b in blinks:
            merged.append({
                "event_id": b["event_id"],
                "event_type": "Blink",
                "onset_us": b["onset_us"],
                "offset_us": b["offset_us"],
                "duration_ms": b["duration_ms"],
                "action_duration_ms": b.get("action_duration_ms", ""),
                "source_onset_us": b.get("source_onset_us", ""),
                "source_offset_us": b.get("source_offset_us", ""),
                "source_duration_us": b.get("source_duration_us", ""),
                "source_duration_ms": b.get("source_duration_ms", ""),
                "source_time_basis": b.get("source_time_basis", ""),
                "action_projected_onset_us": b.get("action_projected_onset_us", ""),
                "action_projected_offset_us": b.get("action_projected_offset_us", ""),
                "frame_start": b["action_frame_start"],
                "frame_end": b["action_frame_end"],
                "action_frame_start": b["action_frame_start"],
                "action_frame_end": b["action_frame_end"],
                "temporal_mapping_status": b.get("temporal_mapping_status", ""),
                "position_x": "",
                "position_y": "",
                "confidence": 1.0,
            })
        merged.sort(key=lambda x: _finite(x.get("onset_us"), 0.0) or 0.0)
        return merged

    def _write_gaze_parquet(self, path: Path, converted_gaze: list[dict[str, Any]]) -> None:
        table = pa.Table.from_arrays(
            [
                pa.array([g["sample_id"] for g in converted_gaze], pa.int64()),
                pa.array([g["source_sample_id"] for g in converted_gaze], pa.int64()),
                pa.array([_nullable_int(g.get("source_frame_index")) for g in converted_gaze], pa.int64()),
                pa.array([_finite(g.get("source_time_sec")) for g in converted_gaze], pa.float64()),
                pa.array([g.get("source_timestamp_value") or None for g in converted_gaze], pa.string()),
                pa.array([g.get("timestamp_us") for g in converted_gaze], pa.int64()),
                pa.array([_finite(g.get("action_time_sec")) for g in converted_gaze], pa.float64()),
                pa.array([_finite(g.get("action_projected_time_sec")) for g in converted_gaze], pa.float64()),
                pa.array([_nullable_int(g.get("frame_index")) for g in converted_gaze], pa.int64()),
                pa.array([float(g["gaze_x"]) if g["gaze_x"] != "" else None for g in converted_gaze], pa.float64()),
                pa.array([float(g["gaze_y"]) if g["gaze_y"] != "" else None for g in converted_gaze], pa.float64()),
                pa.array([g["gaze_valid"] for g in converted_gaze], pa.bool_()),
                pa.array([g.get("source_valid") for g in converted_gaze], pa.bool_()),
                pa.array([g.get("source_gaze_valid") for g in converted_gaze], pa.bool_()),
                pa.array([float(g["confidence"]) for g in converted_gaze], pa.float64()),
                pa.array([g["confidence_level"] for g in converted_gaze], pa.string()),
                pa.array([g["mapping_reason"] for g in converted_gaze], pa.string()),
                pa.array([g["manual_review_required"] for g in converted_gaze], pa.bool_()),
                pa.array([g["evidence_backed"] for g in converted_gaze], pa.bool_()),
                pa.array([g["mapping_method"] for g in converted_gaze], pa.string()),
                pa.array([g["coordinate_space"] for g in converted_gaze], pa.string()),
                pa.array([g["target_time_basis"] for g in converted_gaze], pa.string()),
                pa.array([g["temporal_mapping_status"] for g in converted_gaze], pa.string()),
                pa.array([g["time_map_status"] for g in converted_gaze], pa.string()),
                pa.array([g["dtw_support_status"] for g in converted_gaze], pa.string()),
                pa.array([g["temporal_mapping_review_required"] for g in converted_gaze], pa.bool_()),
            ],
            names=[
                "sample_id",
                "source_sample_id",
                "source_frame_index",
                "source_time_sec",
                "source_timestamp_value",
                "timestamp_us",
                "action_time_sec",
                "action_projected_time_sec",
                "frame_index",
                "gaze_x_px",
                "gaze_y_px",
                "gaze_valid",
                "source_valid",
                "source_gaze_valid",
                "confidence",
                "confidence_level",
                "mapping_reason",
                "manual_review_required",
                "evidence_backed",
                "mapping_method",
                "coordinate_space",
                "target_time_basis",
                "temporal_mapping_status",
                "time_map_status",
                "dtw_support_status",
                "temporal_mapping_review_required",
            ],
        )
        pq.write_table(table, path)
