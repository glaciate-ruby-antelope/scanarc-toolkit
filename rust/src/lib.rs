//! c2s_core — native render core for cloud2section (stage 1 of the Rust
//! migration, see docs/rust-migration.md).
//!
//! Every function here must reproduce the numpy reference implementation in
//! `cloud2section/projection.py` BIT FOR BIT; `tests/test_rust_core.py` runs
//! both and compares. Read the "Numeric-equivalence rules" section of the
//! migration doc before changing any arithmetic.

use std::sync::atomic::{AtomicU32, AtomicU64, Ordering};

use numpy::{IntoPyArray, PyArray1, PyReadonlyArray1, PyReadonlyArray2, PyUntypedArrayMethods};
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

/// Order-preserving u32 key for a depth value, matching how numpy's
/// `np.lexsort((-w, ...))` ranks it: larger w = larger key; +0.0 and -0.0
/// are EQUAL (a sort sees them as a tie); NaN ranks below every real value
/// (numpy sorts NaN last, i.e. it never wins against a real depth). Key 0
/// is reserved for NaN; real values map to >= 1.
#[inline(always)]
fn depth_key(w: f32) -> u32 {
    if w.is_nan() {
        return 0;
    }
    let w = if w == 0.0 { 0.0_f32 } else { w }; // fold -0.0 onto +0.0
    let b = w.to_bits();
    let k = if b & 0x8000_0000 != 0 { !b } else { b | 0x8000_0000 };
    k.max(1)
}

/// Depth-buffer rasterize: per pixel, the point with the highest `w` and its
/// colour -- bit-identical to projection.py's `_rasterize_depth_rgb`
/// (lexsort by pixel, then -w, stable): on an exact-w tie the LOWER point
/// index wins. One parallel pass of atomic max over a packed
/// `(depth_key << 32) | (u32::MAX - index)` per pixel instead of a sort.
///
/// Returns flat `(depth float32 [n_pix], rgb uint8 [n_pix * 3])`; empty
/// pixels are depth -inf, rgb 0. `c = None` paints winners mid-grey (128).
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
    let n = u.len();
    if v.len() != n || w.len() != n {
        return Err(PyValueError::new_err("u, v and w must have the same length"));
    }
    if n >= u32::MAX as usize {
        return Err(PyValueError::new_err("too many points for the native rasterizer"));
    }
    let c = match &c {
        Some(a) => {
            if a.shape() != [n, 3] {
                return Err(PyValueError::new_err("c must have shape (len(u), 3)"));
            }
            Some(a.as_slice()?)
        }
        None => None,
    };
    if n_cols == 0 || n_rows == 0 {
        return Err(PyValueError::new_err("n_cols and n_rows must be > 0"));
    }
    let n_pix = n_cols
        .checked_mul(n_rows)
        .ok_or_else(|| PyValueError::new_err("grid too large"))?;
    let pool = rayon::ThreadPoolBuilder::new()
        .num_threads(threads)
        .build()
        .map_err(|e| PyRuntimeError::new_err(e.to_string()))?;

    let (u_min, v_min, cell) = (u_min as f32, v_min as f32, cell_size as f32);
    let max_col = (n_cols - 1) as i32;
    let max_row = (n_rows - 1) as i32;

    let (depth, rgb) = py.detach(|| {
        pool.install(|| {
            let best: Vec<AtomicU64> = (0..n_pix).into_par_iter().map(|_| AtomicU64::new(0)).collect();
            (0..n).into_par_iter().with_min_len(MIN_PAR_LEN).for_each(|i| {
                let col = np_f32_to_i32((u[i] - u_min) / cell).clamp(0, max_col) as usize;
                let row = np_f32_to_i32((v[i] - v_min) / cell).clamp(0, max_row) as usize;
                // +1 on the depth half keeps every real entry > 0 (= empty),
                // including a NaN-depth point (depth_key 0).
                let key = ((depth_key(w[i]) as u64 + 1) << 32) | (u32::MAX - i as u32) as u64;
                best[row * n_cols + col].fetch_max(key, Ordering::Relaxed);
            });
            let mut depth = vec![f32::NEG_INFINITY; n_pix];
            let mut rgb = vec![0u8; n_pix * 3];
            depth
                .par_iter_mut()
                .zip(rgb.par_chunks_mut(3))
                .zip(best.par_iter())
                .for_each(|((d, px), b)| {
                    let key = b.load(Ordering::Relaxed);
                    if key == 0 {
                        return;
                    }
                    let i = (u32::MAX - (key & 0xFFFF_FFFF) as u32) as usize;
                    *d = w[i];
                    match c {
                        Some(c) => px.copy_from_slice(&c[i * 3..i * 3 + 3]),
                        None => px.fill(128),
                    }
                });
            (depth, rgb)
        })
    });
    Ok((depth.into_pyarray(py), rgb.into_pyarray(py)))
}

