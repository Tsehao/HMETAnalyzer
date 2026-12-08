# 运行环境、AI 助手与 MCP 连接常见问题

## 模型下载、PyTorch 与硬件运行

本节说明在 `设置 > 模型权重 (Settings > Model checkpoints)`、`GPU 与硬件 (GPU & hardware)` 及 `视频解码与外部摄像机 (Video decoding & External camera)` 中遇到的下载报错、PyTorch GPU 未生效以及播放卡顿或运行缓慢的排查方法。

### 模型或依赖下载失败（网络拦截、服务器拒绝、校验不通过、磁盘空间不足或目录不可写）

出现位置：在 `设置 > 模型权重 (Settings > Model checkpoints)` 或 `设置 > AI 助手 (Settings > AI assistant)` 点击 `下载 (Download)`、`批量下载 (Batch download)` 后，队列显示 `失败 (Failed)` 或弹出 `下载失败 (Download failed)`、`网络检查 (Check network)` 提示。

原因：下载仅允许访问官方白名单 HTTPS 站点（GitHub、PyTorch、Meta、NAVER、Hugging Face、ModelScope）。常见失败原因包括：外网或特定主机不可达（`outside_blocked`、`host_unreachable`）、公司代理拦截 HTTPS 证书（`proxy_inspection`、`certificate_error`）、系统时间偏差导致 TLS 握手失败（`clock_wrong`）、服务器端限流或拒绝（`rate_limited`、`http_error`）、文件大小或 SHA-256 校验失败（`size_mismatch`、`hash_mismatch`）、目标磁盘剩余空间不足（`disk_full`，下载前预检要求约 `1.25×` 所需空间），以及安装目录只读或无写入权限（`permission_error`）。

处理步骤：
1. 点击 `检查网络 (Check network)` 查看各站点连通性。若提示系统时钟有误，在 Windows 设置开启自动同步时间；若为代理证书问题，请管理员安装代理根证书（HMET 不会关闭证书校验）；下载本地大模型时可将 `下载来源 (Download source)` 切换为 `ModelScope`。
2. 若提示磁盘空间不足或目录不可写，点击 `下载保存目录 (Download folder)` 旁的 `更改目录… (Change…)`，切换至空间充足且有写入权限的目录后重试。
3. 若出现校验失败或外部网站完全无法连接，可在其他联网电脑下载官方文件后放到本地文件夹，再通过 `扫描文件夹… (Scan folder…)` 或单个条目旁的 `关联… (Link…)` 完成离线校验与关联。

相关页面：设置 > 模型权重 (Settings > Model checkpoints)、设置 > AI 助手 (Settings > AI assistant)

### 已安装 PyTorch 但 GPU 仍不可用（提示需要重启或驱动问题）

出现位置：在 `设置 > 模型权重 (Settings > Model checkpoints)` 下载 PyTorch 后，状态显示 `需要重启 (Restart needed)` 并提示 `重启 HMET 后即可使用新的 PyTorch。(Restart HMET to use the new PyTorch.)`；或在 `外部开源依赖库` 中显示 `需要驱动 (Driver needed)`、`CPU 版 (CPU build)`，且 `GPU 与硬件 (GPU & hardware)` 仍显示 `CPU 模式 (CPU mode)`。

原因：Python 进程在运行期间无法热重载已加载的深度学习运行时库，本会话新下载或替换的 PyTorch 必须完整退出并重启 HMET 后才会被导入生效。此外，若本机配备 NVIDIA 显卡但未安装驱动、驱动版本低于 CUDA 要求（`driver_outdated` / `driver_missing`），或此前安装了 `+cpu` 版本的 PyTorch，系统会继续回退到 CPU 模式。

