# AOI Design, Metric Definitions, and Reporting Standards

## Area of Interest (AOI) Design Principles and Dynamic Mapping

In visual attention and usability research, analysts define areas of interest (AOIs, also termed ROIs) whenever hypotheses target specific stimulus components such as keywords in text, interface controls, scene objects, or facial features. AOI boundaries and dimensions directly alter statistical outcomes: even under uniform random gaze, larger AOIs capture more fixations by chance alone (Orquin & Holmqvist, 2018). AOIs should therefore be specified a priori from research hypotheses rather than adjusted post hoc, with absolute pixel area and relative visual-angle size matched across compared conditions (Hessels et al., 2016; Carter & Luke, 2020).

Setting AOI margin padding requires balancing spatial accuracy, wearable headset slippage, and scene-camera parallax. Desktop reading or fine-target paradigms often enforce mean validation errors below `0.30°` and maximum errors below `0.50°`, whereas wearable eye trackers in unconstrained settings often show `0.8°` or higher validation error plus depth-dependent parallax shifts (see `eye_tracking/data_quality_sampling.md` and `eye_tracking/head_mounted_natural.md`). Overly tight margins misclassify valid target gazes as misses, while overly wide margins absorb neighboring distractors; margin width should reflect empirically measured validation error.

Reference: Carter & Luke (2020); Hessels et al. (2016); Orquin & Holmqvist (2018)

### Whitespace, Unmapped States, and Dynamic AOI Mapping

Analysts must distinguish valid background whitespace (`Outside_AOI`) from unmapped invalid states (`UNMAPPED`). `Outside_AOI` represents valid, effectively mapped fixations falling outside all defined target AOIs; because these fixations reflect genuine attention to non-target regions, `Outside_AOI` stays in the denominator of dwell proportion and appears as an explicit node in transition networks. By contrast, `UNMAPPED` marks fixations lacking valid coordinates, occurring in corrupted segments, or awaiting confirmation; in HMET Analyzer, `UNMAPPED` is excluded from dwell proportion denominators, omitted from transition nodes, and breaks sequential chains to prevent spurious transitions across missing intervals.

For dynamic head-mounted video where moving objects shift and deform across frames, static bounding boxes are inadequate. HMET Analyzer's AOI page provides three dynamic mapping pipelines: Frame (SAM2 click segmentation), Photo (YOLO trained on `>= 2` annotated photos), and pre-trained YOLO (BDD100K) for road scenes. Analysts then lock verified fixation-to-AOI assignments via fixation-by-fixation AOI Review (pinned effective fixation assignment); statistical export reads exclusively from this pinned assignment with no frame-AOI fallback.

Reference: Carter & Luke (2020); Hessels et al. (2016)

## Fixation Metrics and Early vs. Late Processing Dissociation

Fixation summary metrics capture overall processing load and scanning style; in HMET Analyzer they operate either at the condition level or filtered by target AOI when the AOI dimension is active. Four core descriptives are exported: `fixation_count`, `fixation_duration_mean_ms` (`ms`), `fixation_duration_median_ms` (`ms`), and `fixation_duration_sd_ms` (sample SD with `n - 1` denominator; returns `NOT_APPLICABLE` when fewer than `2` valid fixations exist). Human fixations typically last `180–330 ms` and vary with task difficulty and expertise: visual-scanning experts produce longer mean fixations than novices (Brams et al., 2019), jumbled letters elevate both fixation count and duration during reading (Rayner et al., 2006), and patients with anorexia nervosa show "hyperscanning" (more numerous, shorter fixations) reflecting facial avoidance (Phillipou et al., 2015).

AOI-based metrics separate into early and late processing stages. Early measures index initial attentional capture and early recognition, including first AOI fixated, time to first fixation (`first_fixation_latency_ms` / TTFF), and first fixation duration (plus word skipping probability and first-pass gaze duration in reading). Late measures index sustained maintenance and integration, including total dwell time (`aoi_dwell_time_ms`), AOI fixation count, entry/revisit counts, and reading regression probability. Because late measures incorporate early ones (dwell time contains first fixation duration), joint interpretation dissociates capture from maintenance: overweight participants showed earlier and longer first fixations on food images without higher dwell time, indicating initial capture without maintenance (Werthmann et al., 2011), whereas semantically or physically unexpected scene objects increased dwell time and fixation count without altering TTFF, indicating sustained processing rather than capture (Võ & Henderson, 2009).

