"""Custom YOLO segmentation match provider for Photo AOIs in the V3 pipeline.

Provides fine-tuned instance segmentation proposal generation on gaze-centered
ROIs, coordinate inverse transformation from ROI back to scene frame coordinates,
and explicit geometry kind distinction ('POLYGON_SEGMENTATION' vs 'BBOX_FALLBACK').
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

import cv2
import numpy as np


@dataclass(frozen=True)
class CustomYoloTarget:
    """Configuration for an active custom YOLO model bound to a Photo AOI."""

    aoi_id: str
    aoi_name: str
    model_weights_path: Path
    model_revision_id: str
    model_sha256: str | None = None
    conf_threshold: float = 0.25
    device: str | None = None


@dataclass
class CustomYoloProposal:
    """One candidate detection emitted by the custom YOLO segmentation provider."""

    proposal_id: str
    target_aoi_id: str
    aoi_name: str
    model_revision_id: str
    model_sha256: str | None
    roi_bbox: list[int]
    scene_bbox: list[int]
    confidence: float
    mask: np.ndarray
    mask_valid: bool
    geometry_kind: str
    proposal_source: str = "CUSTOM_YOLO_SEG"
    prompt_type: str = "CUSTOM_YOLO"
    status: str = "SUCCESS"
    diagnostics: dict[str, Any] = field(default_factory=dict)


def rgb_to_yolo_input(image: np.ndarray) -> np.ndarray:
    """Return a contiguous BGR copy of an RGB image for Ultralytics ``predict``.

    Ultralytics treats numpy inputs as OpenCV-style BGR. V3 ROI images are RGB,
    so YOLO must receive the channel-flipped array. SAM2, DINO and LightGlue
    keep receiving the RGB image.
    """
    return np.ascontiguousarray(np.asarray(image)[..., :3][..., ::-1])


def _resize_mask(mask_data: Any, target_shape: tuple[int, int]) -> np.ndarray:
    """Convert tensor or ndarray mask to boolean array of shape (height, width)."""
    target_h, target_w = target_shape
    if hasattr(mask_data, "detach"):
        raw = mask_data.detach().cpu().numpy()
    else:
        raw = np.asarray(mask_data)

    if raw.ndim == 3 and raw.shape[0] == 1:
        raw = raw[0]

    if raw.shape != (target_h, target_w):
        resized = cv2.resize(
            raw.astype(np.float32),
            (target_w, target_h),
            interpolation=cv2.INTER_LINEAR,
        )
        return resized > 0.5
    return raw > 0.5


class CustomYoloProvider:
    """Manages custom fine-tuned YOLO segmentation models and proposal inference."""

    def __init__(
        self,
        model_factory: Callable[[Path], Any] | None = None,
    ) -> None:
        self._model_factory = model_factory or self._default_factory
        self._model_cache: dict[str, Any] = {}

    @staticmethod
    def _default_factory(weights_path: Path) -> Any:
        from headgaze_v01.application.asset_paths import prepare_ultralytics_import

        prepare_ultralytics_import()
        try:
            from ultralytics import YOLO
        except ImportError as exc:
            raise RuntimeError(
                "Ultralytics library is missing; download it from Settings > Model checkpoints."
            ) from exc

        return YOLO(str(weights_path))

    def clear_cache(self) -> None:
        """Clear cached models to release GPU/system memory."""
        self._model_cache.clear()

    def get_model(self, weights_path: Path, model_sha256: str | None = None) -> Any:
        """Retrieve or load a YOLO model instance, caching by path and sha256."""
        path = weights_path.resolve()
        cache_key = f"{path}::{model_sha256 or ''}"
        if cache_key in self._model_cache:
            return self._model_cache[cache_key]

        if not path.is_file():
            raise FileNotFoundError(f"Custom YOLO model weights not found: {path}")

        model = self._model_factory(path)
        self._model_cache[cache_key] = model
        return model

    def predict_roi_proposals(
        self,
        image: np.ndarray,
        roi_meta: Any,
        targets: Sequence[CustomYoloTarget],
    ) -> list[dict[str, Any]]:
        """Run custom YOLO inference on an ROI image for the provided targets.

        Returns a list of proposal dictionaries compatible with V3 Phase 3/4 pipeline.
        Each proposal contains:
          - ROI-space mask and bbox
          - Scene-space scene_bbox
          - mask_valid: bool
          - geometry_kind: 'POLYGON_SEGMENTATION' | 'BBOX_FALLBACK'
        """
        img = np.asarray(image)
        if img.ndim != 3 or img.shape[2] < 3:
            raise ValueError("ROI image must be a 3-channel HxWx3 array")
        height, width = img.shape[:2]

        if hasattr(roi_meta, "bbox_x0"):
            offset_x = int(roi_meta.bbox_x0)
            offset_y = int(roi_meta.bbox_y0)
        elif isinstance(roi_meta, Mapping):
            offset_x = int(roi_meta.get("bbox_x0", 0))
            offset_y = int(roi_meta.get("bbox_y0", 0))
        else:
            offset_x = 0
            offset_y = 0

        proposals: list[dict[str, Any]] = []
        yolo_image = rgb_to_yolo_input(img)

        for target in targets:
            model = self.get_model(target.model_weights_path, target.model_sha256)
            predict_kwargs: dict[str, Any] = {
                "conf": float(target.conf_threshold),
                "verbose": False,
            }
            if target.device is not None:
                predict_kwargs["device"] = str(target.device)

            results = model.predict(yolo_image, **predict_kwargs)
            if not results:
                continue

            result = results[0]
            boxes = getattr(result, "boxes", None)
            if boxes is None or len(boxes) == 0:
                continue

            masks = getattr(result, "masks", None)
            mask_data = getattr(masks, "data", None) if masks is not None else None

            for i in range(len(boxes)):
                conf = float(boxes.conf[i])
                xyxy = [float(v) for v in boxes.xyxy[i]]
                x0 = max(0, min(width - 1, int(round(xyxy[0]))))
                y0 = max(0, min(height - 1, int(round(xyxy[1]))))
                x1 = max(x0 + 1, min(width, int(round(xyxy[2]))))
                y1 = max(y0 + 1, min(height, int(round(xyxy[3]))))
                box_w = x1 - x0
                box_h = y1 - y0

                # Determine mask validity and geometry kind
                if mask_data is not None and i < len(mask_data):
                    mask_bool = _resize_mask(mask_data[i], (height, width))
                    if int(mask_bool.sum()) > 0:
                        mask_valid = True
                        geometry_kind = "POLYGON_SEGMENTATION"
                        area_px = int(mask_bool.sum())
                    else:
                        mask_bool = np.zeros((height, width), dtype=bool)
                        mask_bool[y0:y1, x0:x1] = True
                        mask_valid = False
                        geometry_kind = "BBOX_FALLBACK"
                        area_px = box_w * box_h
                else:
                    mask_bool = np.zeros((height, width), dtype=bool)
                    mask_bool[y0:y1, x0:x1] = True
                    mask_valid = False
                    geometry_kind = "BBOX_FALLBACK"
                    area_px = box_w * box_h

                scene_bbox = [offset_x + x0, offset_y + y0, box_w, box_h]
                proposal_id = f"CY_{target.aoi_id}_{len(proposals):02d}"

                proposals.append(
                    {
                        "proposal_id": proposal_id,
                        "source_proposal_id": proposal_id,
                        "proposal_source": "CUSTOM_YOLO_SEG",
                        "prompt_type": "CUSTOM_YOLO",
                        "mask": mask_bool,
                        "bbox": [x0, y0, box_w, box_h],
                        "scene_bbox": scene_bbox,
                        "area_px": area_px,
                        "class_name": target.aoi_name,
                        "confidence": conf,
                        "target_aoi_id": target.aoi_id,
                        "model_revision_id": target.model_revision_id,
                        "model_sha256": target.model_sha256,
                        "mask_valid": mask_valid,
                        "geometry_kind": geometry_kind,
                        "status": "SUCCESS",
                        "diagnostics": {
                            "detection_index": i,
                            "raw_confidence": conf,
                            "mask_valid": mask_valid,
                            "geometry_kind": geometry_kind,
                            "roi_shape": (height, width),
                        },
                    }
                )

        return proposals

