# 同步（Sync）页面操作与参数指南

## 页面用途、录制范围与工作流概览

`同步 (Sync)` 页面用于将头戴式眼动仪采集的场景视频（`场景相机 (Scene camera)`）与外部固定视角或运动相机视频（`外部摄像机 (External camera)`）进行时间对齐，并将眼动注视点坐标空间转移到外部视频画面中，供后续的 `AOI 定义 (AOI Define)`、`AOI 复核 (AOI Review)`、`Epoch` 与 `统计 (Statistics)` 使用。当被试头部频繁转动、第一视角相机画幅较窄或需要将多位被试的注视点统一到同一固定外部机位时，可在该页面完成双视角同步。

页面左侧录制列表支持多选复选框：勾选的录制决定批量任务（`运行对齐 (Run alignment)`、`开始映射 (Start mapping)`）的执行范围，而点击某一行仅用于切换中间画布的双视频预览。列表行状态会显示 `无外部视频 (No ext video)`、`外部视频 (Ext video)`、`外部 + 事件 (Ext + Events)`、`已对齐 · 就绪 (Aligned · ready)` 或 `外部已同步 (Ext synced)`。顶部栏实时显示当前预览录制的 `时间偏移 (TIME OFFSET)`（单位秒，例如 `+1.234 s`）和 `注视转移 (GAZE TRANSFER)` 状态（`未运行 (Not run)`、`运行中 (Running)`、`已完成 (Completed)`、`失败 (Failed)`、`已取消 (Cancelled)`、`不可用 (Unavailable)`），并提供 `刷新 (Refresh)` 与 `管理版本… (Manage versions…)` 按钮。右侧面板按两步折叠工作流组织：步骤 1 为 `时间对齐 (Time alignment)`，步骤 2 为 `注视映射 (Gaze mapping)`。

## 外部视频自动发现与手动导入关联

当录制的场景视频加载后，系统会依据全局设置中的 `VideoPreferences` 检查对应的外部相机视频。默认开启自动发现（`auto_discover_external_video=True`）时，引擎会在录制目录内按无扩展名主文件名列表依次匹配外部视频文件，内置默认名称包括 `sceneaction`、`actionview`、`action`、`external` 与 `external_camera`（可在 `设置 (Settings)` 中调整）。

若目录中未匹配到外部视频，右侧外部视频画面会提示 `未找到外部摄像机视频 (No external camera video found)`；若先前手动关联的文件被移动或删除，则会提示 `找不到之前选择的视频 %1 (The chosen video %1 can no longer be found)`。此时点击 `导入外部视频… (Import external video…)` 或 `重新选择… (Choose again…)`，即可选择本地外部视频文件（支持 `.mp4`、`.mov`、`.m4v`、`.avi`、`.mkv`、`.webm`、`.mpg`、`.mpeg`、`.ts`）。录制会持久化保存该文件关联路径，无需每次重选；关联成功后，外部视频右下角会出现 `更换视频 (Change video)` 与 `取消关联 (Remove link)` 浮动按钮。

## 步骤 1：时间对齐与漂移补偿

步骤 1 `时间对齐 (Time alignment)` 采用基于运动特征与动态时间规整的 `motion_dtw` 算法，求解场景视频与外部视频之间的起始时间偏移与时钟速率差异，并生成逐帧对应关系表。在 `对齐范围 (Alignment range)` 分段控件中可选择 `30 s`、`60 s`、`120 s` 或默认的 `全程 (Full)`：前三个选项仅匹配视频开头对应时长并据此推算全程，适合开头同步动作明显且录制较短的数据；`全程 (Full)` 会在整段视频内联合匹配，长录制下更可靠。

仅当选择 `全程 (Full)` 时，面板会显示 `漂移补偿 (Drift compensation)` 开关（默认开启），用于校正头戴设备与外部相机之间缓慢累积的时钟速率偏差（`action_time_per_scene_time`）。后台默认配置为初始匹配窗口 `15 s`（`initial_window_sec=15.0`）、每隔 `120 s` 设置检验点（`checkpoint_interval_sec=120.0`）以及标准运动灵敏度 `min_motion_sigma=2.0`。点击底部 `运行对齐 (Run alignment)`（已有结果时显示 `重新运行 (Re-run)`）后，右侧上方 `对齐结果 (Alignment result)` 卡片会展示状态标签（`对齐中 (Aligning)`、`保存中 (Saving)`、`需复核 (Needs review)`、`已确认 (Confirmed)`）、`置信度 (Confidence)` 百分比，以及起始帧偏移与总漂移帧数。常规通过校验的结果会自动保存并解锁步骤 2；若提示需复核或手动调整了帧号，可点击 `确认并下一步 (Confirm & next)`（已确认时显示 `下一步：映射 (Next: mapping)`）保存对齐结果并进入步骤 2。

