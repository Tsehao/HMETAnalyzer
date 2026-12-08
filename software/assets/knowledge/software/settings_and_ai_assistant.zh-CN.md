# 设置、模型配置与 AI 助手

## 设置页面结构与保存机制

**设置（Settings）**页面管理软件全局环境与默认偏好，具体单次运行的分析参数则随各项目单独保存。左侧分类导航固定列出十个栏目：**存储（Storage）**、**界面（Interface）**、**视频解码（Video decoding）**、**同步默认值（Sync defaults）**、**AOI 映射默认值（AOI mapping defaults）**、**GPU 与硬件（GPU & hardware）**、**模型权重（Model checkpoints）**、**AI 助手（AI assistant）**、**反馈（Feedback）**与**关于（About）**。

其中，**存储**、**界面**、**视频解码**、**同步默认值**、**AOI 映射默认值**和**模型权重**采用草稿编辑模式，顶部操作栏提供**放弃（Discard）**与**保存修改（Save changes）**按钮，各卡片右上角提供**恢复默认（Reset defaults）**或**清除关联（Clear links）**按钮。**GPU 与硬件**、**AI 助手**、**反馈**与**关于**不走草稿保存流程：开关切换、本地模型配置调整与探测操作即时生效或自动持久化，顶部只保留**返回（Back）**按钮。

## 常规与工作区偏好设置

工作区常规环境分布在**存储（Storage）**、**界面（Interface）**和**视频解码与外部摄像机（Video decoding & External camera）**三个栏目中，分别控制默认目录、界面语言与动效以及视频解码和外部相机文件发现规则。涉及目录填写的选项均要求填写不含 `..` 的绝对路径，留空时回退至软件内置默认位置。

### 存储路径与离线底图

**存储（Storage）**卡片包含四项基础路径设置：**新建项目默认位置（New-project default location）**决定创建新项目时的默认根目录；**默认导出位置（Default export location）**指定统计导出的默认起始目录；**日志位置（Log location）**设定应用和运行日志的保存目录（Windows 默认占位路径为 `%LOCALAPPDATA%\HMET\logs`，修改后需重启软件生效）；**GPS 离线底图目录（GPS basemap library）**用于指向可选的离线瓦片文件夹。

下方**已导入的底图（Imported basemaps）**区域支持通过**导入底图文件…（Import basemap files…）**将本地 `.mbtiles` 文件复制到软件托管目录，供 **GPS Epoch** 与 **Epoch 复核（Epoch Review）**离线自动匹配轨迹区域。导入后可查看缩放范围、文件大小与经纬度边界，并为每个文件选择**卫星（Satellite）**或**道路图（Street map）**类型或执行删除。软件仅支持 Web 墨卡托网格（EPSG:3857）的 PNG、JPEG 或 WebP 栅格 MBTiles，不支持 `.pbf` / PMTiles 等矢量瓦片以及高德、百度、腾讯等 GCJ-02 / BD-09 偏移坐标底图。

### 界面语言、动效与新手引导

**界面（Interface）**卡片提供三项全局交互控制。**界面语言（Interface language）**支持在**中文**（`zh_CN`）与**English**（`en`）之间切换，修改后保存即可刷新全局界面标签与检索语言偏好。

**动画效果（Animations）**提供**跟随系统（Follow system）**、**减弱（Reduced）**和**完整（Full）**三个档位，选择后立即同步至所有窗口。系统动画关闭或选择**减弱**时，页面与弹窗仅保留短暂淡入淡出，禁用位移与缩放过渡。**新手引导（Onboarding tour）**开关控制是否在首次打开各页面时展示分步操作引导；将其关闭后再重新打开，软件会在下次访问欢迎页、概览或各分析页面时重新触发对应页面的引导。

### 视频解码与外部摄像机发现

**视频解码与外部摄像机（Video decoding & External camera）**卡片用于配置视频读取与多机位发现规则。**视频解码偏好（Video decoding preference）**提供**自动（优先硬件）（Auto (hardware first)）**（默认 `auto`）与**软件解码（Software fallback）**（`software_only`），当显卡硬件解码出现花屏、卡顿或兼容问题时可切换为纯软件解码。

