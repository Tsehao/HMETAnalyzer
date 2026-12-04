"""Export shaping: canonical/long row views, public cell rows, AOI display metadata and SPSS script.

Methods are moved verbatim from StatisticsService (statistics_service.py)."""

from __future__ import annotations
from collections.abc import Mapping
import json
import hashlib
import math
from pathlib import Path
import re
from typing import Any
import pyarrow.parquet as pq
from headgaze_v01.api.errors import ErrorCode, HeadGazeError
from headgaze_v01.application.aoi.library_schema import decode_aoi_library_payload, read_aoi_library_file
from headgaze_v01.application.dataset_compiler import DatasetCompiler
from headgaze_v01.application.statistics_aggregation import AOI_SCOPED_FIELDS
from headgaze_v01.application.statistics_models import StatisticsDataset, StatisticsDatasetRecipe
from headgaze_v01.application.statistics_parts._shared import (
    METRIC_REGISTRY,
)


class ExportShapingMixin:
    def _dataset_is_canonical(self, dataset: StatisticsDataset) -> bool:
        """Return whether a dataset has the v3 one-row-per-cell artifact."""

        if str(getattr(dataset, "artifact_schema_version", "")) == self.compiler.canonical_artifact_schema_version:
            return True
        path_value = getattr(dataset, "analysis_cell_path", None)
        return bool(path_value and Path(path_value).exists())

    def _dataset_long_rows(
        self,
        dataset: StatisticsDataset,
        recipe: StatisticsDatasetRecipe,
    ) -> list[dict[str, Any]]:
        if self._dataset_is_canonical(dataset):
            cell_path = Path(dataset.analysis_cell_path) if dataset.analysis_cell_path else None
            if cell_path is not None and cell_path.exists():
                return pq.read_table(cell_path).to_pylist()
            # A v3 manifest written by an early migration may not have
            # persisted the optional path.  Rebuild the canonical projection
            # from its immutable cell summaries rather than falling back to
            # metric/value rows.
            cell_path = Path(dataset.cell_summaries_path)
            if cell_path.exists():
                cell_summaries = self._apply_validity_policy(
                    pq.read_table(cell_path).to_pylist(),
                    recipe,
                )
                return self.compiler.build_analysis_cell_rows(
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
        path = Path(dataset.analysis_long_path) if dataset.analysis_long_path else None
        if path is not None and path.exists():
            return pq.read_table(path).to_pylist()
        cell_path = Path(dataset.cell_summaries_path)
        if not cell_path.exists():
            return []
        cell_summaries = self._apply_validity_policy(
            pq.read_table(cell_path).to_pylist(),
            recipe,
        )
        return self.compiler.build_analysis_long_rows(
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
        )

    def _dataset_fully_long_rows(
        self,
        dataset: StatisticsDataset,
        recipe: StatisticsDatasetRecipe,
    ) -> list[dict[str, Any]]:
        """Load the legacy metric/value view used for interchange exports.

        v3 stores this view beside ``analysis_cell.parquet`` so that export
        never recalculates metrics from raw gaze/events.  If a hand-created
        or early migration manifest is missing the file, rebuilding it from
        immutable cell summaries is the safe compatibility fallback.
        """

        path = Path(dataset.analysis_long_path) if dataset.analysis_long_path else None
        if path is not None and path.exists():
            return pq.read_table(path).to_pylist()
        cell_path = Path(dataset.cell_summaries_path)
        if not cell_path.exists():
            return []
        cell_summaries = self._apply_validity_policy(
            pq.read_table(cell_path).to_pylist(),
            recipe,
        )
        return self.compiler.build_analysis_long_rows(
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
        )

    @classmethod
    def _user_facing_analysis_dataset(
        cls,
        rows: list[dict[str, Any]],
        recipe: StatisticsDatasetRecipe,
        aoi_display_names: Mapping[str, str] | None = None,
        transition_rows: list[dict[str, Any]] | None = None,
    ) -> tuple[list[str], list[dict[str, Any]]]:
        """Build the clean user-facing semi-long analysis table.

        Column ordering:
          1. recording (display name preferred, fallback to recording_id)
          2. Factors... (each factor gets its own column named by factor display name;
             level value is pure level display name)
          3. AOI (AOI display label, or empty string if unmapped / not applicable)
          4. Dependent-variable metrics... (each metric gets its own column;
             observed numerical value or empty string for missing; 0 preserved as 0)

        Only actually existing analysis cells are returned. No internal/audit columns.
        """
        aoi_display_names = dict(aoi_display_names or {})
        aoi_rank = cls._aoi_rank_function(aoi_display_names)
        factor_definitions = tuple(getattr(recipe, "factor_definitions", ()) or ())

        snapshot_names = {
            str(s.recording_id): str(
                getattr(s, "recording_name", "")
                or getattr(s, "participant_id", "")
                or s.recording_id
            ).strip()
            for s in getattr(recipe, "source_snapshots", ()) or ()
        }

        used_factor_names: set[str] = set()
        factor_specs: list[tuple[str, Any]] = []
        for factor in factor_definitions:
            raw_name = str(getattr(factor, "display_name", "") or getattr(factor, "factor_id", "") or "Factor").strip()
            header = raw_name
            suf = 2
            while header in used_factor_names:
                header = f"{raw_name}_{suf}"
                suf += 1
            used_factor_names.add(header)
            factor_specs.append((header, factor))

        metrics = DatasetCompiler(METRIC_REGISTRY).selected_metrics(recipe.feature_ids)
        metric_descriptors = {descriptor.metric_id: descriptor for descriptor in metrics}
        metric_ids = [descriptor.metric_id for descriptor in metrics]

        include_transition_dimensions = transition_rows is not None
        fields = (
            ["recording"]
            + [spec[0] for spec in factor_specs]
            + ["AOI"]
            + (["from_aoi", "to_aoi"] if include_transition_dimensions else [])
            + metric_ids
        )

        has_aoi_dim = cls._recipe_has_aoi_dimension(recipe) or any(
            str(source.get("aoi_id") or "").strip().casefold() not in {"", "unmapped", "n/a", "na", "none"}
            for source in rows
        )
        filtered_sources = [
            source for source in rows
            if not has_aoi_dim or not cls._is_unmapped_aoi(source) or cls._is_structural_missing_cell(source)
        ]

        output_rows: list[dict[str, Any]] = []
        seen_keys: set[tuple[Any, ...]] = set()
        for source in filtered_sources:
            rec_id = str(source.get("recording_id") or "").strip()
            rec = (
                source.get("recording_name")
                or snapshot_names.get(rec_id)
                or rec_id
                or source.get("participant_id")
                or ""
            )
            row: dict[str, Any] = {"recording": str(rec).strip()}

            for header, factor in factor_specs:
                raw_val = source.get(f"factor_{factor.factor_id}")
                if raw_val in (None, ""):
                    raw_val = source.get(header)
                if raw_val in (None, ""):
                    raw_val = source.get(factor.factor_id)
                level_val = DatasetCompiler._factor_level_value(factor, raw_val)
                row[header] = level_val if level_val is not None else ""

            raw_aoi = source.get("aoi_id")
            if not has_aoi_dim:
                row["AOI"] = ""
            elif raw_aoi in (None, ""):
                row["AOI"] = ""
            elif str(raw_aoi).strip().casefold() in {"unmapped", "n/a", "na", "none"}:
                row["AOI"] = ""
            elif str(raw_aoi).strip().casefold() == "outside_aoi":
                row["AOI"] = "Outside_AOI"
            else:
                row["AOI"] = aoi_display_names.get(str(raw_aoi), str(raw_aoi))
            if include_transition_dimensions:
                row["from_aoi"] = ""
                row["to_aoi"] = ""

            for metric_id in metric_ids:
                status = str(source.get(f"{metric_id}_status") or "").strip().upper()
                val = source.get(metric_id)
                if status and status != "OBSERVED":
                    row[metric_id] = ""
                    continue
                if val is None or val == "":
                    row[metric_id] = ""
                    continue
                if isinstance(val, str) and val.strip().lower() in {"nan", "null", "none", "n/a", "na", "inf", "-inf"}:
                    row[metric_id] = ""
                    continue
                try:
                    f_val = float(val)
                    if math.isnan(f_val) or math.isinf(f_val):
                        row[metric_id] = ""
                        continue
                    desc = metric_descriptors.get(metric_id)
                    is_count = (desc.value_type == "count") if desc else metric_id.endswith("_count")
                    if is_count:
                        row[metric_id] = str(int(round(f_val)))
                    else:
                        row[metric_id] = f"{f_val:.5f}"
                except (ValueError, TypeError):
                    row[metric_id] = ""

            cell_key = tuple([row["recording"]] + [row[spec[0]] for spec in factor_specs] + [row["AOI"]])
            if cell_key in seen_keys:
                continue
            seen_keys.add(cell_key)
            output_rows.append(row)

        if has_aoi_dim:
            output_rows = cls._with_condition_rows(
                output_rows,
                group_fields=["recording"] + [spec[0] for spec in factor_specs],
                metric_ids=metric_ids,
                aoi_rank=aoi_rank,
            )

        if transition_rows is not None:
            transition_metric_ids = {
                "aoi_transition_count",
                "aoi_transition_probability",
            }
            # The immutable fully-long artifact is the authority for directed
            # edges. It can repeat a condition-wide edge once per AOI cell, so
            # merge by recording, saved condition, factor tuple and ordered
            # edge endpoints. Keeping the ordered pair preserves A→B and B→A.
            edge_rows_by_key: dict[tuple[Any, ...], dict[str, Any]] = {}
            factor_ids = [str(factor.factor_id) for _header, factor in factor_specs]
            for source in transition_rows:
                metric_id = str(source.get("metric_id") or "")
                from_id = source.get("from_aoi")
                to_id = source.get("to_aoi")
                if (
                    metric_id not in transition_metric_ids
                    or metric_id not in metric_descriptors
                    or from_id in (None, "")
                    or to_id in (None, "")
                ):
                    continue
                factor_values = tuple(source.get(f"factor_{factor_id}") for factor_id in factor_ids)
                edge_key = (
                    str(source.get("recording_id") or source.get("participant_id") or ""),
                    source.get("session_id"),
                    source.get("condition_id"),
                    source.get("epoch_label_id"),
                    source.get("condition_key"),
                    factor_values,
                    str(from_id),
                    str(to_id),
                )
                edge_row = edge_rows_by_key.get(edge_key)
                if edge_row is None:
                    rec_id = str(source.get("recording_id") or "").strip()
                    recording = (
                        source.get("recording_name")
                        or snapshot_names.get(rec_id)
                        or rec_id
                        or source.get("participant_id")
                        or ""
                    )
                    edge_row = {field: "" for field in fields}
                    edge_row["recording"] = str(recording).strip()
                    for (header, factor), raw_value in zip(factor_specs, factor_values):
                        if raw_value in (None, ""):
                            raw_value = source.get(header) or source.get(factor.factor_id)
                        level_value = DatasetCompiler._factor_level_value(factor, raw_value)
                        edge_row[header] = level_value if level_value is not None else ""
                    edge_row["from_aoi"] = aoi_display_names.get(str(from_id), str(from_id))
                    edge_row["to_aoi"] = aoi_display_names.get(str(to_id), str(to_id))
                    edge_rows_by_key[edge_key] = edge_row

                status = str(source.get("value_status") or "MISSING").strip().upper()
                value = source.get("value")
                formatted = ""
                if status == "OBSERVED" and value not in (None, ""):
                    try:
                        numeric_value = float(value)
                        if math.isfinite(numeric_value):
                            descriptor = metric_descriptors.get(metric_id)
                            is_count = descriptor.value_type == "count" if descriptor else metric_id.endswith("_count")
                            formatted = str(int(round(numeric_value))) if is_count else f"{numeric_value:.5f}"
                    except (ValueError, TypeError):
                        pass
                edge_rows_by_key[edge_key][metric_id] = formatted

            # Same AOI order as the AOI rows, so every condition lists its
            # edges identically; conditions keep their first-seen order.
            condition_index: dict[tuple[Any, ...], int] = {}
            for key in edge_rows_by_key:
                condition_index.setdefault(key[:-2], len(condition_index))
            output_rows.extend(
                row for _key, row in sorted(
                    edge_rows_by_key.items(),
                    key=lambda item: (
                        condition_index[item[0][:-2]],
                        aoi_rank(item[1]["from_aoi"]),
                        aoi_rank(item[1]["to_aoi"]),
                    ),
                )
            )

        return fields, output_rows

    #: AOI column of the per-condition row in the user-facing table.
    CONDITION_ROW_AOI_LABEL = "All"

    @staticmethod
    def _aoi_rank_function(aoi_display_names: Mapping[str, str]):
        """Sort key for AOI labels: Outside_AOI, then library order, then by name.

        ``aoi_display_names`` is read from the AOI library in its stored order,
        so every condition lists its AOIs the same way.
        """

        library_rank: dict[str, int] = {}
        for label in aoi_display_names.values():
            library_rank.setdefault(str(label), len(library_rank))

        def rank(label: Any) -> tuple[int, int, str]:
            text = str(label or "")
            if text == "Outside_AOI":
                return (0, 0, "")
            if text in library_rank:
                return (1, library_rank[text], "")
            return (2, 0, text.casefold())

        return rank

    @classmethod
    def _with_condition_rows(
        cls,
        rows: list[dict[str, Any]],
        *,
        group_fields: list[str],
        metric_ids: list[str],
        aoi_rank: Any = None,
    ) -> list[dict[str, Any]]:
        """Put condition-level measures on one ``All`` row per condition.

        Saccade, blink, scanpath, dispersion and pupil measures describe the
        whole condition and are identical on every AOI row, so they move to a
        row whose AOI column reads ``All`` and stay empty on the AOI rows.
        The ``All`` row also carries the condition's fixation count, mean and
        SD, pooled exactly from the AOI rows (Outside_AOI included).  Median
        and latency cannot be pooled and stay empty there.
        """

        condition_metrics = [m for m in metric_ids if m not in AOI_SCOPED_FIELDS]
        groups: dict[tuple[Any, ...], list[dict[str, Any]]] = {}
        order: list[tuple[str, Any]] = []
        for row in rows:
            if not str(row.get("AOI") or ""):
                order.append(("row", row))
                continue
            key = tuple(row.get(field) for field in group_fields)
            if key not in groups:
                groups[key] = []
                order.append(("group", key))
            groups[key].append(row)

        def number(value: Any) -> float | None:
            try:
                result = float(value)
            except (TypeError, ValueError):
                return None
            return result if math.isfinite(result) else None

        output: list[dict[str, Any]] = []
        for kind, item in order:
            if kind == "row":
                output.append(item)
                continue
            aoi_rows = groups[item]
            summary = {key: value for key, value in aoi_rows[0].items()}
            summary["AOI"] = cls.CONDITION_ROW_AOI_LABEL
            for metric_id in metric_ids:
                if metric_id in AOI_SCOPED_FIELDS:
                    summary[metric_id] = ""
            for metric_id in condition_metrics:
                summary[metric_id] = next(
                    (row.get(metric_id) for row in aoi_rows if str(row.get(metric_id) or "") != ""),
                    "",
                )
            counts = [number(row.get("fixation_count")) for row in aoi_rows]
            if "fixation_count" in metric_ids and all(count is not None for count in counts):
                total = int(sum(counts))
                summary["fixation_count"] = str(total)
                means = [number(row.get("fixation_duration_mean_ms")) for row in aoi_rows]
                weighted = [
                    (count, mean) for count, mean in zip(counts, means) if count and mean is not None
                ]
                complete = sum(count for count, _mean in weighted) == total
                if "fixation_duration_mean_ms" in metric_ids and total and complete:
                    grand = sum(count * mean for count, mean in weighted) / total
                    summary["fixation_duration_mean_ms"] = f"{grand:.5f}"
                    sds = [number(row.get("fixation_duration_sd_ms")) for row in aoi_rows]
                    if "fixation_duration_sd_ms" in metric_ids and total > 1:
                        squares = 0.0
                        pooled_ok = True
                        for count, mean, sd in zip(counts, means, sds):
                            if not count:
                                continue
                            if count > 1 and sd is None:
                                pooled_ok = False
                                break
                            squares += (count - 1) * (sd or 0.0) ** 2 + count * (mean - grand) ** 2
                        if pooled_ok:
                            summary["fixation_duration_sd_ms"] = f"{math.sqrt(squares / (total - 1)):.5f}"
            output.append(summary)
            ordered_rows = sorted(aoi_rows, key=lambda row: aoi_rank(row.get("AOI"))) if aoi_rank else aoi_rows
            for row in ordered_rows:
                clean = dict(row)
                for metric_id in condition_metrics:
                    clean[metric_id] = ""
                output.append(clean)
        return output

    @classmethod
    def _public_cell_rows(
        cls,
        rows: list[dict[str, Any]],
        recipe: StatisticsDatasetRecipe,
        aoi_display_names: Mapping[str, str] | None = None,
    ) -> list[dict[str, Any]]:
        """Project internal v3 cells into a readable one-row-per-cell table."""

        aoi_display_names = dict(aoi_display_names or {})
        used: set[str] = set()
        factor_specs = [
            (DatasetCompiler.factor_column_name(factor, used), factor)
            for factor in recipe.factor_definitions
        ]
        measure_ids = [
            descriptor.metric_id
            for descriptor in DatasetCompiler(METRIC_REGISTRY).selected_metrics(recipe.feature_ids)
        ]
        quality_fields = [
            "valid_sample_count", "valid_gaze_duration_ms", "valid_viewing_time_ms",
            "epoch_duration_ms", "valid_gaze_ratio", "n_frames", "n_valid_samples",
            "n_events", "n_fixations", "n_saccades", "n_blinks",
        ]
        output: list[dict[str, Any]] = []
        seen_keys: set[tuple[Any, ...]] = set()
        for source in rows:
            row: dict[str, Any] = {"participant_id": source.get("participant_id")}
            if cls._recipe_includes_session(recipe) and "session_id" in source:
                row["session_id"] = source.get("session_id")
            if cls._recipe_includes_recording(recipe) and "recording_id" in source:
                row["recording_id"] = source.get("recording_id")
            for column, factor in factor_specs:
                # Canonical v3 stores the readable factor projection (for
                # example ``Condition=A1``) rather than requiring consumers
                # to know the opaque ``factor_<id>`` source key.  Hand-built
                #/early rows may still carry that raw key, so prefer it when
                # present and fall back to the canonical public column.
                raw_value = source.get(f"factor_{factor.factor_id}")
                if raw_value in (None, "") and column in source:
                    raw_value = source.get(column)
                row[column] = DatasetCompiler._factor_level_value(factor, raw_value)
            if any(
                str(item).split(":", 1)[0].strip().casefold() in {"epoch", "epoch_label"}
                for item in recipe.dimensions
            ):
                row["Epoch"] = source.get("epoch_label_id")
            aoi_id = source.get("aoi_id")
            row["AOI"] = (
                "UNMAPPED"
                if str(aoi_id or "").strip().upper() == "UNMAPPED"
                else aoi_display_names.get(str(aoi_id), str(aoi_id))
                if aoi_id not in (None, "")
                else None
            )
            for metric_id in measure_ids:
                row[metric_id] = source.get(metric_id)
                row[f"{metric_id}_status"] = source.get(f"{metric_id}_status")
                row[f"{metric_id}_missing_reason"] = source.get(f"{metric_id}_missing_reason")
            for field in quality_fields:
                if field in source:
                    row[field] = source.get(field)
            row["cell_status"] = source.get("cell_status")
            row["cell_status_reason"] = source.get("cell_status_reason")
            row["aoi_assignment_status"] = source.get("aoi_assignment_status")
            row["aoi_missing_reason"] = source.get("aoi_missing_reason")
            # Detect a collision before serialisation (e.g., two factors both
            # normalising to the same public column name).
            key = tuple(row.get(field) for field in row if field not in measure_ids)
            if key in seen_keys:
                raise HeadGazeError(
                    ErrorCode.STATISTICS_EXPORT_FAILED,
                    "Canonical analysis cell projection contains duplicate subject/condition cells.",
                    {"code": "DUPLICATE_SUBJECT_CONDITION_CELL"},
                )
            seen_keys.add(key)
            output.append(row)
        return output

    @classmethod
    def _public_cell_field_order(
        cls,
        rows: list[dict[str, Any]],
        recipe: StatisticsDatasetRecipe,
    ) -> list[str]:
        used: set[str] = set()
        factor_fields = [
            DatasetCompiler.factor_column_name(factor, used)
            for factor in recipe.factor_definitions
        ]
        measures = [
            descriptor.metric_id
            for descriptor in DatasetCompiler(METRIC_REGISTRY).selected_metrics(recipe.feature_ids)
        ]
        status_fields = [f"{metric}_status" for metric in measures]
        reason_fields = [f"{metric}_missing_reason" for metric in measures]
        quality = [
            "valid_sample_count", "valid_gaze_duration_ms", "valid_viewing_time_ms",
            "epoch_duration_ms", "valid_gaze_ratio", "n_frames", "n_valid_samples",
            "n_events", "n_fixations", "n_saccades", "n_blinks",
            "cell_status", "cell_status_reason", "aoi_assignment_status",
            "aoi_missing_reason",
        ]
        identity = ["participant_id"]
        if cls._recipe_includes_session(recipe):
            identity.append("session_id")
        if cls._recipe_includes_recording(recipe):
            identity.append("recording_id")
        if any(
            str(item).split(":", 1)[0].strip().casefold() in {"epoch", "epoch_label"}
            for item in recipe.dimensions
        ):
            identity.append("Epoch")
        identity.extend(factor_fields)
        identity.append("AOI")
        ordered = identity + measures + status_fields + reason_fields + quality
        available = set().union(*(row.keys() for row in rows)) if rows else set()
        return [field for field in dict.fromkeys(ordered) if not rows or field in available]

    def _load_aoi_display_names(self, project_id: str) -> dict[str, str]:
        """Read AOI labels without creating/mutating the project library."""

        path = self.store.filesystem_store.project_path(project_id) / "derived" / "aoi_library" / "library.json"
        if path.is_symlink():
            raise HeadGazeError(
                ErrorCode.SOURCE_NOT_READABLE,
                "AOI library cannot be read: symbolic-link paths are not supported.",
            )
        library = read_aoi_library_file(path)
        output: dict[str, str] = {}
        for item in library.aois:
            identifier = item.aoi_id.strip()
            label = str(item.name or item.semantic_label or "").strip()
            if identifier and label:
                output[identifier] = label
        return output

    def _load_aoi_styles(
        self, project_id: str
    ) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
        """Freeze library labels, colors, and order into a dataset sidecar."""
        relative_path = "derived/aoi_library/library.json"
        path = self.store.filesystem_store.project_path(project_id) / relative_path
        if path.is_symlink():
            raise HeadGazeError(
                ErrorCode.SOURCE_NOT_READABLE,
                "AOI library cannot be read: symbolic-link paths are not supported.",
            )
        try:
            payload_bytes = path.read_bytes()
        except FileNotFoundError:
            return {}, {"source": "project_aoi_library", "path": relative_path, "available": False}
        except OSError as exc:
            raise HeadGazeError(
                ErrorCode.SOURCE_NOT_READABLE,
                f"AOI library cannot be read: {exc}",
            ) from exc
        try:
            payload = json.loads(payload_bytes.decode("utf-8"))
        except (UnicodeError, json.JSONDecodeError, TypeError) as exc:
            raise HeadGazeError(
                ErrorCode.SOURCE_NOT_READABLE,
                f"AOI library cannot be read: {exc}",
            ) from exc
        library = decode_aoi_library_payload(payload)
        styles: dict[str, dict[str, Any]] = {}
        for order, item in enumerate(library.aois):
            identifier = item.aoi_id.strip()
            if not identifier:
                continue
            styles[identifier] = {
                "label": str(item.name or item.semantic_label or identifier),
                "color": item.color_hex,
                "order": order,
            }
        return styles, {
            "source": "project_aoi_library",
            "path": relative_path,
            "available": True,
            "sha256": hashlib.sha256(payload_bytes).hexdigest(),
            "schema_version": str(library.schema_version) if library.schema_version > 1 else "",
        }

    def _load_project_name(self, project_id: str) -> str:
        """Read project human-readable display name from project manifest."""
        try:
            manifest_path = self.store.filesystem_store.project_path(project_id) / "project.json"
            if manifest_path.is_file():
                payload = json.loads(manifest_path.read_text(encoding="utf-8"))
                name = str(payload.get("name") or payload.get("project_name") or "").strip()
                if name:
                    return name
        except (OSError, TypeError, ValueError):
            pass
        return str(project_id).strip()

    @staticmethod
    def _sanitize_export_stem(name: str) -> str:
        """Sanitize project name for Windows filesystem while preserving Unicode/Chinese characters."""
        cleaned = re.sub(r'[\s_]*[<>:"/\\|?*\x00-\x1f\x7f]+[\s_]*', "_", str(name or "").strip())
        cleaned = re.sub(r"\s+", " ", cleaned).strip(". _")
        return cleaned or "analysis"

    @staticmethod
    def _spss_import_script(*, primary_file: str, fields: list[str]) -> str:
        safe_fields = [
            re.sub(r"[^A-Za-z0-9_]", "_", str(field)).strip("_") or "VAR"
            for field in fields
        ]
        variable_list = " ".join(safe_fields)
        labels = "\n".join(
            f"VARIABLE LABELS {safe} '{str(field).replace(chr(39), chr(39) + chr(39))}'."
            for safe, field in zip(safe_fields, fields)
        )
        return (
            "* HMET Page9 fallback import syntax; no native SAV was written.\n"
            "* The CSV bundle remains the source of truth.\n"
            "GET DATA /TYPE=TXT\n"
            f"  /FILE='{primary_file}'\n"
            "  /DELCASE=LINE /DELIMITERS=',' /QUALIFIER='\"'\n"
            "  /ARRANGEMENT=DELIMITED\n"
            f"  /FIRSTCASE=2 /VARIABLES={variable_list}.\n"
            "CACHE.\n"
            "EXECUTE.\n"
            f"{labels}\n"
        )
