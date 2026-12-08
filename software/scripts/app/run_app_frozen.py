#!/usr/bin/env python3
"""Frozen (PyInstaller) entry point for the Windows build of HMET Analyzer.

Expected layout next to the executable:

    HMETAnalyzer.exe
    _internal/                  PyInstaller runtime (Python, site-packages, CUDA DLLs)
    assets/                     model weights + vendored sources (same layout as software/)
    materials/sync_mapping/     Sync Mapping weights and sources
    bin/ffmpeg.exe, ffprobe.exe

Run ``HMETAnalyzer.exe --check`` to verify the bundle without opening a window;
the report is written to ``smoke_check_result.txt`` beside the executable.
``HMETAnalyzer.exe --mcp --project <folder>`` runs the MCP server for outside harnesses.
"""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path


def app_root() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[2]


def configure_environment() -> Path:
    root = app_root()
    # Windowed PyInstaller builds leave sys.stdout/sys.stderr as None; loguru's
    # stderr sink (and anything else writing to them) raises on None, so point
    # them at devnull before any application import touches logging.
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115
    # asset_paths.software_root() honours HMET_ASSET_ROOT before sys._MEIPASS, so
    # the multi-GB resource trees can stay beside the executable instead of
    # inside _internal.
    os.environ.setdefault("HMET_ASSET_ROOT", str(root))
    if sys.platform == "win32" and not os.environ.get("QT_QPA_PLATFORM"):
        os.environ["QT_QPA_PLATFORM"] = "windows:fontengine=freetype"
    bin_dir = root / "bin"
    if bin_dir.is_dir():
        os.environ["PATH"] = str(bin_dir) + os.pathsep + os.environ.get("PATH", "")
    # ffmpeg downloaded in Settings (slim builds) lives under tools/ffmpeg/bin.
    downloaded_ffmpeg_bin = root / "tools" / "ffmpeg" / "bin"
    if downloaded_ffmpeg_bin.is_dir():
        os.environ["PATH"] = str(downloaded_ffmpeg_bin) + os.pathsep + os.environ.get("PATH", "")
    # PyTorch downloaded in Settings (slim builds). HMET_TORCH_SITE is set by the
    # app once the download is linked, and inherited by worker subprocesses.
    for torch_site in (os.environ.get("HMET_TORCH_SITE", ""), str(root / "runtime" / "pytorch" / "site-packages")):
        if torch_site and (Path(torch_site) / "torch" / "__init__.py").is_file():
            if torch_site not in sys.path:
                sys.path.insert(0, torch_site)
            os.environ["HMET_TORCH_SITE"] = torch_site
            break
    return root


