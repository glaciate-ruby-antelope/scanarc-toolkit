//! The render core itself, free of Python: used by the PyO3 module
//! (`lib.rs`, stage 1) and linked directly by the Rust CLI (`rust-cli/`,
//! stage 2), so both run the very same arithmetic.
//!
//! Every function here must reproduce the numpy reference implementation in
//! `cloud2section/projection.py` BIT FOR BIT; `tests/test_rust_core.py` runs
//! both and compares. Read the "Numeric-equivalence rules" section of
//! docs/rust-migration.md before changing any arithmetic.

use std::sync::atomic::{AtomicU32, AtomicU64, Ordering};

use rayon::prelude::*;

/// Points per rayon work item: big enough that scheduling overhead vanishes.
const MIN_PAR_LEN: usize = 1 << 16;

/// An error, tagged with the Python exception class the bindings raise.
#[derive(Debug)]
pub enum Error {
    Value(String),
    Runtime(String),
}

impl std::fmt::Display for Error {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Error::Value(m) | Error::Runtime(m) => f.write_str(m),
        }
    }
}

pub type Result<T> = std::result::Result<T, Error>;

fn value<T>(m: &str) -> Result<T> {
    Err(Error::Value(m.into()))
}

/// A LOCAL rayon pool (`threads = 0` = every core), never rayon's global one:
/// `cloud2section run --jobs N` forks worker processes, and a global pool
/// created in the parent before the fork would leave the children with dead
/// worker threads.
pub fn pool(threads: usize) -> Result<rayon::ThreadPool> {
    rayon::ThreadPoolBuilder::new().num_threads(threads).build().map_err(|e| Error::Runtime(e.to_string()))
}

/// numpy's `float32 -> int32` cast on x86: truncation toward zero, but NaN
/// and out-of-range values become `i32::MIN` (Rust's `as` would saturate).
#[inline(always)]
pub fn np_f32_to_i32(x: f32) -> i32 {
    if x.is_nan() || x >= 2_147_483_648.0 || x < -2_147_483_648.0 {
        i32::MIN
    } else {
        x as i32
    }
}

/// Same as [`np_f32_to_i32`] for the `float32 -> int64` cast.
#[inline(always)]
pub fn np_f32_to_i64(x: f32) -> i64 {
    if x.is_nan() || x >= 9.223_372e18 || x < -9.223_372e18 {
        i64::MIN
    } else {
        x as i64
    }
}

