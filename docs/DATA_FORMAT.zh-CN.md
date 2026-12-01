[English](DATA_FORMAT.md) · **简体中文**

# HMET 标准数据格式

HMET Analyzer 将不同眼动仪的原始导出转换为一套统一的数据格式，同步、事件检测、AOI、Epoch 和统计都基于这套格式运行。本文档定义该格式：包含哪些数据、每张表的字段与单位、表之间如何关联，以及数据缺失时软件如何处理。

**版本**：注视采样与眼动事件 schema 为 `1.0.0`，实验标记 schema 为 `1`。AIS 导出格式 `2.1.0` 和 AIS 适配器 `1.2.0` 是各自独立的版本，不可混用。字段类型与列序以[可执行 schema](#10-可执行定义与新设备接入)为准。

## 1. 数据组成

| 数据 | 文件 | 内容 |
| --- | --- | --- |
| 注视采样 | `gaze_samples.parquet` | 每行一个注视采样：时间、场景坐标、有效性、视频帧关联、瞳孔、3D 注视、原厂事件对照 |
| 帧时间表 | `source/video_timestamp.csv` | 场景视频每一帧在设备时钟上的时刻 |
| 眼动事件 | `events.parquet`、`sample_membership.parquet` | fixation / saccade / blink 事件及其成员采样 |
| 事件导出 | `fixations.csv`、`saccades.csv`、`blinks.csv` | 眼动事件的 CSV 视图 |
| 实验标记 | `markers.parquet` | 实验事件，带版本管理 |
| 元数据 | `project.json`、`manifest.json`、`data_management_index.json` | 项目与录制的身份、来源、版本以及数据管理链路缓存 |

## 2. 项目目录与原始文件

```text
<project>/
  project.json                       # 项目身份（目录名可以是项目名称或旧 ID，身份以此文件为准）
  derived/
    data_management_index.json       # 项目级数据管理链路缓存
  recordings/<recording_id>/
    manifest.json                    # 录制状态、适配器与版本、来源摘要
    import_run.json                  # 导入记录
    source_files.json                # 输入文件清单：路径、字节数、文件类型、SHA-256 状态
    media_links.json                 # 视频链接清单：原始路径、链接状态、哈希状态
    source/
      video_timestamp.csv            # 帧时间表：timestamp(ms)、frame_index（均为 int64）
      sceneview.mp4                  # 场景视频入口（相对符号链接）
    gaze_samples.parquet             # 规范注视采样表
    derived/                         # 按任务生成；未运行的任务不会产生对应目录
      preprocessing/<run_id>/        # run.json、gaze_samples_processed.parquet
      events/<event_run_id>/         # run.json、events.parquet、sample_membership.parquet、
                                     # gaze_samples_labeled.parquet、fixations/saccades/blinks.csv
      mk/active.json                 # 按参考数据源指向当前生效的标记版本
      mk/r/<revision_id>/            # manifest.json、markers.parquet、diagnostics.json、raw/
```

- **原始数据只读**：不重新编码视频，不修改源 CSV。
- **导入方式**：视频以相对符号链接引用原始录制，CSV 与 JSON 复制为带校验的快照。创建项目前会检查是否有创建符号链接的权限（Windows 需开启开发人员模式）；没有权限时不创建项目，也不会退回为复制。
- **移动与备份**：项目与原始录制需要整体移动，并保持相对链接，否则视频无法读取。超过 64 MiB 的未知二进制文件会在导入前被拒绝。
- **来源哈希**：`source_files.json` 中的 SHA-256 只描述快照文件。`manifest.json` 中的 `source_summary.source_hash_sha256` 是原始来源的完整哈希，在完整校验完成之前为 `null`、状态为 `pending`，不会用元数据摘要代替。
- **文件格式**：Parquet 为带类型的规范表；CSV 为带表头的 UTF-8 文件，字段可含带引号的逗号和换行；JSON 保存配置、来源与版本。
- **帧时间表**：`frame_index` 从 0 连续递增；`timestamp` 为设备源时钟的毫秒值，可因量化而重复，但必须非递减，不混入 UTC 或其他数据流的时钟。

## 3. 通用约定

| 项目 | 约定 |
| --- | --- |
| 行与顺序 | `gaze_samples.parquet` 每行对应一个源注视采样，按源行顺序写入，`sample_id` 连续递增；不排序、不去重、不删行。 |
| 采样身份 | `(recording_id, sample_id)` 唯一标识一个采样；`source_row_number` 用于追溯到源文件。设备自带的 ID 只在适配器验证后才用于关联，不与规范序号混用。 |
| 时间 | 会话时间统一为整数微秒（`us`），以规范场景首帧为起点，允许负值。AIS：`t_session_us = (gaze_timestamp_ns − origin_ns) // 1000`，`origin_ns` 为场景首帧毫秒时间 × 10⁶。原始 ns 保留在源 CSV 中，不经浮点转换。UTC、LSL、GPS 与设备时钟不直接相减。 |
| 采样率与帧率 | 不假设固定的 120 Hz 或 30 fps，一律按实际时间戳和视频时间表解释（含可变帧率）。 |
| 2D 坐标 | 坐标空间 `scene_camera_raw_pixel`：原点在左上角，x 向右、y 向下，单位 px。归一化坐标乘以实际视频宽 W 和高 H。`gaze_in_bounds` 要求注视有效且 `0≤x≤W`、`0≤y≤H`；用坐标访问图像数组时需另行检查离散索引 `0..W-1`、`0..H-1`。 |
| 3D 坐标 | 方向分量无量纲，融合点单位 mm，坐标空间为场景相机 3D 空间，不是世界坐标。 |
| 缺失值 | Parquet 用 `NULL`，JSON 用 `null`，CSV 的可空数值为空单元格。数值 0、布尔 false 与事件类型 `unknown` 各有实际含义，不能代替缺失。 |

## 4. 注视采样：`gaze_samples.parquet`

字段按存储顺序列出。基础列始终存在，即使当前设备没有数值，也保留列和正确的类型。`float64` 即 Arrow 的 `double`。

| 字段 | 类型 | 单位 | 可空 | 说明 |
| --- | --- | --- | --- | --- |
| `recording_id` | string | — | 否 | 所属录制 ID |
| `participant_label` | string | — | 否 | 导入时分配的被试标签 |
| `sample_id` | int64 | — | 否 | 录制内从 0 连续递增的规范采样序号 |
| `source_row_number` | int64 | — | 否 | 源注视 CSV 的数据行序号，从 0 起，不含表头 |
| `source_timestamp_ms` | int64 | ms | 否 | 设备源时钟的毫秒值（非 UTC）；AIS 为 `gaze_timestamp_ns` 向下取整 |
| `t_session_us` | int64 | us | 否 | 相对规范场景首帧的会话时间，可为负 |
| `timestamp_occurrence` | int32 | — | 否 | 同一源时间键的出现序号，从 0 起；AIS 按精确 ns 计数，不去重 |
| `gaze_valid` | bool | — | 否 | 原始 2D 注视是否有效 |
| `gaze_x_px`、`gaze_y_px` | float64 | px | 是 | 场景图像中的注视坐标 |
| `gaze_in_bounds` | bool | — | 否 | 注视有效且在图像边界内 |
| `coordinate_space` | enum¹ | — | 否 | 固定为 `scene_camera_raw_pixel` |
| `scene_frame_index` | int64 | — | 是 | 关联的场景视频帧序号，从 0 起 |
| `scene_frame_timestamp_ms` | int64 | ms | 是 | 关联帧在设备时钟上的时刻 |
| `scene_frame_time_us` | int64 | us | 是 | 关联帧相对规范场景首帧的时间 |
| `frame_mapping_method` | enum¹ | — | 否 | 帧关联方法，取值见下文 |
| `frame_mapping_residual_us` | int64 | us | 是 | 帧关联残差 |
| `left_pupil_size_mm`、`right_pupil_size_mm` | float64 | mm | 是 | 已确认单位为毫米的瞳孔尺寸，不填入像素直径 |
| `left_blink_counter_raw`、`right_blink_counter_raw` | int64 | — | 是 | 累计眨眼计数（兼容字段，不是逐帧标记或事件数） |
| `left_gaze_direction_valid`、`right_gaze_direction_valid` | bool | — | 否 | 对应眼的 3D 方向是否可用；设备不支持时为 false |
| `left_gaze_direction_{x,y,z}`、`right_gaze_direction_{x,y,z}` | float64 | 无量纲 | 是 | 相机坐标系下的 3D 注视方向 |
| `combined_gaze_valid` | bool | — | 否 | 双眼融合 3D 点是否可用 |
| `combined_gaze_point_{x,y,z}_mm` | float64 | mm | 是 | 融合注视点在场景相机 3D 空间中的坐标 |
| `vendor_event_type` | enum¹ | — | 是 | 设备事件映射后的采样标签（AIS 可包含由闭眼状态推导的 blink） |
| `vendor_event_number_raw` | int64 | — | 是 | 原厂事件序号，需结合事件类型解释，不是全项目唯一 ID |
| `vendor_timestamp_ms` | int64 | ms | 是 | 对应原厂采样的源时钟 |
| `vendor_gaze_valid` | bool | — | 是 | 原厂对照采样的有效性；`NULL` 表示无对应数据，不等于 false |
| `vendor_gaze_{x,y}_px` | float64 | px | 是 | 原厂对照采样坐标（AIS 当前不填） |
| `vendor_onset_timestamp_ms`、`vendor_offset_timestamp_ms` | int64 | ms | 是 | 原厂事件起止时刻（源时钟，非会话时间） |
| `vendor_duration_raw` | float64 | 设备原单位² | 是 | 原厂事件时长 |
| `vendor_{onset,offset}_position_{x,y}_px` | float64 | px | 是 | 原厂事件起止位置（AIS 当前不填） |
| `vendor_amplitude_raw` | float64 | 设备原单位² | 是 | 原厂事件幅度 |
| `vendor_velocity_raw` | float64 | 设备原单位² | 是 | 原厂事件速度 |
| `vendor_flow_velocity_{x,y}_raw` | float64 | 设备原单位² | 是 | 原厂流速度，单位未统一（AIS 当前不填） |

¹ `enum` 的物理存储为 `dictionary<int8,string>`，逻辑值为字符串。 ² AIS 的时长为 ms、幅度为 deg、速度为 deg/s；其他设备按各自适配器定义，不默认沿用。

`frame_mapping_method` 取值：`video_timestamp_interval`、`source_frame_validated`、`ais_timestamp_fallback`、`unmapped`，也可以是经过验证的记录器方法（如 `host_monotonic_nearest`）。

### AIS 可选扩展（12 列，追加在基础列之后）

仅新版 AIS 表包含这些列，全部为可空 string。读取旧表时不能假定它们存在。

| 字段 | 说明 |
| --- | --- |
| `ais_blink_{left,right}_valid_raw` | 该眼眨眼数据的有效性标记 |
| `ais_blink_{left,right}_open_degree_raw` | 睁眼程度原值，不限定范围 |
| `ais_blink_{left,right}_is_closed_raw` | 闭眼状态（不是完整的眨眼事件） |
| `ais_blink_{left,right}_blink_event_raw` | 设备显式给出的眨眼标记 |
| `ais_blink_{left,right}_close_duration_ms_raw` | 设备给出的闭眼时长（ms，源字符串） |
| `ais_blink_candidate_source` | `explicit_onset_span`：设备显式标记的区间；`valid_closed_state`：由有效闭眼状态推导的候选；非候选为 `NULL` |
| `ais_movement_type_raw` | 设备原始运动分类（FIXATION / SACCADE / PENDING 等），保留 blink 覆盖之前的值 |

前 10 列保留源单元格字符串（如 `"0"`、`"1"`、`""`）。扩展列必须随附 `ais_blink_policy_version` 与 `ais_blink_max_sample_gap_ns` 元数据。

由闭眼状态推导的 blink 候选，要求至少一只眼有效闭合，并按 segment、连续的源 sample_id、正向时间和最大 100 ms 的采样间隔分段。100 ms 是连续性上限，不是生理眨眼时长阈值；闭眼采样数或候选区间数不等于已确认的眨眼次数。

## 5. 眼动事件

### `events.parquet`

每行一个眼动事件，单位为 us。它与设备的实验标记文件 `events.csv` 无关。

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `event_id` | string | 事件 ID，在所属来源或运行内解释 |
| `event_run_id` | string | 持久化的事件运行 ID；来源即时投影无运行时为空串 |
| `algorithm_id` | string | 生成该事件的算法或转换来源 |
| `event_type` | enum | `fixation`、`saccade`、`blink`、`unknown`；schema 另预留 `smooth_pursuit`、`pso`，不代表已有对应检测器 |
| `onset_us`、`offset_us` | int64 | 事件首、末成员采样的会话时间 |
| `duration_us` | int64 | `max(0, offset_us − onset_us)`；0 可以是真实的零时长 |
| `start_sample_id`、`end_sample_id` | int64 | 首、末成员采样的 `sample_id` |
| `confidence` | float64 | 算法置信度，不同算法之间不可直接比较；未提供时为 `NULL` |
| `parameters_sha256` | string | 本次算法参数的 SHA-256 |

事件来源投影可在末尾追加追溯列：`source_project_id`、`source_recording_id`、`source_id`、`source_gaze_sha256`、`event_identity_source`、`vendor_event_number_raw`、`vendor_event_type_raw`、`vendor_onset_timestamp_ms`、`vendor_offset_timestamp_ms`、`event_sequence`（投影内从 1 起的序号）。未生成投影时这些列不存在。

AIS 推导的 blink 候选 `algorithm_id` 为 `ais_valid_closed_state_blink`，设备显式标记的为 `ais_explicit_blink_onset`，两者不能混为一类。

### `sample_membership.parquet`

固定三列且均非空：`sample_id`（int64）、`event_id`（string）、`event_type`（enum）。每行表示一个采样属于一个事件。事件的实际成员以此表为准，不能只按起止区间补入采样。

### 导出文件

| 文件 | 字段 |
| --- | --- |
| `gaze_samples_labeled.parquet` | 检测所用的采样列，另加 `event_type`（string）和 `event_index`（int64）。未归属事件的采样标签为 `NULL`。它不保证包含规范表的全部字段，不能替代 `gaze_samples.parquet`。 |
| `fixations.csv` | `event_id`、`fixation_index`、`onset_us`、`offset_us`、`duration_ms`、`position_x`、`position_y`、`position_coordinate_space`、`position_unit`、`position_method`。位置为有效采样的均值；没有有效坐标时留空，并在 `position_method` 中说明。 |
| `saccades.csv` | `event_id`、`saccade_index`、`onset_us`、`offset_us`、`duration_ms`、`amplitude`、`amplitude_unit`、`peak_velocity`、`peak_velocity_unit`、`kinematics_source`。角度算法为 deg 与 deg/s，像素算法为 px 与 px/s，原厂导出可能标记为 `vendor_raw`。 |
| `blinks.csv` | `event_id`、`blink_index`、`onset_us`、`offset_us`、`duration_ms`；有 AIS 来源信息时追加 `algorithm_id`、`event_identity_source`。 |

`*_index` 为本次运行内、同一类型的序号，从 1 起，不等于设备原始编号。`duration_ms = duration_us / 1000`。

## 6. 实验标记：`markers.parquet`

标记按版本保存在 `derived/mk/r/<revision_id>/`，CSV 原文保存在同目录的 `raw/` 中，`active.json` 按参考数据源指向当前版本。

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `marker_id` | string | 标记 ID，不用 `event_id` 或行号代替 |
| `marker_code` | string | 标记代码（AIS 对应 `event_name`）；为空则写诊断，不伪造 |
| `marker_label` | string | 显示文本（AIS 对应 `event_value`）；缺失为空串 |
| `project_id`、`recording_id` | string | 所属项目与录制 |
| `origin` | string | `import` / `manual` / `backfill` |
| `source_file_sha256` | string | 原始标记文件的 SHA-256；手工标记为空串 |
| `source_row_index` | int64 | 源 CSV 的数据行序号，从 0 起；手工标记为 `NULL` |
| `raw_time_value` | string | 源时间的原始字符串，避免 ns 精度损失 |
| `raw_time_unit` | string | `s` / `ms` / `us` / `ns` |
| `raw_clock_domain` | string | `source_relative` / `recording_clock` / `utc`，不混用 |
| `reference_analysis_source_id` | string | 标记所依附的分析数据源，通常为 `original_scene`；跨数据源须显式映射 |
| `frame_idx` | int64 | 参考视频帧序号，从 0 起；未能定位为 `NULL` |
| `source_relative_time_us` | int64 | 已验证起点下的场景相对时间；未验证时为 `NULL` |
| `pair_key` | string | 实验规则使用的显式配对键；缺失为空串 |
| `note` | string | 备注 |
| `supersedes_marker_id` | string | 被替代的旧标记；无则为 `NULL` |
| `tombstone` | bool | 逻辑删除标志，默认 false |
| `created_at_utc` | string | 带时区的 UTC ISO-8601 时间 |

AIS `events.csv` 的 26 个源字段通过原文件哈希和行号完整保留，字段对照见 [AIS events.csv 字段说明](architecture/AIS_EVENTS_CSV_MAPPING.md)。其中的 UTC / LSL 时间、run 与外部事件 ID 等，并不表示已经换算为统一时钟。自动生成的 AIS 标记只对 `original_scene` 验证时间。

## 7. 数据之间的关联

| 关联 | 方式 |
| --- | --- |
| 采样 → 视频帧 | `gaze_samples.scene_frame_index` = `video_timestamp.csv` 的 `frame_index` |
| 事件 → 采样 | `events.start_sample_id` / `end_sample_id` 指向 `sample_id`；成员关系见 `sample_membership.parquet` |
| 事件 → 导出表 | `fixations.csv`、`saccades.csv`、`blinks.csv` 用 `event_id` 对应 `events.parquet` |
| 标记 → 视频 | `markers.frame_idx` 为参考视频的帧序号；时间换算依赖 `reference_analysis_source_id` |
| 数据 → 原始文件 | `source_row_number`、`source_row_index` 与各文件哈希可追溯到源 CSV |

## 8. 数据缺失时的处理

| 情况 | 处理 |
| --- | --- |
| 必需的源文件缺失、规范身份或主采样时钟不合法、注视源表没有采样 | 转换报错，不写入补造的 0 时间或 0 坐标 |
| 可选测量缺失 | 对应列为 `NULL` |
| 可选的身份或关联出现冲突 | 保留采样，标记为未关联或写入诊断 |
| 采样无效 | 保留该行，`gaze_valid = false`；坐标非空不代表有效 |
| 设备不支持 3D 注视 | 对应的 `*_valid = false`，各分量为 `NULL` |
| 原厂有效性缺测 | `NULL`，不写成 false |
| 采样找不到对应视频帧 | `frame_mapping_method = unmapped`，帧序号、帧时间、残差为 `NULL`；不填成第 0 帧 |
| 没有毫米标定的瞳孔 | 毫米列为 `NULL`；像素值保留在源文件中，不当作 mm 或 mm² |
| 事件算法未给出置信度 | `NULL`，不填 0 |
| 注视点没有有效坐标 | `fixations.csv` 中位置留空，并在 `position_method` 中说明 |
| 无测量的可空数值（CSV） | 留空，不填 0 |
| 派生任务未运行，或缺少某项结果 | 对应文件不存在，视为不可用；统计中不以 0 代替 |

实验标记文件按输入状态处理：

| 状态 | 处理 |
| --- | --- |
| `ABSENT`：没有候选文件 | 不生成实验事件，使用缺省状态 |
| `EMPTY`：有表头、没有事件行 | 写入 0 行但 schema 正确的标记表，不虚构事件 |
| `READY`：解析通过 | 保留原文、规范标记、解释规则与来源；重复的源事件保留为独立记录。能否定位到帧还需检查时间和参考数据源 |
| `PARTIAL`：部分记录或定位有问题 | 保留可解释的记录和异常原文并写诊断；没有已验证时间的记录位置为 `NULL` |
| `INVALID`：零字节、未知或损坏的 schema 等 | 保留原文供修复，报告错误，不虚构事件，也不因此丢弃整条录制 |

## 9. 其他数据

| 数据 | 说明 |
| --- | --- |
| 预处理采样 | `gaze_samples_processed.parquet` 在保留源身份的基础上追加 `gaze_x_processed_px`、`gaze_y_processed_px`（float64, px）、`preprocess_valid`（int8，1 有效、0 无效）、`preprocess_reason`（string，无异常为 `NULL`）、`interpolated`（bool）。`preprocess_reason` 可能为 `gaze_invalid`、`gaze_invalid_raw`、`device_blink`、`out_of_frame` 或 `interpolated`。启用平滑或缺口插值，且有左眼 3D 方向时，还会增加单位向量 `left_gaze_direction_{x,y,z}_processed` 及其有效标记 `left_gaze_direction_valid_processed`。`run.json` 会记录 `algorithm_versions`、平滑和补上的样本数，以及实际使用的插值方法。不覆盖规范表；未运行预处理时这些列不存在。 |
| AIS 瞳孔（像素） | `pupil.csv` 的中心、长短轴、面积等保留在源文件中，通过眼帧身份关联；无标定时规范表的毫米瞳孔列为 `NULL`。 |
| AIS 角度、深度与 filtered_scene 坐标 | 保留在源 CSV 中；规范 2D 注视使用原始场景归一化坐标，不用它们填充规范表的 3D 列或处理后坐标。 |
| AIS GPS、IMU、clock_sync、index | 保留源文件，尚不属于统一注视表。GPS 的 elapsedRealtime 时钟需另行验证；IMU 空表不补出运动数据；LSL 锚为空时不视为已同步。 |
| MindLink 适配（AdHawk） | 支持 `meta_data.json` + 分段文件（`session-*.mp4`、`gaze_data-*.csv`、`pupil_diameter_data-*.csv`、`blink_data-*.csv`、`gps.csv`、`audio-*.aac` 等）。多段视频在导入阶段于原始录制目录无损合并为 `session_merged.mp4`，并通过相对符号链接投影为 `source/sceneview.mp4`；多段注视合并后按 `video_timestamp.csv`（由各段视频帧数与注视帧锚点稳健合成）统一写入 `gaze_samples.parquet`。`Timestamp`（s）换算为 `us`/`ms`，`Image_X/Y` 乘以视频分辨率转为像素坐标，3D 方向矢量保留无量纲，`Gaze_X/Y/Z`（m）× 1000 转为 `mm`，`pupil_diameter_data-*.csv` 填入 `left/right_pupil_size_mm`（mm），`blink_data-*.csv` 标注为 `vendor_event_type = "blink"`。`gps.csv` 保留快照并按 `Elapsed_Ms - meta_data.json/VIDEO[0].start_time_ms` 换算为 `t_session_us`，供 GPS Epoch 对齐使用。 |
| AOI、同步、Epoch、统计结果 | 属于各自带版本和来源的派生数据，不是导入字段。 |

## 10. 可执行定义与新设备接入

字段类型、列序与元数据以下列代码为准：[注视采样 schema](../software/src/headgaze_v01/domain/gaze_schema.py)、[眼动事件 schema](../software/src/headgaze_v01/domain/event_schema.py)、[标记 schema](../software/src/headgaze_v01/domain/marker_schema.py)、[标记模型](../software/src/headgaze_v01/application/marker_models.py)。

**接入新的眼动仪**：编写适配器，把设备的注视采样、场景视频和帧时间戳转换为上述格式，并遵守第 3 节的时间和坐标约定与第 8 节的缺失规则。新增字段或更改单位时，需要同时更新 schema 与适配器版本、查询兼容规则和本文档，不能只改列名。也可以[提交 issue](../../../issues)，附上设备名称和一小段样例导出数据，我们会尽快适配。
