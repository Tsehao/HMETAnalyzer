from __future__ import annotations

import gc
import logging
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Iterator, Mapping

from headgaze_v01.api.errors import ErrorCode, HeadGazeError

MIB: int = 1024 * 1024
GIB: int = 1024 * 1024 * 1024

logger = logging.getLogger(__name__)

_CUDA_ADMISSION_LOCK = threading.RLock()
_ACTIVE_CUDA_WORKLOAD: str | None = None

_GPU_HOOKS_LOCK = threading.Lock()
_GPU_WORKLOAD_HOOKS: list[tuple[object, Callable[[str], None]]] = []


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _bytes_to_mib_float(num_bytes: int | None) -> float | None:
    if num_bytes is None:
        return None
    return round(int(num_bytes) / MIB, 2)


def format_bytes_mib(num_bytes: int | None) -> str:
    """Format an integer byte count as a human-readable MiB string."""
    if num_bytes is None:
        return "unknown"
    return f"{int(num_bytes) / MIB:.1f} MiB"


def format_bytes_gib(num_bytes: int | None) -> str:
    """Format an integer byte count as a human-readable GiB string."""
    if num_bytes is None:
        return "unknown"
    return f"{int(num_bytes) / GIB:.2f} GiB"


@dataclass(frozen=True)
class CudaMemorySnapshot:
    """Point-in-time CUDA device memory telemetry stored in exact bytes."""

    requested_device: str
    resolved_device: str
    available: bool
    status: str
    device_index: int | None = None
    device_name: str | None = None
    total_bytes: int | None = None
    free_bytes: int | None = None
    allocated_bytes: int = 0
    reserved_bytes: int = 0
    peak_allocated_bytes: int = 0
    peak_reserved_bytes: int = 0
    torch_version: str | None = None
    cuda_version: str | None = None
    driver_version: str | None = None
    probed_at_utc: str = ""
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "requested_device": self.requested_device,
            "resolved_device": self.resolved_device,
            "available": self.available,
            "status": self.status,
            "device_index": self.device_index,
            "device_name": self.device_name,
            "total_bytes": self.total_bytes,
            "free_bytes": self.free_bytes,
            "allocated_bytes": self.allocated_bytes,
            "reserved_bytes": self.reserved_bytes,
            "peak_allocated_bytes": self.peak_allocated_bytes,
            "peak_reserved_bytes": self.peak_reserved_bytes,
            "total_mib": _bytes_to_mib_float(self.total_bytes),
            "free_mib": _bytes_to_mib_float(self.free_bytes),
            "allocated_mib": _bytes_to_mib_float(self.allocated_bytes),
            "reserved_mib": _bytes_to_mib_float(self.reserved_bytes),
            "peak_allocated_mib": _bytes_to_mib_float(self.peak_allocated_bytes),
            "peak_reserved_mib": _bytes_to_mib_float(self.peak_reserved_bytes),
            "torch_version": self.torch_version,
            "cuda_version": self.cuda_version,
            "driver_version": self.driver_version,
            "probed_at_utc": self.probed_at_utc,
            "error": self.error,
        }


def _resolve_torch(torch_module: Any = None) -> tuple[Any | None, str | None]:
    if torch_module is not None:
        return torch_module, None
    try:
        import torch as imported_torch

        return imported_torch, None
    except Exception as exc:
        return None, f"{type(exc).__name__}: {exc}"


def _normalize_device_string(device: Any) -> str:
    if isinstance(device, str):
        return device.strip().lower() or "cpu"
    name = getattr(device, "name", None)
    if isinstance(name, str) and name.strip():
        return name.strip().lower()
    dev_type = getattr(device, "type", None)
    dev_index = getattr(device, "index", None)
    if isinstance(dev_type, str) and dev_type.strip():
        if dev_index is not None:
            return f"{dev_type.strip().lower()}:{dev_index}"
        return dev_type.strip().lower()
    return str(device).strip().lower() or "cpu"


