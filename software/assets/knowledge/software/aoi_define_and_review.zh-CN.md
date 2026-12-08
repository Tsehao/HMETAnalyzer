# AOI 定义与 AOI 复核操作指南

## AOI 定义前置条件、视频来源与预览设置

`AOI 定义 (AOI Define)` 页面用于在视频帧或外部参考图上定义兴趣区域（AOI），并将眼动注视点自动映射到各个 AOI 上。运行 AOI 映射前，目标录制必须具备可用的眼动事件结果（在 `事件 (Events)` 页面运行并完成的 `Event Run`，或设备原厂自带事件）；若计划将注视点映射到外部固定或运动相机画面上，还需先在 `同步 (Sync)` 页面完成时间对齐、空间注视转移并生成 `sync:...` 外部分析源。

画布上方工具栏包含 `视频来源 (Video source)` 与 `预览：事件运行 (Preview: Event run)` 两个下拉框，以及 `注视 (Gaze)`、`注视轨迹 (Gaze trail)`、`AOI 掩膜 (AOI masks)` 三个叠加开关。在 `视频来源 (Video source)` 中可切换 `原始场景 (Original scene)` 或已同步的外部分析源；当选择了 `sync:...` 外部来源时，`预览：事件运行 (Preview: Event run)` 会锁定并沿用同步阶段固定的事件投影，如需预览其他事件运行需先切回场景来源。底部提示明确说明：`映射使用每个 AOI 自身的来源；事件选择只影响预览 (Mapping uses each AOI's own source; the event picker only changes the preview)`。顶部栏显示当前 `AOI` 数量，并提供 `运行监控 (Run Monitor)`、`复核 (Review)` 与 `管理版本… (Manage versions…)` 按钮；左侧录制列表支持多选复选框，行状态会标注 `场景 · 事件 (Scene · Events)`、`外部已同步 (Ext synced)`、`同步 · 事件 (Sync · Events)`、`AOI 已映射 (AOI mapped)` 或 `AOI 已复核 (AOI reviewed)`。

## 三种 AOI 定义方法概述与库管理

右侧上方 `AOI 库 (AOI library)` 面板提供三种定义入口按钮：`Frame`、`照片 (Photo)` 与 `YOLO`，分别对应三种不同数据源与分割策略，均支持在动态自然场景视频中识别并跟踪目标物体：

- `Frame`（标签 `帧 (Frame)` / `相似度 (Similarity)`）：直接暂停当前视频并在画面上点选目标，由 SAM2 分割出掩膜并作为参考模板在视频帧中匹配。
- `照片 (Photo)`（标签 `照片 (Photo)`）：上传被摄物体多角度照片并用 SAM2 标注掩膜；确认 2 张及以上照片时启用并默认使用自定义 `照片 YOLO (Photo-trained YOLO)` 模型训练，仅 1 张照片时使用单参考匹配。
- `YOLO`（标签 `YOLO`）：调用预训练 `BDD100K YOLO26s` 检测器按语义类别逐帧识别常见交通与道路目标，无需手工分割掩膜。

已保存的 AOI 会以卡片形式列在 `AOI 库 (AOI library)` 中，显示颜色圆点、名称、参考数量或模式副标题以及类型标签；点击卡片可选中该 AOI 查看或编辑，点击右侧关闭图标可删除该 AOI。

### 方法一：Frame 单帧 SAM2 交互分割

在 `AOI 库 (AOI library)` 中点击 `Frame` 按钮可进入单帧交互分割流程。右下角 `映射运行 (Mapping run)` 标题旁会显示当前硬件管线徽章（`V3 管线 · GPU (V3 pipeline · GPU)`、`V3 管线 · CPU（较慢） (V3 pipeline · CPU (Slow))` 或 `V3 管线 · 低显存 (V3 pipeline · Low VRAM)`）。在无 GPU 或低显存设备上，`Frame` 按钮会弱化显示，点击时会先弹出 `性能提示 (Performance notice)`，提示运行速度较慢并提供继续操作或 `改用 YOLO (Use YOLO)` 选项。

进入编辑状态后，需先在播放器中暂停视频并定位到目标清晰可见的画面，随后直接在暂停帧上点击目标区域添加 SAM2 提示点（界面提示 `在暂停帧上点击添加点，然后保存 AOI。 (Click the paused frame to add points, then save the AOI.)`）。分割过程中可使用编辑区内的 `撤销 (Undo)` 退回上一个点、用 `清除 (Clear)` 清空当前提示点，或点击 `取消 (Cancel)` 退出单帧编辑。当 SAM2 生成候选掩膜后，点击 `保存 AOI (Save AOI)` 填写名称、颜色与应用范围即可存入库中。

### 方法二：照片 AOI 自定义 YOLO 训练流程（需 2 张及以上照片）

