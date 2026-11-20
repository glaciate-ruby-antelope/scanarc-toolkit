//! c2s_core — native render core for cloud2section (stage 1 of the Rust
//! migration, see docs/rust-migration.md).
//!
//! The arithmetic lives in [`engine`] (no Python), shared with the Rust CLI
//! (`rust-cli/`, which links this crate with `default-features = false`).
//! This file is only the PyO3 binding layer (feature `python`, on by
//! default -- what maturin and the Flatpak build): argument conversion,
//! releasing the GIL around the work, and mapping errors to Python's
//! ValueError / RuntimeError.

pub mod engine;

#[cfg(feature = "python")]
mod py {
    use crate::engine::{self, Error};
    use numpy::{IntoPyArray, PyArray1, PyReadonlyArray1, PyReadonlyArray2, PyUntypedArrayMethods};
    use pyo3::exceptions::{PyRuntimeError, PyValueError};
    use pyo3::prelude::*;

    fn py_err(e: Error) -> PyErr {
        match e {
            Error::Value(m) => PyValueError::new_err(m),
            Error::Runtime(m) => PyRuntimeError::new_err(m),
        }
    }

    fn colours<'a>(c: &'a Option<PyReadonlyArray2<'_, u8>>, n: usize) -> PyResult<Option<&'a [u8]>> {
        match c {
            Some(a) => {
                if a.shape() != [n, 3] {
                    return Err(PyValueError::new_err("c must have shape (len(u), 3)"));
                }
                Ok(Some(a.as_slice()?))
            }
            None => Ok(None),
        }
    }

    /// See [`engine::Xray`].
    #[pyclass(module = "c2s_core")]
    struct XrayAccumulator {
        inner: engine::Xray,
    }

    #[pymethods]
    impl XrayAccumulator {
        #[new]
        #[pyo3(signature = (n_cols, n_rows, n_layers, threads = 0))]
        fn new(n_cols: usize, n_rows: usize, n_layers: usize, threads: usize) -> PyResult<Self> {
            Ok(Self { inner: engine::Xray::new(n_cols, n_rows, n_layers, threads).map_err(py_err)? })
        }

        #[pyo3(signature = (u, v, w, u_min, v_min, cell_size, w_min = 0.0, depth_range = 1.0))]
        #[allow(clippy::too_many_arguments)]
        fn add_chunk(
            &self,
            py: Python<'_>,
            u: PyReadonlyArray1<'_, f32>,
            v: PyReadonlyArray1<'_, f32>,
            w: Option<PyReadonlyArray1<'_, f32>>,
            u_min: f64,
            v_min: f64,
            cell_size: f64,
            w_min: f64,
            depth_range: f64,
        ) -> PyResult<()> {
            let (u, v) = (u.as_slice()?, v.as_slice()?);
            let w = match &w {
                Some(a) => Some(a.as_slice()?),
                None => None,
            };
            let inner = &self.inner;
            py.detach(|| inner.add_chunk(u, v, w, u_min, v_min, cell_size, w_min, depth_range)).map_err(py_err)
        }

        #[pyo3(signature = (u, v, w, w_lo, w_hi, u_min, v_min, cell_size))]
        #[allow(clippy::too_many_arguments)]
        fn add_chunk_ranges(
            &self,
            py: Python<'_>,
            u: PyReadonlyArray1<'_, f32>,
            v: PyReadonlyArray1<'_, f32>,
            w: PyReadonlyArray1<'_, f32>,
            w_lo: PyReadonlyArray1<'_, f32>,
            w_hi: PyReadonlyArray1<'_, f32>,
            u_min: f64,
            v_min: f64,
            cell_size: f64,
        ) -> PyResult<()> {
            let (u, v, w) = (u.as_slice()?, v.as_slice()?, w.as_slice()?);
            let (w_lo, w_hi) = (w_lo.as_slice()?, w_hi.as_slice()?);
            let inner = &self.inner;
            py.detach(|| inner.add_chunk_ranges(u, v, w, w_lo, w_hi, u_min, v_min, cell_size)).map_err(py_err)
        }

