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


def _query_windows_memory() -> tuple[str | None, str | None]:
    """Return (total, free) human strings via GlobalMemoryStatusEx."""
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
    total = f"{statex.ullTotalPhys / gib:.2f} GiB"
    free = f"{statex.ullAvailPhys / gib:.2f} GiB"
    return total, free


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


def _probe_torch() -> tuple[str, str, str]:
    """Return (value, status, detail) for the torch runtime in THIS env."""
    try:
        import torch  # noqa: PLC0415 - lazy: only the hardware page pays this
    except Exception as error:  # ImportError or broken install
        return "未安装", "unavailable", str(error)
    try:
        version = str(torch.__version__)
        cuda_available = bool(torch.cuda.is_available())
        if cuda_available:
            device_name = torch.cuda.get_device_name(0)
            return f"{version}（CUDA 可用 · {device_name}）", "ok", ""
        return (
            f"{version}（CUDA 不可用：本环境无法访问 CUDA 设备）",
            "unavailable",
            "处理管线将按其各自的 CPU/降级语义运行",
        )
    except Exception as error:
        return "已安装但探测失败", "error", str(error)


def probe_hardware() -> HardwareSnapshot:
    """Collect the full read-only snapshot.  Never raises."""
    notes: list[str] = []

    cpu = ProbeItem(
        label="CPU",
        value=platform.processor() or platform.machine() or "未知",
    )
    ram_total_value, ram_free_value = _query_windows_memory()
    ram_total = ProbeItem(
        label="系统内存（总量）",
        value=ram_total_value or "未知",
        status="ok" if ram_total_value else "unavailable",
    )
    ram_free = ProbeItem(
        label="系统内存（当前可用）",
        value=ram_free_value or "未知",
        status="ok" if ram_free_value else "unavailable",
        detail="动态快照",
    )

    gpu_name, driver, total_mib, free_mib = _query_nvidia_smi()
    if gpu_name:
        gpu = ProbeItem(label="GPU", value=gpu_name)
        gpu_driver = ProbeItem(label="GPU 驱动", value=driver or "未知")
        gpu_memory = ProbeItem(
            label="显存（总量 / 当前空闲）",
            value=f"{total_mib} MiB / {free_mib} MiB",
            detail="动态快照 · nvidia-smi",
        )
    else:
        gpu = ProbeItem(
            label="GPU",
            value="未检测到 NVIDIA GPU（nvidia-smi 不可用）",
            status="unavailable",
        )
        gpu_driver = ProbeItem(label="GPU 驱动", value="—", status="unavailable")
        gpu_memory = ProbeItem(
            label="显存（总量 / 当前空闲）",
            value="—",
            status="unavailable",
        )

    torch_value, torch_status, torch_detail = _probe_torch()
    torch_item = ProbeItem(
        label="Python 环境 · PyTorch",
        value=torch_value,
        status=torch_status,
        detail=torch_detail,
    )
    if "CUDA 可用" in torch_value:
        cuda_runtime = ProbeItem(
            label="CUDA 运行时",
            value="可用（本应用环境）",
            detail="以 torch.cuda 实际探测为准",
        )
    elif torch_status == "ok":
        cuda_runtime = ProbeItem(
            label="CUDA 运行时",
            value="不可用（本应用环境）",
            status="unavailable",
            detail="GPU 硬件存在不代表本环境的 CUDA 可用",
        )
        notes.append("系统识别到 NVIDIA GPU，但本应用环境无法使用 CUDA。")
    else:
        cuda_runtime = ProbeItem(
            label="CUDA 运行时",
            value="未知（PyTorch 不可用）",
            status="unavailable",
        )

    ffmpeg_exe = shutil.which("ffmpeg")
    ffmpeg_item = ProbeItem(
        label="FFmpeg",
        value=ffmpeg_exe or "未在 PATH 中找到 ffmpeg",
        status="ok" if ffmpeg_exe else "unavailable",
    )

    notes.append("显存分档阈值来自共享 CUDA 内存策略，属经验值，尚需校准。")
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
    return HardwareSnapshot(
        **items,
        probed_at_utc=probed_at if isinstance(probed_at, str) else "未知时间",
        source_notes=tuple(note for note in notes if isinstance(note, str))
        if isinstance(notes, list)
        else (),
    )
