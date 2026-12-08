# Data Files, Column Names, and Units

This page answers questions of the form "which file and column holds a value, and in what unit". The full column list, types, and join rules are in `docs/DATA_FORMAT.md`.

## Units and origin of gaze coordinates

Gaze coordinates are scene-video pixel coordinates in the columns `gaze_x_px` and `gaze_y_px`, unit `px`. The coordinate space is fixed as `scene_camera_raw_pixel`: the origin is the top-left corner of the scene video frame, `x` grows to the right and `y` grows downward.

- `gaze_in_bounds` is true when the sample is valid and lies inside the frame (`0 ≤ x ≤ width`, `0 ≤ y ≤ height`).
- The 3D gaze directions `left_gaze_direction_{x,y,z}` and `right_gaze_direction_{x,y,z}` are dimensionless direction vectors; the combined 3D gaze point `combined_gaze_point_{x,y,z}_mm` is in `mm` in the scene camera's 3D coordinates, not world coordinates.
- The angular-velocity I-VT on the Events page computes angular speed (`deg/s`) from the 3D direction vectors, not from pixel coordinates.

## What each timestamp column means

`gaze_samples.parquet` holds three kinds of time:

| Column | Unit | Meaning |
| --- | --- | --- |
| `source_timestamp_ms` | ms | Device clock time from the raw export |
| `t_session_us` | µs | Session time with scene video frame 0 as zero; may be negative; alignment and events inside the software use it |
| `scene_frame_timestamp_ms`, `scene_frame_time_us` | ms, µs | Time of the scene video frame matched to this sample (device clock, session time) |

- `scene_frame_index` is the matched video frame number, starting at 0; `frame_mapping_method` records how it was matched, and `unmapped` means no frame matched and the frame columns are empty.
- The video frame time table is `source/video_timestamp.csv` with two columns, `timestamp` (device clock, ms) and `frame_index`.
- The software never assumes a fixed 120 Hz sampling rate or 30 fps frame rate; it always computes from the actual timestamps.

## Which column holds pupil diameter

Pupil diameter is in the `left_pupil_size_mm` and `right_pupil_size_mm` columns of `gaze_samples.parquet`, unit `mm`, calibrated by the device rather than in pixels. When the device gives no value or is not calibrated, the columns are empty (Parquet `NULL`, empty CSV cell), never 0.

Pupil metrics in the statistics export (for example `pupil_change_rate_mean_mm_s`) are computed from these columns; see `software/statistics_and_export.md` and `eye_tracking/pupillometry.md` for the definitions.

## Event tables and exported CSV columns

Each event detection run writes to `recordings/<recording ID>/derived/events/<event run ID>/`:

- `events.parquet`: one row per fixation, saccade, or blink. `event_type` is `fixation`, `saccade`, or `blink`; `onset_us`, `offset_us`, and `duration_us` are session time (µs); `start_sample_id` and `end_sample_id` are the first and last sample numbers.
- `sample_membership.parquet`: which event each sample belongs to (`sample_id`, `event_id`, `event_type`). Use this table to go from events to samples; do not assume every sample between `start_sample_id` and `end_sample_id` belongs to the event.
- `fixations.csv`: `duration_ms` (ms) and the fixation position `position_x`, `position_y`; the position's coordinate space and unit are in the `position_coordinate_space` and `position_unit` columns.
- `saccades.csv`: amplitude `amplitude` and peak velocity `peak_velocity`, with their units in `amplitude_unit` and `peak_velocity_unit`.
- `blinks.csv`: `onset_us`, `offset_us`, `duration_ms`.

In the raw fields of AIS device events (columns starting with `vendor_`), duration is in `ms`, amplitude in `deg`, and velocity in `deg/s`; for other devices the import adapter defines the units.

## Sample numbers and raw row numbers

- `sample_id` counts from 0 without gaps and keeps the raw file's row order; import never sorts, deduplicates, or drops rows.
- `source_row_number` is the sample's row in the raw gaze CSV (from 0, header excluded), for tracing back to the raw data.
- `(recording_id, sample_id)` identifies a sample uniquely.

## Where preprocessed data is stored

Preprocessing never changes `gaze_samples.parquet`. Its result is saved as `derived/preprocessing/<run ID>/gaze_samples_processed.parquet` with these added columns:

- `gaze_x_processed_px`, `gaze_y_processed_px`: processed coordinates (px)
- `preprocess_valid`: whether the sample is valid after processing
- `preprocess_reason`: why it is invalid or changed: `gaze_invalid`, `gaze_invalid_raw`, `device_blink`, `out_of_frame`, or `interpolated`
- `interpolated`: whether the sample was filled by interpolation

## How missing values are stored

A missing value is `NULL` in Parquet, `null` in JSON, and an empty cell in CSV. The number `0`, the boolean `false`, and the enum value `unknown` each carry their own meaning and never stand for missing data. For example, an uncalibrated pupil diameter, an unmatched video frame, and an event confidence the algorithm did not give all stay empty.

If required files are missing, identities are invalid, or there are no valid samples, the import fails; the software does not invent zero timestamps or zero coordinates.

## Columns of experiment markers

Experiment markers are stored in `derived/mk/r/<revision ID>/markers.parquet`; `derived/mk/active.json` names the active revision, and the raw marker CSV is kept under `raw/`. Common columns:

- `marker_code`, `marker_label`: marker code and display text (AIS `event_name`, `event_value`)
- `origin`: where it came from: `import`, `manual`, or `backfill`
- `frame_idx`: the matched video frame number, empty when not matched
- `raw_time_value`, `raw_time_unit`, `raw_clock_domain`: raw time value, unit (`s`/`ms`/`us`/`ns`), and clock domain
- `tombstone`: logical deletion flag; deleted markers are not physically removed
