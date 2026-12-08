# 概览页与数据管理

## 页面用途与概览指标

概览（Overview）页用于汇总当前项目的录制数量、各分析阶段完成度、眼动数据质量与最近任务动态，并作为进入分析工作区或管理派生结果的入口。页面标题显示当前项目名称，副标题显示“项目数据概览 · {device_name}”（Project data overview · {device_name}）。

顶部排列四张关键指标卡，均按项目内录制总数作分母统计进度：
- **录制（Recordings）**：当前项目包含的录制总条数。
- **事件就绪（Events ready）**：已具备设备原生事件或至少完成一次事件检测运行的录制条数，格式为“就绪数 / 总录制数”。
- **AOI 已映射（AOI mapped）**：已完成 AOI 映射或已发布映射版本的录制条数。
- **Epoch 已标注（Epochs labelled）**：Epoch 状态为“已定稿”（Finalized）的录制条数。

顶部操作栏提供两个按钮：**管理数据…（Manage data…）**在项目内至少有一条录制时可用，点击后打开“数据管理”（Data management）抽屉；**继续：分析 →（Continue: Analysis →）**直接跳转到分析工作区的“事件”（Events）页面。

## 各录制处理进度与附加数据流

“各录制处理进度”（Pipeline by recording）表格按录制逐行展示处理阶段与外接附加数据状态。基础五列依次为：**录制（RECORDING）**、**时长（DURATION）**、**事件（EVENTS）**、**AOI（AOI）**、**Epoch（EPOCH）**。其中“事件”列会显示“原生”（Native）、“{n} 次运行”（{n} run(s)）或“原生 + {n} 次运行”（Native + {n} run(s)）；“AOI”列显示“已映射”（Mapped）或“已发布”（Published）；“Epoch”列显示“草稿”（Draft）、“复核”（Review）或“已定稿”（Finalized）；未完成步骤显示“—”。

表格右侧四列显示可选附加数据流：**GPS（GPS DATA）**、**IMU（IMU DATA）**、**外部事件（EXTERNAL EVENTS）**、**外部视频（EXTERNAL VIDEO）**。单元格图标与状态对应关系如下：
- 绿色对勾：**设备自带（From the device）**。
- 蓝色链接：**手动绑定（Bound by hand）**。
- `—` 或斜体“已解绑”（Unbound）：当前无绑定，鼠标悬停会显示**绑定（Bind）**按钮。
- 红色警示：**文件丢失（File missing）**，表示绑定文件找不到或绑定后被改动。
- 橙色圆点：**结果用的是旧数据（Results made from older data）**，表示在已有下游结果后更换过该流文件。

点击空单元格可直接打开绑定窗口，点击已有数据流的单元格会弹出操作菜单：**更换文件…（Change file…）**、**套用到其他录制…（Apply to other recordings…）**（外部视频不提供批量套用）、**清除过期标记（Clear the out-of-date mark）**和**解除绑定（Unbind）**。点击右上角**绑定附加数据…（Bind extra data…）**可批量绑定到多条录制。点击表格中的任意一行，则会以该录制打开“数据管理”抽屉。眼动数据与原始场景视频不能通过此表更换。

## 眼动数据质量、项目信息与最近活动

“项目”（Project）卡片列出当前项目的元数据，包括**设备（Device）**、**数据来源（Data source）**、**分析文件夹（Analysis folder）**以及非空时显示的**描述（Description）**。数据来源对应原始录制所在的父目录，分析文件夹对应项目实际存放派生数据与元数据的路径。

“眼动数据质量”（Gaze data quality）卡片右上角显示所有录制的**平均有效样本（Average valid samples）**百分比，下方列出每条录制的有效样本占比进度条（无数据时显示“暂无眼动数据” / No gaze data yet）。每条进度条上的竖向刻度线固定标在 **90%**（`qualityGoodPercent = 90.0%`）处：
- 有效样本占比 ≥ 90%：绿色（good）。
- 有效样本占比 ≥ 75% 且 < 90%：琥珀色（amber，`qualityFairPercent = 75.0%`）。
- 有效样本占比 < 75%：红色，提示在采信其分析结果前应先检查该录制的原始数据质量。

