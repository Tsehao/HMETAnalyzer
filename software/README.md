# HMET Analyzer 软件

项目简介、安装和使用方法见[根 README](../README.md) 与 [docs/](../docs/README.md)。本目录是软件本体：`src/hmet_analyzer`（PySide6 界面、应用用例、基础设施）和 `src/headgaze_v01`（分析引擎、数据契约、稳定 API）。

## 运行

要求 Python 3.11 及以上，依赖声明在 `pyproject.toml`。完整安装步骤（含 CUDA 版 PyTorch、第三方源码和权重）见 [docs/INSTALL.md](../docs/INSTALL.md)。

在 Windows 上从源码启动：

```powershell
software\run_hmet.bat           # 启动应用
software\run_hmet.bat --check   # 只检查导入，不打开界面
```

可通过环境变量 `HMET_PYTHON` 或 `HMET_CONDA_ROOT` 指定解释器。仓库根目录存在 `data/` 时，源码应用把它作为工作区，否则使用 `software/workspace/`。开发缓存和日志写入仓库根的 `TMP/`（已被 Git 忽略）。

## 目录

| 位置 | 内容 |
| --- | --- |
| `src/hmet_analyzer/` | 界面、应用服务、SQLite 与文件基础设施 |
| `src/headgaze_v01/` | 事件检测、同步、AOI 映射、统计等分析引擎 |
| `assets/` | 模型权重位置与清单；第三方源码由脚本下载，见 [assets/README.md](assets/README.md) |
| `materials/sync_mapping/` | 视频同步用的 MASt3R / DUSt3R / CroCo / CoTracker（脚本下载） |
| `basemaps/` | GPS Epoch 的离线地图，需在本机生成，见 [basemaps/README.md](basemaps/README.md) |
| `bin/` | 自备的 `ffmpeg.exe`、`ffprobe.exe`（不随仓库提供） |
| `scripts/` | 启动、第三方下载、构建和维护工具，见 [scripts/README.md](scripts/README.md) |

## 数据格式

转换后的文件、字段名称、类型、单位、列序和缺失规则见[数据格式文档](../docs/DATA_FORMAT.md)。AIS 实验标记的字段映射见 [events.csv 说明](../docs/architecture/AIS_EVENTS_CSV_MAPPING.md)。

## 发行包构建（仅开发者）

`scripts/packaging/` 提供 Windows 发行包的构建脚本。构建需要本机已备齐全部第三方源码、权重和 ffmpeg，构建前会按清单校验大小和 SHA-256。本项目目前不提供预编译的发行包。
