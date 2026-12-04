"""Pinned artifact assertions, effective mapping/AOI loading and section/validity membership.

Methods are moved verbatim from StatisticsService (statistics_service.py)."""

from __future__ import annotations
from collections.abc import Iterable, Mapping
import json
import hashlib
from pathlib import Path
import re
from collections import defaultdict
from typing import Any
import pyarrow.parquet as pq
from headgaze_v01.api.errors import ErrorCode, HeadGazeError
from headgaze_v01.application.statistics_models import RecordingSourceSnapshot, StatisticsDatasetRecipe
from headgaze_v01.application.statistics_membership import FixationSpan, SectionSpan, assign_fixations_to_sections, resolve_frame_section


class ArtifactMembershipMixin:
    def _assert_pinned_artifacts(self, project_id: str, snapshot: RecordingSourceSnapshot) -> None:
        """Reject a materialization if pinned reviewed artifacts disappeared or changed."""
        recording_dir = self.store.filesystem_store.recording_path(project_id, snapshot.recording_id)
        if str(snapshot.analysis_source_id or "original_scene") != "original_scene":
            source = self._resolve_analysis_source(project_id, snapshot)
            if source is None or not bool(getattr(source, "available", False)):
                raise HeadGazeError(
                    ErrorCode.STATISTICS_SOURCE_INELIGIBLE,
                    f"External source '{snapshot.analysis_source_id}' is no longer READY.",
                )
            source_artifacts = dict(getattr(source, "artifact_paths", {}) or {})
            for key in ("fixation_transfer_csv", "event_time_projection_csv"):
                path = Path(str(source_artifacts.get(key) or ""))
                if not path.is_file():
                    raise HeadGazeError(
                        ErrorCode.STATISTICS_SOURCE_INELIGIBLE,
                        f"Pinned external source artifact '{key}' is missing.",
                    )
            if not snapshot.mapping_artifact_ref:
                raise HeadGazeError(
                    ErrorCode.STATISTICS_SOURCE_INELIGIBLE,
                    "External Statistics requires a source-specific approved AOI mapping artifact.",
                )
            mapping_path = self._mapping_artifact_file(project_id, snapshot, "track_state.parquet")
            mapping_root = mapping_path.parent
            mapping_manifest_path = mapping_root / "manifest.json"
            if not mapping_manifest_path.is_file():
                raise HeadGazeError(
                    ErrorCode.STATISTICS_SOURCE_INELIGIBLE,
                    "Pinned external AOI mapping manifest is missing.",
                )
            try:
                mapping_manifest = json.loads(
                    mapping_manifest_path.read_text(encoding="utf-8")
                )
            except (OSError, ValueError, TypeError) as error:
                raise HeadGazeError(
                    ErrorCode.STATISTICS_SOURCE_INELIGIBLE,
                    "Pinned external AOI mapping manifest is unreadable.",
                ) from error
            if (
                not isinstance(mapping_manifest, dict)
                or str(mapping_manifest.get("analysis_source_id") or "") != snapshot.analysis_source_id
                or str(mapping_manifest.get("analysis_source_kind") or "") != "synced_external"
                or str(mapping_manifest.get("source_video_sha256") or "") != snapshot.video_sha256
                or str(mapping_manifest.get("transfer_run_id") or "")
                != str(snapshot.sync_transfer_run_id or "")
                or str(mapping_manifest.get("alignment_id") or "")
                != str(snapshot.sync_alignment_id or "")
                or str(mapping_manifest.get("event_projection_id") or "")
                != str(snapshot.sync_event_projection_id or "")
            ):
                raise HeadGazeError(
                    ErrorCode.STATISTICS_VALIDATION_STALE,
                    "Pinned external AOI mapping provenance no longer matches the source snapshot.",
                )
            # The recipe pins the reviewed mapping bytes, not just its
            # directory name.  Re-check both source-specific tables at
            # materialization time so a post-validation replacement cannot
            # smuggle original-scene rows into an external dataset.
            masks_path = mapping_root / "masks.parquet"
            track_state_path = mapping_root / "track_state.parquet"
            for candidate in (masks_path, track_state_path):
                if not candidate.is_file():
                    raise HeadGazeError(
                        ErrorCode.STATISTICS_SOURCE_INELIGIBLE,
                        f"Pinned external AOI mapping artifact is missing {candidate.name}.",
                    )
                try:
                    fields = set(pq.read_schema(candidate).names)
                    expected_source_fields = {
                        "analysis_source_id": str(snapshot.analysis_source_id or ""),
                        "analysis_source_kind": "synced_external",
                        "source_video_sha256": str(snapshot.video_sha256 or ""),
                        "transfer_run_id": str(snapshot.sync_transfer_run_id or ""),
                        "alignment_id": str(snapshot.sync_alignment_id or ""),
                        "event_projection_id": str(snapshot.sync_event_projection_id or ""),
                    }
                    missing_source_fields = set(expected_source_fields) - fields
                    if missing_source_fields:
                        raise ValueError(
                            "source provenance columns are missing: "
                            + ", ".join(sorted(missing_source_fields))
                        )
                    source_rows = pq.read_table(
                        candidate,
                        columns=sorted(expected_source_fields),
                    ).to_pylist()
                except Exception as error:
                    raise HeadGazeError(
                        ErrorCode.STATISTICS_SOURCE_INELIGIBLE,
                        f"Pinned external AOI mapping artifact {candidate.name} is unreadable.",
                    ) from error
                for field, expected_value in expected_source_fields.items():
                    values = {
                        str(row.get(field) or "")
                        for row in source_rows
                        if str(row.get(field) or "")
                    }
                    if values and values != {expected_value}:
                        raise HeadGazeError(
                            ErrorCode.STATISTICS_VALIDATION_STALE,
                            f"Pinned external AOI mapping artifact {candidate.name} has mismatched '{field}'.",
                        )
            if snapshot.mapping_review_data_hash:
                digest = self._sha256_file(masks_path)
                if digest != snapshot.mapping_review_data_hash:
                    raise HeadGazeError(
                        ErrorCode.STATISTICS_VALIDATION_STALE,
                        "The reviewed external AOI mapping changed after the recipe was validated.",
                    )
            return
        event_paths = (
            recording_dir / "derived" / "events" / snapshot.event_run_id / "events.parquet",
            recording_dir / "derived" / "event_runs" / snapshot.event_run_id / "events.parquet",
        )
        if not any(path.exists() for path in event_paths):
            raise HeadGazeError(
                ErrorCode.STATISTICS_SOURCE_INELIGIBLE,
                f"Pinned Event artifacts are missing for run '{snapshot.event_run_id}'.",
            )
        masks_path = self._mapping_artifact_file(project_id, snapshot, "masks.parquet")
        mapped_artifact_path = masks_path
        if not mapped_artifact_path.exists():
            mapped_artifact_path = self._mapping_artifact_file(
                project_id,
                snapshot,
                "track_state.parquet",
            )
        if mapped_artifact_path.exists() and snapshot.mapping_review_data_hash:
            digest = hashlib.sha256(mapped_artifact_path.read_bytes()).hexdigest()
            if digest != snapshot.mapping_review_data_hash:
                raise HeadGazeError(
                    ErrorCode.STATISTICS_VALIDATION_STALE,
                    "The reviewed AOI mapping artifact changed after the recipe was validated.",
                )
        if snapshot.mapping_effective_snapshot_hash:
            effective_mapping = self._load_effective_mapping(project_id, snapshot)
            if effective_mapping is None:
                raise HeadGazeError(
                    ErrorCode.STATISTICS_SOURCE_INELIGIBLE,
                    "The pinned EffectiveMappingSnapshot resolver is unavailable.",
                )
            _frame_assignments, effective_hash = effective_mapping
            if effective_hash != snapshot.mapping_effective_snapshot_hash:
                raise HeadGazeError(
                    ErrorCode.STATISTICS_VALIDATION_STALE,
                    "The effective AOI mapping snapshot changed after the recipe was validated.",
                )

    def _mapping_artifact_file(
        self,
        project_id: str,
        snapshot: RecordingSourceSnapshot,
        filename: str,
    ) -> Path:
        recording_dir = self.store.filesystem_store.recording_path(
            project_id, snapshot.recording_id
        )
        external = str(snapshot.analysis_source_id or "original_scene") != "original_scene"
        # External AOI artifacts are immutable source-version outputs.  Never
        # fall back to the legacy flat mapping files: doing so would silently
        # project scene-camera masks onto action-camera frames after a source
        # switch.  Callers that need a diagnostic for a missing explicit
        # artifact still receive its safely resolved candidate path below.
        if external and not snapshot.mapping_artifact_ref:
            raise HeadGazeError(
                ErrorCode.STATISTICS_SOURCE_INELIGIBLE,
                "External Statistics requires an explicit source-specific AOI mapping artifact.",
            )
        if snapshot.mapping_artifact_ref:
            candidate = (recording_dir / snapshot.mapping_artifact_ref / filename).resolve()
            try:
                candidate.relative_to(recording_dir.resolve())
            except ValueError as error:
                raise HeadGazeError(
                    ErrorCode.INVALID_ARGUMENT,
                    "Pinned mapping artifact escapes the recording directory.",
                ) from error
            if candidate.exists():
                return candidate
            if external:
                return candidate
        return recording_dir / "derived" / "aoi" / filename

    def _load_effective_mapping(
        self,
        project_id: str,
        snapshot: RecordingSourceSnapshot,
    ) -> tuple[Mapping[int, Iterable[str]], str] | None:
        if self._effective_mapping_loader is None:
            return None
        return self._effective_mapping_loader(project_id, snapshot)

    def _load_effective_fixation_aoi_assignments(
        self,
        project_id: str,
        snapshot: RecordingSourceSnapshot,
    ) -> Mapping[str, str | None] | None:
        if self._effective_fixation_aoi_loader is None:
            return None
        return self._effective_fixation_aoi_loader(project_id, snapshot)

    def _attach_effective_fixation_aoi_assignments(
        self,
        project_id: str,
        snapshot: RecordingSourceSnapshot,
        source_rows: list[dict[str, Any]],
    ) -> None:
        """Annotate frame-expanded rows from the immutable fixation table.

        The returned tuple is aligned with ``event_ids`` for convenience in
        the section-first aggregators.  It is computed from the pinned
        Review snapshot, so each source event keeps one effective AOI across
        every frame row that happens to contain it.
        """
        assignments = self._load_effective_fixation_aoi_assignments(
            project_id, snapshot
        )
        if assignments is None:
            return
        for row in source_rows:
            event_ids = self._ids(row, "event_ids", "event_id")
            event_types = tuple(row.get("event_types") or ())
            transfer_id = str(
                row.get("transfer_fixation_id") or row.get("fixation_id") or ""
            ).strip()
            gaze_valid = bool(row.get("gaze_valid", True))
            if event_ids:
                row["event_aoi_ids"] = tuple(
                    (
                        (
                            assignments.get(event_id, assignments.get(transfer_id))
                            or ("Outside_AOI" if gaze_valid else None)
                        )
                        if index < len(event_types)
                        and str(event_types[index] or "").casefold() == "fixation"
                        else None
                    )
                    for index, event_id in enumerate(event_ids)
                )
            elif transfer_id:
                row["event_aoi_ids"] = (
                    assignments.get(transfer_id) or ("Outside_AOI" if gaze_valid else None),
                )
            else:
                row["event_aoi_ids"] = ()
            row["event_aoi_assignment_source"] = "PINNED_EFFECTIVE_FIXATION"

    def _load_v2_section_revision(self, project_id: str, snapshot: RecordingSourceSnapshot):
        """Read the pinned immutable Epoch V2 section revision (read-only)."""

        revision_id = str(getattr(snapshot, "epoch_v2_revision_id", "") or "")
        if not revision_id:
            return None
        store = self._epoch_store
        if store is None:
            from headgaze_v01.infrastructure.epoch_store import EpochStore

            store = EpochStore(self.store.filesystem_store)
            self._epoch_store = store
        try:
            return store.load_section_revision(
                project_id,
                snapshot.recording_id,
                revision_id,
                str(
                    getattr(snapshot, "analysis_source_id", "original_scene")
                    or "original_scene"
                ),
            )
        except HeadGazeError as error:
            raise HeadGazeError(
                ErrorCode.STATISTICS_RECIPE_INVALID,
                f"The pinned Epoch V2 section revision is unavailable: {error.message}",
            ) from error

    def _apply_v2_section_membership(
        self,
        project_id: str,
        snapshot: RecordingSourceSnapshot,
        source_rows: list[dict[str, Any]],
    ):
        """Tag loaded rows with immutable V2 section identity before normalization.

        Frame rows join their section by the section's inclusive frame range.
        Sections of one factor never overlap; sections of different factors
        may, so membership runs once per factor. Fixation counts use
        MAX_OVERLAP time membership so every fixation belongs to at most one
        section per factor with a stable tie-break; rows carry
        ``fixation_section_pairs`` for the section-first aggregation.  A
        snapshot without a V2 pin receives no Epoch condition membership;
        legacy V1 labels are not mapped into statistical conditions.
        """

        revision = self._load_v2_section_revision(project_id, snapshot)
        if revision is None:
            return None
        raw_revision_status = getattr(revision, "status", "")
        if str(getattr(raw_revision_status, "value", raw_revision_status) or "").upper() != "FINALIZED":
            raise HeadGazeError(
                ErrorCode.STATISTICS_RECIPE_INVALID,
                "The pinned Epoch V2 revision is not FINALIZED; finalize the sections on the Epoch page before materializing.",
            )
        used_condition_ids = {
            str(section.condition_id) for section in revision.sections
        }
        conditions_by_id = {
            str(condition.condition_id): condition
            for condition in revision.conditions
            if str(condition.condition_id) in used_condition_ids
        }
        legacy_condition_ids = tuple(dict.fromkeys(
            str(section.condition_id)
            for section in revision.sections
            if len(tuple(
                getattr(conditions_by_id.get(str(section.condition_id)), "assignments", ()) or ()
            )) != 1
        ))
        if legacy_condition_ids:
            raise HeadGazeError(
                ErrorCode.STATISTICS_RECIPE_INVALID,
                "EPOCH_RESELECTION_REQUIRED: pinned Epoch sections contain multiple or missing Factor-Level assignments ("
                + ", ".join(legacy_condition_ids)
                + "). Preserve the old revision and explicitly reselect one Factor and one Level for each marked interval before materializing.",
            )
        sections = tuple(
            SectionSpan(
                section_id=str(section.section_id),
                condition_id=str(section.condition_id),
                start_frame_idx=int(section.start_frame_idx),
                end_frame_idx=int(section.end_frame_idx),
                start_time_us=section.start_time_us,
                end_time_exclusive_us=section.end_time_exclusive_us,
                time_quality=str(
                    getattr(section.time_quality, "value", section.time_quality) or ""
                ),
            )
            for section in revision.sections
        )
        # Fixation intervals come from the already-loaded rows so membership
        # never re-reads artifacts and never invents events.
        intervals: dict[str, tuple[int, int]] = {}
        interval_types: dict[str, str] = {}
        for row in source_rows:
            event_ids = self._ids(row, "event_ids", "event_id")
            event_types = tuple(row.get("event_types") or ())
            event_type_by_id = {
                str(event_id): str(event_types[index] or "").casefold()
                for index, event_id in enumerate(event_ids)
                if index < len(event_types)
            }
            for interval in tuple(row.get("event_intervals_us") or ()):
                if len(tuple(interval)) < 3:
                    continue
                event_id, onset, offset = tuple(interval)[:3]
                identity = str(event_id)
                event_type = event_type_by_id.get(identity, "").casefold()
                span = (int(onset or 0), int(offset or 0))
                if not identity or span[1] <= span[0]:
                    continue
                previous = intervals.get(identity)
                intervals[identity] = (
                    min(previous[0], span[0]) if previous else span[0],
                    max(previous[1], span[1]) if previous else span[1],
                )
                interval_types[identity] = event_type
        fixations = tuple(
            FixationSpan(event_id=event_id, onset_us=onset, offset_us=offset)
            for event_id, (onset, offset) in sorted(intervals.items())
        )
        condition_assignments = {
            str(condition.condition_id): tuple(
                (str(item.factor_id), str(item.level_id))
                for item in condition.assignments
            )
            for condition in revision.conditions
            if str(condition.condition_id) in used_condition_ids
        }
        section_counts: dict[str, int] = defaultdict(int)
        for section in sections:
            section_counts[str(section.condition_id)] += 1
        # Intervals of different factors may overlap; one factor's never do.
        # Each factor therefore gets its own membership pass: a fixation
        # belongs to one level per factor, and a frame row inside intervals
        # of several factors is emitted once per factor. Later copies carry
        # ``epoch_factor_copy`` so source-quality counts see each row once.
        factor_by_condition = {
            condition_id: str(assignments_[0][0])
            for condition_id, assignments_ in condition_assignments.items()
        }
        sections_by_factor: dict[str, list[SectionSpan]] = defaultdict(list)
        for section in sections:
            sections_by_factor[factor_by_condition.get(section.condition_id, "")].append(section)
        groups = [tuple(items) for _factor, items in sorted(sections_by_factor.items())] or [()]
        originals = list(source_rows)
        expanded: list[list[dict[str, Any]]] = [[] for _ in originals]
        assigned_events: dict[str, set[str]] = {"fixation": set(), "saccade": set()}
        for group in groups:
            rows = originals if len(groups) == 1 else [dict(row) for row in originals]
            assignments = self._tag_rows_with_sections(
                rows, group, fixations, intervals, interval_types, condition_assignments
            )
            for item in assignments:
                event_type = interval_types.get(item.event_id)
                if item.section_id and event_type in assigned_events:
                    assigned_events[event_type].add(item.event_id)
            if len(groups) == 1:
                break
            for index, row in enumerate(rows):
                if row.get("section_id"):
                    expanded[index].append(row)
        if len(groups) > 1:
            merged: list[dict[str, Any]] = []
            for original, copies in zip(originals, expanded):
                if not copies:
                    merged.append(original)
                    continue
                merged.append(copies[0])
                for extra in copies[1:]:
                    extra["epoch_factor_copy"] = True
                    merged.append(extra)
            source_rows[:] = merged
        typed_events = {
            kind: {event_id for event_id, event_type in interval_types.items() if event_type == kind}
            for kind in ("fixation", "saccade")
        }
        return {
            "revision_id": revision.epoch_revision_id,
            "design_revision_id": revision.design_revision_id,
            "assigned_fixations": len(assigned_events["fixation"]),
            "unassigned_fixations": len(typed_events["fixation"] - assigned_events["fixation"]),
            "assigned_saccades": len(assigned_events["saccade"]),
            "unassigned_saccades": len(typed_events["saccade"] - assigned_events["saccade"]),
            "epoch_factor_count": len(sections_by_factor),
            "condition_assignments": condition_assignments,
            "condition_names": {
                str(condition.condition_id): str(condition.display_name or condition.condition_id)
                for condition in revision.conditions
                if str(condition.condition_id) in used_condition_ids
            },
            "condition_section_counts": dict(section_counts),
        }

    @staticmethod
    def _tag_rows_with_sections(
        source_rows: list[dict[str, Any]],
        sections: tuple[SectionSpan, ...],
        fixations: tuple[FixationSpan, ...],
        intervals: dict[str, tuple[int, int]],
        interval_types: dict[str, str],
        condition_assignments: dict[str, tuple[tuple[str, str], ...]],
    ):
        """Tag rows with membership in ``sections`` (mutually non-overlapping)."""

        assignments = assign_fixations_to_sections(fixations, sections)
        assignment_by_event = {item.event_id: item for item in assignments}
        # Keep the revision itself immutable. Statistics derives an effective
        # interval per section by extending the saved window to the complete
        # bounds of every MAX_OVERLAP-assigned fixation/saccade event.
        effective_intervals = {
            section.section_id: (
                int(section.start_time_us),
                int(section.end_time_exclusive_us),
            )
            for section in sections
            if section.time_resolved
        }
        for event_id, assignment in assignment_by_event.items():
            if not assignment.section_id:
                continue
            onset, offset = intervals[event_id]
            previous = effective_intervals.get(assignment.section_id)
            if previous is not None:
                effective_intervals[assignment.section_id] = (
                    min(previous[0], onset),
                    max(previous[1], offset),
                )
        for row in source_rows:
            frame_idx = row.get("frame_idx")
            if frame_idx is None:
                continue
            section = resolve_frame_section(int(frame_idx), sections)
            if section is None:
                continue
            row["section_id"] = section.section_id
            row["section_condition_id"] = section.condition_id
            row["section_factor_assignments"] = condition_assignments.get(
                section.condition_id, ()
            )
            row["section_interval_us"] = (
                effective_intervals.get(
                    section.section_id,
                    (section.start_time_us, section.end_time_exclusive_us),
                )
            )
            row["section_start_time_us"] = section.start_time_us
            row["section_end_exclusive_time_us"] = section.end_time_exclusive_us
            event_pairs = []
            fixation_pairs = []
            for event_id in row.get("event_ids") or ():
                assignment = assignment_by_event.get(str(event_id))
                if assignment is not None and assignment.section_id:
                    pair = (
                        (str(event_id), assignment.section_id, assignment.overlap_us)
                    )
                    event_pairs.append(pair)
                    if interval_types.get(str(event_id)) in {"fixation", "saccade"}:
                        fixation_pairs.append(pair)
            if event_pairs:
                row["event_section_pairs"] = tuple(event_pairs)
            if fixation_pairs:
                row["fixation_section_pairs"] = tuple(fixation_pairs)
        return assignments

    def _apply_validity_policy(
        self,
        summaries: list[dict[str, Any]],
        recipe: StatisticsDatasetRecipe,
    ) -> list[dict[str, Any]]:
        """Apply the recipe's explicit cell-level gaze validity threshold.

        The Page9 control is intentionally a dataset policy rather than a
        hidden replacement of invalid values.  A cell below the configured
        threshold is retained for audit and Long-schema shape, but selected
        metric values become ``EXCLUDED`` with an actionable reason.  This
        preserves the distinction between a measured zero and a cell that
        should not contribute to a downstream analysis.
        """

        raw_threshold = recipe.filters.get("min_valid_gaze_ratio")
        if raw_threshold in (None, ""):
            return summaries
        try:
            threshold = float(raw_threshold)
        except (TypeError, ValueError) as error:
            raise HeadGazeError(
                ErrorCode.STATISTICS_RECIPE_INVALID,
                "min_valid_gaze_ratio must be a number between 0 and 1.",
            ) from error
        if not 0.0 <= threshold <= 1.0:
            raise HeadGazeError(
                ErrorCode.STATISTICS_RECIPE_INVALID,
                "min_valid_gaze_ratio must be a number between 0 and 1.",
            )
        if threshold == 0.0:
            return summaries
        selected_metrics = self.compiler.selected_metrics(recipe.feature_ids)
        output: list[dict[str, Any]] = []
        for original in summaries:
            summary = dict(original)
            coverage = summary.get("coverage_ratio")
            try:
                below_threshold = coverage is not None and float(coverage) < threshold
            except (TypeError, ValueError):
                below_threshold = True
            if below_threshold:
                summary["exclusion_reason"] = "VALIDITY_BELOW_THRESHOLD"
                summary["excluded_count"] = max(
                    1,
                    int(summary.get("excluded_count", 0) or 0),
                )
                for descriptor in selected_metrics:
                    summary[descriptor.source_field] = None
            output.append(summary)
        return output