“最近活动”（Recent activity）卡片按时间倒序列出导入、事件检测、AOI 映射发布以及 Epoch 保存/待复核/定稿等记录；当 Epoch 处于未定稿状态时会标为需注意状态。尚无任务记录时显示“暂无最近任务记录”（No recent tasks recorded）。

## 打开数据管理抽屉与查看附加数据

“数据管理”（Data management）抽屉有三种打开方式：点击概览页右上角的**管理数据…（Manage data…）**，点击“各录制处理进度”（Pipeline by recording）表中的某一行，或在“事件”（Events）等分析阶段页面点击**管理版本…（Manage versions…）**。从阶段页面跳转打开时，抽屉会按来源提示自动定位到对应数据源，并在顶部显示筛选条“仅显示：{kinds}”（Showing: {kinds}），点击**显示全部（Show all）**可取消结果类型过滤。

抽屉顶部提供**录制（Recording）**下拉框，用于在项目内切换要查看的录制。当当前录制存在草稿产物时，旁边会出现**显示草稿 (%1)（Show drafts (%1)）**与**隐藏草稿 (%1)（Hide drafts (%1)）**切换按钮。右侧的**从项目排除（Exclude from project）**按钮用于将当前录制移出项目列表。

在录制选择栏下方，“附加数据”（Extra data）区域并排展示当前录制的四张数据流卡片：**GPS**、**IMU**、**外部事件（External events）**与**外部视频（External video）**。每张卡片显示当前绑定状态和文件名，并提供**绑定…（Bind…）**或**更换…（Change…）**、**解除绑定（Unbind）**以及在存在过期标记时显示的**清除过期标记（Clear out-of-date mark）**按钮。解除绑定前会先检查哪些已有结果依赖该流，并在确认弹窗中提示“这些结果会标为过期”（These results will be marked out of date）。

## 分层血缘树与上下游依赖

“数据管理”（Data management）抽屉的主体是分层因果血缘树（DataLineageTree），自上而下按六个固定阶段泳道排列某一条录制的所有数据源与派生版本：
- 第 0 层：**录制（Recording）**——根节点，标注“原文件已保护”（Original files protected），对应录制本身。
- 第 1 层：**同步（Sync）**——包含“默认视角 / 原始场景视角”（Default view / Original scene）、“外接同步”（Synced camera）分支，以及独立分支“时间对齐”（Time alignment）与“同步残留”（Sync leftovers）。
- 第 2 层：**事件（Events）**——包含“厂商原生”（Vendor native）与每次重新计算的“事件检测”（Event run）运行。
- 第 3 层：**AOI（AOI）**——包含“AOI”（`aoi_tracking_run`）、“AOI V3”（`aoi_composite_run`）和“AOI 复核”（AOI review）。
- 第 4 层：**Epoch（Epochs）**——包含普通“Epoch”分段、“GPS 分段”（GPS）以及启用显示时的“草稿”（Draft）修订。
- 第 5 层：**统计（Statistics）**——包含由上游分支生成的“指标表 / 统计数据集”（Dataset / Statistics dataset）。

每张卡片宽 208 px、高 84 px，顶部显示类型标签与状态徽章——**原生保护（Protected）**、**当前（Active）**或**草稿（Draft）**，下方显示名称与元数据（如事件条数、占用大小、生成日期）。若曾绑定 GPS 或 IMU 且在生成结果后更换了对应文件，相关“GPS 分段”或“外接同步”卡片还会显示“已过期：GPS 文件已更换”（Out of date: GPS file changed）或“已过期：IMU 文件已更换”（Out of date: IMU file changed）。

卡片之间通过贝塞尔曲线连接，表示上下游因果依赖关系。点击任意卡片时，该卡片及其所有上游节点和连线会以高亮颜色标出，便于追溯当前结果的完整计算路径。可以拖拽画布平移查看大型分支；抽屉后台逐个读取各数据源清单时，右上角会显示“正在加载处理链路…”（Loading processing lineage…）。

## 受保护源数据与级联移除结果

数据管理抽屉底部明确提示：“原始场景视频与厂商原生事件均受保护。”（Original scene video and vendor native events are protected.）在血缘树中，第 0 层的**录制（Recording）**根节点、第 1 层的**原始场景视角（Original scene）**默认视角节点以及第 2 层的**厂商原生（Vendor native）**事件节点均带有**原生保护（Protected）**锁标，不提供删除按钮，不能在血缘树中单独删除。

