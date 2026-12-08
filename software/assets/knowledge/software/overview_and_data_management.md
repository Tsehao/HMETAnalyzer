# Overview Page and Data Management

## Page Purpose and Overview KPIs

The Overview (`概览`) page summarizes recording counts, pipeline completion across stages, gaze data quality, and recent activity for the active project, and serves as the entry point to the analysis workspace and derived-artifact management. The header displays the project name and subtitle (`Project data overview · {device_name}` / `项目数据概览 · {device_name}`).

Four KPI cards along the top track progress across all recordings in the project:
- **Recordings (`录制`)**: Total number of recordings imported into the project.
- **Events ready (`事件就绪`)**: Number of recordings with device-native events or at least one completed event detection run, formatted as `ready / total`.
- **AOI mapped (`AOI 已映射`)**: Number of recordings with a mapped or published AOI version.
- **Epochs labelled (`Epoch 已标注`)**: Number of recordings whose epoch status is `Finalized` (`已定稿`).

Two header actions sit in the top-right corner: **Manage data… (`管理数据…`)** opens the `Data management` (`数据管理`) drawer whenever the project has at least one recording; **Continue: Analysis → (`继续：分析 →`)** navigates directly to the `Events` (`事件`) page in the analysis workspace.

## Pipeline by Recording and Extra Data Streams

The **Pipeline by recording (`各录制处理进度`)** table lists one row per recording. The first five columns show **RECORDING (`录制`)**, **DURATION (`时长`)**, **EVENTS (`事件`)**, **AOI (`AOI`)**, and **EPOCH (`Epoch`)**. In `EVENTS`, cells show `Native` (`原生`), `{n} run(s)` (`{n} 次运行`), or `Native + {n} run(s)` (`原生 + {n} 次运行`); `AOI` shows `Mapped` (`已映射`) or `Published` (`已发布`); `EPOCH` shows `Draft` (`草稿`), `Review` (`复核`), or `Finalized` (`已定稿`); incomplete stages show `—`.

Four optional stream columns follow on the right: **GPS DATA (`GPS`)**, **IMU DATA (`IMU`)**, **EXTERNAL EVENTS (`外部事件`)**, and **EXTERNAL VIDEO (`外部视频`)**. Cell icons and indicators represent:
- Green check: **From the device (`设备自带`)**.
- Blue link: **Bound by hand (`手动绑定`)**.
- `—` or italic **Unbound (`已解绑`)**: No file bound; hovering reveals a **Bind (`绑定`)** button.
- Red alert: **File missing (`文件丢失`)**, meaning the bound file cannot be found or changed after binding.
- Amber dot: **Results made from older data (`结果用的是旧数据`)**, indicating the stream file was replaced after downstream results were generated.

Click an empty cell to bind a file, or click a populated cell to open its menu: **Change file… (`更换文件…`)**, **Apply to other recordings… (`套用到其他录制…`)** (not offered for external video), **Clear the out-of-date mark (`清除过期标记`)**, and **Unbind (`解除绑定`)**. Click **Bind extra data… (`绑定附加数据…`)** above the table for batch binding across recordings. Clicking any row opens the `Data management` (`数据管理`) drawer for that recording. Gaze data and the scene video cannot be changed from this table.

## Gaze Data Quality, Project Info, and Recent Activity

The **Project (`项目`)** card displays project metadata: **Device (`设备`)**, **Data source (`数据来源`)** (parent folder of raw recordings), **Analysis folder (`分析文件夹`)** (project directory storing metadata and derived outputs), and **Description (`描述`)** when non-empty.

The **Gaze data quality (`眼动数据质量`)** card shows **Average valid samples (`平均有效样本`)** across recordings in its header and a horizontal bar per recording below (`No gaze data yet` / `暂无眼动数据` when empty). A vertical threshold tick marks **90%** (`qualityGoodPercent = 90.0%`) on every bar:
- `>= 90%` valid samples: green (`success`).
- `>= 75%` and `< 90%` valid samples: amber (`warning`, `qualityFairPercent = 75.0%`).
- `< 75%` valid samples: red (`danger`), signaling that the recording's raw gaze quality should be inspected before trusting downstream results.

