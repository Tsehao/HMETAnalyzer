"""Silent hardware-tier detection and concise slow-run warning messages."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from PySide6.QtCore import QCoreApplication

from hmet_analyzer.application.services.hardware_info_service import HardwareSnapshot


class HardwareTier(StrEnum):
    """Classified hardware capability tiers."""

    FULL = "full"
    LIMITED = "limited"
    LOW = "low"


# Windows reports 8 GiB / 12 GiB / 16 GiB RAM slightly below nominal integers,
# and 6 GiB / 4 GiB VRAM drivers similarly reserve a few dozen MiB.
_FULL_MIN_VRAM_MIB = 5800
_LOW_VRAM_THRESHOLD_MIB = 3800
_FULL_MIN_RAM_GIB = 11.0
_LIMITED_MIN_RAM_GIB = 7.2
_MIN_LOGICAL_CORES = 4
_MIN_CUDA_CAPABILITY = (7, 0)  # Volta/Turing (RTX 20xx+) and newer

_FLOAT_RE = re.compile(r"(\d+(?:\.\d+)?)")
_INT_RE = re.compile(r"(\d+)")


@dataclass(frozen=True)
class AdaptiveCapabilityProfile:
    """Resolved hardware tier and runtime capability flags."""

    detected_tier: HardwareTier
    frame_aoi_recommended: bool
    frame_aoi_slow_warning: bool
    sam_auto_preload: bool
    overall_slow_warning: bool
    reason_codes: tuple[str, ...] = ()
    gpu_name: str = ""
    cuda_available: bool = False
    vram_total_mib: int | None = None
    ram_total_gib: float | None = None
    cpu_logical_cores: int | None = None
    cuda_compute_capability: tuple[int, int] | None = None


def _extract_metrics(snapshot: HardwareSnapshot | None) -> dict[str, Any]:
    """Read raw numeric hardware metrics with safe string-parsing fallbacks."""
    if snapshot is None:
        return {
            "gpu_name": "",
            "has_gpu": False,
            "cuda_available": False,
            "vram_total_mib": None,
            "ram_total_gib": None,
            "cpu_logical_cores": os.cpu_count(),
            "cuda_capability": None,
        }

    cuda_item = getattr(snapshot, "cuda_runtime", None)
    gpu_item = getattr(snapshot, "gpu", None)
    gpu_mem_item = getattr(snapshot, "gpu_memory", None)
    ram_item = getattr(snapshot, "ram_total", None)

    cuda_available = bool(
        getattr(snapshot, "cuda_available", False)
        or (cuda_item is not None and getattr(cuda_item, "status", "") == "ok")
    )

    gpu_name = str(getattr(gpu_item, "value", "") or "").strip()
    has_gpu = bool(
        gpu_item is not None and getattr(gpu_item, "status", "") == "ok" and gpu_name
    )

    vram_total_mib = getattr(snapshot, "gpu_vram_total_mib", None)
    if vram_total_mib is None and gpu_mem_item is not None:
        mem_val = str(getattr(gpu_mem_item, "value", "") or "")
        match = _INT_RE.search(mem_val)
        if match and getattr(gpu_mem_item, "status", "ok") == "ok":
            try:
                vram_total_mib = int(match.group(1))
            except ValueError:
                vram_total_mib = None

    ram_total_gib = getattr(snapshot, "ram_total_gib", None)
    if ram_total_gib is None and ram_item is not None:
        ram_val = str(getattr(ram_item, "value", "") or "")
        match = _FLOAT_RE.search(ram_val)
        if match:
            try:
                val = float(match.group(1))
                if "mib" in ram_val.lower():
                    val /= 1024.0
                ram_total_gib = val
            except ValueError:
                ram_total_gib = None

    cpu_cores = getattr(snapshot, "cpu_logical_cores", None)
    if cpu_cores is None:
        cpu_cores = os.cpu_count()

    cap = getattr(snapshot, "cuda_compute_capability", None)
    if cap is not None:
        try:
            cap = (int(cap[0]), int(cap[1]))
        except (TypeError, ValueError, IndexError):
            cap = None

    return {
        "gpu_name": gpu_name,
        "has_gpu": has_gpu or cuda_available,
        "cuda_available": cuda_available,
        "vram_total_mib": int(vram_total_mib) if vram_total_mib is not None else None,
        "ram_total_gib": float(ram_total_gib) if ram_total_gib is not None else None,
        "cpu_logical_cores": int(cpu_cores) if cpu_cores is not None else None,
        "cuda_capability": cap,
    }


def evaluate_hardware_tier(
    snapshot: HardwareSnapshot | None,
) -> tuple[HardwareTier, tuple[str, ...]]:
    """Classify the machine into ``full``, ``limited``, or ``low`` tier."""
    if snapshot is None:
        return HardwareTier.LIMITED, ("unprobed",)

    metrics = _extract_metrics(snapshot)
    cuda_available: bool = metrics["cuda_available"]
    has_gpu: bool = metrics["has_gpu"]
    vram_mib: int | None = metrics["vram_total_mib"]
    ram_gib: float | None = metrics["ram_total_gib"]
    cpu_cores: int | None = metrics["cpu_logical_cores"]
    cuda_cap: tuple[int, int] | None = metrics["cuda_capability"]

    reasons: list[str] = []

    if not has_gpu:
        reasons.append("no_discrete_gpu")
    if not cuda_available:
        reasons.append("no_cuda")

    legacy_gpu = bool(cuda_cap is not None and cuda_cap < _MIN_CUDA_CAPABILITY)
    if legacy_gpu:
        reasons.append("legacy_gpu_arch")

    low_vram_for_full = bool(vram_mib is not None and vram_mib < _FULL_MIN_VRAM_MIB)
    very_low_vram = bool(vram_mib is not None and vram_mib < _LOW_VRAM_THRESHOLD_MIB)
    if low_vram_for_full:
        reasons.append("low_vram")

    tight_ram_for_full = bool(ram_gib is not None and ram_gib < _FULL_MIN_RAM_GIB)
    low_ram = bool(ram_gib is not None and ram_gib < _LIMITED_MIN_RAM_GIB)
    if low_ram:
        reasons.append("low_ram")
    elif tight_ram_for_full:
        reasons.append("tight_ram")

    low_cpu = bool(cpu_cores is not None and cpu_cores < _MIN_LOGICAL_CORES)
    if low_cpu:
        reasons.append("low_cpu_cores")

    if (
        cuda_available
        and not legacy_gpu
        and not low_vram_for_full
        and not tight_ram_for_full
        and not low_cpu
    ):
        return HardwareTier.FULL, ("full_ready",)

    host_constrained = low_ram or low_cpu
    gpu_non_accelerated = (not cuda_available) or legacy_gpu or very_low_vram
    if (gpu_non_accelerated and host_constrained) or (low_ram and low_cpu):
        return HardwareTier.LOW, tuple(reasons or ("low_spec",))

    return HardwareTier.LIMITED, tuple(reasons or ("limited_spec",))


def build_adaptive_capability_profile(
    snapshot: HardwareSnapshot | None,
) -> AdaptiveCapabilityProfile:
    """Resolve the active capability profile for a hardware snapshot."""
    detected_tier, detected_reasons = evaluate_hardware_tier(snapshot)
    metrics = _extract_metrics(snapshot)

    is_full = detected_tier is HardwareTier.FULL
    is_low = detected_tier is HardwareTier.LOW

    return AdaptiveCapabilityProfile(
        detected_tier=detected_tier,
        frame_aoi_recommended=is_full,
        frame_aoi_slow_warning=not is_full,
        sam_auto_preload=is_full,
        overall_slow_warning=is_low,
        reason_codes=detected_reasons,
        gpu_name=str(metrics["gpu_name"]),
        cuda_available=bool(metrics["cuda_available"]),
        vram_total_mib=metrics["vram_total_mib"],
        ram_total_gib=metrics["ram_total_gib"],
        cpu_logical_cores=metrics["cpu_logical_cores"],
        cuda_compute_capability=metrics["cuda_capability"],
    )


def describe_slow_run_warning(
    profile: AdaptiveCapabilityProfile,
    *,
    action: str = "run",
) -> tuple[str, str]:
    """Return a concise single-sentence ``(title, message)`` warning."""
    title = QCoreApplication.translate("HardwareProfile", "Performance notice")
    if profile.detected_tier is HardwareTier.LOW:
        message = QCoreApplication.translate(
            "HardwareProfile",
            "Current hardware does not meet the requirements; running will be very slow. A higher-spec computer is recommended.",
        )
        return title, message
    if action == "frame_aoi":
        message = QCoreApplication.translate(
            "HardwareProfile",
            "Current hardware does not meet the requirements; running will be very slow. YOLO is recommended.",
        )
        return title, message
    message = QCoreApplication.translate(
        "HardwareProfile",
        "Current hardware does not meet the requirements; running will be very slow.",
    )
    return title, message
