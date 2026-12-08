# AOI、Epoch 与统计导出常见问题

## AOI 定义与映射

本节整理 `AOI 定义 (AOI Define)` 与 `AOI 复核 (AOI Review)` 页面的常见报错与映射异常，涵盖前置条件拦截、照片 YOLO 张数限制、SAM2 与视觉模型缺失，以及注视点大量落入 `Outside_AOI` 或 `UNMAPPED` 的排查方式。进行映射前，请先确认录制已完成眼动事件检测，并在 `设置 > 模型权重 (Settings > Model checkpoints)` 中核对所需模型文件。

### 提示缺少前置条件：需先完成事件检测或外部视频同步

出现位置：进入 `AOI 定义 (AOI Define)` 页面时，左侧录制列表状态栏显示 `尚无事件 (No events yet)`、`外部 · 无事件 (Ext · No events)` 或 `事件 · 未同步 (Events · No sync)`；或者点击 `运行映射 (Run mapping)`、`保存 AOI (Save AOI)` 时弹出 `请先定义 AOI (Define an AOI first)`、`勾选要映射的录制 (Check the recordings to map)`、`预览使用同步的事件投影 (The preview uses the Sync event projection)` 等提示。

原因：AOI 注视点映射必须以已完成的眼动事件检测结果为输入；若使用外部摄像机视频（`sync:...` 分析源），还必须先完成时间对齐与注视点空间投影。此外，映射运行仅作用于左侧勾选框选中的录制，且 AOI 库中至少要有一个启用的 AOI（`Frame`、`照片 (Photo)` 或 `YOLO`）。

处理步骤：
1. 若录制状态提示缺少事件，先打开 `事件 (Events)` 页面，为该录制运行事件检测（或选择可用的设备原生事件）。
2. 若要在外部摄像机视频上做 AOI 映射，先在 `同步 (Sync)` 页面完成时间对齐与注视映射，并生成外部视频分析源。
3. 返回 `AOI 定义 (AOI Define)`，先创建至少一个 AOI 并保存，再勾选左侧需要处理的录制，点击 `运行映射 (Run mapping)`。切换外部视频预览时，事件选择器仅在原始场景视频下可更改，外部源固定使用同步时保存的事件投影。

相关页面：AOI 定义 (AOI Define)、事件 (Events)、同步 (Sync)

### 照片 YOLO 提示至少需要两张已确认照片（photo_count < 2）

出现位置：在 `添加照片 AOI (Add photo AOI)` 对话框中，将 `匹配方式：(Matching:)` 切换为 `照片 YOLO (Photo-trained YOLO)` 时出现 `无法选择 YOLO 模式 (Cannot select YOLO mode)` 提示，或保存时提示 `YOLO 模式至少需要两张已确认的照片。(YOLO mode needs at least two confirmed photos.)`。

原因：当已确认掩膜的参考照片数量 `photo_count < 2`（仅 0 张或 1 张）时，系统保留单参考图像匹配策略，不允许启用照片微调 YOLO 训练。只有在同一物体上提供至少 2 张不同角度或距离的 PNG/JPEG 照片，并全部用 SAM2 完成前景分割与确认后，才能以 `CUSTOM_YOLO_SEG` 后端保存为照片 YOLO AOI。

处理步骤：
1. 在 `选择参考图片 (Select reference images)` 步骤添加同一目标物体在不同视角和距离下的多张清晰图片（PNG 或 JPEG，系统会按内容自动去重）。
2. 点击 `进行 AOI 物体编辑 (Edit AOI object)`，用 SAM2 对每一张参考图片逐一标出目标掩膜并确认，使已确认照片数达到 2 张及以上。
3. 若现场只有 1 张可用参考照片，将 `匹配方式：(Matching:)` 保持为 `现有匹配（单参考）(Existing matching (single reference))`，并在多张图片场景下指定唯一一张生效的标准参考图后保存。

相关页面：AOI 定义 (AOI Define)

