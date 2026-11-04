"""Project-level immutable storage for Statistics recipes and datasets."""

from __future__ import annotations

import os
import json
from pathlib import Path
import shutil
from datetime import datetime, timezone

from headgaze_v01.api.errors import ErrorCode, HeadGazeError
from headgaze_v01.application.statistics_models import (
    RecipeValidationView,
    StatisticsDataset,
    StatisticsDatasetExportReceipt,
    StatisticsDatasetRecipe,
    StatisticsResultBundle,
)
from headgaze_v01.domain.ids import new_ulid
from headgaze_v01.infrastructure.filesystem_store import FilesystemStore
from headgaze_v01.infrastructure.path_policy import create_sibling_temp_path, ensure_path_budget


class StatisticsStore:
    """Persist complete statistics artifacts under one project directory."""

    def __init__(self, filesystem_store: FilesystemStore) -> None:
        self._filesystem_store = filesystem_store

    @property
    def filesystem_store(self) -> FilesystemStore:
        return self._filesystem_store

    def _root_path(self, project_id: str) -> Path:
        """Return the statistics root without creating any directories."""

        return self._filesystem_store.project_path(project_id) / "derived" / "statistics"

    def root(self, project_id: str) -> Path:
        path = self._root_path(project_id)
        path.mkdir(parents=True, exist_ok=True)
        for name in ("recipes", "datasets", "result_bundles", "group_recipes", "exports", "validations", ".staging"):
            (path / name).mkdir(parents=True, exist_ok=True)
        return path

    def commit_recipe(self, recipe: StatisticsDatasetRecipe) -> StatisticsDatasetRecipe:
        target = self.root(recipe.project_id) / "recipes" / recipe.recipe_id / f"{recipe.revision_id}.json"
        if target.exists():
            raise HeadGazeError(ErrorCode.STATISTICS_RECIPE_INVALID, f"Recipe revision already exists: {target.name}")
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = create_sibling_temp_path(target, operation="save Statistics recipe")
        try:
            temporary.write_text(recipe.model_dump_json(indent=2), encoding="utf-8")
            os.replace(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)
        return recipe

    def load_recipe(self, recipe_id: str, revision_id: str) -> StatisticsDatasetRecipe:
        # Project IDs are not part of this method's public key, so search only
        # the workspace's projects directory and reject ambiguous IDs.
        candidates: list[Path] = []
        projects_dir = self._filesystem_store.projects_dir()
        for project_dir in projects_dir.iterdir():
            candidate = project_dir / "derived" / "statistics" / "recipes" / recipe_id / f"{revision_id}.json"
            if candidate.exists():
                candidates.append(candidate)
        if len(candidates) != 1:
            raise HeadGazeError(ErrorCode.STATISTICS_DATASET_NOT_FOUND, f"Statistics recipe revision not found: {recipe_id}/{revision_id}")
        try:
            return StatisticsDatasetRecipe.model_validate_json(candidates[0].read_text(encoding="utf-8"))
        except Exception as error:
            raise HeadGazeError(ErrorCode.SOURCE_NOT_READABLE, f"Invalid statistics recipe: {candidates[0]}") from error

    def load_recipe_for_project(self, project_id: str, recipe_id: str, revision_id: str) -> StatisticsDatasetRecipe:
        path = self._root_path(project_id) / "recipes" / recipe_id / f"{revision_id}.json"
        if not path.exists():
            raise HeadGazeError(ErrorCode.STATISTICS_DATASET_NOT_FOUND, f"Statistics recipe not found: {recipe_id}/{revision_id}")
        return StatisticsDatasetRecipe.model_validate_json(path.read_text(encoding="utf-8"))

    def list_recipes_for_project(
        self,
        project_id: str,
        *,
        offset: int = 0,
        limit: int = 50,
    ) -> tuple[StatisticsDatasetRecipe, ...]:
        """List valid immutable recipe revisions newest first without writes."""

        if offset < 0 or limit < 1 or limit > 500:
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                "Statistics recipe pagination must use offset >= 0 and limit 1..500.",
            )
        recipes_root = self._root_path(project_id) / "recipes"
        if not recipes_root.exists():
            return ()
        recipes: list[StatisticsDatasetRecipe] = []
        for path in recipes_root.glob("*/*.json"):
            try:
                recipes.append(
                    StatisticsDatasetRecipe.model_validate_json(
                        path.read_text(encoding="utf-8")
                    )
                )
            except Exception:
                # Keep project reopen resilient to an old/corrupt revision;
                # explicit load still surfaces the source-readability error.
                continue
        recipes.sort(
            key=lambda item: (item.created_at_utc, item.recipe_id, item.revision_id),
            reverse=True,
        )
        return tuple(recipes[offset: offset + limit])

    def save_validation(self, project_id: str, validation: RecipeValidationView) -> RecipeValidationView:
        target = self.root(project_id) / "validations" / f"{validation.validation_id}.json"
        ensure_path_budget((target,), operation="save Statistics validation")
        target.write_text(validation.model_dump_json(indent=2), encoding="utf-8")
        return validation

    def load_validation(self, project_id: str, validation_id: str) -> RecipeValidationView:
        path = self._root_path(project_id) / "validations" / f"{validation_id}.json"
        if not path.exists():
            raise HeadGazeError(ErrorCode.STATISTICS_VALIDATION_STALE, f"Validation not found: {validation_id}")
        return RecipeValidationView.model_validate_json(path.read_text(encoding="utf-8"))

    def begin_dataset(self, project_id: str, recipe_id: str, revision_id: str) -> Path:
        staging = self.root(project_id) / ".staging" / f".stg_{new_ulid()}"
        ensure_path_budget((staging / "staging.json",), operation="stage Statistics dataset")
        staging.mkdir(parents=True, exist_ok=False)
        (staging / "staging.json").write_text(
            json.dumps(
                {
                    "staging_type": "statistics_dataset",
                    "recipe_id": recipe_id,
                    "revision_id": revision_id,
                    "created_at_utc": datetime.now(timezone.utc).isoformat(),
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        return staging

    def commit_dataset(self, staging_dir: Path, dataset: StatisticsDataset) -> StatisticsDataset:
        if not staging_dir.exists() or not staging_dir.is_dir():
            raise HeadGazeError(ErrorCode.STATISTICS_DATASET_NOT_FOUND, "Dataset staging directory is missing")
        project_root = self.root(dataset.project_id)
        target = project_root / "datasets" / dataset.dataset_id
        ensure_path_budget(
            (
                target / "manifest.json",
                target / "source_snapshot.json",
                target / "observations.parquet",
                target / "quality_report.parquet",
            ),
            operation="commit Statistics dataset",
        )
        if target.exists():
            raise HeadGazeError(ErrorCode.STATISTICS_DATASET_NOT_FOUND, f"Dataset already exists: {dataset.dataset_id}")
        committed = dataset.model_copy(
            update={
                "manifest_path": str(target / "manifest.json"),
                "source_snapshot_path": str(target / "source_snapshot.json"),
                "observations_path": str(target / "observations.parquet"),
                "cell_summaries_path": str(target / "cell_summaries.parquet"),
                "quality_report_path": str(target / "quality_report.parquet"),
                "analysis_long_path": str(target / "analysis_long.parquet"),
                "figure_specs_path": str(target / "figure_specs.json")
                if getattr(dataset, "figure_specs_path", None)
                else None,
                "analysis_cell_path": str(target / "analysis_cell.parquet")
                if getattr(dataset, "analysis_cell_path", None)
                else None,
                "unmapped_observations_path": str(target / "unmapped_observations.parquet")
                if getattr(dataset, "unmapped_observations_path", None)
                else None,
                "exclusion_report_path": str(target / "exclusion_report.parquet"),
                "data_dictionary_path": str(target / "data_dictionary.parquet"),
                "data_dictionary_json_path": str(target / "data_dictionary.json"),
            }
        )
        manifest = staging_dir / "manifest.json"
        manifest.write_text(committed.model_dump_json(indent=2), encoding="utf-8")
        (staging_dir / "staging.json").unlink(missing_ok=True)
        os.replace(staging_dir, target)
        return committed

    def load_dataset(self, project_id: str, dataset_id: str) -> StatisticsDataset:
        path = self._root_path(project_id) / "datasets" / dataset_id / "manifest.json"
        if not path.exists():
            raise HeadGazeError(ErrorCode.STATISTICS_DATASET_NOT_FOUND, f"Statistics dataset not found: {dataset_id}")
        return StatisticsDataset.model_validate_json(path.read_text(encoding="utf-8"))

    def commit_dataset_export_receipt(
        self,
        project_id: str,
        receipt: StatisticsDatasetExportReceipt,
    ) -> StatisticsDatasetExportReceipt:
        """Persist one immutable dataset-export receipt for project reopen.

        The exported bundle can live in a user-selected directory outside the
        project.  Keeping this small receipt index under the project means a
        reopened Page9 can show the latest export without re-reading source
        artifacts or relying on a widget's in-memory state.
        """

        if not self._is_safe_leaf(receipt.export_id):
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                "Invalid statistics export receipt ID.",
            )
        target = self.root(project_id) / "exports" / f"{receipt.export_id}.json"
        if target.exists():
            raise HeadGazeError(
                ErrorCode.STATISTICS_EXPORT_FAILED,
                f"Dataset export receipt already exists: {receipt.export_id}",
            )
        temporary = create_sibling_temp_path(target, operation="save Statistics export receipt")
        try:
            temporary.write_text(receipt.model_dump_json(indent=2), encoding="utf-8")
            os.replace(temporary, target)
        except OSError as error:
            raise HeadGazeError(
                ErrorCode.STATISTICS_EXPORT_FAILED,
                f"Unable to persist dataset export receipt: {receipt.export_id}",
            ) from error
        finally:
            temporary.unlink(missing_ok=True)
        return receipt

    def load_dataset_export_receipt(
        self,
        project_id: str,
        export_id: str,
    ) -> StatisticsDatasetExportReceipt:
        """Load one persisted dataset export receipt without creating files."""

        if not self._is_safe_leaf(export_id):
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                "Invalid statistics export receipt ID.",
            )
        path = self._root_path(project_id) / "exports" / f"{export_id}.json"
        if not path.exists():
            raise HeadGazeError(
                ErrorCode.STATISTICS_DATASET_NOT_FOUND,
                f"Statistics export receipt not found: {export_id}",
            )
        try:
            return StatisticsDatasetExportReceipt.model_validate_json(
                path.read_text(encoding="utf-8")
            )
        except Exception as error:
            raise HeadGazeError(
                ErrorCode.SOURCE_NOT_READABLE,
                f"Invalid statistics export receipt: {export_id}",
            ) from error

    def list_dataset_export_receipts(
        self,
        project_id: str,
        *,
        dataset_id: str | None = None,
        offset: int = 0,
        limit: int = 50,
    ) -> tuple[StatisticsDatasetExportReceipt, ...]:
        """Return persisted export receipts newest first, path-safe for DTOs."""

        if offset < 0 or limit < 1 or limit > 500:
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                "Dataset export receipt pagination must use offset >= 0 and limit 1..500.",
            )
        exports_dir = self._root_path(project_id) / "exports"
        if not exports_dir.exists():
            return ()
        receipts = []
        for path in exports_dir.glob("*.json"):
            try:
                receipt = StatisticsDatasetExportReceipt.model_validate_json(
                    path.read_text(encoding="utf-8")
                )
            except Exception:
                # A malformed historical receipt should not make the whole
                # Page9 reopen fail; direct lookup still reports the error.
                continue
            if dataset_id and receipt.dataset_id != dataset_id:
                continue
            receipts.append(receipt)
        receipts.sort(key=lambda item: item.created_at_utc, reverse=True)
        return tuple(receipts[offset: offset + limit])

    @staticmethod
    def _is_safe_leaf(value: str) -> bool:
        candidate = str(value or "")
        return bool(candidate) and Path(candidate).name == candidate and candidate not in {".", ".."}

    def commit_result_bundle(self, project_id: str, staging_dir: Path, bundle: StatisticsResultBundle) -> StatisticsResultBundle:
        if not staging_dir.exists() or not staging_dir.is_dir():
            raise HeadGazeError(ErrorCode.STATISTICS_EXPORT_FAILED, "Result bundle staging directory is missing")
        target = self.root(project_id) / "result_bundles" / bundle.result_bundle_id
        ensure_path_budget(
            (target / "result.json", target / "descriptive.parquet", target / "inference.parquet"),
            operation="commit Statistics result bundle",
        )
        if target.exists():
            raise HeadGazeError(ErrorCode.STATISTICS_EXPORT_FAILED, f"Result bundle already exists: {bundle.result_bundle_id}")
        committed = bundle.model_copy(
            update={
                "result_path": str(target / "result.json"),
                "descriptive_path": str(target / "descriptive.parquet"),
                "inference_path": str(target / "inference.parquet"),
                "figure_specs_path": str(target / "figure_specs.json"),
            }
        )
        (staging_dir / "result.json").write_text(committed.model_dump_json(indent=2), encoding="utf-8")
        (staging_dir / "staging.json").unlink(missing_ok=True)
        os.replace(staging_dir, target)
        return committed

    def begin_result_bundle(self, project_id: str, result_bundle_id: str) -> Path:
        staging = self.root(project_id) / ".staging" / f".stg_{new_ulid()}"
        ensure_path_budget((staging / "staging.json",), operation="stage Statistics result bundle")
        staging.mkdir(parents=True, exist_ok=False)
        (staging / "staging.json").write_text(
            json.dumps(
                {
                    "staging_type": "statistics_result_bundle",
                    "result_bundle_id": result_bundle_id,
                    "created_at_utc": datetime.now(timezone.utc).isoformat(),
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        return staging

    def load_result_bundle(self, project_id: str, result_bundle_id: str) -> StatisticsResultBundle:
        path = self._root_path(project_id) / "result_bundles" / result_bundle_id / "result.json"
        if not path.exists():
            raise HeadGazeError(ErrorCode.STATISTICS_DATASET_NOT_FOUND, f"Statistics result bundle not found: {result_bundle_id}")
        try:
            return StatisticsResultBundle.model_validate_json(path.read_text(encoding="utf-8"))
        except Exception as error:
            raise HeadGazeError(ErrorCode.SOURCE_NOT_READABLE, f"Invalid statistics result bundle: {result_bundle_id}") from error

    def list_datasets(self, project_id: str | None = None) -> tuple[str, ...]:
        roots = [self._root_path(project_id)] if project_id else list(self._statistics_roots())
        ids: list[str] = []
        for root in roots:
            datasets_dir = root / "datasets"
            if datasets_dir.exists():
                ids.extend(path.name for path in datasets_dir.iterdir() if path.is_dir() and (path / "manifest.json").exists())
        return tuple(sorted(ids))

    def abort_dataset(self, staging_dir: Path) -> None:
        if staging_dir.exists():
            shutil.rmtree(staging_dir, ignore_errors=True)

    def _statistics_roots(self):
        for project_dir in self._filesystem_store.projects_dir().iterdir():
            root = project_dir / "derived" / "statistics"
            if root.exists():
                yield root