The **Recent activity (`最近活动`)** card lists recent import, event detection, AOI mapping publication, and epoch save/review/finalization events with local timestamps (`No recent tasks recorded` / `暂无最近任务记录` when empty). Non-finalized epoch entries display an attention indicator dot.

## Opening the Data Management Drawer and Extra Data

Open the **Data management (`数据管理`)** drawer in three ways: click **Manage data… (`管理数据…`)** on the Overview page, click any row in **Pipeline by recording (`各录制处理进度`)**, or click **Manage versions… (`管理版本…`)** on an analysis stage page such as Events. When opened from a stage page, the drawer automatically selects the relevant source and filters results with a banner showing `Showing: {kinds}` (`仅显示：{kinds}`) alongside a **Show all (`显示全部`)** button.

At the top of the drawer, the **Recording (`录制`)** selector switches which recording is inspected. If draft artifacts exist for that recording, a **Show drafts (%1) (`显示草稿 (%1)`)** / **Hide drafts (%1) (`隐藏草稿 (%1)`)** button toggles their visibility. The **Exclude from project (`从项目排除`)** button sits on the right of the top toolbar.

Below the recording selector, the **Extra data (`附加数据`)** strip shows four cards for **GPS**, **IMU**, **External events (`外部事件`)**, and **External video (`外部视频`)**. Each card displays status and file name along with **Bind… (`绑定…`)** or **Change… (`更换…`)**, **Unbind (`解除绑定`)**, and **Clear out-of-date mark (`清除过期标记`)** when stale. Before unbinding a stream with dependents, a confirmation dialog warns `These results will be marked out of date` (`这些结果会标为过期`).

## Causal Lineage Tree and Upstream/Downstream Dependencies

The main canvas inside **Data management (`数据管理`)** is a layered causal lineage tree (`DataLineageTree`) organized top-down across six stage bands for the selected recording:
- Layer 0 — **Recording (`录制`)**: Root node (`Original files protected` / `原文件已保护`).
- Layer 1 — **Sync (`同步`)**: `Default view / Original scene` (`默认视角 / 原始场景视角`), `Synced camera` (`外接同步`) branches, plus standalone `Time alignment` (`时间对齐`) and `Sync leftovers` (`同步残留`) nodes.
- Layer 2 — **Events (`事件`)**: `Vendor native` (`厂商原生`) events and recomputed `Event run` (`事件检测`) runs.
- Layer 3 — **AOI (`AOI`)**: `AOI` (`aoi_tracking_run`), `AOI V3` (`aoi_composite_run`), and `AOI review` (`AOI 复核`) nodes.
- Layer 4 — **Epochs (`Epoch`)**: `Epochs` (`Epoch`), `GPS` (`GPS 分段`), and `Draft` (`草稿`) revisions (when shown).
- Layer 5 — **Statistics (`统计`)**: `Dataset` (`指标表` / `statistics_dataset`) generated from upstream branches.

Each 208 × 84 px card shows a type label, an optional badge (**Protected / 原生保护**, **Active / 当前**, or **Draft / 草稿**), a title, and metadata (event count, size, date). If a bound GPS or IMU file changed after results were created, affected nodes display `Out of date: GPS file changed` (`已过期：GPS 文件已更换`) or `Out of date: IMU file changed` (`已过期：IMU 文件已更换`).

Bezier wires connect upstream inputs to downstream outputs. Clicking a card highlights the card and its entire upstream path. Drag the canvas to pan; while per-source inventories load sequentially, a pill shows `Loading processing lineage…` (`正在加载处理链路…`).

## Protected Original Data and Cascade Removal