def _call_cuda_int_stat(
    cuda_mod: Any,
    name: str,
    device_index: int,
    default: int = 0,
    failures: list[str] | None = None,
) -> int:
    fn = getattr(cuda_mod, name, None)
    if not callable(fn):
        return default
    try:
        value = fn(device_index)
    except TypeError:
        try:
            value = fn()
        except Exception as exc:
            if failures is not None:
                failures.append(f"{name}: {type(exc).__name__}: {exc}")
            return default
    except Exception as exc:
        if failures is not None:
            failures.append(f"{name}: {type(exc).__name__}: {exc}")
        return default
    try:
        return int(value) if value is not None else default
    except (TypeError, ValueError):
        return default


def probe_cuda_memory(
    device: str | Any = "cuda",
    *,
    requested_device: str | None = None,
    torch_module: Any = None,
    reset_peak: bool = False,
) -> CudaMemorySnapshot:
    """Query CUDA device memory without raising on CPU, missing torch, or stub doubles."""
    resolved_str = _normalize_device_string(device)
    requested_str = (
        str(requested_device).strip().lower()
        if requested_device is not None
        else resolved_str
    )
    now_utc = _utc_now()

    if not resolved_str.startswith("cuda"):
        return CudaMemorySnapshot(
            requested_device=requested_str,
            resolved_device=resolved_str,
            available=False,
            status="cpu_selected",
            probed_at_utc=now_utc,
        )

    torch_mod, import_error = _resolve_torch(torch_module)
    if torch_mod is None:
        return CudaMemorySnapshot(
            requested_device=requested_str,
            resolved_device=resolved_str,
            available=False,
            status="torch_missing",
            probed_at_utc=now_utc,
            error=import_error,
        )

    torch_version = getattr(torch_mod, "__version__", None)
    cuda_version = getattr(getattr(torch_mod, "version", None), "cuda", None)
    cuda_mod = getattr(torch_mod, "cuda", None)
    is_available_fn = getattr(cuda_mod, "is_available", None) if cuda_mod is not None else None
    if cuda_mod is None or not callable(is_available_fn):
        return CudaMemorySnapshot(
            requested_device=requested_str,
            resolved_device=resolved_str,
            available=False,
            status="cuda_unavailable",
            torch_version=str(torch_version) if torch_version is not None else None,
            cuda_version=str(cuda_version) if cuda_version is not None else None,
            probed_at_utc=now_utc,
        )

    try:
        is_avail = bool(is_available_fn())
    except Exception as exc:
        return CudaMemorySnapshot(
            requested_device=requested_str,
            resolved_device=resolved_str,
            available=False,
            status="probe_failed",
            torch_version=str(torch_version) if torch_version is not None else None,
            cuda_version=str(cuda_version) if cuda_version is not None else None,
            probed_at_utc=now_utc,
            error=f"{type(exc).__name__}: {exc}",
        )

    if not is_avail:
        return CudaMemorySnapshot(
            requested_device=requested_str,
            resolved_device=resolved_str,
            available=False,
            status="cuda_unavailable",
            torch_version=str(torch_version) if torch_version is not None else None,
            cuda_version=str(cuda_version) if cuda_version is not None else None,
            probed_at_utc=now_utc,
        )

    device_index = 0
    # Per-probe-point failures degrade silently by design; collect their
    # summaries here and report them once at the end of the probe so one
    # broken driver API cannot flood the log per call.
    probe_failures: list[str] = []
    if ":" in resolved_str:
        suffix = resolved_str.split(":", 1)[1].strip()
        try:
            device_index = int(suffix)
        except ValueError:
            return CudaMemorySnapshot(
                requested_device=requested_str,
                resolved_device=resolved_str,
                available=False,
                status="invalid_device",
                torch_version=str(torch_version) if torch_version is not None else None,
                cuda_version=str(cuda_version) if cuda_version is not None else None,
                probed_at_utc=now_utc,
                error=f"Invalid CUDA device index in '{resolved_str}'",
            )
        if device_index < 0:
            return CudaMemorySnapshot(
                requested_device=requested_str,
                resolved_device=resolved_str,
                available=False,
                status="invalid_device",
                device_index=device_index,
                torch_version=str(torch_version) if torch_version is not None else None,
                cuda_version=str(cuda_version) if cuda_version is not None else None,
                probed_at_utc=now_utc,
                error=f"Negative CUDA device index: {device_index}",
            )
    else:
        current_device_fn = getattr(cuda_mod, "current_device", None)
        if callable(current_device_fn):
            try:
                device_index = int(current_device_fn())
            except Exception as exc:
                probe_failures.append(f"current_device: {type(exc).__name__}: {exc}")
                device_index = 0

    device_count_fn = getattr(cuda_mod, "device_count", None)
    if callable(device_count_fn):
        try:
            count = int(device_count_fn())
            if device_index < 0 or device_index >= count:
                return CudaMemorySnapshot(
                    requested_device=requested_str,
                    resolved_device=resolved_str,
                    available=False,
                    status="invalid_device",
                    device_index=device_index,
                    torch_version=str(torch_version) if torch_version is not None else None,
                    cuda_version=str(cuda_version) if cuda_version is not None else None,
                    probed_at_utc=now_utc,
                    error=f"CUDA device index {device_index} out of range (device_count={count})",
                )
        except Exception as exc:
            probe_failures.append(f"device_count: {type(exc).__name__}: {exc}")

    if reset_peak:
        reset_peak_fn = getattr(cuda_mod, "reset_peak_memory_stats", None)
        if callable(reset_peak_fn):
            try:
                reset_peak_fn(device_index)
            except TypeError:
                try:
                    reset_peak_fn()
                except Exception as exc:
                    probe_failures.append(
                        f"reset_peak_memory_stats: {type(exc).__name__}: {exc}"
                    )
            except Exception as exc:
                probe_failures.append(
                    f"reset_peak_memory_stats: {type(exc).__name__}: {exc}"
                )

    device_name: str | None = None
    get_name_fn = getattr(cuda_mod, "get_device_name", None)
    if callable(get_name_fn):
        try:
            device_name = str(get_name_fn(device_index))
        except TypeError:
            try:
                device_name = str(get_name_fn())
            except Exception as exc:
                probe_failures.append(f"get_device_name: {type(exc).__name__}: {exc}")
                device_name = None
        except Exception as exc:
            probe_failures.append(f"get_device_name: {type(exc).__name__}: {exc}")
            device_name = None

    total_from_props: int | None = None
    get_props_fn = getattr(cuda_mod, "get_device_properties", None)
    if callable(get_props_fn):
        try:
            props = get_props_fn(device_index)
            if device_name is None and getattr(props, "name", None):
                device_name = str(props.name)
            if getattr(props, "total_memory", None) is not None:
                total_from_props = int(props.total_memory)
        except Exception as exc:
            probe_failures.append(
                f"get_device_properties: {type(exc).__name__}: {exc}"
            )

    allocated_bytes = _call_cuda_int_stat(
        cuda_mod, "memory_allocated", device_index, 0, failures=probe_failures
    )
    reserved_bytes = _call_cuda_int_stat(
        cuda_mod, "memory_reserved", device_index, 0, failures=probe_failures
    )
    peak_allocated_bytes = _call_cuda_int_stat(
        cuda_mod,
        "max_memory_allocated",
        device_index,
        allocated_bytes,
        failures=probe_failures,
    )
    peak_reserved_bytes = _call_cuda_int_stat(
        cuda_mod,
        "max_memory_reserved",
        device_index,
        reserved_bytes,
        failures=probe_failures,
    )
    if probe_failures:
        # Single aggregated report for the whole probe; absent failures keep
        # the probe log-free. mem_get_info failures surface separately via
        # the snapshot's ``error`` field.
        logger.debug(
            "CUDA probe completed with degraded queries: %s",
            "; ".join(probe_failures),
        )

    mem_get_info = getattr(cuda_mod, "mem_get_info", None)
    if not callable(mem_get_info):
        return CudaMemorySnapshot(
            requested_device=requested_str,
            resolved_device=resolved_str,
            available=True,
            status="query_unavailable",
            device_index=device_index,
            device_name=device_name,
            total_bytes=total_from_props,
            free_bytes=None,
            allocated_bytes=allocated_bytes,
            reserved_bytes=reserved_bytes,
            peak_allocated_bytes=peak_allocated_bytes,
            peak_reserved_bytes=peak_reserved_bytes,
            torch_version=str(torch_version) if torch_version is not None else None,
            cuda_version=str(cuda_version) if cuda_version is not None else None,
            probed_at_utc=now_utc,
        )

    try:
        try:
            raw_free, raw_total = mem_get_info(device_index)
        except TypeError:
            raw_free, raw_total = mem_get_info()
        free_bytes = int(raw_free)
        total_bytes = int(raw_total)
        return CudaMemorySnapshot(
            requested_device=requested_str,
            resolved_device=resolved_str,
            available=True,
            status="ok",
            device_index=device_index,
            device_name=device_name,
            total_bytes=total_bytes,
            free_bytes=free_bytes,
            allocated_bytes=allocated_bytes,
            reserved_bytes=reserved_bytes,
            peak_allocated_bytes=peak_allocated_bytes,
            peak_reserved_bytes=peak_reserved_bytes,
            torch_version=str(torch_version) if torch_version is not None else None,
            cuda_version=str(cuda_version) if cuda_version is not None else None,
            probed_at_utc=now_utc,
        )
    except Exception as exc:
        return CudaMemorySnapshot(
            requested_device=requested_str,
            resolved_device=resolved_str,
            available=True,
            status="probe_failed",
            device_index=device_index,
            device_name=device_name,
            total_bytes=total_from_props,
            free_bytes=None,
            allocated_bytes=allocated_bytes,
            reserved_bytes=reserved_bytes,
            peak_allocated_bytes=peak_allocated_bytes,
            peak_reserved_bytes=peak_reserved_bytes,
            torch_version=str(torch_version) if torch_version is not None else None,
            cuda_version=str(cuda_version) if cuda_version is not None else None,
            probed_at_utc=now_utc,
            error=f"{type(exc).__name__}: {exc}",
        )


