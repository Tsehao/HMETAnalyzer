[English](README.md) · **简体中文**

<p align="center">
  <img src="software/src/hmet_analyzer/app/assets/logo.png" alt="HMET Analyzer" width="360">
</p>

# HMET Analyzer

HMET Analyzer（`v0.2.1-beta`）是一款离线运行的桌面软件，面向**真实驾驶等自然场景下的头戴式眼动记录分析**。它把眼动仪数据与外部高清摄像机视频、GPS 轨迹结合起来，完成数据导入、事件检测，以及 AOI 映射与人工审核、Epoch 标注等流程，最终导出可用于 SPSS、Python 或 R 的注视点统计结果。

<p align="center">
  <img src="docs/images/home.png" alt="HMET Analyzer v0.1.5-beta 欢迎页" width="860">
</p>

> [!NOTE]
> **Beta 测试版（`v0.2.1-beta`）。** HMET Analyzer 已从 Alpha 阶段进入 Beta 阶段，完成了桌面 UI 重构和交互式新手引导，并引入用于 AOI 掩码计算的可选 Rust 扩展、数据管理链路树，以及软件内依赖下载与 Windows 安装包。Beta 迭代期间部分接口与派生目录结构仍可能微调，请保留原始数据备份，并在发表或使用关键统计结果前做独立抽检。欢迎在 [Issues](../../issues) 提交问题反馈与新设备适配需求。各版本的改动见[更新日志](docs/CHANGELOG.zh-CN.md)。
>
> 仅支持 Windows 10/11（64 位）。

> **许可：** 仅限非商业科研用途（[PolyForm Noncommercial 1.0.0](LICENSE)）。随附第三方组件各自适用独立许可，其中多项限制商业用途，详见 [THIRD_PARTY_NOTICES.zh-CN.md](docs/THIRD_PARTY_NOTICES.zh-CN.md)。

## 为什么选择 HMET Analyzer

- **高清视频同步。** 头戴式眼动仪前置摄像头分辨率和动态范围有限。HMET 把眼动数据与第二路高清摄像机对齐，并把每个注视点投影到高清画面中。推荐把 Insta360 GO 3S 等轻量运动相机佩戴在头部或使用车内高清记录仪：车辆驶入地下车库、隧道或进入夜间路段后，眼动仪自带镜头容易丢失细节，外部高清相机仍能稳定保留驾驶员视角。

  <p align="center">
    <img src="docs/images/hmet-setup.jpg" alt="采集设备示例：头戴式眼动仪与佩戴在头带上的外部高清相机（Insta360 GO 3S）" width="760">
  </p>

- **面向驾驶场景的 AOI 自动映射。** 支持在视频帧上点击分割、用目标物体的照片定义，或调用预训练驾驶目标检测模型，在整段录像上完成自动映射，随后可在审核页逐条确认与修正。

  <p align="center">
    <img src="docs/images/aoi-define.png" alt="AOI 定义页：视频画面标注、AOI 库与 V3 映射参数" width="760">
  </p>

- **注视点统计与 GPS Epoch。** 集成注视/扫视/眨眼事件检测；在离线卫星与路网底图上回放 GPS 轨迹、绘制地理围栏并与速度和加速度曲线联动标注实验阶段；最终导出包含 22 项描述性指标的 CSV/Parquet 数据集、数据字典和 SPSS 语法文件。

  <p align="center">
    <img src="docs/images/gps-epoch.png" alt="GPS Epoch 页面：离线卫星地图地理围栏、画中画视角与同步时间轴" width="760">
  </p>

- **离线运行、过程可复现。** 不依赖云端服务。原始录制目录保持只读不被改动，每一步分析结果都附带参数摘要和来源追溯信息。

## 三种定义与映射 AOI 的方式