### 报错 SAM2 unavailable、SAM2 segmentation failed、Fixation mapping unavailable 或缺少模型权重

出现位置：在 `AOI 定义 (AOI Define)` 暂停视频点击目标添加提示点时，或在点击 `运行映射 (Run mapping)` 后，状态栏或弹窗报错 `SAM2 不可用 (SAM2 unavailable)`、`SAM2 分割失败 (SAM2 segmentation failed)`、`Fixation mapping 不可用 (Fixation mapping unavailable)`、`Fixation mapping 失败 (Fixation mapping failed)`，或提示 `请先在视频上添加点 (Add points on the video first)`。

原因：对应推理所需的本地权重或第三方源码库缺失、未校验关联，或硬件资源受限。SAM2 交互分割依赖 `sam2.1_hiera_tiny.pt` 与 SAM 2 源码包；V3 注视点映射依赖 DINOv2 (`dinov2_vitb14_pretrain.pth`)、SAM2 (`sam2.1_hiera_tiny.pt`)、YOLO26n-seg (`yolo26n-seg.pt`)、LightGlue/SuperPoint 权重及对应源码库。若未在暂停帧点击生成候选掩膜就点 `保存 AOI (Save AOI)`，也会被拦截。此外，未安装 GPU 版 PyTorch 或显存不足时，界面右上标签会显示 `V3 管线 · CPU（较慢）(V3 pipeline · CPU (Slow))` 或 `V3 管线 · 低显存 (V3 pipeline · Low VRAM)` 并弹出 `性能提示 (Performance notice)`。

处理步骤：
1. 打开 `设置 > 模型权重 (Settings > Model checkpoints)`，检查 DINOv2、SAM 2.1 Hiera Tiny、YOLO26n-seg、LightGlue、SuperPoint 及 `外部开源依赖库 (Third-party open-source libraries)` 的状态是否为 `已关联 (Linked)` / `就绪 (Ready)`。
2. 对显示 `缺失 (Missing)` 的条目点击 `下载 (Download)` 或 `批量下载 (Batch download)`；已有本地文件时点击 `扫描文件夹… (Scan folder…)` 校验并关联。
3. 在 `AOI 定义 (AOI Define)` 中先暂停视频，点击目标物体等待 SAM2 生成掩膜后再保存；若显卡不满足要求，可按提示点击 `改用 YOLO (Use YOLO)` 或在 `GPU 与硬件 (GPU & hardware)` 确认驱动与 PyTorch 版本。

相关页面：AOI 定义 (AOI Define)、设置 > 模型权重 (Settings > Model checkpoints)、设置 > GPU 与硬件 (Settings > GPU & hardware)

### 大量注视点被映射为 Outside_AOI 或 UNMAPPED

出现位置：映射完成后，在 `AOI 复核 (AOI Review)` 的时间轴与注视点列表中，大部分注视点显示为 `Outside_AOI` 或 `未映射 (Unmapped)`（`UNMAPPED`），`低置信度 (LOW CONF)` 数量偏高。

原因：`Outside_AOI` 表示注视点本身有效，但位置落在已定义的所有 AOI 掩膜之外；`UNMAPPED` 表示该注视点未通过匹配判定门限或属于无效状态。在 V3 映射参数中，默认 `最低匹配分 (Minimum match score)` 为 `0.60`（范围 `0.10–0.99`）、`领先分差 (Lead margin)` 为 `0.06`（范围 `0.00–0.50`）、`帧覆盖率 (Frame coverage)` 为 `25%`（`slow`，可选 `50%` / `medium`、`100%` / `fast`）、`每帧候选数 (Candidates per frame)` 为 `4`。当目标外观与参考图差异较大、同类物体接近导致前两名分差低于 `0.06`、或覆盖率过低漏检关键帧时，注视点就会掉入 `UNMAPPED`。另外，仅在 `AOI 定义 (AOI Define)` 运行映射只生成未复核版本（`AOI mapped`），尚未经过复核发布的版本在统计页中不会生效。

