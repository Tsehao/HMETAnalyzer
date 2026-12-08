# 统计分析配置、指标定义与结果导出

## 统计导出设置页：数据来源就绪检查与流程

左侧栏**结果（Results）**分组包含**统计导出设置（Statistics & export settings）**与**导出预览（Export preview）**两个入口，两者共用四步向导页面：**数据来源（Data sources）**、**条件与指标（Conditions & metrics）**、**数据集（Dataset）**与**导出（Export）**。该流程用于构建不可变的 `analysis-dataset/v3` 分析就绪数据集，并在生成时固定每条录制对应的事件运行（Event run）、分析来源（原厂视频或同步外部视频）、已发布的 AOI 复核修订以及已发布的 Epoch 修订。

在第一步**数据来源（Data sources）**中，**录制就绪情况与统计资格（Recording Readiness & Statistical Eligibility）**表格逐条列出项目录制的状态：**事件（Events）**（`已检测 / Detected` 或 `缺事件 / No events`）、**同步 / 来源（Sync / Source）**（`原厂视频 / Vendor video`、`同步外部 / Synced external` 或 `源异常 / Source issue`）、**AOI 复核（AOI Review）**（`已复核 / Reviewed`、`其他数据源 / Other source`、`待复核 / To review` 或 `未映射 / Not mapped`）与**Epoch 复核（Epoch Review）**（`已发布 / Published`、`草稿 / Draft` 或 `未标注 / No epochs`）。只有事件、分析来源与 Epoch 均通过检查的录制才处于就绪状态并可勾选**纳入（Include）**；若仅有 AOI 未在当前数据源完成复核发布，该录制仍可作为**就绪（基础）（Ready (Base)）**纳入，基础眼动指标可正常计算，但依赖 AOI 的指标会报告 `MISSING`。页面支持**全选就绪项（Select all ready）**、**清除（Clear）**、**刷新状态（Refresh status）**与**前往 Epoch（Go to Epoch）**快捷跳转；完成前两步后，可在**数据集（Dataset）**步骤点击**生成预览（Generate preview）**或**生成数据集（Materialize dataset）**固化 v3 数据集。

## 条件编码、配方预设与 22 项统计指标

第二步**条件与指标（Conditions & metrics）**上半部分展示**条件与因子编码（Conditions & Factor Coding）**，自动读取已纳入录制的已发布 Epoch 设计，并按全设计组合（`ALL_DESIGN_COMBINATIONS`）固定统计单元；若要排除某条录制，需返回**数据来源（Data sources）**取消勾选。页面顶部提供**配方预设（Recipe preset）**下拉框，对应后端 `statistics_registry.py` 中注册的三套预设：**注视描述统计（Fixation descriptives）**（包含 4 项注视次数与时长统计）、**按 Epoch 的 AOI 参与度（AOI engagement by Epoch）**（包含 `aoi_dwell_time_ms`、`aoi_entry_count`、`aoi_transition_count`、`aoi_transition_probability`）以及**自定义配方（Custom recipe）**。

下半部分**指标库（Metric library）**按 `Epoch × AOI` 单元聚合因变量，提供**全选（Select all）**、**清除（Clear）**与分类筛选标签（`All`、`Fixation`、`Saccade`、`Blink`、`AOI engagement`、`Transitions`、`Gaze geometry`、`Pupil`）。当前 v3 指标注册表共冻结 **22 项规范指标**，分为 16 项全局眼动/瞳孔指标与 6 项 AOI 参与度及转移指标；若所选录制缺少某项能力（例如无已固定的注视点到 AOI 复核结果），界面会提示缺少的依赖并在导出单元中如实标记缺失，而不伪造零值。

### 全局眼动、眨眼、视线几何与瞳孔指标（16 项）

`statistics_registry.py` 中的 16 项全局及试次级眼动、视线几何与瞳孔指标按类别定义如下：

