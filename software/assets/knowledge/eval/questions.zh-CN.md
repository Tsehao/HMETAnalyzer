# 测试问题集

本问题集在 2026-12-07 起步版（18 题）基础上扩充至 56 题，覆盖软件、报错、概念、项目数据、操作五类，以及中文和英文提问，用于评测检索命中率、MRR 和问题路由准确率。

“答案所在”的写法：

- 文档：`文件名#标题片段`，文件名写到 `.md` 为止（例如 `USER_GUIDE.zh-CN.md`、`software/events.zh-CN.md`），也可以是来源编号的一段（例如 `schema/gaze_samples`）；标题片段是小节标题里的一段文字，可以留空。检索结果中来源包含前一段、标题包含后一段的块算命中。多个可接受的位置用 ` ; ` 分隔。
- 项目数据：`tool:工具名`，例如 `tool:recordings_list`。
- 操作：`action:操作名`，例如 `action:navigate_page`。

类型取：软件、报错、概念、项目数据、操作。

| 编号 | 问题 | 类型 | 答案要点 | 答案所在 |
|---|---|---|---|---|
| Q01 | 注视点坐标的单位是什么 | 软件 | 像素，场景视频坐标系 | DATA_FORMAT.zh-CN.md#通用约定 ; software/data_files_and_columns.zh-CN.md#坐标 |
| Q02 | 坐标原点在哪里 | 软件 | 场景视频左上角 | DATA_FORMAT.zh-CN.md#通用约定 ; software/data_files_and_columns.zh-CN.md#坐标 |
| Q03 | 眨眼怎么检测 | 软件 | 事件检测页，支持设备原生标记与预处理过滤 | USER_GUIDE.zh-CN.md#事件检测 ; software/events.zh-CN.md# |
| Q04 | how do I define an AOI | 软件 | AOI page, define then review | USER_GUIDE.md#AOI (Define ; software/aoi_define_and_review.md# |
| Q05 | what does the timestamp column mean | 软件 | timestamp field of gaze samples | DATA_FORMAT.md#timestamp ; schema/gaze_samples#timestamp ; software/data_files_and_columns.md#timestamp |
| Q06 | 怎么把两段视频同步 | 软件 | 视频同步页，时间对齐与空间注视映射 | USER_GUIDE.zh-CN.md#视频同步 ; software/sync.zh-CN.md# |
| Q07 | 瞳孔直径在哪一列 | 软件 | pupil 相关列 | DATA_FORMAT.zh-CN.md#gaze_samples ; schema/gaze_samples#pupil ; software/data_files_and_columns.zh-CN.md#瞳孔 |
| Q08 | fixation duration threshold | 软件 | Events page settings, min_fixation_duration_ms | USER_GUIDE.md#Events ; software/events.md# |
| Q09 | 怎么导出统计结果 | 软件 | 统计导出设置与导出预览页 | USER_GUIDE.zh-CN.md#结果统计 ; software/statistics_and_export.zh-CN.md# |
| Q10 | which eye trackers are supported | 软件 | Sol, AIS, MindLink natively, others via Custom Import | USER_GUIDE.md#Supported devices ; software/import_and_recordings.md# |
| Q11 | Pupil Labs 的数据能导入吗 | 软件 | 通过自定义导入向导添加未支持设备数据 | USER_GUIDE.zh-CN.md#其他眼动仪 ; device_notes/pupil_labs.md# ; software/import_and_recordings.zh-CN.md# |
| Q12 | 项目文件夹里都有什么 | 软件 | recordings、derived、.trash、project.json | USER_GUIDE.zh-CN.md#项目目录 ; DATA_FORMAT.zh-CN.md#项目目录 ; software/welcome_and_projects.zh-CN.md# |
| Q13 | 这个项目有几份录制 | 项目数据 | 由录制列表给出 | tool:recordings_list |
| Q14 | 第一份录制的注视次数是多少 | 项目数据 | 由事件摘要给出 | tool:events_summary |
| Q15 | 项目里定义了哪些 AOI | 项目数据 | 由 AOI 列表给出 | tool:aoi_list |
| Q16 | 打开 AOI 定义页 | 操作 | 跳转页面 | action:navigate_page |
| Q17 | 帮我对所有录制运行事件检测 | 操作 | 提议运行事件检测，等用户确认 | action:run_event_detection |
| Q18 | 扫视和注视有什么区别 | 概念 | 扫视是快速眼跳，注视是相对静止 | eye_tracking/basic_concepts.zh-CN.md#注视与扫视 |
| Q19 | 怎么通过自定义导入向导导入未支持的眼动仪数据 | 软件 | 在数据导入页打开自定义导入向导，完成分析、字段映射、试运行并保存 | software/import_and_recordings.zh-CN.md#自定义导入向导 |
| Q20 | 怎么给录制批量绑定 GPS 或外部事件流 | 软件 | 使用 StreamBatchDialog 按通配或占位符规则匹配后自动绑定 | software/import_and_recordings.zh-CN.md#批量 |
| Q21 | 删除的录制或分析结果怎么从回收站恢复 | 软件 | 删除后移入 .trash，在录制管理回收站标签恢复 | software/overview_and_data_management.zh-CN.md#排除录制与 .trash ; software/import_and_recordings.zh-CN.md#删除录制与回收站恢复 |
| Q22 | 事件检测里的预处理有哪些阶段，眨眼过滤怎么开 | 软件 | 有效性过滤、平滑滤波、缺口插值；在有效性过滤开启移除眨眼并设前后范围 | software/events.zh-CN.md#预处理阶段一：有效性过滤 |
| Q23 | What spatial gaze mapping modes and MASt3R settings does the Sync page support? | 软件 | cross_fixation_keyframe_mast3r (default), keyframe_mast3r, samplewise_mast3r, visual_control_cotracker, legacy_anchor_tracking; 384 px / FP16 / RANSAC 0.025 | software/sync.md#Spatial Gaze Mapping ; software/sync.md#Advanced Mapping Settings |
| Q24 | 定义 AOI 有哪三种方法，照片模式需要几张照片 | 软件 | Frame SAM2、照片自定义 YOLO（需 2 张及以上已确认照片）、预训练 YOLO 语义标签 | software/aoi_define_and_review.zh-CN.md#三种 AOI 定义方法 ; software/aoi_define_and_review.zh-CN.md#照片 AOI |
| Q25 | How do AOI Review drafts and publishing work without overwriting the mapping? | 软件 | Single-fixation edits stage drafts without altering the parent version; Confirm review complete publishes an immutable child version | software/aoi_define_and_review.md#Non-Destructive Revision Drafts |
| Q26 | GPS Epoch 页面支持什么格式的离线底图，怎么画地理围栏 | 软件 | 仅支持 raster .mbtiles（EPSG:3857，缩放 10–17）；在底图上绘制圆形或多边形围栏 | software/epoch_and_gps_epoch.zh-CN.md#GPS Epoch |
| Q27 | 统计导出里的 22 项指标里瞳孔变化率是什么单位，怎么计算 | 软件 | pupil_change_rate_mean_mm_s，单位 mm/s，基于同眼模式相邻有效样本绝对差除以时间间隔并剔除眨眼 ±20 ms | software/statistics_and_export.zh-CN.md#全局眼动 ; eye_tracking/pupillometry.zh-CN.md#导出统计指标 ; faq/aoi_epoch_and_export.zh-CN.md#pupil_change_rate |
| Q28 | How do I export terminal logs from Run Monitor? | 软件 | Click Export log… in Run Monitor Terminal to save the full session log (hmet_terminal_*.log) | software/run_monitor.md#Terminal Logs |
| Q29 | 怎么在设置里开启 AI 助手和本地模型显存上限 | 软件 | 在“设置 > AI 助手”开启 AI 辅助开关，按显卡显存调整显存上限（默认 3072 MiB） | software/settings_and_ai_assistant.zh-CN.md#AI 辅助总开关 |
| Q30 | How do I connect Claude Code or Codex to HMET Analyzer via MCP? | 软件 | Enable AI assist, turn on Allow outside AI tools, and copy the Claude Code or Codex config with the localhost URL and bearer key | software/settings_and_ai_assistant.md#External AI Tool Connection |
| Q31 | 导入时报错“无法识别设备类型”或“缺少必需文件”怎么办 | 报错 | 检查目录结构、补齐原生设备必需文件，或改用自定义导入向导 | faq/import_and_project.zh-CN.md#无法识别设备类型 ; faq/import_and_project.zh-CN.md#缺少必需文件 |
| Q32 | 导入提示“导入存储条件未满足”或符号链接权限不足怎么解决 | 报错 | 开启 Windows 开发者模式或检查磁盘空间、同卷及大于 64 MiB 附件限制 | faq/import_and_project.zh-CN.md#导入存储条件未满足 |
| Q33 | Why does Stream Binding fail with STREAM_BINDING_HAS_RESULTS? | 报错 | Derived downstream artifacts already depend on the current source; move the dependent branch to trash in Overview first | faq/import_and_project.md#Stream binding blocked |
| Q34 | 为什么事件检测跑完后注视点数量为零或特别少 | 报错 | I-VT 速度阈值设得过低（头戴式默认 100 deg/s）、最短注视时长过长，或预处理过滤掉了过多样本 | faq/events_and_sync.zh-CN.md#注视点数量为零 |
| Q35 | 视频同步时报错 GAZE_TRANSFER_UNAVAILABLE 或步骤 2 没解锁怎么办 | 报错 | 检查前置时间对齐、事件检测是否完成以及外部视频帧率探测环境 | faq/events_and_sync.zh-CN.md#GAZE_TRANSFER_UNAVAILABLE |
| Q36 | Why is Sync gaze mapping very slow or running out of GPU memory? | 报错 | Switch from samplewise/CoTracker to cross_fixation_keyframe_mast3r, 384 px input, FP16 precision, or lighter output profile | faq/events_and_sync.md#Sync mapping runs slowly |
| Q37 | AOI 照片 YOLO 提示至少需要两张已确认照片怎么办 | 报错 | CUSTOM_YOLO_SEG 至少需要 2 张通过校验的参考照片才能解锁训练与映射 | faq/aoi_epoch_and_export.zh-CN.md#照片 YOLO |
| Q38 | 报错 SAM2 unavailable 或 Fixation mapping unavailable 怎么处理 | 报错 | 到设置页面下载并校验 DINOv2、SAM2.1 和 YOLO26n-seg 权重，并确认推理环境 | faq/aoi_epoch_and_export.zh-CN.md#SAM2 unavailable |
| Q39 | 为什么 AOI 映射结果里大量注视点是 Outside_AOI 或 UNMAPPED | 报错 | 检查 matched_score_minimum（0.60）、matched_margin_minimum（0.06）、覆盖率与 AOI 复核版本 | faq/aoi_epoch_and_export.zh-CN.md#Outside_AOI |
| Q40 | Why do exported statistics cells show MISSING or NOT_APPLICABLE like NO_SACCADE? | 报错 | Distinguishes absent input data (MISSING) from structurally undefined metrics such as zero saccades (NO_SACCADE) or transition graphs in wide layout | faq/aoi_epoch_and_export.md#MISSING or NOT_APPLICABLE |
| Q41 | 顶栏找不到 AI 对话框，或者提问时提示“本地模型未启动：只列出相关文档”怎么办 | 报错 | 在设置开启“AI 辅助”开关并在 AI 助手分区启动本地对话模型 | faq/runtime_and_ai_assistant.zh-CN.md#找不到 AI 对话框 ; faq/runtime_and_ai_assistant.zh-CN.md#本地模型未启动 |
| Q42 | 运行分析后本地模型自动停止 paused_for_gpu 或参考资料只显示“关键词检索”是什么原因 | 报错 | 显卡分析任务触发模型让位（paused_for_gpu），或检索模型未加载/正在重建索引 | faq/runtime_and_ai_assistant.zh-CN.md#paused_for_gpu ; faq/runtime_and_ai_assistant.zh-CN.md#关键词检索 |
| Q43 | I-VT 和 I-DT 两种事件检测算法的原理和噪声退化区别是什么 | 概念 | I-VT 按角速度划分，高噪声下多伪扫视；I-DT 按空间离散度和时间窗划分，高采样与高噪声下易碎片化 | eye_tracking/event_detection.zh-CN.md#速度阈值（I-VT）与离散度（I-DT） |
| Q44 | 什么是扫视后微滑（Glissade），对注视和扫视指标有什么影响 | 概念 | 扫视末端的减速摆动/振荡成分，归入注视或扫视会显著改变两者持续时间与幅度统计 | eye_tracking/event_detection.zh-CN.md#扫视后微滑 |
| Q45 | How does I2MC handle noisy or infant eye-tracking data? | 概念 | Multi-scale two-means clustering over sliding time windows with final clustering threshold and merging across high noise and data loss | eye_tracking/event_detection.md#I2MC |
| Q46 | 眼动数据质量中的准确度（Accuracy）和精确度（STD、RMS-S2S、BCEA）有什么区别 | 概念 | 准确度衡量均值偏离真值的系统误差，精确度衡量样本离散/抖动；RMS-S2S 与时间先后有关而 STD/BCEA 无关 | eye_tracking/data_quality_sampling.zh-CN.md#准确度、精确度 ; eye_tracking/data_quality_sampling.zh-CN.md#STD、RMS-S2S 与 BCEA |
| Q47 | How does sampling frequency affect temporal error and sample size requirements? | 概念 | Introduces 1/fs quantization error (two-point measures double variance) and requires N proportional to fs^-2 compensation for power | eye_tracking/data_quality_sampling.md#Effects of Sampling Frequency ; eye_tracking/data_quality_sampling.md#Inverse-Square Compensation Law |
| Q48 | 头戴式眼动仪的单目视差误差是什么，怎么缓解 | 概念 | 场景相机与人眼不在同一光轴，物体偏离校准深度产生视差；可通过匹配校准距离与 AOI 边界容差缓解 | eye_tracking/head_mounted_natural.zh-CN.md#单目视差误差 ; eye_tracking/head_mounted_natural.zh-CN.md#视差缓解策略 |
| Q49 | 头戴式眼动仪滑移（slippage）会带来什么误差和实验混淆风险 | 概念 | 头戴位移导致准确度整体偏移，若被试间滑移程度不同会产生伪组间差异；需固定绑带与前后验证复校 | eye_tracking/head_mounted_natural.zh-CN.md#头戴式眼动仪滑移 ; eye_tracking/head_mounted_natural.zh-CN.md#滑移引起的组间混淆 |
| Q50 | What is pupil foreshortening error (PFE) in wearable pupillometry? | 概念 | Off-axis oblique viewing projects a circular pupil as an ellipse; 3D model fitting (3D-4p) reduces gaze-angle error vs 2D area | eye_tracking/pupillometry.md#PFE |
| Q51 | 首次注视潜伏期（TTFF）和 AOI 停留比例怎么定义 | 概念 | TTFF 为试次起点到首次落入目标 AOI 注视的时间；AOI 停留比例为该 AOI 注视时长占总有效停留时长之比 | eye_tracking/aoi_metrics_reporting.zh-CN.md#首次注视潜伏期 ; eye_tracking/aoi_metrics_reporting.zh-CN.md#AOI 停留时间 |
| Q52 | What should be reported under the 2023 minimal eye-tracking reporting guideline? | 概念 | 12 core items A1–A12 (tracker, sampling rate, setup, coordinates, calibration, filters, data loss) plus conditional items B1–C1 | eye_tracking/aoi_metrics_reporting.md#Minimal Reporting Guideline |
| Q53 | 当前项目有哪些 Epoch 因子和条件 | 项目数据 | 由 Epoch 列表给出 | tool:epochs_list |
| Q54 | How many recordings are in this project? | 项目数据 | Returned by recordings_list | tool:recordings_list |
| Q55 | Open the Sync page | 操作 | Switch workspace page to sync | action:navigate_page |
| Q56 | 请帮我对勾选的录制运行事件检测 | 操作 | 提议运行事件检测（checked），等用户确认 | action:run_event_detection |