处理步骤：
1. 在 `AOI 定义 (AOI Define)` 右侧 `映射运行 (Mapping run)` 面板，将 `帧覆盖率 (Frame coverage)` 从 `25%` 提高到 `50%` 或 `100%`，并适度下调 `最低匹配分 (Minimum match score)`（例如从 `0.60` 调至 `0.50`）或 `领先分差 (Lead margin)` 后重新映射。
2. 若目标角度变化大，改用至少 2 张多视角照片创建照片 YOLO AOI，或补充不同录制/角度的覆盖参考。
3. 前往 `AOI 复核 (AOI Review)`，利用 `上一个/下一个低置信度注视` 快捷键定位待复核注视点，手动改派 AOI 标签并提交确认发布，使其状态变为 `已复核 (Reviewed)`。

相关页面：AOI 定义 (AOI Define)、AOI 复核 (AOI Review)

## Epoch 与 GPS

本节说明在 `Frame Epoch`、`GPS Epoch`、`按标记生成区间 (Generate intervals from markers)` 对话框与 `Epoch 复核 (Epoch Review)` 中常见的帧范围、区间重叠、修订冲突、Marker 失效以及离线地图显示问题。修改或生成 Epoch 前，请确保已在右侧面板配置实验设计的因子与水平，且当前录制未处于已锁定完成状态。

### 报错 Invalid Epoch frame range、Epoch label intervals overlap 或 Epoch intervals overlap

出现位置：在 `Frame Epoch` 手动保存区间，或在 `按标记生成区间 (Generate intervals from markers)` 预览提交时，弹出 `Epoch 帧区间无效 (Invalid Epoch frame range)`、`Epoch 标签区间重叠 (Epoch label intervals overlap)`、`Epoch 区间重叠 (Epoch intervals overlap)`，或顶部提示 `请修正帧范围 (Fix the frame range)`。

原因：`Epoch 帧区间无效` 通常由 `起始帧 (START FRAME)` 晚于 `结束帧 (END FRAME)`，或结束帧超出视频总帧数上限引起；注意在 Marker 配对规则中，包含 `START` 帧但不包含 `END` 帧。`Epoch 标签区间重叠` 与 `Epoch 区间重叠` 表示同一条件标签或同一录制时间轴内已有区间的帧范围与新区间产生交集。

处理步骤：
1. 检查 `起始帧 (START FRAME)` 与 `结束帧 (END FRAME)`，确保起始帧小于等于结束帧，且结束帧不超过当前视频的最后一帧；可点击 `当前帧 (Current)` 直接读取视频暂停位置。
2. 在时间轴轨道或右侧 `已保存的 Epoch (Saved epochs)` 列表中核对已有区间的起止帧，修改重叠边界或删除重复区间。
3. 若使用 Marker 批量生成，检查 `提交模式 (Commit mode)`：保留现有区间时选择 `追加不重叠区间 (Append non-overlapping intervals)`，需要覆盖同批次旧结果时选择 `替换指定生成批次 (Replace a generated batch)`。

相关页面：Frame Epoch、GPS Epoch

### 报错 Scene video changed、Epoch revision conflict 或 Epoch cannot be confirmed yet

出现位置：保存 Epoch、使用 Marker 生成区间或点击 `标记录制已完成 (Mark recording complete)` 时，报错 `场景视频已变更 (Scene video changed)`、`Epoch 修订冲突 (Epoch revision conflict)`、`实验设计版本冲突 (Experiment design version conflict)`、`Epoch 还不能确认 (Epoch cannot be confirmed yet)` 或提示 `录制已锁定 (Recording is locked)`。

原因：当该录制的视频文件 SHA-256 或总帧数与历史 Epoch 修订不一致时，触发 `场景视频已变更`；当录制已标记完成并锁定（`FINALIZED`），或当前会话持有过期的修订版本/实验设计版本时，触发修订冲突；当录制尚未保存任何区间，或存在未保存草稿却切换数据源时，无法执行确认完成操作。

