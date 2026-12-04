**English** · [简体中文](USER_GUIDE.zh-CN.md)

# User guide

This guide walks through a full analysis from raw eye-tracker recordings to exported statistical datasets, documents expected input structures, and tours each screen in HMET Analyzer (`v0.1.7-beta`).

The interface supports both **English** and **Simplified Chinese (简体中文)**, selectable at any time from **Settings → Interface**.

## 1. Typical workflow

1. **Create or open a project** from the Welcome page and select your recordings.
2. **Inspect overview & lineage** in **Project → Overview**, or manage derived artifacts with the **Manage data…** causal tree drawer.
3. **Sync** (optional): align the eye tracker's scene video with a high-definition external camera and project gaze samples onto it.
4. **Events**: compute fixations, saccades, and blinks (accelerated by Rust kernels when available) or inspect vendor native events.
5. **AOI**: define areas of interest (Frame or YOLO), run batch mapping, and verify or adjust decisions fixation by fixation in Review.
6. **Epoch / GPS Epoch**: define experiment factors/levels and label time intervals directly on the timeline or via offline map geofences.
7. **Results → Statistics & Export**: select conditions and metrics, run pre-export checks, and export CSV/Parquet tables with a data dictionary and SPSS syntax.

Long-running jobs run asynchronously via the **Run Monitor** drawer/page while original source recordings remain untouched.

## 2. Interactive onboarding guide

<img src="images/onboarding-guide.png" alt="Interactive spotlight onboarding guide" width="760">

Every major page ships with an interactive spotlight walkthrough on first visit:

- **Step through controls:** Click **Next** / **Previous** or press the `Right` / `Left` arrow keys; press `Esc` to close.
- **Dismiss preferences:** Tick **Don't show again on this page** to silence only the current page's tour, or **Skip all tips** to turn off automatic tours across all pages.
- **Replay anytime:** Press `F1` on any page or toggle onboarding tours back on under **Settings → Interface**.

## 3. Input data & project layout

### Supported devices

| Device | Adapter | Minimum required files |
| --- | --- | --- |
| AIS Glasses (Class 4), Ningbo GravityXR | `ais_class4` | `gaze.csv`, `scene_frames.csv`, `scene.mp4`. Optional files (pupil, blink, IMU, events, GPS) are preserved automatically. |
| Sol Glasses, Ganzin (Taiwan) | `sol_glasses` | `gaze_data.csv`, `video_timestamp.csv`, `sceneview.mp4`. |
| MindLink, AdHawk Microsystems | `mindlink` | `meta_data.json`, plus `session-N.mp4` and `gaze_data-N.csv` for each segment. Segments are joined on import; pupil, blink and `gps.csv` files are read when present. Personal fields in `meta_data.json` (name, age, gender, ethnicity) are not imported. |

Any `.mp4` camera recording (head-mounted action camera or dash cam) can serve as the **external camera** for video synchronisation.

### Using another eye tracker

All analysis steps operate on the **HMET canonical data format**. To support another tracker, add an import adapter writing `gaze_samples.parquet`, `events.parquet`, `sample_membership.parquet`, and `markers.parquet`, or [open an issue](../../../issues) with a small sample export. Field definitions are documented in [DATA_FORMAT.md](DATA_FORMAT.md).

### Project folder structure

```text
<project>/
  project.json                    # project identity
  recordings/<recording_id>/
    manifest.json                 # status, adapter version, source summary
    source/                       # read-only snapshot; videos are relative symlinks
    gaze_samples.parquet          # canonical gaze table
    derived/                      # versioned analysis runs & .trash staging
      events/  aoi/  mk/  e2/  data_management_index.json
```

## 4. Page tour

The collapsible left sidebar organises screens into **Project** (`Overview`, `Recordings`, `Import`), **Analysis** (`Events`, `Sync`, `AOI`, `Epoch`, `Run Monitor`), **Results** (`Statistics`, `Export`), and **Settings**. Press `Ctrl+B` to collapse or expand the rail, `Ctrl+K` for quick search, and click the task pill in the top-right bar to inspect active background jobs.

### Welcome

<img src="images/home.png" alt="Welcome page" width="760">

