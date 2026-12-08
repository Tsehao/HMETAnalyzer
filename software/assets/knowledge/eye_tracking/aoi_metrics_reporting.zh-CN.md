# 感兴趣区设计、指标体系与研究报告规范

## 感兴趣区（AOI）设计原则与动态映射

在视觉注意与可用性研究中，当分析目标指向刺激的特定局部（如句子中的关键词、界面按钮、场景物体或人脸五官）时，需划定感兴趣区（area of interest, AOI，又称 ROI）。AOI 的边界划定与面积大小会直接改变统计结果：即便视线落点随机分布，面积更大的 AOI 也会捕获更多注视（Orquin & Holmqvist, 2018）。构建 AOI 应围绕预先设定的研究假设，避免事后反复调整边界，同时在需要比较的实验条件之间匹配 AOI 的绝对像素面积与相对视角大小（Hessels et al., 2016; Carter & Luke, 2020）。

确定 AOI 留白边距（margin）时，需结合设备的空间准确度（accuracy）、头戴式眼镜的佩戴滑移（slippage）及场景相机视差（parallax）。桌面端阅读或精细目标任务常要求验证平均误差低于 `0.30°`、最大误差低于 `0.50°`；头戴式设备在自然活动下的验证误差常达 `0.8°` 或更高，且目标物距离变化会引起视差偏移（详见 `eye_tracking/data_quality_sampling.zh-CN.md` 与 `eye_tracking/head_mounted_natural.zh-CN.md`）。边距过窄会把原本注视目标的偏移样本误判为落出，边距过宽又会混入邻近干扰物，两者都需要依据实测验证误差权衡设定。

参考：Carter & Luke (2020); Hessels et al. (2016); Orquin & Holmqvist (2018)

### 空白区、未映射状态与动态 AOI 映射

在 AOI 分配结果中，必须区分空白背景区（`Outside_AOI`）与未映射无效状态（`UNMAPPED`）。`Outside_AOI` 指经过有效映射且视线明确落于所有预设目标之外的背景或空白区域，这类注视属于有效的注意力非目标分配，因此在计算停留比例时计入分母，并在转移网络中作为独立节点参与统计。`UNMAPPED` 则代表缺失有效坐标、处于失真片段或尚未完成审核确认的注视事件；在 HMET Analyzer 中，`UNMAPPED` 不会参与停留比例分母，也不会作为有效转移节点，而是直接打断连续序列，防止跨越空白期产生虚假的 AOI 跳转。

针对头戴式眼动仪拍摄的动态移动视频，静态矩形框难以跟踪持续位移与形变的目标。HMET Analyzer 在 AOI 页面提供三种动态目标映射路径：基于单帧点击分割的 Frame（SAM2）、基于不少于 `2` 张标注照片训练的 Photo（YOLO），以及内置的预训练 YOLO（BDD100K）交通场景模型。完成自动映射后，研究者可通过逐注视 AOI 审核（AOI Review）锁定固定有效的“注视-AOI”归属关系（pinned effective fixation assignment）；统计导出模块严格读取该锁定结果，不回退使用逐帧投影直接替代事件级统计。

参考：Carter & Luke (2020); Hessels et al. (2016)

## 注视指标与早期/晚期加工解离

注视汇总指标用于衡量整体加工负荷与扫描模式（在 HMET Analyzer 中既可按条件全局统计，也可在启用 AOI 维度时按目标 AOI 过滤计算），系统导出四项基础描述统计：`fixation_count`（注视次数）、`fixation_duration_mean_ms`（平均注视时长，单位 `ms`）、`fixation_duration_median_ms`（注视时长中位数，单位 `ms`）以及 `fixation_duration_sd_ms`（注视时长样本标准差，分母为 `n - 1`，有效注视不足 `2` 个时返回 `NOT_APPLICABLE`）。人类自然注视通常持续 `180–330 ms`，受任务难度和熟练度调节：视觉扫描专家的平均注视时长常长于新手（Brams et al., 2019），字母乱序阅读会同时拉长注视时长并增加注视次数（Rayner et al., 2006），而神经性厌食症患者看人脸时则常出现次数偏多但单次偏短的“过度扫描”（hyperscanning），反映视觉回避策略（Phillipou et al., 2015）。

