from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from headgaze_v01.api.contracts import (
    GetSyncVideoPairRequest,
    GetSyncGazeTransferWindowRequest,
    GetSyncOverlayWindowRequest,
    GetSyncPreviewSettingsRequest,
    GetSyncPreviewSourceRequest,
    ListSyncPreviewRecordingChoicesRequest,
    ListEventRunsRequest,
    ListSyncPreviewSourcesRequest,
    RunSyncAlignmentRequest,
    RunSyncGazeTransferRequest,
    SaveSyncPreviewSettingsRequest,
    SyncPreviewSettingsDTO,
    BuildExternalAnalysisSourceRequest,
)
from headgaze_v01.api.engine import HeadGazeEngine
from headgaze_v01.api.errors import ErrorCode, HeadGazeError
from headgaze_v01.api.sync import VENDOR_EVENT_SUMMARY_VERSION

from hmet_analyzer.application.dto.analysis import EventRunDetailView, ProvenanceView
from hmet_analyzer.application.dto.common import CapabilityState, ProgressSink, ProgressView
from hmet_analyzer.application.dto.sync_preview import (
    AlignmentResultView,
    EventSourceOptionView,
    ExternalAnalysisSourceDescriptorView,
    FrameOverlaySampleView,
    FrameOverlayWindowView,
    FrameTimelineEntryView,
    GazeTransferRequestView,
    GazeTransferResultView,
    GazeTransferSampleView,
    RecordingVideoChoiceView,
    SceneVideoDescriptorView,
    SyncAlignmentRequestView,
    SyncPreviewSettingsView,
    SyncVideoPairView,
    SourceIdentityVerificationView,
)

from hmet_analyzer.application.ports.sync_preview_port import SyncPreviewPort
from hmet_analyzer.application.ports.cancellation_port import CancellationPort
from hmet_analyzer.infrastructure.v01.cancellation_adapter import to_v01_cancellation_token
from hmet_analyzer.infrastructure.v01.error_mapper import map_v01_error
from hmet_analyzer.infrastructure.logging.logger import log_event



import threading
from hmet_analyzer.application.core_text import translate_core
from PySide6.QtCore import QCoreApplication

_CHOICES_CACHE: dict[tuple[str, tuple[object, ...]], list[RecordingVideoChoiceView]] = {}
_CHOICES_LOCK = threading.Lock()
_CHOICES_FLIGHT_LOCKS: dict[str, threading.Lock] = {}

# Catalog summaries for the vendor-native event source option.  Only the
# group count is cached (an int per recording), never full events/
# membership/crosswalk tables.  Entries are keyed by the canonical parquet's
# (size, mtime_ns) signature: canonical gaze tables are immutable after
# import, so any signature change invalidates the entry; the LRU bound keeps
# a 40-recording project from growing the catalog without limit.
_VENDOR_SUMMARY_LOCK = threading.Lock()
_VENDOR_SUMMARY_COMPUTE_LOCK = threading.Lock()
_VENDOR_SUMMARY_CACHE: dict[tuple, int] = {}
_VENDOR_SUMMARY_CACHE_MAX_ENTRIES = 64


