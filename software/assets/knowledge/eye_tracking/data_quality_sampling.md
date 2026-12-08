# Eye-Tracking Data Quality, Sampling Frequency, and Calibration Methodology

## Core Data Quality Metrics: Accuracy, Precision, Data Loss, and Latency

Eye-tracking data quality describes the spatial and temporal deviations between actual eye behavior and tracker output, evaluated sample by sample or aggregated across events and trials. For valid sample $i$, the angular distance $\theta_i$ (in visual degrees `°`) between true gaze position $x_i$ and measured position $\hat{x}_i$ defines spatial accuracy (offset), averaged across $n$ samples as $\theta_{\text{Offset}} = \frac{1}{n}\sum_{i=1}^{n}\theta_i$, representing measurement validity. Spatial precision quantifies the consistency of consecutive coordinates when true gaze is constant, representing reliability.

Data loss occurs when video tracking fails to detect the pupil or corneal reflection (CR), generating invalid samples (commonly `(0, 0)` or flagged validity codes); evaluations should report both overall valid sample rate and clustered burst losses. Temporally, the lag between actual eye motion $t_i$ and reported timestamp $\hat{t}_i$ is system latency (temporal accuracy), whose variance is temporal precision, while recovery time measures the delay until coordinate updates resume after illumination returns. Spatial resolution denotes the smallest detectable eye movement, though resolving rapid oscillations also depends on sampling frequency ($f_s$) under the Nyquist–Shannon theorem. Pupil-size accuracy and precision are defined analogously in pixels or millimeters (`mm`), sharing temporal quality metrics with gaze samples.

Reference: Holmqvist, Nyström, & Mulvey (2012); Carter & Luke (2020); Shannon (1948)

### Mathematical and Physical Differences Among STD, RMS-S2S, and BCEA

Static spatial precision is commonly quantified via three complementary metrics: sample standard deviation (STD), root mean square of inter-sample angular distances (RMS-S2S), and bivariate contour ellipse area (BCEA). Given sample mean $\hat{x}_{\text{avg}}$, STD is $s_x = \sqrt{\frac{1}{n}\sum_{i=1}^{n}(\hat{x}_i - \hat{x}_{\text{avg}})^2}$, reflecting overall dispersion around the centroid; given inter-sample angular distances $\theta_i$, RMS-S2S is $\theta_{\text{RMS}} = \sqrt{\frac{1}{n}\sum_{i=1}^{n}\theta_i^2}$, capturing frame-to-frame jitter; and BCEA measures the two-dimensional spatial scatter area across horizontal and vertical axes.

Each metric isolates distinct noise regimes. High-frequency jumping around a tight cluster produces large step-to-step distances alongside modest overall spread, yielding high RMS-S2S but low STD. Conversely, low-frequency desk or floor vibration produces tiny frame-to-frame steps coupled with broad drift, yielding low RMS-S2S but elevated STD and BCEA. Horizontal and vertical precision can also be separated for assistive-interface users with single-axis control. Empirical benchmarks typically span `0.01°–0.05°` for tower-mounted trackers and `0.03°–1.03°` for remote trackers (for example, Niehorster et al., 2019 reported `0.30°` mean RMS-S2S and `0.42°` mean SD).

Reference: Holmqvist, Nyström, & Mulvey (2012); Dunn et al. (2023)

## Quantitative Impact of Data Quality Degradation on Metrics and Gaze Interaction

Analysts often inspect raw sample plots or scanpaths qualitatively, because aggregating raw coordinates into fixations conceals underlying noise and spatial offset. Manufacturer best-case datasheets cannot guarantee the validity of an experimental dataset: minor drops in accuracy, degraded precision, or burst sample loss alter area-of-interest (AOI) dwell time, fixation count, and mean fixation duration, while destabilizing dwell-time-select keys in gaze interaction.

Filtering invalid samples and verifying signal quality prior to event parsing is essential before computing downstream metrics (see `eye_tracking/event_detection.md` for detector details). On HMET Analyzer's Events page, analysts can strip blink or out-of-frame gaze, apply smoothing and short-gap interpolation before running angular-velocity I-VT (default `100 deg/s`), and audit quality artifacts via the fixation duration histogram, multi-track timeline (`fixation`/`blink`/`saccade`), and fixation-by-fixation AOI Review.

