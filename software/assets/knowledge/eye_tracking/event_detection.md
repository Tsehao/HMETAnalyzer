# Eye-Tracking Event Detection Algorithms and Denoising Boundaries

## Principles of Velocity-Based (I-VT) and Dispersion-Based (I-DT) Event Detection and Noise Degradation

Eye-tracking event detectors generally pair a search rule—separating fast saccades from slow fixations using kinematics or spatial clustering—with categorization rules that accept, merge, or reject candidates via minimum fixation duration, maximum saccade duration, or physiological bounds. Whereas spatial accuracy does not alter fixation segmentation, spatial precision (sample-to-sample root-mean-square [RMS] noise) and data loss directly distort event boundaries, especially in infant, schoolchild, clinical, and wearable outdoor recordings (see eye_tracking/data_quality_sampling.md).

Identification by dispersion threshold (I-DT) expands a window starting at the minimum fixation duration (commonly `80–150 ms`) until the mean of horizontal and vertical ranges `(Δx-max + Δy-max)/2` exceeds a spatial cutoff (typically `0.5°–1°`), outputting the window centroid as the fixation location. Identification by velocity threshold (I-VT) separates saccades from fixations by angular velocity. In HMET Analyzer's Events page, angular velocity I-VT (default `100 deg/s`) provides native-vs-recalculated comparisons, a fixation duration histogram, saccade main-sequence plots, a multi-track timeline (`fixation`/`blink`/`saccade`), and optional preprocessing to remove blink/out-of-frame gaze, smooth data, and fill short gaps. Conventional velocity detectors fail in opposite ways under noise: fixed cutoffs shatter fixations whenever noise spikes cross threshold, whereas raised adaptive cutoffs miss small saccades and merge separate fixations, while data loss interrupts candidates at gap edges.

Reference: Nyström & Holmqvist (2010); Hessels et al. (2017); Salvucci & Goldberg (2000)

### I-DT Fixation Fragmentation Under High Sampling Rates and Formula Sensitivity

In identification by dispersion threshold (I-DT), a temporal window initialized to the minimum fixation duration (such as `40 ms` or `100 ms`) grows sample by sample until spatial dispersion exceeds a preset cutoff (such as `0.5°` or `1°`). When tracker optical noise combines with participant micro-movements and intrafixational drift, local samples repeatedly cross the spatial cutoff. At sampling rates of `200 Hz` or higher, the boundary check executes far more frequently per second, terminating long fixations shortly after the minimum window and splitting them into numerous short fragments clustered near the minimum duration threshold.

I-DT outputs also depend strongly on the exact mathematical formula used for dispersion. Even with identical duration and angular cutoffs, substituting `(Δx-max + Δy-max)/2` with alternative bounding-box or Euclidean diameter definitions produces substantially different fixation counts and mean durations (Blignaut, 2009). To improve noise resilience, some commercial implementations (such as ASL systems) require multiple consecutive samples to exceed the dispersion cutoff before terminating an ongoing fixation.

Reference: Nyström & Holmqvist (2010); Blignaut (2009)

### Limitations of Two-Pass Velocity, Acceleration Thresholds, and Prior Noise-Handling Methods (WSJ and GraFIX)

