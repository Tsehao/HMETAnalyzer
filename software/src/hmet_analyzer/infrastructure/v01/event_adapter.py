"""V01 Event Adapter implementing EventPort."""

from __future__ import annotations

from datetime import datetime, timezone
import threading

import numpy as np

from headgaze_v01 import HeadGazeEngine
from headgaze_v01.api.contracts import (
    GetEventArtifactAvailabilityRequest,
    GetEventRunQASummaryRequest,
    GetEventRunRequest,
    GetEventTimelineWindowRequest,
    ListDetectorsRequest,
    ListEventRunDiagnosticsRequest,
    ListEventRunsRequest,
    ListSyncPreviewRecordingChoicesRequest,
    StartDetectionRequest,
)
from headgaze_v01.api.errors import HeadGazeError

from hmet_analyzer.application.dto.analysis import (
    DetectorDescriptorView,
    DiagnosticLogEntryView,
    EventArtifactAvailabilityItemView,
    EventArtifactAvailabilityView,
    EventDetectionRequestView,
    EventQASummaryView,
    EventQualityMetricView,
    EventRunDetailView,
    EventSpanView,
    EventTimelineWindow,
    EventValidationView,
    GroupQASummaryView,
    ProvenanceView,
    RecordingEligibilityView,
    RecordingResultRowView,
    SamplePointView,
)

from hmet_analyzer.application.dto.common import CapabilityState, ProgressSink, ProgressView
from hmet_analyzer.application.errors import UserError
from hmet_analyzer.application.ports.cancellation_port import CancellationPort
from hmet_analyzer.application.ports.event_port import EventPort
from hmet_analyzer.infrastructure.v01.cancellation_adapter import (
    to_v01_cancellation_token,
)
from hmet_analyzer.infrastructure.v01.error_mapper import map_v01_error
from hmet_analyzer.application.core_text import translate_core
from PySide6.QtCore import QCoreApplication


def _event_run_sort_key(run: EventRunDetailView) -> tuple[datetime, str]:
    """Sort event runs by creation time, never by their opaque run ID."""
    raw_timestamp = str(getattr(run, "created_at_utc", "") or "")
    try:
        timestamp = datetime.fromisoformat(raw_timestamp.replace("Z", "+00:00"))
        if timestamp.tzinfo is None:
            timestamp = timestamp.replace(tzinfo=timezone.utc)
        timestamp = timestamp.astimezone(timezone.utc)
    except (TypeError, ValueError):
        timestamp = datetime.min.replace(tzinfo=timezone.utc)
    return timestamp, raw_timestamp


