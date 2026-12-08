# Head-Mounted and Natural-Environment Eye Tracking

## Headset Slippage Causes and Robustness Mechanisms

During free movement, speaking, facial expressions, perspiration, or pushing the glasses frame back up shifts a head-mounted eye tracker relative to the eyes—a phenomenon known as slippage. Even with tightened headbands and nose pads, facial muscle deformation and routine motion alter the geometric relationship between the eye cameras and the eyeball, invalidating manufacturer accuracy specifications measured under stationary bench conditions.

Slippage resistance depends primarily on the gaze-estimation software model paired with camera geometry rather than strap tension alone (Niehorster et al., 2020). Setups relying on a 3-point planar mapping (e.g., SMI ETG 2.0 with one camera and six corneal glints per eye) lose geometric invariance as soon as the camera translates or tilts, yielding > 1° full-field offsets during minor facial activity. Monocular 3D eyeball-center models (e.g., Pupil Capture 3D mode) aim to absorb camera translation in principle, yet real facial deformation frequently destabilizes the fit or drops pupil confidence below 0.6, triggering heavy sample loss. By contrast, binocular dual-camera multi-glint modeling (Tobii Pro Glasses 2, two eye cameras and six glints per eye) and glint-free 3D pupil-edge/pose estimation on open camera streams (EyeRecToo with PuReST + Grip; Santini et al., 2019) constrain error increases to ≤ 0.8° under 1–2 cm headset shifts.

This slippage robustness entails a clear precision trade-off. In start-versus-end nine-point validations after headset repositioning, Tobii and Grip preserved baseline accuracy with steady data loss (< 0.6% for Grip; ~4% for Tobii), whereas Pupil-labs data loss jumped from < 2% to 24% and SMI RMS-S2S and STD degraded markedly. During pre-slippage stationary baseline, however, Grip and Tobii exhibited more than double the RMS-S2S and STD of Pupil-labs and SMI, demonstrating that robustness against mechanical displacement came at the expense of higher sample-to-sample jitter.

Reference: Niehorster et al. (2020); Santini et al. (2019)

### Quantitative Slippage Error and Spatial Degradation Across Four Setups

Niehorster et al. (2020) tested nine participants (18 recordings per setup) facing a 105 × 73 cm (40° × 28°) grid at 1.5 m across stationary fixation, vowel repetition (simulated speech), ~1 Hz eyebrow raises, and ~1 Hz manual horizontal, vertical, and depth headset translations of 1–2 cm. Mean median angular deviation and non-blink data loss across conditions are summarized below:

| Condition | Tobii Dev. / Loss | Grip Dev. / Loss | Pupil-labs Dev. / Loss | SMI Dev. / Loss |
|---|---|---|---|---|
| Stationary baseline | 0.8° / ≤ 5.4% | 1.1° / ≤ 5.4% | 1.8° / 3.0% | 1.0° / ≤ 5.4% |
| Speaking (vowels) | 1.0° / ≤ 5.4% | 1.2° / ≤ 5.4% | 2.6° / 9.1% | 2.0° / ≤ 5.4% |
| Facial expression (eyebrows) | 1.1° / ≤ 5.4% | 1.5° / ≤ 5.4% | 4.8° / 30% | 2.6° / ≤ 5.4% |
| Manual shift (1–2 cm) | 1.4°–1.5° / ≤ 5.4% | 1.6°–2.0° / ≤ 5.4% | 7.6°–9.2° / 25%–47% | 15°–26° / ≤ 5.4% |

Running the exact same Pupil camera hardware through open-source EyeRecToo Grip restored slippage robustness comparable to Tobii without corneal glints. Nine-point validation (±17° H, ±11° V) also revealed distinct spatial patterns: all setups performed best centrally and worst at corners. Grip degraded diagonally—from 1.44° top-left (RMS-S2S 0.56°) to 2.81° bottom-right (RMS-S2S 1.80°)—because 3D pupil slant estimation grows noisier as the pupil plane turns frontoparallel to the eye camera. Tobii degraded specifically on the top row (+11° upward: 2.71°–5.25° deviation, 5.56%–16.26% loss) due to its downward-angled scene camera, and its 100 Hz mode introduced a 0.33°–1° sawtooth oscillation absent at 50 Hz, prompting recommendation of 50 Hz only.

