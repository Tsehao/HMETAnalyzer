# Pupillometry: Experimental Design, Preprocessing, PFE Correction, and Time-Series Analysis

## Experimental Design Principles in Cognitive Pupillometry

Cognitive pupillometry tracks changes in pupil diameter to index attentional allocation, mental effort, and locus coeruleus–norepinephrine (LC-NE) activity. Within the iris, sympathetic dilator pupillae (long ciliary nerve) and parasympathetic sphincter pupillae (short ciliary nerve) act in opposition to regulate aperture size. Trial-based experiments typically measure the phasic task-evoked pupil response (TEPR) over several seconds after stimulus onset, whereas resting-state or individual-differences studies target pre-trial baselines or multi-minute tonic shifts.

Using an attentional-breadth cueing task as a running example (three concentric eccentricity rings filled with 30 Hz dynamic orientation noise, 2,000–3,000 ms cue–target intervals, and a 2-up-1-down staircase holding accuracy at 66%), Mathôt & Vilotijević (2022) establish six core rules: hold physical stimuli constant across conditions (Hillyard principle), hold gaze position constant, pace trials slowly with delayed motor responses, match intermediate ambient lighting to display luminance, and log all trial variables into a single eye-tracker file (e.g., `.edf`). Because pupil dynamics are slow, lower sampling rates suffice without inflating data volume (see eye_tracking/data_quality_sampling.md).

Reference: Mathôt & Vilotijević (2022); Carter & Luke (2020)

### Visual Stimulus Control and the Hillyard Principle

Light is the dominant determinant of pupil diameter, yet even when mean luminance is strictly equated, low-level visual and multisensory properties modulate pupil size: any visual change or motion elicits constriction (Barbur et al., 1992); blue stimuli trigger more sustained constriction than red stimuli (Markwell et al., 2010); spatial luminance shows a foveal bias strongest early in the response (Hong et al., 2001); and louder auditory or stronger tactile inputs induce dilation (Wang & Munoz, 2015).

To eliminate physical confounds, experiments should follow the Hillyard principle (Luck, 2005): keep physical stimuli identical across conditions so that only the participant's cognitive state varies. In the attentional-breadth example, all eccentricity conditions share the exact same 30 Hz dynamic noise stream, and cue-shape-to-eccentricity mappings (square, circle, triangle) are randomized across participants. When distinct stimulus sets (such as arousing versus neutral images) are unavoidable, researchers should prefer auditory stimuli or small uniform foveal displays and match mean pixel brightness, pixel standard deviation (contrast), visual saliency, and spatial luminance distribution.

Reference: Mathôt & Vilotijević (2022); Luck (2005); Carter & Luke (2020)

### Eye Position Control, Trial Pacing, and Laboratory Lighting

Eye movements and eccentric fixation distort pupillometry via four mechanisms: optical pupil-foreshortening error (PFE); genuine physiological effort changes tied to gaze direction (e.g., looking upward requires more effort and induces real dilation relative to downward gaze; Mathôt et al., 2015a); abrupt visual-input shifts from saccades and blinks causing post-movement and post-blink constriction (Knapen et al., 2016; Yoo et al., 2021); and pre-saccadic or covert-attention adaptation to local target luminance. Pupillometry should therefore enforce central fixation or match gaze distributions across conditions rather than mixing freely with unrestricted saccade tasks.

Regarding trial pacing, the pupillary light response (PLR) begins near 200 ms (peaking around 750 ms) and orienting dilation peaks near 500 ms, whereas effort- and arousal-linked dilation builds slowly and peaks after ~1 s or later (Hoeks & Levelt, 1993). Moreover, motor actions such as keypresses or target saccades evoke response-locked dilation that distorts condition waveforms whenever reaction times (RTs) differ. Designs should include a **2–3 s** event-free measurement window before delayed responses and an intertrial interval (ITI) of **≥ 3 s** (4–6 s in the example) to reduce carryover.

Lighting control must separate **illuminance** at the participant's head (`lux`, **33 lux** in the example) from on-screen **luminance** (`cd/m²`, **33.1 cd/m²** in the example). Baseline pupil diameter should sit comfortably within **3–7 mm** (**3.5 mm** in the example) inside the **2–8 mm** physiological range, with display luminance matched to room light to prevent discomfort-glare constriction (Tyukhova & Waters, 2019).

Reference: Mathôt & Vilotijević (2022); Hoeks & Levelt (1993); Carter & Luke (2020)

