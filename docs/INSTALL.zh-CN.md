[English](INSTALL.md) · **简体中文**

# 安装指南

HMET Analyzer（`v0.1.7-beta`）既可以通过 Windows `.exe` 安装包直接安装，也可以从源码运行。本文说明系统要求、安装包与源码部署步骤、需要自行获取的组件（`ffmpeg`、模型权重、离线地图）、可选 Rust 加速模块以及常见问题排查。

## 1. 运行要求

| 项目 | 要求 |
| --- | --- |
| 操作系统 | Windows 10/11，64 位 |
| Python（源码模式） | 3.11（推荐使用 Conda；使用 `.exe` 安装包无需单独安装 Python） |
| 显卡 | 配备最新驱动的 NVIDIA 显卡（用于视频同步和 AOI 映射）。导入、事件检测、Epoch 标注、数据管理和统计导出不需要 GPU。 |
| 内存与磁盘 | 16 GB 及以上内存（推荐 32 GB）；预留原始视频空间及约 4–6 GB 模型权重空间（使用 `.exe` 安装包时另需约 3 GB 存放 PyTorch）。 |
| 符号链接权限 | 创建项目时会以相对符号链接关联原始视频，请开启 Windows **开发人员模式**（`设置 → 系统 → 开发者选项`），或使用具备创建符号链接权限的账户运行。 |

## 2. 方式 A：使用 Windows 安装包（`.exe`）

1. 从 [GitHub Releases](../../releases) 下载 `HMETAnalyzer-Setup-0.1.7-beta` 安装文件（如有分卷 `setup-*.bin`，请放在与 `setup.exe` 同一目录）。
2. 运行安装向导安装 `HMETAnalyzer.exe`（安装包已内置运行环境以及可选预编译的 `hmet_native` Rust 内核；PyTorch 在下一步下载）。
3. 启动 **HMET Analyzer**，打开 **设置 → 模型权重**，在软件内下载所需模型权重与第三方源码依赖（见第 5 节）。其中包括 PyTorch：显卡和驱动符合要求时，软件会选择 CUDA 13.0 或 CUDA 12.6 版。**不需要另外安装 CUDA Toolkit**，这些版本已经包含 CUDA 运行库，只需要 NVIDIA 显卡驱动（560 或更高版本，RTX 50 系列需要 580 或更高版本）。驱动缺失或版本过低时，软件不会自动下载 CPU 版：请更新驱动后点击 **重新检测**，也可以自行选择 CPU 版。使用 CPU 版时，视频同步和 AOI 映射可能非常慢，或者无法运行。下载 PyTorch 后请重启软件。

## 3. 方式 B：从源码运行

```powershell
git clone https://github.com/Tsehao/HMETAnalyzer.git
cd HMETAnalyzer
conda create -n hmet python=3.11
conda activate hmet
```

**先安装带 CUDA 支持的 PyTorch。** 在 Windows 下直接执行 `pip install torch` 往往会装成 CPU 版本，无法执行视频同步和 AOI 映射。请前往 <https://pytorch.org/get-started/locally/> 选择匹配显卡驱动的命令安装，并执行以下检查：

```powershell
python -c "import torch; print(torch.__version__, torch.cuda.is_available())"
```

输出结果必须为 `True`。

**获取第三方源码。** 仓库只在各个第三方目录保留了 `README.md`（位于 `software/assets/third_party/*` 和 `software/materials/sync_mapping/{mast3r,co-tracker}`）。可以通过下面命令下载固定版本源码，也可以在启动软件后通过 **设置 → 模型权重** 直接在线拉取：

```powershell
python software\scripts\fetch_third_party.py
```

传入组件名称可只下载指定仓库（`sam2`、`dinov2`、`lightglue`、`cutie`、`mast3r`、`co-tracker`），传入 `--force` 可强制重新下载。Cutie 所需的两处本地推理补丁会自动应用（见 `software/assets/third_party/cutie/local-changes.diff`）。

随后在仓库根目录安装 Python 依赖：

```powershell
pip install -r requirements-aoi-env.txt
```

## 4. ffmpeg

