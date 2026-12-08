# Welcome Page and Project Management

## Welcome Page and Recent Projects

Launching HMET Analyzer opens the standalone `Welcome (欢迎页)` surface. The left column displays the `HMET.` brand header, version pill, platform summary, primary action buttons `+ New project (+ 新建项目)` and `Open project (打开项目)`, and footer links for `Settings (设置)`, `Documentation (文档)`, and `Licenses (许可证)`. The right side renders a decorative animated eye-tracking and sync preview.

The `Recent projects (最近项目)` section is capped at `Last 3 (最近 3 个)` project directories stored in application settings (`QSettings`) and filtered on startup to existing folders. Each card shows the project initials, project name, full directory path, and modification date. When no recent directories exist, the list shows `No recent projects yet — create or open a project directory. (暂无最近项目——请新建或打开一个项目目录。)`.

Clicking a recent project card locks duplicate clicks, displays the `Opening project (正在打开项目)` overlay card with the orbit indicator, and loads project metadata and recordings through staged background steps (`resolve → prepare → snapshot → home`) before entering the project workspace.

## Creating a New Project and Workspace Rules

Clicking `+ New project (+ 新建项目)` from the Welcome page or the Projects page opens the `Create a new project (创建新项目)` form (`NewProjectDialog`). The form contains four main sections:

- `Project name (项目名称)`: required project label, such as `Driving_Study_Nov`.
- `Description (描述)`: `(optional) (（可选）)` short project note.
- `Device type (设备类型)`: built-in adapters (`Sol Glasses`, `AIS Glasses`, `MindLink`, `Auto-detect (自动检测)`), saved custom devices, or the `Add unsupported data (添加未支持的数据)` wizard trigger.
- `Data source folder (数据来源文件夹)`: picked via `Browse… (浏览…)` to point to raw recordings.

Project creation follows strict workspace and naming rules:

1. **Path layout preview**: New projects are created alongside raw recordings (`<source_folder>/projects/<project_name>`) and reference original videos via relative symlinks without copying video files (`relative_link` mode).
2. **Hierarchy resolution**: If the selected source folder is a single recording directory, the workspace root defaults to its parent directory; if it holds multiple recording subfolders, that parent folder becomes the workspace root. When a folder contains both recording files and subfolders, a `Choose the recording folder level (选择录制文件夹层级)` prompt asks whether to import it as one recording or as a batch.
3. **Directory sanitization and collisions**: Folder creation preserves Unicode characters (including Chinese), replaces Windows-invalid characters (`<>:"/\|?*` and control codes) with `_`, trims trailing spaces/dots, truncates to 80 characters, prefixes Windows reserved device names (`CON`, `PRN`, `AUX`, `NUL`, `COM1`–`COM9`, `LPT1`–`LPT9`) with `_`, and appends `-2`, `-3`, ... on case-insensitive disk collisions. Duplicate project display names in the same workspace (case-insensitive) are blocked with `Project name already exists (项目名已存在)` and never overwritten.

Clicking `Create project → (创建项目 →)` runs a read-only quick inspection and symlink storage preflight before opening the `Import check (导入检查)` review dialog.

## Opening, Switching, Editing, and Deleting Projects

From the `Welcome (欢迎页)` screen, you can click `Open project (打开项目)` (`Open Project Directory / 打开项目目录` dialog) or select a recent project card. Inside the workspace, clicking the project selector in the top bar opens the `Projects (项目)` selection page (`ProjectSelectionPage`).

The `Projects (项目)` table lists all projects in the current workspace across four columns: `PROJECT`, `PROJECT ID`, `RECORDINGS`, and `CREATED (UTC)`. Header actions provide `Open other… (打开其他…)` and `+ New project (+ 新建项目)`. Row footer actions include:

- `Open project (打开项目)`: activates the selected project and loads its workspace context.
- `Edit (编辑)`: opens the `Edit project (编辑项目)` form. While `Project name (项目名称)` is read-only in edit mode, you can update `Description (描述)`, `Device type (设备类型)`, add a `Data source folder (数据来源文件夹)`, or change `Analysis folder (分析文件夹)` to move the project to another workspace root.
- `Delete (删除)`: prompts `Delete project “%1”? (删除项目“%1”？)` with the full path. Confirming `Delete project (删除项目)` permanently removes the project folder inside `projects/` (imported data and analysis results) without touching source folders outside the workspace.

Triggering any row action with no selection or an empty workspace displays a `GuardHint`: `Select a project first (请先选择项目)` or `Create or open a project first (请先新建或打开项目)`.

## Project Directory Layout

Each created project lives at `<workspace_root>/projects/<project_dir>/` with the following structure:

- `project.json`: canonical project identity and metadata (`project_id`, display `name`, `slug`, `description`, UTC timestamps, `recording_count`, and `last_active_recording_id`). Renaming the folder does not alter the project identity stored here.
- `recordings/<recording_id>/`: per-recording package storing `manifest.json` (status, adapter version, source summary), `import_run.json`, `source_files.json` (SHA-256 inventory of copied snapshots), `media_links.json` (relative symlink state), `source/` (read-only snapshot with relative-linked `sceneview.mp4` and `video_timestamp.csv`), normalized `gaze_samples.parquet`, and `derived/` task runs (`preprocessing/`, `events/`, `aoi/`, `mk/`, `e2/`).
- `derived/`: project-level directory holding `data_management_index.json` for the overview data lineage graph.
- `.trash/`: project-local recovery area holding deleted recordings (`.trash/recordings/`) and trashed derived branches (`.trash/<category>/<operation_id>/`) until restored or purged.

Refer to `DATA_FORMAT.md` for full Parquet/CSV schemas, time conventions, and missing-value rules.

## Workspace Navigation Guard

The central `Router` and `MainWindowShellAdapter` enforce an active-project guard on `Project (项目)` sub-pages (`Overview / 概览`, `Recordings / 录制`, `Import / 数据导入`), `Analysis (分析)`, and `Results (结果)`.

When no project is active, clicking any of these sidebar items blocks navigation and opens a modal alert titled `Select a project first (请先选择项目)` with the message: `Open or create a project before entering this workspace. (请先打开或创建一个项目，才能进入此工作区。)`.

The modal offers two actions: `Open project (打开已有项目)` to launch the project selector, and `Got it (知道了)` to dismiss the dialog. `Welcome (欢迎页)` and `Settings (设置)` remain accessible without an active project. If the currently active project is deleted, the router clears the project context and automatically returns to `Welcome (欢迎页)`.
