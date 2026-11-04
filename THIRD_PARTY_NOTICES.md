# 第三方组件声明

本项目自有代码以 [PolyForm Noncommercial 1.0.0](LICENSE) 发布，仅限非商业用途。软件运行依赖下列第三方源码、模型权重和工具，它们保留各自的许可。其中多项限制商业使用，部分要求署名，个别禁止再分发。使用、修改或再分发前，请阅读各组件的许可文本。

- **源码**：第三方源码不随本仓库提供。各目录下仅有一份 `README.md`，写明上游项目、所用版本与许可；使用者运行 `software/scripts/fetch_third_party.py` 即可按固定版本从上游下载，许可与声明文件（LICENSE、NOTICE 等）随下载的源码一并获得，位置见第 4 节。
- **模型权重**：因许可条款或文件体积，所有权重均不随本仓库提供。请从上游获取，并在应用内“设置 → 模型与权重”中关联，软件会按 SHA-256 校验。各权重的大小、哈希与许可文件路径记录在 [`software/assets/MODEL_ASSETS_MANIFEST.json`](software/assets/MODEL_ASSETS_MANIFEST.json) 和 [`software/materials/sync_mapping/MODEL_ASSETS_MANIFEST.json`](software/materials/sync_mapping/MODEL_ASSETS_MANIFEST.json)。
- 本文件与上述清单或各组件许可原文不一致时，以清单和许可原文为准。

## 1. 限制商业使用或再分发的组件

