# 数据文件、列名与单位

本篇回答“某个数在哪个文件、哪一列、什么单位”这类问题。完整的列清单、类型和连接规则见 `docs/DATA_FORMAT.zh-CN.md`。

## 注视点坐标的单位和原点

注视点坐标是场景视频的像素坐标，列名 `gaze_x_px`、`gaze_y_px`，单位 `px`。坐标系固定为 `scene_camera_raw_pixel`：原点在场景视频画面左上角，`x` 向右增大，`y` 向下增大。

- `gaze_in_bounds` 为真表示这一样本有效，并且落在画面内（`0 ≤ x ≤ 宽`，`0 ≤ y ≤ 高`）。
- 三维注视方向 `left_gaze_direction_{x,y,z}`、`right_gaze_direction_{x,y,z}` 是无量纲的方向向量；双眼合成的三维注视点 `combined_gaze_point_{x,y,z}_mm` 以 `mm` 为单位，位于场景相机的三维坐标系，不是世界坐标。
- 事件检测页的角速度 I-VT 用三维方向向量计算角速度（`deg/s`），不用像素坐标。

## 时间戳列各自的含义

`gaze_samples.parquet` 里有三类时间：

| 列 | 单位 | 含义 |
| --- | --- | --- |
| `source_timestamp_ms` | ms | 设备时钟时间，来自原始导出文件 |
| `t_session_us` | µs | 会话时间，以场景视频第 0 帧为零点，可以是负数；软件内部的对齐和事件都用它 |
| `scene_frame_timestamp_ms`、`scene_frame_time_us` | ms、µs | 这一样本匹配到的场景视频帧的时间（设备时钟、会话时间） |

- `scene_frame_index` 是匹配到的视频帧号，从 0 开始；`frame_mapping_method` 记录匹配方式，取 `unmapped` 时表示没有匹配到帧，帧相关列为空。
- 视频帧时间表在 `source/video_timestamp.csv`，两列 `timestamp`（设备时钟 ms）和 `frame_index`。
- 软件不假定固定的 120 Hz 采样率或 30 fps 帧率，一律按实际时间戳计算。

## 瞳孔直径在哪一列

瞳孔直径在 `gaze_samples.parquet` 的 `left_pupil_size_mm` 和 `right_pupil_size_mm` 两列，单位 `mm`，是设备校准后的数值，不是像素。设备没有提供或没有校准时，这两列为空（Parquet `NULL`，CSV 空单元格），不会填 0。

统计导出里的瞳孔指标（例如 `pupil_change_rate_mean_mm_s`）由这两列计算，定义见 `software/statistics_and_export.zh-CN.md` 和 `eye_tracking/pupillometry.zh-CN.md`。

## 事件表和导出的 CSV 列

事件检测每次运行写入 `recordings/<录制 ID>/derived/events/<事件运行 ID>/`：

- `events.parquet`：每个注视、扫视或眨眼一行。`event_type` 取 `fixation`、`saccade`、`blink`；`onset_us`、`offset_us`、`duration_us` 是会话时间（µs）；`start_sample_id`、`end_sample_id` 是首尾样本编号。
- `sample_membership.parquet`：样本属于哪个事件（`sample_id`、`event_id`、`event_type`）。从事件找样本要用这张表，不能假定 `start_sample_id` 到 `end_sample_id` 之间全部属于该事件。
- `fixations.csv`：`duration_ms`（ms），注视位置 `position_x`、`position_y`，位置的坐标系和单位写在 `position_coordinate_space`、`position_unit` 两列。
- `saccades.csv`：幅度 `amplitude` 和峰值速度 `peak_velocity`，单位分别写在 `amplitude_unit`、`peak_velocity_unit` 列。
- `blinks.csv`：`onset_us`、`offset_us`、`duration_ms`。

AIS 设备自带事件的原始字段（`vendor_` 开头的列）中，时长单位是 `ms`，幅度是 `deg`，速度是 `deg/s`；其他设备的单位由各自的导入适配器决定。

## 样本编号和原始行号

- `sample_id` 从 0 连续编号，保留原始文件的行顺序，导入时不排序、不去重、不删行。
- `source_row_number` 是该样本在原始注视 CSV 中的行号（从 0 开始，不含表头），用来回查原始数据。
- `(recording_id, sample_id)` 唯一确定一个样本。

## 预处理后的数据存在哪里

预处理不改动 `gaze_samples.parquet`，结果另存为 `derived/preprocessing/<运行 ID>/gaze_samples_processed.parquet`，追加以下列：

- `gaze_x_processed_px`、`gaze_y_processed_px`：处理后的坐标（px）
- `preprocess_valid`：处理后是否有效
- `preprocess_reason`：无效或改动的原因，取 `gaze_invalid`、`gaze_invalid_raw`、`device_blink`、`out_of_frame`、`interpolated`
- `interpolated`：是否为插值补出的样本

## 缺失值怎么表示

缺失值在 Parquet 中是 `NULL`，在 JSON 中是 `null`，在 CSV 中是空单元格。数值 `0`、布尔值 `false` 和枚举值 `unknown` 各有含义，都不代表缺失。例如未校准的瞳孔直径、没有匹配到的视频帧、算法没有给出的事件置信度，都保持为空。

导入时如果缺少必需文件、标识无效或有效样本为零，导入会失败，软件不会补出 0 时间戳或 0 坐标。

## 实验标记（markers）的列

实验标记存放在 `derived/mk/r/<修订 ID>/markers.parquet`，当前生效的修订由 `derived/mk/active.json` 指定，原始标记 CSV 保留在 `raw/` 下。常用列：

- `marker_code`、`marker_label`：标记代码和显示文字（AIS 对应 `event_name`、`event_value`）
- `origin`：来源，取 `import`、`manual`、`backfill`
- `frame_idx`：匹配到的视频帧号，未匹配时为空
- `raw_time_value`、`raw_time_unit`、`raw_clock_domain`：原始时间值、单位（`s`/`ms`/`us`/`ns`）和时钟域
- `tombstone`：逻辑删除标记，删除的标记不会物理移除
