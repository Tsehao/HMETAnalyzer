"""Resident, asset-injected model runtime for stable AOI Mapping V3.

This module owns model initialization and device selection only.  It does not
resolve project paths or import the Test_Mapping tree; callers must provide
the resolved assets and immutable AOI reference snapshot for one run.
"""
from __future__ import annotations

import gc
import logging
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

import cv2
import numpy as np

from headgaze_v01.application.aoi.fixation.contracts import WeightedMappingV3Config
from headgaze_v01.application.asset_paths import (
    asset_path,
    ensure_vendor_import_path,
)
from headgaze_v01.application.cuda_memory_policy import CudaMemoryPlan
from headgaze_v01.infrastructure.cuda_memory import is_cuda_oom, release_cuda_temporaries


SAM2_STABLE_CONFIG = "configs/sam2.1/sam2.1_hiera_t.yaml"
DINO_IMAGE_SIZE = 518
LIGHTGLUE_MAX_KEYPOINTS = 512

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class WeightedMappingV3ModelAssets:
    """Resolved paths supplied by the production model asset registry."""

    yolo_checkpoint: Path | str
    dinov2_repository: Path | str
    dinov2_checkpoint: Path | str
    sam2_checkpoint: Path | str | None = None
    sam2_config: str = SAM2_STABLE_CONFIG

    def __post_init__(self) -> None:
        for name in (
            "yolo_checkpoint",
            "dinov2_repository",
            "dinov2_checkpoint",
            "sam2_checkpoint",
        ):
            value = getattr(self, name)
            if value is None:
                continue
            if not isinstance(value, (str, Path)) or not str(value).strip():
                raise ValueError(f"{name} must be a non-empty filesystem path")
            object.__setattr__(self, name, Path(value).expanduser().resolve())
        if not isinstance(self.sam2_config, str) or not self.sam2_config.strip():
            raise ValueError("sam2_config must be a non-empty SAM2 config identifier")

    def to_dict(self) -> dict[str, str | None]:
        return {
            "yolo_checkpoint": str(self.yolo_checkpoint),
            "dinov2_repository": str(self.dinov2_repository),
            "dinov2_checkpoint": str(self.dinov2_checkpoint),
            "sam2_checkpoint": str(self.sam2_checkpoint) if self.sam2_checkpoint else None,
            "sam2_config": self.sam2_config,
        }


@dataclass(frozen=True, slots=True)
class WeightedMappingV3RuntimeStatus:
    component: str
    state: str
    reason: str
    error_code: str | None = None
    asset_id: str | None = None
    asset_path: str | None = None

    @property
    def available(self) -> bool:
        return self.state == "AVAILABLE"

    def to_dict(self) -> dict[str, str | None]:
        return {
            "component": self.component,
            "state": self.state,
            "reason": self.reason,
            "error_code": self.error_code,
            "asset_id": self.asset_id,
            "asset_path": self.asset_path,
        }


class WeightedMappingV3RuntimeFailure(RuntimeError):
    """A serializable failure raised while resolving or initializing a model."""

    def __init__(
        self,
        code: str,
        component: str,
        message: str,
        *,
        details: Mapping[str, Any] | None = None,
        recoverable: bool = True,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.component = component
        self.message = message
        self.details = dict(details or {})
        self.recoverable = bool(recoverable)

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "component": self.component,
            "message": self.message,
            "recoverable": self.recoverable,
            "details": dict(self.details),
        }


@dataclass(frozen=True, slots=True)
class WeightedMappingV3DeviceResolution:
    requested: str
    resolved: str
    device: Any

    def to_dict(self) -> dict[str, str]:
        return {"requested": self.requested, "resolved": self.resolved}


@dataclass(frozen=True, slots=True)
class WeightedMappingV3RuntimeFactories:
    """Optional injection seams for production adapters and deterministic tests."""

    yolo: Callable[..., Any] | None = None
    dino: Callable[..., Any] | None = None
    lightglue: Callable[..., Any] | None = None
    sam2_predictor: Callable[..., Any] | None = None


def _load_torch() -> Any:
    try:
        import torch
    except Exception as exc:
        raise WeightedMappingV3RuntimeFailure(
            "TORCH_RUNTIME_UNAVAILABLE",
            "device",
            f"PyTorch could not be imported: {type(exc).__name__}: {exc}",
            details={"exception_type": type(exc).__name__},
        ) from exc
    return torch


