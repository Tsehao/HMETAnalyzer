#!/usr/bin/env python3
"""Build the self-contained Windows onedir bundle for HMET Analyzer.

Pipeline:
  1. Validate both MODEL_ASSETS_MANIFEST.json files (size + SHA-256) using
     the shared validators in asset_validation.py.
  2. Run PyInstaller (onedir, windowed) over scripts/app/run_app_frozen.py.
  3. Stage the multi-GB resource trees (assets/, materials/sync_mapping/,
     bin/ffmpeg.exe) BESIDE the executable -- not inside _internal -- so
     run_app_frozen.py can point HMET_ASSET_ROOT at the bundle root.

Run inside the packaging conda environment (aoi_env):

    conda run -n aoi_env python scripts/packaging/build_windows_exe.py [--console] [--skip-validation] [--build-native]

``--build-native`` builds the optional Rust extension ``hmet_native`` with maturin and
installs it into the build Python first. An importable ``hmet_native`` is always bundled;
otherwise the packaged app uses the NumPy kernels.

The final bundle lands in ``../TMP/dev/software/dist/windows/HMETAnalyzer/``.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

# Suppress Python writes until the project TMP output paths have been checked.
sys.dont_write_bytecode = True
SCRIPTS_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS_ROOT))
import dev_env

dev_env.configure_environment()

import argparse
import importlib.util
import shutil
import subprocess

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SRC_ROOT = PROJECT_ROOT / "src"
ASSETS_ROOT = PROJECT_ROOT / "assets"
SYNC_MAPPING_ROOT = PROJECT_ROOT / "materials" / "sync_mapping"
BUILD_ROOT = dev_env.managed_output_path("build", "windows")
DIST_ROOT = dev_env.managed_output_path("dist", "windows")
APP_NAME = "HMETAnalyzer"
APP_DIST = DIST_ROOT / APP_NAME
NATIVE_CRATE_ROOT = PROJECT_ROOT / "native" / "hmet_native"
NATIVE_MODULE_NAME = "hmet_native"

HIDDEN_IMPORTS = (
    "cv2",
    "torch",
    "torchvision",
    "torchvision._C_stable",
    "scipy",
    # Imported only by the MASt3R/DUSt3R tree staged beside the exe
    # (materials/sync_mapping), which static analysis never reads.
    "scipy.sparse",
    "scipy.spatial",
    "scipy.spatial.distance",
    "scipy.spatial.transform",
    "scipy.cluster",
    "scipy.cluster.hierarchy",
    "matplotlib",
    "matplotlib.backends.backend_qtagg",
    "ultralytics",
    "hydra",
    "omegaconf",
    "timm",
    "kornia",
    "einops",
    "roma",
    "yaml",
    "requests",
    "packaging",
    "safetensors",
    "huggingface_hub",
    "tqdm",
    "tzdata",
    # ultralytics uses these; collected explicitly so they survive in the slim
    # build, where ultralytics itself is excluded.
    "psutil",
    "PIL",
    # assets/third_party/sam2 imports iopath during hydra instantiation
    # (hieradet.py: g_pathmgr); iopath hard-imports portalocker at module
    # level. The vendored tree is outside src/ and invisible to PyInstaller's
    # static analysis, so both must be collected explicitly or SAM2 model
    # build fails at runtime with "No module named 'iopath'".
    "iopath",
    "portalocker",
    "hmet_analyzer",
    "hmet_analyzer.app.main",
    "headgaze_v01",
    # Photo YOLO training runs as a worker process started by run_app_frozen.py
    # (--photo-yolo-train); the worker is not reachable from the app's import graph.
    "headgaze_v01.application.aoi.photo_yolo.train_worker",
    "headgaze_v01.application.aoi.photo_yolo.partial_loss",
    "safetensors.torch",
    # gaze_transfer_pipeline.py is bundled as a data file and loaded by path at
    # runtime (GazeTransferService._load_pipeline), so its split implementation
    # package is not reachable by static analysis and must be collected explicitly.
    "headgaze_v01.application.gaze_transfer",
    "headgaze_v01.application.gaze_transfer.models",
    "headgaze_v01.application.gaze_transfer._shared",
    "headgaze_v01.application.gaze_transfer.logging_io",
    "headgaze_v01.application.gaze_transfer.inputs",
    "headgaze_v01.application.gaze_transfer.frame_reader",
    "headgaze_v01.application.gaze_transfer.cotracker_runner",
    "headgaze_v01.application.gaze_transfer.mast3r_matcher",
    "headgaze_v01.application.gaze_transfer.geometry",
    "headgaze_v01.application.gaze_transfer.frame_quality",
    "headgaze_v01.application.gaze_transfer.track_merge",
    "headgaze_v01.application.gaze_transfer.fixation_repair",
    "headgaze_v01.application.gaze_transfer.keyframes",
    "headgaze_v01.application.gaze_transfer.fixation_mapping",
    "headgaze_v01.application.gaze_transfer.fixation_mapping_global",
    "headgaze_v01.application.gaze_transfer.fixation_mapping_keyframe",
    "headgaze_v01.application.gaze_transfer.fixation_mapping_samplewise",
    "headgaze_v01.application.gaze_transfer.fixation_mapping_v2",
    "headgaze_v01.application.gaze_transfer.visualization",
    "headgaze_v01.application.gaze_transfer.pipeline",
)

EXCLUDED_IMPORTS = (
    "pytest",
    "pytest_qt",
    "ruff",
    "polars",
    "IPython",
    "tkinter",
    "tensorboard",
    "PyQt5",
    "PyQt6",
)

# AGPL-3.0 Ultralytics stack. Public (slim) builds never bundle it: users
# download it in Settings, and the lazy in-function imports would otherwise be
# collected by static analysis.
SLIM_EXCLUDED_IMPORTS = (
    "ultralytics",
    "thop",
    "ultralytics_platform",
    # PyTorch + CUDA (~3 GB) are downloaded in Settings into
    # runtime/pytorch/site-packages so users pick the CUDA/CPU build that
    # matches their machine; the launcher puts that folder on sys.path.
    "torch",
    "torchvision",
    "torchgen",
    "functorch",
)

# torch's pure-Python dependencies: torch itself is not analysed in slim
# builds, so these must be collected explicitly for the downloaded wheel.
SLIM_EXTRA_HIDDEN_IMPORTS = (
    "sympy",
    "mpmath",
    "networkx",
    "jinja2",
    "markupsafe",
    "fsspec",
    "filelock",
    "typing_extensions",
)

SPEC_DATAS = (
    ("src/headgaze_v01/application/gaze_transfer_pipeline.py", "headgaze_v01/application"),
    ("src/hmet_analyzer/app/themes", "hmet_analyzer/app/themes"),
    ("src/hmet_analyzer/app/theme/tokens.json", "hmet_analyzer/app/theme"),
    ("src/hmet_analyzer/app/qml", "hmet_analyzer/app/qml"),
    ("src/hmet_analyzer/app/i18n/translations/hmet_zh_CN.qm", "hmet_analyzer/app/i18n/translations"),
    ("src/hmet_analyzer/app/i18n/translations/hmet_en.qm", "hmet_analyzer/app/i18n/translations"),
    ("src/hmet_analyzer/app/assets", "hmet_analyzer/app/assets"),
)

STAGING_EXCLUDE_DIRS = (".git", "__pycache__", ".pytest_cache", ".ruff_cache", ".idea", ".vs")

# Windows OS DLLs that exist on every supported machine and must never be
# copied from the build environment into the bundle.
SYSTEM_DLLS = {
    "kernel32.dll", "user32.dll", "gdi32.dll", "shell32.dll", "advapi32.dll",
    "ole32.dll", "oleaut32.dll", "ws2_32.dll", "msvcrt.dll", "ucrtbase.dll",
    "ntdll.dll", "comctl32.dll", "comdlg32.dll", "shcore.dll", "bcrypt.dll",
    "crypt32.dll", "secur32.dll", "imm32.dll", "winmm.dll", "opengl32.dll",
    "avrt.dll", "psapi.dll", "version.dll", "rpcrt4.dll", "userenv.dll",
    "profapi.dll", "setupapi.dll", "cfgmgr32.dll",
    # OS components reached transitively via avdevice (directshow capture);
    # shipping app-local copies would let ffmpeg load a foreign OS build.
    "kernelbase.dll", "shlwapi.dll", "avicap32.dll", "msvfw32.dll",
}


def _dll_dependency_closure(roots: list[Path], search_dirs: list[Path]) -> dict[str, Path]:
    """Walk PE import tables and return every non-system DLL the roots need.

    conda's ffmpeg.exe is dynamically linked against libav DLLs that live in
    ``Library/bin``; shipping the two exes alone yields exit code 0xC0000135
    (DLL not found) on machines without the conda environment.
    """
    import pefile

    found: dict[str, Path] = {}
    queue = list(roots)
    while queue:
        binary = queue.pop()
        pe = pefile.PE(str(binary), fast_load=True)
        pe.parse_data_directories(
            directories=[pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_IMPORT"]]
        )
        for entry in getattr(pe, "DIRECTORY_ENTRY_IMPORT", None) or []:
            name = entry.dll.decode("utf-8", "ignore")
            lower = name.lower()
            if (
                lower in SYSTEM_DLLS
                or lower.startswith("api-ms-")
                or lower.startswith("ext-ms-")
                or lower in found
            ):
                continue
            for directory in search_dirs:
                candidate = directory / name
                if candidate.is_file():
                    found[lower] = candidate
                    queue.append(candidate)
                    break
            else:
                raise RuntimeError(
                    f"{binary.name} depends on {name}, which was not found in "
                    f"any of: {[str(d) for d in search_dirs]}"
                )
        pe.close()
    return found


def load_asset_validators():
    """Load the shared manifest validators from asset_validation.py."""
    script = Path(__file__).with_name("asset_validation.py")
    spec = importlib.util.spec_from_file_location("asset_validation", script)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load validators from {script}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.validate_algorithm_assets, module.validate_sync_mapping_assets


def locate_ffmpeg_tools() -> tuple[Path, Path]:
    candidates: list[Path] = []
    # conda env root when this script runs under aoi_env
    env_root = Path(sys.executable).resolve().parents[1]
    candidates.append(env_root / "Library" / "bin" / "ffmpeg.exe")
    configured = os.environ.get("HMET_FFMPEG_DIR", "").strip()
    if configured:
        candidates.append(Path(configured) / "ffmpeg.exe")
    found = shutil.which("ffmpeg")
    if found:
        candidates.append(Path(found))

    for candidate in candidates:
        if candidate.is_file():
            ffprobe = candidate.with_name("ffprobe.exe")
            if not ffprobe.is_file():
                raise RuntimeError(f"ffprobe.exe missing next to ffmpeg: {candidate}")
            return candidate, ffprobe
    raise RuntimeError(
        "ffmpeg.exe not found. It ships with the aoi_env conda env under "
        "Library\\bin, or set HMET_FFMPEG_DIR."
    )


def prepare_icon() -> Path:
    from PIL import Image

    source = SRC_ROOT / "hmet_analyzer" / "app" / "assets" / "app_icon.png"
    if not source.is_file():
        raise RuntimeError(f"Icon source missing: {source}")
    BUILD_ROOT.mkdir(parents=True, exist_ok=True)
    icon_path = dev_env.validate_managed_path(BUILD_ROOT / "hmet.ico")
    image = Image.open(source).convert("RGBA")
    image.save(
        icon_path,
        format="ICO",
        sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)],
    )
    return icon_path


def qt_uses_windows_system_icu() -> bool:
    """Detect Qt's unversioned Windows ICU API before collecting a private ICU.

    Some build environments expose another icuuc.dll with suffixed ICU exports.
    Shipping that file shadows Windows' ICU and prevents QtCore from loading.
    Only exclude it when this Qt binary explicitly requests the system API.
    """
    if sys.platform != "win32":
        return False
    import importlib.util
    import pefile

    package = importlib.util.find_spec("PySide6")
    if package is None or not package.submodule_search_locations:
        return False
    qt_core = Path(next(iter(package.submodule_search_locations))) / "Qt6Core.dll"
    if not qt_core.is_file():
        return False
    with pefile.PE(str(qt_core), fast_load=False) as image:
        return any(
            item.dll.lower() == b"icuuc.dll"
            and any(symbol.name == b"ucnv_open" for symbol in item.imports)
            for item in getattr(image, "DIRECTORY_ENTRY_IMPORT", ())
        )


def find_native_module() -> tuple[str, Path] | None:
    """Return (version, package directory) when hmet_native is importable here.

    Uses find_spec only, so the extension is not loaded into the build process.
    """
    import importlib.metadata

    spec = importlib.util.find_spec(NATIVE_MODULE_NAME)
    if spec is None or not spec.origin:
        return None
    try:
        version = importlib.metadata.version(NATIVE_MODULE_NAME)
    except importlib.metadata.PackageNotFoundError:
        version = "unknown version"
    return version, Path(spec.origin).resolve().parent


def report_native_module(native: tuple[str, Path] | None) -> None:
    if native is None:
        print(
            "[native] hmet_native not installed - packaged app will use Python kernels",
            flush=True,
        )
        return
    version, package_dir = native
    print(f"[native] hmet_native {version} will be bundled ({package_dir})", flush=True)


def build_native_module(python: str) -> None:
    """Build the hmet_native wheel with maturin and install it into ``python``."""
    if not (NATIVE_CRATE_ROOT / "Cargo.toml").is_file():
        raise RuntimeError(f"hmet_native crate not found: {NATIVE_CRATE_ROOT}")

    env = dict(os.environ)
    cargo_bin = Path.home() / ".cargo" / "bin"
    if shutil.which("cargo", path=env.get("PATH", "")) is None and (cargo_bin / "cargo.exe").is_file():
        env["PATH"] = str(cargo_bin) + os.pathsep + env.get("PATH", "")
    if shutil.which("cargo", path=env.get("PATH", "")) is None:
        raise RuntimeError(
            "cargo not found: install Rust (stable, MSVC) with rustup, or add "
            f"{cargo_bin} to PATH, then retry --build-native."
        )
    maturin_check = subprocess.run(
        [python, "-m", "maturin", "--version"], env=env, capture_output=True
    )
    if maturin_check.returncode != 0:
        raise RuntimeError(
            f"maturin is not installed in {python}: run "
            f"'{python} -m pip install maturin' and retry --build-native."
        )

    wheel_dir = dev_env.managed_output_path("dist", "hmet_native")
    for stale in wheel_dir.glob("hmet_native-*.whl"):
        stale.unlink()
    print("Building hmet_native wheel with maturin (release) ...", flush=True)
    result = subprocess.run(
        [python, "-m", "maturin", "build", "--release", "--out", str(wheel_dir)],
        cwd=NATIVE_CRATE_ROOT,
        env=env,
    )
    if result.returncode != 0:
        raise RuntimeError(f"maturin build failed (rc={result.returncode}) in {NATIVE_CRATE_ROOT}")
    wheels = sorted(wheel_dir.glob("hmet_native-*.whl"), key=lambda path: path.stat().st_mtime)
    if not wheels:
        raise RuntimeError(f"maturin produced no hmet_native wheel in {wheel_dir}")
    wheel = wheels[-1]

    print(f"Installing {wheel.name} into {python} ...", flush=True)
    result = subprocess.run(
        [python, "-m", "pip", "install", "--force-reinstall", "--no-deps", str(wheel)],
        env=env,
    )
    if result.returncode != 0:
        raise RuntimeError(f"pip install of {wheel} failed (rc={result.returncode})")


def write_spec(icon_path: Path, *, include_native: bool = False, slim: bool = False) -> Path:
    BUILD_ROOT.mkdir(parents=True, exist_ok=True)
    spec_path = dev_env.validate_managed_path(BUILD_ROOT / f"{APP_NAME}.spec")
    icon_path = Path(icon_path).resolve()
    datas_lines = "\n".join(
        f'    (str(PROJECT_ROOT / "{rel}"), "{target}"),' for rel, target in SPEC_DATAS
    )
    hidden_names = list(HIDDEN_IMPORTS)
    excluded_names = list(EXCLUDED_IMPORTS)
    if slim:
        hidden_names = [
            name
            for name in hidden_names
            if name.split(".", 1)[0] not in SLIM_EXCLUDED_IMPORTS
        ]
        hidden_names.extend(SLIM_EXTRA_HIDDEN_IMPORTS)
        excluded_names.extend(SLIM_EXCLUDED_IMPORTS)
    native_binaries = ""
    if include_native:
        hidden_names.append(NATIVE_MODULE_NAME)
        native_binaries = (
            "# hmet_native (optional Rust kernels): collect its .pyd explicitly. The app\n"
            "# still runs on NumPy kernels if the module is missing at runtime.\n"
            'binaries += collect_dynamic_libs("hmet_native")\n'
        )
    hidden_lines = "\n".join(f'    "{name}",' for name in hidden_names)
    excluded_lines = "\n".join(f'    "{name}",' for name in excluded_names)
    exclude_private_icu = qt_uses_windows_system_icu()
    spec_path.write_text(
        f"""# -*- mode: python ; coding: utf-8 -*-
