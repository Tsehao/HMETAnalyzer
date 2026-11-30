"""ApplicationBootstrap mixin: Results / Statistics.

Results/Statistics (Page9) wiring and lazy project-level source loading.

Split out of ``hmet_analyzer.app.bootstrap``. Methods run on the
ApplicationBootstrap instance and use attributes created in its ``__init__``.
"""

from __future__ import annotations

from hmet_analyzer.app.bootstrap_flows.statistics_pipeline import StatisticsDatasetPipeline
from hmet_analyzer.app.navigation.route_ids import PrimaryRoute
from hmet_analyzer.app.pages.analysis.analysis_pages import AnalysisPage


class StatisticsFlowMixin:
    """Results/Statistics (Page9) wiring and lazy project-level source loading."""

    def _setup_statistics_flow(self) -> None:
        page = self.results_workspace
        controller = self.statistics_controller
        page.bind_statistics_controller(controller)
        page.participant_selected.connect(self._load_statistics_sources)
        page.recording_sources_retry_requested.connect(
            self._retry_statistics_sources
        )
        page.analysis_source_changed.connect(self._set_analysis_source)
        page.recipe_save_requested.connect(controller.save_dataset_recipe)
        page.recipe_validate_requested.connect(controller.validate_dataset_recipe)
        self._statistics_pipeline = StatisticsDatasetPipeline(controller, page)
        page.dataset_create_requested.connect(self._statistics_pipeline.request_build)
        page.dataset_preview_requested.connect(self._statistics_pipeline.request_preview)
        page.dataset_export_requested.connect(self._statistics_pipeline.request_export)
        page.epoch_navigation_requested.connect(self._navigate_to_epoch_labeling)
        self.analysis_workspace.epoch_labeling_page.statistics_navigation_requested.connect(
            self._navigate_to_statistics_from_epoch
        )
        controller.dataset_materialized.connect(self._load_statistics_dataset_summary)
        controller.dataset_summaries_loaded.connect(self._load_latest_statistics_recipe)
        controller.dataset_recipes_loaded.connect(self._load_latest_statistics_recipe)
        controller.error_occurred.connect(self._show_statistics_error)

    def _navigate_to_epoch_labeling(self) -> None:
        """Switch to Analysis workspace and open Epoch Labeling subpage."""
        if hasattr(self, "analysis_workspace"):
            self.analysis_workspace.switch_sub_page(AnalysisPage.EPOCH)
        if hasattr(self, "router"):
            self.router.navigate(PrimaryRoute.ANALYSIS)

    def _navigate_to_statistics_from_epoch(self) -> None:
        """Refresh the active project's source catalog, then open Results."""
        project_id = str(self.state.active_project_id or "").strip()
        if project_id:
            self.statistics_controller.set_context(project_id)
            self.results_workspace.begin_recording_sources_loading()
            self._load_project_statistics_sources(project_id)
        self.router.navigate(PrimaryRoute.RESULTS)

    def _load_statistics_dataset_summary(self, dataset_view) -> None:
        """Refresh Page9 counts from the committed manifest after materialize."""

        dataset = getattr(dataset_view, "dataset", dataset_view)
        project_id = str(getattr(dataset, "project_id", "") or "")
        dataset_id = str(getattr(dataset, "dataset_id", "") or "")
        if project_id and dataset_id:
            self.statistics_controller.load_dataset_summary(project_id, dataset_id)

    def _load_latest_statistics_recipe(self, summaries) -> None:
        """Restore the latest saved recipe after a project is reopened."""

        values = tuple(summaries or ())
        if not values:
            return
        summary = values[0]
        summary = getattr(summary, "recipe", None) or getattr(summary, "summary", None) or summary
        project_id = str(getattr(summary, "project_id", "") or "")
        recipe_id = str(getattr(summary, "recipe_id", "") or "")
        revision_id = str(
            getattr(summary, "recipe_revision_id", None)
            or getattr(summary, "revision_id", "")
            or ""
        )
        if project_id and recipe_id and revision_id:
            self.statistics_controller.load_dataset_recipe(
                project_id,
                recipe_id,
                revision_id,
            )

    def _load_statistics_sources(self, participant_id: str) -> None:
        project_id = self.state.active_project_id
        # Page9 is project-scoped: recording inclusion must show every
        # recording in the active project.  The old participant callback
        # reloaded only the first participant and hid the remaining rows.
        # Keep the signal for legacy callers, but always reload the project
        # catalog when it is emitted.
        if project_id:
            self.statistics_controller.set_context(project_id)
            self.results_workspace.begin_recording_sources_loading()
            self._load_project_statistics_sources(project_id)

    def _retry_statistics_sources(self) -> None:
        """Retry the project-wide source check from the visible Page9 state."""

        project_id = self.state.active_project_id
        if not project_id:
            return
        self.statistics_controller.set_context(project_id)
        self.results_workspace.begin_recording_sources_loading()
        self._load_project_statistics_sources(project_id)

    def _load_project_statistics_sources(self, project_id: str):
        """Track project-source errors without misclassifying other Statistics errors."""
        try:
            handle = self.statistics_controller.load_project_recording_sources(project_id)
        except Exception as error:
            self.results_workspace.set_recording_sources_error(str(error))
            return None
        if handle is not None:
            handle.signals.failed.connect(
                self.results_workspace.recording_sources_task_failed
            )
        return handle

    def _on_primary_route_changed(self, _old_route: str, new_route: str) -> None:
        """Load the project-wide statistics sources on first Results entry.

        The scan is a multi-second read over every recording; running it in
        the project-open burst starved the GUI thread during the exact
        window the user starts switching pages.  Results owns its loading
        state (``begin_recording_sources_loading``) so a lazy start is
        indistinguishable from the previous eager one there.
        """
        if new_route != str(PrimaryRoute.RESULTS):
            return
        project_id = self.state.active_project_id
        if not project_id:
            return
        if getattr(self, "_statistics_sources_in_flight", False):
            return
        self._statistics_sources_loaded_project = project_id
        self._statistics_sources_in_flight = True
        self.statistics_controller.set_context(project_id)
        self.results_workspace.begin_recording_sources_loading()
        handle = self._load_project_statistics_sources(project_id)
        if handle is not None and hasattr(handle, "signals"):
            for sig_name in ("succeeded", "failed", "cancelled"):
                sig = getattr(handle.signals, sig_name, None)
                if sig is not None:
                    sig.connect(lambda *_a: setattr(self, "_statistics_sources_in_flight", False))
        else:
            self._statistics_sources_in_flight = False

    def _show_statistics_error(self, error) -> None:
        # Keep the Results route non-modal for validation/configuration errors;
        # the page displays the actionable message in its validation area.
        msg = getattr(error, "message", str(error))
        if hasattr(self.results_workspace, "set_validation_message"):
            self.results_workspace.set_validation_message(msg)
        else:
            self.results_workspace.validation_label.setText(msg)
