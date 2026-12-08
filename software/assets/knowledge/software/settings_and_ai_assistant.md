# Settings, Model Configuration, and AI Assistant

## Settings Structure and Save Behavior

The **Settings (设置)** page manages global application environment preferences, whereas per-run analysis parameters are saved with each project. The left category rail lists ten sections: **Storage (存储)**, **Interface (界面)**, **Video decoding (视频解码)**, **Sync defaults (同步默认值)**, **AOI mapping defaults (AOI 映射默认值)**, **GPU & hardware (GPU & hardware)**, **Model checkpoints (模型权重)**, **AI assistant (AI 助手)**, **Feedback (反馈)**, and **About (关于)**.

Six draft-backed categories—**Storage**, **Interface**, **Video decoding**, **Sync defaults**, **AOI mapping defaults**, and **Model checkpoints**—use the header **Discard (放弃)** and **Save changes (保存修改)** buttons, and each card offers **Reset defaults (恢复默认)** or **Clear links (清除关联)**. By contrast, **GPU & hardware**, **AI assistant**, **Feedback**, and **About** do not use the draft bar: hardware probes, AI toggles, and local model configuration apply or persist directly, leaving only the **Back (返回)** button in the header.

## General and Workspace Preferences

General workspace preferences span **Storage (存储)**, **Interface (界面)**, and **Video decoding & External camera (视频解码与外部摄像机)**, controlling default directories, UI language and motion behavior, and video decoding or external camera discovery rules. Directory fields require absolute paths without `..`, and empty values fall back to built-in application defaults.

### Storage Paths and Offline Basemaps

The **Storage (存储)** card configures four directory paths: **New-project default location (新建项目默认位置)** for creating new projects, **Default export location (默认导出位置)** for starting statistics exports, **Log location (日志位置)** for application and run logs (defaulting to `%LOCALAPPDATA%\HMET\logs` on Windows; changes apply after restart), and **GPS basemap library (GPS 离线底图目录)** for an optional offline tile folder.

Under **Imported basemaps (已导入的底图)**, clicking **Import basemap files… (导入底图文件…)** copies local `.mbtiles` files into the managed basemap folder so **GPS Epoch** and **Epoch Review** load offline maps covering a recording's GPS track automatically. Each imported file shows zoom levels, file size, and coordinate bounds, and can be tagged as **Satellite (卫星)** or **Street map (道路图)** or removed. Only raster MBTiles (PNG, JPEG, or WebP) in the Web Mercator grid (EPSG:3857) are supported; vector tiles (`.pbf`, vector MBTiles, PMTiles) and shifted GCJ-02/BD-09 web maps are not supported.

### Interface Language, Animations, and Onboarding Tour

The **Interface (界面)** card provides three global UI controls. **Interface language (界面语言)** switches between **中文** (`zh_CN`) and **English** (`en`), updating UI labels and preferred documentation language once saved.

**Animations (动画效果)** offers **Follow system (跟随系统)**, **Reduced (减弱)**, and **Full (完整)**, taking effect immediately across all windows. When Windows disables animations or **Reduced** is selected, transitions omit movement and scaling and keep only short fades. The **Onboarding tour (新手引导)** switch controls whether first-visit step-by-step tours appear when opening pages; toggling it off and back on resets tour state so every page displays its tour again on the next visit (such as Welcome or Overview).

### Video Decoding and External Camera Discovery

The **Video decoding & External camera (视频解码与外部摄像机)** card controls video playback and multi-camera file discovery. **Video decoding preference (视频解码偏好)** switches between **Auto (hardware first) (自动（优先硬件）)** (`auto`, default) and **Software fallback (软件解码)** (`software_only`), which forces strict CPU decoding if hardware acceleration produces artifacts or driver issues.

**Auto-discover external camera video (自动发现外部摄像机视频)** is enabled by default so recording folders are scanned automatically for action or external camera files. **External camera display label (外部摄像机显示名称)** defaults to `外部相机` and sets the label shown in Sync and analysis source selectors. **External video search basenames (外部视频检索文件名)** accepts comma-separated, extensionless filename stems ordered from highest to lowest priority (default: `sceneaction, actionview, action, external, external_camera`; path separators and `..` are disallowed).

## Default Analysis Parameters, Hardware Probe, and Model Checkpoints

New or unconfigured analysis runs inherit global defaults from **Sync defaults (同步默认值)** and **AOI mapping defaults (AOI 映射默认值)**, while compute acceleration, VRAM detection, and local vision model dependencies are checked and managed in **GPU & hardware (GPU & hardware)** and **Model checkpoints (模型权重)**. Both **Sync defaults** and **AOI mapping defaults** are draft-backed and can be reset to built-in values before saving.

### Sync and AOI Mapping Defaults

