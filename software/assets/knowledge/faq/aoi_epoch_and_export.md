# AOI, Epoch, and Statistics Export FAQ

## AOI Define & Mapping

This section covers common guards, error messages, and mapping anomalies on `AOI Define (AOI 定义)` and `AOI Review (AOI 复核)`, including prerequisite checks, the Photo YOLO minimum photo count, missing SAM2 or vision model weights, and fixations falling into `Outside_AOI` or `UNMAPPED`. Before starting an AOI mapping run, ensure eye events are ready and check model status in `Settings > Model checkpoints (设置 > 模型权重)`.

### Prerequisite guard: eye events or external video sync required first

Where: In the recording list on `AOI Define (AOI 定义)`, a row shows `No events yet (尚无事件)`, `Ext · No events (外部 · 无事件)`, or `Events · No sync (事件 · 未同步)`; or clicking `Run mapping (运行映射)`, `Save AOI (保存 AOI)`, or the event picker shows `Define an AOI first (请先定义 AOI)`, `Check the recordings to map (勾选要映射的录制)`, or `The preview uses the Sync event projection (预览使用同步的事件投影)`.

Cause: Fixation-to-AOI mapping requires completed eye event detection (or device-native events). When mapping on an external camera video (`sync:...` source), time alignment and gaze transfer must also be completed first. In addition, mapping only runs on recordings whose checkboxes are ticked, and the AOI library must hold at least one enabled AOI (`Frame`, `Photo (照片)`, or `YOLO`).

How to fix:
1. If a recording has no usable events, open the `Events (事件)` page and run event detection (or verify device-native events).
2. If you want to define AOIs on an external camera video, complete time alignment and gaze mapping on the `Sync (同步)` page and create the external analysis source first.
3. Return to `AOI Define (AOI 定义)`, create and save at least one AOI, tick the target recordings in the left list, and click `Run mapping (运行映射)`. Note that on synced external sources, the preview event run is fixed to the projection saved during Sync.

Related pages: AOI Define (AOI 定义), Events (事件), Sync (同步)

### Photo YOLO requires at least two confirmed photos (photo_count < 2)

Where: Inside the `Add photo AOI (添加照片 AOI)` dialog, selecting `Photo-trained YOLO (照片 YOLO)` next to `Matching: (匹配方式：)` shows `Cannot select YOLO mode (无法选择 YOLO 模式)` or saving reports `"YOLO mode needs at least two confirmed photos."` (`YOLO 模式至少需要两张已确认的照片。`).

Cause: When the number of confirmed reference photos is `photo_count < 2` (0 or 1 confirmed photo), single-image training is disabled and the existing single-reference matching strategy is kept. Photo-trained YOLO (`CUSTOM_YOLO_SEG`) requires at least two confirmed PNG/JPEG reference photos of the same object taken from different angles or distances, each segmented and confirmed with SAM2.

How to fix:
1. In `Select reference images (选择参考图片)`, load two or more distinct PNG or JPEG photos of the object from varied angles and distances (content duplicates are skipped automatically).
2. Click `Edit AOI object (进行 AOI 物体编辑)` and use SAM2 to mark and confirm a valid mask for each photo until at least two photos reach `Confirmed (已确认)`.
3. If only one photo is available, switch `Matching: (匹配方式：)` to `Existing matching (single reference) (现有匹配（单参考）)` and select one confirmed photo as the standard reference before saving.

Related pages: AOI Define (AOI 定义)

### Errors: SAM2 unavailable, SAM2 segmentation failed, Fixation mapping unavailable, or missing checkpoints

Where: Clicking a paused video frame during SAM2 editing or clicking `Run mapping (运行映射)` on `AOI Define (AOI 定义)` raises `SAM2 unavailable (SAM2 不可用)`, `SAM2 segmentation failed (SAM2 分割失败)`, `Fixation mapping unavailable (Fixation mapping 不可用)`, `Fixation mapping failed (Fixation mapping 失败)`, or the guard `Add points on the video first (请先在视频上添加点)`.

Cause: Required local model checkpoints or third-party source packages are missing, unlinked, or failed verification, or `Save AOI (保存 AOI)` was clicked before SAM2 generated a candidate mask. Interactive Frame/Photo segmentation requires `sam2.1_hiera_tiny.pt` and the SAM 2 source package; V3 fixation mapping requires DINOv2 (`dinov2_vitb14_pretrain.pth`), SAM2 (`sam2.1_hiera_tiny.pt`), YOLO26n-seg (`yolo26n-seg.pt`), LightGlue/SuperPoint checkpoints, and their source packages. On hardware without CUDA or with low VRAM, the pipeline badge displays `V3 pipeline · CPU (Slow) (V3 管线 · CPU（较慢）)` or `V3 pipeline · Low VRAM (V3 管线 · 低显存)` and raises `Performance notice (性能提示)`.

