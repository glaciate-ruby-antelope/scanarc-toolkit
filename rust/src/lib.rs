//! c2s_core — native render core for cloud2section (stage 1 of the Rust
//! migration, see docs/rust-migration.md).
//!
//! Every function here must reproduce the numpy reference implementation in
//! `cloud2section/projection.py` BIT FOR BIT; `tests/test_rust_core.py` runs
//! both and compares. Read the "Numeric-equivalence rules" section of the
//! migration doc before changing any arithmetic.

use std::sync::atomic::{AtomicU64, Ordering};

use numpy::{IntoPyArray, PyArray1, PyReadonlyArray1};
use pyo3::exceptions::{PyRuntimeError, PyValueError};
use pyo3::prelude::*;
use rayon::prelude::*;

/// Points per rayon work item: big enough that scheduling overhead vanishes.
const MIN_PAR_LEN: usize = 1 << 16;

/// numpy's `float32 -> int32` cast on x86: truncation toward zero, but NaN
/// and out-of-range values become `i32::MIN` (Rust's `as` would saturate).
#[inline(always)]
fn np_f32_to_i32(x: f32) -> i32 {
    if x.is_nan() || x >= 2_147_483_648.0 || x < -2_147_483_648.0 {
        i32::MIN
    } else {
        x as i32
    }
}

/// Same as [`np_f32_to_i32`] for the `float32 -> int64` cast.
#[inline(always)]
fn np_f32_to_i64(x: f32) -> i64 {
    if x.is_nan() || x >= 9.223_372e18 || x < -9.223_372e18 {
        i64::MIN
    } else {
        x as i64
    }
}

/// numpy's `np.maximum(a, b)`: NaN in either operand propagates (Rust's
/// `f32::max` would return the other operand instead).
#[inline(always)]
fn np_maximum_f32(a: f32, b: f32) -> f32 {
    if a.is_nan() || b.is_nan() {
        f32::NAN
    } else if a >= b {
        a
    } else {
        b
    }
}

/// X-ray voxel accumulator: for every pixel cell, a bitmask of which depth
/// layers hold at least one point. Equivalent to numpy's
/// `np.unique(voxel_ids)` + `np.bincount(unique // n_layers)`, but in one
/// streaming pass with no per-point allocation, and mergeable across any
/// number of chunks (bit-OR), so the streaming render paths can feed it
/// chunk by chunk too.
///
/// Memory: `n_cells * ceil(n_layers / 64) * 8` bytes — the same as numpy's
/// int64 `bincount` output it replaces, and independent of point count.
#[pyclass(module = "c2s_core")]
struct XrayAccumulator {
    n_cols: usize,
    n_rows: usize,
    n_layers: usize,
    words: usize,
    masks: Vec<AtomicU64>,
    pool: rayon::ThreadPool,
}

#[pymethods]
impl XrayAccumulator {
    /// `threads = 0` uses every core. A LOCAL thread pool is built per
    /// accumulator (never rayon's global one): `cloud2section run --jobs N`
    /// forks worker processes, and a global pool created in the parent
    /// before the fork would leave the children with dead worker threads.
    #[new]
    #[pyo3(signature = (n_cols, n_rows, n_layers, threads = 0))]
    fn new(n_cols: usize, n_rows: usize, n_layers: usize, threads: usize) -> PyResult<Self> {
        if n_cols == 0 || n_rows == 0 || n_layers == 0 {
            return Err(PyValueError::new_err("n_cols, n_rows and n_layers must be > 0"));
        }
        let words = n_layers.div_ceil(64);
        let total = n_cols
            .checked_mul(n_rows)
            .and_then(|c| c.checked_mul(words))
            .ok_or_else(|| PyValueError::new_err("grid too large"))?;
        let masks = (0..total).map(|_| AtomicU64::new(0)).collect();
        let pool = rayon::ThreadPoolBuilder::new()
            .num_threads(threads)
            .build()
            .map_err(|e| PyRuntimeError::new_err(e.to_string()))?;
        Ok(Self { n_cols, n_rows, n_layers, words, masks, pool })
    }

    /// Add one chunk of in-slab points (float32 plane coordinates, metres).
    ///
    /// Mirrors projection.py's numpy loop exactly: pixel index =
    /// `clip(int32((u - u_min) / cell_size), 0, n-1)` computed in float32
    /// (numpy 2 keeps `float32_array - python_float` in float32); layer =
    /// `clip(int64((w - w_min) / depth_range * n_layers), 0, n_layers-1)`,
    /// or layer 0 for every point when `w` is None (numpy's
    /// `depth_range < 1e-9` branch — decided by the caller).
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
        let u = u.as_slice()?;
        let v = v.as_slice()?;
        let w = match &w {
            Some(a) => Some(a.as_slice()?),
            None => None,
        };
        if v.len() != u.len() || w.is_some_and(|w| w.len() != u.len()) {
            return Err(PyValueError::new_err("u, v and w must have the same length"));
        }

