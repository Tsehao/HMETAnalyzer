# HMET Analyzer Photo AOI Demo Photos

[English](#english) | [简体中文](#简体中文)

## English

### Overview

22 example photos for trying **Photo** AOIs in HMET Analyzer. Each folder holds photos of one AOI target in a car, named after the folder. The photos are screenshots from a driving video (1920 × 1080 PNG):

| Folder | Photos |
| --- | --- |
| `HUD` | 9 |
| `Mirror` | 8 |
| `Toy_Hourse` | 5 |

The photos are screenshots, so they carry no camera metadata or location.

### Anonymization applied

- Licence plates of other vehicles are blurred.
- People outside the car are blurred.
- The parking permit on the dashboard and its reflection in the windshield are blurred.
- Road signs, buildings and the driver's hands are left as they are.

### Try it in HMET Analyzer

1. Open a project whose recordings show these targets.
2. On the **AOI** page, create an AOI with **Photo** and add the photos from one folder.
3. Mark the target in each photo. With two or more photos HMET Analyzer trains a YOLO model; check it, then run the mapping.

See the [user guide](https://github.com/Tsehao/HMETAnalyzer/blob/main/docs/USER_GUIDE.md) for the AOI page.

### Terms of use

- Dataset version 1.0, 2026-12-05.
- These photos are provided only for trying and learning HMET Analyzer. Do not redistribute them, in whole or in part, or use them for any other purpose, without the author's written permission. The HMET Analyzer software licence does not apply to them.
- The driver shown in the photos agreed to their public release. The photos show a real car and real traffic. Do not use them to identify people, vehicles or places.
- The photos are provided as is, without warranty of any kind.

---

## 简体中文

### 数据简介

这里有 22 张示例照片，用来试用 HMET Analyzer 的 **照片** AOI。每个文件夹对应车里的一个 AOI 目标，以文件夹名命名。照片截自一段驾驶视频（1920 × 1080 PNG）：

| 文件夹 | 张数 |
| --- | --- |
| `HUD` | 9 |
| `Mirror` | 8 |
| `Toy_Hourse` | 5 |

照片是截图，不含相机信息和位置信息。

### 已执行的脱敏处理

- 其他车辆的车牌已模糊。
- 车外的行人已模糊。
- 仪表台上的停车证及其在挡风玻璃上的倒影已模糊。
- 路牌、建筑和驾驶者的手没有处理。

### 在 HMET Analyzer 中使用

1. 打开一个录制中出现这些目标的项目。
2. 在 **AOI** 页面用 **照片** 新建 AOI，添加同一个文件夹里的照片。
3. 在每张照片上标出目标。照片有两张或更多时，HMET Analyzer 会训练一个 YOLO 模型，确认后再运行映射。

AOI 页面的说明见[用户指南](https://github.com/Tsehao/HMETAnalyzer/blob/main/docs/USER_GUIDE.zh-CN.md)。

### 使用条件

- 数据版本 1.0，2026-12-05。
- 这些照片只用于试用和学习 HMET Analyzer。未经作者书面许可，不得再分发全部或部分照片，也不得用于其他用途。HMET Analyzer 的软件许可证不适用于这些照片。
- 照片中的驾驶者已同意公开这些照片。照片来自真实的车辆和道路环境。请勿用它们识别人员、车辆或具体地点。
- 照片按现状提供，不附带任何保证。