How to fix:
1. Open `Settings > Model checkpoints (设置 > 模型权重)` and verify that DINOv2, SAM 2.1 Hiera Tiny, YOLO26n-seg, LightGlue, SuperPoint, and all `Third-party open-source libraries (外部开源依赖库)` show `Linked (已关联)` or `Ready (已就绪)`.
2. Click `Download (下载)` or `Batch download (批量下载)` for any `Missing (缺失)` items, or use `Scan folder… (扫描文件夹…)` to link files already downloaded on another machine.
3. On `AOI Define (AOI 定义)`, pause the video and click the target object so SAM2 produces a mask before saving; if your hardware triggers the slow-run warning, consider clicking `Use YOLO (改用 YOLO)` or checking GPU driver/PyTorch status in `Settings > GPU & hardware (设置 > GPU 与硬件)`.

Related pages: AOI Define (AOI 定义), Settings > Model checkpoints (设置 > 模型权重), Settings > GPU & hardware (设置 > GPU & hardware)

### Most fixations mapped to Outside_AOI or UNMAPPED

Where: After mapping finishes, opening `AOI Review (AOI 复核)` shows most fixations labeled `Outside_AOI` or `Unmapped (未映射)` (`UNMAPPED`), with a high `LOW CONF (低置信度)` count.

Cause: `Outside_AOI` means the fixation has valid gaze that falls outside all defined AOI masks, whereas `UNMAPPED` means no candidate passed the V3 decision thresholds or the fixation lacks a valid assignment. Default V3 parameters in `Mapping run (映射运行)` are `Minimum match score (最低匹配分)` = `0.60` (range `0.10–0.99`), `Lead margin (领先分差)` = `0.06` (range `0.00–0.50`), `Frame coverage (帧覆盖率)` = `25%` (`slow`, alongside `50%` / `medium` and `100%` / `fast`), and `Candidates per frame (每帧候选数)` = `4`. Low frame sampling, appearance shifts, or competing AOIs closer than `0.06` in score push fixations into `UNMAPPED`. In addition, an unreviewed mapping run (`AOI mapped`) stays pending until confirmed and published in `AOI Review (AOI 复核)`, so statistics still require a reviewed AOI revision.

How to fix:
1. In `AOI Define (AOI 定义)` under `Mapping run (映射运行)`, increase `Frame coverage (帧覆盖率)` from `25%` to `50%` or `100%`, and test lowering `Minimum match score (最低匹配分)` (e.g. from `0.60` to `0.50`) or `Lead margin (领先分差)` before re-running.
2. When object viewpoint changes strongly across the recording, use a Photo YOLO AOI with at least 2 multi-angle reference photos instead of a single frame reference.
3. Open `AOI Review (AOI 复核)`, inspect flagged fixations using the previous/next low-confidence navigation buttons, manually assign or clear labels, and publish the reviewed version (`Reviewed / 已复核`).

Related pages: AOI Define (AOI 定义), AOI Review (AOI 复核)

## Epoch & GPS

This section covers errors and workflow blocks in `Frame Epoch`, `GPS Epoch`, `Generate intervals from markers (按标记生成区间)`, and `Epoch Review (Epoch 复核)`, including invalid frame ranges, overlapping intervals, revision locks, stale marker previews, and missing or shifted offline basemaps. Ensure project-wide factors and levels are defined before labeling or drawing geofences.

### Errors: Invalid Epoch frame range, Epoch label intervals overlap, or Epoch intervals overlap

Where: Saving a manual interval on `Frame Epoch` or previewing/saving marker-generated intervals raises `Invalid Epoch frame range (Epoch 帧区间无效)`, `Epoch label intervals overlap (Epoch 标签区间重叠)`, `Epoch intervals overlap (Epoch 区间重叠)`, or the guard `Fix the frame range (请修正帧范围)`.

Cause: `Invalid Epoch frame range` occurs when `START FRAME (起始帧)` is greater than `END FRAME (结束帧)`, or when `END FRAME` exceeds the recording's last frame index (note that marker rules include the `START` frame and exclude the `END` frame). `Epoch label intervals overlap` and `Epoch intervals overlap` occur when the new interval intersects an existing saved interval under the same label or timeline rules.

