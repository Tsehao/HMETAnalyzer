# Installation guide

HMET Analyzer runs from source on Windows. This page covers the environment, the files the repository does not ship (ffmpeg, model weights, offline maps), and troubleshooting.

## 1. Requirements

| Item | Requirement |
| --- | --- |
| Operating system | Windows 10/11, 64-bit |
| Python | 3.11 (a Conda environment is recommended) |
| GPU | NVIDIA GPU with a recent driver, required for video synchronisation and AOI mapping. Import, event detection, epoch labelling and statistics do not need a GPU. |
| Memory / disk | 16 GB RAM or more (32 GB recommended). Disk space for your original videos (kept read-only) plus about 4–6 GB of model weights. |
| Symbolic links | Creating a project uses relative symbolic links to your videos. Enable Windows **Developer Mode** (Settings → System → For developers), or run with a user that may create symlinks. |

## 2. Get the code and create the environment

```powershell
git clone https://github.com/Tsehao/HMETAnalyzer.git
cd HMETAnalyzer
conda create -n hmet python=3.11
conda activate hmet
```

**Install a CUDA build of PyTorch first.** On Windows, `pip install torch` often installs a CPU-only build, which cannot run synchronisation or AOI mapping. Pick the command that matches your NVIDIA driver on <https://pytorch.org/get-started/locally/>, run it, and check:

```powershell
python -c "import torch; print(torch.__version__, torch.cuda.is_available())"
```

`torch.cuda.is_available()` must print `True`.

**Fetch the third-party source.** The repository ships only a `README.md` in each third-party folder (`software/assets/third_party/*`, `software/materials/sync_mapping/{mast3r,co-tracker}`). They state the upstream project, the exact revision and the license. This script (needs `git` and internet access) downloads those revisions into the folders:

```powershell
python software\scripts\fetch_third_party.py
```

Pass component names to fetch only some (`sam2`, `dinov2`, `lightglue`, `cutie`, `mast3r`, `co-tracker`) or `--force` to download again. The only local modification, two small patches to Cutie, is applied automatically and listed in `software/assets/third_party/cutie/local-changes.diff`.

Then install the application and its dependencies from the repository root (SAM 2 is installed from the folder fetched above):

```powershell
pip install -r requirements-aoi-env.txt
```

## 3. ffmpeg

HMET uses `ffmpeg` and `ffprobe` to read videos. They are not included, because the Windows builds are GPL-licensed. Download a Windows build from <https://ffmpeg.org/download.html> and either