## Ordered Preprocessing Pipeline for Pupillometry Data

Pupil preprocessing converts raw eye-tracker streams into clean, trial-aligned time series, and step ordering must be preserved. The recommended eight-step pipeline is: (1) parse raw files into an analysis data structure; (2) recode invalid samples and interpolate missing segments such as blinks; (3) downsample if needed; (4) convert arbitrary units to millimeters if needed; (5) apply trial-level baseline correction; (6) inspect condition-blind data-quality plots; (7) exclude outlier trials by within-participant baseline *z*-score; and (8) exclude participants only against pre-specified objective criteria.

For data structures, Python's `EyeLinkParser` and `DataMatrix` store one trial per row with time series in three-dimensional `SeriesColumn` arrays, whereas R's `gazeR`, MATLAB's `CHAP` and `PuPl`, and standard `pandas.DataFrame` tables duplicate trial metadata across sample rows at higher memory cost. When fixation and saccade segmentation is also required, see eye_tracking/event_detection.md.

Reference: Mathôt & Vilotijević (2022)

### Blink Detection and Cubic-Spline Reconstruction (blinkreconstruct)

Raw pupil traces contain **missing data** (tracker loss or eye closure, coded as `0` in EyeLink and converted to `NaN` during parsing) and **invalid data** (non-zero but distorted readings caused by partial eyelid occlusion or segmentation failure). Invalid samples must be recoded to `NaN` prior to interpolation so they do not bias condition averages.

The recursive `blinkreconstruct()` algorithm in `DataMatrix` (refined from Mathôt, 2013) identifies blink onsets from rapid downward pupil-size velocity and offsets where size stabilizes after reopening, masking a default **10 ms** margin around each blink and leaving gaps longer than **500 ms** uninterpolated. When four equidistant valid anchor points (two before onset, two after offset) lie within bounds and outside adjacent blinks, it fits smooth **cubic-spline interpolation**; otherwise it falls back to two-point **linear interpolation**.

After each blink is reconstructed, the procedure iterates recursively from the start until no further blinks are detected. Remaining samples deviating by more than **±3 SD** from the series mean or exhibiting extreme velocity jumps are marked `NaN`, and **±20 ms** margins are added around all missing intervals to strip eyelid-occlusion artifacts. Default thresholds are tuned for **1,000 Hz** EyeLink 1000 data and require verification and adjustment on other trackers or sampling rates.

Reference: Mathôt & Vilotijević (2022); Mathôt (2013)

### Downsampling Timing, Millimeter Calibration, and Baseline Correction

Because PLR latency is ~200 ms and cognitive pupil effects emerge no earlier than ~500 ms, **20 Hz** (one sample per 50 ms) suffices to detect condition differences and **100 Hz** yields smooth waveforms (e.g., downsampling 1,000 Hz by 10 to 100 Hz) while saving memory. Downsampling must occur **after** blink reconstruction so full temporal resolution remains intact for velocity-based blink edge detection; higher rates should be preserved if measuring peak constriction velocity.

Depth-sensing trackers such as Tobii report millimeters directly, whereas systems like EyeLink output arbitrary units. Analysts can calibrate arbitrary units by holding 15 printed black circles of known millimeter diameter just above the chinrest and fitting a nonlinear conversion curve (Mathôt & Vilotijević, 2022), enabling `2–8 mm` range checks and absolute comparisons (~4 mm light constriction versus ~0.1 mm cognitive dilation).

Baseline correction removes slow trial-to-trial arousal drift using a short pre-trigger window or a post-onset window shorter than the **< 200 ms** PLR latency (e.g., the first **50 ms** post-cue) to minimize blinks inside the baseline. **Subtractive baseline correction** (subtracting trial baseline mean) is recommended, whereas divisive correction amplifies near-zero baseline noise (Mathôt et al., 2018). Analysts must also guard against **regression to the mean**, which creates artificial negative correlations between baseline size and subtractive baseline-corrected responses (Mridha et al., 2021).

Reference: Mathôt & Vilotijević (2022); Mathôt et al. (2018)

### Condition-Blind Quality Plots and Trial Exclusion Criteria

