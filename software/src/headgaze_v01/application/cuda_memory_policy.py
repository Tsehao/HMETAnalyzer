from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any, Mapping

from headgaze_v01.infrastructure.cuda_memory import (
    CudaMemorySnapshot,
    GIB,
    MIB,
    format_bytes_gib,
    format_bytes_mib,
)

# Provisional empirical VRAM thresholds stored in exact integer bytes.
SYNC_REQUIRED_MIN_FREE_BYTES: int = int(1.5 * GIB)
SYNC_LOW_VRAM_FREE_BYTES: int = int(4.5 * GIB)
SYNC_STANDARD_VRAM_FREE_BYTES: int = int(8.0 * GIB)

AOI_V3_REQUIRED_MIN_FREE_BYTES: int = int(1.5 * GIB)
AOI_V3_TIER1_FREE_BYTES: int = int(2.8 * GIB)
AOI_V3_TIER2_FREE_BYTES: int = int(3.6 * GIB)
AOI_V3_HIGH_VRAM_FREE_BYTES: int = int(6.0 * GIB)

# MASt3R can stay resident only when the free-memory snapshot can hold its
# parameters, inference activations, and desktop/other-component headroom.
# The base reserves deliberately reuse the existing Sync admission floor;
# callers add the measured checkpoint tensor size before opting in.
SYNC_MAST3R_RESIDENT_DESKTOP_RESERVE_BYTES: int = int(1.0 * GIB)
SYNC_MAST3R_RESIDENT_OPTIONAL_COMPONENT_RESERVE_BYTES: int = int(1.5 * GIB)


@dataclass(frozen=True)
class CudaWorkload:
    """Pure description of a CUDA-bearing pipeline workload."""

    pipeline: str
    requested_device: str
    resolved_device: str
    required_components: tuple[str, ...]
    optional_components: tuple[str, ...]
    scene_width: int = 0
    scene_height: int = 0
    action_width: int = 0
    action_height: int = 0
    scene_fps: float = 30.0
    fixation_count: int = 0
    max_fixation_frames: int = 0
    requested_mast3r_size: int = 512
    requested_mast3r_match_device: str = "auto"
    requested_cotracker_max_side: int = 720
    requested_cotracker_window_sec: float = 1.6
    requested_dino_batch_size: int = 16
    enable_sam_fallback: bool = True
    enable_lightglue: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "pipeline": self.pipeline,
            "requested_device": self.requested_device,
            "resolved_device": self.resolved_device,
            "required_components": list(self.required_components),
            "optional_components": list(self.optional_components),
            "scene_width": self.scene_width,
            "scene_height": self.scene_height,
            "action_width": self.action_width,
            "action_height": self.action_height,
            "scene_fps": self.scene_fps,
            "fixation_count": self.fixation_count,
            "max_fixation_frames": self.max_fixation_frames,
            "requested_mast3r_size": self.requested_mast3r_size,
            "requested_mast3r_match_device": self.requested_mast3r_match_device,
            "requested_cotracker_max_side": self.requested_cotracker_max_side,
            "requested_cotracker_window_sec": self.requested_cotracker_window_sec,
            "requested_dino_batch_size": self.requested_dino_batch_size,
            "enable_sam_fallback": self.enable_sam_fallback,
            "enable_lightglue": self.enable_lightglue,
        }


