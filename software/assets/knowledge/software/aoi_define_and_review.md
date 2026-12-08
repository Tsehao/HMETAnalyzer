# AOI Define and AOI Review Guide

## AOI Define Prerequisites, Video Sources, and Preview Settings

The `AOI Define (AOI 定义)` page lets you define Areas of Interest (AOIs) on video frames or reference images and run batch fixation-to-AOI mapping. Before running AOI mapping, each target recording must have usable eye-event data (a completed `Event Run` from the `Events (事件)` page or vendor-native events). If you plan to map fixations onto an external fixed or action camera, complete time alignment, gaze transfer, and `sync:...` external source creation on the `Sync (同步)` page first.

Above the video stage, the toolbar provides `Video source (视频来源)` (`Original scene (原始场景)` or any ready `sync:...` external source), `Preview: Event run (预览：事件运行)`, and three overlay chips: `Gaze (注视)`, `Gaze trail (注视轨迹)`, and `AOI masks (AOI 掩膜)`. When a `sync:...` source is selected, `Preview: Event run (预览：事件运行)` is locked because external sources use the event projection pinned during `Sync (同步)`; switch `Video source (视频来源)` back to a scene source to preview a different event run. As noted in the footer (`Mapping uses each AOI's own source; the event picker only changes the preview`), the preview event picker does not alter which source an AOI maps on. The header shows the `AOIS (AOI)` count alongside `Run Monitor (运行监控)`, `Review (复核)`, and `Manage versions… (管理版本…)`. In the left recording list, checkboxes control the batch mapping scope and status labels report readiness (`Scene · Events`, `Ext synced`, `Sync · Events`, `AOI mapped`, or `AOI reviewed`).

## How to Define an AOI: the Three Definition Methods

In the `AOI library (AOI 库)` section of the right inspector, three buttons—`Frame`, `Photo (照片)`, and `YOLO`—provide distinct workflows for dynamic natural-scene AOI tracking:

- `Frame` (tagged `Frame (帧)` or `Similarity (相似度)`): pauses the video on a target frame so you can click the object for SAM2 interactive segmentation and visual template matching.
- `Photo (照片)` (tagged `Photo (照片)`): uploads multi-angle photos of an object and segments each with SAM2; when `2` or more confirmed photos are provided, `Photo-trained YOLO (照片 YOLO)` training becomes available and is chosen by default, whereas `1` photo uses single-reference matching.
- `YOLO` (tagged `YOLO`): configures a pretrained `BDD100K YOLO26s` detector to detect semantic classes frame by frame without manual mask segmentation.

Saved AOIs appear as cards in `AOI library (AOI 库)` showing a color swatch, name, reference or mode subtitle, and kind badge; click a card to select it or click its delete icon (`x`) to remove it.

### Method 1: Frame-Based SAM2 Interactive Segmentation

Click `Frame` in `AOI library (AOI 库)` to segment an object directly on a video frame. Next to `Mapping run (映射运行)`, a badge indicates the active hardware tier (`V3 pipeline · GPU`, `V3 pipeline · CPU (Slow)`, or `V3 pipeline · Low VRAM`). On CPU-only or low-VRAM systems, `Frame` is deemphasized and clicking it opens a `Performance notice (性能提示)` dialog allowing you to proceed or switch with `Use YOLO (改用 YOLO)`.

Once SAM editing starts, pause the video on a frame where the target object is clearly visible and click the object to add SAM2 prompt points (`Click the paused frame to add points, then save the AOI.`). Use `Undo (撤销)`, `Clear (清除)`, or `Cancel (取消)` in the inspector to adjust or abort point prompts. After SAM2 returns a candidate mask, click `Save AOI (保存 AOI)` to set its name, color, and recording scope.

### Method 2: Photo AOI Custom YOLO Training Workflow (>= 2 Photos)