HMET 调用 `ffmpeg` 和 `ffprobe` 解码视频与读取媒体信息。由于 Windows 构建版本采用 GPL 许可，仓库和安装包都不随附二进制文件。最简单的方式是在 **设置 → 模型权重 → 外部开源依赖库 → FFmpeg** 点击「下载」，软件会把 gyan.dev 7.1.1 essentials 构建下载到 `software\tools\ffmpeg\`。也可以从 <https://ffmpeg.org/download.html> 下载 Windows 版本后任选其一配置：

- 将 `ffmpeg.exe`、`ffprobe.exe` 及随附 DLL 复制到 `software\bin\` 目录；或
- 把它们所在的目录添加到系统环境变量 `PATH`。

## 5. 模型权重与软件内下载

仓库不提交任何模型权重文件。各权重的大小与 SHA-256 校验值记录在两份清单中：

- `software/assets/MODEL_ASSETS_MANIFEST.json`（AOI 映射与跟踪器）
- `software/materials/sync_mapping/MODEL_ASSETS_MANIFEST.json`（视频同步）

| 权重文件 | 用途 | 官方来源 | 许可摘要 |
| --- | --- | --- | --- |
| `MASt3R_ViTLarge_BaseDecoder_512_catmlpdpt_metric.pth`（2.75 GB） | 视频同步 | [naver/mast3r](https://github.com/naver/mast3r) | CC BY-NC-SA 4.0，仅限非商业 |
| `scaled_offline.pth` | 视频同步（点跟踪） | [facebookresearch/co-tracker](https://github.com/facebookresearch/co-tracker) | CC BY-NC 4.0，仅限非商业 |
| `dinov2_vitb14_pretrain.pth` | AOI 映射（视觉特征） | [facebookresearch/dinov2](https://github.com/facebookresearch/dinov2) | Apache-2.0 |
| `sam2.1_hiera_tiny.pt` | Frame AOI（交互分割） | [facebookresearch/sam2](https://github.com/facebookresearch/sam2) | Apache-2.0 |
| `superpoint_v1.pth` | AOI 映射（关键点提取） | [magicleap/SuperPointPretrainedNetwork](https://github.com/magicleap/SuperPointPretrainedNetwork) | 非商业科研许可，**禁止再分发** |
| `superpoint_lightglue_v0-1_arxiv.pth` | AOI 映射（特征匹配） | [cvg/LightGlue](https://github.com/cvg/LightGlue) | Apache-2.0 |
| `yolo26n-seg.pt` | AOI 映射（实例分割） | [Ultralytics](https://github.com/ultralytics/ultralytics) | AGPL-3.0 |
| `best.pt`（`bdd100k_yolo26s`） | YOLO 语义 AOI（车辆、交通标志等） | [dronefreak/bdd100k-yolo26s](https://huggingface.co/dronefreak/bdd100k-yolo26s) | AGPL-3.0；BDD100K 训练数据限科研与非营利用途 |
| `cutie-base-mega.pth`、`cutie-small-mega.pth` | 可选视频目标跟踪 | [hkchengrex/Cutie](https://github.com/hkchengrex/Cutie) | MIT |

完整许可声明见 [THIRD_PARTY_NOTICES.zh-CN.md](THIRD_PARTY_NOTICES.zh-CN.md)。

**软件内在线下载或离线关联：**

1. 启动 HMET Analyzer，进入 **设置 → 模型权重**。
2. 点击右上角的 **批量下载**，选择需要的项目后点击 **下一步**。查看所选项目的条款、勾选确认后开始下载。软件会逐项下载，可以从右上角的任务按钮查看进度，也可以跳过、停止或重试。只下载一项时，点击该项的 **下载** 即可。模型权重和 PyTorch 会做 SHA-256 校验；FFmpeg 和源码包直接从各自的 GitHub 项目下载，没有单独的校验值。同意记录只保存在本机。
3. 在离线环境，可先手动下载权重放入任意目录，再点击 **扫描文件夹…** 或 **关联…**；软件会在启用前逐一校验文件大小和 SHA-256。

若有部分权重尚未就绪，AOI 页面右上角会显示 **资源不完整** 提示，但已完成校验的其他模式仍可单独运行。

## 6. 可选：Rust 内核（`hmet_native`）与 MASt3R CUDA 扩展

- **Rust 扩展（`hmet_native`）：** 用于 AOI 掩码的 RLE、包围盒和面积，以及 IoU 计算。事件检测和预处理不使用它。打包 `.exe` 时可通过 `build_windows_exe.py --build-native` 一并编入；源码模式未编译时自动走 NumPy 回退路径。构建方法见 [software/native/hmet_native/README.zh-CN.md](../software/native/hmet_native/README.zh-CN.md)。
- **MASt3R `curope` CUDA 扩展：** 如需启用更快的前向路径，可在安装 CUDA Toolkit 与 MSVC 编译工具后从 `software/materials/sync_mapping/mast3r/dust3r/croco/models/curope/setup.py` 本地编译；未编译时自动回退到纯 PyTorch 路径。

## 7. 可选：GPS Epoch 离线地图包

GPS Epoch 页面使用本地 `.mbtiles` 地图包绘制轨迹。把覆盖行车区域的 `.mbtiles` 文件放入 `software/basemaps/`（或根目录 `data/basemaps/`）并重新进入页面即可识别。格式要求与制图脚本说明见 [software/basemaps/README.zh-CN.md](../software/basemaps/README.zh-CN.md)。

## 8. 可选：本地 AI 助手

AI 助手（设置 → AI 助手）用 [llama.cpp](https://github.com/ggml-org/llama.cpp) 在本机运行小型语言模型，不向任何服务器发送内容。它默认关闭，下面的文件只有在你主动下载时才会安装。

- **运行环境：** 在 **设置 → AI 助手 → 本地模型** 中下载 llama.cpp 运行环境（`b13024`，Vulkan 或 CPU 版），保存到 `software/tools/llama.cpp/`。Vulkan 版也能在 AMD 和 Intel 显卡上运行。
- **模型：** 一个对话模型（Granite 4.2 3B、Gemma 4 E2B/E4B、Qwen3.5 4B 或 Nemotron 3.5 Bolt E4B，每个 2.2–6.2 GB），以及可选的 EmbeddingGemma 2（0.3 GB，用于按语义检索文档）。文件按大小和 SHA-256 校验，来自 Hugging Face 或 ModelScope。模型清单、大小和哈希见 `software/assets/LLM_MODEL_CATALOG.json`，许可证见 [THIRD_PARTY_NOTICES.zh-CN.md](THIRD_PARTY_NOTICES.zh-CN.md)。
- **硬件：** 内存 12 GB 及以上。**显存上限**（默认 3 GB）决定多少层模型放到显卡上；设为 0 时只用处理器，可以运行但回答较慢。同步或 AOI 任务需要显存时，占用显卡的模型会自动停止。

使用方法见 [USER_GUIDE.zh-CN.md](USER_GUIDE.zh-CN.md#5-本地-ai-助手可选)。

## 9. 从源码启动

```powershell
conda activate hmet
software\run_hmet.bat
```

执行 `software\run_hmet.bat --check` 可在不弹出窗口的情况下检验模块导入与启动入口；执行 `software\scripts\dev_env.bat sandbox` 可启动独立 UI 沙盒预览界面交互。

## 硬件与显存分档

视频同步和 AOI 映射会根据启动任务时的**空闲**显存自动匹配运行档位：

| 空闲显存 | AOI 映射档位 | 可用功能 |
| --- | --- | --- |
| `< 1.5 GiB` | 不可用 | 禁用视频同步与 AOI 映射 |
| `1.5 – 2.8 GiB` | 低（low） | YOLO 与 DINOv2 运行在 GPU，LightGlue 运行在 CPU，跳过 SAM2；可用 Photo 与 YOLO AOI |
| `2.8 – 3.6 GiB` | 中（medium） | LightGlue 同步运行在 GPU；Photo 与 YOLO AOI 速度更快 |
| `≥ 3.6 GiB` | 中高 / 高（medium+ / high） | 启用 SAM2 GPU 推理；**可用包括 Frame AOI 在内的全部功能** |

有两张或更多照片的 Photo AOI 需要先训练模型。在我们的测试中，用 RTX 3070 Ti 训练 22 张照片约 2.5 分钟，占用约 3.1 GB 显存；训练和映射不能同时进行。没有显卡时的训练时间还没有测过。

开发机配置为 Intel Core i7-12700KF、32 GB 内存、RTX 3070 Ti（8 GB）。长视频建议使用同步页的关键帧模式，全视频逐采样稠密匹配耗时较长。

## 常见问题

- **无法创建项目 / 报错缺少符号链接权限：** 请打开 Windows 开发者选项（`设置 → 系统 → 开发者选项`）中的开发人员模式后重试。
- **不能使用 GPU（`torch.cuda.is_available()` 返回 `False`）：** 可能装的是 CPU 版 PyTorch，也可能是显卡驱动有问题。使用安装包时，请打开 **设置 → 模型权重**，按 PyTorch 一栏的提示更新驱动，或点击 **更换为 GPU 版**，然后重启软件。从源码运行时，请先检查驱动；如果装的是 CPU 版，再按第 3 节安装对应的 CUDA 版本。
- **视频无法播放，并提示 `FFmpeg exited with code 4294967274`：** 旧版 HMET 不兼容 FFmpeg 7.0 或更高版本。请安装最新版 HMET，不需要重新下载 FFmpeg。
- **视频无法播放或读取不到帧：** 检查 `ffmpeg.exe` 和 `ffprobe.exe` 是否已放入 `software\bin\` 或系统 `PATH`。
- **AOI 页面提示“资源不完整”：** 前往 **设置 → 模型权重** 在线补齐缺失资产或重新扫描本地目录。
- **自定义日志路径：** 可通过环境变量 `HMET_LOG_DIR` 指定日志目录，详情见 [docs/architecture/LOGGING.md](architecture/LOGGING.md)。
