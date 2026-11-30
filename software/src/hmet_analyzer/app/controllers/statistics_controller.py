"""Qt orchestration for Statistics Analysis operations."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QObject, Signal

from hmet_analyzer.application.dto.common import ProgressView
from hmet_analyzer.application.dto.statistics import StatisticsExportRequestView
from hmet_analyzer.application.dto.statistics import (
    AnalysisDatasetExportRequestView,
    AnalysisDatasetPreviewRequestView,
)
from hmet_analyzer.application.errors import UserError
from hmet_analyzer.application.ports.cancellation_port import CancellationPort
from hmet_analyzer.application.ports.statistics_port import StatisticsPort
from hmet_analyzer.app.workers.task_runner import TaskHandle, TaskRunner
from PySide6.QtCore import QCoreApplication


class StatisticsController(QObject):
    """Keep storage and computation off widgets and reject late callbacks."""

    participants_loaded = Signal(tuple)
    recording_sources_loaded = Signal(tuple)
    metric_catalog_loaded = Signal(tuple)
    preset_catalog_loaded = Signal(tuple)

    recipe_saved = Signal(object)
    recipe_loaded = Signal(object)
    dataset_recipes_loaded = Signal(tuple)
    recipe_dirty_changed = Signal(bool)
    validation_progress = Signal(object)
    validation_updated = Signal(object)

    dataset_progress = Signal(str, object)
    dataset_materialized = Signal(object)
    dataset_summary_loaded = Signal(object)
    dataset_readiness_loaded = Signal(object)
    dataset_summaries_loaded = Signal(tuple)
    dataset_export_receipts_loaded = Signal(tuple)
    dataset_preview_loaded = Signal(object)
    calculation_progress = Signal(str, object)
    result_bundle_ready = Signal(object)
    group_compatibility_updated = Signal(object)
    group_result_ready = Signal(object)
    export_progress = Signal(str, object)
    export_finished = Signal(object)

    task_cancelled = Signal(str)
    error_occurred = Signal(object)

    def __init__(
        self,
        port: StatisticsPort,
        task_runner: TaskRunner,
        cancellation_factory: Callable[[], CancellationPort | None],
    ) -> None:
        super().__init__()
        self.port = port
        self.runner = task_runner
        self._cancellation_factory = cancellation_factory
        self._handles: dict[str, TaskHandle] = {}
        self._project_id: str | None = None
        self._participant_id: str | None = None
        self._generation = 0

    def set_context(self, project_id: str | None, participant_id: str | None = None) -> None:
        self._generation += 1
        self._project_id = project_id
        self._participant_id = participant_id

    def load_metric_catalog(self, capabilities: tuple[str, ...] | None = None) -> None:
        try:
            catalog = (
                self.port.list_metric_catalog()
                if capabilities is None
                else self.port.list_metric_catalog(capabilities)
            )
            self.metric_catalog_loaded.emit(tuple(catalog))
        except Exception as error:
            self.error_occurred.emit(self._as_user_error(error))

    def load_preset_catalog(self, capabilities: tuple[str, ...] | None = None) -> None:
        try:
            catalog = (
                self.port.list_presets()
                if capabilities is None
                else self.port.list_presets(capabilities)
            )
            self.preset_catalog_loaded.emit(tuple(catalog))
        except Exception as error:
            self.error_occurred.emit(self._as_user_error(error))

    def load_participants(self, project_id: str) -> TaskHandle:
        generation = self._generation

        def work():
            return self.port.list_participants(project_id)

        return self._submit(
            work,
            task_id=f"statistics_participants_{project_id}",
            generation=generation,
            on_success=lambda value: self.participants_loaded.emit(tuple(value)),
        )

    def load_project_recording_sources(self, project_id: str) -> TaskHandle:
        """Load every project recording's statistics sources off the UI thread.

        The multi-recording Page9 workflow selects recordings directly;
        participant remains optional provenance on each snapshot.
        """
        self._participant_id = None
        generation = self._generation

        def work():
            return self.port.list_project_recording_sources(project_id)

        return self._submit(
            work,
            task_id=f"statistics_sources_{project_id}_project",
            generation=generation,
            on_success=self._sources_loaded,
        )

    def _sources_loaded(self, value) -> None:
        """Publish sources and refresh metric/preset availability for them."""

        sources = tuple(value or ())
        self.recording_sources_loaded.emit(sources)
        capabilities = tuple(
            sorted(
                {
                    str(capability)
                    for source in sources
                    for capability in (getattr(source, "capabilities", ()) or ())
                    if str(capability).strip()
                }
            )
        )
        if not capabilities:
            return
        # Older test/demonstration ports may not yet accept the optional
        # capability argument.  Keep those integrations working while the
        # V01 adapter receives the source-aware projection.
        list_metrics = getattr(self.port, "list_metric_catalog", None)
        if callable(list_metrics):
            try:
                metrics = list_metrics(capabilities)
            except TypeError:
                metrics = list_metrics()
            except Exception as error:
                self.error_occurred.emit(self._as_user_error(error))
            else:
                self.metric_catalog_loaded.emit(tuple(metrics))
        list_presets = getattr(self.port, "list_presets", None)
        if callable(list_presets):
            try:
                presets = list_presets(capabilities)
            except TypeError:
                presets = list_presets()
            except Exception as error:
                self.error_occurred.emit(self._as_user_error(error))
            else:
                self.preset_catalog_loaded.emit(tuple(presets))

    def save_dataset_recipe(self, recipe) -> Any:
        try:
            saved = self.port.save_dataset_recipe(recipe)
            self.recipe_saved.emit(saved)
            self.recipe_dirty_changed.emit(False)
            return saved
        except Exception as error:
            self.error_occurred.emit(self._as_user_error(error))
            return None

    def validate_dataset_recipe(self, recipe) -> TaskHandle:
        generation = self._generation

        def work():
            return self.port.validate_dataset_recipe(recipe, self._progress_sink("statistics_validate"), None)

        return self._submit(
            work,
            task_id=f"statistics_validate_{recipe.revision_id}",
            generation=generation,
            on_success=lambda value: self.validation_updated.emit(value),
        )

    def materialize_dataset(self, recipe, validation_id: str) -> TaskHandle:
        generation = self._generation
        cancellation = self._cancellation_factory()

        def work():
            return self.port.materialize_dataset(
                recipe,
                validation_id,
                self._progress_sink("statistics_dataset"),
                cancellation,
            )

        return self._submit(
            work,
            task_id=f"statistics_dataset_{recipe.revision_id}",
            generation=generation,
            cancellation=cancellation,
            on_success=lambda value: self.dataset_materialized.emit(value),
        )

    def load_dataset_summary(self, project_id: str, dataset_id: str) -> TaskHandle:
        """Load an immutable, path-free dataset summary off the UI thread."""

        generation = self._generation

        def work():
            return self.port.get_dataset_summary(project_id, dataset_id)

        return self._submit(
            work,
            task_id=f"statistics_dataset_summary_{dataset_id}",
            generation=generation,
            on_success=self._summary_loaded,
        )

    def _summary_loaded(self, value) -> None:
        """Publish the summary and refresh its dataset-shape readiness.

        Page9 historically loaded only the manifest summary on reopen.  The
        summary is intentionally path-free, so the follow-up readiness call is
        the single place that adds duplicate-key/grid/unmapped findings
        without making widgets inspect Parquet files.  Older test/demo ports
        that predate this optional method still receive the summary normally.
        """

        self.dataset_summary_loaded.emit(value)
        self._request_dataset_readiness(value)

    def load_dataset_readiness(self, project_id: str, dataset_id: str) -> TaskHandle:
        """Load Page9 shape/QC findings without invoking computation."""

        generation = self._generation

        def work():
            return self.port.get_dataset_readiness(project_id, dataset_id)

        return self._submit(
            work,
            task_id=f"statistics_dataset_readiness_{dataset_id}",
            generation=generation,
            on_success=lambda value: self.dataset_readiness_loaded.emit(value),
        )

    def load_dataset_recipe(
        self,
        project_id: str,
        recipe_id: str,
        revision_id: str,
    ) -> TaskHandle:
        """Reload a persisted recipe revision off the UI thread."""

        generation = self._generation
        task_id = f"statistics_recipe_{recipe_id}_{revision_id}"
        # Dataset summaries and recipe listings are restored independently on
        # project activation.  They can both point at the same latest recipe
        # before the first worker has finished; coalesce that read instead of
        # asking TaskRunner to accept a duplicate task ID.
        existing = self._handles.get(task_id)
        if existing is not None:
            return existing

        def work():
            return self.port.load_dataset_recipe(project_id, recipe_id, revision_id)

        return self._submit(
            work,
            task_id=task_id,
            generation=generation,
            on_success=lambda value: self.recipe_loaded.emit(value),
        )

    def load_dataset_recipes(
        self,
        project_id: str,
        *,
        offset: int = 0,
        limit: int = 50,
    ) -> TaskHandle:
        """Load saved recipe revisions without blocking the Qt thread."""

        generation = self._generation

        def work():
            return self.port.list_dataset_recipes(
                project_id,
                offset=offset,
                limit=limit,
            )

        return self._submit(
            work,
            task_id=f"statistics_dataset_recipes_{project_id}_{offset}",
            generation=generation,
            on_success=lambda value: self.dataset_recipes_loaded.emit(tuple(value)),
        )

    def load_dataset_summaries(
        self,
        project_id: str,
        *,
        offset: int = 0,
        limit: int = 50,
    ) -> TaskHandle:
        """Load persisted dataset summaries for the current project."""

        generation = self._generation

        def work():
            return self.port.list_dataset_summaries(
                project_id,
                offset=offset,
                limit=limit,
            )

        return self._submit(
            work,
            task_id=f"statistics_dataset_summaries_{project_id}_{offset}",
            generation=generation,
            on_success=self._summaries_loaded,
        )

    def _summaries_loaded(self, value) -> None:
        """Publish persisted summaries and check the newest dataset's shape."""

        values = tuple(value or ())
        self.dataset_summaries_loaded.emit(values)
        if values:
            self._request_dataset_readiness(values[0])

    def _request_dataset_readiness(self, value) -> None:
        """Schedule a readiness check when the connected port supports it."""

        if not callable(getattr(self.port, "get_dataset_readiness", None)):
            return
        project_id = str(getattr(value, "project_id", "") or "")
        dataset_id = str(getattr(value, "dataset_id", "") or "")
        if project_id and dataset_id:
            self.load_dataset_readiness(project_id, dataset_id)

    def load_dataset_export_receipts(
        self,
        project_id: str,
        *,
        dataset_id: str | None = None,
        offset: int = 0,
        limit: int = 50,
    ) -> TaskHandle:
        """Load persisted dataset-export receipts after a project reopen."""

        generation = self._generation

        def work():
            return self.port.list_dataset_export_receipts(
                project_id,
                dataset_id=dataset_id,
                offset=offset,
                limit=limit,
            )

        return self._submit(
            work,
            task_id=f"statistics_dataset_export_receipts_{project_id}_{offset}",
            generation=generation,
            on_success=lambda value: self.dataset_export_receipts_loaded.emit(tuple(value)),
        )

    def load_dataset_preview(
        self,
        project_id: str,
        dataset_id: str,
        *,
        offset: int = 0,
        limit: int = 100,
        columns: tuple[str, ...] | None = None,
        representation: str = "",
    ) -> TaskHandle:
        """Load a bounded preview page through the StatisticsPort boundary."""

        generation = self._generation

        def work():
            return self.port.get_dataset_preview(
                project_id,
                dataset_id,
                offset=offset,
                limit=limit,
                columns=columns,
                representation=representation,
            )

        return self._submit(
            work,
            task_id=f"statistics_dataset_preview_{dataset_id}_{offset}",
            generation=generation,
            on_success=lambda value: self.dataset_preview_loaded.emit(value),
        )

    def load_dataset_preview_request(
        self,
        request: AnalysisDatasetPreviewRequestView,
    ) -> TaskHandle:
        """Route a Page9 preview command without exposing backend contracts."""

        return self.load_dataset_preview(
            request.project_id,
            request.dataset_id,
            offset=request.offset,
            limit=request.limit,
            columns=request.columns,
            representation=str(getattr(request, "representation", "") or ""),
        )

    def compute_results(self, request) -> TaskHandle:
        generation = self._generation
        cancellation = self._cancellation_factory()

        def work():
            return self.port.compute_results(request, self._progress_sink("statistics_compute"), cancellation)

        return self._submit(
            work,
            task_id=f"statistics_compute_{request.computation_id}",
            generation=generation,
            cancellation=cancellation,
            on_success=lambda value: self.result_bundle_ready.emit(value),
        )

    def export_dataset(self, project_id: str, dataset_id: str, options) -> TaskHandle:
        """Export a materialized dataset without invoking legacy computation."""

        generation = self._generation
        cancellation = self._cancellation_factory()

        def work():
            return self.port.export_dataset(
                project_id,
                dataset_id,
                options,
                self._progress_sink("statistics_export"),
                cancellation,
            )

        return self._submit(
            work,
            task_id=f"statistics_dataset_export_{dataset_id}",
            generation=generation,
            cancellation=cancellation,
            on_success=lambda value: self.export_finished.emit(value),
        )

    def export_dataset_request(
        self,
        request: AnalysisDatasetExportRequestView,
    ) -> TaskHandle:
        """Route a Page9 dataset-only export command."""

        return self.export_dataset(
            request.project_id,
            request.dataset_id,
            request.options,
        )

    def validate_group_membership(self, dataset_ids: tuple[str, ...]) -> None:
        try:
            self.group_compatibility_updated.emit(self.port.validate_group_membership(dataset_ids))
        except Exception as error:
            self.error_occurred.emit(self._as_user_error(error))

    def compute_group_results(self, request) -> TaskHandle:
        generation = self._generation
        cancellation = self._cancellation_factory()

        def work():
            return self.port.compute_group_results(request, self._progress_sink("statistics_group"), cancellation)

        return self._submit(
            work,
            task_id=f"statistics_group_{request.computation_id}",
            generation=generation,
            cancellation=cancellation,
            on_success=lambda value: self.group_result_ready.emit(value),
        )

    def export_result_bundle(self, request: StatisticsExportRequestView) -> TaskHandle:
        generation = self._generation
        cancellation = self._cancellation_factory()

        def work():
            return self.port.export_result_bundle(request, self._progress_sink("statistics_export"), cancellation)

        return self._submit(
            work,
            task_id=f"statistics_export_{request.result_bundle_id}",
            generation=generation,
            cancellation=cancellation,
            on_success=lambda value: self.export_finished.emit(value),
        )

    def cancel(self, task_id: str) -> None:
        handle = self._handles.get(task_id)
        if handle is not None:
            handle.cancel()

    def _progress_sink(self, task_id: str):
        def sink(progress: ProgressView) -> None:
            if progress.task_id != task_id:
                progress = ProgressView(task_id=task_id, stage=progress.stage, completed=progress.completed, total=progress.total, percent=progress.percent, message=progress.message)
            if task_id == "statistics_validate":
                self.validation_progress.emit(progress)
            elif task_id == "statistics_dataset":
                self.dataset_progress.emit(task_id, progress)
            elif task_id in {"statistics_compute", "statistics_group"}:
                self.calculation_progress.emit(task_id, progress)
            elif task_id == "statistics_export":
                self.export_progress.emit(task_id, progress)

        return sink

    def _submit(
        self,
        work,
        *,
        task_id: str,
        generation: int,
        cancellation: CancellationPort | None = None,
        on_success=None,
        on_progress=None,
    ) -> TaskHandle:
        def succeeded(_task_id: str, value: Any) -> None:
            self._handles.pop(_task_id, None)
            if generation != self._generation:
                return
            if on_success:
                on_success(value)

        def failed(_task_id: str, error: Any) -> None:
            self._handles.pop(_task_id, None)
            if generation == self._generation:
                self.error_occurred.emit(self._as_user_error(error))

        def cancelled(_task_id: str) -> None:
            self._handles.pop(_task_id, None)
            self.task_cancelled.emit(_task_id)

        handle = self.runner.submit(
            work,
            task_id=task_id,
            cancellation=cancellation,
            on_succeeded=succeeded,
            on_failed=failed,
            on_cancelled=cancelled,
            on_progress=on_progress,
        )
        self._handles[task_id] = handle
        return handle

    @staticmethod
    def _as_user_error(error: Any) -> UserError:
        if isinstance(error, UserError):
            return error
        return UserError(
            code=getattr(getattr(error, "code", None), "value", "STATISTICS_FAILED"),
            title=QCoreApplication.translate("StatisticsController", "Statistical analysis failed"),
            message=str(error),
            retryable=False,
            technical_detail=type(error).__name__,
        )
