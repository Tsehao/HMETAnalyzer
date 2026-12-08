# Runtime, AI Assistant, and MCP Connection FAQ

## Downloads, PyTorch & Runtime

This section covers model and dependency download failures in `Settings > Model checkpoints (设置 > 模型权重)` and `Settings > AI assistant (设置 > AI 助手)`, PyTorch GPU activation and NVIDIA driver checks after installation, video decoding glitches between hardware and software modes, and hardware-tier performance warnings during AOI mapping and video sync.

### Model or dependency download failed (network, server refused, checksum mismatch, disk space, or unwritable folder)

Where: Clicking `Download (下载)` or `Batch download (批量下载)` in `Settings > Model checkpoints (设置 > 模型权重)` or `Settings > AI assistant (设置 > AI assistant)` marks queued items `Failed (失败)` or shows `Download failed (下载失败)` and `Check network (检查网络)` advice.

Cause: HMET downloads only over HTTPS from an allowlisted set of first-party hosts (GitHub, PyTorch, Meta, NAVER, Hugging Face, ModelScope). Failures stem from unreachable external hosts (`outside_blocked`, `host_unreachable`), corporate proxy TLS inspection (`proxy_inspection`, `certificate_error`), an incorrect system clock (`clock_wrong`), upstream rate limits or HTTP refusals (`rate_limited`, `http_error`), file size or SHA-256 verification failures (`size_mismatch`, `hash_mismatch`), insufficient free disk space (`disk_full`, preflight checks roughly `1.25×` required size), or a read-only destination folder (`permission_error`).

How to fix:
1. Click `Check network (检查网络)` to inspect per-host reachability. Turn on automatic time sync in Windows Settings if the clock is wrong, ask IT to install proxy root certificates if TLS inspection blocks HTTPS (HMET never disables certificate checks), or switch `Download source (下载来源)` to `ModelScope` for local LLMs.
2. If disk space is low or the install directory is read-only, click `Change… (更改目录…)` next to `Download folder (下载保存目录)` and select a writable drive with enough free space.
3. For repeated checksum errors or offline machines, download the official files on another computer and use `Scan folder… (扫描文件夹…)` or `Link… (关联…)` to verify SHA-256 and link them locally.

Related pages: Settings > Model checkpoints (设置 > 模型权重), Settings > AI assistant (设置 > AI assistant)

### PyTorch installed but GPU is still unavailable (restart needed or driver issue)

Where: After downloading PyTorch in `Settings > Model checkpoints (设置 > 模型权重)`, the row shows `Restart needed (需要重启)` with `"Restart HMET to use the new PyTorch."` (`重启 HMET 后即可使用新的 PyTorch。`), or `Third-party open-source libraries (外部开源依赖库)` shows `Driver needed (需要驱动)` / `CPU build (CPU 版)` while `GPU & hardware (GPU 与硬件)` still reports `CPU mode (CPU 模式)`.

Cause: A running Python process cannot reload deep-learning runtime libraries in place, so a newly downloaded PyTorch build only takes effect after restarting HMET Analyzer. In addition, missing or outdated NVIDIA drivers (`driver_missing`, `driver_outdated`) or a previously installed `+cpu` build keep the app on CPU fallback even when an NVIDIA GPU is present.

How to fix:
1. Close HMET Analyzer completely and reopen it after the PyTorch download finishes, then open `Settings > GPU & hardware (设置 > GPU & hardware)` and click `Refresh probe (重新探测)` to confirm both PyTorch and CUDA runtime are active.
2. If a driver warning appears, click `Get driver (获取驱动)` to install or update your NVIDIA driver, then click `Check again (重新检测)`.
3. If the row reports `CPU build (CPU 版)` on a CUDA-capable computer, click `Switch to GPU build (更换为 GPU 版)` to download the CUDA build and restart HMET again.

Related pages: Settings > Model checkpoints (设置 > Model checkpoints), Settings > GPU & hardware (设置 > GPU & hardware)

### Slow analysis or video playback glitches (hardware vs software decode and hardware profile warning)

