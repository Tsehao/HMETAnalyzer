"""Publish Software gaze-transfer output as an immutable V01 source.

``gaze_transfer_pipeline.py`` is the Software-owned implementation of spatial
correspondence. This module only normalizes its output into stable,
versioned tables and writes a manifest/READY gate for downstream consumers.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping
import time

import pyarrow.parquet as pq

from headgaze_v01.application.event_input_resolution import (
    discover_event_run,
    load_event_run_tables,
)
from headgaze_v01.events.vendor import (
    build_vendor_event_tables,
)
from headgaze_v01.domain.ids import new_ulid
from headgaze_v01.infrastructure.media_probe import display_dimensions, probe_media_file
from headgaze_v01.application.sync_frame_map import FrameSyncMap
from headgaze_v01.application.fixation_display_fill import derive_fixation_display_points
from headgaze_v01.domain.text import QT_TRANSLATE_NOOP, CoreText


SCHEMA_VERSION = "analysis-source/v1"


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _finite(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _integer(value: Any) -> int | None:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _boolean(value: Any) -> bool:
    return str(value or "").strip().casefold() in {"1", "true", "yes", "y", "t"}


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    try:
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
    except OSError:
        return ""
    return digest.hexdigest()


def _write_csv(path: Path, rows: list[dict[str, Any]], columns: Iterable[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    column_names = list(columns)
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=column_names, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            clean: dict[str, Any] = {}
            for key in column_names:
                value = row.get(key)
                if isinstance(value, float) and not math.isfinite(value):
                    value = ""
                clean[key] = value
            writer.writerow(clean)


def _read_csv(path: Path) -> list[dict[str, str]]:
    if not path.is_file():
        return []
    try:
        with path.open("r", encoding="utf-8", newline="") as stream:
            return list(csv.DictReader(stream))
    except (OSError, UnicodeError):
        return []


@dataclass(frozen=True)
class _LoadedEventSource:
    """Resolved event identity for one transfer publication.

    ``event_run_id`` is ``None`` for the vendor-native fallback.  Keeping the
    distinction in this small value object prevents a fallback table from
    accidentally being advertised as a local EVT run in the manifest.
    """

    rows: list[dict[str, Any]]
    crosswalk: dict[int, str]
    kind: str
    event_run_id: str | None
    source_id: str | None
    lineage: dict[str, Any]
    membership_rows: list[dict[str, Any]] | None = None
    vendor_tables: Any = None


class SyncArtifactPublisher:
    """Create a READY-gated source bundle from one successful transfer run."""

    FIXATION_COLUMNS = (
        "transfer_run_id",
        "event_run_id",
        "transfer_fixation_id",
        "event_id",
        "scene_onset_us",
        "scene_offset_us",
        "action_onset_us",
        "action_offset_us",
        "source_onset_us",
        "source_offset_us",
        "source_duration_us",
        "source_time_basis",
        "source_frame_start",
        "source_frame_end",
        "source_sample_ids",
        "scene_frame_start",
        "scene_frame_end",
        "action_frame_start",
        "action_frame_end",
        "scene_gaze_x",
        "scene_gaze_y",
        "action_gaze_x",
        "action_gaze_y",
        "coordinate_space",
        "sample_count",
        "valid_transfer_count",
        "valid_transfer_ratio",
        "coordinate_available_count",
        "coordinate_available_ratio",
        "mapping_status",
        "mapping_method",
        "mapping_confidence",
        "confidence_level",
        "manual_review_required",
        "evidence_backed",
        "mapping_reason",
        "match_confidence_median",
        "track_confidence_median",
        "reason",
    )
    EVENT_COLUMNS = (
        "transfer_run_id",
        "event_run_id",
        "alignment_id",
        "event_projection_id",
        "event_id",
        "event_type",
        "scene_onset_us",
        "scene_offset_us",
        "action_onset_us",
        "action_offset_us",
        "action_frame_start",
        "action_frame_end",
        "projection_status",
        "reason",
    )
    CANONICAL_EVENT_PROJECTION_COLUMNS = (
        "source_onset_us",
        "source_offset_us",
        "source_duration_us",
        "source_time_basis",
        "scene_time_basis",
        "scene_frame_start",
        "scene_frame_end",
        "event_source_kind",
        "event_source_id",
    )
    FIXATION_DISPLAY_COLUMNS = (
        "sample_id",
        "action_frame_index",
        "timestamp_us",
        "action_gaze_x",
        "action_gaze_y",
        "event_id",
        "transfer_fixation_id",
        "is_synthetic",
        "display_only",
        "exclude_from_statistics",
        "source_sample_ids",
        "display_method",
        "source_action_pts_us",
        "event_action_onset_us",
        "event_action_offset_us",
    )

    def publish(
        self,
        *,
        output_dir: Path,
        project_id: str,
        recording_id: str,
        alignment: Any,
        action_video: Path,
        scene_video: Path,
        event_run_id: str | None = None,
        event_source_kind: str | None = None,
        event_source_id: str | None = None,
        transfer_run_id: str | None = None,
        resolved_event_source: _LoadedEventSource | None = None,
        canonical_sample_frames: dict[int, int] | None = None,
        scene_fps: float | None = None,
        frame_sync_map: FrameSyncMap | None = None,
        post_fixation_stage: Callable[[Path, list[dict[str, Any]]], dict[str, Any]] | None = None,
        post_fixation_state: dict[str, Any] | None = None,
        action_pts_by_frame: Mapping[int, int] | None = None,
        action_pts_validator: Callable[[Path], bool] | None = None,
        performance_timings: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        publish_started = time.perf_counter()
        publisher_pts_probe_sec = 0.0
        action_pts_reused = False
        output_dir.mkdir(parents=True, exist_ok=True)
        # A published source is immutable.  GazeTransferService allocates a
        # fresh run directory for every attempt; rejecting an existing
        # manifest/READY marker here also protects direct service callers from
        # replacing a source behind a persisted source ID.
        if (output_dir / "manifest.json").exists() or (output_dir / "READY").exists():
            raise FileExistsError(f"Sync source artifact is already published: {output_dir}")
        result_path = output_dir / "gaze_transfer_results.csv"
        rows = _read_csv(result_path)
        transfer_run_id = str(transfer_run_id or f"sync_{new_ulid()}").strip()
        if not transfer_run_id:
            raise ValueError("transfer_run_id must not be empty")
        alignment_id = self._alignment_id(
            alignment,
            frame_sync_map_sha256=frame_sync_map.sha256 if frame_sync_map is not None else None,
        )
        event_projection_id = f"event_projection:{transfer_run_id}"
        recording_root = scene_video.parent.parent if scene_video.is_file() else None
        event_source = resolved_event_source or self._load_event_source(
            recording_root,
            event_run_id,
            project_id=project_id,
            recording_id=recording_id,
            event_source_kind=event_source_kind,
            event_source_id=event_source_id,
        )
        event_table = event_source.rows
        event_crosswalk = event_source.crosswalk
        if event_source.vendor_tables is not None:
            self._write_vendor_fallback_artifacts(output_dir, event_source.vendor_tables)
        fixation_rows = self._fixation_rows(
            rows,
            transfer_run_id,
            event_source.event_run_id,
            alignment,
            event_crosswalk,
            event_source_rows=event_table,
        )
        canonical_event_projection = frame_sync_map is not None or (
            canonical_sample_frames is not None
            and bool(_finite(scene_fps) and float(scene_fps) > 0)
        )
        if frame_sync_map is not None:
            projection_event_table = self._events_on_frame_sync_map_axis(
                event_source,
                canonical_sample_frames or {},
                frame_sync_map,
            )
        elif canonical_event_projection:
            projection_event_table = self._events_on_canonical_media_axis(
                event_source,
                canonical_sample_frames or {},
                float(scene_fps),
            )
        else:
            projection_event_table = event_table
        event_rows = self._event_rows(
            rows,
            transfer_run_id,
            event_source.event_run_id,
            alignment_id,
            event_projection_id,
            alignment,
            projection_event_table,
        )
        fixation_path = output_dir / "fixation_transfer.csv"
        event_path = output_dir / "event_time_projection.csv"
        _write_csv(fixation_path, fixation_rows, self.FIXATION_COLUMNS)
        event_columns = (
            self.EVENT_COLUMNS + self.CANONICAL_EVENT_PROJECTION_COLUMNS
            if canonical_event_projection
            else self.EVENT_COLUMNS
        )
        _write_csv(event_path, event_rows, event_columns)

        # The optional post-fixation stage consumes the exact event projection
        # and event membership already pinned for this publication. It runs
        # before the immutable manifest/READY gate so readers see one coherent
        # sample table and its lineage.
        post_fixation: dict[str, Any] = dict(post_fixation_state or {})
        if post_fixation_stage is not None:
            try:
                stage_state = post_fixation_stage(output_dir, event_table)
                if isinstance(stage_state, dict):
                    post_fixation.update(stage_state)
                else:
                    post_fixation.update(
                        {
                            "status": "failed",
                            "reason": "post-fixation stage returned no status",
                        }
                    )
            except Exception as exc:
                post_fixation.update(
                    {
                        "status": "failed",
                        "reason": f"{type(exc).__name__}: {exc}",
                    }
                )

            if str(post_fixation.get("status") or "").casefold() == "completed":
                merged_rows = _read_csv(result_path)
                if not merged_rows:
                    post_fixation.update(
                        {
                            "status": "failed",
                            "reason": "post-fixation stage produced an empty published sample table",
                        }
                    )
                else:
                    rows = merged_rows
                    fixation_rows = self._fixation_rows(
                        rows,
                        transfer_run_id,
                        event_source.event_run_id,
                        alignment,
                        event_crosswalk,
                        event_source_rows=event_table,
                    )
                    _write_csv(fixation_path, fixation_rows, self.FIXATION_COLUMNS)

        post_fixation_status = str(post_fixation.get("status") or "not_requested").casefold()
        post_fixation_required = post_fixation_stage is not None
        if post_fixation_required and post_fixation_status != "completed":
            detail = str(post_fixation.get("reason") or post_fixation_status)
            post_fixation_issue = f"post-fixation sample mapping {post_fixation_status}: {detail}"
        else:
            post_fixation_issue = ""

        post_fixation_lineage_path = output_dir / "post_fixation_mapping_lineage.json"
        post_fixation_lineage: dict[str, Any] = {
            "schema": "hmet-postfixation-publication-lineage/v1",
            "status": post_fixation_status,
            "required_for_selected_mapping_mode": post_fixation_required,
            "mapping_mode": str(post_fixation.get("mapping_mode") or ""),
            "reason": str(post_fixation.get("reason") or ""),
            "fixation_stage_result_artifact": (
                "gaze_transfer_results_fixation_stage.csv"
                if (output_dir / "gaze_transfer_results_fixation_stage.csv").is_file()
                else ""
            ),
            "merged_result_artifact": (
                "gaze_transfer_results.csv"
                if post_fixation_status == "completed"
                else ""
            ),
            "sidecar_result_path": str(post_fixation.get("sidecar_result_path") or ""),
            "sidecar_manifest_path": str(post_fixation.get("sidecar_manifest_path") or ""),
            "published_manifest_artifact": str(
                post_fixation.get("published_manifest_artifact") or ""
            ),
            "published_manifest_sha256": str(
                post_fixation.get("published_manifest_sha256") or ""
            ),
            "fixation_stage_result_sha256": str(
                post_fixation.get("fixation_stage_result_sha256") or ""
            ),
            "counts": {
                key: int(value)
                for key, value in post_fixation.items()
                if key.endswith("_count") and isinstance(value, (int, float))
            },
            "elapsed_sec": (
                float(post_fixation["elapsed_sec"])
                if _finite(post_fixation.get("elapsed_sec")) is not None
                else None
            ),
            "model_calls": post_fixation.get("model_calls", {}),
        }
        post_fixation_lineage_path.write_text(
            json.dumps(post_fixation_lineage, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

        # Keep short fixation-only display interpolation in its own derived
        # artifact.  The analytical result table and fixation/sample counts
        # remain unchanged.  PTS are probed from the actual selected action
        # video in presentation order; if probing is unavailable, publish an
        # empty sidecar rather than estimate from nominal FPS.
        display_points: tuple[dict[str, Any], ...] = ()
        if frame_sync_map is not None:
            try:
                exact_action_pts = action_pts_by_frame
                if exact_action_pts is not None and action_pts_validator is not None:
                    try:
                        if not action_pts_validator(action_video):
                            exact_action_pts = None
                    except Exception:
                        exact_action_pts = None
                if exact_action_pts is None:
                    probe_started = time.perf_counter()
                    from headgaze_v01.application.analysis_source_service import (
                        AnalysisSourceService,
                    )

                    exact_action_pts = AnalysisSourceService._probe_action_pts_by_frame(
                        action_video
                    )
                    publisher_pts_probe_sec = time.perf_counter() - probe_started
                else:
                    action_pts_reused = True
                display_points = self._derive_fixation_display_points(
                    rows,
                    fixation_rows,
                    event_rows,
                    frame_sync_map,
                    exact_action_pts,
                )
            except Exception:
                # Rendering aids are optional on legacy deployments where
                # ffprobe is unavailable.  Never block a source publication
                # or fabricate timestamps as a fallback.
                display_points = ()
        display_csv_path = output_dir / "fixation_display_points.csv"
        display_csv_rows = [
            {
                **row,
                "source_sample_ids": json.dumps(row.get("source_sample_ids", ())),
                "source_action_pts_us": json.dumps(row.get("source_action_pts_us", ())),
            }
            for row in display_points
        ]
        self._write_fixation_display_points(display_csv_path, display_csv_rows)

        mapped_fixation_count = sum(
            row.get("mapping_status") == "MAPPED" for row in fixation_rows
        )
        mapped_event_count = sum(
            row.get("projection_status") == "MAPPED" for row in event_rows
        )
        low_confidence_fixation_count = sum(
            str(row.get("confidence_level") or "").upper() == "VERY_LOW"
            or _boolean(row.get("manual_review_required"))
            for row in fixation_rows
        )
        alignment_accepted = self._alignment_accepted(alignment)
        structural_issues = self._structural_release_issues(
            rows=rows,
            fixation_rows=fixation_rows,
            event_rows=event_rows,
            event_source=event_source,
            action_video=action_video,
            alignment_accepted=alignment_accepted,
        )
        if post_fixation_issue:
            structural_issues.append(post_fixation_issue)
        # READY is a publication/materialization gate, not an object-level
        # accuracy verdict.  A finite candidate with VERY_LOW confidence is
        # still a real row for downstream review and must not be discarded by
        # the publisher.  Strict mapped/evidence counts remain diagnostics.
        qa_passed = not structural_issues
        gaze_capabilities = ["fixation_transfer"] if fixation_rows else []
        if post_fixation_status == "completed":
            gaze_capabilities.append("post_fixation_sample_candidates")
        event_capabilities = ["event_time_projection"] if event_rows else []
        qa_status = "PASS" if qa_passed else "BLOCKED"
        qa_reason = (
            "low-confidence fixation mappings require user review"
            if qa_passed
            else "; ".join(structural_issues)
        )

        # Derive metadata from the accepted alignment DTO.  The actual video
        # descriptor is owned by VideoSyncService; no new media transform is
        # introduced here.
        video_meta = {
            "path": str(action_video.resolve()),
            "file_name": action_video.name,
            "sha256": _sha256(action_video),
            "width_px": 0,
            "height_px": 0,
            "duration_us": int(round(float(getattr(alignment, "action_duration_sec", 0.0) or 0.0) * 1_000_000)),
            "fps": float(getattr(alignment, "action_fps", 0.0) or 0.0),
            "total_frames": int(getattr(alignment, "action_frame_count", 0) or 0),
            "frame_index_base": int(getattr(alignment, "frame_index_base", 0) or 0),
        }
        if action_video.is_file():
            try:
                probe = probe_media_file(action_video)
                display_width, display_height = display_dimensions(probe)
                video_meta.update(
                    {
                        "width_px": int(display_width or 0),
                        "height_px": int(display_height or 0),
                        "duration_us": int(round(float(probe.duration_s or 0.0) * 1_000_000))
                        if float(probe.duration_s or 0.0) > 0
                        else video_meta["duration_us"],
                        "fps": float(probe.fps or video_meta["fps"]),
                        "total_frames": int(probe.total_frames or video_meta["total_frames"]),
                    }
                )
            except Exception:
                # The transfer result remains consumable if optional ffprobe
                # metadata is unavailable; the catalog still validates the
                # media file and leaves dimensions explicit as zero.
                pass
        alignment_snapshot = {
            "schema_version": SCHEMA_VERSION,
            "alignment_id": alignment_id,
            "project_id": project_id,
            "recording_id": recording_id,
            "event_run_id": event_run_id,
            "method": str(getattr(alignment, "method", "unknown") or "unknown"),
            "status": str(getattr(alignment, "status", "") or ""),
            "accepted": bool(
                alignment_accepted
            ),
            "time_map": {
                "kind": (
                    "frame_sync_map_exact_scene_frame_lookup"
                    if frame_sync_map is not None
                    else "accepted_affine_scene_to_action"
                ),
                "formula": (
                    "scene_frame -> frame_sync_map.action_frame/action_time_sec"
                    if frame_sync_map is not None
                    else "action_time = alpha * scene_time + beta"
                ),
                "alpha": _finite(getattr(alignment, "action_time_per_scene_time", None)),
                "beta_sec": _finite(getattr(alignment, "action_time_at_scene_zero_sec", None)),
                "time_unit": str(getattr(alignment, "time_unit", "sec") or "sec"),
                "frame_index_base": int(getattr(alignment, "frame_index_base", 0) or 0),
                "frame_sync_map": (
                    {
                        "artifact": "frame_sync_map.csv",
                        "lineage_artifact": "frame_sync_map_lineage.json",
                        "sha256": frame_sync_map.sha256,
                        "row_count": len(frame_sync_map.rows),
                        "time_basis": next((row.time_basis for row in frame_sync_map.rows.values() if row.time_basis != "legacy_unspecified"), "legacy_unspecified"),
                        "primary_map_schema_version": (
                            "frame-sync-map/v2"
                            if any(row.scene_pts_us is not None for row in frame_sync_map.rows.values())
                            else "frame-sync-map/v1-legacy"
                        ),
                        "metadata_artifact": (
                            {
                                "artifact": "frame_sync_map_metadata.json",
                                "sha256": frame_sync_map.metadata_sha256,
                                "source_path": str(frame_sync_map.metadata_source_path or ""),
                            }
                            if frame_sync_map.metadata_sha256
                            else None
                        ),
                        "alignment_status": getattr(alignment, "status", None),
                        "alignment_confidence": _finite(getattr(alignment, "confidence", None)),
                        "relation_artifact": (
                            {
                                "artifact": "frame_sync_relations.csv",
                                "lineage_artifact": "frame_sync_relations_lineage.json",
                                "sha256": frame_sync_map.relation_sha256,
                                "row_count": len(frame_sync_map.relation_rows),
                            }
                            if getattr(frame_sync_map, "relation_rows", ())
                            else None
                        ),
                    }
                    if frame_sync_map is not None
                    else None
                ),
            },
            "fit": {
                "rmse_sec": _finite(getattr(alignment, "fit_rmse_sec", None)),
                "mad_sec": _finite(getattr(alignment, "fit_mad_sec", None)),
                "confidence": _finite(getattr(alignment, "confidence", None)),
            },
        }
        alignment_snapshot_path = output_dir / "temporal_alignment_snapshot.json"
        alignment_snapshot_path.write_text(
            json.dumps(alignment_snapshot, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        source_video_snapshot = {
            "schema_version": SCHEMA_VERSION,
            "project_id": project_id,
            "recording_id": recording_id,
            "scene": {
                "path": str(scene_video.resolve()),
                "file_name": scene_video.name,
                "sha256": _sha256(scene_video),
            },
            "action": video_meta,
            "raw_source_read_only": True,
        }
        source_video_snapshot_path = output_dir / "source_video_snapshot.json"
        source_video_snapshot_path.write_text(
            json.dumps(source_video_snapshot, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        mapping_provenance_path = output_dir / "mapping_provenance.json"
        mapping_provenance: dict[str, Any] = {}
        if mapping_provenance_path.is_file():
            try:
                value = json.loads(mapping_provenance_path.read_text(encoding="utf-8"))
                if isinstance(value, dict):
                    mapping_provenance = value
            except (OSError, TypeError, ValueError):
                mapping_provenance = {}
        mapping_phase = str(mapping_provenance.get("mapping_phase") or "unknown")
        mapping_mode = str(mapping_provenance.get("mapping_mode") or "legacy_anchor_tracking")
        mapping_algorithm = str(mapping_provenance.get("algorithm") or "unknown")
        payload: dict[str, Any] = {
            "schema_version": SCHEMA_VERSION,
            "source_id": f"sync:{transfer_run_id}",
            "source_kind": "synced_external",
            "status": "READY" if qa_passed else "SYNC_QA_BLOCKED",
            "project_id": project_id,
            "recording_id": recording_id,
            "transfer_run_id": transfer_run_id,
            "alignment_id": alignment_id,
            "event_projection_id": event_projection_id,
            # ``None`` means vendor-native source fallback.  Never substitute
            # a made-up EVT run ID: local event runs are only created by
            # EventService.
            "event_run_id": event_source.event_run_id,
            "event_source": event_source.kind,
            "event_source_id": event_source.source_id,
            "event_lineage": event_source.lineage,
            "created_at_utc": _utc_now(),
            "display_name": CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "External camera · synced")),
            "video": video_meta,
            "scene_video": {
                "path": str(scene_video.resolve()),
                "sha256": _sha256(scene_video),
            },
            "artifacts": {
                "fixation_transfer_csv": "fixation_transfer.csv",
                "event_time_projection_csv": "event_time_projection.csv",
                "gaze_transfer_results_csv": "gaze_transfer_results.csv",
                "fixation_summary_csv": "fixation_summary.csv",
                "temporal_alignment_snapshot_json": "temporal_alignment_snapshot.json",
                "source_video_snapshot_json": "source_video_snapshot.json",
                "fixation_display_points_csv": "fixation_display_points.csv",
                "post_fixation_mapping_lineage_json": "post_fixation_mapping_lineage.json",
                **(
                    {"postfix_manifest_json": "postfix_manifest.json"}
                    if (output_dir / "postfix_manifest.json").is_file()
                    else {}
                ),
                **(
                    {"gaze_transfer_results_fixation_stage_csv": "gaze_transfer_results_fixation_stage.csv"}
                    if (output_dir / "gaze_transfer_results_fixation_stage.csv").is_file()
                    else {}
                ),
            },
            "mapping": {
                "phase": mapping_phase,
                "mode": mapping_mode,
                "algorithm": mapping_algorithm,
                "provenance": "mapping_provenance.json" if mapping_provenance else None,
            },
            "gaze_capabilities": gaze_capabilities,
            "event_capabilities": event_capabilities,
            "post_fixation_sample_mapping": post_fixation_lineage,
            "qa": {
                "status": qa_status,
                "alignment_accepted": alignment_accepted,
                "mapped_fixation_count": mapped_fixation_count,
                "low_confidence_fixation_count": low_confidence_fixation_count,
                "mapped_event_count": mapped_event_count,
                "reason": qa_reason,
                "structural_issues": structural_issues,
            },
            "counts": {
                "transfer_result_rows": len(rows),
                "fixation_rows": len(fixation_rows),
                "mapped_fixation_rows": sum(row.get("mapping_status") == "MAPPED" for row in fixation_rows),
                "low_confidence_fixation_rows": low_confidence_fixation_count,
                "evidence_backed_fixation_rows": sum(
                    _boolean(row.get("evidence_backed")) for row in fixation_rows
                ),
                "event_rows": len(event_rows),
                "coordinate_available_fixation_rows": sum(
                    int(row.get("coordinate_available_count") or 0) > 0
                    for row in fixation_rows
                ),
                "post_fixation_candidate_sample_count": sum(
                    _boolean(row.get("candidate_available"))
                    and str(row.get("event_type") or "").casefold() in {"saccade", "unknown"}
                    for row in rows
                ),
                "post_fixation_saccade_candidate_sample_count": sum(
                    _boolean(row.get("candidate_available"))
                    and str(row.get("event_type") or "").casefold() == "saccade"
                    for row in rows
                ),
                "post_fixation_unknown_candidate_sample_count": sum(
                    _boolean(row.get("candidate_available"))
                    and str(row.get("event_type") or "").casefold() == "unknown"
                    for row in rows
                ),
                "post_fixation_unmapped_sample_count": sum(
                    not _boolean(row.get("candidate_available"))
                    and str(row.get("event_type") or "").casefold() in {"saccade", "unknown"}
                    for row in rows
                ),
                "post_fixation_dropped_pre_first_fixation_sample_count": int(
                    post_fixation.get("dropped_pre_first_fixation_count")
                    or post_fixation.get("dropped_pre_first_count")
                    or 0
                ),
            },
            "provenance": {
                "raw_source_read_only": True,
                "spatial_mapping_implementation": (
                    "software/src/headgaze_v01/application/gaze_transfer_pipeline.py"
                ),
                "spatial_mapping_algorithm": mapping_algorithm,
                "mapping_phase": mapping_phase,
                "mapping_mode": mapping_mode,
                "mapping_provenance": "mapping_provenance.json" if mapping_provenance else None,
                "temporal_mapping": (
                    "frame_sync_map_exact_scene_frame_lookup"
                    if frame_sync_map is not None
                    else "accepted_affine_scene_to_action"
                ),
                "coordinate_space": "action_px",
                "qa_verdict": qa_status,
                "qa_gate_version": "sync-source-qa/v1",
                "event_identity_source": event_source.kind,
                "event_lineage": event_source.lineage,
                "artifact_files_sha256": {
                    name: _sha256(output_dir / name)
                    for name in (
                        "gaze_transfer_results.csv",
                        "fixation_summary.csv",
                        "fixation_transfer.csv",
                        "event_time_projection.csv",
                        "temporal_alignment_snapshot.json",
                        "source_video_snapshot.json",
                        "fixation_display_points.csv",
                        "mapping_provenance.json",
                        "frame_sync_map.csv",
                        "frame_sync_map_metadata.json",
                        "frame_sync_map_lineage.json",
                        "frame_sync_relations.csv",
                        "frame_sync_relations_lineage.json",
                        "vendor_events.parquet",
                        "vendor_event_crosswalk.csv",
                        "vendor_event_lineage.json",
                        "gaze_transfer_results_fixation_stage.csv",
                        "post_fixation_mapping_lineage.json",
                        "postfix_manifest.json",
                    )
                    if (output_dir / name).is_file()
                },
            },
        }
        if mapping_provenance:
            payload["artifacts"]["mapping_provenance_json"] = "mapping_provenance.json"
        if frame_sync_map is not None:
            payload["artifacts"].update(
                {
                    "frame_sync_map_csv": "frame_sync_map.csv",
                    **(
                        {"frame_sync_map_metadata_json": "frame_sync_map_metadata.json"}
                        if frame_sync_map.metadata_sha256
                        else {}
                    ),
                    "frame_sync_map_lineage_json": "frame_sync_map_lineage.json",
                }
            )
            if getattr(frame_sync_map, "relation_rows", ()):
                payload["artifacts"].update(
                    {
                        "frame_sync_relations_csv": "frame_sync_relations.csv",
                        "frame_sync_relations_lineage_json": "frame_sync_relations_lineage.json",
                    }
                )
        if event_source.vendor_tables is not None:
            payload["artifacts"].update(
                {
                    "vendor_events_parquet": "vendor_events.parquet",
                    "vendor_event_crosswalk_csv": "vendor_event_crosswalk.csv",
                    "vendor_event_lineage_json": "vendor_event_lineage.json",
                }
            )
        elapsed_before_manifest_sec = time.perf_counter() - publish_started
        timing_values = dict(performance_timings or {})
        timing_values.update(
            {
                "post_fixation_sec": (
                    float(post_fixation["elapsed_sec"])
                    if _finite(post_fixation.get("elapsed_sec")) is not None
                    else 0.0
                ),
                "publisher_pts_fallback_sec": publisher_pts_probe_sec,
                "action_pts_probe_sec": (
                    (float(timing_values.get("action_pts_probe_sec") or 0.0)
                    + publisher_pts_probe_sec)
                    if timing_values.get("action_pts_probe_sec") is not None
                    or publisher_pts_probe_sec
                    else None
                ),
                "action_pts_reused": action_pts_reused,
                # Includes the post-fixation callback and publication checks.
                # The separate post_fixation_sec is a subset of this duration.
                "publication_sec_including_postfix": elapsed_before_manifest_sec,
                # Captured immediately before the atomic manifest/READY commit;
                # final small-file writes are intentionally excluded.
                "elapsed_before_ready_sec": (
                    float(timing_values.get("elapsed_before_publisher_sec") or 0.0)
                    + elapsed_before_manifest_sec
                ),
                "timing_unit": "seconds",
            }
        )
        payload["performance"] = timing_values
        manifest_path = output_dir / "manifest.json"
        temporary = output_dir / "manifest.json.tmp"
        temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(manifest_path)
        # The marker is created last and only for a passing QA verdict.
        # Catalog readers treat the absence of this marker as an incomplete or
        # blocked run even if a diagnostic manifest remains.
        ready_path = output_dir / "READY"
        if qa_passed:
            ready_tmp = output_dir / "READY.tmp"
            ready_tmp.write_text(f"{transfer_run_id}\n", encoding="utf-8")
            ready_tmp.replace(ready_path)
        else:
            ready_path.unlink(missing_ok=True)
        payload["manifest_path"] = str(manifest_path.resolve())
        payload["ready"] = qa_passed
        payload["qa_status"] = qa_status
        payload["qa_reason"] = qa_reason or None
        payload["event_projection_id"] = event_projection_id
        return payload

    @staticmethod
    def _alignment_accepted(alignment: Any) -> bool:
        """Keep direct publisher callers behind the same temporal-map gate."""
        status = str(getattr(alignment, "status", "ok") or "ok").casefold()
        alpha = _finite(getattr(alignment, "action_time_per_scene_time", None))
        beta = _finite(getattr(alignment, "action_time_at_scene_zero_sec", None))
        return status in {"ok", "accepted", "completed"} and alpha is not None and alpha > 0 and beta is not None

    @classmethod
    def _derive_fixation_display_points(
        cls,
        rows: list[dict[str, str]],
        fixation_rows: list[dict[str, Any]],
        event_rows: list[dict[str, Any]],
        frame_sync_map: FrameSyncMap,
        action_pts_by_frame: dict[int, int],
    ) -> tuple[dict[str, Any], ...]:
        relation_rows = getattr(frame_sync_map, "relation_rows", ())
        return derive_fixation_display_points(
            rows,
            fixation_rows,
            event_rows,
            (
                list(relation_rows)
                if relation_rows
                else [
                    {
                        "scene_frame": row.scene_frame,
                        "action_frame": row.action_frame,
                    }
                    for row in frame_sync_map.rows.values()
                ]
            ),
            action_pts_by_frame,
        )

    @classmethod
    def _write_fixation_display_points(
        cls,
        path: Path,
        rows: list[dict[str, Any]],
    ) -> None:
        _write_csv(path, rows, cls.FIXATION_DISPLAY_COLUMNS)

    @staticmethod
    def _structural_release_issues(
        *,
        rows: list[dict[str, str]],
        fixation_rows: list[dict[str, Any]],
        event_rows: list[dict[str, Any]],
        event_source: _LoadedEventSource,
        action_video: Path,
        alignment_accepted: bool,
    ) -> list[str]:
        """Return publication blockers that are structural, not quality verdicts."""

        issues: list[str] = []
        if not action_video.is_file():
            issues.append("external video is missing")
        if not alignment_accepted:
            issues.append("accepted temporal alignment is required")
        if not rows:
            issues.append("transfer result has no rows")
        sample_ids = [_integer(row.get("sample_id")) for row in rows]
        if any(value is None for value in sample_ids):
            issues.append("transfer result has a row without a stable sample_id")
        elif len(sample_ids) != len(set(sample_ids)):
            issues.append("transfer result contains duplicate sample_id values")
        if not fixation_rows:
            issues.append("transfer result has no fixation rows")
        if not event_rows:
            issues.append("selected event source has no events")
        event_ids = [str(row.get("event_id") or "").strip() for row in event_rows]
        if any(not event_id for event_id in event_ids):
            issues.append("selected event source has an event without a stable event_id")
        elif len(event_ids) != len(set(event_ids)):
            issues.append("selected event source contains duplicate event IDs")
        fixation_event_ids = [str(row.get("event_id") or "").strip() for row in fixation_rows]
        if any(not event_id for event_id in fixation_event_ids):
            issues.append("fixation rows are missing event identity")
        if event_source.kind == "none":
            reason = str(event_source.lineage.get("reason") or "unavailable event source")
            issues.append(reason)
        elif event_source.kind == "event_run" and not event_source.membership_rows:
            issues.append("selected event source has no sample_membership crosswalk")
        return list(dict.fromkeys(issues))

    @staticmethod
    def _alignment_id(
        alignment: Any,
        *,
        frame_sync_map_sha256: str | None = None,
    ) -> str:
        output_dir = str(getattr(alignment, "output_dir", "") or "")
        base_id: str
        if output_dir:
            path = Path(output_dir) / "alignment_result.json"
            if path.is_file():
                digest = _sha256(path)
                if digest:
                    base_id = f"alignment:{digest[:24]}"
                else:
                    base_id = f"alignment:{getattr(alignment, 'method', 'unknown')}"
            else:
                base_id = f"alignment:{getattr(alignment, 'method', 'unknown')}"
        else:
            base_id = f"alignment:{getattr(alignment, 'method', 'unknown')}"
        if frame_sync_map_sha256:
            identity_digest = hashlib.sha256(
                f"{base_id}\nframe_sync_map:{frame_sync_map_sha256}".encode("utf-8")
            ).hexdigest()
            return f"alignment:{identity_digest[:24]}"
        return base_id

    @classmethod
    def _fixation_rows(
        cls,
        rows: list[dict[str, str]],
        transfer_run_id: str,
        event_run_id: str | None,
        alignment: Any,
        event_crosswalk: dict[int, str],
        *,
        event_source_rows: list[dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        source_events = {
            str(row.get("event_id") or "").strip(): row
            for row in (event_source_rows or [])
            if str(row.get("event_id") or "").strip()
        }
        groups: dict[int, list[dict[str, str]]] = {}
        for row in rows:
            fixation_id = _integer(row.get("fixation_id"))
            if fixation_id is not None and fixation_id > 0:
                groups.setdefault(fixation_id, []).append(row)
        result: list[dict[str, Any]] = []
        for fixation_id, group in sorted(groups.items()):
            # Candidate availability is intentionally independent from the
            # transfer's strict quality flag.  V2 fallback rows may carry a
            # finite action coordinate while being marked ``valid=False`` or
            # ``evidence_backed=False``; those rows are reviewable material,
            # not rows to erase at the publication boundary.
            candidates = [
                row
                for row in group
                if _finite(row.get("action_gaze_x")) is not None
                and _finite(row.get("action_gaze_y")) is not None
            ]
            valid = [row for row in candidates if _boolean(row.get("valid"))]
            scene_x = [_finite(row.get("scene_gaze_x")) for row in group]
            scene_y = [_finite(row.get("scene_gaze_y")) for row in group]
            action_x = [_finite(row.get("action_gaze_x")) for row in candidates]
            action_y = [_finite(row.get("action_gaze_y")) for row in candidates]
            scene_x = [value for value in scene_x if value is not None]
            scene_y = [value for value in scene_y if value is not None]
            action_x = [value for value in action_x if value is not None]
            action_y = [value for value in action_y if value is not None]
            scene_frames = [_integer(row.get("scene_frame")) for row in group]
            action_frames = [_integer(row.get("action_frame")) for row in candidates]
            scene_frames = [value for value in scene_frames if value is not None]
            action_frames = [value for value in action_frames if value is not None]
            scene_times = [_finite(row.get("scene_time_sec")) for row in group]
            action_times = [_finite(row.get("action_time_sec")) for row in candidates]
            scene_times = [value for value in scene_times if value is not None]
            action_times = [value for value in action_times if value is not None]
            # Event identity is independent of transfer quality.  Resolve it
            # from every original member so a low-confidence candidate can be
            # retained without detaching it from the selected EVT event.
            event_id = next(
                (
                    event_crosswalk.get(sample_id)
                    for row in group
                    if (sample_id := _integer(row.get("sample_id"))) is not None
                    and event_crosswalk.get(sample_id)
                ),
                "",
            )
            source_event = source_events.get(str(event_id or ""), {})
            source_onset_us = _integer(source_event.get("onset_us"))
            source_offset_us = _integer(source_event.get("offset_us"))
            source_duration_us = _integer(source_event.get("duration_us"))
            if source_duration_us is None and source_onset_us is not None and source_offset_us is not None:
                source_duration_us = source_offset_us - source_onset_us
            status = "MAPPED" if action_x and action_y and event_id else "UNMAPPED"
            reasons: list[str] = []
            for row in group:
                for key in (
                    "mapping_reason",
                    "tracking_rejection_reason",
                    "keyframe_rejection_reason",
                    "frame_quality_reason",
                    "rejection_reason",
                ):
                    value = str(row.get(key) or "").strip()
                    for token in (part.strip() for part in value.split(";") if part.strip()):
                        if token not in reasons:
                            reasons.append(token)
            methods = [str(row.get("mapping_method") or "").strip() for row in candidates if row.get("mapping_method")]
            numeric_confidence = [_finite(row.get("mapping_confidence")) for row in candidates]
            numeric_confidence = [value for value in numeric_confidence if value is not None]
            if not numeric_confidence:
                numeric_confidence = [
                    value
                    for value in (
                        _finite(row.get("match_confidence"))
                        or _finite(row.get("track_confidence"))
                        for row in candidates
                )
                    if value is not None
                ]
            confidence_levels = [
                str(row.get("confidence_level") or "").strip().upper()
                for row in candidates
                if str(row.get("confidence_level") or "").strip()
            ]
            level_rank = {"VERY_LOW": 0, "LOW": 1, "MEDIUM": 2, "HIGH": 3}
            confidence_level = (
                min(confidence_levels, key=lambda value: level_rank.get(value, -1))
                if confidence_levels
                else "UNAVAILABLE"
            )
            manual_review_required = any(
                _boolean(row.get("manual_review_required")) for row in candidates
            )
            evidence_backed = bool(
                valid
                and not manual_review_required
                and confidence_level != "VERY_LOW"
            )
            match = [_finite(row.get("match_confidence")) for row in candidates]
            track = [_finite(row.get("track_confidence")) for row in candidates]
            match = [value for value in match if value is not None]
            track = [value for value in track if value is not None]
            result.append(
                {
                    "transfer_run_id": transfer_run_id,
                    "event_run_id": event_run_id or "",
                    "transfer_fixation_id": fixation_id,
                    "event_id": event_id,
                    "scene_onset_us": int(round(min(scene_times) * 1_000_000)) if scene_times else "",
                    "scene_offset_us": int(round(max(scene_times) * 1_000_000)) if scene_times else "",
                    "action_onset_us": int(round(min(action_times) * 1_000_000)) if action_times else "",
                    "action_offset_us": int(round(max(action_times) * 1_000_000)) if action_times else "",
                    "source_onset_us": source_onset_us if source_onset_us is not None else "",
                    "source_offset_us": source_offset_us if source_offset_us is not None else "",
                    "source_duration_us": source_duration_us if source_duration_us is not None else "",
                    "source_time_basis": "t_session_us" if source_event else "unavailable",
                    "source_frame_start": min(scene_frames) if scene_frames else "",
                    "source_frame_end": max(scene_frames) if scene_frames else "",
                    "source_sample_ids": json.dumps(
                        sorted({
                            sample_id
                            for row in group
                            if (sample_id := _integer(row.get("sample_id"))) is not None
                        })
                    ),
                    "scene_frame_start": min(scene_frames) if scene_frames else "",
                    "scene_frame_end": max(scene_frames) if scene_frames else "",
                    "action_frame_start": min(action_frames) if action_frames else "",
                    "action_frame_end": max(action_frames) if action_frames else "",
                    "scene_gaze_x": cls._median(scene_x),
                    "scene_gaze_y": cls._median(scene_y),
                    "action_gaze_x": cls._median(action_x),
                    "action_gaze_y": cls._median(action_y),
                    "coordinate_space": "action_px",
                    "sample_count": len(group),
                    "valid_transfer_count": len(valid),
                    "valid_transfer_ratio": len(valid) / len(group) if group else 0.0,
                    "coordinate_available_count": len(candidates),
                    "coordinate_available_ratio": len(candidates) / len(group) if group else 0.0,
                    "mapping_status": status,
                    "mapping_method": methods[0] if methods else "invalid",
                    "mapping_confidence": cls._median(numeric_confidence),
                    "confidence_level": confidence_level,
                    "manual_review_required": manual_review_required,
                    "evidence_backed": evidence_backed,
                    "mapping_reason": ";".join(reasons),
                    "match_confidence_median": cls._median(match),
                    "track_confidence_median": cls._median(track),
                    "reason": (
                        ";".join(reasons)
                        if status == "MAPPED" and reasons
                        else (
                            ";".join(reasons)
                            if reasons
                            else (
                                "no_event_sample_crosswalk"
                                if action_x and action_y and action_frames
                                else "no_valid_transfer_samples"
                            )
                        )
                    ),
                }
            )
        return result

    @classmethod
    def _event_rows(
        cls,
        rows: list[dict[str, str]],
        transfer_run_id: str,
        event_run_id: str | None,
        alignment_id: str,
        event_projection_id: str,
        alignment: Any,
        event_table: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        # Event identity is owned by the selected EVT run.  Never synthesize
        # ``transfer:<fixation_id>`` event IDs when that run is absent or its
        # parquet is unreadable: such rows look valid but cannot be joined by
        # Epoch/Statistics.  The publisher's QA gate will consequently keep
        # the source blocked until a real event projection is available.
        if not event_table:
            return []
        return cls._event_table_rows(
            event_table,
            transfer_run_id,
            event_run_id,
            alignment_id,
            event_projection_id,
            alignment,
        )

    @staticmethod
    def _events_on_canonical_media_axis(
        event_source: _LoadedEventSource,
        sample_frame_indices: dict[int, int],
        scene_fps: float,
    ) -> list[dict[str, Any]]:
        """Project canonical event boundaries from membership on the MP4 axis.

        Event artifact onset/offset values retain their original session-clock
        values in explicit source columns. The transfer affine consumes MP4
        frame time, derived from exact member sample frame indices and scene
        video FPS.
        """
        frames_by_event: dict[str, list[int]] = {}
        for membership in event_source.membership_rows or []:
            event_id = str(membership.get("event_id") or "").strip()
            sample_id = _integer(membership.get("sample_id"))
            if not event_id or sample_id is None or sample_id not in sample_frame_indices:
                continue
            frames_by_event.setdefault(event_id, []).append(
                int(sample_frame_indices[sample_id])
            )

        projected: list[dict[str, Any]] = []
        for source_row in event_source.rows:
            row = dict(source_row)
            event_id = str(row.get("event_id") or "").strip()
            source_onset_us = _integer(row.get("onset_us"))
            source_offset_us = _integer(row.get("offset_us"))
            source_duration_us = _integer(row.get("duration_us"))
            if source_duration_us is None and source_onset_us is not None and source_offset_us is not None:
                source_duration_us = source_offset_us - source_onset_us
            frames = frames_by_event.get(event_id, [])
            if frames:
                frame_start = min(frames)
                frame_end = max(frames)
                row["onset_us"] = int(round(frame_start / scene_fps * 1_000_000.0))
                row["offset_us"] = int(round(frame_end / scene_fps * 1_000_000.0))
                row["_canonical_scene_frame_start"] = frame_start
                row["_canonical_scene_frame_end"] = frame_end
                row["_canonical_projection_reason"] = ""
            else:
                row["onset_us"] = None
                row["offset_us"] = None
                row["_canonical_scene_frame_start"] = None
                row["_canonical_scene_frame_end"] = None
                row["_canonical_projection_reason"] = (
                    "event_membership_has_no_canonical_scene_frame"
                )
            row["_canonical_media_projection"] = True
            row["_canonical_source_onset_us"] = source_onset_us
            row["_canonical_source_offset_us"] = source_offset_us
            row["_canonical_source_duration_us"] = source_duration_us
            row["_canonical_source_time_basis"] = "t_session_us"
            row["_canonical_scene_time_basis"] = "scene_frame_index / scene_video_fps"
            row["_canonical_event_source_kind"] = event_source.kind
            row["_canonical_event_source_id"] = event_source.source_id or ""
            projected.append(row)
        return projected

    @staticmethod
    def _events_on_frame_sync_map_axis(
        event_source: _LoadedEventSource,
        sample_frame_indices: dict[int, int],
        frame_sync_map: FrameSyncMap,
    ) -> list[dict[str, Any]]:
        """Project every event from its original member samples and exact map rows."""
        members_by_event: dict[str, list[tuple[int, Any]]] = {}
        membership_count_by_event: dict[str, int] = {}
        for membership in event_source.membership_rows or []:
            event_id = str(membership.get("event_id") or "").strip()
            sample_id = _integer(membership.get("sample_id"))
            if not event_id or sample_id is None:
                continue
            membership_count_by_event[event_id] = (
                membership_count_by_event.get(event_id, 0) + 1
            )
            scene_frame = sample_frame_indices.get(sample_id)
            if scene_frame is None:
                continue
            try:
                scene_frame = int(scene_frame)
            except (TypeError, ValueError, OverflowError):
                continue
            mapped = frame_sync_map.lookup(scene_frame)
            if mapped is not None:
                members_by_event.setdefault(event_id, []).append((scene_frame, mapped))

        projected: list[dict[str, Any]] = []
        for source_row in event_source.rows:
            row = dict(source_row)
            event_id = str(row.get("event_id") or "").strip()
            source_onset_us = _integer(row.get("onset_us"))
            source_offset_us = _integer(row.get("offset_us"))
            source_duration_us = _integer(row.get("duration_us"))
            if source_duration_us is None and source_onset_us is not None and source_offset_us is not None:
                source_duration_us = source_offset_us - source_onset_us
            members = members_by_event.get(event_id, [])
            expected_members = membership_count_by_event.get(event_id, 0)
            reason = ""
            start_mapping = end_mapping = None
            frame_start = frame_end = None
            if not event_id:
                reason = "missing_event_identity"
            elif not sample_frame_indices:
                reason = "missing_canonical_event_sample_frame_map"
            elif not members:
                reason = "event_membership_has_no_mapped_scene_frame"
            elif len(members) != expected_members:
                reason = "event_membership_contains_unmapped_scene_frame"
            else:
                members.sort(key=lambda item: item[0])
                frame_start, start_mapping = members[0]
                frame_end, end_mapping = members[-1]
                row["onset_us"] = int(round(start_mapping.scene_time_sec * 1_000_000.0))
                row["offset_us"] = int(round(end_mapping.scene_time_sec * 1_000_000.0))

            row["_frame_sync_projection"] = True
            row["_mapped_action_frame_start"] = (
                start_mapping.action_frame if start_mapping is not None else None
            )
            row["_mapped_action_frame_end"] = (
                end_mapping.action_frame if end_mapping is not None else None
            )
            row["_mapped_action_time_start_sec"] = (
                start_mapping.action_time_sec if start_mapping is not None else None
            )
            row["_mapped_action_time_end_sec"] = (
                end_mapping.action_time_sec if end_mapping is not None else None
            )
            row["_canonical_media_projection"] = True
            row["_canonical_source_onset_us"] = source_onset_us
            row["_canonical_source_offset_us"] = source_offset_us
            row["_canonical_source_duration_us"] = source_duration_us
            row["_canonical_source_time_basis"] = "t_session_us"
            row["_canonical_scene_time_basis"] = "frame_sync_map.scene_time_sec"
            row["_canonical_scene_frame_start"] = frame_start
            row["_canonical_scene_frame_end"] = frame_end
            row["_canonical_event_source_kind"] = event_source.kind
            row["_canonical_event_source_id"] = event_source.source_id or ""
            row["_canonical_projection_reason"] = reason
            projected.append(row)
        return projected

    @classmethod
    def _load_event_source(
        cls,
        recording_root: Path | None,
        event_run_id: str | None,
        *,
        project_id: str,
        recording_id: str,
        event_source_kind: str | None = None,
        event_source_id: str | None = None,
    ) -> _LoadedEventSource:
        """Resolve the explicitly selected event source.

        When the kind is omitted this retains the legacy direct-publisher
        behavior: an explicit ``event_run_id`` means a local run, while an
        empty ID requests the vendor-native fallback.  Once a kind is passed,
        a missing/unreadable local run never falls through to another source.
        """

        requested_kind = str(event_source_kind or "").strip()
        if requested_kind == "local_event_run":
            requested_kind = "event_run"
        if not requested_kind:
            requested_kind = "event_run" if event_run_id else "vendor_native_fallback"

        if requested_kind == "event_run":
            if not event_run_id:
                return cls._unavailable_event_source("selected local Event Run has no event_run_id")
            if event_source_id and event_source_id != str(event_run_id):
                return cls._unavailable_event_source("selected Event Run and event_source_id disagree")
        elif requested_kind == "vendor_native_fallback":
            if event_run_id:
                return cls._unavailable_event_source("vendor-native source cannot carry a local event_run_id")
            if event_source_id and event_source_id != "vendor_native":
                return cls._unavailable_event_source("unsupported vendor-native event_source_id")
        else:
            return cls._unavailable_event_source(f"unsupported event source kind: {requested_kind}")

        if recording_root is not None and requested_kind == "event_run" and event_run_id:
            # Shared discovery + tolerant loading keeps the local-run branch in
            # step with the event contract layer (legacy base directories and
            # legacy manifest shapes included).
            run_dir = discover_event_run(recording_root, event_run_id)
            if run_dir is not None:
                tables = load_event_run_tables(run_dir)
                rows: list[dict[str, Any]] = []
                if tables.events is not None:
                    try:
                        rows = tables.events.to_pylist()
                    except Exception:
                        rows = []
                events_path = run_dir / "events.parquet"
                membership_path = run_dir / "sample_membership.parquet"
                if rows:
                    crosswalk: dict[int, str] = {}
                    membership_rows: list[dict[str, Any]] = []
                    if tables.sample_membership is not None:
                        try:
                            membership_rows = tables.sample_membership.to_pylist()
                            for member in membership_rows:
                                sample_id = _integer(member.get("sample_id"))
                                event_id = str(member.get("event_id") or "").strip()
                                if sample_id is not None and event_id:
                                    crosswalk.setdefault(sample_id, event_id)
                        except Exception:
                            membership_rows = []
                    # Membership is an identity relation and must not be
                    # reconstructed from event onset ranges.  An incomplete
                    # local event source is therefore unavailable, rather
                    # than a partially publishable source with synthetic IDs.
                    if not membership_rows or not crosswalk:
                        return cls._unavailable_event_source(
                            "selected event source has no readable sample_membership crosswalk"
                        )
                    return _LoadedEventSource(
                        rows=rows,
                        crosswalk=crosswalk,
                        kind="event_run",
                        event_run_id=str(event_run_id),
                        source_id=str(event_run_id),
                        lineage={
                            "event_run_id": str(event_run_id),
                            "event_identity_source": "local_event_run",
                            "event_table_path": str(events_path.resolve()),
                            "membership_table_path": str(membership_path.resolve()),
                        },
                        membership_rows=membership_rows,
                    )

        if recording_root is not None and requested_kind == "vendor_native_fallback":
            for candidate in (
                recording_root / "gaze_samples.parquet",
                recording_root / "canonical" / "gaze_samples.parquet",
                recording_root / "source" / "gaze_samples.parquet",
            ):
                if not candidate.is_file():
                    continue
                try:
                    gaze_table = pq.read_table(candidate)
                    vendor_tables = build_vendor_event_tables(
                        gaze_table,
                        project_id=project_id,
                        recording_id=recording_id,
                        source_id="original_scene",
                        source_gaze_sha256=_sha256(candidate),
                    )
                except Exception:
                    continue
                return _LoadedEventSource(
                    rows=vendor_tables.events_table.to_pylist(),
                    crosswalk={
                        int(row["sample_id"]): str(row["event_id"])
                        for row in vendor_tables.crosswalk_table.to_pylist()
                    },
                    kind="vendor_native_fallback",
                    event_run_id=None,
                    source_id="vendor_native",
                    lineage=dict(vendor_tables.lineage),
                    membership_rows=vendor_tables.membership_table.to_pylist(),
                    vendor_tables=vendor_tables,
                )
        return cls._unavailable_event_source(
            "selected event source artifacts are missing or unreadable"
        )

    @staticmethod
    def _unavailable_event_source(reason: str) -> _LoadedEventSource:
        return _LoadedEventSource(
            rows=[],
            crosswalk={},
            kind="none",
            event_run_id=None,
            source_id=None,
            lineage={"event_identity_source": "unavailable", "reason": reason},
            membership_rows=None,
        )

    @staticmethod
    def _write_vendor_fallback_artifacts(output_dir: Path, vendor_tables: Any) -> None:
        """Persist standard event data plus an explicit fallback crosswalk."""

        pq.write_table(vendor_tables.events_table, output_dir / "vendor_events.parquet", compression="snappy")
        _write_csv(
            output_dir / "vendor_event_crosswalk.csv",
            vendor_tables.crosswalk_table.to_pylist(),
            vendor_tables.crosswalk_table.column_names,
        )
        (output_dir / "vendor_event_lineage.json").write_text(
            json.dumps(vendor_tables.lineage, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    @classmethod
    def _event_table_rows(
        cls,
        event_table: list[dict[str, Any]],
        transfer_run_id: str,
        event_run_id: str | None,
        alignment_id: str,
        event_projection_id: str,
        alignment: Any,
    ) -> list[dict[str, Any]]:
        alpha = _finite(getattr(alignment, "action_time_per_scene_time", None))
        beta = _finite(getattr(alignment, "action_time_at_scene_zero_sec", None))
        fps = _finite(getattr(alignment, "action_fps", None)) or 0.0
        total_frames = _integer(getattr(alignment, "action_frame_count", None)) or 0
        frame_index_base = _integer(getattr(alignment, "frame_index_base", None)) or 0
        result: list[dict[str, Any]] = []
        for row in event_table:
            event_id = str(row.get("event_id") or "").strip()
            event_type = str(row.get("event_type") or "Unknown")
            scene_start_us = _integer(row.get("onset_us"))
            scene_end_us = _integer(row.get("offset_us"))
            canonical_details = (
                {
                    "source_onset_us": row.get("_canonical_source_onset_us"),
                    "source_offset_us": row.get("_canonical_source_offset_us"),
                    "source_duration_us": row.get("_canonical_source_duration_us"),
                    "source_time_basis": row.get("_canonical_source_time_basis"),
                    "scene_time_basis": row.get("_canonical_scene_time_basis"),
                    "scene_frame_start": row.get("_canonical_scene_frame_start"),
                    "scene_frame_end": row.get("_canonical_scene_frame_end"),
                    "event_source_kind": row.get("_canonical_event_source_kind"),
                    "event_source_id": row.get("_canonical_event_source_id"),
                }
                if row.get("_canonical_media_projection") is True
                else {}
            )
            if row.get("_frame_sync_projection") is True:
                action_start_frame = _integer(row.get("_mapped_action_frame_start"))
                action_end_frame = _integer(row.get("_mapped_action_frame_end"))
                action_start_sec = _finite(row.get("_mapped_action_time_start_sec"))
                action_end_sec = _finite(row.get("_mapped_action_time_end_sec"))
                if (
                    not event_id
                    or scene_start_us is None
                    or scene_end_us is None
                    or action_start_frame is None
                    or action_end_frame is None
                    or action_start_sec is None
                    or action_end_sec is None
                ):
                    result.append(
                        {
                            "transfer_run_id": transfer_run_id,
                            "event_run_id": event_run_id or "",
                            "alignment_id": alignment_id,
                            "event_projection_id": event_projection_id,
                            "event_id": event_id,
                            "event_type": event_type,
                            "scene_onset_us": scene_start_us if scene_start_us is not None else "",
                            "scene_offset_us": scene_end_us if scene_end_us is not None else "",
                            "action_onset_us": "",
                            "action_offset_us": "",
                            "action_frame_start": "",
                            "action_frame_end": "",
                            "projection_status": "UNMAPPED",
                            "reason": str(
                                row.get("_canonical_projection_reason")
                                or "missing_exact_frame_sync_map_member"
                            ),
                            **canonical_details,
                        }
                    )
                    continue
                frame_index_base = _integer(getattr(alignment, "frame_index_base", 0)) or 0
                total_frames = _integer(getattr(alignment, "action_frame_count", None)) or 0
                in_range = (
                    total_frames > 0
                    and frame_index_base <= action_start_frame < frame_index_base + total_frames
                    and frame_index_base <= action_end_frame < frame_index_base + total_frames
                )
                result.append(
                    {
                        "transfer_run_id": transfer_run_id,
                        "event_run_id": event_run_id or "",
                        "alignment_id": alignment_id,
                        "event_projection_id": event_projection_id,
                        "event_id": event_id,
                        "event_type": event_type,
                        "scene_onset_us": scene_start_us,
                        "scene_offset_us": scene_end_us,
                        "action_onset_us": int(round(action_start_sec * 1_000_000.0)),
                        "action_offset_us": int(round(action_end_sec * 1_000_000.0)),
                        "action_frame_start": action_start_frame,
                        "action_frame_end": action_end_frame,
                        "projection_status": "MAPPED" if in_range else "OUT_OF_RANGE",
                        "reason": "" if in_range else "mapped_event_outside_action_video",
                        **canonical_details,
                    }
                )
                continue
            if (
                not event_id
                or scene_start_us is None
                or scene_end_us is None
                or alpha is None
                or beta is None
            ):
                result.append(
                    {
                        "transfer_run_id": transfer_run_id,
                        "event_run_id": event_run_id or "",
                        "alignment_id": alignment_id,
                        "event_projection_id": event_projection_id,
                        "event_id": event_id,
                        "event_type": event_type,
                        "scene_onset_us": scene_start_us if scene_start_us is not None else "",
                        "scene_offset_us": scene_end_us if scene_end_us is not None else "",
                        "action_onset_us": "",
                        "action_offset_us": "",
                        "action_frame_start": "",
                        "action_frame_end": "",
                        "projection_status": "UNMAPPED",
                        "reason": str(
                            row.get("_canonical_projection_reason")
                            or (
                                "missing_event_identity"
                                if not event_id
                                else "missing_event_time_or_affine_map"
                            )
                        ),
                        **canonical_details,
                    }
                )
                continue
            action_start_us = int(round((alpha * (scene_start_us / 1_000_000.0) + beta) * 1_000_000))
            action_end_us = int(round((alpha * (scene_end_us / 1_000_000.0) + beta) * 1_000_000))
            action_start_frame = (
                frame_index_base + int(round(action_start_us / 1_000_000.0 * fps))
                if fps > 0
                else None
            )
            action_end_frame = (
                frame_index_base + int(round(action_end_us / 1_000_000.0 * fps))
                if fps > 0
                else None
            )
            in_range = (
                action_start_frame is not None
                and action_end_frame is not None
                and action_end_frame >= frame_index_base
                and action_start_frame < frame_index_base + total_frames
            ) if total_frames > 0 else True
            result.append(
                {
                    "transfer_run_id": transfer_run_id,
                    "event_run_id": event_run_id or "",
                    "alignment_id": alignment_id,
                    "event_projection_id": event_projection_id,
                    "event_id": event_id,
                    "event_type": event_type,
                    "scene_onset_us": scene_start_us,
                    "scene_offset_us": scene_end_us,
                    "action_onset_us": action_start_us,
                    "action_offset_us": action_end_us,
                    "action_frame_start": action_start_frame if action_start_frame is not None else "",
                    "action_frame_end": action_end_frame if action_end_frame is not None else "",
                    "projection_status": "MAPPED" if in_range else "OUT_OF_RANGE",
                    "reason": "" if in_range else "projected_event_outside_action_video",
                    **canonical_details,
                }
            )
        return result

    @staticmethod
    def _median(values: list[float]) -> float | str:
        if not values:
            return ""
        ordered = sorted(values)
        middle = len(ordered) // 2
        if len(ordered) % 2:
            return ordered[middle]
        return (ordered[middle - 1] + ordered[middle]) / 2.0
