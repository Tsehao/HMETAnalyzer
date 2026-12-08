# Data Import, Device Adapters, and Recording Management

## Supported Native Devices and Data Requirements

HMET Analyzer includes three built-in head-mounted eye-tracker adapters alongside an auto-detection mode in both New Project creation and Data Import:

- `Sol Glasses` (`sol_glasses`): requires `gaze_data.csv`, `video_timestamp.csv`, and `sceneview.mp4` in the recording directory.
- `AIS Glasses` (`ais_class4`, AIS Class 4): requires `gaze.csv`, `scene_frames.csv`, and `scene.mp4`; optional pupil (`pupil.csv`), blink, IMU, event marker (`events.csv`), and GPS files are detected and preserved automatically.
- `MindLink` (`mindlink`, AdHawk MindLink): requires `meta_data.json` plus segmented `session-N.mp4` and `gaze_data-N.csv` files. During import, video segments are merged into `session_merged.mp4` with a unified timeline, and optional pupil, blink, and `gps.csv` streams are read; personal fields in `meta_data.json` (name, age, gender, etc.) are excluded.
- `Auto-detect (自动检测)` (`auto`): scans subfolders and converts each recording using its matched device adapter.

Unsupported eye trackers (such as Pupil Labs or Tobii) can be configured through the Custom Import wizard, while external camera videos (`.mp4`, `.mov`, `.m4v`, `.avi`, `.mkv`) can be bound after import via Stream Binding.

## Standard Import Workflow and Import Review

Standard data import has two entry points: selecting a data source folder in `Create a new project (创建新项目)` to review groups in the `Import check (导入检查)` dialog (`ImportReviewDialog`), or adding recordings inside an open project from `Project → Import (项目 → 数据导入)` (`ImportPage`).

New project creation uses `relative_link` storage mode by default: original scene videos are referenced via relative symlinks in `source/` without copying or re-encoding media, while CSV and JSON files are copied as SHA-256-verified snapshots. Backend contracts also retain a `copy_all` mode, and editing or importing into an existing project preserves that project's recorded storage mode.

### Three-Step Validation and Import on the Import Page

The `Data Import (数据导入)` page tracks progress across three steps: `Source & adapter (来源与适配器)` → `Validate schema (校验结构)` → `Import (导入)`.

In `1. Source directory & device adapter (1. 来源目录与设备适配器)`, select a built-in adapter, `Auto-detect (自动检测)`, or a saved custom device from `Device adapter (设备适配器)`, then pick the `Source folder (来源文件夹)` via `Browse… (浏览…)` or by dropping a folder onto `Drag and drop a raw recording folder here (将原始录制文件夹拖放到此处)`. Click `Inspect Source Data (检查源数据)` to run a read-only validation without writing to the project.

`2. Validation checklist (2. 校验清单)` displays the matched adapter, confidence score, and any blocking issues. Clicking buttons prematurely triggers `GuardHint` prompts (`Choose a source folder first / 请先选择来源文件夹`, `Inspect the source data first / 请先检查源数据`, or `Fix the failed checklist items / 请先处理未通过的校验项`). Once validation passes, click `Start Import (开始导入)` in `3. Import & package creation (3. 导入与数据包创建)` to run background conversion with progress tracking, `Cancel (取消)`, and `Retry (重试)` controls.

### Import Review Dialog and Storage Preflight

Clicking `Create project → (创建项目 →)` in `NewProjectDialog` triggers a read-only batch inspection and storage preflight (`preflight_storage`). In `relative_link` mode, preflight checks symlink creation permission (Developer Mode on Windows) and requires the source path to lie under the workspace root without symlinked intermediate folders; unknown binary files larger than 64 MiB are rejected before import.

