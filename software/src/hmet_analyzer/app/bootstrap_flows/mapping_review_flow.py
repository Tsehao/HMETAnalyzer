"""ApplicationBootstrap mixin: hand a finished AOI mapping batch to AOI Review.

Split out of ``hmet_analyzer.app.bootstrap``. Methods run on the
ApplicationBootstrap instance and use attributes created in its ``__init__``.
"""

from __future__ import annotations

from hmet_analyzer.app.navigation.route_ids import PrimaryRoute
from hmet_analyzer.app.pages.analysis.analysis_pages import AnalysisPage


class MappingReviewFlowMixin:
    """Remember the last finished mapping batch and open AOI Review for it."""

    def _on_mapping_batch_finished(self, result: object) -> None:
        """Remember which recordings the finished AOI batch mapped."""
        context = self.project_context.current_context
        runs = (
            tuple(result.get("runs", ()))
            if isinstance(result, dict)
            else tuple(getattr(result, "runs", ()))
        )
        if context is None or not context.project_id:
            self._mapping_review_context = None
            self.analysis_workspace.run_monitor_page.set_review_available(False)
            return

        identities: list[tuple[str, str]] = []
        seen_recordings: set[str] = set()
        for run in runs:
            if isinstance(run, dict):
                recording_id = str(run.get("recording_id") or "")
                run_id = str(run.get("run_id") or "")
            else:
                recording_id = str(getattr(run, "recording_id", "") or "")
                run_id = str(getattr(run, "run_id", "") or "")
            if recording_id and run_id and recording_id not in seen_recordings:
                identities.append((recording_id, run_id))
                seen_recordings.add(recording_id)

        if not identities:
            self._mapping_review_context = None
            self.analysis_workspace.run_monitor_page.set_review_available(False)
            return

        batch_id = str(
            result.get("batch_id", "")
            if isinstance(result, dict)
            else getattr(result, "batch_id", "")
        )
        self._mapping_review_context = (
            context.project_id,
            batch_id,
            tuple(identities),
        )
        self.analysis_workspace.run_monitor_page.set_review_available(True)

    def _open_aoi_review_page(self, recording_id: str | None = None) -> None:
        """Show Analysis › AOI Review, optionally selecting ``recording_id``."""
        self.router.navigate(PrimaryRoute.ANALYSIS)
        if self.router.current_route is not PrimaryRoute.ANALYSIS:
            return  # blocked (no project) - the route guard already informed the user
        self.analysis_workspace.switch_sub_page(AnalysisPage.AOI_REVIEW)
        if not recording_id:
            return
        page = self.analysis_workspace.aoi_review_page
        known = {str(item.get("id")) for item in (getattr(page, "recordings", None) or ())}
        if recording_id in known:
            page.set_current_recording(recording_id)
            page.recording_selected.emit(recording_id)

    def _open_mapping_review(self) -> None:
        """Run Monitor “Open review”: AOI Review on the batch's first recording."""
        context = self._mapping_review_context
        if context is None or not context[2]:
            return
        _project_id, _batch_id, identities = context
        recording_id, _run_id = identities[0]
        self._open_aoi_review_page(recording_id)

    def _on_mapping_review_route_changed(self, _old_route: str, new_route: str) -> None:
        """Release the Epoch labeling session when leaving Analysis."""
        if new_route != PrimaryRoute.ANALYSIS.value:
            self.epoch_labeling_controller.deactivate()
