"""Effective mapping snapshot, fixation views and frame mask reads.

Methods are moved verbatim from review_revision_service.py.  Mixed into
ReviewRevisionService; this module must not import the facade.
"""

from __future__ import annotations

from headgaze_v01.application.aoi.models import (
    AoiMaskRevision,
    EffectiveMappingSnapshot,
    MappingAssignment,
    MappingAssignmentStatus,
    ReviewEditDraft,
    ReviewEditType,
    ReviewFixationView,
    ReviewSourceSnapshot,
)
from headgaze_v01.application.aoi.review_revision_parts._types import ReviewRevisionValidationError


class EffectiveSnapshotMixin:
    """Effective mapping snapshot, fixation views and frame mask reads."""

    def invalidate_effective_cache(
        self,
        project_id: str,
        recording_id: str,
        *,
        version_id: str | None = None,
        source_hash: str | None = None,
    ) -> None:
        """Precisely invalidate resolved versions affected by a publication."""

        keys_to_remove = [
            key
            for key in self._effective_cache
            if key[0] == project_id
            and key[1] == recording_id
            and (version_id is None or key[2] == version_id)
            and (source_hash is None or key[3] == source_hash)
        ]
        for key in keys_to_remove:
            self._effective_cache.pop(key, None)

    def get_effective_snapshot(
        self,
        source: ReviewSourceSnapshot,
        *,
        version_id: str | None = None,
    ) -> EffectiveMappingSnapshot:
        """Resolve one version lineage once and cache it for frame rendering."""

        selected_version_id = version_id or source.current_version_id or source.original_version_id
        if not selected_version_id:
            raise ReviewRevisionValidationError("Review source has no selected mapping version")
        cache_key = (
            source.project_id,
            source.recording_id,
            selected_version_id,
            source.snapshot_hash or source.source_bundle_hash,
        )
        cached = self._effective_cache.get(cache_key)
        if cached is not None:
            return cached

        selected = self._mapping_versions.get_version(
            source.project_id,
            source.recording_id,
            selected_version_id,
        )
        if selected.mapping_run_id != source.mapping_run_id:
            raise ReviewRevisionValidationError("mapping version belongs to a different mapping run")
        lineage = self._mapping_versions.get_lineage(
            source.project_id,
            source.recording_id,
            selected.version_id,
        )
        if source.mapping_pipeline == "composite_aoi_mapping":
            masks, track_states = [], []
            assignments, fixations = self._load_composite_assignments(source)
        elif source.mapping_pipeline == "weighted_evidence_fusion_v3":
            # V3 publishes a combined, fixation-scoped result table and has
            # no tracking parquet parent.  Never borrow flat/legacy masks.
            masks, track_states = [], []
            assignments, fixations = self._load_v3_assignments(source)
        else:
            masks, track_states = self._load_parent_artifacts(source, lineage[0])
            assignments, fixations = self._load_legacy_assignments(source)
        # Fixation-attribution mapping predates the tracking Parquet format.
        # Its persisted PNG masks stay at their immutable source location and
        # are decoded lazily by ``get_frame_masks``.  Loading every PNG at
        # first playback can take seconds and would reintroduce video stutter.
        for version in lineage[1:]:
            masks, track_states, assignments = self._apply_version_delta(
                source,
                version,
                masks,
                track_states,
                assignments,
                fixations=fixations,
            )
        snapshot_payload = {
            "source": source.model_dump(mode="json"),
            "version_id": selected.version_id,
            "mapping_run_id": selected.mapping_run_id,
            "masks": [item.model_dump(mode="json") for item in masks],
            "track_states": [item.model_dump(mode="json") for item in track_states],
            "assignments": [item.model_dump(mode="json") for item in assignments],
            "fixations": [item.model_dump(mode="json", exclude={"review_hint"}) for item in fixations],
            "published_for_statistics": selected.approved_for_statistics,
        }
        # Review hints are derived on read: the snapshot keeps them, its hash does not.
        resolved = EffectiveMappingSnapshot(
            **{
                key: value
                for key, value in snapshot_payload.items()
                if key not in {"source", "fixations"}
            },
            source=source,
            fixations=tuple(fixations),
            snapshot_hash=self._canonical_hash(snapshot_payload),
        )
        self._effective_cache[cache_key] = resolved
        return resolved

    def get_fixations(
        self,
        source: ReviewSourceSnapshot,
        *,
        version_id: str | None = None,
    ) -> tuple[ReviewFixationView, ...]:
        """Return the complete fixation index for one immutable source.

        Page7 uses this instead of inferring fixation membership from a
        paginated gaze batch.  The result is version-aware because each
        fixation carries the effective assignment rows for that version.

        On top of the resolved lineage, this view overlays the recording's
        staged fixation decision drafts (draft/pending) whose
        ``parent_version_id`` equals the resolved version, in draft creation
        order with the newest decision per fixation winning.  This is what
        makes a staged (not yet published) L1 confirmation immediately
        visible in the swim lane while the version graph itself stays
        untouched.  Viewing any other version keeps that version's pure
        lineage.
        """
        resolved = self._resolve_fixations(source, version_id=version_id)
        snapshot = self.get_effective_snapshot(source, version_id=version_id)
        staged = [
            draft
            for draft in self._staged_fixation_decision_drafts(source)
            if draft.parent_version_id == snapshot.version_id
        ]
        if not staged:
            return resolved
        # Draft creation order decides which decision wins per fixation.
        staged.sort(key=lambda draft: (draft.created_at_utc, draft.draft_id))
        decisions: dict[str, ReviewEditDraft] = {}
        for draft in staged:
            decisions[str(draft.fixation_id or "").strip()] = draft
        result: list[ReviewFixationView] = []
        for fixation in resolved:
            draft = decisions.get(fixation.fixation_id)
            if draft is None:
                result.append(fixation)
                continue
            operation = str(getattr(draft.operation, "value", draft.operation) or "")
            automatic_aoi = fixation.automatic_aoi_id
            if operation == ReviewEditType.ASSIGN_FIXATION_AOI.value:
                effective_decision = "MANUAL_AOI"
                effective_aoi = str(draft.target_aoi_id or "").strip() or None
                decision_source = "MANUAL"
            elif operation == ReviewEditType.UNASSIGN_FIXATION_AOI.value:
                effective_decision = "MANUAL_UNASSIGNED"
                effective_aoi = None
                decision_source = "MANUAL"
            elif operation == ReviewEditType.MARK_NON_FIXATION.value:
                effective_decision = "NON_FIXATION"
                effective_aoi = None
                decision_source = "MANUAL"
            else:
                effective_decision = "AUTO"
                effective_aoi = automatic_aoi
                decision_source = (
                    "AUTO_COMPOSITE" if source.mapping_pipeline == "composite_aoi_mapping" else "AUTO_V3"
                )
            result.append(
                fixation.model_copy(
                    update={
                        "effective_decision": effective_decision,
                        "effective_aoi_id": effective_aoi,
                        "decision_source": decision_source,
                    }
                )
            )
        return tuple(result)

    def _resolve_fixations(
        self,
        source: ReviewSourceSnapshot,
        *,
        version_id: str | None = None,
    ) -> tuple[ReviewFixationView, ...]:
        """Build the pure version-lineage fixation view (no staged overlay)."""
        snapshot = self.get_effective_snapshot(source, version_id=version_id)
        assignments_by_fixation: dict[str, list[MappingAssignment]] = {}
        for assignment in snapshot.assignments:
            if assignment.fixation_id:
                assignments_by_fixation.setdefault(assignment.fixation_id, []).append(assignment)
        result: list[ReviewFixationView] = []
        for fixation in snapshot.fixations:
            assignments = tuple(
                assignments_by_fixation.get(fixation.fixation_id, fixation.assignments)
            )
            # V3 rows can intentionally have no selected candidate object.
            # Keep only real object IDs in the legacy object list while using
            # fixation_id as the stable edit key.
            object_ids = tuple(
                dict.fromkeys(
                    item.object_id
                    for item in assignments
                    if str(item.object_id or "").strip()
                )
            )
            manual_non_fixation = any(
                item.assignment_status is MappingAssignmentStatus.MANUAL_NON_FIXATION
                for item in assignments
            )
            # A fixation-level clear keeps the fixation but removes its AOI
            # attribution.  Without this branch such a row matched neither the
            # manual arms nor AUTO and silently fell back to the automatic AOI.
            manual_unassigned = any(
                item.assignment_status is MappingAssignmentStatus.MANUAL_UNASSIGNED
                for item in assignments
            )
            manual_aoi = next(
                (
                    str(item.aoi_id).strip()
                    for item in assignments
                    if item.assignment_status is MappingAssignmentStatus.MANUAL
                    and str(item.aoi_id or "").strip()
                ),
                None,
            )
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
            automatic_status = fixation.automatic_status or next(
                (
                    item.assignment_status.value
                    for item in fixation.assignments
                    if item.assignment_status is MappingAssignmentStatus.AUTO
                ),
                "AUTO",
            )
            if manual_non_fixation:
                effective_decision = "NON_FIXATION"
                effective_aoi = None
                decision_source = "MANUAL"
            elif manual_unassigned:
                effective_decision = "MANUAL_UNASSIGNED"
                effective_aoi = None
                decision_source = "MANUAL"
            elif manual_aoi is not None:
                effective_decision = "MANUAL_AOI"
                effective_aoi = manual_aoi
                decision_source = "MANUAL"
            else:
                effective_decision = "AUTO"
                effective_aoi = automatic_aoi
                decision_source = (
                    "AUTO_COMPOSITE" if source.mapping_pipeline == "composite_aoi_mapping" else "AUTO_V3"
                )
            result.append(
                fixation.model_copy(
                    update={
                        "object_ids": object_ids or fixation.object_ids,
                        "assignments": assignments,
                        "automatic_aoi_id": automatic_aoi,
                        "automatic_status": automatic_status,
                        "effective_decision": effective_decision,
                        "effective_aoi_id": effective_aoi,
                        "decision_source": decision_source,
                        "decision_version_id": snapshot.version_id,
                    }
                )
            )
        return tuple(result)

    def get_frame_masks(
        self,
        source: ReviewSourceSnapshot,
        frame_index: int,
        *,
        version_id: str | None = None,
    ) -> tuple[AoiMaskRevision, ...]:
        """Return only the current frame's already-resolved mask rows."""

        frame = int(frame_index)
        if frame < 0 or (source.total_frames and frame >= source.total_frames):
            raise ReviewRevisionValidationError("frame is outside the selected source")
        snapshot = self.get_effective_snapshot(source, version_id=version_id)
        assignments = {
            (item.object_id, item.frame_index): item
            for item in snapshot.assignments
        }
        masks = snapshot.masks
        if not masks:
            cache_key = (source.snapshot_hash or source.source_bundle_hash, snapshot.version_id, frame)
            cached = self._legacy_frame_mask_cache.get(cache_key)
            if cached is None:
                if source.mapping_pipeline == "composite_aoi_mapping":
                    cached = tuple(
                        self._load_composite_frame_masks(
                            source,
                            snapshot.fixations,
                            snapshot.assignments,
                            frames={frame},
                        )
                    )
                else:
                    cached = tuple(
                        self._load_legacy_masks(
                            source,
                            snapshot.fixations,
                            snapshot.assignments,
                            frames={frame},
                        )
                    )
                self._legacy_frame_mask_cache[cache_key] = cached
            masks = cached
        return tuple(
            item
            for item in masks
            if item.frame_idx == frame
            and item.is_active
            # Base fixation masks deliberately remain after an UNASSIGN.
            and (
                item.aoi_id == "__fixation__"
                or (
                    (assignment := assignments.get((item.object_id or "", frame))) is not None
                    and assignment.aoi_id == item.aoi_id
                    and assignment.assignment_status is not MappingAssignmentStatus.MANUAL_UNASSIGNED
                )
            )
        )

    def materialize_effective_masks(
        self,
        source: ReviewSourceSnapshot,
        *,
        version_id: str | None = None,
    ) -> tuple[AoiMaskRevision, ...]:
        """Materialize the full effective mask table for a batch executor.

        Frame playback intentionally remains lazy.  A rebuild commit needs a
        complete child artifact, however, so legacy PNG masks are expanded
        only at that explicit batch boundary.
        """

        snapshot = self.get_effective_snapshot(source, version_id=version_id)
        if snapshot.masks:
            return snapshot.masks
        if source.mapping_pipeline == "composite_aoi_mapping":
            return tuple(
                self._load_composite_frame_masks(
                    source,
                    snapshot.fixations,
                    snapshot.assignments,
                )
            )
        return tuple(
            self._load_legacy_masks(
                source,
                snapshot.fixations,
                snapshot.assignments,
            )
        )
