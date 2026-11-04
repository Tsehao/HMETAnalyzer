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

每个第三方目录里的 `README.md` 写明了上游地址、所用版本和许可证。许可证汇总见 [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md)。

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
