**English** · [简体中文](USER_GUIDE.zh-CN.md)

# User guide

This guide walks through a full analysis from raw eye-tracker recordings to exported statistical datasets, documents expected input structures, and tours each screen in HMET Analyzer (`v0.2.1-beta`).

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

All analysis steps operate on the **HMET canonical data format**. For a tracker without a built-in adapter (for example Pupil Labs or Tobii), use the **custom import wizard**: on the Welcome page, click **Add unsupported data** under **Create a new project**.

1. **Source:** choose the device family (`Pupil Labs`, `Tobii` or `Other`) and one sample recording folder.
2. **Notice:** custom rules are not officially tested. Tick the box confirming that you will check the converted data yourself.
3. **Mapping:** HMET reads the sample folder and proposes the gaze file, scene video, frame times and the columns for time, gaze point, valid sample and pupils, with their units. When the local AI assistant is on and a chat model is running, the model helps choose; every answer is checked by the program and rows marked **Check** need your attention. You can change any field by hand.
4. **Check and save:** a trial conversion of the first 1,000 samples shows the sample rate, valid share, gaze inside the picture, overlap with the video time and spot-check frames with the gaze drawn on. Blocking problems must be fixed before you can save. Give the device a name and save it.

Saved custom devices appear in **New project** and on the Import page like the built-in devices, and can be renamed, edited or removed later. Imports made with a custom rule always carry a note that the format is not officially supported. You can also write your own import adapter, or [open an issue](../../../issues) with a small sample export. Field definitions are documented in [DATA_FORMAT.md](DATA_FORMAT.md).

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
- **Extra data per recording:** GPS, IMU, external events and an external video can be bound to a recording after import. Click an empty cell in **Pipeline by recording** (or **Bind…** in the Data management drawer), pick the file, map its columns and units, choose how its clock relates to the recording, and check the overlap before binding. A filled cell can be changed, unbound, or applied to other recordings. **Bind extra data…** in the header binds files for many recordings at once with a file name rule such as `{participant}_gps.csv`; by default it only fills recordings that have no such data yet. If a new file would change existing results (GPS Epochs, Epochs made from events, gaze mapping or sync results), you are asked to mark them out of date first. The gaze table and the main scene video stay as imported.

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

## 5. Local AI assistant (optional)

HMET Analyzer can answer questions about the software, eye-tracking methods and the open project with a small language model that runs on your own computer. Nothing is uploaded. The assistant is **off by default**; all analysis works without it.

### Turning it on

1. Open **Settings → AI assistant** and turn on **AI assist** at the top.
2. Under **Local models**, download the **llama.cpp runtime** (Vulkan or CPU build) and one chat model. The chat models are 2.2–6.2 GB each; **EmbeddingGemma 2** (0.3 GB) adds meaning-based search of the documents. The card shows which models suit this computer; a local model is not recommended with less than 12 GB of memory.
3. Under **Model in use**, keep **Automatic** or pick a model, choose the **Context size** (8K by default) and the **Graphics memory limit** (3 GB by default; 0 runs on the processor only), and press **Start**. **Test** next to a model loads it once and reports speed and memory use.

When a sync or AOI job starts, a model that uses the graphics card is stopped to free memory and shows a note; start it again when the job ends.

### Asking questions

With AI assist on, the search field in the top bar becomes **Ask HMET** (`Ctrl+K`). Type a question and press `Enter`; the answer streams into a bubble, with **Stop** and **New chat**.

- **Software and method questions** are answered from the bilingual documents shipped with HMET (page guides, error FAQ, eye-tracking topics). The passages used are listed under **Sources** and numbered in the answer. Without a running model, the bubble lists the matching passages only.
- **Project questions** ("how many recordings", "fixation count of the second recording", "which AOIs are defined") are answered from read-only project data, so the figures come from the project rather than from the model.
- **Actions:** the assistant can open a page at once, or propose event detection for all or the checked recordings. Event detection starts only after you press **Run** on the card under the answer. The assistant cannot change or delete project data.

Small local models can still misread a question or a passage; check important numbers on the page itself. A long answer that reaches the length limit is continued once and otherwise ends with a note.

### Connecting outside AI tools (MCP)

**Settings → AI assistant → External connection** lets tools such as Claude Code or Codex read the open project through the Model Context Protocol while HMET is running. The switch is off by default and needs AI assist to be on. The connection is local only (`http://127.0.0.1:<port>/mcp`, default port 47615), every request needs the access key shown on the card, and the tools are read-only: outside tools can list recordings, events, AOIs, Epochs and statistics and search the documents, but cannot change files, settings or start analyses. Copy buttons give ready-made settings for Claude Code, Codex and other tools; **New key** makes old settings stop working.
