# Event Detection and Video Sync Troubleshooting

## Event Detection and Preprocessing Issues

Issues in this category occur on the Events page when running "Recompute" or switching to "Device native". They cover zero or very few detected fixations, fixations that break into fragments or merge together, missing device-native events or retired pixel-threshold detectors, and preprocessing errors caused by absent device blink labels, out-of-frame flags, or missing gaze files.

### Event detection returns zero or very few fixations

Where: After running detection on the Events page, the `FIXATIONS` counter stays at 0 or very low, or status messages report "Unusually low fixation count ({fix_cnt})" or "No valid gaze data available".

Cause: Head-mounted wearable eye trackers carry higher angular noise and head-motion jitter than chin-rest screen trackers. If "Velocity threshold" is set too low (such as `30 deg/s` instead of the page's wearable default of `100 deg/s`), normal head/eye jitter exceeds the cutoff and splits fixations below the "Min fixation" duration (`60 ms` default). Enabling "Remove device-labelled blinks" or "Remove gaze outside the frame" with an overly large "Blink margin" can also discard most valid samples.

How to fix:
1. On the Events page, confirm the detector is "3D Angular Velocity I-VT" and raise "Velocity threshold" back to `100 deg/s` (selectable range `5–1000 deg/s`, step `5 deg/s`) or higher (`120–150 deg/s`) for noisy recordings.
2. Open "Preprocessing" to inspect the validity switches: temporarily turn off "Remove gaze outside the frame" and reduce "Blink margin" if large intervals around blinks are being cut.
3. Check the valid-sample share on the Overview page or recording list; if gaze validity is sufficient, check the recordings and click "Detect events" again.

Related pages: Events, Overview

### Fixations are overly fragmented or merged together

Where: On the Events page timeline and "Fixation duration" histogram, fixations either break into many short fragments with a low median duration or merge into abnormally long spans missing expected saccades.

Cause: Over-fragmentation happens when the velocity threshold is too low for sensor noise or brief tracking dropouts split single fixations. Over-merging happens when the velocity threshold is too high so small saccades fail to trigger, when "Min fixation" is set improperly, or when an overly wide smoothing window blunts saccade velocity peaks.

How to fix:
1. To fix fragmented fixations, raise "Velocity threshold" slightly, enable "Smoothing" under "Preprocessing" (options: `Moving average`, `Median`, `Savitzky-Golay`, `Heuristic peak filter`, or `One Euro filter`), and enable "Gap interpolation" (`Linear` or `Cubic spline`, default maximum gap `100 ms`) to bridge short dropouts.
2. If `Savitzky-Golay` fails with "Savitzky-Golay has no continuous data within this window" or polynomial order errors, increase "Window length" (default `20 ms`) or lower "Polynomial order".
3. To fix merged fixations, lower "Velocity threshold" from high values back toward `100 deg/s` or below, shorten the smoothing window (or turn smoothing off), and verify "Min fixation" (default `60 ms`, valid range `1–10000 ms`).

Related pages: Events

### Vendor native events unavailable or pixel-based ivt_spatial cannot start new runs

Where: On the Events page, switching "Event source" to "Device native" shows no available events or raises "Event sources failed to load.", or the "Detector" selector no longer offers the legacy pixel-based `ivt_spatial` detector for starting a new run.

Cause: Device-native event conversion requires vendor columns in `gaze_samples.parquet` (`sample_id`, `t_session_us`, `vendor_event_type`, `vendor_event_number_raw`). Exports without vendor event labels (or custom-imported devices) cannot provide native events. Furthermore, all new detections use the `deg/s` 3D angular velocity detector (`ivt_angular`); legacy `ivt_spatial` runs remain viewable in "Event run" but cannot initiate new runs.

How to fix:
1. When native events are absent, set "Event source" to "Recompute" and run "3D Angular Velocity I-VT" to generate fixations and saccades.
2. To inspect historical pixel-based runs, pick the existing run from the "Event run" dropdown at the top of the stage without starting a new detection.
3. If `3D Angular Velocity I-VT` reports "This recording lacks fields required by the algorithm" or empty fields, verify on the Overview page that 3D gaze direction columns or a scene camera calibration file were imported.

Related pages: Events, Overview

### Missing gaze data or blink and out-of-frame labels block preprocessing

Where: Selecting a recording or starting detection on the Events page shows "No gaze data", "This recording has no device blink labels. Turn off blink removal and try again.", or "This recording does not show which gaze points are outside the frame. Turn off their removal and try again."

Cause: Either the recording has no valid `gaze_samples.parquet` rows, or the imported device data lacks explicit blink-label or out-of-frame columns while the corresponding validity filter toggles remain enabled.

How to fix:
1. Open "Preprocessing" > "Validity filter" on the Events page and turn off "Remove device-labelled blinks" and/or "Remove gaze outside the frame" according to the message, then click "Detect events" again.
2. If the recording reports "No gaze data" or "gaze_samples.parquet missing", return to Data Import to confirm the recording was imported cleanly and contains valid gaze samples.

Related pages: Events, Data Import

## External Camera Discovery and Temporal Alignment

Issues in this category arise on the Sync page and under the external camera discovery settings on the Settings page. They involve missing or ambiguous external camera videos during folder scanning, failed lag scans or DTW temporal alignment, low confidence requiring manual review, and clock drift or insufficient motion under the `min_motion_sigma` checkpoint threshold.

### External camera video not auto-discovered or missing

Where: The Sync page displays "No external camera video found", "Find the external camera video", or status "No ext video", or picks an unexpected video when multiple candidate files exist in the recording folder.

Cause: Auto-discovery scans each recording's `source/` subfolder before its root for `.mp4`, `.mov`, and `.m4v` files (case-insensitive) matching stems in priority order: `sceneaction`, `actionview`, `action`, `external`, `external_camera`. Files with other names, unsupported extensions, or located outside the recording directory are skipped; disabling "Auto-discover external camera video" or clearing "External video search basenames" in Settings also disables discovery. Multiple matching videos mark the folder as ambiguous.

How to fix:
1. On the Sync page, click "Choose video…" or "Import external video…" to link the external video file manually, or bind it under "External video" using "Bind extra data…" on the Overview page.
2. To enable automatic matching in batch workflows, open Settings > "Video decoding & External camera", enable "Auto-discover external camera video", and list your custom filename stems (comma-separated, extensionless, highest priority first) in "External video search basenames".
3. Keep external videos in `.mp4`, `.mov`, or `.m4v` format inside `source/` and avoid leaving multiple competing candidate files in the same recording folder.

Related pages: Sync, Settings, Overview

### Temporal sync alignment failed or requires review

Where: Clicking "Run alignment" in step 1 of the Sync page fails with "Video sync failed", reports "No usable temporal overlap was found during the lag scan." or "DTW could not construct a valid path around any coarse lag.", enters "Needs review" ("Review the alignment, then confirm it"), or blocks confirmation with "Cannot confirm: the actual FPS of both videos is required."

Cause: The clock offset between scene and external videos exceeds "Max offset" (default `30 s`), a partial "Alignment range" (`30 s`, `60 s`, or `120 s`) misses overlapping motion, repetitive motion produces ambiguous lag peaks (`multiple_temporal_peaks_or_directions_have_similar_scores`), or FFmpeg/ffprobe cannot read actual video FPS.

How to fix:
1. Set "Alignment range" to "Full" and increase "Max offset" under "Advanced alignment" from `30 s` to `60 s` or `120 s`, then click "Run alignment" again.
2. If automatic search fails due to large offsets or static scenes, scrub both videos to a shared visible event under "Manual start frames", click "Use current frames", and click "Confirm & next".
3. If actual FPS cannot be read, check video integrity and verify FFmpeg/ffprobe availability in Settings.

Related pages: Sync, Settings

### High clock drift or insufficient motion under min_motion_sigma

Where: Temporal alignment reports a large drift ("Start shift ... frames · drift ... frames"), synchronized playback repeatedly re-seeks to catch up, or drift checkpoints fail to lock in long recordings.

Cause: Independent camera clocks drift slowly over long sessions. Without "Drift compensation" enabled, extrapolating from a single start offset causes progressive desync. When "Drift compensation" is on, the aligner samples windows at each "Check interval" (`2 min`, `5 min`, `10 min`) of length "Check window" (`10 s`, `15 s`, `25 s`) and skips windows whose motion energy falls below the `min_motion_sigma` threshold (`Standard 2.0σ`, `Sensitive 1.5σ`, or `Relaxed 2.5σ`). Playback corrects drift whenever divergence reaches 15 frames.

How to fix:
1. Enable "Drift compensation" and set "Alignment range" to "Full" for multi-minute recordings.
2. In low-motion recordings where checkpoints are skipped, open "Advanced alignment" and change "Motion sensitivity" from `Standard 2.0σ` to `Relaxed 2.5σ` (or increase "Check window" to `25 s`) so more intervals qualify as drift anchors.
3. After alignment finishes, use the trust bar to jump to review segments and play both videos with "Lock sync" on to confirm visual alignment.

Related pages: Sync

## Spatial Gaze Transfer and Performance Issues

Issues in this category occur in step 2 ("Gaze mapping") of the Sync page and when publishing the immutable full external analysis source. They cover unavailable mapping environments or locked prerequisite steps (`GAZE_TRANSFER_UNAVAILABLE`), spatial transfer or frame-mapping failures (`GAZE_TRANSFER_FAILED`, `FRAME_MAPPING_FAILED`), and slow execution or GPU out-of-memory errors.

### Spatial gaze transfer unavailable (GAZE_TRANSFER_UNAVAILABLE)

Where: Step 2 on the Sync page remains locked or reports "Finish time alignment first", "Detect events first", "The mapping environment is unavailable." (`GAZE_TRANSFER_UNAVAILABLE`), "An accepted affine time map is required before gaze transfer.", or "FFmpeg unavailable".

Cause: Spatial gaze transfer requires an available event source (vendor native or a completed Event Run), a confirmed time alignment from step 1, and verified model weights and runtime tools (MASt3R, plus CoTracker when a CoTracker mapping mode is chosen, and FFmpeg/ffprobe).

How to fix:
1. If prompted "Detect events first", click "Go to Events" to run event detection on the checked recordings, or select an available run under "Input events" > "Event source".
2. Run step 1 time alignment and click "Confirm & next" to unlock step 2.
3. If the mapping environment is unavailable, open Settings to verify that required weights under "Model checkpoints" (MASt3R, and CoTracker if used) are downloaded and valid, and check FFmpeg status under "Third-party open-source libraries".

Related pages: Sync, Events, Settings

### Spatial gaze transfer or frame mapping failed (GAZE_TRANSFER_FAILED and FRAME_MAPPING_FAILED)

Where: Clicking "Start mapping" or loading the external gaze overlay fails with `GAZE_TRANSFER_FAILED` ("Gaze transfer failed" / "Mapping failed: {text}") or `FRAME_MAPPING_FAILED` ("Frame mapping failed"), or warns "The {label} video FPS no longer matches this alignment. Run alignment again." or "Cannot create the full external analysis source".

Cause: After time alignment was saved, one of the video files changed in FPS, frame count, or file identity; the selected event source is missing or invalid; `gaze_samples.parquet` lacks required fields; or publishing the immutable external analysis source failed its final verification gate.

How to fix:
1. If FPS or frame-count mismatch warnings appear, return to step 1 on the Sync page, click "Run alignment" again, and confirm the updated frame map before re-running mapping.
2. Verify that the chosen "Input events" source is still valid and that neither the scene video nor the external video has been modified or moved on disk.
3. Once mapping completes, verify that the external analysis source builds cleanly; if needed, click "Create source" or "Rebuild source" and check detailed task logs in Run Monitor.

Related pages: Sync, Run Monitor

### Sync mapping runs slowly or triggers GPU out-of-memory

Where: Before starting mapping, a dialog shows "Performance notice" ("Current hardware does not meet the requirements; running will be very slow."), or mapping fails with CUDA out-of-memory errors or stalls while cancelling ("Still cancelling: the current step has not returned. Loading a model can take a minute").

Cause: The default "Full-sample mapping" (`cross_fixation_keyframe_mast3r`) uses `384 px` input size and `FP16` precision. Switching to heavier modes such as "Sample-wise MASt3R" (`samplewise_mast3r`) or "Sample-wise + CoTracker" (`visual_control_cotracker`), raising input size to `512 px`, choosing `FP32`, or selecting "Full QA" output (which renders both overlay videos) drastically increases compute time and VRAM usage, especially below `5800 MiB` (or `3800 MiB`) VRAM or without CUDA.

How to fix:
1. Keep "Mapping method" on the recommended "Full-sample mapping" (`cross_fixation_keyframe_mast3r`) instead of "Sample-wise MASt3R" or "Sample-wise + CoTracker".
2. Under "Advanced mapping", keep "MASt3R input size" at `384 px (recommended)` or drop it to `256 px (fastest, less accurate)`, and keep "MASt3R precision" at `FP16 (recommended)` on NVIDIA GPUs to cut VRAM usage.
3. Set "Output" to "Result table" to skip overlay video rendering, and close other GPU-heavy applications before clicking "Start mapping".

Related pages: Sync, Settings, Run Monitor
