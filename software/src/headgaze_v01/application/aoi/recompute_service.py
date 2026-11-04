"""Staged AOI correction recomputation orchestration."""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import shutil
from typing import Callable, Protocol

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

from headgaze_v01.application.aoi.correction_service import CorrectionRequestService
from headgaze_v01.application.aoi.geometry import mask_area, mask_to_bbox, mask_to_centroid
from headgaze_v01.application.aoi.mapping_version_service import MappingVersionService
from headgaze_v01.application.aoi.models import (
    AoiMaskRevision,
    AoiTrackState,
    CorrectionRequest,
    CorrectionStatus,
    MaskSource,
    TrackState,
)
from headgaze_v01.application.aoi.rle import decode_mask, encode_mask
from headgaze_v01.application.aoi.trackers.base import TrackedFrameResult
from headgaze_v01.infrastructure.filesystem_store import FilesystemStore
from headgaze_v01.infrastructure.path_policy import ensure_path_budget


class PropagationBackend(Protocol):
    def propagate(
        self,
        request: CorrectionRequest,
        seed_mask: np.ndarray,
        progress: Callable[[int, int, int], None] | None = None,
        cancellation: object | None = None,
    ) -> object:
        """Yield ``TrackedFrameResult`` values in temporal order."""
        ...


class RecomputeCancelled(RuntimeError):
    """Raised when a recompute job is cancelled before commit."""


class CutiePropagationBackend:
    """Adapt the existing sequential tracker service for one correction range."""

    def __init__(self, tracking_service, frame_index_service, runtime_options=None) -> None:
        self._tracking_service = tracking_service
        self._frame_index_service = frame_index_service
        self._runtime_options = runtime_options

    def propagate(
        self,
        request: CorrectionRequest,
        seed_mask: np.ndarray,
        progress: Callable[[int, int, int], None] | None = None,
        cancellation: object | None = None,
    ) -> list[TrackedFrameResult]:
        # CorrectionRequest intentionally stores mapping identity, not project
        # identity.  The project-aware application adapter calls
        # ``propagate_for_recording`` below; a plain backend implementation can
        # still satisfy the small Protocol used by tests.
        raise NotImplementedError("Use propagate_for_recording from the project-aware adapter")

    def propagate_for_recording(
        self,
        project_id: str,
        recording_id: str,
        request: CorrectionRequest,
        seed_mask: np.ndarray,
        progress: Callable[[int, int, int], None] | None = None,
        cancellation: object | None = None,
        video_path: str | Path | None = None,
    ) -> list[TrackedFrameResult]:
        # Review rebuilds for a Sync-derived source pass the immutable action
        # video explicitly.  The legacy fallback remains sceneview for
        # original mappings; an external source must never silently warm a
        # Cutie tracker from the scene-camera file.
        resolved_video_path = str(
            video_path
            if video_path is not None
            else self._frame_index_service.locate_scene_video(project_id, recording_id)
        )
        tracker = self._tracking_service.get_tracker("cutie")
        configure_runtime = getattr(tracker, "configure_runtime", None)
        if callable(configure_runtime) and self._runtime_options is not None:
            configure_runtime(self._runtime_options)

        results: list[TrackedFrameResult] = []
        anchor = request.anchor_frame
        initial_masks = {request.aoi_id: seed_mask}
        try:
            if request.start_frame <= anchor - 1:
                tracker.initialize(resolved_video_path, anchor, initial_masks)
                backward = tracker.propagate(
                    anchor - 1,
                    request.start_frame,
                    direction="backward",
                    progress=lambda done, total: self._translate_progress(
                        progress,
                        request.start_frame,
                        anchor - 1,
                        done,
                        total,
                    ),
                    cancellation=cancellation,
                )
                results.extend(backward)
                tracker.reset()
            if request.end_frame >= anchor + 1:
                tracker.initialize(resolved_video_path, anchor, initial_masks)
                forward = tracker.propagate(
                    anchor + 1,
                    request.end_frame,
                    direction="forward",
                    progress=lambda done, total: self._translate_progress(
                        progress,
                        anchor + 1,
                        request.end_frame,
                        done,
                        total,
                    ),
                    cancellation=cancellation,
                )
                results.extend(forward)
            results.append(
                TrackedFrameResult(
                    frame_idx=anchor,
                    aoi_masks={request.aoi_id: seed_mask},
                    model_scores={request.aoi_id: None},
                )
            )
            return sorted(results, key=lambda result: result.frame_idx)
        finally:
            tracker.reset()

    @staticmethod
    def _translate_progress(progress, start: int, end: int, completed: int, total: int) -> None:
        if progress is None:
            return
        current = start + max(0, min(total, completed)) - 1
        progress(current, start, end)


