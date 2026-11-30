"""Group/descriptive computation entry points and result bundle export.

Methods are moved verbatim from StatisticsService (statistics_service.py)."""

from __future__ import annotations
import json
import os
from pathlib import Path
import shutil
from typing import Any
import pyarrow.parquet as pq
from headgaze_v01.api.errors import ErrorCode, HeadGazeError
from headgaze_v01.domain.ids import IdKind, new_ulid, validate_id
from headgaze_v01.application.statistics_models import StatisticsDataset, StatisticsComputationSpec, StatisticsResultBundle, utc_now_iso
from headgaze_v01.domain.manifests import ProjectManifest
from headgaze_v01.infrastructure.path_policy import ensure_path_budget
from headgaze_v01.application.statistics_parts._shared import (
    METRIC_SOURCE_FIELDS,
)


class ResultBundleMixin:
    

    def compute_results(
        self,
        request: StatisticsComputationSpec,
        cancellation: Any = None,
    ) -> StatisticsResultBundle:
        """Compute a result bundle from an existing dataset only.

        The first backend slice intentionally keeps the result contract small:
        it reads the inference-safe cell summary table, reports denominator
        metadata, and emits a figure specification. More specialised test
        adapters can consume the same rows without rematerializing sources.
        """

        if request.metric_id not in METRIC_SOURCE_FIELDS:
            raise HeadGazeError(
                ErrorCode.STATISTICS_METRIC_UNAVAILABLE,
                f"Metric is not available in the R1 cell-summary schema: {request.metric_id}",
            )
        dataset, project_id = self._find_dataset(request.dataset_id)
        if cancellation is not None and cancellation.is_cancel_requested():
            raise HeadGazeError(ErrorCode.STATISTICS_CANCELLED, "Statistics computation was cancelled.")
        if request.analysis_unit not in {"CELL_SUMMARY", "EVENT", "FRAME"}:
            raise HeadGazeError(ErrorCode.STATISTICS_RECIPE_INVALID, f"Unsupported analysis unit: {request.analysis_unit}")
        method = str((request.statistical_test or {}).get("method", "")).upper()
        if request.analysis_unit == "FRAME" and method in {"INDEPENDENT_T", "INDEPENDENT_TTEST", "WELCH_T", "T_TEST"} and request.group_by_factor_ids:
            raise HeadGazeError(
                ErrorCode.STATISTICS_RECIPE_INVALID,
                "Independent group inference cannot use raw frame rows; materialize CELL_SUMMARY or EVENT units first.",
            )
        rows = pq.read_table(dataset.cell_summaries_path).to_pylist()
        descriptive = self._descriptive_rows(rows, request.metric_id, request.group_by_factor_ids)
        inference = self._inference_rows(request, descriptive)
        figure = self._figure_spec(request, descriptive)
        result_id = f"STATRES_{new_ulid()}"
        target = self.store.root(project_id) / "result_bundles" / result_id
        bundle = StatisticsResultBundle(
            result_bundle_id=result_id,
            dataset_id=dataset.dataset_id,
            computation_sha256=request.computation_sha256,
            result_path=str(target / "result.json"),
            descriptive_path=str(target / "descriptive.parquet"),
            inference_path=str(target / "inference.parquet"),
            figure_specs_path=str(target / "figure_specs.json"),
            status="READY" if descriptive else "INSUFFICIENT_DATA",
            descriptive_rows=tuple(descriptive),
            inference_rows=tuple(inference),
            figure_specs=(figure,),
        )
        staging = self.store.begin_result_bundle(project_id, result_id)
        try:
            if cancellation is not None and cancellation.is_cancel_requested():
                raise HeadGazeError(ErrorCode.STATISTICS_CANCELLED, "Statistics computation was cancelled.")
            self._write_table(staging / "descriptive.parquet", descriptive)
            self._write_table(staging / "inference.parquet", inference)
            (staging / "figure_specs.json").write_text(json.dumps([figure], indent=2), encoding="utf-8")
            return self.store.commit_result_bundle(project_id, staging, bundle)
        except Exception:
            self.store.abort_dataset(staging)
            raise

    def compute_group_results(self, request, cancellation: Any = None) -> StatisticsResultBundle:
        """Compute one group result from compatible immutable datasets."""
        dataset_ids = tuple(getattr(request, "dataset_ids", ()))
        if not dataset_ids:
            raise HeadGazeError(ErrorCode.STATISTICS_RECIPE_INVALID, "Group computation requires dataset IDs")
        datasets: list[tuple[StatisticsDataset, str]] = [self._find_dataset(dataset_id) for dataset_id in dataset_ids]
        schema_hashes = {dataset.analysis_schema_hash for dataset, _project_id in datasets}
        if len(schema_hashes) != 1:
            raise HeadGazeError(ErrorCode.STATISTICS_SCHEMA_INCOMPATIBLE, "Selected group datasets have incompatible analysis schemas.")
        if request.metric_id not in METRIC_SOURCE_FIELDS:
            raise HeadGazeError(
                ErrorCode.STATISTICS_METRIC_UNAVAILABLE,
                f"Metric is not available in the R1 cell-summary schema: {request.metric_id}",
            )
        if cancellation is not None and cancellation.is_cancel_requested():
            raise HeadGazeError(ErrorCode.STATISTICS_CANCELLED, "Group statistics computation was cancelled.")
        rows: list[dict[str, Any]] = []
        project_id = datasets[0][1]
        for dataset, _dataset_project_id in datasets:
            rows.extend(pq.read_table(dataset.cell_summaries_path).to_pylist())
        spec = StatisticsComputationSpec(
            computation_id=request.computation_id,
            dataset_id=dataset_ids[0],
            metric_id=request.metric_id,
            group_by_factor_ids=request.group_by_factor_ids,
            analysis_unit=request.analysis_unit,
            statistical_test=request.statistical_test,
            multiplicity_family_id=request.multiplicity_family_id,
            correction_method=request.correction_method,
            figure_request=request.figure_request,
        )
        descriptive = self._descriptive_rows(rows, spec.metric_id, spec.group_by_factor_ids)
        inference = self._inference_rows(spec, descriptive)
        figure = self._figure_spec(spec, descriptive)
        figure["dataset_ids"] = list(dataset_ids)
        result_id = f"STATRES_{new_ulid()}"
        target = self.store.root(project_id) / "result_bundles" / result_id
        bundle = StatisticsResultBundle(
            result_bundle_id=result_id,
            dataset_id=dataset_ids[0],
            dataset_ids=dataset_ids,
            computation_sha256=request.computation_sha256,
            result_path=str(target / "result.json"),
            descriptive_path=str(target / "descriptive.parquet"),
            inference_path=str(target / "inference.parquet"),
            figure_specs_path=str(target / "figure_specs.json"),
            status="READY" if descriptive else "INSUFFICIENT_DATA",
            descriptive_rows=tuple(descriptive),
            inference_rows=tuple(inference),
            figure_specs=(figure,),
        )
        staging = self.store.begin_result_bundle(project_id, result_id)
        try:
            if cancellation is not None and cancellation.is_cancel_requested():
                raise HeadGazeError(ErrorCode.STATISTICS_CANCELLED, "Group statistics computation was cancelled.")
            self._write_table(staging / "descriptive.parquet", descriptive)
            self._write_table(staging / "inference.parquet", inference)
            (staging / "figure_specs.json").write_text(json.dumps([figure], indent=2), encoding="utf-8")
            return self.store.commit_result_bundle(project_id, staging, bundle)
        except Exception:
            self.store.abort_dataset(staging)
            raise

    def export_result_bundle(
        self,
        project_id: str,
        dataset_id: str,
        result_bundle_id: str,
        output_directory: str = "",
        cancellation: Any = None,
    ) -> dict[str, str]:
        """Copy one immutable dataset/result pair into an explicit export ID."""

        try:
            valid_project_id = validate_id(str(project_id), IdKind.PROJECT)
        except ValueError as error:
            raise HeadGazeError(ErrorCode.INVALID_ARGUMENT, str(error)) from error
        statistics_root = (
            self.store.filesystem_store.workspace_root
            / "projects"
            / valid_project_id
            / "derived"
            / "statistics"
        )
        export_id = f"STATEXPORT_{new_ulid()}"
        target_root = (
            Path(output_directory).expanduser().resolve()
            if output_directory
            else statistics_root / "exports"
        )
        target = target_root / export_id
        staging = target_root / f".{export_id}.staging"
        ensure_path_budget(
            (target_root, target, staging),
            operation="export Statistics result bundle",
        )

        dataset = self.store.load_dataset(project_id, dataset_id)
        bundle = self.store.load_result_bundle(project_id, result_bundle_id)
        result_path = Path(bundle.result_path)
        if bundle.dataset_id != dataset_id:
            raise HeadGazeError(ErrorCode.STATISTICS_EXPORT_FAILED, "Result bundle does not belong to the selected dataset")
        recipe_path = (
            statistics_root
            / "recipes"
            / dataset.recipe_id
            / f"{dataset.recipe_revision_id}.json"
        )
        export_sources = (
            (result_path, f"result_bundle_{result_bundle_id}.json"),
            (Path(dataset.manifest_path), f"dataset_manifest_{dataset_id}.json"),
            (Path(dataset.source_snapshot_path), f"source_snapshot_{dataset_id}.json"),
            (Path(dataset.observations_path), f"observations_{dataset_id}.parquet"),
            (Path(dataset.cell_summaries_path), f"cell_summaries_{dataset_id}.parquet"),
            (Path(dataset.quality_report_path), f"quality_report_{dataset_id}.parquet"),
        )
        export_names = tuple(name for _source, name in export_sources) + (
            f"recipe_{dataset.recipe_id}_{dataset.recipe_revision_id}.json",
            "manifest.json",
            "audit_report.md",
        )
        planned_paths = [target_root, target, staging]
        for name in export_names:
            planned_paths.extend((staging / name, target / name))
        ensure_path_budget(planned_paths, operation="export Statistics result bundle")
        target_root.mkdir(parents=True, exist_ok=True)
        staging.mkdir(parents=True, exist_ok=False)
        try:
            for source, name in export_sources:
                if cancellation is not None and cancellation.is_cancel_requested():
                    raise HeadGazeError(ErrorCode.STATISTICS_CANCELLED, "Statistics export was cancelled.")
                if source.exists():
                    shutil.copy2(source, staging / name)
            if recipe_path.exists():
                shutil.copy2(recipe_path, staging / f"recipe_{dataset.recipe_id}_{dataset.recipe_revision_id}.json")
            manifest = {
                "export_id": export_id,
                "project_id": project_id,
                "dataset_id": dataset_id,
                "dataset_ids": list(bundle.dataset_ids or (dataset_id,)),
                "result_bundle_id": result_bundle_id,
                "recipe_id": dataset.recipe_id,
                "recipe_revision_id": dataset.recipe_revision_id,
                "analysis_schema_hash": dataset.analysis_schema_hash,
                "created_at_utc": utc_now_iso(),
            }
            (staging / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
            (staging / "audit_report.md").write_text(
                "# Statistics export audit\n\n"
                f"- Dataset: `{dataset_id}`\n"
                f"- Dataset IDs: `{', '.join(bundle.dataset_ids or (dataset_id,))}`\n"
                f"- Result bundle: `{result_bundle_id}`\n"
                f"- Analysis schema: `{dataset.analysis_schema_hash}`\n",
                encoding="utf-8",
            )
            os.replace(staging, target)
            return {"export_id": export_id, "output_directory": str(target), "manifest_path": str(target / "manifest.json")}
        except Exception:
            shutil.rmtree(staging, ignore_errors=True)
            raise

    def _stated_project_id(self, project_dir: Path) -> str | None:
        """Project id recorded in a project folder's project.json, if readable."""
        manifest_path = project_dir / "project.json"
        if not manifest_path.is_file():
            return None
        try:
            manifest = self.store.filesystem_store.read_json_model(manifest_path, ProjectManifest)
        except HeadGazeError:
            return None
        return manifest.project_id

    def _find_dataset(self, dataset_id: str) -> tuple[StatisticsDataset, str]:
        """Locate the single project that holds ``dataset_id``.

        Candidate ids come from the directory registry, from folder names that
        are valid ids, and from the id stated in each folder's project.json.
        Ids are resolved to project folders (project folders may be human-named)
        and deduplicated by folder, so a stale second id registered to the same
        folder is not counted as a second project.
        """
        store = self.store.filesystem_store
        folders = [child for child in sorted(store.projects_dir().iterdir()) if child.is_dir()]
        candidate_ids = list(store.registered_project_ids())
        candidate_ids.extend(child.name for child in folders)
        candidate_ids.extend(
            stated for stated in (self._stated_project_id(child) for child in folders) if stated
        )

        ids_by_folder: dict[Path, list[str]] = {}
        for project_id in dict.fromkeys(candidate_ids):
            try:
                project_dir = store.project_path(project_id)
            except HeadGazeError:
                continue
            if project_dir.is_dir():
                ids_by_folder.setdefault(project_dir, []).append(project_id)

        matches: list[tuple[StatisticsDataset, str]] = []
        for project_dir, project_ids in ids_by_folder.items():
            stated = self._stated_project_id(project_dir)
            project_id = stated if stated in project_ids else project_ids[0]
            try:
                matches.append((self.store.load_dataset(project_id, dataset_id), project_id))
            except HeadGazeError:
                continue
        if len(matches) != 1:
            raise HeadGazeError(ErrorCode.STATISTICS_DATASET_NOT_FOUND, f"Statistics dataset not found: {dataset_id}")
        return matches[0]
