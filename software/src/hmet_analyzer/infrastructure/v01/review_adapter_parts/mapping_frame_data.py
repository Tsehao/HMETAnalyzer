"""Mapping frame data reads (current and per-version, single and range).

Methods are moved verbatim from review_adapter.py and mixed into
V01ReviewAdapter. This module must not import review_adapter."""

from __future__ import annotations

from pathlib import Path
from headgaze_v01.api.errors import HeadGazeError
from headgaze_v01.api.review import ReviewRevisionValidationError
from hmet_analyzer.application.dto.review import AoiMappingSummaryView, MappingAnnotationView, MappingFrameDataView, MappingFrameStateView, MappingRunStatisticsView, MappingMaskView
from hmet_analyzer.application.errors import UserError
from hmet_analyzer.infrastructure.v01.error_mapper import map_v01_error
from PySide6.QtCore import QCoreApplication


class MappingFrameDataMixin:
    """Mapping frame data reads (current and per-version, single and range)."""

    def get_mapping_frame_data(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_ids: tuple[str, ...],
        frame_index: int,
    ) -> MappingFrameDataView:
        """Read the completed fixation/AOI artifacts needed by Page7."""
        try:
            aoi_dir = self._engine.recording_path(project_id, recording_id) / "derived" / "aoi"
            entries = self._mapping_artifact_entries(aoi_dir, tuple(mapping_run_ids or ()))
            if not entries:
                # A missing source-pinned run must not make the compatibility
                # loader fall through to the original-scene flat masks.  The
                # flat fallback remains only for the explicit legacy marker
                # (and for an unpinned legacy caller).
                allow_flat_fallback = not mapping_run_ids or all(
                    str(value).strip() == "LEGACY_MAPPING"
                    for value in tuple(mapping_run_ids or ())
                )
                legacy_masks = self._legacy_tracking_masks(
                    [],
                    int(frame_index),
                    fallback_path=(aoi_dir / "masks.parquet") if allow_flat_fallback else None,
                )
                return MappingFrameDataView(
                    project_id=str(project_id),
                    recording_id=str(recording_id),
                    mapping_run_id="",
                    frame_index=int(frame_index),
                    masks=tuple(legacy_masks),
                    frame_states=tuple(
                        MappingFrameStateView(
                            aoi_id=mask.aoi_id,
                            overlay_state="AVAILABLE",
                            reason="legacy_tracking_fallback",
                            mask_available=True,
                            mask_source="legacy_tracking",
                        )
                        for mask in legacy_masks
                    ),
                )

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
                    matching_by_aoi[str(entry.get("run_id") or "v3")] = entry
                elif kind == "fixation_attribution" and base_entry is None:
                    base_entry = entry

            matching_entries = list(matching_by_aoi.values())
            base_rows: list[dict[str, object]] = []
            if base_entry is not None:
                base_run_dir = Path(str(base_entry["run_dir"]))
                base_payload = base_entry.get("payload")
                base_payload = base_payload if isinstance(base_payload, dict) else {}
                if str(base_payload.get("pipeline") or "") == "weighted_evidence_fusion_v3":
                    base_rows = self._read_v3_indexed_csv(
                        base_run_dir,
                        "fixation_attributions.csv",
                        expected_run_id=str(base_entry.get("run_id") or ""),
                    )
                else:
                    base_rows = self._read_mapping_csv(
                        base_run_dir / "fixation_attributions.csv"
                    )
            if (
                base_entry is not None
                and not base_rows
                and str(base_payload.get("pipeline") or "") != "weighted_evidence_fusion_v3"
            ):
                payload = base_entry.get("payload")
                payload = payload if isinstance(payload, dict) else {}
                artifacts = payload.get("artifacts")
                raw = artifacts.get("attributions") if isinstance(artifacts, dict) else None
                if raw:
                    base_rows = self._read_mapping_csv(Path(str(raw)))

            matching_rows: list[tuple[dict[str, object], dict[str, object]]] = []
            summaries: list[AoiMappingSummaryView] = []
            run_statistics: MappingRunStatisticsView | None = None
            for entry in matching_entries:
                run_dir = Path(str(entry["run_dir"]))
                payload = entry.get("payload")
                payload = payload if isinstance(payload, dict) else {}
                is_v3 = str(payload.get("pipeline") or "") == "weighted_evidence_fusion_v3"
                is_composite = str(payload.get("pipeline") or "") in {"composite_aoi_mapping", "aoi_composite_v1"}
                if is_composite:
                    labels_csv = run_dir / "fixation_aoi_labels.csv"
                    if labels_csv.is_file():
                        rows = self._read_mapping_csv(labels_csv)
                        for r in rows:
                            if "primary_aoi_id" in r and "aoi_id" not in r:
                                r["aoi_id"] = r["primary_aoi_id"]
                            if "assignment_status" in r and "aoi_match_status" not in r:
                                r["aoi_match_status"] = r["assignment_status"]
                    else:
                        rows = []
                elif is_v3:
                    rows = self._read_v3_indexed_csv(
                        run_dir,
                        "fixation_aoi_matches.csv",
                        expected_run_id=str(entry.get("run_id") or ""),
                    )
                else:
                    rows = self._read_mapping_csv(run_dir / "fixation_aoi_matches.csv")
                if not rows and not is_v3 and not is_composite:
                    raw = payload.get("matches_csv_path")
                    if raw:
                        rows = self._read_mapping_csv(Path(str(raw)))
                if is_v3 or is_composite:
                    if run_statistics is None:
                        run_statistics = self._weighted_v3_mapping_statistics(rows)
                    summaries.extend(
                        self._weighted_v3_mapping_summaries(
                            entry,
                            rows,
                            str(project_id),
                        )
                    )
                else:
                    summary = self._mapping_summary(entry, rows)
                    if summary is not None:
                        summaries.append(summary)
                for row in rows:
                    matching_rows.append((row, entry))

            matching_by_fixation: dict[str, list[dict[str, object]]] = {}
            for row, _entry in matching_rows:
                key = self._mapping_csv_text(row, "fixation_index")
                if key:
                    matching_by_fixation.setdefault(key, []).append(row)

            annotations: list[MappingAnnotationView] = []
            if base_rows:
                for row in base_rows:
                    start = self._mapping_csv_int(row, "frame_start")
                    end = self._mapping_csv_int(row, "frame_end")
                    if start is None or end is None or not int(start) <= int(frame_index) <= int(end):
                        continue
                    key = self._mapping_csv_text(row, "fixation_index")
                    related = matching_by_fixation.get(key, ())
                    rows_to_render = related or (None,)
                    for matching_row in rows_to_render:
                        annotation = self._mapping_annotation(row, matching_row)
                        if annotation is not None:
                            annotations.append(annotation)
            else:
                for row, _entry in matching_rows:
                    start = self._mapping_csv_int(row, "frame_start")
                    end = self._mapping_csv_int(row, "frame_end")
                    if start is None or end is None or not int(start) <= int(frame_index) <= int(end):
                        continue
                    annotation = self._mapping_annotation(row, row)
                    if annotation is not None:
                        annotations.append(annotation)

            masks: list[MappingMaskView] = []
            frame_states: list[MappingFrameStateView] = []
            seen_paths: set[str] = set()
            if base_entry is not None:
                mask_dir = self._mapping_mask_dir(
                    base_entry,
                    "overlay_masks",
                    "mask_overlay_masks",
                )
                path = mask_dir / f"frame_{int(frame_index):06d}.png"
                mask = self._mapping_mask_from_png(
                    path,
                    aoi_id="__fixation__",
                    label=None,
                    color_hex="#8B5CF6",
                )
                if mask is not None:
                    masks.append(mask)
                    seen_paths.add(str(path.resolve()))

            for entry in matching_entries:
                payload = entry.get("payload")
                payload = payload if isinstance(payload, dict) else {}
                aoi_id = str(payload.get("aoi_id") or "").strip() or "__aoi__"
                color = str(payload.get("aoi_color_hex") or "#3B82F6")

                canonical_state, canonical_mask, has_canonical_state = (
                    self._mapping_canonical_frame(
                        entry,
                        int(frame_index),
                        aoi_id=aoi_id,
                        label=(str(payload.get("aoi_name") or "").strip() or None),
                        color_hex=color,
                    )
                )
                if has_canonical_state:
                    # A canonical row is authoritative, including an
                    # UNAVAILABLE row.  Never replace it with an older PNG or
                    # a tracking artifact for the same frame.
                    frame_states.append(canonical_state)
                    if canonical_mask is not None:
                        masks.append(canonical_mask)
                    continue

                mask_dir = self._mapping_mask_dir(entry, "aoi_masks", "mask_dir_path")
                path = mask_dir / f"frame_{int(frame_index):06d}.png"
                resolved_path = str(path.resolve())
                if resolved_path in seen_paths:
                    continue
                mask = self._mapping_mask_from_png(
                    path,
                    aoi_id=aoi_id,
                    label=None,
                    color_hex=color,
                )
                if mask is not None:
                    masks.append(mask)
                    seen_paths.add(resolved_path)
                    frame_states.append(
                        MappingFrameStateView(
                            aoi_id=aoi_id,
                            overlay_state="AVAILABLE",
                            reason="legacy_png_fallback",
                            mask_available=True,
                            mask_source="legacy_png",
                        )
                    )
                else:
                    frame_states.append(
                        MappingFrameStateView(
                            aoi_id=aoi_id,
                            overlay_state="UNAVAILABLE",
                            reason="legacy_png_missing",
                            mask_available=False,
                            mask_source="legacy_png",
                        )
                    )

            has_external_entry = any(
                self._path_is_under(
                    Path(str(entry.get("run_dir") or "")),
                    aoi_dir / "sources",
                )
                for entry in entries
            )
            # A canonical state row is authoritative even when its mask is
            # unavailable.  Only an entirely legacy payload can use the old
            # tracking/flat-mask fallback.
            if not masks and not frame_states:
                masks = self._legacy_tracking_masks(
                    entries,
                    int(frame_index),
                    fallback_path=None if has_external_entry else aoi_dir / "masks.parquet",
                )
                frame_states.extend(
                    MappingFrameStateView(
                        aoi_id=mask.aoi_id,
                        overlay_state="AVAILABLE",
                        reason="legacy_tracking_fallback",
                        mask_available=True,
                        mask_source="legacy_tracking",
                    )
                    for mask in masks
                )

            primary_entry = (
                matching_entries[0]
                if matching_entries
                else base_entry
                or (entries[0] if entries else None)
            )
            primary_run_id = str(primary_entry.get("run_id") or "") if primary_entry else ""
            source_provenance = self._mapping_entry_source_provenance(primary_entry)
            return MappingFrameDataView(
                project_id=str(project_id),
                recording_id=str(recording_id),
                mapping_run_id=primary_run_id,
                frame_index=int(frame_index),
                masks=tuple(masks),
                frame_states=tuple(frame_states),
                annotations=tuple(annotations),
                aoi_summaries=tuple(summaries),
                run_statistics=run_statistics,
                **source_provenance,
            )
        except HeadGazeError as e:
            raise map_v01_error(e) from e
        except (OSError, ValueError, RuntimeError) as e:
            raise UserError(
                code="REVIEW_MAPPING_FRAME_LOAD_FAILED",
                title=QCoreApplication.translate("MappingFrameDataMixin", "Mapping overlay unavailable"),
                message=str(e),
                retryable=True,
            ) from e

    def get_mapping_frame_data_range(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_ids: tuple[str, ...],
        frame_start: int,
        frame_end: int,
    ) -> tuple[MappingFrameDataView, ...]:
        """Read one bounded compatibility mapping range in one worker call.

        The range is assembled behind one port boundary so Review can warm an
        active fixation without submitting one task per decoded video frame.
        Each DTO still uses the existing source-pinned single-frame reader,
        preserving its lineage and frame/source identity checks.
        """
        start = max(0, int(frame_start))
        end = min(max(start, int(frame_end)), start + 511)
        return tuple(
            self.get_mapping_frame_data(
                project_id,
                recording_id,
                tuple(mapping_run_ids or ()),
                frame_index,
            )
            for frame_index in range(start, end + 1)
        )

    def get_mapping_frame_data_for_version(
        self,
        project_id: str,
        recording_id: str,
        version_id: str,
        frame_index: int,
    ) -> MappingFrameDataView:
        """Render one frame from the versioned effective Review snapshot."""
        if self._review_revisions is None:
            raise UserError(
                code="REVIEW_VERSIONED_FRAME_UNAVAILABLE",
                title=QCoreApplication.translate("MappingFrameDataMixin", "Versioned Review overlay unavailable"),
                message=QCoreApplication.translate("MappingFrameDataMixin", "The versioned Review service is not available in this engine."),
                retryable=False,
            )
        try:
            version = self._engine.get_mapping_version(
                project_id, recording_id, version_id
            )
            source = self._revision_source_for_version(project_id, recording_id, version)
            if source is None:
                raise ReviewRevisionValidationError(
                    QCoreApplication.translate("MappingFrameDataMixin", "the selected mapping version has no fixation/matching source")
                )
            snapshot = self._review_revisions.get_effective_snapshot(
                source, version_id=version_id
            )
            masks = self._revision_frame_masks(
                project_id, recording_id, version_id, int(frame_index), source=source
            ) or []
            fixations = self._review_revisions.get_fixations(
                source, version_id=version_id
            )
            annotations: list[MappingAnnotationView] = []
            for fixation_index, fixation in enumerate(fixations):
                frame = int(frame_index)
                if not fixation.start_frame <= frame <= fixation.end_frame:
                    continue
                assignment = next(
                    (
                        item
                        for item in fixation.assignments
                        if item.frame_index == frame
                    ),
                    None,
                )
                if assignment is None:
                    # Legacy matching stores PNGs only for representative
                    # frames.  The fixation still has one final semantic/AOI
                    # result, so carry that metadata across the fixation for
                    # the Review annotation while keeping masks frame-scoped.
                    assignment = next(
                        (
                            item
                            for item in fixation.assignments
                            if item.aoi_id or item.semantic_label
                        ),
                        None,
                    )
                annotations.append(
                    MappingAnnotationView(
                        fixation_index=fixation_index,
                        frame_start=fixation.start_frame,
                        frame_end=fixation.end_frame,
                        x_px=float(fixation.x_px) if fixation.x_px is not None else None,
                        y_px=float(fixation.y_px) if fixation.y_px is not None else None,
                        semantic_label=(
                            assignment.semantic_label if assignment is not None else None
                        ),
                        aoi_id=(assignment.aoi_id if assignment is not None else None),
                        aoi_status=self._fixation_annotation_status(
                            fixation,
                            assignment,
                        ),
                        fixation_id=fixation.fixation_id,
                        match_confidence=fixation.automatic_confidence,
                        match_reason=fixation.automatic_reason,
                    )
                )
            summaries, run_statistics = self._source_mapping_review_data(source)
            if not summaries:
                # Versioned synthetic fixtures and tracking-only sources may
                # not have a CSV summary.  Preserve their effective assignment
                # fallback instead of hiding a valid AOI card.
                grouped: dict[str, list[object]] = {}
                for assignment in snapshot.assignments:
                    if assignment.aoi_id:
                        grouped.setdefault(assignment.aoi_id, []).append(assignment)
                summaries = tuple(
                    AoiMappingSummaryView(
                        aoi_id=aoi_id,
                        aoi_name=aoi_id,
                        matched_count=len(
                            {
                                item.fixation_id or f"{item.object_id}:{item.frame_index}"
                                for item in assignments
                            }
                        ),
                        frame_start=min(item.frame_index for item in assignments),
                        frame_end=max(item.frame_index for item in assignments),
                    )
                    for aoi_id, assignments in sorted(grouped.items())
                    if assignments
                )
            source_provenance = {
                "analysis_source_id": str(
                    getattr(source, "analysis_source_id", "original_scene")
                    or "original_scene"
                ).strip()
                or "original_scene",
                "analysis_source_kind": str(
                    getattr(source, "analysis_source_kind", "original_scene")
                    or "original_scene"
                ).strip()
                or "original_scene",
                "source_video_sha256": str(
                    getattr(source, "video_sha256", "") or ""
                ).strip()
                or None,
                "transfer_run_id": str(
                    getattr(source, "transfer_run_id", "") or ""
                ).strip()
                or None,
                "alignment_id": str(
                    getattr(source, "alignment_id", "") or ""
                ).strip()
                or None,
                "event_projection_id": str(
                    getattr(source, "event_projection_id", "") or ""
                ).strip()
                or None,
                "source_manifest_sha256": str(
                    getattr(source, "source_manifest_sha256", "") or ""
                ).strip()
                or None,
            }
            return MappingFrameDataView(
                project_id=str(project_id),
                recording_id=str(recording_id),
                mapping_run_id=version.mapping_run_id,
                frame_index=int(frame_index),
                masks=tuple(masks),
                annotations=tuple(annotations),
                aoi_summaries=summaries,
                version_id=version.version_id,
                run_statistics=run_statistics,
                **source_provenance,
            )
        except UserError:
            raise
        except HeadGazeError as error:
            raise map_v01_error(error) from error
        except (ReviewRevisionValidationError, OSError, TypeError, ValueError) as error:
            raise UserError(
                code="REVIEW_VERSIONED_FRAME_LOAD_FAILED",
                title=QCoreApplication.translate("MappingFrameDataMixin", "Versioned mapping overlay unavailable"),
                message=str(error),
                retryable=True,
            ) from error

    def get_mapping_frame_data_for_version_range(
        self,
        project_id: str,
        recording_id: str,
        version_id: str,
        frame_start: int,
        frame_end: int,
    ) -> tuple[MappingFrameDataView, ...]:
        """Read one bounded immutable-version mapping range in one call.

        Resolve the immutable version, effective fixation snapshot and mapping
        summaries once.  Only the frame-local mask artifact is queried per
        frame; repeatedly rebuilding the full fixation snapshot here was the
        main source of playback starvation in the former one-frame loop.
        """
        if self._review_revisions is None:
            raise UserError(
                code="REVIEW_VERSIONED_FRAME_UNAVAILABLE",
                title=QCoreApplication.translate("MappingFrameDataMixin", "Versioned Review overlay unavailable"),
                message=QCoreApplication.translate("MappingFrameDataMixin", "The versioned Review service is not available in this engine."),
                retryable=False,
            )
        start = max(0, int(frame_start))
        end = min(max(start, int(frame_end)), start + 511)
        try:
            version = self._engine.get_mapping_version(
                project_id, recording_id, version_id
            )
            source = self._revision_source_for_version(project_id, recording_id, version)
            if source is None:
                raise ReviewRevisionValidationError(
                    QCoreApplication.translate("MappingFrameDataMixin", "the selected mapping version has no fixation/matching source")
                )
            snapshot = self._review_revisions.get_effective_snapshot(
                source, version_id=version_id
            )
            fixations = tuple(
                self._review_revisions.get_fixations(source, version_id=version_id)
            )
            range_fixations = [
                (idx, fix)
                for idx, fix in enumerate(fixations)
                if fix.end_frame >= start and fix.start_frame <= end
            ]
            summaries, run_statistics = self._source_mapping_review_data(source)
            if not summaries:
                grouped: dict[str, list[object]] = {}
                for assignment in snapshot.assignments:
                    if assignment.aoi_id:
                        grouped.setdefault(assignment.aoi_id, []).append(assignment)
                summaries = tuple(
                    AoiMappingSummaryView(
                        aoi_id=aoi_id,
                        aoi_name=aoi_id,
                        matched_count=len(
                            {
                                item.fixation_id or f"{item.object_id}:{item.frame_index}"
                                for item in assignments
                            }
                        ),
                        frame_start=min(item.frame_index for item in assignments),
                        frame_end=max(item.frame_index for item in assignments),
                    )
                    for aoi_id, assignments in sorted(grouped.items())
                    if assignments
                )
            source_provenance = {
                "analysis_source_id": str(
                    getattr(source, "analysis_source_id", "original_scene")
                    or "original_scene"
                ).strip()
                or "original_scene",
                "analysis_source_kind": str(
                    getattr(source, "analysis_source_kind", "original_scene")
                    or "original_scene"
                ).strip()
                or "original_scene",
                "source_video_sha256": str(
                    getattr(source, "video_sha256", "") or ""
                ).strip()
                or None,
                "transfer_run_id": str(
                    getattr(source, "transfer_run_id", "") or ""
                ).strip()
                or None,
                "alignment_id": str(
                    getattr(source, "alignment_id", "") or ""
                ).strip()
                or None,
                "event_projection_id": str(
                    getattr(source, "event_projection_id", "") or ""
                ).strip()
                or None,
                "source_manifest_sha256": str(
                    getattr(source, "source_manifest_sha256", "") or ""
                ).strip()
                or None,
            }

            def build_frame(frame_index: int) -> MappingFrameDataView:
                masks = self._revision_frame_masks(
                    project_id, recording_id, version_id, int(frame_index), source=source
                ) or []
                annotations: list[MappingAnnotationView] = []
                for fixation_index, fixation in range_fixations:
                    frame = int(frame_index)
                    if not fixation.start_frame <= frame <= fixation.end_frame:
                        continue
                    assignment = next(
                        (
                            item
                            for item in fixation.assignments
                            if item.frame_index == frame
                        ),
                        None,
                    )
                    if assignment is None:
                        assignment = next(
                            (
                                item
                                for item in fixation.assignments
                                if item.aoi_id or item.semantic_label
                            ),
                            None,
                        )
                    annotations.append(
                        MappingAnnotationView(
                            fixation_index=fixation_index,
                            frame_start=fixation.start_frame,
                            frame_end=fixation.end_frame,
                            x_px=float(fixation.x_px) if fixation.x_px is not None else None,
                            y_px=float(fixation.y_px) if fixation.y_px is not None else None,
                            semantic_label=(
                                assignment.semantic_label if assignment is not None else None
                            ),
                            aoi_id=(assignment.aoi_id if assignment is not None else None),
                            aoi_status=self._fixation_annotation_status(
                                fixation,
                                assignment,
                            ),
                            fixation_id=fixation.fixation_id,
                            match_confidence=fixation.automatic_confidence,
                            match_reason=fixation.automatic_reason,
                        )
                    )
                return MappingFrameDataView(
                    project_id=str(project_id),
                    recording_id=str(recording_id),
                    mapping_run_id=version.mapping_run_id,
                    frame_index=int(frame_index),
                    masks=tuple(masks),
                    annotations=tuple(annotations),
                    aoi_summaries=summaries,
                    version_id=version.version_id,
                    run_statistics=run_statistics,
                    **source_provenance,
                )

            return tuple(build_frame(frame_index) for frame_index in range(start, end + 1))
        except UserError:
            raise
        except HeadGazeError as error:
            raise map_v01_error(error) from error
        except (ReviewRevisionValidationError, OSError, TypeError, ValueError) as error:
            raise UserError(
                code="REVIEW_VERSIONED_FRAME_LOAD_FAILED",
                title=QCoreApplication.translate("MappingFrameDataMixin", "Versioned mapping overlay unavailable"),
                message=str(error),
                retryable=True,
            ) from error
