# 运行依赖与资源来源

本仓库只包含 HMET Analyzer 自己的源码和文档。第三方源码、模型权重和 ffmpeg 都不随仓库提供，按下表获取。

| 内容 | 位置 | 如何获得 |
| --- | --- | --- |
| 桌面程序与分析引擎 | `src/hmet_analyzer`、`src/headgaze_v01` | 随仓库提供 |
| SAM 2、DINOv2、LightGlue、Cutie 源码 | `assets/third_party/` | 运行 `python software/scripts/fetch_third_party.py` |
| MASt3R、DUSt3R、CroCo、CoTracker 源码 | `materials/sync_mapping/` | 同上 |
| 模型权重 | `assets/checkpoints/`、`materials/sync_mapping/` | 从上游下载，在应用“设置 → 模型与权重”中扫描关联；清单见两份 `MODEL_ASSETS_MANIFEST.json` |
| YOLO 推理库 | Python 环境中的 `ultralytics` | `pip install -r requirements-aoi-env.txt` |
| 视频工具 | `bin/ffmpeg.exe`、`bin/ffprobe.exe` | 自行从 ffmpeg.org 下载 |
| 离线地图 | `basemaps/*.mbtiles` | 在本机生成，见 [basemaps/README.md](basemaps/README.md) |
| 可选 Rust 原生内核 `hmet_native` | `native/hmet_native/`（编译为 `hmet_native*.pyd`） | 可选，见第 5 节；未安装时使用 Python 实现 |

每个第三方目录里的 `README.md` 写明了上游地址、所用版本和许可证。许可证汇总见 [THIRD_PARTY_NOTICES.md](../docs/THIRD_PARTY_NOTICES.md)。

## 功能与依赖关系

| 功能 | 依赖 |
| --- | --- |
| 源码启动 | `run_hmet` → `dev_env` → `scripts/app/run_app` → `hmet_analyzer.app.main` |
| 视频同步 | MASt3R → DUSt3R → CroCo，另用 CoTracker；PyTorch、einops、roma、huggingface-hub；可选的 curope CUDA 扩展与本机 PyTorch/CUDA 版本绑定 |
| Frame AOI | SAM 2 → PyTorch / torchvision、Hydra、iopath |
| Photo AOI | DINOv2、LightGlue → PyTorch、kornia |
| YOLO 语义 AOI | 权重 → ultralytics → PyTorch |
| 视频目标跟踪（可选） | Cutie → PyTorch、OmegaConf |

上游的训练、Notebook 和演示程序依赖不会混入桌面推理环境。

## 5. 可选原生内核 `hmet_native`（Rust）

`hmet_native`（`software/native/hmet_native/`）提供事件检测、预处理和 AOI 掩码的数值内核。它不是运行依赖：未安装或加载失败时，程序自动使用 NumPy 实现，结果与 Rust 版本一致（由等价测试校验），只是速度较慢。

### 构建期工具链（仅开发机或打包机需要）

| 工具 | 版本 | 说明 |
| --- | --- | --- |
| Rust 工具链 | stable，`x86_64-pc-windows-msvc` | 通过 rustup 安装（https://rustup.rs） |
| Visual Studio 2022 生成工具 | “使用 C++ 的桌面开发”工作负载，含 Windows 10/11 SDK | 提供 MSVC 链接器与 C 运行库，Rust MSVC 目标必需 |
| maturin | 1.x（`pyproject.toml` 要求 `>=1.7,<2`） | 在分析环境中执行 `pip install maturin` |

- 开发安装：在 `software\native\hmet_native` 下执行 `python -m maturin develop --release`。
- 打包时构建并安装：在 `software` 下执行 `python scripts\packaging\build_windows_exe.py --build-native`。缺少 cargo 或 maturin 时脚本会给出明确提示并停止。

### 运行期

- 发布的 wheel 为 `cp311-abi3-win_amd64`，适用于 CPython 3.11 及以上，运行安装包时不需要 Rust、MSVC 或 maturin。
- 打包时，若构建环境中已安装 `hmet_native`，其 `.pyd` 会被收入安装包；否则安装包不含该模块，程序使用 Python 实现。
- 删除安装目录中的 `hmet_native*.pyd`，或设置 `HMET_NATIVE=0`，都会回退到 Python 实现。