/// Streaming depth buffer for surface mode: the winner per pixel across ANY
/// number of chunks, bit-identical to projection.py's streaming merge
/// (`_rasterize_depth_rgb` per chunk, then `take = depth_i > cur_depth`):
/// highest `w` wins; on an exact tie (incl. +0 vs -0) the EARLIER point
/// (earlier chunk, then lower index) wins; a point whose depth is NaN or
/// -inf never wins (neither can beat the -inf an empty pixel starts at).
///
/// Per chunk: pass 1 atomic-max of a packed
/// `(depth_key << 32) | (u32::MAX - global_index)`, pass 2 the single
/// winning point of each pixel copies its depth + colour. No full-grid work
/// per chunk. Memory: 15 bytes/pixel (key + depth + rgb), point-count
/// independent.
#[pyclass(module = "c2s_core")]
struct DepthAccumulator {
    n_cols: usize,
    n_rows: usize,
    best: Vec<AtomicU64>,
    depth: Vec<AtomicU32>,
    rgb: Vec<AtomicU32>, // packed 0x00RRGGBB; plain stores, one writer per pixel
    next_index: u64,
    finished: bool,
    pool: rayon::ThreadPool,
}

#[pymethods]
impl DepthAccumulator {
    #[new]
    #[pyo3(signature = (n_cols, n_rows, threads = 0))]
    fn new(n_cols: usize, n_rows: usize, threads: usize) -> PyResult<Self> {
        if n_cols == 0 || n_rows == 0 {
            return Err(PyValueError::new_err("n_cols and n_rows must be > 0"));
        }
        let n_pix = n_cols
            .checked_mul(n_rows)
            .ok_or_else(|| PyValueError::new_err("grid too large"))?;
        let pool = rayon::ThreadPoolBuilder::new()
            .num_threads(threads)
            .build()
            .map_err(|e| PyRuntimeError::new_err(e.to_string()))?;
        let (best, depth, rgb) = pool.install(|| {
            (
                (0..n_pix).into_par_iter().map(|_| AtomicU64::new(0)).collect(),
                (0..n_pix).into_par_iter().map(|_| AtomicU32::new(f32::NEG_INFINITY.to_bits())).collect(),
                (0..n_pix).into_par_iter().map(|_| AtomicU32::new(0)).collect(),
            )
        });
        Ok(Self { n_cols, n_rows, best, depth, rgb, next_index: 0, finished: false, pool })
    }

