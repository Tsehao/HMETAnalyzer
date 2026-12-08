"""Lazy bridges for the official Cutie and XMem inference APIs.

The bridges deliberately import heavyweight model packages only when a tracking
run starts.  This keeps normal GUI startup lightweight while ensuring every
emitted mask comes from the selected official model rather than a geometric
fallback.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
import gc
from pathlib import Path
from typing import Optional

import numpy as np

from headgaze_v01.api.errors import ErrorCode, HeadGazeError
from headgaze_v01.application.asset_paths import ensure_vendor_import_path
from headgaze_v01.infrastructure.cuda_memory import notify_gpu_workload_starting
from headgaze_v01.application.aoi.trackers.base import TrackedFrameResult
from headgaze_v01.application.aoi.trackers.cutie_runtime_options import CutieRuntimeOptions


def _ensure_cutie_source_path() -> None:
    """Make the Software-vendored Cutie package importable."""
    ensure_vendor_import_path("cutie", "repo")


def runtime_import_error(tracker_name: str) -> Optional[str]:
    """Return a user-actionable reason when the official runtime is absent."""
    try:
        if tracker_name == "cutie":
            _ensure_cutie_source_path()
            from cutie.inference.inference_core import InferenceCore  # noqa: F401
            from cutie.model.cutie import CUTIE  # noqa: F401
        elif tracker_name == "xmem":
            from inference.inference_core import InferenceCore  # noqa: F401
            from model.network import XMem  # noqa: F401
        else:
            return f"Unknown tracker runtime: {tracker_name}"
    except Exception as error:
        return str(error)
    return None


def select_device(requested_device: Optional[str]) -> str:
    """Resolve a supported torch device without silently changing a request."""
    try:
        import torch
    except Exception as error:
        raise HeadGazeError(
            ErrorCode.TRACKER_UNAVAILABLE,
            f"PyTorch is unavailable: {error}",
        ) from error

    if requested_device and requested_device.lower() != "auto":
        device = requested_device
    elif torch.cuda.is_available():
        device = "cuda"
    elif getattr(torch.backends, "mps", None) and torch.backends.mps.is_available():
        device = "mps"
    else:
        device = "cpu"

    if device.startswith("cuda") and not torch.cuda.is_available():
        raise HeadGazeError(
            ErrorCode.TRACKER_UNAVAILABLE,
            "CUDA was requested for tracking, but it is not available in this Python environment.",
        )
    if device.startswith("mps") and not (
        getattr(torch.backends, "mps", None) and torch.backends.mps.is_available()
    ):
        raise HeadGazeError(
            ErrorCode.TRACKER_UNAVAILABLE,
            "MPS was requested for tracking, but it is not available in this Python environment.",
        )
    return device


@contextmanager
def cutie_inference_context(
    device: Optional[str], *, amp_enabled: bool
) -> Iterator[None]:
    """Run one or more Cutie calls without retaining autograd graphs.

    Cutie's ``InferenceCore`` keeps memory features between frames.  This
    context is therefore required around every inference call, not just around
    conversion of the output mask to NumPy.  CUDA and MPS use device-specific
    autocast; CPU intentionally stays in inference-only mode.
    """
    import torch

    device_type = str(device or "").split(":", 1)[0]
    with torch.inference_mode():
        if amp_enabled and device_type in {"cuda", "mps"}:
            with torch.autocast(device_type=device_type, dtype=torch.float16):
                yield
        else:
            yield


def _release_device_cache(device: Optional[str]) -> None:
    """Release Python and accelerator allocator caches after a run."""
    gc.collect()
    try:
        import torch

        device_type = str(device or "").split(":", 1)[0]
        if device_type == "cuda" and torch.cuda.is_available():
            torch.cuda.empty_cache()
        elif device_type == "mps" and getattr(torch.backends, "mps", None):
            torch.mps.empty_cache()
    except Exception:
        # Cache cleanup must never replace the original tracking exception.
        return


class _OfficialRuntimeBase:
    def __init__(self, checkpoint_path: str, device: Optional[str]) -> None:
        self._checkpoint_path = Path(checkpoint_path).expanduser().resolve()
        self._requested_device = device
        self._device: Optional[str] = None
        self._capture = None
        self._anchor_frame: Optional[int] = None
        self._aoi_ids: list[str] = []

    def _open_video(self, video_path: str) -> None:
        try:
            import cv2
        except Exception as error:
            raise HeadGazeError(
                ErrorCode.TRACKER_UNAVAILABLE,
                f"OpenCV is unavailable for video tracking: {error}",
            ) from error
        capture = cv2.VideoCapture(video_path)
        if not capture.isOpened():
            raise HeadGazeError(
                ErrorCode.TRACKER_INIT_FAILED,
                f"Unable to open scene video for tracking: {video_path}",
            )
        self._capture = capture

    def _read_frame(self, frame_idx: int) -> np.ndarray:
        if self._capture is None:
            raise HeadGazeError(ErrorCode.TRACKER_INIT_FAILED, "Tracker video is not open.")
        import cv2

        self._capture.set(cv2.CAP_PROP_POS_FRAMES, frame_idx)
        ok, frame_bgr = self._capture.read()
        if not ok or frame_bgr is None:
            raise HeadGazeError(
                ErrorCode.TRACKER_INFERENCE_FAILED,
                f"Unable to read scene frame {frame_idx} during tracking.",
            )
        return cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2RGB)

    @staticmethod
    def _assert_masks(initial_masks: dict[str, np.ndarray]) -> tuple[list[str], tuple[int, int]]:
        if not initial_masks:
            raise HeadGazeError(ErrorCode.TRACKER_INIT_FAILED, "At least one AOI anchor mask is required.")
        aoi_ids = list(initial_masks)
        shape: Optional[tuple[int, int]] = None
        for aoi_id, mask in initial_masks.items():
            if mask.ndim != 2:
                raise HeadGazeError(
                    ErrorCode.TRACKER_INIT_FAILED,
                    f"Anchor mask for {aoi_id} must be a two-dimensional binary mask.",
                )
            if shape is None:
                shape = mask.shape
            elif mask.shape != shape:
                raise HeadGazeError(
                    ErrorCode.TRACKER_INIT_FAILED,
                    "All AOI anchor masks in one run must have the same image dimensions.",
                )
        assert shape is not None
        return aoi_ids, shape

    def _check_frame_dimensions(self, frame: np.ndarray, mask_shape: tuple[int, int]) -> None:
        if frame.shape[:2] != mask_shape:
            raise HeadGazeError(
                ErrorCode.TRACKER_INIT_FAILED,
                "Anchor mask dimensions do not match the selected scene video frame.",
            )

    @staticmethod
    def _cancelled(cancellation: Optional[object]) -> bool:
        return bool(cancellation and getattr(cancellation, "is_cancelled", lambda: False)())

    def reset(self) -> None:
        if self._capture is not None:
            self._capture.release()
        self._capture = None
        self._anchor_frame = None
        self._aoi_ids = []


class OfficialCutieRuntimeProvider(_OfficialRuntimeBase):
    """Use Cutie's official ``CUTIE`` and ``InferenceCore`` classes."""

    def __init__(self, checkpoint_path: str, device: Optional[str] = None) -> None:
        super().__init__(checkpoint_path, device)
        self._processor = None
        self._amp_enabled = False
        self._runtime_options = CutieRuntimeOptions()
        self._memory_update_allowed = True

    @property
    def runtime_options(self) -> CutieRuntimeOptions:
        return self._runtime_options

    def configure_runtime(self, options: CutieRuntimeOptions) -> None:
        """Set options for the next initialization without changing live state."""
        if not isinstance(options, CutieRuntimeOptions):
            raise TypeError("Cutie runtime options must be CutieRuntimeOptions")
        self._runtime_options = options

    @property
    def memory_update_allowed(self) -> bool:
        return self._memory_update_allowed

    def set_memory_update_allowed(self, allowed: bool) -> None:
        """Allow or freeze automatic non-permanent memory writes."""
        self._memory_update_allowed = bool(allowed)

    def discard_untrusted_memory(self) -> None:
        """Remove memory learned from a rejected candidate and freeze writes."""
        if self._processor is not None:
            self._processor.clear_non_permanent_memory()
            self._processor.clear_sensory_memory()
        self._memory_update_allowed = False

    @staticmethod
    def _apply_runtime_options(cfg, options: CutieRuntimeOptions) -> None:
        cfg.max_internal_size = options.max_internal_size
        cfg.mem_every = options.mem_every

    def _object_scores(self, output_prob, index_mask: np.ndarray) -> dict[str, float]:
        """Return Cutie's raw foreground probability for each emitted AOI mask.

        ``output_prob`` includes the background channel at index zero.  Cutie's
        temporary object ids are normally consecutive, but resolving them from
        the object manager keeps this correct when the runtime remaps ids.
        """
        if self._processor is None:
            return {}
        tmp_id_by_object = {
            int(obj.id): int(tmp_id)
            for tmp_id, obj in self._processor.object_manager.tmp_id_to_obj.items()
        }
        scores: dict[str, float] = {}
        probabilities = output_prob.detach().float().cpu().numpy()
        for object_id, aoi_id in enumerate(self._aoi_ids, start=1):
            tmp_id = tmp_id_by_object.get(object_id, object_id)
            selected = index_mask == object_id
            if not np.any(selected) or tmp_id >= probabilities.shape[0]:
                scores[aoi_id] = 0.0
                continue
            scores[aoi_id] = float(probabilities[tmp_id][selected].mean())
        return scores

    def initialize(
        self, video_path: str, anchor_frame: int, initial_masks: dict[str, np.ndarray]
    ) -> None:
        if not self._checkpoint_path.is_file():
            raise HeadGazeError(
                ErrorCode.TRACKER_UNAVAILABLE,
                f"Cutie checkpoint does not exist: {self._checkpoint_path}",
            )
        try:
            _ensure_cutie_source_path()
            import torch
            from hydra import compose, initialize_config_dir
            from hydra.core.global_hydra import GlobalHydra
            from omegaconf import open_dict
            import cutie
            from cutie.inference.inference_core import InferenceCore
            from cutie.model.cutie import CUTIE
        except Exception as error:
            raise HeadGazeError(
                ErrorCode.TRACKER_UNAVAILABLE,
                f"Official Cutie runtime cannot be imported: {error}",
            ) from error

        aoi_ids, mask_shape = self._assert_masks(initial_masks)
        options = self._runtime_options
        requested_device = self._requested_device
        if options.device != "auto":
            requested_device = options.device
        self._device = select_device(requested_device)
        if self._device.startswith("cuda"):
            notify_gpu_workload_starting("cutie")
        config_dir = Path(next(iter(cutie.__path__))) / "config"
        try:
            GlobalHydra.instance().clear()
            with initialize_config_dir(version_base="1.3", config_dir=str(config_dir)):
                overrides = [f"device={self._device}"]
                if "small" in self._checkpoint_path.name.lower():
                    overrides.append("model=small")
                cfg = compose(config_name="video_config", overrides=overrides)
            with open_dict(cfg):
                cfg.weights = str(self._checkpoint_path)
                self._apply_runtime_options(cfg, options)
            self._amp_enabled = bool(cfg.amp)
            model = CUTIE(cfg).eval()
            model_weights = torch.load(str(self._checkpoint_path), map_location="cpu")
            model.load_weights(model_weights)
            del model_weights
            gc.collect()
            model = model.to(self._device).eval()
            self._processor = InferenceCore(model, cfg)
        except HeadGazeError:
            self.reset()
            raise
        except Exception as error:
            self.reset()
            raise HeadGazeError(
                ErrorCode.TRACKER_INIT_FAILED,
                f"Cutie model could not be initialized: {error}",
            ) from error

        try:
            self._open_video(video_path)
            anchor_rgb = self._read_frame(anchor_frame)
            self._check_frame_dimensions(anchor_rgb, mask_shape)
            indexed_mask = np.zeros(mask_shape, dtype=np.int64)
            for object_id, aoi_id in enumerate(aoi_ids, start=1):
                indexed_mask[np.asarray(initial_masks[aoi_id]) > 0] = object_id
            with cutie_inference_context(self._device, amp_enabled=self._amp_enabled):
                anchor_tensor = (
                    torch.from_numpy(anchor_rgb)
                    .permute(2, 0, 1)
                    .float()
                    .div(255)
                    .to(self._device)
                )
                mask_tensor = torch.from_numpy(indexed_mask).to(self._device)
                self._processor.step(
                    anchor_tensor,
                    mask=mask_tensor,
                    objects=list(range(1, len(aoi_ids) + 1)),
                )
        except Exception as error:
            self.reset()
            raise HeadGazeError(
                ErrorCode.TRACKER_INIT_FAILED,
                f"Cutie could not register the AOI anchor masks: {error}",
            ) from error
        self._anchor_frame = anchor_frame
        self._aoi_ids = aoi_ids
        self._memory_update_allowed = True

    def reanchor(self, frame_idx: int, anchor_masks: dict[str, np.ndarray]) -> None:
        """Commit independently validated masks as permanent Cutie memory."""
        if self._processor is None:
            raise HeadGazeError(ErrorCode.TRACKER_INIT_FAILED, "Cutie has not been initialized.")
        if set(anchor_masks) != set(self._aoi_ids):
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                "A Cutie reanchor must provide one mask for every tracked AOI.",
            )
        _, mask_shape = self._assert_masks(anchor_masks)
        aoi_ids = list(self._aoi_ids)
        import torch

        try:
            rgb = self._read_frame(frame_idx)
            self._check_frame_dimensions(rgb, mask_shape)
            indexed_mask = np.zeros(mask_shape, dtype=np.int64)
            for object_id, aoi_id in enumerate(aoi_ids, start=1):
                indexed_mask[np.asarray(anchor_masks[aoi_id]) > 0] = object_id
            self._processor.clear_non_permanent_memory()
            self._processor.clear_sensory_memory()
            image = (
                torch.from_numpy(rgb)
                .permute(2, 0, 1)
                .float()
                .div(255)
                .to(self._device)
            )
            mask = torch.from_numpy(indexed_mask).to(self._device)
            with cutie_inference_context(self._device, amp_enabled=self._amp_enabled):
                self._processor.step(
                    image,
                    mask=mask,
                    objects=list(range(1, len(aoi_ids) + 1)),
                    end=True,
                    force_permanent=True,
                )
        except HeadGazeError:
            raise
        except Exception as error:
            raise HeadGazeError(
                ErrorCode.TRACKER_INFERENCE_FAILED,
                f"Cutie could not commit the validated AOI reanchor: {error}",
            ) from error
        self._anchor_frame = frame_idx
        self._memory_update_allowed = True

    def propagate(
        self,
        start_frame: int,
        end_frame: int,
        *,
        direction: str = "forward",
        progress: Optional[Callable[[int, int], None]] = None,
        cancellation: Optional[object] = None,
    ) -> Iterator[TrackedFrameResult]:
        if self._processor is None or self._anchor_frame is None:
            raise HeadGazeError(ErrorCode.TRACKER_INIT_FAILED, "Cutie has not been initialized.")
        if direction not in {"forward", "backward"}:
            raise HeadGazeError(ErrorCode.INVALID_ARGUMENT, f"Unsupported tracking direction: {direction}")
        import torch

        step = 1 if direction == "forward" else -1
        frame_indices = range(start_frame, end_frame + step, step)
        total = abs(end_frame - start_frame) + 1
        for completed, frame_idx in enumerate(frame_indices, start=1):
            if self._cancelled(cancellation):
                return
            if frame_idx == self._anchor_frame:
                continue
            image = None
            output = None
            try:
                rgb = self._read_frame(frame_idx)
                image = (
                    torch.from_numpy(rgb)
                    .permute(2, 0, 1)
                    .float()
                    .div(255)
                    .to(self._device)
                )
                with cutie_inference_context(self._device, amp_enabled=self._amp_enabled):
                    output = self._processor.step(
                        image,
                        end=(frame_idx == end_frame or not self._memory_update_allowed),
                    )
                    index_mask_tensor = self._processor.output_prob_to_mask(output)
                    index_mask = index_mask_tensor.detach().cpu().numpy()
                    model_scores = self._object_scores(output, index_mask)
            except HeadGazeError:
                raise
            except Exception as error:
                raise HeadGazeError(
                    ErrorCode.TRACKER_INFERENCE_FAILED,
                    f"Cutie inference failed at frame {frame_idx}: {error}",
                ) from error
            masks = {
                aoi_id: (index_mask == object_id).astype(np.uint8)
                for object_id, aoi_id in enumerate(self._aoi_ids, start=1)
            }
            del image, output, rgb, index_mask
            if progress:
                progress(completed, total)
            yield TrackedFrameResult(
                frame_idx=frame_idx,
                aoi_masks=masks,
                model_scores=model_scores,
            )

    def reset(self) -> None:
        processor = self._processor
        self._processor = None
        if processor is not None:
            try:
                processor.clear_memory()
            except Exception:
                pass
        del processor
        device = self._device
        super().reset()
        _release_device_cache(device)
        self._device = None
        self._amp_enabled = False
        self._memory_update_allowed = True


