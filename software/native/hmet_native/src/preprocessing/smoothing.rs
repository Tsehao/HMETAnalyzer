//! Time-windowed mean / median smoothing (R2).
//!
//! Mirrors `_windowed_statistics` in `headgaze_v01/preprocessing/smoothing.py`
//! for a sorted haystack (Python only calls this when `all_t` is sorted and
//! contains no NaN, and `query_t` contains no NaN).
//!
//! Exactness notes (must stay in sync with NumPy):
//! - window bounds: `left = first j with all_t[j] >= q - half` (searchsorted
//!   'left'), `right = first j with all_t[j] > q + half` ('right');
//! - mean is NumPy's `np.mean` over one contiguous row: `(0.0 + pairwise) / n`,
//!   where `pairwise` is NumPy's blocked pairwise summation;
//! - median is `np.median`: NaN if any window value is NaN, otherwise the
//!   middle element (odd) or the mean of the two middle elements (even).

/// NumPy's pairwise summation (`pairwise_sum` in `loops_utils.h`).
pub fn pairwise_sum(a: &[f64]) -> f64 {
    let n = a.len();
    if n < 8 {
        let mut r = -0.0_f64;
        for &v in a {
            r += v;
        }
        r
    } else if n <= 128 {
        let mut r = [0.0_f64; 8];
        r.copy_from_slice(&a[0..8]);
        let mut i = 8;
        let limit = n - (n % 8);
        while i < limit {
            for (lane, slot) in r.iter_mut().enumerate() {
                *slot += a[i + lane];
            }
            i += 8;
        }
        let mut res = ((r[0] + r[1]) + (r[2] + r[3])) + ((r[4] + r[5]) + (r[6] + r[7]));
        while i < n {
            res += a[i];
            i += 1;
        }
        res
    } else {
        let mut n2 = n / 2;
        n2 -= n2 % 8;
        pairwise_sum(&a[..n2]) + pairwise_sum(&a[n2..])
    }
}

/// `np.mean` of one non-empty row.
pub fn window_mean(a: &[f64]) -> f64 {
    (0.0 + pairwise_sum(a)) / (a.len() as f64)
}

/// `np.median` of one non-empty row; `scratch` is reused between calls.
pub fn window_median(a: &[f64], scratch: &mut Vec<f64>) -> f64 {
    if a.iter().any(|v| v.is_nan()) {
        return f64::NAN;
    }
    scratch.clear();
    scratch.extend_from_slice(a);
    scratch.sort_unstable_by(|p, q| p.total_cmp(q));
    let n = scratch.len();
    let mid = n / 2;
    if n % 2 == 1 {
        0.0 + scratch[mid]
    } else {
        (0.0 + ((-0.0 + scratch[mid - 1]) + scratch[mid])) / 2.0
    }
}

/// Windowed statistics for every query. Returns `(stat_x, stat_y, has_window)`;
/// entries without a window are 0.0 and `has_window` is false.
pub fn windowed_statistics(
    all_t: &[f64],
    all_x: &[f64],
    all_y: &[f64],
    query_t: &[f64],
    half_window_us: f64,
    use_mean: bool,
) -> (Vec<f64>, Vec<f64>, Vec<bool>) {
    let n = query_t.len();
    let mut stat_x = vec![0.0_f64; n];
    let mut stat_y = vec![0.0_f64; n];
    let mut has_window = vec![false; n];
    let mut scratch_x: Vec<f64> = Vec::new();
    let mut scratch_y: Vec<f64> = Vec::new();

    for k in 0..n {
        let q = query_t[k];
        let lo = q - half_window_us;
        let hi = q + half_window_us;
        let left = all_t.partition_point(|&v| v < lo);
        let right = all_t.partition_point(|&v| v <= hi);
        if right <= left {
            continue;
        }
        has_window[k] = true;
        let xs = &all_x[left..right];
        let ys = &all_y[left..right];
        if use_mean {
            stat_x[k] = window_mean(xs);
            stat_y[k] = window_mean(ys);
        } else {
            stat_x[k] = window_median(xs, &mut scratch_x);
            stat_y[k] = window_median(ys, &mut scratch_y);
        }
    }
    (stat_x, stat_y, has_window)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn lanes_reference(a: &[f64]) -> f64 {
        // Explicit form of the n in 8..=128 branch, written independently.
        let n = a.len();
        let mut r = [0.0_f64; 8];
        r.copy_from_slice(&a[..8]);
        let mut i = 8;
        while i < n - (n % 8) {
            for j in 0..8 {
                r[j] += a[i + j];
            }
            i += 8;
        }
        let mut res = ((r[0] + r[1]) + (r[2] + r[3])) + ((r[4] + r[5]) + (r[6] + r[7]));
        for &v in &a[i..] {
            res += v;
        }
        res
    }

    #[test]
    fn pairwise_integer_sums_for_all_block_sizes() {
        for n in [1usize, 7, 8, 9, 16, 128, 129, 300] {
            let a: Vec<f64> = (0..n).map(|i| i as f64).collect();
            let expected = (n * (n - 1) / 2) as f64;
            assert_eq!(pairwise_sum(&a), expected, "n={n}");
        }
    }

    #[test]
    fn pairwise_follows_numpy_block_structure() {
        let a: Vec<f64> = (0..300).map(|i| ((i as f64) * 0.1).sin() * 1e3).collect();
        for n in [8usize, 9, 16, 100, 128] {
            assert_eq!(pairwise_sum(&a[..n]), lanes_reference(&a[..n]), "n={n}");
        }
        // n = 129 splits in halves: n2 = 64, then pairwise(64) + pairwise(65).
        let expected = pairwise_sum(&a[..64]) + pairwise_sum(&a[64..129]);
        assert_eq!(pairwise_sum(&a[..129]), expected);
    }

    #[test]
    fn mean_divides_pairwise_sum() {
        assert_eq!(window_mean(&[1.0, 2.0, 3.0, 4.0]), 2.5);
        assert_eq!(window_mean(&[5.0]), 5.0);
    }

    #[test]
    fn median_odd_even_and_nan() {
        let mut s = Vec::new();
        assert_eq!(window_median(&[3.0, 1.0, 2.0], &mut s), 2.0);
        assert_eq!(window_median(&[4.0, 1.0, 3.0, 2.0], &mut s), 2.5);
        assert_eq!(window_median(&[7.0], &mut s), 7.0);
        assert!(window_median(&[1.0, f64::NAN, 2.0], &mut s).is_nan());
    }

    #[test]
    fn windowed_mean_and_empty_window() {
        let t = [0.0, 1.0, 2.0, 3.0, 4.0];
        let x = [10.0, 20.0, 30.0, 40.0, 50.0];
        let y = [1.0, 2.0, 3.0, 4.0, 5.0];
        let (sx, sy, has) = windowed_statistics(&t, &x, &y, &[2.0, 10.0], 1.0, true);
        assert_eq!(has, vec![true, false]);
        assert_eq!(sx[0], 30.0);
        assert_eq!(sy[0], 3.0);
        assert_eq!((sx[1], sy[1]), (0.0, 0.0));
    }

    #[test]
    fn windowed_median_with_duplicates() {
        let t = [1.0, 1.0, 1.0, 2.0];
        let x = [5.0, 1.0, 3.0, 9.0];
        let y = [0.0; 4];
        let (sx, _, has) = windowed_statistics(&t, &x, &y, &[1.0], 0.0, false);
        assert!(has[0]);
        assert_eq!(sx[0], 3.0);
    }
}