How to fix:
1. Check `START FRAME (起始帧)` and `END FRAME (结束帧)` so that start is not after end and end is at or below the recording's last frame; click `Current (当前帧)` to pull the paused frame index directly.
2. Inspect the timeline and `Saved epochs (已保存的 Epoch)` list to adjust overlapping boundaries or delete duplicate intervals.
3. When generating intervals from markers, verify `Commit mode (提交模式)`: choose `Append non-overlapping intervals (追加不重叠区间)` to keep existing intervals, or `Replace a generated batch (替换指定生成批次)` to overwrite a prior generated batch.

Related pages: Frame Epoch, GPS Epoch

### Errors: Scene video changed, Epoch revision conflict, or Epoch cannot be confirmed yet

Where: Editing intervals, running marker generation, or clicking `Mark recording complete (标记录制已完成)` triggers `Scene video changed (场景视频已变更)`, `Epoch revision conflict (Epoch 修订冲突)`, `Experiment design version conflict (实验设计版本冲突)`, `Epoch cannot be confirmed yet (Epoch 还不能确认)`, or `Recording is locked (录制已锁定)`.

Cause: `Scene video changed` is raised when the current video's SHA-256 hash or `total_frames` no longer matches the saved Epoch revision. Revision conflicts appear when a recording is already finalized (`FINALIZED`) or when the UI holds an older design/section revision. `Epoch cannot be confirmed yet` occurs when no interval has been saved yet or an unsaved draft blocks completion.

How to fix:
1. If the recording is finalized and locked, click `Reopen (重新打开)` to return it to draft status before editing or generating marker intervals.
2. Save at least one manual interval (or compute and save geofence intervals on `GPS Epoch`) before clicking `Mark recording complete (标记录制已完成)`.
3. Save or discard any unsaved Epoch draft before switching analysis sources; if the underlying video file changed, create a fresh Epoch revision on the active source and publish it on `Epoch Review (Epoch 复核)`.

Related pages: Frame Epoch, GPS Epoch, Epoch Review (Epoch 复核)

### Marker file unreadable, MARKER_SIGNATURE_STALE, or incomplete rules

Where: Inside `Generate intervals from markers (按标记生成区间)`, the status banner reports `The marker file is unusable. Check it and load it again (标记文件不可用，请检查后重新载入)`, `Markers partly usable (标记部分可用)`, missing rule fields, or saving fails with `MARKER_SIGNATURE_STALE`.

Cause: Imported `.csv` or `.json` marker files that fail parsing, lack valid columns, or contain out-of-range frame numbers (must be whole numbers from `0` to `maxFrame`) are flagged as unusable or partially usable. Incomplete rules missing a `START code (START 代码)`, `END code (END 代码)`, or `Factor (因子)`/`Level (水平)` cannot generate a preview. `MARKER_SIGNATURE_STALE` occurs when markers, pairing rules, ignored codes, or the active Epoch revision changed after the preview was built.

How to fix:
1. Verify that the `.csv` or `.json` file is valid UTF-8 with integer frame numbers between `0` and the last video frame; fix or delete invalid rows in the `Marker source (标记来源)` table.
2. In `Define rules (定义规则)`, ensure every rule has a `START code`, `END code`, and valid Factor/Level, then click `Save rules (保存规则)` so the unsaved warning clears.
3. On `Preview & save (预览与保存)`, save or cancel any pending manual interval draft first, click `Generate preview (生成预览)` again to refresh the signature, and then click `Save generated intervals (保存生成区间)`.

Related pages: Frame Epoch

### GPS offline basemap missing, blank map, or track misalignment

Where: Opening `GPS Epoch` shows a blank map background with no road or satellite tiles, the GPS track is shifted tens to hundreds of meters away from roads, or clicking a track point reports `"Video frames of this recording are not loaded yet"` or `"This GPS point has no matching frame in this video."`

Cause: HMET Analyzer renders maps strictly offline without fetching tiles from online servers. A blank map means no imported `.mbtiles` file covers the track's geographic bounds and zoom levels (zoom `10–17` is recommended for driving), or the file uses unsupported vector tiles (`.pbf`, vector MBTiles, PMTiles) instead of raster tiles. Road misalignment occurs when Chinese web maps in GCJ-02 or BD-09 coordinates (AMap, Baidu, Tencent) are used alongside WGS-84 GPS tracks.

How to fix:
1. Open `Settings > Storage (设置 > 存储)` and use `Import basemap files… (导入底图文件…)` under `Imported basemaps (已导入的底图)` to import raster `.mbtiles` files (PNG, JPEG, or WebP tiles in Web Mercator `EPSG:3857`), then tag each file as `Street map (道路图)` or `Satellite (卫星)`.
2. Build compliant offline tiles in QGIS (`Generate XYZ tiles (MBTiles)`) from OpenStreetMap (Geofabrik), Sentinel-2, Landsat, or GSI data, and avoid GCJ-02 or BD-09 tile sources.
3. On `GPS Epoch`, click `Fit (适应)` to center the track; if clicking a track point shows a missing-frame notice, wait for video loading to finish or check whether that timestamp falls outside the linked video.

