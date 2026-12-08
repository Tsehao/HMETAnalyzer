**English** · [简体中文](README.zh-CN.md)

<p align="center">
  <img src="software/src/hmet_analyzer/app/assets/logo.png" alt="HMET Analyzer" width="360">
</p>

# HMET Analyzer

HMET Analyzer (`v0.2.0-beta`) is an offline desktop application for analysing **head-mounted eye-tracking recordings in naturalistic settings (especially real-world driving)**. It aligns eye-tracker footage with a high-definition external camera and GPS tracks, guides you from raw device exports through event detection, AOI mapping, manual review, and epoch labelling, and exports fixation-based statistics ready for SPSS or Python/R pipelines.

<p align="center">
  <img src="docs/images/home.png" alt="HMET Analyzer v0.1.5-beta welcome screen" width="860">
</p>

> [!NOTE]
> **Beta release (`v0.2.0-beta`).** HMET Analyzer has graduated from alpha into beta with a redesigned PySide6/QML desktop interface, interactive onboarding, optional Rust kernels for AOI masks, causal data lineage management, and a Windows installer. Interfaces and derived schemas may still evolve across beta updates; please keep independent backups and cross-check critical research outputs. Bug reports and device requests are welcome in [Issues](../../issues).
>
> Windows 10/11 (64-bit) only.

> **License:** Non-commercial research use only ([PolyForm Noncommercial 1.0.0](LICENSE)). Bundled third-party components have their own licenses, several of them non-commercial; see [THIRD_PARTY_NOTICES.md](docs/THIRD_PARTY_NOTICES.md).

## What's new in v0.2.0-beta

`v0.2.0-beta` adds an optional **local AI assistant**. With it switched on in Settings, the search field becomes **Ask HMET**: a model running on your own computer (llama.cpp with Granite, Gemma, Qwen or Nemotron) answers questions about the software and eye-tracking methods from the bundled English and Chinese documents, with numbered sources, and reads counts and statistics from the open project without changing it. It can open pages and propose event detection, which runs only after you confirm. Outside tools such as Claude Code or Codex can read the open project through a local, read-only MCP connection. Trackers without a built-in adapter (for example Pupil Labs or Tobii) can be imported with the new **custom import wizard**, and GPS, IMU, external events and external videos can be bound to recordings after import. The pupil change measure is now a rate in mm/s (`pupil_change_rate_mean_mm_s`), so datasets made with earlier versions should be rebuilt. The release also includes the unpublished 0.1.8/0.1.9 interface work. See the [changelog](docs/CHANGELOG.md).

## What's new in v0.1.7-beta

`v0.1.7-beta` fixes where gaze lands on synced videos: analysis sources built from a synced video now follow the frame sync map, and GPS Epoch uses the synced video's own clock. Synced sources built with earlier versions must be rebuilt. Gaze transfer is faster by default (MASt3R at FP16 and 384 px), pages load with less freezing, video plays without stutter while gaze loads, Photo AOI has step-by-step tips, and offline maps can be imported as `.mbtiles`. The documents other than the READMEs moved into `docs/`. See the [changelog](docs/CHANGELOG.md).

## What's new in v0.1.6-beta

`v0.1.6-beta` brings back Photo AOI, now with a YOLO model trained on your own photos, lets you add and remove factors and levels directly on the Epoch pages (removing one that is in use asks first and releases what uses it), puts Frame Epoch, GPS Epoch and Review in one tab group, lets you pick the external video by hand on the Sync page, and fixes video playback and PyTorch build selection. See the [changelog](docs/CHANGELOG.md).

## What's new in v0.1.5-beta

`v0.1.5-beta2` adds download fixes: GitHub downloads no longer depend on Windows having GitHub's root certificate, and cancelling no longer waits for the network. See the [changelog](docs/CHANGELOG.md).

1. **Full UI upgrade.** Redesigned all pages on a unified PySide6/QML Graphite/Slate design system with collapsible sidebar navigation, task monitoring, synchronized multi-lane timelines, and runtime English / Simplified Chinese switching.
2. **Interactive onboarding guide.** Built-in per-page spotlight walkthroughs explain key controls step by step (`Left`/`Right` to step, `Esc` to dismiss, `F1` to replay, with per-page and global skip toggles).

   <p align="center">
     <img src="docs/images/onboarding-guide.png" alt="Interactive spotlight onboarding guide" width="760">
   </p>

3. **Rust native acceleration (`hmet_native`).** AOI mask operations (RLE, bounding box/area and IoU) can run in Rust via PyO3 and use NumPy when the compiled extension is not present. Event detection and preprocessing run in Python with NumPy.
4. **Data management lineage tree.** Inspect each recording's processing graph (`Recording → Sync → Events → AOI → Epochs → Statistics`) in the Overview drawer, trace how downstream versions depend on upstream sources, and safely trash obsolete runs while keeping raw recordings and vendor native events protected.

   <p align="center">
     <img src="docs/images/data-lineage.png" alt="Data management causal lineage tree in Overview" width="760">
   </p>

