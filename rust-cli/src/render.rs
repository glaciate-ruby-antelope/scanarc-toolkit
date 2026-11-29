//! Port of projection.py's in-memory X-ray render (`generate_xray`):
//! project + slab filter, outlier-trimmed grid bounds, voxel accumulation
//! (the shared `c2s_core::engine::Xray`), sqrt tone map.
//!
//! numpy emulation notes (each measured / read from numpy 2.5's source):
//! - `points @ axis` is BLAS dgemv; on the dev laptop's OpenBLAS its sum
//!   order is `fma(h2,z, fma(h0,x, h1*y))` for a >= 2-row chunk, and
//!   `fma(h2,z, fma(h1,y, h0*x))` for a 1-row chunk and for the 1-D
//!   `origin @ axis` (ddot). Another CPU's kernel may differ by an ulp.
//! - `np.histogram(float32, range=(lo, hi))`: float32 edges from a float64
//!   linspace, float32 offsets divided by a float64 width, then numpy's
//!   +-1 edge corrections.
//! - `np.percentile(float32)` ("linear"): float64 virtual index, float32
//!   lerp with numpy's `t >= 0.5` branch.
//! - Tone map in float32 (`sqrt(acc / max)`), truncating uint8 casts.

use crate::cadimage::Img;
use c2s_core::engine;

pub const MARGIN_FRAC: f64 = 0.10;
pub const MAX_GRID_CELLS: u64 = 400_000_000;
const AUTO_COARSEN_STEP_M: f64 = 0.0001;
const AUTO_COARSEN_MAX_FACTOR: f64 = 10.0;
const AUTO_COARSEN_MAX_M: f64 = 0.05;
const TRIM_BIN_M: f64 = 0.25;
const TRIM_MAX_GAP_BINS: usize = 2;
const TRIM_MIN_FRAC: f64 = 1e-6;

/// `origin @ axis` (1-D BLAS ddot order).
pub fn dot3(a: &[f64; 3], h: &[f64; 3]) -> f64 {
    h[2].mul_add(a[2], h[1].mul_add(a[1], h[0] * a[0]))
}

/// One row of `chunk @ axis` (BLAS dgemv order; `single` = 1-row chunk).
#[inline(always)]
fn gemv_row(p: &[f64], h: &[f64; 3], single: bool) -> f64 {
    if single {
        h[2].mul_add(p[2], h[1].mul_add(p[1], h[0] * p[0]))
    } else {
        h[2].mul_add(p[2], h[0].mul_add(p[0], h[1] * p[1]))
    }
}

/// `projection._chunk_pts` (only matters for the 1-row-chunk BLAS case).
pub fn chunk_pts() -> usize {
    let (min, max, fallback) = (2_000_000usize, 64_000_000usize, 16_000_000usize);
    let avail = std::fs::read_to_string("/proc/meminfo").ok().and_then(|t| {
        t.lines().find(|l| l.starts_with("MemAvailable:")).and_then(|l| l.split_whitespace().nth(1)?.parse::<u64>().ok())
    });
    match avail {
        None => fallback,
        Some(kb) => (((kb * 1024) as f64 * 0.10 / 64.0) as usize).clamp(min, max),
    }
}

pub struct Filtered {
    pub u: Vec<f32>,
    pub v: Vec<f32>,
    pub w: Vec<f32>,
    pub c: Option<Vec<u8>>,
    pub src: Option<Vec<u16>>,
}

/// `_project_filter`: float32 plane coords of the in-slab points.
#[allow(clippy::too_many_arguments)]
pub fn project_filter(
    points: &[f64],
    colors: Option<&[u8]>,
    origin: &[f64; 3],
    u_hat: &[f64; 3],
    v_hat: &[f64; 3],
    n_hat: &[f64; 3],
    w_min: f64,
    w_max: f64,
    v_clip: Option<(f64, f64)>,
    source: Option<&[u16]>,
) -> Filtered {
    let (ou, ov, ow) = (dot3(origin, u_hat), dot3(origin, v_hat), dot3(origin, n_hat));
    let n = points.len() / 3;
    let chunk = chunk_pts();
    let mut f = Filtered { u: vec![], v: vec![], w: vec![], c: colors.map(|_| vec![]), src: source.map(|_| vec![]) };
    let mut s = 0;
    while s < n {
        let e = (s + chunk).min(n);
        let single = e - s == 1;
        for i in s..e {
            let p = &points[i * 3..i * 3 + 3];
            let w = gemv_row(p, n_hat, single) - ow;
            if !(w >= w_min && w <= w_max) {
                continue;
            }
            let v = gemv_row(p, v_hat, single) - ov;
            if let Some((lo, hi)) = v_clip {
                if !(v >= lo && v <= hi) {
                    continue;
                }
            }
            let u = gemv_row(p, u_hat, single) - ou;
            f.u.push(u as f32);
            f.v.push(v as f32);
            f.w.push(w as f32);
            if let (Some(c), Some(dst)) = (colors, f.c.as_mut()) {
                dst.extend_from_slice(&c[i * 3..i * 3 + 3]);
            }
            if let (Some(sr), Some(dst)) = (source, f.src.as_mut()) {
                dst.push(sr[i]);
            }
        }
        s = e;
    }
    f
}

fn f32_minmax(x: &[f32]) -> (f32, f32) {
    // numpy min/max propagate NaN
    let mut lo = f32::INFINITY;
    let mut hi = f32::NEG_INFINITY;
    for &v in x {
        if v.is_nan() {
            return (f32::NAN, f32::NAN);
        }
        lo = lo.min(v);
        hi = hi.max(v);
    }
    (lo, hi)
}

/// `np.histogram(x, bins=n, range=(lo, hi))` for float32 `x`: (counts, edges).
pub fn histogram_f32(x: &[f32], n: usize, lo: f64, hi: f64) -> (Vec<u64>, Vec<f32>) {
    let step = (hi - lo) / n as f64;
    let mut edges: Vec<f32> = (0..=n).map(|i| (i as f64 * step + lo) as f32).collect();
    edges[n] = hi as f32;
    let (lo32, hi32) = (lo as f32, hi as f32);
    let denom = hi - lo;
    let mut counts = vec![0u64; n];
    for &a in x {
        if !(a >= lo32 && a <= hi32) {
            continue;
        }
        let f = ((a - lo32) as f64 / denom) * n as f64;
        let mut idx = if f.is_nan() || f >= 9.2e18 { i64::MIN } else { f as i64 };
        if idx == n as i64 {
            idx -= 1;
        }
        let ix = |i: i64| edges[i.rem_euclid(n as i64 + 1) as usize];
        if a < ix(idx) {
            idx -= 1;
        }
        if a >= ix(idx + 1) && idx != n as i64 - 1 {
            idx += 1;
        }
        counts[idx as usize] += 1;
    }
    (counts, edges)
}

