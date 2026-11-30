"""SAM image/frame segmentation, model preload and PNG encoding."""

from __future__ import annotations

from typing import (
    Optional,
    Sequence,
)
import numpy as np


from headgaze_v01.api.errors import HeadGazeError
from headgaze_v01.api import aoi_assets as reference_assets
from hmet_analyzer.application.dto.aoi import AoiSegmentedMaskView
from hmet_analyzer.application.ports.cancellation_port import CancellationPort
from hmet_analyzer.infrastructure.v01.error_mapper import map_v01_error


class SamSegmentationMixin:
    """SAM image/frame segmentation, model preload and PNG encoding."""

    @classmethod
    def _encode_png(cls, image_rgb: np.ndarray) -> bytes:
        """Encode an RGB uint8 frame as a dependency-free PNG."""
        return reference_assets.encode_png_rgb(image_rgb)

    def segment_image(
        self,
        image_rgb: np.ndarray,
        points: Optional[Sequence[tuple[float, float]]] = None,
        point_labels: Optional[Sequence[int]] = None,
        bbox: Optional[tuple[float, float, float, float]] = None,
    ) -> str:
        try:
            return self._engine.segment_aoi_image(
                image_rgb=image_rgb,
                points=points,
                point_labels=point_labels,
                bbox=bbox,
            )
        except HeadGazeError as err:
            raise map_v01_error(err) from err
        except ValueError as err:
            raise self._map_value_error(err, "SEGMENTATION_FAILED") from err

    def segment_frame(
        self,
        image_rgb: np.ndarray,
        points: Sequence[tuple[float, float]],
        point_labels: Sequence[int],
    ) -> AoiSegmentedMaskView:
        try:
            mask_rle = self._engine.segment_aoi_image(
                image_rgb=image_rgb,
                points=points,
                point_labels=point_labels,
            )
            geometry = self._engine.describe_aoi_rle_mask(mask_rle)
            sam_runtime = self._engine.aoi_sam_adapter()
            return AoiSegmentedMaskView(
                mask_rle=mask_rle,
                mask_width=geometry.width,
                mask_height=geometry.height,
                area=geometry.area,
                bbox=geometry.bbox,
                centroid=geometry.centroid,
                model_name="SAM2",
                model_version="SAM2.1-Hiera-Tiny",
                checkpoint=str(getattr(sam_runtime, "checkpoint_path", "configured")),
                backend=str(getattr(sam_runtime, "backend_name", "SAM2")),
                is_fallback=False,
                frame_idx=None,
                generation=None,
            )
        except HeadGazeError as err:
            raise map_v01_error(err) from err
        except ValueError as err:
            raise self._map_value_error(err, "SEGMENTATION_FAILED") from err

    def preload_sam_model(
        self, cancellation: Optional[CancellationPort] = None
    ) -> dict:
        """Build the SAM2 predictor once so the first click skips the load."""
        try:
            self._engine.ensure_aoi_sam_model_loaded(cancellation)
            return self._engine.get_aoi_sam_model_state()
        except HeadGazeError as err:
            raise map_v01_error(err) from err