### 高级对齐参数与手动起始帧

展开 `高级对齐 (Advanced alignment)` 可调节四项底层时间对齐参数（均在运行对齐时生效）：

- `检查间隔 (Check interval)`：分段检验点间隔，可选 `2 min`（120 s，默认）、`5 min`（300 s）或 `10 min`（600 s）。
- `检查窗口 (Check window)`：每个检验点用于局部匹配的时长窗口，可选 `15 s`（默认）、`10 s` 或 `25 s`；在 `全程 (Full)` 且开启 `漂移补偿 (Drift compensation)` 时，初始对齐窗口也同步采用该值（默认 `15 s`）。
- `运动灵敏度 (Motion sensitivity)`：判定有效相机运动特征的标准差倍率阈值（`min_motion_sigma`），可选 `标准 2.0σ (Standard 2.0σ)`（默认 `2.0`）、`灵敏 1.5σ (Sensitive 1.5σ)`（`1.5`，适合运动幅度较小的场景）与 `宽松 2.5σ (Relaxed 2.5σ)`（`2.5`，适合噪声或轻微抖动较多的片段）。
- `最大偏移 (Max offset)`：搜索两段视频起始时间差的最大允许范围，可选 `30 s`（默认）、`60 s` 或 `120 s`。

当两段视频画面缺乏共同运动特征，或需要人为指定同步点时，可展开 `手动起始帧 (Manual start frames)`，直接输入 `场景起始帧 (Scene start frame)` 与 `外部起始帧 (External start frame)`，或者先在双视频画布中定位到同一物理事件帧，再点击 `使用当前帧 (Use current frames)` 自动填入当前帧号并点击确认。

## 同步置信度条与双视频预览回放

中间舞台上方工具栏提供三个切换开关：`注视 (Gaze)`（叠加注视点）、`轨迹 (Trail)`（叠加注视轨迹）和 `锁定同步 (Lock sync)`（默认开启）。播放控制栏支持 `Space` 播放/暂停、`Left`/`Right` 单帧步进、倍速切换（`0.5×`、`1.0×`、`2.0×`）以及时间进度拖动。当 `锁定同步 (Lock sync)` 开启且存在对齐结果时，双视频会按帧对应表联动跳转与同步播放；播放过程中若外部帧与预期对齐帧偏差达到或超过 `15` 帧，系统会自动重定位外部流并在偏差回落到 `5` 帧以内后恢复稳定。取消勾选 `锁定同步 (Lock sync)` 后，下方会出现独立的 `外部 (External)` 控制条，包含 `上一外部帧 (Previous external frame)`、`下一外部帧 (Next external frame)`、独立进度条以及 `第 %1 / %2 帧 (Frame %1 / %2)` 读数，方便肉眼手动对帧。

当录制存在时间对齐结果时，播放栏下方会显示 `同步置信度 (Sync confidence)` 横条（`SyncTrustBar`），以不同颜色分段展示整段场景时间轴上的对应质量，并给出各分段占比摘要：

- `已验证 (Verified)`（绿色）：有实际匹配特征或检验点支撑的高可信时间段。
- `估算值，需复核 (Estimated, review)`（灰色）：在已验证区间之间或之外通过仿射拟合推算的时间段。
- `外部帧冻结 (External frame frozen)`（红色）：对应时段存在外部视频画面，但帧映射连续超过 `1.0 s` 停留在同一外部帧上。
- `无外部视频 (No external video)`（浅灰边框色）：超出外部视频有效覆盖范围的时段。

点击置信度条任意位置可同步跳转双视频到该时刻；点击右侧 `下一个待检查 (Next to check)` 按钮，可按每次 `60 s` 的步长依次跳转到所有 `估算值，需复核 (Estimated, review)` 与 `外部帧冻结 (External frame frozen)` 区间进行人工核验。

## 步骤 2：空间注视映射模式与输入事件

当至少一条已勾选录制确认了时间对齐后，步骤 2 `注视映射 (Gaze mapping)` 解锁。运行前需在 `输入事件 (Input events)` 下拉框中选择 `事件来源 (Event source)`，可选在 `事件 (Events)` 页面运行完成的局部 `Event Run`，或设备原厂自带事件（`gaze_samples.parquet`）。若当前录制既无原厂事件也无已完成事件运行，页面会提示先前往 `事件 (Events)` 页面检测事件。

在 `映射方法 (Mapping method)` 中，默认且推荐的模式为 `全样本映射 (Full-sample mapping)`（后端标识 `cross_fixation_keyframe_mast3r`，带 `推荐 (Recommended)` 徽章）：注视点通过跨注视关键帧 MASt3R 视觉匹配计算（相邻 `1 s` 内的注视点通过双向光流校验复用 MASt3R 匹配结果），扫视段按公式转移坐标，输出保留全部眼动样本。展开 `其他方法 (Other methods)` 可切换其余四种模式：