**Sync defaults (同步默认值)** configures five parameters: **Spatial mapping mode (空间映射模式)** defaults to **Full-sample mapping (recommended) (全样本映射（推荐）)** (`cross_fixation_keyframe_mast3r`), with options for per-fixation keyframes, Samplewise MASt3R, Visual Control CoTracker, and Legacy Anchor Tracking; **Default output profile (默认输出策略)** selects **Result table (结果表)** (`preview`, default), **+ Debug frames (+ 调试帧)**, or **Full QA (完整 QA)**; **P2 local homography RANSAC threshold (P2 局部单应 RANSAC 阈值)** accepts normalized tolerance from `0.010` to `0.050` (default `0.025`); **MASt3R input size (MASt3R 输入尺寸)** chooses `256 px`, `384 px (recommended)` (default), or `512 px`; and **MASt3R precision (MASt3R 精度)** chooses **FP16 (recommended)** (requires an NVIDIA GPU, falling back to `FP32` otherwise) or **FP32**.

**AOI mapping defaults (AOI 映射默认值)** configures four parameters: **Frame sampling coverage (帧采样覆盖率)** defaults to **Slow (25%) (慢（25%）)** alongside **Medium (50%)** and **Fast (100%)**; **Spatial shortlist candidates per frame (每帧空间候选数)** caps DINOv2 and mask proposals per fixation (`1–20`, default `4`); **Minimum matched score (0.00 – 1.00)** defaults to `0.60` (flagging lower-confidence fixations for review); and **Minimum matched margin (0.00 – 1.00)** defaults to `0.06` to enforce separation between top-1 and top-2 AOI scores.

### GPU and Hardware Probe

**GPU & hardware (GPU & hardware)** inspects CPU, **System RAM (Total / Free)**, GPU model and driver version, **VRAM (Total / Free)**, **PyTorch Runtime**, **CUDA Runtime**, and **FFmpeg**. Header badges summarize whether **CUDA available (CUDA 可用)** or **CPU mode (CPU mode)** is active and assign a hardware tier (**High VRAM tier** at 12,000 MiB or above, **Standard tier** at 6,000 MiB or above, **Compact tier** below 6,000 MiB, or **CPU mode**).

Click **Refresh probe (重新探测)** after driver or hardware updates to re-evaluate the system. Preferences also support an optional Core VRAM planning budget (`vram_budget_mib`, at least 128 MiB, `None` for automatic), while the local LLM VRAM cap slider resides in **AI assistant**. For diagnostics or licensing, **Feedback (反馈)** provides the log directory (`app.log`, `error.log`, `pipeline.log`) and survey link, and **About (关于)** lists engine versions, schemas, registered models, APA/BibTeX citations, and `PolyForm Noncommercial 1.0.0` notices.

### Model Checkpoints and Open-Source Library Management

**Model checkpoints (模型权重)** manages vision weights and third-party libraries for sync, tracking, and AOI segmentation. Header actions include **Scan folder… (扫描文件夹…)**, **Clear links (清除关联)**, **Check network (检查网络)**, and **Batch download (批量下载)**, alongside **Download folder (下载保存目录)** (**Change…** shows whether the target is Custom, Install, User fallback, or Source repository).

Checkpoint entries include **AOI Mapping V3 DINOv2 ViT-B/14** (`330.3 MB`, Apache-2.0), **SAM2.1 Hiera Tiny** (`148.8 MB`, Apache-2.0), **YOLO26n-seg** (`6.4 MB`, AGPL-3.0), **BDD100K YOLO26s Detection** (`19.4 MB`, AGPL-3.0 / BDD100K Non-commercial), **LightGlue SuperPoint matcher / extractor**, **Cutie base / small**, **MASt3R ViT-Large** (`2627.3 MB`, CC BY-NC-SA 4.0), **CoTracker3** (`97.2 MB`, CC BY-NC 4.0), and an optional **XMem** placeholder (direct download disabled). Files downloaded or linked manually via **Link… (关联…)** (`.pt`, `.pth`, `.onnx`, `.safetensors`) are SHA-256 verified. Under **Third-party open-source libraries (外部开源依赖库)**, **PyTorch** selects CUDA or CPU builds from the hardware probe (offering **Get driver** or **Use CPU build** when drivers are outdated or missing, and requiring an app restart after installation), alongside SAM 2, DINOv2, LightGlue, Cutie, MASt3R, CoTracker3, Ultralytics YOLO, and FFmpeg 7.1.1. All downloads require reviewing save location, free space, and license restrictions in the two-step batch dialog before queuing.

## AI Assistant Master Switch and Local Model Runtime

**Settings > AI assistant (设置 > AI 助手)** controls the local LLM runtime, semantic search model, and external MCP access. Models run locally on your machine and nothing is uploaded; downloading or selecting a model does not launch any background service until **Start (启动)** is pressed or a query runs on demand.

### AI Assist Master Switch and Model Loading Settings

The **AI assist (AI 辅助)** master switch at the top is **off by default**. When off, the top-bar AI field, AI-assisted custom device import, local model manager, GPU workload hook, and documentation search are neither created nor displayed, while saved settings, downloaded models, and custom device rules remain intact. Turning the switch off while a chat or embedding model is active opens a **Turn off AI assist? (关闭 AI 辅助？)** confirmation dialog.