/// `_connected_range`.
pub fn connected_range(x: &[f32]) -> (f64, f64) {
    let (lo, hi) = f32_minmax(x);
    let (lo, hi) = (lo as f64, hi as f64);
    if hi - lo <= TRIM_BIN_M {
        return (lo, hi);
    }
    let n_bins = ((hi - lo) / TRIM_BIN_M).ceil() as usize;
    let (counts, edges) = histogram_f32(x, n_bins, lo, hi);
    let thresh = 4.0f64.max(x.len() as f64 * TRIM_MIN_FRAC);
    let occupied: Vec<bool> = counts.iter().map(|&c| c as f64 >= thresh).collect();
    let start = counts.iter().enumerate().fold(0, |b, (i, &c)| if c > counts[b] { i } else { b });
    let mut top = start;
    for i in start + 1..n_bins {
        if occupied[i] {
            top = i;
        } else if i - top > TRIM_MAX_GAP_BINS {
            break;
        }
    }
    let mut bottom = start;
    for i in (0..start).rev() {
        if occupied[i] {
            bottom = i;
        } else if bottom - i > TRIM_MAX_GAP_BINS {
            break;
        }
    }
    (edges[bottom] as f64, edges[top + 1] as f64)
}

/// `float(np.percentile(x, q))` for float32 `x`, python-float `q`.
pub fn percentile_f32(x: &[f32], q: f64) -> f64 {
    let n = x.len();
    let quant = q / 100.0;
    let virt = (n as f64 - 1.0) * quant;
    let cmp = |a: &f32, b: &f32| a.partial_cmp(b).unwrap_or_else(|| a.is_nan().cmp(&b.is_nan()));
    let mut buf = x.to_vec();
    let (prev, next) = if virt >= n as f64 - 1.0 {
        (n - 1, n - 1)
    } else if virt < 0.0 {
        (0, 0)
    } else {
        let p = virt.floor() as usize;
        (p, p + 1)
    };
    let prev_f = if virt >= n as f64 - 1.0 { -1.0 } else if virt < 0.0 { 0.0 } else { virt.floor() };
    let a = *buf.select_nth_unstable_by(prev, cmp).1;
    let b = if next == prev { a } else { *buf.select_nth_unstable_by(next, cmp).1 };
    let t = virt - prev_f;
    let d = b - a;
    let r = if t >= 0.5 { b - d * (1.0 - t) as f32 } else { a + d * t as f32 };
    r as f64
}

/// Python `round(x, nd)` (correctly rounded, half-even on exact ties).
fn py_round(x: f64, nd: usize) -> f64 {
    format!("{:.*}", nd, x).parse().unwrap()
}

/// `fit_cell_size`.
pub fn fit_cell_size(width_m: f64, height_m: f64, cell: f64) -> Result<f64, String> {
    let cells = |c: f64| ((width_m / c).ceil() as i64).max(1) as u64 * ((height_m / c).ceil() as i64).max(1) as u64;
    let n = cells(cell);
    if n <= MAX_GRID_CELLS {
        return Ok(cell);
    }
    let step = AUTO_COARSEN_STEP_M;
    let mut k = (py_round(cell * (n as f64 / MAX_GRID_CELLS as f64).sqrt() / step, 6)).ceil() as i64;
    k = k.max(py_round(cell / step, 6).floor() as i64 + 1);
    let mut fitted = py_round(k as f64 * step, 7);
    while cells(fitted) > MAX_GRID_CELLS {
        k += 1;
        fitted = py_round(k as f64 * step, 7);
    }
    let limit = (cell * AUTO_COARSEN_MAX_FACTOR).max(AUTO_COARSEN_MAX_M);
    if fitted > limit {
        let nc = ((width_m / cell).ceil() as i64).max(1);
        let nr = ((height_m / cell).ceil() as i64).max(1);
        let tot = (nc * nr).to_string();
        let mut grouped = String::new();
        for (i, ch) in tot.chars().enumerate() {
            if i > 0 && (tot.len() - i) % 3 == 0 {
                grouped.push(',');
            }
            grouped.push(ch);
        }
        return Err(format!(
            "Grid too large: {nc} x {nr} = {grouped} cells ({:.1} x {:.1} m) -- would need a {:.1} mm cell to fit. Check the slab extent and that every cloud is in the same coordinate frame.",
            width_m, height_m, fitted * 1000.0
        ));
    }
    Ok(fitted)
}

pub struct Grid {
    pub u_min: f64,
    pub u_max: f64,
    pub v_min: f64,
    pub v_max: f64,
    pub n_cols: usize,
    pub n_rows: usize,
    pub cell: f64,
}

/// `_finalize_grid_bounds`.
pub fn finalize_grid_bounds(u_min: f64, u_max: f64, v_min: f64, v_max: f64, cell: f64, padding: f64) -> Result<Grid, String> {
    let mu = MARGIN_FRAC * (u_max - u_min) + padding;
    let mv = MARGIN_FRAC * (v_max - v_min) + padding;
    let (u_min, u_max, v_min, v_max) = (u_min - mu, u_max + mu, v_min - mv, v_max + mv);
    let cell = fit_cell_size(u_max - u_min, v_max - v_min, cell)?;
    let n_cols = (((u_max - u_min) / cell).ceil() as i64).max(1) as usize;
    let n_rows = (((v_max - v_min) / cell).ceil() as i64).max(1) as usize;
    Ok(Grid { u_min, u_max, v_min, v_max, n_cols, n_rows, cell })
}

/// `_compute_grid_bounds`.
pub fn compute_grid_bounds(u: &[f32], v: &[f32], cell: f64, clip: f64, padding: f64) -> Result<Grid, String> {
    let (u_min, u_max, v_min, v_max) = if clip > 0.0 && u.len() > 100 {
        let (cu0, cu1) = connected_range(u);
        let (cv0, cv1) = connected_range(v);
        let q = clip * 100.0;
        let qh = (1.0 - clip) * 100.0;
        (
            percentile_f32(u, q).min(cu0),
            percentile_f32(u, qh).max(cu1),
            percentile_f32(v, q).min(cv0),
            percentile_f32(v, qh).max(cv1),
        )
    } else {
        let ((a, b), (c, d)) = (f32_minmax(u), f32_minmax(v));
        (a as f64, b as f64, c as f64, d as f64)
    };
    finalize_grid_bounds(u_min, u_max, v_min, v_max, cell, padding)
}

/// `_tonemap_xray`: accumulation (row 0 = min v) -> L / LA image (row 0 = top).
pub fn tonemap_xray(acc: &[f32], n_rows: usize, n_cols: usize, transparent: bool, dark: bool) -> Img {
    let acc_max = acc.iter().fold(f32::NEG_INFINITY, |m, &v| if v > m || v.is_nan() { v } else { m });
    let norm = |a: f32| if acc_max > 0.0 { (a / acc_max).sqrt() } else { a };
    let (ink, paper): (f32, f32) = if dark { (255.0, 0.0) } else { (0.0, 255.0) };
    let ch = if transparent { 2 } else { 1 };
    let mut data = vec![0u8; n_rows * n_cols * ch];
    for r in 0..n_rows {
        let src = &acc[(n_rows - 1 - r) * n_cols..(n_rows - r) * n_cols];
        for (c, &a) in src.iter().enumerate() {
            let x = norm(a);
            let o = (r * n_cols + c) * ch;
            if transparent {
                data[o] = ink as u8;
                data[o + 1] = (x * 255.0) as u8;
            } else {
                data[o] = (paper + (ink - paper) * x) as u8;
            }
        }
    }
    Img { w: n_cols, h: n_rows, mode: if transparent { "LA" } else { "L" }, data }
}

pub struct Render {
    pub img: Img,
    pub grid: Grid,
}