Before statistical testing, researchers should generate four per-participant diagnostic plots collapsed across conditions to remain hypothesis-blind: (1) **overlaid semitransparent trial traces**—clean recordings form a smooth bundle, downward spikes signal residual unfixed blinks (rule of thumb: **≤ 5%** of trials with spikes), and traces jumping steeply upward from zero within `< 200 ms` indicate corrupted baselines; (2) **baseline pupil-size histogram** (roughly normal with mild skew) to spot ultra-small baseline outlier clusters; (3) **mean blinks per trial by condition** with 95% bootstrapped CIs (substituting missing-sample counts or Hershman et al., 2018 when native blink flags are absent) to verify blink rates do not confound conditions (Yoo et al., 2021); and (4) **mean absolute horizontal and vertical gaze deviation curves** (peaking near ~0.5° horizontal and ~0.8° vertical at 500 ms in the example).

For trial exclusion, baseline pupil sizes are *z*-scored **separately within each participant** so naturally small pupils are not penalized, and trials exceeding **`|z| > 2`** are discarded (402 trials, or **5.58%**, in the example). Participant exclusion criteria should be documented prior to inspecting results; because trial-level linear mixed-effects models (LMMs) tolerate unequal valid trial counts, properly focused recordings rarely require dropping whole participants (zero excluded in the example).

Reference: Mathôt & Vilotijević (2022); Yoo et al. (2021)

## Gaze-Angle Dependency and PFE Mechanisms in Wearable Pupillometry

Task-evoked pupil responses often span only a few percent of baseline size—for example, a 2% change on a 50 px bright-light pupil image equals ~1 px—demanding sub-millimeter precision. In single-camera near-eye head-mounted eye trackers, **pupil-foreshortening error** (PFE, also called the pupil-size artefact or PSA) introduces gaze-angle-dependent biases large enough to mask cognitive effects.

Three optical factors drive PFE: (1) **perspective foreshortening** (increasing distance between the 3D pupil and camera shrinks the image); (2) **gaze-angle foreshortening** (eye rotation tilts the circular pupil into an apparent ellipse whose area collapses toward zero at extreme eccentricity); and (3) **corneal refraction** (refraction across the cornea and aqueous humour nonlinearly magnifies and distorts the entrance pupil). Because of corneal refraction, apparent shrinkage is slower than naive cosine projection predicts, and peripheral contours resemble a convex limaçon of Pascal rather than a true ellipse (Fedtke et al., 2010). Evaluating PFE requires separating **sample**, **subject**, and **population** aggregation levels.

Earlier remote-tracker remedies (e.g., EyeLink 1000, Tobii T120/X120) include polynomial fits on effortless reading or artificial eyes (Gagl et al., 2011), screen-coordinate linear regressions explaining only 10%–20% of pupil variance (Brisson et al., 2013), and cornea-free geometric modeling reducing RMSE by 82.5% from layout geometry and 97.5% after optimization (Hayes & Petrov, 2016). In wearable headsets, however, cornea-free artificial eyes lack physiological refractive indices and adjustable pupils (Wang et al., 2017), empirical multipliers break whenever camera angles or headset fit shift, and per-user calibration (Pomplun & Sunkara, 2003) is impractical (see eye_tracking/head_mounted_natural.md).

Reference: Petersch & Dierkes (2022); Fedtke et al. (2010); Hayes & Petrov (2016); Brisson et al. (2013)

### Monocular Estimators Compared (2D-0p, 3D-1p, 3D-4p) and Validation

Petersch & Dierkes (2022) benchmark three monocular near-eye estimators on a Pupil Core headset, running both 3D methods in `pye3d-detector` (Dierkes et al., 2019):

| Method | Algorithm Source | Params | Units | Gaze / Refraction | Core Principle |
|---|---|---|---|---|---|
| 2D-0p | 2D major axis (`pupil-detectors`) | 0 | `px` | No / No | Fits 2D ellipse major axis; avoids area collapse without optics |
| 3D-1p | Świrski & Dodgson (2013) | 1 (eyeball radius) | `mm` | Yes / No | Unprojects onto tangent circle on sphere; omitting cornea shifts sphere close |
| 3D-4p | Dierkes et al. (2019) | 4 (eyeball/iris/cornea radii, index) | `mm` | Yes / Yes | Multivariate polynomial refraction correction from LeGrand raytracing |

