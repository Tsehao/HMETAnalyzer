//! I-VT velocity classification (R1).
//!
//! Mirrors the chunk bodies of `headgaze_v01/events/ivt_spatial.py` and
//! `ivt_angular.py`. Output codes: -1 unclassified, 0 fixation, 1 saccade
//! (`SAMPLE_NONE/FIXATION/SACCADE` in `ivt_runs.py`).
//!
//! Exactness notes (must stay in sync with the NumPy code):
//! - all arithmetic is f64 in the same order as the NumPy expressions;
//! - NaN velocity is not `< threshold`, so it classifies as saccade;
//! - angular: NaN dot product maps to 1.0, otherwise clipped to [-1, 1];
//!   `to_degrees` is `x * (180 / PI)`, like `np.degrees`.

pub const SAMPLE_NONE: i8 = -1;
pub const SAMPLE_FIXATION: i8 = 0;
pub const SAMPLE_SACCADE: i8 = 1;

#[inline]
fn class_of(velocity: f64, threshold: f64) -> i8 {
    if velocity < threshold {
        SAMPLE_FIXATION
    } else {
        SAMPLE_SACCADE
    }
}

/// Spatial I-VT for sample pairs `(i, i + 1)`, `i in start..stop`.
///
/// `t` holds timestamps already converted to f64 (as `times_us.astype(float64)`).
/// Returns one code per pair; caller guarantees `stop < x.len()`.
pub fn classify_spatial(
    x: &[f64],
    y: &[f64],
    t: &[f64],
    valid: &[bool],
    threshold: f64,
    start: usize,
    stop: usize,
) -> Vec<i8> {
    let mut out = vec![SAMPLE_NONE; stop.saturating_sub(start)];
    for (slot, i) in out.iter_mut().zip(start..stop) {
        let j = i + 1;
        if !(valid[i] && valid[j]) {
            continue;
        }
        let dt_s = (t[j] - t[i]) / 1_000_000.0;
        if !(dt_s > 0.0) {
            continue;
        }
        let dx = x[j] - x[i];
        let dy = y[j] - y[i];
        let velocity = (dx * dx + dy * dy).sqrt() / dt_s;
        *slot = class_of(velocity, threshold);
    }
    out
}

/// Angular I-VT for sample pairs `(i - 1, i)`, `i in start..stop`.
///
/// `usable` already combines gaze validity, direction validity and non-null
/// components. Caller guarantees `1 <= start` and `stop <= t.len()`.
#[allow(clippy::too_many_arguments)]
pub fn classify_angular(
    cx: &[f64],
    cy: &[f64],
    cz: &[f64],
    t: &[i64],
    usable: &[bool],
    threshold: f64,
    start: usize,
    stop: usize,
) -> Vec<i8> {
    let mut out = vec![SAMPLE_NONE; stop.saturating_sub(start)];
    for (slot, i) in out.iter_mut().zip(start..stop) {
        let p = i - 1;
        if !(usable[i] && usable[p]) {
            continue;
        }
        // NumPy int64 subtraction wraps; true division converts to f64.
        let dt_s = (t[i].wrapping_sub(t[p])) as f64 / 1_000_000.0;
        if !(dt_s > 0.0) {
            continue;
        }
        let (x1, y1, z1) = (cx[p], cy[p], cz[p]);
        let (x2, y2, z2) = (cx[i], cy[i], cz[i]);
        let norm1 = (x1 * x1 + y1 * y1 + z1 * z1).sqrt();
        let norm2 = (x2 * x2 + y2 * y2 + z2 * z2).sqrt();
        // NaN norms are kept (NaN <= 0.0 is false), as in NumPy.
        if norm1 <= 0.0 || norm2 <= 0.0 {
            continue;
        }
        let (ux1, uy1, uz1) = (x1 / norm1, y1 / norm1, z1 / norm1);
        let (ux2, uy2, uz2) = (x2 / norm2, y2 / norm2, z2 / norm2);
        let mut dot = ux1 * ux2 + uy1 * uy2 + uz1 * uz2;
        dot = if dot.is_nan() { 1.0 } else { dot.clamp(-1.0, 1.0) };
        let velocity = dot.acos().to_degrees() / dt_s;
        *slot = class_of(velocity, threshold);
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn spatial_basic() {
        // 200 Hz, a slow step then a big jump; last pair has dt = 0.
        let x = [0.0, 1.0, 100.0, 101.0];
        let y = [0.0; 4];
        let t = [0.0, 5000.0, 10000.0, 10000.0];
        let valid = [true; 4];
        let out = classify_spatial(&x, &y, &t, &valid, 3000.0, 0, 3);
        assert_eq!(out, vec![SAMPLE_FIXATION, SAMPLE_SACCADE, SAMPLE_NONE]);
    }

    #[test]
    fn spatial_nan_is_saccade_and_invalid_is_none() {
        let x = [0.0, f64::NAN, 1.0];
        let y = [0.0; 3];
        let t = [0.0, 5000.0, 10000.0];
        let out = classify_spatial(&x, &y, &t, &[true, true, true], 3000.0, 0, 2);
        assert_eq!(out, vec![SAMPLE_SACCADE, SAMPLE_SACCADE]);
        let out = classify_spatial(&x, &y, &t, &[true, false, true], 3000.0, 0, 2);
        assert_eq!(out, vec![SAMPLE_NONE, SAMPLE_NONE]);
    }

    #[test]
    fn angular_basic() {
        let cx = [0.0, 0.0, 1.0, 0.0];
        let cy = [0.0; 4];
        let cz = [1.0, 1.0, 0.0, 0.0];
        let t = [0, 5000, 10000, 15000];
        let usable = [true; 4];
        // pair (0,1): same direction -> fixation; (1,2): 90 deg in 5 ms -> saccade;
        // (2,3): zero vector -> unclassified.
        let out = classify_angular(&cx, &cy, &cz, &t, &usable, 30.0, 1, 4);
        assert_eq!(out, vec![SAMPLE_FIXATION, SAMPLE_SACCADE, SAMPLE_NONE]);
    }

    #[test]
    fn angular_nan_component_counts_as_same_direction() {
        let cx = [f64::NAN, 0.0];
        let cy = [0.0, 0.0];
        let cz = [1.0, 1.0];
        let out = classify_angular(&cx, &cy, &cz, &[0, 5000], &[true, true], 30.0, 1, 2);
        assert_eq!(out, vec![SAMPLE_FIXATION]);
    }
}