处理步骤：
1. PyTorch 下载完成后，完整关闭 HMET Analyzer 并重新启动软件，然后进入 `设置 > GPU 与硬件 (Settings > GPU & hardware)` 点击 `重新探测 (Refresh probe)`，确认 PyTorch 与 CUDA 运行时均显示可用。
2. 若条目提示驱动缺失或版本过旧，点击 `获取驱动 (Get driver)` 安装或更新 NVIDIA 显卡驱动，完成后点击 `重新检测 (Check again)`。
3. 若提示当前安装了 CPU 版而本机支持 GPU，点击 `更换为 GPU 版 (Switch to GPU build)` 下载 CUDA 版本并再次重启软件。

相关页面：设置 > 模型权重 (Settings > Model checkpoints)、设置 > GPU 与硬件 (Settings > GPU & hardware)

### 分析运行过慢或视频播放卡顿花屏（硬件解码、软件回退与性能档位提示）

出现位置：回放场景视频或外部摄像机视频时出现花屏、绿屏、跳帧卡顿；或在点击 `Frame` 新建 AOI、点击 `运行映射 (Run mapping)` 时弹出 `性能提示 (Performance notice)`，提示 `当前性能配置不满足，运行速度将会很慢`，标题栏标签显示 `V3 管线 · CPU（较慢）(V3 pipeline · CPU (Slow))` 或 `V3 管线 · 低显存 (V3 pipeline · Low VRAM)`。

原因：部分显卡驱动或视频编码格式在使用硬件解码时可能出现兼容问题，导致画面撕裂或解码报错；而在无可用 CUDA 显卡、显卡显存过低或系统内存与 CPU 核数不足的电脑上，硬件画像会判定当前设备处于 `limited` 或 `low` 档位，使用基于 SAM2 与 DINOv2 的全帧管线耗时显著增加。

处理步骤：
1. 若遇到视频播放花屏或解码异常，打开 `设置 > 视频解码与外部摄像机 (Settings > Video decoding & External camera)`，将 `视频解码偏好 (Video decoding preference)` 从 `自动（优先硬件）(Auto (hardware first))` 切换为 `软件解码 (Software fallback)`，点击 `保存修改 (Save changes)` 后重新加载视频。
2. 在 `设置 > GPU 与硬件 (Settings > GPU & hardware)` 核对 FFmpeg 与 CUDA 状态，确保使用独立显卡且未误装 CPU 版 PyTorch。
3. 在 `AOI 定义 (AOI Define)` 遇到性能提示时，可点击提示窗中的 `改用 YOLO (Use YOLO)` 使用语义检测替代逐帧参考匹配，或降低 `帧覆盖率 (Frame coverage)` 至 `25%` 减少计算帧数。

相关页面：设置 > 视频解码与外部摄像机 (Settings > Video decoding & External camera)、设置 > GPU 与硬件 (Settings > GPU & hardware)、AOI 定义 (AOI Define)

## 本地 AI 助手

本节覆盖顶部栏 AI 对话框（`问问 HMET / Ask HMET`）的开关、本地模型（`llama-server`）与检索模型（`EmbeddingGemma 2`）的启动报错、GPU 任务抢占自动暂停，以及检索方式和长度截断说明。

### 顶部栏找不到 AI 对话框（设置中“AI 辅助”默认关闭）

出现位置：软件顶部导航栏右侧没有 `问问 HMET (Ask HMET)` 输入框，且自定义设备导入辅助入口不可见。

原因：软件默认将 `设置 > AI 助手 (Settings > AI assistant)` 中的 `AI 辅助 (AI assist)` 总开关设为关闭。在关闭状态下，软件不会创建本地模型管理器、文档索引服务或顶部栏对话入口，以节省内存与磁盘加载开销。

处理步骤：
1. 点击左侧边栏底部进入 `设置 (Settings)`，选择 `AI 助手 (AI assistant)` 分区。
2. 打开顶部的 `AI 辅助 (AI assist)` 开关；该开关切换后立即生效，无需重启软件。
3. 开启后检查顶部栏，即可看到 `问问 HMET (Ask HMET)` 对话框；关闭时已下载的模型文件与保存的配置会保留在本地。

相关页面：设置 > AI 助手 (Settings > AI assistant)

