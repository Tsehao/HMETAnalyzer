# User guide

This guide describes a typical analysis from raw recording to exported dataset, the input files HMET Analyzer expects, and what each page does.

> The interface is currently in Chinese. Labels are given here as *English name (界面文字)* so you can find them on screen.

## 1. Typical workflow

1. **Create a project** on the home page and select your recordings.
2. **Sync (同步):** align the eye tracker's scene video with the external high-definition video and project gaze onto it.
3. **Events (事件):** detect or load fixations, saccades and blinks.
4. **AOI:** define areas of interest, run the mapping, then review the result fixation by fixation.
5. **Epoch:** define your experimental factors and label time segments (for example road type). Use **GPS Epoch** to label segments on a map.
6. **Results (结果) → Analysis dataset (分析数据集):** choose conditions and metrics, preview, and export CSV/Parquet files with a data dictionary and SPSS syntax.

Long-running steps run in the background. Every step writes a versioned result next to the recording, and your original files are never modified.

## 2. Input data

### Supported devices

| Device | Adapter | Minimum required files |
| --- | --- | --- |
| AIS Glasses (Class 4), Ningbo GravityXR | `ais_class4` | `gaze.csv`, `scene_frames.csv`, `scene.mp4`. Optional files (pupil, blink, IMU, events, GPS and others) are recognised and kept. |
| Sol Glasses, Ganzin (Taiwan) | `sol_glasses` | `gaze_data.csv`, `video_timestamp.csv`, `sceneview.mp4` |

The **external video** for synchronisation is a normal video file (for example `.mp4`) from a dash cam, a head-worn thumb camera or an action camera.

### Using another eye tracker

All analysis runs on the **HMET standard data format**. To use a device that is not listed, write an adapter that converts its gaze samples, scene video and frame timestamps into that format, or [open an issue](../../../issues) with the device name and a small sample export and we will try to add it. The field-level definition is in [DATA_FORMAT.md](DATA_FORMAT.md) (currently in Chinese). The three core tables are:

- `gaze_samples.parquet`: one row per gaze sample, with unified session time (µs), scene pixel coordinates, frame link, pupil diameter and gaze directions. Missing values are `NULL`, never `0`.
- `events.parquet` and `sample_membership.parquet`: fixations, saccades and blinks and the samples that belong to them, with the algorithm and parameter hash.
- `markers.parquet`: experiment markers, versioned.

### Project layout

```text
<project>/
  project.json                    # project identity
  recordings/<recording_id>/
    manifest.json                 # state, adapter and version, source summary
    source/                       # read-only snapshot; the video is a relative symlink to the original
    gaze_samples.parquet          # canonical gaze table
    derived/                      # versioned results, one folder per run
      events/  aoi/  mk/  e2/
```

A new project is created under `projects/<project name>` inside the selected data folder. The project identity is `project.json`.

## 3. Page tour

The top bar has **Project (项目)**, **Analysis (分析)** and **Results (结果)**. Inside Analysis, the left rail has **Overview (概览)**, **Events (事件)**, **Sync (同步)**, **AOI**, **Epoch** and **Statistics (统计)**. The recording list on the left of each page selects the recording you work on. The button **Select recordings / N / Run (选择记录 / 数字 / 运行)** that appears on most pages runs that step on one or more recordings.

### Home

<img src="images/home.png" alt="Home page" width="640">

- **New project (新建项目):** choose the data folder and recordings, and create a project.
- **Open existing project (打开已有项目):** open a project folder.
- **Recent projects (最近项目):** reopen a project you used before.

### Events (事件检测)

<img src="images/event-detection.png" alt="Event detection page" width="760">

- Video player with **Show gaze (显示注视)** and **Gaze trail (注视拖尾)** overlays.
- **Current event (当前事件)** selects the event source: the device's own events or events computed by HMET.
- **Event detection (事件划分):** **Parameters (参数设置)** opens the detection settings, and **Select recordings / Run** computes fixations, saccades and blinks.
- **Charts (统计图表):** fixation-duration histogram and saccade main sequence, for a quick quality check.
- The timeline shows fixation, blink and saccade lanes; use **Zoom in / out / Fit (放大 / 缩小 / 适应)** to navigate.

### Sync (同步)

<img src="images/sync.png" alt="Sync page" width="760">

