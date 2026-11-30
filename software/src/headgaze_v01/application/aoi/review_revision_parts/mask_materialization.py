"""Mask materialization: review stage, Parquet/PNG/CSV writing and version deltas.

Methods are moved verbatim from review_revision_service.py.  Mixed into
ReviewRevisionService; this module must not import the facade.
"""

from __future__ import annotations

import csv
import json
import os
from pathlib import Path
import shutil
from typing import Mapping, Sequence
import pyarrow as pa
import pyarrow.parquet as pq
from headgaze_v01.application.aoi.models import (
    AoiMaskRevision,
    AoiTrackState,
    FrameRangeSelection,
    MappingAssignment,
    MappingAssignmentStatus,
    MappingVersion,
    ReviewBatch,
    ReviewEditDraft,
    ReviewEditType,
    ReviewFixationView,
    ReviewSourceSnapshot,
)
from headgaze_v01.infrastructure.path_policy import create_sibling_temp_path
from headgaze_v01.application.aoi.review_revision_parts._types import ReviewRevisionValidationError
from typing import Any


class MaskMaterializationMixin:
    """Mask materialization: review stage, Parquet/PNG/CSV writing and version deltas."""

    def _write_unassign_stage(
        self,
        source: ReviewSourceSnapshot,
        parent_version_id: str,
        drafts: Sequence[ReviewEditDraft],
        staging_path: Path,
        batch: ReviewBatch,
    ) -> None:
        parent = self.get_effective_snapshot(source, version_id=parent_version_id)
        self._write_review_stage(
            source,
            parent_version_id,
            drafts,
            staging_path,
            batch,
            masks=parent.masks,
            track_states=parent.track_states,
        )

    def _write_review_stage(
        self,
        source: ReviewSourceSnapshot,
        parent_version_id: str,
        drafts: Sequence[ReviewEditDraft],
        staging_path: Path,
        batch: ReviewBatch,
        *,
        masks: Sequence[AoiMaskRevision],
        track_states: Sequence[AoiTrackState],
    ) -> None:
        # A Review rebuild executor may be backed by a legacy Cutie adapter
        # which returns model rows without the newer source-lineage fields.
        # That is not safe for an external source: a row with no source pin is
        # indistinguishable from an original-scene mask, so it must not be
        # promoted into an external child version.  Require every staged row
        # to carry the exact frozen source snapshot lineage.  This keeps a
        # source-specific child version consumable by Statistics without
        # silently reusing original-scene masks or relying on a mutable
        # active-source selector.
        if source.analysis_source_id != "original_scene":
            def pin_row(row):
                row_source = str(getattr(row, "analysis_source_id", "") or "").strip()
                if row_source != source.analysis_source_id:
                    raise ReviewRevisionValidationError(
                        "Review rebuild row lacks the exact selected analysis source"
                    )
                for field in (
                    "source_video_sha256",
                    "transfer_run_id",
                    "alignment_id",
                    "event_projection_id",
                ):
                    value = getattr(row, field, None)
                    expected = getattr(source, field, None)
                    if not str(expected or "").strip() or str(value or "").strip() != str(expected).strip():
                        raise ReviewRevisionValidationError(
                            f"Review rebuild row {field} is missing or does not match the selected source"
                        )
                row_kind = str(getattr(row, "analysis_source_kind", "") or "").strip()
                if row_kind != source.analysis_source_kind:
                    raise ReviewRevisionValidationError(
                        "Review rebuild row source kind does not match the selected source"
                    )
                return row

            masks = tuple(pin_row(row) for row in masks)
            track_states = tuple(pin_row(row) for row in track_states)
        if staging_path.exists():
            if not staging_path.is_dir():
                raise ReviewRevisionValidationError("review staging path is not a directory")
            # A previous failed pre-commit job may be safely rebuilt.  Once an
            # artifact has moved, commit intent recovery owns that directory.
            if not (staging_path / "manifest.json").is_file():
                shutil.rmtree(staging_path)
        staging_path.mkdir(parents=True, exist_ok=True)
        self._write_parquet_rows(staging_path / "masks.parquet", masks)
        self._write_parquet_rows(staging_path / "track_state.parquet", track_states)
        delta = {
            "schema_version": "review-delta/1",
            "batch_id": batch.batch_id,
            "project_id": source.project_id,
            "recording_id": source.recording_id,
            "mapping_run_id": source.mapping_run_id,
            "parent_version_id": parent_version_id,
            "source_snapshot_hash": source.snapshot_hash,
            "source_bundle_hash": source.source_bundle_hash,
            "analysis_source_id": source.analysis_source_id,
            "analysis_source_kind": source.analysis_source_kind,
            "source_video_sha256": source.video_sha256,
            "transfer_run_id": source.transfer_run_id,
            "alignment_id": source.alignment_id,
            "event_projection_id": source.event_projection_id,
            "operations": [
                {
                    "draft_id": draft.draft_id,
                    "operation": draft.operation.value,
                    "object_id": draft.object_id,
                    "fixation_id": draft.fixation_id,
                    "source_aoi_id": draft.source_aoi_id,
                    "automatic_aoi_id": draft.automatic_aoi_id,
                    "automatic_status": draft.automatic_status,
                    "fixation_ids": list(draft.fixation_ids),
                    "ranges": [list(item) for item in draft.selection.ranges],
                    "reason": draft.reason,
                    "operator": draft.operator,
                    "target_aoi_id": draft.target_aoi_id,
                    "reference": (
                        draft.reference.model_dump(mode="json")
                        if draft.reference is not None
                        else None
                    ),
                }
                for draft in drafts
            ],
        }
        delta_path = staging_path / self._DELTA_FILENAME
        delta_tmp = create_sibling_temp_path(delta_path, operation="write Review delta")
        try:
            delta_tmp.write_text(json.dumps(delta, indent=2, sort_keys=True), encoding="utf-8")
            os.replace(delta_tmp, delta_path)
        finally:
            delta_tmp.unlink(missing_ok=True)
        # A fixation-decision-only batch can also publish the child's complete
        # effective fixation table plus its derived CSV.  The manifest schema
        # declares them, which is what makes the version service require and
        # hash them; older delta-only versions keep the three-file contract.
        manifest_schema = "review-recompute/1"
        effective_artifact_paths: list[str] = []
        if self._is_fixation_decision_only(drafts):
            self._write_effective_fixation_artifacts(
                source, parent_version_id, drafts, staging_path
            )
            manifest_schema = "review-recompute/2"
            effective_artifact_paths = list(self._EFFECTIVE_ARTIFACT_NAMES)
        manifest = {
            "schema_version": manifest_schema,
            "job_id": batch.batch_id,
            "batch_id": batch.batch_id,
            "project_id": source.project_id,
            "recording_id": source.recording_id,
            "mapping_run_id": source.mapping_run_id,
            "branch_id": drafts[0].branch_id,
            "base_version_id": parent_version_id,
            "source_bundle_hash": source.source_bundle_hash,
            "source_snapshot_hash": source.snapshot_hash,
            "analysis_source_id": source.analysis_source_id,
            "analysis_source_kind": source.analysis_source_kind,
            "source_video_sha256": source.video_sha256,
            "source_status": source.source_status,
            "source_manifest_sha256": source.source_manifest_sha256,
            "transfer_run_id": source.transfer_run_id,
            "alignment_id": source.alignment_id,
            "event_projection_id": source.event_projection_id,
            "operation_manifest_ref": self._DELTA_FILENAME,
            "operation_count": len(drafts),
            "operation_types": [draft.operation.value for draft in drafts],
            "effective_artifact_paths": effective_artifact_paths,
            "mask_count": len(masks),
            "track_state_count": len(track_states),
        }
        manifest_path = staging_path / "manifest.json"
        manifest_tmp = create_sibling_temp_path(manifest_path, operation="write Review manifest")
        try:
            manifest_tmp.write_text(json.dumps(manifest, indent=2, sort_keys=True), encoding="utf-8")
            os.replace(manifest_tmp, manifest_path)
        finally:
            manifest_tmp.unlink(missing_ok=True)

    @staticmethod
    def _write_parquet_rows(
        path: Path,
        rows: Sequence[AoiMaskRevision | AoiTrackState | MappingAssignment],
    ) -> None:
        payload = [row.model_dump(mode="json") for row in rows]
        if payload:
            table = pa.Table.from_pylist(payload)
        elif path.name == "effective_fixation_assignments.parquet":
            table = pa.table({
                "object_id": pa.array([], type=pa.string()),
                "frame_index": pa.array([], type=pa.int64()),
                "aoi_id": pa.array([], type=pa.string()),
                "assignment_status": pa.array([], type=pa.string()),
                "fixation_id": pa.array([], type=pa.string()),
                "event_run_id": pa.array([], type=pa.string()),
                "candidate_aoi_ids": pa.array([], type=pa.list_(pa.string())),
                "semantic_label": pa.array([], type=pa.string()),
                "source": pa.array([], type=pa.string()),
                "supersedes_object_id": pa.array([], type=pa.string()),
            })
        elif path.name == "masks.parquet":
            table = pa.table({
                "recording_id": pa.array([], type=pa.string()),
                "frame_idx": pa.array([], type=pa.int64()),
                "aoi_id": pa.array([], type=pa.string()),
                "object_id": pa.array([], type=pa.string()),
                "frame_time_us": pa.array([], type=pa.int64()),
                "frame_pts": pa.array([], type=pa.int64()),
                "revision": pa.array([], type=pa.int64()),
                "is_active": pa.array([], type=pa.bool_()),
                "source": pa.array([], type=pa.string()),
                "mask_height": pa.array([], type=pa.int64()),
                "mask_width": pa.array([], type=pa.int64()),
                "rle_counts": pa.array([], type=pa.string()),
                "bbox_x": pa.array([], type=pa.int64()),
                "bbox_y": pa.array([], type=pa.int64()),
                "bbox_w": pa.array([], type=pa.int64()),
                "bbox_h": pa.array([], type=pa.int64()),
                "centroid_x": pa.array([], type=pa.float64()),
                "centroid_y": pa.array([], type=pa.float64()),
                "area": pa.array([], type=pa.int64()),
                "model_score_raw": pa.array([], type=pa.float64()),
                "parent_revision": pa.array([], type=pa.int64()),
                "run_id": pa.array([], type=pa.string()),
                "analysis_source_id": pa.array([], type=pa.string()),
                "analysis_source_kind": pa.array([], type=pa.string()),
                "source_video_sha256": pa.array([], type=pa.string()),
                "transfer_run_id": pa.array([], type=pa.string()),
                "alignment_id": pa.array([], type=pa.string()),
                "event_projection_id": pa.array([], type=pa.string()),
                "created_at_utc": pa.array([], type=pa.string()),
            })
        else:
            table = pa.table({
                "recording_id": pa.array([], type=pa.string()),
                "frame_idx": pa.array([], type=pa.int64()),
                "aoi_id": pa.array([], type=pa.string()),
                "run_id": pa.array([], type=pa.string()),
                "frame_time_us": pa.array([], type=pa.int64()),
                "frame_pts": pa.array([], type=pa.int64()),
                "state": pa.array([], type=pa.string()),
                "active_revision": pa.array([], type=pa.int64()),
                "model_score_raw": pa.array([], type=pa.float64()),
                "quality_score": pa.array([], type=pa.float64()),
                "review_priority": pa.array([], type=pa.float64()),
                "review_status": pa.array([], type=pa.string()),
                "analysis_source_id": pa.array([], type=pa.string()),
                "analysis_source_kind": pa.array([], type=pa.string()),
                "source_video_sha256": pa.array([], type=pa.string()),
                "transfer_run_id": pa.array([], type=pa.string()),
                "alignment_id": pa.array([], type=pa.string()),
                "event_projection_id": pa.array([], type=pa.string()),
                "updated_at_utc": pa.array([], type=pa.string()),
            })
        temporary = create_sibling_temp_path(path, operation="write Review Parquet artifact")
        try:
            pq.write_table(table, temporary)
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)

    @classmethod
    def _is_fixation_decision_only(cls, drafts: Sequence[ReviewEditDraft]) -> bool:
        return bool(drafts) and all(
            draft.operation.value in cls._FIXATION_DECISION_OPERATIONS
            for draft in drafts
        )

    def _write_effective_fixation_artifacts(
        self,
        source: ReviewSourceSnapshot,
        parent_version_id: str,
        drafts: Sequence[ReviewEditDraft],
        staging_path: Path,
    ) -> None:
        """Write the child's complete effective fixation table and its CSV.

        Both files describe the *effective* Review result: manual decisions win
        and the untouched automatic rows are carried over, while the original
        V3 evidence stays in the ``automatic_*`` columns so a consumer can
        always tell a model result from an operator decision.
        """

        parent = self.get_effective_snapshot(source, version_id=parent_version_id)
        assignments = list(parent.assignments)
        for draft in drafts:
            assignments = self._apply_fixation_decision_operation(
                assignments,
                parent.fixations,
                operation_type=draft.operation.value,
                operation={
                    "fixation_id": draft.fixation_id,
                    "fixation_ids": list(draft.fixation_ids),
                    "target_aoi_id": draft.target_aoi_id,
                    "automatic_aoi_id": draft.automatic_aoi_id,
                },
                event_run_id=source.event_run_id,
            )
        self._write_parquet_rows(
            staging_path / "effective_fixation_assignments.parquet", assignments
        )
        self._write_effective_fixation_csv(
            staging_path / "fixation_aoi_effective.csv",
            parent.fixations,
            assignments,
        )

    def _write_effective_fixation_csv(
        self,
        path: Path,
        fixations: Sequence[ReviewFixationView],
        assignments: Sequence[MappingAssignment],
    ) -> None:
        by_fixation: dict[str, list[MappingAssignment]] = {}
        for item in assignments:
            by_fixation.setdefault(str(item.fixation_id or ""), []).append(item)
        temporary = create_sibling_temp_path(path, operation="write Review effective CSV")
        try:
            with temporary.open("w", encoding="utf-8", newline="") as handle:
                writer = csv.DictWriter(handle, fieldnames=list(self._EFFECTIVE_CSV_COLUMNS))
                writer.writeheader()
                for fixation in fixations:
                    rows = by_fixation.get(fixation.fixation_id, [])
                    decision, effective_aoi, decision_source = self._effective_decision_for(
                        fixation, rows
                    )
                    writer.writerow(
                        {
                            "fixation_id": fixation.fixation_id,
                            "event_run_id": fixation.event_run_id or "",
                            "frame_start": fixation.start_frame,
                            "frame_end": fixation.end_frame,
                            "effective_aoi_id": effective_aoi or "",
                            "effective_decision": decision,
                            "effective_reason": fixation.effective_reason or "",
                            "decision_source": decision_source,
                            "automatic_aoi_id": fixation.automatic_aoi_id or "",
                            "automatic_status": fixation.automatic_status or "",
                            "automatic_confidence": (
                                ""
                                if fixation.automatic_confidence is None
                                else fixation.automatic_confidence
                            ),
                            "automatic_confidence_class": (
                                fixation.automatic_confidence_class or ""
                            ),
                            "automatic_reason": fixation.automatic_reason or "",
                            "evidence_frame_count": sum(
                                1
                                for item in rows
                                if str(item.aoi_id or "").strip()
                            ),
                            "decision_version_id": fixation.decision_version_id or "",
                        }
                    )
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)

    @staticmethod
    def _effective_decision_for(
        fixation: ReviewFixationView,
        assignments: Sequence[MappingAssignment],
    ) -> tuple[str, str | None, str]:
        """Return ``(effective_decision, effective_aoi_id, decision_source)``.

        Mirrors the fixation effective-decision rules used by
        ``get_fixations`` so a published CSV and the GUI can never disagree
        about what an operator decided.
        """

        if any(
            item.assignment_status is MappingAssignmentStatus.MANUAL_NON_FIXATION
            for item in assignments
        ):
            return "NON_FIXATION", None, "MANUAL"
        if any(
            item.assignment_status is MappingAssignmentStatus.MANUAL_UNASSIGNED
            for item in assignments
        ):
            return "MANUAL_UNASSIGNED", None, "MANUAL"
        manual_aoi = next(
            (
                str(item.aoi_id).strip()
                for item in assignments
                if item.assignment_status is MappingAssignmentStatus.MANUAL
                and str(item.aoi_id or "").strip()
            ),
            None,
        )
        if manual_aoi is not None:
            return "MANUAL_AOI", manual_aoi, "MANUAL"
        automatic_aoi = fixation.automatic_aoi_id
        if automatic_aoi is None:
            automatic_aoi = next(
                (
                    str(item.aoi_id).strip()
                    for item in fixation.assignments
                    if item.assignment_status is MappingAssignmentStatus.AUTO
                    and str(item.aoi_id or "").strip()
                ),
                None,
            )
        auto_source = str(getattr(fixation, "decision_source", "") or "").strip()
        if auto_source not in {"AUTO_V3", "AUTO_COMPOSITE"}:
            auto_source = "AUTO_V3"
        return "AUTO", automatic_aoi, auto_source

    def _apply_version_delta(
        self,
        source: ReviewSourceSnapshot,
        version: MappingVersion,
        masks: list[AoiMaskRevision],
        track_states: list[AoiTrackState],
        assignments: list[MappingAssignment],
        *,
        fixations: Sequence[ReviewFixationView] = (),
    ) -> tuple[list[AoiMaskRevision], list[AoiTrackState], list[MappingAssignment]]:
        delta_path = self._artifact_file(source, version, self._DELTA_FILENAME)
        if not delta_path.is_file():
            # A recompute child may be a complete snapshot with no sparse
            # assignment file.  Preserve its table if present and otherwise
            # inherit the parent; do not infer from artifact timestamps.
            child_masks = self._read_models(
                self._artifact_file(source, version, "masks.parquet"), AoiMaskRevision
            )
            child_states = self._read_models(
                self._artifact_file(source, version, "track_state.parquet"), AoiTrackState
            )
            return child_masks or masks, child_states or track_states, assignments
        try:
            payload = json.loads(delta_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError) as error:
            raise ReviewRevisionValidationError(f"review delta is unreadable: {delta_path}") from error
        delta_snapshot_hash = str(payload.get("source_snapshot_hash") or "").strip()
        if delta_snapshot_hash and delta_snapshot_hash != source.snapshot_hash:
            delta_bundle_hash = str(payload.get("source_bundle_hash") or "").strip()
            bundle_matches = bool(
                delta_bundle_hash
                and source.source_bundle_hash
                and delta_bundle_hash == source.source_bundle_hash
            )
            provenance_matches = (
                payload.get("recording_id", source.recording_id) == source.recording_id
                and payload.get("mapping_run_id", source.mapping_run_id) == source.mapping_run_id
            )
            manifest_matches = False
            try:
                manifest_path = self._artifact_file(source, version, "manifest.json")
                if manifest_path.is_file():
                    manifest_payload = json.loads(manifest_path.read_text(encoding="utf-8"))
                    manifest_hash = str(manifest_payload.get("source_snapshot_hash") or "").strip()
                    manifest_matches = bool(manifest_hash and manifest_hash == delta_snapshot_hash)
            except Exception:
                pass
            if not ((bundle_matches or manifest_matches) and provenance_matches):
                raise ReviewRevisionValidationError("review delta source snapshot does not match")
        # Review stages contain a complete child projection when a rebuild has
        # materialized legacy masks or produced new propagated masks.  Read it
        # before applying assignment tombstones so the effective snapshot uses
        # the child artifact while still inheriting legacy rows for an empty
        # UNASSIGN projection.
        child_masks = self._read_models(
            self._artifact_file(source, version, "masks.parquet"), AoiMaskRevision
        )
        child_states = self._read_models(
            self._artifact_file(source, version, "track_state.parquet"), AoiTrackState
        )
        resolved_masks = child_masks or masks
        resolved_track_states = child_states or track_states
        updated_assignments = list(assignments)
        operations = payload.get("operations", [])
        if not isinstance(operations, list):
            raise ReviewRevisionValidationError("review delta operations must be a list")
        for operation in operations:
            if not isinstance(operation, Mapping):
                raise ReviewRevisionValidationError("review delta operation must be an object")
            operation_type = operation.get("operation")
            if operation_type in {
                ReviewEditType.UNASSIGN.value,
                ReviewEditType.REBUILD.value,
            }:
                object_id = str(operation.get("object_id", "")).strip()
                ranges = FrameRangeSelection(
                    ranges=tuple(tuple(item) for item in operation.get("ranges", [])),
                    event_run_id=source.event_run_id,
                    source_fingerprint=source.snapshot_hash,
                    total_frames=source.total_frames,
                )
                target_aoi_id = (
                    str(operation.get("target_aoi_id") or "").strip()
                    if operation_type == ReviewEditType.REBUILD.value
                    else None
                )
                if operation_type == ReviewEditType.REBUILD.value and not target_aoi_id:
                    raise ReviewRevisionValidationError(
                        "REBUILD delta requires a target AOI"
                    )
                for index, assignment in enumerate(updated_assignments):
                    if assignment.object_id == object_id and ranges.contains(assignment.frame_index):
                        updated_assignments[index] = assignment.model_copy(
                            update={
                                "aoi_id": target_aoi_id,
                                "assignment_status": (
                                    MappingAssignmentStatus.MANUAL_UNASSIGNED
                                    if operation_type == ReviewEditType.UNASSIGN.value
                                    else MappingAssignmentStatus.MANUAL
                                ),
                                "source": (
                                    assignment.source
                                    if operation_type == ReviewEditType.UNASSIGN.value
                                    else "review_rebuild"
                                ),
                            }
                        )
                if operation_type == ReviewEditType.REBUILD.value:
                    existing_keys = {
                        (item.object_id, item.frame_index)
                        for item in updated_assignments
                    }
                    requested_fixation_ids = {
                        str(item).strip()
                        for item in operation.get("fixation_ids", [])
                        if str(item).strip()
                    }
                    for start, end in ranges.ranges:
                        for frame_index in range(start, end + 1):
                            key = (object_id, frame_index)
                            if key in existing_keys:
                                continue
                            fixation_id = next(
                                (
                                    fixation.fixation_id
                                    for fixation in fixations
                                    if fixation.fixation_id in requested_fixation_ids
                                    and fixation.start_frame <= frame_index <= fixation.end_frame
                                ),
                                None,
                            )
                            if fixation_id is None:
                                continue
                            updated_assignments.append(
                                MappingAssignment(
                                    object_id=object_id,
                                    frame_index=frame_index,
                                    aoi_id=target_aoi_id,
                                    assignment_status=MappingAssignmentStatus.MANUAL,
                                    fixation_id=fixation_id,
                                    event_run_id=source.event_run_id,
                                    candidate_aoi_ids=(target_aoi_id,),
                                    source="review_rebuild",
                                )
                            )
                            existing_keys.add(key)
            elif operation_type in {
                ReviewEditType.ASSIGN_FIXATION_AOI.value,
                ReviewEditType.UNASSIGN_FIXATION_AOI.value,
                ReviewEditType.MARK_NON_FIXATION.value,
                ReviewEditType.RESTORE_AUTO_DECISION.value,
            }:
                updated_assignments = self._apply_fixation_decision_operation(
                    updated_assignments,
                    fixations,
                    operation_type=operation_type,
                    operation=operation,
                    event_run_id=source.event_run_id,
                )
            else:
                raise ReviewRevisionValidationError(
                    f"unsupported review delta operation: {operation_type}"
                )
        return resolved_masks, resolved_track_states, updated_assignments

    @classmethod
    def _apply_fixation_decision_operation(
        cls,
        assignments: Sequence[MappingAssignment],
        fixations: Sequence[ReviewFixationView],
        *,
        operation_type: str,
        operation: Mapping[str, Any],
        event_run_id: str | None,
    ) -> list[MappingAssignment]:
        """Apply one fixation-keyed decision to an assignment list.

        Shared by the immutable delta replay and the Review stage writer so a
        child version's effective table can never disagree with what replaying
        its own delta produces.
        """

        updated_assignments = list(assignments)
        fixation_id = str(operation.get("fixation_id") or "").strip()
        if not fixation_id:
            raise ReviewRevisionValidationError(
                "fixation decision delta requires fixation_id"
            )
        requested_fixation_ids = {
            str(item).strip()
            for item in operation.get("fixation_ids", [])
            if str(item).strip()
        }
        if requested_fixation_ids and fixation_id not in requested_fixation_ids:
            raise ReviewRevisionValidationError(
                "fixation decision delta identity does not match its selection"
            )
        target_aoi_id = str(operation.get("target_aoi_id") or "").strip() or None
        automatic_aoi_id = str(operation.get("automatic_aoi_id") or "").strip() or None
        for index, assignment in enumerate(updated_assignments):
            if assignment.fixation_id != fixation_id:
                continue
            if operation_type == ReviewEditType.MARK_NON_FIXATION.value:
                updated_assignments[index] = assignment.model_copy(
                    update={
                        "aoi_id": None,
                        "assignment_status": MappingAssignmentStatus.MANUAL_NON_FIXATION,
                        "source": "review_fixation_decision",
                    }
                )
            elif operation_type == ReviewEditType.UNASSIGN_FIXATION_AOI.value:
                updated_assignments[index] = assignment.model_copy(
                    update={
                        "aoi_id": None,
                        "assignment_status": MappingAssignmentStatus.MANUAL_UNASSIGNED,
                        "candidate_aoi_ids": (),
                        "source": "review_fixation_decision",
                    }
                )
            elif operation_type == ReviewEditType.ASSIGN_FIXATION_AOI.value:
                if not target_aoi_id:
                    raise ReviewRevisionValidationError(
                        "ASSIGN_FIXATION_AOI delta requires target AOI"
                    )
                updated_assignments[index] = assignment.model_copy(
                    update={
                        "aoi_id": target_aoi_id,
                        "assignment_status": MappingAssignmentStatus.MANUAL,
                        "candidate_aoi_ids": (target_aoi_id,),
                        "source": "review_fixation_decision",
                    }
                )
            else:
                updated_assignments[index] = assignment.model_copy(
                    update={
                        "aoi_id": automatic_aoi_id,
                        "assignment_status": MappingAssignmentStatus.AUTO,
                        "candidate_aoi_ids": (
                            (automatic_aoi_id,) if automatic_aoi_id else ()
                        ),
                        "source": "AUTO_V3",
                    }
                )
        # A V3 fixation result may not have a matching object row.
        # Materialize one stable fixation row per frame only in the
        # immutable child projection; the raw V3 artifact is untouched.
        existing_keys = {
            (item.fixation_id, item.frame_index)
            for item in updated_assignments
        }
        fixation = next(
            (item for item in fixations if item.fixation_id == fixation_id),
            None,
        )
        if fixation is None:
            raise ReviewRevisionValidationError(
                "fixation decision references an unknown fixation"
            )
        if operation_type == ReviewEditType.MARK_NON_FIXATION.value:
            materialized_aoi = None
            materialized_status = MappingAssignmentStatus.MANUAL_NON_FIXATION
            materialized_source = "review_fixation_decision"
        elif operation_type == ReviewEditType.UNASSIGN_FIXATION_AOI.value:
            materialized_aoi = None
            materialized_status = MappingAssignmentStatus.MANUAL_UNASSIGNED
            materialized_source = "review_fixation_decision"
        elif operation_type == ReviewEditType.ASSIGN_FIXATION_AOI.value:
            materialized_aoi = target_aoi_id
            materialized_status = MappingAssignmentStatus.MANUAL
            materialized_source = "review_fixation_decision"
        else:
            materialized_aoi = automatic_aoi_id
            materialized_status = MappingAssignmentStatus.AUTO
            materialized_source = "AUTO_V3"
        for frame_index in range(fixation.start_frame, fixation.end_frame + 1):
            key = (fixation_id, frame_index)
            if key in existing_keys:
                continue
            updated_assignments.append(
                MappingAssignment(
                    object_id="",
                    frame_index=frame_index,
                    aoi_id=materialized_aoi,
                    assignment_status=materialized_status,
                    fixation_id=fixation_id,
                    event_run_id=event_run_id,
                    candidate_aoi_ids=(
                        (materialized_aoi,) if materialized_aoi else ()
                    ),
                    source=materialized_source,
                )
            )
            existing_keys.add(key)
        return updated_assignments
