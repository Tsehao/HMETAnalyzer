"""Dataset export entry point (wide/long CSV and Parquet, SPSS syntax, RTGCT bundle).

Methods are moved verbatim from StatisticsService (statistics_service.py)."""

from __future__ import annotations
import csv
import json
import os
from pathlib import Path
import re
import shutil
from typing import Any
from headgaze_v01.api.errors import ErrorCode, HeadGazeError
from headgaze_v01.domain.ids import IdKind, new_ulid, validate_id
from headgaze_v01.application.statistics_models import StatisticsDatasetExportOptions, StatisticsDatasetExportReceipt, ValidationSeverity, utc_now_iso
from headgaze_v01.infrastructure.path_policy import ensure_path_budget
from headgaze_v01.application.statistics_parts._shared import (
    EXCLUSION_REPORT_FIELDS,
    QUALITY_REPORT_FIELDS,
    UNMAPPED_OBSERVATION_FIELDS,
)


class DatasetExportMixin:
    def export_dataset(
        self,
        project_id: str,
        dataset_id: str,
        options: StatisticsDatasetExportOptions,
        cancellation: Any = None,
    ) -> StatisticsDatasetExportReceipt:
        """Export an immutable dataset without invoking a result/computation path."""

        output_directory = str(options.output_directory or "").strip()
        if not output_directory:
            raise HeadGazeError(
                ErrorCode.STATISTICS_EXPORT_FAILED,
                "An explicit output directory is required for dataset export.",
            )
        profile = options.export_profile
        requested_layout = str(profile.representation or options.layout or "analysis_ready").strip().lower()
        layout_aliases = {
            # ``long``/``wide`` were the v2 wire spellings.  Long was the
            # metric/value interchange table, so preserve that meaning for
            # old callers; the new explicit names are the only way to ask
            # for the v3 cell projection.
            "long": "fully_long",
            "wide": "psychology_wide",
        }
        layout = layout_aliases.get(requested_layout, requested_layout)
        if layout not in {"analysis_ready", "psychology_wide", "fully_long", "per_metric_long"}:
            raise HeadGazeError(
                ErrorCode.STATISTICS_EXPORT_FAILED,
                f"Unsupported dataset export representation: {profile.representation}",
            )
        missing_encoding = str(profile.missing_encoding or "blank").strip()
        missing_encoding_key = missing_encoding.casefold()
        missing_tokens = {
            "blank": "",
            "na": "NA",
            "nan": "NaN",
        }
        if missing_encoding_key not in missing_tokens:
            raise HeadGazeError(
                ErrorCode.STATISTICS_EXPORT_FAILED,
                "Unsupported missing-value encoding; choose blank, NA or NaN.",
            )
        missing_token = missing_tokens[missing_encoding_key]
        try:
            valid_project_id = validate_id(str(project_id), IdKind.PROJECT)
        except ValueError as error:
            raise HeadGazeError(ErrorCode.INVALID_ARGUMENT, str(error)) from error

        export_id = f"STATEXPORT_{new_ulid()}"
        receipt_path = (
            self.store.filesystem_store.workspace_root
            / "projects"
            / valid_project_id
            / "derived"
            / "statistics"
            / "exports"
            / f"{export_id}.json"
        )

        is_single_csv_export = (
            layout in {"analysis_ready", "analysis"}
            and (
                not options.include_manifest
                or str(output_directory).lower().endswith(".csv")
            )
        )

        if is_single_csv_export:
            if str(output_directory).lower().endswith(".csv"):
                target_csv = Path(output_directory).expanduser().resolve()
                user_export_dir = target_csv.parent
            else:
                user_export_dir = Path(output_directory).expanduser().resolve()
                project_name = (
                    str(getattr(options, "project_name", "") or "").strip()
                    or self._load_project_name(valid_project_id)
                )
                safe_name = self._sanitize_export_stem(project_name)
                target_csv = user_export_dir / f"{safe_name}_analysis.csv"

            staging_csv = user_export_dir / f".{export_id}.tmp.csv"
            bundle_staging = user_export_dir / f".{export_id}.rtgct-staging"
            bundle_target = user_export_dir / f"{target_csv.stem}_{export_id}_rtgct_bundle"
            bundle_stage_exists = False
            bundle_target_committed = False
            ensure_path_budget(
                (
                    user_export_dir, target_csv, staging_csv, receipt_path,
                    *((bundle_staging, bundle_target) if options.include_rtgct_bundle else ()),
                ),
                operation="export Statistics analysis dataset",
            )
            dataset = self.store.load_dataset(project_id, dataset_id)
            recipe = self.store.load_recipe_for_project(
                project_id,
                dataset.recipe_id,
                dataset.recipe_revision_id,
            )
            canonical_rows = self._dataset_long_rows(dataset, recipe)
            transition_metric_ids = {
                "aoi_transition_count",
                "aoi_transition_probability",
            }
            has_transition_metrics = any(
                str(metric_id) in transition_metric_ids
                for metric_id in recipe.feature_ids
            )
            transition_rows = (
                self._dataset_fully_long_rows(dataset, recipe)
                if has_transition_metrics
                else None
            )
            aoi_names = self._load_aoi_display_names(project_id)
            fields, output_rows = self._user_facing_analysis_dataset(
                canonical_rows,
                recipe,
                aoi_names,
                transition_rows,
            )
            user_export_dir.mkdir(parents=True, exist_ok=True)
            try:
                if cancellation is not None and cancellation.is_cancel_requested():
                    raise HeadGazeError(ErrorCode.STATISTICS_CANCELLED, "Statistics export was cancelled.")
                with open(staging_csv, "w", encoding="utf-8-sig", newline="") as stream:
                    writer = csv.DictWriter(stream, fieldnames=fields, extrasaction="ignore", quoting=csv.QUOTE_MINIMAL)
                    writer.writeheader()
                    for row_data in output_rows:
                        writer.writerow({k: ("" if v is None else v) for k, v in row_data.items()})
                bundle_checksums: dict[str, str] = {}
                if options.include_rtgct_bundle:
                    if bundle_staging.exists():
                        shutil.rmtree(bundle_staging, ignore_errors=True)
                    bundle_stage_exists = True
                    bundle_checksums = self._write_rtgct_bundle(
                        dataset=dataset,
                        recipe=recipe,
                        target_directory=bundle_staging,
                        cancellation=cancellation,
                    )
                    if cancellation is not None and cancellation.is_cancel_requested():
                        raise HeadGazeError(ErrorCode.STATISTICS_CANCELLED, "Statistics export was cancelled.")
                    os.replace(bundle_staging, bundle_target)
                    bundle_target_committed = True
                if cancellation is not None and cancellation.is_cancel_requested():
                    raise HeadGazeError(ErrorCode.STATISTICS_CANCELLED, "Statistics export was cancelled.")
                os.replace(staging_csv, target_csv)
                checksum = self._sha256_file(target_csv)
                artifact_checksums = {target_csv.name: checksum}
                if bundle_stage_exists:
                    artifact_checksums.update({
                        f"{bundle_target.name}/{name}": value
                        for name, value in bundle_checksums.items()
                    })
                receipt = StatisticsDatasetExportReceipt(
                    export_id=export_id,
                    dataset_id=dataset.dataset_id,
                    output_directory=str(user_export_dir),
                    manifest_path=str(receipt_path),
                    artifact_checksums=artifact_checksums,
                )
                return self.store.commit_dataset_export_receipt(project_id, receipt)
            except Exception:
                if staging_csv.exists():
                    staging_csv.unlink(missing_ok=True)
                if bundle_stage_exists and bundle_staging.exists():
                    shutil.rmtree(bundle_staging, ignore_errors=True)
                if bundle_target_committed and bundle_target.exists():
                    shutil.rmtree(bundle_target, ignore_errors=True)
                raise

        target_root = Path(output_directory).expanduser().resolve()
        target = target_root / export_id
        staging = target_root / f".{export_id}.staging"
        export_names = (
            "analysis_cells.csv",
            "analysis_long.csv",
            "analysis_fully_long.csv",
            "analysis_cells.parquet",
            "analysis_wide.parquet",
            "analysis_fully_long.parquet",
            "analysis.sps",
            "analysis_wide.csv",
            "data_dictionary.csv",
            "conditions.csv",
            "exclusion_report.csv",
            "unmapped_observations.csv",
            "quality_report.csv",
            "README.md",
            "provenance_manifest.json",
        )
        if options.include_rtgct_bundle:
            export_names += ("rtgct_bundle",)
        planned_paths = [
            target_root,
            target,
            staging,
            receipt_path,
            receipt_path.parent / ".tmp_12345678.tmp.json",
        ]
        for name in export_names:
            planned_paths.extend((staging / name, target / name))
        ensure_path_budget(planned_paths, operation="export Statistics dataset")

        dataset = self.store.load_dataset(project_id, dataset_id)
        recipe = self.store.load_recipe_for_project(
            project_id,
            dataset.recipe_id,
            dataset.recipe_revision_id,
        )
        canonical = self._dataset_is_canonical(dataset)
        # An omitted representation on the v2 options object is retained for
        # backward compatibility as an interchange export.  Any explicit
        # request for analysis-ready or wide must stop with a structured
        # rebuild signal; silently relabelling metric/value rows is unsafe.
        if (
            not canonical
            and "profile" not in options.model_fields_set
            and "layout" not in options.model_fields_set
            and options.representation is None
        ):
            requested_layout = "fully_long"
            layout = "fully_long"
        if not canonical and layout != "fully_long":
            raise HeadGazeError(
                ErrorCode.LEGACY_DATASET_REBUILD_REQUIRED,
                "This immutable analysis-dataset/v2 dataset is readable only as Fully Long interchange data. Rebuild a v3 dataset before requesting Analysis-ready or Psychology Wide output.",
                {
                    "dataset_id": dataset.dataset_id,
                    "dataset_schema": dataset.artifact_schema_version,
                    "requested_representation": layout,
                    "required_action": "REBUILD_V3_DATASET",
                },
                recoverable=True,
                suggested_action="Rebuild a v3 analysis dataset from the saved recipe, then export again.",
            )
        canonical_rows = self._dataset_long_rows(dataset, recipe)
        fully_long_rows = self._dataset_fully_long_rows(dataset, recipe)
        readiness = self.validate_dataset_readiness(
            project_id,
            dataset.dataset_id,
            profile=profile,
            _internal=True,
        )
        if layout not in {"fully_long", "per_metric_long"} and readiness.error_count:
            raise HeadGazeError(
                ErrorCode.STATISTICS_EXPORT_FAILED,
                "Dataset is not ready for the requested analysis projection: "
                + "; ".join(item.code for item in readiness.findings if item.severity == ValidationSeverity.ERROR),
                {
                    "findings": [item.model_dump(mode="json") for item in readiness.findings],
                    "requested_representation": layout,
                },
                recoverable=True,
                suggested_action="Resolve the blocking dataset findings or export Fully Long for audit/interchange.",
            )
        analysis_ready_rows: list[dict[str, Any]] = []
        analysis_ready_fields: list[str] = []
        wide_rows: list[dict[str, Any]] | None = None
        wide_fields: list[str] | None = None
        wide_column_map: list[dict[str, str]] = []
        if canonical:
            self._validate_cell_schema(canonical_rows, recipe)
            canonical_fields = self._cell_field_order(canonical_rows, recipe)
            self._validate_long_schema(fully_long_rows)
            fully_long_fields = self._long_field_order(fully_long_rows)
            if layout in {"fully_long", "per_metric_long"}:
                primary_rows = fully_long_rows
                primary_fields = fully_long_fields
            else:
                analysis_ready_rows = self._public_cell_rows(
                    canonical_rows,
                    recipe,
                    self._load_aoi_display_names(project_id),
                )
                analysis_ready_fields = self._public_cell_field_order(
                    analysis_ready_rows,
                    recipe,
                )
                if layout == "psychology_wide":
                    wide_rows, wide_fields, wide_column_map = self._wide_cell_rows(
                        [
                            row for row in canonical_rows
                            if not self._is_unmapped_aoi(row)
                            or self._is_structural_missing_cell(row)
                        ]
                        if self._recipe_has_aoi_scope(recipe)
                        else canonical_rows,
                        recipe,
                        self._load_aoi_display_names(project_id),
                    )
                    primary_rows = wide_rows
                    primary_fields = wide_fields
                else:
                    primary_rows = analysis_ready_rows
                    primary_fields = analysis_ready_fields
        else:
            # Historical v2 datasets have no canonical artifact.  Their
            # ``analysis_long`` file is already the fully-long interchange
            # representation; preserve that behavior for old API clients.
            self._validate_long_schema(canonical_rows)
            canonical_fields = self._long_field_order(canonical_rows)
            fully_long_rows = canonical_rows
            fully_long_fields = canonical_fields
            primary_rows = canonical_rows
            primary_fields = canonical_fields
        effective_representation = (
            "per_metric_long"
            if layout == "per_metric_long"
            else layout if canonical else "fully_long"
        )
        try:
            target_root.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            raise HeadGazeError(
                ErrorCode.STATISTICS_EXPORT_FAILED,
                f"Export directory is not writable: {target_root}",
            ) from error

        staging.mkdir(parents=False, exist_ok=False)
        committed_target = False
        try:
            def check_cancelled() -> None:
                if cancellation is not None and cancellation.is_cancel_requested():
                    raise HeadGazeError(
                        ErrorCode.STATISTICS_CANCELLED,
                        "Statistics export was cancelled.",
                    )

            check_cancelled()

            if layout == "per_metric_long":
                metric_descriptors = self.compiler.selected_metrics(recipe.feature_ids)
                if not metric_descriptors:
                    raise HeadGazeError(
                        ErrorCode.STATISTICS_EXPORT_FAILED,
                        "The saved recipe has no available metric to export.",
                    )
                factor_definitions = tuple(recipe.factor_definitions)
                snapshot_names = {
                    str(snapshot.recording_id): str(
                        getattr(snapshot, "recording_name", "")
                        or getattr(snapshot, "participant_id", "")
                        or snapshot.recording_id
                    )
                    for snapshot in recipe.source_snapshots
                }
                aoi_names = self._load_aoi_display_names(project_id)
                identity_fields = [
                    "recording_name", "recording_id", "condition_id",
                    "factor_id", "factor_name", "level_id", "level_name",
                ]
                include_aoi = self._recipe_has_aoi_dimension(recipe)
                if include_aoi:
                    identity_fields.extend((
                        "aoi_id", "aoi_name", "aoi_assignment_status",
                        "aoi_missing_reason",
                    ))
                export_fields = [
                    *identity_fields,
                    *(("from_aoi", "to_aoi") if include_aoi else ()),
                    "metric_id",
                    "metric_value",
                    "metric_unit",
                    "metric_status",
                    "missing_reason",
                    "denominator_value",
                    "denominator_unit",
                ]
                output_checksums: dict[str, str] = {}
                for descriptor in metric_descriptors:
                    check_cancelled()
                    metric_id = str(descriptor.metric_id)
                    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", metric_id):
                        raise HeadGazeError(
                            ErrorCode.STATISTICS_EXPORT_FAILED,
                            f"Metric ID cannot be used safely as a filename: {metric_id}",
                        )
                    metric_rows: list[dict[str, Any]] = []
                    for source_row in fully_long_rows:
                        if str(source_row.get("metric_id") or "") != metric_id:
                            continue
                        if self._exclude_per_metric_unmapped_row(
                            recipe, source_row, metric_id
                        ):
                            continue
                        recording_id = str(source_row.get("recording_id") or "")
                        recording_name = str(
                            source_row.get("recording_name")
                            or snapshot_names.get(recording_id)
                            or recording_id
                        )
                        projected: dict[str, Any] = {
                            "recording_name": recording_name,
                            "recording_id": recording_id,
                            "condition_id": (
                                source_row.get("condition_id")
                                or source_row.get("epoch_label_id")
                            ),
                            "from_aoi": source_row.get("from_aoi"),
                            "to_aoi": source_row.get("to_aoi"),
                            "metric_version": source_row.get("metric_version") or descriptor.version,
                            "calculation_version": source_row.get("calculation_version") or descriptor.producer_version,
                        }
                        factor_rows: list[dict[str, Any]] = []
                        for factor in factor_definitions:
                            factor_id = str(factor.factor_id)
                            level_id = source_row.get(f"factor_{factor_id}")
                            if level_id in (None, ""):
                                continue
                            level = next(
                                (
                                    item for item in factor.levels
                                    if str(item.level_id) == str(level_id)
                                ),
                                None,
                            )
                            factor_rows.append({
                                "factor_id": factor_id,
                                "factor_name": factor.display_name,
                                "level_id": level_id,
                                "level_name": level.display_name if level is not None else None,
                            })
                        if not factor_rows:
                            factor_rows.append({
                                "factor_id": None,
                                "factor_name": None,
                                "level_id": None,
                                "level_name": None,
                            })
                        if include_aoi:
                            aoi_id = source_row.get("aoi_id")
                            projected.update({
                                "aoi_id": aoi_id,
                                "aoi_name": (
                                    aoi_names.get(str(aoi_id), str(aoi_id))
                                    if aoi_id not in (None, "", "UNMAPPED")
                                    else aoi_id
                                ),
                                "aoi_assignment_status": source_row.get("aoi_assignment_status"),
                                "aoi_missing_reason": source_row.get("aoi_missing_reason"),
                            })
                        status = str(source_row.get("value_status") or "MISSING")
                        projected.update({
                            "metric_id": metric_id,
                            "metric_value": (
                                source_row.get("value") if status == "OBSERVED" else None
                            ),
                            "metric_unit": source_row.get("unit") or descriptor.unit,
                            "metric_status": status,
                            "missing_reason": source_row.get("missing_reason"),
                            "denominator_value": source_row.get("denominator_value"),
                            "denominator_unit": source_row.get("denominator_unit"),
                        })
                        # Factor/level is a row dimension in this long
                        # projection. A composite Epoch condition can carry
                        # several assignments, so preserve each saved pair
                        # as its own row with the same condition identity.
                        metric_rows.extend(
                            {**projected, **factor_row} for factor_row in factor_rows
                        )
                    file_name = f"{metric_id}.csv"
                    self._write_csv(
                        staging / file_name,
                        metric_rows,
                        export_fields,
                        missing_token=missing_token,
                    )
                    output_checksums[file_name] = self._sha256_file(staging / file_name)
                check_cancelled()
                os.replace(staging, target)
                committed_target = True
                receipt = StatisticsDatasetExportReceipt(
                    export_id=export_id,
                    dataset_id=dataset.dataset_id,
                    output_directory=str(target),
                    # The internal project receipt is the only provenance
                    # object; the user-selected output directory has metric
                    # CSV files only.
                    manifest_path=str(receipt_path),
                    artifact_checksums=output_checksums,
                )
                return self.store.commit_dataset_export_receipt(project_id, receipt)

            files: list[str] = []
            artifact_metadata: dict[str, dict[str, Any]] = {}
            # Ancillary files explain the primary table and are therefore
            # mandatory even for old callers that still send false checkbox
            # values.  Keep the fields on the request for wire compatibility.
            include_dictionary = include_exclusions = include_readme = True
            if canonical and layout != "fully_long":
                # Canonical v3's public analysis-ready projection gets an
                # unambiguous name.  ``analysis_long.csv`` remains a tested
                # compatibility alias with byte-identical contents for older
                # consumers, but both files are truthfully cell-long.
                check_cancelled()
                for file_name in ("analysis_cells.csv", "analysis_long.csv"):
                    self._write_csv(
                        staging / file_name,
                        analysis_ready_rows,
                        analysis_ready_fields,
                        missing_token=missing_token,
                    )
                    files.append(file_name)
                    artifact_metadata[file_name] = {
                        "row_count": len(analysis_ready_rows),
                        "columns": analysis_ready_fields,
                        "representation": "analysis_ready",
                    }
                # A canonical bundle keeps the old measure/value view as an
                # explicit interchange artifact.  It is never the primary
                # Page9 preview or the recommended analysis-ready file.
                if canonical and layout != "fully_long":
                    self._write_csv(
                        staging / "analysis_fully_long.csv",
                        fully_long_rows,
                        fully_long_fields,
                        missing_token=missing_token,
                    )
                    files.append("analysis_fully_long.csv")
                    artifact_metadata["analysis_fully_long.csv"] = {
                        "row_count": len(fully_long_rows),
                        "columns": fully_long_fields,
                        "representation": "fully_long",
                    }
            elif layout == "fully_long" or options.include_long:
                check_cancelled()
                self._write_csv(
                    staging / "analysis_long.csv",
                    primary_rows,
                    primary_fields,
                    missing_token=missing_token,
                )
                files.append("analysis_long.csv")
                artifact_metadata["analysis_long.csv"] = {
                    "row_count": len(primary_rows),
                    "columns": primary_fields,
                    "representation": "fully_long",
                }
            native_writer_available = False
            effective_file_format = "csv"
            target_software = str(profile.target_software or "general_csv").casefold()
            requested_format = str(profile.file_format or "csv").casefold()
            if requested_format == "parquet" or target_software in {"r", "python"}:
                check_cancelled()
                if canonical and layout != "fully_long":
                    self._write_table(
                        staging / "analysis_cells.parquet",
                        analysis_ready_rows,
                        fieldnames=analysis_ready_fields,
                    )
                    files.append("analysis_cells.parquet")
                    artifact_metadata["analysis_cells.parquet"] = {
                        "row_count": len(analysis_ready_rows),
                        "columns": analysis_ready_fields,
                        "representation": "analysis_ready",
                    }
                    if layout == "psychology_wide" and wide_rows is not None and wide_fields is not None:
                        self._write_table(
                            staging / "analysis_wide.parquet",
                            wide_rows,
                            fieldnames=wide_fields,
                        )
                        files.append("analysis_wide.parquet")
                        artifact_metadata["analysis_wide.parquet"] = {
                            "row_count": len(wide_rows),
                            "columns": wide_fields,
                            "representation": "psychology_wide",
                        }
                else:
                    self._write_table(
                        staging / "analysis_fully_long.parquet",
                        fully_long_rows,
                        fieldnames=fully_long_fields,
                    )
                    files.append("analysis_fully_long.parquet")
                    artifact_metadata["analysis_fully_long.parquet"] = {
                        "row_count": len(fully_long_rows),
                        "columns": fully_long_fields,
                        "representation": "fully_long",
                    }
                effective_file_format = "parquet"
            if requested_format in {"sav", "spss"} or target_software == "spss":
                # pyreadstat is intentionally optional.  The current runtime
                # has no compatible build, so emit a truthful CSV + SPSS
                # syntax fallback rather than a misleading empty .sav file.
                check_cancelled()
                script = self._spss_import_script(
                    primary_file=(
                        "analysis_wide.csv"
                        if layout == "psychology_wide"
                        else
                        "analysis_cells.csv"
                        if canonical and layout != "fully_long"
                        else "analysis_long.csv"
                    ),
                    fields=primary_fields,
                )
                (staging / "analysis.sps").write_text(script, encoding="utf-8")
                files.append("analysis.sps")
                artifact_metadata["analysis.sps"] = {"row_count": 0, "columns": []}
                effective_file_format = "csv"
                native_writer_available = False
            if options.include_wide or layout == "psychology_wide":
                check_cancelled()
                if canonical:
                    if wide_rows is None or wide_fields is None:
                        wide_rows, wide_fields, wide_column_map = self._wide_cell_rows(
                            (
                                [
                                    row for row in canonical_rows
                                    if not self._is_unmapped_aoi(row)
                                    or self._is_structural_missing_cell(row)
                                ]
                                if self._recipe_has_aoi_scope(recipe)
                                else canonical_rows
                            ),
                            recipe,
                            self._load_aoi_display_names(project_id),
                        )
                else:
                    wide_rows, wide_fields = self._wide_rows(canonical_rows)
                    wide_column_map = []
                self._validate_wide_variable_names(wide_fields)
                self._write_csv(
                    staging / "analysis_wide.csv",
                    wide_rows,
                    wide_fields,
                    missing_token=missing_token,
                )
                files.append("analysis_wide.csv")
                artifact_metadata["analysis_wide.csv"] = {
                    "row_count": len(wide_rows),
                    "columns": wide_fields,
                    "representation": "psychology_wide",
                }
                if wide_column_map:
                    # Persist the stable variable-code mapping so a renamed
                    # display name can never silently change a column's
                    # identity for downstream consumers.
                    column_map_fields = [
                        "variable_code", "source_name", "metric_id", "aoi_id",
                        "aoi_name", "condition_id", "epoch_identity", "factor_tokens",
                    ]
                    self._write_csv(
                        staging / "column_map.csv",
                        wide_column_map,
                        column_map_fields,
                        missing_token=missing_token,
                    )
                    files.append("column_map.csv")
                    artifact_metadata["column_map.csv"] = {
                        "row_count": len(wide_column_map),
                        "columns": column_map_fields,
                    }

            if include_dictionary:
                check_cancelled()
                dictionary_rows = self._artifact_rows(
                    dataset.data_dictionary_path,
                    fallback=self.compiler.data_dictionary_rows(
                        recipe.feature_ids,
                        factor_definitions=recipe.factor_definitions,
                        dimensions=recipe.dimensions,
                        aggregation=recipe.aggregation,
                        canonical=canonical,
                    ),
                )
                dictionary_fields = self._union_field_order(dictionary_rows)
                self._write_csv(
                    staging / "data_dictionary.csv",
                    dictionary_rows,
                    dictionary_fields,
                    missing_token=missing_token,
                )
                files.append("data_dictionary.csv")
                artifact_metadata["data_dictionary.csv"] = {
                    "row_count": len(dictionary_rows),
                    "columns": dictionary_fields,
                }

            conditions = [
                {
                    "factor_id": factor.factor_id,
                    "factor_name": factor.display_name,
                    "source_kind": factor.source_kind,
                    "role": factor.role,
                    "level_id": level.level_id,
                    "level_name": level.display_name,
                    "level_order": level.order,
                }
                for factor in recipe.factor_definitions
                for level in factor.levels
            ]
            check_cancelled()
            condition_fields = self._union_field_order(conditions, (
                "factor_id", "factor_name", "source_kind", "role", "level_id", "level_name", "level_order"
            ))
            self._write_csv(
                staging / "conditions.csv",
                conditions,
                condition_fields,
                missing_token=missing_token,
            )
            files.append("conditions.csv")
            artifact_metadata["conditions.csv"] = {
                "row_count": len(conditions),
                "columns": condition_fields,
            }

            # Provenance: every pinned source snapshot with its immutable
            # revisions, so a bundle can be traced without re-opening the
            # project.  Required provenance is never omitted.
            check_cancelled()
            source_rows_out = [
                {
                    "recording_id": snapshot.recording_id,
                    "participant_id": snapshot.participant_id,
                    "analysis_source_id": snapshot.analysis_source_id,
                    "analysis_source_kind": snapshot.analysis_source_kind,
                    "event_run_id": snapshot.event_run_id,
                    "event_run_state": snapshot.event_run_state,
                    "mapping_version_id": snapshot.mapping_version_id or "",
                    "mapping_lineage_revision_id": snapshot.mapping_lineage_revision_id,
                    "epoch_revision_id": snapshot.epoch_revision_id or "",
                    "epoch_v2_revision_id": snapshot.epoch_v2_revision_id or "",
                    "epoch_v2_revision_status": snapshot.epoch_v2_revision_status or "",
                    "epoch_design_revision_id": snapshot.epoch_design_revision_id or "",
                    "membership_policy": snapshot.epoch_membership_policy,
                    "video_sha256": snapshot.video_sha256,
                    "total_frames": snapshot.total_frames,
                }
                for snapshot in recipe.source_snapshots
            ]
            source_fields = self._union_field_order(source_rows_out, (
                "recording_id", "participant_id", "analysis_source_id", "analysis_source_kind",
                "event_run_id", "event_run_state", "mapping_version_id", "mapping_lineage_revision_id",
                "epoch_revision_id", "epoch_v2_revision_id", "epoch_v2_revision_status",
                "epoch_design_revision_id", "membership_policy", "video_sha256", "total_frames",
            ))
            self._write_csv(
                staging / "sources.csv",
                source_rows_out,
                source_fields,
                missing_token=missing_token,
            )
            files.append("sources.csv")
            artifact_metadata["sources.csv"] = {
                "row_count": len(source_rows_out),
                "columns": source_fields,
            }

            # Epoch V2 section intervals actually present in the canonical
            # rows.  Omitted for datasets without V2 sections (the column
            # map covers the wide case; provenance stays mandatory).
            section_rows_out: list[dict[str, Any]] = []
            seen_sections: set[tuple[str, str]] = set()
            for row in canonical_rows:
                section_id = str(row.get("section_id") or "")
                if not section_id:
                    continue
                key = (str(row.get("recording_id") or ""), section_id)
                if key in seen_sections:
                    continue
                seen_sections.add(key)
                interval = row.get("section_interval_us") or (None, None)
                section_rows_out.append({
                    "recording_id": row.get("recording_id"),
                    "section_id": section_id,
                    "condition_id": row.get("section_condition_id") or "",
                    "start_frame_idx": row.get("frame_idx"),
                    "end_frame_idx": row.get("frame_idx"),
                    "start_time_us": interval[0],
                    "end_time_exclusive_us": interval[1],
                })
            if section_rows_out:
                # Section boundaries come from the pinned revision identity
                # carried on the rows; per-row frame fields are only a floor.
                section_fields = [
                    "recording_id", "section_id", "condition_id",
                    "start_frame_idx", "end_frame_idx", "start_time_us", "end_time_exclusive_us",
                ]
                self._write_csv(
                    staging / "sections.csv",
                    section_rows_out,
                    section_fields,
                    missing_token=missing_token,
                )
                files.append("sections.csv")
                artifact_metadata["sections.csv"] = {
                    "row_count": len(section_rows_out),
                    "columns": section_fields,
                }

            if include_exclusions:
                check_cancelled()
                exclusions = self._artifact_rows(
                    dataset.exclusion_report_path,
                    fallback=self._artifact_rows(dataset.quality_report_path, fallback=[]),
                )
                exclusion_fields = self._union_field_order(exclusions, tuple(EXCLUSION_REPORT_FIELDS))
                self._write_csv(
                    staging / "exclusion_report.csv",
                    exclusions,
                    exclusion_fields,
                    missing_token=missing_token,
                )
                files.append("exclusion_report.csv")
                artifact_metadata["exclusion_report.csv"] = {
                    "row_count": len(exclusions),
                    "columns": exclusion_fields,
                }

            if canonical:
                check_cancelled()
                unmapped_rows = self._artifact_rows(
                    dataset.unmapped_observations_path,
                    fallback=(
                        [
                            row
                            for row in canonical_rows
                            if self._is_unmapped_aoi(row)
                            and not self._is_structural_missing_cell(row)
                        ]
                        if self._recipe_has_aoi_scope(recipe)
                        else []
                    ),
                )
                unmapped_fields = self._union_field_order(
                    unmapped_rows,
                    tuple(UNMAPPED_OBSERVATION_FIELDS),
                )
                self._write_csv(
                    staging / "unmapped_observations.csv",
                    unmapped_rows,
                    unmapped_fields,
                    missing_token=missing_token,
                )
                files.append("unmapped_observations.csv")
                artifact_metadata["unmapped_observations.csv"] = {
                    "row_count": len(unmapped_rows),
                    "columns": unmapped_fields,
                    "representation": "quality_audit",
                }

            check_cancelled()
            quality = self._artifact_rows(dataset.quality_report_path, fallback=[])
            quality_fields = self._union_field_order(quality, tuple(QUALITY_REPORT_FIELDS))
            self._write_csv(
                staging / "quality_report.csv",
                quality,
                quality_fields,
                missing_token=missing_token,
            )
            files.append("quality_report.csv")
            artifact_metadata["quality_report.csv"] = {
                "row_count": len(quality),
                "columns": quality_fields,
            }

            if include_readme:
                check_cancelled()
                (staging / "README.md").write_text(
                    "# Analysis dataset export\n\n"
                    f"- Dataset: `{dataset.dataset_id}`\n"
                    f"- Recipe revision: `{dataset.recipe_id}/{dataset.recipe_revision_id}`\n"
                    f"- Target software: `{profile.target_software}`\n"
                    f"- Statistical use: `{profile.statistical_use}`\n"
                    f"- Requested representation: `{layout}`\n"
                    f"- Effective representation: `{effective_representation}`\n"
                    f"- File format: `{profile.file_format}` (CSV bundle is always included)\n"
                    + (
                        "- `analysis_wide.csv` is the primary one-row-per-subject Psychology Wide table; `analysis_cells.csv` remains the cell-level companion.\n"
                        if canonical and layout == "psychology_wide"
                        else
                        "- `analysis_cells.csv` is the primary one-row-per-analysis-cell table; `analysis_long.csv` is a compatibility alias.\n"
                        if canonical and layout != "fully_long"
                        else "- `analysis_long.csv` is the fully-long interchange representation.\n"
                    )
                    + (
                        "- `analysis_fully_long.csv` is retained as an interchange/audit view.\n"
                        if canonical and layout != "fully_long"
                        else ""
                    )
                    + "- `data_dictionary.csv`, `conditions.csv`, `quality_report.csv`, `exclusion_report.csv`, `unmapped_observations.csv` (when canonical), this README, and the provenance manifest are always included.\n"
                    + "- This bundle contains descriptive analysis-ready data only; "
                    "inferential statistics are not computed by HMET.\n",
                    encoding="utf-8",
                )
                files.append("README.md")
                artifact_metadata["README.md"] = {"row_count": 0, "columns": []}

            if options.include_rtgct_bundle:
                check_cancelled()
                bundle_checksums = self._write_rtgct_bundle(
                    dataset=dataset,
                    recipe=recipe,
                    target_directory=staging / "rtgct_bundle",
                    cancellation=cancellation,
                )
                files.extend(
                    f"rtgct_bundle/{name}"
                    for name in bundle_checksums
                )

            checksums = {
                name: self._sha256_file(staging / name)
                for name in files
                if (staging / name).exists()
            }
            manifest = {
                "schema_version": (
                    self.compiler.canonical_artifact_schema_version
                    if canonical
                    else self.compiler.artifact_schema_version
                ),
                "export_id": export_id,
                "project_id": project_id,
                "dataset_id": dataset.dataset_id,
                "recipe_id": dataset.recipe_id,
                "recipe_revision_id": dataset.recipe_revision_id,
                "analysis_schema_hash": dataset.analysis_schema_hash,
                "layout": layout,
                "requested_layout": requested_layout,
                "requested_representation": layout,
                "effective_representation": effective_representation,
                "target_software": profile.target_software,
                "export_target": profile.target_software,
                "file_format_requested": profile.file_format,
                "file_format_effective": effective_file_format,
                "statistical_use": profile.statistical_use,
                "row_count": len(primary_rows),
                "columns": primary_fields,
                "primary_representation": (
                    effective_representation
                ),
                "canonical_row_count": len(canonical_rows) if canonical else None,
                "fully_long_row_count": len(fully_long_rows),
                "fully_long_columns": fully_long_fields,
                "source_snapshots": [
                    item.model_dump(mode="json") for item in recipe.source_snapshots
                ],
                "metric_ids": [item.metric_id for item in self.compiler.selected_metrics(recipe.feature_ids)],
                "artifact_checksums": checksums,
                "artifact_metadata": {
                    name: {
                        **artifact_metadata.get(name, {}),
                        "sha256": checksum,
                    }
                    for name, checksum in checksums.items()
                },
                "validity_policy_id": dataset.validity_policy_id,
                "not_applicable_count": dataset.not_applicable_count,
                "missing_encoding": missing_encoding,
                "native_writer_available": native_writer_available,
                "readiness_findings": [
                    finding.model_dump(mode="json")
                    for finding in readiness.findings
                ],
                "exclusion_policy": "ROW_FILTER_OR_ASSIGNMENT",
                "missing_value_semantics": {
                    "zero": "zero_observed",
                    "missing": "no_valid_observations",
                    "excluded": "cell_excluded_or_assignment_policy",
                    "not_applicable": "required AOI or cell is absent",
                    "unavailable": "metric_not_selected_or_not_supported",
                },
                "compiler_version": (
                    self.compiler.canonical_artifact_schema_version
                    if canonical
                    else self.compiler.artifact_schema_version
                ),
                "software_version": "1.0.0",
                "created_at_utc": utc_now_iso(),
            }
            # A provenance manifest is part of the dataset-only contract.  A
            # caller may hide the checkbox in the UI for compatibility, but
            # an export without the manifest would not be reproducible.
            (staging / "provenance_manifest.json").write_text(
                json.dumps(manifest, indent=2, ensure_ascii=True),
                encoding="utf-8",
            )
            files.append("provenance_manifest.json")
            check_cancelled()
            os.replace(staging, target)
            committed_target = True
            receipt = StatisticsDatasetExportReceipt(
                export_id=export_id,
                dataset_id=dataset.dataset_id,
                output_directory=str(target),
                manifest_path=str(target / "provenance_manifest.json"),
                artifact_checksums=checksums,
            )
            # Keep a small immutable index under the project so a reopened
            # Page9 can recover the latest export receipt without scanning a
            # user-selected output directory.  The exported bundle itself is
            # already committed atomically; if the receipt cannot be indexed,
            # remove this newly-created bundle rather than reporting a false
            # successful export.
            return self.store.commit_dataset_export_receipt(project_id, receipt)
        except Exception:
            if committed_target:
                shutil.rmtree(target, ignore_errors=True)
            else:
                self.store.abort_dataset(staging)
            raise
