# 欢迎页与项目管理

## 欢迎页与最近项目列表

启动软件后首先进入独立启动界面 `欢迎页 (Welcome)`，左侧显示 `HMET.` 品牌标识、当前版本标签与平台简介，主操作区提供 `+ 新建项目 (+ New project)` 与 `打开项目 (Open project)` 两个入口按钮，底部提供 `设置 (Settings)`、`文档 (Documentation)` 与 `许可证 (Licenses)` 链接。界面右侧为装饰性多设备与同步场景动效展示区。

`最近项目 (Recent projects)` 区域标注为 `最近 3 个 (Last 3)`，最多保留最近打开或新建的 3 个项目目录路径（持久化于系统配置中，并在启动时自动校验目录是否存在）。每张卡片显示项目名称首字母缩写、项目名称、完整路径以及目录修改日期。若暂无可用记录，界面会提示 `暂无最近项目——请新建或打开一个项目目录。 (No recent projects yet — create or open a project directory.)`。

点击任意最近项目卡片后，欢迎页会锁定重复点击并显示 `正在打开项目 (Opening project)` 覆盖卡片与加载动画，按 `resolve → prepare → snapshot → home` 阶段后台加载项目元数据与录制列表，加载完成后自动进入项目工作区。

## 创建新项目与工作区规则

点击欢迎页或项目列表页中的 `+ 新建项目 (+ New project)`，会打开 `创建新项目 (Create a new project)` 表单对话框。表单包含以下输入项：

- `项目名称 (Project name)`：必填文本，例如 `Driving_Study_Nov`。
- `描述 (Description)`：`（可选） (optional)` 项目备注信息。
- `设备类型 (Device type)`：可选择内置适配器 `Sol Glasses`、`AIS Glasses`、`MindLink`、`自动检测 (Auto-detect)`，或已保存的自定义设备；也可点击 `添加未支持的数据 (Add unsupported data)` 启动自定义设备向导。
- `数据来源文件夹 (Data source folder)`：点击 `浏览… (Browse…)` 选择原始录制所在目录。

工作区根目录与项目路径遵循以下规则：

1. **路径布局预览**：新建项目创建在原始录制旁边，表单下方预览目标路径 `<source_folder>/projects/<project_name>`；原始视频以相对符号链接引用，不复制视频文件（`relative_link` 模式）。
2. **层级自动判定**：所选源文件夹若为单条录制目录，工作区根目录自动设为其上级目录；若包含多个录制子文件夹，则以该文件夹为工作区根目录。当目录同时含录制文件与子文件夹时，会弹出 `选择录制文件夹层级 (Choose the recording folder level)`，由用户决定按单条录制还是批量子文件夹导入。
3. **目录名规范化与重名检查**：硬盘目录名保留中文等 Unicode 字符，将 Windows 禁用字符（`<>:"/\|?*` 及控制字符）替换为 `_`，去除首尾空白和末尾点号，最长 80 个字符；若前缀为 Windows 保留名（`CON`、`PRN`、`AUX`、`NUL`、`COM1`–`COM9`、`LPT1`–`LPT9`），则加 `_` 前缀；目录大小写碰撞时追加 `-2`、`-3` 后缀。同一工作区内禁止不区分大小写的重复项目名称，重名会提示 `项目名已存在 (Project name already exists)` 并中止创建。

点击 `创建项目 → (Create project →)` 后，系统先执行只读源目录扫描与符号链接存储预检，通过后打开 `导入检查 (Import check)` 对话框确认导入。

## 打开、切换、编辑与删除项目

除在 `欢迎页 (Welcome)` 点击 `打开项目 (Open project)`（弹出 `打开项目目录 (Open Project Directory)` 目录选择器）或点击最近项目卡片外，进入工作区后点击顶部栏左侧的项目名称按钮，可切换至 `项目 (Projects)` 选择页（`ProjectSelectionPage`）。