/// `generate_xray`.
#[allow(clippy::too_many_arguments)]
pub fn generate_xray(
    points: &[f64],
    origin: &[f64; 3],
    u_hat: &[f64; 3],
    v_hat: &[f64; 3],
    n_hat: &[f64; 3],
    cell: f64,
    w_min: f64,
    w_max: f64,
    n_layers: usize,
    padding: f64,
    clip: f64,
    v_clip: Option<(f64, f64)>,
    transparent: bool,
    dark: bool,
    threads: usize,
) -> Result<Render, String> {
    let f = project_filter(points, None, origin, u_hat, v_hat, n_hat, w_min, w_max, v_clip, None);
    if f.u.is_empty() {
        return Err(format!(
            "No points found in slab (w_min={w_min:.3}, w_max={w_max:.3}). Check slab_depth and section placement."
        ));
    }
    let g = compute_grid_bounds(&f.u, &f.v, cell, clip, padding)?;
    let depth_range = w_max - w_min;
    let mut acc = engine::Xray::new(g.n_cols, g.n_rows, n_layers, threads).map_err(|e| e.to_string())?;
    let use_w = depth_range >= 1e-9;
    acc.add_chunk(&f.u, &f.v, if use_w { Some(&f.w) } else { None }, g.u_min, g.v_min, g.cell, w_min, depth_range)
        .map_err(|e| e.to_string())?;
    let a = acc.finish().map_err(|e| e.to_string())?;
    let img = tonemap_xray(&a, g.n_rows, g.n_cols, transparent, dark);
    Ok(Render { img, grid: g })
}

// ── Surface mode (`generate_surface`) ───────────────────────────────────

pub const DEFAULT_SURFACE_POINT_SIZE: usize = 2;
const CIRCLE_THRESHOLD: usize = 2;

/// `_auto_cell_size`: float32 extents, float64 `sqrt(2 * area / n)`.
pub fn auto_cell_size(u: &[f32], v: &[f32], base: f64) -> f64 {
    let ext = |x: &[f32]| if x.is_empty() { 0.0 } else { let (a, b) = f32_minmax(x); (b - a) as f64 };
    let (du, dv) = (ext(u), ext(v));
    let area = du * dv;
    if u.len() < 2 || area <= 0.0 {
        return base;
    }
    let spacing = (2.0 * area / u.len() as f64).sqrt();
    spacing.max(base).min(0.10)
}

fn dilate(d: Vec<f32>, c: Vec<u8>, g: &Grid, point_size: usize, threads: usize) -> Result<(Vec<f32>, Vec<u8>), String> {
    let half = point_size.saturating_sub(1);
    if half == 0 {
        return Ok((d, c));
    }
    engine::dilate_points(&d, &c, g.n_rows, g.n_cols, half, half > CIRCLE_THRESHOLD, threads).map_err(|e| e.to_string())
}

fn raster(u: &[f32], v: &[f32], w: &[f32], c: Option<&[u8]>, g: &Grid, threads: usize) -> Result<(Vec<f32>, Vec<u8>), String> {
    if u.is_empty() {
        // numpy reference path for an empty input: nothing hit
        return Ok((vec![f32::NEG_INFINITY; g.n_rows * g.n_cols], vec![0; g.n_rows * g.n_cols * 3]));
    }
    engine::rasterize_depth_rgb(u, v, w, c, g.u_min, g.v_min, g.cell, g.n_cols, g.n_rows, threads).map_err(|e| e.to_string())
}

/// `_compose_surface_image`: paper / alpha where empty, flipped (row 0 = top).
pub fn compose_surface(d: &[f32], rgb: &[u8], n_rows: usize, n_cols: usize, transparent: bool, dark: bool) -> Img {
    let ch = if transparent { 4 } else { 3 };
    let paper = if dark { 0u8 } else { 255u8 };
    let mut data = vec![0u8; n_rows * n_cols * ch];
    for r in 0..n_rows {
        let sr = n_rows - 1 - r;
        for c in 0..n_cols {
            let i = sr * n_cols + c;
            let hit = d[i] > f32::NEG_INFINITY;
            let o = (r * n_cols + c) * ch;
            if transparent {
                data[o..o + 3].copy_from_slice(&rgb[i * 3..i * 3 + 3]);
                data[o + 3] = if hit { 255 } else { 0 };
            } else if hit {
                data[o..o + 3].copy_from_slice(&rgb[i * 3..i * 3 + 3]);
            } else {
                data[o..o + 3].fill(paper);
            }
        }
    }
    Img { w: n_cols, h: n_rows, mode: if transparent { "RGBA" } else { "RGB" }, data }
}

/// `generate_surface`. `overrides`: (cloud id, px) for `point_size_overrides`.
#[allow(clippy::too_many_arguments)]
pub fn generate_surface(
    points: &[f64],
    colors: Option<&[u8]>,
    origin: &[f64; 3],
    u_hat: &[f64; 3],
    v_hat: &[f64; 3],
    n_hat: &[f64; 3],
    cell: f64,
    w_min: f64,
    w_max: f64,
    point_size: usize,
    padding: f64,
    clip: f64,
    auto_cell: bool,
    source: Option<&[u16]>,
    overrides: &[(u16, usize)],
    transparent: bool,
    dark: bool,
    threads: usize,
) -> Result<Render, String> {
    let f = project_filter(points, colors, origin, u_hat, v_hat, n_hat, w_min, w_max, None, source);
    if f.u.is_empty() {
        return Err(format!(
            "No points found in slab (w_min={w_min:.3}, w_max={w_max:.3}). Check slab_depth and section placement."
        ));
    }
    let cell = if auto_cell { auto_cell_size(&f.u, &f.v, cell) } else { cell };
    let g = compute_grid_bounds(&f.u, &f.v, cell, clip, padding)?;
    let (d, rgb) = if point_size == 1 && !overrides.is_empty() && f.src.is_some() {
        let src = f.src.as_ref().unwrap();
        let mut ids: Vec<u16> = src.clone();
        ids.sort_unstable();
        ids.dedup();
        let mut pd = vec![f32::NEG_INFINITY; g.n_rows * g.n_cols];
        let mut pc = vec![0u8; g.n_rows * g.n_cols * 3];
        for cid in ids {
            let sel: Vec<usize> = (0..src.len()).filter(|&i| src[i] == cid).collect();
            let pick = |x: &[f32]| sel.iter().map(|&i| x[i]).collect::<Vec<f32>>();
            let (ui, vi, wi) = (pick(&f.u), pick(&f.v), pick(&f.w));
            let ci: Option<Vec<u8>> = f.c.as_ref().map(|c| sel.iter().flat_map(|&i| c[i * 3..i * 3 + 3].to_vec()).collect());
            let size = overrides.iter().find(|(id, _)| *id == cid).map(|(_, s)| *s).unwrap_or(DEFAULT_SURFACE_POINT_SIZE);
            let (di, ri) = raster(&ui, &vi, &wi, ci.as_deref(), &g, threads)?;
            let (di, ri) = dilate(di, ri, &g, size, threads)?;
            for p in 0..pd.len() {
                if di[p] > pd[p] {
                    pd[p] = di[p];
                    pc[p * 3..p * 3 + 3].copy_from_slice(&ri[p * 3..p * 3 + 3]);
                }
            }
        }
        (pd, pc)
    } else {
        let size = if point_size == 1 { DEFAULT_SURFACE_POINT_SIZE } else { point_size };
        let (d, c) = raster(&f.u, &f.v, &f.w, f.c.as_deref(), &g, threads)?;
        dilate(d, c, &g, size, threads)?
    };
    let img = compose_surface(&d, &rgb, g.n_rows, g.n_cols, transparent, dark);
    Ok(Render { img, grid: g })
}