The `Import check (导入检查)` dialog summarizes `Project name (项目名称)`, `Folder (文件夹)`, `Device type (设备类型)`, and counts for `Found (发现)`, `Importable (可导入)`, and `Blocked (受阻)`. The table lists problem groups first with columns for `Status (状态)` (`Importable / 可导入`, `Warning / 警告`, `Blocked / 受阻`), `Data group (数据组)`, `Device (设备)`, `Required files (必需文件)`, `Extra data (附加数据)` (`GPS`, `IMU`, `External events / 外部事件`, `External video / 外部视频`), and `Notes (说明)`.

Clicking `Import N group(s) (开始导入 N 组)` re-checks file fingerprints for eligible groups, skips blocked groups, and displays live 0–100% progress in place until completion (`Close / 关闭`).

## Custom Import Wizard for Unsupported Devices

For eye trackers without a built-in adapter (such as Pupil Labs or Tobii), click the dashed `Add unsupported data (添加未支持的数据)` card in `Create a new project (创建新项目)` to launch the four-step custom import wizard (`CustomImportDialog`).

The wizard inspects one sample recording folder, guides column and unit mapping, dry-runs conversion on the first 1,000 samples, and saves a reusable custom device adapter. Saved custom devices appear in New Project (badged `Custom / 自定义` with a `Device options / 设备选项` menu for `Rename… / 重命名…`, `Edit mapping… / 编辑映射…`, and `Remove device / 移除设备`, which moves the rule file into a `deleted` subfolder) and in `ImportPage`'s adapter selector.

### Source Selection, Notice, and Analysis

In step `1 Source (1 数据来源)`, pick a device family — `Pupil Labs` (Neon, Invisible, Pupil Core), `Tobii` (Pro Glasses 3, Glasses 2, Pro Lab export), or `Other (其他)` (requiring `Maker / 厂商` and optional `Model / 型号`) — and choose `One sample recording folder (一份样本录制文件夹)` via `Browse… (浏览…)`. The file preview lists detected `table (表格)`, `JSON lines (JSON Lines)`, and `video (视频)` files (up to 12 rows).

Step `2 Notice (2 须知)` explains that custom rules are not officially tested and both program heuristics and local AI suggestions can err. Check `I understand that I need to check the converted data myself. (我知道转换后的数据需要我自己核对。)` to enable `Analyse sample (分析样本)`.

During analysis (`CustomImportFlow`), the program sniffs files heuristically in under 1 second. If a local chat model is available, it queries the model with JSON-schema-constrained prompts (up to 7 calls, 60 s per-step timeout, ~20 s typical) informed by `device_notes`, and validates every model answer against programmatic checks (monotonic timestamps, plausible rates, coordinate bounds) before populating the mapping table.

### Column Mapping: AI-Assisted vs. Manual

In step `3 Mapping (3 字段映射)`, verify or override the three source files: `Gaze file (眼动文件)`, `Scene video (场景视频)`, and `Frame times (帧时间)` (defaults to `From the video file / 从视频文件读取` when no separate timestamp table exists).

The mapping table binds raw columns to five standard fields:

- `Time (时间)`: monotonic timestamp column and unit (`Seconds / 秒`, `Milliseconds / 毫秒`, `Microseconds / 微秒`, `Nanoseconds / 纳秒`).
- `Gaze point (注视点)`: `x column (x 列)`, `y column (y 列)`, and coordinate space (`Pixels / 像素`, `0–1, origin top-left / 0–1，原点在左上`, `0–1, origin bottom-left / 0–1，原点在左下`).
- `Valid sample (有效样本)`: `Not mapped (a gaze point means valid) (不映射（有注视点即视为有效）)`, or a column rule (`Valid when = %1 / 等于 %1 时有效` or `Valid when ≥ %1 / ≥ %1 时有效`, default threshold 0.6).
- `Left pupil (左眼瞳孔)` and `Right pupil (右眼瞳孔)`: optional diameter columns in `Millimetres (毫米)`.