处理步骤：
1. 若录制处于已锁定完成状态（按钮显示 `重新打开 (Reopen)`），先点击 `重新打开 (Reopen)` 将其解锁为草稿，再进行编辑或由 Marker 生成区间。
2. 若出现 `Epoch 还不能确认 (Epoch cannot be confirmed yet)`，先保存至少一个手动区间，或在 `GPS Epoch` 使用地理围栏计算并保存候选区间，再点击 `标记录制已完成 (Mark recording complete)`。
3. 若切换视频源时提示草稿未保存，先保存或取消当前草稿；若视频本身被替换或重编码，请重新打开录制并在对应分析源下创建新的 Epoch 修订，最后在 `Epoch 复核 (Epoch Review)` 中确认发布。

相关页面：Frame Epoch、GPS Epoch、Epoch 复核 (Epoch Review)

### Marker 文件不可读、MARKER_SIGNATURE_STALE 或规则不完整

出现位置：在 `按标记生成区间 (Generate intervals from markers)` 对话框中，状态栏提示 `标记文件不可用，请检查后重新载入 (The marker file is unusable. Check it and load it again)`、`标记部分可用 (Markers partly usable)`、规则检查提示缺少字段，或保存时返回 `MARKER_SIGNATURE_STALE`。

原因：Marker 导入仅支持符合格式规范的 `.csv` / `.json` 文件，若编码损坏、缺少必要列或帧号越界（须在 `0` 到 `maxFrame` 之间），文件会被判定为不可用或部分行出错。若规则未同时指定 `START 代码 (START code)`、`END 代码 (END code)` 和已保存的 `因子 (Factor)` / `水平 (Level)`，则无法通过规则校验并生成预览。当预览生成后，用户又修改了 Marker、配对规则、忽略代码或底层的 Epoch 草稿修订，预览签名即失效，提交时后端会抛出 `MARKER_SIGNATURE_STALE`。

处理步骤：
1. 核对导入的 `.csv` / `.json` 标记文件中的列名、时间戳/帧号以及换行格式，确保帧号为 `0` 至最后一帧之间的整数；若只是少量行异常，可在第一页标记列表中手动修改或删除错误行。
2. 切换到 `定义规则 (Define rules)` 步骤，确认每条规则都填写了 `START 代码`、`END 代码` 及项目已有的因子和水平，点击 `保存规则 (Save rules)` 使“规则未保存”提示消失。
3. 切换到 `预览与保存 (Preview & save)` 步骤，若此前修改过标记、规则或存在 `MARKER_SIGNATURE_STALE` 报错，先处理任何未保存的手工区间草稿，再重新点击 `生成预览 (Generate preview)`，随后点击 `保存生成区间 (Save generated intervals)`。

相关页面：Frame Epoch

### GPS 离线底图缺失、地图空白或轨迹与地图偏移错位

出现位置：打开 `GPS Epoch` 页面后，地图区域空白无道路/卫星背景、无法切换底图，或 GPS 轨迹点与底图道路之间偏移几十米到数百米，以及点击轨迹点提示 `当前录制尚未加载视频帧` 或 `这个 GPS 点在当前视频里没有对应的帧`。

原因：HMET Analyzer 完全离线渲染地图，不从在线地图服务器实时拉取瓦片。地图空白通常是因为尚未导入覆盖该录制经纬度范围和缩放层级（驾驶场景建议缩放 `10–17` 级）的栅格 `.mbtiles` 文件，或导入了不受支持的矢量瓦片（`.pbf`、矢量 MBTiles、PMTiles）。轨迹与道路明显错位，是因为使用了采用 GCJ-02 或 BD-09 偏移坐标系的国内网络地图（如高德、百度、腾讯），而车载 GPS 轨迹使用标准 WGS-84 坐标。