**自动发现外部摄像机视频（Auto-discover external camera video）**默认开启，软件会在录制文件夹中自动检索动作相机或外部视角视频。**外部摄像机显示名称（External camera display label）**默认值为 `外部相机`，用于同步页和分析来源选择器中的界面展示；**外部视频检索文件名（External video search basenames）**接收逗号分隔、不含扩展名的文件名词干（优先级从高到低，不得包含路径分隔符或 `..`），默认顺序为 `sceneaction, actionview, action, external, external_camera`。

## 默认分析参数、硬件探测与模型权重

新建或未保存独立配置的分析流程会继承**同步默认值（Sync defaults）**与**AOI 映射默认值（AOI mapping defaults）**中的全局参数，而算力加速、显存识别和本地视觉模型依赖则由**GPU 与硬件（GPU & hardware）**与**模型权重（Model checkpoints）**统一检测和调度。其中同步与 AOI 默认值支持草稿编辑和一键恢复内置默认值。

### 同步与 AOI 映射默认值

**同步默认值（Sync defaults）**包含五项参数：**空间映射模式（Spatial mapping mode）**默认为**全样本映射（推荐）（Full-sample mapping (recommended)）**（`cross_fixation_keyframe_mast3r`），另可选**全样本，按注视点关键帧**、**逐样本 MASt3R**、**视觉控制 CoTracker** 和**旧版锚点追踪**；**默认输出策略（Default output profile）**可选**结果表（Result table）**（默认 `preview`）、**+ 调试帧（+ Debug frames）**与**完整 QA（Full QA）**；**P2 局部单应 RANSAC 阈值（P2 local homography RANSAC threshold）**范围为 `0.010 – 0.050`，默认 `0.025`；**MASt3R 输入尺寸（MASt3R input size）**可选 `256 px`、`384 px（推荐）`（默认）和 `512 px`；**MASt3R 精度（MASt3R precision）**可选**FP16（推荐）**（需 NVIDIA 显卡，否则回退为 `FP32`）和 `FP32`。

**AOI 映射默认值（AOI mapping defaults）**包含四项参数：**帧采样覆盖率（Frame sampling coverage）**默认为**慢（25%）（Slow (25%)）**，另可选**中（50%）**与**快（100%）**；**每帧空间候选数（Spatial shortlist candidates per frame）**控制 DINOv2 / 掩膜候选数量（界面范围 `1–20`，默认 `4`）；**最低匹配分（0.00 – 1.00）（Minimum matched score）**默认 `0.60`，低于该分数的注视点会标记为待人工复核；**最低匹配分差（0.00 – 1.00）（Minimum matched margin）**默认 `0.06`，要求第一与第二候选 AOI 分差达到该阈值以避免歧义。

### GPU 与硬件环境探测

**GPU 与硬件（GPU & hardware）**栏目自动探测并展示本机 CPU、**系统内存（总量 / 可用）**、GPU 型号与驱动版本、**显存（总量 / 可用）**、**PyTorch 运行时**、**CUDA 运行时**与 **FFmpeg** 状态。右上角徽章直接标注当前处于**CUDA 可用（CUDA available）**还是**CPU 模式（CPU mode）**，并按显存容量划分硬件档位（12000 MiB 及以上为**高显存档**，6000 MiB 及以上为**标准档**，其余可用 CUDA 卡为**紧凑档**）。

硬件更新或安装驱动后可点击**重新探测（Refresh probe）**刷新快照。软件内部还支持在配置层指定可选的显存规划预算（`vram_budget_mib`，至少 128 MiB，默认为自动）；本地对话模型的显存上限滑块则单独位于**AI 助手**页面。需要提交故障信息或查阅合规文档时，可切换至**反馈（Feedback）**打开日志目录（含 `app.log`、`error.log`、`pipeline.log`）并访问问卷链接，或在**关于（About）**查看核心引擎版本、模型清单、引用格式（APA / BibTeX）及 `PolyForm Noncommercial 1.0.0` 开源许可声明。

### 模型权重与开源依赖下载管理

**模型权重（Model checkpoints）**页面管理视频同步、目标跟踪与 AOI 分割所需的全部权重及开源运行库。顶部提供**扫描文件夹…（Scan folder…）**、**清除关联（Clear links）**、**检查网络（Check network）**、**批量下载（Batch download）**与**下载保存目录（Download folder）**配置（通过**更改目录…（Change…）**切换，并标注当前为自定义目录、安装目录、用户回退目录或源码目录）。