Reference: Holmqvist, Nyström, & Mulvey (2012); Carter & Luke (2020)

### Non-Uniform Distortion of AOI Dwell Time Under a 0.5° Spatial Offset

Many papers and vendor datasheets treat `0.5°` offset as acceptable or optimal accuracy, yet stimuli without whitespace margins—such as scene videos, web layouts, reading lines, or onscreen keyboards—suffer severe distortion even at this threshold. Using a 500 Hz tower-mounted recording (left eye, validated `0.30°` horizontal and `0.14°` vertical accuracy) of a 30 s age-estimation task across seven adjacent face AOIs, Holmqvist et al. (2012) injected a `0.5°` systematic spatial offset.

Total dwell time (`aoi_dwell_time_ms` in HMET Analyzer exports) shifted non-uniformly across the seven AOIs: some dropped slightly, others shrank sharply or fell to zero, and others remained nearly unchanged. Because a systematic directional offset pushes gaze consistently across AOI borders, adding more trials or samples cannot cancel the bias, nor can a uniform post-hoc translation recover lost dwells. In dwell-time-select onscreen keyboards, the same offset shifts gaze onto adjacent keys and repeatedly resets dwell timers.

Reference: Holmqvist, Nyström, & Mulvey (2012)

### Quantitative Effect of Reduced Precision on Fixation Count and Duration

Degraded spatial precision alters velocity-threshold event segmentation directly. Adding Gaussian noise of increasing variance to the same 500 Hz eye-movement recording, Holmqvist et al. (2012) degraded RMS-S2S precision from `0.03°` to approximately `0.37°` (still inside empirical bounds of `0.01°–0.05°` tower-mounted and `0.03°–1.03°` remote) and re-ran the Nyström & Holmqvist (2010) adaptive velocity detector using default settings.

Even though underlying ocular behavior was unchanged, dropping RMS precision past `0.3°` reduced detected fixation counts by more than `30%` and inflated average fixation duration by roughly `10%`. Elevated sample-to-sample noise raises the data-driven saccade velocity threshold, causing small saccades to go undetected and merging adjacent fixations into fewer, longer events. Dispersion-based (I-DT) detectors exhibit different bias magnitudes and directions under equivalent noise (see `eye_tracking/event_detection.md`).

Reference: Holmqvist, Nyström, & Mulvey (2012); Nyström & Holmqvist (2010)

### Effects of Burst Data Loss and Viewing Angle on Fixations and Pupil Size

Real-world data loss typically occurs in clusters (burst loss) due to blinks, lens reflections, or eyelashes. Injecting random burst losses with probability $P_l$ and lengths $N_l \in \{10, 11, \dots, 100\}$ samples into the 500 Hz signal (up to `18%` total loss) produced the same directional error under adaptive velocity detection: fewer detected fixations, longer mean fixation durations, and fragmented or merged fixation boundaries. When blinks serve as behavioral measures or interaction triggers, `(0, 0)` samples cannot simply be deleted; blinks must be separated from other tracking failures—as handled by HMET Analyzer's `blink` track and optional short-gap interpolation.

In pupillometry, apparent pupil diameter shrinks systematically as gaze moves away from the eye-camera optical axis toward display corners (pupil foreshortening error; Gagl et al., 2011; Brisson et al., 2013; Hayes & Petrov, 2016). Unless measured and corrected per setup, eccentric viewing-angle distortion can be mistaken for cognitive load or affective changes (see `eye_tracking/pupillometry.md`).

Reference: Holmqvist, Nyström, & Mulvey (2012); Gagl et al. (2011); Carter & Luke (2020)

## Effects of Sampling Frequency on Temporal Error, Signal Fidelity, and Sample Size

Commercial eye trackers sample between `25` and `2,000 Hz` (`20 ms` per frame at `50 Hz`; `4 ms` at `250 Hz`). Although vendors emphasize maximum speed, temporal returns diminish steeply at high frequencies—doubling from `1,000 Hz` to `2,000 Hz` yields far smaller gains than moving from `50 Hz` to `100 Hz`. Mobile head-mounted and naturalistic remote studies commonly run at `25–250 Hz` (webcams typically `≤ 30 Hz`), trading speed for ecological validity.

