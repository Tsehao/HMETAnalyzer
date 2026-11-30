"""Single-route dispatch for the Page6 AOI Mapping action (Composite → V3)."""

from __future__ import annotations

from typing import Any

from hmet_analyzer.application.errors import UserError
from PySide6.QtCore import QCoreApplication


def dispatch_page6_aoi_mapping(
    aoi_controller: Any,
    aoi_page: Any,
    batch_controller: Any | None = None,
) -> None:
    """Route Page6 AOI Mapping through the Composite mapping pipeline."""
    return dispatch_composite_aoi_mapping(
        aoi_controller=aoi_controller,
        aoi_page=aoi_page,
        batch_controller=batch_controller,
    )


def dispatch_composite_aoi_mapping(
    aoi_controller: Any,
    aoi_page: Any,
    batch_controller: Any | None = None,
) -> None:
    """Route composite AOI mapping using the run control's selected recordings."""
    selected_ids = tuple(
        getattr(aoi_page, "selected_recording_ids", lambda: ())()
        or ()
    )
    if not selected_ids:
        aoi_controller.error_occurred.emit(UserError(
            code="AOI_BATCH_SCOPE_EMPTY",
            title=QCoreApplication.translate("AoiMappingDispatch", "No recording selected"),
            message=QCoreApplication.translate("AoiMappingDispatch", "Check at least one recording to run mapping in the recording selection."),
            retryable=False,
        ))
        return

    settings_fn = getattr(aoi_page, "mapping_plan_settings", getattr(aoi_page, "mapping_v3_settings", None))
    aoi_ids_fn = getattr(aoi_page, "enabled_mapping_aoi_ids", getattr(aoi_page, "mapping_aoi_ids", None))
    config = settings_fn() if callable(settings_fn) else None
    # AOI scope is resolved per *selected* recording, never from the workspace's
    # active recording shown in the left list.
    aoi_ids: tuple[str, ...] = ()
    if callable(aoi_ids_fn):
        for rid in selected_ids:
            aoi_ids = aoi_ids + tuple(aoi_ids_fn(rid) or ())
        aoi_ids = tuple(dict.fromkeys(aoi_ids))

    project_id = str(
        getattr(aoi_controller, "_active_project_id", "")
        or getattr(aoi_page, "_project_id", "")
        or ""
    ).strip()

    if hasattr(aoi_controller, "start_batch_composite_mapping"):
        aoi_controller.start_batch_composite_mapping(
            project_id=project_id,
            recording_ids=selected_ids,
            config=config,
            aoi_ids=aoi_ids,
            batch_controller=batch_controller,
        )
    elif (
        hasattr(aoi_controller, "start_composite_mapping")
        and callable(
            getattr(getattr(aoi_controller, "_port", None), "run_composite_mapping", None)
        )
    ):
        aoi_controller.start_composite_mapping(
            config=config,
            aoi_ids=aoi_ids,
            recording_id=selected_ids[0],
        )
    else:
        aoi_controller.error_occurred.emit(UserError(
            code="AOI_COMPOSITE_MAPPING_PIPELINE_UNAVAILABLE",
            title=QCoreApplication.translate("AoiMappingDispatch", "Composite mapping unavailable"),
            message=QCoreApplication.translate("AoiMappingDispatch", "The current backend provides no composite mapping interface; the task was not started."),
            retryable=False,
        ))


__all__ = ["dispatch_page6_aoi_mapping", "dispatch_composite_aoi_mapping"]
