"""Source row loading for default and external analysis sources.

Methods are moved verbatim from StatisticsService (statistics_service.py)."""

from __future__ import annotations
from collections.abc import Mapping
import math
import re
from collections import defaultdict
from typing import Any, Sequence
import pyarrow.parquet as pq
from headgaze_v01.api.errors import ErrorCode, HeadGazeError
from headgaze_v01.application.statistics_models import RecordingSourceSnapshot
from headgaze_v01.application.statistics_parts._shared import (
    _attach_events_by_time,
)


class SourceRowsMixin:
    @staticmethod
    def _ids(raw: Mapping[str, Any], plural: str, singular: str) -> tuple[str, ...]:
        values = raw.get(plural)
        if values is None and raw.get(singular) is not None:
            values = (raw.get(singular),)
        if isinstance(values, str):
            values = (values,)
        return tuple(str(value) for value in (values or ()) if value is not None)

    def _load_default_source_rows(
        self,
        project_id: str,
        snapshot: RecordingSourceSnapshot,
    ) -> list[dict[str, Any]]:
        """Join canonical gaze, pinned events, AOI and Epoch artifacts by frame.

        This intentionally operates on the persisted artifacts rather than on
        a mutable service cache.  A custom ``artifact_loader`` remains
        available for integrations/tests, while a normal V01 installation now
        produces a useful dataset without an adapter-specific callback.
        """
        if str(snapshot.analysis_source_id or "original_scene") != "original_scene":
            return self._load_external_source_rows(project_id, snapshot)
        filesystem = self.store.filesystem_store
        recording_dir = filesystem.recording_path(project_id, snapshot.recording_id)
        gaze_path = recording_dir / "gaze_samples.parquet"
        if not gaze_path.exists():
            return []
        schema = pq.read_schema(gaze_path)
        available = set(schema.names)
        columns = [name for name in (
            "sample_id", "t_session_us", "scene_frame_index", "gaze_valid",
            "gaze_x_px", "gaze_y_px", "left_pupil_size_mm", "right_pupil_size_mm",
            "source_timestamp_ms", "scene_frame_time_us",
        ) if name in available]
        optional_sample_fields = (
            "pupil_left_valid", "left_pupil_valid", "pupil_valid_left",
            "pupil_right_valid", "right_pupil_valid", "pupil_valid_right",
            "pupil_valid", "pupil_occluded", "occluded", "eye_occluded",
            "gaze_ray_x", "gaze_ray_y", "gaze_ray_z",
            "gaze_direction_x", "gaze_direction_y", "gaze_direction_z",
            "vendor_event_type", "vendor_event_number_raw", "vendor_event_id",
        )
        columns.extend(name for name in optional_sample_fields if name in available and name not in columns)
        gaze_rows = pq.read_table(gaze_path, columns=columns).to_pylist()
        pupil_channel_present = bool({"left_pupil_size_mm", "right_pupil_size_mm", "pupil_left_mm", "pupil_right_mm"}.intersection(available))
        vendor_event_channel_present = {"vendor_event_type", "vendor_event_number_raw"}.issubset(available)

        # Events are interval artifacts.  We attach every event intersecting a
        # frame timestamp; downstream cell summaries deduplicate event IDs.
        events: list[dict[str, Any]] = []
        event_path = recording_dir / "derived" / "events" / snapshot.event_run_id / "events.parquet"
        if not event_path.exists():
            legacy = recording_dir / "derived" / "event_runs" / snapshot.event_run_id / "events.parquet"
            event_path = legacy if legacy.exists() else event_path
        if event_path.exists():
            events = pq.read_table(event_path).to_pylist()

        aoi_by_frame: dict[int, list[str]] = defaultdict(list)
        effective_mapping = self._load_effective_mapping(project_id, snapshot)
        if effective_mapping is not None:
            frame_assignments, _snapshot_hash = effective_mapping
            for frame, aoi_ids in frame_assignments.items():
                for aoi_id in aoi_ids:
                    normalized_aoi_id = str(aoi_id or "").strip()
                    if normalized_aoi_id and normalized_aoi_id not in aoi_by_frame[int(frame)]:
                        aoi_by_frame[int(frame)].append(normalized_aoi_id)
        else:
            aoi_path = self._mapping_artifact_file(project_id, snapshot, "track_state.parquet")
            if aoi_path.exists():
                for row in pq.read_table(aoi_path).to_pylist():
                    state = str(row.get("state") or "").upper()
                    if state in {"VISIBLE", "UNKNOWN", "TRACKED", "VERIFIED"}:
                        frame = row.get("frame_idx")
                        aoi_id = row.get("aoi_id")
                        if frame is not None and aoi_id is not None and str(aoi_id) not in aoi_by_frame[int(frame)]:
                            aoi_by_frame[int(frame)].append(str(aoi_id))

        # Rows without a frame index are skipped below, so only attach events
        # for rows that will be emitted.
        attached_events = _attach_events_by_time(
            [
                source.get("t_session_us") if source.get("scene_frame_index") is not None else None
                for source in gaze_rows
            ],
            events,
        )
        rows: list[dict[str, Any]] = []
        previous_time: int | None = None
        for row_number, source in enumerate(gaze_rows):
            frame_value = source.get("scene_frame_index")
            if frame_value is None:
                continue
            frame_idx = int(frame_value)
            timestamp = source.get("t_session_us")
            frame_events = attached_events[row_number]
            event_ids = [str(event.get("event_id")) for event in frame_events if event.get("event_id") is not None]
            event_types = [str(event.get("event_type") or "other") for event in frame_events]
            event_durations_ms = [
                float(event.get("duration_ms"))
                if event.get("duration_ms") is not None
                else float(event.get("duration_us")) / 1000.0
                if event.get("duration_us") is not None
                else (
                    max(0.0, (float(event.get("offset_us")) - float(event.get("onset_us"))) / 1000.0)
                    if event.get("offset_us") is not None and event.get("onset_us") is not None
                    else None
                )
                for event in frame_events
            ]
            interval_us = None
            if timestamp is not None and previous_time is not None and int(timestamp) >= previous_time:
                interval_us = int(timestamp) - previous_time
            if timestamp is not None:
                previous_time = int(timestamp)
            row = dict(source)
            row.update({
                "frame_idx": frame_idx,
                "aoi_ids": tuple(aoi_by_frame.get(frame_idx, ())),
                "event_ids": tuple(event_ids),
                "event_types": tuple(event_types),
                "event_durations_ms": tuple(event_durations_ms),
                # Interval facts let the V2 membership layer assign fixations
                # without re-reading artifacts.
                "event_intervals_us": tuple(
                    (
                        str(event.get("event_id")),
                        int(event.get("onset_us") or 0),
                        int(event.get("offset_us") or event.get("onset_us") or 0),
                    )
                    for event in frame_events
                    if event.get("event_id") is not None
                ),
                "frame_duration_us": interval_us,
                "gaze_channel_present": True,
                "event_channel_present": event_path.exists(),
                "pupil_channel_present": pupil_channel_present,
                "vendor_event_channel_present": vendor_event_channel_present,
            })
            for field in optional_sample_fields:
                if field in source:
                    row[field] = source[field]
            if vendor_event_channel_present:
                row["vendor_event_type_raw"] = source.get("vendor_event_type")
                row["vendor_event_native_id"] = source.get("vendor_event_id") or source.get("vendor_event_number_raw")
            if event_ids:
                row["event_id"] = event_ids[0]
                row["event_type"] = event_types[0]
                row["event_duration_ms"] = event_durations_ms[0]
                optional_event_fields = (
                    "saccade_amplitude_deg", "event_amplitude_deg", "amplitude_deg",
                    "amplitude_unit", "centroid_x_px", "centroid_y_px", "cx_px", "cy_px",
                    "start_x_px", "start_y_px", "end_x_px", "end_y_px",
                    "start_gaze_ray", "end_gaze_ray", "camera_intrinsics",
                    "camera_intrinsic_matrix", "event_valid", "event_is_valid",
                    "event_rejected", "event_status", "vendor_event_type_raw",
                    "vendor_event_id", "vendor_native_event_id", "event_origin",
                )
                for field in optional_event_fields:
                    if any(field in event for event in frame_events):
                        key = field if field.startswith("event_") else f"event_{field}"
                        row[key] = tuple(event.get(field) for event in frame_events)
                if any("algorithm_id" in event for event in frame_events):
                    row["event_algorithm_id"] = tuple(event.get("algorithm_id") for event in frame_events)
            rows.append(row)
        return rows

    def _load_external_source_rows(
        self,
        project_id: str,
        snapshot: RecordingSourceSnapshot,
    ) -> list[dict[str, Any]]:
        """Build Statistics observations exclusively from one Sync source.

        The external source has no canonical ``gaze_samples.parquet`` in the
        scene coordinate space.  Its authoritative gaze/fixation rows are the
        published transfer table and its event rows are the published time
        projection table.  AOI and Epoch membership are joined in action-frame
        space only after their artifacts have passed source-provenance
        validation.
        """
        if self._analysis_source_service is None:
            raise HeadGazeError(
                ErrorCode.STATISTICS_SOURCE_INELIGIBLE,
                "The AnalysisSource catalog is required to materialize an external Statistics source.",
            )
        source = self._resolve_analysis_source(project_id, snapshot)
        if source is None or not bool(getattr(source, "available", False)):
            raise HeadGazeError(
                ErrorCode.STATISTICS_SOURCE_INELIGIBLE,
                f"External source '{snapshot.analysis_source_id}' is not READY.",
            )

        transfer_rows = list(
            self._analysis_source_service.fixation_transfer_rows(
                project_id,
                snapshot.recording_id,
                snapshot.analysis_source_id,
            )
        )
        projection_rows = list(
            self._analysis_source_service.event_time_projection_rows(
                project_id,
                snapshot.recording_id,
                snapshot.analysis_source_id,
            )
        )

        # The catalog pins the files, while these row-level checks pin their
        # declared lineage.  A replaced CSV with a valid path/checksum from a
        # different source must not become a valid Statistics observation just
        # because its columns happen to be compatible.
        expected_transfer = str(snapshot.sync_transfer_run_id or "")
        expected_alignment = str(snapshot.sync_alignment_id or "")
        expected_projection = str(snapshot.sync_event_projection_id or "")
        expected_event_run = str(snapshot.event_run_id or "")

        def assert_row_lineage(
            rows: Sequence[Mapping[str, Any]],
            fields: Sequence[tuple[str, str]],
            label: str,
        ) -> None:
            for row in rows:
                for field, expected in fields:
                    if not expected:
                        continue
                    actual = str(row.get(field) or "").strip()
                    if (
                        field == "event_run_id"
                        and expected == "vendor_native"
                        and not actual
                        and (
                            str(row.get("event_source_id") or "").strip() == "vendor_native"
                            or str(row.get("event_source_kind") or "").strip() == "vendor_native_fallback"
                            or str(row.get("event_id") or "").strip().startswith("evt_vendor_native:")
                        )
                    ):
                        actual = "vendor_native"
                    if not actual or actual != expected:
                        raise HeadGazeError(
                            ErrorCode.STATISTICS_SOURCE_INELIGIBLE,
                            f"External {label} row has mismatched or missing '{field}' provenance.",
                        )

        assert_row_lineage(
            transfer_rows,
            (
                ("transfer_run_id", expected_transfer),
                ("event_run_id", expected_event_run),
            ),
            "fixation transfer",
        )
        assert_row_lineage(
            projection_rows,
            (
                ("transfer_run_id", expected_transfer),
                ("event_run_id", expected_event_run),
                ("alignment_id", expected_alignment),
                ("event_projection_id", expected_projection),
            ),
            "event projection",
        )

        def as_int(value) -> int | None:
            try:
                if value in (None, ""):
                    return None
                return int(float(value))
            except (TypeError, ValueError, OverflowError):
                return None

        def as_float(value) -> float | None:
            try:
                if value in (None, ""):
                    return None
                number = float(value)
                return number if math.isfinite(number) else None
            except (TypeError, ValueError, OverflowError):
                return None

        # AOI mapping is deliberately looked up only through the pinned
        # version artifact.  When Review has published an effective snapshot,
        # use that same assignment projection (including UNASSIGN tombstones)
        # instead of resurrecting rows from the raw track_state table.  Never
        # inspect the original flat mapping files for an external snapshot.
        aoi_by_frame: dict[int, list[str]] = defaultdict(list)
        effective_mapping = self._load_effective_mapping(project_id, snapshot)
        if effective_mapping is not None:
            frame_assignments, _snapshot_hash = effective_mapping
            for frame, aoi_ids in frame_assignments.items():
                for aoi_id in aoi_ids:
                    normalized_aoi_id = str(aoi_id or "").strip()
                    if normalized_aoi_id and normalized_aoi_id not in aoi_by_frame[int(frame)]:
                        aoi_by_frame[int(frame)].append(normalized_aoi_id)
        elif snapshot.mapping_artifact_ref:
            try:
                mapping_path = self._mapping_artifact_file(
                    project_id, snapshot, "track_state.parquet"
                )
            except HeadGazeError:
                mapping_path = None
            if mapping_path is not None and mapping_path.is_file():
                try:
                    mapping_rows = pq.read_table(mapping_path).to_pylist()
                except Exception:
                    mapping_rows = []
                for row in mapping_rows:
                    if str(row.get("analysis_source_id") or "") != snapshot.analysis_source_id:
                        continue
                    state = str(row.get("state") or "").upper()
                    frame = as_int(row.get("frame_idx"))
                    aoi_id = str(row.get("aoi_id") or "").strip()
                    if frame is None or not aoi_id or state not in {
                        "VISIBLE", "UNKNOWN", "TRACKED", "VERIFIED"
                    }:
                        continue
                    if aoi_id not in aoi_by_frame[frame]:
                        aoi_by_frame[frame].append(aoi_id)

        events_by_frame: dict[int, list[dict[str, Any]]] = defaultdict(list)
        events_ids_by_frame: dict[int, set[str]] = defaultdict(set)
        projection_by_event_id: dict[str, Mapping[str, Any]] = {}
        orphan_events: list[Mapping[str, Any]] = []
        for event in projection_rows:
            # ``event_time_projection_rows`` is the canonical source reader.
            # Projection status is source quality, not an eligibility filter:
            # retain UNMAPPED/STALE rows and their event IDs for Statistics QC.
            event_id = str(event.get("event_id") or "").strip()
            start = as_int(event.get("action_frame_start"))
            end = as_int(event.get("action_frame_end"))
            if event_id:
                projection_by_event_id[event_id] = event
            if not event_id or start is None:
                if event_id:
                    orphan_events.append(event)
                continue
            end = end if end is not None and end >= start else start
            onset_us = as_float(event.get("action_onset_us"))
            offset_us = as_float(event.get("action_offset_us"))
            duration_ms = (
                max(0.0, (offset_us - onset_us) / 1000.0)
                if onset_us is not None and offset_us is not None
                else None
            )
            event_record = {
                "event_id": event_id,
                "event_type": str(event.get("event_type") or "other"),
                "event_duration_ms": duration_ms,
                "event_interval_us": (
                    (int(onset_us), int(offset_us))
                    if onset_us is not None and offset_us is not None
                    else None
                ),
                "projection_status": str(event.get("projection_status") or "UNMAPPED").upper(),
                "projection_reason": str(event.get("projection_reason") or event.get("reason") or ""),
                "event_projection_id": event.get("event_projection_id"),
            }
            # Avoid expanding malformed very large ranges indefinitely.
            max_frame = max(0, int(snapshot.total_frames) - 1)
            frame_range = range(max(0, start), min(max_frame, end) + 1)
            frames = tuple(frame_range)
            for frame in frames:
                # Membership by event id, tracked alongside the per-frame list
                # (same result as scanning the list, without rebuilding a set).
                frame_event_ids = events_ids_by_frame[frame]
                if event_id not in frame_event_ids:
                    frame_event_ids.add(event_id)
                    events_by_frame[frame].append(event_record)
            if not frames:
                orphan_events.append(event)

        transfer_by_frame: dict[int, list[Mapping[str, Any]]] = defaultdict(list)
        orphan_transfers: list[Mapping[str, Any]] = []
        for transfer in transfer_rows:
            # Mapping status/manual confidence are diagnostic source fields;
            # they do not decide whether a canonical transfer row is read.
            start = as_int(transfer.get("action_frame_start"))
            end = as_int(transfer.get("action_frame_end"))
            if start is None:
                start = as_int(transfer.get("action_frame"))
            if start is None:
                orphan_transfers.append(transfer)
                continue
            end = end if end is not None and end >= start else start
            max_frame = max(0, int(snapshot.total_frames) - 1)
            frames = tuple(range(max(0, start), min(max_frame, end) + 1))
            if not frames:
                orphan_transfers.append(transfer)
                continue
            for frame in frames:
                # Keep every canonical transfer row, including overlapping
                # ranges.  De-duplicating here would lose fixation IDs.
                transfer_by_frame[frame].append(transfer)

        frame_ids = sorted(set(transfer_by_frame) | set(events_by_frame))
        fps = float(getattr(source, "fps", 0.0) or 0.0)
        frame_duration_us = int(round(1_000_000.0 / fps)) if fps > 0 else None
        rows: list[dict[str, Any]] = []
        for frame_idx in frame_ids:
            projected = list(events_by_frame.get(frame_idx, ()))
            projected_event_ids = {item["event_id"] for item in projected}
            transfers = transfer_by_frame.get(frame_idx) or ({},)
            for transfer in transfers:
                transfer = dict(transfer)
                transfer_event_id = str(transfer.get("event_id") or "").strip()
                if transfer_event_id and transfer_event_id not in projected_event_ids:
                    source_event = projection_by_event_id.get(transfer_event_id, {})
                    onset_us = as_float(transfer.get("action_onset_us"))
                    offset_us = as_float(transfer.get("action_offset_us"))
                    synthetic_event = {
                        "event_id": transfer_event_id,
                        "event_type": str(source_event.get("event_type") or "fixation"),
                        "event_duration_ms": (
                            max(0.0, (offset_us - onset_us) / 1000.0)
                            if onset_us is not None and offset_us is not None
                            else None
                        ),
                        "event_interval_us": (
                            (int(onset_us), int(offset_us))
                            if onset_us is not None and offset_us is not None
                            else None
                        ),
                    }
                    if source_event:
                        synthetic_event.update(
                            {
                                "projection_status": str(
                                    source_event.get("projection_status") or "UNMAPPED"
                                ).upper(),
                                "projection_reason": str(
                                    source_event.get("projection_reason")
                                    or source_event.get("reason")
                                    or ""
                                ),
                                "event_projection_id": source_event.get("event_projection_id"),
                            }
                        )
                    projected.append(synthetic_event)
                    projected_event_ids.add(transfer_event_id)
                event_ids = tuple(item["event_id"] for item in projected)
                event_types = tuple(item["event_type"] for item in projected)
                event_durations = tuple(item.get("event_duration_ms") for item in projected)
                projection_statuses = tuple(
                    str(item.get("projection_status") or "").upper()
                    for item in projected
                )
                gaze_x = as_float(transfer.get("action_gaze_x"))
                gaze_y = as_float(transfer.get("action_gaze_y"))
                timestamp_us = as_int(transfer.get("action_onset_us"))
                row: dict[str, Any] = {
                    "frame_idx": frame_idx,
                    "action_frame_index": frame_idx,
                    "gaze_x_px": gaze_x,
                    "gaze_y_px": gaze_y,
                    # Coordinates describe candidate availability.  Strict
                    # source validity remains in source_gaze_valid/source_valid
                    # and the mapping quality fields below.
                    "gaze_valid": gaze_x is not None and gaze_y is not None,
                    "t_session_us": timestamp_us,
                    "frame_duration_us": frame_duration_us,
                    "aoi_ids": tuple(aoi_by_frame.get(frame_idx, ())),
                        "event_ids": event_ids,
                    "event_types": event_types,
                    "event_durations_ms": event_durations,
                    "event_intervals_us": tuple(
                        (str(item["event_id"]), *item["event_interval_us"])
                        for item in projected
                        if item.get("event_interval_us")
                    ),
                    "projection_statuses": projection_statuses,
                    "analysis_source_id": snapshot.analysis_source_id,
                    "analysis_source_kind": snapshot.analysis_source_kind,
                    "source_video_sha256": snapshot.video_sha256,
                    "transfer_run_id": snapshot.sync_transfer_run_id,
                    "alignment_id": snapshot.sync_alignment_id,
                    "event_projection_id": snapshot.sync_event_projection_id,
                    "source_row_kind": (
                        "fixation_transfer+event_projection"
                        if transfer and any(projection_statuses)
                        else "fixation_transfer"
                        if transfer
                        else "event_projection"
                    ),
                    "gaze_channel_present": True,
                    "event_channel_present": bool(snapshot.sync_event_projection_id) or bool(projection_rows),
                    "pupil_channel_present": False,
                    "vendor_event_channel_present": False,
                }
                # Keep canonical transfer identity and quality metadata on
                # every expanded row; downstream summaries can aggregate it,
                # while quality_report counts source IDs once.
                for field in (
                    "transfer_fixation_id", "fixation_id", "mapping_status",
                    "mapping_method", "mapping_confidence", "confidence_level",
                    "manual_review_required", "evidence_backed", "mapping_reason",
                    "valid_transfer_count", "source_valid", "source_gaze_valid",
                ):
                    if transfer.get(field) not in (None, ""):
                        row[field] = transfer.get(field)
                if transfer.get("source_valid") is not None:
                    row["source_valid"] = bool(transfer.get("source_valid"))
                if transfer.get("transfer_fixation_id") in (None, "") and transfer.get("fixation_id") not in (None, ""):
                    row["transfer_fixation_id"] = transfer.get("fixation_id")
                if any(projection_statuses):
                    row["projection_status"] = next(
                        status for status in projection_statuses if status
                    )
                    row["projection_reason"] = str(
                        next(
                            (
                                item.get("projection_reason")
                                for item in projected
                                if item.get("projection_status") not in (None, "")
                            ),
                            "",
                        )
                    )
                if event_ids:
                    row["event_id"] = event_ids[0]
                    row["event_type"] = event_types[0]
                    row["event_duration_ms"] = event_durations[0]
                rows.append(row)

        # Keep canonical IDs for rows without an action frame as diagnostic
        # observations.  `_normalize_rows` places them in exclusion/QC rather
        # than fabricating a frame or substituting scene coordinates.
        for transfer in orphan_transfers:
            row = self._external_orphan_row(snapshot, transfer, source_kind="fixation_transfer")
            rows.append(row)
        for event in orphan_events:
            row = self._external_orphan_row(snapshot, event, source_kind="event_projection")
            rows.append(row)
        return rows

    @staticmethod
    def _external_orphan_row(
        snapshot: RecordingSourceSnapshot,
        source_row: Mapping[str, Any],
        *,
        source_kind: str,
    ) -> dict[str, Any]:
        """Represent a source row with no action frame without inventing one."""

        event_id = str(source_row.get("event_id") or "").strip()
        row: dict[str, Any] = {
            "frame_idx": None,
            "event_ids": (event_id,) if event_id else (),
            "event_types": (str(source_row.get("event_type") or "other"),) if event_id else (),
            "event_durations_ms": (),
            "analysis_source_id": snapshot.analysis_source_id,
            "analysis_source_kind": snapshot.analysis_source_kind,
            "source_video_sha256": snapshot.video_sha256,
            "transfer_run_id": snapshot.sync_transfer_run_id,
            "alignment_id": snapshot.sync_alignment_id,
            "event_projection_id": snapshot.sync_event_projection_id,
            "source_row_kind": source_kind,
        }
        for field in (
            "event_id", "event_type", "transfer_fixation_id", "fixation_id",
            "mapping_status", "mapping_method", "mapping_confidence",
            "confidence_level", "manual_review_required", "evidence_backed",
            "mapping_reason", "projection_status", "projection_reason",
        ):
            if source_row.get(field) not in (None, ""):
                row[field] = source_row.get(field)
        if source_kind == "event_projection":
            row["projection_status"] = str(
                source_row.get("projection_status") or "UNMAPPED"
            ).upper()
        return row