处理步骤：
1. 打开 `设置 > 存储 (Settings > Storage)`，在 `已导入的底图 (Imported basemaps)` 中点击 `导入底图文件… (Import basemap files…)`，导入 PNG、JPEG 或 WebP 格式且采用 Web 墨卡托网格（`EPSG:3857`）的栅格 `.mbtiles` 文件，并按实际内容将其类型设为 `道路图 (Street map)` 或 `卫星 (Satellite)`。
2. 如需自制底图，使用 Geofabrik 导出的 OpenStreetMap 数据、Copernicus Sentinel-2 或 USGS Landsat、日本国土地理院（GSI）数据，在 QGIS 中通过 `生成 XYZ 瓦片（MBTiles）` 导出 WGS-84 / EPSG:3857 栅格文件，勿使用 GCJ-02 / BD-09 坐标系地图。
3. 回到 `GPS Epoch`，点击地图右下角 `适应 (Fit)` 居中轨迹；若点击轨迹点提示缺少视频帧，请等待视频加载完成，或检查该时间点是否位于已绑定视频的时间范围内。

相关页面：GPS Epoch、设置 > 存储 (Settings > Storage)

## 统计与导出

本节解释在 `统计导出设置 (Statistics & export settings)` 与 `导出预览 (Export preview)` 中常见的准入阻塞报错、旧版 `v2` 数据集重建要求、验证过期与帧索引冲突，以及导出文件中 `MISSING` / `NOT_APPLICABLE` 单元状态和瞳孔变化率单位规范的含义。

### 报错 Statistics source unavailable 或 Not enough data for statistics

出现位置：在 `统计导出设置 (Statistics & export settings)` 的 `数据来源 (Data sources)` 或 `数据集 (Dataset)` 步骤中，录制行状态显示 `受阻 (Blocked)`，或运行统计分析时报错 `统计来源不可用 (Statistics source unavailable)`、`统计数据不足 (Not enough data for statistics)`。

原因：统计模块要求纳入的每条录制均通过前置阶段检查并达到 `就绪 (Ready)` 状态：必须具备可用的眼动事件运行、有效的视频分析源快照以及已在 `Epoch 复核 (Epoch Review)` 确认发布的 Epoch 设计与区间（仅草稿状态会阻塞）。若选择计算 AOI 指标，所选数据源上还必须存在已完成复核发布的 AOI 映射（`已复核 (Reviewed)`）；若已复核的 AOI 映射位于另一分析源（状态显示 `其他数据源 (Other source)`），则 AOI 指标无法通过该源读取。此外，组间统计至少需要 2 个兼容且已生成数据的被试数据集。

处理步骤：
1. 在 `数据来源 (Data sources)` 表格查看 `资格与受阻阶段 (Eligibility & Blocking Stage)` 列的具体原因，按提示点击 `前往事件 (Go to Events)`、`前往同步 (Go to Sync)` 或 `前往 Epoch (Go to Epoch)` 补全缺失步骤。
2. 确认所有待纳入录制的 Epoch 状态均显示为 `已发布 (Published)`；若需导出 AOI 指标，先到 `AOI 复核 (AOI Review)` 在当前分析源下完成复核并发布。
3. 点击 `刷新状态 (Refresh status)` 后，勾选状态为就绪的录制（或点 `全选就绪项 (Select all ready)`），并在 `条件与指标 (Conditions & metrics)` 至少勾选一个指标；做组间对比时，确保至少生成 2 位被试的数据集。

相关页面：统计导出设置 (Statistics & export settings)、Epoch 复核 (Epoch Review)、AOI 复核 (AOI Review)

### 报错 Legacy dataset needs rebuilding（LEGACY_DATASET_REBUILD_REQUIRED）

出现位置：在 `导出预览 (Export preview)` 选择 `分析就绪 (Analysis-ready)` 或 `心理学宽表 (Psychology Wide)` 等规范投影格式执行验证或导出时，报错 `旧版数据集需要重建 (Legacy dataset needs rebuilding)`（错误码 `LEGACY_DATASET_REBUILD_REQUIRED`）。

