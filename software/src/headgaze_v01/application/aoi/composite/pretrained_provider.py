"""Provider executing pretrained YOLO detection on video frames with deduplication."""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence, Tuple
import numpy as np
from headgaze_v01.infrastructure.cuda_memory import notify_gpu_workload_starting

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class DetectedObject:
    object_id: str
    class_name: str
    class_id: int
    confidence: float
    bbox_xyxy: tuple[float, float, float, float]  # (x1, y1, x2, y2) in original pixels
    geometry_kind: str = "BBOX_FALLBACK"  # "BBOX_FALLBACK" | "SAM_REFINED"
    mask_rle: Optional[str] = None


@dataclass(frozen=True)
class DetectedFrame:
    frame_idx: int
    objects: tuple[DetectedObject, ...]


DetectorCallable = Callable[[np.ndarray, str], Sequence[DetectedObject]]


def build_detection_cache_key(
    *,
    model_asset_id: str,
    conf_threshold: float,
    imgsz: int,
    video_identity: str,
) -> str:
    """Stable key under which persisted detections are valid (sha256 of the canonical inputs)."""
    payload = json.dumps(
        {
            "model_asset_id": str(model_asset_id),
            "conf_threshold": float(conf_threshold),
            "imgsz": int(imgsz),
            "video_identity": str(video_identity),
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _object_to_dict(obj: DetectedObject) -> dict[str, Any]:
    return {
        "object_id": obj.object_id,
        "class_name": obj.class_name,
        "class_id": obj.class_id,
        "confidence": obj.confidence,
        "bbox_xyxy": list(obj.bbox_xyxy),
        "geometry_kind": obj.geometry_kind,
        "mask_rle": obj.mask_rle,
    }


def _object_from_dict(data: Mapping[str, Any]) -> DetectedObject:
    return DetectedObject(
        object_id=str(data["object_id"]),
        class_name=str(data["class_name"]),
        class_id=int(data["class_id"]),
        confidence=float(data["confidence"]),
        bbox_xyxy=tuple(float(v) for v in data["bbox_xyxy"]),  # type: ignore[arg-type]
        geometry_kind=str(data.get("geometry_kind", "BBOX_FALLBACK")),
        mask_rle=data.get("mask_rle"),
    )


def _convert_result(
    result: Any | None,
    model: Any,
    model_asset_id: str,
    frame_idx: int,
) -> DetectedFrame:
    """Convert one Ultralytics result (or None when the model returned nothing) into a DetectedFrame."""
    detected_objs = []
    if result is not None:
        for idx, box in enumerate(result.boxes):
            cls_id = int(box.cls[0].item())
            cls_name = model.names.get(cls_id, str(cls_id)) if hasattr(model, "names") else str(cls_id)
            conf = float(box.conf[0].item())
            xyxy = tuple(float(coord.item()) for coord in box.xyxy[0])
            detected_objs.append(
                DetectedObject(
                    object_id=f"{model_asset_id}_f{frame_idx}_obj{idx}",
                    class_name=cls_name,
                    class_id=cls_id,
                    confidence=conf,
                    bbox_xyxy=xyxy,
                    geometry_kind="BBOX_FALLBACK",
                )
            )
    return DetectedFrame(frame_idx=frame_idx, objects=tuple(detected_objs))


class PretrainedYoloProvider:
    """Runs frame inference with caching by (model_asset_id, frame_idx) and coordinate mapping."""

    def __init__(
        self,
        *,
        detector_backend: Optional[DetectorCallable] = None,
    ) -> None:
        self._detector_backend = detector_backend
        self._frame_cache: dict[tuple[str, int], DetectedFrame] = {}
        self._loaded_models: dict[str, Any] = {}

    def cached_frame(self, model_asset_id: str, frame_idx: int) -> Optional[DetectedFrame]:
        """Return the in-memory detection for a frame, or None when it has not been predicted."""
        return self._frame_cache.get((model_asset_id, int(frame_idx)))

    def _get_model(self, model_asset_id: str) -> Any:
        """Load (once) the Ultralytics model for an asset."""
        if model_asset_id in self._loaded_models:
            return self._loaded_models[model_asset_id]

        from headgaze_v01.application.asset_paths import prepare_ultralytics_import

        prepare_ultralytics_import()
        try:
            from ultralytics import YOLO  # type: ignore[import-untyped]
        except ImportError as exc:
            raise RuntimeError(
                f"Ultralytics library is missing; cannot run pretrained model '{model_asset_id}'. "
                "Download it from Settings > Model checkpoints."
            ) from exc

        from headgaze_v01.application.aoi.composite.model_registry import PretrainedYoloModelRegistry
        registry = PretrainedYoloModelRegistry()
        resolved = registry.resolve(model_asset_id)
        model = YOLO(str(resolved.checkpoint_path))
        self._loaded_models[model_asset_id] = model
        return model

    def predict_frame(
        self,
        frame_idx: int,
        frame_image: np.ndarray,
        *,
        model_asset_id: str = "bdd100k_yolo26s_det",
        conf_threshold: float = 0.25,
        imgsz: int = 960,
    ) -> DetectedFrame:
        """Run detection on a single frame, returning cached results if already predicted."""
        cache_key = (model_asset_id, frame_idx)
        if cache_key in self._frame_cache:
            return self._frame_cache[cache_key]

        if self._detector_backend is not None:
            raw_objects = self._detector_backend(frame_image, model_asset_id)
            filtered = [obj for obj in raw_objects if obj.confidence >= conf_threshold]
            detected = DetectedFrame(frame_idx=frame_idx, objects=tuple(filtered))
            self._frame_cache[cache_key] = detected
            return detected

        model = self._get_model(model_asset_id)
        results = model.predict(frame_image, conf=conf_threshold, imgsz=imgsz, verbose=False)
        first = results[0] if results is not None and len(results) > 0 else None
        detected = _convert_result(first, model, model_asset_id, frame_idx)
        self._frame_cache[cache_key] = detected
        return detected

    def predict_frames_batched(
        self,
        frames: Sequence[Tuple[int, np.ndarray]],
        *,
        model_asset_id: str = "bdd100k_yolo26s_det",
        conf_threshold: float = 0.25,
        imgsz: int = 960,
        batch_size: int = 8,
    ) -> list[DetectedFrame]:
        """Predict frames in model batches of ``batch_size``; cached frames are never re-sent.

        Returns one DetectedFrame per input frame, in input order.
        """
        batch_size = int(batch_size)
        if batch_size < 1:
            raise ValueError("batch_size must be >= 1")

        pending: dict[int, np.ndarray] = {}
        for frame_idx, img in frames:
            idx = int(frame_idx)
            if (model_asset_id, idx) not in self._frame_cache and idx not in pending:
                pending[idx] = img
        pending_items = list(pending.items())

        if pending_items:
            if self._detector_backend is None:
                # Ultralytics picks CUDA itself when it is available.
                notify_gpu_workload_starting("photo_yolo")
            if self._detector_backend is not None:
                for idx, img in pending_items:
                    self.predict_frame(
                        idx,
                        img,
                        model_asset_id=model_asset_id,
                        conf_threshold=conf_threshold,
                        imgsz=imgsz,
                    )
            else:
                model = self._get_model(model_asset_id)
                for start in range(0, len(pending_items), batch_size):
                    chunk = pending_items[start:start + batch_size]
                    results = model.predict(
                        [img for _, img in chunk],
                        conf=conf_threshold,
                        imgsz=imgsz,
                        verbose=False,
                    )
                    result_list = list(results) if results is not None else []
                    if len(result_list) != len(chunk):
                        raise RuntimeError(
                            f"Detector returned {len(result_list)} results for a batch of {len(chunk)} frames"
                        )
                    for (idx, _), result in zip(chunk, result_list):
                        self._frame_cache[(model_asset_id, idx)] = _convert_result(
                            result, model, model_asset_id, idx
                        )

        return [self._frame_cache[(model_asset_id, int(frame_idx))] for frame_idx, _ in frames]

    def save_cache(self, path: Path, key: str, *, model_asset_id: str) -> None:
        """Atomically persist this asset's in-memory detections under ``key``. Errors are logged, never raised."""
        target = Path(path)
        tmp = target.with_name(f"{target.name}.{os.getpid()}.tmp")
        try:
            frames = {
                str(idx): [_object_to_dict(obj) for obj in det.objects]
                for (asset, idx), det in self._frame_cache.items()
                if asset == model_asset_id
            }
            payload = {"cache_key": key, "model_asset_id": model_asset_id, "frames": frames}
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(json.dumps(payload, sort_keys=True), encoding="utf-8")
            os.replace(tmp, target)
        except Exception as exc:  # the detection cache is best-effort
            logger.warning("Could not write semantic detection cache %s: %s", target, exc)
            with contextlib.suppress(OSError):
                tmp.unlink()

    def load_cache(self, path: Path, key: str, *, model_asset_id: str) -> int:
        """Load persisted detections when the stored key matches; returns the number of frames added.

        A missing, unreadable, or stale cache loads nothing. Errors are logged, never raised.
        """
        target = Path(path)
        try:
            if not target.is_file():
                return 0
            payload = json.loads(target.read_text(encoding="utf-8"))
            if not isinstance(payload, Mapping):
                return 0
            if payload.get("cache_key") != key or payload.get("model_asset_id") != model_asset_id:
                return 0
            decoded: dict[int, DetectedFrame] = {}
            for frame_key, objects in dict(payload.get("frames") or {}).items():
                idx = int(frame_key)
                decoded[idx] = DetectedFrame(
                    frame_idx=idx,
                    objects=tuple(_object_from_dict(obj) for obj in objects),
                )
        except Exception as exc:
            logger.warning("Ignoring unreadable semantic detection cache %s: %s", target, exc)
            return 0

        added = 0
        for idx, det in decoded.items():
            if (model_asset_id, idx) not in self._frame_cache:
                self._frame_cache[(model_asset_id, idx)] = det
                added += 1
        return added

    def clear_cache(self) -> None:
        self._frame_cache.clear()
