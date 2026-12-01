from __future__ import annotations

import csv
from datetime import datetime, timezone
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from dataclasses import asdict
import hashlib
import json
import logging
import math
import os
from pathlib import Path
import threading
from typing import Callable, Optional
import uuid
import pyarrow as pa
import pyarrow.parquet as pq

from headgaze_v01.api.contracts import (
    DetectorDescriptorDTO,
    DetectorListResponse,
    DiagnosticLogEntry,
    EventArtifactAvailability,
    EventArtifactItemAvailability,
    EventExportItemReceipt,
    EventExportReceipt,
    EventRunDetail,
    EventDetectionJobSummary,
    EventRunDiagnosticsResponse,
    EventRunListResponse,
    EventRunQASummary,
    EventSpanDTO,
    EventTimelineWindowResponse,
    ExportEventArtifactsRequest,
    GetEventArtifactAvailabilityRequest,
    GetEventRunQASummaryRequest,
    GetEventRunRequest,
    GetEventTimelineWindowRequest,
    InputValidationReport,
    ListDetectorsRequest,
    ListEventRunDiagnosticsRequest,
    ListEventRunsRequest,
    ProgressEvent,
    QualityMetricItem,
    SamplePointDTO,
    StartDetectionRequest,
)
from headgaze_v01.api.errors import HeadGazeError, ErrorCode
from headgaze_v01.application.event_input_resolution import (
    EVENT_RUN_SCHEMA_VERSION_V2,
    FRAME_MAPPING_COLUMNS,
    EventInputStructureError,
    read_event_run_schema_version,
    read_native_vendor_event_labels,
    resolve_frame_mapping,
)
from headgaze_v01.application.jobs import CancellationToken, ProgressSink
from headgaze_v01.application.saccade_angles import (
    load_scene_camera,
    pixel_run_saccade_angles,
    with_scene_rays,
)
from headgaze_v01.domain.enums import JobStatus
from headgaze_v01.domain.ids import IdKind, ProjectId, RecordingId, new_event_run_id, new_ulid, validate_id
from headgaze_v01.domain.manifests import EventRunManifest
from headgaze_v01.events.ivt_angular import (
    SCENE_RAY_COLUMNS,
    direction_columns,
    direction_valid_column,
)
from headgaze_v01.preprocessing.directions import (
    PROCESSED_DIRECTION_COLUMNS,
    PROCESSED_DIRECTION_VALID,
)
from headgaze_v01.events.protocol import EventDetectionRequest, EventDetectionResult, EventDetector
from headgaze_v01.events.registry import EventDetectorRegistry, create_default_registry
from headgaze_v01.events.vendor import VENDOR_EVENT_CONVERTER_VERSION
from headgaze_v01.infrastructure.derived_run_store import DerivedRunStore
from headgaze_v01.preprocessing.models import PreprocessingQualityMetrics
from headgaze_v01.infrastructure.filesystem_store import FilesystemStore
from headgaze_v01.infrastructure.path_policy import create_sibling_temp_path, ensure_path_budget
from headgaze_v01.domain.text import QT_TRANSLATE_NOOP, CoreText

logger = logging.getLogger(__name__)


def _atomic_write_sibling(
    path: Path,
    writer: Callable[[Path], None],
    *,
    operation: str,
    ignore_fsync_errors: bool = False,
) -> None:
    """Write ``path`` through a sibling temp file and one atomic replace.

    fsync requires a writable handle on Windows; a read-only handle fails
    with EBADF (OSError errno 9), so the temp file is reopened ``rb+``
    before fsync. Detection artifacts propagate fsync failures; export
    artifacts treat them as non-fatal.
    """

    temp_path = create_sibling_temp_path(path, operation=operation)
    try:
        writer(temp_path)
        try:
            with temp_path.open("rb+") as handle:
                os.fsync(handle.fileno())
        except OSError:
            if not ignore_fsync_errors:
                raise
        temp_path.replace(path)
    finally:
        temp_path.unlink(missing_ok=True)


