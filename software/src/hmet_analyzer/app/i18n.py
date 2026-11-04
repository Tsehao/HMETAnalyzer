"""Small, dependency-free UI language service for the desktop application."""

from __future__ import annotations

from enum import StrEnum

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableWidget,
    QTextEdit,
    QWidget,
)


class AppLanguage(StrEnum):
    ENGLISH = "en"
    CHINESE = "zh_CN"


# New pages should add their source English text here when they are introduced.
# Keeping English as the source text makes a later translation catalogue easy to
# introduce without changing widget/controller contracts.
_ZH_CN: dict[str, str] = {
    # ------------------------------------------------------------------
    # Settings reconstruction batch D (left-navigated settings workspace).
    # ------------------------------------------------------------------
    "Back": "返回",
    "Restore defaults": "恢复默认",
    "Discard changes": "放弃修改",
    "Apply settings": "应用设置",
    "Browse…": "浏览…",
    "Open": "打开",
    "Copy path": "复制路径",
    "Refresh": "刷新",
    "Copy diagnostic summary": "复制诊断摘要",
    "Refresh decode status": "刷新解码状态",
    "Select directory": "选择目录",
    "Paths & Language": "路径与语言",
    "Default locations and interface language": "默认位置与界面语言",
    "Video & Decoding": "视频与解码",
    "Decoder preference and external-video discovery": "解码偏好与外部视频发现",
    "Sync Defaults": "同步默认值",
    "Defaults applied to new sync runs": "应用于新同步任务的默认值",
    "AOI Defaults": "AOI 默认值",
    "Defaults applied to new AOI Mapping runs": "应用于新 AOI Mapping 任务的默认值",
    "Resources & VRAM": "资源与显存",
    "Automatic GPU memory policy (read-only)": "自动显存策略（只读）",
    "Hardware & Runtime": "硬件与运行",
    "System hardware and application capability": "系统硬件与应用可用能力",
    "New-project default location": "新建项目默认位置",
    "Save new projects under": "新建项目保存于",
    "Prefilled the next time you create a project. The active project is never moved.": "下一次新建项目时预填；不会移动当前活动项目。",
    "Log location": "日志位置",
    "Write session logs under": "会话日志写入",
    "Takes effect on the next start. The HMET_LOG_DIR environment variable overrides this preference.": "下次启动生效；环境变量 HMET_LOG_DIR 的覆盖优先。",
    "Default export location": "默认导出位置",
    "Offer exports under": "导出默认目录",
    "Used as the initial directory for exports you have not placed manually. Explicit choices always win.": "作为未手动选择目录时的导出初始位置；手动选择永远优先。",
    "GPS basemap library": "GPS 离线底图目录",
    "Store offline maps (.mbtiles) under": "离线底图文件（.mbtiles）存放于",
    "Directory containing .mbtiles map files. When empty or when a covering map is missing, HMET falls back to the default map directory.": "存放 .mbtiles 栅格底图文件的目录。留空或未包含覆盖轨迹的底图时，自动回退到默认目录。",
    "Interface language": "界面语言",
    "Applied immediately after you apply the settings, and kept across restarts.": "应用设置后立即生效，并跨启动保持。",
    "Video decoding preference": "视频解码偏好",
    "Preferred decoding": "解码偏好",
    "Prefer hardware decoding (auto)": "自动（优先硬件解码）",
    "Software-only decoding": "仅软件解码",
    "Takes effect on the next decode request; playback that is already running is not interrupted.": "下一个解码请求生效；正在播放的内容不会中断。",
    "External-video discovery": "外部视频发现",
    "Search names (comma separated)": "检索名称（逗号分隔）",
    "Shared by every consumer (summary, sync, transfer, source publishing). Matching is case-insensitive; explicitly bound videos always win and are never replaced by these rules.": "全部消费者共用（摘要/同步/迁移/来源发布）；大小写不敏感；已显式绑定的视频永远优先，不受规则变更影响。",
    "New sync run defaults": "新同步任务默认值",
    "Mapping phase": "映射阶段",
    "P2 (advanced, requires manual review)": "P2（高级，需人工复核）",
    "Output profile": "输出策略",
    "CoTracker bidirectional tracking": "CoTracker 双向追踪",
    "P2 local homography RANSAC threshold": "P2 局部单应 RANSAC 阈值",
    "Defaults only prefill new runs whose recording has no saved settings; saved recording settings and manual edits always win. The RANSAC threshold applies to P2 only (normalized scale).": "仅预填没有已保存设置的新任务；recording 已保存设置与手动输入永远优先。RANSAC 阈值仅 P2 生效（归一化尺度）。",
    "New AOI Mapping run defaults": "新 AOI Mapping 任务默认值",
    "Candidate frame coverage": "候选帧覆盖率",
    "Candidate cap per frame": "每帧候选上限",
    "Minimum match score": "最低匹配分",
    "Required score margin": "领先分差",
    "Prefills only fresh, unedited run forms on the AOI Mapping page. Existing manual settings, saved recording configurations and historical runs are never overwritten. Scores are not probabilities.": "仅预填 AOI Mapping 页中尚未编辑的新表单；既有手动设置、recording 已保存配置与历史 run 不会被覆盖。分数不是概率。",
    "Automatic GPU memory policy (read-only)": "自动显存策略（只读）",
    "Currently free VRAM": "当前可用显存",
    "Dynamic snapshot, refreshed when you open this page. Nothing is loaded onto the GPU for this check.": "动态快照，打开本页时刷新；此检查不会向 GPU 加载任何内容。",
    "Pipeline minimum requirements and tiers": "各管线最低要求与分档",
    "Sync minimum free": "同步 · 最低可用显存",
    "Sync low-VRAM tier": "同步 · 低显存档",
    "Sync standard tier": "同步 · 标准档",
    "AOI V3 minimum free": "AOI V3 · 最低可用显存",
    "AOI V3 tier 1": "AOI V3 · 一档",
    "AOI V3 tier 2": "AOI V3 · 二档",
    "AOI V3 high tier": "AOI V3 · 高档",
    "About manual VRAM budgets": "关于手动显存预算",
    "An editable VRAM budget control is not offered yet: it becomes available only after the consumer integration and a real 4 GB validation are complete. Until then the automatic policy above is the single source of planning, and its tier thresholds are empirical values pending calibration.": "暂不提供可编辑的显存预算控件：需完成消费者接入与真实 4GB 验证后才会提供。在此之前，上述自动策略是规划的唯一来源；分档阈值为经验值，尚待校准。",
    "System hardware and application capability": "系统硬件与应用可用能力",
    "CPU": "CPU",
    "System memory (total)": "系统内存（总量）",
    "System memory (free now)": "系统内存（当前可用）",
    "GPU": "GPU",
    "GPU driver": "GPU 驱动",
    "VRAM (total / free now)": "显存（总量 / 当前空闲）",
    "PyTorch (this environment)": "PyTorch（本应用环境）",
    "CUDA runtime (this environment)": "CUDA 运行时（本应用环境）",
    "FFmpeg": "FFmpeg",
    "Latest decode results": "最近解码结果",
    "No video has been decoded in this session yet.": "本会话尚未解码任何视频。",
    "The most recent decode result of the shared decoder status store — not a promise about future capability.": "共享解码状态存储中的最近一次结果——不代表未来视频能力的承诺。",
    "Runtime environment & supported data formats": "运行环境与支持的数据格式",
    "V01 engine version": "V01 引擎版本",
    "Python version": "Python 版本",
    "Database schema": "数据库 schema",
    "Storage path": "存储路径",
    "Registered data formats": "已注册数据格式",
    "Directory not available": "目录尚不存在",
    "This directory does not exist yet. It is created when first used.": "该目录尚不存在；首次使用时会创建。",
    "Saving failed": "保存失败",
    "The settings could not be saved. Your changes are kept as a draft — please try again.": "设置未能保存；您的修改已保留为草稿，请重试。",
    "Settings applied": "设置已应用",
    "Saved. Path and processing defaults take effect as described on each card; the language is applied immediately.": "已保存。路径与处理默认值按各卡片说明生效；界面语言立即生效。",
    "Unsaved settings": "有未保存的设置",
    "You have unsaved setting changes. Apply them before leaving?": "有未保存的设置修改。离开前应用它们吗？",
    "Cached probe": "缓存探测结果",
    "click Refresh for a fresh snapshot": "点击刷新获取最新快照",
    "No hardware snapshot yet — the first probe may still be running.": "暂无硬件快照——首次探测可能仍在进行。",

    # Settings · Models & Weights page (model import plan §6)
    "Models & Weights": "模型与权重",
    "Local model checkpoints: import, verify, and link": "本地模型权重的导入、校验与关联",
    "Model checkpoints are not part of the repository": "模型权重不在仓库内",
    "This repository ships source code only — model weights are downloaded by you. Some licenses "
    "forbid redistribution, so HMET offers no downloader: follow the official download links below, "
    "put the files into any folder, and scan it. Matching is by SHA-256, so file names and folder "
    "layout do not matter. Links take effect after you apply the settings and restart the app.": "本仓库只分发源代码——模型权重需要您自行下载。部分许可禁止再分发，因此 HMET 不提供自动下载：请按下方官方下载位获取文件，放入任意文件夹后点击扫描。匹配基于 SHA-256，文件名与目录结构无关。关联将在“应用设置”并重启应用后生效。",
    "Scan a downloaded folder": "扫描已下载的文件夹",
    "Folder containing downloaded checkpoints": "存放已下载权重文件的文件夹",
    "Scan and link": "扫描并关联",
    "Scanning…": "扫描中…",
    "Assets and status": "资产与状态",
    "Component": "组件",
    "Size": "大小",
    "License": "许可",
    "Status": "状态",
    "Download": "下载位",
    "Linked file": "已关联文件",
    "Actions": "操作",
    "Imported & verified": "已导入 · 已校验",
    "Link broken — re-scan": "路径失效，请重扫",
    "Bundled": "随仓可用",
    "Missing": "缺失",
    "Official page": "官方页面",
    "This repository's Release/Zenodo": "随本仓库 Release/Zenodo 发布",
    "Pick file…": "选择文件…",
    "Clear": "清除",
    "Select the downloaded checkpoint file": "选择下载好的权重文件",
    "License notice": "许可提示",
    "License summary of newly linked checkpoints": "本次新关联权重的许可摘要",
    "SuperPoint is non-commercial and forbids redistribution; you must download it yourself from the official Magic Leap repository.": "SuperPoint 为非商用许可且禁止再分发；必须从 Magic Leap 官方仓库自行下载。",
    "Non-commercial, no redistribution — download yourself": "非商用且禁止再分发——必须自行下载",
    "(registered, not runnable)": "（仅登记，不参与运行）",
    "Status: bundled (checkpoint already inside the app's assets) / missing / imported & verified / "
    "link broken (re-scan or pick the file again). XMem is registered but not runnable: its Python "
    "inference source is not part of this repository.": "状态说明：随仓可用（权重已在应用资产内）/ 缺失 / 已导入 · 已校验 / 路径失效（请重新扫描或重新选择文件）。XMem 仅登记不参与运行：其 Python 推理源码不在本仓库内。",
    "Non-commercial, no redistribution: SuperPoint (superpoint_v1.pth) must be downloaded by you "
    "from the official Magic Leap repository. HMET never distributes or re-hosts it.": "非商用且禁止再分发：SuperPoint（superpoint_v1.pth）必须由您从 Magic Leap 官方仓库自行下载。HMET 不分发、不转存该文件。",

    "Project": "项目",
    "Analysis": "分析",
    "Review": "审核",
    "Results": "结果",
    "Settings": "设置",
    "Workspace": "工作区",
    "Back": "返回",
    "Create New Project": "新建项目",
    "Open recent Project": "打开已有项目",
    "Open Existing Project": "打开已有项目",
    "Head-Mounted Eye-Tracking Analysis Platform": "头戴式眼动分析平台",
    "Professional workspace for gaze data processing, fixation mapping, and semantic scene analysis.": "用于眼动数据处理、注视点映射与语义场景分析的专业工作空间。",
    "Recent Projects": "最近项目",
    "Recent Project": "最近项目",
    "No recent projects yet.": "暂无最近项目。",
    "Open Project Directory": "打开项目目录",
    "Create a new project": "创建新项目",
    "Configure your eye-tracking analysis workspace.": "配置您的眼动分析工作区。",
    "Project details": "项目信息",
    "Define the basic information for your new project.": "填写新项目的基本信息。",
    "Project name": "项目名称",
    "Enter project name": "输入项目名称",
    "Description (optional)": "描述（可选）",
    "Enter a short description of this project…": "输入项目的简短描述...",
    "Data configuration": "数据配置",
    "Specify the device and folders used for data input and analysis.": "指定用于数据导入和分析的设备及文件夹。",
    "Device type": "设备类型",
    "Data source folder": "数据来源文件夹",
    "Analysis folder": "分析文件夹",
    "Select the parent folder containing eye-tracking recordings.": "选择包含眼动记录的父文件夹。",
    "Choose where processed data and analysis results will be stored.": "选择保存处理后数据与分析结果的位置。",
    "Browse…": "浏览...",
    "Reset": "重置",
    "Cancel": "取消",
    "Create Project": "创建项目",
    "Getting started": "快速开始",
    "Create a project": "创建项目",
    "Organize eye-tracking data and analysis in one workspace.": "在同一工作区中管理眼动数据与分析。",
    "Choose a device": "选择设备",
    "Select the eye-tracking device used for data collection.": "选择用于采集数据的眼动设备。",
    "Select source data": "选择来源数据",
    "Point to the parent folder containing raw recordings.": "指定包含原始记录的父文件夹。",
    "Set analysis location": "设置分析位置",
    "Choose where processed data and results are saved.": "选择保存处理后数据和结果的位置。",
    "Your data stays local": "数据保留在本地",
    "Data remains on your system and under your control.": "数据保存在您的系统中，并始终由您掌控。",
    "System Status & Health": "系统状态与健康",
    "System Status": "系统状态",
    "Device Adapters": "设备适配器",
    "Data Management": "数据管理",
    "Ready": "就绪",
    "Registered": "已注册",
    "English / 中文": "English / 中文",
    "Inspect V01 engine contracts, SQLite database schema version, and active worker threads.": "查看 V01 引擎契约、SQLite 数据库架构版本及活动工作线程。",
    "V01 Engine Version:": "V01 引擎版本：",
    "Python Runtime:": "Python 运行环境：",
    "DB Schema Version:": "数据库架构版本：",
    "Storage Path:": "存储路径：",
    "Registered Device Adapters": "已注册设备适配器",
    "View registered eye-tracking hardware vendor adapters and data formats.": "查看已注册的眼动设备厂商适配器与数据格式。",
    "Adapter ID": "适配器 ID",
    "Vendor": "厂商",
    "Device Model": "设备型号",
    "Version": "版本",
    "Data Management & Migrations": "数据管理与迁移",
    "Manage local SQLite database tables, run schema migrations, and clean cache files.": "管理本地 SQLite 数据表、运行架构迁移并清理缓存文件。",
    "[ Local Workspace Database & Cache Management ]\nAll raw device export files remain read-only.": "【本地工作区数据库与缓存管理】\n所有原始设备导出文件始终保持只读。",
    "Language": "语言",
    "Interface language": "界面语言",
    "Choose the language used by the application interface.": "选择应用程序界面使用的语言。",
    "English": "English",
    "中文": "中文",
    "●  Idle": "●  空闲",
    "●  Running": "●  运行中",
    "●  Warning": "●  警告",
    "●  Error": "●  错误",
    " [ DEMO / BACKEND NOT CONNECTED ] ": "【演示 / 后端尚未连接】",
    " [ BACKEND UNAVAILABLE ] ": "【后端不可用】",
    " [ REAL V01 BACKEND ] ": "【真实 V01 后端】",
    "☰ Menu": "☰ 菜单",
    "📑 Tabs": "📑 页面",
    "Project analysis summary": "项目分析概览",
    "Review the current project and choose the next pipeline step on the right.": "查看当前项目状态，并从右侧分析流程中选择下一步。",
    "Recordings": "数据记录",
    "Current recording": "当前记录",
    "Not selected": "未选择",
    "Data quality": "数据质量",
    "Not run": "未运行",
    "Running": "检查中",
    "Passed": "已通过",
    "Blocked": "已阻止",
    "Failed": "检查失败",
    "Analysis pipeline": "分析流程",
    "01  Data preprocessing": "01  数据预处理",
    "02  Event detection": "02  事件检测",
    "03  Synchronization & preview": "03  同步与预览",
    "04  Visual recognition & AOI": "04  视觉识别与 AOI",
    "05  Run monitor": "05  运行监控",
    "Overview of the current project and analysis pipeline. Choose the next step to continue.": "当前项目与分析流程概览。请选择下一步继续。",
    "Project data overview": "项目数据概览",
    "Review imported data and status before continuing with analysis.": "在继续分析之前，快速查看本项目中已导入的数据及状态。",
    "Project records": "项目记录",
    "Recording count": "记录数量",
    "Recording name": "记录名称",
    "Gaze CSV": "Gaze CSV",
    "Video": "视频",
    "IMU": "IMU",
    "Markers": "标记",
    "Duration": "时长",
    "Size": "大小",
    "Updated": "更新时间",
    "Search recording name / ID": "搜索记录名称 / ID",
    "Card view": "卡片视图",
    "Table view": "表格视图",
    "No imported recordings yet.": "暂无已导入记录。",
    "No recordings match the current search.": "没有匹配当前搜索的记录。",
    "Imported": "已导入",
    "Gaze data": "Gaze 数据",
    "Unavailable": "不可用",
    "Available": "可用",
    "Processing": "处理中",
    "Can enter event detection": "可进入事件检测",
    "Today": "今天",
    "Later": "稍后处理",
    "Import new recording": "导入新记录",
    "Enter event detection →": "进入事件检测 →",
    "Analysis flow": "分析流程",
    "Collapse ＾": "收起 ＾",
    "Project summary": "项目概览",
    "Overview": "概览",
    "Events": "事件",
    "Sync": "同步",
    "Camera synchronization and spatial mapping": "摄像机同步与空间映射",
    "Data preprocessing": "数据预处理",
    "Event detection": "事件检测",
    "Sync & preview": "同步与预览",
    "Visual recognition": "视觉识别",
    "AOI calculation": "AOI 计算",
    "AOI & visual recognition": "AOI 与视觉识别",
    "External camera": "外部相机",
    "Run monitor": "运行监控",
    "Epoch labeling": "Epoch 标注",
    "Statistics": "统计",
    "Select a project": "选择项目",
    "Choose an existing project in this workspace, then confirm to switch.": "选择此工作区中的已有项目，然后确认切换。",
    "Open recent projects and continue analysis.": "打开最近使用的项目，继续分析工作。",
    "Search by project name or path": "搜索项目名称或路径",
    "New project": "新建项目",
    "Open another project": "打开其他项目",
    "Project ID": "项目 ID",
    "Created (UTC)": "创建时间（UTC）",
    "No projects are available in this workspace.": "此工作区中没有可用项目。",
    "No recent projects yet": "暂无最近项目",
    "Create a new project, or open an existing HMET project.": "创建一个新项目，或打开已有的 HMET 项目。",
    "Confirm": "确认",
    # Step states
    "ready": "就绪",
    "not_configured": "未配置",
    "completed": "已完成",
    "needs_attention": "需要关注",
    "stale": "已过时",
    # Data import & review
    "Data Import & Package Creation": "数据导入与数据包创建",
    "Device Adapter:": "设备适配器：",
    "Source Directory:": "源数据目录：",
    "Select raw device export folder...": "请选择设备原始导出文件夹...",
    "Inspect Source Data": "检查源数据",
    "No source data inspected yet.": "尚未检查源数据。",
    "Import task: Idle": "导入任务：空闲",
    "Start Import Job": "开始导入任务",
    "Cancel Import": "取消导入",
    "Retry Import": "重试导入",
    "Browse...": "浏览...",
    "Select Raw Export Directory": "选择原始导出目录",
    "Review import results": "检查导入结果",
    "Please review the discovered data groups and verify their status before continuing.": "请在继续前检查发现的数据组及其状态。",
    "Folder": "文件夹",
    "groups found": "个数据组",
    "eligible": "个组可用",
    "Status": "状态",
    "Data Group": "数据组",
    "Required Files": "必需文件",
    "Optional Files": "可选文件",
    "Notes": "说明",
    "Warning": "警告",
    "Blocked": "受阻",  # noqa: F601 - preserve the import-flow wording.
    # Event Detection & Preprocessing
    "Preprocessing": "数据预处理",
    "Clean and prepare gaze data.": "清洗并准备视线眼动数据。",
    "Smoothing": "平滑滤波",
    "Reduce high-frequency gaze noise.": "降低高频眼动噪声。",
    "Filtering": "有效性过滤",
    "Remove invalid gaze samples.": "移除无效视线采样。",
    "Interpolation": "缺值插值",
    "Fill short gaps in gaze data.": "填补短时间缺失视线数据。",
    "Event detection setup": "事件检测配置",
    "Choose algorithm and configure parameters.": "选择算法并配置参数。",
    "Event Source Mode:": "事件来源模式：",
    "Algorithm": "检测算法",
    "Algorithm summary": "算法摘要",
    "Run detection": "运行检测",
    "Execute event extraction.": "执行事件提取与划定。",
    "▷  Run event detection": "▷ 运行事件检测",
    "↻  Reset": "↻ 重置",
    "✕  Cancel": "✕ 取消",
    "⟳  Retry": "⟳ 重试",
    "Recent event detection runs": "近期事件检测运行记录",
    "No event detection runs are available for this recording.": "当前录制暂无事件检测运行记录。",
    "Detection preview & QA": "检测预览与 QA",
    "Review detected events on a timeline and summary metrics.": "在时间线上审查检测到的事件及汇总指标。",
    "Output options": "输出选项",
    "Run log / diagnostics": "运行日志 / 诊断",
    "Notes & next actions": "备注与后续操作",
    "No run has started in this session.": "本次会话尚未启动任何运行。",
    "Add a note…": "添加备注…",
}