def resolve_weighted_mapping_v3_device(
    requested: str,
    *,
    torch_module: Any | None = None,
) -> WeightedMappingV3DeviceResolution:
    """Resolve a configured device without silently falling back to CPU.

    ``auto`` prefers CUDA, then MPS.  CPU is used only when explicitly
    selected in the V3 config.
    """
    value = str(requested).strip().lower()
    if value not in {"auto", "cuda", "cpu", "mps"}:
        raise WeightedMappingV3RuntimeFailure(
            "INVALID_DEVICE", "device", f"Unsupported device selection: {requested!r}"
        )
    torch_runtime = torch_module or _load_torch()
    cuda_available = bool(torch_runtime.cuda.is_available())
    mps_backend = getattr(getattr(torch_runtime, "backends", None), "mps", None)
    mps_available = bool(mps_backend is not None and mps_backend.is_available())

    if value == "cpu":
        resolved = "cpu"
    elif value == "cuda":
        if not cuda_available:
            raise WeightedMappingV3RuntimeFailure(
                "CUDA_UNAVAILABLE",
                "device",
                "CUDA was requested but is not available; select CPU explicitly to use CPU inference.",
                details={"requested": value, "cuda_available": False},
            )
        resolved = "cuda"
    elif value == "mps":
        if not mps_available:
            raise WeightedMappingV3RuntimeFailure(
                "MPS_UNAVAILABLE",
                "device",
                "MPS was requested but is not available; select CPU explicitly to use CPU inference.",
                details={"requested": value, "mps_available": False},
            )
        resolved = "mps"
    elif cuda_available:
        resolved = "cuda"
    elif mps_available:
        resolved = "mps"
    else:
        raise WeightedMappingV3RuntimeFailure(
            "ACCELERATOR_UNAVAILABLE",
            "device",
            "No supported accelerator is available for device='auto'; select CPU explicitly to use CPU inference.",
            details={"requested": value, "cuda_available": False, "mps_available": False},
        )

    try:
        device = torch_runtime.device(resolved)
    except Exception as exc:
        raise WeightedMappingV3RuntimeFailure(
            "DEVICE_CREATION_FAILED",
            "device",
            f"Could not create the {resolved} device: {type(exc).__name__}: {exc}",
            details={"requested": value, "resolved": resolved},
        ) from exc
    return WeightedMappingV3DeviceResolution(value, resolved, device)


def _letterbox_rgb(image: np.ndarray, size: int) -> np.ndarray:
    value = np.asarray(image, dtype=np.uint8)
    if value.ndim != 3 or value.shape[2] < 3 or not value.shape[0] or not value.shape[1]:
        raise ValueError("DINOv2 expects a non-empty RGB image")
    value = value[..., :3]
    height, width = value.shape[:2]
    scale = min(size / max(1, width), size / max(1, height))
    new_width = max(1, int(round(width * scale)))
    new_height = max(1, int(round(height * scale)))
    resized = cv2.resize(value, (new_width, new_height), interpolation=cv2.INTER_AREA)
    canvas = np.full((size, size, 3), 128, dtype=np.uint8)
    left = (size - new_width) // 2
    top = (size - new_height) // 2
    canvas[top : top + new_height, left : left + new_width] = resized
    return canvas


def _reference_image(reference: Mapping[str, Any]) -> np.ndarray:
    image = reference.get("dino_image")
    if image is not None:
        return np.asarray(image, dtype=np.uint8)
    source_path = reference.get("source_path")
    mask_path = reference.get("mask_path")
    if not source_path or not mask_path:
        raise ValueError("AOI reference must include dino_image or source_path and mask_path")
    source_bgr = cv2.imread(str(source_path), cv2.IMREAD_COLOR)
    mask = cv2.imread(str(mask_path), cv2.IMREAD_GRAYSCALE)
    if source_bgr is None or mask is None:
        raise FileNotFoundError("AOI reference image or mask could not be read")
    source = cv2.cvtColor(source_bgr, cv2.COLOR_BGR2RGB)
    binary = mask > 0
    if source.shape[:2] != binary.shape or not binary.any():
        raise ValueError("AOI reference image and mask are empty or incompatible")
    ys, xs = np.where(binary)
    x0, x1 = int(xs.min()), int(xs.max()) + 1
    y0, y1 = int(ys.min()), int(ys.max()) + 1
    crop = source[y0:y1, x0:x1].copy()
    crop_mask = binary[y0:y1, x0:x1]
    crop[~crop_mask] = np.median(crop[crop_mask], axis=0).astype(np.uint8)
    return crop


def _dino_reference_key(reference: Mapping[str, Any], ordinal: int) -> str:
    key = reference.get("reference_key")
    if key:
        return str(key)
    aoi_key = reference.get("aoi_id") or reference.get("aoi") or reference.get("label") or "aoi"
    reference_id = reference.get("reference_id") or f"reference_{ordinal:04d}"
    return f"{aoi_key}::{reference_id}"


def _unit_rows(values: np.ndarray) -> np.ndarray:
    array = np.asarray(values, dtype=np.float32)
    if array.ndim == 1:
        array = array[None, :]
    norms = np.linalg.norm(array, axis=-1, keepdims=True)
    return array / np.maximum(norms, 1e-8)


def inference_autocast(torch_module: Any, device: Any, precision: str) -> Any:
    """CUDA fp16 autocast for model forwards; a no-op on CPU or for fp32."""
    if precision != "fp16" or not str(device).startswith("cuda"):
        return nullcontext()
    autocast = getattr(torch_module, "autocast", None)
    if not callable(autocast):
        return nullcontext()
    return autocast("cuda", dtype=torch_module.float16)