原因：早期构建并不可变保存的 `analysis-dataset/v2` 旧版数据集缺少 `v3` 规范分析单元表与完整的事件/校准/有效性汇总结构。为避免将旧版帧展开结果或占位值直接伪装成当前口径的宽表导出，系统禁止将 `v2` 数据集重新标记为 `v3` 分析就绪或心理学宽表输出，仅允许将其作为 `Fully Long`（`fully_long`）交换/审计数据读取。

处理步骤：
1. 若只需做历史结果归档或审计查看，可在导出设置中仅导出长表交换格式（`Fully Long`）。
2. 若需要完整的 `v3` 分析就绪表、心理学宽表（`analysis_wide.csv` / `analysis_wide.parquet`）及 SPSS 脚本（`analysis.sps`），在左侧导航或页面顶部切换回 `统计导出设置 (Statistics & export settings)` 的 `数据集 (Dataset)` 步骤。
3. 核对当前的指标选择与数据源状态后，点击 `生成数据集 (Materialize dataset)` 基于当前配方重新生成 `v3` 数据集，完成后再进入 `导出预览 (Export preview)` 导出。

相关页面：统计导出设置 (Statistics & export settings)、导出预览 (Export preview)

### 报错 Statistics validation expired 或 Statistics frame index incompatible

出现位置：生成预览、校验配方或执行数据集物化/导出时，弹出 `统计验证已过期 (Statistics validation expired)`、`统计帧索引不兼容 (Statistics frame index incompatible)`、`统计指标不可用 (Statistics metric unavailable)` 或 `统计结构不兼容 (Statistics schema incompatible)`。

原因：当配方校验通过后，用户又更改了入选指标、调整了纳入录制列表，或上游的 Epoch 修订、AOI 复核发布与事件运行发生变化时，原先的验证快照失效，触发 `统计验证已过期`。当所选录制的帧时间轴或分析源与冻结快照中的帧索引不匹配（例如混用了不同步源或被替换的视频）时，触发 `统计帧索引不兼容`。若所选分析单位不支持该指标（例如 `blink_rate_hz` 不支持单帧/单事件级分析单位），则会报指标不可用。

处理步骤：
1. 在 `统计导出设置 (Statistics & export settings)` 的 `数据来源 (Data sources)` 步骤点击 `刷新状态 (Refresh status)`，确认所有纳入录制的事件、同步源、AOI 复核与 Epoch 复核均为最新有效状态。
2. 回到 `条件与指标 (Conditions & metrics)` 检查已选指标是否全部显示可用，移除与当前数据源或分析单位不兼容的指标。
3. 切换至 `数据集 (Dataset)` 步骤，重新点击 `生成预览 (Generate preview)` 完成校验，然后点击 `生成数据集 (Materialize dataset)` 生成最新快照再导出。

相关页面：统计导出设置 (Statistics & export settings)、导出预览 (Export preview)

### 导出表格中出现 MISSING 或 NOT_APPLICABLE（如 NO_SACCADE、PUPIL_VALIDITY_UNAVAILABLE、DIRECTED_EDGE_TABLE_USE_FULLY_LONG）

出现位置：查看 `导出预览 (Export preview)` 表格或打开导出的 `analysis_cells.csv`、`analysis_wide.csv` 时，部分指标值为空且对应 `*_status` 列显示 `MISSING` 或 `NOT_APPLICABLE`，原因列显示 `NO_SACCADE`、`PUPIL_VALIDITY_UNAVAILABLE` 或 `DIRECTED_EDGE_TABLE_USE_FULLY_LONG` 等代码。