| 方式 | 定义方法 | 速度 | 适用场景 |
| --- | --- | --- | --- |
| **视频帧点选**（Frame AOI） | 暂停在任意视频帧上点击目标，由 SAM2 分割并在全视频中跟踪匹配。 | 较慢 | 研究专用物体（手机、仪表盘、特定路标），精度最高。 |
| **用物体照片定义**（Photo AOI） | 用 SAM2 在照片上标出目标物体。有两张或更多照片时，软件为项目里的照片 AOI 训练一个 YOLO 模型（用显卡约需几分钟），在录制画面上确认后使用；只有一张照片时用特征匹配。 | 训练后较快 | 适合事先可以拍照或从视频中截图的目标。 |
| **预训练 YOLO 模型**（语义 AOI） | 直接勾选车辆、交通标志等驾驶类别（基于 BDD100K 的 YOLO26s），在**设置 → 模型权重**中关联权重即可。 | 快 | 多条录像共有的常见交通要素。 |

同一项目可以混合使用 Frame、Photo 和 YOLO AOI。如果有多个结果同时命中同一个注视点，以高特异度的参考匹配为准，优先于通用目标检测。

## 推荐硬件配置

视频同步与 AOI 映射依赖 **NVIDIA 显卡**。下表为开发验证配置，包括 Frame AOI 在内的全流程均可流畅运行：

| 组件 | 推荐配置 |
| --- | --- |
| 操作系统 | Windows 10/11，64 位 |
| CPU | Intel Core i7-12700KF |
| 内存 | 32 GB |
| 显卡 | NVIDIA GeForce RTX 3070 Ti，8 GB |
| 磁盘空间 | 满足原始视频存储，并额外预留约 4–6 GB 存放模型权重（使用 `.exe` 安装包时另需约 3 GB 存放 PyTorch） |

