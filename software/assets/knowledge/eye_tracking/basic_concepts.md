# Fundamental Concepts and Hardware Architectures in Eye Tracking

## Visual Anatomy and the Eye-Mind Link

High-acuity human vision is concentrated in the fovea centralis at the center of the retina. The fovea spans roughly 1.5 mm in diameter, and its densest cone-receptor core is only 250–300 µm wide, subtending about 1°20' of visual angle out of roughly 140° per eye—approximately the size of a thumbnail at arm's length. Surrounding regions—the parafovea and the peripheral retina—capture progressively coarser, low-frequency detail and motion cues. Because high-resolution sampling is confined to less than 2° of visual angle, the eyes must move roughly three times per second during everyday behavior to align the fovea with objects currently being processed or acted upon, a tight temporal and spatial coupling known as the eye-mind link.

Although observers decide what to inspect and when to shift gaze, fine-grained oculomotor execution relies largely on reflexive neural circuits and is poorly recalled afterward (Clarke et al., 2017; Kok et al., 2017). Eye tracking therefore reveals non-conscious visual attention and cognitive processing. Visual signals travel via the optic nerve (CN II) to the thalamus and occipital cortex before distributing across parietal, temporal, and frontal networks. Neurological and neuropsychiatric conditions—including Alzheimer's disease, ADHD, schizophrenia, traumatic brain injury, and autism—perturb this distributed control network in measurable ways, supporting clinical assessment applications.

Reference: Carter & Luke (2020); Rayner (2009); Harston & Faisal (2022)

### Extraocular Muscles, Pupillary Pathways, and the Cortical–Brainstem Control Network

Six extraocular muscles arranged in three opposing pairs rotate each eye within the orbit: superior and inferior recti produce elevation and depression, lateral and medial recti drive abduction and adduction, and superior and inferior obliques execute incyclotorsion and excyclotorsion. These muscles are innervated by the oculomotor (CN III), trochlear (CN IV), and abducens (CN VI) cranial nerves.

Inside the iris, pupil diameter is governed by autonomic antagonism between the sympathetic dilator pupillae (long ciliary nerve) and parasympathetic sphincter pupillae (short ciliary nerve), while lens accommodation is controlled by ciliary muscle contraction and zonular fiber tension (see `eye_tracking/pupillometry.md` for pupillometry protocols and luminance control). Centrally, motor plans generated across cortical eye fields—frontal eye fields (FEF), cingulate eye fields (CEF), parietal eye fields (PEF), supplementary eye fields (SEF), MT/MST, and dorsolateral prefrontal cortex (DLPFC)—are integrated through brainstem hubs including the superior colliculus (SC), vestibular and cerebellar pathways, and the paramedian pontine reticular formation (ppRF) before activating cranial motor nuclei. Focal lesions yield distinct deficits: abducens nerve damage restricts outward eye rotation, DLPFC lesions elevate antisaccade error rates without limiting ocular mobility, and Parkinson's disease attenuates microscopic ocular tremor.

Reference: Carter & Luke (2020); Netter (2017); Müri & Nyffeler (2008)

## Fundamental Characteristics of Fixations and Saccades

Most eye-tracking analyses center on fixations and saccades. A fixation is a period during which the eyes remain relatively still on a visual target to acquire information, typically defined in head-restrained paradigms by low spatial dispersion or low eye-in-head angular velocity. Adult fixations typically last 180–330 ms, varying with stimulus complexity, task demands, and viewer expertise. Even during steady fixation, the eye executes microscopic tremor, slow drift, and tiny microsaccades that prevent retinal photoreceptor adaptation and visual fading.

Saccades are rapid ballistic jumps that relocate the fovea between fixations. During a saccade, visual sensitivity is actively suppressed (saccadic suppression), rendering the viewer functionally blind mid-flight to mask retinal image smear. Peak saccade velocity and duration scale systematically with jump amplitude along the main sequence (Bahill et al., 1975): typical reading saccades span roughly 2° (~30 ms), whereas scene-viewing saccades average about 5° (40–50 ms). In HMET Analyzer's Events page, default angular-velocity I-VT (100 deg/s) separates fixations from saccades (blinks come from the device's own labels, not from the velocity threshold) while displaying a fixation duration histogram, saccade main-sequence scatter plot, and multi-track event timeline (`fixation`, `blink`, `saccade`); algorithmic thresholds and preprocessing options are detailed in `eye_tracking/event_detection.md`.

Reference: Carter & Luke (2020); Bahill et al. (1975); Nyström & Holmqvist (2010)

### Physiological and Signal Characteristics of Glissades and Blinks