Hard physical limits still govern specific signals. By the Nyquist–Shannon sampling theorem, resolving `150 Hz` ocular tremor requires sampling above `300 Hz`, and real-time gaze-contingent reading displays require `1,000–2,000 Hz` to update before saccade landing. Resolving saccade peak velocity and acceleration generally demands `≥ 240–300 Hz`: Enright (1998) showed `60 Hz` P-CR estimates peak velocity reliably only for saccades `> 10°`; Inchingolo & Spanio (1985) found `200 Hz` EOG matches `1,000 Hz` only above `5°`; and Juhola et al. (1985) required `> 300 Hz` for `20°` maximum velocity. In HMET Analyzer, `saccade_peak_velocity_mean_deg_s` applies a 3-point median filter and requires at least `4` contiguous samples.

Reference: Andersson, Nyström, & Holmqvist (2010); Carter & Luke (2020); Shannon (1948)

### Temporal Sampling Error Distributions in One-Point vs. Two-Point Measures

Assuming zero latency and instantaneous frame snapshots, a tracker treats sample $n$ as constant across `[0, 1/f_s]` until sample $n+1$ arrives. When a true oculomotor event (such as crossing an AOI border or velocity cutoff) occurs uniformly between frames, registration waits until sample $n+1$, creating temporal sampling error $\varepsilon = t_{\text{Measured}} - t_{\text{True}}$. Temporal measures divide into two classes by boundary definition.

*One-point measures* pair one frequency-independent system event with one sampled gaze criterion. When gaze triggers the stop event (e.g., saccadic latency, time to target, or `first_fixation_latency_ms` / TTFF in HMET Analyzer), durations are systematically overestimated with uniform error $U(0, 1/f_s)$; when gaze triggers the start event, durations are systematically underestimated on `[-1/f_s, 0]`. Both cases carry a non-zero mean bias of $\pm \frac{1}{2 f_s}$ (`±10 ms` at `50 Hz`; `±5 ms` at `100 Hz`) that cannot be eliminated by collecting more trials and requires explicit $\pm \frac{1}{2 f_s}$ centering.

*Two-point measures* derive both start and stop criteria from sampled gaze, encompassing fixation duration, `aoi_dwell_time_ms`, and saccade duration. Net error $\varepsilon_{\text{stop}} - \varepsilon_{\text{start}}$ spans `[-1/f_s, +1/f_s]` along a symmetric triangular distribution centered at `0 ms` (`±20 ms` max at `50 Hz`, with `75%` within `±10 ms`). Across $n$ observations, the Central Limit Theorem yields $\bar{\varepsilon}^{\text{dwell}} \sim N(0, \frac{1}{18 n f_s^2})$, so mean error converges to zero as $n$ grows.

Reference: Andersson, Nyström, & Holmqvist (2010)

### Inverse-Square Compensation Law (N ∝ fs⁻²) and Power Requirements

To determine how many observations offset low sampling rates, Andersson, Nyström, & Holmqvist (2010) ran Monte Carlo simulations from `10` to `2,000 Hz` (`10 Hz` steps, `10,000` runs each), solving for the minimum count $N$ keeping `95%` of sample means within a `1 ms` span (`±0.5 ms`, matching the worst-case single-sample error at `1,000 Hz`). Both classes fit the inverse-square law $N = c \cdot f_s^{-2}$ (equivalently $f_s = \sqrt{c / N}$): $c = 1,208,500$ ($r^2 = 0.99$) for one-point measures and $c = 2,429,400$ ($r^2 = 1.00$) for two-point measures.

Two quantitative rules follow: halving $f_s$ requires `4×` as much data to hold temporal error constant (with curves flattening above `200 Hz`), and two-point measures require roughly `2×` the observations of one-point measures for the same `1 ms` span (`~675` dwells at `60 Hz`; `24` participants × `30` trials = `720` dwells supports `~58 Hz`). For `95%` two-sample t-test power (`α = 0.05`) on constant `5`, `20`, or `50 ms` effects, log–log plots show a linear inverse slope (e.g., a `5 ms` one-point effect takes `~10` points at `100 Hz` versus `~40` at `50 Hz`). Because real effects vary across participants and trials, these counts represent optimistic lower bounds.

