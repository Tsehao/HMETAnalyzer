**English** · [简体中文](README.zh-CN.md)

<p align="center">
  <img src="software/src/hmet_analyzer/app/assets/logo.png" alt="HMET Analyzer" width="360">
</p>

# HMET Analyzer

HMET Analyzer is an offline desktop application for analysing **head-mounted eye-tracking recordings of real-world driving**. It combines the glasses' gaze data with a high-definition external camera and GPS tracks, and takes a recording from raw files to fixation-based, AOI-level statistics that are ready for SPSS or any other statistics package.

<p align="center">
  <img src="docs/images/home.png" alt="HMET Analyzer home page" width="860">
</p>

> [!WARNING]
> **Alpha release (v0.1.4).** HMET Analyzer is in an early alpha testing stage. Expect bugs and unfinished features, and expect the interface and data formats to change between versions, so results generated with one version may need to be recomputed after an upgrade. The software does not modify your original recordings, but please keep your own backups and check important results independently before you rely on them. Bug reports and feedback are welcome in [Issues](../../issues).
>
> Windows 10/11 (64-bit) only.

> **License:** non-commercial research use only ([PolyForm Noncommercial 1.0.0](LICENSE)). Bundled third-party components have their own licenses, several of them non-commercial; see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

## Why HMET Analyzer

- **High-definition video synchronisation.** The front camera of a head-mounted eye tracker has a modest resolution. HMET aligns the recording with a second, high-definition camera and projects every gaze sample onto that video. A dash cam or in-car camera works, but a camera worn on the head gives the best match with the driver's view. A thumb camera such as the Insta360 GO 3S or an action camera such as a GoPro are good choices. This matters most in driving: when the car drives from a bright road into an underground car park, or when it gets dark at night, the eye tracker's small front camera loses much of the scene detail and the footage can no longer be analysed, while a separate camera with a better sensor still records what the driver saw.

  <p align="center">
    <img src="docs/images/hmet-setup.jpg" alt="Recording setup: a head-mounted eye tracker and an external high-definition camera (Insta360 GO 3S) worn on a headband" width="760">
  </p>

- **Automatic AOI mapping for driving scenes.** Define areas of interest in the way that suits the object, and HMET maps them across the whole video for every fixation. You then review and correct the result fixation by fixation. See the three approaches below.

  <p align="center">
    <img src="docs/images/aoi-define.png" alt="AOI page: defining areas of interest on a video frame, with the AOI library and mapping settings" width="760">
  </p>

- **Fixation-based statistics.** Event detection (fixation, saccade, blink), AOI dwell, entries and transitions, and 22 metrics grouped by recording, participant, epoch and AOI. Datasets are exported as CSV/Parquet with a data dictionary and an SPSS syntax file. The application reports descriptive statistics only.
- **GPS synchronisation.** Replay the GPS track on an offline map, linked to the video, with speed and acceleration lanes, and label road or scene segments (epochs). GPS is currently read from AIS Glasses recordings. For other eye trackers, GPS can be added by recording it in parallel and synchronising it. A companion Android app for recording GPS is planned and will be released publicly.

  <p align="center">
    <img src="docs/images/gps-epoch.png" alt="GPS Epoch page: scene video, GPS track on a satellite map, and speed and acceleration lanes" width="760">
  </p>

- **Offline and reproducible.** No cloud services. Original recordings are never modified, and every result is stored as a versioned artifact with its parameters and provenance.

## Three ways to define and map AOIs

| Approach | How you define the AOI | Speed | Best for |
| --- | --- | --- | --- |
| **Select it on the video** (Frame AOI) | Pause on any frame and click the object. SAM2 segments it, and HMET tracks and matches it through the whole recording. | Slower | Objects specific to your study (a phone, a dashboard, a particular sign). Highest accuracy. |
| **Match a reference photo** (Photo AOI) | Provide a photo of the object (up to 20 photos can be attached). HMET finds the same object in the video by feature matching. Training a dedicated YOLO model from several photos is planned. | Medium | Objects you can photograph in advance. |
| **Use a pretrained YOLO model** (semantic AOI) | Pick driving categories such as vehicles or traffic signs. HMET uses a pretrained driving detector (YOLO26s trained on BDD100K). Download the weights once and link them in **Settings → Models & Weights**. | Fast | Common road objects across many recordings. Support for more pretrained models is planned. |

The three approaches can be combined in one project. When several of them match the same fixation, the more specific one wins (reference-based results take priority over the generic detector).

## Recommended configuration

Video synchronisation and AOI mapping need an **NVIDIA GPU**. The configuration below is the development machine, on which every feature, including Frame AOI, runs comfortably:

| Component | Recommended |
| --- | --- |
| OS | Windows 10/11, 64-bit |
| CPU | Intel Core i7-12700KF |
| Memory | 32 GB |
| GPU | NVIDIA GeForce RTX 3070 Ti, 8 GB |
| Disk | Space for your original videos plus about 4–6 GB of model weights |

A GPU with 4 GB of memory is enough for YOLO and Photo AOI; Frame AOI needs more free GPU memory. Event detection, epoch labelling and statistics do not need a GPU. Details are in the [installation guide](docs/INSTALL.md#hardware-tiers).

## Quick start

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

The repository does **not** contain model weights, `ffmpeg` or the third-party source trees (SAM 2, DINOv2, LightGlue, Cutie, MASt3R/DUSt3R/CroCo, CoTracker); `fetch_third_party.py` downloads the latter from their upstream projects at pinned revisions. Before using synchronisation and AOI mapping you need to download them from their official sources and link them in the application. The step-by-step guide is in **[docs/INSTALL.md](docs/INSTALL.md)**.

## Documentation

| Document | Contents |
| --- | --- |
| [Installation guide](docs/INSTALL.md) | Environment, PyTorch/CUDA, ffmpeg, model weights, offline maps, hardware tiers, troubleshooting |
| [User guide](docs/USER_GUIDE.md) | Typical workflow, supported devices and input files, tour of every page |
| [Data format](docs/DATA_FORMAT.md) | The HMET standard data format (gaze samples, events, markers); currently written in Chinese |
| [Third-party notices](THIRD_PARTY_NOTICES.md) | Components, licenses and redistribution conditions |

## Other eye trackers

Two devices are supported today: **AIS Glasses (GravityXR Electronics and Technology Co.,Ltd)** and **Sol Glasses (Ganzin Technology)**. All analysis runs on the HMET standard data format, so any other eye tracker can be supported by an adapter that converts its gaze samples, scene video and frame timestamps into that format. If you would like your device supported, please [open an issue](../../issues) with the device name and a small sample export, and we will try to add it as soon as possible.

## Citation

Until a paper and a versioned DOI are available, please cite the GitHub release you used. Citation metadata is in [CITATION.cff](CITATION.cff).
