[English](THIRD_PARTY_NOTICES.md) · **简体中文**

# 第三方组件声明

本项目自有代码以 [PolyForm Noncommercial 1.0.0](../LICENSE) 发布，仅限非商业用途。软件运行依赖下列第三方源码、模型权重和工具，它们保留各自的许可。其中多项限制商业使用，部分要求署名，个别禁止再分发。使用、修改或再分发前，请阅读各组件的许可文本。

- **源码**：第三方源码不随本仓库提供。各目录下仅有一份 `README.md`，写明上游项目、所用版本与许可；使用者可通过 `software/scripts/fetch_third_party.py` 或在软件内 **设置 → 模型权重** 直接从上游下载固定版本，许可与声明文件（LICENSE、NOTICE 等）随下载的源码一并获得，位置见第 4 节。
- **模型权重**：因许可条款或文件体积，所有权重均不随本仓库提供。请在软件内 **设置 → 模型权重** 中在线下载或关联本地文件，软件会按 SHA-256 校验。各权重的大小、哈希与许可文件路径记录在 [`software/assets/MODEL_ASSETS_MANIFEST.json`](../software/assets/MODEL_ASSETS_MANIFEST.json) 和 [`software/materials/sync_mapping/MODEL_ASSETS_MANIFEST.json`](../software/materials/sync_mapping/MODEL_ASSETS_MANIFEST.json)。
- 本文件与上述清单或各组件许可原文不一致时，以清单和许可原文为准。

## 1. 有使用限制或开源义务的组件

