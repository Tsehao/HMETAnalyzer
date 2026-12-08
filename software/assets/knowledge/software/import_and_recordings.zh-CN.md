# 数据导入、设备适配与录制管理

## 支持的原生设备与数据要求

HMET Analyzer 在新建项目与数据导入流程中内置三款原生头戴式眼动仪适配器，以及自动检测模式：

- `Sol Glasses`（`sol_glasses`）：需要原始目录下包含 `gaze_data.csv`、`video_timestamp.csv` 与 `sceneview.mp4`。
- `AIS Glasses`（`ais_class4`，AIS Class 4）：需要 `gaze.csv`、`scene_frames.csv` 与 `scene.mp4`；可选的瞳孔（`pupil.csv`）、眨眼、IMU、实验标记（`events.csv`）及 GPS 文件会在导入时自动识别并保留。
- `MindLink`（`mindlink`，AdHawk MindLink）：需要 `meta_data.json` 及各分段的 `session-N.mp4` 与 `gaze_data-N.csv`。导入阶段会把多段视频合并为 `session_merged.mp4` 并统一时间轴，同时读取瞳孔、眨眼与 `gps.csv`；`meta_data.json` 中的姓名、年龄、性别等个人隐私字段不会导入。
- `自动检测 (Auto-detect)`（`auto`）：扫描子文件夹，按各自匹配到的设备适配器分别转换录制。

原生设备之外的未支持眼动仪（如 Pupil Labs 或 Tobii）可通过自定义导入向导生成规则适配器；外部运动相机视频（`.mp4`、`.mov`、`.m4v`、`.avi`、`.mkv`）可在导入后通过附加流绑定接入同步流程。

## 标准数据导入流程与导入检查

标准导入有两个入口：在 `创建新项目 (Create a new project)` 对话框填写数据来源目录后，通过只读批量检查进入 `导入检查 (Import check)` 对话框（`ImportReviewDialog`）；或在已打开项目内通过左侧导航进入 `项目 → 数据导入 (Project → Import)` 页面（`ImportPage`）追加录制。

项目新建默认采用相对链接存储模式（`relative_link`）：场景视频不作复制或重编码，而是在 `source/` 中建立指向原始视频的相对符号链接，CSV 与 JSON 文件则复制为带 SHA-256 校验的只读快照；后端接口另保留 `copy_all` 模式定义，编辑已有项目或向其追加录制时会沿用该项目既有的存储模式。

### 数据导入页（ImportPage）三步校验与导入

`数据导入 (Data Import)` 页面上方以三段步骤条展示当前进度：`来源与适配器 (Source & adapter)` → `校验结构 (Validate schema)` → `导入 (Import)`。

在 `1. 来源目录与设备适配器 (1. Source directory & device adapter)` 卡片中，用户从 `设备适配器 (Device adapter)` 下拉框选择内置适配器、`自动检测 (Auto-detect)` 或已保存的自定义设备，随后通过 `浏览… (Browse…)` 按钮或拖拽文件夹到投放区（`将原始录制文件夹拖放到此处 / Drag and drop a raw recording folder here`）指定 `来源文件夹 (Source folder)`。点击 `检查源数据 (Inspect Source Data)` 执行只读校验，不向项目写入任何文件。

`2. 校验清单 (2. Validation checklist)` 卡片会显示匹配到的适配器、置信度及阻断问题清单。在未选择来源目录、未运行检查或清单存在失败项时，点击按钮会分别触发 `请先选择来源文件夹 (Choose a source folder first)`、`请先检查源数据 (Inspect the source data first)` 或 `请先处理未通过的校验项 (Fix the failed checklist items)` 守卫提示，锁定导入按钮。校验全部通过后，点击 `3. 导入与数据包创建 (3. Import & package creation)` 卡片中的 `开始导入 (Start Import)` 在后台生成标准表并显示进度条；任务失败或取消后支持点击 `重试 (Retry)` 或 `取消 (Cancel)`。

### 导入检查对话框（ImportReviewDialog）与存储预检

在 `创建新项目 (Create a new project)` 点击 `创建项目 → (Create project →)` 后，控制器先对候选目录运行只读批量扫描与存储预检（`preflight_storage`）。在 `relative_link` 模式下，预检会验证系统是否具备创建符号链接权限（Windows 需开启开发人员模式），并要求源目录位于工作区根目录之下且路径中不含符号链接文件夹；单文件超过 64 MiB 的未知二进制文件会在导入前被拒绝。