原因：HMET 严格区分“实测为 `0`”、“输入缺失（`MISSING`）”和“结构上不适用（`NOT_APPLICABLE`）”，绝不以 `0` 填充缺失值。当某单元没有检测到扫视事件时，扫视计数为 `0`，而扫视均值指标（如 `saccade_duration_mean_ms`、`saccade_amplitude_mean_deg`）返回 `NOT_APPLICABLE`（原因 `NO_SACCADE`）；当瞳孔数据缺少逐眼有效性标记或遮挡标记时，瞳孔指标返回 `MISSING`（原因 `PUPIL_VALIDITY_UNAVAILABLE`）；当在细胞宽表或常规单元表中选择 `aoi_transition_count` 或 `aoi_transition_probability` 时，由于有向转移（`from_AOI -> to_AOI`）是二维边表而非单格标量，单元表中标记为 `NOT_APPLICABLE`（原因 `DIRECTED_EDGE_TABLE_USE_FULLY_LONG`）。

处理步骤：
1. 统计分析前同时检查数值列与对应的 `*_status`、`*_missing_reason` 列，不要把 `MISSING` 或 `NOT_APPLICABLE` 直接替换为 `0`。
2. 若出现 `NO_SACCADE` 或 `NO_POST_ONSET_FIXATION`，属于该条件单元内未发生对应眼动事件的正常结构缺失，应在混合模型或缺失值处理中按缺失对待。
3. 若出现 `PUPIL_VALIDITY_UNAVAILABLE` 或 `EFFECTIVE_FIXATION_AOI_UNAVAILABLE`，请核查原始设备导出文件是否包含瞳孔有效性列，或确认是否在当前分析源上发布了 `AOI 复核 (AOI Review)`；若需导出完整的 AOI 有向转移矩阵，请读取导出包中的 `analysis_fully_long.csv`（或 `analysis_long.csv`）。

相关页面：统计导出设置 (Statistics & export settings)、导出预览 (Export preview)

### 为什么 pupil_change_rate_mean_mm_s 使用 mm/s 且采用 ±20 ms 眨眼边缘剔除

出现位置：在 `条件与指标 (Conditions & metrics)` 选择瞳孔指标，或阅读导出的 `data_dictionary.csv` 与瞳孔统计结果时，发现 `pupil_change_rate_mean_mm_s` 的单位为 `mm/s`，且部分眨眼前后样本未被计入 `pupil_mean_mm`、`pupil_sd_mm` 和 `pupil_change_rate_mean_mm_s`。

原因：`pupil_change_rate_mean_mm_s`（平均瞳孔变化率）计算的是相邻有效采样点之间瞳孔直径绝对变化率 `|Δp| / Δt`（单位为毫米每秒，`mm/s`）。为防止眨眼期间眼睑闭合导致的伪影拉偏均值与变化率，系统会自动剔除落在眨眼事件区间及前后各 `20 ms`（`±20 ms` 眨眼边缘窗口）内的样本，同时排除显式标记为遮挡（`occluded` / `in_blink`）或无效的样本。此外，计算变化率时仅配对处于同一眼别模式（同为左眼 `L`、右眼 `R` 或双眼均值 `LR`）且时间间隔不超过 `2.5 ×` 中位采样间隔（`pupil_median_dt`）的连续样本，避免跨越长数据缺口或单/双眼切换产生虚高导数。

处理步骤：
1. 汇报瞳孔指标时保留单位（`mm` 与 `mm/s`），并在方法部分注明已执行有效性过滤与 `±20 ms` 眨眼边缘剔除。
2. 若某单元出现 `NO_CONTIGUOUS_PUPIL_PAIR` 或 `NO_VALID_PUPIL_SAMPLE`，检查该时段是否眨眼过于频繁、采样丢失严重，或眼别模式频繁在单眼与双眼间切换。
3. 若报 `PUPIL_VALIDITY_UNAVAILABLE`，检查原始录制是否包含左/右眼瞳孔有效性字段（如 `pupil_left_valid`、`pupil_right_valid`）。

相关页面：统计导出设置 (Statistics & export settings)、导出预览 (Export preview)
