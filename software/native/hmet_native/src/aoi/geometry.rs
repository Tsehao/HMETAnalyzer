//! Bounding box, area and core IoU counts for AOI masks (R4).
//!
//! Mirrors `headgaze_v01/application/aoi/geometry.py` (`mask_to_bbox`,
//! `mask_area`) and `aoi/fixation/geometry.py::compute_mask_core_iou`.
//! Pixels are supplied in row-major order with the mask width `w`.

/// `(x_min, y_min, x_max, y_max, area)` over pixels where `pixels` is true.
/// All four bounds are `-1` when there is no positive pixel (or `w == 0`).
pub fn bbox_area<I: IntoIterator<Item = bool>>(w: usize, pixels: I) -> (i64, i64, i64, i64, i64) {
    if w == 0 {
        return (-1, -1, -1, -1, 0);
    }
    let (mut x_min, mut y_min) = (usize::MAX, usize::MAX);
    let (mut x_max, mut y_max) = (0usize, 0usize);
    let mut area: i64 = 0;
    for (i, on) in pixels.into_iter().enumerate() {
        if on {
            let (row, col) = (i / w, i % w);
            x_min = x_min.min(col);
            x_max = x_max.max(col);
            y_min = y_min.min(row);
            y_max = y_max.max(row);
            area += 1;
        }
    }
    if area == 0 {
        return (-1, -1, -1, -1, 0);
    }
    (x_min as i64, y_min as i64, x_max as i64, y_max as i64, area)
}

/// `(intersection, union)` pixel counts of two same-length truthy sequences.
pub fn iou_counts<A, B>(a: A, b: B) -> (u64, u64)
where
    A: IntoIterator<Item = bool>,
    B: IntoIterator<Item = bool>,
{
    let (mut inter, mut union) = (0u64, 0u64);
    for (x, y) in a.into_iter().zip(b) {
        inter += (x && y) as u64;
        union += (x || y) as u64;
    }
    (inter, union)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn bbox_single_pixel() {
        // 3x4 mask, only row 1 col 2 on (row-major index 1*4+2 = 6)
        let px: Vec<bool> = (0..12).map(|i| i == 6).collect();
        assert_eq!(bbox_area(4, px), (2, 1, 2, 1, 1));
    }

    #[test]
    fn bbox_empty_is_minus_one() {
        assert_eq!(bbox_area(4, vec![false; 12]), (-1, -1, -1, -1, 0));
        assert_eq!(bbox_area(0, Vec::<bool>::new()), (-1, -1, -1, -1, 0));
    }

    #[test]
    fn bbox_rectangle() {
        // 4x5 mask with rows 1..=2 and cols 1..=3 on
        let px: Vec<bool> = (0..20)
            .map(|i| (1..=2).contains(&(i / 5)) && (1..=3).contains(&(i % 5)))
            .collect();
        assert_eq!(bbox_area(5, px), (1, 1, 3, 2, 6));
    }

    #[test]
    fn iou_counts_basic() {
        let a = [true, true, false, false];
        let b = [true, false, true, false];
        assert_eq!(iou_counts(a, b), (1, 3));
        assert_eq!(iou_counts([false; 3], [false; 3]), (0, 0));
    }
}
