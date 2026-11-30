"""Mapping annotations, summaries, weighted statistics and legacy tracking masks.

Methods are moved verbatim from review_adapter.py and mixed into
V01ReviewAdapter. This module must not import review_adapter."""

from __future__ import annotations

from pathlib import Path
from headgaze_v01 import HeadGazeEngine
from hmet_analyzer.application.dto.review import AoiMappingSummaryView, MappingAnnotationView, MappingRunStatisticsView, MappingMaskView


class MappingSummariesMixin:
    """Mapping annotations, summaries, weighted statistics and legacy tracking masks."""

    @classmethod
    def _mapping_annotation(
        cls,
        base_row: dict[str, object],
        matching_row: dict[str, object] | None = None,
        *,
        fallback_point: tuple[float, float] = (0.0, 0.0),
    ) -> MappingAnnotationView | None:
        row = matching_row or base_row
        fixation_index = cls._mapping_csv_int(base_row, "fixation_index")
        frame_start = cls._mapping_csv_int(base_row, "frame_start")
        frame_end = cls._mapping_csv_int(base_row, "frame_end")
        if fixation_index is None:
            fixation_index = cls._mapping_csv_int(row, "fixation_index")
        if frame_start is None:
            frame_start = cls._mapping_csv_int(row, "frame_start")
        if frame_end is None:
            frame_end = cls._mapping_csv_int(row, "frame_end")
        if fixation_index is None or frame_start is None:
            return None
        frame_end = max(frame_start, frame_end if frame_end is not None else frame_start)
        x_px = cls._mapping_csv_float(base_row, "mean_x", fallback_point[0])
        y_px = cls._mapping_csv_float(base_row, "mean_y", fallback_point[1])
        semantic_label = (
            cls._mapping_csv_text(row, "semantic_target_label")
            or cls._mapping_csv_text(base_row, "semantic_target_label")
            or cls._mapping_csv_text(base_row, "attribution_label")
        )
        observed_label = (
            cls._mapping_csv_text(row, "semantic_observed_label")
            or cls._mapping_csv_text(row, "visible_content_label")
            or cls._mapping_csv_text(base_row, "visible_content_label")
        )
        semantic_status = (
            cls._mapping_csv_text(row, "semantic_status")
            or cls._mapping_csv_text(base_row, "semantic_status")
        )
        semantic_confidence = cls._mapping_csv_float(row, "semantic_confidence")
        aoi_id = cls._mapping_csv_text(row, "aoi_id") or cls._mapping_csv_text(base_row, "aoi_id")
        aoi_name = cls._mapping_csv_text(row, "aoi_name")
        aoi_status = (
            cls._mapping_csv_text(row, "aoi_match_status")
            or cls._mapping_csv_text(base_row, "aoi_match_status")
        )
        return MappingAnnotationView(
            fixation_index=int(fixation_index),
            frame_start=int(frame_start),
            frame_end=int(frame_end),
            x_px=float(x_px if x_px is not None else fallback_point[0]),
            y_px=float(y_px if y_px is not None else fallback_point[1]),
            semantic_label=semantic_label or None,
            observed_label=observed_label or None,
            semantic_status=semantic_status or None,
            semantic_confidence=semantic_confidence,
            aoi_id=aoi_id or None,
            aoi_name=aoi_name or None,
            aoi_status=aoi_status or None,
            fixation_id=(
                cls._mapping_csv_text(row, "fixation_id")
                or cls._mapping_csv_text(row, "event_id")
                or cls._mapping_csv_text(base_row, "fixation_id")
                or cls._mapping_csv_text(base_row, "event_id")
                or None
            ),
            match_confidence=(
                cls._mapping_csv_float(row, "match_score")
                if cls._mapping_csv_float(row, "match_score") is not None
                else cls._mapping_csv_float(base_row, "match_score")
            ),
            match_reason=(
                cls._mapping_csv_text(row, "reason")
                or cls._mapping_csv_text(base_row, "reason")
                or cls._mapping_csv_text(base_row, "match_reason")
                or None
            ),
        )

    @classmethod
    def _mapping_summary(
        cls,
        entry: dict[str, object],
        rows: list[dict[str, object]],
    ) -> AoiMappingSummaryView | None:
        payload = entry.get("payload")
        payload = payload if isinstance(payload, dict) else {}
        aoi_id = str(payload.get("aoi_id") or "").strip()
        aoi_name = str(payload.get("aoi_name") or "").strip()
        if rows:
            aoi_id = aoi_id or cls._mapping_csv_text(rows[0], "aoi_id")
            aoi_name = aoi_name or cls._mapping_csv_text(rows[0], "aoi_name")
        if not aoi_id:
            return None
        statuses = [
            cls._mapping_csv_text(row, "aoi_match_status").upper()
            for row in rows
        ]
        semantic_statuses = [
            cls._mapping_csv_text(row, "semantic_status").upper()
            for row in rows
        ]
        frame_starts = [
            value
            for value in (cls._mapping_csv_int(row, "frame_start") for row in rows)
            if value is not None
        ]
        frame_ends = [
            value
            for value in (cls._mapping_csv_int(row, "frame_end") for row in rows)
            if value is not None
        ]
        return AoiMappingSummaryView(
            aoi_id=aoi_id,
            aoi_name=aoi_name or aoi_id,
            matched_count=sum(status in {"MATCHED", "MATCHED_LOW"} for status in statuses),
            ambiguous_count=sum(status == "AMBIGUOUS" for status in statuses),
            unmatched_count=sum(
                status in {"NOT_MATCHED", "UNMATCHED", "UNMAPPED", "UNAVAILABLE"}
                for status in statuses
            ),
            semantic_ok_count=sum(status in {"OK", "CONFIRMED"} for status in semantic_statuses),
            frame_start=min(frame_starts) if frame_starts else None,
            frame_end=max(frame_ends) if frame_ends else None,
        )

    def _weighted_v3_mapping_summaries(
        self,
        entry: dict[str, object],
        rows: list[dict[str, object]],
        project_id: str,
    ) -> tuple[AoiMappingSummaryView, ...]:
        """Project one V3 all-AOI match table into per-library AOI summaries."""
        by_aoi: dict[str, list[dict[str, object]]] = {}
        for row in rows:
            aoi_id = self._mapping_csv_text(row, "aoi_id")
            if aoi_id:
                by_aoi.setdefault(aoi_id, []).append(row)

        names: dict[str, str] = {}
        list_aois = getattr(self._engine, "list_aois", None)
        if callable(list_aois):
            try:
                for item in list_aois(project_id):
                    aoi_id = str(getattr(item, "aoi_id", "") or "").strip()
                    if aoi_id:
                        names[aoi_id] = str(
                            getattr(item, "display_name", None)
                            or getattr(item, "name", None)
                            or aoi_id
                        ).strip()
            except (AttributeError, TypeError, ValueError):
                pass
        for aoi_id, aoi_rows in by_aoi.items():
            if aoi_id not in names:
                names[aoi_id] = next(
                    (
                        self._mapping_csv_text(row, "aoi_name")
                        for row in aoi_rows
                        if self._mapping_csv_text(row, "aoi_name")
                    ),
                    aoi_id,
                )

        result: list[AoiMappingSummaryView] = []
        for aoi_id in sorted(names):
            aoi_rows = by_aoi.get(aoi_id, [])
            statuses = [
                self._mapping_csv_text(row, "aoi_match_status").upper()
                for row in aoi_rows
            ]
            semantic_statuses = [
                self._mapping_csv_text(row, "semantic_status").upper()
                for row in aoi_rows
            ]
            starts = [
                value
                for value in (self._mapping_csv_int(row, "frame_start") for row in aoi_rows)
                if value is not None
            ]
            ends = [
                value
                for value in (self._mapping_csv_int(row, "frame_end") for row in aoi_rows)
                if value is not None
            ]
            result.append(
                AoiMappingSummaryView(
                    aoi_id=aoi_id,
                    aoi_name=names[aoi_id] or aoi_id,
                    matched_count=sum(status in {"MATCHED", "MATCHED_LOW"} for status in statuses),
                    ambiguous_count=sum(status == "AMBIGUOUS" for status in statuses),
                    unmatched_count=sum(
                        status in {"NOT_MATCHED", "UNMATCHED", "UNMAPPED", "UNAVAILABLE"}
                        for status in statuses
                    ),
                    semantic_ok_count=sum(
                        status in {"OK", "CONFIRMED"} for status in semantic_statuses
                    ),
                    frame_start=min(starts) if starts else None,
                    frame_end=max(ends) if ends else None,
                )
            )
        return tuple(result)

    @classmethod
    def _weighted_v3_mapping_statistics(
        cls,
        rows: list[dict[str, object]],
    ) -> MappingRunStatisticsView | None:
        """Summarize one V3 fixation table without assigning counts to an AOI."""
        if not rows:
            return None
        by_fixation: dict[str, dict[str, object]] = {}
        for index, row in enumerate(rows):
            fixation_key = (
                cls._mapping_csv_text(row, "fixation_id")
                or cls._mapping_csv_text(row, "fixation_index")
                or f"row:{index}"
            )
            by_fixation.setdefault(fixation_key, row)
        statuses = [
            cls._mapping_csv_text(row, "aoi_match_status").upper()
            for row in by_fixation.values()
        ]
        return MappingRunStatisticsView(
            fixation_count=len(by_fixation),
            matched_count=sum(status in {"MATCHED", "MATCHED_LOW"} for status in statuses),
            ambiguous_count=sum(status == "AMBIGUOUS" for status in statuses),
            unmatched_count=sum(
                status in {"NOT_MATCHED", "UNMATCHED", "UNMAPPED", "UNAVAILABLE"}
                for status in statuses
            ),
        )

    def _source_mapping_review_data(
        self,
        source,
    ) -> tuple[tuple[AoiMappingSummaryView, ...], MappingRunStatisticsView | None]:
        """Read truthful status counts for a versioned legacy source.

        The effective Review snapshot intentionally stores only actionable
        assignment rows.  That is enough for editing, but it would turn the
        original matching run's AMBIGUOUS/NOT_MATCHED rows into zeroes in the
        operation card.  Keep the source run's summary metadata visible while
        the versioned masks/assignments remain governed by the immutable
        snapshot.
        """
        cache_key = (
            str(source.project_id),
            str(source.recording_id),
            tuple(str(r) for r in getattr(source, "matching_run_ids", ()) or ()),
            str(getattr(source, "mapping_run_id", "") or ""),
            str(getattr(source, "snapshot_hash", "") or getattr(source, "source_bundle_hash", "") or ""),
            str(getattr(source, "mapping_artifact_index_sha256", "") or ""),
        )
        if hasattr(self, "_source_review_data_cache") and cache_key in self._source_review_data_cache:
            return self._source_review_data_cache[cache_key]

        aoi_dir = self._engine.recording_path(
            source.project_id,
            source.recording_id,
        ) / "derived" / "aoi"
        entries = self._mapping_artifact_entries(
            aoi_dir,
            tuple(source.matching_run_ids),
        )
        latest_by_aoi: dict[str, tuple[dict[str, object], list[dict[str, object]] | None]] = {}
        summaries: list[AoiMappingSummaryView] = []
        run_statistics: MappingRunStatisticsView | None = None
        for entry in sorted(
            entries,
            key=lambda item: (
                str(item.get("created_at") or ""),
                int(item.get("priority", 0)),
            ),
            reverse=True,
        ):
            kind = str(entry.get("kind") or "")
            if kind not in ("aoi_matching", "weighted_evidence_fusion"):
                continue
            if kind == "weighted_evidence_fusion":
                payload = entry.get("payload")
                payload = payload if isinstance(payload, dict) else {}
                pipeline_name = str(payload.get("pipeline") or "")
                if pipeline_name in {"composite_aoi_mapping", "aoi_composite_v1"}:
                    labels_csv = Path(str(entry["run_dir"])) / "fixation_aoi_labels.csv"
                    rows = self._read_mapping_csv(labels_csv) if labels_csv.is_file() else []
                    for r in rows:
                        if "primary_aoi_id" in r and "aoi_id" not in r:
                            r["aoi_id"] = r["primary_aoi_id"]
                        if "assignment_status" in r and "aoi_match_status" not in r:
                            r["aoi_match_status"] = r["assignment_status"]
                else:
                    rows = self._read_v3_indexed_csv(
                        Path(str(entry["run_dir"])),
                        "fixation_aoi_matches.csv",
                        expected_run_id=str(entry.get("run_id") or source.mapping_run_id),
                    )
                if run_statistics is None:
                    run_statistics = self._weighted_v3_mapping_statistics(rows)
                summaries.extend(
                    self._weighted_v3_mapping_summaries(
                        entry,
                        rows,
                        source.project_id,
                    )
                )
            else:
                payload = entry.get("payload")
                payload = payload if isinstance(payload, dict) else {}
                aoi_id = str(payload.get("aoi_id") or "").strip()
                if not aoi_id:
                    rows = self._read_mapping_csv(
                        Path(str(entry["run_dir"])) / "fixation_aoi_matches.csv"
                    )
                    if rows:
                        aoi_id = self._mapping_csv_text(rows[0], "aoi_id")
                if aoi_id and aoi_id not in latest_by_aoi:
                    latest_by_aoi[aoi_id] = (entry, None)

        for entry, preloaded_rows in latest_by_aoi.values():
            if preloaded_rows is not None:
                rows = preloaded_rows
            else:
                run_dir = Path(str(entry["run_dir"]))
                rows = self._read_mapping_csv(run_dir / "fixation_aoi_matches.csv")
                if not rows:
                    payload = entry.get("payload")
                    payload = payload if isinstance(payload, dict) else {}
                    raw = payload.get("matches_csv_path")
                    if raw:
                        rows = self._read_mapping_csv(Path(str(raw)))
            summary = self._mapping_summary(entry, rows)
            if summary is not None:
                summaries.append(summary)
        result = (tuple(sorted(summaries, key=lambda item: item.aoi_id)), run_statistics)
        if not hasattr(self, "_source_review_data_cache"):
            self._source_review_data_cache = {}
        self._source_review_data_cache[cache_key] = result
        return result

    @classmethod
    def _legacy_tracking_masks(
        cls,
        entries: list[dict[str, object]],
        frame_index: int,
        fallback_path: Path | None = None,
    ) -> list[MappingMaskView]:
        paths: list[Path] = []
        for entry in entries:
            if entry.get("kind") != "tracking":
                continue
            paths.append(Path(str(entry["run_dir"])) / "masks.parquet")
        if fallback_path is not None:
            paths.append(fallback_path)

        for path in paths:
            if not path.is_file():
                continue
            try:
                mask_rows = HeadGazeEngine.read_review_mapping_frame_masks(path, int(frame_index))
            except (OSError, ValueError, RuntimeError):
                continue
            masks: list[MappingMaskView] = []
            for row in mask_rows:
                if not bool(row.get("is_active", True)):
                    continue
                aoi_id = str(row.get("aoi_id") or "").strip()
                rle = str(row.get("rle_counts") or "").strip()
                width = int(row.get("mask_width") or 0)
                height = int(row.get("mask_height") or 0)
                if not aoi_id or not rle or width <= 0 or height <= 0:
                    continue
                masks.append(
                    MappingMaskView(
                        aoi_id=aoi_id,
                        mask_rle=rle,
                        mask_width=width,
                        mask_height=height,
                        label=None,
                        color_hex="#3B82F6",
                    )
                )
            if masks:
                return masks
        return []

    @staticmethod
    def _path_is_under(path: Path, root: Path) -> bool:
        """Return whether a discovered artifact path belongs to one root."""
        try:
            path.resolve().relative_to(root.resolve())
        except (OSError, ValueError):
            return False
        return True
