//! Python bindings for `aoi::{rle, geometry}` (R4).
//!
//! Masks are 2-D bool or uint8 arrays of any strides (no copy). Any other
//! dtype or ndim raises, and `headgaze_v01.native.run` falls back to NumPy;
//! the Python side routes such inputs to NumPy before calling.

use numpy::{IntoPyArray, PyArray1, PyReadonlyArray2, PyUntypedArrayMethods};
use pyo3::exceptions::{PyTypeError, PyValueError};
use pyo3::prelude::*;

use crate::aoi::{geometry, rle};

/// A borrowed 2-D mask, either bool or uint8 (truthy when value > 0).
enum Mask<'py> {
    Bool(PyReadonlyArray2<'py, bool>),
    U8(PyReadonlyArray2<'py, u8>),
}

impl<'py> Mask<'py> {
    fn extract(obj: &Bound<'py, PyAny>) -> PyResult<Self> {
        if let Ok(a) = obj.extract::<PyReadonlyArray2<'py, bool>>() {
            return Ok(Mask::Bool(a));
        }
        if let Ok(a) = obj.extract::<PyReadonlyArray2<'py, u8>>() {
            return Ok(Mask::U8(a));
        }
        Err(PyTypeError::new_err("mask must be a 2-D bool or uint8 array"))
    }

    /// `(h, w)`.
    fn dims(&self) -> (usize, usize) {
        let s = match self {
            Mask::Bool(a) => a.shape().to_vec(),
            Mask::U8(a) => a.shape().to_vec(),
        };
        (s[0], s[1])
    }

    /// Truthy pixels in row-major order.
    fn rows(&self) -> Box<dyn Iterator<Item = bool> + '_> {
        match self {
            Mask::Bool(a) => Box::new(a.as_array().into_iter().copied()),
            Mask::U8(a) => Box::new(a.as_array().into_iter().map(|&v| v > 0)),
        }
    }

    /// Truthy pixels in column-major (Fortran) order.
    fn cols(&self) -> Box<dyn Iterator<Item = bool> + '_> {
        match self {
            Mask::Bool(a) => Box::new(a.as_array().reversed_axes().into_iter().copied()),
            Mask::U8(a) => Box::new(a.as_array().reversed_axes().into_iter().map(|&v| v > 0)),
        }
    }
}

#[pyfunction]
fn rle_encode_mask(mask: &Bound<'_, PyAny>) -> PyResult<String> {
    let m = Mask::extract(mask)?;
    let (h, w) = m.dims();
    let counts = rle::run_lengths(m.cols());
    Ok(rle::format_rle(h, w, &counts))
}

/// Flat column-major uint8 buffer for the counts, or `None` for the NumPy fallback.
#[pyfunction]
fn rle_decode_counts<'py>(
    py: Python<'py>,
    count_part: &str,
    total_pixels: usize,
) -> Option<Bound<'py, PyArray1<u8>>> {
    rle::decode_counts(count_part, total_pixels).map(|v| v.into_pyarray(py))
}

/// `(x_min, y_min, x_max, y_max, area)`, all `-1` when the mask is empty.
#[pyfunction]
fn mask_bbox_area(mask: &Bound<'_, PyAny>) -> PyResult<(i64, i64, i64, i64, i64)> {
    let m = Mask::extract(mask)?;
    let (_, w) = m.dims();
    Ok(geometry::bbox_area(w, m.rows()))
}

/// `(intersection, union)` pixel counts of two same-shape masks.
#[pyfunction]
fn mask_iou_counts(a: &Bound<'_, PyAny>, b: &Bound<'_, PyAny>) -> PyResult<(u64, u64)> {
    let (ma, mb) = (Mask::extract(a)?, Mask::extract(b)?);
    if ma.dims() != mb.dims() {
        return Err(PyValueError::new_err("mask_iou_counts: shape mismatch"));
    }
    Ok(geometry::iou_counts(ma.rows(), mb.rows()))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(rle_encode_mask, m)?)?;
    m.add_function(wrap_pyfunction!(rle_decode_counts, m)?)?;
    m.add_function(wrap_pyfunction!(mask_bbox_area, m)?)?;
    m.add_function(wrap_pyfunction!(mask_iou_counts, m)?)?;
    Ok(())
}
