"""Read-only hardware and runtime-capability probing (settings batch C).

Plan step 6 boundaries honoured here:
- strictly read-only: no model weights are loaded, no inference is started;
- every probe carries its own status, so a missing tool, missing torch, or a
  CUDA-less environment is reported as that state — never as "0" or "Ready";
- dynamic values (free VRAM, free RAM) are labelled as snapshots and are
  never hard-coded as defaults;
- system hardware ("what the machine has") and application capability
  ("what this Python environment can run") are reported separately.

The VRAM tier thresholds are imported from the shared CUDA memory policy —
the settings UI never keeps a second copy of those constants (plan step 7).
The editable VRAM-budget control is deliberately absent until the consumer
integration and a real 4 GB validation exist (plan step 7 gate).
"""

from __future__ import annotations

import ctypes
import json
import os
import platform
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

from headgaze_v01.api.runtime import detect_nvidia_gpu, probe_compute_runtime_isolated
from PySide6.QtCore import QCoreApplication


@dataclass(frozen=True)
class ProbeItem:
    """One probed fact with an explicit availability status."""

    label: str
    value: str
    status: str = "ok"  # ok | unavailable | error
    detail: str = ""


@dataclass(frozen=True)
class HardwareSnapshot:
    """Complete read-only snapshot rendered by the settings hardware page."""

    cpu: ProbeItem
    ram_total: ProbeItem
    ram_free: ProbeItem
    gpu: ProbeItem
    gpu_driver: ProbeItem
    gpu_memory: ProbeItem
    torch: ProbeItem
    cuda_runtime: ProbeItem
    ffmpeg: ProbeItem
    probed_at_utc: str
    source_notes: tuple[str, ...] = field(default_factory=tuple)
    cpu_logical_cores: int | None = None
    ram_total_gib: float | None = None
    ram_free_gib: float | None = None
    gpu_vram_total_mib: int | None = None
    gpu_vram_free_mib: int | None = None
    cuda_available: bool = False
    cuda_compute_capability: tuple[int, int] | None = None

    def summary_lines(self) -> tuple[str, ...]:
        """Human-readable diagnostic summary (no personal paths)."""
        lines = [
            "HMET hardware/capability summary",
            f"probed_at_utc: {self.probed_at_utc}",
            f"cpu: {self.cpu.value}",
            f"ram_total: {self.ram_total.value}",
            f"ram_free: {self.ram_free.value} (dynamic snapshot)",
            f"gpu: {self.gpu.value} [{self.gpu.status}]",
            f"gpu_driver: {self.gpu_driver.value}",
            f"gpu_memory: {self.gpu_memory.value} (dynamic snapshot)",
            f"torch: {self.torch.value} [{self.torch.status}]",
            f"cuda_runtime: {self.cuda_runtime.value} [{self.cuda_runtime.status}]",
            f"ffmpeg: {self.ffmpeg.value} [{self.ffmpeg.status}]",
        ]
        lines.extend(f"note: {note}" for note in self.source_notes)
        return tuple(lines)


def _utc_now() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def _query_windows_memory_gib() -> tuple[float | None, float | None]:
    """Return (total_gib, free_gib) via GlobalMemoryStatusEx."""
    if not sys.platform.startswith("win"):
        return None, None

    class MEMORYSTATUSEX(ctypes.Structure):
        _fields_ = [
            ("dwLength", ctypes.c_ulong),
            ("dwMemoryLoad", ctypes.c_ulong),
            ("ullTotalPhys", ctypes.c_ulonglong),
            ("ullAvailPhys", ctypes.c_ulonglong),
            ("ullTotalPageFile", ctypes.c_ulonglong),
            ("ullAvailPageFile", ctypes.c_ulonglong),
            ("ullTotalVirtual", ctypes.c_ulonglong),
            ("ullAvailVirtual", ctypes.c_ulonglong),
            ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
        ]

    statex = MEMORYSTATUSEX()
    statex.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
    try:
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(statex)):
            return None, None
    except Exception:
        return None, None
    gib = 1024.0**3
    return float(statex.ullTotalPhys / gib), float(statex.ullAvailPhys / gib)


def _query_windows_memory() -> tuple[str | None, str | None]:
    """Return (total, free) human strings via GlobalMemoryStatusEx."""
    total_gib, free_gib = _query_windows_memory_gib()
    if total_gib is None or free_gib is None:
        return None, None
    return f"{total_gib:.2f} GiB", f"{free_gib:.2f} GiB"


