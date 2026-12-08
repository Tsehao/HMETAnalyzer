# Event Detection and Preprocessing

## Page Purpose and Prerequisites

The **Events (`事件`)** page detects **FIXATIONS (`注视点`)**, **SACCADES (`扫视`)**, and **BLINKS (`眨眼`)** from canonical gaze samples, or materializes and inspects device-native vendor events. Downstream **Sync (`同步`)** and **AOI (`AOI`)** steps consume these event runs.

The following prerequisites apply before previewing or running detection:
- The project must contain at least one imported recording with a non-empty, readable `gaze_samples.parquet` and an available scene video (`source/sceneview.mp4`). Missing or unreadable inputs report errors such as `gaze_samples.parquet missing` (`缺少 gaze_samples.parquet`), `gaze_samples.parquet is empty or unreadable` (`gaze_samples.parquet 为空或不可读`), or `scene video unavailable` (`场景视频不可用`).
- In the left `RecordList` (`录制列表`), each recording displays a status dot and summary line such as `Gaze X% ready` (`眼动 X% 就绪`), `Native events` (`原生事件`), `Events · N run(s)` (`事件 · N 次运行`), or `No gaze data` (`无眼动数据`) when no valid gaze is available.
- Clicking a row only loads that recording's video and charts for preview; to run detection, you must tick the checkboxes (**Check the recordings to analyze / 勾选要分析的录制**).

## Event Source Mode and Detector Selection

At the top of the right-hand inspector controls, the **Event source (`事件来源`)** segmented control offers two modes:
- **Device native (`设备原生`)**: Uses the eye tracker's own recorded events (`vendor` / `vendor_events` converter) without preprocessing; the `Preprocessing` (`数据预处理`) section is hidden in this mode. In the top stage toolbar, the **Event run (`事件运行`)** selector always keeps native events as the first preview option when available.
- **Recompute (`重新计算`, default)**: Applies optional gaze preprocessing and runs a gaze event detector to classify fixations and saccades.

In `Recompute` (`重新计算`) mode, the **Detector (`检测器`)** dropdown selects **3D Angular Velocity I-VT (`3D 角速度 I-VT` / Core `3D Angular Velocity I-VT Detector`, `algorithm_id = ivt_angular`)**. Historical runs created by the legacy 2D pixel-based detector `ivt_spatial` remain viewable in the top **Event run (`事件运行`)** dropdown for inspection on the timeline and charts, but `ivt_spatial` is excluded from the **Detector (`检测器`)** list and cannot start new runs.

## 3D Angular Velocity I-VT and Fixation Duration Thresholds

