//! Python bindings for `preprocessing::{smoothing, interpolation}`.
//! Same contract as `py_events.rs`: 1-D C-contiguous arrays, length checks
//! raise ValueError, and `headgaze_v01.native.run` falls back to NumPy.

use numpy::{IntoPyArray, PyArray1, PyReadonlyArray1};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

use crate::preprocessing::{interpolation, smoothing};

fn check_len(name: &str, len: usize, n: usize) -> PyResult<()> {
    if len != n {
        return Err(PyValueError::new_err(format!(
            "{name} has length {len}, expected {n}"
        )));
    }
    Ok(())
}

/// Windowed mean (`use_mean`) or median of `all_x` / `all_y` per query. Returns
/// `(stat_x, stat_y, has_window)`.
#[pyfunction]
#[allow(clippy::type_complexity)]
fn windowed_statistics<'py>(
    py: Python<'py>,
    all_t: PyReadonlyArray1<'py, f64>,
    all_x: PyReadonlyArray1<'py, f64>,
    all_y: PyReadonlyArray1<'py, f64>,
    query_t: PyReadonlyArray1<'py, f64>,
    half_window_us: f64,
    use_mean: bool,
) -> PyResult<(Bound<'py, PyArray1<f64>>, Bound<'py, PyArray1<f64>>, Bound<'py, PyArray1<bool>>)> {
    let (t, x, y, q) = (all_t.as_slice()?, all_x.as_slice()?, all_y.as_slice()?, query_t.as_slice()?);
    check_len("all_x", x.len(), t.len())?;
    check_len("all_y", y.len(), t.len())?;
    if !(half_window_us >= 0.0) {
        return Err(PyValueError::new_err(format!(
            "half_window_us must be >= 0, got {half_window_us}"
        )));
    }
    let (sx, sy, has) = py.allow_threads(|| {
        smoothing::windowed_statistics(t, x, y, q, half_window_us, use_mean)
    });
    Ok((sx.into_pyarray(py), sy.into_pyarray(py), has.into_pyarray(py)))
}

/// Keep-mask for invalid timestamps within `max_gap_us` of a valid neighbour.
#[pyfunction]
fn gap_within_max_mask<'py>(
    py: Python<'py>,
    t_valid: PyReadonlyArray1<'py, f64>,
    t_invalid: PyReadonlyArray1<'py, f64>,
    max_gap_us: f64,
) -> PyResult<Bound<'py, PyArray1<bool>>> {
    let (tv, ti) = (t_valid.as_slice()?, t_invalid.as_slice()?);
    let out = py.allow_threads(|| interpolation::gap_within_max_mask(tv, ti, max_gap_us));
    Ok(out.into_pyarray(py))
}

/// Left searchsorted index of each query in sorted `t_col`, or -1 when no exact match.
#[pyfunction]
fn match_sorted_exact<'py>(
    py: Python<'py>,
    t_col: PyReadonlyArray1<'py, i64>,
    t_query: PyReadonlyArray1<'py, i64>,
) -> PyResult<Bound<'py, PyArray1<i64>>> {
    let (tc, tq) = (t_col.as_slice()?, t_query.as_slice()?);
    let out = py.allow_threads(|| interpolation::match_sorted_exact(tc, tq));
    Ok(out.into_pyarray(py))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(windowed_statistics, m)?)?;
    m.add_function(wrap_pyfunction!(gap_within_max_mask, m)?)?;
    m.add_function(wrap_pyfunction!(match_sorted_exact, m)?)?;
    Ok(())
}