点击 `照片 (Photo)` 按钮会打开 `添加照片 AOI (Add photo AOI)` 对话框。在第一步定义表单中输入 `名称 (Name)`、可选 `描述 (Description)`、`颜色 (Colour)`，选择 `应用范围 (Applies to)`（`全部被试 (All participants)` 或 `选择录制 (Selected recordings)`），并通过 `选择参考图片 (Select reference images)` 导入一张或多张清晰的不同角度与距离的 PNG 或 JPEG 照片（单边上限 `12,000 px`，总像素上限 `48,000,000` 像素；系统自动执行 EXIF 方向归一化与基于 SHA-256 的内容去重）。点击 `进行 AOI 物体编辑 (Edit AOI object)` 后窗口展开：开启 `激活 SAM (Activate SAM)`，左键点击物体（右键标记背景排除点），确认掩膜覆盖目标后点击 `确认 (Confirm)` 并依次完成全部照片。

所有照片确认完毕后，下方出现匹配方式选择面板：若仅确认了 `1` 张照片，系统仅支持 `现有匹配（单参考） (Existing matching (single reference))`；若确认了 `2` 张及以上照片，`照片 YOLO (Photo-trained YOLO)`（后端 `CUSTOM_YOLO_SEG`）可用并被设为默认，若切回单参考匹配则需在下拉框中指定唯一主照片。保存照片 AOI 时不会立即触发训练；当点击 `运行映射 (Run mapping)` 且所选范围内包含未训练（`UNTRAINED`）、照片已变更（`STALE`）或新增的照片 YOLO AOI 时，会弹出 `训练照片 YOLO 模型 (Train the photo model)` 确认窗口，展示各 AOI 照片数量、预计训练耗时（单位分钟）及 `这些 AOI 互不重叠 (These AOIs never overlap)` 选项（若一个 AOI 可能遮挡或包含另一个 AOI，需取消勾选）。点击 `训练 (Train)`（若库内存在其他就绪 AOI 也可点击 `跳过这些 AOI (Skip these AOIs)`）并在训练完成后进入 `检查照片 YOLO 模型 (Check the photo model)` 阶段，逐张浏览抽样注视帧上的识别结果；确认无误后点击 `使用此模型 (Use this model)` 即可自动进入批处理映射，若效果不佳可点击 `丢弃 (Discard)`。

### 方法三：预训练 YOLO 语义标签（AoiSemanticDialog）

点击 `YOLO` 按钮会打开 `新建 YOLO 语义 AOI (New YOLO semantic AOI)` 对话框，通过预训练检测器逐帧识别目标类别，无需手动点选或上传参考照片。表单包含以下配置项：

- `检测模型 (Detection model)`：当前提供 `BDD100K YOLO26s`（`bdd100k_yolo26s_det`）。
- `参考语义 (Reference semantics)`：提供常见语义预设，包括 `车辆 (Vehicle)`、`行人 (Pedestrian)`、`骑行者 (Rider)`、`交通信号灯 (Traffic light)`、`交通标志 (Traffic sign)`、`两轮车 (Two-wheeler)`、`卡车 (Truck)`、`公交车 (Bus)`、`火车 (Train)` 与 `自定义 (Custom)`。
- `AOI 名称 (AOI name)` 与 `检测类别 (Detection classes)`：支持从 13 个 BDD100K 原始类别中勾选并合并到同一个 AOI（例如合并 `car`、`truck` 与 `bus`），完整类别包括 `person`、`pedestrian`、`rider`、`car`、`truck`、`bus`、`train`、`motor`、`motorcycle`、`bike`、`bicycle`、`traffic light` 与 `traffic sign`。
- `颜色 (Colour)` 与 `应用范围 (Applies to)`：可选择预设色板或输入十六进制色值，并设定应用于 `全部录制 (All recordings)` 或 `所选录制 (Selected recordings)`（支持 `全选 (Select all)` / `清空 (Clear)`）。
- `置信度阈值 (Confidence threshold)`：滑块范围 `0.05–0.95`（步长 `0.05`，默认 `0.25`），低于该置信度的检测框将被忽略；调高可减少误检，调低可减少漏检。

完成配置后点击 `保存 AOI (Save AOI)`（编辑现有条目时显示 `保存修改 (Save changes)`）即可将语义 AOI 加入库中。

## AOI V3 映射参数与批量运行映射

在 `AOI 定义 (AOI Define)` 页面右下角 `映射运行 (Mapping run)` 区域可配置 V3 管线全局匹配参数（对应 `AoiPreferences`）：

- `帧覆盖率 (Frame coverage)`（`coverage_mode`）：可选 `25%`（后端 `slow`，默认）、`50%`（`medium`）与 `100%`（`fast`），决定每个注视事件参与视觉匹配检验的候选帧抽样比例。
- `每帧候选数 (Candidates per frame)`（`spatial_shortlist_max_per_frame`）：步进器范围 `1–16`，默认 `4`，限制单帧内进入精排的候选目标区域上限。
- `最低匹配分 (Minimum match score)`（`matched_score_minimum`）：步进器范围 `0.10–0.99`（步长 `0.05`，默认 `0.60`），得分低于该门槛的匹配视为无效并保持未映射状态。
- `领先分差 (Lead margin)`（`matched_margin_minimum`）：步进器范围 `0.00–0.50`（步长 `0.02`，默认 `0.06`），要求最优 AOI 与次优 AOI 的得分差值达到该阈值以上，否则判定为存在歧义并标记待复核。