        fn finish<'py>(&mut self, py: Python<'py>) -> PyResult<Bound<'py, PyArray1<f32>>> {
            let inner = &mut self.inner;
            Ok(py.detach(|| inner.finish()).map_err(py_err)?.into_pyarray(py))
        }

        #[getter]
        fn shape(&self) -> (usize, usize) {
            (self.inner.n_rows, self.inner.n_cols)
        }
    }

    /// See [`engine::rasterize_depth_rgb`].
    #[pyfunction]
    #[pyo3(signature = (u, v, w, c, u_min, v_min, cell_size, n_cols, n_rows, threads = 0))]
    #[allow(clippy::too_many_arguments)]
    fn rasterize_depth_rgb<'py>(
        py: Python<'py>,
        u: PyReadonlyArray1<'py, f32>,
        v: PyReadonlyArray1<'py, f32>,
        w: PyReadonlyArray1<'py, f32>,
        c: Option<PyReadonlyArray2<'py, u8>>,
        u_min: f64,
        v_min: f64,
        cell_size: f64,
        n_cols: usize,
        n_rows: usize,
        threads: usize,
    ) -> PyResult<(Bound<'py, PyArray1<f32>>, Bound<'py, PyArray1<u8>>)> {
        let (u, v, w) = (u.as_slice()?, v.as_slice()?, w.as_slice()?);
        if v.len() != u.len() || w.len() != u.len() {
            return Err(PyValueError::new_err("u, v and w must have the same length"));
        }
        let c = colours(&c, u.len())?;
        let (d, rgb) = py
            .detach(|| engine::rasterize_depth_rgb(u, v, w, c, u_min, v_min, cell_size, n_cols, n_rows, threads))
            .map_err(py_err)?;
        Ok((d.into_pyarray(py), rgb.into_pyarray(py)))
    }

    /// See [`engine::Depth`].
    #[pyclass(module = "c2s_core")]
    struct DepthAccumulator {
        inner: engine::Depth,
    }

    #[pymethods]
    impl DepthAccumulator {
        #[new]
        #[pyo3(signature = (n_cols, n_rows, threads = 0))]
        fn new(n_cols: usize, n_rows: usize, threads: usize) -> PyResult<Self> {
            Ok(Self { inner: engine::Depth::new(n_cols, n_rows, threads).map_err(py_err)? })
        }

        #[pyo3(signature = (u, v, w, c, u_min, v_min, cell_size))]
        #[allow(clippy::too_many_arguments)]
        fn add_chunk(
            &mut self,
            py: Python<'_>,
            u: PyReadonlyArray1<'_, f32>,
            v: PyReadonlyArray1<'_, f32>,
            w: PyReadonlyArray1<'_, f32>,
            c: Option<PyReadonlyArray2<'_, u8>>,
            u_min: f64,
            v_min: f64,
            cell_size: f64,
        ) -> PyResult<()> {
            let (u, v, w) = (u.as_slice()?, v.as_slice()?, w.as_slice()?);
            if v.len() != u.len() || w.len() != u.len() {
                return Err(PyValueError::new_err("u, v and w must have the same length"));
            }
            let c = colours(&c, u.len())?;
            let inner = &mut self.inner;
            py.detach(|| inner.add_chunk(u, v, w, c, u_min, v_min, cell_size)).map_err(py_err)
        }

        /// Test hook: jump the global point counter (exercises the index-space
        /// rebase without streaming 4 billion points).
        fn _force_index_for_test(&mut self, next_index: u64) {
            self.inner.next_index = next_index;
        }

        fn finish<'py>(
            &mut self,
            py: Python<'py>,
        ) -> PyResult<(Bound<'py, PyArray1<f32>>, Bound<'py, PyArray1<u8>>)> {
            let inner = &mut self.inner;
            let (d, rgb) = py.detach(|| inner.finish()).map_err(py_err)?;
            Ok((d.into_pyarray(py), rgb.into_pyarray(py)))
        }

        #[getter]
        fn shape(&self) -> (usize, usize) {
            (self.inner.n_rows, self.inner.n_cols)
        }
    }

    /// See [`engine::dilate_points`].
    #[pyfunction]
    #[pyo3(signature = (depth, rgb, n_rows, n_cols, half, circular, threads = 0))]
    #[allow(clippy::too_many_arguments)]
    fn dilate_points<'py>(
        py: Python<'py>,
        depth: PyReadonlyArray1<'py, f32>,
        rgb: PyReadonlyArray1<'py, u8>,
        n_rows: usize,
        n_cols: usize,
        half: usize,
        circular: bool,
        threads: usize,
    ) -> PyResult<(Bound<'py, PyArray1<f32>>, Bound<'py, PyArray1<u8>>)> {
        let (d, c) = (depth.as_slice()?, rgb.as_slice()?);
        let (d, c) = py.detach(|| engine::dilate_points(d, c, n_rows, n_cols, half, circular, threads)).map_err(py_err)?;
        Ok((d.into_pyarray(py), c.into_pyarray(py)))
    }

    #[pymodule]
    fn c2s_core(m: &Bound<'_, PyModule>) -> PyResult<()> {
        m.add_class::<XrayAccumulator>()?;
        m.add_class::<DepthAccumulator>()?;
        m.add_function(wrap_pyfunction!(rasterize_depth_rgb, m)?)?;
        m.add_function(wrap_pyfunction!(dilate_points, m)?)?;
        m.add("__version__", env!("CARGO_PKG_VERSION"))?;
        Ok(())
    }
}