        // numpy casts the Python-float operands to float32 first (NEP 50).
        let (u_min, v_min, cell) = (u_min as f32, v_min as f32, cell_size as f32);
        let (w_min, depth, layers_f) = (w_min as f32, depth_range as f32, self.n_layers as f32);
        let max_col = (self.n_cols - 1) as i32;
        let max_row = (self.n_rows - 1) as i32;
        let max_layer = (self.n_layers - 1) as i64;
        let (n_cols, words, masks) = (self.n_cols, self.words, &self.masks);

        let set = move |i: usize| {
            let col = np_f32_to_i32((u[i] - u_min) / cell).clamp(0, max_col) as usize;
            let row = np_f32_to_i32((v[i] - v_min) / cell).clamp(0, max_row) as usize;
            let layer = match w {
                Some(w) => np_f32_to_i64((w[i] - w_min) / depth * layers_f).clamp(0, max_layer) as usize,
                None => 0,
            };
            let idx = (row * n_cols + col) * words + layer / 64;
            masks[idx].fetch_or(1u64 << (layer % 64), Ordering::Relaxed);
        };

        let pool = &self.pool;
        py.detach(|| {
            pool.install(|| (0..u.len()).into_par_iter().with_min_len(MIN_PAR_LEN).for_each(set))
        });
        Ok(())
    }

    /// Like [`add_chunk`], but every point carries its OWN depth range
    /// (`w_lo`/`w_hi`, float32) -- plan regions, where a point inside a
    /// region rectangle uses that region's z-range. Mirrors projection.py's
    /// numpy: `dr = np.maximum(w_hi - w_lo, 1e-9)` then layer =
    /// `clip(int64((w - w_lo) / dr * n_layers), 0, n_layers-1)`, all float32.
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
        let n = u.len();
        if v.len() != n || w.len() != n || w_lo.len() != n || w_hi.len() != n {
            return Err(PyValueError::new_err("u, v, w, w_lo and w_hi must have the same length"));
        }
        let (u_min, v_min, cell) = (u_min as f32, v_min as f32, cell_size as f32);
        let (layers_f, eps) = (self.n_layers as f32, 1e-9_f64 as f32);
        let max_col = (self.n_cols - 1) as i32;
        let max_row = (self.n_rows - 1) as i32;
        let max_layer = (self.n_layers - 1) as i64;
        let (n_cols, words, masks) = (self.n_cols, self.words, &self.masks);

        let set = move |i: usize| {
            let col = np_f32_to_i32((u[i] - u_min) / cell).clamp(0, max_col) as usize;
            let row = np_f32_to_i32((v[i] - v_min) / cell).clamp(0, max_row) as usize;
            let dr = np_maximum_f32(w_hi[i] - w_lo[i], eps);
            let layer = np_f32_to_i64((w[i] - w_lo[i]) / dr * layers_f).clamp(0, max_layer) as usize;
            let idx = (row * n_cols + col) * words + layer / 64;
            masks[idx].fetch_or(1u64 << (layer % 64), Ordering::Relaxed);
        };

        let pool = &self.pool;
        py.detach(|| pool.install(|| (0..n).into_par_iter().with_min_len(MIN_PAR_LEN).for_each(set)));
        Ok(())
    }

    /// Occupied-layer count per cell as float32 (what the tone-map wants),
    /// row-major, row 0 = minimum v (numpy bincount orientation, BEFORE the
    /// tone-map's flipud). Frees the masks first-thing, so a huge grid never
    /// holds masks + result + a float32 copy at once; the accumulator is
    /// spent afterwards.
    fn finish<'py>(&mut self, py: Python<'py>) -> PyResult<Bound<'py, PyArray1<f32>>> {
        if self.masks.is_empty() {
            return Err(PyRuntimeError::new_err("finish() already called"));
        }
        let masks = std::mem::take(&mut self.masks);
        let (words, pool) = (self.words, &self.pool);
        let counts: Vec<f32> = py.detach(move || {
            pool.install(|| {
                masks
                    .par_chunks(words)
                    .map(|cell| {
                        cell.iter().map(|m| m.load(Ordering::Relaxed).count_ones()).sum::<u32>() as f32
                    })
                    .collect()
            })
        });
        Ok(counts.into_pyarray(py))
    }

    #[getter]
    fn shape(&self) -> (usize, usize) {
        (self.n_rows, self.n_cols)
    }
}

#[pymodule]
fn c2s_core(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<XrayAccumulator>()?;
    m.add("__version__", env!("CARGO_PKG_VERSION"))?;
    Ok(())
}
