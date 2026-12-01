"""Legacy, Composite and V3 assignment and frame-mask reads for source snapshots.

Methods are moved verbatim from review_revision_service.py.  Mixed into
ReviewRevisionService; this module must not import the facade.
"""

from __future__ import annotations

import csv
import hashlib
import json
from typing import Sequence
from headgaze_v01.application.aoi.models import (
    AoiMaskRevision,
    AoiTrackState,
    MappingAssignment,
    MappingAssignmentStatus,
    MaskSource,
    MappingVersion,
    ReviewFixationView,
    ReviewSourceSnapshot,
)
from headgaze_v01.application.aoi.review_hint import build_review_hint, match_cutoffs
from headgaze_v01.application.aoi.source_artifact_paths import source_aoi_path
from headgaze_v01.application.aoi.v3_review_artifacts import (
    V3ReviewArtifactError,
    read_v3_artifact_index,
    read_v3_indexed_csv,
)
from headgaze_v01.infrastructure.artifact_read_cache import cached_read
from headgaze_v01.application.aoi.review_revision_parts._shared import (
    _COMPOSITE_FRAME_INDEX_KIND,
    _load_composite_frame_index,
)
from headgaze_v01.application.aoi.review_revision_parts._types import (
    ReviewRevisionValidationError,
    _CompositeFrameObjectIndex,
)
from typing import Any


