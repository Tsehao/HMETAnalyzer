//! Python bindings for `events::ivt`. Arrays must be 1-D and C-contiguous;
//! anything else raises, and `headgaze_v01.native.run` falls back to NumPy.

use numpy::{IntoPyArray, PyArray1, PyReadonlyArray1};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

use crate::events::ivt;

fn check_len(name: &str, len: usize, n: usize) -> PyResult<()> {
    if len != n {
        return Err(PyValueError::new_err(format!(
            "{name} has length {len}, expected {n}"
        )));
    }
    Ok(())
}

/// Spatial I-VT codes for pairs (i, i+1), i in [start, stop). Requires stop < len.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn ivt_spatial_classify<'py>(
    py: Python<'py>,
    x: PyReadonlyArray1<'py, f64>,
    y: PyReadonlyArray1<'py, f64>,
    t: PyReadonlyArray1<'py, f64>,
    valid: PyReadonlyArray1<'py, bool>,
    threshold: f64,
    start: usize,
    stop: usize,
) -> PyResult<Bound<'py, PyArray1<i8>>> {
    let (x, y, t, valid) = (x.as_slice()?, y.as_slice()?, t.as_slice()?, valid.as_slice()?);
    let n = x.len();
    check_len("y", y.len(), n)?;
    check_len("t", t.len(), n)?;
    check_len("valid", valid.len(), n)?;
    if start > stop || stop >= n.max(1) {
        return Err(PyValueError::new_err(format!(
            "invalid range start={start} stop={stop} for n={n}"
        )));
    }
    let out = py.allow_threads(|| ivt::classify_spatial(x, y, t, valid, threshold, start, stop));
    Ok(out.into_pyarray(py))
}

/// Angular I-VT codes for pairs (i-1, i), i in [start, stop). Requires 1 <= start, stop <= len.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn ivt_angular_classify<'py>(
    py: Python<'py>,
    cx: PyReadonlyArray1<'py, f64>,
    cy: PyReadonlyArray1<'py, f64>,
    cz: PyReadonlyArray1<'py, f64>,
    t: PyReadonlyArray1<'py, i64>,
    usable: PyReadonlyArray1<'py, bool>,
    threshold: f64,
    start: usize,
    stop: usize,
) -> PyResult<Bound<'py, PyArray1<i8>>> {
    let (cx, cy, cz) = (cx.as_slice()?, cy.as_slice()?, cz.as_slice()?);
    let (t, usable) = (t.as_slice()?, usable.as_slice()?);
    let n = t.len();
    check_len("cx", cx.len(), n)?;
    check_len("cy", cy.len(), n)?;
    check_len("cz", cz.len(), n)?;
    check_len("usable", usable.len(), n)?;
    if start < 1 || start > stop || stop > n {
        return Err(PyValueError::new_err(format!(
            "invalid range start={start} stop={stop} for n={n}"
        )));
    }
    let out =
        py.allow_threads(|| ivt::classify_angular(cx, cy, cz, t, usable, threshold, start, stop));
    Ok(out.into_pyarray(py))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(ivt_spatial_classify, m)?)?;
    m.add_function(wrap_pyfunction!(ivt_angular_classify, m)?)?;
    Ok(())
}