def is_cuda_oom(
    error: BaseException,
    *,
    torch_module: Any = None,
) -> bool:
    """Return True only when ``error`` is a CUDA out-of-memory exception."""
    if isinstance(error, HeadGazeError):
        return False
    if isinstance(
        error,
        (
            ValueError,
            TypeError,
            KeyError,
            IndexError,
            AttributeError,
            FileNotFoundError,
            PermissionError,
            ImportError,
            AssertionError,
        ),
    ):
        return False

    torch_mod, _ = _resolve_torch(torch_module)
    cuda_oom_type = getattr(getattr(torch_mod, "cuda", None), "OutOfMemoryError", None)
    if isinstance(cuda_oom_type, type) and isinstance(error, cuda_oom_type):
        return True
    if type(error).__name__ == "OutOfMemoryError":
        return True

    if not isinstance(error, (RuntimeError, MemoryError)):
        return False

    text = str(error).lower()
    if "defaultcpuallocator" in text or "cpu allocator" in text:
        return False
    if "cuda out of memory" in text or "cuda error: out of memory" in text:
        return True
    if "cublas_status_alloc_failed" in text or "cudnn_status_alloc_failed" in text:
        return True
    if isinstance(error, MemoryError) and "cuda" not in text:
        return False
    if "out of memory" in text:
        return True
    return False