def _query_nvidia_smi() -> tuple[str | None, str | None, str | None, str | None]:
    """Return (gpu_name, driver, total_vram_mib, free_vram_mib) or Nones."""
    exe = shutil.which("nvidia-smi")
    if not exe:
        # Common Windows install location when PATH lacks it.
        candidate = r"C:\Windows\System32\nvidia-smi.exe"
        from pathlib import Path

        if Path(candidate).is_file():
            exe = candidate
        else:
            return None, None, None, None
    try:
        completed = subprocess.run(
            [
                exe,
                "--query-gpu=name,driver_version,memory.total,memory.free",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=6,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired):
        return None, None, None, None
    if completed.returncode != 0 or not completed.stdout.strip():
        return None, None, None, None
    first = completed.stdout.strip().splitlines()[0]
    parts = [part.strip() for part in first.split(",")]
    if len(parts) < 4:
        return None, None, None, None
    name, driver, total_mib, free_mib = parts[:4]
    return name, driver, total_mib, free_mib


def _format_torch_probe(info: object) -> tuple[str, str, str]:
    """Return (value, status, detail) for the given ComputeRuntimeInfo."""
    if not getattr(info, "installed", False):
        return QCoreApplication.translate("ProbeItem", "Not installed"), "unavailable", str(getattr(info, "error", "") or "")
    if getattr(info, "probe_failed", False):
        return QCoreApplication.translate("ProbeItem", "Installed, but the probe failed"), "error", str(getattr(info, "error", "") or "")
    version = str(getattr(info, "version", "") or "")
    if getattr(info, "cuda_available", False):
        device_name = str(getattr(info, "device_name", "") or "")
        return QCoreApplication.translate("ProbeItem", "{version} (CUDA available · {device_name})").format(version=version, device_name=device_name), "ok", ""
    return (
        QCoreApplication.translate("ProbeItem", "{version} (CUDA unavailable: this environment cannot access a CUDA device)").format(version=version),
        "unavailable",
        str(getattr(info, "error", "") or "")
        or QCoreApplication.translate("ProbeItem", "Processing pipelines run with their own CPU/fallback behaviour"),
    )


def _probe_torch() -> tuple[str, str, str]:
    """Return (value, status, detail) for the torch runtime in THIS env."""
    return _format_torch_probe(probe_compute_runtime_isolated())


def _parse_int_or_none(raw: str | None) -> int | None:
    if not raw:
        return None
    digits = "".join(ch for ch in str(raw) if ch.isdigit())
    return int(digits) if digits else None


def probe_hardware() -> HardwareSnapshot:
    """Collect the full read-only snapshot.  Never raises."""
    notes: list[str] = []

    cpu_cores = os.cpu_count()
    cpu = ProbeItem(
        label="CPU",
        value=platform.processor() or platform.machine() or QCoreApplication.translate("ProbeItem", "Unknown"),
    )
    ram_total_gib, ram_free_gib = _query_windows_memory_gib()
    ram_total_value = f"{ram_total_gib:.2f} GiB" if ram_total_gib is not None else None
    ram_free_value = f"{ram_free_gib:.2f} GiB" if ram_free_gib is not None else None
    ram_total = ProbeItem(
        label=QCoreApplication.translate("ProbeItem", "System memory (total)"),
        value=ram_total_value or QCoreApplication.translate("ProbeItem", "Unknown"),
        status="ok" if ram_total_value else "unavailable",
    )
    ram_free = ProbeItem(
        label=QCoreApplication.translate("ProbeItem", "System memory (free now)"),
        value=ram_free_value or QCoreApplication.translate("ProbeItem", "Unknown"),
        status="ok" if ram_free_value else "unavailable",
        detail=QCoreApplication.translate("ProbeItem", "Dynamic snapshot"),
    )

    gpu_name, driver, total_mib, free_mib = _query_nvidia_smi()
    gpu_vram_total_mib = _parse_int_or_none(total_mib)
    gpu_vram_free_mib = _parse_int_or_none(free_mib)

    runtime_info = probe_compute_runtime_isolated()
    cuda_available = bool(
        runtime_info.installed and not runtime_info.probe_failed and runtime_info.cuda_available
    )
    cuda_cap = getattr(runtime_info, "cuda_capability", None)
    if gpu_vram_total_mib is None and getattr(runtime_info, "vram_total_mib", None) is not None:
        gpu_vram_total_mib = int(runtime_info.vram_total_mib)

    if gpu_name:
        gpu = ProbeItem(label="GPU", value=gpu_name)
        gpu_driver = ProbeItem(label=QCoreApplication.translate("ProbeItem", "GPU driver"), value=driver or QCoreApplication.translate("ProbeItem", "Unknown"))
        gpu_memory = ProbeItem(
            label=QCoreApplication.translate("ProbeItem", "VRAM (total / free now)"),
            value=f"{total_mib} MiB / {free_mib} MiB",
            detail=QCoreApplication.translate("ProbeItem", "Dynamic snapshot · nvidia-smi"),
        )
    else:
        # nvidia-smi comes with the driver, so ask Windows before saying "no GPU".
        connected = detect_nvidia_gpu()
        if connected.present:
            no_driver = QCoreApplication.translate(
                "ProbeItem", "{name} (driver missing or not working)"
            ).format(name=connected.name or "NVIDIA GPU")
        else:
            no_driver = QCoreApplication.translate("ProbeItem", "No NVIDIA GPU detected")
        gpu = ProbeItem(
            label="GPU",
            value=no_driver,
            status="unavailable",
        )
        gpu_driver = ProbeItem(label=QCoreApplication.translate("ProbeItem", "GPU driver"), value="—", status="unavailable")
        gpu_memory = ProbeItem(
            label=QCoreApplication.translate("ProbeItem", "VRAM (total / free now)"),
            value="—",
            status="unavailable",
        )

    torch_value, torch_status, torch_detail = _format_torch_probe(runtime_info)
    torch_item = ProbeItem(
        label=QCoreApplication.translate("ProbeItem", "Python environment · PyTorch"),
        value=torch_value,
        status=torch_status,
        detail=torch_detail,
    )
    if cuda_available:
        cuda_runtime = ProbeItem(
            label=QCoreApplication.translate("ProbeItem", "CUDA runtime"),
            value=QCoreApplication.translate("ProbeItem", "Available (this app environment)"),
            detail=QCoreApplication.translate("ProbeItem", "Based on the actual torch.cuda probe"),
        )
    elif runtime_info.installed and not runtime_info.probe_failed:
        cuda_runtime = ProbeItem(
            label=QCoreApplication.translate("ProbeItem", "CUDA runtime"),
            value=QCoreApplication.translate("ProbeItem", "Unavailable (this app environment)"),
            status="unavailable",
            detail=QCoreApplication.translate("ProbeItem", "A GPU in the machine does not mean CUDA is usable in this environment"),
        )
        if gpu_name:
            notes.append(QCoreApplication.translate("ProbeItem", "The system has an NVIDIA GPU, but this app environment cannot use CUDA."))
    else:
        cuda_runtime = ProbeItem(
            label=QCoreApplication.translate("ProbeItem", "CUDA runtime"),
            value=QCoreApplication.translate("ProbeItem", "Unknown (PyTorch unavailable)"),
            status="unavailable",
        )

    ffmpeg_exe = shutil.which("ffmpeg")
    ffmpeg_item = ProbeItem(
        label="FFmpeg",
        value=ffmpeg_exe or QCoreApplication.translate("ProbeItem", "ffmpeg not found in PATH"),
        status="ok" if ffmpeg_exe else "unavailable",
    )

    notes.append(QCoreApplication.translate("ProbeItem", "VRAM tier thresholds come from the shared CUDA memory policy; they are empirical values pending calibration."))
    return HardwareSnapshot(
        cpu=cpu,
        ram_total=ram_total,
        ram_free=ram_free,
        gpu=gpu,
        gpu_driver=gpu_driver,
        gpu_memory=gpu_memory,
        torch=torch_item,
        cuda_runtime=cuda_runtime,
        ffmpeg=ffmpeg_item,
        probed_at_utc=_utc_now(),
        source_notes=tuple(notes),
        cpu_logical_cores=int(cpu_cores) if cpu_cores else None,
        ram_total_gib=round(ram_total_gib, 3) if ram_total_gib is not None else None,
        ram_free_gib=round(ram_free_gib, 3) if ram_free_gib is not None else None,
        gpu_vram_total_mib=gpu_vram_total_mib,
        gpu_vram_free_mib=gpu_vram_free_mib,
        cuda_available=cuda_available,
        cuda_compute_capability=cuda_cap,
    )


# ---------------------------------------------------------------------------
# Runtime-folder cache: the first successful probe persists the snapshot so
# later launches can display it immediately (annotated as cached) without
# paying the probe cost again.  A corrupted or partial file degrades to "no
# cache" — it is never shown as a fresh result.
# ---------------------------------------------------------------------------

_SNAPSHOT_ITEM_FIELDS = (
    "cpu",
    "ram_total",
    "ram_free",
    "gpu",
    "gpu_driver",
    "gpu_memory",
    "torch",
    "cuda_runtime",
    "ffmpeg",
)


def hardware_cache_path(workspace_root: Path) -> Path:
    """Return the hardware snapshot path for the current workspace.

    Source development routes the repository's default workspace cache to its
    managed TMP cache. Explicit workspaces and frozen applications keep the
    established workspace-local runtime path.
    """
    workspace = Path(workspace_root)
    development_root = os.environ.get("HMET_WORKSPACE_ROOT", "").strip()
    development_cache = os.environ.get("HMET_HARDWARE_CACHE_FILE", "").strip()
    if development_root and development_cache and not getattr(sys, "frozen", False):
        if workspace.resolve() == Path(development_root).resolve():
            return Path(development_cache).resolve()
    return workspace / "runtime" / "hardware_snapshot.json"


def _item_to_dict(item: ProbeItem) -> dict:
    return {"label": item.label, "value": item.value, "status": item.status, "detail": item.detail}


def _item_from_dict(payload: object) -> ProbeItem | None:
    if not isinstance(payload, dict):
        return None
    label = payload.get("label")
    value = payload.get("value")
    if not isinstance(label, str) or not isinstance(value, str):
        return None
    status = payload.get("status")
    detail = payload.get("detail")
    return ProbeItem(
        label=label,
        value=value,
        status=status if isinstance(status, str) else "ok",
        detail=detail if isinstance(detail, str) else "",
    )


def save_hardware_snapshot_cache(path: Path, snapshot: HardwareSnapshot) -> bool:
    """Persist ``snapshot`` atomically; return whether the write succeeded."""
    payload = {
        "schema": 1,
        "probed_at_utc": snapshot.probed_at_utc,
        "source_notes": list(snapshot.source_notes),
        "items": {name: _item_to_dict(getattr(snapshot, name)) for name in _SNAPSHOT_ITEM_FIELDS},
        "metrics": {
            "cpu_logical_cores": snapshot.cpu_logical_cores,
            "ram_total_gib": snapshot.ram_total_gib,
            "ram_free_gib": snapshot.ram_free_gib,
            "gpu_vram_total_mib": snapshot.gpu_vram_total_mib,
            "gpu_vram_free_mib": snapshot.gpu_vram_free_mib,
            "cuda_available": bool(snapshot.cuda_available),
            "cuda_compute_capability": (
                list(snapshot.cuda_compute_capability)
                if snapshot.cuda_compute_capability is not None
                else None
            ),
        },
    }
    target = Path(path)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_suffix(target.suffix + ".tmp")
        temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temporary, target)
        return True
    except OSError:
        return False