### 提问提示“本地模型未启动：只列出相关文档”

出现位置：在顶部栏 `问问 HMET (Ask HMET)` 提问后，气泡顶部提示 `本地模型未启动：只列出相关文档 (Local model not started: replies list matching documents only)`，回答正文显示 `本地模型还没有启动，所以暂时没有完整回答。下面列出了软件文档中相关的段落。`（未检索到段落时提示文档里也没有找到相关段落）。

原因：`AI 辅助 (AI assist)` 开启后，文档检索索引已可独立工作，但未启动本地对话模型（`llama-server`）。处于未加载状态时，助手不会调用语言模型生成总结文本，而是直接把检索到的软件文档段落原样列出。

处理步骤：
1. 打开 `设置 > AI 助手 (Settings > AI assistant)`，确认 `llama.cpp 运行时 (llama.cpp runtime)` 以及至少一个 `对话模型 (Chat model)` 的状态均为 `已下载 (Downloaded)`。
2. 在 `使用的模型 (Model in use)` 区域选择自动推荐或已下载的对话模型，点击下方的 `启动 (Start)` 按钮等待状态变为 `已就绪 (Ready)`。
3. 若本机显卡不支持或内存低于 12 GB，先参考页面上方的硬件推荐说明调整模型或显存上限后再启动。

相关页面：设置 > AI 助手 (Settings > AI assistant)

### llama-server 启动失败（exe_missing、model_missing、over_cap 显存超限、timeout）

出现位置：在 `设置 > AI 助手 (Settings > AI assistant)` 点击 `测试 (Test)` 或 `启动 (Start)` 后，状态变为 `失败 (Failed)` 并显示 `模型没有启动 (The model did not start)`，具体原因分别对应 `exe_missing`、`model_missing`、`over_cap`、`timeout`、`exited` 或 `port_unavailable`。

原因：`exe_missing` 表示缺少 `llama.cpp` 运行时可执行文件；`model_missing` 表示所选 `.gguf` 模型文件丢失或大小不完整；`over_cap` 表示实测模型显存占用超过了用户设定的 `显存上限 (Graphics memory limit)`（默认不超过显卡总显存的 `30%`，以 `256 MiB` 为步进，默认上限 `3072 MiB`）的 `1.05` 倍容差，系统在尝试减少 GPU 层数重起后仍超限而中止；`timeout` 表示 `llama-server` 在 `180 s` 启动超时时间内未通过 `/health` 就绪检查。

处理步骤：
1. 若提示 `请先下载运行时`（`exe_missing`）或 `找不到模型文件`（`model_missing`），在 `本地模型 (Local models)` 列表重新下载 `llama.cpp 运行时` 或对应对话模型。
2. 若提示显存超出上限（`over_cap`），调小 `上下文长度 (Context size)`（例如从 `8K` 降至 `4K`），或调低 `显存上限 (Graphics memory limit)` 以将部分或全部层放回处理器运行，或换用更轻量的模型（如 `Granite 4.2 3B` / `Gemma 4 E2B`）。
3. 若报 `timeout`、`exited` 或端口不可用，关闭其他占用大量内存或本地端口的程序，到 `设置 > 反馈 > 打开日志文件夹 (Settings > Feedback > Open Log Folder)` 查看 `llama-chat.log` 后重试。

相关页面：设置 > AI 助手 (Settings > AI assistant)、设置 > 反馈 (Settings > Feedback)

### 运行分析或视频同步后本地模型自动停止（paused_for_gpu）

出现位置：在启动过本地 AI 模型后，去其他页面运行了视频同步、AOI 映射或目标追踪，返回 `设置 > AI 助手 (Settings > AI assistant)` 时看到状态变为 `已停止 (Stopped)`，说明文字显示 `为了把显卡让给其他任务，模型已停止。该任务结束后可以再次启动。(Stopped to free the graphics card for another task. Start it again when that task ends.)`（对应内部标记 `paused_for_gpu`）。