// ── Plan regions (`generate_xray_plan_regions`) ──────────────────────────

/// One `(p1x, p1y, p2x, p2y, angle_deg, z_bottom, z_top)` region.
pub type Region = (f64, f64, f64, f64, f64, f64, f64);

/// `_region_mask` for one point (float64, numpy's separate mul/add).
pub fn in_region(u: f64, v: f64, r: &Region) -> bool {
    let (p1x, p1y, p2x, p2y, a) = (r.0, r.1, r.2, r.3, r.4);
    if a == 0.0 {
        let (x0, x1, y0, y1) = (p1x.min(p2x), p1x.max(p2x), p1y.min(p2y), p1y.max(p2y));
        return u >= x0 && u <= x1 && v >= y0 && v <= y1;
    }
    let (cx, cy) = ((p1x + p2x) / 2.0, (p1y + p2y) / 2.0);
    let (dx, dy) = (p2x - p1x, p2y - p1y);
    let rad = a * (std::f64::consts::PI / 180.0);
    let (ca, sa) = (rad.cos(), rad.sin());
    let hw = (dx * ca + dy * sa).abs() / 2.0;
    let hh = (-dx * sa + dy * ca).abs() / 2.0;
    let lx = (u - cx) * ca + (v - cy) * sa;
    let ly = -(u - cx) * sa + (v - cy) * ca;
    lx.abs() <= hw && ly.abs() <= hh
}

#[allow(clippy::too_many_arguments)]
pub fn generate_xray_plan_regions(
    points: &[f64],
    z_bottom: f64,
    z_top: f64,
    regions: &[Region],
    cell: f64,
    n_layers: usize,
    padding: f64,
    clip: f64,
    transparent: bool,
    dark: bool,
    threads: usize,
) -> Result<Render, String> {
    if regions.is_empty() {
        return Err("generate_xray_plan_regions requires at least one region".into());
    }
    let (mut u, mut v, mut w, mut lo, mut hi) = (vec![], vec![], vec![], vec![], vec![]);
    for p in points.chunks_exact(3) {
        let (x, y, z) = (p[0], p[1], p[2]);
        let (mut a, mut b) = (z_bottom, z_top);
        for r in regions {
            if in_region(x, y, r) {
                a = r.5;
                b = r.6;
            }
        }
        if z >= a && z <= b {
            u.push(x as f32);
            v.push(y as f32);
            w.push(z as f32);
            lo.push(a as f32);
            hi.push(b as f32);
        }
    }
    if u.is_empty() {
        return Err(format!(
            "No points found across the plan's slab or any region (z_bottom={z_bottom:.3}, z_top={z_top:.3})."
        ));
    }
    let g = compute_grid_bounds(&u, &v, cell, clip, padding)?;
    let mut acc = engine::Xray::new(g.n_cols, g.n_rows, n_layers, threads).map_err(|e| e.to_string())?;
    acc.add_chunk_ranges(&u, &v, &w, &lo, &hi, g.u_min, g.v_min, g.cell).map_err(|e| e.to_string())?;
    let a = acc.finish().map_err(|e| e.to_string())?;
    Ok(Render { img: tonemap_xray(&a, g.n_rows, g.n_cols, transparent, dark), grid: g })
}

// ── Section cut overlay (`overlay_section_cut`) ─────────────────────────

/// Paint `point_size`-wide ink marks where points lie within
/// `cut_half_width` of the plane (`_paint_cut_pixels`).
#[allow(clippy::too_many_arguments)]
pub fn overlay_section_cut(
    img: &mut Img,
    points: &[f64],
    origin: &[f64; 3],
    u_hat: &[f64; 3],
    v_hat: &[f64; 3],
    n_hat: &[f64; 3],
    u_min: f64,
    v_min: f64,
    cell: f64,
    cut_half_width: f64,
    point_size: usize,
    dark: bool,
) {
    let f = project_filter(points, None, origin, u_hat, v_hat, n_hat, -cut_half_width, cut_half_width, None, None);
    if f.u.is_empty() {
        return;
    }
    let (n_cols, n_rows) = (img.w, img.h);
    let (um, vm, cs) = (u_min as f32, v_min as f32, cell as f32);
    let mut hit = vec![false; n_cols * n_rows];
    for i in 0..f.u.len() {
        let c = engine::np_f32_to_i32((f.u[i] - um) / cs).clamp(0, n_cols as i32 - 1) as usize;
        let r = engine::np_f32_to_i32((f.v[i] - vm) / cs).clamp(0, n_rows as i32 - 1) as usize;
        hit[(n_rows - 1 - r) * n_cols + c] = true;
    }
    paint_cut_pixels(img, &hit, point_size, dark);
}

/// `_paint_cut_pixels`: `hit` = row-flipped image pixels to mark.
pub fn paint_cut_pixels(img: &mut Img, hit: &[bool], point_size: usize, dark: bool) {
    let (n_cols, n_rows) = (img.w, img.h);
    let ink = if dark { 255u8 } else { 0u8 };
    let mark: Vec<u8> = match img.mode {
        "L" => vec![ink],
        "LA" => vec![ink, 255],
        "RGB" => vec![ink; 3],
        _ => vec![ink, ink, ink, 255],
    };
    let ch = mark.len();
    let half = (point_size / 2) as i64;
    for (idx, _) in hit.iter().enumerate().filter(|(_, h)| **h) {
        let (r0, c0) = ((idx / n_cols) as i64, (idx % n_cols) as i64);
        for dr in -half..=half {
            for dc in -half..=half {
                let r = (r0 + dr).clamp(0, n_rows as i64 - 1) as usize;
                let c = (c0 + dc).clamp(0, n_cols as i64 - 1) as usize;
                img.data[(r * n_cols + c) * ch..(r * n_cols + c + 1) * ch].copy_from_slice(&mark);
            }
        }
    }
}


// ── Streaming renders (`generate_xray_streaming` / `_surface_streaming`) ──

/// numpy `float64 -> int32` cast (x86): NaN / out of range -> i32::MIN.
fn np_f64_to_i32(x: f64) -> i32 {
    if x.is_nan() || x >= 2_147_483_648.0 || x < -2_147_483_648.0 { i32::MIN } else { x as i32 }
}

/// A source of streaming units: `pass(colors, f)` must call
/// `f(unit_index, cloud_id, xyz, rgb)` once per unit, in order, every time.
pub trait Feed {
    fn n_units(&self) -> usize;
    fn pass(&self, colors: bool, f: &mut dyn FnMut(usize, usize, &[f64], Option<&[u8]>) -> Result<(), String>) -> Result<(), String>;
}

/// Python dict with insertion order: bin -> count.
#[derive(Default)]
pub struct Hist {
    order: Vec<i64>,
    counts: std::collections::HashMap<i64, u64>,
}