A post-saccadic glissade is a brief wobbling movement—a dynamic overshoot or undershoot—immediately following saccade termination before the eye settles. In 1,250 Hz recordings, glissades accompany 47.8% of reading saccades (mean 22.2 ms) and 59.1% of scene-viewing saccades (mean 25.0 ms, ~24 ms overall) and follow an extension of the saccade main sequence; visual perception begins recovering ~6 ms after the glissade velocity peak and stabilizes near ~32 ms. Glissade visibility depends strongly on sensor physics and filtering: they are common in video-based pupil–corneal reflection (P-CR) systems, amplified in dual-Purkinje-image (DPI) trackers by inertial crystalline lens slippage, and mechanically damped in scleral search coil recordings. Inconsistent handling of glissades generates spurious 1–10 ms fixations or shifts mean event durations (see `eye_tracking/event_detection.md` for glissade rules and minimum fixation duration thresholds).

Blinks temporarily occlude the pupil and cornea with the eyelids, causing sample loss in optical trackers while triggering physiological blink suppression—a transient attenuation of visual sensitivity around eyelid closure that prevents perceiving sudden darkening. Partial eyelid occlusion at blink onset and offset distorts pupil segmentation and corneal reflection localization, requiring edge exclusion or interpolation in both gaze event parsing and pupillometry (see `eye_tracking/event_detection.md` and `eye_tracking/pupillometry.md`).

Reference: Nyström & Holmqvist (2010); Kapoula et al. (1986); Carter & Luke (2020)

## Smooth Pursuit, Vergence, and Optokinetic/Vestibulo-Ocular Reflexes

Beyond fixations and saccades, four additional oculomotor mechanisms track moving targets and stabilize retinal images during self-motion:

- **Smooth pursuit**: Voluntary ocular rotation that tracks continuously moving targets across the visual field (such as 10°/s linear or circular targets); when eye speed lags target motion, small corrective catch-up saccades realign the fovea.
- **Vergence**: Disjunctive (opposing) binocular rotations that converge or diverge the eyes to match target depth; vergence-based 3D gaze depth estimation remains reliable only up to roughly 60 cm.
- **Optokinetic response (OKR) and vestibulo-ocular reflex (VOR)**: Involuntary stabilization reflexes. OKR follows large-field visual motion with slow tracking phases and resetting fast phases, whereas VOR uses vestibular activation during head rotation or locomotion to drive compensatory eye rotations opposite to head motion, keeping gaze anchored on world-fixed targets.

Standard angular-velocity thresholders—such as HMET Analyzer's default single-stream 100 deg/s I-VT in the Events page—are designed for fixation/saccade segmentation and do not classify smooth pursuit separately or subtract head-IMU VOR velocity. During walking, head turns, or moving-target tracking, compensatory VOR and pursuit produce intermediate eye-in-head velocities that require contextual interpretation; see `eye_tracking/head_mounted_natural.md` for embodied locomotion and event-disambiguation details.

Reference: Carter & Luke (2020); Harston & Faisal (2022); Dowiasch et al. (2020)

## Eye-Tracking Sensing Principles: Video P-CR, MEMS Scanning, and Classic Reference Methods

Most contemporary eye trackers rely on video-oculography (VOG). Systems illuminate the eye with invisible near-infrared light to produce a corneal reflection (CR, the first Purkinje image) on the anterior cornea, capture eye frames with an infrared camera, and detect both the pupil center and the CR. Tracking the relative pupil–CR vector—or fitting a 3D geometric eyeball model—maps gaze coordinates onto a screen or scene frame via calibration and validation. Using the relative pupil–CR vector improves tolerance to minor head translations compared with pupil-only tracking, though lens glare, extraneous infrared light, drooping eyelids, or headset slippage can disrupt pupil segmentation and CR localization (see `eye_tracking/data_quality_sampling.md` for quality metrics and optical artifacts).

In lightweight wearable glasses, camera size, power budget, and bandwidth constrain achievable sampling rates. Camera-free micro-electro-mechanical system (MEMS) scanning replaces video cameras with a frame-mounted MEMS mirror that sweeps infrared beams through a Fresnel zone plate across the cornea at a glancing angle. Photodiodes around the rim sense corneal reflections, pupil contours, and multiple corneal glints to track eye rotation and compensate frame slippage at up to 500 Hz without image sensors or heavy digital signal processing. HMET Analyzer natively supports AdHawk MindLink MEMS recordings via its `mindlink` adapter, alongside AIS Glasses and Sol Glasses, as well as custom imports from video systems such as Pupil Labs and Tobii.

Reference: Carter & Luke (2020); Huang et al. (2024); Sarkar et al. (2017)