基于 AOI 的指标按认知加工阶段分为早期指标与晚期指标。早期指标反映初始注意捕获与早期词汇/物体识别，包括首次落入的 AOI、首次注视潜伏期（`first_fixation_latency_ms` / TTFF）与首次注视时长（阅读研究还包括跳读概率与首次通读凝视时间 gaze duration）。晚期指标反映注意维持与二次整合，包括总停留时间（`aoi_dwell_time_ms`）、AOI 内注视次数、进入/重访次数及阅读回视概率。晚期指标与早期指标在计算上存在嵌套共线，例如总停留时间已包含首次注视时长。将两类指标联用可区分“捕获”与“维持”：超重人群观看食物图片时首注视更早且更长，但总停留时间无差异，表现为初始捕获而未维持（Werthmann et al., 2011）；场景中出现违背语义或物理预期的异常物体时，TTFF 不变但总停留时间与注视次数显著升高，表现为维持加工而非优先捕获（Võ & Henderson, 2009）。

参考：Carter & Luke (2020); Brams et al. (2019); Werthmann et al. (2011); Võ & Henderson (2009)

### 首次注视潜伏期（TTFF）与起止判定

在 HMET Analyzer 中，首次注视潜伏期 `first_fixation_latency_ms`（Time to First Fixation, TTFF）定义为从刺激呈现起点或保存的试次（Epoch）起点，到起点之后（`start_us >= onset`）首次发起的注视开始时刻之间的时间差（单位 `ms`）。该计算严格遵循 Holmqvist et al. (2011) §13.1.6 的界定，自动剔除在刺激出现之前就已经开始并延续跨越起点的跨界注视（pre-onset carryover fixations），仅当注视恰好起始于 `onset` 时刻才出现 `0 ms`。研究者需区分“注视级 TTFF”与“原始样本级首次入区时间”：前者以通过事件检测的完整注视起始为准，后者仅看单个采样点何时越过 AOI 边界，更容易受高频噪声或快速掠过样本的干扰。

当分析单元包含多个重复分段（sections）时，系统分别提取各分段内起始于 `onset` 之后的首个符合条件注视的潜伏期，再对有有效潜伏期的分段取算术平均值。若源数据缺失刺激/条件起点时间戳（`stimulus_onset_us`、`condition_onset_us`、`condition_start_time_us` 及分段起止边界均不可用），指标返回 `MISSING`（`ONSET_REFERENCE_UNAVAILABLE`）；若已指定目标 AOI 但未生成有效的锁定 AOI 归属，返回 `MISSING`（`EFFECTIVE_FIXATION_AOI_UNAVAILABLE`）；若时间边界完整但起点之后始终未出现目标注视，则返回 `NOT_APPLICABLE`（`NO_POST_ONSET_FIXATION`）。

参考：Holmqvist et al. (2011); Carter & Luke (2020)

## 扫视、眨眼指标与采样率敏感性

HMET Analyzer 在条件层面导出两项基础扫视时域指标与两项眨眼指标：`saccade_count`（扫视总次数）、`saccade_duration_mean_ms`（平均扫视时长，单位 `ms`）、`blink_count`（眨眼总次数）以及 `blink_rate_hz`（眨眼频率，单位 `Hz`）。在生理特征上，扫视幅度、速度与持续时间遵循主序列（main sequence）关系（Bahill et al., 1975）：阅读中的典型扫视幅度约为 `2°`、耗时约 `30 ms`，自然场景观看中常达 `5°`、耗时 `40–50 ms`。在没有扫视事件的单元格中，`saccade_duration_mean_ms` 返回 `NOT_APPLICABLE`（`NO_SACCADE`）；若事件缺少时长字段则返回 `MISSING`（`SACCADE_DURATION_UNAVAILABLE`）。