Each row displays sample values and a `CONFIDENCE (可信度)` badge (`High / 高`, `Medium / 中`, `Check / 需核对`, `Edited / 已编辑`). Rows marked `Check` are highlighted for manual inspection; any manual adjustment switches the badge to `Edited`.

### Trial Check and Saving Custom Devices

Clicking `Check conversion (检查转换)` enters step `4 Check and save (4 检查并保存)`, dry-running the rule on the first `1,000` samples (`TRIAL_MAX_ROWS = 1000`) without modifying source files. Five KPI cards report `Samples checked (已检查样本)`, `Sample rate (采样率)` (expected `30–2000 Hz`), `Valid (有效)`, `Inside the picture (落在画面内)`, and `Matches video time (与视频时间吻合)`.

Up to six `Spot-check frames (抽查画面)` overlay red gaze dots on scene thumbnails so you can visually verify alignment and orientation. The `Checks (检查项)` list reports OK, warning, and blocking items (including unit-correction hints when the rate falls outside `30–2000 Hz` or timestamps fail to overlap the video). Red blocking issues disable saving and offer `Back to mapping (返回字段映射)`. When checks pass, enter a `Device name (设备名称)` (e.g., `Lab Neon`) and click `Save device (保存设备)`.

## Extra Stream Binding and Batch Stream Binding

Core gaze tables (`gaze_samples.parquet`) and primary scene videos (`sceneview.mp4`) are fixed at import time and cannot be replaced from the Overview page. Auxiliary streams — `GPS`, `IMU`, `External events (外部事件)`, and `External video (外部视频)` — can be bound, replaced, unbound, or batch-applied anytime from `Project → Overview (项目 → 概览)` in the `Pipeline by recording (各录制处理进度)` matrix or the `Data management (数据管理)` drawer.

Clicking an empty stream cell (`+ Bind / 绑定`) or `Bind… (绑定…)` opens `StreamBindingDialog`; clicking a populated cell opens a menu with `Change file… (更换文件…)`, `Apply to other recordings… (套用到其他录制…)` (for tabular streams), `Clear the out-of-date mark (清除过期标记)`, and `Unbind (解除绑定)`.

### Single-Recording Stream Binding (StreamBindingDialog)

The `Bind extra data to %1 (为 %1 绑定附加数据)` dialog selects `Data kind (数据类型)`: `GPS`, `IMU`, `External events (外部事件)` (four steps: `1 Choose file` → `2 Columns` → `3 Time` → `4 Check and save`), or `External video (外部视频)` (two steps: `1 Choose file` → `2 Check and save`).

- **Step 1 (Choose file)**: lists candidate files in the recording folder with likeness badges (`Looks like %1 / 像是 %1`) or lets you pick via `Browse… (浏览…)` (`.csv`/`.tsv`/`.txt`, `.json` for events, `.mp4`/`.mov`/`.m4v`/`.avi`/`.mkv` for video). External videos are linked without copying and aligned later on the `Sync (同步)` page.
- **Step 2 (Columns)**: maps required and optional columns (`Time`, `Latitude`, `Longitude`, `Speed`, `Heading`, `Altitude`, `Position accuracy`, `Event name`, `Duration`, `Rotation X/Y/Z`, `Acceleration X/Y/Z`) and units (`Seconds`, `Milliseconds`, `Microseconds`, `Nanoseconds`, `ISO date and time`, or fixed `degrees`, `metres`, `text`).
- **Step 3 (Time)**: chooses `Both use real date and time (两边都是真实日期时间)`, `Same clock as the recording (和录制用同一个时钟)`, or `Enter the recording's start time (手动填写录制开始时间)`, with an optional millisecond shift and a live overlap bar.
- **Step 4 (Check and save)**: reviews overlap ratios, sample rate, and sample rows. If replacing data invalidates existing results (`GPS Epochs`, `Epochs made from events`, `gaze mapping runs`, `sync results`), check `Mark them out of date and bind the new file (把它们标为过期，并绑定新文件)` before clicking `Bind (绑定)`. For non-video streams, you can also check `Then apply the same settings to other recordings (完成后把同样的设置套用到其他录制)`.