原因：HMET 的本地对话模型与检索模型在加载显卡层时受 GPU 工作负载钩子管理。一旦 Core 启动需要显卡的视觉计算任务（如视频同步、AOI 映射、目标跟踪），`LocalModelManager` 会主动停止占用显存的 `llama-server` 进程（仅在处理器运行的服务器不会被停止），避免与分析任务抢占显存导致 OOM 崩溃。

处理步骤：
1. 等待当前在 `运行监控 (Run Monitor)` 或分析页面中的 GPU 计算任务全部结束。
2. 返回 `设置 > AI 助手 (Settings > AI assistant)`，再次点击 `启动 (Start)` 重新加载对话模型与检索模型即可继续使用。
3. 若需要一边跑轻度分析一边保留助手，可将 `显存上限 (Graphics memory limit)` 设为 `0` 使模型仅在处理器（CPU）上运行。

相关页面：设置 > AI 助手 (Settings > AI assistant)、运行监控 (Run Monitor)

### 参考资料显示“关键词检索”而非向量混合检索

出现位置：在 `问问 HMET (Ask HMET)` 展开 `参考资料（%1）(Sources (%1))` 时，检索方式标签显示为 `关键词检索 (keyword search)`；或在 `设置 > AI 助手 (Settings > AI assistant)` 启动模型后的详情行提示 `检索模型没有启动，文档检索只按关键词匹配。(The search model did not start; documentation search uses keywords only.)`。

原因：混合向量检索依赖嵌入模型 `EmbeddingGemma 2`（`embeddinggemma2_q8_0`）及其生成的向量索引。若未下载 `EmbeddingGemma 2`、关闭了 `同时加载检索模型 (Also load the search model)` 开关、检索模型因残余显存或磁盘故障未成功启动、或因执行 GPU 任务被 `paused_for_gpu` 暂停而未能重建向量索引，系统都会自动回退到纯关键词检索，保证问答不中断。

处理步骤：
1. 打开 `设置 > AI 助手 (Settings > AI assistant)`，确认 `本地模型 (Local models)` 中的 `EmbeddingGemma 2` 已下载，且 `同时加载检索模型 (Also load the search model)` 处于勾选状态。
2. 若对话模型已占用全部可用显存导致检索模型启动失败，适度降低对话模型的 `上下文长度 (Context size)` 或停止后重新点击 `启动 (Start)`（检索模型会在剩余预算内优先规划，预算不足时自动以 CPU 模式运行）。
3. 若此前刚更新过文档或模型，重新启动一次模型并提问，系统会自动补建向量索引并切换回混合检索。

相关页面：设置 > AI 助手 (Settings > AI assistant)

### 回答在长度上限处被截断或提示软件文档未覆盖

出现位置：助手回复末尾附带 `（回答达到长度上限，后面的内容被截掉了。剩下的部分可以换个更具体的问题再问。）`（`(The answer reached the length limit and was cut off. Ask a narrower question for the rest.)`），或回答提示软件文档中未包含该内容、缺少对应项目数据。

原因：本地模型单次回复受限于 `上下文长度 (Context size)` 对应的输出预算（`8K` / `8192 tokens` 上下文下回复预算为 `1500 tokens`，小于 `8K` 时为 `900 tokens`）；当回复触发长度上限（`length`）时，系统会尝试自动续写一次，若仍超限或剩余上下文不足则主动截断并附带提示。另外，系统规则严禁模型编造不存在的参数或项目数值，当知识库文档或项目只读工具未覆盖提问内容时，模型会指明缺失部分及可查看的页面。

处理步骤：
1. 若回答被截断，将问题拆分为更具体的子问题（例如只询问某个页面或某一个报错），或直接在回复后追问未完部分。
2. 若 `上下文长度 (Context size)` 低于 `8K`，在内存与显存允许的前提下，前往 `设置 > AI 助手 (Settings > AI assistant)` 调到 `8K` 后重启模型，回复预算会从 `900` 增至 `1500 tokens`。调到 `16K` 或 `32K` 不会再增加单次回复的长度。
3. 若提示文档未覆盖或缺少项目数据，先确认项目已正确打开，再根据提示前往对应的软件页面核对实际参数。