class EventService:
    def __init__(
        self,
        store: FilesystemStore,
        detector_registry: Optional[EventDetectorRegistry] = None,
    ) -> None:
        self.store = store
        self.detector_registry = (
            detector_registry if detector_registry is not None else create_default_registry()
        )
        self.derived_store = DerivedRunStore(store)
        self._artifact_lock_guard = threading.Lock()
        self._artifact_locks: dict[str, threading.Lock] = {}
        # Native QA is requested by both the fast Event playback path and the
        # full Analysis snapshot.  Cache the immutable summary by the source
        # parquet's stat signature and coalesce concurrent requests for the
        # same recording so a large canonical table is parsed only once.
        self._native_qa_cache_guard = threading.Lock()
        self._native_qa_cache: dict[tuple[str, int, int], EventRunQASummary] = {}
        self._native_qa_locks: dict[str, threading.Lock] = {}

    @property
    def _detectors(self):
        """Read-only mapping view of the registered detectors (compat)."""
        return self.detector_registry.as_mapping()

    def _compute_file_sha256(self, path: Path) -> str:
        h = hashlib.sha256()
        with open(path, "rb") as f:
            while chunk := f.read(65536):
                h.update(chunk)
        return h.hexdigest()

    def list_detectors(self, request: Optional[ListDetectorsRequest] = None) -> DetectorListResponse:
        available_columns = set()
        empty_columns: set[str] = set()
        recording_dir: Path | None = None
        if request and request.project_id and request.recording_id:
            try:
                recording_dir = self.store.recording_path(ProjectId(request.project_id), RecordingId(request.recording_id))
                parquet_path = recording_dir / "gaze_samples.parquet"
                if parquet_path.exists():
                    metadata = pq.read_metadata(parquet_path)
                    available_columns = set(metadata.schema.to_arrow_schema().names)
                    empty_columns = self._empty_columns(metadata)
            except Exception:
                pass

        dtos: list[DetectorDescriptorDTO] = []
        for det in self.detector_registry.detectors():
            desc = det.descriptor
            
            availability = "available"
            unavailable_reason = None
            if desc.requires_columns and available_columns:
                missing = [col for col in desc.requires_columns if col not in available_columns]
                if missing:
                    availability = "unavailable"
                    unavailable_reason = CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "This recording lacks fields required by the algorithm: {value}"), value=', '.join(missing))
                elif empty := [col for col in desc.requires_columns if col in empty_columns]:
                    availability = "unavailable"
                    unavailable_reason = CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "This recording has no data in fields required by the algorithm: {value}"), value=', '.join(empty))
                if (
                    unavailable_reason is not None
                    and desc.algorithm_id == "ivt_angular"
                    and recording_dir is not None
                    and load_scene_camera(recording_dir) is not None
                ):
                    # The scene camera gives true directions without 3D gaze columns.
                    availability, unavailable_reason = "available", None

            dtos.append(
                DetectorDescriptorDTO(
                    algorithm_id=desc.algorithm_id,
                    display_name=desc.display_name,
                    version=desc.version,
                    supported_event_types=list(desc.supported_event_types),
                    enabled=True,
                    parameter_schema=desc.parameter_schema,
                    detector_kind=desc.detector_kind,
                    requires_columns=desc.requires_columns,
                    availability=availability,
                    unavailable_reason=unavailable_reason,
                )
            )
        return DetectorListResponse(detectors=dtos)

    @staticmethod
    def _empty_columns(metadata: pq.FileMetaData) -> set[str]:
        """Return columns whose values are all null, using footer statistics only."""

        nulls: dict[str, int] = defaultdict(int)
        unknown: set[str] = set()
        for group_index in range(metadata.num_row_groups):
            group = metadata.row_group(group_index)
            for column_index in range(group.num_columns):
                column = group.column(column_index)
                statistics = column.statistics
                if statistics is None or not statistics.has_null_count:
                    unknown.add(column.path_in_schema)
                else:
                    nulls[column.path_in_schema] += statistics.null_count
        return {
            name
            for name, count in nulls.items()
            if metadata.num_rows > 0 and count == metadata.num_rows and name not in unknown
        }

    def resolve_input(
        self,
        request: StartDetectionRequest,
        detector: EventDetector,
    ) -> tuple[Path, str, pa.Table]:
        """Resolves input data path, validates lineage, and loads required columns."""
        project_id = ProjectId(request.project_id)
        recording_id = RecordingId(request.recording_id)
        rec_dir = self.store.recording_path(project_id, recording_id)

        if request.input_data_kind == "canonical_raw":
            parquet_path = rec_dir / "gaze_samples.parquet"
            if not parquet_path.exists():
                raise HeadGazeError(
                    ErrorCode.SOURCE_NOT_FOUND,
                    f"gaze_samples.parquet missing for recording '{recording_id}'",
                )
            input_data_sha256 = self._compute_file_sha256(parquet_path)
        elif request.input_data_kind == "preprocessed":
            if not request.input_preprocess_run_id:
                raise HeadGazeError(
                    ErrorCode.INVALID_ARGUMENT,
                    "Preprocessed input requested but no input_preprocess_run_id provided",
                )
            prep_dir = self.derived_store.preprocessing_run_dir(
                project_id, recording_id, request.input_preprocess_run_id
            )
            run_json = prep_dir / "run.json"
            if not run_json.exists():
                raise HeadGazeError(
                    ErrorCode.SOURCE_NOT_FOUND,
                    f"Preprocessing run '{request.input_preprocess_run_id}' does not exist for recording '{recording_id}'",
                )
            with open(run_json, "r", encoding="utf-8") as f:
                prep_meta = json.load(f)
            if prep_meta.get("status") != "succeeded":
                raise HeadGazeError(
                    ErrorCode.INVALID_ARGUMENT,
                    f"Preprocessing run '{request.input_preprocess_run_id}' did not succeed (status: {prep_meta.get('status')})",
                )
            parquet_path = prep_dir / "gaze_samples_processed.parquet"
            if not parquet_path.exists():
                raise HeadGazeError(
                    ErrorCode.SOURCE_NOT_FOUND,
                    f"Processed gaze table missing in run '{request.input_preprocess_run_id}'",
                )
            input_data_sha256 = self._compute_file_sha256(parquet_path)
        else:
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                f"Unsupported input_data_kind: '{request.input_data_kind}'",
            )

        # Read only required columns
        schema_names = pq.read_schema(parquet_path).names
        needed_cols = set(detector.descriptor.requires_columns) | {
            "sample_id",
            "t_session_us",
            "gaze_valid",
            "gaze_x_px",
            "gaze_y_px",
            "gaze_x_processed_px",
            "gaze_y_processed_px",
            "preprocess_valid",
        }
        if detector.descriptor.algorithm_id == "ivt_angular":
            needed_cols.update({*PROCESSED_DIRECTION_COLUMNS, PROCESSED_DIRECTION_VALID})
        if detector.descriptor.algorithm_id == "vendor":
            # Native-event artifacts preserve the vendor's event-level
            # amplitude and derive peak velocity across its onset/offset
            # sample interval.  These are additional artifact inputs, not
            # detector classification requirements.
            needed_cols.update({
                "vendor_timestamp_ms",
                "vendor_onset_timestamp_ms",
                "vendor_offset_timestamp_ms",
                "vendor_amplitude_raw",
                "vendor_velocity_raw",
                # AIS blink provenance and the raw movement classification
                # must survive the native detector's input projection.
                "ais_blink_candidate_source",
                "ais_movement_type_raw",
            })
        cols_to_read = [c for c in schema_names if c in needed_cols]
        # Video frame-mapping columns ride along when the source table has
        # them so the run's labeled artifact keeps the mapping (Wave1
        # event contract: labeled parquet must carry scene/action frames).
        cols_to_read.extend(
            c for c in FRAME_MAPPING_COLUMNS if c in schema_names and c not in cols_to_read
        )
        gaze_table = pq.read_table(parquet_path, columns=cols_to_read)

        gaze_table = self._with_canonical_frame_mapping(
            parquet_path=parquet_path,
            input_data_kind=request.input_data_kind,
            rec_dir=rec_dir,
            gaze_table=gaze_table,
        )
        if detector.descriptor.algorithm_id == "ivt_angular":
            gaze_table = with_scene_rays(gaze_table, rec_dir)

        return parquet_path, input_data_sha256, gaze_table

    @staticmethod
    def _with_canonical_frame_mapping(
        *,
        parquet_path: Path,
        input_data_kind: str,
        rec_dir: Path,
        gaze_table: pa.Table,
    ) -> pa.Table:
        """Complete missing video frame-mapping columns from canonical gaze.

        A preprocessed input may have dropped the scene/action frame columns.
        When the recording's canonical ``gaze_samples.parquet`` still carries
        them, they are restored by a strict one-to-one ``sample_id`` join
        (duplicates or a missing join key raise a structured error instead of
        guessing).  The result is recorded in run.json lineage as
        ``input_video_frame_mapping``; the resolved table itself is never
        reordered and no frame value is ever synthesized.
        """

        if any(c in gaze_table.column_names for c in FRAME_MAPPING_COLUMNS):
            return gaze_table
        if input_data_kind != "preprocessed":
            # canonical_raw input IS the canonical table; a self-join cannot
            # add columns the file does not have.
            return gaze_table
        canonical_path = rec_dir / "gaze_samples.parquet"
        if not canonical_path.exists() or canonical_path == parquet_path:
            return gaze_table
        canonical_names = set(pq.read_schema(canonical_path).names)
        available = [c for c in FRAME_MAPPING_COLUMNS if c in canonical_names]
        if not available:
            return gaze_table
        canonical_table = pq.read_table(canonical_path, columns=["sample_id", *available])
        try:
            mapping = resolve_frame_mapping(gaze_table, canonical_table)
        except EventInputStructureError as exc:
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                f"Cannot join video frame mapping by sample_id: {exc}",
            ) from exc
        if mapping.table is None:
            return gaze_table
        for name in mapping.table.column_names:
            if name != "sample_id":
                gaze_table = gaze_table.append_column(name, mapping.table.column(name))
        return gaze_table

    @staticmethod
    def _frame_mapping_source(
        input_data_kind: str,
        parquet_path: Path,
        gaze_table: pa.Table,
    ) -> str:
        """Lineage label for run.json: ``native`` | ``canonical_join`` | ``absent``."""

        if not any(c in gaze_table.column_names for c in FRAME_MAPPING_COLUMNS):
            return "absent"
        if input_data_kind != "preprocessed":
            return "native"
        try:
            input_names = set(pq.read_schema(parquet_path).names)
        except OSError:
            input_names = set()
        return (
            "native"
            if any(c in input_names for c in FRAME_MAPPING_COLUMNS)
            else "canonical_join"
        )

    def validate_request(self, request: StartDetectionRequest) -> InputValidationReport:
        if request.algorithm_id not in self.detector_registry:
            raise HeadGazeError(
                ErrorCode.ADAPTER_NOT_RECOGNIZED,
                f"Event detector '{request.algorithm_id}' is not recognized",
            )

        detector = self.detector_registry[request.algorithm_id]
        if request.source_mode == "device_native" and detector.descriptor.detector_kind != "device_native_converter":
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                f"Detector '{request.algorithm_id}' is not a device native converter",
            )
        if request.source_mode == "recompute" and detector.descriptor.detector_kind == "device_native_converter":
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                f"Detector '{request.algorithm_id}' is a device native converter and cannot be used for recomputation",
            )

        _, _, gaze_table = self.resolve_input(request, detector)
        
        event_req = EventDetectionRequest(
            project_id=request.project_id,
            recording_id=request.recording_id,
            algorithm_id=request.algorithm_id,
            parameters=request.parameters,
        )
        return detector.validate_input(event_req, gaze_table.schema)

    def start_detection(
        self,
        request: StartDetectionRequest,
        cancellation: Optional[CancellationToken] = None,
        progress_callback: Optional[Callable[[ProgressEvent], None]] = None,
    ) -> EventDetectionJobSummary:
        job_id = f"job_event_{uuid.uuid4().hex[:12]}"
        started_at = datetime.now(timezone.utc)
        logger.info(
            "Event detection started job_id=%s project_id=%s recording_id=%s algorithm_id=%s source_mode=%s",
            job_id,
            request.project_id,
            request.recording_id,
            request.algorithm_id,
            request.source_mode,
        )

        if request.algorithm_id not in self.detector_registry:
            raise HeadGazeError(
                ErrorCode.ADAPTER_NOT_RECOGNIZED,
                f"Event detector '{request.algorithm_id}' is not recognized",
            )

        detector = self.detector_registry[request.algorithm_id]
        if request.source_mode == "device_native" and detector.descriptor.detector_kind != "device_native_converter":
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                f"Detector '{request.algorithm_id}' is not a device native converter",
            )
        if request.source_mode == "recompute" and detector.descriptor.detector_kind == "device_native_converter":
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                f"Detector '{request.algorithm_id}' is a device native converter and cannot be used for recomputation",
            )

        project_id = ProjectId(request.project_id)
        recording_id = RecordingId(request.recording_id)

        parquet_path, input_data_sha256, gaze_table = self.resolve_input(request, detector)
        frame_mapping_source = self._frame_mapping_source(
            request.input_data_kind, parquet_path, gaze_table
        )

        sink = ProgressSink(job_id, callback=progress_callback)
        sink.emit(
            stage="detection",
            completed_units=0,
            total_units=1,
            unit="recording",
            percent=0.0,
            message_code="EVENT_DETECTION_STARTED",
        )

        event_run_id = str(new_event_run_id())
        staging_dir = self.derived_store.create_event_staging(project_id, recording_id, event_run_id)
        logger.info(
            "Event detection staging created job_id=%s event_run_id=%s",
            job_id,
            event_run_id,
        )

        event_req = EventDetectionRequest(
            project_id=request.project_id,
            recording_id=request.recording_id,
            algorithm_id=request.algorithm_id,
            parameters=request.parameters,
        )

        try:
            result = detector.detect(
                gaze_table=gaze_table,
                request=event_req,
                event_run_id=event_run_id,
                progress=sink,
                cancellation=cancellation,
            )
        except HeadGazeError as e:
            if e.code == ErrorCode.JOB_CANCELLED:
                self.derived_store.cleanup_event_staging(project_id, recording_id, event_run_id)
                logger.warning(
                    "Event detection cancelled job_id=%s event_run_id=%s",
                    job_id,
                    event_run_id,
                )
                return EventDetectionJobSummary(
                    job_id=job_id,
                    status=JobStatus.CANCELLED,
                    project_id=request.project_id,
                    recording_id=request.recording_id,
                    started_at_utc=started_at,
                    completed_at_utc=datetime.now(timezone.utc),
                    error_code=ErrorCode.JOB_CANCELLED.value,
                    error_message=e.message,
                )
            self.derived_store.fail_event_staging(project_id, recording_id, event_run_id, reason=str(e))
            logger.warning(
                "Event detection stopped with a domain error job_id=%s event_run_id=%s code=%s",
                job_id,
                event_run_id,
                e.code.value,
            )
            raise
        except Exception as e:
            self.derived_store.fail_event_staging(project_id, recording_id, event_run_id, reason=str(e))
            logger.exception(
                "Event detector raised unexpectedly job_id=%s event_run_id=%s",
                job_id,
                event_run_id,
            )
            raise HeadGazeError(ErrorCode.INTERNAL_ERROR, f"Event detection failed: {e}") from e

        try:
            # Write parquet tables in staging
            pq.write_table(result.events_table, staging_dir / "events.parquet", compression="snappy")
            pq.write_table(result.membership_table, staging_dir / "sample_membership.parquet", compression="snappy")
            artifact_info = self._write_event_artifacts(
                staging_dir,
                gaze_table,
                result,
                detector_id=request.algorithm_id,
            )

            # Write run.json LAST: the manifest is only meaningful once every
            # artifact (events/membership/labeled parquet + 3 CSVs) is fully
            # written inside staging; commit_event_run then performs the
            # single atomic rename into derived/events.
            run_manifest_obj = EventRunManifest(
                event_run_id=event_run_id,
                event_source_mode=request.source_mode,
                input_data_kind=request.input_data_kind,
                input_preprocess_run_id=request.input_preprocess_run_id,
                input_data_sha256=input_data_sha256,
                detector_id=request.algorithm_id,
                detector_version=detector.descriptor.version,
                parameters_sha256=result.parameters_sha256,
                created_at_utc=datetime.now(timezone.utc),
                total_events=result.event_count,
                project_id=request.project_id,
                recording_id=request.recording_id,
            )
            manifest_dict = run_manifest_obj.model_dump(mode="json")
            manifest_dict["time_unit"] = "us"
            manifest_dict["warnings"] = result.warnings
            manifest_dict["raw_labels_summary"] = result.raw_labels_summary
            manifest_dict["parameters"] = request.parameters
            if request.algorithm_id == "ivt_angular":
                # Directions decide every angular speed, so keep how they were made.
                directions = direction_columns(gaze_table.column_names)
                uses_scene_rays = directions == SCENE_RAY_COLUMNS
                manifest_dict["angle_source"] = {
                    SCENE_RAY_COLUMNS: "scene_camera",
                    PROCESSED_DIRECTION_COLUMNS: "left_gaze_direction_processed",
                }.get(directions, "left_gaze_direction")
                camera = (
                    load_scene_camera(self.store.recording_path(project_id, recording_id))
                    if uses_scene_rays
                    else None
                )
                if camera is not None:
                    manifest_dict["scene_camera"] = asdict(camera)
            manifest_dict["artifact_files"] = artifact_info
            manifest_dict["status"] = "completed"
            manifest_dict["schema_version"] = EVENT_RUN_SCHEMA_VERSION_V2
            manifest_dict["input_video_frame_mapping"] = frame_mapping_source

            with open(staging_dir / "run.json", "w", encoding="utf-8") as f:
                json.dump(manifest_dict, f, indent=2)

            # Atomic commit
            self.derived_store.commit_event_run(project_id, recording_id, event_run_id)
            self._append_diagnostic(
                request.project_id,
                request.recording_id,
                event_run_id,
                stage="detection",
                level="INFO",
                message_code="DETECTION_COMPLETED",
                message="Event detection run completed and artifacts committed.",
            )

            sink.emit(
                stage="detection",
                completed_units=1,
                total_units=1,
                unit="recording",
                percent=100.0,
                message_code="EVENT_DETECTION_COMPLETED",
            )
            logger.info(
                "Event detection completed job_id=%s event_run_id=%s event_count=%s",
                job_id,
                event_run_id,
                result.event_count,
            )

            return EventDetectionJobSummary(
                job_id=job_id,
                status=JobStatus.SUCCEEDED,
                project_id=request.project_id,
                recording_id=request.recording_id,
                started_at_utc=started_at,
                completed_at_utc=datetime.now(timezone.utc),
                event_run_id=event_run_id,
            )
        except Exception as e:
            self.derived_store.fail_event_staging(project_id, recording_id, event_run_id, reason=str(e))
            logger.exception(
                "Event detection artifact commit failed job_id=%s event_run_id=%s",
                job_id,
                event_run_id,
            )
            if isinstance(e, HeadGazeError):
                raise
            raise HeadGazeError(ErrorCode.INTERNAL_ERROR, f"Failed to commit event run: {e}") from e

    def list_runs(self, request: ListEventRunsRequest) -> EventRunListResponse:
        project_id = ProjectId(request.project_id)
        recording_id = RecordingId(request.recording_id)
        rec_dir = self.store.recording_path(project_id, recording_id)
        events_base = rec_dir / "derived" / "events"
        if not events_base.exists() or not any(
            child.is_dir() and not child.name.startswith(".")
            for child in events_base.iterdir()
        ):
            legacy_events_base = rec_dir / "derived" / "event_runs"
            if legacy_events_base.exists():
                events_base = legacy_events_base

        runs: list[EventRunDetail] = []
        if events_base.exists():
            for child in sorted(events_base.iterdir()):
                if child.is_dir() and not child.name.startswith("."):
                    run_file = child / "run.json"
                    if run_file.exists():
                        try:
                            with open(run_file, "r", encoding="utf-8") as f:
                                data = json.load(f)
                            runs.append(
                                EventRunDetail(
                                    event_run_id=data.get("event_run_id", child.name),
                                    algorithm_id=data.get("detector_id") or data.get("algorithm_id", "unknown"),
                                    created_at_utc=data.get("created_at_utc", datetime.now(timezone.utc)),
                                    total_events=data.get("total_events", 0),
                                    algorithm_version=data.get("detector_version") or data.get("algorithm_version", "unknown"),
                                    parameters_sha256=data.get("parameters_sha256"),
                                    status=data.get("status", "completed"),
                                    input_data_kind=data.get("input_data_kind", "canonical_raw"),
                                    input_preprocess_run_id=data.get("input_preprocess_run_id"),
                                )
                            )
                        except Exception:
                            runs.append(
                                EventRunDetail(
                                    event_run_id=child.name,
                                    algorithm_id="unknown",
                                    created_at_utc=datetime.fromtimestamp(run_file.stat().st_mtime, tz=timezone.utc),
                                    total_events=0,
                                    algorithm_version="unknown",
                                    parameters_sha256=None,
                                    status="corrupted",
                                    input_data_kind="unknown",
                                    input_preprocess_run_id=None,
                                )
                            )
                    else:
                        runs.append(
                            EventRunDetail(
                                event_run_id=child.name,
                                algorithm_id="unknown",
                                created_at_utc=datetime.fromtimestamp(child.stat().st_mtime, tz=timezone.utc),
                                total_events=0,
                                algorithm_version="unknown",
                                parameters_sha256=None,
                                status="incomplete",
                                input_data_kind="unknown",
                                input_preprocess_run_id=None,
                            )
                        )
        return EventRunListResponse(event_runs=runs)

    def get_run(self, request: GetEventRunRequest) -> EventRunDetail:
        project_id = ProjectId(request.project_id)
        recording_id = RecordingId(request.recording_id)
        run_file = self.store.recording_path(project_id, recording_id) / "derived" / "events" / request.event_run_id / "run.json"

        if not run_file.exists():
            raise HeadGazeError(ErrorCode.RECORDING_NOT_FOUND, f"Event run '{request.event_run_id}' not found")
            
        with open(run_file, "r", encoding="utf-8") as f:
            data = json.load(f)
            
        return EventRunDetail(
            event_run_id=data.get("event_run_id", request.event_run_id),
            algorithm_id=data.get("detector_id") or data.get("algorithm_id", "unknown"),
            created_at_utc=data.get("created_at_utc", datetime.now(timezone.utc)),
            total_events=data.get("total_events", 0),
            algorithm_version=data.get("detector_version") or data.get("algorithm_version", "unknown"),
            parameters_sha256=data.get("parameters_sha256"),
            status=data.get("status", "completed"),
            input_data_kind=data.get("input_data_kind", "canonical_raw"),
            input_preprocess_run_id=data.get("input_preprocess_run_id"),
        )

    # ------------------------------------------------------------------
    # EQA-0 queries
    # ------------------------------------------------------------------

    def _append_diagnostic(
        self,
        project_id: str,
        recording_id: str,
        event_run_id: str,
        stage: str,
        level: str,
        message_code: str,
        message: str,
    ) -> None:
        try:
            run_dir = self._run_dir(project_id, recording_id, event_run_id)
            entry = {
                "created_at_utc": datetime.now(timezone.utc).isoformat(),
                "run_id": event_run_id,
                "stage": stage,
                "level": level,
                "message_code": message_code,
                "message": message,
            }
            with open(run_dir / "diagnostics.jsonl", "a", encoding="utf-8") as f:
                f.write(json.dumps(entry) + "\n")
        except Exception:
            # Diagnostics are best-effort and must never break detection.
            pass

    def _artifact_lock(self, key: str) -> threading.Lock:
        if not hasattr(self, "_artifact_lock_guard") or self._artifact_lock_guard is None:
            self._artifact_lock_guard = threading.Lock()
        with self._artifact_lock_guard:
            if not hasattr(self, "_artifact_locks") or self._artifact_locks is None:
                self._artifact_locks = {}
            if key not in self._artifact_locks:
                self._artifact_locks[key] = threading.Lock()
            return self._artifact_locks[key]

    def _run_dir(self, project_id: str, recording_id: str, event_run_id: str) -> Path:
        return self.derived_store.event_run_dir(
            ProjectId(project_id), RecordingId(recording_id), event_run_id
        )

    @staticmethod
    def _write_event_artifacts(
        run_dir: Path,
        gaze_table: pa.Table,
        result: EventDetectionResult,
        *,
        detector_id: str,
    ) -> dict[str, object]:
        """Materialize labeled samples and typed event tables for one run.

        The detector's membership table is the sole source of sample labels.
        Kinematics are derived from the detector input only for the event rows
        that have a meaningful coordinate representation; no raw file is
        modified and no event classification is repeated here.
        """

        run_dir.mkdir(parents=True, exist_ok=True)
        tracked_types = {"fixation", "saccade", "blink"}
        gaze_rows = gaze_table.to_pylist()
        has_ais_blink_provenance = any(
            row.get("ais_blink_candidate_source")
            in {"valid_closed_state", "explicit_onset_span"}
            for row in gaze_rows
        )
        event_rows = result.events_table.to_pylist()
        membership_rows = result.membership_table.to_pylist()
        members_by_event: dict[str, list[int]] = defaultdict(list)
        sample_event: dict[int, tuple[str, str]] = {}
        for row in membership_rows:
            event_id = str(row["event_id"])
            event_type = str(row.get("event_type") or "unknown")
            sample_id = int(row["sample_id"])
            members_by_event[event_id].append(sample_id)
            sample_event[sample_id] = (event_id, event_type)

        ordered_events = sorted(
            event_rows,
            key=lambda row: (int(row.get("onset_us") or 0), str(row.get("event_id") or "")),
        )
        counters: dict[str, int] = defaultdict(int)
        event_indexes: dict[str, int] = {}
        for row in ordered_events:
            event_id = str(row["event_id"])
            event_type = str(row.get("event_type") or "unknown")
            if event_type in tracked_types:
                counters[event_type] += 1
                event_indexes[event_id] = counters[event_type]

        # Append, rather than replace, the labels so the input schema remains
        # available for downstream reproducibility.
        labeled = gaze_table
        for existing in ("event_type", "event_index"):
            if existing in labeled.column_names:
                labeled = labeled.drop_columns([existing])
        label_values: list[str | None] = []
        index_values: list[int | None] = []
        for row in gaze_rows:
            pair = sample_event.get(int(row["sample_id"]))
            event_type = pair[1] if pair else None
            label_values.append(event_type)
            index_values.append(event_indexes.get(pair[0]) if pair and pair[1] in tracked_types else None)
        labeled = labeled.append_column("event_type", pa.array(label_values, type=pa.string()))
        labeled = labeled.append_column("event_index", pa.array(index_values, type=pa.int64()))

        def atomic_write(path: Path, writer) -> None:
            _atomic_write_sibling(path, writer, operation="write Event artifact")

        atomic_write(
            run_dir / "gaze_samples_labeled.parquet",
            lambda path: pq.write_table(labeled, path, compression="snappy"),
        )

        rows_by_sample = {int(row["sample_id"]): row for row in gaze_rows}

        # Vendor velocity is sampled independently from the event rows.  The
        # old implementation rescanned every gaze sample for every saccade;
        # keep the same inclusive interval semantics while indexing once.
        vendor_velocity_pairs: list[tuple[int, float]] = []
        if detector_id == "vendor":
            for sample in gaze_rows:
                timestamp = sample.get("vendor_timestamp_ms")
                velocity = sample.get("vendor_velocity_raw")
                if timestamp is None or velocity is None:
                    continue
                try:
                    timestamp_ms = int(timestamp)
                    velocity_value = float(velocity)
                except (TypeError, ValueError):
                    continue
                if math.isfinite(velocity_value):
                    vendor_velocity_pairs.append((timestamp_ms, velocity_value))
            vendor_velocity_pairs.sort(key=lambda pair: pair[0])
        vendor_velocity_timestamps = [pair[0] for pair in vendor_velocity_pairs]
        vendor_velocity_values = [pair[1] for pair in vendor_velocity_pairs]

        def event_samples(event_id: str) -> list[dict]:
            return sorted(
                (rows_by_sample[sample_id] for sample_id in members_by_event.get(event_id, ()) if sample_id in rows_by_sample),
                key=lambda row: int(row.get("t_session_us") or 0),
            )

        def _get_x(r: dict) -> float | None:
            val = r.get("gaze_x_processed_px") if r.get("gaze_x_processed_px") is not None else r.get("gaze_x_px")
            return float(val) if val is not None else None

        def _get_y(r: dict) -> float | None:
            val = r.get("gaze_y_processed_px") if r.get("gaze_y_processed_px") is not None else r.get("gaze_y_px")
            return float(val) if val is not None else None

        def _is_valid(r: dict) -> bool:
            if "preprocess_valid" in r:
                return r.get("preprocess_valid") == 1
            return bool(r.get("gaze_valid", True))

        def valid_gaze_rows(rows: list[dict]) -> list[dict]:
            return [
                row
                for row in rows
                if _is_valid(row)
                and _get_x(row) is not None
                and _get_y(row) is not None
            ]

        def coordinate_space(rows: list[dict]) -> str:
            values = [str(row["coordinate_space"]) for row in rows if row.get("coordinate_space")]
            return Counter(values).most_common(1)[0][0] if values else "unknown"

        direction_names = direction_columns(gaze_table.column_names)

        def angular_kinematics(rows: list[dict]) -> tuple[float | None, float | None]:
            valid_name = direction_valid_column(direction_names)

            def unit(v: tuple[float, float, float]) -> tuple[float, float, float] | None:
                norm = math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2])
                if norm <= 0.0:
                    return None
                return (v[0] / norm, v[1] / norm, v[2] / norm)

            valid = [
                row
                for row in rows
                if _is_valid(row)
                and (valid_name is None or bool(row.get(valid_name, True)))
                and all(row.get(key) is not None for key in direction_names)
            ]
            if len(valid) < 2:
                return None, None
            start = valid[0]
            end = valid[-1]
            start_vec = unit(tuple(float(start[key]) for key in direction_names))
            end_vec = unit(tuple(float(end[key]) for key in direction_names))
            if start_vec is None or end_vec is None:
                return None, None
            dot = max(-1.0, min(1.0, sum(a * b for a, b in zip(start_vec, end_vec))))
            amplitude = math.degrees(math.acos(dot))
            peak: float | None = None
            for previous, current in zip(valid, valid[1:]):
                if int(current["sample_id"]) != int(previous["sample_id"]) + 1:
                    continue
                dt_s = (int(current["t_session_us"]) - int(previous["t_session_us"])) / 1_000_000.0
                if dt_s <= 0:
                    continue
                previous_vec = unit(tuple(float(previous[key]) for key in direction_names))
                current_vec = unit(tuple(float(current[key]) for key in direction_names))
                if previous_vec is None or current_vec is None:
                    continue
                pair_dot = max(-1.0, min(1.0, sum(a * b for a, b in zip(previous_vec, current_vec))))
                velocity = math.degrees(math.acos(pair_dot)) / dt_s
                peak = velocity if peak is None else max(peak, velocity)
            return amplitude, peak

        def spatial_kinematics(rows: list[dict]) -> tuple[float | None, float | None]:
            valid = valid_gaze_rows(rows)
            if len(valid) < 2:
                return None, None
            amplitude = math.hypot(
                float(_get_x(valid[-1])) - float(_get_x(valid[0])),
                float(_get_y(valid[-1])) - float(_get_y(valid[0])),
            )
            peak: float | None = None
            for previous, current in zip(valid, valid[1:]):
                if int(current["sample_id"]) != int(previous["sample_id"]) + 1:
                    continue
                dt_s = (int(current["t_session_us"]) - int(previous["t_session_us"])) / 1_000_000.0
                if dt_s <= 0:
                    continue
                distance = math.hypot(
                    float(_get_x(current)) - float(_get_x(previous)),
                    float(_get_y(current)) - float(_get_y(previous)),
                )
                velocity = distance / dt_s
                peak = velocity if peak is None else max(peak, velocity)
            return amplitude, peak

        def vendor_kinematics(rows: list[dict]) -> tuple[float | None, float | None]:
            """Return one vendor amplitude and its interval peak velocity."""
            for row in rows:
                amplitude = row.get("vendor_amplitude_raw")
                onset = row.get("vendor_onset_timestamp_ms")
                offset = row.get("vendor_offset_timestamp_ms")
                if amplitude is None or onset is None or offset is None:
                    continue
                try:
                    amplitude_value = float(amplitude)
                    onset_ms = int(onset)
                    offset_ms = int(offset)
                except (TypeError, ValueError):
                    continue
                if not math.isfinite(amplitude_value) or offset_ms < onset_ms:
                    continue
                left = bisect_left(vendor_velocity_timestamps, onset_ms)
                right = bisect_right(vendor_velocity_timestamps, offset_ms)
                if left < right:
                    return amplitude_value, max(vendor_velocity_values[left:right])
            return None, None

        def duration_ms(row: dict) -> float:
            return (int(row.get("offset_us") or 0) - int(row.get("onset_us") or 0)) / 1000.0

        fixations: list[dict] = []
        saccades: list[dict] = []
        blinks: list[dict] = []
        for row in ordered_events:
            event_id = str(row["event_id"])
            event_type = str(row.get("event_type") or "unknown")
            event_index = event_indexes.get(event_id)
            common = {
                "event_id": event_id,
                "onset_us": int(row.get("onset_us") or 0),
                "offset_us": int(row.get("offset_us") or 0),
                "duration_ms": duration_ms(row),
            }
            rows = event_samples(event_id)
            if event_type == "fixation":
                valid = valid_gaze_rows(rows)
                space = coordinate_space(valid)
                fixations.append({
                    **common,
                    "fixation_index": event_index,
                    "position_x": sum(float(_get_x(r)) for r in valid) / len(valid) if valid else None,
                    "position_y": sum(float(_get_y(r)) for r in valid) / len(valid) if valid else None,
                    "position_coordinate_space": space,
                    "position_unit": "px",
                    "position_method": "mean_valid_gaze_samples" if valid else "unavailable_no_valid_gaze",
                })
            elif event_type == "saccade":
                if detector_id == "ivt_angular":
                    amplitude, peak = angular_kinematics(rows)
                    amp_unit, peak_unit = "deg", "deg/s"
                    source = {
                        SCENE_RAY_COLUMNS: "ivt_angular_scene_camera",
                        PROCESSED_DIRECTION_COLUMNS: "ivt_angular_processed_direction_vectors",
                    }.get(direction_names, "ivt_angular_direction_vectors")
                elif detector_id == "ivt_spatial":
                    amplitude, peak = spatial_kinematics(rows)
                    amp_unit, peak_unit = "px", "px/s"
                    source = "ivt_spatial_gaze_pixels"
                elif detector_id == "vendor":
                    amplitude, peak = vendor_kinematics(rows)
                    amp_unit, peak_unit = "vendor_raw", "vendor_raw"
                    source = "vendor_raw_interval_peak_velocity"
                else:
                    amplitude = peak = None
                    amp_unit = peak_unit = None
                    source = "vendor_unavailable_no_kinematics"
                saccades.append({
                    **common,
                    "saccade_index": event_index,
                    "amplitude": amplitude,
                    "amplitude_unit": amp_unit,
                    "peak_velocity": peak,
                    "peak_velocity_unit": peak_unit,
                    "kinematics_source": source,
                })
            elif event_type == "blink":
                blink_row = {**common, "blink_index": event_index}
                if has_ais_blink_provenance:
                    blink_row["algorithm_id"] = row.get("algorithm_id")
                    blink_row["event_identity_source"] = row.get(
                        "event_identity_source"
                    )
                blinks.append(blink_row)

        def write_csv(path: Path, fieldnames: list[str], rows: list[dict]) -> None:
            def writer(temp_path: Path) -> None:
                with temp_path.open("w", encoding="utf-8", newline="") as handle:
                    csv_writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
                    csv_writer.writeheader()
                    csv_writer.writerows(rows)

            atomic_write(path, writer)

        write_csv(
            run_dir / "fixations.csv",
            ["event_id", "fixation_index", "onset_us", "offset_us", "duration_ms", "position_x", "position_y", "position_coordinate_space", "position_unit", "position_method"],
            fixations,
        )
        write_csv(
            run_dir / "saccades.csv",
            ["event_id", "saccade_index", "onset_us", "offset_us", "duration_ms", "amplitude", "amplitude_unit", "peak_velocity", "peak_velocity_unit", "kinematics_source"],
            saccades,
        )
        blink_columns = [
            "event_id", "blink_index", "onset_us", "offset_us", "duration_ms"
        ]
        if has_ais_blink_provenance:
            blink_columns.extend(["algorithm_id", "event_identity_source"])
        write_csv(run_dir / "blinks.csv", blink_columns, blinks)
        return {
            "gaze_samples_labeled": "gaze_samples_labeled.parquet",
            "fixations": "fixations.csv",
            "saccades": "saccades.csv",
            "blinks": "blinks.csv",
            "counts": {"fixation": len(fixations), "saccade": len(saccades), "blink": len(blinks)},
        }

    def _run_manifest_json(self, project_id: str, recording_id: str, event_run_id: str) -> dict:
        run_dir = self._run_dir(project_id, recording_id, event_run_id)
        run_file = run_dir / "run.json"
        if not run_file.exists():
            raise HeadGazeError(
                ErrorCode.RECORDING_NOT_FOUND,
                f"Event run '{event_run_id}' not found",
            )
        with open(run_file, "r", encoding="utf-8") as f:
            return json.load(f)

    def get_event_timeline_window(
        self, request: GetEventTimelineWindowRequest
    ) -> EventTimelineWindowResponse:
        project_id = ProjectId(request.project_id)
        recording_id = RecordingId(request.recording_id)
        manifest = self._run_manifest_json(request.project_id, request.recording_id, request.event_run_id)
        run_dir = self._run_dir(request.project_id, request.recording_id, request.event_run_id)
        end_us = request.start_us + request.duration_us

        events: list[EventSpanDTO] = []
        events_path = run_dir / "events.parquet"
        if events_path.exists():
            table = pq.read_table(
                events_path,
                columns=["event_id", "event_type", "onset_us", "offset_us", "duration_us", "confidence"],
                filters=[("onset_us", "<=", end_us), ("offset_us", ">=", request.start_us)],
            )
            for row in table.to_pylist():
                e_start = int(row.get("onset_us") or 0)
                e_end = int(row.get("offset_us") or 0)
                dur = float(row.get("duration_us") or 0) / 1000.0 if row.get("duration_us") is not None else (e_end - e_start) / 1000.0
                events.append(
                    EventSpanDTO(
                        event_id=str(row.get("event_id") or ""),
                        event_type=str(row.get("event_type") or "other"),
                        start_us=e_start,
                        end_us=e_end,
                        duration_ms=dur,
                        confidence=row.get("confidence"),
                    )
                )

        input_kind = manifest.get("input_data_kind", "canonical_raw")
        input_preprocess_run_id = manifest.get("input_preprocess_run_id")
        sample_path: Path | None = None
        if input_kind == "preprocessed" and input_preprocess_run_id:
            sample_path = self.derived_store.preprocessing_run_dir(
                project_id, recording_id, input_preprocess_run_id
            ) / "gaze_samples_processed.parquet"
        else:
            sample_path = self.store.recording_path(project_id, recording_id) / "gaze_samples.parquet"

        samples: list[SamplePointDTO] = []
        sample_points_total = 0
        if sample_path is not None and sample_path.exists():
            schema_names = pq.ParquetFile(sample_path).schema_arrow.names
            cols = ["sample_id", "t_session_us"]
            x_col = "gaze_x_processed_px" if "gaze_x_processed_px" in schema_names else "gaze_x_px"
            y_col = "gaze_y_processed_px" if "gaze_y_processed_px" in schema_names else "gaze_y_px"
            v_col = "preprocess_valid" if "preprocess_valid" in schema_names else "gaze_valid"
            for c in (x_col, y_col, v_col):
                if c not in cols:
                    cols.append(c)
            table = pq.read_table(
                sample_path,
                columns=cols,
                filters=[("t_session_us", ">=", request.start_us), ("t_session_us", "<=", end_us)],
            )
            rows = table.to_pylist()
            sample_points_total = len(rows)
            max_points = max(1, request.max_sample_points)
            if len(rows) <= max_points:
                selected = rows
            else:
                step = (len(rows) - 1) / (max_points - 1) if max_points > 1 else 0
                indices = {round(i * step) for i in range(max_points)}
                selected = [rows[i] for i in sorted(indices)]
            for row in selected:
                raw_v = row.get(v_col)
                is_valid = bool(raw_v == 1 if v_col == "preprocess_valid" else (raw_v is not False and raw_v != 0))
                samples.append(
                    SamplePointDTO(
                        sample_id=int(row["sample_id"]),
                        t_session_us=int(row["t_session_us"]),
                        gaze_x_px=float(row[x_col]) if row.get(x_col) is not None else None,
                        gaze_y_px=float(row[y_col]) if row.get(y_col) is not None else None,
                        is_valid=is_valid,
                    )
                )

        return EventTimelineWindowResponse(
            project_id=request.project_id,
            recording_id=request.recording_id,
            event_run_id=request.event_run_id,
            start_us=request.start_us,
            end_us=end_us,
            time_origin="session_start",
            time_unit="us",
            events=events,
            samples=samples,
            sample_points_total=sample_points_total,
            sample_points_returned=len(samples),
            input_data_kind=input_kind,
            input_preprocess_run_id=input_preprocess_run_id,
        )

    def get_event_run_qa_summary(
        self, request: GetEventRunQASummaryRequest
    ) -> EventRunQASummary:
        # ``__device_native__`` is a non-persisted UI selector for the
        # recording's original vendor event stream.  Unlike a local event run,
        # it has no run directory; summarize the already-imported canonical
        # fields without reading the source CSV or creating a derived run.
        if request.event_run_id == "__device_native__":
            return self._get_device_native_qa_summary(request)
        project_id = ProjectId(request.project_id)
        recording_id = RecordingId(request.recording_id)
        manifest = self._run_manifest_json(request.project_id, request.recording_id, request.event_run_id)
        self._ensure_event_artifacts(request.project_id, request.recording_id, request.event_run_id)
        run_dir = self._run_dir(request.project_id, request.recording_id, request.event_run_id)
        events_path = run_dir / "events.parquet"

        event_counts: dict[str, int] = {}
        duration_summary_ms: dict[str, float] = {}
        fixation_durations_ms: list[float] = []
        saccade_durations_ms: list[float] = []
        saccade_amplitudes_deg: list[float] = []
        saccade_peak_velocities_deg_s: list[float] = []
        saccade_amplitudes: list[float] = []
        saccade_amplitude_unit: str | None = None
        saccade_peak_velocities: list[float] = []
        saccade_peak_velocity_unit: str | None = None
        event_start_us: int | None = None
        event_end_us: int | None = None
        total_events = 0
        known_types = {"fixation", "saccade", "blink"}
        if events_path.exists():
            table = pq.read_table(
                events_path,
                columns=["event_type", "onset_us", "offset_us", "duration_us"],
            )
            durations: dict[str, list[float]] = {}
            for row in table.to_pylist():
                etype = str(row.get("event_type") or "other")
                if etype not in known_types:
                    etype = "other"
                event_counts[etype] = event_counts.get(etype, 0) + 1
                total_events += 1
                dur_ms = float(row.get("duration_us") or 0) / 1000.0
                onset_us = int(row.get("onset_us") or 0)
                offset_us = int(row.get("offset_us") or onset_us)
                event_start_us = onset_us if event_start_us is None else min(event_start_us, onset_us)
                event_end_us = offset_us if event_end_us is None else max(event_end_us, offset_us)
                durations.setdefault(etype, []).append(dur_ms)
                if etype == "fixation":
                    fixation_durations_ms.append(dur_ms)
                elif etype == "saccade":
                    saccade_durations_ms.append(dur_ms)
            for etype, values in durations.items():
                if values:
                    duration_summary_ms[f"{etype}_mean_ms"] = sum(values) / len(values)
                    duration_summary_ms[f"{etype}_count"] = float(len(values))

        input_kind = manifest.get("input_data_kind", "canonical_raw")
        input_preprocess_run_id = manifest.get("input_preprocess_run_id")
        sample_path: Path | None = None
        if input_kind == "preprocessed" and input_preprocess_run_id:
            sample_path = self.derived_store.preprocessing_run_dir(
                project_id, recording_id, input_preprocess_run_id
            ) / "gaze_samples_processed.parquet"
        else:
            sample_path = self.store.recording_path(project_id, recording_id) / "gaze_samples.parquet"

        invalid_ratio: float | None = None
        input_sample_count: int | None = None
        if sample_path is not None and sample_path.exists():
            try:
                schema_names = pq.ParquetFile(sample_path).schema_arrow.names
                v_col = "preprocess_valid" if "preprocess_valid" in schema_names else "gaze_valid"
                table = pq.read_table(sample_path, columns=[v_col])
                total = table.num_rows
                input_sample_count = total
                raw_list = table.column(v_col).to_pylist()
                if v_col == "preprocess_valid":
                    valid_count = sum(1 for v in raw_list if v == 1)
                else:
                    valid_count = sum(1 for v in raw_list if v is not False and v != 0)
                invalid = total - valid_count
                if total:
                    invalid_ratio = invalid / total
            except Exception:
                invalid_ratio = None

        quality_metrics = [
            QualityMetricItem(
                metric_name="event_count_total",
                display_name="Total events",
                value=float(total_events),
                unit="events",
                denominator=None,
                source="evt_events",
                available=True,
            ),
            QualityMetricItem(
                metric_name="event_coverage_duration_s",
                display_name="Event coverage duration",
                value=(event_end_us - event_start_us) / 1_000_000.0
                if event_start_us is not None and event_end_us is not None
                else None,
                unit="s",
                denominator=total_events or None,
                source="evt_events" if events_path.exists() else "unavailable",
                available=bool(events_path.exists() and total_events),
                unavailable_reason=None if events_path.exists() and total_events else "No completed event data",
            ),
            QualityMetricItem(
                metric_name="invalid_sample_ratio",
                display_name="Invalid sample ratio",
                value=invalid_ratio,
                unit="ratio",
                denominator=input_sample_count,
                source="detector_input_table",
                available=invalid_ratio is not None,
                unavailable_reason=None if invalid_ratio is not None else "Detector input table not found or schema incomplete",
            ),
        ]

        saccades_artifact = run_dir / "saccades.csv"
        if saccades_artifact.exists():
            try:
                with saccades_artifact.open("r", encoding="utf-8", newline="") as handle:
                    for row in csv.DictReader(handle):
                        amplitude = row.get("amplitude")
                        peak_velocity = row.get("peak_velocity")
                        amplitude_unit = row.get("amplitude_unit") or None
                        peak_velocity_unit = row.get("peak_velocity_unit") or None
                        parsed_amplitude = float(amplitude) if amplitude else None
                        parsed_peak_velocity = float(peak_velocity) if peak_velocity else None

                        if amplitude_unit == "deg" and parsed_amplitude is not None:
                            saccade_amplitudes_deg.append(parsed_amplitude)
                        if peak_velocity_unit == "deg/s" and parsed_peak_velocity is not None:
                            saccade_peak_velocities_deg_s.append(parsed_peak_velocity)

                        # The main-sequence plot needs paired values.  Preserve
                        # the detector's native units (px/px/s for spatial I-VT
                        # and deg/deg/s for angular I-VT).
                        if parsed_amplitude is not None and parsed_peak_velocity is not None:
                            saccade_amplitudes.append(parsed_amplitude)
                            saccade_peak_velocities.append(parsed_peak_velocity)
                            if saccade_amplitude_unit is None:
                                saccade_amplitude_unit = amplitude_unit
                            elif saccade_amplitude_unit != amplitude_unit:
                                saccade_amplitude_unit = "mixed"
                            if saccade_peak_velocity_unit is None:
                                saccade_peak_velocity_unit = peak_velocity_unit
                            elif saccade_peak_velocity_unit != peak_velocity_unit:
                                saccade_peak_velocity_unit = "mixed"
            except (OSError, ValueError):
                saccade_amplitudes_deg = []
                saccade_peak_velocities_deg_s = []
                saccade_amplitudes = []
                saccade_peak_velocities = []
                saccade_amplitude_unit = None
                saccade_peak_velocity_unit = None
        if saccade_amplitude_unit == "px" and saccade_peak_velocity_unit == "px/s":
            # Stored values stay in pixels; the true angles are published beside them.
            angles = pixel_run_saccade_angles(
                run_dir, self.store.recording_path(project_id, recording_id)
            )
            if angles is not None:
                saccade_amplitudes_deg, saccade_peak_velocities_deg_s = angles
        elif saccade_amplitude_unit == saccade_peak_velocity_unit == "vendor_raw":
            gaze_path = self.store.recording_path(project_id, recording_id) / "gaze_samples.parquet"
            try:
                in_degrees = self._vendor_values_in_degrees(pq.read_schema(gaze_path))
            except (OSError, pa.ArrowException):
                in_degrees = False
            if in_degrees:
                # Already angular: only the unit was missing from the run's table.
                saccade_amplitudes_deg = list(saccade_amplitudes)
                saccade_peak_velocities_deg_s = list(saccade_peak_velocities)

        preprocessing_counts: dict[str, int] | None = None
        if input_kind == "preprocessed" and input_preprocess_run_id:
            try:
                metrics = PreprocessingQualityMetrics.model_validate_json(
                    (
                        self.derived_store.preprocessing_run_dir(
                            project_id, recording_id, input_preprocess_run_id
                        )
                        / "quality_metrics.json"
                    ).read_text(encoding="utf-8")
                )
                preprocessing_counts = {
                    "excluded": metrics.excluded_samples,
                    "interpolated": metrics.interpolated_samples,
                }
                # Runs from before this count existed cannot say how many changed.
                if "smoothed_samples" in metrics.model_fields_set:
                    preprocessing_counts["smoothed"] = metrics.smoothed_samples
            except (OSError, ValueError):
                preprocessing_counts = None

        return EventRunQASummary(
            project_id=request.project_id,
            recording_id=request.recording_id,
            event_run_id=request.event_run_id,
            preprocessing_counts=preprocessing_counts,
            algorithm_id=manifest.get("detector_id") or manifest.get("algorithm_id", "unknown"),
            algorithm_version=manifest.get("detector_version") or manifest.get("algorithm_version", "unknown"),
            input_data_kind=input_kind,
            input_preprocess_run_id=input_preprocess_run_id,
            time_origin="session_start",
            time_unit="us",
            total_events=total_events,
            event_counts=event_counts,
            duration_summary_ms=duration_summary_ms,
            quality_metrics=quality_metrics,
            data_availability={
                "events_parquet": events_path.exists(),
                "gaze_samples_labeled_parquet": (run_dir / "gaze_samples_labeled.parquet").exists(),
                "fixations_csv": (run_dir / "fixations.csv").exists(),
                "saccades_csv": (run_dir / "saccades.csv").exists(),
                "blinks_csv": (run_dir / "blinks.csv").exists(),
                "input_data_kind": input_kind,
                "input_preprocess_run_id": input_preprocess_run_id,
                # Availability-only exposure: legacy manifests without the
                # field read as event_run/v1; GUI DTOs stay unchanged.
                "event_run_schema_version": read_event_run_schema_version(manifest),
            },
            fixation_durations_ms=fixation_durations_ms[:5000],
            saccade_durations_ms=saccade_durations_ms[:5000],
            saccade_amplitudes_deg=saccade_amplitudes_deg[:5000],
            saccade_peak_velocities_deg_s=saccade_peak_velocities_deg_s[:5000],
            saccade_amplitudes=saccade_amplitudes[:5000],
            saccade_amplitude_unit=saccade_amplitude_unit,
            saccade_peak_velocities=saccade_peak_velocities[:5000],
            saccade_peak_velocity_unit=saccade_peak_velocity_unit,
        )

    @staticmethod
    def _vendor_values_in_degrees(schema: pa.Schema) -> bool:
        """Whether the import recorded the device values as deg and deg/s."""
        metadata = schema.metadata or {}
        return (
            metadata.get(b"vendor_amplitude_unit") == b"deg"
            and metadata.get(b"vendor_velocity_unit") == b"deg/s"
        )

    def _native_qa_cache_key(self, gaze_path: Path) -> tuple[str, int, int] | None:
        try:
            stat = gaze_path.stat()
        except OSError:
            return None
        return (str(gaze_path.resolve()), int(stat.st_size), int(stat.st_mtime_ns))

    def _native_qa_lock(self, gaze_path: Path) -> threading.Lock:
        path_key = str(gaze_path.resolve())
        with self._native_qa_cache_guard:
            return self._native_qa_locks.setdefault(path_key, threading.Lock())

    def _get_device_native_qa_summary(
        self, request: GetEventRunQASummaryRequest
    ) -> EventRunQASummary:
        """Return a cached native QA summary when the canonical table is unchanged."""
        recording_path = self.store.recording_path(
            ProjectId(request.project_id), RecordingId(request.recording_id)
        )
        gaze_path = recording_path / "gaze_samples.parquet"
        cache_key = self._native_qa_cache_key(gaze_path)
        if cache_key is not None:
            with self._native_qa_cache_guard:
                cached = self._native_qa_cache.get(cache_key)
            if cached is not None:
                return cached.model_copy(deep=True, update={"event_run_id": request.event_run_id})

            # The fast playback and the full Analysis snapshot can request the
            # same native summary at the same time.  Recheck after acquiring a
            # per-file lock so only one worker performs the parquet scan.
            with self._native_qa_lock(gaze_path):
                cache_key = self._native_qa_cache_key(gaze_path)
                if cache_key is not None:
                    with self._native_qa_cache_guard:
                        cached = self._native_qa_cache.get(cache_key)
                    if cached is not None:
                        return cached.model_copy(
                            deep=True, update={"event_run_id": request.event_run_id}
                        )
                summary = self._compute_device_native_qa_summary(request)
                final_key = self._native_qa_cache_key(gaze_path)
                if final_key is not None:
                    with self._native_qa_cache_guard:
                        # Drop stale versions for this path while retaining a
                        # bounded cache if a recording is replaced in place.
                        for old_key in tuple(self._native_qa_cache):
                            if old_key[0] == final_key[0] and old_key != final_key:
                                self._native_qa_cache.pop(old_key, None)
                        self._native_qa_cache[final_key] = summary.model_copy(deep=True)
                return summary

        # Missing files are not cacheable: a later import may create the
        # canonical table and must be observed immediately.
        return self._compute_device_native_qa_summary(request)

    def _compute_device_native_qa_summary(
        self, request: GetEventRunQASummaryRequest
    ) -> EventRunQASummary:
        """Summarize native vendor events from canonical, imported samples."""
        recording_path = self.store.recording_path(
            ProjectId(request.project_id), RecordingId(request.recording_id)
        )
        gaze_path = recording_path / "gaze_samples.parquet"
        kinematics_fields = {
            "vendor_timestamp_ms",
            "vendor_onset_timestamp_ms",
            "vendor_offset_timestamp_ms",
            "vendor_amplitude_raw",
            "vendor_velocity_raw",
        }
        available_fields: set[str] = set()
        if gaze_path.exists():
            try:
                available_fields = set(pq.ParquetFile(gaze_path).schema_arrow.names)
            except Exception:
                available_fields = set()
        has_kinematics_columns = kinematics_fields <= available_fields
        # Shared native-event detection (bounded column read + vendor
        # grouping); ``None`` means the canonical table carries no native
        # vendor event labels.
        loaded = read_native_vendor_event_labels(
            gaze_path,
            extra_columns=kinematics_fields if has_kinematics_columns else (),
        )
        if loaded is None:
            return EventRunQASummary(
                project_id=request.project_id,
                recording_id=request.recording_id,
                event_run_id=request.event_run_id,
                algorithm_id="vendor",
                algorithm_version=VENDOR_EVENT_CONVERTER_VERSION,
                input_data_kind="canonical_raw",
                total_events=0,
                quality_metrics=[],
                data_availability={
                    "canonical_vendor_events": False,
                    "vendor_kinematics": False,
                },
            )

        table = loaded.table
        # The unit metadata is written by the converter when the field reader
        # declares native kinematics units (AIS Class 4: deg / deg/s).  When
        # present the already-computed amplitude / peak-velocity series are
        # published under the explicit deg fields too, so the main-sequence
        # scatter labels real units instead of "vendor_raw".  Values are not
        # converted: the native fields are angular to begin with.
        kinematics_in_deg = self._vendor_values_in_degrees(table.schema)
        rows = table.to_pylist()
        groups = list(loaded.groups)
        event_counts: dict[str, int] = Counter(group.event_type for group in groups)
        durations: dict[str, list[float]] = defaultdict(list)
        fixation_durations_ms: list[float] = []
        saccade_durations_ms: list[float] = []
        saccade_amplitudes: list[float] = []
        saccade_peak_velocities: list[float] = []

        # Build one sorted interval index for the raw vendor velocity samples.
        # Native QA asks for the maximum velocity between each saccade's onset
        # and offset; binary slicing changes that lookup from O(events*samples)
        # to O(samples log samples + events log samples), without changing the
        # inclusive endpoint or positive-finite filtering rules.
        velocity_pairs: list[tuple[int, float]] = []
        if has_kinematics_columns:
            for sample in rows:
                timestamp = sample.get("vendor_timestamp_ms")
                velocity = sample.get("vendor_velocity_raw")
                if timestamp is None or velocity is None:
                    continue
                try:
                    timestamp_ms = int(timestamp)
                    velocity_value = float(velocity)
                except (TypeError, ValueError):
                    continue
                if math.isfinite(velocity_value) and velocity_value > 0.0:
                    velocity_pairs.append((timestamp_ms, velocity_value))
            velocity_pairs.sort(key=lambda pair: pair[0])
        velocity_timestamps = [pair[0] for pair in velocity_pairs]
        velocity_values = [pair[1] for pair in velocity_pairs]

        for group in groups:
            start_us = int(rows[group.first_index].get("t_session_us") or 0)
            end_us = int(rows[group.last_index].get("t_session_us") or start_us)
            duration_ms = max(0.0, (end_us - start_us) / 1000.0)
            durations[group.event_type].append(duration_ms)
            if group.event_type == "fixation":
                fixation_durations_ms.append(duration_ms)
            elif group.event_type == "saccade":
                saccade_durations_ms.append(duration_ms)
                if not has_kinematics_columns:
                    continue
                for index in group.row_indices:
                    amplitude = rows[index].get("vendor_amplitude_raw")
                    onset = rows[index].get("vendor_onset_timestamp_ms")
                    offset = rows[index].get("vendor_offset_timestamp_ms")
                    if amplitude is None or onset is None or offset is None:
                        continue
                    try:
                        amplitude_value = float(amplitude)
                        onset_ms = int(onset)
                        offset_ms = int(offset)
                    except (TypeError, ValueError):
                        continue
                    if not math.isfinite(amplitude_value) or amplitude_value <= 0.0:
                        continue
                    left = bisect_left(velocity_timestamps, onset_ms)
                    right = bisect_right(velocity_timestamps, offset_ms)
                    if left < right:
                        saccade_amplitudes.append(amplitude_value)
                        saccade_peak_velocities.append(max(velocity_values[left:right]))
                        break

        duration_summary_ms = {
            f"{event_type}_mean_ms": sum(values) / len(values)
            for event_type, values in durations.items()
            if values
        }
        duration_summary_ms.update(
            {f"{event_type}_count": float(count) for event_type, count in event_counts.items()}
        )
        amplitude_unit = "vendor_raw" if saccade_amplitudes else None
        peak_velocity_unit = "vendor_raw" if saccade_peak_velocities else None
        saccade_amplitudes_deg: list[float] = []
        saccade_peak_velocities_deg_s: list[float] = []
        if kinematics_in_deg and saccade_amplitudes:
            saccade_amplitudes_deg = saccade_amplitudes[:5000]
            saccade_peak_velocities_deg_s = saccade_peak_velocities[:5000]
            amplitude_unit = "deg"
            peak_velocity_unit = "deg/s"
        return EventRunQASummary(
            project_id=request.project_id,
            recording_id=request.recording_id,
            event_run_id=request.event_run_id,
            algorithm_id="vendor",
            algorithm_version=VENDOR_EVENT_CONVERTER_VERSION,
            input_data_kind="canonical_raw",
            total_events=len(groups),
            event_counts=dict(event_counts),
            duration_summary_ms=duration_summary_ms,
            quality_metrics=[
                QualityMetricItem(
                    metric_name="event_count_total",
                    display_name="Total native events",
                    value=float(len(groups)),
                    unit="events",
                    denominator=None,
                    source="canonical_vendor_events",
                    available=bool(groups),
                    unavailable_reason=None if groups else "No native vendor events",
                )
            ],
            data_availability={
                "canonical_vendor_events": True,
                "vendor_kinematics": bool(saccade_amplitudes),
                "source": "canonical_vendor_fields",
            },
            fixation_durations_ms=fixation_durations_ms[:5000],
            saccade_durations_ms=saccade_durations_ms[:5000],
            saccade_amplitudes=saccade_amplitudes[:5000],
            saccade_amplitude_unit=amplitude_unit,
            saccade_peak_velocities=saccade_peak_velocities[:5000],
            saccade_peak_velocity_unit=peak_velocity_unit,
            saccade_amplitudes_deg=saccade_amplitudes_deg,
            saccade_peak_velocities_deg_s=saccade_peak_velocities_deg_s,
        )

    def list_event_run_diagnostics(
        self, request: ListEventRunDiagnosticsRequest
    ) -> EventRunDiagnosticsResponse:
        run_dir = self._run_dir(request.project_id, request.recording_id, request.event_run_id)
        log_path = run_dir / "diagnostics.jsonl"
        entries: list[DiagnosticLogEntry] = []
        if log_path.exists():
            with open(log_path, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        data = json.loads(line)
                        entries.append(DiagnosticLogEntry(**data))
                    except Exception:
                        continue
        if request.before_utc is not None:
            entries = [e for e in entries if e.created_at_utc < request.before_utc]
        entries = entries[-request.limit:] if request.limit > 0 else entries
        return EventRunDiagnosticsResponse(entries=entries)

    def get_event_artifact_availability(
        self, request: GetEventArtifactAvailabilityRequest
    ) -> EventArtifactAvailability:
        run_dir = self._run_dir(request.project_id, request.recording_id, request.event_run_id)
        self._ensure_event_artifacts(request.project_id, request.recording_id, request.event_run_id)
        events_path = run_dir / "events.parquet"
        counts: dict[str, int] = {}
        if events_path.exists():
            table = pq.read_table(events_path, columns=["event_type"])
            for row in table.to_pylist():
                etype = str(row.get("event_type") or "other")
                counts[etype] = counts.get(etype, 0) + 1

        items: list[EventArtifactItemAvailability] = []
        for artifact_type, display_name in (
            ("gaze_labeled_parquet", "Labeled gaze samples Parquet"),
            ("fixations_csv", "Fixations CSV"),
            ("fixations_json", "Fixations JSON"),
            ("saccades_csv", "Saccades CSV"),
            ("blinks_csv", "Blinks CSV"),
            ("vendor_events_csv", "Vendor events CSV"),
            ("summary_pdf", "Summary PDF"),
        ):
            artifact_path = {
                "gaze_labeled_parquet": run_dir / "gaze_samples_labeled.parquet",
                "fixations_csv": run_dir / "fixations.csv",
                "fixations_json": None,
                "saccades_csv": run_dir / "saccades.csv",
                "blinks_csv": run_dir / "blinks.csv",
            }.get(artifact_type)
            count = counts.get({"fixations_csv": "fixation", "fixations_json": "fixation", "saccades_csv": "saccade", "blinks_csv": "blink"}.get(artifact_type, ""), 0)
            if artifact_type in {"gaze_labeled_parquet", "fixations_csv", "saccades_csv", "blinks_csv"}:
                available = bool(artifact_path and artifact_path.exists())
                reason = None if available else "Structured event artifact unavailable"
            elif artifact_type == "summary_pdf":
                available = events_path.exists()
                reason = None if available else "No event artifact available"
            elif artifact_type == "vendor_events_csv":
                available = events_path.exists()
                reason = None if available else "No event artifact available"
            else:
                available = count > 0
                reason = None if available else f"No {artifact_type.replace('_', ' ')} records"
            items.append(
                EventArtifactItemAvailability(
                    artifact_type=artifact_type,
                    display_name=display_name,
                    available=available,
                    reason=reason,
                    record_count=count if artifact_type != "summary_pdf" else None,
                )
            )
        return EventArtifactAvailability(
            project_id=request.project_id,
            recording_id=request.recording_id,
            event_run_id=request.event_run_id,
            items=items,
        )

    # ------------------------------------------------------------------
    # EQA-2 export
    # ------------------------------------------------------------------

    def _ensure_event_artifacts(
        self, project_id: str, recording_id: str, event_run_id: str
    ) -> Path:
        """Materialize or upgrade structured outputs for an existing event run.

        A per-run lock plus a sibling staging directory keep concurrent QA and
        export calls from observing a partially backfilled artifact set.
        """
        run_key = f"{project_id}:{recording_id}:{event_run_id}"
        lock = self._artifact_lock(run_key)
        with lock:
            run_dir = self._run_dir(project_id, recording_id, event_run_id)
            required = (
                run_dir / "gaze_samples_labeled.parquet",
                run_dir / "fixations.csv",
                run_dir / "saccades.csv",
                run_dir / "blinks.csv",
            )
            events_path = run_dir / "events.parquet"
            membership_path = run_dir / "sample_membership.parquet"
            run_file = run_dir / "run.json"
            if not events_path.exists() or not membership_path.exists() or not run_file.exists():
                return run_dir
            with run_file.open("r", encoding="utf-8") as handle:
                manifest = json.load(handle)
            detector_id = str(manifest.get("detector_id") or manifest.get("algorithm_id") or "vendor")
            if all(path.exists() for path in required):
                # Vendor artifacts written before raw kinematics support have
                # the right CSV shape but no usable main-sequence values.  A
                # one-time derived-artifact refresh is safe: membership and
                # source samples stay unchanged, and runs written by the new
                # mapper carry this provenance marker.
                if detector_id != "vendor":
                    return run_dir
                try:
                    with (run_dir / "saccades.csv").open(
                        "r", encoding="utf-8", newline=""
                    ) as handle:
                        is_current = any(
                            row.get("kinematics_source")
                            == "vendor_raw_interval_peak_velocity"
                            for row in csv.DictReader(handle)
                        )
                    if is_current:
                        return run_dir
                except OSError:
                    return run_dir
            detector = self.detector_registry.get(detector_id)
            if detector is None:
                return run_dir
            input_request = StartDetectionRequest(
                project_id=project_id,
                recording_id=recording_id,
                algorithm_id=detector_id,
                parameters=manifest.get("parameters") or {},
                source_mode=manifest.get("event_source_mode", "recompute"),
                input_data_kind=manifest.get("input_data_kind", "canonical_raw"),
                input_preprocess_run_id=manifest.get("input_preprocess_run_id"),
            )
            _, _, gaze_table = self.resolve_input(input_request, detector)
            events_table = pq.read_table(events_path)
            membership_table = pq.read_table(membership_path)
            result = EventDetectionResult(
                event_run_id=event_run_id,
                algorithm_id=detector_id,
                events_table=events_table,
                membership_table=membership_table,
                parameters_sha256=str(manifest.get("parameters_sha256") or ""),
                event_count=events_table.num_rows,
                warnings=list(manifest.get("warnings") or []),
                raw_labels_summary=dict(manifest.get("raw_labels_summary") or {}),
            )

            import shutil
            staging_dir = run_dir.parent / f".art_{new_ulid()}"
            try:
                staging_dir.mkdir(parents=True, exist_ok=False)
                self._write_event_artifacts(
                    staging_dir, gaze_table, result, detector_id=detector_id
                )
                for artifact in required:
                    if artifact.name not in {p.name for p in staging_dir.iterdir()}:
                        raise HeadGazeError(
                            ErrorCode.INTERNAL_ERROR,
                            f"Staged event artifact '{artifact.name}' is missing",
                        )
                if any(p.name.startswith(".tmp_") for p in staging_dir.iterdir()):
                    raise HeadGazeError(
                        ErrorCode.INTERNAL_ERROR,
                        "Staged event artifacts contain temporary files",
                    )
                # Commit only after the complete staged set has been validated.
                # The lock prevents other EventService readers from interleaving.
                for staged in sorted(staging_dir.iterdir()):
                    staged.replace(run_dir / staged.name)
            finally:
                shutil.rmtree(staging_dir, ignore_errors=True)
            return run_dir

    def export_event_artifacts(
        self, request: ExportEventArtifactsRequest
    ) -> EventExportReceipt:
        import os
        import shutil

        try:
            project_id = validate_id(request.project_id, IdKind.PROJECT)
            recording_id = validate_id(request.recording_id, IdKind.RECORDING)
            event_run_id = validate_id(request.event_run_id, IdKind.EVENT_RUN)
        except ValueError as error:
            raise HeadGazeError(ErrorCode.INVALID_ARGUMENT, str(error)) from error

        target_dir = Path(request.output_dir).expanduser().resolve()
        if target_dir.is_symlink() or any(
            parent.is_symlink() for parent in target_dir.parents if parent.exists()
        ):
            raise HeadGazeError(ErrorCode.INVALID_ARGUMENT, "Export directory must not be a symbolic link")

        recording_dir = (
            self.store.workspace_root
            / "projects"
            / project_id
            / "recordings"
            / recording_id
        )
        run_dir = recording_dir / "derived" / "events" / event_run_id
        rebuild_staging = run_dir.parent / f".art_{new_ulid()}"
        rebuild_names = (
            "gaze_samples_labeled.parquet",
            "fixations.csv",
            "saccades.csv",
            "blinks.csv",
        )
        export_names = (
            "fixations.csv",
            "fixations.json",
            "saccades.csv",
            "blinks.csv",
            "gaze_samples_labeled.parquet",
            "vendor_events.csv",
            "event_summary.pdf",
        )
        planned_paths: list[Path] = [
            recording_dir,
            run_dir,
            rebuild_staging,
            target_dir,
        ]
        for name in rebuild_names:
            output = rebuild_staging / name
            planned_paths.extend((output, run_dir / name))
            planned_paths.append(output.parent / f".tmp_12345678.tmp{output.suffix}")
        for name in export_names:
            output = target_dir / name
            planned_paths.extend((output, output.parent / f".tmp_12345678.tmp{output.suffix}"))
        ensure_path_budget(planned_paths, operation="export Event artifacts")

        run_dir = self._ensure_event_artifacts(
            project_id, recording_id, event_run_id
        )
        events_path = run_dir / "events.parquet"
        if not events_path.exists():
            raise HeadGazeError(ErrorCode.SOURCE_NOT_FOUND, f"Event artifact missing for run '{request.event_run_id}'")

        table = pq.read_table(events_path)
        df = table.to_pandas()
        target_dir.mkdir(parents=True, exist_ok=True)

        now_iso = datetime.now(timezone.utc)
        items: list[EventExportItemReceipt] = []

        def _atomic_write(path: Path, writer) -> None:
            _atomic_write_sibling(
                path,
                writer,
                operation="export Event artifact",
                ignore_fsync_errors=True,
            )

        def _sha256(path: Path) -> str:
            h = hashlib.sha256()
            with open(path, "rb") as f:
                while chunk := f.read(65536):
                    h.update(chunk)
            return h.hexdigest()

        def _write_csv(path: Path, sub_df) -> None:
            _atomic_write(path, lambda tmp: sub_df.to_csv(tmp, index=False))

        def _read_structured(name: str):
            path = run_dir / name
            return __import__("pandas").read_csv(path) if path.exists() else df.iloc[0:0].copy()

        fix_df = _read_structured("fixations.csv")
        sac_df = _read_structured("saccades.csv")
        blink_df = _read_structured("blinks.csv")

        # Fixations CSV
        file_name = "fixations.csv"
        out = target_dir / file_name
        if request.fixations_csv:
            if len(fix_df) == 0:
                items.append(EventExportItemReceipt(artifact_type="fixations_csv", file_name=file_name, requested=True, exported=False, skipped=True, reason="No fixation events", sha256=None))
            else:
                _write_csv(out, fix_df)
                items.append(EventExportItemReceipt(artifact_type="fixations_csv", file_name=file_name, requested=True, exported=True, path=str(out), sha256=_sha256(out)))

        # Fixations JSON
        file_name = "fixations.json"
        out = target_dir / file_name
        if request.fixations_json:
            if len(fix_df) == 0:
                items.append(EventExportItemReceipt(artifact_type="fixations_json", file_name=file_name, requested=True, exported=False, skipped=True, reason="No fixation events", sha256=None))
            else:
                content = json.dumps(fix_df.to_dict(orient="records"), indent=2, ensure_ascii=False)
                _atomic_write(out, lambda tmp: tmp.write_text(content, encoding="utf-8"))
                items.append(EventExportItemReceipt(artifact_type="fixations_json", file_name=file_name, requested=True, exported=True, path=str(out), sha256=_sha256(out)))

        # Saccades CSV
        file_name = "saccades.csv"
        out = target_dir / file_name
        if request.saccades_csv:
            if len(sac_df) == 0:
                items.append(EventExportItemReceipt(artifact_type="saccades_csv", file_name=file_name, requested=True, exported=False, skipped=True, reason="No saccade events", sha256=None))
            else:
                _write_csv(out, sac_df)
                items.append(EventExportItemReceipt(artifact_type="saccades_csv", file_name=file_name, requested=True, exported=True, path=str(out), sha256=_sha256(out)))

        # Blinks CSV
        file_name = "blinks.csv"
        out = target_dir / file_name
        if request.blinks_csv:
            if len(blink_df) == 0:
                items.append(EventExportItemReceipt(artifact_type="blinks_csv", file_name=file_name, requested=True, exported=False, skipped=True, reason="No blink events", sha256=None))
            else:
                _write_csv(out, blink_df)
                items.append(EventExportItemReceipt(artifact_type="blinks_csv", file_name=file_name, requested=True, exported=True, path=str(out), sha256=_sha256(out)))

        # Labeled gaze samples Parquet
        file_name = "gaze_samples_labeled.parquet"
        out = target_dir / file_name
        if request.gaze_labeled_parquet:
            source = run_dir / file_name
            if not source.exists():
                items.append(EventExportItemReceipt(artifact_type="gaze_labeled_parquet", file_name=file_name, requested=True, exported=False, skipped=True, reason="Labeled gaze artifact unavailable", sha256=None))
            else:
                _atomic_write(out, lambda tmp: shutil.copyfile(source, tmp))
                items.append(EventExportItemReceipt(artifact_type="gaze_labeled_parquet", file_name=file_name, requested=True, exported=True, path=str(out), sha256=_sha256(out)))

        # Vendor events CSV
        file_name = "vendor_events.csv"
        out = target_dir / file_name
        if request.vendor_events_csv:
            if len(df) == 0:
                items.append(EventExportItemReceipt(artifact_type="vendor_events_csv", file_name=file_name, requested=True, exported=False, skipped=True, reason="No events", sha256=None))
            else:
                _write_csv(out, df)
                items.append(EventExportItemReceipt(artifact_type="vendor_events_csv", file_name=file_name, requested=True, exported=True, path=str(out), sha256=_sha256(out)))

        # Summary PDF
        file_name = "event_summary.pdf"
        out = target_dir / file_name
        if request.summary_pdf:
            summary_content = self._render_summary_pdf(request, df)
            _atomic_write(out, lambda tmp: tmp.write_bytes(summary_content))
            items.append(EventExportItemReceipt(artifact_type="summary_pdf", file_name=file_name, requested=True, exported=True, path=str(out), sha256=_sha256(out)))

        return EventExportReceipt(
            project_id=request.project_id,
            recording_id=request.recording_id,
            event_run_id=request.event_run_id,
            output_dir=str(target_dir),
            created_at_utc=now_iso,
            items=items,
        )

    @staticmethod
    def _render_summary_pdf(request: ExportEventArtifactsRequest, df) -> bytes:
        """Generate a minimal, valid single-page PDF summary without third-party deps."""
        lines = [
            "Event Detection Summary",
            f"Project: {request.project_id}",
            f"Recording: {request.recording_id}",
            f"Event Run: {request.event_run_id}",
            f"Total Events: {len(df)}",
            "Event counts:",
        ]
        counts = df["event_type"].value_counts().to_dict() if len(df) else {}
        for event_type, count in counts.items():
            lines.append(f"  {event_type}: {count}")
        objects = []
        objects.append(b"<< /Type /Catalog /Pages 2 0 R >>")
        objects.append(b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>")
        objects.append(b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>")
        stream = b"BT /F1 11 Tf 40 720 Td 12 TL " + b"".join(
            f"({line[:100]}) Tj T* ".encode("latin-1") for line in lines
        ) + b"ET"
        objects.append(b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream")
        objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
        pdf = b"%PDF-1.4\n"
        offsets = [0]
        for i, obj in enumerate(objects, start=1):
            offsets.append(len(pdf))
            pdf += f"{i} 0 obj\n".encode() + obj + b"\nendobj\n"
        xref_pos = len(pdf)
        pdf += f"xref\n0 {len(objects)+1}\n".encode()
        pdf += b"0000000000 65535 f \n"
        for off in offsets[1:]:
            pdf += f"{off:010d} 00000 n \n".encode()
        pdf += b"trailer\n<< /Size " + str(len(objects)+1).encode() + b" /Root 1 0 R >>\nstartxref\n" + str(xref_pos).encode() + b"\n%%EOF"
        return pdf