Inside **Model in use (使用的模型)**, four settings govern loading: **Chat model (对话模型)** defaults to **Automatic (自动)** (selecting the recommended downloaded model from catalog options including Granite 4.2 3B, Gemma 4 E2B, Nemotron 3.5 Bolt E4B, Gemma 4 E4B, and Qwen3.5 4B); **Also load the search model (同时加载检索模型)** is enabled by default to load `EmbeddingGemma 2` (0.3B Q8_0) for semantic docs search, falling back to keyword search if missing or stopped; **Context size (上下文长度)** offers `2048` (`2K`), `4096` (`4K`), `8192` (`8K`, default), `16384` (`16K`), and `32768` (`32K`) tokens, where larger windows consume more VRAM and offload fewer layers; and **Graphics memory limit (显存上限)** adjusts in `256 MiB` steps from `0` (**Processor only**) up to 30% of card VRAM (default saved preference `3072 MiB` / `3.0 GB`). Pressing **Start (启动)** keeps models loaded until **Stop (停止)** is clicked (on-demand loads otherwise expire after 600 s idle).

### Model Downloads, Benchmarking Test, and Automatic GPU Yield

The **Local models (本地模型)** card evaluates CPU, RAM, GPU, and disk space to display a hardware tier recommendation (**Light**, **Standard**, **Advanced**, or **Not recommended** when RAM is below 12 GB). **Download source (下载来源)** offers **Automatic (自动)**, **Hugging Face**, and **ModelScope**; in Automatic mode, HMET prefers ModelScope if Hugging Face is unreachable. Running local models requires a one-time download of the **llama.cpp runtime** (Vulkan or CPU build).

Each downloaded chat model provides a **Test (测试)** button that loads the model under the active VRAM cap, sends one short prompt, and reports GPU layers (`n / total`), measured or estimated VRAM usage (MiB), generation speed (`tokens/s`), and load duration (s) before unloading. Whenever a Core GPU workload starts (such as Video Sync or AOI tracking/mapping), the registered GPU workload hook automatically stops any `llama-server` holding GPU layers (`n_gpu_layers > 0`) to free VRAM and displays **Stopped to free the graphics card for another task. Start it again when that task ends.** (`paused_for_gpu`); CPU-only servers (`n_gpu_layers == 0`) remain running.

## Top-Bar Ask HMET Capabilities and Safety Boundaries

When **AI assist (AI 辅助)** is enabled, the top-bar plain search box switches to the **Ask HMET (问问 HMET)** field (`Ctrl K` focuses the input). Pressing `Enter` opens the expandable chat bubble (**HMET assistant · local**), providing streaming replies, **New chat (新对话)**, and **Stop (停止)** within strict capability boundaries.

First, **documentation Q&A with citations** searches the shipped bilingual knowledge base (`software/`, `faq/`, `eye_tracking/`), preferring the question language and boosting passages matching the active page; replies cite numbered passages under expandable **Sources (N) (参考资料（N）)**. If the local chat model is not started, the bubble returns matching document passages only. Second, **read-only project queries** invoke read-only tools (`project_info`, `recordings_list`, `recording_detail`, `events_summary`, `epochs_list`, `aoi_list`, `statistics_datasets_list`, `statistics_table`) to report counts, event summaries, or statistics from the open project without fabricating figures. Third, **closed-list action proposals** support only `navigate_page` (**Open page: {page}**, which switches pages immediately without altering project state) and `run_event_detection` (proposing event detection on `all` or `checked` recordings with Events page settings). Compute actions never auto-execute: the user must click **Run (运行)** (or **Cancel (取消)**) on the action card. No write or delete actions exist.

## External AI Tool Connection via Local MCP

Under **Settings > AI assistant > External connection (设置 > AI 助手 > 外部连接)**, enabling **Allow outside AI tools (允许外部 AI 工具连接)** exposes the currently open project to local MCP clients such as Claude Code or Codex while HMET Analyzer is running. The switch is off by default and remains disabled whenever **AI assist (AI 辅助)** is off.

The server enforces strict local and read-only boundaries. It binds exclusively to `http://127.0.0.1:<port>/mcp` over Streamable HTTP, rejects non-local `Host` or `Origin` headers (preventing DNS rebinding), and refuses request bodies over 1 MiB. It runs with `max_risk="read"`, permitting only read-only project tools and `docs_search`—external tools cannot modify files, alter settings, or launch analyses. The port defaults to `47615` and accepts values from `1024` to `65535`; if the chosen port is occupied, the server binds a free port and prompts you to copy updated client configurations. Every request requires `Authorization: Bearer <key>`, using a key generated on first enable and persisted across restarts (**New key (重新生成)** invalidates old configs). One-click buttons copy ready-to-use configurations for **Claude Code**, **Codex**, and **JSON (other tools)**, while **Connected tools (已连接的工具)** tracks active clients, versions, last-used times, and call counts.