Reference: Andersson, Nyström, & Holmqvist (2010)

### Empirical Resampling and Event-Detector Bias for 50–200 Hz Wearable Recordings

Resampling a `1,250 Hz` reading corpus revealed how pure sampling error differs from detector distortion. Across `6,804` target-word dwells on `16` screens, downsampling `1,250 Hz` to `50 Hz` reproduced the theoretical `[-20, +20] ms` symmetric triangular distribution, yielding nearly identical means (`224.94 ± 141.60 ms` vs `224.84 ± 141.88 ms`, a `0.10 ms` difference). However, downsampling `10` participants' position streams to `250 Hz` and `50 Hz` before running Nyström & Holmqvist (2010) adaptive detection ($\theta_{PT} = \mu + 4\sigma$) showed that `250 Hz` matched `1,250 Hz` (`177 ± 83 ms` fixation; `43 ± 19 ms` saccade), whereas `50 Hz` introduced a persistent `+5 ms` saccade-duration bias (`48 ± 22 ms`) across `~25,000` saccades—proving detector distortion outweighs pure sampling error at low rates.

Wearable glasses supported by HMET Analyzer (AIS Glasses, Sol Glasses, AdHawk MindLink, and imported Tobii or Pupil Labs data; see `eye_tracking/head_mounted_natural.md`) typically operate at `50–200 Hz`. Four practical rules apply: center one-point latencies by $\pm \frac{1}{2 f_s}$; size trials via $N = c f_s^{-2}$, while preferring faster trackers when sample counts cannot scale (single-dwell clicks, infants, clinical cohorts); audit cross-study $f_s$ equivalence; and keep I-VT thresholds (`100 deg/s` default) and smoothing uniform across recordings, favoring AOI dwell time over fragile saccade kinematics and using the Sync page for clock-drift alignment across external streams.

Reference: Andersson, Nyström, & Holmqvist (2010); Nyström & Holmqvist (2010)

## Six Quality Determinants, Optical Artifacts, and Calibration Management

Recorded data quality reflects six interacting factors beyond hardware specs. First, *participant physiology and optics*: high-prescription, dirty, tinted, or anti-glare eyeglasses attenuate infrared light; droopy eyelids in sleepy viewers occlude the pupil; dark eyelashes or mascara are misclassified as pupil pixels; lens glare or stray lights mask the CR; and shifting hard gas-permeable contacts or bifocal/multifocal lenses cause abrupt CR jumps. Second, *operator skill* in adjusting camera angles, monitoring live signal quality, and triggering recalibration.

Third, *task demands* such as heavy head motion or high blink rates elevate data loss. Fourth, *recording environment* conditions—outdoor sunlight, fluctuating lighting, or floor/desk vibrations—degrade stability. Fifth, *spatial geometry* (camera-to-eye distance and head-box positioning) constrains tracking robustness. Sixth, *tracker design* spans camera sharpness, bright-pupil (on-axis) vs dark-pupil (off-axis) illumination, $f_s$, and monocular vs binocular recording: averaging two eyes improves dispersion stability, whereas unseparated binocular streams invalidate saccade velocity profiles, microsaccades, drift, and amplitude. Because head shifts and headset slippage degrade alignment over time, repeated calibration and drift checks (`mean < 0.30°`, `max < 0.50°` in reading) are essential, especially for small AOIs or gaze-contingent triggers.

Reference: Holmqvist, Nyström, & Mulvey (2012); Carter & Luke (2020); Hansen et al. (2011)

### Artificial-Eye Benchmarking and Human Multi-Point Validation Protocols

Because living human eyes exhibit constant microsaccades and drift, artificial eyes isolate inherent tracker noise and temporal latency. Passive models suit dark-pupil (off-axis) systems, whereas bright-pupil (on-axis) trackers require reflective artificial retinas or active IR pupils. For static precision, calibrate normally with a human eye, mount the artificial eye vibration-free at the eye position facing the calibrated center, and compute RMS-S2S and STD across several hundred samples in visual degrees (`°`). Sinusoidal oscillation across the head box quantifies maximum head-movement speed; instant switching between two IR diodes measures system latency; toggling illumination off/on measures recovery time; and known apertures (`2`, `3`, `4 mm`) benchmark pupil precision, linear proportionality accuracy, and resolution (`~0.1 mm` on tower systems). Because distinct artificial eyes yield different RMS values on the same tracker (`0.021°` vs `0.032°`), hardware testing must combine artificial baselines with diverse human cohorts for "typical precision."

