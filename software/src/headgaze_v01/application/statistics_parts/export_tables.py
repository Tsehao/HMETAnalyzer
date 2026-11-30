"""Export table schema: field orders, long/wide schema validation, wide rows and CSV writing.

Methods are moved verbatim from StatisticsService (statistics_service.py)."""

from __future__ import annotations
from collections.abc import Mapping
import csv
import math
from pathlib import Path
import re
from typing import Any
import pyarrow.parquet as pq
from headgaze_v01.api.errors import ErrorCode, HeadGazeError
from headgaze_v01.application.dataset_compiler import DatasetCompiler
from headgaze_v01.application.statistics_models import StatisticsDatasetRecipe
from headgaze_v01.application.statistics_projection import allocate_variable_codes as _allocate_variable_codes, build_recording_wide_projection
from headgaze_v01.application.statistics_parts._shared import (
    METRIC_REGISTRY,
)


class ExportTablesMixin:
    @staticmethod
    def _metric_registry_for_recipe(recipe: StatisticsDatasetRecipe):
        # This small indirection keeps the static field-order helper free of
        # a service instance while preserving the single registry source.
        return DatasetCompiler(METRIC_REGISTRY).selected_metrics(recipe.feature_ids)

    @staticmethod
    def _validate_cell_schema(
        rows: list[dict[str, Any]],
        recipe: StatisticsDatasetRecipe,
    ) -> None:
        """Validate the v3 cell table before writing an external bundle."""

        if not rows:
            return
        available = set().union(*(row.keys() for row in rows))
        required = {"dataset_id", "project_id", "participant_id", "aoi_id", "cell_status"}
        required.update(
            descriptor.metric_id
            for descriptor in DatasetCompiler(METRIC_REGISTRY).selected_metrics(recipe.feature_ids)
        )
        missing = sorted(required - available)
        if missing:
            raise HeadGazeError(
                ErrorCode.STATISTICS_EXPORT_FAILED,
                "Canonical analysis cell schema is missing required columns: " + ", ".join(missing),
            )
        allowed_statuses = {
            "observed", "zero_observed", "missing", "missing_invalid_gaze",
            "mapping_missing", "no_section", "excluded", "not_applicable", "partial",
            "partial_excluded", "empty",
        }
        invalid = sorted({
            str(row.get("cell_status") or "")
            for row in rows
            if str(row.get("cell_status") or "") not in allowed_statuses
        })
        if invalid:
            raise HeadGazeError(
                ErrorCode.STATISTICS_EXPORT_FAILED,
                "Canonical analysis cell schema contains unsupported cell_status: " + ", ".join(invalid),
            )
        for row in rows:
            for field, value in row.items():
                if field.endswith("_status") or field.endswith("_missing_reason") or field in {"cell_status", "cell_status_reason"}:
                    continue
                if isinstance(value, (int, float)) and not isinstance(value, bool) and not math.isfinite(float(value)):
                    raise HeadGazeError(
                        ErrorCode.STATISTICS_EXPORT_FAILED,
                        f"Canonical analysis cell schema contains a non-finite value in '{field}'.",
                    )

    @staticmethod
    def _artifact_rows(path_value: str | None, *, fallback: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if not path_value:
            return fallback
        path = Path(path_value)
        if not path.exists():
            return fallback
        return pq.read_table(path).to_pylist()

    @staticmethod
    def _long_field_order(rows: list[dict[str, Any]]) -> list[str]:
        preferred = [
            "dataset_id", "recipe_id", "recipe_revision_id", "analysis_schema_hash",
            "project_id", "participant_id", "session_id", "recording_id", "recording_name", "event_run_id",
            "mapping_effective_snapshot_hash", "epoch_revision_id", "video_sha256",
            "epoch_label_id", "aoi_id", "cell_id", "condition_key",
            "from_aoi", "to_aoi",
            "factor_id", "factor_level_id", "factor_level_name",
            "metric_id", "metric_version", "calculation_version", "value", "unit", "value_type",
            "value_status", "missing_reason", "denominator_value", "denominator_unit",
            "validity_policy_id", "excluded_reason", "excluded_count", "n_frames", "n_valid_samples",
            "valid_sample_count", "coverage_ratio", "valid_gaze_duration_ms", "valid_viewing_time_ms",
            "epoch_duration_ms", "n_events", "n_fixations", "n_saccades", "n_blinks",
        ]
        dynamic = sorted({key for row in rows for key in row if key.startswith("factor_")})
        if not rows:
            return preferred
        return [key for key in preferred + dynamic if any(key in row for row in rows)]

    @staticmethod
    def _validate_long_schema(rows: list[dict[str, Any]]) -> None:
        """Reject malformed compiler output before creating an export bundle."""

        if not rows:
            return
        required = {
            "dataset_id",
            "project_id",
            "participant_id",
            "recording_id",
            "metric_id",
            "metric_version",
            "value",
            "unit",
            "value_type",
            "value_status",
            "missing_reason",
        }
        available = set().union(*(row.keys() for row in rows))
        missing = sorted(required - available)
        if missing:
            raise HeadGazeError(
                ErrorCode.STATISTICS_EXPORT_FAILED,
                "Analysis Long schema is missing required columns: " + ", ".join(missing),
            )
        allowed_statuses = {"OBSERVED", "MISSING", "UNAVAILABLE", "EXCLUDED", "NOT_APPLICABLE"}
        invalid_statuses = sorted(
            {
                str(row.get("value_status") or "")
                for row in rows
                if str(row.get("value_status") or "") not in allowed_statuses
            }
        )
        if invalid_statuses:
            raise HeadGazeError(
                ErrorCode.STATISTICS_EXPORT_FAILED,
                "Analysis Long schema contains unsupported value_status: "
                + ", ".join(invalid_statuses),
            )
        for row in rows:
            metric_id = str(row.get("metric_id") or "").strip()
            if not metric_id:
                raise HeadGazeError(
                    ErrorCode.STATISTICS_EXPORT_FAILED,
                    "Analysis Long schema requires a non-empty metric_id.",
                )
            value = row.get("value")
            if isinstance(value, (int, float)) and not isinstance(value, bool) and not math.isfinite(float(value)):
                raise HeadGazeError(
                    ErrorCode.STATISTICS_EXPORT_FAILED,
                    f"Analysis Long schema contains a non-finite value for metric '{metric_id}'.",
                )

    @staticmethod
    def _validate_wide_variable_names(fields: list[str]) -> None:
        """Validate metric columns against a conservative SPSS-safe subset."""

        identity_fields = {
            "participant_id",
            "session_id",
            "recording_id",
            "epoch_label_id",
            "aoi_id",
            "cell_id",
        }
        metric_fields = [field for field in fields if field not in identity_fields and not field.startswith("factor_")]
        invalid = [
            field
            for field in metric_fields
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", str(field))
        ]
        if invalid:
            raise HeadGazeError(
                ErrorCode.STATISTICS_EXPORT_FAILED,
                "Wide export contains SPSS-unsafe variable names: " + ", ".join(invalid),
            )
        if len(metric_fields) != len(set(metric_fields)):
            raise HeadGazeError(
                ErrorCode.STATISTICS_EXPORT_FAILED,
                "Wide export contains duplicate variable names.",
            )

    @staticmethod
    def _union_field_order(
        rows: list[dict[str, Any]],
        preferred: tuple[str, ...] = (),
    ) -> list[str]:
        if not rows and preferred:
            return list(dict.fromkeys(preferred))
        available = list(dict.fromkeys(key for row in rows for key in row))
        return [key for key in preferred if key in available] + [
            key for key in available if key not in preferred
        ]

    @classmethod
    def _wide_rows(cls, rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[str]]:
        if not rows:
            return [], ["participant_id", "recording_id"]
        factor_fields = sorted({key for row in rows for key in row if key.startswith("factor_")})
        identity_fields = [
            key for key in ("participant_id", "session_id", "recording_id", "epoch_label_id", "aoi_id", "cell_id")
            if any(key in row for row in rows)
        ] + factor_fields
        output: dict[tuple[Any, ...], dict[str, Any]] = {}
        metric_columns: list[str] = []
        for row in rows:
            identity = tuple(row.get(key) for key in identity_fields)
            metric_id = str(row.get("metric_id") or "").strip()
            if not metric_id:
                continue
            if metric_id not in metric_columns:
                metric_columns.append(metric_id)
            target = output.setdefault(identity, {key: row.get(key) for key in identity_fields})
            if metric_id in target:
                raise HeadGazeError(
                    ErrorCode.STATISTICS_EXPORT_FAILED,
                    f"Wide export has duplicate identity/metric key: {metric_id}",
                )
            target[metric_id] = row.get("value") if row.get("value_status") == "OBSERVED" else None
        fields = identity_fields + metric_columns
        return list(output.values()), fields

    @classmethod
    @staticmethod
    def allocate_variable_codes(requests) -> dict[str, str]:
        """Allocate stable, SPSS-safe wide-table variable codes.

        Delegates to :func:`statistics_projection.allocate_variable_codes`;
        both copies were byte-identical (including the name sanitizer), so the
        projection module owns the single implementation.  ``requests`` is an
        ordered sequence of ``(key, desired_name)`` pairs.
        """

        return _allocate_variable_codes(requests)

    @classmethod
    def _wide_cell_rows(
        cls,
        rows: list[dict[str, Any]],
        recipe: StatisticsDatasetRecipe,
        aoi_display_names: Mapping[str, str] | None = None,
    ) -> tuple[list[dict[str, Any]], list[str], list[dict[str, str]]]:
        """Pivot canonical cell rows into one row per recording.

        The transformation lives in
        :mod:`headgaze_v01.application.statistics_projection` so the preview and
        the CSV export describe exactly the same table: the column set comes
        from the request (selected metrics, pinned design, explicit AOI scope)
        instead of whichever observations happened to be present.  This adapter
        keeps the historical ``(rows, fields, column_map)`` return contract for
        the export writer.
        """

        descriptors = DatasetCompiler(METRIC_REGISTRY).selected_metrics(recipe.feature_ids)
        projection = build_recording_wide_projection(
            rows,
            factor_definitions=tuple(getattr(recipe, "factor_definitions", ()) or ()),
            metric_ids=tuple(descriptor.metric_id for descriptor in descriptors),
            metric_units={descriptor.metric_id: descriptor.unit for descriptor in descriptors},
            include_recording=cls._recipe_includes_recording(recipe),
            include_session=cls._recipe_includes_session(recipe),
            include_aoi=cls._recipe_has_aoi_scope(recipe),
            selected_aoi_ids=tuple(getattr(recipe, "selected_aoi_ids", ()) or ()),
            aoi_display_names=aoi_display_names,
            recipe_sha256=str(getattr(recipe, "recipe_sha256", "") or ""),
        )
        names = {str(key): str(value) for key, value in dict(aoi_display_names or {}).items()}
        column_map = [
            {
                "variable_code": column.code,
                "source_name": column.label or column.code,
                "metric_id": column.metric_id,
                "unit": column.unit,
                "aoi_id": column.aoi_id,
                "aoi_name": names.get(column.aoi_id, column.aoi_id) if column.aoi_id else "",
                "condition_id": column.condition_id,
                "epoch_identity": column.condition_id,
                "factor_tokens": "__".join(
                    f"{factor_id}_{level_id}" for factor_id, level_id in column.factor_levels
                ),
            }
            for column in projection.columns
            if column.kind == "metric"
        ]
        return [dict(row) for row in projection.rows], projection.fieldnames(), column_map

    @staticmethod
    def _write_csv(
        path: Path,
        rows: list[dict[str, Any]],
        fieldnames: list[str],
        *,
        missing_token: str = "",
    ) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", newline="", encoding="utf-8") as stream:
            writer = csv.DictWriter(stream, fieldnames=fieldnames, extrasaction="ignore")
            if fieldnames:
                writer.writeheader()
                writer.writerows(
                    {
                        key: missing_token if row.get(key) is None else row.get(key)
                        for key in fieldnames
                    }
                    for row in rows
                )