相关页面：设置 > AI 助手 (Settings > AI assistant)

## 外部 MCP 连接

本节说明通过 `设置 > AI 助手 > 外部连接 (Settings > AI assistant > External connection)` 让本机 Claude Code、Codex 或其他 MCP 客户端读取当前打开项目时的常见配置与连接报错。外部 MCP 服务仅监听本机回环地址 `127.0.0.1` 并仅提供只读项目查询与文档检索工具，开启前需要先启用页面顶部的 `AI 辅助 (AI assist)` 总开关。

### 外部连接开关灰色或提示“先打开上方的 AI 辅助，才能允许外部工具连接”

出现位置：在 `设置 > AI 助手 (Settings > AI assistant)` 的 `外部连接 (External connection)` 卡片中，状态显示 `未开启 (Off)`，提示 `先打开上方的 AI 辅助，才能允许外部工具连接。(Turn on AI assist above to allow outside tools.)`，或者复制配置时提示 `请先打开连接。(Switch the connection on first.)`。

原因：外部 MCP 服务依赖 AI 辅助总开关所创建的只读工具注册表与文档检索服务（`AiAssistGate`）。当 `AI 辅助 (AI assist)` 关闭时，外部 MCP 服务禁止启动，访问配置也无法生成。

处理步骤：
1. 先在同一页面顶部打开 `AI 辅助 (AI assist)` 总开关。
2. 再打开 `外部连接 (External connection)` 卡片中的 `允许外部 AI 工具连接 (Allow outside AI tools)` 开关，确认状态标签变为 `已开启 (On)`。
3. 在状态开启并显示本机地址与端口后，点击 `Claude Code`、`Codex` 或 `JSON（其他工具）(JSON (other tools))` 复制配置到外部工具。

相关页面：设置 > AI 助手 (Settings > AI assistant)

### MCP 端口被占用、范围无效（1024–65535）、密钥失效或远程连接被拒绝

出现位置：修改端口时提示 `请输入 1024 到 65535 之间的端口号。(Enter a port number from 1024 to 65535.)`；开启时状态显示 `失败 (Failed)` 并提示 `连接服务没有启动成功，请换一个端口再试` 或提示端口已被占用并自动改用新端口；外部客户端连接收到 HTTP `401`（访问密钥无效）或 `403`（仅本机可连接）。

原因：外部 MCP 端口必须为 `1024–65535` 之间的整数；若原端口被其他程序占用，HMET 会尝试更换端口并提示重新复制配置，若绑定失败则报 `start_failed`。点击 `重新生成 (New key)` 后，原有访问密钥立即失效，旧配置会返回 HTTP `401` 错误（`Missing or wrong access key.`）。出于安全设计，MCP HTTP 服务仅监听本机回环地址 `127.0.0.1`（端点 `/mcp`），拒绝非本机 `Host` 或 `Origin` 请求（HTTP `403`），且仅开放只读工具（`max_risk="read"`），不允许远程访问或修改项目。

处理步骤：
1. 在 `端口 (Port)` 输入框填写 `1024` 到 `65535` 之间未被占用的端口号；若提示端口已自动切换，重新点击复制按钮更新外部工具配置。
2. 点击过 `重新生成 (New key)` 后，必须重新复制配置（内含 `Authorization: Bearer <key>` 密钥，注意不要分享给他人）并覆盖外部 MCP 工具中的旧配置，再重启或重连客户端。
3. 确保外部 MCP 工具运行在同一台电脑上且通过 `http://127.0.0.1:<port>/mcp` 访问；如需让外部工具修改或运行分析任务，无法通过 MCP 执行，请在 HMET 界面内手动操作。

相关页面：设置 > AI 助手 (Settings > AI assistant)
