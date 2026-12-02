"""Read-only detection of NVIDIA GPUs, with or without a working driver.

``nvidia-smi`` ships with the NVIDIA driver, so it cannot tell "no NVIDIA GPU"
apart from "NVIDIA GPU without a driver".  On Windows the second case is found
through the Plug and Play list of devices that are connected right now.

Nothing here imports torch, and nothing here raises.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

_SMI_TIMEOUT_S = 5.0
_CM_GETIDLIST_FILTER_ENUMERATOR = 0x00000001
_CM_GETIDLIST_FILTER_PRESENT = 0x00000100
_CR_SUCCESS = 0
_NVIDIA_VENDOR = "VEN_10DE"
# PCI base class 03 = display controller (VGA, XGA or 3D). NVIDIA audio and USB
# functions share the vendor id but use other classes.
_DISPLAY_CLASS = "CC_03"


@dataclass(frozen=True)
class NvidiaGpuInfo:
    """What could be read about this computer's NVIDIA GPUs.

    * ``present`` - an NVIDIA GPU is connected (with or without a driver).
    * ``driver`` - driver version, empty when no working driver was found.
    * ``compute_capability`` - the highest value reported, ``None`` when unknown.
      Drivers that are too old do not report it.
    """

    present: bool
    name: str = ""
    driver: str = ""
    compute_capability: tuple[int, int] | None = None


def parse_driver_major(driver: str) -> int | None:
    """Return the major driver version (``"610.88"`` -> ``610``) or ``None``."""
    match = re.match(r"\s*(\d+)", str(driver or ""))
    return int(match.group(1)) if match else None


def parse_compute_capability(value: str) -> tuple[int, int] | None:
    """Return ``"8.6"`` as ``(8, 6)``, or ``None`` when it is not a version."""
    match = re.fullmatch(r"\s*(\d+)\.(\d+)\s*", str(value or ""))
    return (int(match.group(1)), int(match.group(2))) if match else None


def _smi_executable() -> str | None:
    found = shutil.which("nvidia-smi")
    if found or sys.platform != "win32":
        return found
    candidates = (
        Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "nvidia-smi.exe",
        Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
        / "NVIDIA Corporation"
        / "NVSMI"
        / "nvidia-smi.exe",
    )
    return next((str(path) for path in candidates if path.is_file()), None)


def _query_smi(executable: str, fields: str) -> list[list[str]] | None:
    """Return one list of values per GPU; ``None`` when nvidia-smi cannot run.

    The list is empty when nvidia-smi ran but rejected the query.
    """
    extra: dict[str, int] = {}
    if sys.platform == "win32":
        extra["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.run(
            [executable, f"--query-gpu={fields}", "--format=csv,noheader"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_SMI_TIMEOUT_S,
            check=False,
            stdin=subprocess.DEVNULL,
            **extra,
        )
    except (OSError, subprocess.SubprocessError, ValueError) as error:
        logger.warning("nvidia-smi could not run: %s", type(error).__name__)
        return None
    if proc.returncode != 0:
        logger.warning("nvidia-smi exited with code %s", proc.returncode)
        return []
    expected = fields.count(",") + 1
    rows = [
        [part.strip() for part in line.split(",")]
        for line in proc.stdout.splitlines()
        if line.strip()
    ]
    return [row for row in rows if len(row) == expected and parse_driver_major(row[0]) is not None]


def _query_driver() -> NvidiaGpuInfo | None:
    executable = _smi_executable()
    if executable is None:
        return None
    rows = _query_smi(executable, "driver_version,compute_cap,name")
    if rows:
        # CUDA lists the fastest GPU first, so judge by the most capable one.
        best = max(rows, key=lambda row: parse_compute_capability(row[1]) or (0, 0))
        return NvidiaGpuInfo(
            present=True,
            name=best[2],
            driver=best[0],
            compute_capability=parse_compute_capability(best[1]),
        )
    if rows is None:
        return None
    # Old drivers reject the compute_cap field and fail the whole query.
    rows = _query_smi(executable, "driver_version,name")
    if rows:
        return NvidiaGpuInfo(present=True, name=rows[0][1], driver=rows[0][0])
    return None


def _present_pci_device_ids() -> list[str]:
    """Return instance IDs of the PCI devices that are connected right now."""
    import ctypes

    cfgmgr = ctypes.WinDLL("cfgmgr32")
    flags = _CM_GETIDLIST_FILTER_ENUMERATOR | _CM_GETIDLIST_FILTER_PRESENT
    length = ctypes.c_ulong(0)
    if (
        cfgmgr.CM_Get_Device_ID_List_SizeW(
            ctypes.byref(length), ctypes.c_wchar_p("PCI"), ctypes.c_ulong(flags)
        )
        != _CR_SUCCESS
        or length.value == 0
    ):
        return []
    buffer = ctypes.create_unicode_buffer(length.value)
    if (
        cfgmgr.CM_Get_Device_ID_ListW(
            ctypes.c_wchar_p("PCI"), buffer, length, ctypes.c_ulong(flags)
        )
        != _CR_SUCCESS
    ):
        return []
    return [item for item in buffer[: length.value].split("\0") if item]


def _pci_device_ids_and_name(instance_id: str) -> tuple[list[str], str]:
    """Return a PCI device's hardware/compatible IDs and its display name."""
    import winreg

    ids: list[str] = []
    name = ""
    path = rf"SYSTEM\CurrentControlSet\Enum\{instance_id}"
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path) as key:
        for value_name in ("HardwareID", "CompatibleIDs"):
            try:
                value, _kind = winreg.QueryValueEx(key, value_name)
            except OSError:
                continue
            ids.extend(value if isinstance(value, (list, tuple)) else [str(value)])
        try:
            raw, _kind = winreg.QueryValueEx(key, "DeviceDesc")
            # "@oem1.inf,%id%;NVIDIA GeForce ..." keeps the text after the last ";".
            name = str(raw).rsplit(";", 1)[-1].strip()
        except OSError:
            pass
    return [str(item).upper() for item in ids], name


def _find_connected_nvidia_gpu() -> NvidiaGpuInfo | None:
    """Find an NVIDIA display device through Windows, without its driver."""
    if sys.platform != "win32":
        return None
    try:
        instance_ids = _present_pci_device_ids()
    except Exception as error:
        logger.warning("Could not list PCI devices: %s", type(error).__name__)
        return None
    for instance_id in instance_ids:
        if _NVIDIA_VENDOR not in instance_id.upper():
            continue
        try:
            ids, name = _pci_device_ids_and_name(instance_id)
        except Exception:
            continue
        if any(_DISPLAY_CLASS in item for item in ids):
            # Without the driver Windows only knows a generic adapter name.
            return NvidiaGpuInfo(present=True, name=name if "NVIDIA" in name.upper() else "")
    return None


def detect_nvidia_gpu() -> NvidiaGpuInfo:
    """Detect the NVIDIA GPU and driver of this computer.  Never raises."""
    return _query_driver() or _find_connected_nvidia_gpu() or NvidiaGpuInfo(present=False)
