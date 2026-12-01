**English** · [简体中文](DATA_FORMAT.zh-CN.md)

# HMET Standard Data Format

HMET Analyzer converts raw exports from different head-mounted eye trackers into a single canonical format on which video synchronisation, event detection, AOI mapping, epoch labelling, and statistical export all run. This document specifies the tables, field types and units, cross-table relationships, and missing-data rules.

**Versions:** Gaze samples and gaze event schemas are version `1.0.0`; experiment marker schema is version `1`. AIS export format `2.1.0` and AIS adapter `1.2.0` are independent versions and must not be conflated. Executable code definitions remain authoritative for exact column order and Arrow types ([Section 10](#10-executable-schemas-and-new-device-adapters)).

## 1. Overview of files

| Data | File(s) | Contents |
| --- | --- | --- |
| Gaze samples | `gaze_samples.parquet` | One row per gaze sample: timestamps, scene coordinates, validity, frame link, pupil size, 3D gaze, vendor event projection |
| Frame timestamps | `source/video_timestamp.csv` | Device-clock timestamp of every frame in the scene video |
| Gaze events | `events.parquet`, `sample_membership.parquet` | `fixation` / `saccade` / `blink` events and sample-to-event membership |
| Event CSV views | `fixations.csv`, `saccades.csv`, `blinks.csv` | Tabular CSV projections of detected or native gaze events |
| Experiment markers | `markers.parquet` | Versioned experiment markers |
| Metadata | `project.json`, `manifest.json`, `data_management_index.json` | Project/recording identity, provenance, version history, and lineage index |

## 2. Project layout and source immutability

```text
<project>/
  project.json                       # project identity (authoritative even if folder was renamed)
  derived/
    data_management_index.json       # project-level lineage cache for Data Management drawer
  recordings/<recording_id>/
    manifest.json                    # recording status, adapter & version, source summary
    import_run.json                  # import provenance
    source_files.json                # input file inventory: path, size, type, SHA-256 status
    media_links.json                 # video link manifest: target path, link status, hash status
    source/
      video_timestamp.csv            # frame table: timestamp (ms), frame_index (both int64)
      sceneview.mp4                  # scene video entry (relative symbolic link)
    gaze_samples.parquet             # canonical gaze sample table
    derived/                         # created per run; omitted if a step has not executed
      preprocessing/<run_id>/        # run.json, gaze_samples_processed.parquet
      events/<event_run_id>/         # run.json, events.parquet, sample_membership.parquet,
                                     # gaze_samples_labeled.parquet, fixations/saccades/blinks.csv
      mk/active.json                 # points to active marker revision per reference source
      mk/r/<revision_id>/            # manifest.json, markers.parquet, diagnostics.json, raw/
```

- **Read-only source policy:** Videos are never re-encoded and source CSVs are never modified.
- **Import mechanism:** Videos are linked via relative symbolic links to original recordings; CSV and JSON metadata are copied as verified snapshots. Windows Developer Mode (or symlink privilege) is checked before creating a project.
- **Portability & backups:** Move the project together with its source recordings to keep relative links valid. Unknown binary files over `64 MiB` are rejected prior to import.
- **Source hashes:** SHA-256 hashes in `source_files.json` describe snapshot files. `manifest.json -> source_summary.source_hash_sha256` records the full source archive hash (`null` / `pending` until full verification completes).
- **File formats:** Parquet holds strictly typed canonical tables; CSV exports are UTF-8 with headers and RFC-4180 quoting; JSON holds run parameters and provenance.
- **Frame timestamps:** `frame_index` increases contiguously from `0`; `timestamp` is in device-clock milliseconds and must be non-decreasing (duplicates allowed under quantisation, never mixed with UTC/LSL/GPS).

## 3. Global conventions

| Aspect | Rule |
| --- | --- |
| Row order | `gaze_samples.parquet` preserves raw sample row order (`sample_id` contiguous from `0`); no sorting, deduplication, or row dropping. |
| Sample identity | `(recording_id, sample_id)` uniquely identifies a sample; `source_row_number` traces back to the source CSV. |
| Session clock | Integer microseconds (`us`) relative to canonical scene frame 0 (negative values allowed). AIS: `t_session_us = (gaze_timestamp_ns − origin_ns) // 1000`, where `origin_ns = scene_frame0_ms * 10^6`. |
| Rates & FPS | Never assume fixed `120 Hz` or `30 fps`; always compute from actual timestamps (supports variable frame rate). |
| 2D coordinates | `coordinate_space = scene_camera_raw_pixel`: origin at top-left, `+x` right, `+y` down (`px`). `gaze_in_bounds` requires valid gaze and `0 ≤ x ≤ W`, `0 ≤ y ≤ H`. |
| 3D coordinates | Gaze directions are dimensionless unit/raw vectors; combined gaze point is in `mm` in scene camera 3D coordinates (not world coordinates). |
| Missing values | Parquet `NULL`, JSON `null`, CSV empty cell. Numeric `0`, boolean `false`, and enum `unknown` carry distinct semantics and never represent missing data. |

## 4. Gaze samples: `gaze_samples.parquet`

Columns are stored in the exact sequence below. Base columns are always present with fixed Arrow types (`float64` = Arrow `double`).

| Column | Type | Unit | Nullable | Description |
| --- | --- | --- | --- | --- |
| `recording_id` | string | — | No | Recording identifier |
| `participant_label` | string | — | No | Participant label assigned on import |
| `sample_id` | int64 | — | No | Contiguous canonical index starting at `0` |
| `source_row_number` | int64 | — | No | 0-based row index in raw gaze CSV (excluding header) |
| `source_timestamp_ms` | int64 | ms | No | Device clock in milliseconds (`gaze_timestamp_ns` floor for AIS) |
| `t_session_us` | int64 | us | No | Session time relative to scene frame 0 |
| `timestamp_occurrence` | int32 | — | No | 0-based occurrence index for tied timestamps |
| `gaze_valid` | bool | — | No | Validity of raw 2D gaze coordinates |
| `gaze_x_px`, `gaze_y_px` | float64 | px | Yes | Scene-image pixel coordinates |
| `gaze_in_bounds` | bool | — | No | Valid gaze lying within `[0, W] × [0, H]` |
| `coordinate_space` | enum¹ | — | No | Fixed as `scene_camera_raw_pixel` |
| `scene_frame_index` | int64 | — | Yes | Matched scene video frame index (`0`-based) |
| `scene_frame_timestamp_ms` | int64 | ms | Yes | Matched frame timestamp on device clock |
| `scene_frame_time_us` | int64 | us | Yes | Matched frame session time relative to frame 0 |
| `frame_mapping_method` | enum¹ | — | No | Mapping method (`video_timestamp_interval`, `source_frame_validated`, `ais_timestamp_fallback`, `unmapped`, or verified recorder method) |
| `frame_mapping_residual_us` | int64 | us | Yes | Timestamp residual between sample and frame |
| `left_pupil_size_mm`, `right_pupil_size_mm` | float64 | mm | Yes | Calibrated pupil size in millimetres (never raw pixels) |
| `left_blink_counter_raw`, `right_blink_counter_raw` | int64 | — | Yes | Cumulative vendor blink counter |
| `left_gaze_direction_valid`, `right_gaze_direction_valid` | bool | — | No | Availability of per-eye 3D direction (`false` if unsupported) |
| `left_gaze_direction_{x,y,z}`, `right_gaze_direction_{x,y,z}` | float64 | — | Yes | 3D gaze vector in camera frame |
| `combined_gaze_valid` | bool | — | No | Availability of fused 3D gaze point |
| `combined_gaze_point_{x,y,z}_mm` | float64 | mm | Yes | Fused 3D gaze point in scene camera coordinates |
| `vendor_event_type` | enum¹ | — | Yes | Sample label from vendor events (`fixation`, `saccade`, `blink`, `unknown`) |
| `vendor_event_number_raw` | int64 | — | Yes | Vendor event index (scoped by event type) |
| `vendor_timestamp_ms` | int64 | ms | Yes | Vendor event sample timestamp |
| `vendor_gaze_valid` | bool | — | Yes | Vendor reference sample validity (`NULL` = absent) |
| `vendor_gaze_{x,y}_px` | float64 | px | Yes | Vendor reference sample coordinates |
| `vendor_onset_timestamp_ms`, `vendor_offset_timestamp_ms` | int64 | ms | Yes | Vendor event onset/offset (device clock) |
| `vendor_duration_raw` | float64 | device² | Yes | Vendor event duration |
| `vendor_{onset,offset}_position_{x,y}_px` | float64 | px | Yes | Vendor event start/end coordinates |
| `vendor_amplitude_raw` | float64 | device² | Yes | Vendor event amplitude |
| `vendor_velocity_raw` | float64 | device² | Yes | Vendor event velocity |
| `vendor_flow_velocity_{x,y}_raw` | float64 | device² | Yes | Vendor flow velocity |

¹ `enum` physically encodes as `dictionary<int8, string>`. ² For AIS, duration is `ms`, amplitude `deg`, and velocity `deg/s`; other devices define units in their adapter.

### Optional AIS extensions (12 trailing nullable string columns)

Present only in newer AIS imports alongside `ais_blink_policy_version` and `ais_blink_max_sample_gap_ns` metadata:

| Column | Description |
| --- | --- |
| `ais_blink_{left,right}_valid_raw` | Per-eye blink validity raw string |
| `ais_blink_{left,right}_open_degree_raw` | Raw eye-openness value |
| `ais_blink_{left,right}_is_closed_raw` | Closed-eye flag (not a complete blink event) |
| `ais_blink_{left,right}_blink_event_raw` | Explicit device blink flag |
| `ais_blink_{left,right}_close_duration_ms_raw` | Vendor closed-duration string (`ms`) |
| `ais_blink_candidate_source` | `explicit_onset_span`, `valid_closed_state`, or `NULL` |
| `ais_movement_type_raw` | Raw device motion class prior to blink overlay |

Closed-state blink candidates require at least one valid closed eye and contiguous raw `sample_id`s within a `100 ms` continuity cap.

## 5. Gaze events

### `events.parquet`

One row per gaze event in session microseconds (`us`; distinct from experiment marker `events.csv`).

| Column | Type | Description |
| --- | --- | --- |
| `event_id` | string | Event identifier within its source/run |
| `event_run_id` | string | Persisted run ID (`""` for ephemeral native projection) |
| `algorithm_id` | string | Algorithm or conversion source identifier |
| `event_type` | enum | `fixation`, `saccade`, `blink`, `unknown` (`smooth_pursuit`, `pso` reserved) |
| `onset_us`, `offset_us` | int64 | Session time of first and last member samples |
| `duration_us` | int64 | `max(0, offset_us − onset_us)` |
| `start_sample_id`, `end_sample_id` | int64 | First and last member `sample_id` |
| `confidence` | float64 | Algorithm confidence (`NULL` if not provided) |
| `parameters_sha256` | string | SHA-256 digest of detection parameters |

Projected source runs append provenance columns (`source_project_id`, `source_recording_id`, `source_id`, `source_gaze_sha256`, `event_identity_source`, `vendor_event_number_raw`, `vendor_event_type_raw`, `vendor_onset_timestamp_ms`, `vendor_offset_timestamp_ms`, `event_sequence`). AIS closed-state blink candidates (`ais_valid_closed_state_blink`) and explicit device blinks (`ais_explicit_blink_onset`) remain distinct.

### `sample_membership.parquet`

Three non-null columns: `sample_id` (`int64`), `event_id` (`string`), and `event_type` (`enum`). Always join events to samples via this table rather than assuming contiguous `[start_sample_id, end_sample_id]` intervals.

### Exported CSV/Parquet views

| File | Key columns |
| --- | --- |
| `gaze_samples_labeled.parquet` | Sample columns used for detection plus `event_type` (`string`) and `event_index` (`int64`; `NULL` outside events). |
| `fixations.csv` | `event_id`, `fixation_index`, `onset_us`, `offset_us`, `duration_ms`, `position_x`, `position_y`, `position_coordinate_space`, `position_unit`, `position_method`. |
| `saccades.csv` | `event_id`, `saccade_index`, `onset_us`, `offset_us`, `duration_ms`, `amplitude`, `amplitude_unit`, `peak_velocity`, `peak_velocity_unit`, `kinematics_source`. |
| `blinks.csv` | `event_id`, `blink_index`, `onset_us`, `offset_us`, `duration_ms`, plus AIS provenance columns when present. |

## 6. Experiment markers: `markers.parquet`

Versioned under `derived/mk/r/<revision_id>/` with original CSV preserved under `raw/` and current active pointers in `active.json`.

| Column | Type | Description |
| --- | --- | --- |
| `marker_id` | string | Stable marker ID |
| `marker_code` | string | Marker code (AIS `event_name`) |
| `marker_label` | string | Display text (AIS `event_value`; `""` if missing) |
| `project_id`, `recording_id` | string | Owning project and recording |
| `origin` | string | `import` / `manual` / `backfill` |
| `source_file_sha256` | string | SHA-256 of source marker file (`""` if manual) |
| `source_row_index` | int64 | 0-based CSV data row (`NULL` if manual) |
| `raw_time_value`, `raw_time_unit`, `raw_clock_domain` | string | Raw clock string (`s`/`ms`/`us`/`ns`) and domain (`source_relative`/`recording_clock`/`utc`) |
| `reference_analysis_source_id` | string | Reference analysis source (typically `original_scene`) |
| `frame_idx` | int64 | Matched frame index (`NULL` if unmapped) |
| `source_relative_time_us` | int64 | Verified scene-relative time (`NULL` if unverified) |
| `pair_key`, `note`, `supersedes_marker_id`, `tombstone`, `created_at_utc` | mixed | Pairing key, note, revision link, logical deletion flag, UTC ISO-8601 timestamp |

Field-level AIS `events.csv` mapping is detailed in [AIS_EVENTS_CSV_MAPPING.md](architecture/AIS_EVENTS_CSV_MAPPING.md).

## 7. Cross-table joins

| Relationship | Join key |
| --- | --- |
| Sample → Video frame | `gaze_samples.scene_frame_index` = `video_timestamp.csv` `frame_index` |
| Event → Sample | `sample_membership.parquet` (`event_id` ↔ `sample_id`) |
| Event → Export CSVs | `event_id` matches `events.parquet` |
| Marker → Video frame | `markers.frame_idx` resolved within `reference_analysis_source_id` |
| Table → Raw CSV | `source_row_number`, `source_row_index`, and recorded SHA-256 digests |

## 8. Missing-data rules

- Missing required source files, invalid canonical identities, or zero valid samples fail import rather than synthesising zero timestamps or coordinates.
- Missing optional measurements, uncalibrated pupil sizes (`mm`), absent vendor fields, unmapped frames (`frame_mapping_method = unmapped`), and missing event confidences remain `NULL` in Parquet / empty cells in CSV—never `0` or `false`.
- Marker inputs are classified as `ABSENT`, `EMPTY`, `READY`, `PARTIAL`, or `INVALID`; faulty marker files emit diagnostics without dropping valid recording data.

## 9. Additional data tables

- **Preprocessed samples (`gaze_samples_processed.parquet`):** Appends `gaze_x_processed_px`, `gaze_y_processed_px`, `preprocess_valid`, `preprocess_reason`, and `interpolated` without overwriting canonical `gaze_samples.parquet`. `preprocess_reason` can be `gaze_invalid`, `gaze_invalid_raw`, `device_blink`, `out_of_frame`, or `interpolated`. If smoothing or gap filling is on and left-eye 3D directions are available, it also adds unit vectors in `left_gaze_direction_{x,y,z}_processed` and their validity in `left_gaze_direction_valid_processed`. `run.json` records `algorithm_versions`, the smoothed and filled sample counts, and the interpolation method actually used.
- **AdHawk MindLink adapter:** Losslessly merges segmented session MP4 files into `session_merged.mp4` (`source/sceneview.mp4`), maps `Image_X/Y` into pixel coordinates, converts 3D gaze (`m`) to `mm`, reads millimeter pupil diameters and blink CSVs, and maps `gps.csv` into `t_session_us` for GPS Epoch.
- **Derived artifacts:** Sync transforms, AOI mappings/reviews, Epochs, Statistics, and `derived/data_management_index.json` are versioned outputs tracked by the Data Management lineage tree.

## 10. Executable schemas and new device adapters

Authoritative code definitions live in [gaze_schema.py](../software/src/headgaze_v01/domain/gaze_schema.py), [event_schema.py](../software/src/headgaze_v01/domain/event_schema.py), [marker_schema.py](../software/src/headgaze_v01/domain/marker_schema.py), and [marker_models.py](../software/src/headgaze_v01/application/marker_models.py).

**Adding a new eye tracker:** Implement an import adapter converting device exports into the canonical tables above while obeying Section 3 time/coordinate rules and Section 8 missing-data rules, or [open an issue](../../../issues) with a small anonymised sample export.
