# Statistics Configuration, Dataset Export, and Current Results Export

## Statistics & Export Settings: Data Source Readiness and Pipeline

Under **Results** in the left sidebar, two entries—**Statistics & export settings** and **Export preview**—open a shared four-step wizard: **Data sources**, **Conditions & metrics**, **Dataset**, and **Export**. This pipeline builds an immutable `analysis-dataset/v3` dataset pinned to each recording's event run, active analysis source (original scene video or synced external video), published AOI review revision, and published Epoch revision.

In Step 0 (**Data sources**), the **Recording Readiness & Statistical Eligibility** matrix lists every project recording across four stage columns: **Events** (`Detected` or `No events`), **Sync / Source** (`Vendor video`, `Synced external`, or `Source issue`), **AOI Review** (`Reviewed`, `Other source`, `To review`, or `Not mapped`), and **Epoch Review** (`Published`, `Draft`, or `No epochs`). Only recordings that pass Events, Sync / Source, and Epoch Review reach `READY` status and can be checked under **Include**. If only AOI Review is missing or belongs to another source, the recording shows **Ready (Base)**: non-AOI base metrics can still be computed while AOI-dependent metrics report `MISSING`. Use **Select all ready**, **Clear**, **Refresh status**, or **Go to Epoch** to manage eligibility, then advance to **Dataset** and click **Generate preview** or **Materialize dataset** to freeze the v3 artifact.

## Condition Coding, Recipe Presets, and the 22 Canonical Metrics

In Step 1 (**Conditions & metrics**), **Conditions & Factor Coding** displays the factors and levels inherited from the published Epoch design of included recordings and locks cells across `ALL_DESIGN_COMBINATIONS`; to exclude a recording, uncheck it in **Data sources**. At the top of the page, **Recipe preset** selects from the three templates registered in `statistics_registry.py`: **Fixation descriptives** (fixation count and mean/median/SD duration), **AOI engagement by Epoch** (`aoi_dwell_time_ms`, `aoi_entry_count`, `aoi_transition_count`, `aoi_transition_probability`), and **Custom recipe**.

Below it, **Metric library** aggregates dependent measures per `Epoch × AOI` cell, with **Select all**, **Clear**, and category filter chips (`All`, `Fixation`, `Saccade`, `Blink`, `AOI engagement`, `Transitions`, `Gaze geometry`, `Pupil`). The canonical v3 registry defines exactly **22 metrics**: 16 global eye-movement, gaze-geometry, and pupil measures plus 6 AOI-engagement, transition, and figure measures. When a selected recording lacks a required capability (such as a pinned fixation-to-AOI review), the UI displays the missing dependency rather than fabricating zero values.

### Global Eye-Movement, Blink, Gaze Geometry, and Pupil Metrics (16)

The 16 global and trial-level metrics in `statistics_registry.py` are defined by category as follows:

- **Fixation (5)**: `fixation_count` (`events`), `fixation_duration_mean_ms` (`ms`), `fixation_duration_median_ms` (`ms`), `fixation_duration_sd_ms` (`ms`), and `first_fixation_latency_ms` (**Time to first fixation (TTFF)**, `ms`). TTFF measures latency from stimulus onset or saved Epoch start to the start of the first fixation initiated at or after onset (excluding pre-onset carryover fixations); cells with no post-onset fixation report `NOT_APPLICABLE`.
- **Saccade (4)**: `saccade_count` (`events`), `saccade_duration_mean_ms` (`ms`), `saccade_amplitude_mean_deg` (`degrees`, start-to-end angular distance via verified degrees, gaze-ray angles, or camera-intrinsic calibrated scene pixels), and `saccade_peak_velocity_mean_deg_s` (`deg/s`, mean per-event peak velocity after a 3-point median filter over contiguous gaze-ray samples). When a cell contains zero saccade events, `saccade_count` records `0` (`OBSERVED`), while `saccade_duration_mean_ms`, `saccade_amplitude_mean_deg`, and `saccade_peak_velocity_mean_deg_s` report status `NOT_APPLICABLE` with reason `NO_SACCADE`.
- **Blink (2)**: `blink_count` (`events`) and `blink_rate_hz` (`Hz`, blinks per second of represented duration).
- **Gaze geometry (2)**: `scanpath_length_px` (`px`, ordered fixation-centroid path length in scene-frame pixels; `UNMAPPED` fixations remain in the path) and `gaze_dispersion_px` (`px`, Epoch-wide population RMS radial dispersion of valid scene-frame gaze samples).
- **Pupil (3, v3)**: `pupil_mean_mm` (`mm`), `pupil_sd_mm` (`mm`), and `pupil_change_rate_mean_mm_s` (`mm/s`). Combined left/right pupil diameters are filtered for validity and blink/occlusion with a **±20 ms** blink-edge margin; `pupil_change_rate_mean_mm_s` computes mean `|Δp| / Δt` across contiguous valid same-eye-mode sample pairs outside blinks (±20 ms margin) without gaps exceeding `2.5×` the median sampling interval.

### AOI Engagement, Transition, and RTGCT Metrics (6)

The 6 AOI engagement, transition, and figure metrics in `statistics_registry.py` always use the pinned fixation-level effective AOI assignment and never fall back to per-frame AOI assignment:

- **AOI total dwell time (`aoi_dwell_time_ms`, `ms`)**: sum of full durations of unique valid fixations assigned to the target AOI, excluding within-AOI saccades.
- **AOI dwell proportion (`aoi_dwell_proportion`, `ratio`)**: target AOI fixation dwell time divided by total valid fixation dwell across all AOIs including `Outside_AOI` (excluding only `UNMAPPED` invalid fixations); when no mapped fixation dwell exists, the cell reports `NOT_APPLICABLE`.
- **AOI entry count (`aoi_entry_count`, `entries`)**: number of entries into the target AOI along the ordered unique fixation AOI sequence; `UNMAPPED` fixations break the sequence.
- **AOI transition count and probability (`aoi_transition_count`, `transitions`; `aoi_transition_probability`, `probability`)**: directed `from_AOI → to_AOI` edge count and transition probability across adjacent mapped fixation AOI runs, with all outgoing transitions from `from_AOI` as the denominator; these two metrics support only the `fully_long` representation.
- **Radial Transition Graph (`aoi_radial_transition_graph`, RTGCT, `figure`)**: directed AOI transition graph with dwell-weighted sectors, unique fixation counts, and source-normalized transition probabilities. The metric stays disabled unless the selected source proves a verified pinned effective fixation-to-AOI assignment; when selected, dataset export includes `rtgct_bundle`.

## Export Preview Page: Formats, Distribution Chart, and Cell Statuses

In Step 3 (**Export preview**), the left **Export settings** panel configures **Target** (`Statistics software` or `Report figures`), **Layout** (`Long format (one row per AOI)` mapping to `analysis_ready`, or `Wide format` mapping to `psychology_wide`), **File format** (`CSV`, `Excel`, or `JSONL` chips in the UI), **Save location**, and **Include provenance file**, alongside a summary of included recordings, selected metrics, and **Dataset size** before clicking **Export analysis dataset**. On the right, **Export preview** displays the tabular dataset while **Distribution** plots group means or a value histogram with **Samples (N)**, **Mean**, **SD**, and **Range** for the chosen **Metric column**.

In the current UI pipeline (`statistics_pipeline.py`), **Export analysis dataset** writes a CSV export (plus `rtgct_bundle` when RTGCT is selected). In the Core dataset exporter (`export_dataset.py`), the full v3 bundle exporter supports `analysis_ready` (`analysis_cells.csv` and compatibility alias `analysis_long.csv`), `psychology_wide` (`analysis_wide.csv` with `column_map.csv`), `fully_long` (`analysis_fully_long.csv`), `per_metric_long` (`<metric_id>.csv`), Parquet (`analysis_cells.parquet`, `analysis_wide.parquet`, `analysis_fully_long.parquet`), SPSS import syntax (`analysis.sps` alongside CSV—because `pyreadstat` is optional and absent in the runtime, Core emits CSV plus `analysis.sps` rather than a binary `.sav` file), and companion files (`data_dictionary.csv`, `conditions.csv`, `sources.csv`, `sections.csv`, `exclusion_report.csv`, `unmapped_observations.csv`, `quality_report.csv`, `README.md`, and `provenance_manifest.json`).

Exported v3 cells distinguish three core measurement statuses without turning missing data into zeros: `OBSERVED` (a valid measurement, including a true measured `0` such as zero fixations or zero saccades), `MISSING` (missing source samples, timing, or validity flags such as `NO_PUPIL_SOURCE`, `NO_EVENT_SOURCE`, `ZERO_EPOCH_DURATION`, or structural `no_section` placeholders), and `NOT_APPLICABLE` (structurally inapplicable for the cell, such as `NO_SACCADE` for saccade mean/amplitude/velocity, `NO_FIXATION`, `NO_POST_ONSET_FIXATION`, `INSUFFICIENT_PUPIL_SAMPLES`, or `UNMAPPED_AOI_NOT_ANALYZED`), alongside `EXCLUDED` and `UNAVAILABLE` in manifest metadata.

## Top-Bar "Export Current Results" vs Full Statistics Export

The top bar provides a quick **Export current results** button (`V01CurrentResultsExportAdapter`), which serves a different purpose from full **Statistics & export settings** / **Export preview** dataset export:

- **Top-bar "Export current results"**: exports a **per-sample CSV** for the **single active recording** currently open on an Analysis page, without cross-recording or condition-level aggregation. Availability depends on the active page:
  - **Events**: requires a completed recomputed event run; device-native (`vendor` / `device_native`) events are not exported as computed results.
  - **Sync**: requires a completed sync mapping with valid `manifest.json`, `run_status.json`, and `action_px` per-sample CSV.
  - **AOI Review**: requires a published review version with zero unreviewed, pending, or staged fixations (**AOI Define** has no exportable results).
  - **Epoch (Frame Epoch / GPS Epoch / Epoch Review)**: requires a saved and finalized (`FINALIZED`) Epoch revision on the active analysis source with no unsaved draft, appending `epoch_label`, `epoch_id`, and `epoch_revision_id` per sample.
- **Full Statistics Export (Statistics & export settings / Export preview)**: aggregates across multiple checked `READY` recordings per `Epoch × AOI` cell into `analysis-dataset/v3` wide or long tables, complete with cell status flags, descriptive distribution previews, and `provenance_manifest.json`.
