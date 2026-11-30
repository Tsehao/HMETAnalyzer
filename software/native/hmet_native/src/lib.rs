//! `hmet_native`: CPU kernels for HMET Analyzer.
//!
//! Rules (docs/architecture/RUST_QML_PLAN.md §1):
//! - pure numeric kernels only: no Qt, no file I/O, no GPU;
//! - every kernel has a NumPy reference at its Python call site and must
//!   produce identical results (same f64 operation order);
//! - kernels work on one chunk so Python can check cancellation in between.

use pyo3::prelude::*;

pub mod aoi;
pub mod events;
pub mod preprocessing;
mod py_aoi;
mod py_events;
mod py_preprocessing;

/// Crate version, used by `headgaze_v01.native` for the load log.
#[pyfunction]
fn version() -> &'static str {
    env!("CARGO_PKG_VERSION")
}

#[pymodule]
fn hmet_native(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(version, m)?)?;
    py_events::register(m)?;
    py_preprocessing::register(m)?;
    py_aoi::register(m)?;
    Ok(())
}