通过预检后打开 `导入检查 (Import check)` 窗口，顶部摘要栏显示 `项目名称 (Project name)`、`文件夹 (Folder)`、`设备类型 (Device type)` 以及 `发现 (Found)`、`可导入 (Importable)`、`受阻 (Blocked)` 统计数字。下方清单按问题优先顺序列出每个数据组的 `状态 (Status)`（`可导入 / Importable`、`警告 / Warning`、`受阻 / Blocked`）、`数据组 (Data group)`、`设备 (Device)`、`必需文件 (Required files)`、`附加数据 (Extra data)`（`GPS`、`IMU`、`外部事件 / External events`、`外部视频 / External video`）与 `说明 (Notes)`。

确认无误后点击 `开始导入 N 组 (Import N group(s))`，系统会在正式写入前再次核验各组文件指纹是否发生变化，随后原地显示 0–100% 进度条并自动跳过受阻项；导入完成后按钮切换为 `关闭 (Close)`。

## 自定义导入向导（未支持设备）

对于尚未内置适配器的眼动仪（如 Pupil Labs 或 Tobii），可在 `创建新项目 (Create a new project)` 卡片的设备网格中点击虚线卡片 `添加未支持的数据 (Add unsupported data)`，启动四步自定义导入向导（`CustomImportDialog`）。

向导引导用户选择一份样本录制文件夹、确认自查须知、完成文件与标准字段映射，并在前 1,000 个样本上试运行验证，最终保存为可复用的自定义设备规则。已保存的设备会带有 `自定义 (Custom)` 标签显示在新建项目页面和导入适配器列表中，可通过卡片右上角的 `设备选项 (Device options)` 菜单执行 `重命名… (Rename…)`、`编辑映射… (Edit mapping…)` 或 `移除设备 (Remove device)`（将规则文件移至自定义设备目录下的 `deleted` 文件夹以便手工恢复）。

### 来源选择、免责须知与自动分析

向导第 1 步 `1 数据来源 (1 Source)` 提供三个设备家族选项：`Pupil Labs`（Neon、Invisible、Pupil Core）、`Tobii`（Pro Glasses 3、Glasses 2、Pro Lab 导出）与 `其他 (Other)`（需填写 `厂商 / Maker` 与可选 `型号 / Model`）。随后通过 `浏览… (Browse…)` 选择 `一份样本录制文件夹 (One sample recording folder)`，页面下方会列出检测到的 `表格 (table)`、`JSON Lines (jsonl)` 与 `视频 (video)` 文件（最多展示前 12 行）。

第 2 步 `2 须知 (2 Notice)` 说明自定义规则未经官方逐一验证、程序与本地模型建议均可能出错，需勾选 `我知道转换后的数据需要我自己核对。 (I understand that I need to check the converted data myself.)` 后才能点击 `分析样本 (Analyse sample)`。

进入分析阶段后，后端（`CustomImportFlow`）先在 1 秒内完成文件嗅探与启发式列候选提取；若本地对话模型可用，则加载模型并结合厂商设备笔记发出受 JSON Schema 枚举约束的询问（单次流程最多 7 次模型调用，单步超时 60 秒，典型耗时约 20 秒），模型返回的每个文件名、列名与单位均须再次通过程序规则校验（如时间单调性、采样率区间、坐标范围）才会填入映射表。

### 字段映射与 AI 辅助/手动调整

第 3 步 `3 字段映射 (3 Mapping)` 顶部先确认三类源文件路径：`眼动文件 (Gaze file)`、`场景视频 (Scene video)` 与 `帧时间 (Frame times)`（若无单独帧时间表，默认选择 `从视频文件读取 / From the video file`）。

下方映射表将原始列绑定到五个标准字段：

- `时间 (Time)`：选择单调递增时间列及单位（`秒 / Seconds`、`毫秒 / Milliseconds`、`微秒 / Microseconds`、`纳秒 / Nanoseconds`）。
- `注视点 (Gaze point)`：选择 `x 列 (x column)`、`y 列 (y column)` 与坐标空间（`像素 / Pixels`、`0–1，原点在左上 / 0–1, origin top-left`、`0–1，原点在左下 / 0–1, origin bottom-left`）。
- `有效样本 (Valid sample)`：可选 `不映射（有注视点即视为有效） (Not mapped (a gaze point means valid))`，或指定标志列（`等于 %1 时有效 / Valid when = %1`）与置信度阈值列（`≥ %1 时有效 / Valid when ≥ %1`，默认阈值 0.6）。
- `左眼瞳孔 (Left pupil)` 与 `右眼瞳孔 (Right pupil)`：可选，固定按 `毫米 (Millimetres)` 读取。

每行同时显示样本值预览与 `可信度 (CONFIDENCE)` 徽章（`高 / High`、`中 / Medium`、`需核对 / Check`、`已编辑 / Edited`）。标为 `需核对 (Check)` 的行会以浅底高亮提示人工核对；手动改动任意列或换算方式后，对应行徽章自动变为 `已编辑 (Edited)`。

