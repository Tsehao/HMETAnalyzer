"""ApplicationBootstrap mixin: Analysis sub-page activation.

Analysis sub-page activation: what loads when a sub page becomes visible.

Split out of ``hmet_analyzer.app.bootstrap``. Methods run on the
ApplicationBootstrap instance and use attributes created in its ``__init__``.
Per-page load/teardown logic lives in ``page_coordinators``.
"""

from __future__ import annotations

from hmet_analyzer.app.bootstrap_flows.page_coordinators import AnalysisPageCoordinators


class AnalysisNavigationMixin:
    """Analysis sub-page activation: what loads when a sub page becomes visible."""

    def _ensure_analysis_page_coordinators(self) -> AnalysisPageCoordinators:
        """Return the Analysis sub-page coordinators, creating them once."""
        coordinators = getattr(self, "_analysis_page_coordinators", None)
        if coordinators is None:
            coordinators = AnalysisPageCoordinators(self)
            self._analysis_page_coordinators = coordinators
        return coordinators

    def _on_analysis_sub_page_changed(self, index: int) -> None:
        """Refresh Review provenance or prepare mapping when a page activates.

        Deactivation runs now; activation runs one event-loop turn later so the
        new page paints first.
        """
        self._ensure_analysis_page_coordinators().dispatch(index)

    def _activate_analysis_sub_page_now(self, index: int) -> None:
        """Synchronous variant of ``_on_analysis_sub_page_changed`` for tests and tools.

        Runs deactivation and activation in the same call, with no timer.
        """
        self._ensure_analysis_page_coordinators().dispatch(index, deferred=False)

    def _deferred_load_aoi_review(self) -> None:
        """Deferred load for Review page activation so the UI paints immediately."""
        self._refresh_aoi_review_mapping_availability()
        review_page = self.analysis_workspace.aoi_review_page
        recording_id = str(
            getattr(review_page, "_page6_current_recording_id", "") or ""
        ).strip()
        if (
            recording_id
            and review_page.review_recording_available(recording_id)
            and not review_page.review_version_context_loading
            and not review_page.review_version_context_loaded
        ):
            self._load_aoi_review_recording(recording_id)
        self._load_page7_review_drafts_for_project()
        self._load_aoi_review_frame_data()