### Classic Reference Technologies: Scleral Search Coils and Dual-Purkinje-Image Trackers

Before video-based trackers became standard, high-precision laboratory oculomotor research relied on two classic reference methods whose physical properties clarify how sensing hardware shapes recorded waveforms:

- **Scleral search coils**: Introduced by Robinson (1963), search coils embed fine wire loops inside a silicone contact annulus or surgically on the sclera inside an alternating magnetic field, deriving 3D ocular orientation from induced electrical currents. Search coils deliver exceptional temporal and spatial resolution, though mechanical damping from the contact ring largely smooths out post-saccadic glissades, and their invasiveness restricts routine use.
- **Dual-Purkinje-image (DPI) trackers**: Developed by Crane & Steele (1985), DPI trackers optically measure the relative separation between reflections from the anterior cornea (first Purkinje image) and posterior crystalline lens (fourth Purkinje image). DPI tracking is non-invasive and resolves microscopic eye motion with high precision, but inertial slippage of the crystalline lens at saccade end amplifies apparent glissades, and operation requires strict head restraint and narrow optical alignment.

Reference: Harston & Faisal (2022); Nyström & Holmqvist (2010); Robinson (1963); Crane & Steele (1985)

## Coordinate Frames and Paradigm Differences Between Stationary and Head-Mounted Eye Tracking

Stationary (tower, desktop, or remote) systems and head-mounted (wearable) eye trackers differ fundamentally in coordinate frames and experimental constraints. Stationary trackers mount infrared illuminators and cameras at fixed world positions—often paired with darkened rooms and a chin rest—and map gaze directly onto fixed screen or world coordinates while supporting pre-trial online drift correction. Head-mounted trackers mount eye cameras or MEMS sensors on a wearable frame to measure eye-in-head orientation, projecting gaze onto a forward-facing egocentric scene camera.

Freeing the head alters both visual behavior and ecological validity. Empirical comparisons between natural exploration and head-fixed viewing of the exact same first-person egovideo show significant shifts in spatial gaze distributions, fixation counts, oblique saccade proportions, saccade amplitudes, and peak saccade velocities. Whole-body kinematic regressions further show that current head, shoulder, and spine motion alone accounts for roughly 60% of natural gaze variance, with head motion acting as the strongest predictor. In wearable analysis workflows, HMET Analyzer's Sync page provides clock-drift-compensated time alignment and spatial gaze mapping onto an external HD camera, while the AOI page supports dynamic object mapping via Frame (SAM2 click), Photo (YOLO), or pre-trained BDD100K YOLO plus fixation-by-fixation AOI Review.

Reference: Dowiasch et al. (2020); Harston & Faisal (2022); Foulsham et al. (2011)

### Precision Trade-offs and Substitution Boundaries Between Stationary and Wearable Systems

Differences in calibration geometry and optical layout create distinct accuracy boundaries. Stationary systems (commonly 500–2,000 Hz) use 9-to-14-point grids covering screen corners plus online drift checks, preserving sub-degree accuracy across both central and ±10° peripheral regions. Wearable systems (typically 50–230 Hz for video VOG, up to 500 Hz for MEMS) rely on 1-to-5-point calibrations or 3D eyeball models: 3D models allow relative kinematic measures even with minimal calibration—useful in low-compliance clinical cohorts—but peripheral extrapolation degrades without corner targets (e.g., under matched chin-rest conditions, EyeSeeCam matched EyeLink II centrally at 0.56° vs 0.42°, but rose to 1.18°–2.74° vs 0.36°–0.74° at 10° eccentricity). Fixed camera placement also causes ~180° hemifield error reversals: lower eye cameras suffer elliptical pupil distortion in the upper hemifield, whereas upper hot mirrors suffer eyelash occlusion in the lower hemifield.

Accordingly, wearable trackers **can substitute** for stationary systems when measuring group-averaged saccade amplitude, peak velocity, detector-matched mean velocity, linear smooth-pursuit gain, and natural embodied gaze allocation. They **cannot substitute** for single-subject or single-trial absolute spatial accuracy (< 0.5° tolerance, such as word-level reading), microsaccades, ~1° catch-up saccades, or millisecond saccade-duration timing and gaze-contingent displays (which require 500–2,000 Hz stationary setups). Field recordings also introduce frame slippage (0.8°–3.1°), 2D calibration parallax, and ambient IR noise, and cross-device comparisons require unifying event-detection thresholds first (e.g., 30 deg/s lab vs 100 deg/s mobile defaults); see `eye_tracking/data_quality_sampling.md` and `eye_tracking/head_mounted_natural.md`.

Reference: Dowiasch et al. (2020); Carter & Luke (2020); Harston & Faisal (2022)