Click `Photo (照片)` to open the `Add photo AOI (添加照片 AOI)` dialog. On the first form page, enter `Name (名称)`, optional `Description (描述)`, `Colour (颜色)`, `Applies to (应用范围)` (`All participants (全部被试)` or `Select recordings (选择录制)`), and click `Select reference images (选择参考图片)` to choose clear PNG or JPEG photos from varied angles and distances (each side up to `12,000 px`, total pixels up to `48,000,000`, with background EXIF orientation normalization and SHA-256 deduplication). Click `Edit AOI object (进行 AOI 物体编辑)` to expand the editor, toggle `Activate SAM (激活 SAM)`, left-click the object (right-click marks exclusion background), and click `Confirm (确认)` for each photo.

Once all photos are confirmed, select the matching mode: with `1` confirmed photo, only `Existing matching (single reference) (现有匹配（单参考）)` is allowed; with `2` or more confirmed photos, `Photo-trained YOLO (照片 YOLO)` (`CUSTOM_YOLO_SEG`) is unlocked and selected by default (switching back to existing matching requires picking one primary photo). Saving the AOI does not train the model yet. When you click `Run mapping (运行映射)` with enabled Photo YOLO AOIs in scope that are untrained (`UNTRAINED`), stale (`STALE`), or newly added, `PhotoModelDialog` opens `Train the photo model (训练照片 YOLO 模型)`, showing photo counts, estimated GPU/CPU training minutes, and the `These AOIs never overlap (这些 AOI 互不重叠)` checkbox (uncheck if one AOI can occlude or sit inside another). Click `Train (训练)`—or `Skip these AOIs (跳过这些 AOIs)` if other ready AOIs exist—then inspect sample fixation frames in `Check the photo model (检查照片 YOLO 模型)` and click `Use this model (使用此模型)` to start mapping automatically (or `Discard (丢弃)` to reject it).

### Method 3: Pretrained YOLO Semantic Labels (AoiSemanticDialog)

Click `YOLO` in `AOI library (AOI 库)` to open `New YOLO semantic AOI (新建 YOLO 语义 AOI)` for frame-by-frame object detection without manual mask annotation:

- `Detection model (检测模型)`: `BDD100K YOLO26s` (`bdd100k_yolo26s_det`).
- `Reference semantics (参考语义)`: built-in presets including `Vehicle (车辆)`, `Pedestrian (行人)`, `Rider (骑行者)`, `Traffic light (交通信号灯)`, `Traffic sign (交通标志)`, `Two-wheeler (两轮车)`, `Truck (卡车)`, `Bus (公交车)`, `Train (火车)`, and `Custom (自定义)`.
- `AOI name (AOI 名称)` and `Detection classes (检测类别)`: choose one or merge multiple raw classes from the 13 supported BDD100K labels (`person`, `pedestrian`, `rider`, `car`, `truck`, `bus`, `train`, `motor`, `motorcycle`, `bike`, `bicycle`, `traffic light`, `traffic sign`), such as merging `car + truck + bus`.
- `Colour (颜色)` and `Applies to (应用范围)`: pick a palette color or hex code and scope the AOI to `All recordings (全部录制)` or `Selected recordings (所选录制)` (with `Select all (全选)` and `Clear (清空)`).
- `Confidence threshold (置信度阈值)`: slider from `0.05` to `0.95` (step `0.05`, default `0.25`); detections below this confidence are ignored—raise it to reduce false positives or lower it to reduce misses.

Click `Save AOI (保存 AOI)` (or `Save changes (保存修改)` when editing) to add the semantic AOI to the library.

## AOI V3 Mapping Parameters and Batch Mapping Execution

Under `Mapping run (映射运行)` at the bottom of the right inspector, configure the V3 mapping parameters (`AoiPreferences` defaults):