Where: Video playback shows green artifacts, tearing, or stutters; or starting Frame AOI or clicking `Run mapping (运行映射)` on `AOI Define (AOI 定义)` opens `Performance notice (性能提示)` warning `"Current hardware does not meet the requirements; running will be very slow"` while the badge displays `V3 pipeline · CPU (Slow) (V3 管线 · CPU（较慢）)` or `V3 pipeline · Low VRAM (V3 管线 · 低显存)`.

Cause: Certain GPU drivers or video codecs misbehave under hardware-accelerated decoding. Separately, when no CUDA GPU is available or VRAM, system RAM, or logical CPU cores fall below full-tier thresholds, the hardware profile classifies the computer as `limited` or `low`, making SAM2/DINOv2 frame-by-frame pipelines much slower.

How to fix:
1. For playback glitches or decode errors, open `Settings > Video decoding & External camera (设置 > 视频解码与外部摄像机)`, change `Video decoding preference (视频解码偏好)` from `Auto (hardware first) (自动（优先硬件）)` to `Software fallback (软件解码)`, click `Save changes (保存修改)`, and reload the recording.
2. Check `Settings > GPU & hardware (设置 > GPU & hardware)` to confirm FFmpeg and CUDA status and verify you are not running a CPU-only PyTorch build on a GPU machine.
3. On `AOI Define (AOI 定义)`, click `Use YOLO (改用 YOLO)` in the slow-run dialog when available, or lower `Frame coverage (帧覆盖率)` to `25%` to evaluate fewer frames.

Related pages: Settings > Video decoding & External camera (设置 > Video decoding & External camera), Settings > GPU & hardware (设置 > GPU & hardware), AOI Define (AOI 定义)

## Local AI Assistant

This section covers enabling the top-bar AI box (`Ask HMET / 问问 HMET`), resolving the document-only fallback when no chat model is running, diagnosing `llama-server` startup failures, understanding automatic unloading during GPU analysis (`paused_for_gpu`), troubleshooting keyword-only search fallback, and handling response length truncation.

### AI box is missing in the top bar (AI assist is off by default in Settings)

Where: The `Ask HMET (问问 HMET)` input box does not appear on the right side of the top navigation bar, and custom-device AI import assistance is unavailable.

Cause: By default, the `AI assist (AI 辅助)` master switch in `Settings > AI assistant (设置 > AI assistant)` is turned off. While it is off, HMET constructs no local model manager, no documentation search index, and no top-bar AI box.

How to fix:
1. Open `Settings (设置)` from the bottom of the left sidebar and select `AI assistant (AI 助手)`.
2. Toggle on `AI assist (AI 辅助)` at the top of the section; the change takes effect immediately without restarting.
3. Check the top bar for the `Ask HMET (问问 HMET)` box; turning the switch off later clears the chat and stops running models while keeping downloaded files and saved settings intact.

Related pages: Settings > AI assistant (设置 > AI assistant)

### Top bar or reply says "Local model not started: replies list matching documents only"

Where: Submitting a question in `Ask HMET (问问 HMET)` shows `"Local model not started: replies list matching documents only"` (`本地模型未启动：只列出相关文档`) and replies with `"The local model is not started, so there is no written answer yet. Matching passages from the software documents are listed below."` (or reports that no matching passage was found).

Cause: Turning on `AI assist (AI 辅助)` enables documentation search, but no local chat model (`llama-server`) is loaded yet. Without a running chat model, the assistant cannot synthesize prose answers and falls back to listing matching documentation passages.

How to fix:
1. Open `Settings > AI assistant (设置 > AI assistant)` and check under `Local models (本地模型)` that both `llama.cpp runtime (llama.cpp 运行时)` and at least one `Chat model (对话模型)` show `Downloaded (已下载)`.
2. Select `Automatic` or a downloaded chat model under `Model in use (使用的模型)` and click `Start (启动)` until the status badge turns `Ready (已就绪)`.
3. If your computer has less than 12 GB RAM or no usable GPU, review the hardware recommendation banner first and adjust the VRAM cap or model choice before starting.

Related pages: Settings > AI assistant (设置 > AI assistant)

### llama-server failed to start (exe_missing, model_missing, over_cap VRAM cap, or timeout)

