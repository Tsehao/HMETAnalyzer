"""Headless probe of the compute runtime (PyTorch / CUDA) in this environment.

The probe is read-only: it imports torch and inspects CUDA availability, but
never loads model weights or starts inference.  It never raises; failures are
reported through :class:`ComputeRuntimeInfo`.  Presentation text (labels,
localized status strings) belongs to the caller, not to Core.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ComputeRuntimeInfo:
    """Result of probing the torch compute runtime.

    * ``installed=False`` - torch could not be imported; ``error`` holds the
      import error text.
    * ``installed=True`` and ``probe_failed=True`` - torch imported but a later
      probe step failed; ``error`` holds its text (may be empty).
    * ``installed=True`` and ``probe_failed=False`` - ``version``, ``cuda_available`` and
      ``device_name`` describe the runtime.
    """

    installed: bool
    version: str = ""
    cuda_available: bool = False
    device_name: str = ""
    error: str = ""
    probe_failed: bool = False
    cuda_capability: tuple[int, int] | None = None
    vram_total_mib: int | None = None


def probe_compute_runtime() -> ComputeRuntimeInfo:
    """Return the torch runtime state for this Python environment.  Never raises."""
    try:
        import torch  # noqa: PLC0415 - lazy: only callers that probe pay this
    except Exception as error:  # ImportError or broken install
        return ComputeRuntimeInfo(installed=False, error=str(error))
    cuda_capability: tuple[int, int] | None = None
    vram_total_mib: int | None = None
    try:
        version = str(torch.__version__)
        cuda_available = bool(torch.cuda.is_available())
        device_name = str(torch.cuda.get_device_name(0)) if cuda_available else ""
    except Exception as error:
        return ComputeRuntimeInfo(installed=True, error=str(error), probe_failed=True)
    if cuda_available:
        try:
            cap = torch.cuda.get_device_capability(0)
            if cap is not None and len(cap) >= 2:
                cuda_capability = (int(cap[0]), int(cap[1]))
        except Exception:
            cuda_capability = None
        try:
            props = torch.cuda.get_device_properties(0)
            total_memory = getattr(props, "total_memory", None)
            if total_memory is not None and int(total_memory) > 0:
                vram_total_mib = int(int(total_memory) // (1024 * 1024))
        except Exception:
            vram_total_mib = None
    return ComputeRuntimeInfo(
        installed=True,
        version=version,
        cuda_available=cuda_available,
        device_name=device_name,
        cuda_capability=cuda_capability,
        vram_total_mib=vram_total_mib,
    )