- **New project:** pick a workspace root and recordings to create a project.
- **Open project:** open an existing `project.json` folder.
- **Recent projects:** jump directly back into recent workspaces.

### Overview & Data management lineage tree

<img src="images/data-lineage.png" alt="Data management causal lineage tree in Overview" width="760">

- View KPI progress cards, per-recording pipeline status (`Import → Events → Sync → AOI → Epoch`), gaze validity distribution, and recent activity.
- Click **Manage data…** in the top header to open the **Data management** drawer. It visualises each recording's causal lineage (`Recording → Sync → Events → AOI → Epochs`) as an interactive draggable tree:
  - **Protected assets** (`Original scene`, `Vendor native events`, `Vendor native markers`) are locked and cannot be deleted.
  - **Derived branches** (time alignments, synced videos, computed event runs, AOI V3 mappings, AOI review revisions, Epoch runs, and per-recording statistics) can be trashed individually or cascaded cleanly into `.trash`.
  - **Time alignment** covers the recording's automatic and confirmed results, so they are deleted together. Synced datasets that have their own copy of the alignment stay usable. **Sync leftovers** are files of datasets that were already deleted.
  - Use **Exclude from project** to detach a recording from project analysis without deleting original camera files.

### Events

<img src="images/event-detection.png" alt="Events page" width="760">

- Preview scene video with **Gaze** and **Gaze trail** overlays and switch between **Device native** events and **Recompute** runs.
- Set the **angular-velocity I-VT** threshold in deg/s (100 deg/s by default), choose preprocessing (remove blinks or gaze outside the frame, smooth the data, and fill short gaps), and batch-run across checked recordings.
- Inspect the fixation duration histogram, saccade main sequence plot, and multi-lane timeline (`Fixation`, `Blink`, `Saccade`).

### Sync

<img src="images/sync.png" alt="Sync page" width="760">

- Side-by-side **Scene camera** and **External camera** players with **Lock sync**, single-frame stepping, and gaze overlays.
- If no external video is found under the recording's names, **Import external video…** on the external pane lets you choose the file once. It has to be inside the data folder, like the recordings.
- **Time alignment:** run automatic alignment (`30 s` / `60 s` / `120 s` / `Full` range with optional drift compensation) or set manual start frames.
- **Gaze mapping:** select an event source and project gaze/events onto the high-definition camera video using keyframe or dense spatial mapping.

### AOI (Define & Review)

<img src="images/aoi-define.png" alt="AOI Define page" width="760">

- **AOI Define:** create AOIs using **Frame** (SAM2 click segmentation), **Photo** (mark the object in its photos; two or more photos train a YOLO model that you confirm before mapping), or **YOLO** (BDD100K driving categories), tune coverage/candidate/score thresholds, and run V3 propagation across selected recordings.
- **AOI Review:** step fixation by fixation to accept, reassign, or reject automated AOI matches; every edit is stored as a non-destructive revision while keeping original model predictions intact.

### Epoch (Labels & GPS Epoch)

<img src="images/epoch.png" alt="Frame Epoch page" width="760">

- **Frame Epoch:** add or remove project-wide factors and levels with **+** and the minus in the Factor and Level lists, define start/end frames directly on the timeline, or convert imported experiment markers into intervals.

<img src="images/gps-epoch.png" alt="GPS Epoch page" width="760">

- **GPS Epoch:** inspect synchronised vehicle trajectories on offline satellite or road maps (`software/basemaps/`), draw polygon/circle geofences bound to experimental factor levels, monitor live scene picture-in-picture, and auto-generate epochs across recordings. See [INSTALL.md](INSTALL.md#7-optional-offline-maps-for-gps-epoch) for map setup.

### Results (Statistics & Export)

- Review project-level descriptive metrics across recordings and factors (`Results → Statistics`).
- Use the export wizard (`Results → Export`) to pick conditions, metric subsets (22 fixation, blink, and AOI dwell/entry/transition metrics), and cell granularity, inspect pre-generation checks, and export CSV/Parquet datasets alongside a data dictionary, `provenance_manifest.json`, and `analysis.sps` for SPSS.
