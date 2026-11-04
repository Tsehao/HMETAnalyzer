[English](README.md) · **简体中文**

<p align="center">
  <img src="software/src/hmet_analyzer/app/assets/logo.png" alt="HMET Analyzer" width="360">
</p>

# HMET Analyzer

HMET Analyzer 是一款离线运行的桌面软件，用于分析**真实驾驶场景下的头戴式眼动记录**。它把眼镜的注视数据、高清外部摄像机视频和 GPS 轨迹结合起来，把一段记录从原始文件处理成基于注视点（fixation）、细化到兴趣区（AOI）的统计结果，可直接用于 SPSS 或其他统计软件。

<p align="center">
  <img src="docs/images/home.png" alt="HMET Analyzer 首页" width="860">
</p>

> [!WARNING]
> **Alpha 测试版（v0.1.4）。** HMET Analyzer 目前处于早期 Alpha 测试阶段，可能存在较多 bug 和尚未完成的功能，界面与数据格式在版本之间也可能调整，升级后已生成的结果可能需要重新计算。软件不会修改你的原始记录，但请自行备份数据，重要结果在使用前请用独立方法核对。欢迎在 [Issues](../../issues) 中反馈问题和建议。
>
> 仅支持 Windows 10/11（64 位）。

> **许可：** 仅限非商业科研用途（[PolyForm Noncommercial 1.0.0](LICENSE)）。随附的第三方组件各有独立许可，其中多个为非商业许可，详见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

## 为什么用 HMET Analyzer

- **高清视频同步。** 头戴式眼动仪的前置摄像头分辨率有限。HMET 把眼动记录与第二路高清摄像机视频对齐，并把每一个注视采样点投影到该视频上。行车记录仪或车内摄像头也可以使用，但佩戴在头上的摄像机与驾驶员视角最接近，匹配效果最好，推荐 Insta360 GO 3S 这类拇指相机，或 GoPro 这类运动相机。这一点在驾驶场景中尤其重要：车辆从明亮的道路驶入地下车库，或在夜间光线变暗时，眼动仪自带的小型前置摄像头会丢失大量场景细节，画面往往已无法用于分析，而独立的高清相机传感器更好，仍能记录驾驶员看到的画面。

  <p align="center">
    <img src="docs/images/hmet-setup.jpg" alt="采集设备：头戴式眼动仪与佩戴在头带上的外部高清相机（Insta360 GO 3S）" width="760">
  </p>

- **面向驾驶场景的 AOI 自动映射。** 可按物体的特点选择合适的方式定义兴趣区，HMET 会把它映射到整段视频中的每一个注视点，之后你可以逐个注视点审核和修正。三种方式见下文。

  <p align="center">
    <img src="docs/images/aoi-define.png" alt="AOI 页：在视频帧上定义兴趣区，右侧为 AOI 库和映射设置" width="760">
  </p>

- **基于注视点的统计。** 事件检测（注视、扫视、眨眼）、AOI 驻留、进入与转移，共 22 项指标，可按记录、被试、Epoch 和 AOI 组织。数据集导出为 CSV/Parquet，并附数据字典和 SPSS 语法文件。本软件只输出描述性统计。
- **GPS 同步。** 在离线地图上回放 GPS 轨迹，与视频联动，并提供速度和加速度曲线，用于标注道路或场景区间（Epoch）。目前 GPS 数据从 AIS Glasses 的记录中读取；使用其他眼动仪时，可以并行记录 GPS 再做同步。用于记录 GPS 的配套 Android 应用正在计划中，之后会公开发布。

  <p align="center">
    <img src="docs/images/gps-epoch.png" alt="GPS Epoch 页：场景视频、卫星地图上的 GPS 轨迹，以及速度和加速度曲线" width="760">
  </p>

- **离线、可复现。** 不依赖云服务。原始记录不会被修改，每个结果都作为带版本的产物保存，并附参数和来源信息。

## 三种定义和映射 AOI 的方式

