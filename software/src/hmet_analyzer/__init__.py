"""HMET Analyzer application package."""

from __future__ import annotations

import ctypes
import os
import sys


def _preload_windows_system_icu() -> None:
    """Load Windows system ICU before conda-forge ICU breaks PySide6 Qt6Core.dll."""
    if sys.platform != "win32":
        return
    system_root = os.environ.get("SystemRoot") or r"C:\Windows"
    system32 = os.path.join(system_root, "System32")
    for dll_name in ("icuuc.dll", "icuin.dll"):
        dll_path = os.path.join(system32, dll_name)
        if os.path.isfile(dll_path):
            try:
                ctypes.WinDLL(dll_path)
            except OSError:
                pass


_preload_windows_system_icu()

from hmet_analyzer.version import APP_RELEASE_CHANNEL, APP_VERSION, __version__

__all__ = [
    "APP_RELEASE_CHANNEL",
    "APP_VERSION",
    "__version__",
]