`blink_rate_hz` 按眨眼次数除以分析区间并集时长（`represented_seconds`）计算，代表每秒眨眼次数；若并集时长为零，返回 `MISSING`（`ZERO_EPOCH_DURATION`）。与临床或工效学文献常用的“次/分钟（blinks/min）”对照时，需将 `blink_rate_hz` 乘以 `60` 进行换算。关于 I-VT（默认 `100 deg/s`）及眨眼检测的前处理规则，详见 `eye_tracking/event_detection.zh-CN.md`。

参考：Carter & Luke (2020); Bahill et al. (1975)

### 扫视幅度与峰值速度计算口径（HMET）

Holmqvist et al. (2011) §10.2.1 区分了扫视幅度的两种操作定义：Op. 1 计算扫视起点与终点之间的直线欧氏/空间夹角距离，Op. 2 计算扫视实际弯曲轨迹的积分总弧长。HMET Analyzer 的 `saccade_amplitude_mean_deg`（单位 `°`）采用 Op. 1 口径，依次从已验证的角幅度字段、扫视窗内首尾三维视线射线（3D gaze rays）夹角，或结合已标定相机内参矩阵（camera intrinsics）反投影后的场景像素起止点夹角计算。若无扫视事件，状态为 `NOT_APPLICABLE`（`NO_SACCADE`）；若既无已验证度数，又缺乏视线射线与相机内参，则返回 `MISSING`（`SACCADE_AMPLITUDE_INPUTS_UNAVAILABLE`）。

`saccade_peak_velocity_mean_deg_s`（单位 `deg/s`）计算单次扫视内角速度峰值的条件均值。算法要求扫视时间窗内至少包含 `4` 个有效的三维视线射线样本（以形成连续样本段），按采样间隔不大于 `2.5` 倍中位采样间隔（`median_dt_us`）切分连续段，计算相邻样本间的瞬时角速度，并对长度不少于 `3` 个速度点的连续段施加 `3` 点中值滤波（3-point median filter）后取最大值。由于扫视峰值速度对采样率远比注视时长敏感（Mack et al., 2017; Dunn et al., 2023 A4），在 `50 Hz` 等低采样率头戴设备下，单次 `30–50 ms` 的扫视仅含 `2–3` 个样本，不仅容易触发样本不足而缺失，也会系统性低估真实峰值速度。

参考：Holmqvist et al. (2011); Mack et al. (2017); Dunn et al. (2023)

## AOI 停留时间、比例与进入次数

在 HMET Analyzer 中，所有 AOI 指标均基于已锁定的注视级归属（pinned effective fixation AOI）计算，确保分析口径可追溯。`aoi_dwell_time_ms`（单位 `ms`）对应 Holmqvist et al. (2011) §11.4.7 定义的基于注视的总停留时间（Total Dwell Time），即落入目标 AOI 的所有唯一有效注视的完整持续时间之和，不包含两次注视之间的区域内扫视时长。这一口径不同于 §11.4.6 的单次访问凝视时间（single dwell time / gaze duration，仅累加单次连续进入的注视），也不同于直接累加原始样本间隔的样本级停留时间。

`aoi_dwell_proportion`（无量纲比例，范围 `0–1`）将目标 AOI 的 `aoi_dwell_time_ms` 除以所有已映射 AOI 的总有效注视停留时间，其分母包含 `Outside_AOI`，仅排除无效的 `UNMAPPED` 注视。`aoi_entry_count`（进入次数）按分段内时间顺序遍历唯一注视序列，统计视线从其他有效 AOI（或序列起点）切入目标 AOI 的次数：同一 AOI 内的连续多次注视合并计为一次进入，遇到 `UNMAPPED` 时序列中断（`previous` 置空），中断后再次落入同一目标仍计为新的一次进入。在无序列中断且目标至少被访问一次时，重访次数满足 `revisits = entries - 1`；需注意这与汽车驾驶 ISO 15007 标准中把扫视进出时间计入扫视/注视总时长（glance duration）的界定不同。上述三项指标在输入为 `UNMAPPED` 时均返回 `NOT_APPLICABLE`（`UNMAPPED_AOI_NOT_ANALYZED`）。

参考：Holmqvist et al. (2011); Carter & Luke (2020)

### 定向 AOI 转移矩阵与径向转移图（RTGCT）

