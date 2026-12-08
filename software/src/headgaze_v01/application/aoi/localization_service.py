"""Cross-recording AOI localization.

The service in this module is deliberately independent from Qt and from the
command-line experiments under ``tmp/``.  It turns an immutable AOI reference
into one recording-local anchor at a time:

    reference image + mask -> sampled target frames -> proposals
    -> DINOv2 appearance ranking -> SAM2 box refinement -> local anchor

All model/runtime dependencies are lazy and injectable.  Tests can therefore
exercise the ranking and persistence rules without importing torch, OpenCV, or
SAM2.  A missing optional runtime is reported as a structured result instead
of being replaced with a geometric/fake mask.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import (
    dataclass,
    fields,
)
import math
import os
from pathlib import Path
from typing import Optional, Protocol

import numpy as np

from headgaze_v01.api.errors import ErrorCode, HeadGazeError
from headgaze_v01.application.asset_paths import asset_path, third_party_path
from headgaze_v01.infrastructure.cuda_memory import notify_gpu_workload_starting
from headgaze_v01.application.aoi.geometry import mask_area, mask_to_bbox
from headgaze_v01.application.aoi.models import AoiAnchor
from headgaze_v01.application.aoi.rle import encode_mask
from headgaze_v01.domain.text import QT_TRANSLATE_NOOP, CoreText


class CancellationPort(Protocol):
    """Core-side cancellation check; any object with ``is_cancel_requested()`` fits."""

    def is_cancel_requested(self) -> bool: ...


@dataclass(frozen=True)
class AoiLocalizationConfig:
    """Bounded, reproducible settings for one localization batch."""

    sample_stride: int = 30
    max_frames: Optional[int] = None
    top_coarse_candidates: int = 12
    top_refined_candidates: int = 4
    max_proposals_per_frame: int = 96
    proposal_grid_size: int = 6
    proposal_scales: tuple[float, ...] = (0.75, 1.0, 1.35)
    overwrite_existing_anchor: bool = False

    def __post_init__(self) -> None:
        if self.sample_stride < 1:
            raise ValueError("sample_stride must be positive")
        if self.max_frames is not None and self.max_frames < 1:
            raise ValueError("max_frames must be positive when provided")
        if self.top_coarse_candidates < 1:
            raise ValueError("top_coarse_candidates must be positive")
        if self.top_refined_candidates < 1:
            raise ValueError("top_refined_candidates must be positive")
        if self.top_refined_candidates > self.top_coarse_candidates:
            raise ValueError("top_refined_candidates cannot exceed top_coarse_candidates")
        if self.max_proposals_per_frame < 1:
            raise ValueError("max_proposals_per_frame must be positive")
        if self.proposal_grid_size < 2:
            raise ValueError("proposal_grid_size must be at least 2")
        if not self.proposal_scales or any(float(scale) <= 0 for scale in self.proposal_scales):
            raise ValueError("proposal_scales must contain positive values")

    @classmethod
    def from_value(cls, value: object | None) -> "AoiLocalizationConfig":
        """Coerce a DTO-like mapping while ignoring unknown UI fields."""
        if value is None:
            return cls()
        if isinstance(value, cls):
            return value
        if not isinstance(value, Mapping):
            raise ValueError("AOI localization config must be a mapping or AoiLocalizationConfig")
        valid_names = {item.name for item in fields(cls)}
        payload = {key: item for key, item in value.items() if key in valid_names}
        if "proposal_scales" in payload:
            payload["proposal_scales"] = tuple(float(item) for item in payload["proposal_scales"])
        return cls(**payload)


@dataclass(frozen=True)
class AoiLocalizationCandidate:
    """One refined target-frame candidate."""

    frame_idx: int
    bbox: tuple[int, int, int, int]
    appearance_score: float
    shape_score: float
    final_score: float
    mask_rle: str
    mask_area: int


@dataclass(frozen=True)
class AoiLocalizationResult:
    """Independent outcome for one target recording."""

    recording_id: str
    aoi_id: str
    status: str
    message: str
    source_recording_id: Optional[str] = None
    source_frame_idx: Optional[int] = None
    analysis_source_id: str = "original_scene"
    analysis_source_kind: str = "original_scene"
    source_video_sha256: Optional[str] = None
    transfer_run_id: Optional[str] = None
    alignment_id: Optional[str] = None
    event_projection_id: Optional[str] = None
    candidate: Optional[AoiLocalizationCandidate] = None
    anchor: Optional[AoiAnchor] = None
    error_code: Optional[str] = None


class FrameReaderProtocol(Protocol):
    def read_rgb(self, video_path: Path, frame_idx: int) -> np.ndarray:
        """Read one RGB frame in the source video's native resolution."""