impl Hist {
    /// `_update_axis_hist`: np.unique(floor(x / bin)) per call, new keys
    /// appended in sorted order.
    fn update(&mut self, x: &[f64], bin: f64) {
        let mut idx: Vec<i64> = x.iter().map(|v| {
            let f = (v / bin).floor();
            if f.is_nan() || f >= 9.2e18 || f < -9.2e18 { i64::MIN } else { f as i64 }
        }).collect();
        idx.sort_unstable();
        let mut i = 0;
        while i < idx.len() {
            let k = idx[i];
            let mut j = i;
            while j < idx.len() && idx[j] == k {
                j += 1;
            }
            let e = self.counts.entry(k).or_insert_with(|| {
                self.order.push(k);
                0
            });
            *e += (j - i) as u64;
            i = j;
        }
    }
    fn get(&self, k: i64) -> u64 {
        self.counts.get(&k).copied().unwrap_or(0)
    }
}

fn connected_range_from_hist(h: &Hist, bin: f64, total: u64) -> (f64, f64) {
    if h.order.is_empty() {
        return (0.0, 0.0);
    }
    let lo_bin = *h.order.iter().min().unwrap();
    let hi_bin = *h.order.iter().max().unwrap();
    if hi_bin == lo_bin {
        let lo = lo_bin as f64 * bin;
        return (lo, lo + bin);
    }
    let thresh = 4.0f64.max(total as f64 * TRIM_MIN_FRAC);
    let mut start = h.order[0];
    for &k in &h.order {
        if h.get(k) > h.get(start) {
            start = k;
        }
    }
    let (mut top, mut gap) = (start, 0);
    for b in start + 1..=hi_bin {
        if h.get(b) as f64 >= thresh {
            top = b;
            gap = 0;
        } else {
            gap += 1;
            if gap > TRIM_MAX_GAP_BINS {
                break;
            }
        }
    }
    let (mut bottom, mut gap) = (start, 0);
    let mut b = start - 1;
    while b >= lo_bin {
        if h.get(b) as f64 >= thresh {
            bottom = b;
            gap = 0;
        } else {
            gap += 1;
            if gap > TRIM_MAX_GAP_BINS {
                break;
            }
        }
        b -= 1;
    }
    (bottom as f64 * bin, (top + 1) as f64 * bin)
}

fn percentile_from_hist(h: &Hist, bin: f64, total: u64, pct: f64) -> f64 {
    if h.order.is_empty() || total == 0 {
        return 0.0;
    }
    let target = pct / 100.0 * total as f64;
    let mut keys = h.order.clone();
    keys.sort_unstable();
    let mut cum = 0u64;
    for &b in &keys {
        cum += h.get(b);
        if cum as f64 >= target {
            return b as f64 * bin;
        }
    }
    (*keys.last().unwrap() + 1) as f64 * bin
}

/// Pass-1 statistics (exact sparse histograms + extents) of one job.
pub struct Pass1 {
    uh: Hist,
    vh: Hist,
    ex: [f64; 4],
    total: u64,
}

impl Pass1 {
    fn new() -> Self {
        Pass1 { uh: Hist::default(), vh: Hist::default(), ex: [f64::NAN; 4], total: 0 }
    }
    fn add(&mut self, us: &[f64], vs: &[f64]) {
        if us.is_empty() {
            return;
        }
        self.uh.update(us, TRIM_BIN_M);
        self.vh.update(vs, TRIM_BIN_M);
        let mm = |x: &[f64]| x.iter().fold((f64::INFINITY, f64::NEG_INFINITY), |(a, b), &v| (a.min(v), b.max(v)));
        let ((a, b), (c, d)) = (mm(us), mm(vs));
        self.ex = if self.total == 0 { [a, b, c, d] } else { [self.ex[0].min(a), self.ex[1].max(b), self.ex[2].min(c), self.ex[3].max(d)] };
        self.total += us.len() as u64;
    }
}

/// Plane coords of one unit (whole-unit BLAS order: 1-row = `single`).
fn project_unit(pts: &[f64], o: &[f64; 3], u_hat: &[f64; 3], v_hat: &[f64; 3], n_hat: &[f64; 3]) -> (Vec<f64>, Vec<f64>, Vec<f64>) {
    let (ou, ov, ow) = (dot3(o, u_hat), dot3(o, v_hat), dot3(o, n_hat));
    let single = pts.len() == 3;
    let mut u = Vec::with_capacity(pts.len() / 3);
    let mut v = Vec::with_capacity(pts.len() / 3);
    let mut w = Vec::with_capacity(pts.len() / 3);
    for p in pts.chunks_exact(3) {
        u.push(gemv_row(p, u_hat, single) - ou);
        v.push(gemv_row(p, v_hat, single) - ov);
        w.push(gemv_row(p, n_hat, single) - ow);
    }
    (u, v, w)
}

/// `_stream_point_masks` for one point: (in slab, w_lo, w_hi).
fn slab_test(u: f64, v: f64, w: f64, w_min: f64, w_max: f64, regions: Option<&[Region]>) -> (bool, f64, f64) {
    let (mut a, mut b) = (w_min, w_max);
    if let Some(rs) = regions.filter(|r| !r.is_empty()) {
        for r in rs {
            if in_region(u, v, r) {
                a = r.5;
                b = r.6;
            }
        }
    }
    (w >= a && w <= b, a, b)
}

fn grid_from_hist(p: &Pass1, cell: f64, clip: f64, padding: f64) -> Result<Grid, String> {
    let (u0, u1, v0, v1) = if clip > 0.0 && p.total > 100 {
        let (cu0, cu1) = connected_range_from_hist(&p.uh, TRIM_BIN_M, p.total);
        let (cv0, cv1) = connected_range_from_hist(&p.vh, TRIM_BIN_M, p.total);
        (
            percentile_from_hist(&p.uh, TRIM_BIN_M, p.total, clip * 100.0).min(cu0),
            percentile_from_hist(&p.uh, TRIM_BIN_M, p.total, (1.0 - clip) * 100.0).max(cu1),
            percentile_from_hist(&p.vh, TRIM_BIN_M, p.total, clip * 100.0).min(cv0),
            percentile_from_hist(&p.vh, TRIM_BIN_M, p.total, (1.0 - clip) * 100.0).max(cv1),
        )
    } else {
        (p.ex[0], p.ex[1], p.ex[2], p.ex[3])
    };
    finalize_grid_bounds(u0, u1, v0, v1, cell, padding)
}

/// Where a cut is taken: within `half` of the plane (sections, `plan` =
/// None), or of a plan's cut height at that point.
#[derive(Clone, Debug)]
pub struct CutSpec {
    pub half: f64,
    pub plan: Option<PlanCut>,
}

/// A plan's cut heights: its own, and each region's (None = the plan's, if
/// it lies within the region's Z range). The last region containing a
/// point wins, like the slab itself.
#[derive(Clone, Debug, Default)]
pub struct PlanCut {
    pub z: Option<f64>,
    pub regions: Vec<(Region, Option<f64>)>,
}

impl PlanCut {
    pub fn height_at(&self, u: f64, v: f64) -> Option<f64> {
        let mut h = self.z;
        for (r, z) in &self.regions {
            if in_region(u, v, r) {
                h = z.or(self.z.filter(|pz| r.5 <= *pz && *pz <= r.6));
            }
        }
        h
    }

    pub fn is_empty(&self) -> bool {
        self.z.is_none() && self.regions.iter().all(|r| r.1.is_none())
    }
}

impl CutSpec {
    /// Is the point (plane coordinates) in the cut band?
    pub fn hits(&self, u: f64, v: f64, w: f64) -> bool {
        let c = match &self.plan {
            None => 0.0,
            Some(p) => match p.height_at(u, v) {
                Some(z) => z,
                None => return false,
            },
        };
        let d = w - c;
        d >= -self.half && d <= self.half
    }
}