Reference: Niehorster et al. (2020); Santini et al. (2019)

### Group-Confound Risks and Slippage Validation Protocols

When experimental groups or conditions differ in speech rate, facial expressiveness, or physical motion, slippage-sensitive eye trackers convert behavioral differences into systematic gaze artifacts. High-risk comparisons include speakers versus listeners in dyadic dialogue, ASD versus neurotypical groups analyzed on small facial AOIs (e.g., Freeth & Bugembe, 2018), attentive versus distracted learners, and clinical populations (ADHD, Alzheimer's, Parkinson's) versus healthy controls. Abrupt gaze shifts from slippage also distort velocity dynamics, causing event detectors to misclassify stable fixations as false saccades or smooth pursuit.

Three procedural safeguards apply across collection and HMET Analyzer workflows. First, verify and recalibrate regularly: repeat calibrations at session start and end, after strenuous movement (e.g., climbing), and whenever a participant bumps the glasses, interleaved with single-target checks; because 3D models still drift over minutes and vendor UIs rarely report quantitative error, verify 3–5 stationary points visually right after calibration (up to 8–10 iterations for 9-point Pupil setups) and recalibrate every 1–2 minutes in demanding protocols (MacInnes et al., 2018; Evans et al., 2012). Slippage-sensitive systems should undergo speech/expression pretests on the target population. Second, after importing recordings into HMET Analyzer (native AIS, Sol, MindLink, plus custom Pupil Labs and Tobii imports), enable blink/out-of-frame removal, smoothing, and short-gap filling on the Events page before running 100 deg/s I-VT, and inspect the fixation duration histogram and multi-track timeline for jitter-driven false saccades (see `eye_tracking/data_quality_sampling.md`). Third, size dynamic AOI margins on the AOI page (Frame SAM2 or Photo YOLO) for measured slippage, verify borderline cases in AOI Review, and audit spatial alignment after clock-drift compensation on the Sync page.

Reference: Niehorster et al. (2020); MacInnes et al. (2018); Evans et al. (2012); Freeth & Bugembe (2018)

## Geometric Principles and Depth Mismatch of Monocular Parallax Error

In video-based monocular head-mounted gaze trackers, the forward scene-camera optical center ($O_S$) and the eyeball center of rotation ($O_E$) are non-coaxial. Whenever a participant fixates a target plane at depth $d_f$ differing from the calibration plane depth $d_c$, gaze estimates exhibit a systematic spatial offset called parallax error. In a 2D view, if gaze shifts along the exact same visual axis to a nearer or farther plane, conventional eye cameras cannot detect lens accommodation, so the eye image remains unchanged and the tracker projects the calibration-plane intersection onto the scene frame instead of the true target point. Given scene-camera-to-eye separation $O$, calibration distance $C$, and depth offset $D$ from the calibration plane, angular parallax error approximates $E = O \cdot D / C$ (Evans et al., 2012). Optically, only a half-silvered mirror visor aligning the scene camera projection center with $O_E$ eliminates parallax directly (Velez & Borah, 1989).

With fixed camera mounting, parallax error grows asymmetrically around $d_c$: error equals zero only when $d_f = d_c$, climbs steeply when targets are closer than the calibration plane ($d_f < d_c$), and levels off much more gently in image-plane and visual-angle coordinates when targets lie farther away ($d_f > d_c$; Mardanbegi & Hansen, 2012). Empirical multi-distance testing (MacInnes et al., 2018) confirms this behavior: Pupil Labs, SMI, and Tobii Pro Glasses 2 showed equivalent accuracy at 1 m, whereas at 3 m Tobii—restricted to a single 0.8–1.2 m calibration point—deteriorated sharply relative to depth-matched Pupil Labs (`p < 0.001`) and SMI (`p < 0.05`). For a 2–10 m operating range, calibrating at $d_c \approx 5\text{ m}$ yields noticeably lower average parallax error than calibrating at 1.5 m or 3 m.