Where: Clicking `Test (测试)` or `Start (启动)` in `Settings > AI assistant (设置 > AI assistant)` fails with `The model did not start (模型没有启动)` for reasons `exe_missing`, `model_missing`, `over_cap`, `timeout`, `exited`, or `port_unavailable`.

Cause: `exe_missing` means the `llama.cpp` runtime binary is missing; `model_missing` means the `.gguf` file is absent or incomplete. `over_cap` means measured VRAM exceeded `1.05×` of the effective `Graphics memory limit (显存上限)` (capped at 30% of total VRAM in `256 MiB` steps, `3072 MiB` default) even after reducing GPU layers. `timeout` means `llama-server` did not return HTTP `200` on `/health` within `180 s`.

How to fix:
1. For `exe_missing` (`"Download the runtime first."`) or `model_missing` (`"The model file is missing. Download it again."`), download the runtime or model file again under `Local models (本地模型)`.
2. For `over_cap`, lower `Context size (上下文长度)` (for example from `8K` to `4K`), lower `Graphics memory limit (显存上限)` to offload fewer layers or run on the processor (`0 MiB`), or choose a smaller chat model.
3. For `timeout`, `exited`, or `port_unavailable`, close memory-heavy programs and inspect `llama-chat.log` via `Settings > Feedback > Open Log Folder (设置 > 反馈 > 打开日志文件夹)`.

Related pages: Settings > AI assistant (设置 > AI assistant), Settings > Feedback (设置 > 反馈)

### Local model paused or stopped during GPU computation (paused_for_gpu)

Where: After starting the local AI model and then running video sync, AOI mapping, or object tracking, `Settings > AI assistant (设置 > AI assistant)` shows `Stopped (已停止)` with `"Stopped to free the graphics card for another task. Start it again when that task ends."` (`为了把显卡让给其他任务，模型已停止。该任务结束后可以再次启动。`, internal `paused_for_gpu` state).

Cause: When Core begins a GPU-accelerated analysis task (sync, AOI mapping, tracking), the GPU workload hook notifies `LocalModelManager` to stop any chat or embedding `llama-server` holding GPU layers so analysis pipelines have full VRAM. Servers running purely on CPU (`0` GPU layers) are left running.

How to fix:
1. Wait until the active GPU computation finishes in `Run Monitor (运行监控)` or on the analysis page.
2. Return to `Settings > AI assistant (设置 > AI assistant)` and click `Start (启动)` to reload the chat and search models.
3. If you want the assistant to remain loaded during GPU analysis, set `Graphics memory limit (显存上限)` to `0` so models run on the processor only.

Related pages: Settings > AI assistant (设置 > AI assistant), Run Monitor (运行监控)

### Sources show "keyword search" instead of hybrid vector search

Where: Expanding `Sources (%1) (参考资料（%1）)` under an assistant reply displays `keyword search (关键词检索)`, or starting the model in `Settings > AI assistant (设置 > AI assistant)` notes `"The search model did not start; documentation search uses keywords only."` (`检索模型没有启动，文档检索只按关键词匹配。`).

Cause: Hybrid vector search requires the `EmbeddingGemma 2` (`embeddinggemma2_q8_0`) search model and a vectorized knowledge index. If `EmbeddingGemma 2` is not downloaded, `Also load the search model (同时加载检索模型)` is unchecked, the embedding server failed to start or was stopped by `paused_for_gpu`, or query embedding fails while the index is rebuilding, `KnowledgeService` falls back to keyword-only search.

How to fix:
1. In `Settings > AI assistant (设置 > AI assistant)`, verify that `EmbeddingGemma 2` under `Local models (本地模型)` is `Downloaded (已下载)` and that `Also load the search model (同时加载检索模型)` is ticked.
2. If VRAM is tight after loading the chat model, lower `Context size (上下文长度)` or restart the assistant via `Stop (停止)` and `Start (启动)` so the embedding server can plan within remaining budget (or fall back to CPU).
3. Ask another question once the embedding server is running so any stale index is rebuilt with vectors.

Related pages: Settings > AI assistant (设置 > AI assistant)

### Answer cut off at length limit or says the topic is not in software documents