| 组件 | 用途 | 上游 | 许可 | 本仓库提供 | 使用条件 |
| --- | --- | --- | --- | --- | --- |
| MASt3R、DUSt3R、CroCo（NAVER） | 视频同步 | [mast3r](https://github.com/naver/mast3r)（f5209afc）、[dust3r](https://github.com/naver/dust3r)（3cc8c88c）、[croco](https://github.com/naver/croco)（d7de0705） | CC BY-NC-SA 4.0；MASt3R 权重另受训练数据条款约束（见 `CHECKPOINTS_NOTICE`） | 源码：否（由脚本或软件内下载至 `software/materials/sync_mapping/mast3r/`）；权重：否 | 署名、相同方式共享、仅限非商业。预编译的 `curope` 扩展与 Python / PyTorch / CUDA 版本绑定，需自行编译 |
| CoTracker（Meta） | 视频同步中的点跟踪 | [co-tracker](https://github.com/facebookresearch/co-tracker)（82e02e80） | CC BY-NC 4.0 | 源码：否（下载至 `software/materials/sync_mapping/co-tracker/`）；权重：否 | 署名、仅限非商业 |
| SuperPoint v1 权重（Magic Leap） | LightGlue 的特征点提取 | [SuperPointPretrainedNetwork](https://github.com/magicleap/SuperPointPretrainedNetwork) | Magic Leap 非商业研究许可（不可转让） | 否 | **禁止再分发**。须由使用者自行从上游获取，仅限本人用于非商业研究 |
| Ultralytics 与 YOLO26n-seg 权重 | Frame / Photo AOI 的分割 | [ultralytics](https://github.com/ultralytics/ultralytics) | AGPL-3.0 | 运行库：否。Windows 安装包同样不包含，需在 **设置 → 模型权重 → 外部开源依赖库** 中从官方仓库（标签 `v8.4.193`）下载到 `software/assets/third_party/ultralytics/`；源码部署时也可用 pip 安装。权重：否 | 再分发须遵守 AGPL-3.0，包括提供对应源码。AGPL-3.0 不禁止商用；Ultralytics 要求，不开源整个项目时须购买企业许可 |
| BDD100K YOLO26s 检测权重（`bdd100k_yolo26s/best.pt`） | YOLO 语义 AOI（车辆、交通标志等 10 类驾驶目标） | [dronefreak/bdd100k-yolo26s](https://huggingface.co/dronefreak/bdd100k-yolo26s)（第三方在 Ultralytics YOLO26s 上用 BDD100K 微调） | AGPL-3.0（按模型卡）；训练数据 BDD100K 仅限教育、科研和非营利用途，商用须另向 UC Berkeley 取得许可 | 否 | 模型卡注明仅限非商业再分发；使用前请阅读模型卡与 BDD100K 许可 |
| 卫星底图（EOX Sentinel-2 cloudless） | GPS Epoch 离线地图 | [s2maps.eu](https://s2maps.eu)、[cloudless.eox.at](https://cloudless.eox.at) | CC BY-NC-SA 4.0 | 否；由 `software/scripts/maintenance/prepare_basemaps.py` 在本地生成 | 署名（要求见 [EOX 非商业许可](https://cloudless.eox.at/license-non-commercial)）、相同方式共享、仅限非商业 |
| 道路底图（OpenStreetMap） | GPS Epoch 离线地图 | © OpenStreetMap contributors；离线包来自 [download.tiles.coalition.space](https://download.tiles.coalition.space) | ODbL 1.0 | 否；同上，在本地生成 | 保留 “© OpenStreetMap contributors” 署名，衍生数据库使用相同许可；不得用 `tile.openstreetmap.org` 批量下载 |
| ffmpeg / ffprobe（Windows GPL 构建） | 视频解码与元数据读取 | [ffmpeg.org](https://ffmpeg.org) | GPL-3.0（构建选项 `--enable-gpl --enable-version3`） | 否。Windows 安装包同样不包含，需在 **设置 → 模型权重 → 外部开源依赖库** 中下载 gyan.dev 7.1.1 essentials 构建（[GyanD/codexffmpeg](https://github.com/GyanD/codexffmpeg/releases/tag/7.1.1)）到 `software/tools/ffmpeg/`；也可自备后放入 `software/bin/` 或加入 `PATH` | HMET 以独立程序方式调用。自行分发该二进制须遵守 GPL-3.0，并提供对应源码或书面源码要约；该构建包含 x264/x265，部分国家可能涉及专利许可 |

## 2. 宽松许可组件

| 组件 | 用途 | 上游 | 许可 | 本仓库提供 | 使用条件 |
| --- | --- | --- | --- | --- | --- |
| SAM2（Meta） | Frame AOI 的交互分割 | [sam2](https://github.com/facebookresearch/sam2) | Apache-2.0；内含的 cctorch 组件为 BSD-3-Clause | 源码：否（下载至 `software/assets/third_party/sam2/`）；权重（SAM2.1 hiera tiny，Apache-2.0）：否 | 保留许可与声明文件 |
| DINOv2（Meta） | AOI 映射的视觉特征 | [dinov2](https://github.com/facebookresearch/dinov2) | Apache-2.0（代码和权重） | 源码：否（下载至 `software/assets/third_party/dinov2/`）；权重：否 | 保留许可证和版权声明 |
| LightGlue（CVG） | 特征匹配 | [LightGlue](https://github.com/cvg/LightGlue)（eb42fee2） | Apache-2.0 | 源码：否（下载至 `software/assets/third_party/lightglue/`）；权重（SuperPoint matcher，Apache-2.0）：否 | 保留许可文件 |
| Cutie | 视频目标跟踪 | [Cutie](https://github.com/hkchengrex/Cutie)（ec5cdd4c） | MIT；`gui/ritm/` 内嵌组件另有许可文件 | 源码：否（脚本对其中两个文件做本地推理修改，修改内容见 `software/assets/third_party/cutie/local-changes.diff`）；权重（base / small-mega，MIT）：否 | 保留许可与版权声明 |
| llama.cpp（ggml-org） | AI 助手的本地大模型运行程序（`llama-server`） | [llama.cpp](https://github.com/ggml-org/llama.cpp)（`b13024`） | MIT | 源码：否；发布包：否（用户需要时从发布页下载到 `software/tools/llama.cpp/`） | HMET 以独立程序方式调用。发布包内没有许可文件，许可原文见上游 [LICENSE](https://github.com/ggml-org/llama.cpp/blob/b13024/LICENSE)。再分发时保留版权声明。 |
| Granite 4.2 3B（IBM）；Gemma 4 E2B / E4B 与 EmbeddingGemma 2（Google）；Qwen3.5 4B（阿里巴巴 Qwen）；NVIDIA Nemotron 3.5 Bolt E4B（NVIDIA，基于 Gemma 4 E4B 后训练）（GGUF） | AI 助手的本地对话与向量模型 | [ibm-granite/granite-4.2-3b-GGUF](https://huggingface.co/ibm-granite/granite-4.2-3b-GGUF)、[ggml-org/gemma-4-E2B-it-GGUF](https://huggingface.co/ggml-org/gemma-4-E2B-it-GGUF)、[ggml-org/gemma-4-E4B-it-GGUF](https://huggingface.co/ggml-org/gemma-4-E4B-it-GGUF)、[ggml-org/Qwen3.5-4B-GGUF](https://huggingface.co/ggml-org/Qwen3.5-4B-GGUF)、[ggml-org/embeddinggemma-2-GGUF](https://huggingface.co/ggml-org/embeddinggemma-2-GGUF)、[nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B-4GB](https://huggingface.co/nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B-4GB) | Apache-2.0（Granite、Gemma、EmbeddingGemma、Qwen3.5）；OpenMDW-1.1（Nemotron，[许可](https://openmdw.ai/license/1-1/)）| 否（用户请求时下载；清单见 `software/assets/LLM_MODEL_CATALOG.json`） | 再分发时保留许可与声明文件。 |

## 3. Python 依赖

依赖在 `software/pyproject.toml` 和 `requirements-aoi-env.txt` 中声明。PySide6 使用 LGPL-3.0，本软件以动态链接方式使用，未修改其源码。Windows 安装包不包含 PyTorch 及 NVIDIA CUDA/cuDNN 运行库，软件会在 **设置 → 模型权重** 中从 `download.pytorch.org` 下载官方 PyTorch 2.14 安装包（BSD-3-Clause；CUDA 版本另附 NVIDIA 许可条款）。PyTorch、numpy、pandas、pyarrow、opencv-python、matplotlib、kornia、hydra-core、pydantic、loguru 等其余依赖均为 MIT、BSD 或 Apache 系许可。ultralytics 为 AGPL-3.0，见第 1 节。各依赖的确切许可以其发行包附带的许可文本为准。

## 4. 许可文件位置（拉取源码后）

- 以下路径在运行 `fetch_third_party.py` 或软件内完成依赖下载后出现，仓库本身不含这些文件。
- 视频同步：`software/materials/sync_mapping/mast3r/{LICENSE,NOTICE,CHECKPOINTS_NOTICE}`、`mast3r/dust3r/LICENSE`、`mast3r/dust3r/croco/{LICENSE,NOTICE}`、`co-tracker/LICENSE.md`
- AOI 与跟踪：`software/assets/third_party/sam2/{LICENSE,LICENSE_cctorch}`、`third_party/dinov2/facebookresearch_dinov2_main/LICENSE`、`third_party/lightglue/LICENSE`、`third_party/cutie/repo/LICENSE`

## 5. 可选原生模块 hmet_native 所含 Rust crate

`hmet_native`（本项目自有代码，以 PolyForm Noncommercial 1.0.0 发布）通过 PyO3 与 rust-numpy 编译，编译产物中包含下列 crate。列表取自 `cargo metadata`，仅含普通依赖（normal），并已解析为实际版本；其中 `pyo3-macros*`、`syn`、`quote`、`proc-macro2`、`unicode-ident`、`heck`、`indoc`、`unindent` 为过程宏，仅在编译期使用，列出以便完整声明。许可证以各 crate 的 `Cargo.toml` 所列为准。

| Crate | 版本 | 许可 | 上游 |
| --- | --- | --- | --- |
| heck | 0.5.0 | MIT OR Apache-2.0 | [withoutboats/heck](https://github.com/withoutboats/heck) |
| indoc | 2.0.8 | MIT OR Apache-2.0 | [dtolnay/indoc](https://github.com/dtolnay/indoc) |
| libc | 0.2.191 | MIT OR Apache-2.0 | [rust-lang/libc](https://github.com/rust-lang/libc) |
| matrixmultiply | 0.3.11 | MIT/Apache-2.0 | [bluss/matrixmultiply](https://github.com/bluss/matrixmultiply/) |
| memoffset | 0.9.1 | MIT | [Gilnaa/memoffset](https://github.com/Gilnaa/memoffset) |
| ndarray | 0.16.1 | MIT OR Apache-2.0 | [rust-ndarray/ndarray](https://github.com/rust-ndarray/ndarray) |
| num-complex | 0.4.6 | MIT OR Apache-2.0 | [rust-num/num-complex](https://github.com/rust-num/num-complex) |
| num-integer | 0.1.47 | MIT OR Apache-2.0 | [rust-num/num-integer](https://github.com/rust-num/num-integer) |
| num-traits | 0.2.19 | MIT OR Apache-2.0 | [rust-num/num-traits](https://github.com/rust-num/num-traits) |
| numpy (rust-numpy) | 0.25.0 | BSD-2-Clause | [PyO3/rust-numpy](https://github.com/PyO3/rust-numpy) |
| once_cell | 1.21.4 | MIT OR Apache-2.0 | [matklad/once_cell](https://github.com/matklad/once_cell) |
| portable-atomic | 1.15.0 | Apache-2.0 OR MIT | [taiki-e/portable-atomic](https://github.com/taiki-e/portable-atomic) |
| portable-atomic-util | 0.2.8 | Apache-2.0 OR MIT | [taiki-e/portable-atomic](https://github.com/taiki-e/portable-atomic) |
| proc-macro2 | 1.0.107 | MIT OR Apache-2.0 | [dtolnay/proc-macro2](https://github.com/dtolnay/proc-macro2) |
| pyo3 | 0.25.1 | MIT OR Apache-2.0 | [PyO3/pyo3](https://github.com/PyO3/pyo3) |
| pyo3-build-config | 0.25.1 | MIT OR Apache-2.0 | [PyO3/pyo3](https://github.com/PyO3/pyo3) |
| pyo3-ffi | 0.25.1 | MIT OR Apache-2.0 | [PyO3/pyo3](https://github.com/PyO3/pyo3) |
| pyo3-macros | 0.25.1 | MIT OR Apache-2.0 | [PyO3/pyo3](https://github.com/PyO3/pyo3) |
| pyo3-macros-backend | 0.25.1 | MIT OR Apache-2.0 | [PyO3/pyo3](https://github.com/PyO3/pyo3) |
| quote | 1.0.47 | MIT OR Apache-2.0 | [dtolnay/quote](https://github.com/dtolnay/quote) |
| rawpointer | 0.2.1 | MIT/Apache-2.0 | [bluss/rawpointer](https://github.com/bluss/rawpointer/) |
| rustc-hash | 2.1.3 | Apache-2.0 OR MIT | [rust-lang/rustc-hash](https://github.com/rust-lang/rustc-hash) |
| syn | 2.0.119 | MIT OR Apache-2.0 | [dtolnay/syn](https://github.com/dtolnay/syn) |
| target-lexicon | 0.13.6 | Apache-2.0 WITH LLVM-exception | [bytecodealliance/target-lexicon](https://github.com/bytecodealliance/target-lexicon) |
| unicode-ident | 1.0.27 | (MIT OR Apache-2.0) AND Unicode-3.0 | [dtolnay/unicode-ident](https://github.com/dtolnay/unicode-ident) |
| unindent | 0.2.4 | MIT OR Apache-2.0 | [dtolnay/indoc](https://github.com/dtolnay/indoc) |

这些 crate 的许可文本随其源码包发布（经 crates.io 获取）。使用、修改或再分发 `hmet_native` 所产生的 wheel 或安装包时，应保留上述许可声明。