def _optional_int(value: object) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _optional_float(value: object) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _optional_capability(value: object) -> tuple[int, int] | None:
    if not isinstance(value, (list, tuple)) or len(value) < 2:
        return None
    try:
        return (int(value[0]), int(value[1]))
    except (TypeError, ValueError):
        return None


def load_hardware_snapshot_cache(path: Path) -> HardwareSnapshot | None:
    """Return the cached snapshot, or ``None`` when absent/invalid."""
    target = Path(path)
    if not target.is_file():
        return None
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(payload, dict) or payload.get("schema") != 1:
        return None
    items_payload = payload.get("items")
    if not isinstance(items_payload, dict):
        return None
    items = {}
    for name in _SNAPSHOT_ITEM_FIELDS:
        item = _item_from_dict(items_payload.get(name))
        if item is None:
            return None
        items[name] = item
    probed_at = payload.get("probed_at_utc")
    notes = payload.get("source_notes")
    metrics = payload.get("metrics") if isinstance(payload.get("metrics"), dict) else {}
    return HardwareSnapshot(
        **items,
        probed_at_utc=probed_at if isinstance(probed_at, str) else QCoreApplication.translate("ProbeItem", "Unknown time"),
        source_notes=tuple(note for note in notes if isinstance(note, str))
        if isinstance(notes, list)
        else (),
        cpu_logical_cores=_optional_int(metrics.get("cpu_logical_cores")),
        ram_total_gib=_optional_float(metrics.get("ram_total_gib")),
        ram_free_gib=_optional_float(metrics.get("ram_free_gib")),
        gpu_vram_total_mib=_optional_int(metrics.get("gpu_vram_total_mib")),
        gpu_vram_free_mib=_optional_int(metrics.get("gpu_vram_free_mib")),
        cuda_available=bool(metrics.get("cuda_available", False)),
        cuda_compute_capability=_optional_capability(metrics.get("cuda_compute_capability")),
    )
