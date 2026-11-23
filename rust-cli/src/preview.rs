//! The GUI's top and side X-ray preview, streamed from disk: two passes over
//! every cloud, never holding more than one chunk of points. (Port of
//! `projection.render_top_and_side_streaming`; also chunks LAS/LAZ files,
//! which Python read whole.)

use crate::cadimage::Img;
use crate::project::Transform;
use crate::render::{chunk_pts, compute_grid_bounds, Grid};
use crate::run::{apply_transform, is_e57, stream_chunk_pts};
use c2s_core::engine::Xray;
use std::path::{Path, PathBuf};

const CELL: f64 = 0.02;
const LAYERS: usize = 64;
const CLIP: f64 = 0.001;
const RESERVOIR_CAP: usize = 3_000_000;
const LAS_CHUNK: u64 = 4_000_000;

/// (u_min, u_max, v_min, v_max) in metres.
pub type Bounds = [f64; 4];

/// The preview pair, in "light ink" form (white, density in alpha).
pub struct Preview {
    pub top: Img,
    pub top_bounds: Bounds,
    pub side: Img,
    pub side_bounds: Bounds,
}

pub enum Outcome {
    Ready(Preview),
    Cancelled,
}

/// One sampling unit: a whole LAS file, or one chunk of an E57 scan.
/// `n` = points in it (E57: at most; invalid points are dropped on reading).
fn unit_count(paths: &[PathBuf]) -> Result<usize, String> {
    let chunk = stream_chunk_pts();
    let mut n = 0;
    for p in paths {
        if is_e57(p) {
            let r = e57::E57Reader::from_file(p).map_err(|e| format!("{}: {e}", p.display()))?;
            n += r.pointclouds().iter().filter(|c| c.records > 0).map(|c| (c.records as usize).div_ceil(chunk)).sum::<usize>();
        } else {
            n += 1;
        }
    }
    Ok(n)
}

/// Calls `f(points, first_index_in_unit, unit_len, unit_done)`.
type Sink<'a> = dyn FnMut(&[f64], usize, usize, bool) -> Result<(), String> + 'a;

fn las_unit(path: &Path, t: &Transform, f: &mut Sink) -> Result<(), String> {
    let name = |e: las::Error| format!("{}: {e}", path.display());
    let mut reader = las::Reader::from_path(path).map_err(name)?;
    let n = reader.header().number_of_points() as usize;
    let mut first = 0;
    let mut xyz: Vec<f64> = Vec::new();
    loop {
        let pts = reader.read_points(LAS_CHUNK).map_err(name)?;
        if pts.is_empty() {
            break;
        }
        xyz.clear();
        for p in pts.points() {
            let p = p.map_err(name)?;
            xyz.extend_from_slice(&[p.x, p.y, p.z]);
        }
        apply_transform(&mut xyz, t);
        let len = xyz.len() / 3;
        f(&xyz, first, n, first + len >= n)?;
        first += len;
    }
    Ok(())
}

fn pass(paths: &[PathBuf], t: &Transform, f: &mut Sink) -> Result<(), String> {
    for p in paths {
        if is_e57(p) {
            crate::clouds::e57_scan_chunks(p, stream_chunk_pts(), &|| false, &mut |_, mut xyz, _| {
                apply_transform(&mut xyz, t);
                f(&xyz, 0, xyz.len() / 3, true)
            })
            .map_err(|e| if e == CANCEL { e } else { format!("{}: {e}", p.display()) })?;
        } else {
            las_unit(p, t, f)?;
        }
    }
    Ok(())
}

const CANCEL: &str = "\u{0}cancelled";

/// `numpy.linspace(0, n - 1, num).astype(int64)[k]`.
fn linspace_index(n: usize, num: usize, k: usize) -> usize {
    if num == 1 {
        return 0;
    }
    if k == num - 1 {
        return n - 1;
    }
    let step = (n - 1) as f64 / (num - 1) as f64;
    (k as f64 * step) as usize
}