- `Frame coverage (帧覆盖率)` (`coverage_mode`): selectable as `25%` (`slow`, default), `50%` (`medium`), or `100%` (`fast`), setting the fraction of candidate fixation frames evaluated per fixation.
- `Candidates per frame (每帧候选数)` (`spatial_shortlist_max_per_frame`): stepper range `1–16`, default `4`, capping how many spatial candidate regions are shortlisted per frame.
- `Minimum match score (最低匹配分)` (`matched_score_minimum`): stepper range `0.10–0.99` (step `0.05`, default `0.60`); matches below this score remain unmatched.
- `Lead margin (领先分差)` (`matched_margin_minimum`): stepper range `0.00–0.50` (step `0.02`, default `0.06`); minimum score lead required between the top AOI and runner-up AOI before flagging ambiguity.

To run batch mapping, check one or more recordings in the left `RecordList`, verify that at least one enabled AOI exists in `AOI library (AOI 库)`, and click `Run mapping · %1 recording(s) (运行映射 · %1 条录制)` (or `Map again · %1 recording(s) (重新映射 · %1 条录制)`). Progress percentage and ETA appear in the footer and in `Run Monitor (运行监控)`. Once finished, click `Review mapping results (复核映射结果)` or `Review (复核)` in the header to inspect attributions.

## AOI Review Page: Fixation Inspection and Low-Confidence Navigation

The `AOI Review (AOI 复核)` page lets you verify mapped fixations and refine AOI labels per recording. In the left rail, only recordings with completed AOI mappings are enabled, showing `Mapped · to review (已映射 · 待复核)` or `Reviewed · published (已复核 · 已发布)`. The header displays `VERSION (版本)` (e.g., `v1`), `FIXATIONS (注视点)` count, `LOW CONF (低置信度)` count, `AOI Define (AOI 定义)`, and `Manage versions… (管理版本…)`.

The center stage provides `Video source (视频来源)` (locked to sources that have an AOI mapping), overlay toggles (`Gaze (注视)`, `Gaze trail (注视轨迹)`, `Mapping masks (映射掩膜)`), `‹ Prev (‹ 上一个)` and `Next › (下一个 ›)` buttons, playback transport, and a 3-lane `Timeline (时间轴)` (`Fixation (注视点)`, `AOI`, and `Confidence (置信度)` with `High`, `Med`, `Low`, and `Manual` legend). The `AOI review (AOI 复核)` card shows the current fixation (`displayId · frameRangeText`), status badge (`OK`, `Needs review`, `Unmapped`, `Manual`, or `None`), match score, and review reason (such as `AOI scores too close`, `above cutoff`, or `below cutoff`). Use the `Low conf (低置信度)` range control (default `0.05`, range `0.01–0.50`) and its left/right arrows to jump between borderline fixations within that margin of each method's cutoff without altering underlying scores.

### Non-Destructive Revision Drafts and Publishing for Statistics

Edits on `AOI Review (AOI 复核)` use a non-destructive two-tier revision workflow so the parent automatic mapping version is never overwritten. To edit a fixation, select a target AOI card in `AOI library (AOI 库)` (or press `↑`/`↓`) and click `Confirm AOI (确认 AOI)` (`Enter`/`Return`), or press number keys `1–9` to assign the corresponding AOI immediately. Click `Delete AOI (删除 AOI)` (`Delete`/`Backspace`/`D`) to unassign the current fixation, or `Restore auto (恢复自动)` to revert to the automatic decision; `Left`/`Right` step between fixations and `Space` toggles playback.

Each single-fixation action immediately writes a durable staged decision draft while keeping all unedited fixations on their automatic assignments (`Unedited fixations keep automatic AOI mapping (未编辑的注视点保留自动 AOI 映射)`). If staged object-level batch drafts exist, click `Apply (应用)` next to the section title; you can also switch or remove versions via `Mapping version (映射版本)` and `Delete selected version (删除所选版本)` when multiple versions exist. When finished reviewing a recording, click `Confirm review complete (确认复核完成)` (or `Confirm new edits (确认新的修改)` after post-publish edits) in the footer. This commits staged decisions into an immutable child version (`Review complete (复核已完成)`), which the `Statistics (统计)` page reads as the authoritative effective AOI mapping.
