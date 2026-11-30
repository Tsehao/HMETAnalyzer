# UI terminology (English source → Simplified Chinese)

Applies to `hmet_zh_CN.ts` and to every new user-facing string.  English is the
source language: write `qsTr("…")` / `self.tr("…")` in English, then translate
here.  User data (AOI names, factor/level names, recording names, file paths)
is never translated.

## Kept in English in the Chinese UI

AOI, Epoch, SAM2, YOLO, CoTracker, LightGlue, SuperPoint, DINOv2, MASt3R,
RANSAC, CUDA, PyTorch, FFmpeg, GPU, CPU, CSV, Excel, JSONL, P1 / P2, IVT,
SHA-256, trace_id, product names (HMET, HMET Analyzer).

## Fixed translations

| English | 简体中文 | Notes |
|---|---|---|
| Recording | 录制 | not 记录 / 录制数据 |
| Review | 复核 | not 审核 |
| Fixation | 注视点 | event type “Fixation” in a list: 注视 |
| Saccade | 扫视 | |
| Blink | 眨眼 | |
| Event | 事件 | |
| Mapping (AOI Mapping) | 映射（AOI 映射） | |
| Run (noun) | 运行 | “Mapping run” → 映射运行 |
| Scene video | 场景视频 | |
| Sync | 同步 | |
| Factor / Level | 因子 / 水平 | |
| Draft / Publish | 草稿 / 发布 | |
| Vendor (events) | 原厂 | |
| Project | 项目 | |
| Settings | 设置 | |
| VRAM | 显存 | |

## Style

- Full-width Chinese punctuation (，。：；（）) in Chinese text; keep `%1`, `%n`
  placeholders and `…` exactly as in the source.
- One space between Chinese and a Latin term or number (`AOI 映射`, `3 个任务`).