权重列表列出 **AOI Mapping V3 DINOv2 ViT-B/14**（`330.3 MB`，Apache-2.0）、**SAM2.1 Hiera Tiny**（`148.8 MB`，Apache-2.0）、**YOLO26n-seg**（`6.4 MB`，AGPL-3.0）、**BDD100K YOLO26s Detection**（`19.4 MB`，AGPL-3.0 / BDD100K 非商用）、**LightGlue SuperPoint matcher / extractor**、**Cutie base / small**、**MASt3R ViT-Large**（`2627.3 MB`，CC BY-NC-SA 4.0）、**CoTracker3**（`97.2 MB`，CC BY-NC 4.0）以及可选占位项 **XMem**（未集成推理源码，禁用一键下载）。已下载或通过**关联…（Link…）**手工指定的 `.pt` / `.pth` / `.onnx` / `.safetensors` 文件均会执行 SHA-256 校验。下方**外部开源依赖库（Third-party open-source libraries）**包含 SAM 2、DINOv2、LightGlue、Cutie、MASt3R、CoTracker3、Ultralytics YOLO、FFmpeg 7.1.1 及 **PyTorch**：软件会根据显卡探测结果推荐 CUDA 或 CPU 构建（驱动过旧时提示**获取驱动（Get driver）**或**使用 CPU 版（Use CPU build）**），PyTorch 安装后需重启 HMET 生效。所有下载均先经两步**批量下载对话框**核对保存路径、可用磁盘空间及非商用/禁止再分发等许可条款后才进入后台队列。

## AI 助手总开关与本地模型运行时

**设置 > AI 助手（Settings > AI assistant）**用于配置本地大语言模型、语义检索模型与外部 MCP 连接。所有本地模型推理均在用户本机执行，不会将项目数据或对话内容上传至外部服务器；仅下载或选择模型不会自动启动服务，只有点击**启动（Start）**或发起提问按需加载时才会运行模型进程。

### AI 辅助总开关与模型加载设置

卡片顶部的**AI 辅助（AI assist）**是全局总开关，**默认处于关闭状态**。关闭时，顶栏不会显示 AI 对话框，自定义设备导入中的 AI 辅助与文档检索也不会激活，程序不会创建本地模型管理器或注册 GPU 占让钩子，但已保存的设置、已下载的模型和自定义设备规则均会保留。若在对话模型或检索模型运行期间关闭总开关，系统会弹出**关闭 AI 辅助？（Turn off AI assist?）**确认框。

在**使用的模型（Model in use）**卡片中，可配置四项参数：**对话模型（Chat model）**默认为**自动（Automatic）**（优先选用推荐且已下载的本地模型，目录包含 Granite 4.2 3B、Gemma 4 E2B、Nemotron 3.5 Bolt E4B、Gemma 4 E4B 与 Qwen3.5 4B）；**同时加载检索模型（Also load the search model）**默认开启，加载 `EmbeddingGemma 2`（0.3B Q8_0）以启用文档语义检索，未下载或启动失败时自动回退到关键词检索；**上下文长度（Context size）**支持 `2048`（2K）、`4096`（4K）、`8192`（8K，默认）、`16384`（16K）与 `32768`（32K）tokens，值越大占用的显存越多、可放入显卡的模型层数越少；**显存上限（Graphics memory limit）**以 `256 MiB` 为步长在 `0`（**仅用处理器（Processor only）**）至显卡总显存的 30% 之间调节，默认保存值为 `3072 MiB`（`3.0 GB`）。点击**启动（Start）**会加载所选模型并保持常驻直到点击**停止（Stop）**（非手动常驻时的默认空闲超时为 600 秒）。

### 模型下载、测速测试与显存自动让路

**本地模型（Local models）**卡片根据本机显卡、显存与内存探测结果给出硬件档位建议（**轻量（Light）**、**标准（Standard）**、**进阶（Advanced）**，当本机内存低于 12 GB 时提示**不推荐（Not recommended）**）。**下载来源（Download source）**支持**自动（Automatic）**、**Hugging Face** 和**ModelScope**，在自动模式下若检测到 Hugging Face 不可达而 ModelScope 可访问，则优先从 ModelScope 下载。使用本地模型前，需先完成一次 **llama.cpp 运行时（llama.cpp runtime）**（Vulkan 或 CPU 版本）的下载。