为了刻画注意在各目标之间的切换路径，HMET Analyzer 导出 `aoi_transition_count`（定向转移次数）与 `aoi_transition_probability`（定向转移概率）。系统在每个分段内按时间顺序扫描有效注视所属 AOI：连续相同 AOI 压缩为单个驻留段，`UNMAPPED` 同样会打断序列以防止跨缺失区间产生伪转移，而 `Outside_AOI` 作为显式节点参与起止转移统计。相邻两个不同有效节点之间构成一条定向边 `from_aoi -> to_aoi`；转移矩阵对角线上的同区自转移（`from_aoi == to_aoi`）严格设为结构零（structural zeros），不计入转移次数。

在导出数据结构上，`aoi_transition_count` 与 `aoi_transition_probability` 位于定向边长表（`fully_long`）中（单元格汇总占位返回 `NOT_APPLICABLE` / `DIRECTED_EDGE_TABLE`）。其中 `aoi_transition_probability` 的分母为起点 `from_aoi` 发出的全部有效转出次数之和；若某节点无任何转出边（`outgoing == 0`），概率状态为 `NOT_APPLICABLE`（`NO_OUTGOING_TRANSITION`）。系统同时提供径向转移图 `aoi_radial_transition_graph`（Radial Transition Graph, RTGCT），基于不可变的条件汇总数据，以扇区角度/面积编码各 AOI 停留时长与唯一注视数，并以有向弦/箭头展示经起点归一化的转移概率。

参考：Holmqvist et al. (2011); Carter & Luke (2020)

## 视线几何与瞳孔汇总指标

在空间扫描几何方面，HMET Analyzer 导出 `scanpath_length_px` 与 `gaze_dispersion_px`（单位均为场景帧像素 `px`）。`scanpath_length_px` 在各分段内按时间顺序连接所有具备有效质心坐标的注视点（包括 `UNMAPPED` 注视），累加相邻注视质心间的欧氏距离；若注视缺少预设质心，则由该注视时间窗内有效样本坐标均值推导。使用该指标时需注意两项局限：其一，较长的试次自然累积更长的路径，比较不同时长条件时宜按秒标准化；其二，头戴式相机随头部转动会造成场景像素坐标整体漂移，使静态注视背景的像素位移也被计入。`gaze_dispersion_px` 计算整个条件试次内所有有效场景帧样本坐标相对于总均值的总体均方根径向离散度（`sqrt(mean((x - mean_x)^2 + (y - mean_y)^2))`，至少需 `2` 个有效样本）。它反映整体浏览空间跨度，不同于衡量眼动仪连续采样噪声的样本间均方根精密度 `RMS-S2S`（详见 `eye_tracking/data_quality_sampling.zh-CN.md`）。

在瞳孔统计方面，HMET Analyzer 导出三项汇总指标：`pupil_mean_mm`（平均瞳孔直径，单位 `mm`）、`pupil_sd_mm`（瞳孔直径样本标准差，单位 `mm`）与 `pupil_change_rate_mean_mm_s`（平均瞳孔变化率，单位 `mm/s`）。计算前会先排除遮挡帧、单眼无效样本以及眨眼区间前后各 `±20 ms`（`20,000 µs`）边缘样本；`pupil_change_rate_mean_mm_s` 进一步要求相邻样本对保持相同的有效眼别组合（同为 `L`、`R` 或 `LR`）且间隔不超过 `2.5` 倍瞳孔中位采样间隔，以计算 `|Δp| / Δt` 的均值。由于瞳孔对光照反射（潜伏期约 `200 ms`）及眼球转动引起的瞳孔透视缩短误差（pupil foreshortening error）远强于认知扩瞳信号，瞳孔测量与基线校正约束详见 `eye_tracking/pupillometry.zh-CN.md`。

参考：Carter & Luke (2020); Dunn et al. (2023)

## 实验效度控制、指标筛选与预注册