class V01EventAdapter(EventPort):
    """Adapts HeadGazeEngine event services to EventPort."""

    def __init__(self, engine: HeadGazeEngine) -> None:
        self._engine = engine
        # Eligibility is displayed on every Analysis context refresh, while
        # the underlying canonical gaze files are immutable between imports.
        # Cache the bounded metadata summary by file stat signatures so a
        # recording switch does not rescan every large recording package.
        self._eligibility_cache_guard = threading.Lock()
        self._eligibility_cache: dict[
            tuple[str, tuple[object, ...]], tuple[RecordingEligibilityView, ...]
        ] = {}
        self._eligibility_locks: dict[str, threading.Lock] = {}

    def _eligibility_lock(self, project_id: str) -> threading.Lock:
        with self._eligibility_cache_guard:
            return self._eligibility_locks.setdefault(project_id, threading.Lock())

    @staticmethod
    def _eligibility_file_signature(path) -> tuple[str, int, int] | None:
        try:
            stat = path.stat()
        except OSError:
            return None
        return (str(path.resolve()), int(stat.st_size), int(stat.st_mtime_ns))

    def list_detectors(
        self,
        project_id: str | None = None,
        recording_id: str | None = None,
    ) -> list[DetectorDescriptorView]:
        try:
            req = ListDetectorsRequest(project_id=project_id, recording_id=recording_id) if project_id and recording_id else None
            res = self._engine.list_event_detectors(req)
            return [
                DetectorDescriptorView(
                    algorithm_id=d.algorithm_id,
                    display_name=translate_core(d.display_name),
                    version=d.version,
                    supported_event_types=tuple(d.supported_event_types),
                    enabled=d.enabled,
                    parameter_schema=d.parameter_schema,
                    detector_kind=d.detector_kind,
                    requires_columns=tuple(d.requires_columns),
                    availability=d.availability,
                    unavailable_reason=translate_core(d.unavailable_reason),
                )
                for d in res.detectors
            ]
        except HeadGazeError as e:
            raise map_v01_error(e) from e

    def validate_request(self, request: EventDetectionRequestView) -> EventValidationView:
        try:
            req = StartDetectionRequest(
                project_id=request.project_id,
                recording_id=request.recording_id,
                algorithm_id=request.algorithm_id,
                parameters=request.parameters,
                source_mode=request.source_mode.value if hasattr(request.source_mode, "value") else str(request.source_mode),
                input_data_kind=request.input_data_kind,
                input_preprocess_run_id=request.input_preprocess_run_id,
            )
            res = self._engine.validate_event_request(req)
            return EventValidationView(
                valid=res.valid,
                issues=tuple(
                    UserError(
                        code=issue.code,
                        title=QCoreApplication.translate("V01EventAdapter", "Event detection input problem"),
                        message=issue.message,
                        retryable=True,
                    )
                    for issue in res.issues
                ),
            )
        except HeadGazeError as e:
            raise map_v01_error(e) from e

    def start_detection(
        self,
        request: EventDetectionRequestView,
        progress: ProgressSink,
        cancellation: CancellationPort | None = None,
    ) -> EventRunDetailView:
        try:
            v01_token = to_v01_cancellation_token(cancellation)

            def _v01_cb(evt) -> None:
                pv = ProgressView(
                    task_id=evt.job_id,
                    stage=evt.stage,
                    completed=evt.completed_units,
                    total=evt.total_units,
                    percent=evt.percent,
                    message=evt.message_code,
                )
                progress(pv)

            req = StartDetectionRequest(
                project_id=request.project_id,
                recording_id=request.recording_id,
                algorithm_id=request.algorithm_id,
                parameters=request.parameters,
                source_mode=request.source_mode.value if hasattr(request.source_mode, "value") else str(request.source_mode),
                input_data_kind=request.input_data_kind,
                input_preprocess_run_id=request.input_preprocess_run_id,
            )
            summary = self._engine.start_event_detection(
                request=req,
                cancellation=v01_token,
                progress_callback=_v01_cb,
            )

            if summary.event_run_id is None:
                raise UserError(
                    code=summary.error_code or "EVENT_DETECTION_INCOMPLETE",
                    title=QCoreApplication.translate("V01EventAdapter", "Event detection not finished"),
                    message=summary.error_message or QCoreApplication.translate("V01EventAdapter", "Event detection produced no result."),
                    retryable=True,
                )
            latest_run = self._engine.get_event_run(GetEventRunRequest(
                project_id=request.project_id,
                recording_id=request.recording_id,
                event_run_id=summary.event_run_id,
            ))

            prov = ProvenanceView(
                project_id=request.project_id,
                recording_id=request.recording_id,
                run_id=latest_run.event_run_id,
                algorithm_or_model=latest_run.algorithm_id,
                version=latest_run.algorithm_version,
                config_hash=latest_run.parameters_sha256,
                capability=CapabilityState.REAL,
            )

            return EventRunDetailView(
                event_run_id=latest_run.event_run_id,
                algorithm_id=latest_run.algorithm_id,
                created_at_utc=latest_run.created_at_utc.isoformat(),
                total_events=latest_run.total_events,
                provenance=prov,
            )
        except HeadGazeError as e:
            raise map_v01_error(e) from e

    def list_event_runs(
        self,
        project_id: str,
        recording_id: str,
    ) -> list[EventRunDetailView]:
        try:
            req = ListEventRunsRequest(project_id=project_id, recording_id=recording_id)
            res = self._engine.list_event_runs(req)
            runs = [
                EventRunDetailView(
                    event_run_id=r.event_run_id,
                    algorithm_id=r.algorithm_id,
                    created_at_utc=r.created_at_utc.isoformat() if hasattr(r.created_at_utc, "isoformat") else str(r.created_at_utc),
                    total_events=r.total_events,
                    provenance=ProvenanceView(
                        project_id=project_id,
                        recording_id=recording_id,
                        run_id=r.event_run_id,
                        algorithm_or_model=r.algorithm_id,
                        version=r.algorithm_version,
                        config_hash=r.parameters_sha256,
                        capability=CapabilityState.REAL,
                    ),
                    status=getattr(r, "status", "completed"),
                    input_data_kind=getattr(r, "input_data_kind", "canonical_raw"),
                    input_preprocess_run_id=getattr(r, "input_preprocess_run_id", None),
                )
                for r in res.event_runs
            ]
            return sorted(runs, key=_event_run_sort_key)
        except HeadGazeError as e:
            raise map_v01_error(e) from e

    def get_timeline_window(
        self,
        project_id: str,
        recording_id: str,
        event_run_id: str,
        start_us: int,
        duration_us: int,
        max_sample_points: int = 5000,
    ) -> EventTimelineWindow:
        try:
            res = self._engine.get_event_timeline_window(
                GetEventTimelineWindowRequest(
                    project_id=project_id,
                    recording_id=recording_id,
                    event_run_id=event_run_id,
                    start_us=start_us,
                    duration_us=duration_us,
                    max_sample_points=max_sample_points,
                )
            )
            return EventTimelineWindow(
                project_id=res.project_id,
                recording_id=res.recording_id,
                event_run_id=res.event_run_id,
                start_us=res.start_us,
                end_us=res.end_us,
                time_origin=res.time_origin,
                time_unit=res.time_unit,
                sample_points=tuple(
                    SamplePointView(
                        sample_id=s.sample_id,
                        t_session_us=s.t_session_us,
                        gaze_x_px=s.gaze_x_px,
                        gaze_y_px=s.gaze_y_px,
                        is_valid=s.is_valid,
                        event_type=s.event_type,
                        event_id=s.event_id,
                    )
                    for s in res.samples
                ),
                events=tuple(
                    EventSpanView(
                        event_id=e.event_id,
                        event_type=e.event_type,
                        start_us=e.start_us,
                        end_us=e.end_us,
                        duration_ms=e.duration_ms,
                        confidence=e.confidence,
                    )
                    for e in res.events
                ),
                sample_points_total=res.sample_points_total,
                sample_points_returned=res.sample_points_returned,
                sampling_strategy=res.sampling_strategy,
                input_data_kind=res.input_data_kind,
                input_preprocess_run_id=res.input_preprocess_run_id,
            )
        except HeadGazeError as e:
            raise map_v01_error(e) from e

    def get_event_qa_summary(
        self,
        project_id: str,
        recording_id: str,
        event_run_id: str,
    ) -> EventQASummaryView:
        try:
            res = self._engine.get_event_run_qa_summary(
                GetEventRunQASummaryRequest(
                    project_id=project_id,
                    recording_id=recording_id,
                    event_run_id=event_run_id,
                )
            )
            return EventQASummaryView(
                project_id=res.project_id,
                recording_id=res.recording_id,
                event_run_id=res.event_run_id,
                algorithm_id=res.algorithm_id,
                algorithm_version=res.algorithm_version,
                input_data_kind=res.input_data_kind,
                input_preprocess_run_id=res.input_preprocess_run_id,
                time_origin=res.time_origin,
                time_unit=res.time_unit,
                total_events=res.total_events,
                event_counts=dict(res.event_counts),
                duration_summary_ms=dict(res.duration_summary_ms),
                quality_metrics=tuple(
                    EventQualityMetricView(
                        metric_name=m.metric_name,
                        display_name=m.display_name,
                        value=m.value,
                        unit=m.unit,
                        denominator=m.denominator,
                        source=m.source,
                        available=m.available,
                        unavailable_reason=translate_core(m.unavailable_reason),
                    )
                    for m in res.quality_metrics
                ),
                data_availability=dict(res.data_availability),
                fixation_durations_ms=tuple(res.fixation_durations_ms),
                saccade_durations_ms=tuple(res.saccade_durations_ms),
                saccade_amplitudes_deg=tuple(res.saccade_amplitudes_deg),
                saccade_peak_velocities_deg_s=tuple(res.saccade_peak_velocities_deg_s),
                saccade_amplitudes=tuple(res.saccade_amplitudes),
                saccade_amplitude_unit=res.saccade_amplitude_unit,
                saccade_peak_velocities=tuple(res.saccade_peak_velocities),
                saccade_peak_velocity_unit=res.saccade_peak_velocity_unit,
                preprocessing_counts=res.preprocessing_counts,
            )
        except HeadGazeError as e:
            raise map_v01_error(e) from e

    def list_event_run_diagnostics(
        self,
        project_id: str,
        recording_id: str,
        event_run_id: str,
        limit: int = 100,
    ) -> list[DiagnosticLogEntryView]:
        try:
            res = self._engine.list_event_run_diagnostics(
                ListEventRunDiagnosticsRequest(
                    project_id=project_id,
                    recording_id=recording_id,
                    event_run_id=event_run_id,
                    limit=limit,
                )
            )
            return [
                DiagnosticLogEntryView(
                    created_at_utc=e.created_at_utc.isoformat()
                    if hasattr(e.created_at_utc, "isoformat") else str(e.created_at_utc),
                    task_id="",
                    run_id=e.run_id,
                    stage=e.stage,
                    level=e.level,
                    message_code=e.message_code,
                    message=e.message,
                )
                for e in res.entries
            ]
        except HeadGazeError as e:
            raise map_v01_error(e) from e

    def get_event_artifact_availability(
        self,
        project_id: str,
        recording_id: str,
        event_run_id: str,
    ) -> EventArtifactAvailabilityView:
        try:
            res = self._engine.get_event_artifact_availability(
                GetEventArtifactAvailabilityRequest(
                    project_id=project_id,
                    recording_id=recording_id,
                    event_run_id=event_run_id,
                )
            )
            return EventArtifactAvailabilityView(
                project_id=res.project_id,
                recording_id=res.recording_id,
                event_run_id=res.event_run_id,
                items=tuple(
                    EventArtifactAvailabilityItemView(
                        artifact_type=i.artifact_type,
                        display_name=i.display_name,
                        available=i.available,
                        reason=i.reason,
                        record_count=i.record_count,
                    )
                    for i in res.items
                ),
            )
        except HeadGazeError as e:
            raise map_v01_error(e) from e

    def get_recordings_eligibility(
        self,
        project_id: str,
    ) -> list[RecordingEligibilityView]:
        try:
            with self._eligibility_lock(project_id):
                source_values = tuple(
                    self._engine.list_sync_preview_recording_choices(
                        ListSyncPreviewRecordingChoicesRequest(project_id=project_id)
                    ).choices
                )
                source_by_recording = {source.recording_id: source for source in source_values}
                signature_parts: list[object] = []
                for source in source_values:
                    rec_id = str(source.recording_id)
                    rec_path = self._engine.recording_path(project_id, rec_id)
                    gaze_path = rec_path / "gaze_samples.parquet"
                    signature_parts.append(
                        (
                            rec_id,
                            self._eligibility_file_signature(gaze_path),
                            bool(source.video_available),
                        )
                    )
                cache_key = (project_id, tuple(signature_parts))
                with self._eligibility_cache_guard:
                    cached = self._eligibility_cache.get(cache_key)
                if cached is not None:
                    return list(cached)

                rec_views: list[RecordingEligibilityView] = []
                # The lightweight sync catalog enumerates recording identity
                # and video availability without probing or hashing scene media.
                for r_id in (str(source.recording_id) for source in source_values):
                    rec_path = self._engine.recording_path(project_id, r_id)
                    gaze_path = rec_path / "gaze_samples.parquet"
                    has_gaze = gaze_path.exists()
                    subject_id = r_id
                    duration_str = "—"
                    sampling_rate = 0.0
                    valid_percent = 0.0
                    invalid_percent = 0.0
                    gaze_readable = False
                    if has_gaze:
                        summary = self._engine.summarize_gaze_samples(gaze_path)
                        gaze_readable = summary.readable
                        if summary.subject_label:
                            subject_id = summary.subject_label
                        valid_percent = summary.valid_percent
                        invalid_percent = summary.invalid_percent
                        sampling_rate = summary.sampling_rate_hz
                        if summary.duration_us is not None:
                            total_seconds = summary.duration_us / 1_000_000.0
                            minutes, seconds = divmod(int(total_seconds), 60)
                            duration_str = f"{minutes // 60:02d}:{minutes % 60:02d}:{seconds:02d}"

                    source = source_by_recording.get(r_id)
                    video_available = bool(source and source.video_available)
                    is_ready = bool(has_gaze and gaze_readable)
                    reasons = []
                    if not has_gaze:
                        reasons.append(QCoreApplication.translate("V01EventAdapter", "gaze_samples.parquet missing"))
                    elif not gaze_readable:
                        reasons.append(QCoreApplication.translate("V01EventAdapter", "gaze_samples.parquet is empty or unreadable"))
                    if not video_available:
                        reasons.append(QCoreApplication.translate("V01EventAdapter", "scene video unavailable"))
                    rec_views.append(
                        RecordingEligibilityView(
                            recording_id=r_id,
                            subject_id=subject_id,
                            is_ready=is_ready,
                            gaze_available=gaze_readable,
                            video_duration_str=duration_str,
                            sampling_rate_hz=sampling_rate,
                            gaze_valid_percent=valid_percent,
                            invalid_samples_percent=invalid_percent,
                            status_reason="; ".join(reasons),
                        )
                    )
                with self._eligibility_cache_guard:
                    for old_key in tuple(self._eligibility_cache):
                        if old_key[0] == project_id and old_key != cache_key:
                            self._eligibility_cache.pop(old_key, None)
                    self._eligibility_cache[cache_key] = tuple(rec_views)
                return list(rec_views)
        except HeadGazeError as e:
            raise map_v01_error(e) from e
        except Exception as exc:
            raise UserError(
                "ELIGIBILITY_BACKEND_FAILED",
                QCoreApplication.translate("V01EventAdapter", "Cannot read recording eligibility"),
                str(exc),
                True,
            ) from exc

    def get_group_qa_summary(
        self,
        project_id: str,
        recording_ids: tuple[str, ...],
        batch_run_id: str | None = None,
    ) -> GroupQASummaryView:
        import json
        batch_results = {}
        batch_created_at = ""
        batch_status: str | None = None
        batch_id_to_report = batch_run_id or ""
        subject_by_recording: dict[str, str] = {}

        if recording_ids:
            try:
                subject_by_recording = {
                    item.recording_id: item.subject_id
                    for item in self.get_recordings_eligibility(project_id)
                    if item.subject_id
                }
            except Exception:
                # QA remains useful when eligibility metadata is unavailable; fall
                # back to the stable recording ID rather than inventing a subject.
                subject_by_recording = {}
        
        if batch_run_id:
            try:
                batch_file = self._engine.batch_run_file(project_id, batch_run_id)
                if batch_file.exists():
                    with open(batch_file, "r", encoding="utf-8") as f:
                        bdata = json.load(f)
                        batch_created_at = bdata.get("start_time_utc", "")
                        batch_status = str(bdata.get("status") or "").upper() or None
                        for res in bdata.get("recording_results", []):
                            batch_results[res["recording_id"]] = {
                                "status": res.get("status"),
                                "event_run_id": res.get("event_run_id"),
                                "error_message": res.get("error_message")
                            }
            except Exception:
                pass
                
        rows: list[RecordingResultRowView] = []
        fixations_list: list[int] = []
        durations_list: list[float] = []
        saccades_list: list[int] = []
        invalid_list: list[float] = []
        latest_run: EventRunDetailView | None = None

        for r_id in recording_ids:
            try:
                target_event_run_id = None
                batch_rec_status = None
                batch_rec_err = None
                
                if batch_run_id and r_id in batch_results:
                    bres = batch_results[r_id]
                    target_event_run_id = bres["event_run_id"]
                    batch_rec_status = bres["status"]
                    batch_rec_err = bres["error_message"]
                    if batch_rec_status == "COMPLETED" and not target_event_run_id:
                        batch_rec_status = "FAILED"
                        batch_rec_err = batch_rec_err or QCoreApplication.translate("V01EventAdapter", "Batch marked completed without an event run artifact")
                elif batch_run_id:
                    if batch_status in {"RUNNING", "PENDING"}:
                        batch_rec_status = "PENDING"
                        batch_rec_err = QCoreApplication.translate("V01EventAdapter", "Batch is still running or was interrupted before this result was persisted")
                    elif batch_status == "CANCELLED":
                        batch_rec_status = "CANCELLED"
                        batch_rec_err = QCoreApplication.translate("V01EventAdapter", "Batch was cancelled before this result was persisted")
                    else:
                        batch_rec_status = "FAILED"
                        batch_rec_err = QCoreApplication.translate("V01EventAdapter", "No result was persisted for this recording in the batch run")

                if not batch_run_id and not target_event_run_id:
                    runs = self.list_event_runs(project_id, r_id)
                    if runs:
                        latest_run = runs[-1]
                        target_event_run_id = latest_run.event_run_id
                else:
                    try:
                        rdet = self.get_event_run(project_id, r_id, target_event_run_id)
                        latest_run = latest_run or rdet
                    except Exception:
                        pass
                        
                if target_event_run_id and (not batch_rec_status or batch_rec_status == "COMPLETED"):
                    qa = self.get_event_qa_summary(project_id, r_id, target_event_run_id)
                    fix_cnt = int(qa.event_counts.get("fixation", 0))
                    sac_cnt = int(qa.event_counts.get("saccade", 0))
                    dur_ms = float(np.mean(qa.fixation_durations_ms)) if qa.fixation_durations_ms else 0.0
                    invalid_metric = next(
                        (m for m in qa.quality_metrics if m.metric_name == "invalid_sample_ratio" and m.value is not None),
                        None,
                    )
                    inv_pct = float(invalid_metric.value * 100.0) if invalid_metric is not None else 0.0
                    
                    status = "Completed"
                    warning = ""
                    if inv_pct > 15.0:
                        status = "Warning"
                        warning = QCoreApplication.translate("V01EventAdapter", "High invalid samples ({inv_pct:.1f}%)").format(inv_pct=inv_pct)
                    elif fix_cnt < 50:
                        status = "Warning"
                        warning = QCoreApplication.translate("V01EventAdapter", "Unusually low fixation count ({fix_cnt})").format(fix_cnt=fix_cnt)

                    dur_str = "—"
                    if getattr(qa, "time_window_us", None) and len(qa.time_window_us) == 2:
                        total_sec = max(0, qa.time_window_us[1] - qa.time_window_us[0]) / 1_000_000.0
                        mins, secs = divmod(int(total_sec), 60)
                        dur_str = f"{mins // 60:02d}:{mins % 60:02d}:{secs:02d}"

                    row = RecordingResultRowView(
                        subject_id=subject_by_recording.get(r_id, r_id),
                        recording_id=r_id,
                        duration_str=dur_str,
                        fixations_count=fix_cnt,
                        saccades_count=sac_cnt,
                        mean_fix_dur_ms=dur_ms,
                        invalid_percent=inv_pct,
                        status=status,
                        warning_reason=warning,
                        event_run_id=target_event_run_id,
                    )
                    rows.append(row)
                    fixations_list.append(fix_cnt)
                    durations_list.append(dur_ms)
                    saccades_list.append(sac_cnt)
                    invalid_list.append(inv_pct)
                elif batch_run_id and batch_rec_status:
                    status = {
                        "PENDING": "Pending",
                        "RUNNING": "Running",
                        "CANCELLED": "Cancelled",
                        "FAILED": "Failed",
                    }.get(str(batch_rec_status).upper(), "Pending")
                    warning = batch_rec_err or QCoreApplication.translate("V01EventAdapter", "Batch target status: {batch_rec_status}").format(batch_rec_status=batch_rec_status)
                    row = RecordingResultRowView(
                        subject_id=subject_by_recording.get(r_id, r_id),
                        recording_id=r_id,
                        duration_str="—",
                        fixations_count=0,
                        saccades_count=0,
                        mean_fix_dur_ms=0.0,
                        invalid_percent=0.0,
                        status=status,
                        warning_reason=warning,
                        event_run_id=target_event_run_id or "",
                    )
                    rows.append(row)
            except Exception:
                # Keep tracking failed rows if we are in batch mode
                if batch_run_id:
                    row = RecordingResultRowView(
                        subject_id=subject_by_recording.get(r_id, r_id),
                        recording_id=r_id,
                        duration_str="—",
                        fixations_count=0,
                        saccades_count=0,
                        mean_fix_dur_ms=0.0,
                        invalid_percent=0.0,
                        status="Failed",
                        warning_reason=QCoreApplication.translate("V01EventAdapter", "Could not retrieve run data"),
                        event_run_id="",
                    )
                    rows.append(row)
                continue

        if not rows:
            return GroupQASummaryView(
                batch_run_id=batch_id_to_report,
                created_at_utc=batch_created_at,
                total_recordings=len(recording_ids),
                completed_count=0,
                warning_count=0,
                failed_count=0,
                median_fixations=None,
                fixations_range=None,
                fixations_bins=(),
                median_fix_dur=None,
                fix_dur_range=None,
                fix_dur_bins=(),
                median_saccades=None,
                saccades_range=None,
                saccades_bins=(),
                median_invalid_pct=None,
                invalid_range=None,
                invalid_bins=(),
                recordings_needing_review=(),
                recordings=(),
                latest_event_run=None,
                is_ready_for_analysis=False,
                gatekeeping_reason=QCoreApplication.translate("V01EventAdapter", "No completed event runs are available"),
                metric_unavailable_reasons={
                    "fixations": QCoreApplication.translate("V01EventAdapter", "No completed event run contains fixation metrics"),
                    "fixation_duration": QCoreApplication.translate("V01EventAdapter", "No completed event run contains fixation-duration metrics"),
                    "saccades": QCoreApplication.translate("V01EventAdapter", "No completed event run contains saccade metrics"),
                    "invalid_samples": QCoreApplication.translate("V01EventAdapter", "No completed event run contains invalid-sample metrics"),
                },
            )

        def _calc_bins(data: list[float | int], n_bins: int = 10) -> tuple[int, ...]:
            if not data:
                return ()
            if min(data) == max(data):
                return tuple([len(data)] + [0] * (n_bins - 1))
            h, _ = np.histogram(data, bins=n_bins)
            return tuple(int(x) for x in h)

        warns = tuple(r for r in rows if r.status == "Warning")
        comps = [r for r in rows if r.status == "Completed"]
        fails = [r for r in rows if r.status == "Failed"]
        
        # Incomplete batches are not failures.  Only an explicit failed result,
        # or a missing result from a terminal batch, contributes to failed_count.
        failed_count = len(fails)
        if batch_run_id and batch_status not in {"RUNNING", "PENDING"}:
            failed_count += len(recording_ids) - len(rows)

        metric_reasons = {}
        if not fixations_list:
            metric_reasons["fixations"] = QCoreApplication.translate("V01EventAdapter", "No completed event run contains fixation metrics")
        if not durations_list:
            metric_reasons["fixation_duration"] = QCoreApplication.translate("V01EventAdapter", "No completed event run contains fixation-duration metrics")
        if not saccades_list:
            metric_reasons["saccades"] = QCoreApplication.translate("V01EventAdapter", "No completed event run contains saccade metrics")
        if not invalid_list:
            metric_reasons["invalid_samples"] = QCoreApplication.translate("V01EventAdapter", "No completed event run contains invalid-sample metrics")
        
        if not batch_id_to_report:
            batch_id_to_report = latest_run.event_run_id if latest_run else (rows[0].event_run_id if rows else "")
        if not batch_created_at:
            batch_created_at = latest_run.created_at_utc if latest_run else ""

        return GroupQASummaryView(
            batch_run_id=batch_id_to_report,
            created_at_utc=batch_created_at,
            total_recordings=len(recording_ids),
            completed_count=len(comps),
            warning_count=len(warns),
            failed_count=failed_count,
            median_fixations=float(np.median(fixations_list)) if fixations_list else None,
            fixations_range=(min(fixations_list), max(fixations_list)) if fixations_list else None,
            fixations_bins=_calc_bins(fixations_list),
            median_fix_dur=float(np.median(durations_list)) if durations_list else None,
            fix_dur_range=(int(min(durations_list)), int(max(durations_list))) if durations_list else None,
            fix_dur_bins=_calc_bins(durations_list),
            median_saccades=float(np.median(saccades_list)) if saccades_list else None,
            saccades_range=(min(saccades_list), max(saccades_list)) if saccades_list else None,
            saccades_bins=_calc_bins(saccades_list),
            median_invalid_pct=float(np.median(invalid_list)) if invalid_list else None,
            invalid_range=(float(min(invalid_list)), float(max(invalid_list))) if invalid_list else None,
            invalid_bins=_calc_bins(invalid_list),
            recordings_needing_review=warns + tuple(fails),
            recordings=tuple(sorted(
                rows,
                key=lambda row: ({
                    "Failed": 0,
                    "Cancelled": 1,
                    "Pending": 2,
                    "Running": 2,
                    "Warning": 3,
                    "Completed": 4,
                }.get(row.status, 2), row.recording_id),
            )),
            latest_event_run=latest_run,
            is_ready_for_analysis=len(comps) > 0,
            gatekeeping_reason=(
                ""
                if len(comps) > 0
                else (
                    QCoreApplication.translate("V01EventAdapter", "Batch is still running or incomplete")
                    if batch_status in {"RUNNING", "PENDING"}
                    else QCoreApplication.translate("V01EventAdapter", "No successfully completed recordings")
                )
            ),
            metric_unavailable_reasons=metric_reasons,
        )