Reference: Mardanbegi & Hansen (2012); Evans et al. (2012); MacInnes et al. (2018); Velez & Borah (1989)

### Epipolar Geometry, Visual-Axis Offset, and Camera Pose Effects

Non-coaxial monocular trackers function geometrically like a stereo pair governed by epipolar geometry. In a head-fixed frame $(X_E, Y_E, Z_E)$ centered at $O_E$ ($Z_E$ forward, $X_E$ left, $Y_E$ upward), the scene camera projection matrix $C = K[R \mid t]$ depends on translation $T_r = (t_x, t_y, t_z)$ and rotation $R = (\alpha_x, \alpha_y, \alpha_z)$. Approximating gaze along the optical axis maps all depths along one gaze ray onto a single epipolar line in the scene image, with all epipolar lines intersecting at the epipole (projection of $O_E$). Incorporating the anatomical offset between the optical and visual axes (right-eye horizontal $\alpha = +5^\circ$, vertical $\beta = 1.5^\circ$, corneal center $O_C$ at $d = 5.3\text{ mm}$ from $O_E$) pivots gaze around $O_C$, preventing exact single-point convergence of epipolar lines yet leaving overall magnitude and directional patterns practically unchanged.

The table compares how three scene-camera mounting poses alter epipole position and image-plane parallax distribution (Mardanbegi & Hansen, 2012):

| Camera Pose (Baseline $T_r = (0, 0.05\text{ m}, 0)$, $f = 0.005\text{ m}$) | Epipole Location | Image-Plane Error Distribution |
|---|---|---|
| Lateral/vertical shift $t_x$ or $t_y$ ($t_z = 0, R = 0$) | At infinity | Uniform magnitude and direction across image; larger offset ($t_y = 0.05\text{–}0.09\text{ m}$) scales error proportionally |
| Forward $Z_E$-axis shift $t_z$ ($t_z = 0, 0.02, 0.06\text{ m}$) | Inside or near image | Non-uniform: zero error at epipole, wider upper–lower bounds elsewhere; $t_x / t_y$ steer epipole onto task center |
| Pan/tilt rotation ($\alpha_x = 20^\circ$ tilt, $t_z = 0.02\text{ m}$) | Returned toward infinity | Restores uniform error vector directions across the image with similar magnitude bounds |

Reference: Mardanbegi & Hansen (2012); Young & Sheena (1975)

### Parallax Mitigation, AOI Margin Sizing, and Spatial Mapping

Controlling monocular parallax combines depth-matched calibration with geometric optimization. Calibrate at the primary working distance, or bias $d_c$ slightly toward the far side in multi-depth tasks: with a $O = 2\text{ cm}$ above-eye scene camera, calibrating at $C = 5\text{ m}$ keeps vertical parallax within $0.25^\circ$ from 2.5 m to infinity, while closer targets (< 2.5 m, such as nearby teammates) must be excluded or handled with a separate near-range offline calibration applied to those segments (Evans et al., 2012). Because binocular vergence depth estimation alone remains reliable only within roughly 60 cm, 3D compensation beyond arm's reach requires pairing with an RGB-D time-of-flight sensor (Harston & Faisal, 2022), alongside mechanically minimizing $T_r$ and aiming the zero-error epipole toward critical task zones.

In HMET Analyzer, dynamic AOI segmentation on the AOI page (Frame SAM2 click tracking, Photo YOLO trained on ≥ 2 photos, or pre-trained BDD100K YOLO) operates in scene-camera pixel coordinates. When fixated objects sit substantially closer than $d_c$, expand AOI margins preferentially along the camera-to-eye offset axis (e.g., vertically for above-eye scene cameras) and verify borderline fixations in fixation-by-fixation AOI Review. Likewise, when projecting head-mounted gaze onto an external HD camera on the Sync page across multi-depth scenes, any uncompensated upstream parallax in scene coordinates propagates directly into the external-camera mapping.

Reference: Mardanbegi & Hansen (2012); Evans et al. (2012); Harston & Faisal (2022)

## Outdoor and Natural-Illumination Field Eye-Tracking Protocols