Where: A reply ends with `"(The answer reached the length limit and was cut off. Ask a narrower question for the rest.)"` (`（回答达到长度上限，后面的内容被截掉了。剩下的部分可以换个更具体的问题再问。）`), or states that the software documents or project data do not cover the question.

Cause: Reply length is bounded per turn by `Context size (上下文长度)` (`1500 tokens` at `8K` / `8192 tokens`, `900 tokens` below `8K`); if generation hits `length`, HMET attempts one automatic continuation when context budget permits, and truncates with the notice if still incomplete. System prompt rules also prohibit inventing undocumented settings or missing project values, instructing the assistant to name what is missing and point to a page.

How to fix:
1. For truncated answers, ask a narrower follow-up question focused on a single step, error code, or metric.
2. If `Context size (上下文长度)` is below `8K` and hardware allows, set it to `8K` in `Settings > AI assistant (设置 > AI assistant)` and restart the model; the reply budget grows from `900` to `1500 tokens`. `16K` or `32K` does not make a single reply any longer.
3. If the assistant reports missing project data or undocumented behavior, confirm a project is open and inspect the suggested page directly.

Related pages: Settings > AI assistant (设置 > AI assistant)

## External MCP Connection

This section covers enabling and troubleshooting `Settings > AI assistant > External connection (设置 > AI 助手 > 外部连接)` so local MCP clients such as Claude Code and Codex can read the currently open project. By design, the MCP server binds strictly to `127.0.0.1`, requires bearer authentication, exposes read-only tools, and depends on the `AI assist (AI 辅助)` switch above it.

### External connection disabled or shows "Turn on AI assist above to allow outside tools."

Where: In `Settings > AI assistant (设置 > AI assistant)` under `External connection (外部连接)`, the status shows `Off (未开启)` with `"Turn on AI assist above to allow outside tools."` (`先打开上方的 AI 辅助，才能允许外部工具连接。`), or copying a config displays `"Switch the connection on first."` (`请先打开连接。`).

Cause: The external MCP server obtains its read-only tool registry and documentation search service from `AiAssistGate`. When `AI assist (AI 辅助)` is off, external connections cannot start and no client configuration is generated.

How to fix:
1. Switch on `AI assist (AI 辅助)` at the top of `Settings > AI assistant (设置 > AI assistant)`.
2. Toggle on `Allow outside AI tools (允许外部 AI 工具连接)` in the `External connection (外部连接)` card until the status badge turns `On (已开启)`.
3. Once running, click `Claude Code`, `Codex`, or `JSON (other tools) (JSON（其他工具）)` to copy the endpoint URL and bearer key configuration.

Related pages: Settings > AI assistant (设置 > AI assistant)

### MCP port in use or invalid (1024–65535), auth failed after key reset, or remote connection refused

Where: Changing the port displays `"Enter a port number from 1024 to 65535."` (`请输入 1024 到 65535 之间的端口号。`); enabling fails with `Failed (失败)` (`"The connection could not start. Try another port."`) or reports the port moved because it was in use; external tools fail with HTTP `401` (`Missing or wrong access key.`) or HTTP `403` (`Only this computer may connect.`).

Cause: Custom MCP ports must be integers in the range `1024–65535`. If a saved port is occupied by another program, HMET moves to a free port or fails to bind (`start_failed`). Clicking `New key (重新生成)` immediately invalidates the previous `Authorization: Bearer <key>` credential, causing existing clients to receive HTTP `401`. By design, `McpHttpServer` binds strictly to `127.0.0.1` on `/mcp`, rejects non-local `Host` or `Origin` headers with HTTP `403`, and exposes read-only tools only (`max_risk="read"`).

How to fix:
1. Enter an unused port between `1024` and `65535`; if HMET reports that the port moved automatically, re-copy the configuration for any client configured with the old port.
2. Whenever you click `New key (重新生成)`, copy the updated configuration (keep the access key private) into Claude Code, Codex, or your JSON client and reconnect.
3. Run MCP clients on the same computer targeting `http://127.0.0.1:<port>/mcp`; write operations and analysis runs are intentionally blocked over MCP and must be triggered inside the HMET Analyzer UI.

Related pages: Settings > AI assistant (设置 > AI assistant)