/// Render the preview. `progress(done, total)` is called per unit and pass;
/// `cancelled` is polled per chunk of points.
pub fn render(
    paths: &[PathBuf],
    t: &Transform,
    progress: &mut dyn FnMut(usize, usize),
    cancelled: &dyn Fn() -> bool,
) -> Result<Outcome, String> {
    match render_inner(paths, t, progress, cancelled) {
        Ok(p) => Ok(Outcome::Ready(p)),
        Err(e) if e == CANCEL => Ok(Outcome::Cancelled),
        Err(e) => Err(e),
    }
}

fn render_inner(paths: &[PathBuf], t: &Transform, progress: &mut dyn FnMut(usize, usize), cancelled: &dyn Fn() -> bool) -> Result<Preview, String> {
    if paths.is_empty() {
        return Err("No files to render.".into());
    }
    let n_units = unit_count(paths)?.max(1);
    let cap = (RESERVOIR_CAP / n_units).max(1);
    let check = || if cancelled() { Err(CANCEL.to_string()) } else { Ok(()) };

    // pass 1: exact depth ranges + an evenly strided sample for the bounds
    let mut sample: [Vec<f32>; 3] = Default::default();
    let (mut lo, mut hi) = ([f64::INFINITY; 3], [f64::NEG_INFINITY; 3]);
    let (mut done, mut next) = (0usize, 0usize);
    progress(0, 2 * n_units);
    pass(paths, t, &mut |pts, first, n, last| {
        check()?;
        for p in pts.chunks_exact(3) {
            for k in 0..3 {
                lo[k] = lo[k].min(p[k]);
                hi[k] = hi[k].max(p[k]);
            }
        }
        let len = pts.len() / 3;
        let want = n.min(cap);
        while next < want {
            let i = if n <= cap { next } else { linspace_index(n, cap, next) };
            if i >= first + len {
                break;
            }
            for k in 0..3 {
                sample[k].push(pts[(i - first) * 3 + k] as f32);
            }
            next += 1;
        }
        if last {
            next = 0;
            done += 1;
            progress(done, 2 * n_units);
        }
        Ok(())
    })?;
    if sample[0].is_empty() {
        return Err("The point cloud contains no points.".into());
    }
    let top = compute_grid_bounds(&sample[0], &sample[1], CELL, CLIP, 0.0)?;
    let side = compute_grid_bounds(&sample[0], &sample[2], CELL, CLIP, 0.0)?;
    drop(sample);

    // pass 2: voxels of both views
    let acc = |g: &Grid| Xray::new(g.n_cols, g.n_rows, LAYERS, 0).map_err(|e| e.to_string());
    let (mut top_acc, mut side_acc) = (acc(&top)?, acc(&side)?);
    let (top_depth, side_depth) = (hi[2] - lo[2], hi[1] - lo[1]);
    let chunk = chunk_pts();
    done = 0;
    pass(paths, t, &mut |pts, _first, _n, last| {
        for c in pts.chunks(chunk * 3) {
            check()?;
            let axis = |k: usize| c.iter().skip(k).step_by(3).map(|&v| v as f32).collect::<Vec<f32>>();
            let (x, y, z) = (axis(0), axis(1), axis(2));
            let depth = |w: &[f32], d: f64| (d >= 1e-9).then(|| w.to_vec());
            let (zw, yw) = (depth(&z, top_depth), depth(&y, side_depth));
            top_acc.add_chunk(&x, &y, zw.as_deref(), top.u_min, top.v_min, top.cell, lo[2], top_depth).map_err(|e| e.to_string())?;
            side_acc.add_chunk(&x, &z, yw.as_deref(), side.u_min, side.v_min, side.cell, lo[1], side_depth).map_err(|e| e.to_string())?;
        }
        if last {
            done += 1;
            progress(n_units + done, 2 * n_units);
        }
        Ok(())
    })?;
    check()?;
    let image = |a: &mut Xray, g: &Grid| -> Result<Img, String> {
        let v = a.finish().map_err(|e| e.to_string())?;
        tonemap(&v, g)
    };
    let bounds = |g: &Grid| [g.u_min, g.u_max, g.v_min, g.v_max];
    Ok(Preview { top: image(&mut top_acc, &top)?, top_bounds: bounds(&top), side: image(&mut side_acc, &side)?, side_bounds: bounds(&side) })
}