- copy `ffmpeg.exe`, `ffprobe.exe` and the DLLs next to them into `software\bin\`, or
- add the folder that contains them to your `PATH`.

## 4. Model weights

No model weights are included in the repository. Several of them have licenses that forbid redistribution or commercial use, so each user downloads them from the official source. Every file's expected size and SHA-256 hash are recorded in two manifests:

- `software/assets/MODEL_ASSETS_MANIFEST.json` (AOI mapping, trackers)
- `software/materials/sync_mapping/MODEL_ASSETS_MANIFEST.json` (video synchronisation)

| Weights | Used for | Official source | License (summary) |
| --- | --- | --- | --- |
| `MASt3R_ViTLarge_BaseDecoder_512_catmlpdpt_metric.pth` (2.75 GB) | Video synchronisation | [naver/mast3r](https://github.com/naver/mast3r) | CC BY-NC-SA 4.0, non-commercial |
| `scaled_offline.pth` | Video synchronisation (point tracking) | [facebookresearch/co-tracker](https://github.com/facebookresearch/co-tracker) | CC BY-NC 4.0, non-commercial |
| `dinov2_vitb14_pretrain.pth` | AOI mapping (features) | [facebookresearch/dinov2](https://github.com/facebookresearch/dinov2) | Check the current upstream license |
| `sam2.1_hiera_tiny.pt` | Frame AOI (interactive segmentation) | [facebookresearch/sam2](https://github.com/facebookresearch/sam2) | Apache-2.0 |
| `superpoint_v1.pth` | AOI mapping (keypoints) | [magicleap/SuperPointPretrainedNetwork](https://github.com/magicleap/SuperPointPretrainedNetwork) | Non-commercial research license, **do not redistribute** |
| `superpoint_lightglue_v0-1_arxiv.pth` | AOI mapping (matching) | [cvg/LightGlue](https://github.com/cvg/LightGlue) | Apache-2.0 |
| `yolo26n-seg.pt` | AOI mapping (segmentation) | [Ultralytics](https://github.com/ultralytics/ultralytics) | AGPL-3.0 |
| `best.pt` (BDD100K driving classes, "bdd100k_yolo26s") | YOLO semantic AOI (vehicles, traffic signs, ...) | [dronefreak/bdd100k-yolo26s](https://huggingface.co/dronefreak/bdd100k-yolo26s) on Hugging Face (third-party, fine-tuned on BDD100K) | AGPL-3.0 per the model card. The BDD100K training data is licensed for research and non-profit use only. |
| `cutie-base-mega.pth`, `cutie-small-mega.pth` | Optional video object tracking | [hkchengrex/Cutie](https://github.com/hkchengrex/Cutie) | MIT |

The full list with license details is in [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md). Please read the license of each component before you use it, especially for anything beyond non-commercial research.

**Linking the weights.** You do not have to copy files into the repository by hand:

1. Download the files above into any folder on your disk.
2. Start HMET, open **Settings → Models & Weights** (设置 → 模型与权重) and choose **Scan and link** (扫描并关联).
3. HMET checks each file against the SHA-256 manifest and maps the matching ones to the paths it uses. Files that do not match are reported and not used.

If you prefer to place them manually, put each file at the path listed in the manifest, for example `software/assets/checkpoints/aoi_mapping_v3/sam2/sam2.1_hiera_tiny.pt`.

The AOI page shows a "resources incomplete" (资源不完整) badge when something is missing. You can still use every feature whose weights are present.

## 5. Optional: prepare MASt3R's CUDA extension

The pre-built `curope` extension used by MASt3R is tied to one Python/PyTorch/CUDA combination and is not included. If it is missing, MASt3R falls back to a slower code path. To compile it for your setup, build it from the `setup.py` in `software/materials/sync_mapping/mast3r/dust3r/croco/models/curope/` (this needs the CUDA toolkit and the MSVC build tools). This step is optional.

## 6. Optional: offline maps for GPS Epoch

The GPS Epoch page draws the GPS track on satellite map tiles stored locally (MBTiles). No map package is included, because the satellite data is licensed for non-commercial use with attribution. You can use any region of the world: copy an `.mbtiles` file that covers your GPS track into `software/basemaps/` and reopen the page, and HMET picks it up automatically. Where to get map packages, the required format, and a helper script that builds one for a region are described in [software/basemaps/README.md](../software/basemaps/README.md) (currently in Chinese). Without a map package the page still works and shows a "no basemap" notice.

## 7. Start the application

```powershell
conda activate hmet
software\run_hmet.bat
```

`software\run_hmet.bat --check` only checks that the application can be imported.

## Hardware tiers

Synchronisation and AOI mapping choose their configuration from the **free** GPU memory:

| Free GPU memory | AOI mapping tier | What runs |
| --- | --- | --- |
| < 1.5 GiB | not available | Synchronisation and AOI mapping are disabled |
| 1.5 – 2.8 GiB | low | YOLO and DINOv2 on GPU, LightGlue on CPU, SAM2 skipped. YOLO and Photo AOI work (slower). |
| 2.8 – 3.6 GiB | medium | LightGlue also on GPU. Same features, faster. |
| ≥ 3.6 GiB | medium+ / high | SAM2 on GPU as well. **All features, including Frame AOI.** |

The development machine is an i7-12700KF with 32 GB RAM and an RTX 3070 Ti (8 GB), which runs the top tier. A 4 GB card is enough for YOLO and Photo AOI. For long recordings, use the keyframe mode of the synchronisation page: the per-sample full-video mode is more precise but much slower.

## Troubleshooting

- **Cannot create a project / symlink error:** turn on Windows Developer Mode, then try again.
- **`torch.cuda.is_available()` is `False`:** a CPU-only PyTorch was installed. Reinstall a CUDA build as described in section 2.
- **Videos do not play or no frames are read:** `ffmpeg.exe` and `ffprobe.exe` are not found. See section 3.
- **"Resources incomplete" on the AOI page:** some weights are missing or did not match their hash. Run **Scan and link** again and check the file names.
- **Logs:** the log folder can be set with the `HMET_LOG_DIR` environment variable. See [docs/architecture/LOGGING.md](architecture/LOGGING.md).
