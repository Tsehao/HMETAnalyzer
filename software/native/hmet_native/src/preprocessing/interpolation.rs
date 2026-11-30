//! Short-gap interpolation helpers (R2).
//!
//! Mirrors two loops in `headgaze_v01/preprocessing/interpolation.py`:
//! - the `max_gap_ms` filter (`gap_within_max_mask`), with `t` already
//!   converted to f64 exactly as NumPy does for `t - t_valid[idx]`;
//! - the write-back index lookup (`match_sorted_exact`), exact integer match
//!   against a sorted int64 timestamp column.

/// For each invalid timestamp `t`, keep it when the distance to the nearest
/// valid neighbour on either side is `<= max_gap_us`. Requires `t_valid`
/// sorted non-decreasing and no NaN (Python checks this before calling).
pub fn gap_within_max_mask(t_valid: &[f64], t_invalid: &[f64], max_gap_us: f64) -> Vec<bool> {
    let n = t_valid.len();
    t_invalid
        .iter()
        .map(|&t| {
            let idx = t_valid.partition_point(|&v| v < t);
            let dist_left = if idx == 0 { f64::INFINITY } else { t - t_valid[idx - 1] };
            let dist_right = if idx == n { f64::INFINITY } else { t_valid[idx] - t };
            dist_left <= max_gap_us || dist_right <= max_gap_us
        })
        .collect()
}

/// For each query, the left searchsorted index in `t_col` when `t_col[idx] == q`,
/// else -1. Requires `t_col` sorted non-decreasing.
pub fn match_sorted_exact(t_col: &[i64], t_query: &[i64]) -> Vec<i64> {
    t_query
        .iter()
        .map(|&q| {
            let idx = t_col.partition_point(|&v| v < q);
            if idx < t_col.len() && t_col[idx] == q {
                idx as i64
            } else {
                -1
            }
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn gap_mask_keeps_neighbours_within_limit() {
        let t_valid = [0.0, 10.0, 20.0];
        let t_invalid = [5.0, 100.0, -50.0, -6.0, 26.0, 40.0];
        let mask = gap_within_max_mask(&t_valid, &t_invalid, 6.0);
        // 5: 5 from 10 (kept); 100: 80 from 20 (dropped); -50: 50 from 0 (dropped);
        // -6: exactly 6 from 0 (kept, inclusive); 26: exactly 6 from 20 (kept); 40: dropped.
        assert_eq!(mask, vec![true, false, false, true, true, false]);
    }

    #[test]
    fn gap_mask_empty_valid_neighbours_are_infinite() {
        let mask = gap_within_max_mask(&[1.0, 2.0], &[0.5, 3.0], f64::MAX);
        assert_eq!(mask, vec![true, true]);
        let mask = gap_within_max_mask(&[1.0, 2.0], &[0.5, 3.0], 0.25);
        assert_eq!(mask, vec![false, false]);
    }

    #[test]
    fn match_exact_left_index_or_minus_one() {
        let t_col = [1_i64, 2, 2, 5];
        let out = match_sorted_exact(&t_col, &[2, 3, 5, 0, 6, 1]);
        assert_eq!(out, vec![1, -1, 3, -1, -1, 0]);
        assert_eq!(match_sorted_exact(&[], &[1]), vec![-1]);
    }
}
