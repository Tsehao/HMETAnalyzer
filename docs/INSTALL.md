**English** · [简体中文](INSTALL.zh-CN.md)

# Installation guide

HMET Analyzer (`v0.1.7-beta`) can be installed either via the packaged Windows `.exe` installer or run from source. This page covers requirements, installer setup, source installation, third-party files not bundled in git (`ffmpeg`, model weights, offline maps), optional Rust kernels, and troubleshooting.

## 1. Requirements

| Item | Requirement |
| --- | --- |
| Operating system | Windows 10/11, 64-bit |
| Python (source mode) | 3.11 (Conda recommended; not needed if using the `.exe` installer) |
| GPU | NVIDIA GPU with a recent driver for video synchronisation and AOI mapping. Import, event detection, epoch labelling, data management, and statistics do not require a GPU. |
| Memory / disk | 16 GB RAM or more (32 GB recommended). Disk space for original videos (kept read-only) plus ~4–6 GB for model weights (and ~3 GB for PyTorch with the `.exe` installer). |
| Symbolic links | Creating a project uses relative symbolic links to your videos. Enable Windows **Developer Mode** (`Settings → System → For developers`), or run under an account permitted to create symlinks. |

## 2. Option A: Windows installer (`.exe`)

1. Download the `HMETAnalyzer-Setup-0.1.7-beta` files from [GitHub Releases](../../releases) (keep `setup.exe` and any `setup-*.bin` slices in the same directory).
2. Run the setup wizard to install `HMETAnalyzer.exe` (includes the Python/PySide6 runtime and prebuilt `hmet_native` Rust kernels; PyTorch is downloaded in the next step).
3. Launch **HMET Analyzer** and go to **Settings → Model checkpoints** to download model checkpoints and upstream libraries directly inside the app (Section 5). This includes PyTorch: when the GPU and driver are suitable, the app picks the CUDA 13.0 or CUDA 12.6 build. **You do not need to install the CUDA Toolkit.** These builds include the CUDA runtime and only need the NVIDIA driver (560 or newer; 580 or newer for the RTX 50 series). If the driver is missing or too old, the app does not download the CPU build on its own: update the driver and click **Check again**, or choose the CPU build yourself. With the CPU build, video sync and AOI mapping may be very slow or may not run. Restart the app after PyTorch is downloaded.

## 3. Option B: Run from source

```powershell
git clone https://github.com/Tsehao/HMETAnalyzer.git
cd HMETAnalyzer
conda create -n hmet python=3.11
conda activate hmet
```

**Install a CUDA build of PyTorch first.** On Windows, `pip install torch` often pulls a CPU-only build, which cannot run synchronisation or AOI mapping. Choose the CUDA command matching your driver from <https://pytorch.org/get-started/locally/>, run it, and verify:

```powershell
python -c "import torch; print(torch.__version__, torch.cuda.is_available())"
```

`torch.cuda.is_available()` must print `True`.

**Fetch third-party source trees.** The repository stores only a `README.md` in each third-party folder (`software/assets/third_party/*`, `software/materials/sync_mapping/{mast3r,co-tracker}`). You can download them either from the command line below or directly inside the app via **Settings → Model checkpoints**:

```powershell
python software\scripts\fetch_third_party.py
```

Pass component names to fetch only specific trees (`sam2`, `dinov2`, `lightglue`, `cutie`, `mast3r`, `co-tracker`) or `--force` to re-download. Local inference patches for Cutie are applied automatically (`software/assets/third_party/cutie/local-changes.diff`).

Then install Python dependencies from the repository root:

```powershell
pip install -r requirements-aoi-env.txt
```

## 4. ffmpeg

