# HMET Analyzer AIS Demo Data (60s, Anonymized)

[English](#english) | [简体中文](#简体中文)

## English

### Overview

This is an anonymized 60-second driving recording made with AIS Glasses (Class 4), with a separate video from an external camera. Use it to try HMET Analyzer and learn its workflow. It is a short clip from one longer recording, so it should not be used to draw research conclusions.

| Item | Details |
| --- | --- |
| Record name | `demo_001_20260101_000000_60s` |
| Device type in HMET | `ais_class4` |
| Participants | 1 (`demo_001`) |
| Duration | 60 s; the external video is about 66 s (synthetic UTC start `2026-01-01T00:00:00.000Z`) |
| Gaze data | 7,191 samples, about 120 Hz; both eyes valid in 97.1% of samples |
| Scene video | 1600 × 1200, 1,801 frames, about 30 fps |
| External video | 1920 × 1080, 1,980 frames, about 30 fps (audio removed) |
| Eye videos | 200 × 200, 7,208 frames per eye, about 120 fps |
| GPS | 60 points, about 1 Hz (timestamps shifted to synthetic clock) |
| IMU | No samples; `imu.csv` contains only the header |
| Size | About 95 MB |

### Files

| File | Contents |
| --- | --- |
| `gaze.csv` | Gaze position in the scene video, gaze angles for each eye and both eyes, and validity. Required for import. |
| `scene_frames.csv` | Time and frame number of each scene video frame. Required for import. |
| `scene.mp4` | Scene video from the glasses (anonymized). Required for import. |
| `sceneaction.mp4` | External camera video used on the Sync page (anonymized, no audio). It includes about 3 extra seconds at each end. |
| `samples.csv` | Links each gaze sample to the nearest eye and scene frames, with validity information. |
| `eye_movement.csv` | Device classification: `FIXATION`, `SACCADE` or `PENDING`. |
| `blink.csv` | Eye openness and blink data. |
| `pupil.csv` | Pupil position and size in eye-image pixels, not millimetres. |
| `eye_frames.csv` | Time and frame number of each eye video frame. |
| `left_eye.mp4`, `right_eye.mp4` | Left and right eye videos. |
| `gps.csv` | Position, altitude, accuracy, speed (m/s) and direction. |
| `imu.csv` | IMU header only. |
| `events.csv` | Recording start and stop only. It has no experiment markers. |
| `clock_sync.csv` | Time references at the start and end of the recording. |
| `index.csv`, `index_schema.json` | Index that links the data streams by time, and its rules. |
| `session.json` | Recording, calibration, video and clip information. |
| `save_status.json` | Recording and export status. |
| `pupil_benchmark.json` | Method and quality information for pupil detection. |
| `scene.mp4.json`, `left_eye.mp4.json`, `right_eye.mp4.json` | Frame count and clip information for each video. |

### Time and coordinates

- Fields ending in `_ns` are in nanoseconds. Fields ending in `_ms` are in milliseconds.
- Recording times start at 0, and wall-clock UTC timestamps are shifted to start at `2026-01-01T00:00:00.000Z`. A few scene frames start just before 0 so that early gaze samples can still be matched.
- `timestamp_monotonic_ns` in `gps.csv` uses the rebased elapsed-realtime clock (`t0_elapsed_realtime_ns` in `session.json`). Use `t_rel_sec` to line up GPS with the recording.
- `scene_x_normalized` and `scene_y_normalized` are normalised gaze coordinates in the scene video. Use rows where `binocular_valid` is `1` when valid gaze from both eyes is needed.
- `index.csv` row numbers and video frame numbers start at 0. An empty value means that no valid match was found. It does not mean 0.
- The external video starts at a different time from the glasses recording (about 3 s earlier in this clip). Align the two videos on the Sync page first.

### Anonymization applied

- **Dates, clocks & IDs**: Real UTC timestamps shifted across all CSV/JSON files to `2026-01-01T00:00:00.000Z`, `elapsedRealtimeNanos` rebased consistently, original `record_name` / `session_id` / `analysis_id` / source hashes removed, and MP4 container metadata stripped.
- **Video redaction**: Parking permit and its windshield reflection, infotainment screen text/clock, detected non-ego vehicle license plates, and detected face regions are blurred on both `scene.mp4` and `sceneaction.mp4`. Road signs are left intact for AOI demos. Audio is removed from `sceneaction.mp4`.
- **GPS**: Positions are the real route, kept for the GPS Epoch demo. Only the timestamps are shifted.

### Try it in HMET Analyzer

1. In the HMET Analyzer repository this recording is in `data/recordings/AIS_Demo_Data_60s`; when run from source, `data/` is the workspace, so the recording can be imported from there. Keep all files together in one folder. During import, CSV and other small files are copied into the project, but **videos remain linked to this folder**. Do not move, rename or delete it afterwards.
2. Create a project on the Welcome page and choose this recording.
3. On the **Events** page, view the device's events or detect events again.
4. To use the external video, align it with the scene video on the **Sync** page, then map gaze onto it. Video sync requires an NVIDIA GPU.
5. On the **AOI** page, create AOIs with **Frame** or **YOLO**, map them, and review the results. AOI mapping requires an NVIDIA GPU.
6. Add intervals by hand on the **Epoch** page, or use the GPS route on **GPS Epoch**. This recording has no experiment markers, so intervals cannot be created from markers. The map background for GPS Epoch is set up separately.
7. View the results on the **Statistics** page, or export them from the **Export** page.

See the [installation guide](https://github.com/Tsehao/HMETAnalyzer/blob/main/docs/INSTALL.md) for the components you need and the [user guide](https://github.com/Tsehao/HMETAnalyzer/blob/main/docs/USER_GUIDE.md) for each page.

### Terms of use

- Dataset version 1.0, 2026-12-04.
- This dataset is provided only for trying and learning HMET Analyzer. Do not redistribute it, in whole or in part, or use it for any other purpose, without the author's written permission. The HMET Analyzer software licence does not apply to this dataset.
- The participant agreed to its public release. The data comes from a real person and real traffic, and the GPS track is the real route. Do not use it to identify the participant, vehicles, other people or places.
- The dataset is provided as is, without warranty of any kind.

---

## 简体中文

### 数据简介

这是一段已完成脱敏处理的 60 秒驾驶数据，由 AIS Glasses（Class 4）采集，另有一段外部摄像机视频。数据可用于试用 HMET Analyzer 并熟悉软件的分析流程。它只是一份较长录制中的短片段，不应用来得出研究结论。

| 项目 | 内容 |
| --- | --- |
| 记录名称 | `demo_001_20260101_000000_60s` |
| HMET 中的设备类型 | `ais_class4` |
| 参与者 | 1 人（`demo_001`） |
| 时长 | 60 秒；外部视频约 66 秒（假 UTC 起点为 `2026-01-01T00:00:00.000Z`） |
| 眼动数据 | 7,191 个样本，约 120 Hz；97.1% 的样本双眼数据有效 |
| 场景视频 | 1600 × 1200，1,801 帧，约 30 fps（已脱敏） |
| 外部视频 | 1920 × 1080，1,980 帧，约 30 fps（已脱敏、已去音频） |
| 眼部视频 | 200 × 200，每只眼 7,208 帧，约 120 fps |
| GPS | 60 个点，约 1 Hz（已平移至合成时钟） |
| IMU | 没有数据，`imu.csv` 只有表头 |
| 大小 | 约 95 MB |

### 文件说明

| 文件 | 内容 |
| --- | --- |
| `gaze.csv` | 场景视频中的注视位置、单眼和双眼的视线角度，以及数据是否有效。导入时必需。 |
| `scene_frames.csv` | 场景视频每一帧的时间和编号。导入时必需。 |
| `scene.mp4` | 眼镜拍摄的场景视频（已脱敏）。导入时必需。 |
| `sceneaction.mp4` | 外部摄像机视频，用于“同步”页面，前后各多留约 3 秒（已脱敏、无音频）。 |
| `samples.csv` | 每个眼动样本对应的最近眼部帧和场景帧，以及有效性信息。 |
| `eye_movement.csv` | 设备给出的分类：`FIXATION`（注视）、`SACCADE`（扫视）或 `PENDING`（待定）。 |
| `blink.csv` | 眼睛睁开程度和眨眼数据。 |
| `pupil.csv` | 瞳孔的位置和大小，单位是眼部图像像素，不是毫米。 |
| `eye_frames.csv` | 眼部视频每一帧的时间和编号。 |
| `left_eye.mp4`、`right_eye.mp4` | 左眼和右眼视频。 |
| `gps.csv` | 位置、海拔、精度、速度（m/s）和方向。 |
| `imu.csv` | 只有 IMU 表头。 |
| `events.csv` | 只有录制开始和结束，没有实验标记。 |
| `clock_sync.csv` | 录制开始和结束时的时间参考。 |
| `index.csv`、`index_schema.json` | 按时间关联各类数据的索引及其规则。 |
| `session.json` | 录制、校准、视频和片段信息。 |
| `save_status.json` | 录制和导出状态。 |
| `pupil_benchmark.json` | 瞳孔检测的方法和质量信息。 |
| `scene.mp4.json`、`left_eye.mp4.json`、`right_eye.mp4.json` | 对应视频的帧数和片段信息。 |

### 时间和坐标

- 以 `_ns` 结尾的字段单位是纳秒，以 `_ms` 结尾的字段单位是毫秒。
- 录制相对时间从 0 开始，UTC 时间统一平移至 `2026-01-01T00:00:00.000Z` 起点。少量场景帧略早于 0，用来匹配开头的眼动样本。
- `gps.csv` 中的 `timestamp_monotonic_ns` 已同步平移至合成开机时钟（对应 `session.json` 中的 `t0_elapsed_realtime_ns`）。将 GPS 与录制对齐时，请使用 `t_rel_sec`。
- `scene_x_normalized` 和 `scene_y_normalized` 是场景视频中的归一化注视坐标。需要双眼有效的注视数据时，请使用 `binocular_valid` 为 `1` 的行。
- `index.csv` 中的行号和视频帧号都从 0 开始。空值表示没有找到有效的对应数据，不能当作 0。
- 外部视频和眼镜录制的开始时间不同（本片段中外部视频提前约 3 秒开始），使用前需要在“同步”页面对齐。

### 已执行的脱敏处理

- **时间与元数据**：全部 CSV/JSON 中的真实 UTC 时间已统一平移至 `2026-01-01T00:00:00.000Z`，设备单调时钟同步平移并保持与 `t_rel_sec` 对齐；原始 `record_name`、`session_id`、`analysis_id`、分段清单及原始哈希已清除；MP4 容器元数据已剥离。
- **视频画面**：已对 `scene.mp4` 与 `sceneaction.mp4` 中的停车证及挡风玻璃反光、中控屏文字与时间、非自车车辆车牌区域以及检测到的人脸区域进行不可逆模糊；道路指示牌保持清晰以支持 AOI 演示；`sceneaction.mp4` 音轨已移除。
- **GPS**：位置是真实路线，保留用于 GPS Epoch 演示，只平移了时间。

### 在 HMET Analyzer 中使用

1. 在 HMET Analyzer 仓库中，这份录制位于 `data/recordings/AIS_Demo_Data_60s`；从源码运行时，`data/` 就是工作区，可以直接从这里导入。所有文件要放在同一个文件夹中。导入时，CSV 等小文件会复制到项目中，但**视频仍链接到这个文件夹**。导入后请不要移动、重命名或删除它。
2. 在欢迎页新建项目，并选择这份录制。
3. 在“事件”页面查看设备自带的事件，或重新检测。
4. 如果要使用外部视频，先在“同步”页面将它与场景视频对齐，再把注视点映射到外部视频。视频同步需要 NVIDIA 显卡。
5. 在“AOI”页面用 **Frame** 或 **YOLO** 创建 AOI，然后进行映射并检查结果。AOI 映射需要 NVIDIA 显卡。
6. 在“Epoch”页面手动标注区间，或在“GPS Epoch”页面使用 GPS 路线。这份数据没有实验标记，不能按标记生成区间。GPS Epoch 的底图需要另外配置。
7. 在“统计”页面查看结果，或从“导出”页面导出。

需要下载的组件见[安装说明](https://github.com/Tsehao/HMETAnalyzer/blob/main/docs/INSTALL.zh-CN.md)，各页面的用法见[使用指南](https://github.com/Tsehao/HMETAnalyzer/blob/main/docs/USER_GUIDE.zh-CN.md)。

### 使用条件

- 数据版本 1.0，2026-12-04。
- 这份数据只用于试用和学习 HMET Analyzer。未经作者书面许可，不得再分发全部或部分数据，也不得用于其他用途。HMET Analyzer 的软件许可证不适用于这份数据。
- 参与者已同意公开这份数据。数据来自真实的参与者和道路环境，GPS 轨迹是真实路线。请勿用它识别参与者、车辆、其他人员或具体地点。
- 数据按现状提供，不附带任何保证。