/// numpy's `np.maximum(a, b)`: NaN in either operand propagates (Rust's
/// `f32::max` would return the other operand instead).
#[inline(always)]
pub fn np_maximum_f32(a: f32, b: f32) -> f32 {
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
pub struct Xray {
    pub n_cols: usize,
    pub n_rows: usize,
    n_layers: usize,
    words: usize,
    masks: Vec<AtomicU64>,
    pool: rayon::ThreadPool,
}

impl Xray {
    pub fn new(n_cols: usize, n_rows: usize, n_layers: usize, threads: usize) -> Result<Self> {
        if n_cols == 0 || n_rows == 0 || n_layers == 0 {
            return value("n_cols, n_rows and n_layers must be > 0");
        }
        let words = n_layers.div_ceil(64);
        let total = n_cols
            .checked_mul(n_rows)
            .and_then(|c| c.checked_mul(words))
            .ok_or_else(|| Error::Value("grid too large".into()))?;
        let masks = (0..total).map(|_| AtomicU64::new(0)).collect();
        Ok(Self { n_cols, n_rows, n_layers, words, masks, pool: pool(threads)? })
    }

    /// Add one chunk of in-slab points (float32 plane coordinates, metres).
    ///
    /// Mirrors projection.py's numpy loop exactly: pixel index =
    /// `clip(int32((u - u_min) / cell_size), 0, n-1)` computed in float32
    /// (numpy 2 keeps `float32_array - python_float` in float32); layer =
    /// `clip(int64((w - w_min) / depth_range * n_layers), 0, n_layers-1)`,
    /// or layer 0 for every point when `w` is None (numpy's
    /// `depth_range < 1e-9` branch — decided by the caller).
    #[allow(clippy::too_many_arguments)]
    pub fn add_chunk(
        &self,
        u: &[f32],
        v: &[f32],
        w: Option<&[f32]>,
        u_min: f64,
        v_min: f64,
        cell_size: f64,
        w_min: f64,
        depth_range: f64,
    ) -> Result<()> {
        if v.len() != u.len() || w.is_some_and(|w| w.len() != u.len()) {
            return value("u, v and w must have the same length");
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
        self.pool.install(|| (0..u.len()).into_par_iter().with_min_len(MIN_PAR_LEN).for_each(set));
        Ok(())
    }

    /// Like [`Xray::add_chunk`], but every point carries its OWN depth range
    /// (`w_lo`/`w_hi`, float32) -- plan regions, where a point inside a
    /// region rectangle uses that region's z-range. Mirrors projection.py's
    /// numpy: `dr = np.maximum(w_hi - w_lo, 1e-9)` then layer =
    /// `clip(int64((w - w_lo) / dr * n_layers), 0, n_layers-1)`, all float32.
    #[allow(clippy::too_many_arguments)]
    pub fn add_chunk_ranges(
        &self,
        u: &[f32],
        v: &[f32],
        w: &[f32],
        w_lo: &[f32],
        w_hi: &[f32],
        u_min: f64,
        v_min: f64,
        cell_size: f64,
    ) -> Result<()> {
        let n = u.len();
        if v.len() != n || w.len() != n || w_lo.len() != n || w_hi.len() != n {
            return value("u, v, w, w_lo and w_hi must have the same length");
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
        self.pool.install(|| (0..n).into_par_iter().with_min_len(MIN_PAR_LEN).for_each(set));
        Ok(())
    }

    /// Occupied-layer count per cell as float32 (what the tone-map wants),
    /// row-major, row 0 = minimum v (numpy bincount orientation, BEFORE the
    /// tone-map's flipud). Frees the masks first-thing, so a huge grid never
    /// holds masks + result + a float32 copy at once; the accumulator is
    /// spent afterwards.
    pub fn finish(&mut self) -> Result<Vec<f32>> {
        if self.masks.is_empty() {
            return Err(Error::Runtime("finish() already called".into()));
        }
        let masks = std::mem::take(&mut self.masks);
        let words = self.words;
        Ok(self.pool.install(|| {
            masks
                .par_chunks(words)
                .map(|cell| cell.iter().map(|m| m.load(Ordering::Relaxed).count_ones()).sum::<u32>() as f32)
                .collect()
        }))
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
#[allow(clippy::too_many_arguments)]
pub fn rasterize_depth_rgb(
    u: &[f32],
    v: &[f32],
    w: &[f32],
    c: Option<&[u8]>,
    u_min: f64,
    v_min: f64,
    cell_size: f64,
    n_cols: usize,
    n_rows: usize,
    threads: usize,
) -> Result<(Vec<f32>, Vec<u8>)> {
    let n = u.len();
    if v.len() != n || w.len() != n {
        return value("u, v and w must have the same length");
    }
    if n >= u32::MAX as usize {
        return value("too many points for the native rasterizer");
    }
    if c.is_some_and(|c| c.len() != n * 3) {
        return value("c must have shape (len(u), 3)");
    }
    if n_cols == 0 || n_rows == 0 {
        return value("n_cols and n_rows must be > 0");
    }
    let n_pix = n_cols.checked_mul(n_rows).ok_or_else(|| Error::Value("grid too large".into()))?;
    let pool = pool(threads)?;

    let (u_min, v_min, cell) = (u_min as f32, v_min as f32, cell_size as f32);
    let max_col = (n_cols - 1) as i32;
    let max_row = (n_rows - 1) as i32;

    Ok(pool.install(|| {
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
        depth.par_iter_mut().zip(rgb.par_chunks_mut(3)).zip(best.par_iter()).for_each(|((d, px), b)| {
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
    }))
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
pub struct Depth {
    pub n_cols: usize,
    pub n_rows: usize,
    best: Vec<AtomicU64>,
    depth: Vec<AtomicU32>,
    rgb: Vec<AtomicU32>, // packed 0x00RRGGBB; plain stores, one writer per pixel
    pub next_index: u64,
    finished: bool,
    pool: rayon::ThreadPool,
}

impl Depth {
    pub fn new(n_cols: usize, n_rows: usize, threads: usize) -> Result<Self> {
        if n_cols == 0 || n_rows == 0 {
            return value("n_cols and n_rows must be > 0");
        }
        let n_pix = n_cols.checked_mul(n_rows).ok_or_else(|| Error::Value("grid too large".into()))?;
        let pool = pool(threads)?;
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
    #[allow(clippy::too_many_arguments)]
    pub fn add_chunk(
        &mut self,
        u: &[f32],
        v: &[f32],
        w: &[f32],
        c: Option<&[u8]>,
        u_min: f64,
        v_min: f64,
        cell_size: f64,
    ) -> Result<()> {
        if self.finished {
            return Err(Error::Runtime("finish() already called".into()));
        }
        let n = u.len();
        if v.len() != n || w.len() != n {
            return value("u, v and w must have the same length");
        }
        if c.is_some_and(|c| c.len() != n * 3) {
            return value("c must have shape (len(u), 3)");
        }
        if n as u64 >= u32::MAX as u64 - 1 {
            return value("chunk too large");
        }
        // Global index space exhausted: every current winner is EARLIER than
        // any point still to come, so pin their index half to the earliest
        // value and restart the counter -- ties keep resolving the same way.
        if self.next_index + n as u64 >= u32::MAX as u64 {
            let best = &self.best;
            self.pool.install(|| {
                best.par_iter().for_each(|b| {
                    let k = b.load(Ordering::Relaxed);
                    if k != 0 {
                        b.store(k | 0xFFFF_FFFF, Ordering::Relaxed);
                    }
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
        let (best, depth, rgb) = (&self.best, &self.depth, &self.rgb);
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
        self.pool.install(|| {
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
                            Some(c) => ((c[i * 3] as u32) << 16) | ((c[i * 3 + 1] as u32) << 8) | c[i * 3 + 2] as u32,
                            None => 0x0080_8080,
                        };
                        rgb[p].store(px, Ordering::Relaxed);
                    }
                }
            });
        });
        Ok(())
    }

    /// `(depth float32 [n_pix], rgb uint8 [n_pix * 3])`, empty = -inf / 0.
    /// The accumulator is spent afterwards (its buffers are freed).
    pub fn finish(&mut self) -> Result<(Vec<f32>, Vec<u8>)> {
        if self.finished {
            return Err(Error::Runtime("finish() already called".into()));
        }
        self.finished = true;
        drop(std::mem::take(&mut self.best));
        let depth_bits = std::mem::take(&mut self.depth);
        let rgb_packed = std::mem::take(&mut self.rgb);
        Ok(self.pool.install(|| {
            let depth: Vec<f32> = depth_bits.par_iter().map(|d| f32::from_bits(d.load(Ordering::Relaxed))).collect();
            let mut rgb = vec![0u8; rgb_packed.len() * 3];
            rgb.par_chunks_mut(3).zip(rgb_packed.par_iter()).for_each(|(px, p)| {
                let p = p.load(Ordering::Relaxed);
                px[0] = (p >> 16) as u8;
                px[1] = (p >> 8) as u8;
                px[2] = p as u8;
            });
            (depth, rgb)
        }))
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
#[allow(clippy::too_many_arguments)]
pub fn dilate_points(
    src_d: &[f32],
    src_c: &[u8],
    n_rows: usize,
    n_cols: usize,
    half: usize,
    circular: bool,
    threads: usize,
) -> Result<(Vec<f32>, Vec<u8>)> {
    let n_pix = n_rows.checked_mul(n_cols).ok_or_else(|| Error::Value("grid too large".into()))?;
    if src_d.len() != n_pix || src_c.len() != n_pix * 3 {
        return value("depth/rgb size does not match n_rows * n_cols");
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
    let pool = pool(threads)?;
    let (rows_i, cols_i) = (n_rows as isize, n_cols as isize);

    Ok(pool.install(|| {
        let mut out_d = src_d.to_vec();
        let mut out_c = src_c.to_vec();
        if half == 0 || n_pix == 0 {
            return (out_d, out_c);
        }
        out_d.par_chunks_mut(n_cols).zip(out_c.par_chunks_mut(n_cols * 3)).enumerate().for_each(|(r, (row_d, row_c))| {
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
    }))
}