def run_smoke_check(root: Path, *, online_assets: bool = False) -> int:
    """Import every lazily-loaded runtime dependency and verify bundled resources."""
    lines: list[str] = []
    failures = 0

    def report(name: str, ok: bool, detail: str = "") -> None:
        nonlocal failures
        if not ok:
            failures += 1
        lines.append(f"[{'OK' if ok else 'FAIL'}] {name}" + (f" - {detail}" if detail else ""))

    report("python", True, sys.version.split()[0])
    report("bundle_root", True, str(root))
    report("HMET_ASSET_ROOT", True, os.environ.get("HMET_ASSET_ROOT", ""))
    report("mode", True, "online-assets" if online_assets else "bundled-assets")

    # Slim (online-assets) builds download PyTorch in Settings; until then the
    # torch-based packages cannot import and are reported as pending.
    import importlib.util

    torch_present = importlib.util.find_spec("torch") is not None
    torch_dependent = {"torch", "torchvision", "timm", "kornia", "roma"}
    for name in (
        "numpy",
        "pandas",
        "pyarrow",
        "pydantic",
        "PIL",
        "loguru",
        "cv2",
        "torch",
        "torchvision",
        "scipy",
        "matplotlib",
        "matplotlib.backends.backend_qtagg",
        "hydra",
        "omegaconf",
        "timm",
        "kornia",
        "einops",
        "roma",
        "yaml",
        "requests",
        "safetensors",
        "huggingface_hub",
        "PySide6.QtWidgets",
    ):
        try:
            __import__(name)
            report(f"import {name}", True)
        except Exception as exc:  # noqa: BLE001
            if online_assets and not torch_present and name in torch_dependent:
                lines.append(f"[PENDING] {name} - download PyTorch in Settings")
            else:
                report(f"import {name}", False, repr(exc))

    # Ultralytics (AGPL-3.0) is bundled only in full builds; online-assets
    # (slim) builds download it in Settings like the other source libraries.
    try:
        from headgaze_v01.application.asset_paths import prepare_ultralytics_import

        prepare_ultralytics_import()
        __import__("ultralytics")
        report("import ultralytics", True)
    except Exception as exc:  # noqa: BLE001
        if online_assets:
            lines.append(f"[PENDING] ultralytics - download it in Settings ({exc!r})")
        else:
            report("import ultralytics", False, repr(exc))

    try:
        import torch

        cuda_available = torch.cuda.is_available()
        device = torch.cuda.get_device_name(0) if cuda_available else "CPU only"
        report("torch.cuda", cuda_available, f"{torch.__version__} / {device}")
    except Exception as exc:  # noqa: BLE001
        if online_assets and not torch_present:
            lines.append("[PENDING] torch.cuda - download PyTorch in Settings")
        else:
            report("torch.cuda", False, repr(exc))

    import subprocess

    # Execute with a clean PATH (bundle bin + System32 only) so a missing
    # dependent DLL shows up here instead of as exit code 0xC0000135 later on
    # a machine without the build environment.
    clean_env = {
        "PATH": str(root / "bin") + os.pathsep + os.path.join(
            os.environ.get("SystemRoot", r"C:\Windows"), "System32"
        ),
        "SystemRoot": os.environ.get("SystemRoot", r"C:\Windows"),
    }
    for tool in ("ffmpeg", "ffprobe"):
        found = shutil.which(tool)
        if not found:
            if online_assets:
                lines.append(f"[PENDING] {tool} - download FFmpeg in Settings")
            else:
                report(tool, False, "not on PATH")
            continue
        try:
            proc = subprocess.run(
                [found, "-version"],
                capture_output=True,
                text=True,
                env=clean_env,
                timeout=60,
            )
            first_line = (proc.stdout or proc.stderr or "").splitlines()[:1]
            report(
                f"{tool} -version (clean PATH)",
                proc.returncode == 0,
                f"rc={proc.returncode} {' '.join(first_line)}",
            )
        except Exception as exc:  # noqa: BLE001
            report(f"{tool} -version (clean PATH)", False, repr(exc))

    try:
        from headgaze_v01.application import asset_paths

        software_root = asset_paths.software_root()
        report("asset_paths.software_root", software_root.is_dir(), str(software_root))
    except Exception as exc:  # noqa: BLE001
        report("asset_paths.software_root", False, repr(exc))
        software_root = root

    from headgaze_v01.application.asset_paths import asset_path, ensure_vendor_import_path

    required_checkpoints = (
        "checkpoints/aoi_mapping_v3/sam2/sam2.1_hiera_tiny.pt",
        "checkpoints/aoi_mapping_v3/dinov2/dinov2_vitb14_pretrain.pth",
        "checkpoints/aoi_mapping_v3/yolo/yolo26n-seg.pt",
        "checkpoints/lightglue/torch_hub/checkpoints/superpoint_lightglue_v0-1_arxiv.pth",
        "checkpoints/lightglue/torch_hub/checkpoints/superpoint_v1.pth",
    )
    for rel in required_checkpoints:
        path = asset_path(*rel.split("/"))
        if online_assets and not path.is_file():
            lines.append(f"[PENDING] {Path(rel).name} - {path}")
        else:
            report(f"checkpoint {Path(rel).name}", path.is_file(), str(path))

    optional_checkpoints = (
        "checkpoints/trackers/cutie/cutie-base-mega.pth",
        "checkpoints/trackers/xmem/XMem.pth",
    )
    for rel in optional_checkpoints:
        path = asset_path(*rel.split("/"))
        lines.append(f"[OPT] {'present' if path.is_file() else 'absent'} {rel}")

    mast3r_weight = (
        software_root
        / "materials"
        / "sync_mapping"
        / "mast3r"
        / "MASt3R_ViTLarge_BaseDecoder_512_catmlpdpt_metric.pth"
    )
    if online_assets and not mast3r_weight.is_file():
        lines.append(f"[PENDING] sync mast3r checkpoint - {mast3r_weight}")
    else:
        report("sync mast3r checkpoint", mast3r_weight.is_file(), str(mast3r_weight))
    cotracker_weight = (
        software_root
        / "materials"
        / "sync_mapping"
        / "co-tracker"
        / "checkpoints"
        / "scaled_offline.pth"
    )
    if online_assets and not cotracker_weight.is_file():
        lines.append(f"[PENDING] sync cotracker checkpoint - {cotracker_weight}")
    else:
        report("sync cotracker checkpoint", cotracker_weight.is_file(), str(cotracker_weight))

    for manifest_path in (
        asset_path("MODEL_ASSETS_MANIFEST.json"),
        software_root / "materials" / "sync_mapping" / "MODEL_ASSETS_MANIFEST.json",
    ):
        report(f"manifest {manifest_path.parent.name}", manifest_path.is_file(), str(manifest_path))

    ensure_vendor_import_path("sam2")
    ensure_vendor_import_path("lightglue")
    ensure_vendor_import_path("cutie", "repo")
    for vendor_mod in ("sam2", "lightglue", "cutie"):
        try:
            __import__(vendor_mod)
            report(f"vendor import {vendor_mod}", True)
        except Exception as exc:  # noqa: BLE001
            if online_assets:
                lines.append(f"[PENDING] vendor {vendor_mod} - {exc!r}")
            else:
                report(f"vendor import {vendor_mod}", False, repr(exc))

    try:
        from hmet_analyzer.app.main import run  # noqa: F401

        report("app entry import", True)
    except Exception as exc:  # noqa: BLE001
        report("app entry import", False, repr(exc))

    lines.append(f"RESULT: {'PASS' if failures == 0 else f'{failures} FAILURES'}")
    text = "\n".join(lines)
    print(text)  # no-op under windowed builds
    out_path = root / "smoke_check_result.txt"
    try:
        out_path.write_text(text + "\n", encoding="utf-8")
    except OSError:
        out_path = Path(os.environ.get("TEMP", str(root))) / "hmet_smoke_check_result.txt"
        out_path.write_text(text + "\n", encoding="utf-8")
    return 0 if failures == 0 else 1