高仪器精密度不等于高实验效度。构建有效眼动实验时，必须在对比条件间严格控制视觉混淆因素与认知混淆因素（Orquin & Holmqvist, 2018; Carter & Luke, 2020）。视觉混淆包括刺激复杂度、颜色或物体尺寸引发的视觉显著性（salience）、模糊或亮度降质，以及刺激与 AOI 的面积大小。认知混淆包括熟悉度（低频词或陌生面孔注视更久）、可预测性、语义有意义性、情绪效价及任务指导语差异；例如直接比较柱状图与脑成像图的注视次数时，两者在复杂度、熟悉度和意义性上均失配，无法得出有效归因。

眼动导出软件通常包含大量共线变量，例如商业软件 DataViewer 单份注视报告可输出 `77` 个变量，HMET Analyzer 也输出 `22` 项指标（如扫视幅度越大，扫视时长与峰值速度越高；注视次数与总停留时间高度相关）。对全部指标逐一检验会造成“数据垂钓”（fishing），急剧放大 I 类错误率。研究者应在采集前依据研究问题预设非冗余指标（例如问“何处最先捕获注意”选 `first_fixation_latency_ms`，问“何处获得最多加工”选 `aoi_dwell_time_ms`），对多指标检验实施多重比较校正（如 Bonferroni 校正，即便指标各自独立亦应校正，von der Malsburg & Angele, 2017），并通过研究预注册（preregistration）提前锁定假设与分析方案，以遏制 P 值操纵（P-hacking）和事后编造假设（HARKing）。

参考：Carter & Luke (2020); Orquin & Holmqvist (2018); von der Malsburg & Angele (2017)

## 最低报告规范（2023 版）与开放透明原则

为改善眼动文献方法学细节普遍漏报的现状（Fiedler et al., 2019），Dunn et al. (2023) 联合 `27` 位专家历时三年经三轮德尔菲投票（`47` 名成员从 `69` 条建议中收敛），制定了眼动研究最低报告规范（2023 版），涵盖 `12` 条通用条目（A1–A12）与 `2` 条特定情景条件条目（B1、C1），并约定最长每 `4` 年复审一次（实证依据详见 Holmqvist et al., 2023）。该规范适用于人类与非人灵长类的视频眼动仪、EOG、巩膜线圈、双浦肯野像（DPI）、角膜缘追踪及视网膜成像追踪研究，术语遵循 ISO/IEC Guide 99:2007（VIM），但不重复覆盖瞳孔测量（见 Kelbsch et al., 2019）、头动或眨眼指标，也不替代 CONSORT 或 STROBE 等总体设计清单。作者强调该清单应作为灵活核对框架，根据漏报是否损害可重复性进行评估，而非机械拒稿标准。

配合规范落地，研究者应在论文被试部分明确视力纳入/排除标准（如矫正后正常视力、色盲筛查）、因数据质量或校准失败而被剔除的被试比例与客观门槛，并在 OSF 或 GitHub 等平台开放共享处理脚本、紧凑的眼动数据及 AOI 构建说明，保证分析链路完整可复现。

参考：Dunn et al. (2023); Carter & Luke (2020); Fiedler et al. (2019)

### 通用条目 A1–A6：硬件、采样率与约束

所有眼动研究均应披露以下 `6` 项基础硬件与采集配置，在 HMET Analyzer 中为 AIS Glasses、Sol Glasses、AdHawk MindLink 或自定义导入设备建档时建议同步保留对应元数据：

| 条目 | 报告要素 | 必须披露的核心细节与注意事项 |
|---|---|---|
| A1 | 厂商与型号 | 眼动仪厂商全称、具体型号、厂商所在城市与国家；自研或非商业设备需提供或索引完整硬件设计 |
| A2 | 软件与固件版本 | 校准、采集、刺激呈现及分析软件/固件版本号（如特定 commit 号）；自编脚本需详述功能或开源 |
| A3 | 追踪技术与信号 | 传感原理（如视频红外 CR、EOG、DPI）及原生信号形态（模拟电压、数字坐标或方向），注明单/双眼估计方法 |
| A4 | 原生采样频率 | 报告设备原生采样率（`Hz`）及是否存在不规则采样间隔；重采样归入数据处理步骤说明（动态指标对采样率高度敏感） |
| A5 | 头部运动约束 | 说明自由头动或约束方式（下颌托、前额托、咬合棒、婴幼儿支撑），并评估自由头动对数据可靠性的影响 |
| A6 | 记录眼别 | 明确最终记录并导出的数据来自左眼、右眼还是双眼（与 A3 的内部估计技术相区分） |

