from __future__ import annotations

import csv
import logging
from pathlib import Path
from typing import Any, Optional
import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

from headgaze_v01.api.errors import HeadGazeError, ErrorCode
from headgaze_v01.application.jobs import CancellationToken, ProgressSink
from headgaze_v01.conversion.ais_frame_resolver import AisFrameResolver
from headgaze_v01.conversion.frame_mapper import build_frame_timeline, map_gaze_timestamps_to_frames
from headgaze_v01.conversion.gaze_field_reader import (
    GazeFieldReader,
    NormalizedGazeSample,
    SolGlassesFieldReader,
)
from headgaze_v01.conversion.time_normalizer import batch_to_session_us
from headgaze_v01.conversion.vendor_sample_join import (
    VendorGazeSample,
    build_vendor_gaze_lookup,
)
from headgaze_v01.domain.gaze_schema import (
    AIS_BLINK_MAX_SAMPLE_GAP_NS,
    AIS_BLINK_POLICY_VERSION,
    GAZE_SCHEMA_VERSION,
    assert_gaze_schema_compatible,
    build_ais_gaze_extension_fields,
    build_gaze_samples_schema,
)

_DEFAULT_SCENE_WIDTH = 1328
_DEFAULT_SCENE_HEIGHT = 1200
_log = logging.getLogger(__name__)