Moving eye tracking out of darkened labs introduces intense sunlight, absent planar displays, unconstrained walking, and simultaneous multi-observer logistics (Evans et al., 2012). Portable outdoor video-oculography (VOG) headsets typically sample at 30–60 Hz (up to 120–200 Hz on higher-rate models) with ~0.8°–2° real-world accuracy. Eye cameras mounted below or lateral to the eye (e.g., Positive Science's 36° × 25° monochrome camera obstructing < 1% of peripheral vision) preserve forward sightlines, yet downward note-taking and extreme upward gazes still suffer eyelid occlusion (Harston & Faisal, 2022).

Bright daylight disrupts dark-pupil and pupil–corneal reflection (P-CR) tracking through three physical mechanisms. First, ambient infrared sunlight floods the eye sensor or casts uneven eye-socket shadows; large-brimmed straw hats on sunny days (unnecessary when overcast) or cloth/welding-mask IR shields in terrain-walking studies block overhead glare. Second, intense illumination constricts pupils and triggers squinting (7 of 37 field participants squinted at every outdoor site, 5 of whom never squinted indoors, exacerbated by snow and water glare), causing lower lids and lashes to occlude the pupil and induce false pupil locks. Third, a below-eye IRED projects its CR onto the lower eyeball, where even mild squinting blocks it (roughly one-third of outdoor videos lost CR almost continuously) while ambient and lash glints cause false CR matches. Field teams therefore record raw eye and scene videos offline—avoiding real-time multi-subject bottlenecks—and calibrate with a fist-sized 6 cm high-contrast bullseye target visible even when center glare washes out small X markers.

Reference: Evans et al. (2012); Harston & Faisal (2022); Babcock & Pelz (2004)

### Outdoor Data Loss Audit, Assisted Recovery, and Pupil-Only Fallback

An audit of 82 outdoor geology videos found only 41 (50%) mostly clear throughout, alongside 16 with prolonged squinting, 14 with frequent ambient reflections, and 11 combining both squinting and reflections (Evans et al., 2012). To measure recovery from assisted pupil coding—where human operators restrict pupil search boxes, mark obscured pupils, or force track loss—the authors compared automatic versus assisted fixation time across 40 videos (10 per category):

| Video Category (N = 10 each) | Automatic (% Fixation Time) | Assisted (% Fixation Time) | Paired t-Test |
|---|---|---|---|
| Indoor clear | 82.48% | 82.58% | `t = -0.12` (n.s.) |
| Outdoor clear | 72.22% | 80.96% | `t = -3.88, p < 0.01` |
| Outdoor squinting | 46.03% | 70.61% | `t = -5.77, p < 0.001` |
| Outdoor reflections | 58.50% | 67.64% | `t = -3.63, p < 0.01` |

A mixed-model ANOVA confirmed significant effects of detection method (`F(1,36) = 59.72, p < 0.001`), video category (`F(3,36) = 14.26, p < 0.001`), and their interaction (`F(3,36) = 13.69, p < 0.001`). Assisted coding yielded no benefit indoors, yet recovered ~8.7 percentage points in clear outdoor recordings and raised squinting recovery from 46.03% to 70.61%. Consequently, outdoor trackers must fall back gracefully to pupil-only estimation when CR drops out—never discarding valid pupil frames—and expose search-region limits and CR-disable toggles.

Reference: Evans et al. (2012)

### Wide-Field Outdoor Calibration: Moving-Target vs Head-Tick

To cover wide field-of-view angles outdoors without fixed grids, Evans et al. (2012) compared two procedures across 8 participants viewing 13 central and 12 peripheral targets on identical offline eye/scene video: a moving-target routine (following a partner's thumb across five stops, constrained by partner height and arm span) and a vestibulo-ocular reflex (VOR) head-tick routine (fixating one stationary target while stepping the head ~10° across 8 cardinal/diagonal directions × 5 steps, yielding 25–30 asterisk-pattern points solo). Table results summarize error and duration:

| Calibration Method | Central Error (x) | Central Error (y) | Peripheral Error (x) | Peripheral Error (y) | Duration |
|---|---|---|---|---|---|
| Moving target | 0.63° | 0.53° | 1.38° | 1.61° | 14.92 s |
| Head tick | 0.51° | 0.68° | 0.89° | 1.19° | 66.37 s |

Central targets were significantly more accurate than peripheral targets (`F(1,7) = 51.48, p < 0.001`), with a significant Location × Method interaction (`F(1,7) = 6.74, p < 0.05`): both methods matched centrally, whereas head-tick calibration significantly outperformed moving-target calibration in the periphery at a cost of ~51 s extra duration (`t(7.15) = 3.91, p < 0.01`). Moving-target calibration suits fast central-field checks, while head-tick VOR calibration is preferred for wide peripheral coverage or solo operation instead of head-restrained 3×3 or 4×4 grids (Harston & Faisal, 2022).

Reference: Evans et al. (2012); Harston & Faisal (2022)

## Egocentric Dynamic Gaze Mapping and Cross-Device Synchronization

Because a head-mounted world camera moves with the wearer, raw gaze coordinates are egocentric rather than anchored to world objects. During walking or head turns, a stationary environmental target shifts continuously across scene-camera pixels in position, scale, and perspective, rendering static screen AOIs unusable. Manual frame-by-frame AOI coding is labor-intensive and hard to reproduce; placing active IR markers or physical fiducial markers (e.g., Walker et al., 2017) automates tracking on nearby planes but introduces salient visual landmarks that bias natural viewing.

Earlier field-mapping strategies each carry clear constraints: SLAM environment mapping (e.g., ASL GazeMap) struggles with foreground–background depth parallax outside 2D planes; feature-based or semantic object classifiers (Brône et al., 2011 SURF matching; SemantiCode) handle 3D objects at varying depths but yield AOI labels without within-AOI coordinates; and plotting fixation center frames onto 2D panoramas requires heavy manual effort (Evans et al., 2012). MacInnes et al. (2018) addressed this by matching local visual features directly between each scene frame and a high-resolution 2D digital reference image without artificial markers. Similarly, HMET Analyzer's AOI page provides markerless dynamic mapping via Frame-mode SAM2 click segmentation, Photo-mode YOLO (trained on ≥ 2 photos), and pre-trained BDD100K YOLO, paired with fixation-by-fixation AOI Review and 22 exported metrics (including `aoi_dwell_time_ms` and `first_fixation_latency_ms`; see `eye_tracking/aoi_metrics_reporting.md`).

Reference: MacInnes et al. (2018); Evans et al. (2012); Walker et al. (2017); Brône et al. (2011)

### SIFT/FLANN/RANSAC Mapping Pipeline, Two-Step Strategy, and Failure Modes

MacInnes et al. (2018) released an OpenCV pipeline that extracts reference keypoints once from a tightly cropped reference image and processes each world-camera frame independently in three steps: (1) extract 128-D Scale Invariant Feature Transform (SIFT) keypoints and match against reference descriptors via Fast Approximate Nearest Neighbor (FLANN: 5 trees, 10 checks, 0.5 Euclidean distance ratio; license-free BRISK, FAST, or ORB can substitute for SIFT); (2) estimate a planar homography matrix via RANSAC (requiring ≥ 4 inlier pairs) to reject outlier matches; and (3) multiply frame-aligned binocular normalized gaze coordinates by that homography to project gaze onto reference-image pixels. For visually sparse calibration grids lacking SIFT texture, a two-step transformation embeds the grid inside a feature-rich border image: each video frame maps to the border via SIFT + RANSAC, followed by a single precomputed static homography from the undistorted border image to the grid.

Because frames are solved independently, head motion between frames does not break tracking, yet four failure modes remain: planar homography fails on 3D objects (which require 3D depth/reconstruction) and low-texture monochrome or minimalist surfaces; targets exiting the scene FOV or blurred by rapid head turns at 25–30 fps lose matches; uncorrected wide-angle lens distortion degrades peripheral linearity; and serial CPU execution takes ~1.5 s/frame (~90 min for 2 min at 30 fps), requiring parallelization or Lucas–Kanade optical-flow search constraints. Moreover, mapping accuracy remains bounded by upstream tracker calibration accuracy.

Reference: MacInnes et al. (2018); Lowe (2004); Muja & Lowe (2009); Lucas & Kanade (1981)

### Cross-Device Time Synchronization, Clock Drift, and External HD Mapping

Multimodal naturalistic studies often combine wearable eye trackers with stimulus PCs, whole-body inertial suits (e.g., Harston & Faisal, 2022 pairing 120 Hz SMI ETG 2W with 17 9-axis XSENS IMUs sampling 66 DOFs at 60 Hz), and tripod-mounted external cameras (e.g., GoPro). Independent hardware clocks create both initial offsets and cumulative clock drift over long recordings.

Visual sync cues provide robust cross-device alignment without hardware trigger cables: MacInnes et al. (2018) displayed a 3 s red square followed by a complex textured start image timestamped on the task PC within view of the world camera, then used SIFT matching offline to pinpoint the exact start frame; Dowiasch et al. (2020) similarly detected a 4-frame (33 ms) 5° gray square in scene video. Long sessions also require post-hoc linear or piecewise clock-drift compensation between streams. In HMET Analyzer—which natively supports AIS Glasses (Class 4), Sol Glasses, and AdHawk MindLink alongside custom imports for Pupil Labs and Tobii—the Sync page implements both time synchronization with clock-drift compensation and spatial gaze mapping onto an external HD camera, unifying egocentric gaze with a fixed third-person view.

Reference: MacInnes et al. (2018); Harston & Faisal (2022); Dowiasch et al. (2020)

## Embodied Eye–Head Coordination, Event Challenges, and Mobile Benchmarks

Everyday visual sampling is tightly coupled to body action: the < 2° fovea executes roughly 3 saccades per second in anticipatory lock-step with grasping, locomotion, and interceptive sports (Harston & Faisal, 2022). Static head-fixed paradigms fail to capture this active-sensing loop—free natural exploration differs significantly from head-fixed passive viewing of the exact same first-person egovideo in spatial gaze distribution, fixation counts, oblique saccade proportion, saccade amplitude, and peak velocity. Simple linear regression shows that current head, shoulder, and spine posture and kinematics alone predict 60% of variance in gaze location, with head motion as the strongest predictor.

Computational attention modeling has evolved accordingly from bottom-up 2D saliency toward embodied 3D frameworks. Classical intensity/orientation/color models (Itti et al., 1998) achieve only 57%–68% accuracy in natural behavior while ignoring depth, motion parallax, and central bias; DeepGaze II improves static AUC via CNN object features, yet still lacks body kinematics and task-goal dynamics. Newer pipelines pair Vectorized AutoRegressive models with eXogenous body inputs (VARX, linking 2-DOF gaze and 66-DOF body kinematics) with the Embodied Semantic Fovea (ESF, fusing binocular 3D gaze, RGB-D sensors, SemanticFusion surfel SLAM, and DeepLab segmentation), supported by dynamic multimodal benchmarks including Gaze-in-Wild (120–200 Hz Pupil Core + 100 Hz 6-axis head IMU + depth), TEyeD (> 20 million frames with 3D eye landmarks), and DHF1K/VR 360° datasets.

Reference: Harston & Faisal (2022); Land et al. (1999); Foulsham et al. (2011); Kothari et al. (2020)

### Event Classification and Denoising Under Free Motion and Low Frame Rates

Free head and body motion blurs classical head-fixed boundaries among fixations, saccades, vergence, smooth pursuit, and the vestibulo-ocular reflex (VOR; Harston & Faisal, 2022). When stabilizing gaze on a stationary target during walking or head turns, compensatory VOR rotates the eyes opposite to the head, creating substantial eye-in-head velocity during true world-anchored fixations; tracking moving objects adds smooth pursuit. At 30–60 Hz wearable rates, velocity-based peak saccade metrics fail, and feeding noisy P-CR glint centroids into dispersion detectors fragments fixations: across 20 outdoor videos with visible CR, switching from pupil-only to P-CR inflated fixation count from 265 to 302 (`t(19) = 6.00, p < 0.001`) and shrank mean duration from 293.4 ms to 221.6 ms (`t(19) = -12.93, p < 0.001`; Evans et al., 2012).

Three practical steps mitigate event-detection distortion outdoors. First, compute temporal fixation boundaries from the larger, lower-noise pupil-only signal (e.g., ≥ 3 frames ≈ 100 ms at 30 Hz within ≤ 8 px ≈ 0.9° frame shift) while taking spatial coordinates from P-CR when available. Second, subtract inter-frame scene-camera motion before dispersion thresholding to compensate VOR: in a 5 s horizon scan, motion compensation increased detected fixations from 13 (2,069 ms) to 23 (4,638 ms) and merged fragmented 100/133/100 ms intervals into one 333 ms fixation. Third, because uneven track loss depresses raw counts, favor **mean fixation duration** outdoors. On HMET Analyzer's Events page, single-stream angular-velocity I-VT (default 100 deg/s, without head-IMU VOR compensation or a separate pursuit class) should be preceded by blink/out-of-frame removal, smoothing, and short-gap filling, then checked against native events, the fixation duration histogram, saccade main sequence (`saccade_amplitude_mean_deg`, `saccade_peak_velocity_mean_deg_s`), and the multi-track timeline (`fixation`/`blink`/`saccade`; see `eye_tracking/event_detection.md`).

Reference: Evans et al. (2012); Kinsman et al. (2012); Harston & Faisal (2022)

### Mobile vs Stationary Trackers: Quantitative Benchmarks and Substitution Limits

Moving from bench specifications into indoor natural viewing degrades mobile accuracy from ~0.5°–0.62° to 0.8°–1.4° and precision from 0.05°–0.1° to 0.16°–0.5°, while sampling rates (100–230 Hz) remain below lab systems (500–2,000 Hz). Across 1–3 m and ±10° indoor benchmarks (MacInnes et al., 2018), overall mean accuracy/precision reached 0.84° / 0.16° for Pupil Labs 120 Hz, 1.21° / 0.19° for SMI ETG 2.6, and 1.42° / 0.34° for Tobii Pro Glasses 2.

To isolate hardware and default detector effects from head motion, Dowiasch et al. (2020) tested mobile EyeSeeCam (ESC, 230 Hz, 5-point laser grid) against lab EyeLink II (ELII, 500 Hz, 9-point + online drift correction) under chin-rest restraint:

| Metric | EyeLink II (ELII, 500 Hz) | EyeSeeCam (ESC, 230 Hz) | Source of Difference & Statistical Finding |
|---|---|---|---|
| Default saccade mean velocity | 207 ± 10°/s (30°/s cutoff) | 292 ± 26°/s (100°/s cutoff) | Tail clipping yields `p = 10⁻⁴`; vanishes under unified 100°/s (`p = 0.14`) |
| Saccade amplitude / peak velocity | 9.5 ± 0.4° / 391 ± 37°/s | 9.1 ± 1.3° / 410 ± 48°/s | No group-mean difference (unified `p = 0.78 / 0.83`) |
| Absolute fixation error (10° periph.) | 0.5 ± 0.2° (periph. 0.36°–0.74°) | 1.3 ± 0.5° (periph. 1.18°–2.74°) | ESC lacks 4-corner calibration & shows 180° hemifield reversal (lower cam vs upper hot mirror) |
| Circular 10°/s pursuit gain | 1.00 ± 0.06 | 1.08 ± 0.05 | `p = 0.02`; 100°/s misses ~1° catch-up saccades, inflating steady-state gain |
| Intra- / Inter-individual SD | 0.24° / 0.33° (fixation error) | 0.31° / 1.20° (fixation error) | Similar intra-individual repeatability; 2–3.6× higher inter-individual SD on ESC (glasses/fixed optics) |

Consequently, mobile trackers **can substitute** for lab systems on group-averaged saccade amplitude, peak velocity, detector-matched mean velocity, linear pursuit gain, and uncalibrated relative metrics in clinical groups. They **cannot substitute** for < 0.5° single-trial absolute accuracy across the field, microsaccades or ~1° catch-up saccades, sub-5 ms saccade duration timing (requiring 500–2,000 Hz), or raw cross-system pooling without unified event detection.

Reference: Dowiasch et al. (2020); MacInnes et al. (2018)
