# Sync Page: Dual-Camera Temporal Alignment and Spatial Gaze Mapping

## Page Purpose, Recording Scope, and Workflow Overview

The `Sync (同步)` page aligns a head-mounted eye tracker's scene video (`Scene camera (场景相机)`) with an external fixed or action camera video (`External camera (外部摄像机)`) in time and transfers gaze coordinates into the external video for downstream `AOI Define (AOI 定义)`, `AOI Review (AOI 复核)`, `Epoch`, and `Statistics (统计)`. Researchers use this workflow when the head-mounted camera moves continuously with head turns, has a narrow field of view, or when fixations across multiple participants must be projected onto one shared stationary camera view.

In the left recording rail, checkboxes define the batch scope for `Run alignment (运行对齐)` and `Start mapping (开始映射)`, whereas clicking a row only switches the dual-video preview on the center stage. Each recording row displays its readiness status: `No ext video (无外部视频)`, `Ext video (外部视频)`, `Ext + Events (外部 + 事件)`, `Aligned · ready (已对齐 · 就绪)`, or `Ext synced (外部已同步)`. The header shows `TIME OFFSET (时间偏移)` in seconds (for example, `+1.234 s`), `GAZE TRANSFER (注视转移)` status (`Not run`, `Running`, `Completed`, `Failed`, `Cancelled`, or `Unavailable`), `Refresh (刷新)`, and `Manage versions… (管理版本…)`. The right inspector organizes operations into two collapsible workflow steps: Step 1 `Time alignment (时间对齐)` and Step 2 `Gaze mapping (注视映射)`.

## External Video Auto-Discovery and Manual Linking

When a recording is loaded, the engine checks for a matching external camera video according to `VideoPreferences`. With automatic discovery enabled (`auto_discover_external_video=True`, default), it scans the recording folder for video files whose extension-less basename matches the default fallback list—`sceneaction`, `actionview`, `action`, `external`, and `external_camera`—which can be customized in `Settings (设置)`.

If no matching file is found, the external video pane shows `No external camera video found (未找到外部摄像机视频)`; if a previously linked file was moved or deleted, it shows `The chosen video %1 can no longer be found (找不到之前选择的视频 %1)`. Click `Import external video… (导入外部视频…)` or `Choose again… (重新选择…)` to pick a local video file (supported extensions: `.mp4`, `.mov`, `.m4v`, `.avi`, `.mkv`, `.webm`, `.mpg`, `.mpeg`, `.ts`). The recording remembers the linked file path so it only needs to be selected once; when linked, floating `Change video (更换视频)` and `Remove link (取消关联)` pills appear in the bottom-right corner of the external pane.

## Step 1: Time Alignment and Drift Compensation

Step 1 `Time alignment (时间对齐)` runs the `motion_dtw` pipeline (motion feature extraction, coarse lag search, Dynamic Time Warping, and affine fitting) to compute the time offset and clock-rate ratio between both cameras and build a frame-to-frame correspondence table. Under `Alignment range (对齐范围)`, select `30 s`, `60 s`, `120 s`, or the default `Full (全程)`. The fixed-duration options (`30 s`, `60 s`, `120 s`) match only the start of the recording and extrapolate the rest, whereas `Full (全程)` matches across the entire video and is more reliable for long recordings.

When `Full (全程)` is selected, `Drift compensation (漂移补偿)` is shown (enabled by default) to correct slow clock differences (`action_time_per_scene_time`) between devices. In default preferences (`SyncPreferences`), the initial window is `15.0 s`, periodic checkpoints are enabled every `120.0 s`, and motion sensitivity is `min_motion_sigma=2.0`. Click `Run alignment (运行对齐)` (or `Re-run (重新运行)`) to execute. The `Alignment result (对齐结果)` card displays the status badge (`Aligning`, `Saving`, `Needs review`, or `Confirmed`), `Confidence (置信度)` percentage, and start shift plus drift in frames. Clean alignments save automatically and unlock Step 2; if manual review is needed or start frames were edited, click `Confirm & next (确认并下一步)` (or `Next: mapping (下一步：映射)` when already confirmed).