运行批量映射时，先在左侧录制列表勾选一条或多条录制，确认 `AOI 库 (AOI library)` 至少包含一个可用 AOI，然后点击底部 `运行映射 · %1 条录制 (Run mapping · %1 recording(s))`（已有映射时显示 `重新映射 · %1 条录制 (Map again · %1 recording(s))`）。运行期间页脚与顶部 `运行监控 (Run Monitor)` 会实时更新百分比与剩余时间估算；完成后按钮区会显示 `复核映射结果 (Review mapping results)`，点击即可进入 `AOI 复核 (AOI Review)` 页面。

## AOI 复核页面：逐注视核对与低置信度导航

`AOI 复核 (AOI Review)` 页面用于核对自动映射结果并修正存疑的注视点标签。左侧录制列表仅允许点击已完成 AOI 映射的录制，并区分 `已映射 · 待复核 (Mapped · to review)` 与 `已复核 · 已发布 (Reviewed · published)` 状态。顶部状态栏实时显示当前 `版本 (VERSION)`（如 `v1`）、`注视点 (FIXATIONS)` 总数与 `低置信度 (LOW CONF)` 数量，并提供 `AOI 定义 (AOI Define)` 与 `管理版本… (Manage versions…)` 入口。

中间工具栏支持选择已存在映射的 `视频来源 (Video source)`、切换 `注视 (Gaze)`、`注视轨迹 (Gaze trail)` 与 `映射掩膜 (Mapping masks)` 叠加层，以及点击 `‹ 上一个 (‹ Prev)` / `下一个 › (Next ›)` 切换注视点。播放栏下方显示三轨 `时间轴 (Timeline)`：`注视点 (Fixation)` 轨、`AOI` 轨与 `置信度 (Confidence)` 轨（图例为 `高 (High)`、`中 (Med)`、`低 (Low)` 与 `手动 (Manual)`）。右侧 `AOI 复核 (AOI review)` 信息卡会展示当前注视点编号与帧范围（如 `#12 · F100–115`）、状态徽章（`正常 (OK)`、`待复核 (Needs review)`、`未映射 (Unmapped)`、`手动 (Manual)`、`无 (None)`）、匹配分数以及提示原因（如 `多个 AOI 分数接近 (AOI scores too close)`、`高于门槛 (above cutoff)` 或 `低于门槛 (below cutoff)`）。点击 `低置信度 (Low conf)` 控件左右箭头可在边界注视点间快速跳转；该控件旁边的数值框（默认 `0.05`，可调范围 `0.01–0.50`）用于设定距离匹配门槛多近以内被计入低置信度范围，修改该范围只改变筛选列表，不改动底层自动映射得分。

### 非破坏性修订草稿与发布复核版本供统计使用

在 `AOI 复核 (AOI Review)` 页面对单个注视点进行的修改采用非破坏性两级修订机制，不会覆盖原始自动映射版本。核对时可先在 `AOI 库 (AOI library)` 中点击目标 AOI（或按 `↑` / `↓` 键切换），再点击 `确认 AOI (Confirm AOI)`（快捷键 `Enter`），也可直接按数字键 `1–9` 立即将当前注视点分配给对应序号的 AOI；点击 `删除 AOI (Delete AOI)`（快捷键 `Delete`、`Backspace` 或 `D`）可清除当前注视点的 AOI 归属，点击 `恢复自动 (Restore auto)` 可撤销人工改动并还原自动结果；`Left` / `Right` 键用于在前后注视点之间步进，`Space` 键控制视频播放/暂停。

每一次单注视确认、删除或恢复操作都会立即保存为一条暂存决策草稿（页面提示 `未编辑的注视点保留自动 AOI 映射 (Unedited fixations keep automatic AOI mapping)`），此时父映射版本保持不变，时间轴也会即时反映暂存结果；若存在待执行的批量草稿，右侧标题旁会出现 `应用 (Apply)` 按钮，另可在 `映射版本 (Mapping version)` 下拉框切换或使用 `删除所选版本 (Delete selected version)`（存在多个版本时可用）管理历史版本。完成本份录制的人工核验后，必须点击右下角主按钮 `确认复核完成 (Confirm review complete)`（若已发布后又新增了编辑，按钮变为 `确认新的修改 (Confirm new edits)`）：系统会将暂存的人工修正与保留的自动结果合并固化为一个不可变的子版本，并将状态标记为 `复核已完成 (Review complete)`。后续 `统计 (Statistics)` 页面在读取该录制的 AOI 指标时，会自动采用这一已发布的复核生效版本，确保统计结果反映人工复核后的最终标注。