class FeatureExtractorProtocol(Protocol):
    @property
    def backend_name(self) -> str:
        ...

    def embed(self, images: Sequence[np.ndarray]) -> np.ndarray:
        """Return one normalized feature vector per image."""


class RegionProposalProtocol(Protocol):
    def propose(
        self,
        reference_bbox: tuple[int, int, int, int],
        reference_shape: tuple[int, int],
        target_shape: tuple[int, int],
    ) -> Sequence[tuple[int, int, int, int]]:
        ...


class CandidateSegmenterProtocol(Protocol):
    def segment_image_prompt(
        self,
        image_rgb: np.ndarray,
        points: Optional[Sequence[tuple[float, float]]] = None,
        point_labels: Optional[Sequence[int]] = None,
        bbox: Optional[tuple[float, float, float, float]] = None,
    ) -> np.ndarray:
        ...


class OpenCVFrameReader(FrameReaderProtocol):
    """Lazy OpenCV reader with one capture per worker/service instance."""

    def __init__(self) -> None:
        self._captures: dict[str, object] = {}

    def read_rgb(self, video_path: Path, frame_idx: int) -> np.ndarray:
        try:
            import cv2
        except Exception as error:  # pragma: no cover - depends on optional runtime
            raise HeadGazeError(
                ErrorCode.AOI_LOCALIZATION_UNAVAILABLE,
                f"OpenCV is required for AOI localization: {error}",
                recoverable=True,
                suggested_action=CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Install OpenCV, then retry AOI matching.")),
            ) from error

        key = str(video_path)
        capture = self._captures.get(key)
        if capture is None or not capture.isOpened():
            capture = cv2.VideoCapture(key)
            if not capture.isOpened():
                raise HeadGazeError(
                    ErrorCode.AOI_LOCALIZATION_FAILED,
                    f"Could not open target scene video: {video_path}",
                    recoverable=True,
                )
            self._captures[key] = capture
        capture.set(cv2.CAP_PROP_POS_FRAMES, int(frame_idx))
        ok, frame_bgr = capture.read()
        if not ok or frame_bgr is None:
            raise HeadGazeError(
                ErrorCode.AOI_LOCALIZATION_FAILED,
                f"Could not decode target frame {frame_idx} from {video_path}",
                recoverable=True,
            )
        return cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2RGB)

    def close(self) -> None:
        for capture in self._captures.values():
            try:
                capture.release()
            except Exception:
                pass
        self._captures.clear()


class SlidingWindowProposalProvider(RegionProposalProtocol):
    """Deterministic, bounded multi-scale proposals from the reference shape."""

    def __init__(
        self,
        *,
        grid_size: int = 6,
        scales: Sequence[float] = (0.75, 1.0, 1.35),
        max_proposals: int = 96,
    ) -> None:
        self.grid_size = max(2, int(grid_size))
        self.scales = tuple(float(value) for value in scales if float(value) > 0)
        self.max_proposals = max(1, int(max_proposals))

    def propose(
        self,
        reference_bbox: tuple[int, int, int, int],
        reference_shape: tuple[int, int],
        target_shape: tuple[int, int],
    ) -> Sequence[tuple[int, int, int, int]]:
        ref_x, ref_y, ref_w, ref_h = (int(value) for value in reference_bbox)
        ref_height, ref_width = (int(value) for value in reference_shape)
        target_height, target_width = (int(value) for value in target_shape)
        if ref_w <= 0 or ref_h <= 0 or ref_width <= 0 or ref_height <= 0:
            return ()

        base_w = max(8, int(round(target_width * ref_w / ref_width)))
        base_h = max(8, int(round(target_height * ref_h / ref_height)))
        proposals: list[tuple[int, int, int, int]] = []
        for scale in self.scales:
            box_w = min(target_width, max(8, int(round(base_w * scale))))
            box_h = min(target_height, max(8, int(round(base_h * scale))))
            max_x = max(0, target_width - box_w)
            max_y = max(0, target_height - box_h)
            x_positions = np.linspace(0, max_x, self.grid_size, dtype=int)
            y_positions = np.linspace(0, max_y, self.grid_size, dtype=int)
            for y in y_positions:
                for x in x_positions:
                    bbox = (int(x), int(y), int(box_w), int(box_h))
                    if bbox not in proposals:
                        proposals.append(bbox)
                        if len(proposals) >= self.max_proposals:
                            return tuple(proposals)
        return tuple(proposals)