@dataclass(frozen=True)
class CudaMemoryPlan:
    """Immutable runtime execution plan derived from a CUDA memory snapshot."""

    pipeline: str
    requested_device: str
    resolved_device: str
    tier: str
    can_initialize_required: bool
    reason_code: str
    reason_message: str
    required_min_free_bytes: int
    observed_free_bytes: int | None
    observed_total_bytes: int | None
    component_residency: dict[str, str]
    mast3r_input_size: int = 512
    mast3r_matcher_device: str = "cpu"
    cotracker_enabled: bool = True
    cotracker_input_max_side: int = 720
    cotracker_max_chunk_frames: int = 64
    cotracker_chunk_overlap_frames: int = 6
    dino_effective_batch_size: int = 16
    sam_fallback_allowed: bool = True
    degradation_step: int = 0
    degradation_history: tuple[str, ...] = ()
    calibration_status: str = "provisional"

    @property
    def degraded(self) -> bool:
        return self.degradation_step > 0

    @property
    def rejection_reason(self) -> str:
        return self.reason_message

    def to_dict(self) -> dict[str, Any]:
        return {
            "pipeline": self.pipeline,
            "requested_device": self.requested_device,
            "resolved_device": self.resolved_device,
            "tier": self.tier,
            "can_initialize_required": self.can_initialize_required,
            "reason_code": self.reason_code,
            "reason_message": self.reason_message,
            "required_min_free_bytes": self.required_min_free_bytes,
            "required_min_free_mib": round(self.required_min_free_bytes / MIB, 2),
            "observed_free_bytes": self.observed_free_bytes,
            "observed_free_mib": (
                round(self.observed_free_bytes / MIB, 2)
                if self.observed_free_bytes is not None
                else None
            ),
            "observed_total_bytes": self.observed_total_bytes,
            "observed_total_mib": (
                round(self.observed_total_bytes / MIB, 2)
                if self.observed_total_bytes is not None
                else None
            ),
            "component_residency": dict(self.component_residency),
            "mast3r_input_size": self.mast3r_input_size,
            "mast3r_matcher_device": self.mast3r_matcher_device,
            "cotracker_enabled": self.cotracker_enabled,
            "cotracker_input_max_side": self.cotracker_input_max_side,
            "cotracker_max_chunk_frames": self.cotracker_max_chunk_frames,
            "cotracker_chunk_overlap_frames": self.cotracker_chunk_overlap_frames,
            "dino_effective_batch_size": self.dino_effective_batch_size,
            "sam_fallback_allowed": self.sam_fallback_allowed,
            "degradation_step": self.degradation_step,
            "degradation_history": list(self.degradation_history),
            "calibration_status": self.calibration_status,
        }


def build_sync_cuda_workload(
    *,
    requested_device: str = "auto",
    resolved_device: str = "cuda",
    scene_width: int = 0,
    scene_height: int = 0,
    action_width: int = 0,
    action_height: int = 0,
    scene_fps: float = 30.0,
    fixation_count: int = 0,
    max_fixation_frames: int = 0,
    enable_cotracker: bool = True,
    requested_mast3r_size: int = 512,
    requested_mast3r_match_device: str = "auto",
    requested_cotracker_max_side: int = 720,
    requested_cotracker_window_sec: float = 1.6,
) -> CudaWorkload:
    """Construct a CudaWorkload for Sync Gaze Transfer."""
    optional_components: tuple[str, ...] = ("cotracker",) if enable_cotracker else ()
    return CudaWorkload(
        pipeline="sync_gaze_transfer",
        requested_device=str(requested_device),
        resolved_device=str(resolved_device),
        required_components=("mast3r",),
        optional_components=optional_components,
        scene_width=int(scene_width),
        scene_height=int(scene_height),
        action_width=int(action_width),
        action_height=int(action_height),
        scene_fps=float(scene_fps),
        fixation_count=int(fixation_count),
        max_fixation_frames=int(max_fixation_frames),
        requested_mast3r_size=int(requested_mast3r_size),
        requested_mast3r_match_device=str(requested_mast3r_match_device),
        requested_cotracker_max_side=int(requested_cotracker_max_side),
        requested_cotracker_window_sec=float(requested_cotracker_window_sec),
    )