class DinoV2ReferenceMatcherV3:
    """Local DINOv2 ViT-B/14 matcher with stable AOI/reference-level ranking."""

    def __init__(
        self,
        *,
        repository: Path,
        checkpoint: Path,
        device: Any,
        torch_module: Any,
        image_size: int = DINO_IMAGE_SIZE,
    ) -> None:
        self.repository = repository
        self.checkpoint = checkpoint
        self.device = device
        self.device_name = str(device)
        self.torch = torch_module
        self.image_size = int(image_size)
        self.model: Any | None = None
        self.status = "NOT_LOADED"
        self.error: dict[str, str] | None = None
        self.reference_records: list[dict[str, Any]] = []

    def load(self) -> str:
        if not self.repository.is_dir() or not self.checkpoint.is_file():
            self.status = "UNAVAILABLE"
            self.error = {
                "error_type": "FileNotFoundError",
                "error": f"DINO assets missing: repo={self.repository} checkpoint={self.checkpoint}",
            }
            return self.status
        try:
            self.model = self.torch.hub.load(
                str(self.repository), "dinov2_vitb14", source="local", pretrained=False
            )
            state = self.torch.load(str(self.checkpoint), map_location="cpu")
            self.model.load_state_dict(state, strict=True)
            del state
            self.model.eval().to(self.device)
            self.status = "AVAILABLE"
            return self.status
        except Exception as exc:
            self.status = "ERROR"
            self.error = {"error_type": type(exc).__name__, "error": str(exc)}
            return self.status

    def _embed(self, images: Sequence[np.ndarray]) -> np.ndarray:
        if self.status != "AVAILABLE" or self.model is None:
            raise RuntimeError(self.error or "DINOv2 model is not available")
        tensors = []
        for image in images:
            square = _letterbox_rgb(image, self.image_size)
            tensors.append(self.torch.from_numpy(square).permute(2, 0, 1).float().div(255.0))
        batch = self.torch.stack(tensors, dim=0)
        mean = self.torch.tensor([0.485, 0.456, 0.406]).view(1, 3, 1, 1)
        std = self.torch.tensor([0.229, 0.224, 0.225]).view(1, 3, 1, 1)
        batch = ((batch - mean) / std).to(self.device)
        precision = getattr(self, "precision", "fp32")
        with self.torch.inference_mode(), inference_autocast(self.torch, self.device, precision):
            output = self.model.forward_features(batch)
        values = output["x_norm_clstoken"].detach().float().cpu().numpy()
        norms = np.linalg.norm(values, axis=1, keepdims=True)
        return np.asarray(values / np.maximum(norms, 1e-8), dtype=np.float32)

    def prepare_references(self, references: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
        if self.status == "NOT_LOADED" and self.load() != "AVAILABLE":
            return {"status": self.status, "error": self.error, "reference_count": 0}
        try:
            images: list[np.ndarray] = []
            names: list[str] = []
            for index, reference in enumerate(references):
                label = str(reference.get("aoi") or reference.get("aoi_label") or reference.get("label") or "")
                if not label:
                    raise ValueError(f"AOI reference {index} has no display label")
                names.append(label)
                images.append(_reference_image(reference))
            if not images:
                return {"status": "NO_REFERENCES", "reference_count": 0}
            embeddings = self._embed(images)
            records: list[dict[str, Any]] = []
            seen: set[str] = set()
            for index, (reference, label, embedding) in enumerate(
                zip(references, names, embeddings, strict=True)
            ):
                key = _dino_reference_key(reference, index)
                if key in seen:
                    key = f"{key}::duplicate_{index:04d}"
                seen.add(key)
                records.append(
                    {
                        "reference_key": key,
                        "reference_id": (
                            None if reference.get("reference_id") is None
                            else str(reference.get("reference_id"))
                        ),
                        "aoi_id": None if reference.get("aoi_id") is None else str(reference.get("aoi_id")),
                        "aoi": label,
                        "label": label,
                        "embedding": np.asarray(embedding, dtype=np.float32),
                    }
                )
            self.reference_records = records
            return {
                "status": "AVAILABLE",
                "reference_count": len(records),
                "aoi_count": len({str(record["aoi_id"] or record["aoi"]) for record in records}),
            }
        except Exception as exc:
            self.status = "ERROR"
            self.error = {"error_type": type(exc).__name__, "error": str(exc)}
            return {"status": self.status, "error": self.error, "reference_count": 0}

    def _rank(self, query: np.ndarray) -> dict[str, Any]:
        if not self.reference_records:
            return self._empty_retrieval("NO_REFERENCES")
        try:
            return self._rank_available_references(query)
        except Exception as exc:
            return {
                **self._empty_retrieval("ERROR"),
                "error_type": type(exc).__name__,
                "error": str(exc),
            }

    def _rank_available_references(self, query: np.ndarray) -> dict[str, Any]:
        query_vector = _unit_rows(np.asarray(query, dtype=np.float32))[0]
        values: list[dict[str, Any]] = []
        for record in self.reference_records:
            vector = _unit_rows(np.asarray(record["embedding"], dtype=np.float32))[0]
            if vector.shape != query_vector.shape:
                raise ValueError(f"embedding shape mismatch for reference {record['reference_key']!r}")
            cosine = float(np.clip(np.dot(query_vector, vector), -1.0, 1.0))
            values.append(
                {
                    "reference_key": record["reference_key"],
                    "reference_id": record.get("reference_id"),
                    "aoi_id": record.get("aoi_id"),
                    "aoi": record["aoi"],
                    "label": record["aoi"],
                    "cosine_similarity": cosine,
                    "similarity": float(np.clip((cosine + 1.0) / 2.0, 0.0, 1.0)),
                }
            )
        values.sort(key=lambda row: (-row["cosine_similarity"], row["reference_key"]))
        by_aoi: dict[str, list[dict[str, Any]]] = {}
        for row in values:
            by_aoi.setdefault(str(row["aoi_id"] or row["aoi"]), []).append(row)
        aoi_rows = []
        for key, group in by_aoi.items():
            # The stable helper breaks exact per-AOI cosine ties by the
            # lexicographically greatest reference key via max((score, key)).
            best = max(
                group,
                key=lambda row: (row["cosine_similarity"], row["reference_key"]),
            )
            aoi_rows.append(
                {
                    "aoi_key": key,
                    "aoi_id": best["aoi_id"],
                    "aoi": best["aoi"],
                    "label": best["aoi"],
                    "cosine_similarity": best["cosine_similarity"],
                    "similarity": best["similarity"],
                    "reference_count": len(group),
                    "best_reference_key": best["reference_key"],
                    "best_reference_id": best["reference_id"],
                    "reference_scores": [
                        {
                            "reference_key": item["reference_key"],
                            "reference_id": item["reference_id"],
                            "cosine_similarity": item["cosine_similarity"],
                            "similarity": item["similarity"],
                        }
                        for item in group
                    ],
                }
            )
        aoi_rows.sort(key=lambda row: (-row["cosine_similarity"], str(row["aoi_key"])))
        for rank, row in enumerate(aoi_rows, 1):
            row["rank"] = rank
        top = aoi_rows[0]
        runner = aoi_rows[1] if len(aoi_rows) > 1 else None
        runner_ref = values[1] if len(values) > 1 else None
        margin = top["cosine_similarity"] - (runner["cosine_similarity"] if runner else 0.0)
        return {
            "backend": "dinov2_vitb14_local",
            "status": "AVAILABLE",
            "reference_ranking": values,
            "aoi_ranking": aoi_rows,
            "reference_count": len(values),
            "aoi_count": len(aoi_rows),
            "top1_reference_key": values[0]["reference_key"],
            "top1_reference_id": values[0]["reference_id"],
            "top1_reference_cosine": values[0]["cosine_similarity"],
            "runner_up_reference_key": runner_ref["reference_key"] if runner_ref else None,
            "top1_aoi": top["aoi"],
            "top1_aoi_id": top["aoi_id"],
            "top1_aoi_cosine": top["cosine_similarity"],
            "top1_aoi_similarity": top["similarity"],
            "runner_up_aoi": runner["aoi"] if runner else None,
            "runner_up_aoi_id": runner["aoi_id"] if runner else None,
            "runner_up_aoi_cosine": runner["cosine_similarity"] if runner else None,
            "aoi_margin": float(margin),
            "ranking": [
                {key: row[key] for key in ("aoi", "cosine_similarity", "similarity")}
                for row in aoi_rows
            ],
            "top1": top["aoi"],
            "cosine_similarity": top["cosine_similarity"],
            "similarity": top["similarity"],
            "runner_up": runner["aoi"] if runner else None,
            "runner_up_cosine_similarity": runner["cosine_similarity"] if runner else None,
            "margin": float(margin),
        }

    @staticmethod
    def _empty_retrieval(status: str) -> dict[str, Any]:
        return {
            "backend": "dinov2_vitb14_local",
            "status": status,
            "ranking": [],
            "top1": None,
            "cosine_similarity": None,
            "similarity": None,
            "runner_up": None,
            "runner_up_cosine_similarity": None,
            "margin": None,
            "reference_ranking": [],
            "aoi_ranking": [],
            "top1_reference_key": None,
            "top1_reference_id": None,
            "top1_aoi": None,
            "top1_aoi_id": None,
            "top1_aoi_cosine": None,
            "top1_aoi_similarity": None,
            "runner_up_aoi": None,
            "runner_up_aoi_id": None,
            "runner_up_aoi_cosine": None,
            "aoi_margin": None,
        }

    def rank_crop_references(self, crop: np.ndarray) -> dict[str, Any]:
        if crop is None or not np.asarray(crop).size:
            return self._empty_retrieval("EMPTY_CROP")
        if self.status != "AVAILABLE":
            return self._empty_retrieval(self.status)
        try:
            return self._rank(self._embed([crop])[0])
        except Exception as exc:
            return {**self._empty_retrieval("ERROR"), "error_type": type(exc).__name__, "error": str(exc)}

    def rank_crops_references(self, crops: Sequence[np.ndarray]) -> list[dict[str, Any]]:
        if not crops:
            return []
        embeddings = self._embed(crops)
        if len(embeddings) != len(crops):
            raise RuntimeError(f"DINO returned {len(embeddings)} embeddings for {len(crops)} crops")
        return [self._rank(row) for row in embeddings]

    def close(self) -> None:
        self.model = None
        self.reference_records = []
        gc.collect()


def _default_yolo_factory(*, checkpoint: Path, **_kwargs: Any) -> Any:
    from headgaze_v01.application.asset_paths import prepare_ultralytics_import

    prepare_ultralytics_import()
    try:
        from ultralytics import YOLO
    except ImportError as exc:
        raise RuntimeError(
            "Ultralytics library is missing; download it from Settings > Model checkpoints."
        ) from exc
    return YOLO(str(checkpoint))


def _default_dino_factory(
    *, repository: Path, checkpoint: Path, device: Any, torch_module: Any, image_size: int
) -> DinoV2ReferenceMatcherV3:
    return DinoV2ReferenceMatcherV3(
        repository=repository,
        checkpoint=checkpoint,
        device=device,
        torch_module=torch_module,
        image_size=image_size,
    )


def _image_to_lightglue_tensor(image: np.ndarray, device: Any, torch_module: Any) -> Any:
    value = np.asarray(image, dtype=np.float32) / 255.0
    if value.ndim == 3:
        tensor = torch_module.from_numpy(value).permute(2, 0, 1)
    elif value.ndim == 2:
        tensor = torch_module.from_numpy(value)[None]
    else:
        raise ValueError(f"Unexpected reference image shape: {value.shape}")
    return tensor.to(device)


def _default_lightglue_factory(
    *, references: Sequence[Mapping[str, Any]], device: Any, torch_module: Any
) -> tuple[Any, Any, list[dict[str, Any]]]:
    # TODO(model-import): settings-verified SuperPoint/LightGlue links are
    # catalog-visible + manually verifiable but not consumed here yet.  The
    # LightGlue/SuperPoint weights load through the torch.hub cache layout
    # (checkpoints/<canonical filename> under the hub dir), so a link would
    # need a run-scoped hub dir with the two linked files copied under their
    # exact cache names plus its cleanup — deliberately not wired from the
    # settings page to avoid restructuring the runtime factories (plan M1).
    torch_hub_root = asset_path("checkpoints", "lightglue", "torch_hub")
    expected_checkpoints = (
        torch_hub_root / "checkpoints" / "superpoint_v1.pth",
        torch_hub_root / "checkpoints" / "superpoint_lightglue_v0-1_arxiv.pth",
    )
    missing = [path for path in expected_checkpoints if not path.is_file()]
    if missing:
        raise FileNotFoundError(
            "Software-bundled LightGlue checkpoints are missing: "
            + ", ".join(str(path) for path in missing)
        )
    torch_module.hub.set_dir(str(torch_hub_root))
    ensure_vendor_import_path("lightglue")
    from lightglue import LightGlue, SuperPoint
    extractor = SuperPoint(max_num_keypoints=LIGHTGLUE_MAX_KEYPOINTS).eval().to(device)
    matcher = LightGlue(features="superpoint").eval().to(device)
    reference_features: list[dict[str, Any]] = []
    with torch_module.inference_mode():
        for reference in references:
            image = reference.get("dino_image")
            if image is None:
                continue
            tensor = _image_to_lightglue_tensor(np.asarray(image), device, torch_module)
            features = extractor.extract(tensor)
            reference_features.append(
                {
                    "aoi": str(reference.get("aoi") or reference.get("label") or ""),
                    "aoi_id": str(reference.get("aoi_id") or ""),
                    "reference_id": str(reference.get("reference_id") or ""),
                    "image": image,
                    "features": features,
                    "keypoint_count": int(features["keypoints"].shape[1]),
                }
            )
    return extractor, matcher, reference_features


def _default_sam2_factory(*, checkpoint: Path, model_cfg: str, device: Any) -> Any:
    ensure_vendor_import_path("sam2")
    from sam2.build_sam import build_sam2
    from sam2.sam2_image_predictor import SAM2ImagePredictor
    model = build_sam2(model_cfg, str(checkpoint), device=str(device))
    return SAM2ImagePredictor(model)


class WeightedMappingV3Runtime:
    """Run-scoped resident model registry with explicit assets and failure state."""

    def __init__(
        self,
        config: WeightedMappingV3Config,
        assets: WeightedMappingV3ModelAssets,
        *,
        references: Sequence[Mapping[str, Any]],
        factories: WeightedMappingV3RuntimeFactories | None = None,
        torch_module: Any | None = None,
        memory_plan: CudaMemoryPlan | None = None,
    ) -> None:
        self.config = WeightedMappingV3Config.from_value(config)
        self.assets = assets
        self.references = [dict(reference) for reference in references]
        self._factories = factories or WeightedMappingV3RuntimeFactories()
        self._injected_torch = torch_module
        self.memory_plan: CudaMemoryPlan | None = memory_plan
        self.torch: Any | None = None
        self.device_resolution: WeightedMappingV3DeviceResolution | None = None
        self.device: Any | None = None
        self.device_name: str | None = None
        self.yolo: Any | None = None
        self.dino: Any | None = None
        self.lightglue_extractor: Any | None = None
        self.lightglue_matcher: Any | None = None
        self.lightglue_features: list[dict[str, Any]] = []
        self.lightglue_device: Any | None = None
        self.lightglue_status = WeightedMappingV3RuntimeStatus(
            "lightglue", "NOT_INITIALIZED", "not_initialized"
        )
        self.lightglue_error: str | None = None
        self.sam_predictor: Any | None = None
        self.sam_status = WeightedMappingV3RuntimeStatus(
            "sam2", "NOT_LOADED", "lazy_until_fallback",
            asset_id=self.config.sam2_model_asset_id,
        )
        self.component_status: dict[str, WeightedMappingV3RuntimeStatus] = {}
        self.component_residency: dict[str, str] = {}
        self._initialized = False

    def _planned_residency(self, component: str) -> str:
        if self.memory_plan is not None and component in self.memory_plan.component_residency:
            return str(self.memory_plan.component_residency[component])
        if str(self.device_name or "").startswith("cuda"):
            return "gpu"
        return str(self.device_name or "cpu")

    @staticmethod
    def _path_status(path: Path, *, component: str, asset_id: str) -> None:
        if not path.is_file():
            raise WeightedMappingV3RuntimeFailure(
                f"{component.upper()}_ASSET_MISSING",
                component,
                f"Required model checkpoint is missing: {path}",
                details={"asset_id": asset_id, "asset_path": str(path)},
            )

    def _required_failure(
        self,
        component: str,
        exc: BaseException,
        *,
        code: str,
        asset_id: str | None,
        asset_path: str | None,
    ) -> WeightedMappingV3RuntimeFailure:
        oom = is_cuda_oom(exc, torch_module=self.torch)
        effective_code = "REQUIRED_MODEL_CUDA_OOM" if oom else code
        message = f"{component} initialization failed: {type(exc).__name__}: {exc}"
        self.component_status[component] = WeightedMappingV3RuntimeStatus(
            component, "FAILED", message, effective_code, asset_id, asset_path
        )
        self.component_residency[component] = "failed_cuda_oom" if oom else "failed"
        torch_mod = self.torch
        dev = self.device or self.device_name or "cuda"
        self.close()
        release_cuda_temporaries(torch_mod, device=dev)
        return WeightedMappingV3RuntimeFailure(
            effective_code,
            component,
            message,
            details={
                "asset_id": asset_id,
                "asset_path": asset_path,
                "exception_type": type(exc).__name__,
                "cuda_oom": oom,
                "original_failure_code": code,
            },
        )

    def _set_optional_unavailable(
        self,
        component: str,
        reason: str,
        *,
        code: str,
        asset_id: str | None = None,
        asset_path: str | None = None,
    ) -> WeightedMappingV3RuntimeStatus:
        status = WeightedMappingV3RuntimeStatus(
            component, "UNAVAILABLE", reason, code, asset_id, asset_path
        )
        self.component_status[component] = status
        return status

    def initialize(self) -> "WeightedMappingV3Runtime":
        if self._initialized:
            return self
        if not self.references:
            raise WeightedMappingV3RuntimeFailure(
                "AOI_REFERENCE_SNAPSHOT_EMPTY",
                "references",
                "V3 model initialization requires the run-scoped AOI reference snapshot.",
            )
        try:
            self.torch = self._injected_torch or _load_torch()
            self.device_resolution = resolve_weighted_mapping_v3_device(
                self.config.device, torch_module=self.torch
            )
            self.device = self.device_resolution.device
            self.device_name = self.device_resolution.resolved
        except WeightedMappingV3RuntimeFailure as failure:
            self.component_status["device"] = WeightedMappingV3RuntimeStatus(
                "device", "FAILED", failure.message, failure.code
            )
            raise

        yolo_path = self.assets.yolo_checkpoint
        try:
            self._path_status(
                yolo_path,
                component="yolo",
                asset_id=self.config.yolo_model_asset_id,
            )
            factory = self._factories.yolo or _default_yolo_factory
            self.yolo = factory(checkpoint=yolo_path, device=self.device)
            if self.yolo is None:
                raise RuntimeError("YOLO factory returned no model")
            if hasattr(self.yolo, "predict"):
                self.yolo.predict(
                    np.zeros((320, 320, 3), dtype=np.uint8),
                    device=self.device_name,
                    verbose=False,
                )
            self.component_status["yolo"] = WeightedMappingV3RuntimeStatus(
                "yolo", "AVAILABLE", "loaded", asset_id=self.config.yolo_model_asset_id,
                asset_path=str(yolo_path),
            )
            self.component_residency["yolo"] = self._planned_residency("yolo")
        except Exception as exc:
            failure = self._required_failure(
                "yolo", exc, code="YOLO_INITIALIZATION_FAILED",
                asset_id=self.config.yolo_model_asset_id, asset_path=str(yolo_path),
            )
            raise failure from exc

        dino_path = self.assets.dinov2_checkpoint
        try:
            if not self.assets.dinov2_repository.is_dir():
                raise FileNotFoundError(
                    f"DINOv2 repository is missing: {self.assets.dinov2_repository}"
                )
            self._path_status(
                dino_path,
                component="dino",
                asset_id=self.config.dino_model_asset_id,
            )
            factory = self._factories.dino or _default_dino_factory
            self.dino = factory(
                repository=self.assets.dinov2_repository,
                checkpoint=dino_path,
                device=self.device,
                torch_module=self.torch,
                image_size=DINO_IMAGE_SIZE,
            )
            try:
                self.dino.precision = self.config.dino_precision
            except AttributeError:
                pass  # test doubles may refuse new attributes
            dino_load_status = self.dino.load()
            if dino_load_status != "AVAILABLE":
                error = getattr(self.dino, "error", None)
                raise RuntimeError(f"DINO status={dino_load_status}; error={error}")
            prepared = self.dino.prepare_references(self.references)
            if not isinstance(prepared, Mapping) or prepared.get("status") != "AVAILABLE":
                raise RuntimeError(f"DINO reference preparation failed: {prepared}")
            self.component_status["dino"] = WeightedMappingV3RuntimeStatus(
                "dino", "AVAILABLE", "loaded_and_references_encoded",
                asset_id=self.config.dino_model_asset_id,
                asset_path=f"repository={self.assets.dinov2_repository};checkpoint={dino_path}",
            )
            self.component_status["dino_references"] = WeightedMappingV3RuntimeStatus(
                "dino_references", "AVAILABLE", "encoded",
                asset_path=f"count={prepared.get('reference_count', 0)}",
            )
            self.component_residency["dino"] = self._planned_residency("dino")
        except Exception as exc:
            failure = self._required_failure(
                "dino", exc, code="DINO_INITIALIZATION_FAILED",
                asset_id=self.config.dino_model_asset_id,
                asset_path=f"repository={self.assets.dinov2_repository};checkpoint={dino_path}",
            )
            raise failure from exc

        self._initialize_lightglue()
        if not self.config.enable_sam_fallback:
            self.component_residency["sam2"] = "disabled"
        else:
            planned_sam = self._planned_residency("sam2")
            if planned_sam == "skip_low_vram" or (
                self.memory_plan is not None and not self.memory_plan.sam_fallback_allowed
            ):
                self.component_residency["sam2"] = "skip_low_vram"
                self.sam_status = self._set_optional_unavailable(
                    "sam2",
                    "skipped_low_vram",
                    code="SAM2_SKIPPED_LOW_VRAM",
                    asset_id=self.config.sam2_model_asset_id,
                )
            else:
                self.component_residency.setdefault("sam2", planned_sam)
        self._initialized = True
        return self

    def _initialize_lightglue(self) -> None:
        if not self.config.enable_lightglue:
            self.lightglue_status = WeightedMappingV3RuntimeStatus(
                "lightglue", "DISABLED", "disabled_by_config"
            )
            self.component_status["lightglue"] = self.lightglue_status
            self.component_residency["lightglue"] = "disabled"
            return
        planned = self._planned_residency("lightglue")
        if planned == "skip_low_vram":
            self.lightglue_extractor = None
            self.lightglue_matcher = None
            self.lightglue_features = []
            self.lightglue_device = None
            self.component_residency["lightglue"] = "skip_low_vram"
            self.lightglue_status = self._set_optional_unavailable(
                "lightglue",
                "skipped_low_vram",
                code="LIGHTGLUE_SKIPPED_LOW_VRAM",
            )
            return
        load_device = "cpu" if planned == "cpu_low_vram" else self.device
        try:
            factory = self._factories.lightglue or _default_lightglue_factory
            extractor, matcher, features = factory(
                references=self.references,
                device=load_device,
                torch_module=self.torch,
            )
            self.lightglue_extractor = extractor
            self.lightglue_matcher = matcher
            self.lightglue_features = list(features or [])
            self.lightglue_device = load_device
            if not self.lightglue_features:
                self.component_residency["lightglue"] = "unavailable"
                self.lightglue_status = self._set_optional_unavailable(
                    "lightglue", "reference_features_unavailable",
                    code="LIGHTGLUE_REFERENCE_FEATURES_UNAVAILABLE",
                )
            else:
                self.lightglue_status = WeightedMappingV3RuntimeStatus(
                    "lightglue", "AVAILABLE", "loaded_and_reference_features_encoded"
                )
                self.component_status["lightglue"] = self.lightglue_status
                self.component_residency["lightglue"] = planned
        except Exception as exc:
            self.lightglue_extractor = None
            self.lightglue_matcher = None
            self.lightglue_features = []
            self.lightglue_device = None
            self.lightglue_error = f"{type(exc).__name__}: {exc}"
            oom = is_cuda_oom(exc, torch_module=self.torch)
            if oom:
                release_cuda_temporaries(self.torch, device=self.device or "cuda")
                self.component_residency["lightglue"] = "skipped_after_oom"
            else:
                self.component_residency["lightglue"] = "unavailable"
            self.lightglue_status = self._set_optional_unavailable(
                "lightglue",
                self.lightglue_error,
                code="LIGHTGLUE_CUDA_OOM" if oom else "LIGHTGLUE_INITIALIZATION_FAILED",
            )

    def get_sam_predictor(self) -> Any:
        """Load SAM2 only after the YOLO fallback path requests it."""
        if not self.config.enable_sam_fallback:
            self.sam_status = WeightedMappingV3RuntimeStatus(
                "sam2", "DISABLED", "disabled_by_config",
                asset_id=self.config.sam2_model_asset_id,
            )
            self.component_status["sam2"] = self.sam_status
            self.component_residency["sam2"] = "disabled"
            raise WeightedMappingV3RuntimeFailure(
                "SAM2_DISABLED", "sam2", "SAM2 fallback is disabled by V3 configuration."
            )
        planned = self._planned_residency("sam2")
        current_residency = self.component_residency.get("sam2")
        sam_allowed = self.memory_plan.sam_fallback_allowed if self.memory_plan is not None else True
        if (
            planned == "skip_low_vram"
            or not sam_allowed
            or current_residency in {"skip_low_vram", "unloaded_after_oom", "skipped_after_oom"}
        ):
            residency_tag = (
                current_residency
                if current_residency in {"unloaded_after_oom", "skipped_after_oom"}
                else "skip_low_vram"
            )
            self.component_residency["sam2"] = residency_tag
            code = "SAM2_UNLOADED_AFTER_OOM" if residency_tag == "unloaded_after_oom" else "SAM2_SKIPPED_LOW_VRAM"
            self.sam_status = self._set_optional_unavailable(
                "sam2",
                residency_tag,
                code=code,
                asset_id=self.config.sam2_model_asset_id,
            )
            raise WeightedMappingV3RuntimeFailure(
                code,
                "sam2",
                f"SAM2 fallback is unavailable ({residency_tag}).",
            )
        if self.sam_predictor is not None:
            return self.sam_predictor
        checkpoint = self.assets.sam2_checkpoint
        asset_id = self.config.sam2_model_asset_id
        if checkpoint is None or not checkpoint.is_file():
            message = (
                "SAM2 checkpoint was not resolved."
                if checkpoint is None
                else f"SAM2 checkpoint is missing: {checkpoint}"
            )
            self.component_residency["sam2"] = "unavailable"
            self.sam_status = self._set_optional_unavailable(
                "sam2", message, code="SAM2_ASSET_UNAVAILABLE",
                asset_id=asset_id, asset_path=str(checkpoint) if checkpoint else None,
            )
            raise WeightedMappingV3RuntimeFailure(
                "SAM2_ASSET_UNAVAILABLE", "sam2", message,
                details={"asset_id": asset_id, "asset_path": str(checkpoint) if checkpoint else None},
            )
        try:
            factory = self._factories.sam2_predictor or _default_sam2_factory
            self.sam_predictor = factory(
                checkpoint=checkpoint,
                model_cfg=self.assets.sam2_config,
                device=self.device,
            )
            self.sam_status = WeightedMappingV3RuntimeStatus(
                "sam2", "AVAILABLE", "loaded_on_demand", asset_id=asset_id,
                asset_path=str(checkpoint),
            )
            self.component_status["sam2"] = self.sam_status
            self.component_residency["sam2"] = planned
            return self.sam_predictor
        except Exception as exc:
            self.sam_predictor = None
            oom = is_cuda_oom(exc, torch_module=self.torch)
            if oom:
                release_cuda_temporaries(self.torch, device=self.device or "cuda")
                self.component_residency["sam2"] = "skipped_after_oom"
            else:
                self.component_residency["sam2"] = "unavailable"
            code = "SAM2_CUDA_OOM" if oom else "SAM2_INITIALIZATION_FAILED"
            message = f"SAM2 initialization failed: {type(exc).__name__}: {exc}"
            self.sam_status = self._set_optional_unavailable(
                "sam2", message, code=code,
                asset_id=asset_id, asset_path=str(checkpoint),
            )
            raise WeightedMappingV3RuntimeFailure(
                code, "sam2", message,
                details={
                    "asset_id": asset_id,
                    "asset_path": str(checkpoint),
                    "exception_type": type(exc).__name__,
                    "cuda_oom": oom,
                },
            ) from exc

    def unload_optional_gpu_components(self, *, reason: str = "cuda_oom") -> list[str]:
        """Release optional GPU components (LightGlue, SAM2) to recover VRAM."""
        unloaded: list[str] = []
        if (
            self.component_residency.get("lightglue") == "gpu"
            and (
                self.lightglue_extractor is not None
                or self.lightglue_matcher is not None
                or self.lightglue_features
            )
        ):
            self.lightglue_extractor = None
            self.lightglue_matcher = None
            self.lightglue_features = []
            self.lightglue_error = reason
            self.component_residency["lightglue"] = "unloaded_after_oom"
            self.lightglue_status = WeightedMappingV3RuntimeStatus(
                "lightglue",
                "UNLOADED_AFTER_OOM",
                reason,
                "LIGHTGLUE_UNLOADED_AFTER_OOM",
            )
            self.component_status["lightglue"] = self.lightglue_status
            unloaded.append("lightglue")
            logger.warning(
                "Unloaded optional GPU component after CUDA OOM "
                "(component=lightglue, reason=%s)",
                reason,
            )

        if (
            self.sam_predictor is not None
            or self.component_residency.get("sam2") in {"gpu", "lazy_gpu"}
        ):
            for method_name in ("close", "reset_predictor"):
                method = getattr(self.sam_predictor, method_name, None)
                if callable(method):
                    try:
                        method()
                    except Exception:
                        pass
            self.sam_predictor = None
            self.component_residency["sam2"] = "unloaded_after_oom"
            self.sam_status = WeightedMappingV3RuntimeStatus(
                "sam2",
                "UNLOADED_AFTER_OOM",
                reason,
                "SAM2_UNLOADED_AFTER_OOM",
                asset_id=self.config.sam2_model_asset_id,
            )
            self.component_status["sam2"] = self.sam_status
            unloaded.append("sam2")
            logger.warning(
                "Unloaded optional GPU component after CUDA OOM (component=sam2, reason=%s)",
                reason,
            )

        release_cuda_temporaries(self.torch, device=self.device or self.device_name or "cuda")
        return unloaded

    def model_manifest(self) -> dict[str, Any]:
        return {
            "model_profile_id": self.config.model_profile_id,
            "asset_ids": {
                "yolo": self.config.yolo_model_asset_id,
                "dinov2": self.config.dino_model_asset_id,
                "sam2": self.config.sam2_model_asset_id,
            },
            "assets": self.assets.to_dict(),
            "device": self.device_resolution.to_dict() if self.device_resolution else None,
            "cuda_memory_plan": self.memory_plan.to_dict() if self.memory_plan is not None else None,
            "component_residency": dict(self.component_residency),
            "components": {
                name: status.to_dict() for name, status in sorted(self.component_status.items())
            },
        }

    def close(self) -> None:
        for model in (self.dino, self.sam_predictor):
            close = getattr(model, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    pass
        self.yolo = None
        self.dino = None
        self.sam_predictor = None
        self.lightglue_extractor = None
        self.lightglue_matcher = None
        self.lightglue_features = []
        self._initialized = False
        gc.collect()
        if self.torch is not None:
            try:
                if self.device_name == "cuda" and self.torch.cuda.is_available():
                    release_cuda_temporaries(self.torch, device=self.device or "cuda")
                elif self.device_name == "mps" and self.torch.backends.mps.is_available():
                    self.torch.mps.empty_cache()
            except Exception:
                pass


__all__ = [
    "DinoV2ReferenceMatcherV3",
    "WeightedMappingV3DeviceResolution",
    "WeightedMappingV3ModelAssets",
    "WeightedMappingV3Runtime",
    "WeightedMappingV3RuntimeFactories",
    "WeightedMappingV3RuntimeFailure",
    "WeightedMappingV3RuntimeStatus",
    "resolve_weighted_mapping_v3_device",
]