When **3D Angular Velocity I-VT (`ivt_angular`)** is selected, the inspector exposes two numeric steppers alongside one fixed internal parameter:
- **Velocity threshold (`速度阈值`, `velocity_threshold_deg_per_sec`)**: Unit `deg/s`. The UI default is **`100 deg/s`**, with stepper bounds **`5–1000 deg/s`** and step **`5 deg/s`**. Sample pairs with angular speed below this threshold are classified as fixation candidates, and those at or above it as saccade candidates. (While Core's internal schema default is `30.0 deg/s`, wearable scene gaze contains more noise and head motion than screen tracking, where `30 deg/s` leaves too few fixations, so the page defaults to `100 deg/s`.)
- **Min fixation (`最短注视`, `min_fixation_duration_ms`)**: Unit `ms`. Default is **`60 ms`**, with UI stepper bounds **`10–1000 ms`** and step **`10 ms`** (Core schema bounds `1–10000 ms`). Fixation candidates shorter than this duration are dropped.
- **Eye selection (`eye_selection`)**: Fixed to `"left"`, reading 3D direction vectors from `scene_ray_{x,y,z}` or processed `left_gaze_direction_{x,y,z}_processed` when present, or raw `left_gaze_direction_{x,y,z}` and `left_gaze_direction_valid` otherwise; no separate eye selector is exposed in V01.

## Preprocessing Stage 1: Validity Filter and Blink Removal

In **Recompute (`重新计算`)** mode, the current detector classifies fixations and saccades from angular velocity while blink intervals rely on device-recorded labels and are optionally masked here during preprocessing. This collapsible **Preprocessing (`数据预处理`)** section (hint `validity · smoothing · gaps` / `有效性 · 平滑 · 缺口`) sits below the detector settings and shows a live summary of the active pipeline.

The first stage, **Validity filter (`有效性过滤`)**, is always enabled (non-toggleable) and uses the built-in **Gaze validity flag (`设备有效标记`, `gaze_valid`)** method, keeping samples where `gaze_valid == 1` and excluding all others. Two optional exclusion switches are provided (both off by default):
- **Remove gaze outside the frame (`去除画面外的注视点`, `exclude_out_of_frame`)**: Marks samples falling outside the scene video pixel bounds as excluded (`out_of_frame`).
- **Remove device-labelled blinks (`去除设备标记的眨眼`, `exclude_blinks`)**: Excludes samples labelled as blinks by the device. Enabling this switch reveals the integer **Blink margin (`眨眼前后范围`, `blink_padding_ms`)** field in `ms`, default **`0 ms`**, range **`0–1000 ms`**, which also removes that duration before and after each blink.

If the Core method catalogue is unavailable, the section displays `Method list unavailable; showing the current settings read-only.` (`方法列表不可用；当前设置以只读方式显示。`).

### How blinks are detected

HMET Analyzer does not detect blinks itself, neither from the velocity threshold nor from the pupil signal. Blinks come from the labels the eye tracker wrote into its own export (for AIS, the closed-eye state and explicit blink flags kept in the `ais_blink_*` columns). They appear in the **Blink (`眨眼`)** timeline lane and in `blinks.csv`. When the device gives no blink labels, the software does not add any. To keep blinks out of fixation detection, turn on **Remove device-labelled blinks (`去除设备标记的眨眼`)** above and set **Blink margin (`眨眼前后范围`)**. Blink detection methods from the literature, such as pupil-noise based onset and offset, are described in `eye_tracking/event_detection.md` and are not built into the Events page.

## Preprocessing Stages 2–3: Smoothing and Gap Interpolation

**Smoothing (`平滑滤波`)** has an enable switch and is off by default (`Smoothing off` / `平滑已关闭`). When enabled, five built-in methods are available:
- **Moving average (`移动平均`, `moving_average`, default method)** and **Median (`中值滤波`, `median`)**: Both use integer **Window length (`窗口长度`, `window_ms`)** in `ms`, default **`20 ms`**, minimum **`1 ms`** (`≥ 1`).
- **Savitzky-Golay (`savitzky_golay`)**: Uses integer **Window length (`window_ms`)** (default **`60 ms`**, range **`1–1000 ms`**) and optional integer **Polynomial order (`多项式阶数`, `poly_order`)** (default **`2`**, range **`1–5`**); the window must cover at least `poly_order + 2` continuous samples.
- **Heuristic peak filter (`启发式去尖峰`, `heuristic`)**: Uses integer **Look-ahead (`前后样本数`, `look_ahead`)** in `samples` (`样本`), default **`1`**, minimum **`1`** (`≥ 1`).
- **One Euro filter (`One Euro 滤波`, `one_euro`)**: Uses three float parameters—**Minimum cutoff (`最低截止频率`, `min_cutoff`)** default **`1.0 Hz`** (`≥ 0.001 Hz`), **Speed coefficient (`速度系数`, `beta_`)** default **`0.007`** (`≥ 0`), and **Derivative cutoff (`速度截止频率`, `d_cutoff`)** default **`1.0 Hz`** (`≥ 0.001 Hz`).

**Gap interpolation (`缺口插值`)** is also off by default (`Gap interpolation off` / `缺口插值已关闭`). When enabled, **Linear (`线性`, `linear`, default method)** and **Cubic spline (`三次样条`, `cubic_spline`)** are available, each taking integer **Maximum gap (`最大缺口`, `max_gap_ms`)** in `ms`, default **`100 ms`**, minimum **`1 ms`** (`≥ 1`); longer gaps stay empty.

## Running Detection on Single, Checked, or All Recordings

Execution scope is controlled strictly by the checkboxes in the left `RecordList` (`录制列表`), not by the highlighted preview row:
- **Single recording**: Check only the target recording's checkbox before starting.
- **Checked subset**: Check multiple rows; the footer primary button updates to **Detect events · %1 recording(s) (`检测事件 · %1 条录制`)** and runs on all checked recordings.
- **All (or filtered) recordings**: Use the footer shortcuts **All (`全部`)** and **Clear (`清除`)** alongside the **Search recordings (`搜索录制`)** filter box to select or clear all visible rows at once.

Parameters are validated when detection starts (`Settings are checked when detection starts` / `开始检测时会检查设置`); invalid or out-of-range preprocessing inputs block execution with inline and footer error messages. While running, the button switches to **Cancel detection · %1% (`取消检测 · %1%`)** / **Cancel detection (`取消检测`)**, and the status badge tracks `Ready` (`就绪`), `Running…` (`运行中…`), `Cancelling…` (`正在取消…`), `Done` (`完成`), `Completed with issues` (`已完成但存在问题`), `Failed` (`失败`), or `Cancelled` (`已取消`). Click **Manage versions… (`管理版本…`)** to inspect or remove past event runs in the Overview `Data management` (`数据管理`) drawer, or click **Next: Sync → (`下一步：同步 →`)** to proceed (or jump directly to `AOI → Define` / `AOI -> 定义` in the sidebar if no external camera is used).

## Playback Inspection, Multi-Lane Timeline, and Diagnostic Charts

The central stage pairs the scene video with event overlays. Besides the **Event run (`事件运行`)** selector, the toolbar provides **Gaze (`注视`)** and **Gaze trail (`注视轨迹`)** chips (showing a `500 ms` trailing gaze path), while the video overlay displays the active event label and `Frame XXXXXX · XX fps` (`第 XXXXXX 帧 · XX fps`). Transport controls support play/pause (`Space`), frame stepping (`Left` / `Right`), scrubbing, and `0.5×`, `1.0×`, `2.0×` playback speeds.

Below the transport bar, the **Timeline (`时间轴`)** defaults to a **`6 s`** window (`defaultSpan: 6`) across three fixed lanes: **Fixation (`注视点`)**, **Blink (`眨眼`)**, and **Saccade (`扫视`)**. Use **Zoom in (`放大`)** / **Zoom out (`缩小`)** or click along the ruler to seek. Header KPIs show **FIXATIONS (`注视点`)**, **SACCADES (`扫视`)**, and **BLINKS (`眨眼`)** counts for the viewed run.

In the right **Last result (`最近结果`)** inspector, `Samples: Removed {count}, smoothed {count}, filled {count}` (`样本：去除 {count} 个，平滑 {count} 个，补上 {count} 个`) summarizes preprocessing counts above two diagnostic plots (computed for display without altering saved files):
- **Fixation duration (`注视时长`)**: Builds `50 ms` histogram bins after removing durations beyond `mean ± 3 SD` (`Cleaned ±3 SD · %1 of %2 fixations`), displaying **Median (`中位数`)** and **Mean (`均值`)** in `ms`.
- **Saccade main sequence (`扫视主序列`)**: Plots **Peak velocity (`峰值速度`)** against **Amplitude (`幅度`)** on log-log axes (up to 900 evenly sampled points) after removing outliers beyond `±3 SD` in log10 space (`Cleaned ±3 SD (log) · %1 of %2 saccades`), with a fitted curve `Vmax * (1 - exp(-A / C))` (**━ Fit / ━ 拟合**) when at least 3 valid saccades exist.

## Output Locations and Data Format Reference

Preprocessing and event detection write into versioned directories under `<project>/recordings/<recording_id>/` and never overwrite canonical `gaze_samples.parquet`:
- **Preprocessing draft**: `<project>/recordings/<recording_id>/preprocessing_draft.json` stores the recording's draft preprocessing configuration.
- **Preprocessing run outputs**: `<project>/recordings/<recording_id>/derived/preprocessing/<run_id>/` holds `run.json` (recording method versions, smoothed and filled counts) and `gaze_samples_processed.parquet` (appending `gaze_x_processed_px`, `gaze_y_processed_px`, `preprocess_valid`, `preprocess_reason`, `interpolated`, plus `left_gaze_direction_{x,y,z}_processed` and `left_gaze_direction_valid_processed` when smoothing or interpolation is enabled with 3D directions).
- **Event detection run outputs**: `<project>/recordings/<recording_id>/derived/events/<event_run_id>/` holds `run.json`, `events.parquet` (times in `onset_us`, `offset_us`, `duration_us`), `sample_membership.parquet` (`sample_id`, `event_id`, `event_type`), `gaze_samples_labeled.parquet`, and CSV views `fixations.csv`, `saccades.csv`, and `blinks.csv`.

Use **Export current results (`导出当前结果`)** in the top bar to export event artifacts to an external folder. For full column schemas, units, cross-table joins, and missing-data rules, refer to `DATA_FORMAT` (`docs/DATA_FORMAT.md` / `docs/DATA_FORMAT.zh-CN.md`).