/// Mark this unit's cut-band pixels (`_accumulate_cut_pixels`, float64).
pub fn mark_cut(hit: &mut [bool], u: &[f64], v: &[f64], w: &[f64], cut: &CutSpec, g: &Grid) {
    for k in 0..u.len() {
        if cut.hits(u[k], v[k], w[k]) {
            let c = np_f64_to_i32((u[k] - g.u_min) / g.cell).clamp(0, g.n_cols as i32 - 1) as usize;
            let r = np_f64_to_i32((v[k] - g.v_min) / g.cell).clamp(0, g.n_rows as i32 - 1) as usize;
            hit[(g.n_rows - 1 - r) * g.n_cols + c] = true;
        }
    }
}

/// A plan's cut on an in-memory render: the same per-point rule as the
/// streaming path, so both give the same pixels.
pub fn overlay_plan_cut(img: &mut Img, points: &[f64], cut: &CutSpec, g: &Grid, point_size: usize, dark: bool) {
    let mut hit = vec![false; g.n_cols * g.n_rows];
    for p in points.chunks_exact(3) {
        mark_cut(&mut hit, &p[0..1], &p[1..2], &p[2..3], cut, g);
    }
    paint_cut_pixels(img, &hit, point_size, dark);
}

pub struct StreamRender {
    pub render: Render,
    pub cut: Option<Vec<bool>>,
}

/// The plane + slab of a streaming job.
#[derive(Clone)]
pub struct Plane {
    pub o: [f64; 3],
    pub u: [f64; 3],
    pub v: [f64; 3],
    pub n: [f64; 3],
    pub w_min: f64,
    pub w_max: f64,
}

/// One streaming render as a state machine, so several jobs over the same
/// clouds can share each read of the file (`run_stream_jobs`): pass 1 per
/// unit, then `plan_pass2` + `alloc_pass2`, pass 2 per unit, `finish`. Every job sees the
/// units in the same order as when it runs alone, so its output is the same.
pub enum StreamJob {
    Xray {
        pl: Plane,
        cell: f64,
        n_layers: usize,
        padding: f64,
        regions: Option<Vec<Region>>,
        cut_spec: Option<CutSpec>,
        transparent: bool,
        dark: bool,
        p1: Pass1,
        g: Option<Grid>,
        acc: Option<engine::Xray>,
        cut: Option<Vec<bool>>,
    },
    Surface {
        pl: Plane,
        cell: f64,
        point_size: usize,
        padding: f64,
        auto_cell: bool,
        overrides: Vec<(u16, usize)>,
        cut_spec: Option<CutSpec>,
        transparent: bool,
        dark: bool,
        p1: Pass1,
        g: Option<Grid>,
        pd: Vec<f32>,
        pc: Vec<u8>,
        cur: Option<(usize, engine::Depth)>,
        seen: Vec<usize>,
        cut: Option<Vec<bool>>,
    },
}

impl StreamJob {
    #[allow(clippy::too_many_arguments)]
    pub fn xray(pl: Plane, cell: f64, n_layers: usize, padding: f64, regions: Option<Vec<Region>>, cut_spec: Option<CutSpec>, transparent: bool, dark: bool) -> Self {
        let regions = regions.filter(|r| !r.is_empty());
        StreamJob::Xray { pl, cell, n_layers, padding, regions, cut_spec, transparent, dark, p1: Pass1::new(), g: None, acc: None, cut: None }
    }

    #[allow(clippy::too_many_arguments)]
    pub fn surface(pl: Plane, cell: f64, point_size: usize, padding: f64, auto_cell: bool, overrides: Vec<(u16, usize)>, cut_spec: Option<CutSpec>, transparent: bool, dark: bool) -> Self {
        StreamJob::Surface { pl, cell, point_size, padding, auto_cell, overrides, cut_spec, transparent, dark, p1: Pass1::new(), g: None, pd: vec![], pc: vec![], cur: None, seen: vec![], cut: None }
    }

    fn plane(&self) -> &Plane {
        match self { StreamJob::Xray { pl, .. } | StreamJob::Surface { pl, .. } => pl }
    }

    pub fn needs_colours(&self) -> bool {
        matches!(self, StreamJob::Surface { .. })
    }

    pub fn pass1_unit(&mut self, pts: &[f64]) {
        let pl = self.plane().clone();
        let (u, v, w) = project_unit(pts, &pl.o, &pl.u, &pl.v, &pl.n);
        let (regions, p1) = match self {
            StreamJob::Xray { regions, p1, .. } => (regions.as_deref(), p1),
            StreamJob::Surface { p1, .. } => (None, p1),
        };
        let (mut us, mut vs) = (Vec::new(), Vec::new());
        for k in 0..u.len() {
            if slab_test(u[k], v[k], w[k], pl.w_min, pl.w_max, regions).0 {
                us.push(u[k]);
                vs.push(v[k]);
            }
        }
        p1.add(&us, &vs);
    }

    fn no_points(pl: &Plane) -> String {
        format!("No points found in slab (w_min={:.3}, w_max={:.3}). Check slab_depth and section placement.", pl.w_min, pl.w_max)
    }

    /// Grid from pass 1 (+ surface auto cell); allocates pass-2 state.
    /// After pass 1: the job's grid (cheap). Its pass-2 memory comes later,
    /// with `alloc_pass2`, only when its batch is read.
    pub fn plan_pass2(&mut self) -> Result<(), String> {
        match self {
            StreamJob::Xray { pl, cell, padding, p1, g, .. } => {
                if p1.total == 0 {
                    return Err(Self::no_points(pl));
                }
                let gg = grid_from_hist(p1, *cell, 0.001, *padding)?;
                *p1 = Pass1::new();
                *g = Some(gg);
            }
            StreamJob::Surface { pl, cell, padding, auto_cell, p1, g, .. } => {
                if p1.total == 0 {
                    return Err(Self::no_points(pl));
                }
                let c = if *auto_cell {
                    let (n, du, dv) = (p1.total, p1.ex[1] - p1.ex[0], p1.ex[3] - p1.ex[2]);
                    let area = du * dv;
                    if n < 2 || area <= 0.0 { *cell } else { (2.0 * area / n as f64).sqrt().max(*cell).min(0.10) }
                } else {
                    *cell
                };
                let gg = grid_from_hist(p1, c, 0.001, *padding)?;
                *p1 = Pass1::new();
                *g = Some(gg);
            }
        }
        Ok(())
    }

    /// The pass-2 accumulators for the planned grid.
    pub fn alloc_pass2(&mut self) -> Result<(), String> {
        match self {
            StreamJob::Xray { n_layers, cut_spec, g, acc, cut, .. } => {
                let gg = g.as_ref().ok_or("pass 2 not planned")?;
                *acc = Some(engine::Xray::new(gg.n_cols, gg.n_rows, *n_layers, 0).map_err(|e| e.to_string())?);
                *cut = cut_spec.as_ref().map(|_| vec![false; gg.n_cols * gg.n_rows]);
            }
            StreamJob::Surface { cut_spec, g, pd, pc, cut, .. } => {
                let n_pix = g.as_ref().map(|gg| gg.n_rows * gg.n_cols).ok_or("pass 2 not planned")?;
                *pd = vec![f32::NEG_INFINITY; n_pix];
                *pc = vec![0u8; n_pix * 3];
                *cut = cut_spec.as_ref().map(|_| vec![false; n_pix]);
            }
        }
        Ok(())
    }