def build_aoi_v3_cuda_workload(
    *,
    requested_device: str = "auto",
    resolved_device: str = "cuda",
    fixation_count: int = 0,
    max_fixation_frames: int = 0,
    requested_dino_batch_size: int = 16,
    enable_sam_fallback: bool = True,
    enable_lightglue: bool = True,
) -> CudaWorkload:
    """Construct a CudaWorkload for AOI Mapping V3."""
    optional: list[str] = []
    if enable_lightglue:
        optional.append("lightglue")
    if enable_sam_fallback:
        optional.append("sam2")
    return CudaWorkload(
        pipeline="aoi_weighted_v3",
        requested_device=str(requested_device),
        resolved_device=str(resolved_device),
        required_components=("yolo", "dino"),
        optional_components=tuple(optional),
        fixation_count=int(fixation_count),
        max_fixation_frames=int(max_fixation_frames),
        requested_dino_batch_size=max(1, int(requested_dino_batch_size)),
        enable_sam_fallback=bool(enable_sam_fallback),
        enable_lightglue=bool(enable_lightglue),
    )


def _compute_sync_window_frames(workload: CudaWorkload) -> int:
    fps = max(float(workload.scene_fps or 30.0), 1.0)
    window_sec = max(float(workload.requested_cotracker_window_sec or 1.6), 0.1)
    return max(16, int(round(2.0 * window_sec * fps)) + 1)


def _resolve_sync_matcher_device(requested_match_device: str, tier_default: str, resolved_device: str) -> str:
    req = str(requested_match_device).strip().lower()
    if not str(resolved_device).strip().lower().startswith("cuda"):
        return "cpu"
    if req in {"cpu", "cuda"}:
        return req
    return tier_default