# Generated by scripts/packaging/build_windows_exe.py -- do not edit by hand.

from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs

PROJECT_ROOT = Path(r"{PROJECT_ROOT.as_posix()}")
SRC_ROOT = PROJECT_ROOT / "src"

# torchvision >= 0.29 renames its compiled extension to _C_stable.pyd while the
# PyInstaller hook still probes the old `_C` name, so collect it explicitly;
# without it `operator torchvision::nms does not exist` at runtime.
binaries = [] if {slim!r} else collect_dynamic_libs("torchvision")
{native_binaries}
datas = [
{datas_lines}
]

hiddenimports = [
{hidden_lines}
]

# Slim builds load PyTorch from a downloaded wheel at runtime, which imports
# stdlib modules (unittest.mock, modulefinder, ...) this app never uses itself.
# Collect the whole standard library so any such wheel can import.
if {slim!r}:
    import sys as _sys
    from PyInstaller.utils.hooks import collect_submodules as _collect_submodules

    _STDLIB_SKIP = set(("tkinter", "turtle", "turtledemo", "idlelib", "test", "lib2to3",
                        "ensurepip", "venv", "pydoc_data", "antigravity", "this"))
    for _name in sorted(_sys.stdlib_module_names):
        if _name in _STDLIB_SKIP or _name.startswith("_"):
            continue
        try:
            hiddenimports += _collect_submodules(
                _name, filter=lambda m: ".test" not in m and not m.endswith(".tests")
            )
        except Exception:
            pass

