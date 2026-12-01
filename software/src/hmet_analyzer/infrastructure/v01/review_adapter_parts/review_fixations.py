"""Review fixation context and fixation listing, with fallback reconstruction.

Methods are moved verbatim from review_adapter.py and mixed into
V01ReviewAdapter. This module must not import review_adapter."""

from __future__ import annotations

import json
from pathlib import Path
from headgaze_v01.api.errors import HeadGazeError
from headgaze_v01.api.review import ReviewRevisionValidationError
from hmet_analyzer.application.dto.review import (
    MappingAssignmentView,
    ReviewFixationContextView,
    ReviewFixationView,
    ReviewHintView,
)
from hmet_analyzer.application.errors import UserError
from hmet_analyzer.infrastructure.v01.error_mapper import map_v01_error
from PySide6.QtCore import QCoreApplication


class ReviewFixationsMixin:
    """Review fixation context and fixation listing, with fallback reconstruction."""

    @staticmethod
    def _select_revision_version(versions, branches, version_id: str | None):
        if version_id:
            selected = next((item for item in versions if item.version_id == version_id), None)
            if selected is None:
                raise ReviewRevisionValidationError(
                    QCoreApplication.translate("ReviewFixationsMixin", "mapping version '{version_id}' was not found").format(version_id=version_id)
                )
            return selected
        heads = [
            item
            for branch in branches
            if not branch.archived
            for item in versions
            if item.version_id == branch.head_version_id
        ]
        if heads:
            return max(heads, key=lambda item: (item.version_number, item.created_at_utc))
        approved = next((item for item in versions if item.approved_for_statistics), None)
        if approved is not None:
            return approved
        return max(versions, key=lambda item: (item.version_number, item.created_at_utc))

    def get_review_fixation_context(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_id: str,
        frame_index: int,
        version_id: str | None = None,
        aoi_id: str | None = None,
        object_id: str | None = None,
    ) -> ReviewFixationContextView:
        """Resolve one paused-frame context from the selected source lineage."""
        if self._review_revisions is None:
            raise UserError(
                code="REVIEW_REVISION_UNAVAILABLE",
                title=QCoreApplication.translate("ReviewFixationsMixin", "Review revision unavailable"),
                message=QCoreApplication.translate("ReviewFixationsMixin", "The versioned Review service is not available in this engine."),
                retryable=False,
            )
        try:
            versions = self._engine.list_mapping_versions(
                project_id, recording_id, mapping_run_id
            )
            if not versions:
                raise ReviewRevisionValidationError(
                    QCoreApplication.translate("ReviewFixationsMixin", "the selected mapping run has no version graph")
                )
            branches = self._engine.list_mapping_branches(
                project_id, recording_id, mapping_run_id
            )
            selected = self._select_revision_version(versions, branches, version_id)
            source = self._revision_source_for_version(project_id, recording_id, selected)
            if source is None:
                raise ReviewRevisionValidationError(
                    QCoreApplication.translate("ReviewFixationsMixin", "the selected mapping version has no fixation/matching source")
                )
            frame = int(frame_index)
            effective = self._review_revisions.get_effective_snapshot(
                source, version_id=selected.version_id
            )
            fixations = self._review_revisions.get_fixations(
                source, version_id=selected.version_id
            )
            active_fixations = [
                item
                for item in fixations
                if item.start_frame <= frame <= item.end_frame
            ]
            if object_id:
                active_fixations = [
                    item for item in active_fixations if object_id in item.object_ids
                ]
            if aoi_id:
                aoi_fixations = [
                    item
                    for item in active_fixations
                    if any(
                        assignment.aoi_id == aoi_id
                        for assignment in item.assignments
                        if assignment.frame_index == frame
                    )
                ]
                # An already-unassigned object still belongs to the fixation.
                # Keep that fixation visible when the selected AOI is only the
                # operator's target card and no current assignment carries the
                # card ID anymore.
                if aoi_fixations:
                    active_fixations = aoi_fixations
            # Multiple overlapping fixations/objects must remain explicit.  A
            # context can still be shown, but no object is selected implicitly.
            fixation = active_fixations[0] if len(active_fixations) == 1 else None
            frame_assignments = [
                item
                for item in effective.assignments
                if item.frame_index == frame
            ]
            if object_id:
                frame_assignments = [
                    item for item in frame_assignments if item.object_id == object_id
                ]
            candidate_object_ids = tuple(
                dict.fromkeys(
                    item.object_id
                    for item in frame_assignments
                    if item.object_id
                )
            )
            # Matching artifacts may persist only a representative frame for
            # an ambiguous/unmatched fixation.  The fixation still has a
            # stable object identity, and Review must keep that paused frame
            # actionable so the operator can delete or rebuild the mapping.
            # Falling back to the active fixation membership also prevents a
            # valid AOI match from turning into the misleading “无对象” UI
            # state simply because the current frame has no AOI PNG row.
            if not candidate_object_ids:
                candidate_object_ids = tuple(
                    dict.fromkeys(
                        object_id
                        for fixation_item in active_fixations
                        for object_id in fixation_item.object_ids
                        if object_id
                    )
                )
            selected_object_id = object_id if object_id in candidate_object_ids else None
            if selected_object_id is None and len(candidate_object_ids) == 1:
                selected_object_id = candidate_object_ids[0]
            selected_assignment = next(
                (
                    item
                    for item in frame_assignments
                    if item.object_id == selected_object_id
                    and (not aoi_id or item.aoi_id == aoi_id)
                ),
                None,
            )
            if selected_assignment is None and selected_object_id is not None:
                # For a MANUAL_UNASSIGNED row, there is no AOI ID to match.
                # Prefer the selected object's effective row so the context
                # remains actionable for a later REBUILD.
                selected_assignment = next(
                    (
                        item
                        for item in frame_assignments
                        if item.object_id == selected_object_id
                    ),
                    None,
                )
            if selected_assignment is None and selected_object_id is not None:
                # The current frame can be outside the persisted representative
                # assignment rows while remaining inside the fixation.  Use
                # the fixation's object assignment as context metadata; the
                # actual range/rebuild operation still controls the frames
                # that will be written.
                selected_assignment = next(
                    (
                        item
                        for fixation_item in active_fixations
                        for item in fixation_item.assignments
                        if item.object_id == selected_object_id
                    ),
                    None,
                )
            candidate_aoi_ids = tuple(
                dict.fromkeys(
                    item.aoi_id
                    for item in effective.assignments
                    if item.frame_index == frame and item.aoi_id
                )
            )
            return ReviewFixationContextView(
                project_id=project_id,
                recording_id=recording_id,
                mapping_run_id=selected.mapping_run_id,
                version_id=selected.version_id,
                event_run_id=source.event_run_id,
                base_fixation_run_id=source.base_fixation_run_id,
                source_snapshot_hash=source.snapshot_hash,
                video_sha256=source.video_sha256,
                frame_index=frame,
                fixation_id=fixation.fixation_id if fixation is not None else None,
                fixation_start_frame=fixation.start_frame if fixation is not None else None,
                fixation_end_frame=fixation.end_frame if fixation is not None else None,
                object_ids=candidate_object_ids,
                selected_object_id=selected_object_id,
                selected_aoi_id=(
                    (
                        selected_assignment.aoi_id
                        if selected_assignment is not None and selected_assignment.aoi_id
                        else aoi_id
                    )
                ),
                candidate_aoi_ids=candidate_aoi_ids,
                paused=True,
                automatic_aoi_id=(
                    getattr(fixation, "automatic_aoi_id", None)
                    if fixation is not None
                    else None
                ),
                automatic_status=(
                    getattr(fixation, "automatic_status", None)
                    if fixation is not None
                    else None
                ),
                automatic_confidence=(
                    getattr(fixation, "automatic_confidence", None)
                    if fixation is not None
                    else None
                ),
                automatic_reason=(
                    getattr(fixation, "automatic_reason", None)
                    if fixation is not None
                    else None
                ),
                effective_decision=(
                    getattr(fixation, "effective_decision", "AUTO")
                    if fixation is not None
                    else "AUTO"
                ),
                effective_aoi_id=(
                    getattr(fixation, "effective_aoi_id", None)
                    if fixation is not None
                    else None
                ),
                effective_reason=(
                    getattr(fixation, "effective_reason", None)
                    if fixation is not None
                    else None
                ),
                decision_source=(
                    getattr(fixation, "decision_source", "AUTO_V3")
                    if fixation is not None
                    else "AUTO_V3"
                ),
                decision_version_id=selected.version_id,
            )
        except UserError:
            raise
        except (ReviewRevisionValidationError, ValueError, HeadGazeError) as error:
            if isinstance(error, HeadGazeError):
                raise map_v01_error(error) from error
            raise UserError(
                code="REVIEW_FIXATION_CONTEXT_INVALID",
                title=QCoreApplication.translate("ReviewFixationsMixin", "The paused frame cannot be used for a review revision"),
                message=str(error),
                retryable=True,
            ) from error

    @staticmethod
    def _review_hint_view(hint: object | None) -> ReviewHintView | None:
        if hint is None:
            return None
        return ReviewHintView(kind=hint.kind, gap=hint.gap, score=hint.score, aoi_id=hint.aoi_id)

    def get_review_fixations(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_id: str,
        version_id: str | None = None,
    ) -> list[ReviewFixationView]:
        """Return complete fixation membership from the selected lineage."""
        if self._review_revisions is None:
            raise UserError(
                code="REVIEW_REVISION_UNAVAILABLE",
                title=QCoreApplication.translate("ReviewFixationsMixin", "Review revision unavailable"),
                message=QCoreApplication.translate("ReviewFixationsMixin", "The versioned Review service is not available in this engine."),
                retryable=False,
            )
        try:
            try:
                versions = self._engine.list_mapping_versions(
                    project_id, recording_id, mapping_run_id
                )
            except Exception:
                versions = []
            if not versions:
                fallback_fixations = self._fallback_review_fixations(
                    project_id, recording_id, mapping_run_id
                )
                if fallback_fixations is not None:
                    return fallback_fixations
                raise ReviewRevisionValidationError(
                    QCoreApplication.translate("ReviewFixationsMixin", "the selected mapping run has no version graph")
                )
            branches = self._engine.list_mapping_branches(
                project_id, recording_id, mapping_run_id
            )
            selected = self._select_revision_version(versions, branches, version_id)
            source = self._revision_source_for_version(project_id, recording_id, selected)
            if source is None:
                raise ReviewRevisionValidationError(
                    QCoreApplication.translate("ReviewFixationsMixin", "the selected mapping version has no fixation/matching source")
                )
            fixations = self._review_revisions.get_fixations(
                source, version_id=selected.version_id
            )
            result: list[ReviewFixationView] = []
            for fixation in fixations:
                assignments = tuple(
                    MappingAssignmentView(
                        object_id=item.object_id,
                        frame_index=item.frame_index,
                        aoi_id=item.aoi_id,
                        assignment_status=item.assignment_status.value,
                        fixation_id=item.fixation_id,
                        event_run_id=item.event_run_id,
                        candidate_aoi_ids=tuple(item.candidate_aoi_ids),
                        semantic_label=item.semantic_label,
                        source=item.source,
                    )
                    for item in fixation.assignments
                )
                result.append(
                    ReviewFixationView(
                        fixation_id=fixation.fixation_id,
                        event_run_id=fixation.event_run_id,
                        start_frame=fixation.start_frame,
                        end_frame=fixation.end_frame,
                        onset_us=fixation.onset_us,
                        offset_us=fixation.offset_us,
                        x_px=fixation.x_px,
                        y_px=fixation.y_px,
                        object_ids=tuple(fixation.object_ids),
                        assignments=assignments,
                        automatic_aoi_id=getattr(fixation, "automatic_aoi_id", None),
                        automatic_status=getattr(fixation, "automatic_status", None),
                        automatic_confidence=getattr(fixation, "automatic_confidence", None),
                        automatic_confidence_class=getattr(
                            fixation, "automatic_confidence_class", None
                        ),
                        automatic_reason=getattr(fixation, "automatic_reason", None),
                        review_hint=self._review_hint_view(getattr(fixation, "review_hint", None)),
                        effective_decision=getattr(fixation, "effective_decision", "AUTO"),
                        effective_aoi_id=getattr(fixation, "effective_aoi_id", None),
                        effective_reason=getattr(fixation, "effective_reason", None),
                        decision_source=getattr(fixation, "decision_source", "AUTO_V3"),
                        decision_version_id=selected.version_id,
                    )
                )
            return result
        except UserError:
            raise
        except (ReviewRevisionValidationError, ValueError, TypeError, HeadGazeError) as error:
            if isinstance(error, HeadGazeError):
                raise map_v01_error(error) from error
            raise UserError(
                code="REVIEW_FIXATIONS_LOAD_FAILED",
                title=QCoreApplication.translate("ReviewFixationsMixin", "Reading review fixations failed"),
                message=str(error),
                retryable=True,
            ) from error

    def _fallback_review_fixations(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_id: str,
    ) -> list[ReviewFixationView] | None:
        """Load fixation rows directly from artifacts when no version graph exists."""
        try:
            recording_path = self._engine.recording_path(project_id, recording_id)
            aoi_dir = recording_path / "derived" / "aoi"
            entries = self._mapping_artifact_entries(aoi_dir, (mapping_run_id,))
            if not entries:
                return None

            matching_by_aoi: dict[str, dict[str, object]] = {}
            base_entry: dict[str, object] | None = None
            for entry in sorted(
                entries,
                key=lambda item: (str(item.get("created_at") or ""), int(item.get("priority", 0))),
                reverse=True,
            ):
                kind = str(entry.get("kind") or "")
                payload = entry.get("payload")
                payload = payload if isinstance(payload, dict) else {}
                if kind == "aoi_matching":
                    aoi_key = str(payload.get("aoi_id") or entry.get("run_id") or "").strip()
                    if aoi_key and aoi_key not in matching_by_aoi:
                        matching_by_aoi[aoi_key] = entry
                elif kind == "weighted_evidence_fusion":
                    if base_entry is None:
                        base_entry = entry
                    matching_by_aoi[str(entry.get("run_id"))] = entry
                elif kind == "fixation_attribution" and base_entry is None:
                    base_entry = entry

            if base_entry is None:
                return None

            base_run_dir = Path(str(base_entry["run_dir"]))
            base_payload = base_entry.get("payload")
            base_payload = base_payload if isinstance(base_payload, dict) else {}
            pipeline_name = str(base_payload.get("pipeline") or "")
            is_composite_run = pipeline_name in {"composite_aoi_mapping", "aoi_composite_v1"}
            is_v3_run = pipeline_name == "weighted_evidence_fusion_v3"
            if is_composite_run:
                labels_file = base_run_dir / "fixation_aoi_labels.csv"
                if labels_file.is_file():
                    base_rows = self._read_mapping_csv(labels_file)
                else:
                    results_file = base_run_dir / "fixation_results.json"
                    if results_file.is_file():
                        try:
                            raw_decisions = json.loads(results_file.read_text(encoding="utf-8"))
                            base_rows = [
                                {
                                    "fixation_id": d.get("fixation_id"),
                                    "primary_aoi_id": d.get("primary_aoi_id"),
                                    "assignment_status": d.get("assignment_status"),
                                    "primary_score": d.get("primary_score"),
                                    "unmapped_reason": d.get("unmapped_reason"),
                                    "winning_strategy": d.get("winning_strategy"),
                                }
                                for d in raw_decisions
                            ]
                        except Exception:
                            base_rows = []
                    else:
                        base_rows = []
            elif is_v3_run:
                base_rows = self._read_v3_indexed_attributions(
                    base_run_dir,
                    expected_run_id=str(base_entry.get("run_id") or mapping_run_id),
                )
                if base_rows is None:
                    return None
            else:
                base_rows = self._read_mapping_csv(base_run_dir / "fixation_attributions.csv")
            if not base_rows:
                artifacts = base_payload.get("artifacts")
                raw = artifacts.get("attributions") if isinstance(artifacts, dict) else None
                if raw and not is_v3_run and not is_composite_run:
                    base_rows = self._read_mapping_csv(Path(str(raw)))
            if not base_rows and not is_v3_run and not is_composite_run:
                base_rows = self._read_mapping_csv(base_run_dir / "fixation_events.csv")
            if not base_rows:
                return None

            # Check for transferred action fixations with true start/end frame boundaries
            views_fixation_csv = recording_path / "views" / "action_external" / "fixations.csv"
            views_rows = self._read_mapping_csv(views_fixation_csv) if views_fixation_csv.is_file() else []
            views_by_fixation: dict[str, dict[str, object]] = {}
            for row in views_rows:
                f_idx = self._mapping_csv_text(row, "fixation_index")
                f_id = self._mapping_csv_text(row, "event_id")
                if f_idx:
                    views_by_fixation[f_idx] = row
                if f_id:
                    views_by_fixation[f_id] = row

            matching_rows: list[dict[str, object]] = []
            for entry in matching_by_aoi.values():
                m_run_dir = Path(str(entry["run_dir"]))
                m_payload = entry.get("payload")
                m_payload = m_payload if isinstance(m_payload, dict) else {}
                m_pipeline = str(m_payload.get("pipeline") or "")
                if m_pipeline in {"composite_aoi_mapping", "aoi_composite_v1"}:
                    labels_csv = m_run_dir / "fixation_aoi_labels.csv"
                    m_rows = self._read_mapping_csv(labels_csv) if labels_csv.is_file() else []
                elif m_pipeline == "weighted_evidence_fusion_v3":
                    m_rows = self._read_v3_indexed_csv(
                        m_run_dir,
                        "fixation_aoi_matches.csv",
                        expected_run_id=str(entry.get("run_id") or mapping_run_id),
                    )
                else:
                    m_rows = self._read_mapping_csv(m_run_dir / "fixation_aoi_matches.csv")
                if not m_rows and m_pipeline not in {"weighted_evidence_fusion_v3", "composite_aoi_mapping", "aoi_composite_v1"}:
                    m_raw = m_payload.get("matches_csv_path")
                    if m_raw:
                        m_rows = self._read_mapping_csv(Path(str(m_raw)))
                matching_rows.extend(m_rows)

            matching_by_fixation: dict[str, list[dict[str, object]]] = {}
            for row in matching_rows:
                f_idx = self._mapping_csv_text(row, "fixation_index")
                if f_idx:
                    matching_by_fixation.setdefault(f_idx, []).append(row)

            base_payload = base_entry.get("payload")
            base_payload = base_payload if isinstance(base_payload, dict) else {}
            event_run_id = str(base_payload.get("event_run_id") or "").strip()
            if not is_v3_run and not event_run_id:
                event_run_id = str(base_entry.get("run_id") or mapping_run_id)
            result: list[ReviewFixationView] = []
            for row in base_rows:
                fix_idx_text = self._mapping_csv_text(row, "fixation_index") or "0"
                fix_id = (
                    self._mapping_csv_text(row, "fixation_id")
                    or self._mapping_csv_text(row, "event_id")
                    or f"fixation_{int(fix_idx_text) + 1:04d}"
                )
                start_frame = self._mapping_csv_int(row, "frame_start")
                end_frame = self._mapping_csv_int(row, "frame_end")
                v_row = views_by_fixation.get(fix_idx_text) or views_by_fixation.get(str(int(fix_idx_text) + 1)) or views_by_fixation.get(fix_id)
                if v_row:
                    v_start = self._mapping_csv_int(v_row, "action_frame_start")
                    v_end = self._mapping_csv_int(v_row, "action_frame_end")
                    if v_start is not None:
                        start_frame = v_start
                    if v_end is not None:
                        end_frame = v_end

                start_frame = start_frame if start_frame is not None else 0
                end_frame = max(start_frame, end_frame if end_frame is not None else start_frame)
                selection_kind = self._mapping_csv_text(row, "selection_kind")
                onset_us = self._mapping_csv_int(row, "onset_us")
                offset_us = self._mapping_csv_int(row, "offset_us")
                mean_x = self._mapping_csv_float(row, "mean_x")
                mean_y = self._mapping_csv_float(row, "mean_y")
                if selection_kind != "fixation_result":
                    onset_us = onset_us or 0
                    offset_us = offset_us or 0
                    mean_x = mean_x or 0.0
                    mean_y = mean_y or 0.0
                selected_candidate_id = self._mapping_csv_text(row, "selected_candidate_id")
                if not selected_candidate_id and selection_kind != "fixation_result":
                    selected_candidate_id = "track_000"
                semantic_label = (
                    self._mapping_csv_text(row, "semantic_target_label")
                    or self._mapping_csv_text(row, "attribution_label")
                    or self._mapping_csv_text(row, "aoi_name")
                    or None
                )
                aoi_id = self._mapping_csv_text(row, "aoi_id") or None
                aoi_match_status = self._mapping_csv_text(row, "aoi_match_status") or "AUTO"
                # V3 writes both a confidence category (HIGH/MEDIUM/LOW) and a
                # numeric match score.  Keep the category for Review's
                # confidence lane and the score for the numeric field; a row
                # without a category stays "no confidence data".
                related_matching = matching_by_fixation.get(fix_idx_text, [])
                confidence_class = self._v3_confidence_class(row, related_matching)
                confidence_text = self._mapping_csv_text(row, "confidence")
                if confidence_class:
                    confidence_text = self._mapping_csv_text(row, "match_score")
                if not confidence_text and related_matching:
                    confidence_text = self._mapping_csv_text(related_matching[0], "match_score")
                try:
                    automatic_confidence = float(confidence_text) if confidence_text else None
                except (TypeError, ValueError):
                    automatic_confidence = None
                automatic_reason = (
                    (self._mapping_csv_text(related_matching[0], "reason") if related_matching else "")
                    or self._mapping_csv_text(row, "reason")
                    or self._mapping_csv_text(row, "match_reason")
                    or None
                )

                # Check if matching rows provide specific AOI matches
                assignments: list[MappingAssignmentView] = []
                if related_matching:
                    for m_row in related_matching:
                        m_aoi_id = self._mapping_csv_text(m_row, "aoi_id") or aoi_id
                        m_status = self._mapping_csv_text(m_row, "aoi_match_status") or "AUTO"
                        m_cand_ids = tuple(
                            x.strip()
                            for x in (self._mapping_csv_text(m_row, "candidate_aoi_ids") or "").split(";")
                            if x.strip()
                        )
                        assignments.append(
                            MappingAssignmentView(
                                object_id=selected_candidate_id,
                                frame_index=start_frame,
                                aoi_id=m_aoi_id,
                                assignment_status=m_status,
                                fixation_id=fix_id,
                                event_run_id=event_run_id or None,
                                candidate_aoi_ids=m_cand_ids,
                                semantic_label=semantic_label,
                                source="AUTO",
                            )
                        )
                else:
                    assignments.append(
                        MappingAssignmentView(
                            object_id=selected_candidate_id,
                            frame_index=start_frame,
                            aoi_id=aoi_id,
                            assignment_status=aoi_match_status,
                            fixation_id=fix_id,
                            event_run_id=event_run_id or None,
                            candidate_aoi_ids=(),
                            semantic_label=semantic_label,
                            source="AUTO",
                        )
                    )

                result.append(
                    ReviewFixationView(
                        fixation_id=fix_id,
                        event_run_id=event_run_id,
                        start_frame=start_frame,
                        end_frame=end_frame,
                        onset_us=onset_us,
                        offset_us=offset_us,
                        x_px=mean_x,
                        y_px=mean_y,
                        object_ids=(selected_candidate_id,) if selected_candidate_id else (),
                        assignments=tuple(assignments),
                        automatic_aoi_id=aoi_id,
                        automatic_status=aoi_match_status,
                        automatic_confidence=automatic_confidence,
                        automatic_confidence_class=confidence_class,
                        automatic_reason=automatic_reason,
                        effective_decision="AUTO",
                        effective_aoi_id=aoi_id,
                        decision_source="AUTO_COMPOSITE" if is_composite_run else ("AUTO_V3" if is_v3_run else "AUTO"),
                    )
                )
            return result
        except Exception:
            return None