Related pages: GPS Epoch, Settings > Storage (设置 > 存储)

## Statistics & Export

This section explains stage-blocking errors in `Statistics & export settings (统计导出设置)` and `Export preview (导出预览)`, rebuilding legacy `analysis-dataset/v2` datasets to `v3`, resolving stale validation or frame-index mismatches, and interpreting `MISSING` or `NOT_APPLICABLE` cell statuses and pupil change rate units. Before exporting `Analysis-ready` or `Psychology Wide` tables, verify that all included recordings show `Ready` across events, sync, AOI review, and published epochs.

### Errors: Statistics source unavailable or Not enough data for statistics

Where: On the `Data sources (数据来源)` or `Dataset (数据集)` step of `Statistics & export settings (统计导出设置)`, recordings show `Blocked (受阻)` or running statistics raises `Statistics source unavailable (统计来源不可用)` or `Not enough data for statistics (统计数据不足)`.

Cause: Every included recording must be `READY (就绪)` across all prerequisite stages: usable eye events (`Events`), a valid analysis source matching the snapshot (`Sync / Source`), and published Epoch intervals (`Epoch Review`, as `Draft` blocks eligibility). Computing AOI metrics additionally requires a reviewed and published AOI mapping (`Reviewed / 已复核`) on the **same** selected analysis source; if the reviewed mapping belongs to another source (`Other source / 其他数据源`), AOI metrics remain blocked on the current source. Group statistics also require at least two compatible materialized participant datasets.

How to fix:
1. Check the `Eligibility & Blocking Stage (资格与受阻阶段)` column in `Data sources (数据来源)` and use `Go to Events (前往事件)`, `Go to Sync (前往同步)`, or `Go to Epoch (前往 Epoch)` to finish missing stages.
2. Confirm that Epoch intervals are published (`Published / 已发布`), and for AOI metrics, verify that `AOI Review (AOI 复核)` is published on the active video source.
3. Click `Refresh status (刷新状态)`, tick at least one ready recording (`Select all ready / 全选就绪项`), and select at least one metric in `Conditions & metrics (条件与指标)`; for group comparisons, materialize datasets for at least two participants.

Related pages: Statistics & export settings (统计导出设置), Epoch Review (Epoch 复核), AOI Review (AOI 复核)

### Error: Legacy dataset needs rebuilding (LEGACY_DATASET_REBUILD_REQUIRED)

Where: Exporting an `Analysis-ready` or `Psychology Wide` (`analysis_wide`) output from `Export preview (导出预览)` raises `Legacy dataset needs rebuilding (旧版数据集需要重建)` with code `LEGACY_DATASET_REBUILD_REQUIRED`.

Cause: Immutable `analysis-dataset/v2` datasets lack the canonical `v3` cell-level summary tables and finalized event/calibration/validity metadata required for `Analysis-ready` and `Psychology Wide` projections. To prevent legacy frame-expanded figures or placeholder zeros from being mislabeled as `v3` outputs, `v2` datasets can only be exported as `Fully Long` (`fully_long`) interchange data.

How to fix:
1. If you only need archival interchange rows from the legacy artifact, select the `Fully Long` interchange export option.
2. To generate `v3` `Analysis-ready`, `Psychology Wide` (`analysis_wide.csv` / `analysis_wide.parquet`), and `analysis.sps` outputs, return to the `Dataset (数据集)` step in `Statistics & export settings (统计导出设置)`.
3. Verify the included recordings and metrics, then click `Materialize dataset (生成数据集)` to build a new `v3` dataset from the saved recipe before exporting again.

Related pages: Statistics & export settings (统计导出设置), Export preview (导出预览)

### Errors: Statistics validation expired or Statistics frame index incompatible

Where: Previewing, validating a recipe, materializing a dataset, or exporting raises `Statistics validation expired (统计验证已过期)`, `Statistics frame index incompatible (统计帧索引不兼容)`, `Statistics metric unavailable (统计指标不可用)`, or `Statistics schema incompatible (统计结构不兼容)`.

Cause: `Statistics validation expired` occurs when included recordings, selected metrics, or upstream Epoch/AOI/Event artifacts changed after the last validation pass. `Statistics frame index incompatible` occurs when the selected analysis source or frame timeline no longer matches the frozen snapshot's frame index. `Statistics metric unavailable` appears if a metric lacks its required source channel or does not support the chosen analysis unit (for example, `blink_rate_hz` supports `CELL_SUMMARY` only).

