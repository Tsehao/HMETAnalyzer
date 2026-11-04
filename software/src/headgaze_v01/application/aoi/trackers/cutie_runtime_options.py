"""Validated, per-run options for the official Cutie inference path."""

from __future__ import annotations

from dataclasses import dataclass


# Keep the existing 480/10 behavior as the default.  The other presets are
# intentionally limited to values that are easy to explain and benchmark.
CUTIE_PERFORMANCE_PRESETS: dict[str, tuple[int, int]] = {
    "current": (480, 10),
    "quality": (480, 5),
    "balanced": (360, 10),
    "fast": (320, 15),
    "preview": (256, 20),
}
CUTIE_PERFORMANCE_MODES = (*CUTIE_PERFORMANCE_PRESETS, "custom")
CUTIE_DEVICES = ("auto", "mps", "cpu", "cuda")
CUTIE_INTERNAL_SIZES = (-1, 256, 320, 360, 480)
CUTIE_MEMORY_INTERVALS = (5, 10, 15, 20)


def available_cutie_devices() -> tuple[str, ...]:
    """Return UI device choices that are available in the active Python env."""
    devices = ["auto"]
    try:
        import torch
    except Exception:
        return ("auto", "cpu")

    if getattr(torch.backends, "mps", None) and torch.backends.mps.is_available():
        devices.append("mps")
    if torch.cuda.is_available():
        devices.append("cuda")
    devices.append("cpu")
    return tuple(devices)


@dataclass(frozen=True)
class CutieRuntimeOptions:
    """Options applied before constructing Cutie's ``InferenceCore``."""

    device: str = "auto"
    performance_mode: str = "current"
    max_internal_size: int = 480
    mem_every: int = 10
    # Kept for backwards-compatible settings payloads.  Visibility is no
    # longer gated by this raw Cutie score; ``None`` means disabled.
    min_object_confidence: float | None = None
    max_auto_reacquisition_gap: int = 5
    quality_warmup_frames: int = 5
    quality_lost_after_bad_frames: int = 2
    quality_reacquisition_confirmation_frames: int = 2

    def __post_init__(self) -> None:
        if self.device not in CUTIE_DEVICES:
            raise ValueError(f"Unsupported Cutie device: {self.device}")
        if self.performance_mode not in CUTIE_PERFORMANCE_MODES:
            raise ValueError(f"Unsupported Cutie performance mode: {self.performance_mode}")
        if self.max_internal_size not in CUTIE_INTERNAL_SIZES:
            raise ValueError(
                f"Unsupported Cutie internal size: {self.max_internal_size}"
            )
        if self.mem_every not in CUTIE_MEMORY_INTERVALS:
            raise ValueError(f"Unsupported Cutie memory interval: {self.mem_every}")
        if self.min_object_confidence is not None and not 0.0 <= self.min_object_confidence <= 1.0:
            raise ValueError("min_object_confidence must be between 0 and 1")
        if self.max_auto_reacquisition_gap < 0:
            raise ValueError("max_auto_reacquisition_gap must be non-negative")
        if self.quality_warmup_frames < 0:
            raise ValueError("quality_warmup_frames must be non-negative")
        if self.quality_lost_after_bad_frames < 1:
            raise ValueError("quality_lost_after_bad_frames must be positive")
        if self.quality_reacquisition_confirmation_frames < 1:
            raise ValueError("quality_reacquisition_confirmation_frames must be positive")

    @classmethod
    def from_preset(cls, mode: str, *, device: str = "auto") -> "CutieRuntimeOptions":
        if mode == "custom":
            return cls(device=device, performance_mode=mode)
        try:
            max_internal_size, mem_every = CUTIE_PERFORMANCE_PRESETS[mode]
        except KeyError as error:
            raise ValueError(f"Unsupported Cutie performance mode: {mode}") from error
        return cls(
            device=device,
            performance_mode=mode,
            max_internal_size=max_internal_size,
            mem_every=mem_every,
        )