In empirical studies, human validation grids (commonly 9-point) must span the entire stimulus area rather than only screen center, since accuracy degrades sharply toward display corners (Hornof & Halverson, 2002). Target size, color, and background luminance should match task conditions because oversized targets mask offsets and bright backgrounds constrict pupils, shifting gaze accuracy (Drewes et al., 2011). Validation scoring must explicitly address three issues: corrective saccades around undershoot/overshoot generate multiple fixations per target (cherry-picking the closest inflates accuracy, while keeping all samples mixes saccades); single outliers heavily skew low-$f_s$ averages and leave gaps if removed; and zero latency should be assumed when vendor latency is undisclosed, with all sample-selection rules documented.

Reference: Holmqvist, Nyström, & Mulvey (2012); Hornof & Halverson (2002); Drewes et al. (2011)

## Data Exclusion Benchmarks and Research Reporting Standards

A literature search identified `135` papers citing manufacturer specifications ("accuracy better than `0.5°`") as sole proof of data quality, overlooking real-world degradation across participants and eccentric gaze angles. Empirical exclusion benchmarks show that unscreened European samples typically lose `2%–5%` of participants to tracking difficulties, while complex usability studies report `20%–60%` participant or trial loss (for instance, Burmester & Mast, 2010 excluded `12` of `32` participants: `7` for calibration and `5` for tracking failures). Common objective exclusion criteria include elevated zero/invalid-sample percentages, large validation offsets, frequent non-physiological velocities exceeding `800 deg/s`, or mean fixation velocities above `15 deg/s`.

Standardization should establish comparable quality metrics rather than restricting proprietary calibration methods, post-hoc compensations (such as magnifying windows), or evolving event detectors—provided all exclusion rules and post-processing edits are reported transparently.

Reference: Holmqvist, Nyström, & Mulvey (2012); Burmester & Mast (2010)

### Recommended Minimal Data Quality Table and Metadata Checklist

To improve cross-study comparability and address widespread under-reporting (Fiedler et al., 2019), Holmqvist, Nyström, & Mulvey (2012) recommend automating and reporting the following minimal quality table (precision computed as inter-sample RMS-S2S):

| Data Quality Metric | Average | SD |
|---|---:|---:|
| Calibration accuracy | 0.32° | 0.11° |
| Accuracy just before end of recording | 0.61° | 0.27° |
| Calibration precision | 0.14° | 0.05° |
| Precision just before end of recording | 0.21° | 0.06° |
| Accuracy / precision after post-processing | — | — |
| Proportion of dismissed participants | 9% | — |
| Proportion of lost samples in retained data | 0.3% | 0.041% |

Alongside this table, Carter & Luke (2020) specify section-by-section disclosure: visual criteria and exact excluded % in Participants; tracker model, $f_s$, accuracy/precision, tracked eye(s), restraint, display size/resolution, viewing distance, and stimulus visual angle (`30° × 25°`) or density (`4 chars/°`) in Apparatus; stimulus and AOI matching rules in Materials; calibration points, acceptance thresholds, and drift checks in Procedure; and segmentation software, velocity cutoffs, outlier removal %, and spatial drift edits in Results, with scripts and compact data shared on OSF or GitHub (see `eye_tracking/aoi_metrics_reporting.md`). Exporting HMET Analyzer's 22 metrics (including `pupil_mean_mm`, `pupil_sd_mm` with ±20 ms blink-edge margin, `pupil_change_rate_mean_mm_s`, `aoi_dwell_time_ms`, `first_fixation_latency_ms`, `saccade_amplitude_mean_deg`, `saccade_peak_velocity_mean_deg_s`) alongside I-VT thresholds, preprocessing toggles, and AOI definitions directly fulfills these reproducibility standards.

Reference: Holmqvist, Nyström, & Mulvey (2012); Carter & Luke (2020); Fiedler et al. (2019)