class DinoV2FeatureExtractor(FeatureExtractorProtocol):
    """Lazy DINOv2 CLS embedding adapter used by the formal localizer."""

    def __init__(
        self,
        model_name: str = "dinov2_vitb14",
        device: Optional[str] = None,
        repo: Optional[str | Path] = None,
        checkpoint: Optional[str | Path] = None,
    ) -> None:
        self.model_name = model_name
        self._device_name = device or os.environ.get("HMET_DINO_DEVICE")
        self._explicit_repo = repo
        self._repo = self._resolve_repo(repo)
        self._checkpoint = self._resolve_checkpoint(checkpoint)
        self._torch = None
        self._model = None
        self._device: Optional[str] = None

    def set_runtime_paths(
        self,
        *,
        checkpoint: Optional[str | Path] = None,
        repo: Optional[str | Path] = None,
    ) -> None:
        """Hot-update DINOv2 repository or checkpoint path without restarting."""
        new_repo = self._resolve_repo(repo if repo is not None else self._explicit_repo)
        new_checkpoint = self._resolve_checkpoint(checkpoint)
        if new_repo == self._repo and new_checkpoint == self._checkpoint:
            return
        self._repo = new_repo
        self._checkpoint = new_checkpoint
        self._model = None

    @property
    def backend_name(self) -> str:
        return f"DINOv2:{self.model_name}"

    @property
    def device(self) -> Optional[str]:
        return self._device

    @staticmethod
    def _resolve_repo(repo: Optional[str | Path]) -> Path:
        if repo:
            return Path(repo).expanduser().resolve()
        configured = os.environ.get("HMET_DINO_REPO")
        if configured:
            return Path(configured).expanduser().resolve()
        return third_party_path("dinov2", "facebookresearch_dinov2_main")

    @staticmethod
    def _resolve_checkpoint(checkpoint: Optional[str | Path]) -> Path:
        if checkpoint:
            return Path(checkpoint).expanduser().resolve()
        configured = os.environ.get("HMET_DINO_CHECKPOINT")
        if configured:
            return Path(configured).expanduser().resolve()
        return asset_path(
            "checkpoints", "aoi_mapping_v3", "dinov2", "dinov2_vitb14_pretrain.pth"
        )

    def _load(self) -> None:
        if self._model is not None:
            return
        if not self._repo.is_dir() or not self._checkpoint.is_file():
            raise HeadGazeError(
                ErrorCode.AOI_LOCALIZATION_UNAVAILABLE,
                "DINOv2 repository or checkpoint is missing: "
                f"{self._repo} / {self._checkpoint}",
                recoverable=True,
                suggested_action=CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Set HMET_DINO_REPO and HMET_DINO_CHECKPOINT, then retry.")),
            )
        try:
            import torch
        except Exception as error:  # pragma: no cover - optional runtime
            raise HeadGazeError(
                ErrorCode.AOI_LOCALIZATION_UNAVAILABLE,
                f"DINOv2 runtime dependencies could not be imported: {error}",
                recoverable=True,
            ) from error

        device = self._device_name
        if not device:
            if torch.cuda.is_available():
                device = "cuda"
            elif getattr(torch.backends, "mps", None) and torch.backends.mps.is_available():
                device = "mps"
            else:
                device = "cpu"
        try:
            model = torch.hub.load(
                str(self._repo),
                self.model_name,
                source="local",
                pretrained=False,
            )
            state = torch.load(str(self._checkpoint), map_location="cpu")
            model.load_state_dict(state, strict=True)
            del state
            if str(device).startswith("cuda"):
                notify_gpu_workload_starting("aoi_dinov2")
            model.eval().to(device)
        except HeadGazeError:
            raise
        except Exception as error:  # pragma: no cover - depends on model runtime
            raise HeadGazeError(
                ErrorCode.AOI_LOCALIZATION_UNAVAILABLE,
                f"DINOv2 model could not be loaded: {error}",
                recoverable=True,
                suggested_action=CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Check the DINOv2 checkpoint, source folder and device settings.")),
            ) from error
        self._torch = torch
        self._model = model
        self._device = device

    def embed(self, images: Sequence[np.ndarray]) -> np.ndarray:
        self._load()
        if not images:
            return np.empty((0, 0), dtype=np.float32)
        torch = self._torch
        model = self._model
        if torch is None or model is None:  # pragma: no cover - defensive
            raise RuntimeError("DINOv2 model is not loaded")
        tensors = []
        for image in images:
            array = np.asarray(image, dtype=np.uint8)
            if array.ndim != 3 or array.shape[2] != 3 or array.size == 0:
                raise ValueError("DINOv2 received an invalid RGB image")
            tensor = torch.from_numpy(array).permute(2, 0, 1).float().div(255.0)
            tensor = torch.nn.functional.interpolate(
                tensor.unsqueeze(0), size=(518, 518), mode="bilinear", align_corners=False
            ).squeeze(0)
            tensors.append(tensor)
        batch = torch.stack(tensors, dim=0)
        mean = torch.tensor([0.485, 0.456, 0.406], device=batch.device).view(1, 3, 1, 1)
        std = torch.tensor([0.229, 0.224, 0.225], device=batch.device).view(1, 3, 1, 1)
        batch = ((batch - mean) / std).to(self._device)
        with torch.inference_mode():
            output = model.forward_features(batch)
            if isinstance(output, Mapping):
                features = output.get("x_norm_clstoken")
            else:
                features = output
            if features is None:
                raise RuntimeError("DINOv2 did not return CLS features")
            values = features.detach().float().cpu().numpy()
        norms = np.linalg.norm(values, axis=1, keepdims=True)
        return values / np.maximum(norms, 1e-8)

    def close(self) -> None:
        self._model = None
        self._torch = None