    /// Add one chunk of in-slab points (float32 plane coords, (N, 3) uint8
    /// colours or None = mid-grey 128), in stream order.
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
        if self.finished {
            return Err(PyRuntimeError::new_err("finish() already called"));
        }
        let (u, v, w) = (u.as_slice()?, v.as_slice()?, w.as_slice()?);
        let n = u.len();
        if v.len() != n || w.len() != n {
            return Err(PyValueError::new_err("u, v and w must have the same length"));
        }
        let c = match &c {
            Some(a) => {
                if a.shape() != [n, 3] {
                    return Err(PyValueError::new_err("c must have shape (len(u), 3)"));
                }
                Some(a.as_slice()?)
            }
            None => None,
        };
        if n as u64 >= u32::MAX as u64 - 1 {
            return Err(PyValueError::new_err("chunk too large"));
        }
        // Global index space exhausted: every current winner is EARLIER than
        // any point still to come, so pin their index half to the earliest
        // value and restart the counter -- ties keep resolving the same way.
        if self.next_index + n as u64 >= u32::MAX as u64 {
            let best = &self.best;
            py.detach(|| {
                self.pool.install(|| {
                    best.par_iter().for_each(|b| {
                        let k = b.load(Ordering::Relaxed);
                        if k != 0 {
                            b.store(k | 0xFFFF_FFFF, Ordering::Relaxed);
                        }
                    })
                })
            });
            self.next_index = 1;
        }
        let base = self.next_index;
        self.next_index += n as u64;

        let (u_min, v_min, cell) = (u_min as f32, v_min as f32, cell_size as f32);
        let max_col = (self.n_cols - 1) as i32;
        let max_row = (self.n_rows - 1) as i32;
        let n_cols = self.n_cols;
        let (best, depth, rgb, pool) = (&self.best, &self.depth, &self.rgb, &self.pool);
        let pixel = move |i: usize| {
            let col = np_f32_to_i32((u[i] - u_min) / cell).clamp(0, max_col) as usize;
            let row = np_f32_to_i32((v[i] - v_min) / cell).clamp(0, max_row) as usize;
            row * n_cols + col
        };
        let key = move |i: usize| -> Option<u64> {
            let wi = w[i];
            if wi.is_nan() || wi == f32::NEG_INFINITY {
                return None;
            }
            Some(((depth_key(wi) as u64) << 32) | (u32::MAX as u64 - (base + i as u64)))
        };
        py.detach(|| {
            pool.install(|| {
                (0..n).into_par_iter().with_min_len(MIN_PAR_LEN).for_each(|i| {
                    if let Some(k) = key(i) {
                        best[pixel(i)].fetch_max(k, Ordering::Relaxed);
                    }
                });
                (0..n).into_par_iter().with_min_len(MIN_PAR_LEN).for_each(|i| {
                    if let Some(k) = key(i) {
                        let p = pixel(i);
                        if best[p].load(Ordering::Relaxed) == k {
                            depth[p].store(w[i].to_bits(), Ordering::Relaxed);
                            let px = match c {
                                Some(c) => {
                                    ((c[i * 3] as u32) << 16) | ((c[i * 3 + 1] as u32) << 8) | c[i * 3 + 2] as u32
                                }
                                None => 0x0080_8080,
                            };
                            rgb[p].store(px, Ordering::Relaxed);
                        }
                    }
                });
            })
        });
        Ok(())
    }

    /// Test hook: jump the global point counter (exercises the index-space
    /// rebase without streaming 4 billion points).
    fn _force_index_for_test(&mut self, next_index: u64) {
        self.next_index = next_index;
    }

    /// `(depth float32 [n_pix], rgb uint8 [n_pix * 3])`, empty = -inf / 0.
    /// The accumulator is spent afterwards (its buffers are freed).
    fn finish<'py>(
        &mut self,
        py: Python<'py>,
    ) -> PyResult<(Bound<'py, PyArray1<f32>>, Bound<'py, PyArray1<u8>>)> {
        if self.finished {
            return Err(PyRuntimeError::new_err("finish() already called"));
        }
        self.finished = true;
        drop(std::mem::take(&mut self.best));
        let depth_bits = std::mem::take(&mut self.depth);
        let rgb_packed = std::mem::take(&mut self.rgb);
        let (depth, rgb) = py.detach(|| {
            self.pool.install(|| {
                let depth: Vec<f32> =
                    depth_bits.par_iter().map(|d| f32::from_bits(d.load(Ordering::Relaxed))).collect();
                let mut rgb = vec![0u8; rgb_packed.len() * 3];
                rgb.par_chunks_mut(3).zip(rgb_packed.par_iter()).for_each(|(px, p)| {
                    let p = p.load(Ordering::Relaxed);
                    px[0] = (p >> 16) as u8;
                    px[1] = (p >> 8) as u8;
                    px[2] = p as u8;
                });
                (depth, rgb)
            })
        });
        Ok((depth.into_pyarray(py), rgb.into_pyarray(py)))
    }

    #[getter]
    fn shape(&self) -> (usize, usize) {
        (self.n_rows, self.n_cols)
    }
}