Validation recorded **16 participants** (13 myopic [3 ≤ 0.5 D], 3 emmetropic) wearing a binocular **Pupil Core** (**120 Hz**, **400×400 px**, Pupil Capture v1.21.202) across 233 binocular sessions (**466** monocular runs, **~4×10⁶** frames). Two constant-luminance protocols suppressed physiological drift: facing a uniform matte white wall (30 cm, two 500 W lamps) for 15 s static fixation plus **60 s** slow random head sweeps (5–6 × 75 s, `< 60 s` breaks), and a dark room after 300 s adaptation with 60 s static plus **60 s** sweeps (5–6 × 120 s), plus 3-day repeats in two subjects. In parallel, **800** LeGrand raytracing runs (`n_ref = 1.3375`, eyeball `12.0 ± 1.0 mm`, cornea `7.81 ± 0.24 mm`, iris `5.57 ± 0.28 mm`) tested 500 random angles (`r ~ U(0.5, 4.5) mm`) noiselessly and with ~5% physiological fluctuations.

Analysis used 2D **circularity** (`C = minor / major`, where `C = 1` is on-axis and `C = 0.4` is **~50°** eccentricity) as a model-free angle proxy. The top **10%** highest-confidence sweep frames fit the 3D eyeball center, medians across confidence **> 0.6** sweep samples normalized each run, frames deviating **> 20%** from baseline were excluded (`< 4%` discarded), and samples were pooled into 10 equal `C` bins normalized to `0.9 < C ≤ 1.0`.

Reference: Petersch & Dierkes (2022); Dierkes et al. (2019); Świrski & Dodgson (2013)

### Sample, Subject, and Population PFE Results and Practical Guidance

At the **sample level**, even during 10 s static fixation without head movement, physiological noise yields a mean relative SD of **~5%** (up to **10%**) across all estimators, driven by 0.5–1.0 Hz oscillations and near responses in darkness plus ~10% slow drifts in bright light. During sweeps, frame-by-frame estimates still correlate with circularity `C`: **2D-0p** correlates positively (underestimating obliquely), whereas **3D-1p** and **3D-4p** correlate negatively (tending to overestimate).

At the **subject level**, three-day repeat curves overlap tightly within individuals yet diverge sharply across individuals, demonstrating that personal ocular anatomy—not minor headset refitting—governs individual PFE curves. At `C = 0.4` (~50° eccentricity), **2D-0p** underestimates by up to **7.5%** in both example subjects; **3D-1p** overestimates by **~7.5%** in Subject A and **~3%** in Subject B; and **3D-4p** reduces bias to **~2.5%** in Subject A while over-correcting to **~4% underestimation** in Subject B because population-average LeGrand constants deviate from individual eyes.

At the **population level** (16 subjects, 32 eyes), `C = 0.4` produces **> 5% systematic underestimation** in **2D-0p**, **> 5% systematic overestimation** in **3D-1p** (consistent with ~10% error near 60°), and holds **3D-4p** strictly within **±1%** across `C = 0.4..1.0`, matching the 800 raytraced simulations even under ~5% physiological noise.

Practically, group-level wearable studies should prefer calibration-free **3D-4p** to obtain physical `[mm]` within `±1%` population bias. Researchers must never assume single-trial or single-subject PFE immunity, since `~4%` subject-level residual bias equals typical cognitive dilations (`2%–5%`). Single-subject or large-saccade protocols should calibrate individual circularity-binned curves under constant light or adopt personalized/aspheric optical models such as the Navarro eye model (Navarro et al., 1985).

Reference: Petersch & Dierkes (2022); Navarro et al. (1985)

## Time-Series Statistical Analysis and Multiple-Comparison Control

Pupil diameter forms a continuous, strongly **autocorrelated** time series. Across a 3,000 ms window binned every 10 ms (300 samples), running 300 separate linear mixed-effects models (LMMs) with baseline-corrected pupil size as dependent variable, condition as fixed effect, and participant as random effect yields 125 samples at `p < .05` in the example dataset, yet naive pointwise testing inflates Type I and family-wise error rates.

Because neighboring samples are non-independent, Bonferroni correction—which assumes independent tests—is overly conservative. Conversely, ad-hoc contiguity rules such as requiring `p < .05` for at least 200 consecutive milliseconds (Mathôt et al., 2017) provide no formal error-rate guarantee and are no longer recommended. Analysts should select among predetermined windows, cluster-based permutation testing, or cross-validated LMMs depending on prior hypotheses and compute budgets, whereas specialized questions such as peak latency, phase synchrony, or rapid serial visual presentation (RSVP) deconvolution require dedicated dynamic models (Wierda et al., 2012; Reilly et al., 2021).

Reference: Mathôt & Vilotijević (2022); Maris & Oostenveld (2007)

### Predetermined Windows, Cluster Permutation, and Cross-Validated LMM