def release_cuda_temporaries(
    torch_module: Any = None,
    *,
    device: str | Any = "cuda",
) -> dict[str, Any]:
    """Run garbage collection and flush CUDA cached blocks without raising."""
    collected = gc.collect()
    resolved_str = _normalize_device_string(device)
    emptied_cache = False
    ipc_collected = False
    if resolved_str.startswith("cuda"):
        torch_mod, _ = _resolve_torch(torch_module)
        cuda_mod = getattr(torch_mod, "cuda", None) if torch_mod is not None else None
        is_avail_fn = getattr(cuda_mod, "is_available", None) if cuda_mod is not None else None
        if cuda_mod is not None and callable(is_avail_fn):
            try:
                if bool(is_avail_fn()):
                    empty_cache = getattr(cuda_mod, "empty_cache", None)
                    if callable(empty_cache):
                        empty_cache()
                        emptied_cache = True
                    ipc_collect = getattr(cuda_mod, "ipc_collect", None)
                    if callable(ipc_collect):
                        try:
                            ipc_collect()
                            ipc_collected = True
                        except Exception:
                            pass
            except Exception:
                pass
    return {
        "device": resolved_str,
        "gc_collected": int(collected),
        "cuda_cache_emptied": emptied_cache,
        "cuda_ipc_collected": ipc_collected,
    }