- **注视（Fixation，5 项）**：`fixation_count`（`events`，注视事件数）、`fixation_duration_mean_ms`（`ms`，均值）、`fixation_duration_median_ms`（`ms`，中位数）、`fixation_duration_sd_ms`（`ms`，标准差）以及 `first_fixation_latency_ms`（**Time to first fixation (TTFF)**，`ms`）。TTFF 计算从刺激或已保存 Epoch 起始时刻到首次于起始时刻或之后开始的有效注视的潜伏期，排除跨入起始时刻前的延续注视；单元内无此类注视时标记为 `NOT_APPLICABLE`。
- **扫视（Saccade，4 项）**：`saccade_count`（`events`，扫视事件数）、`saccade_duration_mean_ms`（`ms`，平均时长）、`saccade_amplitude_mean_deg`（`degrees`，平均扫视幅度，采用事件起止点角距、视线射线角距或标定内参场景像素角距计算）以及 `saccade_peak_velocity_mean_deg_s`（`deg/s`，对连续视线射线样本做 3 点中值滤波后的单事件峰值速度均值）。当某分析单元内零扫视事件时，`saccade_count` 保留实测值 `0`（状态为 `OBSERVED`），而 `saccade_duration_mean_ms`、`saccade_amplitude_mean_deg` 与 `saccade_peak_velocity_mean_deg_s` 均记为 `NOT_APPLICABLE`（原因 `NO_SACCADE`）。
- **眨眼（Blink，2 项）**：`blink_count`（`events`，眨眼次数）与 `blink_rate_hz`（`Hz`，单位有效持续时间内的眨眼频率）。
- **视线几何（Gaze geometry，2 项）**：`scanpath_length_px`（`px`，按时间排序的有效注视质心连线总长度，`UNMAPPED` 注视仍保留在路径中）与 `gaze_dispersion_px`（`px`，Epoch 内有效场景帧注视样本的总体均方根径向离散度）。
- **瞳孔（Pupil，3 项，v3）**：`pupil_mean_mm`（`mm`）、`pupil_sd_mm`（`mm`）与 `pupil_change_rate_mean_mm_s`（`mm/s`）。三项指标均先对左右眼瞳孔直径做有效性及眨眼/遮挡过滤，并在每个眨眼事件前后额外剔除 **±20 ms** 边缘样本；`pupil_change_rate_mean_mm_s` 进一步仅在眨眼外（含 ±20 ms 边缘）、同一眼别模式且相邻时间间隔不超过采样间隔中位数 `2.5` 倍的连续有效样本对上计算 `|Δp| / Δt` 均值。

### AOI 参与度、转移与径向转移图指标（6 项）

`statistics_registry.py` 中的 6 项 AOI 空间参与度、转移矩阵及图表指标全部依赖已固定的注视级有效 AOI 分配结果（不回退至逐帧 AOI 映射）：

- **AOI 总停留时间（`aoi_dwell_time_ms`，`ms`）**：分配给目标 AOI 的所有唯一有效注视完整时长之和，不包含 AOI 内部的扫视时长。
- **AOI 停留时间占比（`aoi_dwell_proportion`，`ratio`）**：目标 AOI 的注视总停留时间除以全部 AOI（含 `Outside_AOI`，仅排除 `UNMAPPED` 无效注视）的有效注视总停留时间；若单元内无任何已映射注视停留时间，则记为 `NOT_APPLICABLE`。
- **AOI 进入次数（`aoi_entry_count`，`entries`）**：按时间排序的唯一注视 AOI 序列中进入该 AOI 的次数；出现 `UNMAPPED` 注视会打断连续序列。
- **AOI 转移次数与转移概率（`aoi_transition_count`，`transitions`；`aoi_transition_probability`，`probability`）**：按相邻已映射注视 AOI 游程统计有向边 `from_AOI → to_AOI` 的转移频数及转移概率，其中概率分母为从源 AOI（`from_AOI`）发出的全部有向转移总数；这两项指标在导出规范中仅支持全长格式（`fully_long`）边表投影。
- **径向转移图（`aoi_radial_transition_graph`，Radial Transition Graph / RTGCT，`figure`）**：输出带停留时长加权扇区、唯一注视计数和来源归一化转移概率的有向 AOI 转移图谱规格。若当前所选数据来源未提供经验证且已固定的注视点到 AOI 分配，该指标在指标库中置灰禁用；选中并导出数据集时会同步生成 `rtgct_bundle` 图表输出包。

## 导出预览页：格式选项、分布图与单元格状态