A single fixed velocity threshold classifies every sample above cutoff as a saccade and every sample below as a fixation, causing rapid label chatter whenever velocity hovers near the boundary. Practical I-VT detectors therefore use two-pass processing: locating peak velocities above a high threshold first, then searching backward and forward for boundaries—such as Smeets & Hooge (2003), who apply a `75 deg/s` peak cutoff paired with a centered-peak shape check. Other systems add acceleration and motion cutoffs (for instance, EyeLink's cognitive preset uses `30 deg/s`, `8,000 deg/s²`, and `0.15°`), but such hardware-tuned rules generalize poorly across trackers, and computing acceleration requires second-order numerical differentiation that amplifies high-frequency noise twice.

For noisy infant data, two specialized alternatives preceded I2MC. The WSJ algorithm (Wass et al., 2013) retains only valid binocular samples, applies smoothing, interpolates gaps `≤ 150 ms` when edge velocity stays below cutoff, marks `< 35°/s` samples as fixation candidates, and enforces six strict exclusion rules: rejecting candidates bordering data loss, merging gaps `< 0.25°`, dropping saccades and bordering fixations preceded by a candidate or `3` samples averaging `> 12°/s` or binocular disparity `> 3.6°`, and excluding `< 100 ms` segments—discarding substantial usable data under high noise. The semi-automatic GraFIX tool (Saez de Urabain et al., 2015) lets human coders manually refine candidates via a GUI, preserving more data at the cost of heavy labor and subjective coder bias across multi-site cohorts.

Reference: Nyström & Holmqvist (2010); Hessels et al. (2017); Smeets & Hooge (2003); Wass et al. (2013)

## Pre-Detection Filtering, Physiological Denoising, and Monotonic Gap Interpolation

Differentiating raw gaze coordinates directly across adjacent samples to estimate velocity and acceleration strongly amplifies sensor and eyelid noise. Nyström & Holmqvist (2010) apply a second-order polynomial Savitzky–Golay (SG) finite impulse response (FIR) differentiation filter separately to x and y coordinates, using a window length equal to twice the minimum saccade duration (`~20 ms`) to suppress high-frequency jitter while preserving saccade peaks and post-saccadic glissades.

Before threshold estimation and event detection, physiologically impossible samples are removed: invalid `(0, 0)` or off-display coordinates, samples with zero pupil diameter, angular velocities above `1,000 deg/s`, and angular accelerations above `100,000 deg/s²`, expanding rejection boundaries backward and forward until velocity reaches the trial median. For short tracking dropouts, Hessels et al. (2017) apply Steffen (1990) monotonic piecewise cubic interpolation across gaps shorter than `100 ms` bounded by at least `2` valid edge samples. In HMET Analyzer's Events page, equivalent preprocessing removes blink/out-of-frame gaze, smooths trajectories, and fills short gaps before angular velocity I-VT; exported saccade peak velocity (`saccade_peak_velocity_mean_deg_s`) additionally uses a `3`-point median filter across `≥ 4` contiguous samples (see eye_tracking/aoi_metrics_reporting.md).

Reference: Nyström & Holmqvist (2010); Hessels et al. (2017); Savitzky & Golay (1964); Steffen (1990)

### Savitzky–Golay vs Pattern-Matching Filters and Phase-Shift Compensation

Computing instantaneous speed via raw finite differences (`v_i = f_s · Δ_i`) injects severe high-frequency noise into velocity and acceleration traces. Classic pattern-matching FIR filters—such as Duchowski's (2003) `5`-tap velocity filter and `7`-tap acceleration filter—assume an idealized saccade template with one symmetric velocity peak and two opposing acceleration peaks. Although they enhance canonical saccades, they attenuate asymmetric saccades and post-saccadic glissades.

The Savitzky–Golay (SG) filter avoids assuming a fixed overall saccade shape: within a sliding window (`2 ×` minimum saccade duration, `~20 ms` or `24` samples at `1,250 Hz`), it fits a second-order least-squares polynomial to raw x and y positions separately and differentiates the polynomial analytically for first- and second-order derivatives. The smoothed x and y derivatives are scaled from pixels into visual degrees, combined via Euclidean distance to form resultant angular speed and acceleration, and shifted explicitly in time to compensate for filter group delay (phase shift).

Reference: Nyström & Holmqvist (2010); Savitzky & Golay (1964)

### Steffen Monotonic Piecewise Cubic Interpolation and Gap Constraints

To recover short missing-data segments without distorting eye trajectories, I2MC uses Steffen (1990) monotonic piecewise cubic interpolation instead of standard cubic splines. Ordinary cubic splines enforce global second-derivative continuity, which frequently creates overshoot extrema exceeding the gap endpoint coordinates and causes stationary fixations to trigger spurious saccades. Steffen interpolation satisfies two strict constraints: the curve inside each interval depends solely on local samples at the gap boundary, and interpolation remains strictly monotonic so no artificial extrema arise between endpoints.

At a `300 Hz` sampling rate, Hessels et al. (2017) interpolate a missing-data gap only when two conditions hold simultaneously: first, gap duration is shorter than `100 ms`, preventing interpolation across a complete `saccade–fixation–saccade` sequence or typical blinks lasting `> 100 ms`; second, at least `2` valid consecutive samples (`6.7 ms` at `300 Hz`) exist at both edges of the gap to prevent over-interpolating rapid tracker flicker.

Reference: Hessels et al. (2017); Steffen (1990)

## NH2010 Adaptive Velocity Thresholding and Saccade Onset/Offset Detection

Fixed velocity cutoffs generalize poorly when noise varies across participants, trials, or lighting: overly high cutoffs miss small saccades, whereas overly low cutoffs convert fixation jitter into false saccades. NH2010 replaces manual tuning with an iterative, data-driven peak velocity threshold computed per participant or trial. Starting from an initial threshold `PT₁` (`100–300 deg/s`), each iteration computes the mean `μ` and standard deviation `σ` of all velocity samples below `PT_{n-1}` and sets `PT_n = μ_{n-1} + 6σ_{n-1}` until `|PT_n − PT_{n-1}| < 1 deg/s`, yielding the final peak threshold `θ_PT` (matching the `6σ` microsaccade margin of Engbert & Kliegl, 2003). On clean `1,250 Hz` recordings (fixation speed `5.44 ± 4.55 deg/s` in reading; `5.40 ± 3.97 deg/s` in scene viewing), converged `θ_PT` averaged `~33 deg/s` with wide inter-individual spread.

Once saccade peaks exceeding `θ_PT` are found, NH2010 searches backward and forward for exact boundaries. Saccade onset is the first backward sample falling below the global onset threshold `θ_ST_onset = μ + 3σ` at a local velocity minimum (`v_i − v_{i-1} ≤ 0`). Saccade offset blends global and local pre-saccadic noise via `θ_ST_offset = 0.7·θ_ST_onset + 0.3·(μ_t + 3σ_t)` over a `40 ms` pre-saccadic window. A `10 ms` minimum saccade duration rejects brief spikes while keeping `~1°` saccades, and candidates with pre-saccadic mean speed `μ_t > θ_PT` are discarded.

Reference: Nyström & Holmqvist (2010); Engbert & Kliegl (2003)

### NH2010 Parameter Table, Pre-Saccadic Local Noise Window, and Artifact Rejection

NH2010 minimizes subjective parameter tuning through physiologically grounded limits and adaptive convergence (summarized from Table 2 of the paper):

| Parameter | Value or Formula | Purpose |
|---|---|---|
| Filter type & order | Savitzky–Golay, 2nd order | Analytic differentiation preserving glissades |
| Filter window length | `2 ×` min saccade duration (`~20 ms`) | Smooths noise while keeping peak timing |
| Peak threshold `θ_PT` | Iterate `μ + 6σ` until `\|ΔPT\| < 1 deg/s` | Converges stably for `PT₁` in `100–300 deg/s` |
| Onset threshold `θ_ST_onset` | `μ + 3σ` | Backward search for saccade start |
| Offset threshold `θ_ST_offset` | `0.7·θ_ST_onset + 0.3·(μ_t + 3σ_t)` | Blends global and `40 ms` pre-saccade noise |
| Physiological limits | `1,000 deg/s`; `100,000 deg/s²` | Rejects non-physiological sample spikes |
| Min saccade / fixation | `10 ms` / `40 ms` | Filters spikes; retains `~1°` short saccades |
| Glissade search window | `40 ms` after saccade end | Matches minimum fixation duration |

The `40 ms` local noise window `(μ_t, σ_t)` is deliberately placed immediately **before** each saccade onset rather than after offset; placing it post-saccadically would capture post-saccadic glissades, inflate local variance, and cause missed glissades. For saccades with dual velocity peaks, backward and forward searches start from the leftmost and rightmost samples of the super-threshold peak cluster rather than its midpoint. Combining the `10 ms` minimum saccade duration with the pre-saccadic stillness check (`μ_t ≤ θ_PT`) also eliminates false saccades caused by rapid corneal-reflection misidentification switches.

Reference: Nyström & Holmqvist (2010); Engbert & Kliegl (2003)

## Post-Saccadic Glissades: Definition, Detection, and Metric Impact

A post-saccadic glissade is a brief wobbling movement (dynamic overshoot or undershoot) occurring immediately after saccade offset before the eye stabilizes. Within a `40 ms` window following saccade offset, NH2010 detects glissades using two mutually exclusive criteria: low-velocity glissades (velocity rises above `θ_ST_offset` and drops back below) and high-velocity glissades (velocity briefly exceeds the peak threshold `θ_PT`), while discarding candidates whose amplitude exceeds that of the preceding saccade.

In `1,250 Hz` recordings, glissades accompanied `47.8%` of reading saccades (mean `22.2 ms`) and `59.1%` of scene-perception saccades (mean `25.0 ms`, `~24 ms` overall), lying along the extension of the saccade main sequence. How glissades are assigned systematically shifts event metrics: merging glissades into saccades increases mean saccade duration by `24.5%–31.3%` (`~5–15 ms`), merging them into fixations increases mean fixation duration by `5.4%–5.6%`, and leaving glissades unhandled fractures the transition into spurious `1–10 ms` ultra-short fixations.

Reference: Nyström & Holmqvist (2010)

### How Eye Tracker Type, Filtering, and Task Characteristics Affect Glissades

Glissade visibility depends heavily on eye-tracker optics and signal filtering. Glissades are prevalent in video-based pupil–corneal reflection (P-CR) trackers, amplified in dual Purkinje image (DPI) trackers by inertial crystalline-lens slippage relative to the eyeball, and mechanically damped in scleral search coil recordings. Strong hardware or software low-pass filters—including classic heuristic filters designed specifically to suppress saccade tails (Stampe, 1993)—sharply reduce detectable glissade prevalence.

Physiologically and behaviorally, glissade rates vary substantially across individuals (from `~25%` to over `50%` of saccades) and rarely occur simultaneously in both eyes, so one eye can remain still for visual intake while the fellow eye glissades. Glissade duration shows no reliable correlation with preceding saccade duration; visual sensitivity begins recovering `~6 ms` after the glissade velocity peak and stabilizes near `~32 ms`. Task demands also matter: long reading return sweeps exhibit markedly more glissades than scene-viewing saccades of matched amplitude.

Reference: Nyström & Holmqvist (2010); Kapoula et al. (1986)

## I2MC Multi-Scale Two-Means Clustering for Noise-Robust Fixation Detection

Identification by Two-Means Clustering (I2MC) is an offline, automatic fixation detector built for remote or tower-mounted eye trackers viewing static stimuli across wide ranges of noise and data loss. It runs three sequential stages: Steffen monotonic interpolation of short gaps, multi-scale sliding two-means clustering to locate transitions, and cutoff/merging/minimum-duration categorization. At `300 Hz`, a `200 ms` sliding window (sized to span at most two fixations rather than a `saccade–fixation–saccade` sequence) advances in `20 ms` increments (`6` samples, `6×` faster than `3.3 ms` single-sample steps with virtually identical output). Whenever the window hits uninterpolated missing data, it steps backward sample by sample to place the last valid window before the gap, then resumes at the first valid window after it.

Inside each valid window, I2MC partitions 2-D gaze coordinates into `k = 2` clusters and records sample-to-sample cluster membership transitions (`1→2` or `2→1`). Windows spanning a saccade concentrate transitions at the saccade midpoint, producing high transition weights (`1 / total transitions`, up to `1`), whereas fixation-only windows scatter noise-driven transitions across the window with low weights. To suppress high-frequency noise bursts, clustering is repeated on integer-divisor downsampled signals (`150 Hz`, `60 Hz`, and `30 Hz`), weights are summed across scales, and each sample's final weight is averaged across all containing windows (binocular left/right weights are averaged, falling back to one eye if needed). Contiguous samples below `mean + 2 SD` become fixation candidates; candidates separated by `< 0.7°` and `< 40 ms` are merged, and segments `< 40 ms` are removed.

Reference: Hessels et al. (2017); Jain (2010)

### I2MC Parameter Settings and Threshold Sensitivity

All nine default `300 Hz` settings of I2MC and the qualitative effect of increasing or altering each parameter are summarized below (adapted from Table 1 of Hessels et al., 2017):

| Setting | Value at 300 Hz | Impact When Changed |
|---|---|---|
| Interpolation window | `100 ms` | Increasing interpolates across blinks; decreasing leaves more gaps |
| Interpolation edge | `6.7 ms` (`2` samples) | Increasing skips rapid flicker but needs more edge samples |
| Clustering window size | `200 ms` | Increasing risks spanning a `saccade–fixation–saccade` sequence |
| Downsampling rates | `150, 60, 30 Hz` | Removing downsampling increases susceptibility to short noise bursts |
| Window step size | `20 ms` | Virtually identical output between `3.3 ms` and `20 ms` |
| Clustering-weight cutoff | `mean + 2 SD` | Increasing is more conservative (fewer candidates); decreasing yields more |
| Merge fixation distance | `0.7°` | Increasing merges more spatially nearby candidates |
| Merge fixation time | `40 ms` | Increasing merges more temporally close candidates |
| Min. fixation duration | `40 ms` | Increasing excludes more brief fixation candidates |

On HMET Analyzer's Events page, users can similarly tune short-gap filling and minimum fixation duration thresholds while inspecting the fixation duration histogram to control noise-induced short fragments.

Reference: Hessels et al. (2017)

### Benchmark of Eight Algorithms Under Simulated Noise, Data Loss, and Infant Recordings

Because event detectors and human coders lack a universal gold standard for exact fixation boundaries (Andersson et al., 2016), Hessels et al. (2017) evaluated self-consistency by comparing clean adult EyeLink 1000 data (`1,000 Hz` downsampled to `300 Hz`) against the same trials degraded with empirical Tobii TX300 (`300 Hz`) infant profiles. Colored noise (`0°–5.57°` sample-to-sample RMS) was synthesized by inverse-FFT from `1/f^α` log–log PSD fits of `≥ 400 ms` infant fixations (mean slopes `-0.48` horizontal, `-0.54` vertical), alongside half-trial variable noise; data loss (`0%–100%`) was sampled across `24` windows from a 3-D gap histogram (`≤ 100 ms`). Percentage shifts from baseline to maximum degradation across eight detectors are summarized below (`*` marks zero fixations detected):

| Algorithm | Count Change (Noise/Var/Loss %) | Mean Dur. Change (Noise/Var/Loss %) | Dur. SD Change (Noise/Var/Loss %) |
|---|---|---|---|
| I2MC | `17 / -7 / 6` | `-16 / 7 / -8` | `-7 / -1 / -2` |
| HC | `-82 / -77 / -8` | `594 / 447 / -35` | `1,881 / 1,598 / -30` |
| NH | `-100 / -96 / -76` | `* / -26 / 91` | `* / -38 / 75` |
| WSJ | `-100 / -87 / -94` | `* / -26 / -50` | `* / -2 / -49` |
| I-KF | `-100 / -50 / 25` | `* / 0 / -48` | `* / 0 / -48` |
| I-MST | `-99 / -50 / 7` | `-79 / -2 / -56` | `-97 / 0 / -42` |
| BIT | `-64 / -84 / -17` | `360 / 382 / -12` | `743 / 199 / -29` |
| C-DT | `144 / 73 / 62` | `-62 / -43 / -48` | `-53 / 0 / -29` |

Above `2°` RMS noise, NH, WSJ, and I-KF detected virtually no fixations; HC and BIT raised adaptive thresholds, merging fixations (`+594%` and `+360%` mean duration); and C-DT fragmented fixations (`+144%` count). I2MC showed minimal drift, keeping its 2-D fixation duration distribution virtually unchanged across `0°–2°` RMS noise and `0%–100%` data loss—whereas vendor SMI I-VT and I-DT degrade sharply above `0.25°` RMS noise (Zemblys & Holmqvist, 2016).

Reference: Hessels et al. (2017); Andersson et al. (2016); Zemblys & Holmqvist (2016)

### Validation on Infant Recordings Against Human Coders and I2MC Scope Boundaries

On `40 min` of real Tobii TX300 (`300 Hz`) recordings from `20` infants, outputs from I2MC, HC, BIT, and C-DT were compared against the mean of `4` human eye-movement experts (`~3 h` coding each). HC and BIT reported `1–2` more fixations per trial and `100–150 ms` shorter mean durations than the expert mean. Across low-, medium- (`0.77°` RMS), and high-noise (`0.97°` RMS) trials, I2MC matched the human-coder mean most closely, differing by only `0.77` fixations per trial and `24 ms` in mean fixation duration (slightly longer than human coders). Without requiring group-specific parameter tuning, I2MC prevents artificial effect reversals when noise differs systematically across cohorts (Shic et al., 2008).

Four scope boundaries apply to I2MC: (1) it labels fixations only and does not extract saccade kinematics; (2) it was validated on remote and tower-mounted trackers viewing static stimuli rather than smooth pursuit or head-mounted outdoor recordings where vestibulo-ocular reflex (VOR) and optokinetic nystagmus (OKN) reshape gaze trajectories—requiring angular velocity I-VT paired with video gaze mapping in HMET Analyzer (see eye_tracking/head_mounted_natural.md); (3) default parameters assume `300 Hz` and require rescaling downsampling factors at other rates; and (4) the benchmark compared seven representative algorithms rather than all detectors.

Reference: Hessels et al. (2017); Shic et al. (2008)

## Blink Onset and Offset Detection via Pupillometry Measurement Noise

Pupil size (pupillometry) tracks cognitive load and arousal, and blink rates vary systematically with task demand rather than occurring at random. Rapid eyelid closure before and reopening after a missing-pupil gap create sharp downward and upward occlusion slopes that mimic pupil constriction and dilation, contaminating both pupillometry and adjacent fixation edges (see eye_tracking/pupillometry.md). Four common fixes fall short: trial deletion lowers statistical power; naïve raw-edge interpolation retains the eyelid slopes intact; wide fixed padding (`±100–200 ms`, deleting `200–400 ms` per blink) erases genuine biological pupil responses (`≥ 50 ms` latency) and wastes valid samples around head-turn dropouts; and `Z`-score pupil-velocity thresholding (Mathôt, 2013) suffers from inflated variance, triggering false alarms at `Z = 2.5` (`18.7` arbitrary units) or missed offsets at `Z = 4` (`29.91` arbitrary units).

Hershman et al. (2018) exploit continuous high-frequency (`> 20 Hz`) sensor measurement noise inherent to video eye trackers: rapid monotonic eyelid slopes override this noise, so backtracking until bidirectional noise reappears (difference sign flip) recovers true blink boundaries. The four-step algorithm sets `onset_candidate` and `offset_candidate` to the last valid sample before and first valid sample after missingness; applies a `10 ms` smoothing window (skipped on `≤ 60 Hz` EyeTribe recordings where sample spacing exceeds `10 ms`); steps backward from `onset_candidate` while `smooth[i] - smooth[i-1] ≤ 0` until the difference turns positive (`blink_onset`); and steps forward from `offset_candidate` while `smooth[i+1] - smooth[i] ≥ 0` until it turns negative (`blink_offset`). In HMET Analyzer, the Events multi-track timeline (`fixation`/`blink`/`saccade`) tracks blinks separately with optional pre-detection removal, and Statistics export enforces a `±20 ms` blink-edge margin on `pupil_mean_mm` and `pupil_sd_mm`.

Reference: Hershman et al. (2018); Mathôt (2013)

### Smoothed-Difference Backtracking Example, Gap Concatenation, and Edge Cases

Table 1 of Hershman et al. (2018) demonstrates step-by-step backward onset search on a `500 Hz` EyeLink blink. Stepping backward from the last valid sample before missingness (`-1`) through sample `-6`, consecutive smoothed differences (`Pupil[i + 1] - Pupil[i]`) stay strictly negative: `-578`, `-588`, `-84`, `-53`, `-26`, and `-7`. At iteration `7` (sample `-7`), the difference reverses sign to `+4` (`> 0`), marking the end of monotonic eyelid closure and the reemergence of random measurement noise, terminating the backward search at `blink_onset`.

Two boundary rules handle recording edges and fragmented blinks. First, if a recording starts or ends with missing values, `blink_onset` is assigned to the first missing sample at recording start or `blink_offset` to the last missing sample at recording end. Second, brief tracker recoveries inside a single blink can split one occlusion into adjacent missing-sample intervals; because two separate blinks rarely occur within `100 ms` (Slagter et al., 2010), the algorithm recommends concatenating consecutive gaps separated by `< 100 ms` and assigning the first gap's onset and last gap's offset to the merged blink.

Reference: Hershman et al. (2018); Slagter et al. (2010)

### Quantitative Benchmark of Four Blink Detectors and Cross-Device Boundaries

On `500 Hz` EyeLink 1000 MRI movie-viewing recordings (`160` trials, `148` blinks with `≤ 4 ms` inter-rater agreement between two human coders; mean duration `247.66 ± 42.71 ms`), onset and offset errors relative to human raters and Bayes factors (`BF10`, JASP Cauchy prior `r = 0.707`) are summarized below (Table 2 of Hershman et al., 2018):

| Stage & Algorithm | Mean Error (ms) | SD (ms) | Bayes Factor BF10 | Cohen's d |
|---|---:|---:|---:|---:|
| Onset · Naïve | `-27.45` | `14.72` | `2.59e+46` | `-1.87` |
| Onset · Naïve `±200 ms` | `172.55` | `14.72` | `1.58e+155` | `11.72` |
| Onset · Velocity `Z`-score | `-5.64` | `9.94` | `5.71e+7` | `-0.57` |
| Onset · Noise-based | `1.77` | `5.96` | `42.66` | `0.30` |
| Offset · Naïve | `-98.81` | `18.55` | `1.11e+106` | `-5.33` |
| Offset · Naïve `±200 ms` | `101.19` | `18.55` | `3.18e+107` | `5.46` |
| Offset · Velocity `Z`-score | `-78.53` | `20.74` | `2.70e+85` | `-3.79` |
| Offset · Noise-based | `3.37` | `18.04` | `1.10` | `0.19` |

Naïve and Velocity `Z`-score detectors stopped `-98.81 ms` and `-78.53 ms` early at blink offset, generating a spurious light-reflex-like pupil constriction `~2 s` after trial onset in `19`-participant data. Naïve `±200 ms` suppressed the artifact but discarded `~274 ms` of valid samples per blink, whereas the Noise-based algorithm discarded only `~5 ms` of excess data (`BF10 = 1.10` at offset, no evidence against zero error) while eliminating the `~2 s` artifact. Three limits apply: validation covers only EyeLink (`500 Hz`) and EyeTribe (`≤ 60 Hz`) relying on `> 20 Hz` noise (strong internal low-pass filters shift stopping points); head-turn or off-screen dropouts lack eyelid slopes; and HMET Analyzer's multi-track timeline helps separate genuine blinks from tracking losses.

Reference: Hershman et al. (2018); Cohen et al. (2017); Kass & Raftery (1995)

## Choosing Minimum Fixation Duration Thresholds and Cross-Algorithm Comparability

Published minimum fixation duration thresholds span from `40–50 ms` up to `100–200 ms` for three main reasons. First, conceptual definitions differ: treating a fixation as an oculomotor event (eye physically still, where `< 50 ms` fixations occur in reading) supports `40 ms` in NH2010 and I2MC, whereas treating it as visual intake raises cutoffs to `100–200 ms` because saccadic suppression trims perceptual intake at fixation edges. Second, high sampling rates (`≥ 200 Hz`) and noise cause I-DT and basic velocity detectors to pile fragments into the `0–10 ms` bin. Third, inconsistent handling of post-saccadic glissades leaves ultra-short fragments between saccades and fixations. Post-processing cleanup (merging or dropping ultra-short fixations) and inspecting HMET Analyzer's fixation duration histogram help verify whether `0–10 ms` fragmentation occurs.

Because different detectors, filter orders, and cutoffs yield sharply divergent event durations and accelerations on the exact same recording, absolute metrics cannot be compared across studies or software without matching algorithmic settings. Furthermore, both NH2010 and I2MC classify any non-noise, non-saccade interval as a fixation and do **not** detect smooth pursuit separately; in wearable outdoor recordings (AIS Glasses, Sol Glasses, AdHawk MindLink), vestibulo-ocular reflex (VOR) and optokinetic nystagmus (OKN) mix with saccade–fixation cycles, requiring careful inspection alongside HMET Analyzer's multi-track timeline and scene gaze mapping (see eye_tracking/head_mounted_natural.md).

Reference: Nyström & Holmqvist (2010); Hessels et al. (2017); Salvucci & Goldberg (2000)

### Quantitative Benchmark: NH2010 vs I-DT and Commercial Velocity Algorithm on Reading and Scene Tasks

Evaluating four event-detection configurations on identical `1,250 Hz` reading (`N = 10`) and scene-perception (`N = 10`) recordings yields the following mean ± SD metrics (from Nyström & Holmqvist, 2010):

| Algorithm & Settings | Task | Fixation Dur. (ms) | Saccade Dur. (ms) | Peak Velocity (deg/s) | Peak Accel. (deg/s²) |
|---|---|---:|---:|---:|---:|
| NH2010 Adaptive | Reading | `193.7 ± 100.0` | `42.5 ± 18.0` | `167.5 ± 112.7` | `9,916.5 ± 6,114.2` |
| NH2010 Adaptive | Scene | `263.6 ± 185.4` | `47.2 ± 16.8` | `230.6 ± 139.2` | `12,779.1 ± 6,390.9` |
| I-DT (`40 ms, 0.5°`) | Reading | `128.1 ± 80.3` | `11.4 ± 19.4` | `119.5 ± 146.1` | `85,985.6 ± 135,472.3` |
| I-DT (`40 ms, 0.5°`) | Scene | `150.6 ± 112.4` | `14.8 ± 20.8` | `133.6 ± 166.5` | `112,678.9 ± 169,443.1` |
| I-DT (`100 ms, 1°`) | Reading | `213.5 ± 97.6` | `15.8 ± 27.3` | `178.7 ± 156.2` | `116,237.2 ± 155,978.8` |
| I-DT (`100 ms, 1°`) | Scene | `244.9 ± 133.2` | `20.8 ± 27.4` | `211.5 ± 173.7` | `169,331.7 ± 186,858.7` |
| Commercial Velocity (`35 deg/s`) | Reading | `171.6 ± 108.2` | `32.4 ± 17.2` | `162.1 ± 117.4` | `160,557.2 ± 130,699.4` |
| Commercial Velocity (`35 deg/s`) | Scene | `210.4 ± 159.9` | `36.7 ± 18.4` | `205.0 ± 145.3` | `205,099.0 ± 174,269.6` |

Commercial I-DT and velocity runs were evaluated without post-processing cleanup, leaving large `0–10 ms` fixation spikes that pull down duration estimates while insufficient differentiation smoothing pushes mean peak accelerations past the `100,000 deg/s²` physiological limit.

Reference: Nyström & Holmqvist (2010)