### 试运行检查与保存自定义设备

在映射页点击 `检查转换 (Check conversion)` 进入第 4 步 `4 检查并保存 (4 Check and save)`。程序在内存中对样本文件夹前 `1,000` 行执行试转换（不修改原文件夹），并展示五项汇总指标卡：`已检查样本 (Samples checked)`、`采样率 (Sample rate)`（合理区间为 `30–2000 Hz`）、`有效 (Valid)`、`落在画面内 (Inside the picture)` 与 `与视频时间吻合 (Matches video time)`。

指标卡下方显示最多 6 帧 `抽查画面 (Spot-check frames)`，在场景缩略图上叠加红点，用于目视核对注视点位置与上下方向是否对齐。`检查项 (Checks)` 列表汇总通过项（绿）、提醒项（橙）与阻断错误（红）；若时间单位选错导致采样率异常或时间戳与视频不重叠，系统会给出单位切换建议并锁定保存按钮，用户可点击 `返回字段映射 (Back to mapping)` 修正。

无红色阻断问题后，在右侧填写 `设备名称 (Device name)`（例如 `实验室 Neon / Lab Neon`），点击 `保存设备 (Save device)` 即可注册并启用该适配器。

## 附加数据流绑定与批量绑定

标准眼动表（`gaze_samples.parquet`）与主场景视频（`sceneview.mp4`）在导入阶段确定，导入后在项目概览页不可更换；而 `GPS`、`IMU`、`外部事件 (External events)` 与 `外部视频 (External video)` 四类附加数据流，可在 `项目 → 概览 (Project → Overview)` 的 `各录制处理进度 (Pipeline by recording)` 矩阵或 `数据管理 (Data management)` 抽屉中随时绑定、更换、解绑或批量套用。

点击矩阵中的空白单元格（悬停显示 `+ 绑定 / Bind`）或数据管理抽屉中的 `绑定… (Bind…)` 即可打开单录制绑定对话框（`StreamBindingDialog`）；点击已有流单元格会弹出操作菜单，支持 `更换文件… (Change file…)`、`套用到其他录制… (Apply to other recordings…)`（仅限表格式流）、`清除过期标记 (Clear the out-of-date mark)` 与 `解除绑定 (Unbind)`。

### 单录制附加流绑定（StreamBindingDialog）

单录制绑定弹窗标题为 `为 %1 绑定附加数据 (Bind extra data to %1)`，顶部可切换 `数据类型 (Data kind)`：`GPS`、`IMU`、`外部事件 (External events)`（四步流程：`1 选择文件` → `2 列` → `3 时间` → `4 检查并保存`）或 `外部视频 (External video)`（两步流程：`1 选择文件` → `2 检查并保存`）。

- **第 1 步 选择文件**：对表格流，弹窗扫描当前录制目录并标出似然提示（`像是 %1 / Looks like %1`），也可通过 `浏览… (Browse…)` 选择外部文件（`.csv`/`.tsv`/`.txt`、事件支持 `.json`，视频支持 `.mp4`/`.mov`/`.m4v`/`.avi`/`.mkv`）。外部视频仅记录链接，时间与画面对齐在 `同步 (Sync)` 页面完成。
- **第 2 步 列**：映射必需和可选列，包括 GPS（`时间`、`纬度`、`经度`、`速度`、`航向`、`海拔`、`定位精度`）、外部事件（`时间`、`事件名称`、`持续时间`）和 IMU（`时间`、`角速度 X/Y/Z`、`加速度 X/Y/Z`），并设置时间单位（`秒`、`毫秒`、`微秒`、`纳秒`、`ISO 日期时间`）或固定单位（`度`、`米`、`文本`）。
- **第 3 步 时间**：选择时间对齐方式——`两边都是真实日期时间 (Both use real date and time)`（需录制有真实 UTC 起点）、`和录制用同一个时钟 (Same clock as the recording)` 或 `手动填写录制开始时间 (Enter the recording's start time)`，可加毫秒平移并在轨道条预览重叠区间。
- **第 4 步 检查并保存**：核对行数、重叠比例、采样率和前几行预览。若替换会影响现有结果（`GPS 分段`、`由事件生成的分段`、`注视映射结果`、`同步结果`），须勾选 `把它们标为过期，并绑定新文件 (Mark them out of date and bind the new file)` 才能 `绑定 (Bind)`；非视频流还可勾选 `完成后把同样的设置套用到其他录制 (Then apply the same settings to other recordings)`。

### 批量流绑定（StreamBatchDialog）