class GazeConverter:
    def __init__(self, chunk_size: int = 50000) -> None:
        self.chunk_size = chunk_size

    def convert_to_parquet(
        self,
        recording_id: str,
        participant_label: str,
        source_dir: Path,
        output_parquet_path: Path,
        scene_width: int = _DEFAULT_SCENE_WIDTH,
        scene_height: int = _DEFAULT_SCENE_HEIGHT,
        adapter_id: str = "sol_glasses",
        adapter_version: str = "1.0.0",
        source_manifest_sha256: str = "",
        dimension_source: str = "unknown",
        bounds_verified: bool = True,
        cancellation: Optional[CancellationToken] = None,
        progress_sink: Optional[ProgressSink] = None,
        gaze_source_file: str = "gaze_data.csv",
        video_timestamp_file: str = "video_timestamp.csv",
        field_reader: Optional[GazeFieldReader] = None,
    ) -> int:
        """
        Convert raw device gaze CSV files to gaze_samples.parquet using streaming
        ParquetWriter (no full in-memory accumulation). Adds required file-level
        metadata per §6.5: scene_width_px, scene_height_px, adapter_id,
        adapter_version, source_manifest_sha256.

        The row-level field extraction is delegated to a GazeFieldReader so
        device adapters other than Sol Glasses can feed the same internal
        schema.
        """
        reader_impl = field_reader or SolGlassesFieldReader()
        gaze_csv_path = source_dir / gaze_source_file
        video_csv_path = source_dir / video_timestamp_file
        raw_vendor_csv_path = source_dir / "rawGazeDataOnScene.csv"

        if not gaze_csv_path.exists():
            raise HeadGazeError(ErrorCode.SOURCE_NOT_FOUND, f"{gaze_source_file} missing at '{gaze_csv_path}'")
        if not video_csv_path.exists():
            raise HeadGazeError(ErrorCode.SOURCE_NOT_FOUND, f"{video_timestamp_file} missing at '{video_csv_path}'")

        # Build Frame Timeline
        timeline = build_frame_timeline(video_csv_path)
        ais_frame_resolver = (
            AisFrameResolver(source_dir, timeline) if adapter_id == "ais_class4" else None
        )

        # Build Vendor Lookup Table (only for readers relying on the
        # rawGazeDataOnScene.csv join; self-contained readers fill the
        # vendor fields per row themselves)
        if reader_impl.vendor_enabled and not reader_impl.provides_vendor_fields:
            vendor_lookup = build_vendor_gaze_lookup(
                raw_vendor_csv_path if raw_vendor_csv_path.exists() else None,
                gaze_csv_path=gaze_csv_path if gaze_csv_path.exists() else None,
            )
        else:
            vendor_lookup = {}

        # Build schema with enriched file-level metadata (§6.5)
        base_schema = build_gaze_samples_schema()
        assert_gaze_schema_compatible(base_schema)
        file_metadata: dict[bytes, bytes] = dict(base_schema.metadata or {})
        file_metadata.update({
            b"scene_width_px": str(scene_width).encode("utf-8"),
            b"scene_height_px": str(scene_height).encode("utf-8"),
            b"adapter_id": adapter_id.encode("utf-8"),
            b"adapter_version": adapter_version.encode("utf-8"),
            b"created_by_version": GAZE_SCHEMA_VERSION.encode("utf-8"),
            b"source_manifest_sha256": source_manifest_sha256.encode("utf-8"),
            b"dimension_source": dimension_source.encode("utf-8"),
            b"bounds_verified": ("true" if bounds_verified else "false").encode("utf-8"),
        })
        if ais_frame_resolver is not None:
            try:
                with gaze_csv_path.open(
                    "r", encoding="utf-8-sig", newline=""
                ) as source_file:
                    source_header = next(csv.reader(source_file), [])
            except OSError:
                source_header = []
            source_timestamp_column = (
                "gaze_timestamp_ns"
                if "gaze_timestamp_ns" in source_header
                else "eye_timestamp_ns"
                if "eye_timestamp_ns" in source_header
                else "unknown"
            )
            file_metadata[b"frame_mapping_residual_reference"] = (
                b"AIS recorder link: scene_link_delta_ns/1000 when supplied; "
                b"otherwise scene_timestamp_ns_sdk-scene_timestamp_ns in us; "
                b"timestamp fallback: source_timestamp_ms-scene_frame_timestamp_ms in us"
            )
            file_metadata[b"source_timestamp_ns_column"] = (
                source_timestamp_column.encode("utf-8")
            )
            file_metadata[b"source_time_semantics"] = (
                b"gaze_timestamp_ns is the gaze sample capture clock; "
                b"eye_timestamp_ns is the supported legacy alias; "
                b"nearest_eye_timestamp_ns is eye-frame association only"
            )
            file_metadata[b"source_timestamp_ms_precision"] = (
                f"floor({source_timestamp_column}/1000000); retained for legacy frame association".encode("utf-8")
            )
            file_metadata[b"t_session_us_precision"] = (
                f"({source_timestamp_column}-scene_frame_0_ms*1000000)//1000; "
                "integer floor to microseconds, sub-microsecond remainder discarded"
            ).encode("utf-8")
        # Vendor kinematics units.  Readers that derive native amplitude /
        # velocity series declare their units; they are annotated as schema
        # metadata (never overriding existing keys) so downstream consumers
        # can label the raw values without extra canonical columns.
        amplitude_unit = getattr(reader_impl, "VENDOR_AMPLITUDE_UNIT", None)
        velocity_unit = getattr(reader_impl, "VENDOR_VELOCITY_UNIT", None)
        if amplitude_unit:
            file_metadata.setdefault(
                b"vendor_amplitude_unit", str(amplitude_unit).encode("utf-8")
            )
        if velocity_unit:
            file_metadata.setdefault(
                b"vendor_velocity_unit", str(velocity_unit).encode("utf-8")
            )
        ais_extension_fields = (
            build_ais_gaze_extension_fields() if adapter_id == "ais_class4" else ()
        )
        if ais_extension_fields:
            file_metadata.update(
                {
                    b"ais_blink_policy_version": AIS_BLINK_POLICY_VERSION.encode("utf-8"),
                    b"ais_blink_max_sample_gap_ns": str(
                        AIS_BLINK_MAX_SAMPLE_GAP_NS
                    ).encode("ascii"),
                    b"ais_blink_candidate_rule": (
                        b"either eye closed while that eye validity flag is true; "
                        b"explicit blink-event flags remain eligible without eye validity fields"
                    ),
                    b"ais_blink_run_continuity": (
                        b"same segment, sequential sample IDs, and positive timestamp gap "
                        b"no greater than ais_blink_max_sample_gap_ns"
                    ),
                }
            )
        schema = pa.schema(
            [*base_schema, *ais_extension_fields], metadata=file_metadata
        )
        assert_gaze_schema_compatible(schema)

        dict_type = pa.dictionary(pa.int8(), pa.string())
        sample_id_counter = 0
        occurrence_counts: dict[int, int] = {}
        total_rows_written = 0

        output_parquet_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = output_parquet_path.with_suffix(".tmp.parquet")

        try:
            with pq.ParquetWriter(tmp_path, schema=schema, compression="snappy") as writer:
                with open(gaze_csv_path, "r", encoding="utf-8") as f:
                    reader = csv.DictReader(f)
                    chunk_rows: list[dict[str, str]] = []

                    for row in reader:
                        if cancellation and cancellation.is_cancelled():
                            raise HeadGazeError(ErrorCode.JOB_CANCELLED, "Gaze conversion cancelled")

                        chunk_rows.append(row)
                        if len(chunk_rows) >= self.chunk_size:
                            batch, sample_id_counter = self._process_chunk(
                                chunk_rows,
                                sample_id_counter,
                                occurrence_counts,
                                recording_id,
                                participant_label,
                                timeline,
                                vendor_lookup,
                                reader_impl,
                                ais_frame_resolver,
                                scene_width,
                                scene_height,
                                schema,
                                dict_type,
                            )
                            writer.write_batch(batch)
                            total_rows_written += len(batch)
                            chunk_rows.clear()

                            if progress_sink:
                                progress_sink.emit(
                                    stage="convert",
                                    completed_units=total_rows_written,
                                    total_units=None,
                                    unit="rows",
                                    percent=min(90.0, 55.0 + (total_rows_written / 250000) * 35.0),
                                    message_code="CONVERSION_PROGRESS",
                                    message_params={"rows": total_rows_written},
                                )

                    if chunk_rows:
                        batch, sample_id_counter = self._process_chunk(
                            chunk_rows,
                            sample_id_counter,
                            occurrence_counts,
                            recording_id,
                            participant_label,
                            timeline,
                            vendor_lookup,
                            reader_impl,
                            ais_frame_resolver,
                            scene_width,
                            scene_height,
                            schema,
                            dict_type,
                        )
                        writer.write_batch(batch)
                        total_rows_written += len(batch)

        except HeadGazeError:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
            raise
        except Exception as e:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
            raise HeadGazeError(
                ErrorCode.SOURCE_NOT_READABLE,
                f"Failed converting {gaze_source_file} to Parquet: {e}",
            ) from e

        if total_rows_written == 0:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
            raise HeadGazeError(ErrorCode.SOURCE_SCHEMA_UNSUPPORTED, f"{gaze_source_file} has 0 rows")

        tmp_path.replace(output_parquet_path)
        if ais_frame_resolver and ais_frame_resolver.unmapped_reasons:
            _log.warning(
                "AIS gaze rows left unmapped by source association checks: %s",
                dict(sorted(ais_frame_resolver.unmapped_reasons.items())),
            )
        return total_rows_written

    def _process_chunk(
        self,
        rows: list[dict[str, str]],
        start_sample_id: int,
        occurrence_counts: dict[int, int],
        recording_id: str,
        participant_label: str,
        timeline: Any,
        vendor_lookup: dict[tuple[int, int], VendorGazeSample],
        reader_impl: GazeFieldReader,
        ais_frame_resolver: Optional[AisFrameResolver],
        scene_width: int,
        scene_height: int,
        schema: pa.Schema,
        dict_type: pa.DataType,
    ) -> tuple[pa.RecordBatch, int]:
        n = len(rows)
        sample_ids = np.arange(start_sample_id, start_sample_id + n, dtype=np.int64)
        source_row_numbers = np.arange(start_sample_id, start_sample_id + n, dtype=np.int64)

        source_ts_ms_arr = np.zeros(n, dtype=np.int64)
        occurrences_arr = np.zeros(n, dtype=np.int32)
        gaze_valid_arr = np.zeros(n, dtype=bool)

        gaze_x_list: list[Optional[float]] = []
        gaze_y_list: list[Optional[float]] = []
        gaze_in_bounds_arr = np.zeros(n, dtype=bool)

        left_pupil_list: list[Optional[float]] = []
        right_pupil_list: list[Optional[float]] = []

        left_blink_list: list[Optional[int]] = []
        right_blink_list: list[Optional[int]] = []

        left_dir_valid_arr = np.zeros(n, dtype=bool)
        left_dir_x_list: list[Optional[float]] = []
        left_dir_y_list: list[Optional[float]] = []
        left_dir_z_list: list[Optional[float]] = []

        right_dir_valid_arr = np.zeros(n, dtype=bool)
        right_dir_x_list: list[Optional[float]] = []
        right_dir_y_list: list[Optional[float]] = []
        right_dir_z_list: list[Optional[float]] = []

        combined_valid_arr = np.zeros(n, dtype=bool)
        comb_pos_x_list: list[Optional[float]] = []
        comb_pos_y_list: list[Optional[float]] = []
        comb_pos_z_list: list[Optional[float]] = []

        vendor_event_type_list: list[Optional[str]] = []
        vendor_event_num_list: list[Optional[int]] = []
        vendor_timestamp_list: list[Optional[int]] = []
        vendor_gaze_valid_list: list[Optional[bool]] = []
        vendor_gaze_x_list: list[Optional[float]] = []
        vendor_gaze_y_list: list[Optional[float]] = []
        vendor_onset_timestamp_list: list[Optional[int]] = []
        vendor_offset_timestamp_list: list[Optional[int]] = []
        vendor_duration_list: list[Optional[float]] = []
        vendor_onset_x_list: list[Optional[float]] = []
        vendor_onset_y_list: list[Optional[float]] = []
        vendor_offset_x_list: list[Optional[float]] = []
        vendor_offset_y_list: list[Optional[float]] = []
        vendor_amplitude_list: list[Optional[float]] = []
        vendor_velocity_list: list[Optional[float]] = []
        vendor_flow_velocity_x_list: list[Optional[float]] = []
        vendor_flow_velocity_y_list: list[Optional[float]] = []
        ais_extension_values: dict[str, list[Optional[str]]] = {
            field.name: []
            for field in schema
            if field.name.startswith("ais_blink_") or field.name == "ais_movement_type_raw"
        }

        vendor_enabled = reader_impl.vendor_enabled
        provides_vendor_fields = reader_impl.provides_vendor_fields
        samples: list[NormalizedGazeSample] = []
        for row in rows:
            sample = reader_impl.read(row, scene_width, scene_height)
            samples.append(sample)
            for name, values in ais_extension_values.items():
                values.append(getattr(sample, name, None))

            occ = occurrence_counts.get(sample.occurrence_key, 0)
            occurrence_counts[sample.occurrence_key] = occ + 1
            occurrences_arr[len(samples) - 1] = occ

            if vendor_enabled:
                if provides_vendor_fields:
                    vendor_event_type_list.append(sample.vendor_event_type)
                    vendor_event_num_list.append(sample.vendor_event_number_raw)
                    vendor_timestamp_list.append(sample.vendor_timestamp_ms)
                    vendor_gaze_valid_list.append(sample.vendor_gaze_valid)
                    vendor_gaze_x_list.append(None)
                    vendor_gaze_y_list.append(None)
                    vendor_onset_timestamp_list.append(sample.vendor_onset_timestamp_ms)
                    vendor_offset_timestamp_list.append(sample.vendor_offset_timestamp_ms)
                    vendor_duration_list.append(sample.vendor_duration_raw)
                    vendor_onset_x_list.append(None)
                    vendor_onset_y_list.append(None)
                    vendor_offset_x_list.append(None)
                    vendor_offset_y_list.append(None)
                    vendor_amplitude_list.append(sample.vendor_amplitude_raw)
                    vendor_velocity_list.append(sample.vendor_velocity_raw)
                    vendor_flow_velocity_x_list.append(None)
                    vendor_flow_velocity_y_list.append(None)
                else:
                    vendor_sample = vendor_lookup.get((sample.occurrence_key, occ), VendorGazeSample())
                    vendor_event_type_list.append(vendor_sample.vendor_event_type)
                    vendor_event_num_list.append(vendor_sample.vendor_event_number_raw)
                    vendor_timestamp_list.append(vendor_sample.vendor_timestamp_ms)
                    vendor_gaze_valid_list.append(vendor_sample.vendor_gaze_valid)
                    vendor_gaze_x_list.append(vendor_sample.vendor_gaze_x_px)
                    vendor_gaze_y_list.append(vendor_sample.vendor_gaze_y_px)
                    vendor_onset_timestamp_list.append(vendor_sample.vendor_onset_timestamp_ms)
                    vendor_offset_timestamp_list.append(vendor_sample.vendor_offset_timestamp_ms)
                    vendor_duration_list.append(vendor_sample.vendor_duration_raw)
                    vendor_onset_x_list.append(vendor_sample.vendor_onset_position_x_px)
                    vendor_onset_y_list.append(vendor_sample.vendor_onset_position_y_px)
                    vendor_offset_x_list.append(vendor_sample.vendor_offset_position_x_px)
                    vendor_offset_y_list.append(vendor_sample.vendor_offset_position_y_px)
                    vendor_amplitude_list.append(vendor_sample.vendor_amplitude_raw)
                    vendor_velocity_list.append(vendor_sample.vendor_velocity_raw)
                    vendor_flow_velocity_x_list.append(vendor_sample.vendor_flow_velocity_x_raw)
                    vendor_flow_velocity_y_list.append(vendor_sample.vendor_flow_velocity_y_raw)

        for i, sample in enumerate(samples):
            source_ts_ms_arr[i] = sample.source_timestamp_ms
            gaze_valid_arr[i] = sample.gaze_valid
            gaze_x_list.append(sample.gaze_x_px)
            gaze_y_list.append(sample.gaze_y_px)
            gaze_in_bounds_arr[i] = sample.gaze_in_bounds

            left_pupil_list.append(sample.left_pupil_size)
            right_pupil_list.append(sample.right_pupil_size)

            left_blink_list.append(sample.left_blink_count)
            right_blink_list.append(sample.right_blink_count)

            left_dir_valid_arr[i] = sample.left_dir_valid
            left_dir_x_list.append(sample.left_dir_x)
            left_dir_y_list.append(sample.left_dir_y)
            left_dir_z_list.append(sample.left_dir_z)

            right_dir_valid_arr[i] = sample.right_dir_valid
            right_dir_x_list.append(sample.right_dir_x)
            right_dir_y_list.append(sample.right_dir_y)
            right_dir_z_list.append(sample.right_dir_z)

            combined_valid_arr[i] = sample.combined_valid
            comb_pos_x_list.append(sample.combined_pos_x)
            comb_pos_y_list.append(sample.combined_pos_y)
            comb_pos_z_list.append(sample.combined_pos_z)

            if not vendor_enabled:
                vendor_event_type_list.append(None)
                vendor_event_num_list.append(None)
                vendor_timestamp_list.append(None)
                vendor_gaze_valid_list.append(None)
                vendor_gaze_x_list.append(None)
                vendor_gaze_y_list.append(None)
                vendor_onset_timestamp_list.append(None)
                vendor_offset_timestamp_list.append(None)
                vendor_duration_list.append(None)
                vendor_onset_x_list.append(None)
                vendor_onset_y_list.append(None)
                vendor_offset_x_list.append(None)
                vendor_offset_y_list.append(None)
                vendor_amplitude_list.append(None)
                vendor_velocity_list.append(None)
                vendor_flow_velocity_x_list.append(None)
                vendor_flow_velocity_y_list.append(None)

        t_session_us_arr = batch_to_session_us(source_ts_ms_arr, timeline.scene_frame_0_ms)
        session_origin_ns = timeline.scene_frame_0_ms * 1_000_000
        int64_min = int(np.iinfo(np.int64).min)
        int64_max = int(np.iinfo(np.int64).max)
        for i, sample in enumerate(samples):
            if sample.source_timestamp_ns is None:
                continue
            # Python integer arithmetic keeps epoch-sized nanosecond values
            # exact. Integer floor quantization has less than 1 us error and
            # also gives negative pre-origin samples a stable representation.
            precise_us = (sample.source_timestamp_ns - session_origin_ns) // 1000
            if not int64_min <= precise_us <= int64_max:
                raise HeadGazeError(
                    ErrorCode.SOURCE_SCHEMA_UNSUPPORTED,
                    "AIS session timestamp is outside the canonical int64 microsecond range.",
                )
            t_session_us_arr[i] = precise_us

        # AIS preserves the recorder's source-sample-to-scene-frame link.
        # Other adapters keep the existing eye-timestamp interval mapping.
        if ais_frame_resolver is not None:
            mapped_idx, mapped_ts_ms, mapped_time_us, map_methods, res_us = (
                ais_frame_resolver.resolve(samples, source_ts_ms_arr, timeline)
            )
        else:
            mapped_idx, mapped_ts_ms, mapped_time_us, map_methods, res_us = map_gaze_timestamps_to_frames(
                source_ts_ms_arr,
                timeline,
            )

        columns_data = [
            pa.array([recording_id] * n, type=pa.string()),
            pa.array([participant_label] * n, type=pa.string()),
            pa.array(sample_ids, type=pa.int64()),
            pa.array(source_row_numbers, type=pa.int64()),
            pa.array(source_ts_ms_arr, type=pa.int64()),
            pa.array(t_session_us_arr, type=pa.int64()),
            pa.array(occurrences_arr, type=pa.int32()),
            pa.array(gaze_valid_arr, type=pa.bool_()),
            pa.array(gaze_x_list, type=pa.float64()),
            pa.array(gaze_y_list, type=pa.float64()),
            pa.array(gaze_in_bounds_arr, type=pa.bool_()),
            pa.array(["scene_camera_raw_pixel"] * n, type=dict_type),
            pa.array(mapped_idx, type=pa.int64()),
            pa.array(mapped_ts_ms, type=pa.int64()),
            pa.array(mapped_time_us, type=pa.int64()),
            pa.array(map_methods, type=dict_type),
            pa.array(res_us, type=pa.int64()),
            pa.array(left_pupil_list, type=pa.float64()),
            pa.array(right_pupil_list, type=pa.float64()),
            pa.array(left_blink_list, type=pa.int64()),
            pa.array(right_blink_list, type=pa.int64()),
            pa.array(left_dir_valid_arr, type=pa.bool_()),
            pa.array(left_dir_x_list, type=pa.float64()),
            pa.array(left_dir_y_list, type=pa.float64()),
            pa.array(left_dir_z_list, type=pa.float64()),
            pa.array(right_dir_valid_arr, type=pa.bool_()),
            pa.array(right_dir_x_list, type=pa.float64()),
            pa.array(right_dir_y_list, type=pa.float64()),
            pa.array(right_dir_z_list, type=pa.float64()),
            pa.array(combined_valid_arr, type=pa.bool_()),
            pa.array(comb_pos_x_list, type=pa.float64()),
            pa.array(comb_pos_y_list, type=pa.float64()),
            pa.array(comb_pos_z_list, type=pa.float64()),
            pa.array(vendor_event_type_list, type=dict_type),
            pa.array(vendor_event_num_list, type=pa.int64()),
            pa.array(vendor_timestamp_list, type=pa.int64()),
            pa.array(vendor_gaze_valid_list, type=pa.bool_()),
            pa.array(vendor_gaze_x_list, type=pa.float64()),
            pa.array(vendor_gaze_y_list, type=pa.float64()),
            pa.array(vendor_onset_timestamp_list, type=pa.int64()),
            pa.array(vendor_offset_timestamp_list, type=pa.int64()),
            pa.array(vendor_duration_list, type=pa.float64()),
            pa.array(vendor_onset_x_list, type=pa.float64()),
            pa.array(vendor_onset_y_list, type=pa.float64()),
            pa.array(vendor_offset_x_list, type=pa.float64()),
            pa.array(vendor_offset_y_list, type=pa.float64()),
            pa.array(vendor_amplitude_list, type=pa.float64()),
            pa.array(vendor_velocity_list, type=pa.float64()),
            pa.array(vendor_flow_velocity_x_list, type=pa.float64()),
            pa.array(vendor_flow_velocity_y_list, type=pa.float64()),
        ]
        columns_data.extend(
            pa.array(ais_extension_values[field.name], type=field.type)
            for field in list(schema)[len(columns_data):]
        )

        batch = pa.RecordBatch.from_arrays(columns_data, schema=schema)
        return batch, start_sample_id + n