def translate(source: str, language: AppLanguage) -> str:
    """Translate a UI source string while leaving unknown/dynamic values alone."""
    if language == AppLanguage.CHINESE:
        return _ZH_CN.get(source, source)
    return source


class LanguageManager(QObject):
    """Own the active application UI language and update registered widget trees."""

    language_changed = Signal(object)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._language = AppLanguage.CHINESE

    @property
    def language(self) -> AppLanguage:
        return self._language

    def set_language(self, language: AppLanguage | str) -> None:
        selected = AppLanguage(language)
        if selected == self._language:
            return
        self._language = selected
        self.language_changed.emit(selected)

    def apply_to(self, root: QWidget) -> None:
        """Translate standard Qt text widgets without coupling pages to a framework."""
        for widget in [root, *root.findChildren(QWidget)]:
            self._translate_widget(widget)

    def _source(self, widget: QWidget, property_name: str, current: str) -> str:
        stored = widget.property(property_name)
        if stored is None:
            widget.setProperty(property_name, current)
            return current
        return str(stored)

    def _translate_widget(self, widget: QWidget) -> None:
        if isinstance(widget, (QLabel, QPushButton)):
            source = self._source(widget, "i18nSourceText", widget.text())
            widget.setText(translate(source, self._language))
        elif isinstance(widget, QLineEdit):
            source = self._source(
                widget, "i18nSourcePlaceholder", widget.placeholderText()
            )
            widget.setPlaceholderText(translate(source, self._language))
        elif isinstance(widget, QTextEdit):
            source = self._source(
                widget, "i18nSourcePlaceholder", widget.placeholderText()
            )
            widget.setPlaceholderText(translate(source, self._language))
        elif isinstance(widget, QComboBox):
            sources = widget.property("i18nSourceItems")
            if sources is None:
                sources = [widget.itemText(index) for index in range(widget.count())]
                widget.setProperty("i18nSourceItems", sources)
            for index, source in enumerate(sources):
                widget.setItemText(index, translate(str(source), self._language))
        elif isinstance(widget, QTableWidget):
            sources = widget.property("i18nSourceHeaders")
            if sources is None:
                sources = [
                    widget.horizontalHeaderItem(index).text()
                    for index in range(widget.columnCount())
                    if widget.horizontalHeaderItem(index) is not None
                ]
                widget.setProperty("i18nSourceHeaders", sources)
            for index, source in enumerate(sources):
                item = widget.horizontalHeaderItem(index)
                if item is not None:
                    item.setText(translate(str(source), self._language))
