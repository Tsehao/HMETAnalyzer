"""Low-level helpers shared by the gaze-transfer pipeline modules."""

from __future__ import annotations

import math
import os
import time
from datetime import (
    datetime,
    timezone,
)
from pathlib import Path
from threading import (
    current_thread,
    get_ident,
)
from typing import (
    Any,
    Callable,
    Iterable,
    Optional,
)
import numpy as np
import pandas as pd
import torch

from headgaze_v01.application.gaze_transfer.models import (
    Config,
    PipelineCancelled,
)


def raise_if_cancelled(config: Config, stage: str) -> None:
    """Stop at a safe pipeline boundary without changing CLI behaviour."""
    callback = config.cancellation_callback
    if callback is not None and callback():
        raise PipelineCancelled(f"Gaze transfer cancelled during {stage}.")


def report_progress(config: Config, stage: str, percent: float, message: str) -> None:
    """Forward optional pipeline progress without affecting CLI execution."""
    callback = config.progress_callback
    if callback is None:
        return
    try:
        callback(stage, max(0.0, min(100.0, float(percent))), message)
    except Exception:
        # Progress is observational; a UI callback must never change the
        # numerical pipeline result or the standalone script's behavior.
        pass


def _record_execution_timing(
    run_stats: dict[str, Any],
    stage: str,
    started_at: float,
    *,
    fixation_id: int | None = None,
    event_kind: str = "stage",
    details: dict[str, Any] | None = None,
) -> None:
    """Record wall-clock time and execution context without changing results."""
    elapsed_seconds = max(0.0, time.perf_counter() - started_at)
    row: dict[str, Any] = {
        "fixation_id": fixation_id,
        "stage": stage,
        "event_kind": event_kind,
        "elapsed_seconds": round(elapsed_seconds, 6),
        "process_id": os.getpid(),
        "thread_id": get_ident(),
        "thread_name": current_thread().name,
    }
    if details:
        row.update(details)
    run_stats.setdefault("execution_timing_events", []).append(row)


def _record_execution_duration(
    run_stats: dict[str, Any],
    stage: str,
    elapsed_seconds: float,
    *,
    fixation_id: int | None = None,
    event_kind: str = "substage",
    details: dict[str, Any] | None = None,
) -> None:
    """Record a pre-measured duration (for example, a CUDA event interval)."""
    row: dict[str, Any] = {
        "fixation_id": fixation_id,
        "stage": stage,
        "event_kind": event_kind,
        "elapsed_seconds": round(max(0.0, float(elapsed_seconds)), 6),
        "process_id": os.getpid(),
        "thread_id": get_ident(),
        "thread_name": current_thread().name,
    }
    if details:
        row.update(details)
    run_stats.setdefault("execution_timing_events", []).append(row)


def _capture_run_resource_metrics(
    run_stats: dict[str, Any],
    device: str,
    run_started_at: float,
) -> None:
    """Capture coarse whole-run wall time and optional CUDA peak memory."""
    run_stats["run_wall_seconds"] = round(max(0.0, time.perf_counter() - run_started_at), 6)
    if not str(device).startswith("cuda") or not torch.cuda.is_available():
        return
    try:
        # Synchronize once at the reporting boundary; per-op synchronization
        # would distort the pipeline timing.
        torch.cuda.synchronize(device)
        run_stats["gpu_peak_allocated_bytes"] = int(torch.cuda.max_memory_allocated(device))
        run_stats["gpu_peak_reserved_bytes"] = int(torch.cuda.max_memory_reserved(device))
    except Exception as exc:
        run_stats["gpu_peak_memory_error"] = f"{type(exc).__name__}: {exc}"


def _timed_call(
    run_stats: dict[str, Any],
    stage: str,
    callback: Callable[..., Any],
    *args: Any,
    _fixation_id: int | None = None,
    _event_kind: str = "stage",
    _timing_details: dict[str, Any] | None = None,
    **kwargs: Any,
) -> Any:
    """Time a call while preserving its return value and exception behavior."""
    started_at = time.perf_counter()
    try:
        return callback(*args, **kwargs)
    finally:
        _record_execution_timing(
            run_stats,
            stage,
            started_at,
            fixation_id=_fixation_id,
            event_kind=_event_kind,
            details=_timing_details,
        )


# ---------------------------------------------------------------------------
# Input and coordinate preparation
# ---------------------------------------------------------------------------


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def as_numpy(value: Any) -> np.ndarray:
    if isinstance(value, np.ndarray):
        return value
    if torch.is_tensor(value):
        return value.detach().cpu().numpy()
    return np.asarray(value)


def empty_cache(device: str) -> None:
    try:
        if str(device).startswith("cuda") and torch.cuda.is_available():
            torch.cuda.empty_cache()
        elif device == "mps" and hasattr(torch, "mps"):
            torch.mps.empty_cache()
    except Exception:
        pass


def parse_bool_series(series: pd.Series) -> pd.Series:
    return series.astype(str).str.strip().str.lower().isin({"1", "true", "yes", "y", "valid"})


def find_file(input_dir: Path, names: Iterable[str]) -> Path:
    for name in names:
        path = input_dir / name
        if path.is_file():
            return path
    raise FileNotFoundError(f"None of the expected files exist in {input_dir}: {list(names)}")


def safe_float(value: Any) -> float:
    try:
        value = float(value)
        return value if math.isfinite(value) else float("nan")
    except (TypeError, ValueError):
        return float("nan")


def _finite_or_none(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


# ---------------------------------------------------------------------------
# Fixation-centric V2 Phase 2 helpers
# ---------------------------------------------------------------------------


def _inside_frame_xy(xy: np.ndarray, frame_size: tuple[int, int]) -> bool:
    """Return whether one action-camera point is finite and inside bounds."""
    point = np.asarray(xy, dtype=np.float64).reshape(-1)
    if point.size != 2 or not np.isfinite(point).all():
        return False
    width, height = [float(value) for value in frame_size]
    return bool(0.0 <= point[0] < width and 0.0 <= point[1] < height)


def _bump_stat(run_stats: dict[str, Any], key: str, amount: int = 1) -> None:
    """Increment an integer run-level counter, creating it on first use."""
    run_stats[key] = int(run_stats.get(key, 0)) + int(amount)