@dataclass(frozen=True)
class RecomputeProgress:
    job_id: str
    current_correction: int
    total_corrections: int
    aoi_id: str
    current_frame: int
    range_start: int
    range_end: int
    overall_fraction: float
    status: str = "running"
    message: str = ""


@dataclass(frozen=True)
class RecomputeResult:
    job_id: str
    branch_id: str
    base_version_id: str
    correction_ids: tuple[str, ...]
    staging_path: Path
    analysis_source_id: str = "original_scene"
    analysis_source_kind: str = "original_scene"
    source_video_sha256: str | None = None
    transfer_run_id: str | None = None
    alignment_id: str | None = None
    event_projection_id: str | None = None


class RecomputeService:
    """Run correction requests into a job staging directory only."""

    def __init__(
        self,
        store: FilesystemStore,
        mapping_versions: MappingVersionService,
        correction_requests: CorrectionRequestService,
        propagation: PropagationBackend,
        *,
        seed_loader: Callable[[str, str, str], object],
        source_video_path_resolver: Callable[[str, str, str], str | Path | None] | None = None,
    ) -> None:
        self._store = store
        self._mapping_versions = mapping_versions
        self._correction_requests = correction_requests
        self._propagation = propagation
        self._seed_loader = seed_loader
        self._source_video_path_resolver = source_video_path_resolver

    def run(
        self,
        project_id: str,
        recording_id: str,
        branch_id: str,
        base_version_id: str,
        correction_ids: list[str] | tuple[str, ...],
        *,
        progress: Callable[[RecomputeProgress], None] | None = None,
        cancellation: object | None = None,
        job_id: str | None = None,
    ) -> RecomputeResult:
        if not correction_ids:
            raise ValueError("at least one correction request is required")
        branch = self._mapping_versions.get_branch(project_id, recording_id, branch_id)
        if branch.head_version_id != base_version_id:
            raise ValueError("recompute base version is not the branch head")
        parent_version = self._mapping_versions.get_version(
            project_id, recording_id, base_version_id
        )
        source_metadata = {
            "analysis_source_id": str(
                getattr(parent_version, "analysis_source_id", "original_scene")
                or "original_scene"
            ),
            "analysis_source_kind": str(
                getattr(parent_version, "analysis_source_kind", "original_scene")
                or "original_scene"
            ),
            "source_video_sha256": getattr(parent_version, "source_video_sha256", None),
            "transfer_run_id": getattr(parent_version, "transfer_run_id", None),
            "alignment_id": getattr(parent_version, "alignment_id", None),
            "event_projection_id": getattr(parent_version, "event_projection_id", None),
        }
        source_video_path = None
        if source_metadata["analysis_source_id"] != "original_scene":
            if self._source_video_path_resolver is None:
                raise ValueError(
                    "external-source recompute requires a source video resolver"
                )
            source_video_path = self._source_video_path_resolver(
                project_id,
                recording_id,
                source_metadata["analysis_source_id"],
            )
            if not source_video_path or not Path(str(source_video_path)).is_file():
                raise ValueError("selected external source video is unavailable")

        requests = [
            self._correction_requests.get_request(project_id, recording_id, correction_id)
            for correction_id in correction_ids
        ]
        for request in requests:
            if request.branch_id != branch_id or request.base_version_id != base_version_id:
                raise ValueError("all correction requests must target the selected branch head")
            if request.status not in {CorrectionStatus.DRAFT, CorrectionStatus.PENDING}:
                raise ValueError(f"correction request '{request.correction_id}' is not pending")

        effective_job_id = job_id or f"aoi_recompute_{os.urandom(8).hex()}"
        valid_project_id = self._store._validated_project_id(project_id)
        planned_staging = (
            self._store.workspace_root
            / "projects"
            / valid_project_id
            / ".staging"
            / effective_job_id
        )
        ensure_path_budget(
            (
                planned_staging,
                planned_staging / "track_state.parquet",
                planned_staging / "track_state.parquet.tmp",
                planned_staging / "masks.parquet",
                planned_staging / "masks.parquet.tmp",
                planned_staging / "manifest.json",
                planned_staging / "manifest.json.tmp",
            ),
            operation="AOI correction recompute staging preflight",
        )
        staging_path = self._store.staging_job_path(project_id, effective_job_id)
        if staging_path.exists():
            shutil.rmtree(staging_path)
        staging_path.mkdir(parents=True, exist_ok=False)
        track_states: list[AoiTrackState] = []
        masks: list[AoiMaskRevision] = []

        for request in requests:
            self._correction_requests.set_status(
                project_id,
                recording_id,
                request.correction_id,
                CorrectionStatus.RUNNING,
            )

        try:
            total_corrections = len(requests)
            for correction_index, request in enumerate(requests, start=1):
                self._check_cancelled(cancellation)
                seed = self._seed_loader(project_id, recording_id, request.seed_mask_reference)
                seed_mask = decode_mask(seed.mask_rle)

                def on_frame_progress(current: int, start: int, end: int) -> None:
                    if progress is None:
                        return
                    span = max(1, end - start + 1)
                    completed = max(0, min(span, current - start + 1))
                    progress(
                        RecomputeProgress(
                            job_id=effective_job_id,
                            current_correction=correction_index,
                            total_corrections=total_corrections,
                            aoi_id=request.aoi_id,
                            current_frame=current,
                            range_start=start,
                            range_end=end,
                            overall_fraction=((correction_index - 1) + completed / span) / total_corrections,
                            message=f"AOI {request.aoi_id}: frame {current}/{end}",
                        )
                    )

                project_propagate = getattr(self._propagation, "propagate_for_recording", None)
                if callable(project_propagate):
                    propagate_kwargs = {
                        "progress": on_frame_progress,
                        "cancellation": cancellation,
                    }
                    if source_video_path is not None:
                        # The production Cutie adapter accepts this explicit
                        # path.  Passing it only for the external branch
                        # keeps old test doubles and original-scene callers
                        # source-compatible without allowing a scene fallback.
                        propagate_kwargs["video_path"] = source_video_path
                    results = project_propagate(
                        project_id,
                        recording_id,
                        request,
                        seed_mask,
                        **propagate_kwargs,
                    )
                else:
                    results = self._propagation.propagate(
                        request,
                        seed_mask,
                        progress=on_frame_progress,
                        cancellation=cancellation,
                    )
                for result in results:
                    self._check_cancelled(cancellation)
                    if not isinstance(result, TrackedFrameResult):
                        raise TypeError("propagation backend must yield TrackedFrameResult values")
                    mask = result.aoi_masks.get(request.aoi_id)
                    score = result.model_scores.get(request.aoi_id)
                    visible = mask is not None and bool(np.any(mask > 0))
                    track_states.append(
                        AoiTrackState(
                            recording_id=recording_id,
                            frame_idx=result.frame_idx,
                            aoi_id=request.aoi_id,
                            run_id=effective_job_id,
                            frame_time_us=result.frame_time_us,
                            frame_pts=result.frame_pts,
                            state=TrackState.VISIBLE if visible else TrackState.NOT_VISIBLE,
                            active_revision=0 if visible else None,
                            model_score_raw=score,
                            quality_score=score,
                            review_priority=0.0 if score is not None and score >= 0.8 else 0.8,
                            analysis_source_id=source_metadata["analysis_source_id"],
                            analysis_source_kind=source_metadata["analysis_source_kind"],
                            source_video_sha256=source_metadata["source_video_sha256"],
                            transfer_run_id=source_metadata["transfer_run_id"],
                            alignment_id=source_metadata["alignment_id"],
                            event_projection_id=source_metadata["event_projection_id"],
                        )
                    )
                    if visible and mask is not None:
                        binary_mask = (np.asarray(mask) > 0).astype(np.uint8)
                        height, width = binary_mask.shape
                        bbox = mask_to_bbox(binary_mask)
                        centroid = mask_to_centroid(binary_mask)
                        masks.append(
                            AoiMaskRevision(
                                recording_id=recording_id,
                                frame_idx=result.frame_idx,
                                aoi_id=request.aoi_id,
                                frame_time_us=result.frame_time_us,
                                frame_pts=result.frame_pts,
                                revision=0,
                                is_active=True,
                                source=MaskSource.RETRACKED,
                                mask_height=height,
                                mask_width=width,
                                rle_counts=encode_mask(binary_mask),
                                bbox_x=bbox[0],
                                bbox_y=bbox[1],
                                bbox_w=bbox[2],
                                bbox_h=bbox[3],
                                centroid_x=centroid[0],
                                centroid_y=centroid[1],
                                area=mask_area(binary_mask),
                                model_score_raw=score,
                                run_id=effective_job_id,
                                analysis_source_id=source_metadata["analysis_source_id"],
                                analysis_source_kind=source_metadata["analysis_source_kind"],
                                source_video_sha256=source_metadata["source_video_sha256"],
                                transfer_run_id=source_metadata["transfer_run_id"],
                                alignment_id=source_metadata["alignment_id"],
                                event_projection_id=source_metadata["event_projection_id"],
                            )
                        )

            track_states, masks = self._merge_parent_snapshot(
                project_id,
                recording_id,
                base_version_id,
                requests,
                track_states,
                masks,
            )
            self._write_stage(
                staging_path,
                track_states,
                masks,
                effective_job_id,
                branch_id,
                base_version_id,
                recording_id,
                source_metadata=source_metadata,
            )
            for request in requests:
                self._correction_requests.set_status(
                    project_id,
                    recording_id,
                    request.correction_id,
                    CorrectionStatus.PENDING,
                )
            return RecomputeResult(
                job_id=effective_job_id,
                branch_id=branch_id,
                base_version_id=base_version_id,
                correction_ids=tuple(correction_ids),
                staging_path=staging_path,
                **source_metadata,
            )
        except RecomputeCancelled as error:
            for request in requests:
                try:
                    self._correction_requests.set_status(
                        project_id,
                        recording_id,
                        request.correction_id,
                        CorrectionStatus.CANCELLED,
                        error_message=str(error),
                    )
                except Exception:
                    pass
            shutil.rmtree(staging_path, ignore_errors=True)
            raise
        except Exception as error:
            for request in requests:
                try:
                    self._correction_requests.set_status(
                        project_id,
                        recording_id,
                        request.correction_id,
                        CorrectionStatus.FAILED,
                        error_message=str(error),
                    )
                except Exception:
                    pass
            shutil.rmtree(staging_path, ignore_errors=True)
            raise

    def _merge_parent_snapshot(
        self,
        project_id: str,
        recording_id: str,
        base_version_id: str,
        requests: list[CorrectionRequest],
        track_states: list[AoiTrackState],
        masks: list[AoiMaskRevision],
    ) -> tuple[list[AoiTrackState], list[AoiMaskRevision]]:
        """Copy unchanged parent rows into the child staging snapshot.

        A recompute backend emits only the requested AOI/ranges.  The committed
        version, however, must remain directly readable as a complete mapping
        snapshot by Review and Statistics.  Rows touched by a request are
        replaced; all other parent rows are retained unchanged.
        """

        state_path = self._mapping_versions.artifact_file(
            project_id, recording_id, base_version_id, "track_state.parquet"
        )
        mask_path = self._mapping_versions.artifact_file(
            project_id, recording_id, base_version_id, "masks.parquet"
        )
        parent_states: list[AoiTrackState] = []
        parent_masks: list[AoiMaskRevision] = []
        if state_path.exists():
            parent_states = [
                AoiTrackState.model_validate(row)
                for row in pq.read_table(state_path).to_pylist()
            ]
        if mask_path.exists():
            parent_masks = [
                AoiMaskRevision.model_validate(row)
                for row in pq.read_table(mask_path).to_pylist()
            ]

        def touched(aoi_id: str, frame_idx: int) -> bool:
            return any(
                request.aoi_id == aoi_id
                and request.start_frame <= frame_idx <= request.end_frame
                for request in requests
            )

        state_by_key = {
            (state.frame_idx, state.aoi_id): state
            for state in parent_states
            if not touched(state.aoi_id, state.frame_idx)
        }
        for state in track_states:
            state_by_key[(state.frame_idx, state.aoi_id)] = state

        retained_masks = [
            mask
            for mask in parent_masks
            if not touched(mask.aoi_id, mask.frame_idx)
        ]
        retained_masks.extend(masks)
        return (
            sorted(state_by_key.values(), key=lambda item: (item.frame_idx, item.aoi_id)),
            sorted(retained_masks, key=lambda item: (item.frame_idx, item.aoi_id, item.revision)),
        )

    @staticmethod
    def _check_cancelled(cancellation: object | None) -> None:
        if cancellation is None:
            return
        checker = getattr(cancellation, "is_cancel_requested", None)
        cancelled = checker() if callable(checker) else getattr(cancellation, "is_cancelled", lambda: False)()
        if cancelled:
            raise RecomputeCancelled("recompute cancelled")

    @staticmethod
    def _write_stage(
        staging_path: Path,
        track_states: list[AoiTrackState],
        masks: list[AoiMaskRevision],
        job_id: str,
        branch_id: str,
        base_version_id: str,
        recording_id: str,
        source_metadata: dict[str, object] | None = None,
    ) -> None:
        state_path = staging_path / "track_state.parquet"
        mask_path = staging_path / "masks.parquet"
        state_tmp = state_path.with_suffix(".parquet.tmp")
        mask_tmp = mask_path.with_suffix(".parquet.tmp")
        pq.write_table(
            pa.Table.from_pylist([state.model_dump(mode="json") for state in track_states]),
            state_tmp,
        )
        pq.write_table(
            pa.Table.from_pylist([mask.model_dump(mode="json") for mask in masks]),
            mask_tmp,
        )
        os.replace(state_tmp, state_path)
        os.replace(mask_tmp, mask_path)
        manifest = {
            "job_id": job_id,
            "recording_id": recording_id,
            "branch_id": branch_id,
            "base_version_id": base_version_id,
            "track_state_count": len(track_states),
            "mask_count": len(masks),
        }
        manifest.update(
            {
                "analysis_source_id": str(
                    (source_metadata or {}).get("analysis_source_id") or "original_scene"
                ),
                "analysis_source_kind": str(
                    (source_metadata or {}).get("analysis_source_kind") or "original_scene"
                ),
                "source_video_sha256": (source_metadata or {}).get("source_video_sha256"),
                "transfer_run_id": (source_metadata or {}).get("transfer_run_id"),
                "alignment_id": (source_metadata or {}).get("alignment_id"),
                "event_projection_id": (source_metadata or {}).get("event_projection_id"),
            }
        )
        manifest_path = staging_path / "manifest.json"
        manifest_tmp = manifest_path.with_suffix(".json.tmp")
        manifest_tmp.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        os.replace(manifest_tmp, manifest_path)
