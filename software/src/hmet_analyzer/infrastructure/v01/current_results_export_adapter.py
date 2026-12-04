"""V01 adapter for full-recording, per-sample current-result exports."""

from __future__ import annotations

import csv
from datetime import datetime, timezone
import json
import math
from pathlib import Path
from typing import Iterable, Mapping

from PySide6.QtCore import QCoreApplication

from headgaze_v01.api.contracts import (
    GetAnalysisSourceRequest,
    GetEventRunRequest,
    GetRecordingRequest,
)
from headgaze_v01.api.engine import HeadGazeEngine
from hmet_analyzer.application.dto.current_results_export import (
    CurrentResultExportAvailability,
    CurrentResultExportContext,
    CurrentResultExportSnapshot,
    CurrentResultKind,
)
from hmet_analyzer.application.ports.cancellation_port import CancellationPort
from hmet_analyzer.application.services.current_results_export_service import (
    AOI_EXPORT_COLUMN,
    BASE_COLUMNS,
    SYNC_EXPORT_COLUMNS,
)
from hmet_analyzer.infrastructure.v01.review_adapter import V01ReviewAdapter


_EVENT_CODE = {
    "unknown": 0,
    "fixation": 1,
    "saccade": 2,
    "blink": 3,
    "smooth_pursuit": 4,
    "pso": 5,
}
_SAMPLE_FIELDS = tuple(name for name in BASE_COLUMNS if name not in {
    "project_id", "recording_id", "utc_time_ns", "utc_iso8601"
})
_VENDOR_FIELDS = {
    "vendor_event_type", "vendor_event_number_raw", "vendor_timestamp_ms",
    "vendor_velocity_raw",
}