参考：Dunn et al. (2023); Mack et al. (2017); Niehorster et al. (2020)

### 通用条目 A7–A12：坐标系、校准、预处理与丢失率

条目 A7–A12 规范坐标定义、采集环境、校准验证及数据清洗透明度（原文 A4 解释中曾笔误将重采样指引至“A12”，实际数据处理步骤均属于条目 A11）：

| 条目 | 报告要素 | 必须披露的核心细节与实操标准 |
|---|---|---|
| A7 | 参数与坐标系 | 列出所有记录参数，写明单位（`°` 或 `px`）、参考系（世界/屏幕或头部中心）、原点 `(0, 0)` 及轴向正负；区分场景相机原生坐标与 HMET 同步页映射的高清相机坐标 |
| A8 | 环境光照条件 | 至少定性说明黑暗、中等或明亮环境，并补充光源语境（如面向窗户、荧光灯或阴天），以评估对瞳孔与角膜反射的影响 |
| A9 | 校准与验证 | 若未校准需明确声明；若执行校准需报告方案（内置或自定义）、设计（靶点数量/颜色/尺寸/时长/位置及被试按键任务）以及合格标准、验证误差与重校准/漂移检查条件（如平均误差 `< 0.30°`、最大 `< 0.50°` 或 4 点验证 `0.8°`） |
| A10 | 测量不确定度 | 为定量指标报告精密度/不确定度（如 `RMS-S2S`、`SD` 或 `BCEA`），并检验各实验条件间是否存在不确定度差异 |
| A11 | 数据处理流程 | 完整报告重采样、越界样本剔除、短缺失插值、眨眼边缘删除（如 `±20 ms` 至 `≤ 75 ms`）、平滑滤波及事件检测算法与阈值（如 HMET 默认 I-VT `100 deg/s` 或 EyeLink `30°/s` 与 `8,000°/s²`） |
| A12 | 数据丢失度量 | 固定采样率设备报告丢失百分比及主要成因（如总丢失 `18%`，其中 `5%` 源于眨眼）及其跨条件分布；变采样率设备报告有效采样频率 |

参考：Dunn et al. (2023); Carter & Luke (2020); Cutsuridis et al. (2021); Hooge et al. (2022)

### 条件条目 B1–C1 与方法/结果报告清单

除通用条目外，两类特定实验场景需补充报告条件条目 B1 与 C1。条目 B1 适用于研究眼动动力学（如扫视反应时、追随潜伏期）、视线触发（gaze-contingent）刺激更新或同步多模态采集（如 EEG、头部追踪）的研究：必须报告设备延迟与系统端到端总延迟（涵盖光线进入相机至输出坐标、纹理绘制及显示刷新的累加延迟，例如 Nuthmann, 2014 报告接收样本 `1 ms`、绘制 `< 1 ms`、屏幕刷新最高 `7 ms`）；头戴设备与外部视频合流时，可通过 HMET Analyzer 同步页（Sync）的时钟漂移补偿降低异步误差。

条目 C1 适用于任何基于显示器报告屏幕坐标的研究：必须写明眼-屏视距、显示器物理尺寸与分辨率、刺激视角（图像如 `30° × 25°` 加像素尺寸，文本如 `4 chars/°`）及呈现平面倾斜状态（如桌面平放屏幕会引入深度与辐辏变化），例如控制视距在 `0.620 m` 附近并在超出 `0.520–0.720 m` 窗口时自动暂停（Mooney et al., 2021）。结合方法学审查建议，写作时可按五部分核对：被试（视力标准与剔除率）、仪器（A1–A6 与视角分辨率）、材料（视觉/认知匹配与 AOI 大小原理）、流程（A9 校准设计与试次漂移触发）以及结果前处理（A10–A12、异常值剔除比例与非冗余因变量选择依据）。

参考：Dunn et al. (2023); Carter & Luke (2020); Nuthmann (2014); Mooney et al. (2021)