- `按注视点关键帧 (Per-fixation keyframes)`（`keyframe_mast3r`）：全样本输出，逐个注视点计算关键帧匹配，耗时更长。
- `逐样本 MASt3R (Sample-wise MASt3R)`（`samplewise_mast3r`）：仅映射注视点样本，速度较慢。
- `逐样本 + CoTracker (Sample-wise + CoTracker)`（`visual_control_cotracker`）：仅映射注视点并叠加 CoTracker 追踪，时间与显存开销最高。
- `旧版锚点追踪 (Legacy anchor tracking)`（`legacy_anchor_tracking`）：仅映射注视点，保留用于复现早期版本结果。

选择后三种模式（`samplewise_mast3r`、`visual_control_cotracker`、`legacy_anchor_tracking`）时，界面会给出黄色警示：`所选方法只映射注视点，扫视不会获得坐标。 (The selected method maps fixations only. Saccades get no coordinates.)`

### 高级映射设置（MASt3R 与局部 RANSAC）

展开 `高级映射 (Advanced mapping)` 可调节空间重投影模型与几何校验参数：

- `局部 RANSAC 阈值 (Local RANSAC threshold)`：归一化局部单应性 RANSAC 外点剔除阈值，滑块范围 `0.010–0.050`（步长 `0.001`），默认 `0.025`。数值越小对特征点几何一致性要求越严格，过大可能引入误匹配偏移，过小在视差较大或纹理稀疏时可能减少内点数。
- `MASt3R 输入尺寸 (MASt3R input size)`：送入 MASt3R 匹配的图像边长分辨率，可选 `256 px (最快，精度较低) (256 px (fastest, less accurate))`、`384 px (推荐) (384 px (recommended))`（默认）和 `512 px`。`384 px` 在匹配精度与运行速度之间更为均衡。
- `MASt3R 精度 (MASt3R precision)`：可选 `FP16 (推荐) (FP16 (recommended))`（默认）与 `FP32`。界面明确提示：`FP16 需要 NVIDIA 显卡；没有时自动使用 FP32。 (FP16 needs an NVIDIA GPU; without one, FP32 is used.)`

在无独立 GPU 或低显存硬件档位下，点击 `开始映射 (Start mapping)` 会先弹出 `性能提示 (Performance notice)` 确认浮层，提醒当前设备运行速度会明显变慢，确认后才会启动任务。

## 输出配置、外部分析源发布与产物文件

在 `输出 (Output)` 下拉框中可指定映射过程生成的诊断产物级别：

- `结果表 (Result table)`（后端 `preview`，默认）：只写入映射结果表与必要索引文件，运行最快。
- `结果表 + 调试帧 (Result table + debug frames)`（后端 `results_only`）：除结果表外，额外保存单个注视点的调试帧图像，便于逐点核查匹配质量。
- `完整 QA (Full QA)`（后端 `standard`）：除上述文件外，同时渲染场景相机与外部相机的双视角注视叠加视频，耗时最长。

点击 `开始映射 (Start mapping)`（多选时显示 `开始映射（N） (Start mapping (N))`，已运行过时显示 `重新运行映射 (Re-run mapping)`）后，系统会自动跳过已勾选但尚未完成时间对齐的录制，并仅对已对齐录制执行转移。注视转移完成后，软件会自动为对应录制创建不可变的 `sync:...` 外部分析源（或在按钮区点击 `创建来源 (Create source)` / `重建来源 (Rebuild source)` 手动触发），随后 `AOI 定义 (AOI Define)`、`AOI 复核 (AOI Review)`、`Epoch` 与 `统计 (Statistics)` 页面即可直接选择该外部视频来源。

对齐与映射产物保存在项目派生运行目录或录制 `derived/sync/` 下：时间对齐生成 `alignment_result.json`（确认后写入 `confirmed_` 快照目录）、`frame_sync_map.csv`、`frame_sync_relations.csv` 与 `frame_sync_map_metadata.json`；注视转移与发布后的外部分析源包含 `gaze_transfer_results.csv`、`fixation_transfer.csv`、`event_time_projection.csv`、`fixation_display_points.csv`、`fixation_summary.csv`、`temporal_alignment_snapshot.json`、`source_video_snapshot.json`、`mapping_provenance.json`、`manifest.json` 及 `READY` 就绪标记（开启相应输出级别时另含调试帧及 `action_gaze_transfer_display.mp4` 等渲染视频）。如需删除历史对齐或已发布的外部分析源，可点击顶部 `管理版本… (Manage versions…)` 在数据管理面板中清理。