class V01CurrentResultsExportAdapter:
    """Read the authoritative V01 result stores and align by sample identity."""

    def __init__(self, engine: HeadGazeEngine, review_adapter: V01ReviewAdapter) -> None:
        self._engine = engine
        self._review = review_adapter

    def inspect(
        self, context: CurrentResultExportContext
    ) -> CurrentResultExportAvailability:
        """Cheap UI readiness check; authoritative checks run again in worker."""
        kind = context.kind
        if not context.project_id or not context.recording_id:
            return _unavailable(QCoreApplication.translate("CurrentResultsExportAdapter", "The current project or recording is not ready yet"))

        if kind is CurrentResultKind.EVENT:
            if not context.result_id or context.result_id == "__device_native__":
                return _unavailable(QCoreApplication.translate("CurrentResultsExportAdapter", "There is no computed event run to export"))
            if context.status.casefold() != "completed":
                return _unavailable(QCoreApplication.translate("CurrentResultsExportAdapter", "The current event run has not finished"))
            if context.result_algorithm_id.casefold() in {"vendor", "device_native", "vendor_native"}:
                return _unavailable(QCoreApplication.translate("CurrentResultsExportAdapter", "Device-native events are not a computed result"))
        elif kind is CurrentResultKind.SYNC:
            if (
                context.status.casefold() != "completed"
                or not context.result_id
                or not context.result_csv
                or not Path(context.result_csv).is_file()
            ):
                return _unavailable(QCoreApplication.translate("CurrentResultsExportAdapter", "The current sync mapping has not finished"))
        elif kind is CurrentResultKind.AOI:
            if context.status.casefold() in {"running", "saving", "finalizing"}:
                return _unavailable(QCoreApplication.translate("CurrentResultsExportAdapter", "The current AOI mapping is still running"))
            if not context.result_id or not context.result_version_id:
                return _unavailable(QCoreApplication.translate("CurrentResultsExportAdapter", "The current AOI mapping has no published review version"))
            if (
                context.review_head_version_id != context.result_version_id
                or context.review_published_version_id != context.result_version_id
                or context.review_unreviewed_count != 0
                or context.review_pending_count != 0
                or context.review_staged_count != 0
            ):
                return _unavailable(QCoreApplication.translate("CurrentResultsExportAdapter", "The current AOI review is not fully completed and published"))
        elif kind is CurrentResultKind.EPOCH:
            if (
                not context.result_id
                or context.status.casefold() != "finalized"
                or not _epoch_export_snapshot_ready(context)
                or context.draft_dirty
            ):
                return _unavailable(QCoreApplication.translate("CurrentResultsExportAdapter", "The current Epoch labels are not saved and finalised"))

        version = context.result_version_id or context.result_id
        now = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        # Name the file after the recording as the user sees it (the source
        # recording folder, e.g. 001_20261014_143858_790), not the internal id.
        stem = _safe_name(f"{self._recording_label(context)}_{kind.value}_{now}")
        return CurrentResultExportAvailability(
            True,
            CurrentResultExportSnapshot(context, version, stem),
        )

    def _recording_label(self, context: CurrentResultExportContext) -> str:
        try:
            detail = self._engine.get_recording_detail(
                GetRecordingRequest(
                    project_id=context.project_id, recording_id=context.recording_id
                )
            )
            label = str(getattr(detail, "participant_id", "") or "").strip()
        except Exception:
            label = ""
        return label or context.recording_id

    def validate(self, snapshot: CurrentResultExportSnapshot) -> None:
        """Re-resolve selected result identities before/after producing rows."""
        context = snapshot.context
        if context.kind in {CurrentResultKind.AOI, CurrentResultKind.EPOCH}:
            self._validate_analysis_source(context)
        if context.kind is CurrentResultKind.EVENT:
            run = self._engine.get_event_run(
                GetEventRunRequest(
                    project_id=context.project_id,
                    recording_id=context.recording_id,
                    event_run_id=context.result_id,
                )
            )
            if (
                str(run.status).casefold() != "completed"
                or str(run.algorithm_id).casefold() in {"vendor", "device_native", "vendor_native"}
                or run.event_run_id != context.result_id
            ):
                raise ValueError(QCoreApplication.translate("CurrentResultsExportAdapter", "The current event run has changed or cannot be exported"))
        elif context.kind is CurrentResultKind.SYNC:
            self._sync_manifest(snapshot)
        elif context.kind is CurrentResultKind.AOI:
            pointer = self._engine.get_published_mapping(
                context.project_id, context.recording_id
            )
            if (
                pointer is None
                or str(pointer.mapping_run_id) != context.result_id
                or str(pointer.version_id) != context.result_version_id
                or str(pointer.analysis_source_id or "original_scene")
                != context.analysis_source_id
            ):
                raise ValueError(QCoreApplication.translate("CurrentResultsExportAdapter", "The published AOI version or analysis source has changed; refresh the review and try again"))
            summary = self._review.get_review_session_summary(
                context.project_id,
                context.recording_id,
                context.result_id,
                context.analysis_source_id,
                context.result_version_id,
            )
            if (
                summary.head_version_id != context.result_version_id
                or summary.published_version_id != context.result_version_id
                or summary.unreviewed_fixations != 0
                or summary.pending_draft_count != 0
                or summary.staged_fixation_count != 0
            ):
                raise ValueError(QCoreApplication.translate("CurrentResultsExportAdapter", "The AOI review state has changed; an outdated version cannot be exported"))
        elif context.kind is CurrentResultKind.EPOCH:
            if not _epoch_export_snapshot_ready(context) or context.draft_dirty:
                raise ValueError(QCoreApplication.translate("CurrentResultsExportAdapter", "The Epoch draft has changed; save and finalise it first"))
            revision = self._engine.get_epoch_section_revision(
                _get_epoch_request(context)
            )
            if (
                str(revision.epoch_revision_id) != context.result_id
                or str(revision.status).casefold() != "finalized"
                or str(revision.analysis_source_id or "original_scene")
                != context.analysis_source_id
            ):
                raise ValueError(QCoreApplication.translate("CurrentResultsExportAdapter", "The finalised Epoch version or analysis source has changed"))
            self._validate_optional_aoi(context)

    def iter_rows(
        self,
        snapshot: CurrentResultExportSnapshot,
        cancellation: CancellationPort | None,
        progress,
    ) -> Iterable[Mapping[str, object]]:
        self.validate(snapshot)
        context = snapshot.context
        if context.kind is CurrentResultKind.EVENT and self._source_file(context, "eye_movement.csv"):
            yield from self._iter_event_source_rows(context, cancellation)
            return
        if context.kind is CurrentResultKind.SYNC:
            yield from self._iter_sync_rows(snapshot, cancellation)
            return
        if context.kind is CurrentResultKind.AOI and self._source_file(context, "eye_movement.csv"):
            yield from self._iter_aoi_source_rows(context, cancellation)
            return
        event_overlay = self._event_overlay(context) if context.kind is CurrentResultKind.EVENT else {}
        sync_overlay, width, height = (
            self._sync_overlay(snapshot)
            if context.kind is CurrentResultKind.SYNC
            else ({}, None, None)
        )
        if context.kind is CurrentResultKind.AOI:
            aoi_overlay = self._aoi_overlay(
                context,
                mapping_run_id=context.result_id,
                version_id=context.result_version_id,
                analysis_source_id=context.analysis_source_id,
            )
        elif context.kind is CurrentResultKind.EPOCH and context.aoi_mapping_run_id and context.aoi_version_id:
            aoi_overlay = self._aoi_overlay(
                context,
                mapping_run_id=context.aoi_mapping_run_id,
                version_id=context.aoi_version_id,
                analysis_source_id=context.aoi_analysis_source_id or context.analysis_source_id,
                optional=True,
            )
        else:
            aoi_overlay = {}
        epoch_sections = self._epoch_sections(context) if context.kind is CurrentResultKind.EPOCH else ()
        analysis_overlay = (
            self._analysis_source_overlay(context)
            if context.kind in {CurrentResultKind.AOI, CurrentResultKind.EPOCH}
            else {}
        )
        if width and height:
            snapshot = CurrentResultExportSnapshot(
                snapshot.context,
                snapshot.result_version_id,
                snapshot.file_stem,
                width,
                height,
            )

        samples_seen: set[int] = set()
        for batch in self._engine.iter_gaze_batches(
            context.project_id,
            context.recording_id,
            columns=None,
            batch_size=10000,
        ):
            if cancellation is not None and cancellation.is_cancel_requested():
                raise RuntimeError(QCoreApplication.translate("CurrentResultsExportAdapter", "Export cancelled by the user"))
            for source in batch.to_pylist():
                try:
                    sample_id = int(source["sample_id"])
                except (KeyError, TypeError, ValueError):
                    continue
                if sample_id in samples_seen:
                    raise ValueError(QCoreApplication.translate("CurrentResultsExportAdapter", "Duplicate canonical gaze sample_id: {sample_id}").format(sample_id=sample_id))
                samples_seen.add(sample_id)
                row = {
                    key: source.get(key)
                    for key in _SAMPLE_FIELDS
                    if key not in _VENDOR_FIELDS
                }
                row.update(
                    project_id=context.project_id,
                    recording_id=context.recording_id,
                    sample_id=sample_id,
                    utc_time_ns=source.get("utc_time_ns"),
                    utc_iso8601=source.get("utc_iso8601"),
                )
                if context.kind is CurrentResultKind.EVENT:
                    row.update(event_overlay.get(sample_id, {}))
                    row["event_run_id"] = context.result_id
                elif context.kind is CurrentResultKind.SYNC:
                    row.update(sync_overlay.get(sample_id, {}))
                    row["transfer_run_id"] = context.result_id
                    row["target_video_width_px"] = width
                    row["target_video_height_px"] = height
                elif context.kind in {CurrentResultKind.AOI, CurrentResultKind.EPOCH}:
                    row.update(aoi_overlay.get(sample_id, {}))
                    row["aoi_review_version_id"] = (
                        context.result_version_id
                        if context.kind is CurrentResultKind.AOI
                        else context.aoi_version_id
                    ) or None
                    action = analysis_overlay.get(sample_id, {})
                    row.update(action)
                    row["analysis_source_id"] = context.analysis_source_id
                    if context.kind is CurrentResultKind.EPOCH:
                        epoch_time = (
                            action.get("analysis_time_us")
                            if context.analysis_source_id != "original_scene"
                            else source.get("t_session_us")
                        )
                        epoch = _epoch_for_sample(epoch_sections, epoch_time)
                        row.update(
                            epoch_label=epoch[0] if epoch else None,
                            epoch_id=epoch[1] if epoch else None,
                            epoch_revision_id=context.result_id,
                        )
                yield row

    # ------------------------------------------------------------------
    # Page-specific layouts
    # ------------------------------------------------------------------
    def columns(self, snapshot: CurrentResultExportSnapshot) -> tuple[str, ...]:
        """Column layout for this export; empty means the generic table."""
        context = snapshot.context
        if context.kind is CurrentResultKind.SYNC:
            return SYNC_EXPORT_COLUMNS
        if context.kind in {CurrentResultKind.EVENT, CurrentResultKind.AOI}:
            path = self._source_file(context, "eye_movement.csv")
            if path is not None:
                with path.open("r", encoding="utf-8-sig", newline="") as handle:
                    header = tuple(next(csv.reader(handle), ()))
                if context.kind is CurrentResultKind.AOI:
                    header += (AOI_EXPORT_COLUMN,)
                return header
        return ()

    def _source_file(self, context: CurrentResultExportContext, name: str) -> Path | None:
        """Imported device file under recording/source, if this recording has one."""
        try:
            recording_path = getattr(self._engine, "recording_path", None)
            if recording_path is None:
                return None
            path = recording_path(context.project_id, context.recording_id) / "source" / name
        except Exception:
            return None
        return path if path.is_file() else None

    def _source_rows_by_canonical_sample(self, context: CurrentResultExportContext) -> dict[int, int]:
        """canonical sample_id -> 0-based data row in the device CSVs."""
        mapping: dict[int, int] = {}
        for batch in self._engine.iter_gaze_batches(
            context.project_id,
            context.recording_id,
            columns=["sample_id", "source_row_number"],
            batch_size=50000,
        ):
            for item in batch.to_pylist():
                sample_id = _integer(item.get("sample_id"))
                row = _integer(item.get("source_row_number"))
                if sample_id is not None and row is not None:
                    mapping[sample_id] = row
        return mapping

    def _scene_size(self, context: CurrentResultExportContext) -> tuple[float | None, float | None]:
        try:
            manifest_path = self._engine.recording_manifest_path(
                context.project_id, context.recording_id
            )
            payload = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
        except Exception:
            return None, None
        run = payload.get("import_run") or {}
        return (
            _number(run.get("scene_width_px")) or None,
            _number(run.get("scene_height_px")) or None,
        )

    def _iter_event_source_rows(
        self,
        context: CurrentResultExportContext,
        cancellation: CancellationPort | None,
        *,
        run_id: str | None = None,
        extra=None,
    ) -> Iterable[Mapping[str, object]]:
        """Rewrite the device's eye_movement.csv with the recomputed events.

        Identity and clock columns are copied verbatim, so the file keeps
        the device format and still joins 1:1 with the other device CSVs.
        Only the movement columns are replaced. Running values
        (fixation/saccade duration, saccade amplitude) grow sample by sample
        from the event onset, as in the device file.
        """
        movement_path = self._source_file(context, "eye_movement.csv")
        assert movement_path is not None
        run_id = context.result_id if run_id is None else run_id
        if not run_id:
            # Device (vendor-native) events: the device columns already are
            # the events, so keep every value and only append extra columns.
            sample_by_row = {
                row: sample
                for sample, row in self._source_rows_by_canonical_sample(context).items()
            }
            with movement_path.open("r", encoding="utf-8-sig", newline="") as handle:
                for row_index, source in enumerate(csv.DictReader(handle)):
                    if row_index % 5000 == 0 and cancellation is not None and cancellation.is_cancel_requested():
                        raise RuntimeError(QCoreApplication.translate("CurrentResultsExportAdapter", "Export cancelled by the user"))
                    row: dict[str, object] = dict(source)
                    if extra is not None:
                        row.update(extra(sample_by_row.get(row_index)))
                    yield row
            return
        run_dir = self._engine.event_run_dir(
            context.project_id, context.recording_id, run_id
        )
        labeled_path = run_dir / "gaze_samples_labeled.parquet"
        events_path = run_dir / "events.parquet"
        if not labeled_path.is_file() or not events_path.is_file():
            raise ValueError(QCoreApplication.translate("CurrentResultsExportAdapter", "The event run has no per-sample classification output"))
        labeled = {
            int(item["sample_id"]): item
            for item in self._engine.read_parquet_rows(
                labeled_path,
                columns=["sample_id", "t_session_us", "gaze_x_px", "gaze_y_px", "event_type"],
            )
        }
        events = {str(item["event_id"]): item for item in self._engine.read_parquet_rows(events_path)}
        membership_path = run_dir / "sample_membership.parquet"
        event_by_sample = (
            {
                int(item["sample_id"]): str(item["event_id"])
                for item in self._engine.read_parquet_rows(membership_path)
            }
            if membership_path.is_file()
            else {}
        )
        fixations = _csv_by_event(run_dir / "fixations.csv")
        row_by_sample = self._source_rows_by_canonical_sample(context)
        sample_by_row = {row: sample for sample, row in row_by_sample.items()}
        width, height = self._scene_size(context)

        # Device angular gaze (gaze.csv shares eye_movement.csv's row order).
        angular = _read_device_angles(self._source_file(context, "gaze.csv"))

        def device(row: int | None, key: str) -> float | None:
            if row is None or angular is None or row >= len(angular[key]):
                return None
            return angular[key][row]

        def norm_x(sample_id: int | None, row: int | None) -> float | None:
            value = device(row, "x_norm")
            if value is None and sample_id is not None and width:
                px = _number(labeled.get(sample_id, {}).get("gaze_x_px"))
                value = px / width if px is not None else None
            return value

        def norm_y(sample_id: int | None, row: int | None) -> float | None:
            value = device(row, "y_norm")
            if value is None and sample_id is not None and height:
                px = _number(labeled.get(sample_id, {}).get("gaze_y_px"))
                value = px / height if px is not None else None
            return value

        # Fixation-level means of the device angular gaze.
        fixation_angles: dict[str, tuple[float | None, float | None, float | None]] = {}
        if angular is not None:
            sums: dict[str, list[float]] = {}
            for sample_id, event_id in event_by_sample.items():
                if str(events.get(event_id, {}).get("event_type") or "").casefold() != "fixation":
                    continue
                row = row_by_sample.get(sample_id)
                acc = sums.setdefault(event_id, [0.0, 0, 0.0, 0, 0.0, 0])
                for slot, key in ((0, "az"), (2, "el"), (4, "depth")):
                    value = device(row, key)
                    if value is not None:
                        acc[slot] += value
                        acc[slot + 1] += 1
            fixation_angles = {
                event_id: tuple(
                    (acc[slot] / acc[slot + 1]) if acc[slot + 1] else None
                    for slot in (0, 2, 4)
                )
                for event_id, acc in sums.items()
            }

        movement_columns = (
            "movement_type_code", "movement_type",
            "fixation_duration_ms", "fixation_x_norm", "fixation_y_norm",
            "fixation_azimuth_deg", "fixation_elevation_deg", "fixation_depth_mm",
            "saccade_duration_ms", "saccade_start_x_norm", "saccade_start_y_norm",
            "saccade_current_x_norm", "saccade_current_y_norm",
            "saccade_start_azimuth_deg", "saccade_start_elevation_deg",
            "saccade_current_azimuth_deg", "saccade_current_elevation_deg",
            "saccade_amplitude_deg",
        )
        with movement_path.open("r", encoding="utf-8-sig", newline="") as handle:
            for row_index, source in enumerate(csv.DictReader(handle)):
                if row_index % 5000 == 0 and cancellation is not None and cancellation.is_cancel_requested():
                    raise RuntimeError(QCoreApplication.translate("CurrentResultsExportAdapter", "Export cancelled by the user"))
                row: dict[str, object] = dict(source)
                for key in movement_columns:
                    if key in row:
                        row[key] = None
                sample_id = sample_by_row.get(row_index)
                sample = labeled.get(sample_id, {}) if sample_id is not None else {}
                event_type = str(sample.get("event_type") or "").casefold()
                event_id = event_by_sample.get(sample_id) if sample_id is not None else None
                event = events.get(event_id or "", {})
                code = _EVENT_CODE.get(event_type, 0) if event_type else 0
                row["movement_type_code"] = code
                row["movement_type"] = event_type.upper() if code else "PENDING"
                now_us = _number(sample.get("t_session_us"))
                onset_us = _number(event.get("onset_us"))
                running_ms = (
                    _round((now_us - onset_us) / 1000.0)
                    if now_us is not None and onset_us is not None
                    else None
                )
                if event_type == "fixation":
                    fixation = fixations.get(event_id or "", {})
                    position_x = _number(fixation.get("position_x"))
                    position_y = _number(fixation.get("position_y"))
                    az, el, depth = fixation_angles.get(event_id or "", (None, None, None))
                    row.update(
                        fixation_duration_ms=running_ms,
                        fixation_x_norm=_round(position_x / width) if position_x is not None and width else None,
                        fixation_y_norm=_round(position_y / height) if position_y is not None and height else None,
                        fixation_azimuth_deg=_round(az),
                        fixation_elevation_deg=_round(el),
                        fixation_depth_mm=_round(depth),
                    )
                elif event_type == "saccade":
                    start_sample = _integer(event.get("start_sample_id"))
                    start_row = row_by_sample.get(start_sample) if start_sample is not None else None
                    start_az, start_el = device(start_row, "az"), device(start_row, "el")
                    current_az, current_el = device(row_index, "az"), device(row_index, "el")
                    row.update(
                        saccade_duration_ms=running_ms,
                        saccade_start_x_norm=_round(norm_x(start_sample, start_row)),
                        saccade_start_y_norm=_round(norm_y(start_sample, start_row)),
                        saccade_current_x_norm=_round(norm_x(sample_id, row_index)),
                        saccade_current_y_norm=_round(norm_y(sample_id, row_index)),
                        saccade_start_azimuth_deg=_round(start_az),
                        saccade_start_elevation_deg=_round(start_el),
                        saccade_current_azimuth_deg=_round(current_az),
                        saccade_current_elevation_deg=_round(current_el),
                        saccade_amplitude_deg=_round(
                            _angular_distance_deg(start_az, start_el, current_az, current_el)
                        ),
                    )
                if extra is not None:
                    row.update(extra(sample_id))
                yield row

    def _iter_aoi_source_rows(
        self,
        context: CurrentResultExportContext,
        cancellation: CancellationPort | None,
    ) -> Iterable[Mapping[str, object]]:
        """eye_movement.csv layout plus the reviewed AOI of each fixation sample.

        Event columns come from the same event run the reviewed fixations
        were taken from (device columns kept as-is for device fixations).
        """
        overlay, run_ids = self._aoi_overlay_with_runs(
            context,
            mapping_run_id=context.result_id,
            version_id=context.result_version_id,
            analysis_source_id=context.analysis_source_id,
        )
        if len(run_ids) > 1:
            raise ValueError(QCoreApplication.translate("CurrentResultsExportAdapter", "The AOI review spans several event runs and cannot be exported in the single-run event layout"))
        run_id = next(iter(run_ids), "")

        def aoi_column(sample_id: int | None) -> dict[str, object]:
            item = overlay.get(sample_id) if sample_id is not None else None
            label = (item.get("aoi_label") or item.get("aoi_id")) if item else None
            return {AOI_EXPORT_COLUMN: label}

        yield from self._iter_event_source_rows(
            context, cancellation, run_id=run_id, extra=aoi_column
        )

    def _iter_sync_rows(
        self,
        snapshot: CurrentResultExportSnapshot,
        cancellation: CancellationPort | None,
    ) -> Iterable[Mapping[str, object]]:
        """One row per gaze sample: device keys + external-camera gaze pixels."""
        context = snapshot.context
        raw_overlay, _width, _height = self._sync_overlay(snapshot)
        overlay = _classify_and_fill_sync(raw_overlay)
        identity_path = self._source_file(context, "eye_movement.csv") or self._source_file(
            context, "gaze.csv"
        )
        if identity_path is not None:
            sample_by_row = {
                row: sample
                for sample, row in self._source_rows_by_canonical_sample(context).items()
            }
            with identity_path.open("r", encoding="utf-8-sig", newline="") as handle:
                for row_index, source in enumerate(csv.DictReader(handle)):
                    if row_index % 5000 == 0 and cancellation is not None and cancellation.is_cancel_requested():
                        raise RuntimeError(QCoreApplication.translate("CurrentResultsExportAdapter", "Export cancelled by the user"))
                    sample_id = sample_by_row.get(row_index)
                    yield {
                        "record_name": source.get("record_name"),
                        "segment_id": source.get("segment_id"),
                        "sample_id": source.get("sample_id"),
                        "eye_timestamp_ns": source.get("eye_timestamp_ns")
                        or source.get("gaze_timestamp_ns"),
                        "utc_time_ns": source.get("utc_time_ns"),
                        "utc_iso8601": source.get("utc_iso8601"),
                        **_sync_values(overlay.get(sample_id) if sample_id is not None else None),
                    }
            return
        # No device CSV (other adapters): fall back to the canonical identity.
        label = self._recording_label(context)
        for batch in self._engine.iter_gaze_batches(
            context.project_id,
            context.recording_id,
            columns=None,
            batch_size=10000,
        ):
            if cancellation is not None and cancellation.is_cancel_requested():
                raise RuntimeError(QCoreApplication.translate("CurrentResultsExportAdapter", "Export cancelled by the user"))
            for source in batch.to_pylist():
                sample_id = _integer(source.get("sample_id"))
                yield {
                    "record_name": label,
                    "segment_id": source.get("segment_id"),
                    "sample_id": sample_id,
                    "eye_timestamp_ns": source.get("eye_timestamp_ns"),
                    "utc_time_ns": source.get("utc_time_ns"),
                    "utc_iso8601": source.get("utc_iso8601"),
                    **_sync_values(overlay.get(sample_id) if sample_id is not None else None),
                }

    def _event_overlay(
        self, context: CurrentResultExportContext
    ) -> dict[int, dict[str, object]]:
        run_dir = self._engine.event_run_dir(
            context.project_id, context.recording_id, context.result_id
        )
        labeled_path = run_dir / "gaze_samples_labeled.parquet"
        events_path = run_dir / "events.parquet"
        if not labeled_path.is_file() or not events_path.is_file():
            raise ValueError(QCoreApplication.translate("CurrentResultsExportAdapter", "The event run has no per-sample classification output"))
        labeled = self._engine.read_parquet_rows(
            labeled_path, columns=["sample_id", "event_type", "event_index"]
        )
        events = self._engine.read_parquet_rows(events_path)
        event_by_id = {str(item["event_id"]): item for item in events}
        fixation_by_event = _csv_by_event(run_dir / "fixations.csv")
        saccade_by_event = _csv_by_event(run_dir / "saccades.csv")
        membership_path = run_dir / "sample_membership.parquet"
        membership = self._engine.read_parquet_rows(membership_path) if membership_path.is_file() else ()
        event_id_by_sample = {int(item["sample_id"]): str(item["event_id"]) for item in membership}
        output: dict[int, dict[str, object]] = {}
        for item in labeled:
            sample_id = int(item["sample_id"])
            event_type = str(item.get("event_type") or "")
            event_id = event_id_by_sample.get(sample_id)
            event = event_by_id.get(event_id or "", {})
            row = {
                "event_id": event_id,
                "event_index": item.get("event_index"),
                "movement_type_code": _EVENT_CODE.get(event_type.casefold(), 0) if event_type else None,
                "movement_type": event_type or None,
                "event_onset_us": event.get("onset_us"),
                "event_offset_us": event.get("offset_us"),
                "event_duration_us": event.get("duration_us"),
                "event_confidence": event.get("confidence"),
            }
            if event_type.casefold() == "fixation":
                fixation = fixation_by_event.get(event_id or "", {})
                row.update(
                    fixation_duration_ms=_number(fixation.get("duration_ms")),
                    fixation_position_x_px=_number(fixation.get("position_x")),
                    fixation_position_y_px=_number(fixation.get("position_y")),
                )
            elif event_type.casefold() == "saccade":
                saccade = saccade_by_event.get(event_id or "", {})
                row.update(
                    saccade_duration_ms=_number(saccade.get("duration_ms")),
                    saccade_amplitude=_number(saccade.get("amplitude")),
                    saccade_amplitude_unit=saccade.get("amplitude_unit") or None,
                    saccade_peak_velocity=_number(saccade.get("peak_velocity")),
                    saccade_peak_velocity_unit=saccade.get("peak_velocity_unit") or None,
                )
            output[sample_id] = row
        return output

    def _sync_overlay(
        self, snapshot: CurrentResultExportSnapshot
    ) -> tuple[dict[int, dict[str, object]], int | None, int | None]:
        manifest, result_path = self._sync_manifest(snapshot)
        video = manifest.get("video") or {}
        width = _positive_int(video.get("width_px"))
        height = _positive_int(video.get("height_px"))
        if not width or not height:
            raise ValueError(QCoreApplication.translate("CurrentResultsExportAdapter", "The sync output has no target-video pixel size"))
        output: dict[int, dict[str, object]] = {}
        with result_path.open("r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            if "sample_id" not in (reader.fieldnames or ()):
                raise ValueError(QCoreApplication.translate("CurrentResultsExportAdapter", "The sync mapping output has no sample_id, so samples cannot be aligned"))
            for source in reader:
                if _truthy(source.get("is_synthetic")) or _truthy(source.get("display_only")) or _truthy(source.get("exclude_from_statistics")):
                    continue
                try:
                    sample_id = int(source.get("sample_id", ""))
                except (TypeError, ValueError):
                    continue
                if sample_id in output:
                    raise ValueError(QCoreApplication.translate("CurrentResultsExportAdapter", "Duplicate sync result sample_id: {sample_id}").format(sample_id=sample_id))
                output[sample_id] = {
                    "scene_time_sec": _number(source.get("scene_time_sec")),
                    "action_time_sec": _number(source.get("action_time_sec")),
                    "scene_frame_index_sync": _integer(source.get("scene_frame")),
                    "action_frame_index": _integer(source.get("action_frame")),
                    "image_x": _number(source.get("action_gaze_x")),
                    "image_y": _number(source.get("action_gaze_y")),
                    "mapping_valid": _truthy(source.get("valid")) and _truthy(source.get("gaze_valid")),
                    "mapping_confidence": _number(source.get("mapping_confidence")),
                    "mapping_status": (source.get("mapping_status") or "").strip() or None,
                    "mapping_reason": (source.get("mapping_reason") or "").strip(),
                    "event_type": (source.get("event_type") or "").strip().casefold(),
                    "t_session_us": _number(source.get("t_session_us")),
                    "gaze_valid": _truthy(source.get("gaze_valid")),
                }
        return output, width, height

    def _sync_manifest(
        self, snapshot: CurrentResultExportSnapshot
    ) -> tuple[dict, Path]:
        context = snapshot.context
        output_dir = Path(context.output_dir).expanduser().resolve()
        result_path = Path(context.result_csv).expanduser().resolve()
        manifest_path = output_dir / "manifest.json"
        if not manifest_path.is_file() or not result_path.is_file():
            raise ValueError(QCoreApplication.translate("CurrentResultsExportAdapter", "The sync result file no longer exists"))
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise ValueError(QCoreApplication.translate("CurrentResultsExportAdapter", "The sync result manifest cannot be read")) from error
        if (
            str(manifest.get("transfer_run_id") or "") != context.result_id
            or str(manifest.get("project_id") or "") != context.project_id
            or str(manifest.get("recording_id") or "") != context.recording_id
        ):
            raise ValueError(QCoreApplication.translate("CurrentResultsExportAdapter", "The sync run ID has changed"))
        status = str(manifest.get("status") or "").casefold()
        if status not in {"ready", "completed"}:
            raise ValueError(QCoreApplication.translate("CurrentResultsExportAdapter", "The sync output is not complete"))
        provenance = manifest.get("provenance") or {}
        if str(provenance.get("coordinate_space") or "").casefold() != "action_px":
            raise ValueError(QCoreApplication.translate("CurrentResultsExportAdapter", "The sync result is not in target-video pixel coordinates"))
        artifacts = manifest.get("artifacts") or {}
        listed = artifacts.get("gaze_transfer_results_csv") or artifacts.get("gaze_transfer_csv")
        if not listed:
            raise ValueError(QCoreApplication.translate("CurrentResultsExportAdapter", "The sync manifest does not list the per-sample mapping CSV"))
        listed_path = (output_dir / str(listed)).resolve()
        if listed_path != result_path or output_dir not in result_path.parents:
            raise ValueError(QCoreApplication.translate("CurrentResultsExportAdapter", "The sync CSV does not match the file listed in the manifest"))
        if Path(context.result_csv).expanduser().resolve() != result_path:
            raise ValueError(QCoreApplication.translate("CurrentResultsExportAdapter", "The sync result path has changed"))
        run_status_path = output_dir / "checkpoints" / "run_status.json"
        if not run_status_path.is_file():
            raise ValueError(QCoreApplication.translate("CurrentResultsExportAdapter", "The sync run status checkpoint is missing"))
        try:
            run_status = json.loads(run_status_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise ValueError(QCoreApplication.translate("CurrentResultsExportAdapter", "The sync run status cannot be read")) from error
        if str(run_status.get("status") or "").casefold() != "completed":
            raise ValueError(QCoreApplication.translate("CurrentResultsExportAdapter", "The sync run has not finished"))
        return manifest, result_path

    def _aoi_overlay(
        self,
        context: CurrentResultExportContext,
        *,
        mapping_run_id: str,
        version_id: str,
        analysis_source_id: str,
        optional: bool = False,
    ) -> dict[int, dict[str, object]]:
        if optional and not (mapping_run_id and version_id):
            return {}
        return self._aoi_overlay_with_runs(
            context,
            mapping_run_id=mapping_run_id,
            version_id=version_id,
            analysis_source_id=analysis_source_id,
        )[0]

    def _aoi_overlay_with_runs(
        self,
        context: CurrentResultExportContext,
        *,
        mapping_run_id: str,
        version_id: str,
        analysis_source_id: str,
    ) -> tuple[dict[int, dict[str, object]], set[str]]:
        pointer = self._engine.get_published_mapping(
            context.project_id, context.recording_id
        )
        if (
            pointer is None
            or str(pointer.mapping_run_id) != mapping_run_id
            or str(pointer.version_id) != version_id
            or str(pointer.analysis_source_id or "original_scene") != analysis_source_id
        ):
            raise ValueError(QCoreApplication.translate("CurrentResultsExportAdapter", "The published AOI version has changed"))
        fixations = self._review.get_review_fixations(
            context.project_id,
            context.recording_id,
            mapping_run_id,
            version_id,
        )
        names = {
            str(getattr(item, "aoi_id", "")): str(getattr(item, "name", "") or "")
            for item in self._engine.list_aois(context.project_id)
        }
        fixation_by_id = {str(item.fixation_id): item for item in fixations}
        run_ids = {str(item.event_run_id or "") for item in fixations}
        sample_event = self._sample_event_membership(
            context.project_id,
            context.recording_id,
            run_ids,
            analysis_source_id=analysis_source_id,
        )
        result: dict[int, dict[str, object]] = {}
        for sample_id, (event_run_id, event_id, event_type) in sample_event.items():
            if event_type.casefold() != "fixation":
                continue
            # Device fixations carry no event run: their id is the event id.
            fixation = fixation_by_id.get(
                f"{event_run_id}:{event_id}" if event_run_id else event_id
            )
            if fixation is None:
                continue
            aoi_id = str(fixation.effective_aoi_id or "")
            if not aoi_id:
                continue
            is_automatic = (
                str(fixation.effective_decision or "").upper() == "AUTO"
                and str(fixation.decision_source or "").upper().startswith("AUTO")
                and aoi_id == str(fixation.automatic_aoi_id or "")
            )
            result[sample_id] = {
                "aoi_id": aoi_id,
                "aoi_label": names.get(aoi_id, "") or None,
                "aoi_confidence": fixation.automatic_confidence if is_automatic else None,
            }
        return result, run_ids

    def _validate_optional_aoi(self, context: CurrentResultExportContext) -> None:
        if not context.aoi_mapping_run_id and not context.aoi_version_id:
            return
        if not context.aoi_mapping_run_id or not context.aoi_version_id:
            raise ValueError(QCoreApplication.translate("CurrentResultsExportAdapter", "The AOI publication linked to the Epoch snapshot is incomplete"))
        pointer = self._engine.get_published_mapping(
            context.project_id, context.recording_id
        )
        if (
            pointer is None
            or str(pointer.mapping_run_id) != context.aoi_mapping_run_id
            or str(pointer.version_id) != context.aoi_version_id
            or str(pointer.analysis_source_id or "original_scene")
            != (context.aoi_analysis_source_id or context.analysis_source_id)
        ):
            raise ValueError(QCoreApplication.translate("CurrentResultsExportAdapter", "The published AOI version linked to the Epoch labels has changed"))
        summary = self._review.get_review_session_summary(
            context.project_id,
            context.recording_id,
            context.aoi_mapping_run_id,
            context.aoi_analysis_source_id or context.analysis_source_id,
            context.aoi_version_id,
        )
        if (
            summary.head_version_id != context.aoi_version_id
            or summary.published_version_id != context.aoi_version_id
            or summary.unreviewed_fixations != 0
            or summary.pending_draft_count != 0
            or summary.staged_fixation_count != 0
        ):
            raise ValueError(QCoreApplication.translate("CurrentResultsExportAdapter", "The AOI review version linked to the Epoch labels has changed"))

    def _sample_event_membership(
        self,
        project_id: str,
        recording_id: str,
        run_ids: set[str],
        *,
        analysis_source_id: str = "original_scene",
    ) -> dict[int, tuple[str, str, str]]:
        result: dict[int, tuple[str, str, str]] = {}
        if analysis_source_id != "original_scene":
            source = self._engine.get_analysis_source(
                GetAnalysisSourceRequest(
                    project_id=project_id,
                    recording_id=recording_id,
                    source_id=analysis_source_id,
                )
            )
            path = source.artifact_paths.get("sample_membership_parquet")
            if not path or not Path(path).is_file():
                raise ValueError(QCoreApplication.translate("CurrentResultsExportAdapter", "The analysis source has no authoritative fixation-to-gaze-sample table"))
            event_provenance = (source.provenance or {}).get("event") or {}
            pinned_run_id = str(
                source.event_run_id
                or event_provenance.get("event_run_id")
                or (next(iter(run_ids)) if len(run_ids) == 1 else "")
            )
            # An empty id is legitimate only when every reviewed fixation is
            # a device (vendor-native) fixation, i.e. run_ids == {""}.
            if pinned_run_id not in run_ids:
                raise ValueError(QCoreApplication.translate("CurrentResultsExportAdapter", "The analysis source cannot prove which event run the reviewed fixations belong to"))
            for item in self._engine.read_parquet_rows(path):
                # The canonical V01 crosswalk schema intentionally contains
                # sample_id/event_id/event_type only. External source manifests
                # carry the immutable pinned run identity.
                run_id = str(item.get("event_run_id") or pinned_run_id)
                if run_id not in run_ids:
                    continue
                result[int(item["sample_id"])] = (
                    run_id,
                    str(item["event_id"]),
                    str(item["event_type"]),
                )
            return result
        for run_id in run_ids:
            directory = self._engine.event_run_dir(
                project_id, recording_id, run_id
            )
            path = directory / "sample_membership.parquet"
            if not path.is_file():
                continue
            for item in self._engine.read_parquet_rows(path):
                result[int(item["sample_id"])] = (
                    run_id,
                    str(item["event_id"]),
                    str(item["event_type"]),
                )
        return result

    def _epoch_sections(self, context: CurrentResultExportContext):
        revision = self._engine.get_epoch_section_revision(_get_epoch_request(context))
        if (
            str(revision.epoch_revision_id) != context.result_id
            or str(revision.status).casefold() != "finalized"
        ):
            raise ValueError(QCoreApplication.translate("CurrentResultsExportAdapter", "The finalised Epoch version has changed"))
        labels = {str(item.condition_id): str(item.display_name) for item in revision.conditions}
        sections = []
        for section in revision.sections:
            start = section.start_time_us
            end = section.end_time_exclusive_us
            if start is None or end is None or int(end) <= int(start):
                raise ValueError(QCoreApplication.translate("CurrentResultsExportAdapter", "An Epoch interval has no valid microsecond time bounds"))
            sections.append((int(start), int(end), labels.get(section.condition_id, ""), section.section_id))
        return tuple(sorted(sections, key=lambda item: (item[0], item[3])))

    def _analysis_source_overlay(
        self, context: CurrentResultExportContext
    ) -> dict[int, dict[str, object]]:
        if context.analysis_source_id == "original_scene":
            return {}
        rows = self._engine.gaze_transfer_rows(
            context.project_id,
            context.recording_id,
            context.analysis_source_id,
        )
        result: dict[int, dict[str, object]] = {}
        for source in rows:
            try:
                sample_id = int(source.get("sample_id"))
            except (TypeError, ValueError):
                continue
            if sample_id in result:
                raise ValueError(QCoreApplication.translate("CurrentResultsExportAdapter", "Duplicate analysis source sample_id: {sample_id}").format(sample_id=sample_id))
            action_time = _first_number(
                source, "action_time_us", "t_action_us", "timestamp_us", "action_timestamp_us"
            )
            if action_time is None and source.get("action_time_sec") not in (None, ""):
                seconds = _number(source.get("action_time_sec"))
                action_time = round(seconds * 1_000_000) if seconds is not None else None
            result[sample_id] = {
                "analysis_time_us": action_time,
                "analysis_frame_index": _first_integer(
                    source, "action_frame_index", "action_frame"
                ),
                "analysis_frame_time_us": _first_number(
                    source, "action_frame_timestamp_us", "action_timestamp_us"
                ),
                "analysis_coordinate_space": "action_px",
                "analysis_gaze_x_px": _first_number(
                    source, "action_gaze_x_px", "action_gaze_x", "gaze_x_px", "gaze_x"
                ),
                "analysis_gaze_y_px": _first_number(
                    source, "action_gaze_y_px", "action_gaze_y", "gaze_y_px", "gaze_y"
                ),
            }
        return result

    def _validate_analysis_source(self, context: CurrentResultExportContext) -> None:
        if context.analysis_source_id == "original_scene":
            return
        source = self._engine.get_analysis_source(
            GetAnalysisSourceRequest(
                project_id=context.project_id,
                recording_id=context.recording_id,
                source_id=context.analysis_source_id,
            )
        )
        if (
            str(source.project_id) != context.project_id
            or str(source.recording_id) != context.recording_id
            or str(source.source_id) != context.analysis_source_id
            or str(source.kind) != "synced_external"
            or not bool(source.available)
        ):
            raise ValueError(QCoreApplication.translate("CurrentResultsExportAdapter", "The current analysis source is missing, unavailable or has changed"))


def _epoch_for_sample(sections, time_us):
    if time_us is None:
        return None
    try:
        timestamp = int(time_us)
    except (TypeError, ValueError):
        return None
    matches = [section for section in sections if section[0] <= timestamp < section[1]]
    if not matches:
        return None
    # Intervals of different factors may overlap (e.g. a frame-labelled task
    # phase inside a GPS road zone); such a sample carries every label.
    return "; ".join(item[2] for item in matches), "; ".join(item[3] for item in matches)


def _get_epoch_request(context: CurrentResultExportContext):
    from headgaze_v01.api.contracts import GetEpochSectionRevisionRequest

    return GetEpochSectionRevisionRequest(
        project_id=context.project_id,
        recording_id=context.recording_id,
        epoch_revision_id=context.result_id,
        analysis_source_id=context.analysis_source_id,
    )


def _unavailable(reason: str) -> CurrentResultExportAvailability:
    return CurrentResultExportAvailability(False, reason=reason)


def _epoch_export_snapshot_ready(context: CurrentResultExportContext) -> bool:
    state = context.save_state.casefold()
    if state == "saved":
        return True
    # Restored immutable FINALIZED sections can legitimately arrive with the
    # controller's transient save state still IDLE. The application only
    # sets this flag after the source/revision identity has been verified.
    return state == "idle" and context.revision_context_ready


def _round(value: float | None, digits: int = 6) -> float | None:
    return None if value is None else round(float(value), digits)


def _angular_distance_deg(
    az1: float | None, el1: float | None, az2: float | None, el2: float | None
) -> float | None:
    """Great-circle angle between two (azimuth, elevation) gaze directions."""
    if None in (az1, el1, az2, el2):
        return None
    a1, e1, a2, e2 = (math.radians(v) for v in (az1, el1, az2, el2))
    cosine = (
        math.cos(e1) * math.cos(e2) * math.cos(a1 - a2)
        + math.sin(e1) * math.sin(e2)
    )
    return math.degrees(math.acos(max(-1.0, min(1.0, cosine))))


def _read_device_angles(path: Path | None) -> dict[str, list[float | None]] | None:
    """Per-row binocular angles/normalized position from the device gaze.csv."""
    if path is None:
        return None
    keys = {
        "az": "binocular_azimuth_deg",
        "el": "binocular_elevation_deg",
        "depth": "depth_mm",
        "x_norm": "scene_x_normalized",
        "y_norm": "scene_y_normalized",
    }
    output: dict[str, list[float | None]] = {key: [] for key in keys}
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if not set(keys.values()) & set(reader.fieldnames or ()):
            return None
        for source in reader:
            for key, column in keys.items():
                output[key].append(_number(source.get(column)))
    return output


# Sync export status codes (one letter each):
#   C  computed by a transform within its control support
#   E  extrapolated: affine applied outside its control support / bounds
#   T  filled from temporally neighbouring transforms (usable)
#   R  needs manual review (frame/motion quality gate, low confidence)
#   B  blink: no device gaze; interpolated from the nearest mapped points
#   I  invalid device gaze: interpolated from the nearest mapped points
#   F  mapping failed for a valid sample: interpolated likewise
# B/I/F rows have empty coordinates when no mapped point lies on both sides
# within SYNC_FILL_MAX_GAP_US.
SYNC_FILL_MAX_GAP_US = 500_000
_EXTRAPOLATION_MARKERS = (
    "outside_control_support",
    "outside_scene_bounds",
    "outside_action_bounds",
)


def _sync_status_code(values: Mapping[str, object]) -> str:
    status = str(values.get("mapping_status") or "").upper()
    reason = str(values.get("mapping_reason") or "").casefold()
    if status == "MAPPED":
        return "E" if any(marker in reason for marker in _EXTRAPOLATION_MARKERS) else "C"
    if status == "MANUAL_REVIEW_REQUIRED":
        return "T" if reason.startswith("temporal_neighbor") else "R"
    if values.get("event_type") == "blink" or "event_type_excluded" in reason:
        return "B"
    if "invalid_gaze" in reason or not values.get("gaze_valid", True):
        return "I"
    return "F"


def _classify_and_fill_sync(
    overlay: Mapping[int, Mapping[str, object]],
) -> dict[int, dict[str, object]]:
    """Per-sample frame, gaze x/y and short status; fill B/I/F gaps in time."""
    output: dict[int, dict[str, object]] = {}
    for sample_id, values in overlay.items():
        code = _sync_status_code(values)
        has_xy = code in {"C", "E", "T", "R"} and values.get("image_x") is not None
        output[sample_id] = {
            "frame": values.get("action_frame_index"),
            "gaze_x": values.get("image_x") if has_xy else None,
            "gaze_y": values.get("image_y") if has_xy else None,
            "mapping_status": code,
            "_t": _number(values.get("t_session_us")),
        }
    timed = sorted(
        (item["_t"], sample_id) for sample_id, item in output.items() if item["_t"] is not None
    )
    previous: dict[int, tuple[float, float, float] | None] = {}
    anchor = None
    for t, sample_id in timed:
        item = output[sample_id]
        if item["gaze_x"] is not None:
            anchor = (t, float(item["gaze_x"]), float(item["gaze_y"]))
        else:
            previous[sample_id] = anchor
    anchor = None
    for t, sample_id in reversed(timed):
        item = output[sample_id]
        if item["gaze_x"] is not None:
            anchor = (t, float(item["gaze_x"]), float(item["gaze_y"]))
            continue
        before, after = previous.get(sample_id), anchor
        if before is None or after is None or after[0] - before[0] > SYNC_FILL_MAX_GAP_US:
            continue
        span = after[0] - before[0]
        weight = (t - before[0]) / span if span > 0 else 0.0
        item["gaze_x"] = before[1] + (after[1] - before[1]) * weight
        item["gaze_y"] = before[2] + (after[2] - before[2]) * weight
    for item in output.values():
        item.pop("_t", None)
        code = item["mapping_status"]
        if code in _GAP_LABELS:
            filled = item["gaze_x"] is not None
            item["mapping_status"] = f"{'inferred' if filled else 'missing'}_{_GAP_LABELS[code]}"
        else:
            item["mapping_status"] = _MAPPED_LABELS[code]
    return output


# Readable labels written to the CSV. mapped_good needs no attention;
# inferred_* rows were interpolated from neighbouring mapped points;
# missing_* rows have no coordinates (gap longer than SYNC_FILL_MAX_GAP_US).
_MAPPED_LABELS = {
    "C": "mapped_good",
    "E": "mapped_extrapolated",
    "T": "mapped_inferred",
    "R": "needs_review",
}
_GAP_LABELS = {"B": "blink", "I": "invalid_gaze", "F": "mapping_failed"}


def _sync_values(values: Mapping[str, object] | None) -> dict[str, object]:
    """Row fields for one sample from the classified/filled sync overlay."""
    values = values or {}
    return {
        "frame": values.get("frame"),
        "gaze_x": values.get("gaze_x"),
        "gaze_y": values.get("gaze_y"),
        "mapping_status": values.get("mapping_status"),
    }


def _safe_name(value: str) -> str:
    return "".join(char if char.isalnum() or char in "-_." else "_" for char in value)


def _number(value: object) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number and abs(number) != float("inf") else None


def _integer(value: object) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _positive_int(value: object) -> int | None:
    result = _integer(value)
    return result if result is not None and result > 0 else None


def _truthy(value: object) -> bool:
    return str(value or "").strip().casefold() in {"1", "true", "yes", "y"}


def _csv_by_event(path: Path) -> dict[str, dict[str, str]]:
    if not path.is_file():
        return {}
    output: dict[str, dict[str, str]] = {}
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            event_id = str(row.get("event_id") or "")
            if event_id:
                output[event_id] = row
    return output


def _first_number(row: Mapping[str, object], *keys: str) -> float | None:
    for key in keys:
        value = _number(row.get(key))
        if value is not None:
            return value
    return None


def _first_integer(row: Mapping[str, object], *keys: str) -> int | None:
    for key in keys:
        value = _integer(row.get(key))
        if value is not None:
            return value
    return None