    /// Bytes pass 2 will hold for this job (decides how many share a read).
    pub fn pass2_bytes(&self) -> u64 {
        let g = match self { StreamJob::Xray { g, .. } | StreamJob::Surface { g, .. } => g.as_ref() };
        let Some(g) = g else { return 0 };
        let n_pix = (g.n_rows * g.n_cols) as u64;
        match self {
            StreamJob::Xray { n_layers, .. } => n_pix * (n_layers.div_ceil(64) as u64 * 8 + 4 + 2),
            StreamJob::Surface { .. } => n_pix * (7 + 16 + 7 + 4),
        }
    }

    fn surface_flush(cur: &mut Option<(usize, engine::Depth)>, pd: &mut [f32], pc: &mut [u8], g: &Grid, point_size: usize, overrides: &[(u16, usize)]) -> Result<(), String> {
        let grouped = point_size == 1 && !overrides.is_empty();
        if let Some((gid, mut acc)) = cur.take() {
            let (d, c) = acc.finish().map_err(|e| e.to_string())?;
            let size = if grouped {
                overrides.iter().find(|(id, _)| *id as usize == gid).map(|(_, s)| *s).unwrap_or(DEFAULT_SURFACE_POINT_SIZE)
            } else if point_size == 1 {
                DEFAULT_SURFACE_POINT_SIZE
            } else {
                point_size
            };
            let (d, c) = dilate(d, c, g, size, 0)?;
            for k in 0..d.len() {
                if d[k] > pd[k] {
                    pd[k] = d[k];
                    pc[k * 3..k * 3 + 3].copy_from_slice(&c[k * 3..k * 3 + 3]);
                }
            }
        }
        Ok(())
    }

    pub fn pass2_unit(&mut self, cid: usize, pts: &[f64], rgb: Option<&[u8]>) -> Result<(), String> {
        match self {
            StreamJob::Xray { pl, regions, cut_spec, g, acc, cut, .. } => {
                let g = g.as_ref().unwrap();
                let (u, v, w) = project_unit(pts, &pl.o, &pl.u, &pl.v, &pl.n);
                let use_regions = regions.is_some();
                let (mut us, mut vs, mut ws, mut lo, mut hi) = (vec![], vec![], vec![], vec![], vec![]);
                for k in 0..u.len() {
                    let (ok, a, b) = slab_test(u[k], v[k], w[k], pl.w_min, pl.w_max, regions.as_deref());
                    if ok {
                        us.push(u[k] as f32);
                        vs.push(v[k] as f32);
                        ws.push(w[k] as f32);
                        if use_regions {
                            lo.push(a as f32);
                            hi.push(b as f32);
                        }
                    }
                }
                if let (Some(hit), Some(cs)) = (cut.as_mut(), cut_spec.as_ref()) {
                    mark_cut(hit, &u, &v, &w, cs, g);
                }
                let acc = acc.as_ref().unwrap();
                let depth_range = pl.w_max - pl.w_min;
                if use_regions {
                    acc.add_chunk_ranges(&us, &vs, &ws, &lo, &hi, g.u_min, g.v_min, g.cell).map_err(|e| e.to_string())
                } else {
                    acc.add_chunk(&us, &vs, if depth_range >= 1e-9 { Some(&ws) } else { None }, g.u_min, g.v_min, g.cell, pl.w_min, depth_range)
                        .map_err(|e| e.to_string())
                }
            }
            StreamJob::Surface { pl, point_size, overrides, cut_spec, g, pd, pc, cur, seen, cut, .. } => {
                let g = g.as_ref().unwrap();
                let grouped = *point_size == 1 && !overrides.is_empty();
                let gid = if grouped { cid } else { 0 };
                if cur.as_ref().map(|c| c.0) != Some(gid) {
                    Self::surface_flush(cur, pd, pc, g, *point_size, overrides)?;
                    if seen.contains(&gid) {
                        return Err(format!("generate_surface_streaming requires unit_cloud_id grouped contiguously per cloud (see cli._stream_units_by_cloud) -- a non-contiguous group id {gid} reappeared after being flushed"));
                    }
                    seen.push(gid);
                    *cur = Some((gid, engine::Depth::new(g.n_cols, g.n_rows, 0).map_err(|e| e.to_string())?));
                }
                let (u, v, w) = project_unit(pts, &pl.o, &pl.u, &pl.v, &pl.n);
                if let (Some(hit), Some(cs)) = (cut.as_mut(), cut_spec.as_ref()) {
                    mark_cut(hit, &u, &v, &w, cs, g);
                }
                let (mut us, mut vs, mut ws, mut cs) = (vec![], vec![], vec![], rgb.map(|_| Vec::new()));
                for k in 0..u.len() {
                    if w[k] >= pl.w_min && w[k] <= pl.w_max {
                        us.push(u[k] as f32);
                        vs.push(v[k] as f32);
                        ws.push(w[k] as f32);
                        if let (Some(dst), Some(src)) = (cs.as_mut(), rgb) {
                            dst.extend_from_slice(&src[k * 3..k * 3 + 3]);
                        }
                    }
                }
                if !us.is_empty() {
                    cur.as_mut().unwrap().1.add_chunk(&us, &vs, &ws, cs.as_deref(), g.u_min, g.v_min, g.cell).map_err(|e| e.to_string())?;
                }
                Ok(())
            }
        }
    }

    pub fn finish(self) -> Result<StreamRender, String> {
        match self {
            StreamJob::Xray { transparent, dark, g, acc, cut, .. } => {
                let g = g.unwrap();
                let a = acc.unwrap().finish().map_err(|e| e.to_string())?;
                let img = tonemap_xray(&a, g.n_rows, g.n_cols, transparent, dark);
                Ok(StreamRender { render: Render { img, grid: g }, cut })
            }
            StreamJob::Surface { point_size, overrides, transparent, dark, g, mut pd, mut pc, mut cur, cut, .. } => {
                let g = g.unwrap();
                Self::surface_flush(&mut cur, &mut pd, &mut pc, &g, point_size, &overrides)?;
                let img = compose_surface(&pd, &pc, g.n_rows, g.n_cols, transparent, dark);
                Ok(StreamRender { render: Render { img, grid: g }, cut })
            }
        }
    }
}

