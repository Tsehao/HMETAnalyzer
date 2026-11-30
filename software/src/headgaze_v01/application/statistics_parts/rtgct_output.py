"""RTGCT graph specification reads and RTGCT bundle writing.

Methods are moved verbatim from StatisticsService (statistics_service.py)."""

from __future__ import annotations
from collections.abc import Mapping
import csv
import json
from pathlib import Path
import re
from typing import Any
from headgaze_v01.api.errors import ErrorCode, HeadGazeError
from headgaze_v01.application.dataset_compiler import DatasetCompiler
from headgaze_v01.application.statistics_models import StatisticsDataset, StatisticsDatasetRecipe
from headgaze_v01.application.statistics_rtgct import GRAPH_SCHEMA_VERSION as RTGCT_GRAPH_SCHEMA_VERSION
from headgaze_v01.infrastructure.path_policy import ensure_path_budget


class RtgctOutputMixin:
    def _read_rtgct_graph_specs(self, dataset: StatisticsDataset) -> list[dict[str, Any]]:
        path_value = getattr(dataset, "figure_specs_path", None)
        if not path_value:
            return []
        path = Path(path_value)
        if not path.is_file():
            raise HeadGazeError(
                ErrorCode.STATISTICS_DATASET_NOT_FOUND,
                f"Immutable RTGCT graph sidecar is missing for dataset {dataset.dataset_id}.",
            )
        expected = str(dataset.artifact_checksums.get(path.name) or "")
        if expected and self._sha256_file(path) != expected:
            raise HeadGazeError(
                ErrorCode.STATISTICS_DATASET_NOT_FOUND,
                f"Immutable RTGCT graph sidecar checksum failed for dataset {dataset.dataset_id}.",
            )
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, TypeError, ValueError) as error:
            raise HeadGazeError(
                ErrorCode.STATISTICS_DATASET_NOT_FOUND,
                f"RTGCT graph sidecar cannot be read for dataset {dataset.dataset_id}: {error}",
            ) from error
        if not isinstance(payload, Mapping) or not isinstance(payload.get("graphs"), list):
            raise HeadGazeError(
                ErrorCode.STATISTICS_DATASET_NOT_FOUND,
                f"RTGCT graph sidecar has an invalid schema for dataset {dataset.dataset_id}.",
            )
        return [dict(item) for item in payload["graphs"] if isinstance(item, Mapping)]

    def _write_rtgct_bundle(
        self,
        *,
        dataset: StatisticsDataset,
        recipe: StatisticsDatasetRecipe,
        target_directory: Path,
        cancellation: Any = None,
    ) -> dict[str, str]:
        """Write graph specs, tidy node/edge rows, images, and their ID map."""

        if not self._recipe_selects_rtgct(recipe):
            raise HeadGazeError(
                ErrorCode.STATISTICS_EXPORT_FAILED,
                "This immutable dataset does not include RTGCT; rebuild the recipe with Radial Transition Graph selected.",
            )
        graph_specs = self._read_rtgct_graph_specs(dataset)
        if not graph_specs:
            raise HeadGazeError(
                ErrorCode.STATISTICS_EXPORT_FAILED,
                "The selected RTGCT dataset has no immutable figure specifications to export.",
            )
        try:
            from headgaze_v01.application.statistics_rtgct_renderer import render_rtgct_bytes
        except Exception as error:  # pragma: no cover - environment-specific optional dependency
            raise HeadGazeError(
                ErrorCode.STATISTICS_EXPORT_FAILED,
                f"RTGCT image export requires Matplotlib: {error}",
            ) from error

        target_directory = Path(target_directory)
        rows_path = target_directory / "rtgct_data.csv"
        specs_path = target_directory / "figure_specs.json"
        manifest_path = target_directory / "rtgct_manifest.json"
        fixed_prefix = (
            "schema_version", "dataset_id", "recipe_id", "recipe_revision_id",
            "metric_id", "metric_version", "graph_id",
            "participant_id", "session_id", "recording_id", "condition_id",
        )
        fixed_suffix = (
            "row_type", "factor_conditions_json", "source_lineage_json",
            "aoi", "aoi_id", "aoi_label",
            "aoi_color", "dwell_time_ms", "dwell_time_status", "dwell_fraction",
            "dwell_fraction_status", "fixation_count", "fixation_count_status",
            "from_aoi", "to_aoi", "transition_count", "transition_count_status",
            "transition_probability", "transition_probability_status", "status",
            "empty_message",
        )
        # Factor display names are user controlled.  Seed the compiler's
        # established name allocator with the full fixed schema so a factor
        # named (for example) "graph_id" cannot overwrite that identity.
        used_factor_columns = set(fixed_prefix + fixed_suffix)
        factor_columns = tuple(
            (DatasetCompiler.factor_column_name(factor, used_factor_columns), factor)
            for factor in recipe.factor_definitions
        )
        fields = fixed_prefix + tuple(column for column, _factor in factor_columns) + fixed_suffix
        planned_images = []
        for graph in graph_specs:
            graph_id = str(graph.get("graph_id") or "")
            if not re.fullmatch(r"rtgct_[A-Za-z0-9_-]+", graph_id):
                raise HeadGazeError(
                    ErrorCode.STATISTICS_EXPORT_FAILED,
                    "RTGCT graph ID is not a safe image filename.",
                )
            planned_images.extend(
                target_directory / f"{graph_id}.{image_format}"
                for image_format in ("png", "svg")
            )
        ensure_path_budget(
            (target_directory, rows_path, specs_path, manifest_path, *planned_images),
            operation="export RTGCT figure bundle",
        )
        tidy_rows: list[dict[str, Any]] = []
        graph_files: list[dict[str, Any]] = []
        target_directory.mkdir(parents=True, exist_ok=False)
        if cancellation is not None and cancellation.is_cancel_requested():
            raise HeadGazeError(ErrorCode.STATISTICS_CANCELLED, "Statistics export was cancelled.")
        specs_path.write_text(
            json.dumps(graph_specs, indent=2, ensure_ascii=False, allow_nan=False),
            encoding="utf-8",
        )

        for graph in graph_specs:
            if cancellation is not None and cancellation.is_cancel_requested():
                raise HeadGazeError(ErrorCode.STATISTICS_CANCELLED, "Statistics export was cancelled.")
            graph_id = str(graph.get("graph_id") or "")
            if not re.fullmatch(r"rtgct_[A-Za-z0-9_-]+", graph_id):
                raise HeadGazeError(
                    ErrorCode.STATISTICS_EXPORT_FAILED,
                    "RTGCT graph ID is not a safe image filename.",
                )
            grouping = graph.get("grouping") if isinstance(graph.get("grouping"), Mapping) else {}
            base = {
                "schema_version": RTGCT_GRAPH_SCHEMA_VERSION,
                "dataset_id": dataset.dataset_id,
                "recipe_id": recipe.recipe_id,
                "recipe_revision_id": recipe.revision_id,
                "metric_id": graph.get("metric_id"),
                "metric_version": graph.get("metric_version"),
                "graph_id": graph_id,
                "participant_id": grouping.get("participant_id"),
                "session_id": grouping.get("session_id"),
                "recording_id": grouping.get("recording_id"),
                "condition_id": grouping.get("condition_id") or grouping.get("epoch_label_id"),
                "factor_conditions_json": json.dumps(
                    graph.get("factor_conditions") or {}, ensure_ascii=False, sort_keys=True
                ),
                "source_lineage_json": json.dumps(
                    graph.get("source_lineage") or {}, ensure_ascii=False, sort_keys=True
                ),
                "empty_message": graph.get("empty_message"),
            }
            factor_conditions = graph.get("factor_conditions") or {}
            for column, factor in factor_columns:
                raw_value = factor_conditions.get(f"factor_{factor.factor_id}")
                base[column] = DatasetCompiler._factor_level_value(factor, raw_value)
            for node in tuple(graph.get("nodes") or ()):
                if not isinstance(node, Mapping):
                    continue
                dwell = node.get("dwell_time_ms") if isinstance(node.get("dwell_time_ms"), Mapping) else {}
                fraction = node.get("dwell_fraction") if isinstance(node.get("dwell_fraction"), Mapping) else {}
                fixation = node.get("fixation_count") if isinstance(node.get("fixation_count"), Mapping) else {}
                tidy_rows.append({
                    **base,
                    "row_type": "node",
                    "aoi": node.get("label") or node.get("aoi") or node.get("aoi_id"),
                    "aoi_id": node.get("aoi_id") or node.get("aoi"),
                    "aoi_label": node.get("label"),
                    "aoi_color": node.get("color"),
                    "dwell_time_ms": dwell.get("value"),
                    "dwell_time_status": dwell.get("status"),
                    "dwell_fraction": fraction.get("value"),
                    "dwell_fraction_status": fraction.get("status"),
                    "fixation_count": fixation.get("value"),
                    "fixation_count_status": fixation.get("status"),
                    "status": node.get("status"),
                })
            for edge in tuple(graph.get("edges") or ()):
                if not isinstance(edge, Mapping):
                    continue
                transition_count = edge.get("transition_count") if isinstance(edge.get("transition_count"), Mapping) else {}
                transition_probability = edge.get("transition_probability") if isinstance(edge.get("transition_probability"), Mapping) else {}
                tidy_rows.append({
                    **base,
                    "row_type": "edge",
                    "from_aoi": edge.get("from_aoi"),
                    "to_aoi": edge.get("to_aoi"),
                    "transition_count": transition_count.get("value"),
                    "transition_count_status": transition_count.get("status"),
                    "transition_probability": transition_probability.get("value"),
                    "transition_probability_status": transition_probability.get("status"),
                    "status": edge.get("status"),
                })
            image_names: dict[str, str] = {}
            for image_format in ("png", "svg"):
                image_name = f"{graph_id}.{image_format}"
                image_path = target_directory / image_name
                try:
                    image_path.write_bytes(render_rtgct_bytes(graph, image_format))
                except Exception as error:
                    raise HeadGazeError(
                        ErrorCode.STATISTICS_EXPORT_FAILED,
                        f"RTGCT {image_format.upper()} rendering failed for {graph_id}: {error}",
                    ) from error
                image_names[image_format] = image_name
            graph_files.append({
                "graph_id": graph_id,
                "title": graph.get("title"),
                "grouping": grouping,
                "factor_conditions": graph.get("factor_conditions") or {},
                "source_lineage": graph.get("source_lineage") or {},
                "images": image_names,
            })

        if cancellation is not None and cancellation.is_cancel_requested():
            raise HeadGazeError(ErrorCode.STATISTICS_CANCELLED, "Statistics export was cancelled.")
        with rows_path.open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=fields, extrasaction="ignore", quoting=csv.QUOTE_MINIMAL)
            writer.writeheader()
            writer.writerows(tidy_rows)
        checksums = {
            path.name: self._sha256_file(path)
            for path in (rows_path, specs_path)
        }
        for item in graph_files:
            for image_name in item["images"].values():
                checksums[image_name] = self._sha256_file(target_directory / image_name)
        manifest = {
            "schema_version": "rtgct-export-bundle/v1",
            "dataset_id": dataset.dataset_id,
            "recipe_id": recipe.recipe_id,
            "recipe_revision_id": recipe.revision_id,
            "graph_schema_version": RTGCT_GRAPH_SCHEMA_VERSION,
            "graph_count": len(graph_specs),
            "tidy_data_file": rows_path.name,
            "figure_specs_file": specs_path.name,
            "graphs": graph_files,
            "artifact_checksums": checksums,
        }
        manifest_path.write_text(
            json.dumps(manifest, indent=2, ensure_ascii=False, allow_nan=False),
            encoding="utf-8",
        )
        checksums[manifest_path.name] = self._sha256_file(manifest_path)
        if cancellation is not None and cancellation.is_cancel_requested():
            raise HeadGazeError(ErrorCode.STATISTICS_CANCELLED, "Statistics export was cancelled.")
        return checksums