点击概览页右上角 `绑定附加数据… (Bind extra data…)`、单元格菜单中的 `套用到其他录制… (Apply to other recordings…)`，或在单录制绑定完成时勾选批量套用选项，均可打开 `套用到其他录制 · %1 (Apply to other recordings · %1)` 对话框。批量模式支持 `GPS`、`IMU` 与 `外部事件 (External events)` 三类表格流（不包含外部视频），沿用已在某份录制上配置好的列映射、单位与对时设置作为规则模板。

在配置区选择 `在哪里找 (Where to look)`（`每份录制的文件夹 / Each recording's folder` 或 `数据目录下 / The data folder`）并编辑 `文件名规则 (File name rule)`（支持 `{participant}` 占位符与 `*` 通配符，禁止使用 `**` 与 `..`），点击 `重新查找 (Search again)` 对项目内录制执行只读匹配与试算检查。

列表会逐条显示每份录制的 `录制 (Recording)`、`参与者 (Participant)`、`现在 (Now)` 状态（`设备自带 / From the device`、`手动绑定 / Bound by hand`、`没有 / None`、`已解绑 / Unbound`、`文件丢失 / File missing`）、`找到的文件 (File found)`（多候选时可下拉切换，未找到时可点 `手动选择… / Choose…`）以及 `检查 (Check)` 徽章（`可以绑定 / Can bind`、`有提醒 / Warning`、`被拦下 / Blocked`、`不变 / Unchanged`）。默认仅自动勾选当前状态为 `没有` 或 `文件丢失` 的可用行，避免误替换已有文件；开启 `以后导入的新录制也自动套用 (Also apply to recordings imported later)` 后，后续新导入且缺失该流的录制也会在校验通过时自动绑定（不会覆盖设备原生文件或手动选择）。最后点击 `绑定 N 份录制 (Bind N recording(s))` 执行写入，或点击 `只保存规则 (Save rule only)`。

## 录制管理页面与批量勾选

进入左侧导航 `项目 → 录制 (Project → Recordings)` 可打开项目已导入录制的集中管理页（`RecordingsPage`），用于按元数据筛选录制、查看采样与帧数统计，以及删除和从回收站恢复录制。

需区分不同页面的操作粒度：`录制 (Recordings)` 页面本身每次点击选中单条录制并在右侧抽屉查看或删除，不提供多选复选框；多条录制的批量勾选发生在概览页的 `套用到其他录制 (StreamBatchDialog)` 表格（勾选需批量绑定附加流的录制），以及 `事件 (Events)`、`同步 (Sync)`、`AOI` 等分析页面左侧可勾选列表（`RecordList` 多选模式，用于批量运行分析任务）。

### 录制列表、筛选与元数据详情

`录制 (Recordings)` 页面右上角显示 `筛选数 / 总数` 徽章以及 `回收站 (N) (Trash (N))` 按钮。主卡片顶部的搜索框支持按录制名称、录制 ID、适配器名称或状态关键词实时筛选（`按录制名称、ID、适配器或状态筛选… / Filter by recording name, ID, adapter, or status...`）。

主表格包含六列：`录制 (RECORDING)`、`状态 (STATUS)`（显示为 `已导入 / Imported`、`就绪 / Ready`、`失败 / Failed`、`不完整 / Incomplete`、`缺失 / Missing`）、`适配器 (ADAPTER)`、`创建时间（UTC） (CREATED (UTC))`、`眼动行数 (GAZE ROWS)` 与 `场景帧数 (SCENE FRAMES)`。

点击任意行会在右侧滑出 `录制详情 (Recording Details)` 抽屉，依次展示 `录制 ID (Recording ID)`、`状态 (Status)`、`适配器 (Adapter)`、`创建时间（UTC） (Created (UTC))`、`眼动样本 (Gaze samples)` 与 `场景帧 (Scene frames)` 等只读元数据。

### 删除录制与回收站恢复

在 `录制详情 (Recording Details)` 抽屉底部点击 `删除录制 (Delete recording)` 时，系统会先加载删除依赖预检（`load_deletion_preview`）。若存在阻断型依赖（如跨录制引用约束），软件会弹窗提示阻断原因并中止删除；通过检查后弹出确认框，确认后将该录制及其项目内派生缓存移入项目 `.trash/recordings/` 目录，磁盘上的原始录制文件不会被修改或删除。

点击页面右上角的 `回收站 (N) (Trash (N))` 按钮可打开 `项目回收站 (Project trash)` 抽屉，查看每条已删除录制的名称、移入时间（UTC）与占用大小。点击条目右侧的 `恢复 (Restore)` 按钮即可将录制及其原有分析结果还原回本项目列表并同步刷新分析上下文；若某条目因冲突无法还原，界面会禁用恢复按钮并在条目下方展示具体原因说明。