The table compares the three formal time-series approaches on the example dataset (750–3,000 ms window, 300 samples, ~2 s per LMM):

| Method | Multiple-Comparison Mechanism | Example Runtime | Example Result | Key Trade-offs |
|---|---|---|---|---|
| Predetermined window + single LMM | Averages each trial across an a priori interval (1 test) | `< 5 s` | `z = 2.28, p = .023` | Zero multiple-comparison penalty, but effect timing is hard to specify outside direct replications |
| Cluster-based permutation test | Shuffles trial condition labels 1,000 times for null cluster distribution (Maris & Oostenveld, 2007) | `≥ 600,000 s` (~1 week) with LMMs | 125-sample cluster | Faster with repeated-measures ANOVA, but condition-level averaging sacrifices trial-level power |
| Cross-validated LMM (recommended) | 4-fold interleaved split (75% train locates peak `\|z\|` sample, 25% test evaluated in 1 final LMM) | `~5 min` | `z = 2.92, p = .004` (samples 261 & 297, mean 279) | No a priori window required, preserves trial-level power, deterministic; run per main effect or interaction |

Implemented in the Python `time_series_test` package, cross-validated LMM separates effect localization from statistical inference across disjoint folds, eliminating circular double-dipping (Kriegeskorte et al., 2009). Using random-intercept-only LMMs during training localization and adding by-participant random slopes (Barr et al., 2013) only in the final test model cuts runtime from ~40 min to ~5 min without sacrificing inferential rigor.

Reference: Mathôt & Vilotijević (2022); Maris & Oostenveld (2007); Barr et al. (2013)

## Wearable Pupillometry Workflow and Exported Metrics in HMET Analyzer

HMET Analyzer natively supports AIS Glasses, Sol Glasses, and AdHawk MindLink, alongside custom imports for Pupil Labs and Tobii recordings. Before interpreting wearable pupil measures, analysts should verify whether the source outputs uncalibrated 2D pixels (`px`) or refraction-corrected 3D millimeters (`mm`), and avoid interpreting large off-axis gaze excursions as cognitive constriction (see eye_tracking/head_mounted_natural.md for coordinate mapping).

During preprocessing and multimodal synchronization, the Events page filters blinks and out-of-frame gaze samples, smooths traces, and fills short gaps prior to event classification (see eye_tracking/event_detection.md). When pairing wearable recordings with external hardware streams or scene cameras, the Sync page aligns timestamps using clock drift compensation.

Reference: Mathôt & Vilotijević (2022); Petersch & Dierkes (2022); Carter & Luke (2020)

### Exported Pupil Metric Definitions and Boundary Rules

According to the HMET Analyzer metric registry (`statistics_registry.py` v3), three pupil metrics are exported at both frame (`FRAME`) and condition-cell (`CELL_SUMMARY`) levels:

| Metric Key | Units | Computation and Boundary Filtering Rules | `MISSING` Semantics |
|---|---|---|---|
| `pupil_mean_mm` | `mm` | Arithmetic mean of combined left/right pupil diameters (`mm`) after per-eye validity and blink/occlusion filtering with a **±20 ms** blink-edge margin | `MISSING` when per-eye validity or occlusion status is unavailable |
| `pupil_sd_mm` | `mm` | Sample standard deviation of combined valid pupil samples outside blinks (**±20 ms** blink-edge margin) | `MISSING` when per-eye validity or occlusion status is unavailable |
| `pupil_change_rate_mean_mm_s` | `mm/s` | Mean `\|Δp\|/Δt` across contiguous valid **same-eye-mode** pairs outside blinks (**±20 ms** margin) without gaps exceeding **2.5×** median sampling interval | `MISSING` when pupil validity or contiguous same-eye-mode timestamps are unavailable |

All three metrics enforce a **±20 ms** blink-edge margin matching the eyelid-occlusion boundary rule in `blinkreconstruct()`. Computing `pupil_change_rate_mean_mm_s` as absolute velocity `|Δp|/Δt` in `mm/s` keeps change-rate values invariant across tracker sampling rates (e.g., 50 Hz versus 120 Hz), while restricting pairs to contiguous same-eye-mode samples (`LR`–`LR`, `L`–`L`, or `R`–`R`) prevents binocular-to-monocular (`LR↔L/R`) switches from injecting artificial baseline step spikes.

Reference: HMET Analyzer metric registry (statistics_registry.py); Mathôt & Vilotijević (2022)