The drawer footer states: `Original scene video and vendor native events are protected.` (`原始场景视频与厂商原生事件均受保护。`) In the lineage tree, the Layer 0 **Recording (`录制`)** root, the Layer 1 **Original scene (`原始场景视角`)** default view, and Layer 2 **Vendor native (`厂商原生`)** event nodes carry the **Protected (`原生保护`)** lock badge and have no delete button, preventing accidental removal.

Deletable derived nodes behave in two ways depending on downstream dependencies:
- **Leaf node (no children)**: Clicking the trash icon arms an inline two-step confirmation with **Confirm remove (`确认移除`)** and **Cancel (`取消`)** (at most one card is armed at a time). Confirming moves that artifact to the project `.trash` folder.
- **Branch node (has downstream children)**: Hovering the trash icon highlights the entire downstream branch in red (`danger`). Clicking opens the dialog `Remove “%1” and %2 downstream item(s)?` (`确认移除“%1”及其 %2 项下游结果？`) showing `Reclaimable branch size: about %1.` (`该分支约可释放 %1。`) and **Move branch to trash (`移入回收站`)**. Upstream stages remain intact so you can re-run from them anytime.

## Excluding Recordings and .trash Recovery

To remove a whole recording from the project, click **Exclude from project (`从项目排除`)** in the `Data management` (`数据管理`) drawer (or **Delete recording (`删除录制`)** in the detail drawer on the `Recordings` / `录制` page). In the confirmation dialog `Exclude “%1” from this project?` (`确定从当前项目中排除“%1”？`), click **Exclude recording (`从项目排除`)** to proceed.

Both excluding recordings and deleting derived branches move data into the project-local `.trash` folder instead of permanently erasing files immediately:
- The recording directory, derived caches, and dependent statistics datasets inside the project are renamed into `<project>/.trash/` alongside restore metadata.
- Original video and gaze CSV files stored outside the project folder on disk are never modified or deleted.

To recover an excluded or deleted whole recording, open **Project → Recordings (`项目 -> 录制`)** in the sidebar, click **Trash (`回收站`)** in the top-right header to open the **Project trash (`项目回收站`)** drawer, and click **Restore (`恢复`)** on the entry. Restoring returns the recording and its analysis results to the project without overwriting any existing recording. Individual derived branches moved to `.trash` do not have a card-level restore button; re-run them from their intact upstream stages instead.

## Switching Active Recording and Jumping to Analysis Steps

You can switch the active recording and jump between analysis stages from several places:
- **Within Overview & Data Management**: Click any row in **Pipeline by recording (`各录制处理进度`)** to open the `Data management` (`数据管理`) drawer on that recording, or use the **Recording (`录制`)** dropdown inside the drawer to switch between recordings and inspect their streams and lineage trees.
- **Within Analysis Pages & Recordings**: Each analysis workbench page (`Events` / `事件`, `Sync` / `同步`, `AOI`, `Epoch`) provides a left-hand `RecordList` (`录制列表`). Clicking a row switches the active preview recording (while checking checkboxes controls batch execution scope where supported). Selecting a row on the `Recordings` (`录制`) page also updates the active project recording.
- **Jumping to Analysis Steps**: Click **Continue: Analysis → (`继续：分析 →`)** on the Overview header to open the first analysis step (**Events / 事件**). Use the left `Sidebar` to jump to any page under **Project (`项目`)** (`Overview` / `概览`, `Recordings` / `录制`, `Import` / `数据导入`), **Analysis (`分析`)** (`Events` / `事件`, `Sync` / `同步`, `AOI` → `Define` / `定义` & `Review` / `复核`, `Epoch` → `Frame Epoch`, `GPS Epoch` & `Review` / `复核`, `Run Monitor` / `运行监控`), or **Results (`结果`)** (`Statistics & export settings` / `统计导出设置`, `Export preview` / `导出预览`). Shortcuts `Ctrl+1` through `Ctrl+9` jump directly to the first nine leaf pages.