def _crop_box(image_rgb: np.ndarray, bbox: tuple[int, int, int, int]) -> np.ndarray:
    x, y, width, height = (int(value) for value in bbox)
    image_height, image_width = image_rgb.shape[:2]
    x1 = max(0, min(x, max(0, image_width - 1)))
    y1 = max(0, min(y, max(0, image_height - 1)))
    x2 = max(x1 + 1, min(image_width, x + max(1, width)))
    y2 = max(y1 + 1, min(image_height, y + max(1, height)))
    return np.asarray(image_rgb[y1:y2, x1:x2]).copy()


def _masked_crop(image_rgb: np.ndarray, mask: np.ndarray) -> tuple[np.ndarray, tuple[int, int, int, int]]:
    bbox = mask_to_bbox(mask)
    if bbox[0] is None:
        raise ValueError("AOI reference or candidate mask is empty")
    x, y, width, height = (int(value) for value in bbox)
    crop = _crop_box(image_rgb, (x, y, width, height))
    crop_mask = np.asarray(mask[y : y + height, x : x + width]) > 0
    if crop_mask.shape != crop.shape[:2]:
        raise ValueError("AOI mask and image crop dimensions do not match")
    if not np.all(crop_mask):
        pixels = crop[crop_mask]
        fill = (
            np.median(pixels, axis=0).astype(np.uint8)
            if pixels.size
            else np.array([128, 128, 128], dtype=np.uint8)
        )
        crop[~crop_mask] = fill
    return crop, (x, y, width, height)


def _cosine_to_unit(value: float) -> float:
    return float(np.clip((float(value) + 1.0) / 2.0, 0.0, 1.0))


