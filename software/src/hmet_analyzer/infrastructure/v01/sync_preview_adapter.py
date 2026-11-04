from __future__ import annotations

import csv
import json
import math
import shutil
from dataclasses import replace
from uuid import uuid4
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pyarrow.parquet as pq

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
from headgaze_v01.application.media_resolver import (
    iter_external_video_candidates,
    stems_from_provider,
)
from headgaze_v01.application.sync_frame_map import (
    FrameSyncMapError,
    load_frame_sync_map,
    selected_frame_sync_map_path,
)
from headgaze_v01.events.vendor import (
    VENDOR_EVENT_SUMMARY_COLUMNS,
    VENDOR_EVENT_SUMMARY_VERSION,
    count_vendor_events,
)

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

    @staticmethod
    def _project_runs_root(store: Any, project_id: str) -> Path | None:
        prepare = getattr(store, "prepare_project_derived_runs", None)
        if callable(prepare):
            return prepare(project_id)
        getter = getattr(store, "project_derived_runs_root", None)
        if callable(getter):
            return getter(project_id)
        workspace_root = getattr(store, "workspace_root", None)
        return (
            Path(workspace_root) / "projects" / project_id / "derived_runs"
            if workspace_root is not None
            else None
        )

    def _has_project_sync_mapping(self, project_id: str, recording_id: str) -> bool:
        store = getattr(self._engine, "store", None)
        if store is None:
            return False
        roots: list[Path] = []
        try:
            canonical_root = self._project_runs_root(store, project_id)
            if canonical_root is not None:
                roots.append(canonical_root / recording_id / "sync")
        except Exception as error:
            log_event(
                "sync_preview.adapter.derived_runs_root_probe_failed",
                "Canonical derived-runs root probe failed; canonical sync mapping markers are invisible",
                level="INFO",
                exc=error,
                project_id=project_id,
                recording_id=recording_id,
            )
        workspace_root = getattr(store, "workspace_root", None)
        if workspace_root is not None:
            legacy_roots = getattr(store, "legacy_project_derived_runs_roots", None)
            try:
                project_roots = (
                    legacy_roots(project_id)
                    if callable(legacy_roots)
                    else (
                        Path(workspace_root) / "derived_runs" / project_id,
                        Path(workspace_root) / "projects" / "derived_runs" / project_id,
                    )
                )
            except Exception:
                project_roots = (
                    Path(workspace_root) / "derived_runs" / project_id,
                    Path(workspace_root) / "projects" / "derived_runs" / project_id,
                )
            roots.extend(root / recording_id / "sync" for root in project_roots)
        def _has_confirmed_sync(root_dir: Path) -> bool:
            if not root_dir.is_dir():
                return False
            try:
                return any(
                    child.name.startswith("confirmed_")
                    and (child / "alignment_result.json").is_file()
                    for child in root_dir.iterdir()
                    if child.is_dir()
                )
            except OSError:
                return False

        return any(
            (root / "motion_dtw" / "alignment_result.json").is_file()
            or (root / "motion_dtw" / "gaze_transfer").is_dir()
            or (root / "gaze_transfer").is_dir()
            or _has_confirmed_sync(root)
            for root in roots
        )

    def _get_recs_signature(self, recs_dir: Path) -> tuple[object, ...]:
        if not recs_dir.exists():
            return ()
        try:
            stat = recs_dir.stat()
            parts: list[object] = [int(stat.st_mtime_ns)]
            for r in sorted(recs_dir.iterdir()):
                if r.is_dir() and not r.name.startswith("."):
                    m_stat = (r / "manifest.json").stat() if (r / "manifest.json").exists() else None
                    parts.append((r.name, int(m_stat.st_mtime_ns) if m_stat else 0))
            return tuple(parts)
        except OSError as error:
            log_event(
                "sync_preview.adapter.recordings_signature_scan_failed",
                "Recordings directory scan failed; choice caching is disabled for this request",
                level="DEBUG",
                exc=error,
                recordings_dir=str(recs_dir),
            )
            return ()

    def list_recording_choices(self, project_id: str) -> list[RecordingVideoChoiceView]:
        store = getattr(self._engine, "store", None)
        recs_dir = store.recordings_dir(project_id) if store and hasattr(store, "recordings_dir") else None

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

    def _has_external_video_candidate(self, rec_dir: Path) -> bool:
        """Resolver-based presence check for the legacy discovery path.

        Reads the wired stem provider from the engine's sync preview
        service so this fallback agrees with the primary service path on
        both the name list and the auto-discover toggle (settings batch B).
        """
        service = getattr(self._engine, "sync_preview_service", None)
        stems = stems_from_provider(
            getattr(service, "external_video_stems_provider", None)
        )
        return bool(iter_external_video_candidates(rec_dir, stems))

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
                )
                for choice in response.choices
            ]

        # Keep the legacy discovery path for older injected engine adapters.
        # Production HeadGazeEngine instances expose the lightweight API above.
        try:

            store = getattr(self._engine, "store", None)
            if store is not None and hasattr(store, "recordings_dir"):
                recs_dir = store.recordings_dir(project_id)
                if recs_dir.exists():
                    choices = []
                    for r in sorted(recs_dir.iterdir()):
                        if (
                            not r.is_dir()
                            or r.name.startswith(".")
                            or r.name.casefold() in {"projects", "recordings"}
                            or (r / "project.json").is_file()
                            or (r / "recordings").is_dir()
                        ):
                            continue
                        rec_id = r.name
                        manifest_path = r / "manifest.json"
                        display_label = rec_id
                        if manifest_path.exists():
                            import json
                            try:
                                m = json.loads(manifest_path.read_text(encoding="utf-8"))
                                display_label = m.get("participant_id") or m.get("display_label") or rec_id
                            except Exception:
                                pass
                        source_dir = r / "source"
                        has_scene = False
                        if source_dir.exists():
                            has_scene = any(
                                (source_dir / name).exists()
                                for name in ("sceneview.mp4", "scene.mp4", "world.mp4")
                            )
                        has_ext = self._has_external_video_candidate(r)
                        has_mapping = False
                        aoi_dir = r / "derived" / "aoi"
                        if aoi_dir.exists():
                            fix_dir = aoi_dir / "fixation_attribution"
                            if fix_dir.exists() and any(fix_dir.iterdir()):
                                has_mapping = True
                            elif (aoi_dir / "review" / "mapping_graph.json").exists():
                                has_mapping = True
                            elif (aoi_dir / "masks.parquet").exists():
                                has_mapping = True
                        sync_dir = r / "derived" / "sync"
                        if (sync_dir / "motion_dtw" / "alignment_result.json").exists():
                            has_mapping = True
                        elif (sync_dir / "gaze_transfer").exists():
                            has_mapping = True
                        has_mapping = has_mapping or self._has_project_sync_mapping(
                            project_id, rec_id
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
                                    else "Scene video not found"
                                ),
                                has_external_video=has_ext,
                                mapping_available=has_mapping,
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
                has_event_source = bool(s.event_run_available)
                try:
                    rec_dir = self._engine.store.recording_path(project_id, s.recording_id)
                    has_ext = self._has_external_video_candidate(rec_dir)
                    aoi_dir = rec_dir / "derived" / "aoi"
                    if aoi_dir.exists():
                        fix_dir = aoi_dir / "fixation_attribution"
                        if fix_dir.exists() and any(fix_dir.iterdir()):
                            has_mapping = True
                        elif (aoi_dir / "review" / "mapping_graph.json").exists():
                            has_mapping = True
                        elif (aoi_dir / "masks.parquet").exists():
                            has_mapping = True
                    sync_dir = rec_dir / "derived" / "sync"
                    if (sync_dir / "motion_dtw" / "alignment_result.json").exists():
                        has_mapping = True
                    elif (sync_dir / "gaze_transfer").exists():
                        has_mapping = True
                    has_mapping = has_mapping or self._has_project_sync_mapping(
                        project_id, s.recording_id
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
        for event_sub in ("derived/events", "derived/event_runs"):
            event_dir = rec_path / event_sub
            if event_dir.is_dir():
                try:
                    if any(child.is_dir() and not child.name.startswith(".") for child in event_dir.iterdir()):
                        return True
                except Exception:
                    pass

        # 3. Check canonical gaze_samples.parquet metadata for vendor event columns
        for candidate in (
            rec_path / "gaze_samples.parquet",
            rec_path / "canonical" / "gaze_samples.parquet",
            rec_path / "source" / "gaze_samples.parquet",
        ):
            if candidate.is_file():
                try:
                    # Reading only schema metadata is instantaneous (headers only, 0 data rows loaded)
                    parquet_file = pq.ParquetFile(candidate)
                    col_names = set(parquet_file.schema.names)
                    required = {"sample_id", "t_session_us", "vendor_event_type", "vendor_event_number_raw"}
                    if required.issubset(col_names) and parquet_file.metadata.num_rows > 0:
                        return True
                except Exception:
                    pass
                break

        return False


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
                rec_dir = self._engine.store.recording_path(project_id, recording_id)
                aoi_dir = rec_dir / "derived" / "aoi"
                if aoi_dir.exists():
                    fix_dir = aoi_dir / "fixation_attribution"
                    if fix_dir.exists() and any(fix_dir.iterdir()):
                        has_mapping = True
                    elif (aoi_dir / "review" / "mapping_graph.json").exists():
                        has_mapping = True
                sync_dir = rec_dir / "derived" / "sync"
                if (sync_dir / "motion_dtw" / "alignment_result.json").exists():
                    has_mapping = True
                elif (sync_dir / "gaze_transfer").exists():
                    has_mapping = True
                has_mapping = has_mapping or self._has_project_sync_mapping(
                    project_id, recording_id
                )
                analysis_sources_dir = rec_dir / "derived" / "analysis_sources"
                if analysis_sources_dir.is_dir():
                    for entry in analysis_sources_dir.iterdir():
                        if entry.is_dir() and (entry / "READY").is_file():
                            has_analysis_source = True
                            has_mapping = True
                            break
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
            )
        except HeadGazeError as err:
            raise map_v01_error(err) from err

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
                        "sync.prepare_scene_timing": "正在读取场景视频时间戳…",
                        "sync.prepare_action_timing": "正在读取外部视频时间戳…",
                        "sync.extract_motion": "正在采样视频帧…",
                        "sync.feature_motion": "正在计算运动特征…",
                        "sync.lag_scan": "正在搜索时间偏移…",
                        "sync.dtw_refinement": "正在逐帧计算时间漂移…",
                        "sync.checkpoint_alignment": "正在校正分段漂移…",
                        "sync.build_frame_map": "正在生成帧对帧映射…",
                        "sync.write_frame_map": "正在保存帧对帧 CSV…",
                        "sync.completed": "帧对帧 CSV 已生成，等待确认。",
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
        from headgaze_v01.application.video_sync_service import (
            _build_frame_map_artifacts, _load_video_meta, _write_csv,
        )
        try:
            alpha = float(alignment.action_time_per_scene_time)
            beta = float(alignment.action_time_at_scene_zero_sec)
            if not math.isfinite(alpha) or alpha <= 0 or not math.isfinite(beta):
                raise ValueError("The confirmed time map must have finite offset and positive scale.")
            store = self._engine.store
            # Validate project/recording identity using the normal store boundary.
            store.recording_path(alignment.project_id, alignment.recording_id)
            runs_root = self._project_runs_root(store, alignment.project_id)
            if runs_root is None:
                raise ValueError("No project derived-runs directory is available.")
            target = runs_root / alignment.recording_id / "sync" / f"confirmed_{uuid4().hex[:12]}"
            original = None
            if alignment.output_dir:
                original_path = Path(alignment.output_dir) / "alignment_result.json"
                if original_path.is_file():
                    original = json.loads(original_path.read_text(encoding="utf-8"))
            unchanged = bool(original) and all(
                original.get(key) == getattr(alignment, key)
                for key in ("project_id", "recording_id", "action_time_per_scene_time", "action_time_at_scene_zero_sec")
            )
            source_map = selected_frame_sync_map_path(alignment)
            if alignment.frame_sync_map_error:
                raise ValueError(alignment.frame_sync_map_error)
            # Validate before making any confirmation artifact visible.
            if unchanged and source_map is not None:
                load_frame_sync_map(source_map)
            target.mkdir(parents=True, exist_ok=False)
            diagnostics = dict(alignment.diagnostic_files)
            if unchanged and source_map is not None:
                for key, name in (
                    ("frame_sync_map", "frame_sync_map.csv"),
                    ("frame_sync_relations", "frame_sync_relations.csv"),
                    ("frame_sync_map_metadata", "frame_sync_map_metadata.json"),
                ):
                    source = source_map if key == "frame_sync_map" else source_map.parent / name
                    if source.is_file():
                        shutil.copy2(source, target / name)
                        diagnostics[key] = str(target / name)
            else:
                pair = self._engine.get_sync_video_pair(GetSyncVideoPairRequest(
                    project_id=alignment.project_id, recording_id=alignment.recording_id,
                ))
                if pair.action is None or pair.availability != "available":
                    raise ValueError("Both videos must be readable to save an edited frame map.")
                scene_meta = _load_video_meta(Path(pair.scene.local_video_path))
                action_meta = _load_video_meta(Path(pair.action.local_video_path))
                scene_times = [scene_meta.frame_times_sec[0], scene_meta.duration_sec]
                action_times = [alpha * t + beta for t in scene_times]
                rows, relations, metadata = _build_frame_map_artifacts(
                    scene_meta, action_meta, scene_times, action_times,
                )
                metadata["confirmation_method"] = "user_selected_affine_alignment"
                _write_csv(target / "frame_sync_map.csv", rows)
                _write_csv(target / "frame_sync_relations.csv", relations)
                (target / "frame_sync_map_metadata.json").write_text(
                    json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8",
                )
                for key in ("frame_sync_map", "frame_sync_relations", "frame_sync_map_metadata"):
                    diagnostics[key] = str(target / (key + (".json" if key.endswith("metadata") else ".csv")))
            fields = self._frame_sync_map_view_fields(SimpleNamespace(
                diagnostic_files=diagnostics, output_dir=str(target),
            ))
            if not fields["frame_sync_map_declared"] or fields["frame_sync_map_error"]:
                raise ValueError(fields["frame_sync_map_error"] or "The confirmed CSV was not generated.")
            confirmed = replace(alignment, status="ok", output_dir=str(target),
                                diagnostic_files=diagnostics, accepted=True, **fields)
            # Publish the result last: no failed confirmation is returned/applied.
            payload = self._alignment_dto(confirmed).model_dump(mode="json")
            payload["accepted"] = True
            (target / "alignment_result.json").write_text(
                json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8",
            )
            return confirmed
        except HeadGazeError as err:
            raise map_v01_error(err) from err
        except (OSError, ValueError, TypeError) as err:
            from hmet_analyzer.application.errors import UserError
            raise UserError(
                code="SYNC_CONFIRMATION_FAILED", title="无法保存帧对帧确认结果",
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
                    message="An accepted affine time map is required before gaze transfer.",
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
            store = getattr(self._engine, "store", None)
            if store is None or not hasattr(store, "recording_path"):
                return None
            rec_dir = store.recording_path(project_id, recording_id)
            candidates: list[Path] = []
            try:
                canonical_root = self._project_runs_root(store, project_id)
            except Exception as error:
                log_event(
                    "sync_preview.adapter.derived_runs_root_probe_failed",
                    "Canonical derived-runs root probe failed; canonical sync mapping markers are invisible",
                    level="INFO",
                    exc=error,
                    project_id=project_id,
                    recording_id=recording_id,
                )
                canonical_root = None
            sync_parent_dirs: list[Path] = []
            if canonical_root is not None:
                sync_parent_dirs.append(canonical_root / recording_id / "sync")
            sync_parent_dirs.append(rec_dir / "derived" / "sync")
            ws_root = getattr(store, "workspace_root", None)
            if ws_root is not None:
                legacy_roots = getattr(store, "legacy_project_derived_runs_roots", None)
                try:
                    roots = (
                        legacy_roots(project_id)
                        if callable(legacy_roots)
                        else (
                            Path(ws_root) / "derived_runs" / project_id,
                            Path(ws_root) / "projects" / "derived_runs" / project_id,
                        )
                    )
                except Exception:
                    roots = (
                        Path(ws_root) / "derived_runs" / project_id,
                        Path(ws_root) / "projects" / "derived_runs" / project_id,
                    )
                sync_parent_dirs.extend(root / recording_id / "sync" for root in roots)

            confirmed_candidates: list[Path] = []
            for s_dir in sync_parent_dirs:
                if s_dir.is_dir():
                    try:
                        matches = [
                            c / "alignment_result.json"
                            for c in s_dir.iterdir()
                            if c.is_dir() and c.name.startswith("confirmed_") and (c / "alignment_result.json").is_file()
                        ]
                        matches.sort(key=lambda p: p.stat().st_mtime, reverse=True)
                        confirmed_candidates.extend(matches)
                    except OSError:
                        pass

            candidates.extend(confirmed_candidates)
            for s_dir in sync_parent_dirs:
                candidates.append(s_dir / "motion_dtw" / "alignment_result.json")

            alignment_path = None
            for p in candidates:
                if p.is_file():
                    alignment_path = p
                    break
            if alignment_path is None:
                return None
            import json

            data = json.loads(alignment_path.read_text(encoding="utf-8"))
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
            store = getattr(self._engine, "store", None)
            if store is None or not hasattr(store, "recording_path"):
                return None
            rec_dir = store.recording_path(project_id, recording_id)
            candidate_roots: list[Path] = []
            try:
                canonical_root = self._project_runs_root(store, project_id)
            except Exception as error:
                log_event(
                    "sync_preview.adapter.derived_runs_root_probe_failed",
                    "Canonical derived-runs root probe failed; canonical sync mapping markers are invisible",
                    level="INFO",
                    exc=error,
                    project_id=project_id,
                    recording_id=recording_id,
                )
                canonical_root = None
            if canonical_root is not None:
                candidate_roots.extend([
                    canonical_root / recording_id / "sync" / "motion_dtw" / "gaze_transfer",
                    canonical_root / recording_id / "sync" / "gaze_transfer",
                ])
            candidate_roots.extend([
                rec_dir / "derived" / "sync" / "gaze_transfer",
                rec_dir / "derived" / "sync" / "motion_dtw" / "gaze_transfer",
            ])
            ws_root = getattr(store, "workspace_root", None)
            if ws_root is not None:
                legacy_roots = getattr(store, "legacy_project_derived_runs_roots", None)
                try:
                    roots = (
                        legacy_roots(project_id)
                        if callable(legacy_roots)
                        else (
                            Path(ws_root) / "derived_runs" / project_id,
                            Path(ws_root) / "projects" / "derived_runs" / project_id,
                        )
                    )
                except Exception:
                    roots = (
                        Path(ws_root) / "derived_runs" / project_id,
                        Path(ws_root) / "projects" / "derived_runs" / project_id,
                    )
                for root in roots:
                    candidate_roots.extend([
                        root / recording_id / "sync" / "motion_dtw" / "gaze_transfer",
                        root / recording_id / "sync" / "gaze_transfer",
                    ])

            # A directory name is a UUID-like transfer artifact and is not a
            # chronological key.  Sort completed runs by the checkpoint mtime
            # so a reload always restores the newest finished transfer rather
            # than whichever directory happens to sort last.
            candidates: list[Path] = []
            seen: set[str] = set()
            for root in candidate_roots:
                if not root.is_dir():
                    continue
                try:
                    dirs_to_check = [root] + [sub for sub in root.iterdir() if sub.is_dir()]
                except OSError:
                    continue
                for target_dir in dirs_to_check:
                    key = str(target_dir.resolve())
                    if key in seen:
                        continue
                    status_path = target_dir / "checkpoints" / "run_status.json"
                    csv_path = target_dir / "gaze_transfer_results.csv"
                    if status_path.is_file() and csv_path.is_file():
                        seen.add(key)
                        candidates.append(target_dir)

            def checkpoint_mtime(path: Path) -> float:
                try:
                    return (path / "checkpoints" / "run_status.json").stat().st_mtime
                except OSError:
                    return 0.0

            for target_dir in sorted(candidates, key=checkpoint_mtime, reverse=True):
                status_path = target_dir / "checkpoints" / "run_status.json"
                csv_path = target_dir / "gaze_transfer_results.csv"
                try:
                    status_data = json.loads(status_path.read_text(encoding="utf-8"))
                except (OSError, TypeError, ValueError):
                    continue
                if not isinstance(status_data, dict) or str(status_data.get("status", "")).casefold() != "completed":
                    continue

                manifest_path = target_dir / "manifest.json"
                try:
                    manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.is_file() else {}
                except (OSError, TypeError, ValueError):
                    manifest = {}
                if not isinstance(manifest, dict):
                    manifest = {}

                valid_count, total_count = self._transfer_row_counts(
                    csv_path,
                    status_data,
                    manifest,
                )
                qa = manifest.get("qa") if isinstance(manifest.get("qa"), dict) else {}
                provenance = manifest.get("provenance")
                if isinstance(provenance, dict):
                    provenance_text = json.dumps(
                        provenance,
                        ensure_ascii=False,
                        sort_keys=True,
                    )
                elif provenance:
                    provenance_text = str(provenance)
                else:
                    provenance_text = None
                ready_marker = target_dir / "READY"
                manifest_status = str(manifest.get("status") or "").casefold()
                source_ready = (
                    not manifest
                    or (manifest_status == "ready" and ready_marker.is_file())
                )
                transfer_run_id = str(
                    manifest.get("transfer_run_id")
                    or status_data.get("transfer_run_id")
                    or target_dir.name
                ).strip() or target_dir.name
                source_id = str(
                    manifest.get("source_id")
                    or status_data.get("source_id")
                    or "sceneaction"
                ).strip() or "sceneaction"
                event_run_id = str(
                    manifest.get("event_run_id")
                    or status_data.get("event_run_id")
                    or ""
                ).strip() or None
                event_source_kind = str(
                    manifest.get("event_source")
                    or manifest.get("event_source_kind")
                    or ""
                ).strip() or None
                event_source_id = str(
                    manifest.get("event_source_id")
                    or status_data.get("event_source_id")
                    or ""
                ).strip() or None
                if event_source_kind is None and event_run_id:
                    event_source_kind = "event_run"
                if event_source_kind == "vendor_native_fallback" and event_source_id is None:
                    event_source_id = "vendor_native"
                event_projection_id = str(
                    manifest.get("event_projection_id")
                    or status_data.get("event_projection_id")
                    or ""
                ).strip() or None
                alignment_id = str(
                    manifest.get("alignment_id")
                    or status_data.get("alignment_id")
                    or ""
                ).strip() or None
                raw_alignment_accepted = qa.get(
                    "alignment_accepted",
                    status_data.get("alignment_accepted", True),
                )
                alignment_accepted = raw_alignment_accepted is True or str(
                    raw_alignment_accepted or ""
                ).strip().casefold() in {"1", "true", "yes", "y", "t"}
                return GazeTransferResultView(
                    project_id=project_id,
                    recording_id=recording_id,
                    status="completed",
                    alignment_accepted=alignment_accepted,
                    # The completed CSV/checkpoint is the structural
                    # availability signal.  ``valid_sample_count`` remains a
                    # diagnostic and must not hide an all-unmapped source.
                    external_gaze_available=csv_path.is_file(),
                    method=str(
                        status_data.get("method")
                        or manifest.get("method")
                        or "local-affine-knn"
                    ),
                    model_version=(
                        str(status_data.get("model_version") or "")
                        or None
                    ),
                    valid_sample_count=valid_count,
                    total_sample_count=total_count,
                    output_dir=str(target_dir),
                    result_csv=str(csv_path),
                    transfer_run_id=transfer_run_id,
                    source_id=source_id,
                    source_ready=source_ready,
                    manifest_path=str(manifest_path) if manifest_path.is_file() else None,
                    fixation_transfer_csv=(
                        str(target_dir / "fixation_transfer.csv")
                        if (target_dir / "fixation_transfer.csv").is_file()
                        else None
                    ),
                    event_time_projection_csv=(
                        str(target_dir / "event_time_projection.csv")
                        if (target_dir / "event_time_projection.csv").is_file()
                        else None
                    ),
                    event_run_id=event_run_id,
                    event_source_kind=event_source_kind,
                    event_source_id=event_source_id,
                    event_projection_id=event_projection_id,
                    alignment_id=alignment_id,
                    unavailable_reason=str(
                        qa.get("reason") or status_data.get("reason") or ""
                    ).strip() or None,
                    provenance=provenance_text,
                    notes=(str(qa.get("reason") or "").strip(),) if qa.get("reason") else (),
                )
            return None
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

    @staticmethod
    def _transfer_row_counts(
        csv_path: Path,
        status_data: dict[str, Any],
        manifest: dict[str, Any],
    ) -> tuple[int, int]:
        """Recover valid/total counts across old and current checkpoint schemas."""
        counts = manifest.get("counts") if isinstance(manifest.get("counts"), dict) else {}
        def as_int(value: Any) -> int:
            try:
                return int(value or 0)
            except (TypeError, ValueError):
                return 0

        valid = as_int(
            status_data.get("valid_sample_count")
            or status_data.get("valid_transfers")
            or counts.get("mapped_result_rows")
        )
        total = as_int(
            status_data.get("total_sample_count")
            or status_data.get("result_rows")
            or counts.get("transfer_result_rows")
        )
        if valid > 0 and total > 0:
            return valid, total
        try:
            with csv_path.open("r", encoding="utf-8", newline="") as stream:
                rows = csv.DictReader(stream)
                parsed_total = 0
                parsed_valid = 0
                saw_valid_column = False
                for row in rows:
                    parsed_total += 1
                    raw_valid = row.get("valid") or row.get("gaze_valid") or row.get("is_valid")
                    saw_valid_column = saw_valid_column or any(
                        key in row for key in ("valid", "gaze_valid", "is_valid")
                    )
                    if str(raw_valid or "").strip().casefold() in {"1", "true", "yes", "y", "t"}:
                        parsed_valid += 1
                total = total or parsed_total
                valid = valid or parsed_valid
                if total > 0 and valid == 0 and not saw_valid_column:
                    # Older transfer CSVs did not carry a validity column;
                    # their presence was the completion gate used by the
                    # previous adapter implementation.
                    valid = total
        except (OSError, UnicodeError):
            pass
        return valid, total

    @staticmethod
    def _frame_sync_map_view_fields(alignment: Any) -> dict[str, Any]:
        diagnostics = getattr(alignment, "diagnostic_files", None) or {}
        declared = isinstance(diagnostics, dict) and "frame_sync_map" in diagnostics
        if not declared:
            return {
                "frame_sync_map": None,
                "frame_sync_map_declared": False,
                "frame_sync_map_error": None,
            }
        try:
            path = selected_frame_sync_map_path(alignment)
            if path is None:
                raise FrameSyncMapError(
                    "Selected alignment declares frame_sync_map without a path."
                )
            frame_map = load_frame_sync_map(path)
            return {
                "frame_sync_map": frame_map.as_lookup(),
                "frame_sync_map_declared": True,
                "frame_sync_map_error": None,
            }
        except (FrameSyncMapError, OSError, ValueError) as exc:
            return {
                "frame_sync_map": None,
                "frame_sync_map_declared": True,
                "frame_sync_map_error": str(exc),
            }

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
            total = count_vendor_events(
                pq.read_table(
                    canonical_path, columns=list(VENDOR_EVENT_SUMMARY_COLUMNS)
                )
            )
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
                        f"Event Run · {getattr(run, 'algorithm_id', '') or 'unknown'} "
                        f"({str(run.event_run_id)[:8]}) · {int(getattr(run, 'total_events', 0) or 0)} events"
                    ),
                    event_run_id=str(run.event_run_id),
                    total_events=int(getattr(run, "total_events", 0) or 0),
                    algorithm_id=str(getattr(run, "algorithm_id", "") or ""),
                    created_at_utc=str(getattr(run, "created_at_utc", "") or ""),
                    provenance="EventService completed run",
                )
            )

        store = getattr(self._engine, "store", None)
        recording_path = None
        if store is not None and hasattr(store, "recording_path"):
            try:
                recording_path = Path(store.recording_path(project_id, recording_id))
            except Exception:
                recording_path = None
        if recording_path is None:
            return sources

        canonical_path = next(
            (
                candidate
                for candidate in (
                    recording_path / "gaze_samples.parquet",
                    recording_path / "canonical" / "gaze_samples.parquet",
                    recording_path / "source" / "gaze_samples.parquet",
                )
                if candidate.is_file()
            ),
            None,
        )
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
                    display_label=f"原厂 Event · gaze_samples.parquet · {total_events} events",
                    total_events=total_events,
                    algorithm_id="vendor_native_fallback",
                    provenance="canonical gaze_samples.parquet / vendor-native event identity",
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
            raise RuntimeError(f"Failed to materialize action dataset: {exc}") from exc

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
                            stage=str(data.get("stage", "构建分析源")),
                            completed=int(data.get("completed", 0)),
                            total=data.get("total", 100),
                            percent=float(data.get("percent", 0.0)),
                            message=str(data.get("message", "")),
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
            raise RuntimeError(f"Failed to build external analysis source: {exc}") from exc