### Batch Stream Binding (StreamBatchDialog)

Opened via `Bind extra data… (绑定附加数据…)` in the Overview header, `Apply to other recordings… (套用到其他录制…)` on a stream cell, or after single-recording binding, `Apply to other recordings · %1 (套用到其他录制 · %1)` supports `GPS`, `IMU`, and `External events (外部事件)` (excluding external video), reusing the reference recording's columns, units, and time alignment as a project rule.

Choose `Where to look (在哪里找)` (`Each recording's folder / 每份录制的文件夹` or `The data folder / 数据目录下`), enter a `File name rule (文件名规则)` using `{participant}` and `*` (`**` and `..` are disallowed), and click `Search again (重新查找)` to run a read-only check across recordings.

The table reports `Recording (录制)`, `Participant (参与者)`, `Now (现在)` status (`From the device`, `Bound by hand`, `None`, `Unbound`, `File missing`), `File found (找到的文件)` (with dropdowns for multiple matches or `Choose… / 手动选择…` when missing), and `Check (检查)` badges (`Can bind`, `Warning`, `Blocked`, `Unchanged`). By default, only rows with `None` or `File missing` are ticked so existing bindings are not overwritten accidentally. Enable `Also apply to recordings imported later (以后导入的新录制也自动套用)` to auto-bind future imports that pass checks (never replacing native files or manual bindings), then click `Bind N recording(s) (绑定 N 份录制)` or `Save rule only (只保存规则)`.

## Recordings Page, Metadata, and Batch Selection

`Project → Recordings (项目 → 录制)` (`RecordingsPage`) provides a project-wide table to inspect imported recording metadata, filter recordings, delete recordings to the project trash, and restore them.

Selection scope differs by page: `RecordingsPage` inspects one recording at a time in its detail drawer and does not use multi-row checkboxes. Checking multiple recordings for batch execution is done in `StreamBatchDialog` (for batch extra-stream binding) and in the multi-select recording list (`RecordList`) on analysis pages such as `Events (事件)`, `Sync (同步)`, and `AOI`.

### Recordings List, Filtering, and Metadata Details

The `Recordings (录制)` header displays the `filtered / total` count badge and the `Trash (N) (回收站 (N))` button. The search input (`Filter by recording name, ID, adapter, or status...`) filters rows in real time by recording name, recording ID, adapter ID, or status.

The six-column table lists `RECORDING (录制)`, `STATUS (状态)` (`Imported`, `Ready`, `Failed`, `Incomplete`, `Missing`), `ADAPTER (适配器)`, `CREATED (UTC) (创建时间（UTC）)`, `GAZE ROWS (眼动行数)`, and `SCENE FRAMES (场景帧数)`.

Clicking any row opens the `Recording Details (录制详情)` drawer on the right, showing read-only fields for `Recording ID (录制 ID)`, `Status (状态)`, `Adapter (适配器)`, `Created (UTC) (创建时间（UTC）)`, `Gaze samples (眼动样本)`, and `Scene frames (场景帧)`.

### Deleting Recordings and Restoring from Trash

Clicking `Delete recording (删除录制)` inside `Recording Details (录制详情)` runs a dependency check (`load_deletion_preview`). If blocking dependencies exist, a warning lists the blockers and cancels deletion; otherwise a confirmation dialog moves the recording and its project-derived cache to `.trash/recordings/` inside the project folder without touching original files on disk.

Clicking `Trash (N) (回收站 (N))` opens the `Project trash (项目回收站)` drawer listing each trashed recording with its deletion UTC timestamp and size. Clicking `Restore (恢复)` returns the recording and its analysis results to the project and refreshes active analysis contexts; if restoration is blocked by a conflict, the button is disabled and the blocking reason is shown on the row.