class LegacyAssignmentReadMixin:
    """Legacy, Composite and V3 assignment and frame-mask reads for source snapshots."""

    # ------------------------------------------------------------------
    # Legacy source normalization and delta application
    # ------------------------------------------------------------------
    def _load_parent_artifacts(
        self,
        source: ReviewSourceSnapshot,
        root_version: MappingVersion,
    ) -> tuple[list[AoiMaskRevision], list[AoiTrackState]]:
        masks_path = self._artifact_file(source, root_version, "masks.parquet")
        states_path = self._artifact_file(source, root_version, "track_state.parquet")
        masks = self._read_models(masks_path, AoiMaskRevision)
        states = self._read_models(states_path, AoiTrackState)
        return masks, states

    def _load_legacy_assignments(
        self,
        source: ReviewSourceSnapshot,
    ) -> tuple[list[MappingAssignment], list[ReviewFixationView]]:
        recording_dir = self._recording_dir(source.project_id, source.recording_id)
        attribution_path = (
            source_aoi_path(
                recording_dir,
                source.analysis_source_id,
                "fixation_attribution",
                source.base_fixation_run_id,
                "fixation_attributions.csv",
            )
        )
        attribution_by_fixation: dict[str, dict[str, str]] = {}
        if attribution_path.is_file():
            with attribution_path.open("r", encoding="utf-8", newline="") as handle:
                for row in csv.DictReader(handle):
                    if source.analysis_source_id != "original_scene":
                        self._validate_external_run_provenance(
                            row,
                            source,
                            label="fixation attribution row",
                        )
                    attribution_by_fixation[str(row.get("fixation_index", ""))] = row
        fixation_rows: dict[str, ReviewFixationView] = {}
        assignments: list[MappingAssignment] = []
        for matching_run_id in source.matching_run_ids:
            matching_mask_frames = self._mask_frames(
                source_aoi_path(
                    recording_dir,
                    source.analysis_source_id,
                    "aoi_matching",
                    matching_run_id,
                    "aoi_masks",
                )
            )
            matching_mask_frames = tuple(
                sorted(
                    set(matching_mask_frames)
                    | set(
                        self._canonical_matching_mask_frames(
                            source_aoi_path(
                                recording_dir,
                                source.analysis_source_id,
                                "aoi_matching",
                                matching_run_id,
                                "masks.parquet",
                            )
                        )
                    )
                )
            )
            matches_path = (
                source_aoi_path(
                    recording_dir,
                    source.analysis_source_id,
                    "aoi_matching",
                    matching_run_id,
                    "fixation_aoi_matches.csv",
                )
            )
            if not matches_path.is_file():
                raise ReviewRevisionValidationError(f"matching artifact is missing: {matching_run_id}")
            with matches_path.open("r", encoding="utf-8", newline="") as handle:
                for row in csv.DictReader(handle):
                    if source.analysis_source_id != "original_scene":
                        self._validate_external_run_provenance(
                            row,
                            source,
                            label="AOI matching row",
                        )
                    fixation_index = str(row.get("fixation_index", "")).strip()
                    event_id = str(row.get("event_id", "")).strip()
                    if not fixation_index or not event_id:
                        raise ReviewRevisionValidationError("matching artifact contains an incomplete fixation identity")
                    attribution = attribution_by_fixation.get(fixation_index, {})
                    candidate_id = (
                        attribution.get("selected_candidate_id")
                        or attribution.get("semantic_selected_candidate_id")
                        or row.get("aoi_id")
                        or "unmatched"
                    ).strip()
                    object_id = f"{source.event_run_id}:{fixation_index}:{candidate_id}"
                    fixation_id = f"{source.event_run_id}:{event_id}"
                    start_frame = self._int_field(row, "frame_start", default=0)
                    end_frame = self._int_field(row, "frame_end", default=start_frame)
                    if source.total_frames and (start_frame < 0 or end_frame >= source.total_frames):
                        raise ReviewRevisionValidationError("matching artifact frame range is outside the source")
                    candidate_aoi_id = str(row.get("aoi_id", "")).strip() or None
                    is_matched = self._is_displayable_aoi_match_status(
                        row.get("aoi_match_status", "")
                    )
                    aoi_id = candidate_aoi_id if is_matched else None
                    # A matching PNG is frame-specific.  Keep a separate
                    # assignment for every matching frame so a whole fixation
                    # UNASSIGN actually hides all its mapping overlays rather
                    # than only the representative/best frame.
                    assigned_frames = [
                        frame
                        for frame in matching_mask_frames
                        if start_frame <= frame <= end_frame
                    ]
                    if not assigned_frames:
                        assigned_frames = [self._int_field(row, "image_best_frame_idx", default=start_frame)]
                    row_assignments = tuple(
                        MappingAssignment(
                            object_id=object_id,
                            frame_index=frame,
                            aoi_id=aoi_id,
                            assignment_status=MappingAssignmentStatus.AUTO,
                            fixation_id=fixation_id,
                            event_run_id=source.event_run_id,
                            candidate_aoi_ids=(candidate_aoi_id,) if candidate_aoi_id else (),
                            semantic_label=(
                                str(row.get("semantic_observed_label", "")).strip()
                                or str(row.get("semantic_target_label", "")).strip()
                                or None
                            ),
                            source=f"legacy:{matching_run_id}",
                        )
                        for frame in assigned_frames
                    )
                    assignments.extend(row_assignments)
                    current = fixation_rows.get(fixation_id)
                    if current is None:
                        current = ReviewFixationView(
                            fixation_id=fixation_id,
                            event_run_id=source.event_run_id,
                            start_frame=start_frame,
                            end_frame=end_frame,
                            onset_us=self._optional_int(row.get("onset_us")),
                            offset_us=self._optional_int(row.get("offset_us")),
                            x_px=self._optional_float(
                                attribution.get("mean_x") or row.get("mean_x")
                            ),
                            y_px=self._optional_float(
                                attribution.get("mean_y") or row.get("mean_y")
                            ),
                            object_ids=(object_id,),
                            assignments=row_assignments,
                        )
                    else:
                        current = current.model_copy(
                            update={
                                "start_frame": min(current.start_frame, start_frame),
                                "end_frame": max(current.end_frame, end_frame),
                                "object_ids": tuple(dict.fromkeys((*current.object_ids, object_id))),
                                "assignments": (*current.assignments, *row_assignments),
                            }
                        )
                    fixation_rows[fixation_id] = current
        return assignments, list(fixation_rows.values())

    def _synced_fixation_positions(
        self, source: ReviewSourceSnapshot
    ) -> dict[str, tuple[float, float]]:
        """Fixation positions (action-video pixels) from a synced analysis-source package."""
        source_id = str(source.analysis_source_id or "")
        if not source_id.startswith("sync:"):
            return {}
        revision = source_id.split(":", 1)[1].strip()
        if not revision or "/" in revision or "\\" in revision or revision.startswith("."):
            return {}
        path = (
            self._recording_dir(source.project_id, source.recording_id)
            / "derived"
            / "analysis_sources"
            / revision
            / "fixations.csv"
        )
        if not path.is_file():
            return {}

        def load() -> dict[str, tuple[float, float]]:
            positions: dict[str, tuple[float, float]] = {}
            with path.open(encoding="utf-8", newline="") as handle:
                for row in csv.DictReader(handle):
                    event_id = str(row.get("event_id") or "").strip()
                    x = self._optional_float(row.get("position_x"))
                    y = self._optional_float(row.get("position_y"))
                    if event_id and x is not None and y is not None:
                        positions[event_id] = (x, y)
            return positions

        try:
            return dict(cached_read(path, "synced_fixation_positions", load))
        except (OSError, ValueError):
            return {}

    def _load_composite_assignments(
        self,
        source: ReviewSourceSnapshot,
    ) -> tuple[list[MappingAssignment], list[ReviewFixationView]]:
        """Normalize verified Composite attribution/decision rows into fixation records."""
        recording_dir = self._recording_dir(source.project_id, source.recording_id)
        comp_run = self._find_composite_run_manifest(
            recording_dir,
            project_id=source.project_id,
            recording_id=source.recording_id,
            mapping_run_id=source.mapping_run_id,
            analysis_source_id=source.analysis_source_id,
        )
        if comp_run is None:
            raise ReviewRevisionValidationError("selected Composite run manifest is missing")
        run_path, run_payload = comp_run
        bundle_dir = run_path.parent
        index_path = bundle_dir / "artifact_index.json"
        if not index_path.is_file():
            raise ReviewRevisionValidationError("Composite bundle artifact index is missing")
        index_sha256 = hashlib.sha256(index_path.read_bytes()).hexdigest()
        if index_sha256 != source.mapping_artifact_index_sha256:
            raise ReviewRevisionValidationError(
                "Composite artifact index changed after the Review source snapshot was created"
            )

        results_path = bundle_dir / "fixation_results.json"
        decisions_raw: list[dict[str, Any]] = []
        if results_path.is_file():
            try:
                payload = json.loads(results_path.read_text(encoding="utf-8"))
                if isinstance(payload, list):
                    decisions_raw = [item for item in payload if isinstance(item, dict)]
            except (OSError, ValueError, TypeError) as error:
                raise ReviewRevisionValidationError(f"failed to read Composite fixation_results.json: {error}") from error
        else:
            labels_csv = bundle_dir / "fixation_aoi_labels.csv"
            if labels_csv.is_file():
                decisions_raw = self._read_mapping_csv(labels_csv)
            else:
                raise ReviewRevisionValidationError("Composite fixation_results.json and fixation_aoi_labels.csv are missing")

        # The cutoffs this run used; runs without them get no review hints.
        cutoffs: dict[str, float] = {}
        try:
            plan = json.loads((bundle_dir / "plan_snapshot.json").read_text(encoding="utf-8"))
            cutoffs = match_cutoffs(plan["config"])
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            pass

        # Load optional fixation inventory for timing & mapped frames
        inventory_path = bundle_dir / "fixation_inventory.json"
        inventory_by_id: dict[str, dict[str, Any]] = {}
        if inventory_path.is_file():
            try:
                inv_raw = json.loads(inventory_path.read_text(encoding="utf-8"))
                if isinstance(inv_raw, list):
                    for item in inv_raw:
                        if isinstance(item, dict) and "fixation_id" in item:
                            inventory_by_id[str(item["fixation_id"])] = item
            except Exception:
                pass

        # Older bundles have no per-fixation position in the inventory; synced
        # sources still carry it in the analysis-source fixations.csv.
        fallback_positions: dict[str, tuple[float, float]] = {}
        if inventory_by_id and not any(
            item.get("mean_x_px") is not None for item in inventory_by_id.values()
        ):
            fallback_positions = self._synced_fixation_positions(source)

        assignments: list[MappingAssignment] = []
        fixations: list[ReviewFixationView] = []
        seen_fixation_ids: set[str] = set()

        for d in decisions_raw:
            fixation_id = str(d.get("fixation_id") or "").strip()
            if not fixation_id or fixation_id in seen_fixation_ids:
                raise ReviewRevisionValidationError(
                    "Composite decision table has a missing or duplicate stable fixation ID"
                )
            seen_fixation_ids.add(fixation_id)

            inv = inventory_by_id.get(fixation_id, {})
            mapped_frames = inv.get("mapped_frames") or ()
            start_frame = int(mapped_frames[0]) if mapped_frames else 0
            end_frame = int(mapped_frames[-1]) if mapped_frames else start_frame
            onset_us = inv.get("onset_us")
            offset_us = inv.get("offset_us")

            status = str(d.get("assignment_status") or "UNMAPPED").strip().upper()
            candidate_aoi = str(d.get("primary_aoi_id") or "").strip()
            is_matched = status in {"MATCHED", "MATCHED_LOW", "ASSIGNED"}
            aoi_id = candidate_aoi if is_matched and candidate_aoi else None

            winning_strategy = str(d.get("winning_strategy") or "").strip() or None
            confidence = self._optional_float(d.get("primary_score"))
            confidence_class = (
                "HIGH" if (confidence or 0.0) >= 0.70
                else "MEDIUM" if (confidence or 0.0) >= 0.40
                else "LOW"
            )
            reason = str(d.get("unmapped_reason") or winning_strategy or "").strip() or None

            candidate_aoi_ids = tuple(
                filter(None, (
                    str(d.get("primary_aoi_id") or "").strip() or None,
                    str(d.get("secondary_aoi_id") or "").strip() or None,
                ))
            )

            assignment = MappingAssignment(
                object_id="",
                frame_index=start_frame,
                aoi_id=aoi_id,
                assignment_status=MappingAssignmentStatus.AUTO,
                fixation_id=fixation_id,
                event_run_id=source.event_run_id,
                candidate_aoi_ids=candidate_aoi_ids,
                semantic_label=winning_strategy,
                source="AUTO_COMPOSITE",
            )
            assignments.append(assignment)
            fixations.append(
                ReviewFixationView(
                    fixation_id=fixation_id,
                    event_run_id=source.event_run_id,
                    start_frame=start_frame,
                    end_frame=end_frame,
                    onset_us=onset_us,
                    offset_us=offset_us,
                    x_px=(
                        self._optional_float(inv.get("mean_x_px"))
                        if inv.get("mean_x_px") is not None
                        else fallback_positions.get(fixation_id, (None, None))[0]
                    ),
                    y_px=(
                        self._optional_float(inv.get("mean_y_px"))
                        if inv.get("mean_y_px") is not None
                        else fallback_positions.get(fixation_id, (None, None))[1]
                    ),
                    object_ids=(),
                    assignments=(assignment,),
                    automatic_aoi_id=aoi_id,
                    automatic_status=status,
                    automatic_confidence=confidence,
                    automatic_confidence_class=confidence_class,
                    automatic_reason=reason,
                    review_hint=build_review_hint(d, cutoffs),
                    effective_decision="AUTO",
                    effective_aoi_id=aoi_id,
                    effective_reason=reason,
                    decision_source="AUTO_COMPOSITE",
                )
            )

        fixations.sort(key=lambda item: (item.start_frame, item.end_frame, item.fixation_id))
        return assignments, fixations

    def _load_composite_frame_masks(
        self,
        source: ReviewSourceSnapshot,
        fixations: Sequence[ReviewFixationView],
        assignments: Sequence[MappingAssignment],
        *,
        frames: set[int] | None = None,
    ) -> list[AoiMaskRevision]:
        """Load frame masks for Composite runs if available in frame_objects.json."""
        recording_dir = self._recording_dir(source.project_id, source.recording_id)
        comp_run = self._find_composite_run_manifest(
            recording_dir,
            project_id=source.project_id,
            recording_id=source.recording_id,
            mapping_run_id=source.mapping_run_id,
            analysis_source_id=source.analysis_source_id,
        )
        if comp_run is None:
            return []
        run_path, _ = comp_run
        bundle_dir = run_path.parent
        frame_objs_path = bundle_dir / "frame_objects.json"
        if not frame_objs_path.is_file():
            return []
        try:
            status, loaded = cached_read(
                frame_objs_path,
                _COMPOSITE_FRAME_INDEX_KIND,
                lambda: _load_composite_frame_index(frame_objs_path),
                size_factor=3,
            )
        except (OSError, ValueError, TypeError):
            return []
        if status == "not_list":
            return []
        if status == "build_error":
            raise loaded
        frame_index: _CompositeFrameObjectIndex = loaded  # type: ignore[assignment]

        if frames is None:
            selected_positions: Sequence[int] = range(len(frame_index.entries))
        else:
            # Ascending positions keep file order, as the single-pass loop did.
            selected_positions = sorted(
                {
                    position
                    for requested in frames
                    for position in frame_index.positions_by_frame.get(requested, ())
                }
            )

        assignment_by_frame = {
            (assignment.object_id, assignment.frame_index): assignment
            for assignment in assignments
        }
        results: list[AoiMaskRevision] = []
        for position in selected_positions:
            frame_idx, frame_objects = frame_index.entries[position]
            for obj in frame_objects:
                if not isinstance(obj, dict):
                    continue
                mask_rle = obj.get("mask_rle")
                if not mask_rle:
                    continue
                obj_id = str(obj.get("object_id") or "")
                aoi_id = str(obj.get("class_name") or "")
                assignment = assignment_by_frame.get((obj_id, frame_idx))
                if assignment and assignment.aoi_id:
                    aoi_id = assignment.aoi_id
                results.append(
                    AoiMaskRevision(
                        recording_id=source.recording_id,
                        frame_idx=frame_idx,
                        object_id=obj_id,
                        aoi_id=aoi_id,
                        revision=1,
                        is_active=True,
                        source=MaskSource.AUTO,
                        mask_height=int(obj.get("mask_height") or source.video_height or 1080),
                        mask_width=int(obj.get("mask_width") or source.video_width or 1920),
                        rle_counts=str(mask_rle),
                        run_id=source.mapping_run_id,
                        analysis_source_id=source.analysis_source_id,
                        analysis_source_kind=source.analysis_source_kind,
                    )
                )
        return results

    def _load_v3_assignments(
        self,
        source: ReviewSourceSnapshot,
    ) -> tuple[list[MappingAssignment], list[ReviewFixationView]]:
        """Normalize verified V3 attribution/match rows into fixation records."""
        recording_dir = self._recording_dir(source.project_id, source.recording_id)
        v3_run = self._find_v3_run_manifest(
            recording_dir,
            project_id=source.project_id,
            recording_id=source.recording_id,
            mapping_run_id=source.mapping_run_id,
            analysis_source_id=source.analysis_source_id,
        )
        if v3_run is None:
            raise ReviewRevisionValidationError("selected V3 run manifest is missing")
        run_path, run_payload = v3_run
        try:
            index_payload, index_sha256 = read_v3_artifact_index(
                run_path.parent,
                expected_run_id=source.mapping_run_id,
            )
            if index_sha256 != source.mapping_artifact_index_sha256:
                raise ReviewRevisionValidationError(
                    "V3 artifact index changed after the Review source snapshot was created"
                )
            attribution_rows = read_v3_indexed_csv(
                run_path.parent,
                "fixation_attributions.csv",
                index_payload=index_payload,
                expected_run_id=source.mapping_run_id,
            )
            match_rows = read_v3_indexed_csv(
                run_path.parent,
                "fixation_aoi_matches.csv",
                index_payload=index_payload,
                expected_run_id=source.mapping_run_id,
            )
        except V3ReviewArtifactError as error:
            raise ReviewRevisionValidationError(str(error)) from error

        matches_by_index: dict[str, dict[str, str]] = {}
        for row in match_rows:
            index = str(row.get("fixation_index") or "").strip()
            if not index or index in matches_by_index:
                raise ReviewRevisionValidationError(
                    "V3 matching table contains a missing or duplicate fixation index"
                )
            matches_by_index[index] = row
        if not attribution_rows or set(matches_by_index) != {
            str(row.get("fixation_index") or "").strip()
            for row in attribution_rows
        }:
            raise ReviewRevisionValidationError(
                "V3 fixation attribution and matching identities do not agree"
            )

        assignments: list[MappingAssignment] = []
        fixations: list[ReviewFixationView] = []
        seen_fixation_ids: set[str] = set()
        for attribution in attribution_rows:
            index = str(attribution.get("fixation_index") or "").strip()
            if not index:
                raise ReviewRevisionValidationError(
                    "V3 attribution row has no fixation index"
                )
            match = matches_by_index[index]
            fixation_id = str(
                attribution.get("fixation_id")
                or attribution.get("event_id")
                or match.get("fixation_id")
                or match.get("event_id")
                or ""
            ).strip()
            if not fixation_id or fixation_id in seen_fixation_ids:
                raise ReviewRevisionValidationError(
                    "V3 attribution table has a missing or duplicate stable fixation ID"
                )
            match_fixation_id = str(
                match.get("fixation_id") or match.get("event_id") or ""
            ).strip()
            if match_fixation_id and match_fixation_id != fixation_id:
                raise ReviewRevisionValidationError(
                    "V3 attribution and matching rows identify different fixations"
                )
            seen_fixation_ids.add(fixation_id)

            start_frame = self._int_field(attribution, "frame_start", default=-1)
            end_frame = self._int_field(attribution, "frame_end", default=start_frame)
            match_start = self._optional_int(match.get("frame_start"))
            match_end = self._optional_int(match.get("frame_end"))
            if match_start is not None and match_start != start_frame:
                raise ReviewRevisionValidationError(
                    "V3 attribution and match frame starts do not agree"
                )
            if match_end is not None and match_end != end_frame:
                raise ReviewRevisionValidationError(
                    "V3 attribution and match frame ends do not agree"
                )
            if start_frame < 0 or end_frame < start_frame:
                raise ReviewRevisionValidationError("V3 fixation frame range is invalid")
            if source.total_frames and end_frame >= source.total_frames:
                raise ReviewRevisionValidationError(
                    "V3 fixation frame range is outside the selected source"
                )

            status = str(
                match.get("aoi_match_status")
                or attribution.get("aoi_match_status")
                or "NOT_MATCHED"
            ).strip().upper()
            candidate_aoi = str(match.get("aoi_id") or attribution.get("aoi_id") or "").strip()
            aoi_id = (
                candidate_aoi
                if status in self._DISPLAYABLE_AOI_MATCH_STATUSES and candidate_aoi
                else None
            )
            semantic_label = str(
                match.get("aoi_name")
                or attribution.get("semantic_target_label")
                or attribution.get("attribution_label")
                or ""
            ).strip() or None
            confidence = self._optional_float(match.get("match_score"))
            if confidence is None:
                confidence = self._optional_float(attribution.get("match_score"))
            confidence_class = self._confidence_class(
                match.get("confidence") or attribution.get("confidence")
            )
            reason = str(
                match.get("reason")
                or attribution.get("reason")
                or attribution.get("match_reason")
                or ""
            ).strip() or None
            assignment = MappingAssignment(
                object_id="",
                frame_index=start_frame,
                aoi_id=aoi_id,
                assignment_status=MappingAssignmentStatus.AUTO,
                fixation_id=fixation_id,
                event_run_id=None,
                candidate_aoi_ids=(),
                semantic_label=semantic_label,
                source="AUTO_V3",
            )
            assignments.append(assignment)
            fixations.append(
                ReviewFixationView(
                    fixation_id=fixation_id,
                    event_run_id=source.event_run_id,
                    start_frame=start_frame,
                    end_frame=end_frame,
                    onset_us=self._optional_int(attribution.get("onset_us")),
                    offset_us=self._optional_int(attribution.get("offset_us")),
                    x_px=self._optional_float(attribution.get("mean_x")),
                    y_px=self._optional_float(attribution.get("mean_y")),
                    object_ids=(),
                    assignments=(assignment,),
                    automatic_aoi_id=aoi_id,
                    automatic_status=status,
                    automatic_confidence=confidence,
                    automatic_confidence_class=confidence_class,
                    automatic_reason=reason,
                    effective_decision="AUTO",
                    effective_aoi_id=aoi_id,
                    effective_reason=reason,
                    decision_source="AUTO_V3",
                )
            )
        fixations.sort(key=lambda item: (item.start_frame, item.end_frame, item.fixation_id))
        return assignments, fixations

    @classmethod
    def _is_displayable_aoi_match_status(cls, status: object) -> bool:
        """Return whether a matching row may drive an AOI overlay."""
        return str(status or "").strip().upper() in cls._DISPLAYABLE_AOI_MATCH_STATUSES
