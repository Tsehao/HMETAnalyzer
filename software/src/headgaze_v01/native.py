"""Optional Rust kernels (``hmet_native``) with automatic Python fallback.

Every kernel in ``hmet_native`` has a NumPy reference implementation at its
call site. Call sites use :func:`run` with both paths; the native path is used
only when the extension imported cleanly, ``HMET_NATIVE`` is not ``0`` and the
kernel has not failed earlier in this process. Any failure (missing module,
missing kernel, wrong dtype, Rust panic) falls back to Python and is logged
once per kernel, so a broken ``.pyd`` can never break an analysis.

Environment:
    HMET_NATIVE=0   force the Python implementations (read at first use).
"""

from __future__ import annotations

import logging
import os
import threading
from typing import Any, Callable, Optional, TypeVar

logger = logging.getLogger(__name__)

T = TypeVar("T")

_UNSET: Any = object()
_lock = threading.Lock()
_module: Any = _UNSET
_forced_off: Optional[bool] = None
_failed_kernels: set[str] = set()


def _env_disabled() -> bool:
    return os.environ.get("HMET_NATIVE", "").strip().lower() in {"0", "false", "off", "no"}


def _load() -> Any:
    """Import ``hmet_native`` once; return the module or ``None``."""
    global _module
    if _module is not _UNSET:
        return _module
    with _lock:
        if _module is not _UNSET:
            return _module
        if _env_disabled():
            logger.info("native.disabled reason=HMET_NATIVE=0; using Python kernels")
            _module = None
            return None
        try:
            import hmet_native  # type: ignore[import-not-found]
        except Exception as exc:  # ImportError, DLL load failure, ABI mismatch ...
            logger.info(
                "native.load_failed error=%s: %s; using Python kernels",
                type(exc).__name__,
                exc,
            )
            _module = None
            return None
        logger.info("native.loaded version=%s", getattr(hmet_native, "version", lambda: "?")())
        _module = hmet_native
        return _module


def set_enabled(enabled: Optional[bool]) -> None:
    """Force native kernels on/off for this process (``None`` = default).

    Used by tests to run the same assertions on both paths.
    """
    global _forced_off
    _forced_off = None if enabled is None else not enabled
    _failed_kernels.clear()


def available() -> bool:
    """True when the extension imported and is not switched off."""
    if _forced_off:
        return False
    return _load() is not None


def version() -> Optional[str]:
    module = _load()
    return None if module is None else str(module.version())


def kernel(name: str) -> Optional[Callable[..., Any]]:
    """Return the native kernel ``name`` or ``None`` when it must not be used."""
    if _forced_off or name in _failed_kernels:
        return None
    module = _load()
    if module is None:
        return None
    return getattr(module, name, None)


def run(name: str, args: tuple, fallback: Callable[[], T]) -> T:
    """Call native kernel ``name(*args)``; on any failure use ``fallback()``.

    A failing kernel is disabled for the rest of the process and the failure
    is logged once. ``KeyboardInterrupt``/``SystemExit`` are never swallowed.
    Rust panics arrive as ``pyo3_runtime.PanicException`` (a ``BaseException``)
    and are treated as failures.
    """
    fn = kernel(name)
    if fn is None:
        return fallback()
    try:
        return fn(*args)
    except (KeyboardInterrupt, SystemExit):
        raise
    except BaseException as exc:  # noqa: BLE001 - includes PanicException
        _failed_kernels.add(name)
        logger.warning(
            "native.kernel_failed kernel=%s error=%s: %s; falling back to Python",
            name,
            type(exc).__name__,
            exc,
        )
        return fallback()