HMET uses `ffmpeg` and `ffprobe` for video decoding and metadata probing. Because Windows builds are GPL-licensed, they are not bundled in the repository or the installer. The simplest way is **Settings → Model checkpoints → Third-party open-source libraries → FFmpeg → Download**, which fetches the gyan.dev 7.1.1 essentials build into `software\tools\ffmpeg\`. Alternatively, download a Windows build from <https://ffmpeg.org/download.html> and either:

- copy `ffmpeg.exe`, `ffprobe.exe`, and any adjacent DLLs into `software\bin\`, or
- add the folder containing them to your system `PATH`.

## 5. Model weights & in-app downloads

No model weights are committed to git. Each file's expected byte size and SHA-256 hash are recorded in:

- `software/assets/MODEL_ASSETS_MANIFEST.json` (AOI mapping and trackers)
- `software/materials/sync_mapping/MODEL_ASSETS_MANIFEST.json` (video synchronisation)

| Weights | Used for | Official source | License (summary) |
| --- | --- | --- | --- |
| `MASt3R_ViTLarge_BaseDecoder_512_catmlpdpt_metric.pth` (2.75 GB) | Video synchronisation | [naver/mast3r](https://github.com/naver/mast3r) | CC BY-NC-SA 4.0, non-commercial |
| `scaled_offline.pth` | Video synchronisation (point tracking) | [facebookresearch/co-tracker](https://github.com/facebookresearch/co-tracker) | CC BY-NC 4.0, non-commercial |
| `dinov2_vitb14_pretrain.pth` | AOI mapping (features) | [facebookresearch/dinov2](https://github.com/facebookresearch/dinov2) | Apache-2.0 |
| `sam2.1_hiera_tiny.pt` | Frame AOI (interactive segmentation) | [facebookresearch/sam2](https://github.com/facebookresearch/sam2) | Apache-2.0 |
| `superpoint_v1.pth` | AOI mapping (keypoints) | [magicleap/SuperPointPretrainedNetwork](https://github.com/magicleap/SuperPointPretrainedNetwork) | Non-commercial research license, **do not redistribute** |
| `superpoint_lightglue_v0-1_arxiv.pth` | AOI mapping (matching) | [cvg/LightGlue](https://github.com/cvg/LightGlue) | Apache-2.0 |
| `yolo26n-seg.pt` | AOI mapping (segmentation) | [Ultralytics](https://github.com/ultralytics/ultralytics) | AGPL-3.0 |
| `best.pt` (`bdd100k_yolo26s`) | YOLO semantic AOI (vehicles, traffic signs, etc.) | [dronefreak/bdd100k-yolo26s](https://huggingface.co/dronefreak/bdd100k-yolo26s) | AGPL-3.0; BDD100K data restricted to research/non-profit use |
| `cutie-base-mega.pth`, `cutie-small-mega.pth` | Optional video object tracking | [hkchengrex/Cutie](https://github.com/hkchengrex/Cutie) | MIT |

See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) for complete license notices.

**Download in-app or link offline:**

1. Start HMET Analyzer and open **Settings → Model checkpoints**.
2. Click **Batch download** at the top right, select the items you need and click **Next**. Review the terms of every selected item, tick the confirmations, and start the downloads. They run one at a time; follow, skip, stop or retry them from the task button at the top right. To download a single item, use its own **Download** button. Model weights and PyTorch are verified by SHA-256; FFmpeg and the source archives come directly from their GitHub projects without a separate checksum. Each agreement is recorded only on this computer.
3. For air-gapped or offline environments, place downloaded weights in any folder and click **Scan folder…** or **Link…**; HMET verifies size and SHA-256 before activating each asset.

The AOI page displays a **Resources incomplete** badge when optional or required weights are missing, while allowing any feature whose weights are already verified to run.

## 6. Optional: Rust kernels (`hmet_native`) and MASt3R CUDA extension

- **Rust kernels (`hmet_native`):** Used for AOI mask RLE, bounding box/area and IoU calculations. Event detection and preprocessing do not use them. Windows `.exe` builds can bundle it automatically (`build_windows_exe.py --build-native`); source users can compile it or rely on the built-in NumPy fallback. See [software/native/hmet_native/README.md](../software/native/hmet_native/README.md).
- **MASt3R `curope` CUDA extension:** Optional compiled kernels live under `software/materials/sync_mapping/mast3r/dust3r/croco/models/curope/setup.py` (requires CUDA toolkit and MSVC build tools). When absent, MASt3R automatically uses the slower PyTorch fallback path.

## 7. Optional: offline maps for GPS Epoch

The GPS Epoch page plots GPS tracks over local `.mbtiles` map packages. Copy any regional `.mbtiles` package covering your driving route into `software/basemaps/` (or `data/basemaps/`) and reopen GPS Epoch. See [software/basemaps/README.md](../software/basemaps/README.md) for required schema fields and a helper script to build satellite/road packages.

## 8. Optional: local AI assistant

The AI assistant (Settings → AI assistant) runs a small language model on this computer with [llama.cpp](https://github.com/ggml-org/llama.cpp); nothing is sent to a server. It is off by default and none of the files below are installed until you ask for them.

- **Runtime:** **Settings → AI assistant → Local models** downloads the llama.cpp runtime (`b13024`, Vulkan or CPU build) into `software/tools/llama.cpp/`. The Vulkan build also runs on AMD and Intel graphics cards.
- **Models:** one chat model (Granite 4.2 3B, Gemma 4 E2B/E4B, Qwen3.5 4B or Nemotron 3.5 Bolt E4B; 2.2–6.2 GB each) and, optionally, EmbeddingGemma 2 (0.3 GB) for meaning-based document search. Files are checked by size and SHA-256 and come from Hugging Face or ModelScope. The list, sizes and hashes are in `software/assets/LLM_MODEL_CATALOG.json`; licences are in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
- **Hardware:** 12 GB of RAM or more. The **Graphics memory limit** (3 GB by default) decides how many model layers go on the graphics card; 0 runs on the processor only, which works but answers more slowly. A model on the graphics card is stopped automatically when a sync or AOI job needs the memory.

See [USER_GUIDE.md](USER_GUIDE.md#5-local-ai-assistant-optional) for how to use it.

## 9. Launch from source

```powershell
conda activate hmet
software\run_hmet.bat
```

Run `software\run_hmet.bat --check` to verify imports and startup entry points without opening a window, or `software\scripts\dev_env.bat sandbox` to launch the standalone UI sandbox.

## Hardware tiers

Synchronisation and AOI mapping automatically select execution tiers from **free** GPU memory:

| Free GPU memory | AOI mapping tier | Capabilities |
| --- | --- | --- |
| `< 1.5 GiB` | unavailable | Synchronisation and AOI mapping disabled |
| `1.5 – 2.8 GiB` | low | YOLO and DINOv2 on GPU, LightGlue on CPU, SAM2 skipped; Photo & YOLO AOI available |
| `2.8 – 3.6 GiB` | medium | LightGlue also on GPU; faster Photo & YOLO AOI |
| `≥ 3.6 GiB` | medium+ / high | SAM2 on GPU; **all features enabled, including Frame AOI** |

Photo AOIs with two or more photos need a trained model. In our test, training on 22 photos took about 2.5 minutes on an RTX 3070 Ti and used about 3.1 GB of GPU memory; training and mapping cannot run at the same time. Training without a GPU has not been timed.

Reference development system: Intel Core i7-12700KF, 32 GB RAM, RTX 3070 Ti (8 GB). For long recordings, prefer keyframe mode on the Sync page; dense per-sample matching across long videos is slower.

## Troubleshooting

- **Cannot create a project / symlink error:** Enable Windows Developer Mode (`Settings → System → For developers`) and retry.
- **The GPU cannot be used (`torch.cuda.is_available()` returns `False`):** Either the CPU build of PyTorch is installed or there is a driver problem. With the installer, open **Settings → Model checkpoints** and follow the PyTorch row: update the driver, or click **Switch to GPU build**, then restart the app. When running from source, check the driver first; if the CPU build is installed, install a CUDA build as described in Section 3.
- **Videos do not play and show `FFmpeg exited with code 4294967274`:** Older HMET versions do not work with FFmpeg 7.0 or newer. Install the latest HMET version; FFmpeg does not need to be downloaded again.
- **Videos fail to decode or probe:** Ensure `ffmpeg.exe` and `ffprobe.exe` are inside `software\bin\` or on `PATH`.
- **Resources incomplete badge on AOI page:** Open **Settings → Model checkpoints** to download missing checkpoints or re-scan your local folder.
- **Logs:** Set `HMET_LOG_DIR` to override the default log location. Details in [docs/architecture/LOGGING.md](architecture/LOGGING.md).
