"""Service managing AOI mask corrections, revisions, and rollback."""

from __future__ import annotations

import json
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path
import pyarrow as pa
import pyarrow.parquet as pq

from headgaze_v01.application.aoi.geometry import mask_area, mask_to_bbox, mask_to_centroid
from headgaze_v01.application.aoi.models import (
    AoiCorrection,
    AoiMaskRevision,
    AoiTrackState,
    CorrectionRequest,
    CorrectionRange,
    CorrectionStatus,
    MappingVersion,
    MaskSource,
    ReviewStatus,
    TrackState,
)
from headgaze_v01.application.aoi.mapping_version_service import MappingVersionService
from headgaze_v01.application.aoi.review_service import AoiReviewService
from headgaze_v01.application.aoi.rle import decode_mask
from headgaze_v01.infrastructure.filesystem_store import FilesystemStore
from headgaze_v01.infrastructure.mapping_version_store import MappingVersionStore
from headgaze_v01.infrastructure.path_policy import ensure_path_budget
from headgaze_v01.api.errors import ErrorCode, HeadGazeError


class AoiCorrectionService:
    def __init__(self, store: FilesystemStore, review_service: AoiReviewService) -> None:
        self._store = store
        self._review_service = review_service

    def _aoi_dir(self, project_id: str, recording_id: str) -> Path:
        valid_project_id = self._store._validated_project_id(project_id)
        valid_recording_id = self._store._validated_recording_id(recording_id)
        recording_dir = (
            self._store.workspace_root
            / "projects"
            / valid_project_id
            / "recordings"
            / valid_recording_id
        )
        aoi_dir = recording_dir / "derived" / "aoi"
        ensure_path_budget(
            (
                recording_dir,
                aoi_dir,
                aoi_dir / "masks.parquet",
                aoi_dir / "masks.parquet.tmp",
                aoi_dir / "track_state.parquet",
                aoi_dir / "corrections.jsonl",
            ),
            operation="AOI correction output preflight",
        )
        recording_dir = self._store.recording_path(
            valid_project_id, valid_recording_id
        )
        return recording_dir / "derived" / "aoi"

    def _append_audit_log(self, project_id: str, recording_id: str, corr: AoiCorrection) -> None:
        corr_file = self._aoi_dir(project_id, recording_id) / "corrections.jsonl"
        with open(corr_file, "a", encoding="utf-8") as f:
            f.write(json.dumps(corr.model_dump(mode="json")) + "\n")

    def correct_single_frame(
        self,
        project_id: str,
        recording_id: str,
        aoi_id: str,
        frame_idx: int,
        mask_rle: str,
        source: MaskSource = MaskSource.MANUAL,
    ) -> AoiMaskRevision:
        aoi_dir = self._aoi_dir(project_id, recording_id)
        masks_file = aoi_dir / "masks.parquet"
        if not masks_file.exists():
            raise HeadGazeError(ErrorCode.SOURCE_NOT_FOUND, "No masks exist for recording.")

        # Read all masks
        table = pq.read_table(masks_file)
        masks = [AoiMaskRevision.model_validate(row) for row in table.to_pylist()]

        # Find existing revisions for this frame + aoi_id
        parent_rev = None
        next_rev_num = 0


        updated_masks = []
        for m in masks:
            if m.frame_idx == frame_idx and m.aoi_id == aoi_id:
                if m.is_active:
                    parent_rev = m.revision
                # Deactivate old active revisions
                updated_masks.append(m.model_copy(update={"is_active": False}))
                next_rev_num = max(next_rev_num, m.revision + 1)
            else:
                updated_masks.append(m)

        # Decode mask to compute geometry
        mat = decode_mask(mask_rle)
        h, w = mat.shape[:2]
        bx, by, bw, bh = mask_to_bbox(mat)
        cx, cy = mask_to_centroid(mat)
        area = mask_area(mat)

        new_rev = AoiMaskRevision(
            recording_id=recording_id,
            frame_idx=frame_idx,
            aoi_id=aoi_id,
            revision=next_rev_num,
            is_active=True,
            source=source,
            mask_height=h,
            mask_width=w,
            rle_counts=mask_rle,
            bbox_x=bx,
            bbox_y=by,
            bbox_w=bw,
            bbox_h=bh,
            centroid_x=cx,
            centroid_y=cy,
            area=area,
            parent_revision=parent_rev,
        )
        updated_masks.append(new_rev)

        # Write back masks.parquet
        m_table = pa.Table.from_pylist([m.model_dump(mode="json") for m in updated_masks])
        tmp_m = masks_file.with_suffix(".parquet.tmp")
        pq.write_table(m_table, tmp_m)
        os.replace(tmp_m, masks_file)

        # Update track_state.parquet
        ts_file = aoi_dir / "track_state.parquet"
        if ts_file.exists():
            ts_table = pq.read_table(ts_file)
            ts_list = [AoiTrackState.model_validate(row) for row in ts_table.to_pylist()]
            for idx, ts in enumerate(ts_list):
                if ts.frame_idx == frame_idx and ts.aoi_id == aoi_id:
                    ts_list[idx] = ts.model_copy(
                        update={
                            "state": TrackState.VISIBLE,
                            "active_revision": next_rev_num,
                            "review_status": ReviewStatus.REVIEWED,
                        }
                    )
            pq.write_table(pa.Table.from_pylist([ts.model_dump(mode="json") for ts in ts_list]), ts_file)


        # Append audit log
        corr = AoiCorrection(
            correction_id=f"CORR_{uuid.uuid4().hex[:6].upper()}",
            recording_id=recording_id,
            aoi_id=aoi_id,
            mode="FRAME_MANUAL" if source == MaskSource.MANUAL else "FRAME_SAM",
            anchor_frame=frame_idx,
            range_start=frame_idx,
            range_end=frame_idx,
        )
        self._append_audit_log(project_id, recording_id, corr)

        # Invalidate VERIFIED if recording was verified
        self._review_service.invalidate_verification_if_needed(project_id, recording_id)

        return new_rev

    def list_revisions(
        self,
        project_id: str,
        recording_id: str,
        aoi_id: str,
        frame_idx: int,
    ) -> list[AoiMaskRevision]:
        masks_file = self._aoi_dir(project_id, recording_id) / "masks.parquet"
        if not masks_file.exists():
            return []
        table = pq.read_table(masks_file)
        masks = [AoiMaskRevision.model_validate(row) for row in table.to_pylist()]
        return [m for m in masks if m.frame_idx == frame_idx and m.aoi_id == aoi_id]

    def activate_revision(
        self,
        project_id: str,
        recording_id: str,
        aoi_id: str,
        frame_idx: int,
        revision: int,
    ) -> AoiMaskRevision:
        aoi_dir = self._aoi_dir(project_id, recording_id)
        masks_file = aoi_dir / "masks.parquet"
        if not masks_file.exists():
            raise HeadGazeError(ErrorCode.SOURCE_NOT_FOUND, "No masks exist for recording.")

        table = pq.read_table(masks_file)
        masks = [AoiMaskRevision.model_validate(row) for row in table.to_pylist()]

        target_rev = None
        updated_masks = []
        for m in masks:
            if m.frame_idx == frame_idx and m.aoi_id == aoi_id:
                if m.revision == revision:
                    target_rev = m.model_copy(update={"is_active": True})
                    updated_masks.append(target_rev)
                else:
                    updated_masks.append(m.model_copy(update={"is_active": False}))
            else:
                updated_masks.append(m)

        if target_rev is None:
            raise HeadGazeError(
                ErrorCode.SOURCE_NOT_FOUND,
                f"Revision {revision} not found for frame {frame_idx}.",
            )

        pq.write_table(pa.Table.from_pylist([m.model_dump(mode="json") for m in updated_masks]), masks_file)

        # Update track_state.parquet
        ts_file = aoi_dir / "track_state.parquet"
        if ts_file.exists():
            ts_table = pq.read_table(ts_file)
            ts_list = [AoiTrackState.model_validate(row) for row in ts_table.to_pylist()]
            for idx, ts in enumerate(ts_list):
                if ts.frame_idx == frame_idx and ts.aoi_id == aoi_id:
                    ts_list[idx] = ts.model_copy(update={"active_revision": revision})
            pq.write_table(pa.Table.from_pylist([ts.model_dump(mode="json") for ts in ts_list]), ts_file)


        # Invalidate VERIFIED
        self._review_service.invalidate_verification_if_needed(project_id, recording_id)

        # Audit
        corr = AoiCorrection(
            correction_id=f"CORR_{uuid.uuid4().hex[:6].upper()}",
            recording_id=recording_id,
            aoi_id=aoi_id,
            mode="ROLLBACK",
            anchor_frame=frame_idx,
            range_start=frame_idx,
            range_end=frame_idx,
        )
        self._append_audit_log(project_id, recording_id, corr)

        return target_rev