def record_cuda_stage(
    stage_name: str,
    *,
    before: CudaMemorySnapshot,
    after: CudaMemorySnapshot,
    elapsed_sec: float,
    input_meta: Mapping[str, Any] | None = None,
    degraded: bool = False,
    retried: bool = False,
    fallback_action: str | None = None,
    notes: str | None = None,
) -> dict[str, Any]:
    """Build a structured telemetry record for one CUDA-bearing pipeline stage."""
    delta_allocated = int(after.allocated_bytes) - int(before.allocated_bytes)
    peak_allocated = max(int(before.peak_allocated_bytes), int(after.peak_allocated_bytes))
    peak_reserved = max(int(before.peak_reserved_bytes), int(after.peak_reserved_bytes))
    return {
        "stage_name": str(stage_name),
        "elapsed_sec": round(float(elapsed_sec), 6),
        "before": before.to_dict(),
        "after": after.to_dict(),
        "delta_allocated_bytes": delta_allocated,
        "peak_allocated_bytes": peak_allocated,
        "peak_reserved_bytes": peak_reserved,
        "input_meta": dict(input_meta) if input_meta is not None else {},
        "degraded": bool(degraded),
        "retried": bool(retried),
        "fallback_action": fallback_action,
        "notes": notes,
    }


def register_gpu_workload_hook(fn: Callable[[str], None]) -> Callable[[], None]:
    """Call ``fn(kind)`` before any GPU workload starts; return an unregister function.

    Hooks run synchronously in the thread that starts the workload, so a hook
    that stops another GPU user (for example a model server) can wait for it
    to exit before the workload continues.
    """
    token = object()
    with _GPU_HOOKS_LOCK:
        _GPU_WORKLOAD_HOOKS.append((token, fn))

    def unregister() -> None:
        with _GPU_HOOKS_LOCK:
            _GPU_WORKLOAD_HOOKS[:] = [
                item for item in _GPU_WORKLOAD_HOOKS if item[0] is not token
            ]

    return unregister


def notify_gpu_workload_starting(kind: str) -> None:
    """Tell every registered hook that a GPU workload of ``kind`` is starting.

    A hook that raises is logged and skipped; the other hooks still run.
    """
    with _GPU_HOOKS_LOCK:
        hooks = [fn for _token, fn in _GPU_WORKLOAD_HOOKS]
    for fn in hooks:
        try:
            fn(str(kind))
        except Exception:
            logger.warning(
                "GPU workload hook failed for '%s'", kind, exc_info=True
            )


@contextmanager
def cuda_admission_slot(
    workload_kind: str,
    *,
    blocking: bool = True,
) -> Iterator[dict[str, Any]]:
    """Serialize or track GPU workload admission across Sync and AOI V3 in-process."""
    global _ACTIVE_CUDA_WORKLOAD
    # Notify before taking the lock: a model process that holds GPU memory must
    # be able to stop even while another workload owns the admission lock.
    notify_gpu_workload_starting(workload_kind)
    acquired = _CUDA_ADMISSION_LOCK.acquire(blocking=bool(blocking))
    if not acquired:
        active = _ACTIVE_CUDA_WORKLOAD or "unknown"
        raise HeadGazeError(
            ErrorCode.PACKAGE_CONFLICT,
            f"Another CUDA workload ('{active}') is currently active; cannot start '{workload_kind}'.",
            recoverable=True,
            message_params={
                "active_workload": active,
                "requested_workload": workload_kind,
                "reason_code": "CUDA_WORKLOAD_BUSY",
            },
        )
    previous = _ACTIVE_CUDA_WORKLOAD
    _ACTIVE_CUDA_WORKLOAD = str(workload_kind)
    try:
        yield {
            "workload_kind": str(workload_kind),
            "admitted_at_utc": _utc_now(),
        }
    finally:
        _ACTIVE_CUDA_WORKLOAD = previous
        _CUDA_ADMISSION_LOCK.release()


__all__ = [
    "CudaMemorySnapshot",
    "GIB",
    "MIB",
    "cuda_admission_slot",
    "format_bytes_gib",
    "format_bytes_mib",
    "is_cuda_oom",
    "notify_gpu_workload_starting",
    "probe_cuda_memory",
    "record_cuda_stage",
    "register_gpu_workload_hook",
    "release_cuda_temporaries",
]