class V01SyncPreviewAdapter(SyncPreviewPort):
    """Adapter bridging HeadGazeEngine sync preview APIs to SyncPreviewPort."""

    def __init__(self, engine: HeadGazeEngine) -> None:
        self._engine = engine

    def verify_source_identity(
        self,
        project_id: str,
        recording_id: str,
        progress: ProgressSink,
        cancellation: CancellationPort | None = None,
    ) -> SourceIdentityVerificationView:
        try:
            token = to_v01_cancellation_token(cancellation)

            def _v01_progress(event) -> None:
                progress(ProgressView(
                    task_id=event.job_id,
                    stage=event.stage,
                    completed=event.completed_units,
                    total=event.total_units,
                    percent=event.percent,
                    message=event.message_code,
                ))

            result = self._engine.verify_relative_media_identity(
                project_id,
                recording_id,
                cancellation=token,
                progress_callback=_v01_progress,
            )
            return SourceIdentityVerificationView(
                project_id=result.project_id,
                recording_id=result.recording_id,
                total_files=result.total_files,
                total_bytes=result.total_bytes,
                source_hash_sha256=result.source_hash_sha256,
                media_files_verified=result.media_files_verified,
                copied_files_verified=result.copied_files_verified,
            )
        except HeadGazeError as error:
            raise map_v01_error(error) from error

    def _canonical_sync_root(self, project_id: str, recording_id: str) -> Path | None:
        """Canonical derived-runs root; a probe failure hides canonical markers only."""
        try:
            return self._engine.canonical_derived_runs_root(project_id)
        except Exception as error:
            log_event(
                "sync_preview.adapter.derived_runs_root_probe_failed",
                "Canonical derived-runs root probe failed; canonical sync mapping markers are invisible",
                level="INFO",
                exc=error,
                project_id=project_id,
                recording_id=recording_id,
            )
            return None

    def _has_project_sync_mapping(self, project_id: str, recording_id: str) -> bool:
        canonical_root = self._canonical_sync_root(project_id, recording_id)
        return self._engine.has_project_sync_mapping(project_id, recording_id, canonical_root)

    def _has_completed_sync_transfer(
        self, project_id: str, recording_id: str, rec_dir: Path
    ) -> bool:
        canonical_root = self._canonical_sync_root(project_id, recording_id)
        checker = getattr(self._engine, "has_completed_sync_gaze_transfer", None)
        if callable(checker):
            return bool(checker(project_id, recording_id, rec_dir, canonical_root))
        return self.get_gaze_transfer(project_id, recording_id) is not None

    def _get_recs_signature(self, recs_dir: Path) -> tuple[object, ...]:
        def _on_scan_error(error: OSError) -> None:
            log_event(
                "sync_preview.adapter.recordings_signature_scan_failed",
                "Recordings directory scan failed; choice caching is disabled for this request",
                level="DEBUG",
                exc=error,
                recordings_dir=str(recs_dir),
            )

        return self._engine.recordings_signature(recs_dir, on_error=_on_scan_error)

    def refresh_recording_choices(self, project_id: str) -> list[RecordingVideoChoiceView]:
        """Read the choices again; the cache key does not cover sync results."""
        with _CHOICES_LOCK:
            flight_lock = _CHOICES_FLIGHT_LOCKS.setdefault(project_id, threading.Lock())
        # Wait for a running read, so it cannot put its older answer back.
        with flight_lock:
            with _CHOICES_LOCK:
                for old_key in tuple(_CHOICES_CACHE):
                    if old_key[0] == project_id:
                        _CHOICES_CACHE.pop(old_key, None)
        return self.list_recording_choices(project_id)

    def list_recording_choices(self, project_id: str) -> list[RecordingVideoChoiceView]:
        recs_dir = self._engine.recordings_dir(project_id)

        sig = self._get_recs_signature(recs_dir) if recs_dir else ()
        cache_key = (project_id, sig)

        with _CHOICES_LOCK:
            flight_lock = _CHOICES_FLIGHT_LOCKS.setdefault(project_id, threading.Lock())
            if sig and cache_key in _CHOICES_CACHE:
                return list(_CHOICES_CACHE[cache_key])

        with flight_lock:
            with _CHOICES_LOCK:
                if sig and cache_key in _CHOICES_CACHE:
                    return list(_CHOICES_CACHE[cache_key])

            result = self._list_recording_choices_uncached(project_id)

            with _CHOICES_LOCK:
                if sig:
                    for old_key in tuple(_CHOICES_CACHE):
                        if old_key[0] == project_id:
                            _CHOICES_CACHE.pop(old_key, None)
                    _CHOICES_CACHE[cache_key] = list(result)
            return result

    def _list_recording_choices_uncached(self, project_id: str) -> list[RecordingVideoChoiceView]:
        list_choices = getattr(self._engine, "list_sync_preview_recording_choices", None)
        if callable(list_choices):
            try:
                response = list_choices(
                    ListSyncPreviewRecordingChoicesRequest(project_id=project_id)
                )
            except HeadGazeError as err:
                raise map_v01_error(err) from err
            return [
                RecordingVideoChoiceView(
                    project_id=choice.project_id,
                    recording_id=choice.recording_id,
                    display_label=choice.display_label,
                    video_available=choice.scene_video_present,
                    event_run_available=choice.event_run_available,
                    unavailable_reason=choice.unavailable_reason,
                    has_external_video=choice.has_external_video,
                    mapping_available=choice.mapping_available,
                    sync_transfer_available=bool(
                        getattr(choice, "sync_transfer_available", False)
                    ),
                )
                for choice in response.choices
            ]

        # Keep the legacy discovery path for older injected engine adapters.
        # Production HeadGazeEngine instances expose the lightweight API above.
        try:

            recs_dir = self._engine.recordings_dir(project_id)
            if recs_dir is not None and recs_dir.exists():
                choices = []
                for r in self._engine.legacy_recording_directories(recs_dir):
                    rec_id = r.name
                    display_label = self._engine.manifest_display_label(r, rec_id)
                    has_scene = self._engine.has_scene_video_file(r)
                    has_ext = self._engine.has_sync_preview_external_candidate(r)
                    has_mapping = self._engine.aoi_mapping_marker(r, include_masks=True)
                    if self._engine.sync_mapping_marker(r):
                        has_mapping = True
                    has_mapping = has_mapping or self._has_project_sync_mapping(
                        project_id, rec_id
                    )
                    has_sync_transfer = (
                        self._engine.has_ready_analysis_source(r)
                        or self._has_completed_sync_transfer(project_id, rec_id, r)
                    )

                    try:
                        has_event_source = self._has_event_source_fast(project_id, rec_id, r)
                    except Exception:
                        # Recording discovery remains usable when an
                        # optional event artifact is malformed; the
                        # recording load will expose the precise source
                        # error through the typed selector.
                        has_event_source = False

                    choices.append(
                        RecordingVideoChoiceView(
                            project_id=project_id,
                            recording_id=rec_id,
                            display_label=display_label,
                            video_available=has_scene,
                            event_run_available=has_event_source,
                            unavailable_reason=(
                                None
                                if has_scene
                                else QCoreApplication.translate("V01SyncPreviewAdapter", "Scene video not found")
                            ),
                            has_external_video=has_ext,
                            mapping_available=has_mapping,
                            sync_transfer_available=has_sync_transfer,
                        )
                    )
                if choices:
                    return choices

            resp = self._engine.list_sync_preview_sources(
                ListSyncPreviewSourcesRequest(project_id=project_id)
            )
            choices = []
            for s in resp.sources:
                has_ext = False
                has_mapping = False
                has_sync_transfer = False
                has_event_source = bool(s.event_run_available)
                try:
                    rec_dir = self._engine.recording_path(project_id, s.recording_id)
                    has_ext = self._engine.has_sync_preview_external_candidate(rec_dir)
                    if self._engine.aoi_mapping_marker(rec_dir, include_masks=True):
                        has_mapping = True
                    if self._engine.sync_mapping_marker(rec_dir):
                        has_mapping = True
                    has_mapping = has_mapping or self._has_project_sync_mapping(
                        project_id, s.recording_id
                    )
                    has_sync_transfer = (
                        self._engine.has_ready_analysis_source(rec_dir)
                        or self._has_completed_sync_transfer(
                            project_id, s.recording_id, rec_dir
                        )
                    )
                    has_event_source = self._has_event_source_fast(
                        project_id, s.recording_id, rec_dir
                    )
                except Exception:
                    pass
                choices.append(
                    RecordingVideoChoiceView(
                        project_id=s.project_id,
                        recording_id=s.recording_id,
                        display_label=s.display_label,
                        video_available=s.video_available,
                        event_run_available=has_event_source,
                        unavailable_reason=s.unavailable_reason,
                        has_external_video=has_ext,
                        mapping_available=has_mapping,
                        sync_transfer_available=has_sync_transfer,
                    )
                )
            return choices
        except HeadGazeError as err:
            raise map_v01_error(err) from err

    def _has_event_source_fast(
        self,
        project_id: str,
        recording_id: str,
        rec_path: Path,
    ) -> bool:
        """Fast check for event sources without parsing complete canonical gaze Parquet."""
        # 1. Check completed EventRuns from derived runs
        try:
            runs = self.list_completed_event_runs(project_id, recording_id)
            if runs:
                return True
        except Exception:
            pass

        # 2. Check derived events/event_runs directory markers
        if self._engine.has_event_directory_marker(rec_path):
            return True

        # 3. Check canonical gaze_samples.parquet metadata for vendor event columns
        return self._engine.has_canonical_vendor_event_columns(rec_path)


    def get_scene_video(self, project_id: str, recording_id: str) -> SceneVideoDescriptorView:
        try:
            source = self._engine.get_sync_preview_source(
                GetSyncPreviewSourceRequest(
                    project_id=project_id,
                    recording_id=recording_id,
                )
            )
            return self._source_view(source)

        except HeadGazeError as err:
            raise map_v01_error(err) from err

    @staticmethod
    def _source_view(source) -> SceneVideoDescriptorView:
        return SceneVideoDescriptorView(
            project_id=source.project_id,
            recording_id=source.recording_id,
            display_label=source.display_label,
            local_video_path=source.local_video_path,
            file_name=source.file_name,
            width_px=source.width_px,
            height_px=source.height_px,
            duration_us=source.duration_us,
            fps=source.fps,
            total_frames=source.total_frames,
            frame_index_base=source.frame_index_base,
            video_sha256=source.video_sha256,
            video_available=source.video_available,
            unavailable_reason=source.unavailable_reason,
            frame_count_source=source.frame_count_source,
            frame_count_exact=source.frame_count_exact,
            video_fingerprint_source=source.video_fingerprint_source,
            video_fingerprint_reliable=source.video_fingerprint_reliable,
            storage_mode=source.storage_mode,
            source_identity_status=source.source_identity_status,
            analysis_source_id="original_scene",
        )

    def get_video_pair(self, project_id: str, recording_id: str) -> SyncVideoPairView:
        try:
            dto = self._engine.get_sync_video_pair(
                GetSyncVideoPairRequest(project_id=project_id, recording_id=recording_id)
            )
            has_mapping = False
            has_analysis_source = False
            try:
                rec_dir = self._engine.recording_path(project_id, recording_id)
                if self._engine.has_ready_analysis_source(rec_dir):
                    has_analysis_source = True
                    has_mapping = True
                else:
                    has_mapping = self._has_completed_sync_transfer(
                        project_id, recording_id, rec_dir
                    )
            except Exception as error:
                log_event(
                    "sync_preview.adapter.video_pair_availability_probe_failed",
                    "Mapping/analysis-source availability probe failed; the pair may under-report availability",
                    level="WARNING",
                    exc=error,
                    project_id=project_id,
                    recording_id=recording_id,
                )
            return SyncVideoPairView(
                project_id=dto.project_id,
                recording_id=dto.recording_id,
                scene=self._source_view(dto.scene),
                action=self._source_view(dto.action) if dto.action is not None else None,
                availability=dto.availability,
                unavailable_reason=dto.unavailable_reason,
                provenance=dto.provenance,
                has_mapping=has_mapping,
                has_analysis_source=has_analysis_source,
                external_video_link=str(getattr(dto, "external_video_link", "none") or "none"),
                linked_file_name=getattr(dto, "linked_file_name", None),
            )
        except HeadGazeError as err:
            raise map_v01_error(err) from err

    def link_external_video(self, project_id: str, recording_id: str, video_path: str) -> str:
        try:
            name = self._engine.link_external_video(project_id, recording_id, video_path)
        except HeadGazeError as err:
            raise map_v01_error(err) from err
        self._forget_choices(project_id)
        return name

    def unlink_external_video(self, project_id: str, recording_id: str) -> None:
        try:
            self._engine.unlink_external_video(project_id, recording_id)
        except HeadGazeError as err:
            raise map_v01_error(err) from err
        self._forget_choices(project_id)

    @staticmethod
    def _forget_choices(project_id: str) -> None:
        # The recordings-folder signature does not see the link file.
        with _CHOICES_LOCK:
            for old_key in tuple(_CHOICES_CACHE):
                if old_key[0] == project_id:
                    _CHOICES_CACHE.pop(old_key, None)

    def run_alignment(
        self,
        request: SyncAlignmentRequestView,
        progress: ProgressSink,
        cancellation: CancellationPort | None = None,
    ) -> AlignmentResultView:
        try:
            v01_token = to_v01_cancellation_token(cancellation)

            def _v01_cb(evt) -> None:
                progress(ProgressView(
                    task_id=evt.job_id,
                    stage=evt.stage,
                    completed=evt.completed_units,
                    total=evt.total_units,
                    percent=evt.percent,
                    message={
                        "sync.prepare_scene_timing": QCoreApplication.translate("V01SyncPreviewAdapter", "Reading scene video timestamps…"),
                        "sync.prepare_action_timing": QCoreApplication.translate("V01SyncPreviewAdapter", "Reading external video timestamps…"),
                        "sync.extract_motion": QCoreApplication.translate("V01SyncPreviewAdapter", "Sampling video frames…"),
                        "sync.feature_motion": QCoreApplication.translate("V01SyncPreviewAdapter", "Computing motion features…"),
                        "sync.lag_scan": QCoreApplication.translate("V01SyncPreviewAdapter", "Searching for the time offset…"),
                        "sync.dtw_refinement": QCoreApplication.translate("V01SyncPreviewAdapter", "Computing frame-by-frame time drift…"),
                        "sync.checkpoint_alignment": QCoreApplication.translate("V01SyncPreviewAdapter", "Correcting segment drift…"),
                        "sync.build_frame_map": QCoreApplication.translate("V01SyncPreviewAdapter", "Building the frame-to-frame map…"),
                        "sync.write_frame_map": QCoreApplication.translate("V01SyncPreviewAdapter", "Saving the frame-to-frame CSV…"),
                        "sync.completed": QCoreApplication.translate("V01SyncPreviewAdapter", "Frame-to-frame CSV generated; waiting for confirmation."),
                    }.get(evt.message_code, evt.message_code),
                ))

            dto = self._engine.run_sync_alignment(
                RunSyncAlignmentRequest(
                    project_id=request.project_id,
                    recording_id=request.recording_id,
                    method=request.method,
                    sample_fps=request.sample_fps,
                    feature_max_side=request.feature_max_side,
                    max_offset_sec=request.max_offset_sec,
                    min_overlap_sec=request.min_overlap_sec,
                    dtw_warp_sec=request.dtw_warp_sec,
                    dtw_step_penalty=request.dtw_step_penalty,
                    initial_window_sec=request.initial_window_sec,
                    enable_checkpoints=request.enable_checkpoints,
                    checkpoint_interval_sec=request.checkpoint_interval_sec,
                    checkpoint_window_sec=request.checkpoint_window_sec,
                    min_motion_sigma=request.min_motion_sigma,
                    output_dir=request.output_dir,
                ),
                cancellation=v01_token,
                progress_callback=_v01_cb,
            )
            return AlignmentResultView(
                project_id=dto.project_id,
                recording_id=dto.recording_id,
                method=dto.method,
                status=dto.status,
                scene_video=dto.scene_video,
                action_video=dto.action_video,
                scene_fps=dto.scene_fps,
                action_fps=dto.action_fps,
                scene_frame_count=dto.scene_frame_count,
                action_frame_count=dto.action_frame_count,
                scene_duration_sec=dto.scene_duration_sec,
                action_duration_sec=dto.action_duration_sec,
                sample_fps=dto.sample_fps,
                direction=dto.direction,
                coarse_lag_sec=dto.coarse_lag_sec,
                coarse_correlation=dto.coarse_correlation,
                coarse_peak_margin=dto.coarse_peak_margin,
                dtw_mean_cost=dto.dtw_mean_cost,
                dtw_path_length=dto.dtw_path_length,
                scene_path_coverage=dto.scene_path_coverage,
                action_path_coverage=dto.action_path_coverage,
                action_time_per_scene_time=dto.action_time_per_scene_time,
                action_time_at_scene_zero_sec=dto.action_time_at_scene_zero_sec,
                action_frame_at_scene_zero=dto.action_frame_at_scene_zero,
                scene_time_at_action_zero_sec=dto.scene_time_at_action_zero_sec,
                scene_frame_at_action_zero=dto.scene_frame_at_action_zero,
                start_order=dto.start_order,
                fit_rmse_sec=dto.fit_rmse_sec,
                fit_mad_sec=dto.fit_mad_sec,
                confidence=dto.confidence,
                frame_index_base=dto.frame_index_base,
                time_unit=dto.time_unit,
                coordinate_space=dto.coordinate_space,
                output_dir=dto.output_dir,
                diagnostic_files=dto.diagnostic_files,
                ambiguity_reason=dto.ambiguity_reason,
                notes=tuple(dto.notes),
                **self._frame_sync_map_view_fields(dto),
            )
        except HeadGazeError as err:
            raise map_v01_error(err) from err

    def confirm_alignment(self, alignment: AlignmentResultView) -> AlignmentResultView:
        """Save the chosen exact map (or an edited affine map) before applying it."""
        try:
            artifacts = self._engine.prepare_sync_alignment_confirmation(
                project_id=alignment.project_id,
                recording_id=alignment.recording_id,
                action_time_per_scene_time=alignment.action_time_per_scene_time,
                action_time_at_scene_zero_sec=alignment.action_time_at_scene_zero_sec,
                output_dir=alignment.output_dir,
                diagnostic_files=alignment.diagnostic_files,
                frame_sync_map_error=alignment.frame_sync_map_error,
            )
            confirmed = replace(
                alignment, status="ok", output_dir=artifacts.output_dir,
                diagnostic_files=artifacts.diagnostic_files, accepted=True,
                **artifacts.frame_sync_map_fields,
            )
            # Publish the result last: no failed confirmation is returned/applied.
            payload = self._alignment_dto(confirmed).model_dump(mode="json")
            payload["accepted"] = True
            self._engine.write_sync_alignment_result(artifacts.output_dir, payload)
            return confirmed
        except HeadGazeError as err:
            raise map_v01_error(err) from err
        except (OSError, ValueError, TypeError) as err:
            from hmet_analyzer.application.errors import UserError
            raise UserError(
                code="SYNC_CONFIRMATION_FAILED", title=QCoreApplication.translate("V01SyncPreviewAdapter", "Cannot save the frame-by-frame confirmation"),
                message=str(err), retryable=True,
            ) from err

    def run_gaze_transfer(
        self,
        request: GazeTransferRequestView,
        progress: ProgressSink,
        cancellation: CancellationPort | None = None,
    ) -> GazeTransferResultView:
        try:
            v01_token = to_v01_cancellation_token(cancellation)

            def _v01_cb(evt) -> None:
                progress(ProgressView(
                    task_id=evt.job_id,
                    stage=evt.stage,
                    completed=evt.completed_units,
                    total=evt.total_units,
                    percent=evt.percent,
                    message=evt.message_code,
                ))

            alignment = request.alignment
            if alignment.action_time_per_scene_time is None or alignment.action_time_at_scene_zero_sec is None:
                raise HeadGazeError(
                    code=ErrorCode.INVALID_ARGUMENT,
                    message=QCoreApplication.translate("V01SyncPreviewAdapter", "An accepted affine time map is required before gaze transfer."),
                )
            dto = self._engine.run_sync_gaze_transfer(
                RunSyncGazeTransferRequest(
                    project_id=request.project_id,
                    recording_id=request.recording_id,
                    alignment=self._alignment_dto(alignment),
                    output_dir=request.output_dir or "",
                    method=request.method,
                    model_root=request.model_root,
                    device=request.device,
                    mapping_phase=request.mapping_phase,
                    mapping_mode=request.mapping_mode,
                    mapping_output_profile=request.mapping_output_profile,
                    local_homography_ransac_threshold_norm=request.local_homography_ransac_threshold_norm,
                    mast3r_input_size=int(request.mast3r_input_size),
                    mast3r_precision=str(request.mast3r_precision),
                    enable_cotracker=request.enable_cotracker,
                    render_videos=request.render_videos,
                    save_debug_frames=request.save_debug_frames,
                    event_run_id=request.event_run_id,
                    event_source_kind=request.event_source_kind,
                    event_source_id=request.event_source_id,
                ),
                cancellation=v01_token,
                progress_callback=_v01_cb,
            )
            return GazeTransferResultView(
                project_id=dto.project_id,
                recording_id=dto.recording_id,
                status=dto.status,
                alignment_accepted=dto.alignment_accepted,
                external_gaze_available=dto.external_gaze_available,
                method=dto.method,
                model_version=dto.model_version,
                valid_sample_count=dto.valid_sample_count,
                total_sample_count=dto.total_sample_count,
                output_dir=dto.output_dir,
                result_csv=dto.result_csv,
                transfer_run_id=dto.transfer_run_id,
                source_id=dto.source_id,
                source_ready=dto.source_ready,
                manifest_path=dto.manifest_path,
                fixation_transfer_csv=dto.fixation_transfer_csv,
                event_time_projection_csv=dto.event_time_projection_csv,
                fixation_display_points_csv=dto.fixation_display_points_csv,
                display_export_video=dto.display_export_video,
                display_export_error=dto.display_export_error,
                event_run_id=dto.event_run_id,
                event_source_kind=dto.event_source_kind,
                event_source_id=dto.event_source_id,
                event_projection_id=dto.event_projection_id,
                alignment_id=dto.alignment_id,
                unavailable_reason=dto.unavailable_reason,
                provenance=dto.provenance,
                notes=tuple(dto.notes),
            )
        except HeadGazeError as err:
            raise map_v01_error(err) from err

    def get_external_gaze_window(
        self,
        project_id: str,
        recording_id: str,
        start_frame_index: int,
        frame_count: int,
        transfer_output_dir: str | None = None,
    ) -> tuple[GazeTransferSampleView, ...]:
        if not transfer_output_dir:
            return ()
        try:
            response = self._engine.get_sync_gaze_transfer_window(
                GetSyncGazeTransferWindowRequest(
                    project_id=project_id,
                    recording_id=recording_id,
                    output_dir=transfer_output_dir,
                    start_frame_index=start_frame_index,
                    frame_count=frame_count,
                )
            )
            return tuple(
                GazeTransferSampleView(
                    scene_frame_index=item.scene_frame_index,
                    action_frame_index=item.action_frame_index,
                    scene_time_us=item.scene_time_us,
                    action_time_us=item.action_time_us,
                    gaze_x=item.gaze_x,
                    gaze_y=item.gaze_y,
                    gaze_valid=item.gaze_valid,
                    event_type=item.event_type,
                    candidate_available=item.candidate_available,
                    mapping_valid=item.mapping_valid,
                    method=item.method,
                    match_confidence=item.match_confidence,
                    track_confidence=item.track_confidence,
                    mapping_confidence=item.mapping_confidence,
                    confidence_level=item.confidence_level,
                    manual_review_required=item.manual_review_required,
                    evidence_backed=item.evidence_backed,
                    mapping_reason=item.mapping_reason,
                    rejection_reason=item.rejection_reason,
                    sample_id=item.sample_id,
                    event_id=item.event_id,
                    transfer_fixation_id=item.transfer_fixation_id,
                    is_synthetic=item.is_synthetic,
                    display_only=item.display_only,
                    exclude_from_statistics=item.exclude_from_statistics,
                    source_sample_ids=tuple(item.source_sample_ids),
                    display_method=item.display_method,
                    display_time_us=item.display_time_us,
                )
                for item in response.samples
            )
        except HeadGazeError as err:
            raise map_v01_error(err) from err

    def get_alignment(
        self, project_id: str, recording_id: str
    ) -> AlignmentResultView | None:
        try:
            rec_dir = self._engine.recording_path(project_id, recording_id)
            canonical_root = self._canonical_sync_root(project_id, recording_id)
            saved = self._engine.load_saved_alignment(
                project_id, recording_id, rec_dir, canonical_root
            )
            if saved is None:
                return None
            alignment_path, data = saved
            diagnostic_files = dict(data.get("diagnostic_files", {}))
            alignment_output_dir = str(alignment_path.parent)
            is_confirmed_dir = "confirmed_" in alignment_path.parent.name
            accepted = bool(data.get("accepted", False)) or is_confirmed_dir
            status = str(data.get("status", "ok"))
            if is_confirmed_dir and status != "ok":
                status = "ok"

            frame_map_fields = self._frame_sync_map_view_fields(
                SimpleNamespace(
                    diagnostic_files=diagnostic_files,
                    output_dir=alignment_output_dir,
                )
            )
            return AlignmentResultView(
                project_id=project_id,
                recording_id=recording_id,
                method=str(data.get("method", "motion_dtw")),
                status=status,
                accepted=accepted,
                scene_video=str(data.get("scene_video", "")),
                action_video=str(data.get("action_video", "")),
                scene_fps=float(data.get("scene_fps", 0.0) or 0.0),
                action_fps=float(data.get("action_fps", 0.0) or 0.0),
                scene_frame_count=int(data.get("scene_frame_count", 0) or 0),
                action_frame_count=int(data.get("action_frame_count", 0) or 0),
                scene_duration_sec=float(data.get("scene_duration_sec", 0.0) or 0.0),
                action_duration_sec=float(data.get("action_duration_sec", 0.0) or 0.0),
                sample_fps=float(data.get("sample_fps", 10.0) or 10.0),
                direction=str(data.get("direction", "scene_to_action")),
                coarse_lag_sec=data.get("coarse_lag_sec"),
                coarse_correlation=data.get("coarse_correlation"),
                coarse_peak_margin=data.get("coarse_peak_margin"),
                dtw_mean_cost=data.get("dtw_mean_cost"),
                dtw_path_length=int(data.get("dtw_path_length", 0) or 0),
                scene_path_coverage=data.get("scene_path_coverage"),
                action_path_coverage=data.get("action_path_coverage"),
                action_time_per_scene_time=data.get("action_time_per_scene_time"),
                action_time_at_scene_zero_sec=data.get("action_time_at_scene_zero_sec"),
                action_frame_at_scene_zero=data.get("action_frame_at_scene_zero"),
                scene_time_at_action_zero_sec=data.get("scene_time_at_action_zero_sec"),
                scene_frame_at_action_zero=data.get("scene_frame_at_action_zero"),
                start_order=str(data.get("start_order", "action_first")),
                fit_rmse_sec=data.get("fit_rmse_sec"),
                fit_mad_sec=data.get("fit_mad_sec"),
                confidence=data.get("confidence"),
                output_dir=alignment_output_dir,
                diagnostic_files=diagnostic_files,
                ambiguity_reason=str(data.get("ambiguity_reason", "") or ""),
                notes=tuple(data.get("notes", ())),
                **frame_map_fields,
            )
        except Exception as error:
            log_event(
                "sync_preview.adapter.saved_alignment_unreadable",
                "Saved alignment artifact could not be loaded; it is treated as absent",
                level="WARNING",
                exc=error,
                project_id=project_id,
                recording_id=recording_id,
            )
            return None

    def get_gaze_transfer(
        self, project_id: str, recording_id: str
    ) -> GazeTransferResultView | None:
        try:
            rec_dir = self._engine.recording_path(project_id, recording_id)
            canonical_root = self._canonical_sync_root(project_id, recording_id)
            fields = self._engine.load_saved_gaze_transfer(
                project_id, recording_id, rec_dir, canonical_root
            )
            if fields is None:
                return None
            return GazeTransferResultView(**fields)
        except Exception as error:
            log_event(
                "sync_preview.adapter.saved_gaze_transfer_unreadable",
                "Saved gaze transfer artifacts could not be loaded; they are treated as absent",
                level="WARNING",
                exc=error,
                project_id=project_id,
                recording_id=recording_id,
            )
            return None

    def _frame_sync_map_view_fields(self, alignment: Any) -> dict[str, Any]:
        return self._engine.describe_sync_frame_map(
            getattr(alignment, "diagnostic_files", None),
            getattr(alignment, "output_dir", None),
        )

    @staticmethod
    def _alignment_dto(alignment):
        # Keep this conversion local so the application DTO remains independent
        # from Pydantic and can still be used by fake adapters in UI tests.
        from headgaze_v01.api.contracts import SyncAlignmentResultDTO

        return SyncAlignmentResultDTO(
            project_id=alignment.project_id,
            recording_id=alignment.recording_id,
            method=alignment.method,
            status=alignment.status,
            scene_video=alignment.scene_video,
            action_video=alignment.action_video,
            scene_fps=alignment.scene_fps,
            action_fps=alignment.action_fps,
            scene_frame_count=alignment.scene_frame_count,
            action_frame_count=alignment.action_frame_count,
            scene_duration_sec=alignment.scene_duration_sec,
            action_duration_sec=alignment.action_duration_sec,
            sample_fps=alignment.sample_fps,
            direction=alignment.direction,
            coarse_lag_sec=alignment.coarse_lag_sec,
            coarse_correlation=alignment.coarse_correlation,
            coarse_peak_margin=alignment.coarse_peak_margin,
            dtw_mean_cost=alignment.dtw_mean_cost,
            dtw_path_length=alignment.dtw_path_length,
            scene_path_coverage=alignment.scene_path_coverage,
            action_path_coverage=alignment.action_path_coverage,
            action_time_per_scene_time=alignment.action_time_per_scene_time,
            action_time_at_scene_zero_sec=alignment.action_time_at_scene_zero_sec,
            action_frame_at_scene_zero=alignment.action_frame_at_scene_zero,
            scene_time_at_action_zero_sec=alignment.scene_time_at_action_zero_sec,
            scene_frame_at_action_zero=alignment.scene_frame_at_action_zero,
            start_order=alignment.start_order,
            fit_rmse_sec=alignment.fit_rmse_sec,
            fit_mad_sec=alignment.fit_mad_sec,
            confidence=alignment.confidence,
            frame_index_base=alignment.frame_index_base,
            time_unit=alignment.time_unit,
            coordinate_space=alignment.coordinate_space,
            output_dir=alignment.output_dir,
            diagnostic_files=dict(alignment.diagnostic_files),
            ambiguity_reason=alignment.ambiguity_reason,
            notes=list(alignment.notes),
        )

    def list_completed_event_runs(self, project_id: str, recording_id: str) -> list[EventRunDetailView]:
        try:
            resp = self._engine.list_event_runs(
                ListEventRunsRequest(project_id=project_id, recording_id=recording_id)
            )
            return [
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
                        config_hash=r.parameters_sha256 or "",
                        capability=CapabilityState.REAL,
                    ),
                    status=r.status,
                )
                for r in resp.event_runs
                if r.status.lower() in {"succeeded", "completed"}
            ]
        except HeadGazeError as err:
            raise map_v01_error(err) from err

    def _vendor_native_event_total(
        self, canonical_path: Path, project_id: str, recording_id: str
    ) -> int:
        """Vendor-native event count for the source option, without full conversion.

        The catalog previously ran ``build_vendor_event_tables`` over the whole
        canonical table (a multi-second whole-table conversion) only to read
        ``events_table.num_rows``.  This reads just the identity columns and
        counts groups columnarly; see the cache declaration above for the
        invalidation and capacity policy.
        """

        stat = canonical_path.stat()
        signature = (int(stat.st_size), int(stat.st_mtime_ns))
        key = (
            project_id,
            recording_id,
            "original_scene",
            signature,
            VENDOR_EVENT_SUMMARY_VERSION,
        )
        with _VENDOR_SUMMARY_LOCK:
            cached = _VENDOR_SUMMARY_CACHE.get(key)
            if cached is not None:
                _VENDOR_SUMMARY_CACHE[key] = _VENDOR_SUMMARY_CACHE.pop(key)
                return cached
        # Serialize first-time summaries: the columnar pass is short, and
        # duplicate in-flight conversions only add interpreter contention.
        with _VENDOR_SUMMARY_COMPUTE_LOCK:
            with _VENDOR_SUMMARY_LOCK:
                cached = _VENDOR_SUMMARY_CACHE.get(key)
                if cached is not None:
                    _VENDOR_SUMMARY_CACHE[key] = _VENDOR_SUMMARY_CACHE.pop(key)
                    return cached
            total = self._engine.count_canonical_vendor_events(canonical_path)
            with _VENDOR_SUMMARY_LOCK:
                _VENDOR_SUMMARY_CACHE[key] = total
                while len(_VENDOR_SUMMARY_CACHE) > _VENDOR_SUMMARY_CACHE_MAX_ENTRIES:
                    _VENDOR_SUMMARY_CACHE.pop(next(iter(_VENDOR_SUMMARY_CACHE)))
            return total

    def list_event_sources(self, project_id: str, recording_id: str) -> list[EventSourceOptionView]:
        """Return the selectable event identities for one recording.

        Local EventService runs remain first-class sources.  When the imported
        canonical gaze table carries vendor-native event columns, expose one
        deterministic source-local option as well; this does not create or
        mutate a local EventService run.
        """
        sources: list[EventSourceOptionView] = []
        for run in self.list_completed_event_runs(project_id, recording_id):
            sources.append(
                EventSourceOptionView(
                    source_id=str(run.event_run_id),
                    source_kind="event_run",
                    display_label=(
                        QCoreApplication.translate("V01SyncPreviewAdapter", "Event Run · {value} ({value2}) · {value3} events").format(value=getattr(run, 'algorithm_id', '') or 'unknown', value2=str(run.event_run_id)[:8], value3=int(getattr(run, 'total_events', 0) or 0))
                    ),
                    event_run_id=str(run.event_run_id),
                    total_events=int(getattr(run, "total_events", 0) or 0),
                    algorithm_id=str(getattr(run, "algorithm_id", "") or ""),
                    created_at_utc=str(getattr(run, "created_at_utc", "") or ""),
                    provenance=QCoreApplication.translate("V01SyncPreviewAdapter", "EventService completed run"),
                )
            )

        recording_path = None
        try:
            recording_path = Path(self._engine.recording_path(project_id, recording_id))
        except Exception:
            recording_path = None
        if recording_path is None:
            return sources

        canonical_path = self._engine.canonical_gaze_table_path(recording_path)
        if canonical_path is None:
            return sources
        try:
            total_events = self._vendor_native_event_total(
                canonical_path, project_id, recording_id
            )
        except Exception as error:
            log_event(
                "sync_preview.adapter.vendor_event_total_unavailable",
                "Vendor-native event count failed; the vendor event source option stays hidden",
                level="INFO",
                exc=error,
                project_id=project_id,
                recording_id=recording_id,
                canonical_path=str(canonical_path),
            )
            return sources
        if total_events > 0:
            # README's Page10 contract gives native original-scene events the
            # default priority. Explicit persisted selections are still kept
            # by the controller; putting this first controls only the default.
            sources.insert(
                0,
                EventSourceOptionView(
                    source_id="vendor_native",
                    source_kind="vendor_native_fallback",
                    display_label=QCoreApplication.translate("V01SyncPreviewAdapter", "Vendor events · gaze_samples.parquet · {total_events} events").format(total_events=total_events),
                    total_events=total_events,
                    algorithm_id="vendor_native_fallback",
                    provenance=QCoreApplication.translate("V01SyncPreviewAdapter", "canonical gaze_samples.parquet / vendor-native event identity"),
                )
            )
        return sources



    def get_overlay_window(
        self,
        project_id: str,
        recording_id: str,
        event_run_id: str | None,
        start_frame_index: int,
        frame_count: int,
    ) -> FrameOverlayWindowView:
        try:
            resp = self._engine.get_sync_overlay_window(
                GetSyncOverlayWindowRequest(
                    project_id=project_id,
                    recording_id=recording_id,
                    event_run_id=event_run_id,
                    start_frame_index=start_frame_index,
                    frame_count=frame_count,
                )
            )
            timeline = tuple(
                FrameTimelineEntryView(
                    frame_index=t.frame_index,
                    frame_time_us=t.frame_time_us,
                    frame_time_source=t.frame_time_source,
                    frame_time_available=t.frame_time_available,
                )
                for t in resp.timeline
            )
            samples = tuple(
                FrameOverlaySampleView(
                    frame_index=s.frame_index,
                    frame_time_us=s.frame_time_us,
                    sample_id=s.sample_id,
                    gaze_x=s.gaze_x,
                    gaze_y=s.gaze_y,
                    gaze_valid=s.gaze_valid,
                    coordinate_space=s.coordinate_space,
                    position_unit=s.position_unit,
                    event_type=s.event_type,
                    event_index=s.event_index,
                    frame_time_source=s.frame_time_source,
                    frame_time_available=s.frame_time_available,
                )
                for s in resp.samples
            )
            return FrameOverlayWindowView(
                project_id=resp.project_id,
                recording_id=resp.recording_id,
                event_run_id=resp.event_run_id,
                start_frame_index=resp.start_frame_index,
                end_frame_index=resp.end_frame_index,
                timeline=timeline,
                samples=samples,
            )
        except HeadGazeError as err:
            raise map_v01_error(err) from err

    def get_settings(self, project_id: str, recording_id: str) -> SyncPreviewSettingsView:
        try:
            dto = self._engine.get_sync_preview_settings(
                GetSyncPreviewSettingsRequest(project_id=project_id, recording_id=recording_id)
            )
            mapping_mode = dto.mapping_mode
            if "mapping_mode" not in dto.model_fields_set and dto.enable_cotracker:
                mapping_mode = "legacy_anchor_tracking"
            return SyncPreviewSettingsView(
                external_camera_enabled=dto.external_camera_enabled,
                gaze_overlay_enabled=dto.gaze_overlay_enabled,
                gaze_trail_enabled=dto.gaze_trail_enabled,
                invalid_samples_enabled=dto.invalid_samples_enabled,
                event_overlay_enabled=dto.event_overlay_enabled,
                trail_duration_ms=dto.trail_duration_ms,
                selected_event_run_id=dto.selected_event_run_id,
                selected_event_source_kind=dto.selected_event_source_kind,
                selected_event_source_id=dto.selected_event_source_id,
                mapping_phase=dto.mapping_phase,
                mapping_mode=mapping_mode,
                mapping_output_profile=dto.mapping_output_profile,
                enable_cotracker=(
                    mapping_mode in {"visual_control_cotracker", "legacy_anchor_tracking"}
                ),
                local_homography_ransac_threshold_norm=dto.local_homography_ransac_threshold_norm,
                mast3r_input_size=int(dto.mast3r_input_size),
                mast3r_precision=str(dto.mast3r_precision),
            )
        except HeadGazeError as err:
            raise map_v01_error(err) from err

    def save_settings(
        self,
        project_id: str,
        recording_id: str,
        settings: SyncPreviewSettingsView,
    ) -> SyncPreviewSettingsView:
        try:
            dto = SyncPreviewSettingsDTO(
                external_camera_enabled=settings.external_camera_enabled,
                gaze_overlay_enabled=settings.gaze_overlay_enabled,
                gaze_trail_enabled=settings.gaze_trail_enabled,
                invalid_samples_enabled=settings.invalid_samples_enabled,
                event_overlay_enabled=settings.event_overlay_enabled,
                trail_duration_ms=settings.trail_duration_ms,
                selected_event_run_id=settings.selected_event_run_id,
                selected_event_source_kind=settings.selected_event_source_kind,
                selected_event_source_id=settings.selected_event_source_id,
                mapping_phase=settings.mapping_phase,
                mapping_mode=settings.mapping_mode,
                mapping_output_profile=settings.mapping_output_profile,
                enable_cotracker=(
                    settings.mapping_mode
                    in {"visual_control_cotracker", "legacy_anchor_tracking"}
                ),
                local_homography_ransac_threshold_norm=settings.local_homography_ransac_threshold_norm,
                mast3r_input_size=int(settings.mast3r_input_size),
                mast3r_precision=str(settings.mast3r_precision),
            )
            saved = self._engine.save_sync_preview_settings(
                SaveSyncPreviewSettingsRequest(
                    project_id=project_id,
                    recording_id=recording_id,
                    settings=dto,
                )
            )
            return SyncPreviewSettingsView(
                external_camera_enabled=saved.external_camera_enabled,
                gaze_overlay_enabled=saved.gaze_overlay_enabled,
                gaze_trail_enabled=saved.gaze_trail_enabled,
                invalid_samples_enabled=saved.invalid_samples_enabled,
                event_overlay_enabled=saved.event_overlay_enabled,
                trail_duration_ms=saved.trail_duration_ms,
                selected_event_run_id=saved.selected_event_run_id,
                selected_event_source_kind=saved.selected_event_source_kind,
                selected_event_source_id=saved.selected_event_source_id,
                mapping_phase=saved.mapping_phase,
                mapping_mode=saved.mapping_mode,
                mapping_output_profile=saved.mapping_output_profile,
                enable_cotracker=(
                    saved.mapping_mode
                    in {"visual_control_cotracker", "legacy_anchor_tracking"}
                ),
                local_homography_ransac_threshold_norm=saved.local_homography_ransac_threshold_norm,
                mast3r_input_size=int(saved.mast3r_input_size),
                mast3r_precision=str(saved.mast3r_precision),
            )
        except HeadGazeError as err:
            raise map_v01_error(err) from err

    def materialize_action_dataset(
        self,
        project_id: str,
        recording_id: str,
        transfer_run_id: str | None = None,
        operator: str = "user",
    ) -> dict[str, Any]:
        try:
            return self._engine.materialize_action_dataset(
                project_id=project_id,
                recording_id=recording_id,
                transfer_run_id=transfer_run_id,
                operator=operator,
            )
        except HeadGazeError as err:
            raise map_v01_error(err) from err
        except Exception as exc:
            raise RuntimeError(QCoreApplication.translate("V01SyncPreviewAdapter", "Failed to materialize action dataset: {exc}").format(exc=exc)) from exc

    def build_external_analysis_source(
        self,
        descriptor: ExternalAnalysisSourceDescriptorView,
        operator: str = "user",
        progress: ProgressSink | None = None,
    ) -> dict[str, Any]:
        """Forward the complete pinned Save descriptor to V01."""
        try:
            def _cb(data: dict[str, Any]) -> None:
                if progress is not None and callable(progress):
                    try:
                        progress(ProgressView(
                            task_id=f"build-source-{descriptor.project_id}-{descriptor.recording_id}",
                            stage=str(
                                data.get("stage")
                                or QCoreApplication.translate("V01SyncPreviewAdapter", "Build analysis source")
                            ),
                            completed=int(data.get("completed", 0)),
                            total=data.get("total", 100),
                            percent=float(data.get("percent", 0.0)),
                            message=str(translate_core(data.get("message", ""))),
                        ))
                    except Exception:
                        pass

            return self._engine.build_external_analysis_source(
                BuildExternalAnalysisSourceRequest(
                    project_id=descriptor.project_id,
                    recording_id=descriptor.recording_id,
                    parent_source_id=descriptor.parent_source_id,
                    alignment_id=descriptor.alignment_id,
                    transfer_run_id=descriptor.transfer_run_id,
                    event_run_id=descriptor.event_run_id,
                    event_source_kind=descriptor.event_source_kind,
                    event_source_id=descriptor.event_source_id,
                    action_video_path=descriptor.action_video_path,
                    action_video_sha256=descriptor.action_video_sha256,
                    transfer_output_dir=descriptor.transfer_output_dir,
                    alignment_snapshot_path=descriptor.alignment_snapshot_path,
                    action_pts_frame_map_path=descriptor.action_pts_frame_map_path,
                    action_width_px=descriptor.action_width_px,
                    action_height_px=descriptor.action_height_px,
                    action_fps=descriptor.action_fps,
                    action_frame_index_base=descriptor.action_frame_index_base,
                    operator=operator,
                ),
                progress_callback=_cb if progress is not None else None,
            )
        except HeadGazeError as err:
            raise map_v01_error(err) from err
        except Exception as exc:
            raise RuntimeError(QCoreApplication.translate("V01SyncPreviewAdapter", "Failed to build external analysis source: {exc}").format(exc=exc)) from exc