class CorrectionRequestService:
    """Persist Review correction intent without mutating mapping artifacts."""

    _ACTIVE_STATUSES = {
        CorrectionStatus.DRAFT,
        CorrectionStatus.PENDING,
        CorrectionStatus.RUNNING,
    }

    def __init__(
        self,
        store: FilesystemStore,
        mapping_versions: MappingVersionService,
    ) -> None:
        self.filesystem_store = store
        self.mapping_versions = mapping_versions
        self._request_store = MappingVersionStore(store)

    def create_request(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_id: str,
        branch_id: str,
        base_version_id: str,
        issue_id: str | None,
        aoi_id: str,
        start_frame: int,
        anchor_frame: int,
        end_frame: int,
        method: str,
        seed_mask_reference: str,
        *,
        status: CorrectionStatus = CorrectionStatus.PENDING,
        total_frames: int | None = None,
    ) -> CorrectionRequest:
        self._validate_base(
            project_id,
            recording_id,
            mapping_run_id,
            branch_id,
            base_version_id,
        )
        correction_range = CorrectionRange(
            start_frame=start_frame,
            anchor_frame=anchor_frame,
            end_frame=end_frame,
        )
        self._validate_total_frames(correction_range, total_frames)
        self._ensure_no_overlap(
            project_id,
            recording_id,
            branch_id,
            aoi_id,
            correction_range,
        )
        request = CorrectionRequest(
            correction_id=f"CORRREQ_{uuid.uuid4().hex}",
            mapping_run_id=mapping_run_id,
            branch_id=branch_id,
            base_version_id=base_version_id,
            issue_id=issue_id,
            aoi_id=aoi_id,
            start_frame=correction_range.start_frame,
            anchor_frame=correction_range.anchor_frame,
            end_frame=correction_range.end_frame,
            method=method,
            seed_mask_reference=seed_mask_reference,
            status=status,
        )
        return self._request_store.save_correction_request(project_id, recording_id, request)

    def list_requests(
        self,
        project_id: str,
        recording_id: str,
        *,
        branch_id: str | None = None,
        statuses: set[CorrectionStatus] | None = None,
    ) -> list[CorrectionRequest]:
        requests = self._request_store.list_correction_requests(project_id, recording_id, branch_id)
        if statuses is None:
            return requests
        return [request for request in requests if request.status in statuses]

    def get_request(self, project_id: str, recording_id: str, correction_id: str) -> CorrectionRequest:
        request = self._request_store.get_correction_request(project_id, recording_id, correction_id)
        if request is None:
            raise HeadGazeError(ErrorCode.SOURCE_NOT_FOUND, f"Correction request '{correction_id}' was not found.")
        return request

    def update_request(
        self,
        project_id: str,
        recording_id: str,
        correction_id: str,
        *,
        start_frame: int | None = None,
        anchor_frame: int | None = None,
        end_frame: int | None = None,
        method: str | None = None,
        seed_mask_reference: str | None = None,
        total_frames: int | None = None,
    ) -> CorrectionRequest:
        request = self.get_request(project_id, recording_id, correction_id)
        if request.status not in {CorrectionStatus.DRAFT, CorrectionStatus.PENDING}:
            raise ValueError("only draft or pending correction requests can be edited")
        correction_range = CorrectionRange(
            start_frame=request.start_frame if start_frame is None else start_frame,
            anchor_frame=request.anchor_frame if anchor_frame is None else anchor_frame,
            end_frame=request.end_frame if end_frame is None else end_frame,
        )
        self._validate_total_frames(correction_range, total_frames)
        self._ensure_no_overlap(
            project_id,
            recording_id,
            request.branch_id,
            request.aoi_id,
            correction_range,
            exclude_correction_id=request.correction_id,
        )
        updated = request.model_copy(
            update={
                "start_frame": correction_range.start_frame,
                "anchor_frame": correction_range.anchor_frame,
                "end_frame": correction_range.end_frame,
                "method": request.method if method is None else method,
                "seed_mask_reference": (
                    request.seed_mask_reference
                    if seed_mask_reference is None
                    else seed_mask_reference
                ),
                "updated_at_utc": datetime.now(timezone.utc).isoformat(),
            }
        )
        return self._request_store.save_correction_request(project_id, recording_id, updated)

    def delete_request(self, project_id: str, recording_id: str, correction_id: str) -> None:
        request = self.get_request(project_id, recording_id, correction_id)
        if request.status not in {
            CorrectionStatus.DRAFT,
            CorrectionStatus.PENDING,
            CorrectionStatus.FAILED,
            CorrectionStatus.CANCELLED,
        }:
            raise ValueError("only unstarted correction requests can be deleted")
        self._request_store.delete_correction_request(project_id, recording_id, correction_id)

    def set_status(
        self,
        project_id: str,
        recording_id: str,
        correction_id: str,
        status: CorrectionStatus,
        *,
        error_message: str | None = None,
        new_version_id: str | None = None,
    ) -> CorrectionRequest:
        request = self.get_request(project_id, recording_id, correction_id)
        updated = request.model_copy(
            update={
                "status": status,
                "error_message": error_message,
                "new_version_id": new_version_id,
                "updated_at_utc": datetime.now(timezone.utc).isoformat(),
            }
        )
        return self._request_store.save_correction_request(project_id, recording_id, updated)

    def recover_interrupted(
        self,
        project_id: str,
        recording_id: str,
        *,
        error_message: str = "Recompute was interrupted before the application closed.",
    ) -> list[CorrectionRequest]:
        """Make persisted RUNNING requests safe and retryable after a restart."""
        recovered: list[CorrectionRequest] = []
        for request in self.list_requests(project_id, recording_id):
            if request.status is not CorrectionStatus.RUNNING:
                continue
            recovered.append(
                self.set_status(
                    project_id,
                    recording_id,
                    request.correction_id,
                    CorrectionStatus.FAILED,
                    error_message=error_message,
                )
            )
        return recovered

    def _validate_base(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_id: str,
        branch_id: str,
        base_version_id: str,
    ) -> tuple[MappingVersion, object]:
        version = self.mapping_versions.get_version(project_id, recording_id, base_version_id)
        branch = self.mapping_versions.get_branch(project_id, recording_id, branch_id)
        if version.mapping_run_id != mapping_run_id or branch.mapping_run_id != mapping_run_id:
            raise ValueError("correction base and branch must belong to mapping_run_id")
        if branch.archived:
            raise ValueError("correction branch is archived")
        if branch.head_version_id != base_version_id:
            raise ValueError("correction base version is not the branch head")
        return version, branch

    def _ensure_no_overlap(
        self,
        project_id: str,
        recording_id: str,
        branch_id: str,
        aoi_id: str,
        correction_range: CorrectionRange,
        *,
        exclude_correction_id: str | None = None,
    ) -> None:
        for other in self.list_requests(project_id, recording_id, branch_id=branch_id):
            if other.correction_id == exclude_correction_id or other.status not in self._ACTIVE_STATUSES:
                continue
            if other.aoi_id != aoi_id:
                continue
            if not (
                correction_range.end_frame < other.start_frame
                or correction_range.start_frame > other.end_frame
            ):
                raise ValueError("correction range overlap for the same branch and AOI")

    @staticmethod
    def _validate_total_frames(correction_range: CorrectionRange, total_frames: int | None) -> None:
        if total_frames is not None and correction_range.end_frame >= total_frames:
            raise ValueError("end_frame must be inside total_frames")
