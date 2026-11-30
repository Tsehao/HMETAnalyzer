"""Dataset preview reads and paged Parquet windows.

Methods are moved verbatim from StatisticsService (statistics_service.py)."""

from __future__ import annotations
from pathlib import Path
from typing import Any, Optional, Sequence
import pyarrow.parquet as pq
from headgaze_v01.api.errors import ErrorCode, HeadGazeError
from headgaze_v01.application.dataset_compiler import DatasetCompiler
from headgaze_v01.application.statistics_models import StatisticsDatasetPreviewPage
from headgaze_v01.application.statistics_projection import REPRESENTATION_RECORDING_WIDE, build_recording_wide_projection
from headgaze_v01.application.statistics_parts._shared import (
    METRIC_REGISTRY,
)


class DatasetPreviewMixin:
    def get_dataset_preview(
        self,
        project_id: str,
        dataset_id: str,
        *,
        offset: int = 0,
        limit: int = 100,
        columns: Optional[tuple[str, ...]] = None,
        representation: str = "",
    ) -> StatisticsDatasetPreviewPage:
        """Read a bounded page from an immutable dataset artifact.

        This is an application service operation rather than a GUI file
        access path.  New Page9 compiler datasets are previewed from the
        canonical one-row-per-cell artifact; v2 manifests continue to read
        the historical Long artifact (and older manifests fall back to
        ``observations.parquet``).

        ``representation="recording_wide"`` returns the legacy recording-level
        projection. Page9's ``analysis_ready`` and ``aoi_analysis_ready``
        requests read canonical cell rows and echo the actual grain saved in
        the immutable recipe; a stale UI choice cannot reshape that dataset.
        The empty default preserves the historical artifact preview.
        """

        if offset < 0:
            raise HeadGazeError(ErrorCode.INVALID_ARGUMENT, "Preview offset must be non-negative.")
        if limit < 1 or limit > 1000:
            raise HeadGazeError(ErrorCode.INVALID_ARGUMENT, "Preview limit must be between 1 and 1000.")
        dataset = self.store.load_dataset(project_id, dataset_id)
        requested_representation = str(representation or "").strip().lower()
        if requested_representation in {"rtgct", "figure", "figure_only"}:
            graphs = self._read_rtgct_graph_specs(dataset)
            return StatisticsDatasetPreviewPage(
                dataset_id=dataset.dataset_id,
                columns=(),
                rows=(),
                offset=0,
                limit=limit,
                total_rows=0,
                artifact="figure_specs",
                representation="rtgct",
                figure_specs=tuple(graphs),
                figure_message=(
                    "No valid AOI fixation data"
                    if not graphs
                    else str(graphs[0].get("empty_message") or "")
                ),
            )
        if requested_representation == REPRESENTATION_RECORDING_WIDE:
            return self._recording_wide_preview_page(dataset, offset=offset, limit=limit)
        actual_representation = ""
        if requested_representation in {"analysis_ready", "aoi_analysis_ready"}:
            recipe = self.store.load_recipe_for_project(
                project_id,
                dataset.recipe_id,
                dataset.recipe_revision_id,
            )
            actual_representation = (
                "aoi_analysis_ready"
                if self._recipe_has_aoi_dimension(recipe)
                else "analysis_ready"
            )
        cell_path = Path(dataset.analysis_cell_path) if dataset.analysis_cell_path else None
        if cell_path is not None and cell_path.exists():
            path = cell_path
            artifact = "analysis_cell"
        else:
            long_path = Path(dataset.analysis_long_path) if dataset.analysis_long_path else None
            if long_path is not None and long_path.exists():
                path = long_path
                artifact = "analysis_long"
            else:
                path = Path(dataset.observations_path)
                artifact = "observations"
        if not path.exists():
            raise HeadGazeError(
                ErrorCode.STATISTICS_DATASET_NOT_FOUND,
                f"Dataset observations artifact is missing: {dataset_id}",
            )
        parquet_file = pq.ParquetFile(path)
        total_rows = int(parquet_file.metadata.num_rows)
        available_columns = tuple(parquet_file.schema_arrow.names)
        selected_columns = available_columns if columns is None else tuple(
            dict.fromkeys(str(item) for item in columns if str(item) in available_columns)
        )
        if columns is not None and not selected_columns:
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                "Preview columns do not match the materialized observations schema.",
            )
        rows = self._read_parquet_window(
            parquet_file,
            columns=selected_columns,
            offset=offset,
            limit=limit,
        )
        return StatisticsDatasetPreviewPage(
            dataset_id=dataset.dataset_id,
            columns=selected_columns,
            rows=tuple(rows),
            offset=offset,
            limit=limit,
            total_rows=total_rows,
            artifact=artifact,
            representation=actual_representation,
            figure_specs=tuple(self._read_rtgct_graph_specs(dataset)),
        )

    @classmethod
    def _read_parquet_window(
        cls,
        parquet_file: Any,
        *,
        columns: Sequence[str],
        offset: int,
        limit: int,
    ) -> list[dict[str, Any]]:
        """Materialise only the requested window of one Parquet artifact.

        ``pq.read_table(...).slice(...)`` decodes the entire file before
        slicing, so a page's cost followed the artifact size instead of the
        page size.  Iterating row-group batches keeps it proportional to the
        window plus one batch, and skipping batches that end before the window
        means an offset near the end does not decode the head either.
        """

        if limit <= 0:
            return []
        start = max(0, int(offset))
        stop = start + int(limit)
        output: list[dict[str, Any]] = []
        position = 0
        for batch in parquet_file.iter_batches(
            batch_size=cls.PREVIEW_BATCH_ROWS,
            columns=list(columns) or None,
        ):
            batch_rows = int(batch.num_rows)
            batch_start = position
            position = batch_start + batch_rows
            if position <= start:
                continue
            local_start = max(0, start - batch_start)
            local_stop = min(batch_rows, stop - batch_start)
            if local_stop <= local_start:
                continue
            output.extend(batch.to_pylist()[local_start:local_stop])
            if position >= stop:
                break
        return output

    def _recording_wide_preview_page(
        self,
        dataset: Any,
        *,
        offset: int,
        limit: int,
    ) -> StatisticsDatasetPreviewPage:
        """Preview the shared recording-wide projection of one dataset.

        The projection is derived from the immutable cell artifact and the
        dataset's own recipe revision, so the preview cannot describe a shape
        the export would not produce.
        """

        recipe = self.store.load_recipe_for_project(
            str(getattr(dataset, "project_id", "") or ""),
            str(getattr(dataset, "recipe_id", "") or ""),
            str(getattr(dataset, "recipe_revision_id", "") or ""),
        )
        descriptors = DatasetCompiler(METRIC_REGISTRY).selected_metrics(recipe.feature_ids)
        analysis_cell_path = (
            Path(dataset.analysis_cell_path)
            if getattr(dataset, "analysis_cell_path", None)
            else None
        )
        cell_path = Path(dataset.cell_summaries_path) if dataset.cell_summaries_path else None
        if analysis_cell_path is not None and analysis_cell_path.exists():
            source_rows = pq.read_table(analysis_cell_path).to_pylist()
        elif cell_path is not None and cell_path.exists():
            raw_rows = pq.read_table(cell_path).to_pylist()
            has_status_columns = bool(raw_rows) and any(
                f"{descriptor.metric_id}_status" in row
                for row in raw_rows
                for descriptor in descriptors
            )
            if has_status_columns or not self._dataset_is_canonical(dataset):
                source_rows = raw_rows
            else:
                cell_summaries = self._apply_validity_policy(raw_rows, recipe)
                source_rows = self.compiler.build_analysis_cell_rows(
                    dataset_id=dataset.dataset_id,
                    recipe_id=dataset.recipe_id,
                    recipe_revision_id=dataset.recipe_revision_id,
                    analysis_schema_hash=dataset.analysis_schema_hash,
                    feature_ids=recipe.feature_ids,
                    cell_summaries=cell_summaries,
                    factor_definitions=recipe.factor_definitions,
                    source_snapshots=recipe.source_snapshots,
                    validity_policy_id=recipe.validity_policy_id,
                    project_id=recipe.project_id,
                    dimensions=recipe.dimensions,
                )
        else:
            raise HeadGazeError(
                ErrorCode.STATISTICS_DATASET_NOT_FOUND,
                f"Dataset cell summaries artifact is missing: {dataset.dataset_id}",
            )
        if self._recipe_has_aoi_scope(recipe):
            source_rows = [
                row
                for row in source_rows
                if not self._is_unmapped_aoi(row) or self._is_structural_missing_cell(row)
            ]
        projection = build_recording_wide_projection(
            source_rows,
            factor_definitions=tuple(getattr(recipe, "factor_definitions", ()) or ()),
            metric_ids=tuple(descriptor.metric_id for descriptor in descriptors),
            metric_units={descriptor.metric_id: descriptor.unit for descriptor in descriptors},
            include_recording=self._recipe_includes_recording(recipe),
            include_session=self._recipe_includes_session(recipe),
            include_aoi=self._recipe_has_aoi_scope(recipe),
            selected_aoi_ids=tuple(getattr(recipe, "selected_aoi_ids", ()) or ()),
            aoi_display_names=self._load_aoi_display_names(
                str(getattr(dataset, "project_id", "") or "")
            ),
            offset=offset,
            limit=limit,
            recipe_sha256=str(getattr(recipe, "recipe_sha256", "") or ""),
        )
        return StatisticsDatasetPreviewPage(
            dataset_id=str(dataset.dataset_id),
            columns=tuple(projection.fieldnames()),
            rows=tuple(dict(row) for row in projection.rows),
            offset=projection.offset,
            limit=projection.limit,
            total_rows=projection.total_rows,
            artifact=REPRESENTATION_RECORDING_WIDE,
            representation=projection.representation,
            fingerprint=projection.fingerprint,
            has_more=projection.has_more,
            column_metadata=tuple(
                {
                    "code": column.code,
                    "label": column.label,
                    "kind": column.kind,
                    "metric_id": column.metric_id,
                    "unit": column.unit,
                    "condition_id": column.condition_id,
                    "factor_levels": [list(pair) for pair in column.factor_levels],
                    "aoi_id": column.aoi_id,
                }
                for column in projection.columns
            ),
        )