excludedimports = [
{excluded_lines}
]

a = Analysis(
    [str(PROJECT_ROOT / "scripts" / "app" / "run_app_frozen.py")],
    pathex=[str(SRC_ROOT)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={{}},
    runtime_hooks=[],
    excludes=excludedimports,
    noarchive=False,
    # TorchScript compiles from real source via inspect.getsource; PYZ-only
    # bytecode raises "Failed to get source ... using inspect.getsource".
    # - kornia: scripts itself at import time.
    # - torchvision: SAM2Transforms scripts a Resize+Normalize pipeline
    #   (assets/third_party/sam2 sam2/utils/transforms.py).
    # - enum: scripting torchvision Resize walks InterpolationMode (an Enum
    #   subclass) and needs the source of stdlib Enum methods.
    module_collection_mode={{"kornia": "py", "torchvision": "py", "enum": "py"}},
)
# This Qt build imports the Windows system ICU API. A private icuuc.dll
# with version-suffixed exports must not shadow the OS-provided library.
if {exclude_private_icu!r}:
    a.binaries = [item for item in a.binaries if Path(item[0]).name.lower() != "icuuc.dll"]

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="{APP_NAME}",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console={"True" if os.environ.get("HMET_BUILD_CONSOLE") == "1" else "False"},
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon={str(icon_path)!r},
    # Start elevated (UAC prompt on each launch): file symbolic links for
    # relative-link projects need the privilege on machines without Developer Mode.
    uac_admin=True,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="{APP_NAME}",
)
""",
        encoding="utf-8",
    )
    return spec_path


def run_pyinstaller(spec_path: Path) -> None:
    import PyInstaller.__main__

    args = [
        str(spec_path),
        "--noconfirm",
        "--distpath",
        str(DIST_ROOT),
        "--workpath",
        str(dev_env.managed_output_path("build", "windows", "pyinstaller")),
    ]
    PyInstaller.__main__.run(args)


def robocopy_tree(source: Path, dest: Path) -> None:
    dest = dev_env.validate_managed_path(dest)
    if dest.exists():
        shutil.rmtree(dest, ignore_errors=True)
    dest.parent.mkdir(parents=True, exist_ok=True)
    command = [
        "robocopy",
        str(source),
        str(dest),
        "/E",
        "/MT:16",
        "/R:1",
        "/W:1",
        "/NFL",
        "/NDL",
        "/NJH",
        "/NJS",
        "/NP",
    ]
    for excluded in STAGING_EXCLUDE_DIRS:
        command += ["/XD", excluded]
    result = subprocess.run(command)
    if result.returncode > 7:
        raise RuntimeError(
            f"robocopy failed (rc={result.returncode}) for {source} -> {dest}"
        )


KNOWLEDGE_DOC_NAMES = (
    "DATA_FORMAT.md",
    "DATA_FORMAT.zh-CN.md",
    "USER_GUIDE.md",
    "USER_GUIDE.zh-CN.md",
    "CHANGELOG.md",
    "CHANGELOG.zh-CN.md",
)
# Must match headgaze_v01.application.knowledge.pack.PACK_FILENAME.
KNOWLEDGE_PACK_NAME = "knowledge.hmetkb"


def stage_knowledge_files() -> None:
    """Copy the AI assistant's knowledge sources next to the exe (full and slim builds).

    The docs index reads ``<exe dir>/docs`` and ``<exe dir>/assets/knowledge/knowledge.hmetkb``
    (device_notes, software, faq, eye_tracking packed into one file). The pack is rebuilt
    from the local Markdown sources first when they are present. The Markdown sources and
    the ``eval`` test questions are not shipped.
    """
    docs_dst = dev_env.validate_managed_path(APP_DIST / "docs")
    docs_dst.mkdir(parents=True, exist_ok=True)
    for name in KNOWLEDGE_DOC_NAMES:
        doc_src = PROJECT_ROOT.parent / "docs" / name
        if doc_src.is_file():
            shutil.copy2(doc_src, dev_env.validate_managed_path(docs_dst / name))
    pack_script = PROJECT_ROOT / "scripts" / "maintenance" / "build_knowledge_pack.py"
    subprocess.run([sys.executable, str(pack_script)], check=True)
    pack_src = ASSETS_ROOT / "knowledge" / KNOWLEDGE_PACK_NAME
    if not pack_src.is_file():
        raise RuntimeError(f"Knowledge pack missing: {pack_src}")
    knowledge_dst = dev_env.validate_managed_path(APP_DIST / "assets" / "knowledge")
    # The full build copies all of assets/, local Markdown sources and eval included.
    # Only the pack ships: loose Markdown would also win over it at run time.
    if knowledge_dst.exists():
        shutil.rmtree(knowledge_dst)
    knowledge_dst.mkdir(parents=True, exist_ok=True)
    shutil.copy2(pack_src, dev_env.validate_managed_path(knowledge_dst / KNOWLEDGE_PACK_NAME))


def stage_resources(
    ffmpeg: Path | None,
    ffprobe: Path | None,
    *,
    without_third_party_assets: bool = False,
) -> None:
    if not APP_DIST.is_dir():
        raise RuntimeError(f"PyInstaller output missing: {APP_DIST}")

    if without_third_party_assets:
        print(
            "Staging slim assets & manifests (--without-third-party-assets) ...",
            flush=True,
        )
        assets_dst = dev_env.validate_managed_path(APP_DIST / "assets")
        sync_dst = dev_env.validate_managed_path(APP_DIST / "materials" / "sync_mapping")
        assets_dst.mkdir(parents=True, exist_ok=True)
        sync_dst.mkdir(parents=True, exist_ok=True)
        for src_manifest, dst_manifest in (
            (
                ASSETS_ROOT / "MODEL_ASSETS_MANIFEST.json",
                assets_dst / "MODEL_ASSETS_MANIFEST.json",
            ),
            (
                SYNC_MAPPING_ROOT / "MODEL_ASSETS_MANIFEST.json",
                sync_dst / "MODEL_ASSETS_MANIFEST.json",
            ),
            (
                ASSETS_ROOT / "LLM_MODEL_CATALOG.json",
                assets_dst / "LLM_MODEL_CATALOG.json",
            ),
        ):
            if src_manifest.is_file():
                shutil.copy2(src_manifest, dev_env.validate_managed_path(dst_manifest))

        # Copy placeholder READMEs (without upstream third-party source trees)
        for root_src, root_dst in (
            (ASSETS_ROOT / "third_party", assets_dst / "third_party"),
            (SYNC_MAPPING_ROOT, sync_dst),
        ):
            if root_src.is_dir():
                for child in root_src.iterdir():
                    readme = child / "README.md"
                    if child.is_dir() and readme.is_file():
                        target_dir = dev_env.validate_managed_path(root_dst / child.name)
                        target_dir.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(readme, dev_env.validate_managed_path(target_dir / "README.md"))

        repo_root = PROJECT_ROOT.parent
        for doc_name in ("docs/THIRD_PARTY_NOTICES.md", "LICENSE", "CITATION.cff"):
            doc_src = repo_root / doc_name
            if doc_src.is_file():
                shutil.copy2(doc_src, dev_env.validate_managed_path(APP_DIST / Path(doc_name).name))
    else:
        print("Staging assets/ ...", flush=True)
        robocopy_tree(ASSETS_ROOT, APP_DIST / "assets")
        print("Staging materials/sync_mapping/ ...", flush=True)
        robocopy_tree(SYNC_MAPPING_ROOT, APP_DIST / "materials" / "sync_mapping")

    stage_knowledge_files()

    if without_third_party_assets:
        # Slim build: ffmpeg/ffprobe are downloaded in-app, so no bin/ folder is staged.
        return

    assert ffmpeg is not None and ffprobe is not None
    bin_dir = dev_env.validate_managed_path(APP_DIST / "bin")
    if bin_dir.exists():
        shutil.rmtree(bin_dir, ignore_errors=True)
    bin_dir.mkdir(parents=True, exist_ok=True)
    bin_dir = dev_env.validate_managed_path(bin_dir)
    shutil.copy2(ffmpeg, dev_env.validate_managed_path(bin_dir / ffmpeg.name))
    shutil.copy2(ffprobe, dev_env.validate_managed_path(bin_dir / ffprobe.name))

    env_root = Path(sys.executable).resolve().parents[1]
    search_dirs = [
        ffmpeg.parent,
        env_root,
        Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32",
    ]
    closure = _dll_dependency_closure([ffmpeg, ffprobe], search_dirs)
    for name, source in sorted(closure.items()):
        shutil.copy2(source, dev_env.validate_managed_path(bin_dir / source.name))
    print(f"ffmpeg runtime DLLs staged into bin/: {len(closure)}", flush=True)
    for name in sorted(closure):
        print(f"  - {name}", flush=True)


def report_tree_size(root: Path) -> float:
    total = 0
    for path in root.rglob("*"):
        if path.is_file():
            total += path.stat().st_size
    return total / (1024 ** 3)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--skip-validation",
        action="store_true",
        help="Skip MODEL_ASSETS_MANIFEST verification (not recommended).",
    )
    parser.add_argument(
        "--without-third-party-assets",
        action="store_true",
        help=(
            "Build a slim installer bundle without multi-GB checkpoints or "
            "upstream third-party source trees; users download them in-app."
        ),
    )
    parser.add_argument(
        "--console",
        action="store_true",
        help="Build a console build for debugging (default: windowed).",
    )
    parser.add_argument(
        "--build-native",
        action="store_true",
        help=(
            "Build the optional hmet_native Rust extension with maturin and install it "
            "into this Python before packaging (needs cargo, MSVC and maturin). "
            "Without it, whatever hmet_native is already installed is bundled, if any."
        ),
    )
    args = parser.parse_args()
    if args.console:
        os.environ["HMET_BUILD_CONSOLE"] = "1"

    if not args.skip_validation and not args.without_third_party_assets:
        validate_assets, validate_sync = load_asset_validators()
        print("Validating algorithm assets manifest ...", flush=True)
        validate_assets(ASSETS_ROOT)
        print("Validating Sync Mapping manifest ...", flush=True)
        validate_sync()

    if args.build_native:
        build_native_module(sys.executable)

    slim = bool(args.without_third_party_assets)
    ffmpeg: Path | None = None
    ffprobe: Path | None = None
    if slim:
        print("ffmpeg: not bundled (slim build; downloaded in-app)", flush=True)
    else:
        ffmpeg, ffprobe = locate_ffmpeg_tools()
        print(f"ffmpeg: {ffmpeg}", flush=True)

    icon_path = prepare_icon()
    native = find_native_module()
    report_native_module(native)
    spec_path = write_spec(icon_path, include_native=native is not None, slim=slim)
    print(f"Spec written: {spec_path}", flush=True)

    print("Running PyInstaller (this copies the CUDA runtime and can take a while) ...", flush=True)
    run_pyinstaller(spec_path)

    stage_resources(
        ffmpeg,
        ffprobe,
        without_third_party_assets=slim,
    )

    size_gib = report_tree_size(APP_DIST)
    print(f"Bundle complete: {APP_DIST} ({size_gib:.2f} GiB)", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
