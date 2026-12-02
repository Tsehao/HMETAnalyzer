"""Photo-trained YOLO: model status, training, preview and confirmation (engine facade).

The GPU gate is process-wide (``PROCESS_GPU_GATE``), so engines of different projects share it.
Each engine owns one PhotoYoloService.  The composite mapping service receives that service, and
both mapping and preview hold ``gate.mapping()`` for their run.
Heavy modules (OpenCV, the composite and V3 services) are imported inside the methods, so
``import headgaze_v01`` does not load them.
"""

from __future__ import annotations

import threading
from typing import Any, Callable, Optional

from headgaze_v01.api.errors import ErrorCode, HeadGazeError
from headgaze_v01.domain.text import QT_TRANSLATE_NOOP, CoreText

# Guards the lazy creation of the shared gate and service (re-entrant: the service needs the gate).
_PHOTO_INIT_LOCK = threading.RLock()


class PhotoYoloFacade:
    """Engine methods for the photo-trained model.  Expects the engine's store, library and asset overrides."""

    @property
    def photo_gate(self):
        from headgaze_v01.application.aoi.photo_yolo.service import PROCESS_GPU_GATE

        return PROCESS_GPU_GATE

    @property
    def photo_yolo_service(self):
        from headgaze_v01.application.aoi.photo_yolo.service import PhotoYoloService

        with _PHOTO_INIT_LOCK:
            service = self.__dict__.get("_photo_yolo_service")
            if service is None:
                service = PhotoYoloService(
                    self.store,
                    self.aoi_library_service,
                    base_weights_resolver=self._photo_base_weights,
                    gpu_gate=self.photo_gate,
                )
                self._photo_yolo_service = service
            return service

    def _source_image_size(self, project_id: str, recording_id: str, analysis_source_id: str):
        """Frame size of the analysis source, as the composite run uses it; None when unknown."""
        from headgaze_v01.api.contracts import ResolveAnalysisSourceRequest

        try:
            dto = self.analysis_source_service.resolve_source(
                ResolveAnalysisSourceRequest(
                    project_id=project_id,
                    recording_id=recording_id,
                    source_id=analysis_source_id,
                )
            )
        except Exception:
            return None
        width = int(getattr(dto, "width_px", 0) or 0)
        height = int(getattr(dto, "height_px", 0) or 0)
        return (width, height) if width > 0 and height > 0 else None

    def _photo_base_weights(self):
        from headgaze_v01.application.aoi.fixation.contracts import WeightedMappingV3Config
        from headgaze_v01.application.aoi.fixation.weighted_service_v3 import WeightedMappingV3ModelAssetResolver

        resolver = WeightedMappingV3ModelAssetResolver(overrides=self.model_asset_overrides)
        return resolver.resolve(WeightedMappingV3Config()).yolo_checkpoint

    def get_photo_model_status(self, project_id: str, aoi_ids: Optional[list[str]] = None) -> dict[str, Any]:
        aois = self.aoi_library_service.list_aois(project_id)
        status = self.photo_yolo_service.status(project_id, aois, aoi_ids)
        payload = status.model_dump(mode="json")
        payload["pending_preview"] = (
            self.photo_yolo_service.preview_for(project_id, status.pending_revision_id)
            if status.pending_revision_id
            else None
        )
        return payload

    def train_photo_model(
        self,
        project_id: str,
        *,
        assume_no_overlap: bool,
        progress_callback: Optional[Callable[[int, int, str], None]] = None,
        cancellation: Any | None = None,
    ) -> dict[str, Any]:
        manifest = self.photo_yolo_service.train(
            project_id,
            assume_no_overlap=assume_no_overlap,
            progress=progress_callback,
            cancellation=cancellation,
        )
        return manifest.model_dump(mode="json")

    def build_photo_model_preview(
        self,
        project_id: str,
        revision_id: str,
        recording_id: str,
        *,
        analysis_source_id: str = "original_scene",
        event_run_id: Optional[str] = None,
        progress_callback: Optional[Callable[[int, int, str], None]] = None,
        cancellation: Any | None = None,
    ) -> dict[str, Any]:
        from headgaze_v01.application.aoi.composite.service import _is_cancellation_requested
        from headgaze_v01.application.aoi.composite.source_inputs import CompositeSourceInputLoader
        from headgaze_v01.application.aoi.photo_yolo.cuda_cache import release_cuda_cache
        from headgaze_v01.application.aoi.photo_yolo.model_store import PhotoModelStore
        from headgaze_v01.application.aoi.photo_yolo.preview import build_preview, fixation_frames_for_preview

        service = self.photo_yolo_service
        with self.photo_gate.mapping():
            manifest, weights = service.open_revision(project_id, revision_id)
            image_size = self._source_image_size(project_id, recording_id, analysis_source_id)
            inputs = CompositeSourceInputLoader(self.store).load_composite_inputs(
                project_id,
                recording_id,
                analysis_source_id=analysis_source_id,
                event_run_id=event_run_id,
                image_size=image_size,
            )
            fixation_frames = fixation_frames_for_preview(inputs)
            if not fixation_frames:
                raise HeadGazeError(
                    ErrorCode.SOURCE_NOT_READABLE,
                    CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "No fixation with valid gaze is available for the preview.")),
                    recoverable=True,
                )
            aois = self.aoi_library_service.list_aois(project_id)
            enabled = {a.aoi_id: (a.name, a.color_hex) for a in aois if a.enabled}
            class_to_aoi = {c.class_id: c.aoi_id for c in manifest.classes if c.aoi_id in enabled}
            frame_fetcher = self._make_composite_frame_fetcher(project_id, recording_id, analysis_source_id)
            detector = service.load_detector(manifest, weights)
            try:
                build_preview(
                    models=PhotoModelStore(self.store),
                    project_id=project_id,
                    recording_id=recording_id,
                    revision_id=revision_id,
                    fixation_frames=fixation_frames,
                    frame_fetcher=frame_fetcher,
                    detector=detector,
                    class_to_aoi=class_to_aoi,
                    names_colors=enabled,
                    source_size=image_size,
                    cancellation_check=lambda: _is_cancellation_requested(cancellation),
                    progress=(
                        lambda done, total: progress_callback(
                            done,
                            total,
                            CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Checking the trained model")),
                        )
                    )
                    if callable(progress_callback)
                    else None,
                )
            finally:
                del detector
                frame_fetcher.close()
                release_cuda_cache()
        preview = service.preview_for(project_id, revision_id)
        if preview is None:
            raise HeadGazeError(
                ErrorCode.INTERNAL_ERROR,
                CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "The preview could not be read after it was built.")),
            )
        return preview

    def confirm_photo_model(self, project_id: str, revision_id: str) -> dict[str, Any]:
        return self.photo_yolo_service.confirm(project_id, revision_id).model_dump(mode="json")

    def discard_photo_model(self, project_id: str, revision_id: str) -> None:
        self.photo_yolo_service.discard(project_id, revision_id)