Reference: Carter & Luke (2020); Brams et al. (2019); Werthmann et al. (2011); Võ & Henderson (2009)

### Time to First Fixation (TTFF) and Onset Rules

In HMET Analyzer, `first_fixation_latency_ms` (Time to First Fixation, TTFF) measures the elapsed time in `ms` from stimulus or saved Epoch onset to the start of the first fixation initiated at or after onset (`start_us >= onset`). Following Holmqvist et al. (2011) §13.1.6, pre-onset carryover fixations that began before stimulus onset and span across it are excluded, and a zero value occurs only when a fixation starts exactly at `onset`. Analysts should distinguish fixation-based TTFF from raw sample-level AOI entry time: TTFF requires an event-classified fixation onset, avoiding bias from single noisy samples or brief glances passing through an AOI.

When a condition cell pools multiple repeated sections, HMET Analyzer computes the minimum post-onset latency within each section containing a qualifying fixation and reports their arithmetic mean across those sections. If source onset timing (`stimulus_onset_us`, `condition_onset_us`, `condition_start_time_us`, and section span boundaries) is absent, the metric returns `MISSING` (`ONSET_REFERENCE_UNAVAILABLE`); if an AOI filter is active without pinned AOI data, it returns `MISSING` (`EFFECTIVE_FIXATION_AOI_UNAVAILABLE`); if timing is complete but no qualifying post-onset fixation occurs, it returns `NOT_APPLICABLE` (`NO_POST_ONSET_FIXATION`).

Reference: Holmqvist et al. (2011); Carter & Luke (2020)

## Saccade and Blink Metrics and Sampling-Rate Sensitivity

HMET Analyzer exports two condition-level temporal saccade metrics and two blink metrics: `saccade_count`, `saccade_duration_mean_ms` (`ms`), `blink_count`, and `blink_rate_hz` (`Hz`). Physiologically, saccade amplitude, velocity, and duration co-vary along the main sequence (Bahill et al., 1975): typical reading saccades span roughly `2°` (~`30 ms`), whereas scene-viewing saccades average around `5°` (`40–50 ms`). When a cell contains zero saccades, `saccade_duration_mean_ms` returns `NOT_APPLICABLE` (`NO_SACCADE`); if saccades exist without valid durations, it returns `MISSING` (`SACCADE_DURATION_UNAVAILABLE`).

`blink_rate_hz` divides `blink_count` by the union represented duration (`represented_seconds`), returning `MISSING` (`ZERO_EPOCH_DURATION`) if duration is zero. When comparing against ergonomics or clinical studies reporting blinks per minute (`blinks/min`), multiply `blink_rate_hz` by `60`. For I-VT segmentation (default `100 deg/s`) and blink preprocessing rules, see `eye_tracking/event_detection.md`.

Reference: Carter & Luke (2020); Bahill et al. (1975)

### Saccade Amplitude and Peak Velocity Computation (HMET)

Holmqvist et al. (2011) §10.2.1 defines two operationalizations of saccade amplitude: Op. 1 computes the straight-line chord/Euclidean angular distance between saccade start and end positions, whereas Op. 2 integrates the curved trajectory path length. HMET Analyzer's `saccade_amplitude_mean_deg` (`°`) implements Op. 1, resolving angular distance sequentially from verified degree fields, start-to-end 3D gaze rays inside the saccade window, or start/end scene-frame pixels unprojected through a pinned camera intrinsic matrix. Cells with zero saccades return `NOT_APPLICABLE` (`NO_SACCADE`), whereas missing degrees, gaze rays, and camera intrinsics yield `MISSING` (`SACCADE_AMPLITUDE_INPUTS_UNAVAILABLE`).