4 GB 显存显卡可运行 YOLO 和 Photo AOI（测试中训练约占用 3.1 GB）；开启 Frame AOI（SAM2）需至少 3.6 GiB 空闲显存。事件检测、Epoch 标注和统计导出仅需 CPU 即可运行。显存分档详情见 [docs/INSTALL.zh-CN.md#硬件与显存分档](docs/INSTALL.zh-CN.md#硬件与显存分档)。

## 快速开始

### 方式 A：使用 Windows `.exe` 安装包

1. 前往 [GitHub Releases](../../releases) 下载 `HMETAnalyzer-Setup-0.2.1-beta` 安装包文件（如有分卷 `.bin` 文件，请与 `setup.exe` 放在同一目录），运行完成安装。
2. 启动 **HMET Analyzer**。
3. 打开 **设置 → 模型权重**，按提示在软件内下载模型权重与第三方组件，权重会做 SHA-256 校验（也可在离线环境下使用**扫描文件夹…**导入已下载权重）。

### 方式 B：从源码运行

运行环境要求：Windows 10/11（64 位）、Python 3.11，如需运行视频同步和 AOI 映射需配备 NVIDIA 显卡。

```powershell
git clone https://github.com/Tsehao/HMETAnalyzer.git
cd HMETAnalyzer
conda create -n hmet python=3.11
conda activate hmet
python software\scripts\fetch_third_party.py
pip install -r requirements-aoi-env.txt
software\run_hmet.bat
```

代码仓库和 Windows 安装包都不包含模型权重、`ffmpeg`、`ultralytics` 运行库以及第三方源码树（`SAM 2`、`DINOv2`、`LightGlue`、`Cutie`、`MASt3R/DUSt3R/CroCo`、`CoTracker`）。除了使用 `fetch_third_party.py`，也可以启动后在 **设置 → 模型权重** 中直接下载并校验。完整步骤见 **[docs/INSTALL.zh-CN.md](docs/INSTALL.zh-CN.md)**。

**可选 Rust 加速扩展（`hmet_native`）。** 用于 AOI 掩码计算，事件检测和预处理不使用它。从源码运行时如需编译，可参考 [software/native/hmet_native/README.zh-CN.md](software/native/hmet_native/README.zh-CN.md)；未构建时程序自动使用 NumPy 实现。

### 演示数据

[`data/recordings/AIS_Demo_Data_60s`](data/recordings/AIS_Demo_Data_60s) 是一段 60 秒、已脱敏的 AIS 眼镜驾驶录制，附带外部摄像机视频（约 95 MB），可以用来试一遍完整流程。克隆仓库时会一起下载，导入时在欢迎页选择这个文件夹。这份数据只能用于试用和学习 HMET Analyzer，使用条件见它的 [README](data/recordings/AIS_Demo_Data_60s/README.md)。

[`data/recordings/AOI-Demo_Photo_Lib`](data/recordings/AOI-Demo_Photo_Lib) 有 22 张示例照片（约 45 MB），用来试用 **照片** AOI，使用条件与上面类似，见它的 [README](data/recordings/AOI-Demo_Photo_Lib/README.md)。

## 文档索引

所有用户文档均已提供英文与简体中文双语版本：

| 中文文档 | 内容摘要 | English |
| --- | --- | --- |
| [更新日志](docs/CHANGELOG.zh-CN.md) | `v0.2.1-beta`、`v0.2.0-beta`、`v0.1.7-beta`、`v0.1.6-beta`、`v0.1.5-beta2`、`v0.1.5-beta` 与 `v0.1.4-alpha` 版本变更记录 | [Changelog](docs/CHANGELOG.md) |
| [安装指南](docs/INSTALL.zh-CN.md) | 安装包部署、源码环境、CUDA/ffmpeg、软件内下载、离线地图、本地 AI 助手与排障 | [Installation guide](docs/INSTALL.md) |
| [使用指南](docs/USER_GUIDE.zh-CN.md) | 典型流程、新手引导、数据管理链路树、支持设备与自定义导入、各页面说明、本地 AI 助手 | [User guide](docs/USER_GUIDE.md) |
| [数据格式规范](docs/DATA_FORMAT.zh-CN.md) | HMET 标准表结构（`gaze_samples`、`events`、`markers`）与派生关系 | [Data format](docs/DATA_FORMAT.md) |
| [Rust 原生内核说明](software/native/hmet_native/README.zh-CN.md) | `hmet_native` 算子列表、本地编译与打包配置 | [Rust native kernels](software/native/hmet_native/README.md) |
| [离线卫星底图指南](software/basemaps/README.zh-CN.md) | 为 GPS Epoch 准备本地 `.mbtiles` 地图包 | [Offline basemaps](software/basemaps/README.md) |
| [参与贡献](docs/CONTRIBUTING.zh-CN.md) | 问题反馈、新增眼动仪设备适配与本地测试命令 | [Contributing](docs/CONTRIBUTING.md) |
| [第三方组件声明](docs/THIRD_PARTY_NOTICES.zh-CN.md) | 全部依赖源码、权重与工具的开源协议及限制条件 | [Third-party notices](docs/THIRD_PARTY_NOTICES.md) |

## 其他眼动仪支持

当前原生支持 **AIS Glasses（万有引力（宁波）电子科技）**、**Sol Glasses（见臻科技）** 和 **MindLink（AdHawk Microsystems）** 三种设备。MindLink 分段保存的录制会在导入时合并，其 GPS 轨迹可以用于 GPS Epoch。所有分析管线均基于统一的 HMET 标准数据格式运行，因此只需新增一个输入适配器将设备的注视采样、场景视频与帧时间戳转换到该格式即可复用全部功能。如需适配新设备，欢迎[提交 Issue](../../issues) 并附带设备型号和一段小规模样例导出数据。

## 开发工具

HMET Analyzer 的开发过程中使用了 Claude、ChatGPT 和 Antigravity 等 AI 工具辅助编写代码、测试和文档。设计方向、结果核对和软件维护由作者负责。

## 引用方式

在正式学术论文和版本 DOI 发布前，请引用你实际使用的 GitHub Release 版本。标准引用元数据见 [CITATION.cff](CITATION.cff)，也可以直接在软件内 **设置 → 关于** 中一键复制 APA 或 BibTeX 引用文本。