- **Eye tracker view (眼动仪视角)** and **External camera view (外部摄像机视角)** are two players with frame counters, step buttons and speed. **Show gaze (显示注视)** and **Gaze trail (显示拖尾)** overlay the gaze, and **Linked playback (同步播放)** plays both videos together.
- **Start-frame alignment and calibration (视频起始帧对齐与校准):** enter the start frame of each video by hand, or let HMET compute it from feature points. **Match range (匹配范围)** limits the part of the video used, and **Long-video drift compensation (长视频漂移补偿)** corrects slow clock drift. **Run (运行)** computes the alignment, and **Confirm (确认)** accepts it. The result shows a confidence value and the frame offset.
- **Mapping parameters (V2 映射参数设置):**
  - *Mapping stage (映射阶段)* selects the pipeline stage.
  - *Output policy (运行输出策略)* is **Standard QA (标准 QA)**, **Result tables (结果表)** or **Fast preview (快速预览)**.
  - *Spatial mapping mode (空间映射模式)*, for example keyframe MASt3R with local optical-flow verification.
  - *RANSAC threshold (P2 RANSAC 阈值)* from strict (0.010) to loose (0.050).
- **Run external video matching (执行外部视频匹配):** choose the *event source (事件来源)*, select recordings and run. Gaze and events are projected onto the external video.

For long recordings use the keyframe mode: the per-sample mode over the whole video is more precise but takes several hours for 30 minutes of video.

### AOI

<img src="images/aoi-define.png" alt="AOI definition page" width="760">

The switch at the top selects **AOI definition (AOI 定义)** or **Mapping review (Mapping 审核)**.

**AOI definition**

- **AOI Library:** **Frame** defines an AOI on a paused video frame with SAM2 point-click segmentation, **Photo** defines it from up to 20 reference photos of the object, and **YOLO** uses the pretrained driving classes (BDD100K), once the weights are linked in Settings. **Repoint** re-places an AOI and **Save AOI** stores it.
- **Run Mapping:** *candidate frame coverage (候选帧覆盖率)*, *maximum candidates per frame (每帧候选上限)*, *minimum match score (最低匹配分)* and *lead margin (领先分差)* control how strict the matching is. **Select recordings / Run** propagates the AOIs over the whole video and writes, for every fixation, the AOI, a confidence and the evidence frames.
- The timeline shows the fixation, saccade and AOI lanes.

**Mapping review**

- Go through the fixations one by one and **accept, modify or reject** the model's decision. Edits are saved as new revisions, and the model's original output is always kept.

### Epoch (Label Epoch)

<img src="images/epoch.png" alt="Epoch labelling page" width="760">

- **Display and state (画面显示与状态):** toggle the *Fixation*, *Mapping*, *semantic annotation (语义注释)* and *Epoch annotation (Epoch 注释)* overlays.
- **Experiment design (实验设计):** **Manage factors and levels (管理因子与水平)** defines your factors, for example *Road: urban, elevated, campus*. The factors are shared by the whole project.
- **Interval labelling (区间标注):** pick the current condition, then **Start labelling current interval (开始标注当前区间)**; the saved intervals are listed below. **Confirm this recording as done (确认本记录完成)** finalises it, and **Go to statistics export (进入统计导出)** opens the results.
- The **GPS Epoch** button at the top right switches to map-based labelling.

### GPS Epoch

<img src="images/gps-epoch.png" alt="GPS Epoch page" width="760">

- Left: the scene video. Right: the **GPS track (GPS 轨迹)** on an offline map. Choose **Satellite (卫星)** or **Road (道路)**, zoom, or **Fit (适应)**. The marker follows the video, and the panel shows speed, heading, accuracy and coordinates.
- The timeline shows fixation, **speed (速度)** and **acceleration (加速度)** lanes. The header shows whether the GPS track is aligned with the video.
- **Interval labelling (区间标注):** choose the condition, press **Take start frame (取起始帧)** and **Take end frame (取结束帧)** at the current video position, then **Save interval (保存区间)**.
- The map needs a local tile package, see [INSTALL.md](INSTALL.md#6-optional-offline-maps-for-gps-epoch).

### Results: analysis dataset (分析数据集)

<img src="images/data-processing.png" alt="Analysis dataset page" width="760">

A three-step wizard: **Records and sources (记录与数据源)**, **Conditions and metrics (条件与指标)**, **Preview and export (数据预览与导出)**.

- **Metric library (指标库):** choose metrics such as fixation count, mean, median and standard deviation of fixation duration, first-fixation latency, blink metrics, and AOI dwell, entries and transitions (22 metrics in total).
- **Dataset structure (数据集结构):** choose the granularity, for example record × factor × level, and see the condition and metric columns and a column preview.
- **Pre-generation checks (生成前检查):** record coverage, experiment design, AOI mapping and source checks, with warnings you can inspect.
- **Generate data preview (生成数据预览)**, then export. The export contains `analysis_cells.csv` and other layouts (CSV/Parquet), a data dictionary, condition table, exclusion and quality reports, `provenance_manifest.json`, and an SPSS syntax file `analysis.sps`. HMET reports descriptive statistics only; it does not run inferential tests.