`项目 (Projects)` 列表展示当前工作区下的全部项目，包含 `PROJECT (项目)`、`PROJECT ID (项目 ID)`、`RECORDINGS (录制)` 与 `CREATED (UTC) (创建时间（UTC）)` 四列。页眉提供 `打开其他… (Open other…)` 与 `+ 新建项目 (+ New project)` 按钮；列表底部提供以下操作：

- `打开项目 (Open project)`：打开当前选中的项目并刷新上下文。
- `编辑 (Edit)`：打开 `编辑项目 (Edit project)` 表单。编辑模式下 `项目名称 (Project name)` 保持只读，可修改 `描述 (Description)`、`设备类型 (Device type)`、追加 `数据来源文件夹 (Data source folder)`，或更改 `分析文件夹 (Analysis folder)` 将当前项目迁移至新的工作区根目录；迁移完成后自动重绑定后端并重新打开该项目。
- `删除 (Delete)`：弹出 `删除项目“%1”？ (Delete project “%1”?)` 确认框并显示完整项目路径，点击 `删除项目 (Delete project)` 会永久删除工作区内的整个项目文件夹（含已导入数据与分析结果），但不会改动工作区之外的原始数据文件夹。

若当前未选中任何项目或工作区为空，点击上述按钮会显示引导提示 `请先选择项目 (Select a project first)` 或 `请先新建或打开项目 (Create or open a project first)`。

## 项目目录结构

新建后的项目存放在 `<workspace_root>/projects/<project_dir>/` 下，主要包含以下文件与目录：

- `project.json`：项目唯一元数据标识文件，记录 `project_id`、项目显示名称、`slug`、描述、UTC 创建与更新时间、录制数量及最近活动录制 ID；目录重命名后项目身份仍以该文件为准。
- `recordings/<recording_id>/`：每条录制的独立数据包目录，内含录制元数据 `manifest.json`、导入记录 `import_run.json`、快照文件清单 `source_files.json`、视频链接清单 `media_links.json`、只读源目录 `source/`（含相对符号链接 `sceneview.mp4` 及帧时间表 `video_timestamp.csv`）、规范注视采样表 `gaze_samples.parquet`，以及各步骤生成的 `derived/` 子目录（`preprocessing/`、`events/`、`aoi/`、`mk/`、`e2/`）。
- `derived/`：项目级派生缓存目录，存放 `data_management_index.json` 以支撑概览页数据管理因果链路树。
- `.trash/`：项目内回收站目录，存放已删除但可恢复的录制（`.trash/recordings/`）以及从数据管理链路树移入回收站的派生分支（`.trash/<category>/<operation_id>/`），清空前均可还原。

各 Parquet 与 CSV 表的完整字段定义、时间基准与缺失值约定，见标准数据格式文档 `DATA_FORMAT.zh-CN.md`。

## 工作区导航拦截与状态恢复

软件路由（`Router` 与 `MainWindowShellAdapter`）对 `项目 (Project)` 子页面（`概览 / Overview`、`录制 / Recordings`、`数据导入 / Import`）、`分析 (Analysis)` 工作区以及 `结果 (Results)` 工作区实施项目状态守卫。

当尚未打开任何有效项目时，点击左侧导航栏中的上述工作区入口会被拦截，并在工作区中央弹出提示框（标题为 `请先选择项目 (Select a project first)`），正文提示 `请先打开或创建一个项目，才能进入此工作区。 (Open or create a project before entering this workspace.)`。弹窗提供两个按钮：

- `打开已有项目 (Open project)`：关闭提示并直接跳转至项目选择或打开流程。
- `知道了 (Got it)`：关闭提示并停留在当前页面。

`欢迎页 (Welcome)` 与 `设置 (Settings)` 不受该守卫限制，可在无项目状态下随时访问。若当前处于打开状态的活动项目被删除，路由会自动清空活动项目上下文并跳回 `欢迎页 (Welcome)`，防止后续页面读取失效目录。