`saccade_peak_velocity_mean_deg_s` (`deg/s`) averages per-saccade peak angular velocity across saccades containing at least `4` valid 3D gaze-ray samples in the event window. Contiguous sample segments (no gap exceeding `2.5` times the median sampling interval `median_dt_us`) are converted to instantaneous angular velocities; segments with at least `3` velocity values are smoothed with a `3`-point median filter before taking the maximum. Because saccade peak velocity is far more sensitive to sampling rate than fixation duration (Mack et al., 2017; Dunn et al., 2023 Item A4), low-rate wearables (e.g., `50 Hz`) capture only `2–3` samples during a `30–50 ms` saccade, causing both missing segments and systematic underestimation of true peak velocity.

Reference: Holmqvist et al. (2011); Mack et al. (2017); Dunn et al. (2023)

## AOI Dwell Time, Dwell Proportion, and Entry Count

In HMET Analyzer, all AOI engagement metrics rely strictly on pinned effective fixation-to-AOI assignments. `aoi_dwell_time_ms` (`ms`) implements fixation-based Total Dwell Time (Holmqvist et al., 2011 §11.4.7): the sum of full durations of all unique valid fixations assigned to the target AOI, excluding saccades occurring inside that AOI. This differs from single dwell time / gaze duration (§11.4.6), which sums only a single uninterrupted visit, and from raw sample-based dwell time summed across individual gaze samples.

`aoi_dwell_proportion` (ratio `0–1`) divides `aoi_dwell_time_ms` for the target AOI by total valid fixation dwell across all mapped AOIs including `Outside_AOI`, excluding only invalid `UNMAPPED` fixations. `aoi_entry_count` scans the chronologically ordered unique-fixation AOI sequence per section and counts transitions into the target AOI: consecutive fixations in the same AOI merge into one entry, while `UNMAPPED` breaks the sequence (`previous = None`) so returning after an `UNMAPPED` gap counts as a new entry. Without sequence breaks, a visited AOI satisfies `revisits = entries - 1`; note that ISO 15007 driving glance standards differ by including transition saccade time inside glance duration. Querying `UNMAPPED` directly returns `NOT_APPLICABLE` (`UNMAPPED_AOI_NOT_ANALYZED`) for all three metrics.

Reference: Holmqvist et al. (2011); Carter & Luke (2020)

### Directed AOI Transition Matrix and Radial Transition Graph (RTGCT)

To quantify scan transitions across targets, HMET Analyzer computes `aoi_transition_count` and `aoi_transition_probability`. Within each section, ordered fixations are collapsed into consecutive runs of mapped AOIs; `UNMAPPED` breaks the sequence to prevent false jumps across unmapped gaps, while `Outside_AOI` acts as an explicit node. Adjacent distinct mapped runs form directed edges `from_aoi -> to_aoi`; diagonal self-transitions (`from_aoi == to_aoi`) are excluded as structural zeros.

In export tables, `aoi_transition_count` and `aoi_transition_probability` populate the `fully_long` directed-edge table (cell summary placeholders carry `NOT_APPLICABLE` / `DIRECTED_EDGE_TABLE`). `aoi_transition_probability` divides each edge count by total outgoing transitions from `from_aoi`, returning `NOT_APPLICABLE` (`NO_OUTGOING_TRANSITION`) when a node has zero outgoing edges. The system also renders `aoi_radial_transition_graph` (Radial Transition Graph, RTGCT), a figure projected from immutable condition summaries encoding dwell-weighted node sectors, unique fixation counts, and source-normalized transition probabilities.

Reference: Holmqvist et al. (2011); Carter & Luke (2020)

## Gaze Geometry and Pupil Summary Metrics

For spatial scan geometry, HMET Analyzer exports `scanpath_length_px` and `gaze_dispersion_px` in scene-frame pixels (`px`). `scanpath_length_px` sums Euclidean distances between consecutive ordered fixation centroids per section (using explicit event centroids or the mean of valid gaze samples inside each fixation interval). Unlike AOI transition metrics, `UNMAPPED` fixations with valid centroids remain in the scanpath. Two caveats apply: longer epochs accumulate longer paths unless normalized by duration, and head rotation in head-mounted cameras shifts scene-frame background coordinates even during stable gaze. `gaze_dispersion_px` computes the epoch-wide population RMS radial distance (`sqrt(mean((x - mean_x)^2 + (y - mean_y)^2))`) of valid scene-frame gaze samples (`>= 2` samples required), quantifying spatial spread rather than sample-to-sample `RMS-S2S` tracker precision (see `eye_tracking/data_quality_sampling.md`).