### Advanced Alignment Parameters and Manual Start Frames

Expand `Advanced alignment (高级对齐)` to configure four temporal alignment parameters before running:

- `Check interval (检查间隔)`: spacing between drift checkpoints across the recording, selectable as `2 min` (`120 s`, default), `5 min` (`300 s`), or `10 min` (`600 s`).
- `Check window (检查窗口)`: local window duration matched at each checkpoint, selectable as `15 s` (default), `10 s`, or `25 s`. When `Full (全程)` and `Drift compensation (漂移补偿)` are enabled, the initial alignment window also uses this setting (`15 s` by default).
- `Motion sensitivity (运动灵敏度)`: standard-deviation multiplier threshold (`min_motion_sigma`) for detecting camera motion events, selectable as `Standard 2.0σ (标准 2.0σ)` (`2.0`, default), `Sensitive 1.5σ (灵敏 1.5σ)` (`1.5`, helpful when camera motion is subtle), or `Relaxed 2.5σ (宽松 2.5σ)` (`2.5`, helpful when frames contain background noise).
- `Max offset (最大偏移)`: maximum start-time offset searched between the two videos, selectable as `30 s` (default), `60 s`, or `120 s`.

When visual motion cues are sparse or you want to specify the exact start pair manually, expand `Manual start frames (手动起始帧)` to enter `Scene start frame (场景起始帧)` and `External start frame (外部起始帧)`, or seek both panes to a shared event frame and click `Use current frames (使用当前帧)` before confirming.

## Sync Trust Bar and Dual-Video Preview Playback

The stage toolbar provides `Gaze (注视)`, `Trail (轨迹)`, and `Lock sync (锁定同步)` (on by default). The transport bar supports `Space` to play/pause, `Left`/`Right` to step frames, speed switching (`0.5×`, `1.0×`, `2.0×`), and timeline scrubbing. While `Lock sync (锁定同步)` is on and an alignment is present, both videos seek and play in lockstep; if playback drift reaches `15` frames or more, the controller re-seeks the external stream until drift settles below `5` frames. Turning `Lock sync (锁定同步)` off reveals an independent `External (外部)` control row (`Previous external frame (上一外部帧)`, `Next external frame (下一外部帧)`, an independent scrub bar, and `Frame %1 / %2 (第 %1 / %2 帧)`) for visual frame matching.

Whenever an alignment exists, the `Sync confidence (同步置信度)` bar (`SyncTrustBar`) appears below the transport bar to visualize alignment coverage and percentages along the scene timeline:

- `Verified (已验证)` (green): scene spans backed by matched feature intervals or checkpoints.
- `Estimated, review (估算值，需复核)` (grey): spans extrapolated or interpolated from the affine fit.
- `External frame frozen (外部帧冻结)` (red): spans where the frame map holds one external frame for more than `1.0 s` even though external footage exists.
- `No external video (无外部视频)` (muted border): spans outside the external camera's duration.

Click anywhere on the bar to jump both videos to that moment, or click `Next to check (下一个待检查)` to step in `60 s` increments through all `Estimated, review` and `External frame frozen` intervals for visual verification.

## Step 2: Spatial Gaze Mapping Modes and Input Events

Step 2 `Gaze mapping (注视映射)` unlocks once at least one checked recording has a confirmed time alignment. Before running, select an event source under `Input events (输入事件)` / `Event source (事件来源)`: either a completed `Event Run` from the `Events (事件)` page or vendor-native events (`gaze_samples.parquet`). If a recording has neither, a workflow guard prompts you to run event detection via `Go to Events (前往事件)`.

Under `Mapping method (映射方法)`, the recommended default is `Full-sample mapping (全样本映射)` (`cross_fixation_keyframe_mast3r`, marked `Recommended (推荐)`): fixations are computed via cross-fixation MASt3R keyframe matching (adjacent fixations within `1 s` reuse the MASt3R match using bidirectional optical-flow validation), saccades are transferred by formula, and every gaze sample is retained. Expanding `Other methods (其他方法)` exposes four alternatives:

- `Per-fixation keyframes (按注视点关键帧)` (`keyframe_mast3r`): full-sample output computed per fixation keyframe; slower.
- `Sample-wise MASt3R (逐样本 MASt3R)` (`samplewise_mast3r`): maps fixations only; slower.
- `Sample-wise + CoTracker (逐样本 + CoTracker)` (`visual_control_cotracker`): maps fixations only with CoTracker; highest time and memory cost.
- `Legacy anchor tracking (旧版锚点追踪)` (`legacy_anchor_tracking`): maps fixations only; retained for legacy result compatibility.

Selecting any of the last three methods (`samplewise_mast3r`, `visual_control_cotracker`, or `legacy_anchor_tracking`) displays the warning: `The selected method maps fixations only. Saccades get no coordinates. (所选方法只映射注视点，扫视不会获得坐标。)`

### Advanced Mapping Settings (MASt3R and Local RANSAC)

Expand `Advanced mapping (高级映射)` to adjust geometric fitting and MASt3R inference settings:

- `Local RANSAC threshold (局部 RANSAC 阈值)`: normalized local homography RANSAC inlier threshold, adjustable via slider from `0.010` to `0.050` (step `0.001`), with default `0.025`. Lower values enforce tighter geometric consistency at the risk of fewer inliers on large-parallax or low-texture frames.
- `MASt3R input size (MASt3R 输入尺寸)`: input resolution passed to MASt3R matching, selectable among `256 px (fastest, less accurate)`, `384 px (recommended)` (default), and `512 px`. `384 px` balances accuracy and runtime.
- `MASt3R precision (MASt3R 精度)`: selectable as `FP16 (recommended)` (default) or `FP32`. As noted in the UI, `FP16 needs an NVIDIA GPU; without one, FP32 is used. (FP16 需要 NVIDIA 显卡；没有时自动使用 FP32。)`

On CPU-only or low-tier hardware, clicking `Start mapping (开始映射)` opens a `Performance notice (性能提示)` confirmation overlay warning that execution will be slow before the job starts.

## Output Profiles, External Source Publishing, and Output Artifacts

Under `Output (输出)`, select the artifact profile for gaze transfer:

- `Result table (结果表)` (backend `preview`, default): writes mapping result tables only; fastest.
- `Result table + debug frames (结果表 + 调试帧)` (backend `results_only`): also saves frames for inspecting individual fixations.
- `Full QA (完整 QA)` (backend `standard`): also renders both scene and external overlay videos; slowest.

Click `Start mapping (开始映射)` (or `Start mapping (N)` / `Re-run mapping (重新运行映射)`). Checked recordings without a confirmed alignment are automatically skipped (`Skips N not aligned`). After gaze transfer finishes (`External gaze transfer completed`), the application automatically builds—or lets you trigger via `Create source (创建来源)` / `Rebuild source (重建来源)`—an immutable `sync:...` external analysis source (`Full external analysis source`) so `AOI Define (AOI 定义)`, `AOI Review (AOI 复核)`, `Epoch`, and `Statistics (统计)` can directly consume the external camera video and transferred gaze.

Artifacts are stored under the project's derived sync directory or the recording's `derived/sync/` folder: temporal alignment outputs `alignment_result.json` (with a `confirmed_` directory when confirmed), `frame_sync_map.csv`, `frame_sync_relations.csv`, and `frame_sync_map_metadata.json`; gaze transfer and published source outputs include `gaze_transfer_results.csv`, `fixation_transfer.csv`, `event_time_projection.csv`, `fixation_display_points.csv`, `fixation_summary.csv`, `temporal_alignment_snapshot.json`, `source_video_snapshot.json`, `mapping_provenance.json`, `manifest.json`, and the `READY` gate file (plus debug frames and `action_gaze_transfer_display.mp4` when enabled by the output profile). Use `Manage versions… (管理版本…)` in the header to inspect or remove saved alignments and synced datasets.