对于可删除的派生节点，操作方式取决于该节点是否有下游产物：
- **叶子节点（无下游依赖）**：点击卡片右下角的回收站图标，卡片会原地展开内联二次确认按钮**确认移除（Confirm remove）**与**取消（Cancel）**（同时仅有一张卡片处于待确认状态）。点击确认后直接移入项目 `.trash` 目录。
- **分支节点（存在下游依赖）**：鼠标悬停在回收站图标上时，该节点及其全部下游分支卡片和连线会以红色警示高亮；点击后弹出确认对话框“确认移除“%1”及其 %2 项下游结果？”（Remove “%1” and %2 downstream item(s)?），并估算“该分支约可释放 %1。”（Reclaimable branch size: about %1.）。点击**移入回收站（Move branch to trash）**后，整条下游分支一并移入项目 `.trash` 目录，而所有上游阶段保持完好，可随时基于上游重新运行。

## 排除录制与 .trash 回收站恢复

当需要移除整条录制时，可在“数据管理”（Data management）抽屉右上角点击**从项目排除（Exclude from project）**（也可在“录制”/ Recordings 页面的详情抽屉中点击**删除录制（Delete recording）**）。在弹出的“确定从当前项目中排除“%1”？”（Exclude “%1” from this project?）确认框中，点击**从项目排除（Exclude recording）**即可执行。

排除录制与删除派生分支都采用可恢复机制，而非直接物理粉碎：
- 软件会把项目内的录制目录、派生 cache 以及依赖的统计数据集重命名移入项目根目录下的 `.trash` 文件夹，同时保留恢复元数据。
- 您磁盘上的原始录制文件夹、原始场景视频与眼动 CSV 文件位于项目外的受保护源位置，绝不会被修改或删除。

如需恢复已排除或删除的整条录制，可进入左侧导航“项目 -> 录制”（Recordings）页面，点击顶部右侧的**回收站（Trash）**按钮打开“项目回收站”（Project trash）抽屉，在列表中找到目标录制后点击**恢复（Restore）**，即可将录制及其分析结果还原回项目中（若项目内已存在同名录制则不会覆盖）。对于在血缘树中移入 `.trash` 的单个派生结果或下游分支，界面不单独提供卡片级恢复按钮，因为上游阶段未受影响，可在对应分析页重新运行生成。

## 切换当前录制与跳转分析步骤

在概览页与分析流程之间切换当前录制和跳转步骤有以下几种方式：
- **在概览页切换与查看单条录制**：在“各录制处理进度”（Pipeline by recording）表格中单击任意录制行，会以该录制打开“数据管理”（Data management）抽屉；在抽屉顶部的**录制（Recording）**下拉框中可以随时切换到项目内其他录制，刷新其附加数据卡片和因果血缘树。
- **在分析页面切换当前录制**：进入“事件”（Events）、“同步”（Sync）、“AOI”或“Epoch”等分析页面后，左侧均配有“录制列表”（RecordList），单击某一行即可将当前主预览视频与结果视图切换到该录制（同时在支持多选的页面，勾选复选框才决定批处理执行范围）。在“录制”（Recordings）页面选中某条录制也会更新项目的当前选中录制。
- **跳转各分析步骤**：点击概览页顶部的**继续：分析 →（Continue: Analysis →）**会直接进入分析工作区的第一站**事件（Events）**页。也可使用左侧导航栏（Sidebar）按顺序跳转：**项目（Project）**分组下的“概览”（Overview）、“录制”（Recordings）、“数据导入”（Import）；**分析（Analysis）**分组下的“事件”（Events）、“同步”（Sync）、“AOI”（含“定义”/ Define 与“复核”/ Review）、“Epoch”（含“Frame Epoch”、“GPS Epoch”与“复核”/ Review）以及“运行监控”（Run Monitor）；**结果（Results）**分组下的“统计导出设置”（Statistics & export settings）与“导出预览”（Export preview）。前 9 个叶节点页面支持使用快捷键 `Ctrl+1` 至 `Ctrl+9` 快速切换。