/// Depth-aware point enlarge for surface mode -- bit-identical to
/// projection.py's `_dilate_points`. That numpy loop visits offsets
/// (dr outer, dc inner, -half..=half, skipping (0,0) and, for a disk, any
/// offset with dr^2 + dc^2 > half^2) and, per offset, lets the ORIGINAL
/// depth at `target - offset` replace the target only when strictly greater
/// (`src > current`, IEEE: NaN never wins nor loses its place). Each output
/// pixel is therefore an independent ordered fold over its neighbours,
/// computed here row-parallel with the same offset order and comparison.
///
/// `depth` is row-major `[n_rows * n_cols]`, `rgb` `[n_rows * n_cols * 3]`.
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
    let (src_d, src_c) = (depth.as_slice()?, rgb.as_slice()?);
    let n_pix = n_rows
        .checked_mul(n_cols)
        .ok_or_else(|| PyValueError::new_err("grid too large"))?;
    if src_d.len() != n_pix || src_c.len() != n_pix * 3 {
        return Err(PyValueError::new_err("depth/rgb size does not match n_rows * n_cols"));
    }
    let h = half as isize;
    let r2 = h * h;
    let mut offsets: Vec<(isize, isize)> = Vec::new();
    for dr in -h..=h {
        for dc in -h..=h {
            if (dr == 0 && dc == 0) || (circular && dr * dr + dc * dc > r2) {
                continue;
            }
            offsets.push((dr, dc));
        }
    }
    let pool = rayon::ThreadPoolBuilder::new()
        .num_threads(threads)
        .build()
        .map_err(|e| PyRuntimeError::new_err(e.to_string()))?;
    let (rows_i, cols_i) = (n_rows as isize, n_cols as isize);

    let (out_d, out_c) = py.detach(|| {
        pool.install(|| {
            let mut out_d = src_d.to_vec();
            let mut out_c = src_c.to_vec();
            if half == 0 || n_pix == 0 {
                return (out_d, out_c);
            }
            out_d
                .par_chunks_mut(n_cols)
                .zip(out_c.par_chunks_mut(n_cols * 3))
                .enumerate()
                .for_each(|(r, (row_d, row_c))| {
                    let r = r as isize;
                    for c in 0..cols_i {
                        let mut cur = row_d[c as usize];
                        let mut win: Option<usize> = None;
                        for &(dr, dc) in &offsets {
                            let (sr, sc) = (r - dr, c - dc);
                            if sr < 0 || sr >= rows_i || sc < 0 || sc >= cols_i {
                                continue;
                            }
                            let si = (sr * cols_i + sc) as usize;
                            let sd = src_d[si];
                            if sd > cur {
                                cur = sd;
                                win = Some(si);
                            }
                        }
                        if let Some(si) = win {
                            let c = c as usize;
                            row_d[c] = cur;
                            row_c[c * 3..c * 3 + 3].copy_from_slice(&src_c[si * 3..si * 3 + 3]);
                        }
                    }
                });
            (out_d, out_c)
        })
    });
    Ok((out_d.into_pyarray(py), out_c.into_pyarray(py)))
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
