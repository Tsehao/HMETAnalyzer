"""SAM2 runtime adapter used by the AOI editor.

The application path is intentionally strict: a missing model dependency,
checkpoint, configuration, or failed inference is surfaced to the UI.  The
geometric adapter below remains available for explicit unit/development use,
but it is never selected implicitly for a real user click.
"""

from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import Any, Optional, Protocol, Sequence
import numpy as np

from headgaze_v01.api.errors import ErrorCode, HeadGazeError
from headgaze_v01.application.asset_paths import asset_path, ensure_vendor_import_path
from headgaze_v01.infrastructure.cuda_memory import (
    is_cuda_oom,
    notify_gpu_workload_starting,
    release_cuda_temporaries,
)
from headgaze_v01.domain.text import QT_TRANSLATE_NOOP, CoreText


class SamAdapterProtocol(Protocol):
    def segment_image_prompt(
        self,
        image_rgb: np.ndarray,
        points: Optional[Sequence[tuple[float, float]]] = None,
        point_labels: Optional[Sequence[int]] = None,
        bbox: Optional[tuple[float, float, float, float]] = None,
    ) -> np.ndarray:
        """
        Produce a binary uint8 mask (H, W) given an image and point/box prompts.
        """
        ...

    def ensure_loaded(self, cancellation: Any = None) -> None:
        """Load the runtime predictor once; safe to call from any thread."""
        ...