5. **In-app dependency downloads & Windows `.exe` installer.** Missing model checkpoints (SHA-256 verified) and upstream source libraries can now be downloaded inside **Settings → Model checkpoints** after reviewing each component's source and license. A packaged Windows 64-bit `.exe` installer is also available alongside running from source.

Previous release notes from `v0.1.4-alpha` (initial AIS/Sol import, I-VT event detection, MASt3R/CoTracker video sync, Frame/Photo/YOLO AOI mapping, Epoch/GPS Epoch labelling, and statistical export) are preserved in [CHANGELOG.md](docs/CHANGELOG.md#014---2026-10-31-alpha).

## Why HMET Analyzer

- **High-definition video synchronisation.** Head-mounted eye trackers typically carry a modest front camera. HMET aligns the recording with a second high-definition camera (such as an Insta360 GO 3S worn on a headband or a GoPro/dash cam) and projects every gaze sample onto that video. This is critical when driving from bright roads into tunnels or underground car parks, or at night, where the eye tracker's small scene sensor loses detail while the external camera stays clear.

  <p align="center">
    <img src="docs/images/hmet-setup.jpg" alt="Recording setup: a head-mounted eye tracker and an external high-definition camera (Insta360 GO 3S) worn on a headband" width="760">
  </p>

- **Automatic AOI mapping for driving scenes.** Define areas of interest directly on a video frame from your own photos of the object, or via pretrained driving classes, map them across every fixation, and verify or adjust results fixation by fixation.

  <p align="center">
    <img src="docs/images/aoi-define.png" alt="AOI Define page: areas of interest on a scene frame, AOI library, and V3 mapping parameters" width="760">
  </p>

- **Fixation-based statistics & GPS Epoch.** Detect fixations, saccades, and blinks; replay synchronised GPS tracks on offline satellite/road maps with geofences, speed, and acceleration lanes; label experimental epochs; and export 22 descriptive metrics as CSV/Parquet with a data dictionary and SPSS syntax.

  <p align="center">
    <img src="docs/images/gps-epoch.png" alt="GPS Epoch page: offline satellite map with geofences, picture-in-picture scene view, and synced timeline" width="760">
  </p>

- **Offline and reproducible.** No cloud services. Original recordings are read-only and never altered; derived results are stored as versioned artifacts with full parameter provenance.

## Three ways to define and map AOIs

| Approach | How you define the AOI | Speed | Best for |
| --- | --- | --- | --- |
| **Select it on the video** (Frame AOI) | Pause on any frame and click the object. SAM2 segments it, and HMET tracks and matches it through the whole recording. | Slower | Study-specific objects (a phone, dashboard cluster, particular sign). Highest precision. |
| **Use photos of the object** (Photo AOI) | Mark the object in its photos with SAM2. With two or more photos, HMET trains one YOLO model for the project's photo AOIs (a few minutes on a GPU) and you confirm it on frames from the recording; with one photo it uses feature matching. | Fast after training | Objects you can photograph or capture from the video beforehand. |
| **Use a pretrained YOLO model** (semantic AOI) | Pick driving categories such as vehicles or traffic signs (YOLO26s trained on BDD100K). Download once in **Settings → Model checkpoints**. | Fast | Common road categories across many recordings. |

Frame, Photo and YOLO AOIs can run together in one project. When multiple matches hit the same fixation, reference-based AOIs take priority over generic class detections.

## Recommended configuration

Video synchronisation and AOI mapping require an **NVIDIA GPU**. Below is the reference development configuration on which all features (including Frame AOI) run smoothly:

| Component | Recommended |
| --- | --- |
| OS | Windows 10/11, 64-bit |
| CPU | Intel Core i7-12700KF |
| Memory | 32 GB |
| GPU | NVIDIA GeForce RTX 3070 Ti, 8 GB |
| Disk | Space for your original videos plus ~4–6 GB of model weights (and ~3 GB for PyTorch with the `.exe` installer) |

A GPU with 4 GB VRAM runs YOLO and Photo AOI (training used about 3.1 GB in our test); Frame AOI needs at least 3.6 GiB free VRAM. Event detection, epoch labelling, and statistical export run on CPU without a GPU. See [docs/INSTALL.md#hardware-tiers](docs/INSTALL.md#hardware-tiers) for details.

## Quick start

### Option A: Windows installer (`.exe`)

1. Download the `HMETAnalyzer-Setup-0.2.0-beta` installer files from [GitHub Releases](../../releases) (keep `setup.exe` and any `.bin` slices in the same folder) and run setup.
2. Launch **HMET Analyzer**.
3. Open **Settings → Model checkpoints** to download required model weights and third-party runtime dependencies inside the app (internet connection required only for this one-time download; offline linking via **Scan folder…** is also supported).

### Option B: Run from source

Requirements: Windows 10/11 (64-bit), Python 3.11, and an NVIDIA GPU for video synchronisation and AOI mapping.

```powershell
git clone https://github.com/Tsehao/HMETAnalyzer.git
cd HMETAnalyzer
conda create -n hmet python=3.11
conda activate hmet
python software\scripts\fetch_third_party.py
pip install -r requirements-aoi-env.txt
software\run_hmet.bat
```

Neither the repository nor the Windows installer bundles model weights, `ffmpeg`, the `ultralytics` library, or third-party source trees (`SAM 2`, `DINOv2`, `LightGlue`, `Cutie`, `MASt3R/DUSt3R/CroCo`, `CoTracker`). You can fetch upstream components either via `fetch_third_party.py` or inside **Settings → Model checkpoints**. Step-by-step instructions are in **[docs/INSTALL.md](docs/INSTALL.md)**.

**Optional Rust kernels (`hmet_native`).** Building the Rust extension enables Rust versions of AOI mask operations; NumPy is used if it is not built. Event detection and preprocessing do not use it. See [software/native/hmet_native/README.md](software/native/hmet_native/README.md).

### Demo data

[`data/recordings/AIS_Demo_Data_60s`](data/recordings/AIS_Demo_Data_60s) is a 60-second desensitised driving recording from AIS Glasses with an external camera video (about 95 MB), for trying the whole workflow. Download it with the repository, or as a folder from GitHub, and import it on the Welcome page. It may only be used to try and learn HMET Analyzer; see its [README](data/recordings/AIS_Demo_Data_60s/README.md) for the terms.

[`data/recordings/AOI-Demo_Photo_Lib`](data/recordings/AOI-Demo_Photo_Lib) has 22 example photos for trying **Photo** AOIs (about 45 MB), under the same kind of terms; see its [README](data/recordings/AOI-Demo_Photo_Lib/README.md).

## Documentation

All documentation is available in both English and Simplified Chinese:

| Document | Contents | 中文版 |
| --- | --- | --- |
| [Changelog](docs/CHANGELOG.md) | Release notes for `v0.2.0-beta`, `v0.1.7-beta`, `v0.1.6-beta`, `v0.1.5-beta2`, `v0.1.5-beta` and `v0.1.4-alpha` | [更新日志](docs/CHANGELOG.zh-CN.md) |
| [Installation guide](docs/INSTALL.md) | Installer, source setup, PyTorch/CUDA, ffmpeg, in-app weight downloads, offline maps, local AI assistant, hardware tiers | [安装指南](docs/INSTALL.zh-CN.md) |
| [User guide](docs/USER_GUIDE.md) | Workflow, onboarding guide, data lineage management, supported devices and custom import, page-by-page tour, local AI assistant | [使用指南](docs/USER_GUIDE.zh-CN.md) |
| [Data format](docs/DATA_FORMAT.md) | HMET canonical format (`gaze_samples`, `events`, `markers`, lineage metadata) | [数据格式](docs/DATA_FORMAT.zh-CN.md) |
| [Rust native kernels](software/native/hmet_native/README.md) | Building and packaging the `hmet_native` acceleration module | [Rust 原生内核](software/native/hmet_native/README.zh-CN.md) |
| [Offline basemaps](software/basemaps/README.md) | Preparing `.mbtiles` offline maps for GPS Epoch | [离线底图指南](software/basemaps/README.zh-CN.md) |
| [Contributing](docs/CONTRIBUTING.md) | Bug reports, device adapter requests, local dev commands | [参与贡献](docs/CONTRIBUTING.zh-CN.md) |
| [Third-party notices](docs/THIRD_PARTY_NOTICES.md) | Component list, licenses, and redistribution terms | [第三方组件声明](docs/THIRD_PARTY_NOTICES.zh-CN.md) |

## Other eye trackers

Three devices are supported out of the box: **AIS Glasses (GravityXR Electronics and Technology Co., Ltd)**, **Sol Glasses (Ganzin Technology)** and **MindLink (AdHawk Microsystems)**. MindLink recordings split into several segments are joined on import, and their GPS track can be used on GPS Epoch. Because every analysis step operates on the HMET canonical format, adding another tracker only requires an import adapter mapping gaze samples, scene video, and frame timestamps. To request support for another device, please [open an issue](../../issues) with the device model and a small sample export.

## Development tools

AI assistants (Claude, ChatGPT and Antigravity) helped write code, tests and documentation for HMET Analyzer. The author directs the design, checks the results and maintains the software.

## Citation

Until a paper and versioned DOI are published, please cite the GitHub release you used. Citation metadata is provided in [CITATION.cff](CITATION.cff) (also copyable from **Settings → About** inside the app).
