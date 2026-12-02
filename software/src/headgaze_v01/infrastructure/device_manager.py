"""Headless probe of the compute runtime (PyTorch / CUDA) in this environment.

The probe is read-only: it imports torch and inspects CUDA availability, but
never loads model weights or starts inference.  It never raises; failures are
reported through :class:`ComputeRuntimeInfo`.  Presentation text (labels,
localized status strings) belongs to the caller, not to Core.
"""

from __future__ import annotations

import importlib.util
import json
import logging
import os
import subprocess
import sys
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

PROBE_FLAG = "--probe-compute"
_PROBE_TIMEOUT_S = 120.0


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


def _with_gpu_check(info: ComputeRuntimeInfo) -> ComputeRuntimeInfo:
    """Run one tiny calculation, because a visible GPU can still be unusable."""
    if not info.cuda_available:
        return info
    try:
        import torch  # noqa: PLC0415 - already imported by the probe

        values = torch.ones((8, 8), device="cuda")
        if float((values @ values).sum().item()) != 512.0:
            raise RuntimeError("the GPU returned a wrong result")
    except Exception as error:
        return ComputeRuntimeInfo(
            installed=True,
            version=info.version,
            device_name=info.device_name,
            error=" ".join(str(error).split())[:300],
        )
    return info


def run_probe_worker(output_path: str) -> int:
    """Entry point of the probe process: write the result as JSON."""
    from headgaze_v01.application.asset_paths import ensure_torch_import_path

    ensure_torch_import_path()
    info = _with_gpu_check(probe_compute_runtime())
    target = Path(output_path)
    partial = target.with_name(target.name + ".part")
    partial.write_text(json.dumps(asdict(info)), encoding="utf-8")
    os.replace(partial, target)
    return 0


def _probe_command(output_path: Path) -> list[str]:
    if getattr(sys, "frozen", False):
        return [sys.executable, PROBE_FLAG, str(output_path)]
    return [sys.executable, "-m", __name__, str(output_path)]


def _parse_probe_result(text: str) -> ComputeRuntimeInfo:
    data = json.loads(text)
    capability = data.get("cuda_capability")
    data["cuda_capability"] = tuple(capability) if capability else None
    return ComputeRuntimeInfo(**data)


def probe_compute_runtime_isolated() -> ComputeRuntimeInfo:
    """Probe PyTorch and the GPU in a separate process.  Never raises.

    Importing torch here would slow down the interface, and loaded libraries
    cannot be replaced on Windows. A separate process avoids both, and also
    sees a PyTorch that was downloaded after the app started.
    """
    try:
        if importlib.util.find_spec("torch") is None:
            return ComputeRuntimeInfo(installed=False)
    except (ImportError, ValueError):
        pass  # A half-imported module; let the separate process decide.
    env = dict(os.environ)
    if not getattr(sys, "frozen", False):
        source_root = str(Path(__file__).resolve().parents[2])
        inherited = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = (
            f"{source_root}{os.pathsep}{inherited}" if inherited else source_root
        )
    flags = 0
    if sys.platform == "win32":
        flags = subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS
    try:
        with tempfile.TemporaryDirectory(
            prefix="hmet_probe_", ignore_cleanup_errors=True
        ) as work_dir:
            output_path = Path(work_dir) / "result.json"
            proc = subprocess.run(
                _probe_command(output_path),
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=_PROBE_TIMEOUT_S,
                check=False,
                creationflags=flags,
            )
            if not output_path.is_file():
                logger.warning("The compute probe exited with code %s", proc.returncode)
                return ComputeRuntimeInfo(
                    installed=True,
                    probe_failed=True,
                    error=f"The probe process exited with code {proc.returncode}",
                )
            return _parse_probe_result(output_path.read_text(encoding="utf-8"))
    except Exception as error:
        logger.warning("The compute probe failed: %s", type(error).__name__)
        return ComputeRuntimeInfo(
            installed=True, probe_failed=True, error=type(error).__name__
        )


if __name__ == "__main__":
    sys.exit(run_probe_worker(sys.argv[1]) if len(sys.argv) > 1 else 2)
