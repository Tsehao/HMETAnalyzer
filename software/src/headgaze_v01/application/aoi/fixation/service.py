"""Fixation-driven AOI mapping facade (stable YOLO V3 pipeline)."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from headgaze_v01.infrastructure.filesystem_store import FilesystemStore
from ..library_service import AoiLibraryService
from .contracts import WeightedMappingV3Config, WeightedMappingV3Run


ProgressCallback = Callable[[int, int, str], None]


class FixationAttributionService:
    """Entry point for the source-pinned V3 fixation → AOI mapping service.

    Every call builds a :class:`WeightedMappingV3Service` with the project's
    verified model-asset overrides; the service owns all filesystem and model
    access and is safe to execute from a ``TaskRunner`` worker.
    """

    def __init__(
        self,
        store: FilesystemStore,
        *,
        analysis_source_service: Any | None = None,
        model_asset_overrides: Mapping[str, str | Path] | None = None,
    ) -> None:
        self._store = store
        self._aoi_library_service = AoiLibraryService(store)
        self._analysis_source_service = analysis_source_service
        # Verified "model import" settings links (asset key -> local file).
        self._model_asset_overrides = dict(model_asset_overrides or {})

    def _v3_service(self):
        from .weighted_service_v3 import (
            WeightedMappingV3ModelAssetResolver,
            WeightedMappingV3Service,
        )

        return WeightedMappingV3Service(
            store=self._store,
            analysis_source_service=self._analysis_source_service,
            aoi_library_service=self._aoi_library_service,
            model_asset_resolver=WeightedMappingV3ModelAssetResolver(
                overrides=self._model_asset_overrides
            ),
        )

    def run_weighted_mapping_v3(
        self,
        project_id: str,
        recording_id: str,
        *,
        analysis_source_id: str = "original_scene",
        analysis_source_kind: str | None = None,
        config: WeightedMappingV3Config | Mapping[str, Any] | None = None,
        progress: ProgressCallback | None = None,
        cancellation: Any | None = None,
        event_run_id: str | None = None,
        aoi_ids: Sequence[str] | None = None,
        fixation_ids: Sequence[str | int] | None = None,
        frame_range: tuple[int, int] | None = None,
        prepared_scope: object | None = None,
    ) -> WeightedMappingV3Run:
        """Run stable V3 through its source-pinned production service."""
        return self._v3_service().run_weighted_mapping_v3(
            project_id=project_id,
            recording_id=recording_id,
            analysis_source_id=analysis_source_id,
            analysis_source_kind=analysis_source_kind,
            config=config,
            progress=progress,
            cancellation=cancellation,
            event_run_id=event_run_id,
            aoi_ids=aoi_ids,
            fixation_ids=fixation_ids,
            frame_range=frame_range,
            prepared_scope=prepared_scope,
        )

    def prepare_weighted_mapping_v3(
        self,
        project_id: str,
        recording_id: str,
        *,
        analysis_source_id: str = "original_scene",
        analysis_source_kind: str | None = None,
        config: object | None = None,
        event_run_id: str | None = None,
        aoi_ids: Sequence[str] | None = None,
        fixation_ids: Sequence[str | int] | None = None,
        frame_range: tuple[int, int] | None = None,
    ):
        """Validate a V3 run scope without creating a run artifact."""
        return self._v3_service().prepare_weighted_mapping_v3(
            project_id=project_id,
            recording_id=recording_id,
            analysis_source_id=analysis_source_id,
            analysis_source_kind=analysis_source_kind,
            config=config,
            event_run_id=event_run_id,
            aoi_ids=aoi_ids,
            fixation_ids=fixation_ids,
            frame_range=frame_range,
        )


__all__ = ["FixationAttributionService"]
