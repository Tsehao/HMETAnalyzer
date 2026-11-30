"""Atomic single-CSV export for the currently selected analysis snapshot."""

from __future__ import annotations

import csv
import os
from pathlib import Path
import tempfile
from typing import Iterable, Mapping, Protocol

from hmet_analyzer.application.dto.common import ProgressView
from hmet_analyzer.application.dto.current_results_export import (
    CurrentResultExportAvailability,
    CurrentResultExportContext,
    CurrentResultExportReceipt,
    CurrentResultExportSnapshot,
    CurrentResultKind,
)
from hmet_analyzer.application.ports.cancellation_port import CancellationPort
from PySide6.QtCore import QCoreApplication


BASE_COLUMNS = (
    "project_id",
    "recording_id",
    "segment_id",
    "sample_id",
    "source_row_number",
    "source_timestamp_ms",
    "eye_frame_id",
    "eye_timestamp_ns",
    "host_monotonic_ns",
    "utc_time_ns",
    "utc_iso8601",
    "t_session_us",
    "timestamp_occurrence",
    "scene_frame_index",
    "scene_frame_timestamp_ms",
    "scene_frame_time_us",
    "frame_mapping_method",
    "gaze_valid",
    "gaze_x_px",
    "gaze_y_px",
    "gaze_in_bounds",
    "coordinate_space",
    "left_pupil_size_mm",
    "right_pupil_size_mm",
)

KIND_COLUMNS = {
    CurrentResultKind.EVENT: (
        "event_run_id",
        "event_id",
        "event_index",
        "movement_type_code",
        "movement_type",
        "event_onset_us",
        "event_offset_us",
        "event_duration_us",
        "event_confidence",
        # AIS eye_movement.csv-compatible columns. Values that the selected
        # detector does not publish remain empty rather than being inferred.
        "fixation_duration_ms",
        "fixation_x_norm",
        "fixation_y_norm",
        "fixation_azimuth_deg",
        "fixation_elevation_deg",
        "fixation_depth_mm",
        "fixation_position_x_px",
        "fixation_position_y_px",
        "saccade_duration_ms",
        "saccade_start_x_norm",
        "saccade_start_y_norm",
        "saccade_current_x_norm",
        "saccade_current_y_norm",
        "saccade_start_azimuth_deg",
        "saccade_start_elevation_deg",
        "saccade_current_azimuth_deg",
        "saccade_current_elevation_deg",
        "saccade_amplitude_deg",
        "saccade_amplitude",
        "saccade_amplitude_unit",
        "saccade_peak_velocity",
        "saccade_peak_velocity_unit",
        "saccade_start_x_px",
        "saccade_start_y_px",
        "saccade_current_x_px",
        "saccade_current_y_px",
    ),
    CurrentResultKind.SYNC: (
        "transfer_run_id",
        "scene_time_sec",
        "action_time_sec",
        "scene_frame_index_sync",
        "action_frame_index",
        "image_x",
        "image_y",
        "target_video_width_px",
        "target_video_height_px",
        "mapping_valid",
        "mapping_confidence",
        "analysis_source_id",
        "analysis_time_us",
        "analysis_frame_index",
        "analysis_frame_time_us",
        "analysis_coordinate_space",
        "analysis_gaze_x_px",
        "analysis_gaze_y_px",
    ),
    CurrentResultKind.AOI: (
        "aoi_id",
        "aoi_label",
        "aoi_confidence",
        "aoi_review_version_id",
        "analysis_source_id",
        "analysis_time_us",
        "analysis_frame_index",
        "analysis_frame_time_us",
        "analysis_coordinate_space",
        "analysis_gaze_x_px",
        "analysis_gaze_y_px",
    ),
    CurrentResultKind.EPOCH: (
        "aoi_id",
        "aoi_label",
        "aoi_confidence",
        "aoi_review_version_id",
        "epoch_label",
        "epoch_id",
        "epoch_revision_id",
        "analysis_source_id",
        "analysis_time_us",
        "analysis_frame_index",
        "analysis_frame_time_us",
        "analysis_coordinate_space",
        "analysis_gaze_x_px",
        "analysis_gaze_y_px",
    ),
}


# Sync export: one row per gaze sample, keyed by the device's own
# record_name/segment_id/sample_id/eye_timestamp_ns so it joins 1:1 with
# eye_movement.csv. gaze_x/gaze_y are pixels in the external camera video.
SYNC_EXPORT_COLUMNS = (
    "record_name",
    "segment_id",
    "sample_id",
    "eye_timestamp_ns",
    "utc_time_ns",
    "utc_iso8601",
    "frame",
    "gaze_x",
    "gaze_y",
    "mapping_status",
)


# AOI export: the device eye_movement.csv layout plus this one column naming
# the reviewed AOI of each fixation sample (empty elsewhere).
AOI_EXPORT_COLUMN = "fixation_aoi"


