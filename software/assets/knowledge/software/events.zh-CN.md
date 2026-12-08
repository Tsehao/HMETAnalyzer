# 事件检测与数据预处理

## 页面用途与前置条件

事件（Events）页用于从眼动数据中检测**注视点（FIXATIONS）**、**扫视（SACCADES）**和**眨眼（BLINKS）**，也支持直接整理并查看设备自带的原生事件。检测生成的事件结果会作为后续“同步”（Sync）与“AOI”步骤的输入。

运行或预览前需要满足以下前置条件：
- 项目中已导入至少一条录制，且录制目录下存在非空、可读的规范注视表 `gaze_samples.parquet` 以及可用的场景视频 `source/sceneview.mp4`；否则会提示“缺少 gaze_samples.parquet”（gaze_samples.parquet missing）、“gaze_samples.parquet 为空或不可读”（gaze_samples.parquet is empty or unreadable）或“场景视频不可用”（scene video unavailable）。
- 在左侧录制列表（RecordList）中，每条录制会显示状态圆点与摘要，例如“眼动 X% 就绪”（Gaze X% ready）、“原生事件”（Native events）、“事件 · N 次运行”（Events · N run(s)），无可用眼动数据时显示“无眼动数据”（No gaze data）。
- 单击某条录制行仅切换右侧视频和图表预览；真正启动检测前必须在列表左侧**勾选要分析的录制（Check the recordings to analyze）**。

## 事件来源模式与检测器选择

右侧配置栏顶部的**事件来源（Event source）**分段控件提供两种模式：
- **设备原生（Device native）**：直接使用眼动仪原始记录的事件（`vendor` / `vendor_events` 转换器），跳过预处理步骤，因此右侧的“数据预处理”（Preprocessing）折叠区会自动隐藏。若当前录制带有设备原生事件，顶部工具栏的**事件运行（Event run）**下拉框始终将设备原生来源列为第一项供预览。
- **重新计算（Recompute，默认）**：先按设定执行可选的数据预处理，再调用算法检测器重新识别注视点与扫视。

在“重新计算”（Recompute）模式下，**检测器（Detector）**下拉框提供**3D 角速度 I-VT（3D Angular Velocity I-VT / Core 名称 3D Angular Velocity I-VT Detector，`algorithm_id = ivt_angular`）**。软件曾支持的旧版 2D 像素速度检测器 `ivt_spatial` 历史运行仍可在顶部**事件运行（Event run）**下拉框中选中并查看时间轴与图表，但已从检测器选项中移除，不能再发起新的 `ivt_spatial` 运行。

## 3D 角速度 I-VT 与最短注视时长阈值参数

选中 **3D 角速度 I-VT（`ivt_angular`）**后，页面提供两个可调数字步进器（Stepper），另有一项固定后台参数：
- **速度阈值（Velocity threshold，`velocity_threshold_deg_per_sec`）**：单位 `deg/s`。界面默认值为 **`100 deg/s`**，步进器范围为 **`5–1000 deg/s`**，步长为 **`5 deg/s`**。相邻样本间的 3D 视线角速度低于该阈值归为注视点候选，达到或高于该阈值归为扫视候选。核心算法内部默认参考值为 `30.0 deg/s`，但穿戴式场景眼动含头部运动与更高噪声，在真实 AIS 数据上 `30 deg/s` 往往导致注视点过少，因此界面默认设为 `100 deg/s`。
- **最短注视（Min fixation，`min_fixation_duration_ms`）**：单位 `ms`。界面与核心默认值均为 **`60 ms`**，界面步进器范围为 **`10–1000 ms`**，步长为 **`10 ms`**（核心校验范围为 `1–10000 ms`）。持续时间短于该阈值的注视点候选会被丢弃。
- **眼睛选择（`eye_selection`）**：固定为 `"left"`，读取左眼 3D 方向矢量（优先使用投影后的 `scene_ray_{x,y,z}` 或预处理后的 `left_gaze_direction_{x,y,z}_processed`，否则使用原始 `left_gaze_direction_{x,y,z}` 与 `left_gaze_direction_valid`），当前版本不在界面单独开放切换。

## 预处理阶段一：有效性过滤与眨眼去除

在“重新计算”模式下，软件现版本重点通过 I-VT 检测注视与扫视，眨眼事件默认直接沿用设备原生记录，并在预处理第一阶段控制是否从注视检测中剔除。仅在**事件来源（Event source）**设为**重新计算（Recompute）**时，面板下方会显示可折叠的**数据预处理（Preprocessing）**区块（副标题 `有效性 · 平滑 · 缺口` / `validity · smoothing · gaps`），顶部摘要实时显示当前生效配置。