第四步**导出预览（Export preview）**左侧为**导出设置（Export settings）**：选择**用途（Target）**（`统计软件 / Statistics software` 或 `报告图表 / Report figures`）、**布局（Layout）**（`长格式（每个 AOI 一行） / Long format (one row per AOI)` 对应 `analysis_ready`，`宽格式 / Wide format` 对应 `psychology_wide`）、**文件格式（File format）**（界面提供 `CSV`、`Excel`、`JSONL` 选项）、**保存位置（Save location）**与**包含溯源文件（Include provenance file）**开关，并展示已纳入录制数、已选指标数及**数据集规模（Dataset size）**，点击**导出分析数据集（Export analysis dataset）**执行导出。右侧上半部分为**导出预览（Export preview）**数据表，下半部分**分布（Distribution）**面板按条件或直方图展示所选**指标列（Metric column）**的**样本数 (N)（Samples (N)）**、**均值（Mean）**、**SD** 与**范围（Range）**。

在后端实现中，界面当前触发的分析数据集导出默认以 `CSV` 主表输出（若勾选了 RTGCT 图表指标则附带 `rtgct_bundle`）；在核心导出引擎（`export_dataset.py`）中，v3 数据集导出包支持长表（`analysis_cells.csv` 与兼容别名 `analysis_long.csv`）、宽表（`analysis_wide.csv` 及变量名映射 `column_map.csv`）、全长审计表（`analysis_fully_long.csv`）、单指标表（`<metric_id>.csv`）、Parquet（`analysis_cells.parquet`、`analysis_wide.parquet`、`analysis_fully_long.parquet`）、SPSS 导入脚本（因未内置 `pyreadstat`，核心层输出配套 CSV 与 `analysis.sps` 语法文件而非二进制 `.sav`）以及 `data_dictionary.csv`、`conditions.csv`、`sources.csv`、`sections.csv`、`exclusion_report.csv`、`unmapped_observations.csv`、`quality_report.csv`、`README.md` 和 `provenance_manifest.json` 溯源清单。

导出数据集严格区分三类核心单元格状态，绝不将无数据伪装成零：`OBSERVED` 表示有效观测（含真实测得的 `0`，如零次注视或零次扫视）；`MISSING` 表示缺少源数据、时间戳或有效性标记（例如 `NO_PUPIL_SOURCE`、`NO_EVENT_SOURCE`、`ZERO_EPOCH_DURATION` 或未标注区间的结构占位行 `no_section`）；`NOT_APPLICABLE` 表示该单元在结构上不适用该统计量（如零扫视时的 `NO_SACCADE`、零注视时的 `NO_FIXATION`、`NO_POST_ONSET_FIXATION`、`INSUFFICIENT_PUPIL_SAMPLES` 或 `UNMAPPED_AOI_NOT_ANALYZED`），此外清单语义还记录 `EXCLUDED` 与 `UNAVAILABLE`。

## 顶部栏“导出当前结果”与完整统计导出对比

软件界面顶部栏右侧提供快捷按钮**导出当前结果（Export current results）**，其定位与**统计导出设置（Statistics & export settings）**／**导出预览（Export preview）**的完整统计导出不同：

- **顶部栏“导出当前结果”**：面向**单条当前打开的录制**，按该录制当前分析页的结果导出**逐样本（per-sample）CSV**，不执行跨录制或按条件聚合。各页面满足以下条件时按钮才可用：
  - **事件检测页（Events）**：仅允许导出已完成的重算事件运行（设备原生自带的 `vendor` / `device_native` 事件不可作为计算结果导出）。
  - **同步页（Sync）**：需要同步映射已完成，且具备有效的 `manifest.json`、`run_status.json` 与 `action_px` 坐标映射 CSV。
  - **AOI 复核页（AOI Review）**：需要存在已发布的 AOI 复核版本，且未复核、待定与暂存注视数均为 `0`（**AOI 定义（AOI Define）**页本身没有可导出的审核结果）。
  - **Epoch 页面（Frame Epoch / GPS Epoch / Epoch Review）**：需要当前分析来源上的 Epoch 修订已保存并定稿（`FINALIZED`）且无未保存草稿，导出时会在逐样本行上附加 `epoch_label`、`epoch_id` 与 `epoch_revision_id`。
- **完整统计导出（Statistics & export settings / Export preview）**：面向**多条就绪录制**，在固化事件、同步、AOI 复核与 Epoch 定稿版本后，按 `Epoch × AOI` 单元聚合 22 项指标，生成宽表/长表分析数据集、单元格状态标记、描述分布预览及可追溯的 `provenance_manifest.json`。
