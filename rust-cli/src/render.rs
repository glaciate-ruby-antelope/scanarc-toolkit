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