第一阶段**有效性过滤（Validity filter）**为强制开启阶段（无总开关），默认且内置的方法为**设备有效标记（Gaze validity flag，`gaze_valid`）**，仅保留 `gaze_valid == 1` 的样本，其余样本标为无效。该阶段下方提供两项可选排除开关（默认均关闭）：
- **去除画面外的注视点（Remove gaze outside the frame，`exclude_out_of_frame`）**：开启后将超出场景视频分辨率边界的采样标记为无效（`out_of_frame`）。
- **去除设备标记的眨眼（Remove device-labelled blinks，`exclude_blinks`）**：开启后将设备标记为眨眼的采样排除。开启该开关后，下方会出现整数输入框**眨眼前后范围（Blink margin，`blink_padding_ms`）**，单位 `ms`，默认值为 **`0 ms`**，允许范围 **`0–1000 ms`**，用于把每次眨眼前后各该时长内的样本一并去除。

如果后端方法目录未能加载，该区域会显示“方法列表不可用；当前设置以只读方式显示。”（Method list unavailable; showing the current settings read-only.）。

### 眨眼怎么检测

HMET Analyzer 自己不检测眨眼，既不用速度阈值，也不用瞳孔信号。眨眼来自眼动仪在导出数据里写的标记（AIS 设备是闭眼状态和显式眨眼标记，保存在 `ais_blink_*` 列），显示在时间轴的**眨眼（Blink）**轨道和 `blinks.csv` 中。设备没有提供眨眼标记时，软件不会补出眨眼事件。如果不想让眨眼段参与注视检测，打开上面的**去除设备标记的眨眼（Remove device-labelled blinks）**，并设置**眨眼前后范围（Blink margin）**。文献中的眨眼检测方法（例如按瞳孔噪声判定起止点）见 `eye_tracking/event_detection.zh-CN.md`，事件检测页没有内置这些方法。

## 预处理阶段二：平滑滤波与缺口插值

**平滑滤波（Smoothing）**阶段带有独立开关，默认关闭（`平滑已关闭` / `Smoothing off`）。开启后可在下拉框选择五种内置方法：
- **移动平均（Moving average，`moving_average`，默认方法）**与**中值滤波（Median，`median`）**：均包含整数参数**窗口长度（Window length，`window_ms`）**，单位 `ms`，默认 **`20 ms`**，最小值 **`1 ms`**（`≥ 1`）。
- **Savitzky-Golay（`savitzky_golay`）**：包含整数参数**窗口长度（`window_ms`）**（默认 **`60 ms`**，范围 **`1–1000 ms`**）与可选整数**多项式阶数（Polynomial order，`poly_order`）**（默认 **`2`**，范围 **`1–5`**）；窗口内至少需覆盖 `阶数 + 2` 个连续样本。
- **启发式去尖峰（Heuristic peak filter，`heuristic`）**：包含整数参数**前后样本数（Look-ahead，`look_ahead`）**，单位为样本数（`samples`），默认 **`1`**，最小值 **`1`**（`≥ 1`）。
- **One Euro 滤波（One Euro filter，`one_euro`）**：包含三个浮点参数——**最低截止频率（Minimum cutoff，`min_cutoff`）**默认 **`1.0 Hz`**（`≥ 0.001 Hz`）、**速度系数（Speed coefficient，`beta_`）**默认 **`0.007`**（`≥ 0`）、**速度截止频率（Derivative cutoff，`d_cutoff`）**默认 **`1.0 Hz`**（`≥ 0.001 Hz`）。

**缺口插值（Gap interpolation）**阶段同样默认关闭（`缺口插值已关闭` / `Gap interpolation off`）。开启后提供**线性（Linear，`linear`，默认方法）**和**三次样条（Cubic spline，`cubic_spline`）**两种方法，均配置整数参数**最大缺口（Maximum gap，`max_gap_ms`）**，单位 `ms`，默认 **`100 ms`**，最小值 **`1 ms`**（`≥ 1`），超过该时长的缺口保持为空。

## 按单条、勾选或全部录制运行检测

事件检测的批处理范围完全由左侧录制列表（RecordList）的复选框决定，而不是当前高亮预览行：
- **按单条录制运行**：只勾选目标录制的复选框（或先取消其他勾选），再点击底部主按钮。
- **按勾选多条录制运行**：逐条勾选需要的录制，底部的**检测事件（Detect events）**按钮会自动更新为**检测事件 · %1 条录制（Detect events · %1 recording(s)）**，按所选数量依次执行。
- **按全部或筛选后全部录制运行**：列表底部左侧显示当前位置计数，右侧提供快捷按钮**全部（All）**和**清除（Clear）**。配合顶部**搜索录制（Search recordings）**输入框过滤列表后，点击**全部（All）**可一键勾选当前可见的所有录制；点击**清除（Clear）**可清空勾选。