How to fix:
1. Open `Data sources (数据来源)` and click `Refresh status (刷新状态)` to re-verify all recording stages and source snapshots.
2. In `Conditions & metrics (条件与指标)`, inspect any metrics marked unavailable and deselect measures incompatible with your source channels or analysis unit.
3. Return to the `Dataset (数据集)` step, click `Generate preview (生成预览)` to run a fresh validation, and click `Materialize dataset (生成数据集)` before exporting.

Related pages: Statistics & export settings (统计导出设置), Export preview (导出预览)

### Why exported cells show MISSING or NOT_APPLICABLE (NO_SACCADE, PUPIL_VALIDITY_UNAVAILABLE, DIRECTED_EDGE_TABLE_USE_FULLY_LONG)

Where: In `Export preview (导出预览)` or exported `analysis_cells.csv` / `analysis_wide.csv` files, metric values are empty while `*_status` columns report `MISSING` or `NOT_APPLICABLE` with reason codes such as `NO_SACCADE`, `PUPIL_VALIDITY_UNAVAILABLE`, or `DIRECTED_EDGE_TABLE_USE_FULLY_LONG`.

Cause: HMET separates a true measured `0` from missing inputs (`MISSING`) and structurally inapplicable cells (`NOT_APPLICABLE`). If a cell has zero saccades, `saccade_count` is `0` while mean saccade metrics (`saccade_duration_mean_ms`, `saccade_amplitude_mean_deg`, `saccade_peak_velocity_mean_deg_s`) return `NOT_APPLICABLE` with `NO_SACCADE`. When per-eye pupil validity flags or occlusion status are absent, pupil metrics return `MISSING` with `PUPIL_VALIDITY_UNAVAILABLE`. When `aoi_transition_count` or `aoi_transition_probability` is requested in cell/wide tables, directed `from_AOI -> to_AOI` edges cannot fit into a single scalar cell, so those columns report `NOT_APPLICABLE` with `DIRECTED_EDGE_TABLE_USE_FULLY_LONG`.

How to fix:
1. Always read `*_status` and `*_missing_reason` alongside numeric columns and never replace `MISSING` or `NOT_APPLICABLE` with `0`.
2. Treat `NO_SACCADE` and `NO_POST_ONSET_FIXATION` as structural absence of events in that cell during statistical modeling.
3. For `PUPIL_VALIDITY_UNAVAILABLE` or `EFFECTIVE_FIXATION_AOI_UNAVAILABLE`, check that the recording includes pupil validity flags or a published `AOI Review` on the active source; to analyze directed AOI transitions, use `analysis_fully_long.csv` (or `analysis_long.csv`) in the export folder.

Related pages: Statistics & export settings (统计导出设置), Export preview (导出预览)

### Why pupil_change_rate_mean_mm_s uses mm/s with a ±20 ms blink-edge margin

Where: Selecting pupil measures in `Conditions & metrics (条件与指标)` or inspecting `data_dictionary.csv` and exported pupil metrics shows `pupil_change_rate_mean_mm_s` in `mm/s` and fewer valid samples near blinks across `pupil_mean_mm`, `pupil_sd_mm`, and `pupil_change_rate_mean_mm_s`.

Cause: `pupil_change_rate_mean_mm_s` (`Mean pupil change rate`) measures the mean absolute rate of pupil diameter change (`|Δp| / Δt`) in millimeters per second (`mm/s`) across contiguous valid sample pairs. To prevent eyelid-closure and reopening artifacts from distorting pupil size and derivative estimates, HMET excludes samples inside any blink interval expanded by a `±20 ms` blink-edge margin (`PUPIL_BLINK_MARGIN_US`), as well as samples flagged as occluded or source-invalid. Derivative pairs must also share the same eye mode (`L`, `R`, or `LR`) and have a gap no larger than `2.5 ×` the median sampling interval (`pupil_median_dt`).

How to fix:
1. Keep the `mm` and `mm/s` units when reporting pupil results and document the validity filtering plus `±20 ms` blink-edge margin in your methods.
2. If a cell reports `NO_CONTIGUOUS_PUPIL_PAIR` or `NO_VALID_PUPIL_SAMPLE`, inspect blink density, sample dropouts, or frequent switches between monocular and binocular tracking in that epoch.
3. If `PUPIL_VALIDITY_UNAVAILABLE` appears, verify that per-eye validity flags (`pupil_left_valid`, `pupil_right_valid`) are present in the imported recording.

Related pages: Statistics & export settings (统计导出设置), Export preview (导出预览)