def main() -> int:
    if "--mcp" in sys.argv[1:]:
        # MCP server for outside harnesses: no window. The pipes must be opened before
        # configure_environment points a missing sys.stdout at devnull.
        from hmet_analyzer.mcp.server import main as run_mcp_server, open_std_streams

        streams = open_std_streams()
        configure_environment()
        return run_mcp_server([arg for arg in sys.argv[1:] if arg != "--mcp"], streams=streams)
    root = configure_environment()
    if "--photo-yolo-train" in sys.argv[1:]:
        # Worker process for photo YOLO training; it must not import the app.
        from headgaze_v01.application.aoi.photo_yolo.train_worker import main as train_photo_yolo

        index = sys.argv.index("--photo-yolo-train")
        if index + 1 >= len(sys.argv):
            return 2
        return train_photo_yolo(sys.argv[index + 1])
    if "--probe-compute" in sys.argv[1:]:
        # Worker process for the hardware check; it must not import the app.
        from headgaze_v01.infrastructure.device_manager import run_probe_worker

        index = sys.argv.index("--probe-compute")
        if index + 1 >= len(sys.argv):
            return 2
        return run_probe_worker(sys.argv[index + 1])
    if "--check" in sys.argv[1:]:
        return run_smoke_check(
            root, online_assets=("--online-assets" in sys.argv[1:])
        )
    try:
        from hmet_analyzer.app.main import run

        run()
    except SystemExit:
        raise
    except BaseException:
        # Windowed builds have no stderr; persist the traceback so startup
        # failures on target machines are diagnosable without a console.
        import traceback

        err = traceback.format_exc()
        print(err)  # no-op under windowed builds
        try:
            (root / "startup_error.log").write_text(err, encoding="utf-8")
        except OSError:
            pass
        raise
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