每个已下载的对话模型行右侧提供**测试（Test）**按钮，点击后会按当前显存上限加载模型并发送一条简短测试问题，返回显卡承载层数（`n / total`）、实测或估算显存占用（MiB）、生成速度（`tokens/s`）及加载时间（秒），测试完成后自动卸载模型。对话或检索模型在后台运行期间，一旦核心引擎发起显卡计算任务（例如视频同步或 AOI 映射/追踪），系统注册的 GPU 占让钩子会自动停止占用显存的 `llama-server` 进程（`n_gpu_layers > 0`），并在状态行提示“**为了把显卡让给其他任务，模型已停止。该任务结束后可以再次启动。**”（仅在处理器上运行的纯 CPU 模型不受影响），避免与计算管线争抢显存。

## 顶栏问问 HMET 对话能力与安全边界

打开**AI 辅助（AI assist）**后，顶栏右侧的普通搜索框会替换为**问问 HMET（Ask HMET）**输入框（快捷键 `Ctrl K` 聚焦）。输入问题并按 `Enter` 会展开局部浮层气泡（**HMET 助手 · 本地（HMET assistant · local）**），支持流式输出、**新对话（New chat）**与**停止（Stop）**。气泡根据问题类型调用对应能力，但所有行为严格受限于安全边界。

第一项能力是**软件文档与眼动概念问答**：系统从内置中英文知识库（`software/`、`faq/`、`eye_tracking/`）检索相关段落，优先匹配提问语言并结合当前所在页面加权，在回答末尾附带可展开的**参考资料（N）（Sources (N)）**引文及摘录；若此时未在设置中启动本地对话模型，气泡仍会列出匹配的文档段落供直接查阅。第二项能力是**只读项目数据查询**：系统按问题关键词调用只读工具（`project_info`、`recordings_list`、`recording_detail`、`events_summary`、`epochs_list`、`aoi_list`、`statistics_datasets_list`、`statistics_table`），直接读取当前打开项目的录制数量、事件统计或结果表，不捏造未测数值。第三项能力是**受控动作建议**：助手仅支持两类动作——`navigate_page`（**打开页面：{page}**，不改动项目数据，触发后立即跳转）与 `run_event_detection`（按事件检测页当前参数对全部或已勾选录制运行事件检测），其中计算类动作不会自动执行，必须由用户在回复卡片上点击**运行（Run）**确认（或点击**取消（Cancel）**放弃）；系统不提供任何修改项目配置、写文件或删除数据的动作。

## 外部 AI 工具本地 MCP 连接

在**设置 > AI 助手 > 外部连接（Settings > AI assistant > External connection）**中，可以开启**允许外部 AI 工具连接（Allow outside AI tools）**开关，让本机运行的 Claude Code、Codex 或其他支持 Streamable HTTP MCP 协议的客户端在 HMET Analyzer 运行期间访问当前打开的项目。该开关仅在上方**AI 辅助（AI assist）**处于开启状态时可用，默认关闭。

外部 MCP 服务在安全性与权限上采用严格限制：服务仅监听本机回环地址 `http://127.0.0.1:<port>/mcp`，拒绝非本机 `Host` / `Origin` 请求及超过 1 MiB 的请求体；服务以 `max_risk="read"` 模式运行，外部工具只能调用只读查询工具与文档检索（`docs_search`），无法修改项目数据或触发任何分析计算任务。服务默认使用端口 `47615`（可在 `1024 – 65535` 范围内自定义；若端口被其他程序占用会自动切换至空闲端口并提示用户重新复制配置），所有请求均需携带 `Authorization: Bearer <key>` 访问密钥。访问密钥在首次开启时自动生成并持久化保存，点击**重新生成（New key）**可立即作废旧密钥并重置已连接客户端。面板提供 **Claude Code**、**Codex** 与 **JSON（其他工具）（JSON (other tools)）**一键配置复制按钮（提示包含访问密钥勿分享给他人），并在底部**已连接的工具（Connected tools）**列表中实时显示已接入客户端的名称、版本号、最近调用时间及累计调用次数。