def _shape_similarity(reference_mask: np.ndarray, candidate_mask: np.ndarray) -> float:
    ref_bbox = mask_to_bbox(reference_mask)
    candidate_bbox = mask_to_bbox(candidate_mask)
    if ref_bbox[0] is None or candidate_bbox[0] is None:
        return 0.0
    ref_width, ref_height = max(1, int(ref_bbox[2])), max(1, int(ref_bbox[3]))
    candidate_width, candidate_height = max(1, int(candidate_bbox[2])), max(1, int(candidate_bbox[3]))
    ref_fill = mask_area(reference_mask) / float(ref_width * ref_height)
    candidate_fill = mask_area(candidate_mask) / float(candidate_width * candidate_height)
    aspect_delta = abs(math.log((candidate_width / candidate_height) / (ref_width / ref_height)))
    fill_delta = abs(math.log((candidate_fill + 1e-6) / (ref_fill + 1e-6)))
    return float(math.exp(-0.5 * aspect_delta - fill_delta))


def _is_cancelled(cancellation: Optional[CancellationPort]) -> bool:
    return cancellation is not None and cancellation.is_cancel_requested()


class AoiLocalizationService:
    """Locate and persist independent local anchors for target recordings."""

    def __init__(
        self,
        *,
        frame_reader: FrameReaderProtocol,
        feature_extractor: FeatureExtractorProtocol,
        proposal_provider: RegionProposalProtocol,
        segmenter: CandidateSegmenterProtocol,
        anchor_writer: Callable[..., AoiAnchor],
    ) -> None:
        self._frame_reader = frame_reader
        self._feature_extractor = feature_extractor
        self._proposal_provider = proposal_provider
        self._segmenter = segmenter
        self._anchor_writer = anchor_writer

    @property
    def backend_name(self) -> str:
        return f"{self._feature_extractor.backend_name}+SAM2"

    def localize_recording(
        self,
        *,
        project_id: str,
        aoi_id: str,
        target_recording_id: str,
        target_video_path: Path,
        target_frame_count: int,
        reference_image_rgb: np.ndarray,
        reference_mask: np.ndarray,
        source_recording_id: Optional[str],
        source_frame_idx: Optional[int],
        reference_id: Optional[str],
        variant_id: Optional[str],
        reference_role: Optional[str],
        existing_anchor: Optional[AoiAnchor] = None,
        config: object | None = None,
        progress: Optional[Callable[[int, int, str], None]] = None,
        cancellation: Optional[CancellationPort] = None,
        analysis_source_id: str = "original_scene",
        analysis_source_kind: str = "original_scene",
        source_video_sha256: Optional[str] = None,
        transfer_run_id: Optional[str] = None,
        alignment_id: Optional[str] = None,
        event_projection_id: Optional[str] = None,
    ) -> AoiLocalizationResult:
        settings = AoiLocalizationConfig.from_value(config)
        source_id = str(analysis_source_id or "original_scene")
        source_kind = str(analysis_source_kind or "original_scene")

        # Keep the callback compatible with older injected writers while
        # making the external path explicitly source-pinned.  The production
        # writer accepts all fields; legacy test doubles can still exercise
        # the original-scene path without learning the new provenance shape.
        source_kwargs = (
            {
                "analysis_source_id": source_id,
                "analysis_source_kind": source_kind,
                "source_video_sha256": source_video_sha256,
                "transfer_run_id": transfer_run_id,
                "alignment_id": alignment_id,
                "event_projection_id": event_projection_id,
            }
            if source_id != "original_scene"
            else {}
        )
        if existing_anchor is not None and not settings.overwrite_existing_anchor:
            return AoiLocalizationResult(
                recording_id=target_recording_id,
                aoi_id=aoi_id,
                status="SKIPPED_EXISTING_ANCHOR",
                message="Recording-local AOI anchor already exists; it was preserved.",
                source_recording_id=source_recording_id,
                source_frame_idx=source_frame_idx,
                analysis_source_id=source_id,
                analysis_source_kind=source_kind,
                source_video_sha256=source_video_sha256,
                transfer_run_id=transfer_run_id,
                alignment_id=alignment_id,
                event_projection_id=event_projection_id,
                anchor=existing_anchor,
            )

        try:
            reference_image = np.asarray(reference_image_rgb, dtype=np.uint8)
            reference_mask_array = (np.asarray(reference_mask) > 0).astype(np.uint8)
            if reference_image.ndim != 3 or reference_image.shape[2] != 3:
                raise ValueError("AOI reference image must have shape (height, width, 3)")
            if reference_mask_array.shape != reference_image.shape[:2]:
                raise ValueError("AOI reference image and mask dimensions do not match")
            if mask_area(reference_mask_array) <= 0:
                raise ValueError("AOI reference mask is empty")
            if target_frame_count <= 0:
                raise ValueError("Target recording has no decodable frames")

            reference_crop, reference_bbox = _masked_crop(reference_image, reference_mask_array)

            # A same-recording reference is already in the correct coordinate
            # system.  It still goes through this service so provenance and
            # anchor persistence use exactly the same formal path.
            if source_recording_id and target_recording_id == source_recording_id:
                anchor = self._anchor_writer(
                    project_id=project_id,
                    recording_id=target_recording_id,
                    aoi_id=aoi_id,
                    frame_idx=int(source_frame_idx or 0),
                    mask_rle=encode_mask(reference_mask_array),
                    variant_id=variant_id,
                    reference_id=reference_id,
                    reference_role=reference_role,
                    localization_method="LOCAL_CANONICAL",
                    localization_score=1.0,
                    source_recording_id=source_recording_id,
                    source_frame_idx=source_frame_idx,
                    **source_kwargs,
                )
                return AoiLocalizationResult(
                    recording_id=target_recording_id,
                    aoi_id=aoi_id,
                    status="SUCCEEDED",
                    message="Same-recording canonical AOI anchor persisted.",
                    source_recording_id=source_recording_id,
                    source_frame_idx=source_frame_idx,
                    analysis_source_id=source_id,
                    analysis_source_kind=source_kind,
                    source_video_sha256=source_video_sha256,
                    transfer_run_id=transfer_run_id,
                    alignment_id=alignment_id,
                    event_projection_id=event_projection_id,
                    anchor=anchor,
                )

            frame_indices = list(range(0, int(target_frame_count), settings.sample_stride))
            if settings.max_frames is not None:
                frame_indices = frame_indices[: settings.max_frames]
            if not frame_indices:
                raise ValueError("No target frames were selected for localization")
            if progress is not None:
                progress(0, len(frame_indices), "Preparing DINOv2 reference features…")
            reference_features = self._feature_extractor.embed([reference_crop])
            if reference_features.shape[0] != 1:
                raise ValueError("DINOv2 did not return one reference feature")
            reference_feature = reference_features[0]

            coarse: list[tuple[float, int, tuple[int, int, int, int], np.ndarray]] = []
            for position, frame_idx in enumerate(frame_indices, start=1):
                if _is_cancelled(cancellation):
                    return AoiLocalizationResult(
                        recording_id=target_recording_id,
                        aoi_id=aoi_id,
                        status="CANCELLED",
                        message="AOI localization was cancelled.",
                        source_recording_id=source_recording_id,
                        source_frame_idx=source_frame_idx,
                        analysis_source_id=source_id,
                        analysis_source_kind=source_kind,
                        source_video_sha256=source_video_sha256,
                        transfer_run_id=transfer_run_id,
                        alignment_id=alignment_id,
                        event_projection_id=event_projection_id,
                        error_code=ErrorCode.JOB_CANCELLED.value,
                    )
                frame_rgb = self._frame_reader.read_rgb(Path(target_video_path), frame_idx)
                proposals = tuple(
                    self._proposal_provider.propose(
                        reference_bbox,
                        reference_image.shape[:2],
                        frame_rgb.shape[:2],
                    )
                )
                crops = [_crop_box(frame_rgb, bbox) for bbox in proposals]
                if crops:
                    features = self._feature_extractor.embed(crops)
                    for bbox, feature in zip(proposals, features, strict=True):
                        score = _cosine_to_unit(float(np.dot(reference_feature, feature)))
                        coarse.append((score, frame_idx, bbox, frame_rgb))
                coarse.sort(key=lambda item: item[0], reverse=True)
                del coarse[settings.top_coarse_candidates :]
                if progress is not None:
                    progress(position, len(frame_indices), f"Searching target frames ({position}/{len(frame_indices)})…")

            refined: list[AoiLocalizationCandidate] = []
            for coarse_score, frame_idx, bbox, frame_rgb in coarse[: settings.top_refined_candidates]:
                if _is_cancelled(cancellation):
                    return AoiLocalizationResult(
                        recording_id=target_recording_id,
                        aoi_id=aoi_id,
                        status="CANCELLED",
                        message="AOI localization was cancelled.",
                        source_recording_id=source_recording_id,
                        source_frame_idx=source_frame_idx,
                        analysis_source_id=source_id,
                        analysis_source_kind=source_kind,
                        source_video_sha256=source_video_sha256,
                        transfer_run_id=transfer_run_id,
                        alignment_id=alignment_id,
                        event_projection_id=event_projection_id,
                        error_code=ErrorCode.JOB_CANCELLED.value,
                    )
                mask = np.asarray(self._segmenter.segment_image_prompt(frame_rgb, bbox=bbox))
                if mask.ndim != 2 or mask.shape != frame_rgb.shape[:2] or mask_area(mask) <= 0:
                    continue
                candidate_crop, candidate_bbox = _masked_crop(frame_rgb, mask)
                candidate_features = self._feature_extractor.embed([candidate_crop])
                appearance_score = _cosine_to_unit(float(np.dot(reference_feature, candidate_features[0])))
                shape_score = _shape_similarity(reference_mask_array, mask)
                final_score = 0.70 * appearance_score + 0.30 * shape_score
                refined.append(
                    AoiLocalizationCandidate(
                        frame_idx=int(frame_idx),
                        bbox=tuple(int(value) for value in candidate_bbox),
                        appearance_score=appearance_score,
                        shape_score=shape_score,
                        final_score=final_score,
                        mask_rle=encode_mask((mask > 0).astype(np.uint8)),
                        mask_area=mask_area(mask),
                    )
                )

            if not refined:
                raise ValueError("DINOv2/SAM2 produced no valid target candidate")
            candidate = max(refined, key=lambda item: item.final_score)
            anchor = self._anchor_writer(
                project_id=project_id,
                recording_id=target_recording_id,
                aoi_id=aoi_id,
                frame_idx=candidate.frame_idx,
                mask_rle=candidate.mask_rle,
                variant_id=variant_id,
                reference_id=reference_id,
                reference_role=reference_role,
                localization_method=self.backend_name,
                localization_score=candidate.final_score,
                source_recording_id=source_recording_id,
                source_frame_idx=source_frame_idx,
                **source_kwargs,
            )
            return AoiLocalizationResult(
                recording_id=target_recording_id,
                aoi_id=aoi_id,
                status="SUCCEEDED",
                message=f"Recording-local AOI anchor saved at frame {candidate.frame_idx}.",
                source_recording_id=source_recording_id,
                source_frame_idx=source_frame_idx,
                analysis_source_id=source_id,
                analysis_source_kind=source_kind,
                source_video_sha256=source_video_sha256,
                transfer_run_id=transfer_run_id,
                alignment_id=alignment_id,
                event_projection_id=event_projection_id,
                candidate=candidate,
                anchor=anchor,
            )
        except HeadGazeError as error:
            return AoiLocalizationResult(
                recording_id=target_recording_id,
                aoi_id=aoi_id,
                status=(
                    "UNAVAILABLE"
                    if error.code is ErrorCode.AOI_LOCALIZATION_UNAVAILABLE
                    else "FAILED"
                ),
                message=error.message,
                source_recording_id=source_recording_id,
                source_frame_idx=source_frame_idx,
                analysis_source_id=source_id,
                analysis_source_kind=source_kind,
                source_video_sha256=source_video_sha256,
                transfer_run_id=transfer_run_id,
                alignment_id=alignment_id,
                event_projection_id=event_projection_id,
                error_code=error.code.value,
            )
        except Exception as error:
            return AoiLocalizationResult(
                recording_id=target_recording_id,
                aoi_id=aoi_id,
                status="FAILED",
                message=str(error),
                source_recording_id=source_recording_id,
                source_frame_idx=source_frame_idx,
                analysis_source_id=source_id,
                analysis_source_kind=source_kind,
                source_video_sha256=source_video_sha256,
                transfer_run_id=transfer_run_id,
                alignment_id=alignment_id,
                event_projection_id=event_projection_id,
                error_code=ErrorCode.AOI_LOCALIZATION_FAILED.value,
            )

    def close(self) -> None:
        for dependency in (self._frame_reader, self._feature_extractor):
            close = getattr(dependency, "close", None)
            if callable(close):
                close()