/// Occupied layers per cell (row 0 = bottom) -> white ink, density in alpha.
fn tonemap(acc: &[f32], g: &Grid) -> Result<Img, String> {
    let max = acc.iter().copied().fold(0.0f32, f32::max);
    if max == 0.0 {
        return Err("No points found.".into());
    }
    let mut data = Vec::with_capacity(acc.len() * 2);
    for row in acc.chunks_exact(g.n_cols).rev() {
        for &a in row {
            let grey = (255.0 * (1.0 - (a / max).sqrt())) as u8;
            data.extend_from_slice(&[255, 255 - grey]);
        }
    }
    Ok(Img { w: g.n_cols, h: g.n_rows, mode: "LA", data })
}

/// Dark-on-white grey -> white ink with the density in alpha (exact). Other
/// images (already in that form) pass through.
pub fn light_ink(img: Img) -> Img {
    if img.mode != "L" {
        return img;
    }
    let data = img.data.iter().flat_map(|&v| [255, 255 - v]).collect();
    Img { w: img.w, h: img.h, mode: "LA", data }
}

/// The greys to show on screen: black on white, or white on dark grey.
pub fn tint(img: &Img, dark: bool) -> Vec<u8> {
    let paper: f32 = if dark { 30.0 } else { 255.0 };
    match img.mode {
        "LA" => img.data.chunks_exact(2).map(|p| {
            let ink = if dark { p[0] as f32 } else { 0.0 };
            (paper + (ink - paper) * (p[1] as f32 / 255.0)).round_ties_even() as u8
        }).collect(),
        _ => img.data.iter().step_by(img.ch()).copied().collect(),
    }
}

// ── frames ──────────────────────────────────────────────────────────────

pub type CloudBoxes = Vec<(PathBuf, Option<[f64; 4]>)>;

pub fn cloud_boxes(paths: &[PathBuf]) -> CloudBoxes {
    paths.iter().map(|p| (p.clone(), crate::run::cloud_bbox(p))).collect()
}

/// A message if one cloud is georeferenced (LV95) and another is local: their
/// merged bounds would contain the origin and hide the error.
pub fn frame_mismatch(boxes: &CloudBoxes) -> Option<String> {
    use crate::project::is_georeferenced;
    let known: Vec<(String, [f64; 4])> = boxes.iter().filter_map(|(p, b)| Some((crate::state::file_name(p), (*b)?))).collect();
    let centre = |b: &[f64; 4]| format!("({:.0}, {:.0})", (b[0] + b[2]) / 2.0, (b[1] + b[3]) / 2.0);
    let geo = known.iter().find(|(_, b)| is_georeferenced(Some(*b), crate::project::GEO_TOL_M))?;
    let local = known.iter().find(|(_, b)| !is_georeferenced(Some(*b), crate::project::GEO_TOL_M))?;
    Some(format!(
        "'{}' is georeferenced (LV95, around {}) but '{}' is not (around {}). Clouds in different coordinate systems can't be combined in one project",
        geo.0, centre(&geo.1), local.0, centre(&local.1)
    ))
}

/// Raw XY bounds of all clouds together.
pub fn merged(boxes: &CloudBoxes) -> Option<[f64; 4]> {
    boxes.iter().filter_map(|b| b.1).reduce(|a, b| [a[0].min(b[0]), a[1].min(b[1]), a[2].max(b[2]), a[3].max(b[3])])
}

/// Are the clouds georeferenced, judged on their merged bounds?
pub fn georeferenced(boxes: &CloudBoxes) -> bool {
    crate::project::is_georeferenced(merged(boxes), crate::project::GEO_TOL_M)
}