def sync_mast3r_resident_capacity(
    plan: CudaMemoryPlan,
    model_parameter_bytes: int,
) -> dict[str, Any]:
    """Return a conservative, auditable MASt3R resident-CUDA admission decision.

    Free memory comes from the existing Sync CUDA plan snapshot. Low-VRAM,
    unprobed, and non-CUDA plans stay on the established staged path. The
    model's measured tensor footprint is charged in full, with a separate
    activation reserve, desktop reserve, and reserve for any other planned
    GPU component.
    """
    model_bytes = max(0, int(model_parameter_bytes))
    observed_free = plan.observed_free_bytes
    component_residency = dict(plan.component_residency or {})
    activation_reserve = max(SYNC_REQUIRED_MIN_FREE_BYTES, model_bytes // 2)
    desktop_reserve = SYNC_MAST3R_RESIDENT_DESKTOP_RESERVE_BYTES
    optional_component_reserve = (
        SYNC_MAST3R_RESIDENT_OPTIONAL_COMPONENT_RESERVE_BYTES
        if any(
            str(name) != "mast3r" and str(residency) == "gpu"
            for name, residency in component_residency.items()
        )
        else 0
    )
    required_free = (
        model_bytes + activation_reserve + desktop_reserve + optional_component_reserve
    )
    cuda_plan = str(plan.resolved_device).strip().lower().startswith("cuda")
    known_capacity_tier = plan.tier in {"medium_vram", "high_vram"}
    component_reserved_for_gpu = component_residency.get("mast3r") == "gpu"
    eligible = bool(
        cuda_plan
        and known_capacity_tier
        and component_reserved_for_gpu
        and observed_free is not None
        and int(observed_free) >= required_free
    )
    if not cuda_plan:
        reason = "non_cuda_device"
    elif not known_capacity_tier:
        reason = "staged_tier_or_unprobed_capacity"
    elif not component_reserved_for_gpu:
        reason = "mast3r_not_reserved_on_gpu"
    elif observed_free is None:
        reason = "free_memory_unknown"
    elif int(observed_free) < required_free:
        reason = "resident_reserve_exceeds_free_memory"
    else:
        reason = "resident_capacity_available"
    return {
        "eligible": eligible,
        "reason": reason,
        "model_parameter_bytes": model_bytes,
        "activation_reserve_bytes": activation_reserve,
        "desktop_reserve_bytes": desktop_reserve,
        "optional_component_reserve_bytes": optional_component_reserve,
        "required_free_bytes": required_free,
        "observed_free_bytes": observed_free,
        "memory_tier": plan.tier,
    }


def _build_sync_plan(
    snapshot: CudaMemorySnapshot,
    workload: CudaWorkload,
    history: Mapping[str, Any] | None = None,
) -> CudaMemoryPlan:
    resolved = str(workload.resolved_device or snapshot.resolved_device).strip().lower()
    requested = str(workload.requested_device or snapshot.requested_device).strip().lower()
    cotracker_requested = "cotracker" in workload.optional_components
    window_frames = _compute_sync_window_frames(workload)
    req_side = max(64, int(workload.requested_cotracker_max_side or 720))
    mast3r_size = int(workload.requested_mast3r_size or 512)

    if not resolved.startswith("cuda") or snapshot.status == "cpu_selected":
        chunk_frames = min(64, window_frames)
        overlap_frames = max(1, min(6, chunk_frames // 4))
        return CudaMemoryPlan(
            pipeline=workload.pipeline,
            requested_device=requested,
            resolved_device=resolved,
            tier="cpu",
            can_initialize_required=True,
            reason_code="CPU_MODE",
            reason_message="CPU execution selected; CUDA memory governance is inactive.",
            required_min_free_bytes=0,
            observed_free_bytes=snapshot.free_bytes,
            observed_total_bytes=snapshot.total_bytes,
            component_residency={
                "mast3r": "cpu",
                "cotracker": "cpu" if cotracker_requested else "disabled",
            },
            mast3r_input_size=mast3r_size,
            mast3r_matcher_device="cpu",
            cotracker_enabled=cotracker_requested,
            cotracker_input_max_side=req_side,
            cotracker_max_chunk_frames=chunk_frames,
            cotracker_chunk_overlap_frames=overlap_frames,
        )

    if not snapshot.available or snapshot.status in {"torch_missing", "cuda_unavailable", "invalid_device"}:
        chunk_frames = min(48, window_frames)
        overlap_frames = max(1, min(6, chunk_frames // 4))
        return CudaMemoryPlan(
            pipeline=workload.pipeline,
            requested_device=requested,
            resolved_device=resolved,
            tier="insufficient_vram",
            can_initialize_required=False,
            reason_code="CUDA_UNAVAILABLE",
            reason_message=(
                f"CUDA device '{resolved}' is unavailable ({snapshot.status}"
                f"{': ' + snapshot.error if snapshot.error else ''})."
            ),
            required_min_free_bytes=SYNC_REQUIRED_MIN_FREE_BYTES,
            observed_free_bytes=snapshot.free_bytes,
            observed_total_bytes=snapshot.total_bytes,
            component_residency={
                "mast3r": "unavailable",
                "cotracker": "unavailable" if cotracker_requested else "disabled",
            },
            mast3r_input_size=mast3r_size,
            mast3r_matcher_device="cpu",
            cotracker_enabled=False,
            cotracker_input_max_side=min(req_side, 512),
            cotracker_max_chunk_frames=chunk_frames,
            cotracker_chunk_overlap_frames=overlap_frames,
        )

    if snapshot.status in {"query_unavailable", "probe_failed"} or snapshot.free_bytes is None:
        chunk_frames = min(64, window_frames)
        overlap_frames = max(1, min(6, chunk_frames // 4))
        matcher_dev = _resolve_sync_matcher_device(
            workload.requested_mast3r_match_device, "cuda", resolved
        )
        return CudaMemoryPlan(
            pipeline=workload.pipeline,
            requested_device=requested,
            resolved_device=resolved,
            tier="unprobed_cuda",
            can_initialize_required=True,
            reason_code="CUDA_PROBE_UNAVAILABLE",
            reason_message="CUDA memory query unavailable; proceeding with standard bounded CUDA plan.",
            required_min_free_bytes=SYNC_REQUIRED_MIN_FREE_BYTES,
            observed_free_bytes=snapshot.free_bytes,
            observed_total_bytes=snapshot.total_bytes,
            component_residency={
                "mast3r": "gpu",
                "cotracker": "gpu" if cotracker_requested else "disabled",
            },
            mast3r_input_size=mast3r_size,
            mast3r_matcher_device=matcher_dev,
            cotracker_enabled=cotracker_requested,
            cotracker_input_max_side=min(req_side, 640) if req_side > 720 else req_side,
            cotracker_max_chunk_frames=chunk_frames,
            cotracker_chunk_overlap_frames=overlap_frames,
        )

    free_bytes = int(snapshot.free_bytes)
    if free_bytes < SYNC_REQUIRED_MIN_FREE_BYTES:
        chunk_frames = min(48, window_frames)
        overlap_frames = max(1, min(6, chunk_frames // 4))
        return CudaMemoryPlan(
            pipeline=workload.pipeline,
            requested_device=requested,
            resolved_device=resolved,
            tier="insufficient_vram",
            can_initialize_required=False,
            reason_code="CUDA_VRAM_INSUFFICIENT",
            reason_message=(
                f"Free CUDA VRAM ({format_bytes_mib(free_bytes)} / {format_bytes_gib(free_bytes)}) "
                f"is below the minimum required for Sync Gaze Transfer "
                f"({format_bytes_mib(SYNC_REQUIRED_MIN_FREE_BYTES)})."
            ),
            required_min_free_bytes=SYNC_REQUIRED_MIN_FREE_BYTES,
            observed_free_bytes=free_bytes,
            observed_total_bytes=snapshot.total_bytes,
            component_residency={
                "mast3r": "insufficient_vram",
                "cotracker": "insufficient_vram" if cotracker_requested else "disabled",
            },
            mast3r_input_size=mast3r_size,
            mast3r_matcher_device="cpu",
            cotracker_enabled=False,
            cotracker_input_max_side=min(req_side, 512),
            cotracker_max_chunk_frames=chunk_frames,
            cotracker_chunk_overlap_frames=overlap_frames,
        )

    if free_bytes < SYNC_LOW_VRAM_FREE_BYTES:
        tier = "low_vram"
        tier_matcher_default = "cpu"
        effective_side = min(req_side, 512)
        chunk_frames = min(48, window_frames)
    elif free_bytes < SYNC_STANDARD_VRAM_FREE_BYTES:
        tier = "medium_vram"
        tier_matcher_default = "cuda"
        effective_side = min(req_side, 640)
        chunk_frames = min(64, window_frames)
    else:
        tier = "high_vram"
        tier_matcher_default = "cuda"
        effective_side = req_side
        chunk_frames = min(96, window_frames)

    if history and bool(history.get("force_cpu_matcher")):
        tier_matcher_default = "cpu"

    matcher_dev = _resolve_sync_matcher_device(
        workload.requested_mast3r_match_device, tier_matcher_default, resolved
    )
    overlap_frames = max(1, min(6, chunk_frames // 4))
    return CudaMemoryPlan(
        pipeline=workload.pipeline,
        requested_device=requested,
        resolved_device=resolved,
        tier=tier,
        can_initialize_required=True,
        reason_code="OK",
        reason_message=(
            f"Selected {tier} Sync CUDA plan with {format_bytes_mib(free_bytes)} free VRAM."
        ),
        required_min_free_bytes=SYNC_REQUIRED_MIN_FREE_BYTES,
        observed_free_bytes=free_bytes,
        observed_total_bytes=snapshot.total_bytes,
        component_residency={
            "mast3r": "gpu",
            "cotracker": "gpu" if cotracker_requested else "disabled",
        },
        mast3r_input_size=mast3r_size,
        mast3r_matcher_device=matcher_dev,
        cotracker_enabled=cotracker_requested,
        cotracker_input_max_side=effective_side,
        cotracker_max_chunk_frames=chunk_frames,
        cotracker_chunk_overlap_frames=overlap_frames,
    )


def _build_aoi_v3_plan(
    snapshot: CudaMemorySnapshot,
    workload: CudaWorkload,
    history: Mapping[str, Any] | None = None,
) -> CudaMemoryPlan:
    resolved = str(workload.resolved_device or snapshot.resolved_device).strip().lower()
    requested = str(workload.requested_device or snapshot.requested_device).strip().lower()
    req_batch = max(1, int(workload.requested_dino_batch_size or 16))

    if not resolved.startswith("cuda") or snapshot.status == "cpu_selected":
        return CudaMemoryPlan(
            pipeline=workload.pipeline,
            requested_device=requested,
            resolved_device=resolved,
            tier="cpu",
            can_initialize_required=True,
            reason_code="CPU_MODE",
            reason_message="CPU execution selected for AOI Mapping V3.",
            required_min_free_bytes=0,
            observed_free_bytes=snapshot.free_bytes,
            observed_total_bytes=snapshot.total_bytes,
            component_residency={
                "yolo": "cpu",
                "dino": "cpu",
                "lightglue": "cpu" if workload.enable_lightglue else "disabled",
                "sam2": "cpu" if workload.enable_sam_fallback else "disabled",
            },
            dino_effective_batch_size=req_batch,
            sam_fallback_allowed=bool(workload.enable_sam_fallback),
        )

    if not snapshot.available or snapshot.status in {"torch_missing", "cuda_unavailable", "invalid_device"}:
        return CudaMemoryPlan(
            pipeline=workload.pipeline,
            requested_device=requested,
            resolved_device=resolved,
            tier="insufficient_vram",
            can_initialize_required=False,
            reason_code="CUDA_UNAVAILABLE",
            reason_message=(
                f"CUDA device '{resolved}' is unavailable ({snapshot.status}"
                f"{': ' + snapshot.error if snapshot.error else ''})."
            ),
            required_min_free_bytes=AOI_V3_REQUIRED_MIN_FREE_BYTES,
            observed_free_bytes=snapshot.free_bytes,
            observed_total_bytes=snapshot.total_bytes,
            component_residency={
                "yolo": "unavailable",
                "dino": "unavailable",
                "lightglue": "unavailable" if workload.enable_lightglue else "disabled",
                "sam2": "unavailable" if workload.enable_sam_fallback else "disabled",
            },
            dino_effective_batch_size=1,
            sam_fallback_allowed=False,
        )

    if snapshot.status in {"query_unavailable", "probe_failed"} or snapshot.free_bytes is None:
        return CudaMemoryPlan(
            pipeline=workload.pipeline,
            requested_device=requested,
            resolved_device=resolved,
            tier="unprobed_cuda",
            can_initialize_required=True,
            reason_code="CUDA_PROBE_UNAVAILABLE",
            reason_message="CUDA memory query unavailable; proceeding with standard AOI V3 CUDA plan.",
            required_min_free_bytes=AOI_V3_REQUIRED_MIN_FREE_BYTES,
            observed_free_bytes=snapshot.free_bytes,
            observed_total_bytes=snapshot.total_bytes,
            component_residency={
                "yolo": "gpu",
                "dino": "gpu",
                "lightglue": "gpu" if workload.enable_lightglue else "disabled",
                "sam2": "gpu" if workload.enable_sam_fallback else "disabled",
            },
            dino_effective_batch_size=req_batch,
            sam_fallback_allowed=bool(workload.enable_sam_fallback),
        )

    free_bytes = int(snapshot.free_bytes)
    if free_bytes < AOI_V3_REQUIRED_MIN_FREE_BYTES:
        return CudaMemoryPlan(
            pipeline=workload.pipeline,
            requested_device=requested,
            resolved_device=resolved,
            tier="insufficient_vram",
            can_initialize_required=False,
            reason_code="CUDA_VRAM_INSUFFICIENT",
            reason_message=(
                f"Free CUDA VRAM ({format_bytes_mib(free_bytes)} / {format_bytes_gib(free_bytes)}) "
                f"is below the minimum required for AOI Mapping V3 "
                f"({format_bytes_mib(AOI_V3_REQUIRED_MIN_FREE_BYTES)})."
            ),
            required_min_free_bytes=AOI_V3_REQUIRED_MIN_FREE_BYTES,
            observed_free_bytes=free_bytes,
            observed_total_bytes=snapshot.total_bytes,
            component_residency={
                "yolo": "insufficient_vram",
                "dino": "insufficient_vram",
                "lightglue": "skip_low_vram" if workload.enable_lightglue else "disabled",
                "sam2": "skip_low_vram" if workload.enable_sam_fallback else "disabled",
            },
            dino_effective_batch_size=1,
            sam_fallback_allowed=False,
        )

    if free_bytes < AOI_V3_TIER1_FREE_BYTES:
        tier = "low_vram"
        residency = {
            "yolo": "gpu",
            "dino": "gpu",
            "lightglue": "cpu_low_vram" if workload.enable_lightglue else "disabled",
            "sam2": "skip_low_vram" if workload.enable_sam_fallback else "disabled",
        }
        dino_batch = max(1, min(req_batch, 4))
        sam_allowed = False
    elif free_bytes < AOI_V3_TIER2_FREE_BYTES:
        tier = "medium_vram"
        residency = {
            "yolo": "gpu",
            "dino": "gpu",
            "lightglue": "gpu" if workload.enable_lightglue else "disabled",
            "sam2": "skip_low_vram" if workload.enable_sam_fallback else "disabled",
        }
        dino_batch = max(1, min(req_batch, 8))
        sam_allowed = False
    else:
        tier = "high_vram" if free_bytes >= AOI_V3_HIGH_VRAM_FREE_BYTES else "medium_vram"
        residency = {
            "yolo": "gpu",
            "dino": "gpu",
            "lightglue": "gpu" if workload.enable_lightglue else "disabled",
            "sam2": "gpu" if workload.enable_sam_fallback else "disabled",
        }
        dino_batch = (
            req_batch
            if free_bytes >= AOI_V3_HIGH_VRAM_FREE_BYTES
            else max(1, min(req_batch, 8))
        )
        sam_allowed = bool(workload.enable_sam_fallback)

    if history and bool(history.get("skip_optional_gpu_components")):
        for opt_name in ("lightglue", "sam2"):
            if residency.get(opt_name) == "gpu":
                residency[opt_name] = "skip_low_vram"
        sam_allowed = False
        dino_batch = 1

    return CudaMemoryPlan(
        pipeline=workload.pipeline,
        requested_device=requested,
        resolved_device=resolved,
        tier=tier,
        can_initialize_required=True,
        reason_code="OK",
        reason_message=(
            f"Selected {tier} AOI V3 CUDA plan with {format_bytes_mib(free_bytes)} free VRAM."
        ),
        required_min_free_bytes=AOI_V3_REQUIRED_MIN_FREE_BYTES,
        observed_free_bytes=free_bytes,
        observed_total_bytes=snapshot.total_bytes,
        component_residency=residency,
        dino_effective_batch_size=dino_batch,
        sam_fallback_allowed=sam_allowed,
    )


def build_cuda_memory_plan(
    snapshot: CudaMemorySnapshot,
    workload: CudaWorkload,
    history: Mapping[str, Any] | None = None,
) -> CudaMemoryPlan:
    """Build an immutable CudaMemoryPlan from a snapshot and workload specification."""
    if workload.pipeline == "sync_gaze_transfer":
        return _build_sync_plan(snapshot, workload, history=history)
    if workload.pipeline == "aoi_weighted_v3":
        return _build_aoi_v3_plan(snapshot, workload, history=history)
    raise ValueError(f"Unsupported CUDA workload pipeline: {workload.pipeline}")


def degrade_sync_memory_plan(
    plan: CudaMemoryPlan,
    *,
    stage: str,
    reason: str = "cuda_oom",
) -> CudaMemoryPlan | None:
    """Return a single-step degraded Sync CUDA memory plan, or None if exhausted."""
    stage_key = str(stage).strip().lower()
    if stage_key == "mast3r_match":
        if plan.mast3r_matcher_device == "cpu":
            return None
        return replace(
            plan,
            mast3r_input_size=512,
            mast3r_matcher_device="cpu",
            degradation_step=plan.degradation_step + 1,
            degradation_history=(
                *plan.degradation_history,
                f"mast3r_match->cpu:{reason}",
            ),
        )

    if stage_key == "cotracker_init":
        if not plan.cotracker_enabled:
            return None
        new_residency = dict(plan.component_residency)
        new_residency["cotracker"] = "unloaded_after_oom"
        return replace(
            plan,
            component_residency=new_residency,
            cotracker_enabled=False,
            degradation_step=plan.degradation_step + 1,
            degradation_history=(
                *plan.degradation_history,
                f"cotracker_init->disabled:{reason}",
            ),
        )

    if stage_key in {"cotracker_track", "cotracker"}:
        if plan.cotracker_input_max_side > 512 or plan.cotracker_max_chunk_frames > 32:
            new_side = min(plan.cotracker_input_max_side, 512)
            new_chunk = min(plan.cotracker_max_chunk_frames, 32)
            new_overlap = max(1, min(6, new_chunk // 4))
            return replace(
                plan,
                cotracker_input_max_side=new_side,
                cotracker_max_chunk_frames=new_chunk,
                cotracker_chunk_overlap_frames=new_overlap,
                degradation_step=plan.degradation_step + 1,
                degradation_history=(
                    *plan.degradation_history,
                    f"cotracker_track->side={new_side},chunk={new_chunk}:{reason}",
                ),
            )
        if plan.cotracker_input_max_side > 384 or plan.cotracker_max_chunk_frames > 16:
            new_side = min(plan.cotracker_input_max_side, 384)
            new_chunk = min(plan.cotracker_max_chunk_frames, 16)
            new_overlap = max(1, min(4, new_chunk // 4))
            return replace(
                plan,
                cotracker_input_max_side=new_side,
                cotracker_max_chunk_frames=new_chunk,
                cotracker_chunk_overlap_frames=new_overlap,
                degradation_step=plan.degradation_step + 1,
                degradation_history=(
                    *plan.degradation_history,
                    f"cotracker_track->side={new_side},chunk={new_chunk}:{reason}",
                ),
            )
        return None

    return None


def degrade_aoi_v3_memory_plan(
    plan: CudaMemoryPlan,
    *,
    stage: str,
    reason: str = "cuda_oom",
) -> CudaMemoryPlan | None:
    """Return a degraded AOI V3 memory plan after CUDA OOM, or None if exhausted."""
    has_active_optional_gpu = any(
        plan.component_residency.get(name) == "gpu"
        for name in ("sam2", "lightglue")
    )
    if plan.degradation_step >= 2:
        return None
    if plan.dino_effective_batch_size <= 1 and not has_active_optional_gpu and not plan.sam_fallback_allowed:
        return None

    new_residency = dict(plan.component_residency)
    for name in ("sam2", "lightglue"):
        if new_residency.get(name) == "gpu":
            new_residency[name] = "unloaded_after_oom"

    return replace(
        plan,
        component_residency=new_residency,
        dino_effective_batch_size=1,
        sam_fallback_allowed=False,
        degradation_step=plan.degradation_step + 1,
        degradation_history=(
            *plan.degradation_history,
            f"{stage}->batch=1,unload_optional:{reason}",
        ),
    )


__all__ = [
    "AOI_V3_HIGH_VRAM_FREE_BYTES",
    "AOI_V3_REQUIRED_MIN_FREE_BYTES",
    "AOI_V3_TIER1_FREE_BYTES",
    "AOI_V3_TIER2_FREE_BYTES",
    "CudaMemoryPlan",
    "CudaWorkload",
    "SYNC_LOW_VRAM_FREE_BYTES",
    "SYNC_REQUIRED_MIN_FREE_BYTES",
    "SYNC_STANDARD_VRAM_FREE_BYTES",
    "build_aoi_v3_cuda_workload",
    "build_cuda_memory_plan",
    "build_sync_cuda_workload",
    "degrade_aoi_v3_memory_plan",
    "degrade_sync_memory_plan",
]