所有参数在点击运行按钮时触发校验（“开始检测时会检查设置” / Settings are checked when detection starts）；若预处理输入框中存在非法数值或超界数值，软件会阻止启动并在对应字段与页脚提示错误。运行期间按钮变为**取消检测 · %1%（Cancel detection · %1%）**，右上角徽章依次反映“就绪”（Ready）、“运行中…”（Running…）、“正在取消…”（Cancelling…）、“完成”（Done）、“已完成但存在问题”（Completed with issues）、“失败”（Failed）或“已取消”（Cancelled）。点击上方**管理版本…（Manage versions…）**可跳转到概览页数据管理抽屉查看历史运行并清理旧版本；点击顶部**下一步：同步 →（Next: Sync →）**可进入同步页（无外接摄像机时可在左侧导航栏直接进入“AOI -> 定义”）。

## 播放检查、三通道时间轴与诊断图表

中央视频舞台用于同步核对视频画面与事件分类。顶部工具栏除了**事件运行（Event run）**选择器外，还提供**注视（Gaze）**与**注视轨迹（Gaze trail）**两个开关芯片（开启注视轨迹后会叠加最近 `500 ms` 内的注视路径），视频左上角显示当前命中事件标签以及“第 XXXXXX 帧 · XX fps”（Frame XXXXXX · XX fps）。下方播放条支持播放/暂停（快捷键 `Space`）、逐帧步进（`Left` / `Right`）、拖动定位以及 `0.5×`、`1.0×`、`2.0×` 倍速切换。

视频下方是多通道**时间轴（Timeline）**，默认时间窗口为 **`6 s`**，包含三条固定泳道：**注视点（Fixation）**、**眨眼（Blink）**和**扫视（Saccade）**。支持使用**放大（Zoom in）**/**缩小（Zoom out）**缩放视图，或单击时间轴任意位置跳转到对应视频时刻；页头统计项同步显示当前所选运行的**注视点（FIXATIONS）**、**扫视（SACCADES）**与**眨眼（BLINKS）**总数。

右侧**最近结果（Last result）**面板展示样本预处理统计（“样本：去除 {count} 个，平滑 {count} 个，补上 {count} 个” / Samples: Removed {count}, smoothed {count}, filled {count}）以及两张诊断图（仅用于页面检查，不修改已保存的数据文件）：
- **注视时长（Fixation duration）**：先按 `均值 ± 3 SD` 剔除异常长短注视，再按 **`50 ms`** 分箱绘制直方图，并标出清洗后的**中位数（Median）**与**均值（Mean）**（单位 `ms`）以及保留比例“已剔除 ±3 SD · %2 个注视中保留 %1 个”。
- **扫视主序列（Saccade main sequence）**：在双对数（log-log）坐标下以 **幅度（Amplitude）** 为横轴、**峰值速度（Peak velocity）** 为纵轴绘制散点（最多等距抽样 900 个点），先在 log10 空间按 `±3 SD` 剔除离群点（“已剔除 ±3 SD（对数）· %2 个扫视中保留 %1 个”），当有效扫视不少于 3 个时绘制拟合曲线 `Vmax * (1 - exp(-A / C))`（**━ 拟合 / ━ Fit**）。

## 结果存储位置与数据格式索引

预处理与事件检测均采用不可变版本化目录，不会覆盖导入时生成的规范采样表 `gaze_samples.parquet`。对于项目 `<project>` 中的每条录制 `<recording_id>`，产物存放在以下位置：
- **预处理草稿配置**：`<project>/recordings/<recording_id>/preprocessing_draft.json`，保存该录制的预处理参数草稿。
- **预处理输出**：`<project>/recordings/<recording_id>/derived/preprocessing/<run_id>/`，包含 `run.json`（记录方法版本、平滑和补全的样本数等）以及 `gaze_samples_processed.parquet`（在保留源身份基础上追加 `gaze_x_processed_px`、`gaze_y_processed_px`、`preprocess_valid`、`preprocess_reason`、`interpolated`，开启平滑或插值且存在左眼 3D 方向时额外写入 `left_gaze_direction_{x,y,z}_processed` 与 `left_gaze_direction_valid_processed`）。
- **事件检测输出**：`<project>/recordings/<recording_id>/derived/events/<event_run_id>/`，包含 `run.json`、`events.parquet`（`onset_us`、`offset_us`、`duration_us` 为整数微秒）、`sample_membership.parquet`（`sample_id`、`event_id`、`event_type` 成员映射）、`gaze_samples_labeled.parquet` 以及 CSV 投影表 `fixations.csv`、`saccades.csv`、`blinks.csv`。

如需将当前结果导出到自定义目录，可使用顶部栏的**导出当前结果（Export current results）**按钮。上述 Parquet 与 CSV 表的完整字段类型、缺失值规则与关联键定义，请查阅项目数据格式规范 `DATA_FORMAT`（`docs/DATA_FORMAT.zh-CN.md` / `docs/DATA_FORMAT.md`）。