class RealSAM2Adapter(SamAdapterProtocol):
    """
    Real SAM2 predictor adapter with Apple Silicon MPS / CUDA support.

    SAM2's configuration is resolved from the installed package.  The local
    checkpoint is resolved from an explicit path, ``HMET_SAM2_CHECKPOINT``, or
    the Software-owned checkpoint directory; it is never
    inferred from an arbitrary process working directory alone.
    """

    def __init__(
        self,
        checkpoint_path: Optional[str] = None,
        model_cfg: str = "configs/sam2.1/sam2.1_hiera_t.yaml",
        device: Optional[str] = None,
    ) -> None:
        self._checkpoint_path = self._resolve_checkpoint(checkpoint_path)
        self._model_cfg = model_cfg
        self._device = device
        self._predictor = None
        # Preload state machine shared by background warm-up and first-click
        # lazy loading.  ``_load_lock`` serializes the one-shot predictor
        # build.  ``_infer_lock`` serializes the set_image→predict→reset
        # sequence across every caller (frame editor, photo editor, mapping
        # pipelines): SAM2's image predictor holds per-image state, so two
        # interleaved inferences would cross-contaminate their prompts.
        self._load_lock = threading.Lock()
        self._infer_lock = threading.Lock()
        self._load_state = "unloaded"
        self._last_error: Optional[str] = None

    @property
    def load_state(self) -> str:
        """Thread-safe runtime state: ``unloaded``|``loading``|``ready``|``failed``."""
        with self._load_lock:
            return self._load_state

    @property
    def last_error(self) -> Optional[str]:
        """Human-readable reason of the most recent failed load attempt."""
        with self._load_lock:
            return self._last_error

    @property
    def is_ready(self) -> bool:
        """True once the predictor finished building and is usable."""
        with self._load_lock:
            return self._load_state == "ready" and self._predictor is not None

    def ensure_loaded(self, cancellation: Any = None) -> None:
        """Build the predictor once, deduplicating concurrent callers.

        The first caller executes the (potentially multi-second) build while
        holding ``_load_lock``; every other caller blocks on the same lock and
        returns as soon as the build finished, so the model is constructed
        exactly once per load round.  Cancellation is cooperative only:
        ``cancellation.is_cancel_requested()`` is checked before entering and
        again after the lock is (re)acquired — a build that is already running
        cannot be interrupted and will run to completion.  A failed build
        records ``last_error`` and may be retried by the next call.
        """
        if self.is_ready:
            return
        if cancellation is not None and cancellation.is_cancel_requested():
            raise HeadGazeError(
                code=ErrorCode.JOB_CANCELLED,
                message="SAM2 model load was cancelled before it started.",
                recoverable=True,
            )
        with self._load_lock:
            if self._predictor is not None:
                return
            if cancellation is not None and cancellation.is_cancel_requested():
                raise HeadGazeError(
                    code=ErrorCode.JOB_CANCELLED,
                    message="SAM2 model load was cancelled before it started.",
                    recoverable=True,
                )
            self._load_state = "loading"
            try:
                self._build_predictor()
            except BaseException as error:
                self._load_state = "failed"
                self._last_error = str(error) or type(error).__name__
                raise
            self._load_state = "ready"
            self._last_error = None

    def _build_predictor(self):
        """Execute the one-shot SAM2 build. Callers must hold ``_load_lock``."""
        if not self._checkpoint_path.is_file():
            raise HeadGazeError(
                code=ErrorCode.SAM_UNAVAILABLE,
                message=(
                    "SAM2 checkpoint was not found: "
                    f"{self._checkpoint_path}. Configure HMET_SAM2_CHECKPOINT or provide a valid model file."
                ),
                recoverable=True,
                suggested_action=CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Check the SAM2 checkpoint path and try again.")),
            )

        try:
            import torch
            ensure_vendor_import_path("sam2")
            from sam2.build_sam import build_sam2
            from sam2.sam2_image_predictor import SAM2ImagePredictor
        except Exception as error:
            raise HeadGazeError(
                code=ErrorCode.SAM_UNAVAILABLE,
                message=f"SAM2 runtime dependencies could not be imported: {error}",
                recoverable=True,
                suggested_action=CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Make sure torch and sam2 are installed in the current Python environment.")),
            ) from error

        device = self._device
        if not device:
            if torch.cuda.is_available():
                device = "cuda"
            elif hasattr(torch.backends, "mps") and torch.backends.mps.is_available():
                device = "mps"
            else:
                device = "cpu"
        self._device = device

        if str(device).startswith("cuda"):
            notify_gpu_workload_starting("sam2")
        try:
            sam2_model = build_sam2(self._model_cfg, str(self._checkpoint_path), device=device)
            self._predictor = SAM2ImagePredictor(sam2_model)
            return self._predictor
        except Exception as error:
            if is_cuda_oom(error, torch_module=torch):
                release_cuda_temporaries(torch, device=device)
                raise HeadGazeError(
                    code=ErrorCode.SAM_UNAVAILABLE,
                    message=(
                        "SAM2 model could not be loaded due to CUDA out of memory: "
                        f"{self._checkpoint_path} / {self._model_cfg}. {error}"
                    ),
                    recoverable=True,
                    suggested_action=CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Free GPU memory, pause video preview or switch device, then try again.")),
                    message_params={"cuda_oom": True},
                ) from error
            raise HeadGazeError(
                code=ErrorCode.SAM_UNAVAILABLE,
                message=(
                    "SAM2 model could not be loaded with the configured "
                    f"checkpoint/config: {self._checkpoint_path} / {self._model_cfg}. {error}"
                ),
                recoverable=True,
                suggested_action=CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Check that the checkpoint, config file and torch device match.")),
            ) from error

    def _get_predictor(self):
        self.ensure_loaded()
        return self._predictor

    def close(self) -> None:
        # Inference takes locks in the same order (inference then load), so a
        # runtime reload cannot reset predictor state between set_image and
        # predict when frame and photo editors share this adapter.
        with self._infer_lock:
            with self._load_lock:
                predictor = self._predictor
                self._predictor = None
                # ``close`` must leave the adapter reloadable: the next
                # ``ensure_loaded``/inference starts a fresh build round.
                self._load_state = "unloaded"
                self._last_error = None
            if predictor is not None and callable(getattr(predictor, "reset_predictor", None)):
                try:
                    predictor.reset_predictor()
                except Exception:
                    pass
            if str(self._device or "").startswith("cuda"):
                release_cuda_temporaries(device=self._device)

    @property
    def checkpoint_path(self) -> str:
        return str(self._checkpoint_path)

    def set_checkpoint_path(self, checkpoint_path: Optional[str]) -> None:
        """Hot-update checkpoint path before load or after a missing-asset failure."""
        resolved = self._resolve_checkpoint(checkpoint_path)
        with self._load_lock:
            if resolved == self._checkpoint_path:
                return
            self._checkpoint_path = resolved
            if self._load_state in {"unloaded", "failed"}:
                self._predictor = None
                self._load_state = "unloaded"
                self._last_error = None

    @property
    def model_cfg(self) -> str:
        return self._model_cfg

    @property
    def backend_name(self) -> str:
        return "SAM2"

    @property
    def runtime_device(self) -> Optional[str]:
        return self._device

    @staticmethod
    def _resolve_checkpoint(checkpoint_path: Optional[str]) -> Path:
        if checkpoint_path:
            return Path(checkpoint_path).expanduser().resolve()

        configured = os.environ.get("HMET_SAM2_CHECKPOINT")
        if configured:
            return Path(configured).expanduser().resolve()

        return asset_path(
            "checkpoints", "aoi_mapping_v3", "sam2", "sam2.1_hiera_tiny.pt"
        )

    def segment_image_prompt(
        self,
        image_rgb: np.ndarray,
        points: Optional[Sequence[tuple[float, float]]] = None,
        point_labels: Optional[Sequence[int]] = None,
        bbox: Optional[tuple[float, float, float, float]] = None,
    ) -> np.ndarray:
        with self._infer_lock:
            predictor = self._get_predictor()
            try:
                predictor.set_image(image_rgb)

                pts_arr = None
                lbls_arr = None
                if points is not None and len(points) > 0:
                    pts_arr = np.array([[float(p[0]), float(p[1])] for p in points])
                    if point_labels is not None:
                        lbls_arr = np.array(point_labels, dtype=np.int32)
                    else:
                        lbls_arr = np.ones(len(points), dtype=np.int32)

                box_arr = None
                if bbox is not None:
                    bx, by, bw, bh = (float(v) for v in bbox)
                    box_arr = np.array([bx, by, bx + bw, by + bh])

                masks, _, _ = predictor.predict(
                    point_coords=pts_arr,
                    point_labels=lbls_arr,
                    box=box_arr,
                    multimask_output=False,
                )
                if masks is not None and len(masks) > 0:
                    return (masks[0] > 0).astype(np.uint8)
                raise RuntimeError("SAM2 returned no mask for the supplied prompt")
            except HeadGazeError:
                raise
            except Exception as error:
                if is_cuda_oom(error):
                    release_cuda_temporaries(device=self._device or "cuda")
                    raise HeadGazeError(
                        code=ErrorCode.SAM_INFERENCE_FAILED,
                        message=f"SAM2 inference failed due to CUDA out of memory: {error}",
                        recoverable=True,
                        suggested_action=CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Free GPU memory, pause video preview, or try again.")),
                        message_params={"cuda_oom": True},
                    ) from error
                raise HeadGazeError(
                    code=ErrorCode.SAM_INFERENCE_FAILED,
                    message=f"SAM2 inference failed: {error}",
                    recoverable=True,
                    suggested_action=CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Make sure the current frame image and point prompts are valid, then try again.")),
                ) from error
            finally:
                if callable(getattr(predictor, "reset_predictor", None)):
                    try:
                        predictor.reset_predictor()
                    except Exception:
                        pass