| 方式 | 如何定义 AOI | 速度 | 适用场景 |
| --- | --- | --- | --- |
| **在视频上直接选取**（Frame AOI） | 暂停在任意一帧，点击物体。SAM2 完成分割，HMET 在整段记录中追踪并匹配它。 | 较慢 | 研究中特有的物体（手机、仪表台、某个特定标志）。准确度最高。 |
| **用参考照片匹配**（Photo AOI） | 提供物体的照片（最多可附 20 张），HMET 通过特征匹配在视频中找到同一个物体。用多张照片训练专用 YOLO 模型的功能正在计划中。 | 中等 | 可以提前拍照的物体。 |
| **使用预训练的 YOLO 模型**（语义 AOI） | 选择车辆、交通标志等驾驶类别。HMET 使用预训练的驾驶场景检测器（基于 BDD100K 的 YOLO26s）。权重下载一次，在“设置 → 模型与权重”中关联即可。 | 快 | 多段记录中常见的道路物体。支持更多预训练模型的功能正在计划中。 |

三种方式可以在同一个项目里组合使用。同一个注视点被多种方式同时命中时，更具体的方式优先（基于参考的结果优先于通用检测器）。

## 推荐配置

视频同步和 AOI 映射需要 **NVIDIA 显卡**。下表是开发机的配置，在这台机器上包括 Frame AOI 在内的所有功能都能流畅运行：

| 项目 | 推荐 |
| --- | --- |
| 操作系统 | Windows 10/11，64 位 |
| CPU | Intel Core i7-12700KF |
| 内存 | 32 GB |
| 显卡 | NVIDIA GeForce RTX 3070 Ti，8 GB |
| 硬盘 | 能容纳原始视频，并额外预留约 4–6 GB 存放模型权重 |

4 GB 显存的显卡可以运行 YOLO 和 Photo AOI，Frame AOI 需要更多空闲显存。事件检测、Epoch 标注和统计不需要显卡。详见[安装指南](docs/INSTALL.md#hardware-tiers)。

## 快速开始

环境要求：Windows 10/11（64 位）、Python 3.11，视频同步和 AOI 映射需要 NVIDIA 显卡。

```powershell
git clone https://github.com/Tsehao/HMETAnalyzer.git
cd HMETAnalyzer
conda create -n hmet python=3.11
conda activate hmet
python software\scripts\fetch_third_party.py
pip install -r requirements-aoi-env.txt
software\run_hmet.bat
```

仓库**不包含**模型权重、`ffmpeg` 以及第三方源码（SAM 2、DINOv2、LightGlue、Cutie、MASt3R/DUSt3R/CroCo、CoTracker）；`fetch_third_party.py` 会按固定版本从上游项目下载这些源码。使用视频同步和 AOI 映射之前，需要从官方来源下载它们，并在软件中关联。详细步骤见 **[docs/INSTALL.md](docs/INSTALL.md)**（目前为英文）。

## 文档

| 文档 | 内容 |
| --- | --- |
| [安装指南](docs/INSTALL.md)（英文） | 运行环境、PyTorch/CUDA、ffmpeg、模型权重、离线地图、显存分档、常见问题 |
| [使用指南](docs/USER_GUIDE.md)（英文） | 典型流程、支持的设备与输入文件、各页面功能介绍 |
| [数据格式](docs/DATA_FORMAT.md) | HMET 标准数据格式（注视采样、事件、标记），中文 |
| [第三方组件声明](THIRD_PARTY_NOTICES.md) | 组件、许可与再分发条件，中文 |

## 其他眼动仪

目前支持两款设备：**AIS Glasses（万有引力（宁波）电子科技）**和 **Sol Glasses（见臻科技）**。所有分析都建立在 HMET 标准数据格式之上，所以只要为其他眼动仪写一个适配器，把它的注视采样、场景视频和帧时间表转换成该格式，就可以使用全部功能。如果你希望支持自己的设备，欢迎[提交 issue](../../issues)，附上设备名称和一小段样例导出数据，我们会尽快适配。

## 引用

在论文和版本 DOI 发布之前，请引用你所使用的 GitHub Release 版本。引用元数据见 [CITATION.cff](CITATION.cff)。