/// Run several streaming jobs over the SAME feed: pass 1 for all of them in
/// one read, then pass 2 in batches whose combined pass-2 memory fits
/// `budget` bytes (each batch = one more read). A batch's memory exists only
/// while it is read, and each finished image goes to `done(index, result)`
/// at once (it saves it), so memory never holds every element of a big
/// project at the same time. Returns `done`'s values in job order;
/// `progress(done, total)` covers the whole group.
pub fn run_stream_jobs<T>(
    feed: &dyn Feed,
    jobs: Vec<StreamJob>,
    budget: u64,
    progress: &mut dyn FnMut(usize, usize),
    done_job: &mut dyn FnMut(usize, Result<StreamRender, String>) -> T,
) -> Vec<T> {
    let n_units = feed.n_units();
    let mut out: Vec<Option<T>> = (0..jobs.len()).map(|_| None).collect();
    if n_units == 0 {
        return (0..jobs.len()).map(|k| done_job(k, Err("No cloud units to render.".to_string()))).collect();
    }
    let mut jobs: Vec<Option<StreamJob>> = jobs.into_iter().map(Some).collect();
    // estimated read count for the progress bar: pass 1 + (guess) one pass 2
    let mut total = 2 * n_units;
    let mut done = 0usize;
    let r = feed.pass(false, &mut |_i, _cid, pts, _rgb| {
        progress(done, total);
        done += 1;
        for j in jobs.iter_mut().flatten() {
            j.pass1_unit(pts);
        }
        Ok(())
    });
    if let Err(e) = r {
        return (0..jobs.len()).map(|k| done_job(k, Err(e.clone()))).collect();
    }
    for (k, slot) in jobs.iter_mut().enumerate() {
        if let Some(j) = slot.as_mut() {
            if let Err(e) = j.plan_pass2() {
                out[k] = Some(done_job(k, Err(e)));
                *slot = None;
            }
        }
    }
    // batches, in job order
    let mut batches: Vec<Vec<usize>> = Vec::new();
    let mut cur: Vec<usize> = Vec::new();
    let mut used = 0u64;
    for (k, j) in jobs.iter().enumerate() {
        let Some(j) = j else { continue };
        let b = j.pass2_bytes();
        if !cur.is_empty() && used + b > budget {
            batches.push(std::mem::take(&mut cur));
            used = 0;
        }
        cur.push(k);
        used += b;
    }
    if !cur.is_empty() {
        batches.push(cur);
    }
    total = n_units * (1 + batches.len().max(1));
    let n_batches = batches.len();
    for (bi, batch) in batches.into_iter().enumerate() {
        let mut failed: Vec<(usize, String)> = Vec::new();
        for &k in &batch {
            if let Some(Err(e)) = jobs[k].as_mut().map(StreamJob::alloc_pass2) {
                failed.push((k, e));
            }
        }
        let colours = batch.iter().any(|&k| jobs[k].as_ref().is_some_and(|j| j.needs_colours()));
        let r = feed.pass(colours, &mut |_i, cid, pts, rgb| {
            progress(done, total);
            done += 1;
            for &k in &batch {
                if failed.iter().any(|(f, _)| *f == k) {
                    continue;
                }
                if let Some(j) = jobs[k].as_mut() {
                    if let Err(e) = j.pass2_unit(cid, pts, rgb) {
                        failed.push((k, e));
                    }
                }
            }
            Ok(())
        });
        if bi + 1 == n_batches {
            progress(total, total); // printed before the last images, as always
        }
        for &k in &batch {
            let j = jobs[k].take().unwrap();
            let res = match (&r, failed.iter().find(|(f, _)| *f == k)) {
                (Err(e), _) => Err(e.clone()),
                (_, Some((_, e))) => Err(e.clone()),
                _ => j.finish(),
            };
            out[k] = Some(done_job(k, res));
        }
    }
    if n_batches == 0 {
        progress(total, total);
    }
    out.into_iter().enumerate().map(|(k, o)| o.unwrap_or_else(|| done_job(k, Err("not rendered".into())))).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    struct Mem(Vec<Vec<f64>>);
    impl Feed for Mem {
        fn n_units(&self) -> usize {
            self.0.len()
        }
        fn pass(&self, _colors: bool, f: &mut dyn FnMut(usize, usize, &[f64], Option<&[u8]>) -> Result<(), String>) -> Result<(), String> {
            self.0.iter().enumerate().try_for_each(|(i, u)| f(i, 0, u, None))
        }
    }

    /// A 4 x 4 m grid of points every 2 cm in Z from 0 to 3 m, denser
    /// towards +X so not every pixel is full ink.
    fn cloud() -> Vec<f64> {
        let mut p = Vec::new();
        for i in 0..40 {
            for j in 0..40 {
                let step = 1 + (40 - i) / 4;
                for k in (0..150).step_by(step) {
                    p.extend([i as f64 * 0.1, j as f64 * 0.1, k as f64 * 0.02]);
                }
            }
        }
        p
    }

    #[test]
    fn plan_cut_heights_follow_regions() {
        let r: Region = (1.0, 1.0, 2.0, 2.0, 0.0, 0.0, 3.0);
        let pc = PlanCut { z: Some(1.0), regions: vec![(r, Some(2.0)), ((5.0, 5.0, 6.0, 6.0, 0.0, 0.0, 3.0), None)] };
        assert_eq!(pc.height_at(0.5, 0.5), Some(1.0));
        assert_eq!(pc.height_at(1.5, 1.5), Some(2.0));
        assert_eq!(pc.height_at(5.5, 5.5), Some(1.0), "a region without its own cut uses the plan's");
        let high = PlanCut { z: Some(1.0), regions: vec![((1.0, 1.0, 2.0, 2.0, 0.0, 2.5, 5.5), None)] };
        assert_eq!(high.height_at(1.5, 1.5), None, "a split-level region never inherits a cut below its floor");
        let only_region = PlanCut { z: None, regions: vec![(r, Some(2.0))] };
        assert_eq!(only_region.height_at(0.5, 0.5), None);
        let cs = CutSpec { half: 0.05, plan: Some(pc) };
        assert!(cs.hits(0.5, 0.5, 1.04) && !cs.hits(0.5, 0.5, 1.06) && cs.hits(1.5, 1.5, 1.96));
    }

    #[test]
    fn streaming_and_in_memory_plans_cut_the_same_pixels() {
        let pts = cloud();
        let regions: Vec<Region> = vec![(1.0, 1.0, 2.5, 3.0, 15.0, 0.5, 2.5)];
        let cut = CutSpec { half: 0.05, plan: Some(PlanCut { z: Some(1.2), regions: vec![(regions[0], Some(2.0))] }) };
        let mem = generate_xray_plan_regions(&pts, 0.0, 3.0, &regions, 0.05, 16, 0.0, 0.001, false, false, 1).unwrap();
        let mut img = mem.img.clone();
        overlay_plan_cut(&mut img, &pts, &cut, &mem.grid, 1, false);
        assert_ne!(img.data, mem.img.data, "the cut must show");

        let pl = Plane { o: [0.0; 3], u: [1.0, 0.0, 0.0], v: [0.0, 1.0, 0.0], n: [0.0, 0.0, 1.0], w_min: 0.0, w_max: 3.0 };
        let units: Vec<Vec<f64>> = pts.chunks(3 * 7919).map(|c| c.to_vec()).collect();
        let job = StreamJob::xray(pl, 0.05, 16, 0.0, Some(regions), Some(cut.clone()), false, false);
        let r = run_stream_jobs(&Mem(units), vec![job], u64::MAX, &mut |_, _| {}, &mut |_, r| r).pop().unwrap().unwrap();
        // the streaming grid comes from histograms, so its frame can differ
        // slightly: compare the marks on the same frame
        let g = r.render.grid;
        let blank = || Img { w: g.n_cols, h: g.n_rows, mode: "L", data: vec![255; g.n_cols * g.n_rows] };
        let (mut a, mut b) = (blank(), blank());
        paint_cut_pixels(&mut a, r.cut.as_ref().unwrap(), 1, false);
        overlay_plan_cut(&mut b, &pts, &cut, &g, 1, false);
        let marks = a.data.iter().filter(|v| **v == 0).count();
        assert!(marks > 100, "{marks}");
        assert_eq!(a.data, b.data);
    }
}
