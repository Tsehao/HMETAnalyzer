"""Advanced Analysis DTOs for SAM2, VLM, AOI, External Camera, and Run Monitor."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from hmet_analyzer.application.dto.common import (
    ProgressView,
    TaskState,
)
from hmet_analyzer.application.errors import UserError


class SAM2ModelPreset(StrEnum):
    SAM2_TINY = "sam2_hiera_tiny"
    SAM2_SMALL = "sam2_hiera_small"
    SAM2_BASE_PLUS = "sam2_hiera_base_plus"
    SAM2_LARGE = "sam2_hiera_large"


@dataclass(frozen=True)
class VisionConfigView:
    model_preset: SAM2ModelPreset = SAM2ModelPreset.SAM2_SMALL
    vlm_prompt: str = "Identify fixated object under gaze cursor"
    confidence_threshold: float = 0.5
    device: str = "cuda"


@dataclass(frozen=True)
class AOIConfigView:
    aoi_type: str = "dynamic_sam2"
    padding_pixels: int = 10
    dwell_threshold_ms: int = 100


@dataclass(frozen=True)
class ExternalCameraConfigView:
    camera_name: str = "Scene Cam 2"
    calibration_matrix_id: str = "calib_default"
    synced_fps: float = 30.0


@dataclass(frozen=True)
class TaskMonitorSnapshot:
    task_id: str
    name: str
    state: TaskState
    progress: ProgressView | None
    error: UserError | None = None