For pupil summaries, HMET Analyzer exports `pupil_mean_mm` (`mm`), `pupil_sd_mm` (`mm`, sample SD with `n - 1`), and `pupil_change_rate_mean_mm_s` (`mm/s`). Samples are filtered for per-eye validity, occlusion flags, and blink intervals with a `±20 ms` (`20,000 µs`) blink-edge margin; `pupil_change_rate_mean_mm_s` averages `|Δp| / Δt` across contiguous valid pairs sharing the same eye mode (`L`, `R`, or `LR`) without gaps exceeding `2.5` times the median pupil sampling interval. Because pupillary light reflexes (~`200 ms` latency) and eye-rotation foreshortening errors vastly exceed cognitive dilations, see `eye_tracking/pupillometry.md` for luminance control and baseline correction protocols.

Reference: Carter & Luke (2020); Dunn et al. (2023)

## Experimental Validity, Metric Selection, and Preregistration

High tracker precision never guarantees experimental validity. Valid condition comparisons require controlling both visual confounds—complexity, color or size salience, blur/luminance degradation, and stimulus or AOI area—and cognitive confounds, including familiarity (low-frequency words and unfamiliar faces draw longer viewing), predictability, meaningfulness, emotional valence, and task instructions (Orquin & Holmqvist, 2018; Carter & Luke, 2020). For example, comparing fixations between bar graphs and brain images conflates visual complexity, familiarity, and meaning, preventing causal attribution.

A second validity threat is metric abundance combined with collinearity: a DataViewer fixation report outputs `77` variables and HMET Analyzer exports `22` metrics, where saccade amplitude correlates with duration and velocity, and fixation count correlates with dwell time. Testing every available variable invites "fishing" and inflates Type I error. Researchers should pre-select non-redundant, question-driven dependent variables (e.g., `first_fixation_latency_ms` for initial capture vs. `aoi_dwell_time_ms` for sustained attention), apply multiple-comparison corrections such as Bonferroni even across independent metrics (von der Malsburg & Angele, 2017), and preregister hypotheses and analysis plans to curb P-hacking and HARKing.

Reference: Carter & Luke (2020); Orquin & Holmqvist (2018); von der Malsburg & Angele (2017)

## Minimal Reporting Guideline (2023 Edition) and Open Science

To address widespread methodological omissions in eye-tracking literature (Fiedler et al., 2019), Dunn et al. (2023) convened `27` experts across a 3-year Delphi consensus (`47` members voting across three rounds from `69` proposals) to establish a 14-item Minimal Reporting Guideline (`12` core items A1–A12 plus `2` conditional items B1–C1), reviewed at maximum 4-year intervals (empirical justifications in Holmqvist et al., 2023). Covering human and non-human primate studies using video-oculography, EOG, scleral coils, DPI, limbus, or retinal tracking, the guideline uses ISO/IEC Guide 99:2007 (VIM) terminology, excludes pupillometry (Kelbsch et al., 2019), head position, and blinks as primary scope, and complements CONSORT/STROBE. Authors advise applying the checklist flexibly based on reproducibility impact rather than as a rigid rejection gate.

Alongside reporting checklists, manuscripts should document participant vision screening, objective exclusion thresholds, and exact exclusion percentages, while openly sharing analysis scripts, compact gaze datasets, and AOI documentation on repositories such as OSF or GitHub.

Reference: Dunn et al. (2023); Carter & Luke (2020); Fiedler et al. (2019)

### Core Items A1–A6: Hardware, Sampling Rate, and Restraints

Every eye-tracking study should report Core Items A1–A6; when configuring AIS Glasses, Sol Glasses, AdHawk MindLink, or custom-imported trackers in HMET Analyzer, preserving corresponding device and eye metadata directly supports these items:

| Item | Reporting Item | Required Details and Key Considerations |
|---|---|---|
| A1 | Manufacturer and model | Full manufacturer name, model, city, and country; full design specification for custom hardware |
| A2 | Software and firmware | Version numbers (or commits) for calibration, recording, stimulus, and analysis software/firmware |
| A3 | Tracking technology | Sensing modality (video CR, EOG, DPI, coil), native signal form (voltage, coordinates, directions), and monocular/binocular estimation |
| A4 | Native sampling rate | Native samples per second (`Hz`) and irregular intervals; resampling belongs in processing (dynamic metrics are Hz-sensitive) |
| A5 | Head restraint | Restraint type (chin rest, forehead rest, bite bar) or unrestrained movement and its impact on reliability |
| A6 | Recorded eye(s) | Whether final exported data come from left eye, right eye, or both eyes (distinct from Item A3 estimation) |

Reference: Dunn et al. (2023); Mack et al. (2017); Niehorster et al. (2020)

### Core Items A7–A12: Coordinates, Calibration, Processing, and Data Loss

Items A7–A12 document coordinate frames, lighting, calibration verification, uncertainty, preprocessing, and data loss (note that Item A4 contains a minor cross-reference typo citing "Item A12" for resampling, whereas all processing steps belong under Item A11):

| Item | Reporting Item | Required Details and Practical Benchmarks |
|---|---|---|
| A7 | Parameters & coordinates | Units (`°` or `px`), reference frame (world/screen vs. head-centered), origin `(0, 0)`, and axis signs; distinguish native scene-camera pixels from Sync-mapped HD coordinates in HMET |
| A8 | Environment lighting | Minimum dark, moderate, or light classification plus context (windows, fluorescent fixtures, overcast daylight) |
| A9 | Calibration & validation | Explicit note if uncalibrated; else method (built-in vs. custom), design (targets, color, size, duration, layout, button press), validation error, and drift/recalibration rules (e.g., `< 0.30°` mean / `< 0.50°` max, or `0.8°` 4-point error) |
| A10 | Measurement uncertainty | Precision/uncertainty metrics (`RMS-S2S`, `SD`, or `BCEA`) and verification of equivalence across conditions |
| A11 | Processing pipeline | Resampling, out-of-bounds removal, gap interpolation, blink-edge trimming (`±20 ms` to `≤ 75 ms`), smoothing, and event detection cutoffs (e.g., HMET `100 deg/s` I-VT or EyeLink `30°/s`, `8,000°/s²`) |
| A12 | Data loss | Percentage of missing/excluded samples and causes (e.g., `18%` total, `5%` blinks) across conditions for fixed-rate trackers, or effective `Hz` for variable-rate trackers |

Reference: Dunn et al. (2023); Carter & Luke (2020); Cutsuridis et al. (2021); Hooge et al. (2022)

### Conditional Items B1–C1 and Methods/Results Checklist

Two conditional items cover specialized designs. Item B1 applies to studies of eye-movement dynamics (saccadic reaction time, pursuit latency), gaze-contingent updates, or multimodal synchronization (EEG, head tracking): report device latency plus total end-to-end system latency from light capture to display refresh (e.g., Nuthmann, 2014: `1 ms` sample retrieval, `< 1 ms` texture drawing, up to `7 ms` display refresh). In HMET Analyzer, the Sync page compensates clock offset and drift when merging wearable streams with external video.

Item C1 applies whenever screen-based gaze coordinates are reported: state eye-to-display distance, physical monitor dimensions and resolution, stimulus visual angle (e.g., `30° × 25°` plus pixels for images; `4 chars/°` for text), and plane tilt affecting depth and vergence (e.g., Mooney et al., 2021 maintained `0.620 m` with automatic pause outside `0.520–0.720 m`). Together with Carter & Luke (2020), manuscripts should verify five sections: Participants (vision criteria and exclusion %), Apparatus (A1–A6 and visual angle), Materials (visual/cognitive matching and AOI rationale), Procedure (A9 calibration and drift triggers), and Results Preprocessing (A10–A12, outlier removal %, and non-redundant DV justification).

Reference: Dunn et al. (2023); Carter & Luke (2020); Nuthmann (2014); Mooney et al. (2021)