| 组件 | 用途 | 上游 | 许可 | 本仓库提供 | 使用条件 |
| --- | --- | --- | --- | --- | --- |
| MASt3R、DUSt3R、CroCo（NAVER） | 视频同步 | [mast3r](https://github.com/naver/mast3r)（f5209afc）、[dust3r](https://github.com/naver/dust3r)（3cc8c88c）、[croco](https://github.com/naver/croco)（d7de0705） | CC BY-NC-SA 4.0；MASt3R 权重另受训练数据条款约束（见 `CHECKPOINTS_NOTICE`） | 源码：否（由脚本从上游下载至 `software/materials/sync_mapping/mast3r/`）；权重：否 | 署名、相同方式共享、仅限非商业。预编译的 `curope` 扩展与 Python / PyTorch / CUDA 版本绑定，需自行编译 |
| CoTracker（Meta） | 视频同步中的点跟踪 | [co-tracker](https://github.com/facebookresearch/co-tracker)（82e02e80） | CC BY-NC 4.0 | 源码：否（由脚本下载至 `software/materials/sync_mapping/co-tracker/`）；权重：否 | 署名、仅限非商业 |
| DINOv2（Meta） | AOI 映射的视觉特征 | [dinov2](https://github.com/facebookresearch/dinov2) | 代码 Apache-2.0；权重 CC BY-NC 4.0（依据最初发布的许可，上游后来有调整，请以其现行许可为准） | 源码：否（由脚本下载至 `software/assets/third_party/dinov2/`）；权重：否 | 权重仅限非商业并需署名 |
| SuperPoint v1 权重（Magic Leap） | LightGlue 的特征点提取 | [SuperPointPretrainedNetwork](https://github.com/magicleap/SuperPointPretrainedNetwork) | Magic Leap 非商业研究许可（不可转让） | 否 | **禁止再分发**。须由使用者自行从上游获取，仅限本人用于非商业研究 |
| Ultralytics 与 YOLO26n-seg 权重 | Frame / Photo AOI 的分割 | [ultralytics](https://github.com/ultralytics/ultralytics) | AGPL-3.0 | 否（运行库经 pip 安装） | 再分发须遵守 AGPL-3.0，包括提供对应源码；商业使用需向 Ultralytics 取得许可 |
| BDD100K YOLO26s 检测权重（`bdd100k_yolo26s/best.pt`） | YOLO 语义 AOI（车辆、交通标志等 10 类驾驶目标） | [dronefreak/bdd100k-yolo26s](https://huggingface.co/dronefreak/bdd100k-yolo26s)（第三方在 Ultralytics YOLO26s 上用 BDD100K 微调） | AGPL-3.0（按模型卡）；训练数据 BDD100K 仅限教育、科研和非营利用途，商用须另向 UC Berkeley 取得许可 | 否 | 模型卡注明仅限非商业再分发；使用前请阅读模型卡与 BDD100K 许可 |
| 卫星底图（EOX Sentinel-2 cloudless） | GPS Epoch 离线地图 | [s2maps.eu](https://s2maps.eu)、[cloudless.eox.at](https://cloudless.eox.at) | CC BY-NC-SA 4.0 | 否；由 `software/scripts/maintenance/prepare_hangzhou_basemaps.py` 在本地生成 | 署名（要求见 [EOX 非商业许可](https://cloudless.eox.at/license-non-commercial)）、相同方式共享、仅限非商业 |
| 道路底图（OpenStreetMap） | GPS Epoch 离线地图 | © OpenStreetMap contributors；离线包来自 [download.tiles.coalition.space](https://download.tiles.coalition.space) | ODbL 1.0 | 否；同上，在本地生成 | 保留 “© OpenStreetMap contributors” 署名，衍生数据库使用相同许可；不得用 `tile.openstreetmap.org` 批量下载 |
| ffmpeg / ffprobe（Windows GPL 构建） | 视频解码与元数据读取 | [ffmpeg.org](https://ffmpeg.org) | GPL-3.0（构建选项 `--enable-gpl --enable-version3`） | 否；由使用者自备，放入 `software/bin/` 或加入 `PATH` | 自行分发该二进制须遵守 GPL-3.0，并提供对应源码或书面源码要约 |

## 2. 宽松许可组件

| 组件 | 用途 | 上游 | 许可 | 本仓库提供 | 使用条件 |
| --- | --- | --- | --- | --- | --- |
| SAM2（Meta） | Frame AOI 的交互分割 | [sam2](https://github.com/facebookresearch/sam2) | Apache-2.0；内含的 cctorch 组件为 BSD-3-Clause | 源码：否（由脚本下载至 `software/assets/third_party/sam2/`）；权重（SAM2.1 hiera tiny，Apache-2.0）：否 | 保留许可与声明文件 |
| LightGlue（CVG） | 特征匹配 | [LightGlue](https://github.com/cvg/LightGlue)（eb42fee2） | Apache-2.0 | 源码：否（由脚本下载至 `software/assets/third_party/lightglue/`）；权重（SuperPoint matcher，Apache-2.0）：否 | 保留许可文件 |
| Cutie | 视频目标跟踪 | [Cutie](https://github.com/hkchengrex/Cutie)（ec5cdd4c） | MIT；`gui/ritm/` 内嵌组件另有许可文件 | 源码：否（由脚本下载；脚本对其中两个文件做本地推理修改，修改内容见 `software/assets/third_party/cutie/local-changes.diff`）；权重（base / small-mega，MIT）：否 | 保留许可与版权声明 |

## 3. Python 依赖

依赖在 `software/pyproject.toml` 和 `requirements-aoi-env.txt` 中声明。PySide6 使用 LGPL-3.0，本软件以动态链接方式使用，未修改其源码。PyTorch、numpy、pandas、pyarrow、opencv-python、matplotlib、kornia、hydra-core、pydantic、loguru 等其余依赖均为 MIT、BSD 或 Apache 系许可。ultralytics 为 AGPL-3.0，见第 1 节。各依赖的确切许可以其发行包附带的许可文本为准。

## 4. 许可文件位置（运行下载脚本后）

- 以下路径在运行 `fetch_third_party.py` 后出现，仓库本身不含这些文件。
- 视频同步：`software/materials/sync_mapping/mast3r/{LICENSE,NOTICE,CHECKPOINTS_NOTICE}`、`mast3r/dust3r/LICENSE`、`mast3r/dust3r/croco/{LICENSE,NOTICE}`、`co-tracker/LICENSE.md`
- AOI 与跟踪：`software/assets/third_party/sam2/{LICENSE,LICENSE_cctorch}`、`third_party/dinov2/facebookresearch_dinov2_main/LICENSE`、`third_party/lightglue/LICENSE`、`third_party/cutie/repo/LICENSE`