class OfficialXMemRuntimeProvider(_OfficialRuntimeBase):
    """Use XMem's official ``XMem`` and ``InferenceCore`` classes."""

    def __init__(self, checkpoint_path: str, device: Optional[str] = None) -> None:
        super().__init__(checkpoint_path, device)
        self._processor = None

    def initialize(
        self, video_path: str, anchor_frame: int, initial_masks: dict[str, np.ndarray]
    ) -> None:
        if not self._checkpoint_path.is_file():
            raise HeadGazeError(
                ErrorCode.TRACKER_UNAVAILABLE,
                f"XMem checkpoint does not exist: {self._checkpoint_path}",
            )
        try:
            import torch
            from inference.inference_core import InferenceCore
            from model.network import XMem
        except Exception as error:
            raise HeadGazeError(
                ErrorCode.TRACKER_UNAVAILABLE,
                f"Official XMem runtime cannot be imported: {error}",
            ) from error

        aoi_ids, mask_shape = self._assert_masks(initial_masks)
        self._device = select_device(self._requested_device)
        if self._device.startswith("cuda"):
            notify_gpu_workload_starting("xmem")
        config = {
            "mem_every": 5,
            "deep_update_every": -1,
            "enable_long_term": True,
            "enable_long_term_count_usage": True,
            "max_mid_term_frames": 10,
            "min_mid_term_frames": 5,
            "max_long_term_elements": 10_000,
            "num_prototypes": 128,
            "top_k": 30,
        }
        try:
            network = XMem(config, str(self._checkpoint_path), map_location=self._device).to(self._device).eval()
            self._processor = InferenceCore(network, config=config)
        except Exception as error:
            raise HeadGazeError(
                ErrorCode.TRACKER_INIT_FAILED,
                f"XMem model could not be initialized: {error}",
            ) from error

        self._open_video(video_path)
        anchor_rgb = self._read_frame(anchor_frame)
        self._check_frame_dimensions(anchor_rgb, mask_shape)
        anchor_masks = np.stack([(np.asarray(initial_masks[aoi_id]) > 0) for aoi_id in aoi_ids])
        labels = list(range(1, len(aoi_ids) + 1))
        try:
            image = torch.from_numpy(anchor_rgb).permute(2, 0, 1).float().div(255).to(self._device)
            masks = torch.from_numpy(anchor_masks).float().to(self._device)
            self._processor.set_all_labels(labels)
            self._processor.step(image, masks, labels)
        except Exception as error:
            self.reset()
            raise HeadGazeError(
                ErrorCode.TRACKER_INIT_FAILED,
                f"XMem could not register the AOI anchor masks: {error}",
            ) from error
        self._anchor_frame = anchor_frame
        self._aoi_ids = aoi_ids

    def propagate(
        self,
        start_frame: int,
        end_frame: int,
        *,
        direction: str = "forward",
        progress: Optional[Callable[[int, int], None]] = None,
        cancellation: Optional[object] = None,
    ) -> Iterator[TrackedFrameResult]:
        if self._processor is None or self._anchor_frame is None:
            raise HeadGazeError(ErrorCode.TRACKER_INIT_FAILED, "XMem has not been initialized.")
        if direction not in {"forward", "backward"}:
            raise HeadGazeError(ErrorCode.INVALID_ARGUMENT, f"Unsupported tracking direction: {direction}")
        import torch

        step = 1 if direction == "forward" else -1
        frame_indices = range(start_frame, end_frame + step, step)
        total = abs(end_frame - start_frame) + 1
        for completed, frame_idx in enumerate(frame_indices, start=1):
            if self._cancelled(cancellation):
                return
            if frame_idx == self._anchor_frame:
                continue
            try:
                rgb = self._read_frame(frame_idx)
                image = torch.from_numpy(rgb).permute(2, 0, 1).float().div(255).to(self._device)
                probabilities = self._processor.step(image)
                index_mask = torch.argmax(probabilities, dim=0).detach().cpu().numpy()
            except HeadGazeError:
                raise
            except Exception as error:
                raise HeadGazeError(
                    ErrorCode.TRACKER_INFERENCE_FAILED,
                    f"XMem inference failed at frame {frame_idx}: {error}",
                ) from error
            masks = {
                aoi_id: (index_mask == object_id).astype(np.uint8)
                for object_id, aoi_id in enumerate(self._aoi_ids, start=1)
            }
            if progress:
                progress(completed, total)
            yield TrackedFrameResult(frame_idx=frame_idx, aoi_masks=masks)

    def reset(self) -> None:
        self._processor = None
        super().reset()