class CurrentResultsExportBackend(Protocol):
    """V01-facing data boundary used by the atomic file writer."""

    def inspect(
        self, context: CurrentResultExportContext
    ) -> CurrentResultExportAvailability: ...

    def validate(self, snapshot: CurrentResultExportSnapshot) -> None: ...

    def iter_rows(
        self,
        snapshot: CurrentResultExportSnapshot,
        cancellation: CancellationPort | None,
        progress,
    ) -> Iterable[Mapping[str, object]]: ...


class CurrentResultsExportCancelled(RuntimeError):
    """Raised when the user cancels a current-result export."""


class CurrentResultsExportService:
    """Keep CSV lifecycle policy independent of V01 artifact details."""

    def __init__(self, backend: CurrentResultsExportBackend) -> None:
        self._backend = backend

    def inspect(
        self, context: CurrentResultExportContext
    ) -> CurrentResultExportAvailability:
        try:
            return self._backend.inspect(context)
        except Exception as error:
            return CurrentResultExportAvailability(
                False, reason=str(error) or QCoreApplication.translate("CurrentResultsExportBackend", "Current results unavailable")
            )

    def export(
        self,
        snapshot: CurrentResultExportSnapshot,
        output_path: str | Path,
        *,
        overwrite_confirmed: bool = False,
        cancellation: CancellationPort | None = None,
        progress=None,
    ) -> CurrentResultExportReceipt:
        target = Path(output_path).expanduser().resolve()
        if target.suffix.casefold() != ".csv":
            raise ValueError(QCoreApplication.translate("CurrentResultsExportBackend", "The export file must use the .csv extension"))
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists() and not overwrite_confirmed:
            raise FileExistsError(QCoreApplication.translate("CurrentResultsExportBackend", "The file already exists; overwriting needs confirmation: {target}").format(target=target))

        self._backend.validate(snapshot)
        # A backend may publish a page-specific layout (e.g. the device's own
        # eye_movement.csv header); otherwise use the generic per-sample table.
        columns_for = getattr(self._backend, "columns", None)
        columns = tuple(columns_for(snapshot)) if callable(columns_for) else ()
        if not columns:
            columns = BASE_COLUMNS + KIND_COLUMNS[snapshot.context.kind]
        temporary_path: Path | None = None
        row_count = 0
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8-sig",
                newline="",
                dir=target.parent,
                prefix=f".{target.name}.",
                suffix=".partial",
                delete=False,
            ) as handle:
                temporary_path = Path(handle.name)
                writer = csv.DictWriter(
                    handle,
                    fieldnames=columns,
                    extrasaction="ignore",
                    restval="",
                )
                writer.writeheader()
                for row in self._backend.iter_rows(snapshot, cancellation, progress):
                    if cancellation is not None and cancellation.is_cancel_requested():
                        raise CurrentResultsExportCancelled(QCoreApplication.translate("CurrentResultsExportBackend", "Export cancelled by the user"))
                    writer.writerow({key: _csv_value(value) for key, value in row.items()})
                    row_count += 1
                    if progress is not None and row_count % 5000 == 0:
                        progress(
                            ProgressView(
                                task_id="current_results_export",
                                stage=QCoreApplication.translate("CurrentResultsExportBackend", "Writing CSV"),
                                completed=row_count,
                                total=None,
                                percent=0.0,
                                message=QCoreApplication.translate("CurrentResultsExportBackend", "Wrote {row_count:,} rows").format(row_count=row_count),
                            )
                        )
                if cancellation is not None and cancellation.is_cancel_requested():
                    raise CurrentResultsExportCancelled(QCoreApplication.translate("CurrentResultsExportBackend", "Export cancelled by the user"))
                self._backend.validate(snapshot)
                handle.flush()
                os.fsync(handle.fileno())

            if target.exists() and not overwrite_confirmed:
                raise FileExistsError(QCoreApplication.translate("CurrentResultsExportBackend", "The file already exists; overwriting needs confirmation: {target}").format(target=target))
            os.replace(temporary_path, target)
            temporary_path = None
        finally:
            if temporary_path is not None:
                try:
                    temporary_path.unlink(missing_ok=True)
                except OSError:
                    pass

        if progress is not None:
            progress(
                ProgressView(
                    task_id="current_results_export",
                    stage=QCoreApplication.translate("CurrentResultsExportBackend", "Done"),
                    completed=row_count,
                    total=row_count,
                    percent=100.0,
                    message=QCoreApplication.translate("CurrentResultsExportBackend", "Exported {row_count:,} rows").format(row_count=row_count),
                )
            )
        return CurrentResultExportReceipt(
            output_path=str(target),
            row_count=row_count,
            result_kind=snapshot.context.kind,
            result_version_id=snapshot.result_version_id,
        )


def _csv_value(value: object) -> object:
    if value is None:
        return ""
    if isinstance(value, float):
        if not (value == value and abs(value) != float("inf")):
            return ""
    return value
