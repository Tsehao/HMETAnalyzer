"""Structured multi-factor Epoch design and section service.

This is the active Epoch service. The former V1 label/span persistence flow
and its callers have been removed; annotation designs, conditions, and
sections use the V2 contracts and namespaced store.  Marker-driven batch
segmentation shares the same design/condition/section contracts: one preview
becomes exactly one DRAFT revision, and marker provenance rides along in
per-revision sidecars that survive every later manual revision.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterable, Optional

from headgaze_v01.api.contracts import (
    CommitEpochSegmentationRequest,
    DeleteEpochSectionRequest,
    EpochConditionDTO,
    EpochFactorAssignmentDTO,
    EpochFactorDTO,
    EpochSegmentationCandidateDTO,
    EpochSegmentationPreviewDTO,
    EpochSegmentationReceiptDTO,
    EpochSectionDTO,
    EpochSectionRevisionDTO,
    FinalizeEpochSectionsRequest,
    GetEpochDesignRequest,
    GetEpochSectionRevisionRequest,
    GetEpochSegmentationPreviewRequest,
    ProjectEpochDesignDTO,
    ReopenEpochSectionsRequest,
    ResolveEpochConditionRequest,
    SaveEpochDesignRequest,
    SaveEpochSectionRequest,
)
from headgaze_v01.api.errors import ErrorCode, HeadGazeError
from headgaze_v01.application.epoch_models import (
    EpochCondition,
    EpochFactor,
    EpochFactorAssignment,
    EpochLevel,
    EpochSection,
    EpochSectionRevision,
    EpochTimeQuality,
    EpochV2RevisionStatus,
    ProjectEpochDesign,
    utc_now_iso,
)
from headgaze_v01.application.epoch_time_boundaries import EpochTimeBoundaryResolver
from headgaze_v01.application.marker_models import (
    MarkerAvailability,
    MarkerSegmentationMode,
)
from headgaze_v01.domain.ids import new_ulid
from headgaze_v01.infrastructure.epoch_store import EpochStore
from headgaze_v01.infrastructure.filesystem_store import FilesystemStore


class EpochV2Service:
    """Validate multi-factor design/condition/section operations."""

    _condition_palette = ("#2563EB", "#7C3AED", "#0891B2", "#059669", "#DC2626", "#D97706")

    def __init__(self, filesystem_store: FilesystemStore) -> None:
        self._store = EpochStore(filesystem_store)
        self._segmentation_service = None

    def set_segmentation_service(self, service) -> None:
        """Install the marker segmentation engine (engine wiring)."""

        self._segmentation_service = service

    def get_design(self, request: GetEpochDesignRequest) -> ProjectEpochDesignDTO:
        design = self._store.load_design(request.project_id, request.design_revision_id)
        if design is None:
            raise HeadGazeError(ErrorCode.SOURCE_NOT_FOUND, "No structured Epoch design has been saved for this project.")
        return self._design_dto(design)

    def save_design(self, request: SaveEpochDesignRequest) -> ProjectEpochDesignDTO:
        factors = self._factors_from_dto(request.factors)
        if not factors:
            raise HeadGazeError(ErrorCode.EPOCH_DESIGN_INVALID, "At least one factor with one level is required.")
        if any(not factor.levels for factor in factors if factor.active):
            raise HeadGazeError(ErrorCode.EPOCH_DESIGN_INVALID, "Every active factor must contain at least one level.")
        current = self._store.load_design(request.project_id)
        if current is not None:
            referenced_by_factor: dict[str, set[str]] = {}
            for condition in self._store.load_conditions(request.project_id, current.design_revision_id):
                for assignment in condition.assignments:
                    referenced_by_factor.setdefault(assignment.factor_id, set()).add(assignment.level_id)
            incoming_by_id = {factor.factor_id: factor for factor in factors}
            preserved: list[EpochFactor] = []
            for old_factor in current.factors:
                incoming = incoming_by_id.get(old_factor.factor_id)
                referenced_levels = referenced_by_factor.get(old_factor.factor_id, set())
                if incoming is None:
                    preserved.append(old_factor.model_copy(update={"active": False, "levels": tuple(level.model_copy(update={"active": False}) if level.level_id in referenced_levels else level for level in old_factor.levels)}))
                    continue
                incoming_levels = {level.level_id for level in incoming.levels}
                missing_levels = tuple(level for level in old_factor.levels if level.level_id in referenced_levels and level.level_id not in incoming_levels)
                if missing_levels:
                    incoming = incoming.model_copy(update={"levels": (*incoming.levels, *(level.model_copy(update={"active": False}) for level in missing_levels))})
                    incoming_by_id[incoming.factor_id] = incoming
            factors = list(incoming_by_id.values())
            factors.extend(item for item in preserved if item.factor_id not in incoming_by_id)
        try:
            design = self._store.commit_design(
                request.project_id,
                tuple(factors),
                request.expected_design_revision_id,
            )
        except ValueError as error:
            raise HeadGazeError(ErrorCode.EPOCH_DESIGN_INVALID, str(error)) from error
        return self._design_dto(design)

    def resolve_condition(self, request: ResolveEpochConditionRequest) -> EpochConditionDTO:
        design = self._require_design(request.project_id, request.design_revision_id)
        assignments = self._validate_assignments(design, request.assignments)
        display_name = self._condition_name(design, assignments)
        existing = tuple(self._store.load_conditions(request.project_id, design.design_revision_id))
        key = (design.design_revision_id, tuple(sorted((item.factor_id, item.level_id) for item in assignments)))
        for condition in existing:
            if condition.normalized_key() == key:
                return self._condition_dto(condition)
        color = request.color_hex or self._condition_palette[len(existing) % len(self._condition_palette)]
        condition = self._store.resolve_or_create_condition(
            EpochCondition(
                condition_id=f"ec_{new_ulid()[:12]}",
                project_id=request.project_id,
                design_revision_id=design.design_revision_id,
                assignments=tuple(assignments),
                display_name=display_name,
                color_hex=color,
            )
        )
        return self._condition_dto(condition)

    def get_section_revision(self, request: GetEpochSectionRevisionRequest) -> EpochSectionRevisionDTO:
        revision = self._store.load_section_revision(
            request.project_id,
            request.recording_id,
            request.epoch_revision_id,
            request.analysis_source_id,
        )
        if revision.analysis_source_id != request.analysis_source_id:
            raise HeadGazeError(ErrorCode.EPOCH_VIDEO_CHANGED, "The requested Epoch V2 revision belongs to another source.")
        return self._revision_dto(revision)

    def save_section(self, request: SaveEpochSectionRequest) -> EpochSectionRevisionDTO:
        if request.total_frames > 0 and request.end_frame_idx >= request.total_frames:
            raise HeadGazeError(ErrorCode.EPOCH_FRAME_RANGE_INVALID, "The end frame is outside the recording.")
        design = self._require_design(request.project_id, request.design_revision_id)
        assignments = self._validate_assignments(design, request.assignments)
        active_id = self._store._load_v2_active_revision_id(request.project_id, request.recording_id, request.analysis_source_id)
        if request.based_on_revision_id is not None and request.based_on_revision_id != active_id:
            raise HeadGazeError(ErrorCode.EPOCH_REVISION_CONFLICT, "A newer Epoch V2 revision exists. Reload before saving.", recoverable=True)
        parent = None
        if active_id:
            parent = self._store.load_section_revision(request.project_id, request.recording_id, active_id, request.analysis_source_id)
            if parent.video_sha256 != request.video_sha256 or parent.total_frames != request.total_frames:
                raise HeadGazeError(ErrorCode.EPOCH_VIDEO_CHANGED, "The current video/source does not match the Epoch V2 revision.")
            if parent.design_revision_id != request.design_revision_id:
                raise HeadGazeError(ErrorCode.EPOCH_DESIGN_REVISION_CONFLICT, "The selected design is not the design used by this revision.")
            if parent.status == EpochV2RevisionStatus.FINALIZED:
                raise HeadGazeError(
                    ErrorCode.EPOCH_REVISION_CONFLICT,
                    "This Epoch revision is finalized. Reopen it before editing sections.",
                    recoverable=True,
                )
        time_bounds = EpochTimeBoundaryResolver.resolve_section_bounds(
            request.start_frame_idx,
            request.end_frame_idx,
            frame_rate=request.frame_rate,
            start_time_us=request.start_time_us,
            end_time_exclusive_us=request.end_time_exclusive_us,
            quality=request.time_quality,
            timestamp_index_path=self._timestamp_index_path(
                request.project_id,
                request.recording_id,
                request.analysis_source_id,
            ),
        )
        retained = list(parent.sections if parent else ())
        supersedes = None
        if request.edited_section_id:
            prior = next((item for item in retained if item.section_id == request.edited_section_id), None)
            if prior is None:
                raise HeadGazeError(ErrorCode.SOURCE_NOT_FOUND, "The Epoch section selected for editing no longer exists.")
            retained = [item for item in retained if item.section_id != request.edited_section_id]
            supersedes = prior.section_id
        for item in retained:
            if self._ranges_overlap(request.start_frame_idx, request.end_frame_idx, item.start_frame_idx, item.end_frame_idx):
                hint = f"相邻区间请从第 {item.end_frame_idx + 1} 帧开始。" if request.start_frame_idx == item.end_frame_idx else ""
                raise HeadGazeError(
                    ErrorCode.EPOCH_SECTION_OVERLAP,
                    f"所选区间 [{request.start_frame_idx}, {request.end_frame_idx}] 与已有区间 [{item.start_frame_idx}, {item.end_frame_idx}] 重叠。{hint}".strip(),
                    message_params={"conflicting_section_id": item.section_id},
                )
        # Resolve/create the condition only after all conflict checks pass so
        # a rejected overlap cannot leave an unused condition catalog entry.
        condition = self.resolve_condition(
            ResolveEpochConditionRequest(
                project_id=request.project_id,
                design_revision_id=design.design_revision_id,
                assignments=[item.model_copy() for item in request.assignments],
            )
        )
        conditions = tuple(parent.conditions if parent else ())
        if not any(item.condition_id == condition.condition_id for item in conditions):
            conditions = (*conditions, self._condition_model(condition))
        section = EpochSection(
            project_id=request.project_id,
            recording_id=request.recording_id,
            section_id=f"es_{new_ulid()[:12]}",
            condition_id=condition.condition_id,
            design_revision_id=design.design_revision_id,
            analysis_source_id=request.analysis_source_id,
            analysis_source_kind=request.analysis_source_kind,
            video_sha256=request.video_sha256,
            event_projection_id=request.event_projection_id,
            start_frame_idx=request.start_frame_idx,
            end_frame_idx=request.end_frame_idx,
            start_time_us=time_bounds.start_time_us,
            end_time_exclusive_us=time_bounds.end_time_exclusive_us,
            time_quality=time_bounds.quality,
            time_index_id=(
                request.time_index_id
                or (
                    "video_timestamp.csv"
                    if time_bounds.quality == EpochTimeQuality.INDEXED
                    else None
                )
            ),
            supersedes_section_id=supersedes,
            note=request.note,
        )
        revision = EpochSectionRevision(
            epoch_revision_id="",
            project_id=request.project_id,
            recording_id=request.recording_id,
            parent_revision_id=active_id,
            status=EpochV2RevisionStatus.DRAFT,
            design_revision_id=design.design_revision_id,
            analysis_source_id=request.analysis_source_id,
            analysis_source_kind=request.analysis_source_kind,
            video_sha256=request.video_sha256,
            total_frames=request.total_frames,
            sections=tuple(sorted((*retained, section), key=lambda item: (item.start_frame_idx, item.section_id))),
            conditions=conditions,
            design=design,
        )
        sidecars = self._sidecars_for_manual_mutation(
            request.project_id,
            request.recording_id,
            active_id,
            edited_old_id=supersedes,
            new_section=section,
        )
        return self._revision_dto(self._store.commit_section_revision(revision, sidecars or None))

    def _timestamp_index_path(
        self,
        project_id: str,
        recording_id: str,
        analysis_source_id: str,
    ) -> Path | None:
        """Return the existing source frame index without creating a rival cache.

        Original recordings already persist ``source/video_timestamp.csv``.
        Synced external sources may not have a scene-frame index; those sources
        intentionally fall back to the caller's explicit times or confirmed
        CFR metadata instead of scanning or decoding video during a save.
        """

        if str(analysis_source_id or "original_scene") != "original_scene":
            return None
        try:
            path = self._store._filesystem_store.recording_path(
                project_id, recording_id
            ) / "source" / "video_timestamp.csv"
        except (HeadGazeError, OSError):
            return None
        return path if path.is_file() else None

    def delete_section(self, request: DeleteEpochSectionRequest) -> EpochSectionRevisionDTO:
        active_id = self._store._load_v2_active_revision_id(request.project_id, request.recording_id, request.analysis_source_id)
        if active_id != request.based_on_revision_id:
            raise HeadGazeError(ErrorCode.EPOCH_REVISION_CONFLICT, "A newer Epoch V2 revision exists. Reload before deleting.", recoverable=True)
        parent = self._store.load_section_revision(request.project_id, request.recording_id, active_id, request.analysis_source_id)
        if parent.video_sha256 != request.video_sha256 or parent.total_frames != request.total_frames:
            raise HeadGazeError(ErrorCode.EPOCH_VIDEO_CHANGED, "The current video/source does not match the Epoch V2 revision.")
        if parent.status == EpochV2RevisionStatus.FINALIZED:
            raise HeadGazeError(
                ErrorCode.EPOCH_REVISION_CONFLICT,
                "This Epoch revision is finalized. Reopen it before deleting sections.",
                recoverable=True,
            )
        retained = tuple(item for item in parent.sections if item.section_id != request.section_id)
        if len(retained) == len(parent.sections):
            raise HeadGazeError(ErrorCode.SOURCE_NOT_FOUND, "The Epoch section selected for deletion no longer exists.")
        revision = parent.model_copy(update={"epoch_revision_id": "", "parent_revision_id": parent.epoch_revision_id, "status": EpochV2RevisionStatus.DRAFT, "sections": retained, "created_at_utc": utc_now_iso()})
        sidecars = self._sidecars_for_manual_mutation(
            request.project_id,
            request.recording_id,
            parent.epoch_revision_id,
            deleted_old_id=request.section_id,
        )
        return self._revision_dto(self._store.commit_section_revision(revision, sidecars or None))

    def finalize_sections(self, request: FinalizeEpochSectionsRequest) -> EpochSectionRevisionDTO:
        revision = self._store.load_section_revision(request.project_id, request.recording_id, request.epoch_revision_id, request.analysis_source_id)
        if revision.status == EpochV2RevisionStatus.FINALIZED:
            return self._revision_dto(revision)
        if not revision.sections:
            raise HeadGazeError(ErrorCode.EPOCH_NOT_FINALIZABLE, "当前 recording 尚未保存任何适用的 Epoch 区间；请先添加区间，或在后续版本中明确记录无适用区间原因。")
        if any(section.time_quality == EpochTimeQuality.UNRESOLVED or section.start_time_us is None or section.end_time_exclusive_us is None for section in revision.sections):
            raise HeadGazeError(ErrorCode.EPOCH_NOT_FINALIZABLE, "Every Epoch section needs resolved source-relative time boundaries before confirmation.")
        finalized = revision.model_copy(update={"epoch_revision_id": "", "parent_revision_id": revision.epoch_revision_id, "status": EpochV2RevisionStatus.FINALIZED, "finalized_at_utc": utc_now_iso()})
        sidecars = self._store.load_generation_sidecars(request.project_id, request.recording_id, revision.epoch_revision_id)
        return self._revision_dto(self._store.commit_section_revision(finalized, sidecars or None))

    def reopen_sections(self, request: ReopenEpochSectionsRequest) -> EpochSectionRevisionDTO:
        revision = self._store.load_section_revision(request.project_id, request.recording_id, request.epoch_revision_id, request.analysis_source_id)
        reopened = revision.model_copy(update={"epoch_revision_id": "", "parent_revision_id": revision.epoch_revision_id, "status": EpochV2RevisionStatus.DRAFT, "finalized_at_utc": None})
        sidecars = self._store.load_generation_sidecars(request.project_id, request.recording_id, revision.epoch_revision_id)
        return self._revision_dto(self._store.commit_section_revision(reopened, sidecars or None))

    # ------------------------------------------------------------------
    # Marker-generation provenance sidecars
    # ------------------------------------------------------------------
    def _sidecars_for_manual_mutation(
        self,
        project_id: str,
        recording_id: str,
        parent_revision_id: Optional[str],
        *,
        edited_old_id: Optional[str] = None,
        deleted_old_id: Optional[str] = None,
        new_section: Optional[EpochSection] = None,
    ) -> dict[str, str]:
        """Inherit generation sidecars across manual revisions (plan 8.3).

        A manual edit of a generated section marks the old entry as
        overridden and links the replacement; deletions are recorded so the
        provenance trail stays complete.  Revisions without sidecars keep
        working exactly as before.
        """

        sidecars = self._store.load_generation_sidecars(project_id, recording_id, parent_revision_id) if parent_revision_id else {}
        origins_text = sidecars.get("section_origins.json")
        if not origins_text or (edited_old_id is None and deleted_old_id is None):
            return sidecars
        try:
            entries = json.loads(origins_text)
        except ValueError:
            entries = []
        entries = [item for item in entries if isinstance(item, dict)]
        if edited_old_id is not None:
            for entry in entries:
                if entry.get("section_id") == edited_old_id:
                    entry["override"] = True
            if new_section is not None:
                entries.append({
                    "section_id": new_section.section_id,
                    "origin": "manual_edit_of_generated",
                    "supersedes_section_id": edited_old_id,
                    "override": True,
                })
        if deleted_old_id is not None:
            for entry in entries:
                if entry.get("section_id") == deleted_old_id:
                    entry["deleted"] = True
        sidecars["section_origins.json"] = json.dumps(entries, ensure_ascii=False, indent=2)
        return sidecars

    # ------------------------------------------------------------------
    # Marker-driven batch segmentation (preview + one atomic commit)
    # ------------------------------------------------------------------
    def _marker_generation_context(self):
        if self._segmentation_service is None:
            raise HeadGazeError(
                ErrorCode.MARKER_SEGMENTATION_BLOCKED,
                "Marker-driven segmentation is not wired into this engine.",
            )
        return self._segmentation_service

    def _compute_marker_segmentation(self, request) -> Any:
        service = self._marker_generation_context()
        marker_store = service.marker_store
        marker_revision = None
        if request.marker_revision_id:
            marker_revision = marker_store.load_revision(
                request.project_id, request.recording_id,
                request.marker_revision_id, request.analysis_source_id,
            )
        else:
            marker_revision = marker_store.load_active_revision(
                request.project_id, request.recording_id, request.analysis_source_id,
            )
        rule_set = None
        if request.rule_revision_id:
            rule_set = marker_store.load_rule_revision(request.project_id, request.rule_revision_id)
        else:
            rule_set = marker_store.load_active_rule_revision(request.project_id, request.design_revision_id)
        active_id = self._store._load_v2_active_revision_id(
            request.project_id, request.recording_id, request.analysis_source_id,
        )
        parent = None
        if active_id:
            parent = self._store.load_section_revision(
                request.project_id, request.recording_id, active_id, request.analysis_source_id,
            )
        try:
            segmentation_mode = MarkerSegmentationMode(str(request.segmentation_mode))
        except ValueError as error:
            raise HeadGazeError(ErrorCode.INVALID_ARGUMENT, f"Unsupported segmentation mode: {request.segmentation_mode}") from error
        return service.compute_segmentation(
            project_id=request.project_id,
            recording_id=request.recording_id,
            analysis_source_id=request.analysis_source_id,
            analysis_source_kind=request.analysis_source_kind,
            video_sha256=request.video_sha256,
            total_frames=request.total_frames,
            frame_index_base=request.frame_index_base,
            artifact_paths=dict(request.artifact_paths or {}),
            marker_revision=marker_revision,
            rule_set=rule_set,
            design_revision_id=request.design_revision_id,
            segmentation_mode=segmentation_mode,
            existing_sections=parent.sections if parent else (),
            excluded_marker_ids=tuple(request.excluded_marker_ids or ()),
            base_epoch_revision_id=active_id,
        )

    @staticmethod
    def _marker_diag_dtos(diagnostics):
        from headgaze_v01.api.contracts import MarkerDiagnosticDTO

        return [
            MarkerDiagnosticDTO.model_validate(item.model_dump(mode="json"))
            for item in diagnostics
        ]

    def preview_epoch_sections_from_markers(self, request: GetEpochSegmentationPreviewRequest) -> EpochSegmentationPreviewDTO:
        from headgaze_v01.api.contracts import EpochSegmentationCandidateDTO, MarkerProjectionDTO

        computation = self._compute_marker_segmentation(request)
        return EpochSegmentationPreviewDTO(
            preview_id=computation.preview_id,
            project_id=computation.project_id,
            recording_id=computation.recording_id,
            analysis_source_id=computation.analysis_source_id,
            signature_sha256=computation.signature_sha256,
            projection=MarkerProjectionDTO.model_validate(computation.projection.model_dump(mode="json")),
            candidates=[
                EpochSegmentationCandidateDTO.model_validate(item.model_dump(mode="json"))
                for item in computation.pairing.candidates
            ],
            warnings=self._marker_diag_dtos(
                item for item in computation.pairing.diagnostics if item.severity != "error"
            ),
            errors=self._marker_diag_dtos(
                item for item in computation.pairing.diagnostics if item.severity == "error"
            ),
            submittable=computation.submittable,
            existing_section_count=computation.existing_section_count,
            overlapping_existing_count=computation.overlapping_existing_count,
            created_at_utc=utc_now_iso(),
        )

    def commit_epoch_sections_from_markers(self, request: CommitEpochSegmentationRequest) -> EpochSegmentationReceiptDTO:
        """Turn one preview into exactly one DRAFT revision (plan section 8).

        Everything is recomputed from the fixed store snapshots; the UI's
        preview token only proves the inputs have not moved.  Re-submitting
        the same generation signature returns the existing revision without
        duplicating sections.
        """

        computation = self._compute_marker_segmentation(request)
        if str(request.expected_signature_sha256) != computation.signature_sha256:
            raise HeadGazeError(
                ErrorCode.MARKER_SIGNATURE_STALE,
                "Marker/rule/source inputs changed since the preview; regenerate the preview before saving.",
                recoverable=True,
            )
        active_id = computation.base_epoch_revision_id
        if active_id:
            active = self._store.load_section_revision(
                request.project_id, request.recording_id, active_id, request.analysis_source_id,
            )
            # Idempotency compares the embedded generation signature, not the
            # sidecar file checksum (which also covers the timestamp).
            active_generation = self._store.load_generation_sidecars(
                request.project_id, request.recording_id, active_id,
            ).get("generation.json", "{}")
            try:
                embedded_signature = json.loads(active_generation).get("signature_sha256")
            except ValueError:
                embedded_signature = None
            if embedded_signature == computation.signature_sha256:
                return self._segmentation_receipt(active, computation.signature_sha256, created_revision=False, kept=len(active.sections), replaced=0, added=0)
            if active.status == EpochV2RevisionStatus.FINALIZED:
                raise HeadGazeError(
                    ErrorCode.EPOCH_REVISION_CONFLICT,
                    "This Epoch revision is finalized. Reopen it before generating sections from markers.",
                    recoverable=True,
                )
            if active.video_sha256 != request.video_sha256 or active.total_frames != request.total_frames:
                raise HeadGazeError(
                    ErrorCode.EPOCH_VIDEO_CHANGED,
                    "The current video/source does not match the Epoch V2 revision.",
                )
        if not computation.submittable:
            errors = "; ".join(item.message for item in computation.pairing.diagnostics if item.severity == "error")
            raise HeadGazeError(
                ErrorCode.MARKER_SEGMENTATION_BLOCKED,
                errors or "The segmentation preview is not submittable.",
            )

        design = self._require_design(request.project_id, request.design_revision_id)
        parent = None
        if active_id:
            parent = self._store.load_section_revision(
                request.project_id, request.recording_id, active_id, request.analysis_source_id,
            )
        origins = self._load_section_origins(request.project_id, request.recording_id, active_id)
        retained = list(parent.sections if parent else ())
        replaced_count = 0
        replace_signature = getattr(request, "replace_batch_signature", None)
        if (
            MarkerSegmentationMode(str(request.segmentation_mode)) == MarkerSegmentationMode.REPLACE_GENERATED_BATCH
            and replace_signature
        ):
            generated_ids = {
                entry.get("section_id")
                for entry in origins
                if entry.get("generation_signature_sha256") == replace_signature
                and not entry.get("override")
                and not entry.get("deleted")
            }
            kept_sections = tuple(
                section for section in retained if section.section_id not in generated_ids
            )
            replaced_count = len(retained) - len(kept_sections)
            retained = list(kept_sections)

        conditions = tuple(parent.conditions if parent else ())
        condition_ids = {item.condition_id for item in conditions}
        new_sections: list[EpochSection] = []
        new_origins: list[dict[str, Any]] = []
        seen_condition_keys: dict[tuple[str, str], str] = {}
        for candidate in computation.pairing.candidates:
            key = (candidate.factor_id, candidate.level_id)
            condition_id = seen_condition_keys.get(key)
            if condition_id is None:
                condition = self.resolve_condition(ResolveEpochConditionRequest(
                    project_id=request.project_id,
                    design_revision_id=design.design_revision_id,
                    assignments=[EpochFactorAssignmentDTO(factor_id=candidate.factor_id, level_id=candidate.level_id)],
                ))
                condition_id = condition.condition_id
                seen_condition_keys[key] = condition_id
                if condition_id not in condition_ids:
                    conditions = (*conditions, self._condition_model(condition))
                    condition_ids.add(condition_id)
            section = EpochSection(
                project_id=request.project_id,
                recording_id=request.recording_id,
                section_id=f"es_{new_ulid()[:12]}",
                condition_id=condition_id,
                design_revision_id=design.design_revision_id,
                analysis_source_id=request.analysis_source_id,
                analysis_source_kind=request.analysis_source_kind,
                video_sha256=request.video_sha256,
                event_projection_id=None,
                start_frame_idx=int(candidate.start_frame_idx),
                end_frame_idx=int(candidate.end_frame_idx),
                start_time_us=candidate.start_time_us,
                end_time_exclusive_us=candidate.end_time_exclusive_us,
                time_quality=(
                    EpochTimeQuality(candidate.time_quality)
                    if candidate.time_quality in {"indexed", "cfr_derived"}
                    else EpochTimeQuality.UNRESOLVED
                ),
                time_index_id=computation.projection.time_index_id,
                note=None,
            )
            new_sections.append(section)
            new_origins.append({
                "section_id": section.section_id,
                "origin": "marker_generated",
                "candidate_id": candidate.candidate_id,
                "rule_id": candidate.rule_id,
                "start_marker_id": candidate.start_marker_id,
                "end_marker_id": candidate.end_marker_id,
                "condition_id": condition_id,
                "generation_signature_sha256": computation.signature_sha256,
                "override": False,
                "deleted": False,
            })
        # Overlap validation across retained + generated sections before any
        # catalog write below would be wasted — but conditions were already
        # resolved above; keep the strict check right before building the
        # revision so a rejected batch publishes nothing.
        all_sections = sorted((*retained, *new_sections), key=lambda item: (item.start_frame_idx, item.end_frame_idx, item.section_id))
        for earlier, later in zip(all_sections, all_sections[1:]):
            if self._ranges_overlap(later.start_frame_idx, later.end_frame_idx, earlier.start_frame_idx, earlier.end_frame_idx):
                raise HeadGazeError(
                    ErrorCode.EPOCH_SECTION_OVERLAP,
                    f"Generated range {later.start_frame_idx}–{later.end_frame_idx} overlaps {earlier.start_frame_idx}–{earlier.end_frame_idx}.",
                    message_params={"conflicting_section_id": later.section_id},
                )
        sidecars = self._build_generation_sidecars(
            request, computation, new_origins,
            existing_origins=origins,
            replaced_signature=replace_signature if replaced_count else None,
            kept_count=len(retained),
            replaced_count=replaced_count,
        )
        revision = EpochSectionRevision(
            epoch_revision_id="",
            project_id=request.project_id,
            recording_id=request.recording_id,
            parent_revision_id=active_id,
            status=EpochV2RevisionStatus.DRAFT,
            design_revision_id=design.design_revision_id,
            analysis_source_id=request.analysis_source_id,
            analysis_source_kind=request.analysis_source_kind,
            video_sha256=request.video_sha256,
            total_frames=request.total_frames,
            sections=tuple(all_sections),
            conditions=conditions,
            design=design,
        )
        committed = self._store.commit_section_revision(revision, sidecars)
        return self._segmentation_receipt(
            committed,
            computation.signature_sha256,
            created_revision=True,
            kept=len(retained),
            replaced=replaced_count,
            added=len(new_sections),
        )

    def _load_section_origins(
        self, project_id: str, recording_id: str, revision_id: Optional[str],
    ) -> list[dict[str, Any]]:
        if not revision_id:
            return []
        sidecars = self._store.load_generation_sidecars(project_id, recording_id, revision_id)
        text = sidecars.get("section_origins.json")
        if not text:
            return []
        try:
            entries = json.loads(text)
        except ValueError:
            return []
        return [item for item in entries if isinstance(item, dict)]

    def _build_generation_sidecars(
        self,
        request,
        computation,
        new_origins: list[dict[str, Any]],
        *,
        existing_origins: list[dict[str, Any]],
        replaced_signature: Optional[str] = None,
        kept_count: int = 0,
        replaced_count: int = 0,
    ) -> dict[str, str]:
        generation = {
            "schema_version": 1,
            "generated_at_utc": utc_now_iso(),
            "algorithm_version": computation.signature.algorithm_version,
            "boundary_policy": computation.signature.boundary_policy,
            "segmentation_mode": computation.signature.segmentation_mode,
            "signature": computation.signature.model_dump(mode="json"),
            "signature_sha256": computation.signature_sha256,
            "marker_revision_id": computation.signature.marker_revision_id,
            "rule_revision_id": computation.signature.rule_revision_id,
            "design_revision_id": computation.signature.design_revision_id,
            "analysis_source_id": computation.analysis_source_id,
            "video_sha256": computation.signature.video_sha256,
            "total_frames": computation.signature.total_frames,
            "projection": computation.projection.model_dump(mode="json"),
            "excluded_marker_ids": list(computation.excluded_marker_ids),
            "replaced_batch_signature": replaced_signature,
            "counts": {
                "kept": kept_count,
                "replaced": replaced_count,
                "added": len(new_origins),
            },
        }
        origins = [dict(item) for item in existing_origins]
        if replaced_signature:
            for entry in origins:
                if (
                    entry.get("generation_signature_sha256") == replaced_signature
                    and not entry.get("override")
                ):
                    entry["replaced_by_signature"] = computation.signature_sha256
        origins.extend(dict(item) for item in new_origins)
        return {
            "generation.json": json.dumps(generation, ensure_ascii=False, indent=2),
            "section_origins.json": json.dumps(origins, ensure_ascii=False, indent=2),
        }

    @staticmethod
    def _segmentation_receipt(
        revision: EpochSectionRevision,
        signature_sha256: str,
        *,
        created_revision: bool,
        kept: int,
        replaced: int,
        added: int,
    ) -> EpochSegmentationReceiptDTO:
        service_dto = EpochSectionRevisionDTO(
            epoch_revision_id=revision.epoch_revision_id,
            project_id=revision.project_id,
            recording_id=revision.recording_id,
            parent_revision_id=revision.parent_revision_id,
            status=revision.status.value,
            design_revision_id=revision.design_revision_id,
            analysis_source_id=revision.analysis_source_id,
            analysis_source_kind=revision.analysis_source_kind,
            video_sha256=revision.video_sha256,
            total_frames=revision.total_frames,
            created_at_utc=revision.created_at_utc,
            sections=[EpochV2Service._section_dto(item) for item in revision.sections],
            conditions=[EpochV2Service._condition_dto(item) for item in revision.conditions],
            design=EpochV2Service._design_dto(revision.design),
            finalized_at_utc=revision.finalized_at_utc,
        )
        return EpochSegmentationReceiptDTO(
            epoch_revision_id=revision.epoch_revision_id,
            signature_sha256=signature_sha256,
            created_revision=created_revision,
            kept_section_count=kept,
            replaced_section_count=replaced,
            added_section_count=added,
            revision=service_dto,
        )

    @staticmethod
    def _factors_from_dto(factors: Iterable[EpochFactorDTO]) -> list[EpochFactor]:
        result: list[EpochFactor] = []
        for factor_index, factor in enumerate(factors):
            factor_id = factor.factor_id.strip() or f"factor_{new_ulid()[:10]}"
            levels: list[EpochLevel] = []
            for level_index, level in enumerate(factor.levels):
                level_id = level.level_id.strip() or f"level_{new_ulid()[:10]}"
                levels.append(EpochLevel(level_id=level_id, display_name=level.display_name.strip(), order=level.order if level.order >= 0 else level_index, active=level.active))
            result.append(EpochFactor(factor_id=factor_id, display_name=factor.display_name.strip(), order=factor.order if factor.order >= 0 else factor_index, active=factor.active, levels=tuple(levels)))
        return result

    def _require_design(self, project_id: str, design_revision_id: str) -> ProjectEpochDesign:
        design = self._store.load_design(project_id, design_revision_id)
        if design is None:
            raise HeadGazeError(ErrorCode.SOURCE_NOT_FOUND, "The selected Epoch design does not exist.")
        return design

    @staticmethod
    def _validate_assignments(design: ProjectEpochDesign, assignments: Iterable[EpochFactorAssignmentDTO | EpochFactorAssignment]) -> tuple[EpochFactorAssignment, ...]:
        values = tuple(item if isinstance(item, EpochFactorAssignment) else EpochFactorAssignment(factor_id=item.factor_id, level_id=item.level_id) for item in assignments)
        active_factors = {factor.factor_id: factor for factor in design.active_factors}
        if len(values) != 1:
            raise HeadGazeError(
                ErrorCode.EPOCH_CONDITION_INVALID,
                "Each Epoch section must select exactly one Factor and one Level.",
            )
        item = values[0]
        factor = active_factors.get(item.factor_id)
        if factor is None or not any(level.level_id == item.level_id and level.active for level in factor.levels):
            raise HeadGazeError(ErrorCode.EPOCH_CONDITION_INVALID, "The selected level is not active for its factor.")
        return values

    @staticmethod
    def _condition_name(design: ProjectEpochDesign, assignments: Iterable[EpochFactorAssignment]) -> str:
        levels = {
            (factor.factor_id, level.level_id): (factor.display_name, level.display_name)
            for factor in design.active_factors
            for level in factor.levels
        }
        pairs = tuple(assignments)
        if len(pairs) != 1:
            return "需重新选择因子与水平"
        factor_name, level_name = levels.get(
            (pairs[0].factor_id, pairs[0].level_id),
            (pairs[0].factor_id, pairs[0].level_id),
        )
        return f"{factor_name} {level_name}"

    @staticmethod
    def _ranges_overlap(start_a: int, end_a: int, start_b: int, end_b: int) -> bool:
        return start_a <= end_b and start_b <= end_a

    @staticmethod
    def _condition_model(item: EpochConditionDTO) -> EpochCondition:
        return EpochCondition(condition_id=item.condition_id, project_id=item.project_id, design_revision_id=item.design_revision_id, assignments=tuple(EpochFactorAssignment(factor_id=a.factor_id, level_id=a.level_id) for a in item.assignments), display_name=item.display_name, color_hex=item.color_hex, created_at_utc=item.created_at_utc)

    @staticmethod
    def _design_dto(design: ProjectEpochDesign) -> ProjectEpochDesignDTO:
        return ProjectEpochDesignDTO.model_validate(design.model_dump(mode="json"))

    @staticmethod
    def _condition_dto(condition: EpochCondition) -> EpochConditionDTO:
        return EpochConditionDTO.model_validate(condition.model_dump(mode="json"))

    @staticmethod
    def _section_dto(section: EpochSection) -> EpochSectionDTO:
        return EpochSectionDTO.model_validate(section.model_dump(mode="json"))

    def _revision_dto(self, revision: EpochSectionRevision) -> EpochSectionRevisionDTO:
        return EpochSectionRevisionDTO(
            epoch_revision_id=revision.epoch_revision_id,
            project_id=revision.project_id,
            recording_id=revision.recording_id,
            parent_revision_id=revision.parent_revision_id,
            status=revision.status.value,
            design_revision_id=revision.design_revision_id,
            analysis_source_id=revision.analysis_source_id,
            analysis_source_kind=revision.analysis_source_kind,
            video_sha256=revision.video_sha256,
            total_frames=revision.total_frames,
            created_at_utc=revision.created_at_utc,
            sections=[self._section_dto(item) for item in revision.sections],
            conditions=[self._condition_dto(item) for item in revision.conditions],
            design=self._design_dto(revision.design),
            finalized_at_utc=revision.finalized_at_utc,
        )
