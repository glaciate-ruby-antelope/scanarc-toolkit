//! `cloud2section run` (port of cli.py's `run` + `_process_vertical` /
//! `_process_plan`): render every (or `--only` the selected) facade,
//! section and plan into PNGs, write sections.json, optionally the macro.
//!
//! Same images (pixels), same sections.json bytes, same macro as Python
//! (`tests/test_rust_cli_run.py`, tag `last-python`), including the streaming render of an
//! all-E57 job too big for RAM. Not ported: the parallel worker processes
//! (`--jobs` is accepted; jobs run one after another, each using every core
//! through the engine's thread pool -- only the "Generating ... with N
//! parallel job(s)" header line differs from Python's `--jobs 0`).

use crate::cadimage::write_png;
use crate::clouds::{load_e57, load_las, Cloud};
use crate::commands::{generate_macro, CmdError};
use crate::project::{compute_drawing_numbers, is_georeferenced, load_project, resolve_world_transform, CloudDef, PlanDef, Project, SectionDef, Transform};
use crate::pyjson::dumps_indent2;
use crate::pyval::{py_fixed, py_float, py_float_repr, py_int, py_str, truthy};
use crate::render::{self, Region, Render};
use serde_json::{json, Map, Value as J};
use std::path::{Path, PathBuf};
use toml::Value;

const INF_DEPTH: f64 = 10_000.0;
const BYTES_PER_POINT_ESTIMATE: f64 = 27.0;
const STREAM_RAM_FRACTION: f64 = 0.8;
/// `cli._STREAM_E57_CHUNK_PTS` (records per streaming unit).
const STREAM_E57_CHUNK_PTS: usize = 20_000_000;

pub fn stream_chunk_pts() -> usize {
    std::env::var("C2S_STREAM_CHUNK_PTS").ok().and_then(|v| v.parse().ok()).unwrap_or(STREAM_E57_CHUNK_PTS)
}

/// `cli._stream_units_by_cloud` + `CloudUnitReader` for all-E57 jobs: one
/// unit per 20M-record chunk of every scan, read forward, twice.
struct E57Feed {
    clouds: Vec<PathBuf>,
    n_units: usize,
    transform: Transform,
}

impl E57Feed {
    fn new(clouds: &[CloudDef], transform: Transform) -> Self {
        let chunk = stream_chunk_pts();
        let n_units = clouds.iter().map(|c| {
            e57::E57Reader::from_file(&c.path).map(|r| r.pointclouds().iter().filter(|p| p.records > 0)
                .map(|p| (p.records as usize).div_ceil(chunk)).sum::<usize>()).unwrap_or(1)
        }).sum();
        Self { clouds: clouds.iter().map(|c| c.path.clone()).collect(), n_units, transform }
    }
}

impl render::Feed for E57Feed {
    fn n_units(&self) -> usize {
        self.n_units
    }
    fn pass(&self, colors: bool, f: &mut dyn FnMut(usize, usize, &[f64], Option<&[u8]>) -> Result<(), String>) -> Result<(), String> {
        let mut i = 0usize;
        let chunk = stream_chunk_pts();
        for (cid, p) in self.clouds.iter().enumerate() {
            crate::clouds::e57_scan_chunks(p, chunk, &|| colors, &mut |_si, mut xyz, rgb| {
                apply_transform(&mut xyz, &self.transform);
                f(i, cid, &xyz, rgb.as_deref())?;
                i += 1;
                Ok(())
            })?;
        }
        Ok(())
    }
}

/// `cli._e57_has_rgb` (header: a non-empty scan declaring colorRed).
fn e57_has_rgb(p: &Path) -> bool {
    e57::E57Reader::from_file(p).map(|r| r.pointclouds().iter().any(|pc| {
        pc.records > 0 && pc.prototype.iter().any(|r| r.name == e57::RecordName::ColorRed)
    })).unwrap_or(false)
}

/// `cli._stream_progress_echo`: print when the integer percentage changes.
fn progress_echo(name: &str) -> impl FnMut(usize, usize) + '_ {
    let mut last: i64 = -1;
    move |done, total| {
        let pct = if total > 0 { (done * 100 / total) as i64 } else { 100 };
        if pct != last {
            last = pct;
            println!("    {name}: streaming {pct}%");
        }
    }
}

type R<T> = Result<T, CmdError>;

fn click_err(m: impl Into<String>) -> CmdError {
    CmdError(m.into(), 1)
}

/// Python `f"{n:,}"` for an integer.
fn commas(n: u64) -> String {
    let s = n.to_string();
    let mut o = String::new();
    for (i, c) in s.chars().enumerate() {
        if i > 0 && (s.len() - i) % 3 == 0 {
            o.push(',');
        }
        o.push(c);
    }
    o
}

/// Python `f"{x:,.0f}"`.
fn commas_f0(x: f64) -> String {
    let s = py_fixed(x, 0);
    let (sign, digits) = if let Some(d) = s.strip_prefix('-') { ("-", d) } else { ("", s.as_str()) };
    match digits.parse::<u64>() {
        Ok(n) => format!("{sign}{}", commas(n)),
        Err(_) => s.clone(),
    }
}

fn available_ram_gb() -> Option<f64> {
    if let Some(v) = std::env::var("C2S_AVAILABLE_RAM_GB").ok().and_then(|v| v.parse().ok()) {
        return Some(v); // test hook (Python side: monkeypatch cli._available_ram_gb)
    }
    let t = std::fs::read_to_string("/proc/meminfo").ok()?;
    let kb: u64 = t.lines().find(|l| l.starts_with("MemAvailable:"))?.split_whitespace().nth(1)?.parse().ok()?;
    Some(kb as f64 / (1024.0 * 1024.0))
}

pub fn is_e57(p: &Path) -> bool {
    p.extension().is_some_and(|e| e.to_string_lossy().eq_ignore_ascii_case("e57"))
}

/// `_cloud_point_count` (header only).
pub fn cloud_point_count(p: &Path) -> Option<u64> {
    if is_e57(p) {
        let r = e57::E57Reader::from_file(p).ok()?;
        Some(r.pointclouds().iter().map(|pc| pc.records).sum())
    } else {
        let r = las::Reader::from_path(p).ok()?;
        Some(r.header().number_of_points())
    }
}

/// `_cloud_bbox`: raw XY bbox from the header (E57: posed declared bounds).
pub fn cloud_bbox(p: &Path) -> Option<[f64; 4]> {
    if is_e57(p) {
        let r = e57::E57Reader::from_file(p).ok()?;
        let poses = crate::clouds::xml_pose_matrices(r.xml()).ok()?;
        let mut acc: Option<[f64; 4]> = None;
        let pcs = r.pointclouds();
        for (i, pc) in pcs.iter().enumerate() {
            if pc.records == 0 {
                continue;
            }
            let b = pc.cartesian_bounds.as_ref().and_then(|b| Some([b.x_min?, b.x_max?, b.y_min?, b.y_max?, b.z_min?, b.z_max?]));
            let (bx0, by0, bx1, by1) = match b {
                Some([x0, x1, y0, y1, z0, z1]) => match poses.get(i).and_then(|p| p.as_ref()) {
                    Some((rm, t)) => {
                        let mut xs = vec![];
                        let mut ys = vec![];
                        for x in [x0, x1] {
                            for y in [y0, y1] {
                                for z in [z0, z1] {
                                    let g = |k: usize| rm[k][2].mul_add(z, rm[k][1].mul_add(y, rm[k][0] * x)) + t[k];
                                    xs.push(g(0));
                                    ys.push(g(1));
                                }
                            }
                        }
                        let mn = |v: &[f64]| v.iter().cloned().fold(f64::INFINITY, f64::min);
                        let mx = |v: &[f64]| v.iter().cloned().fold(f64::NEG_INFINITY, f64::max);
                        (mn(&xs), mn(&ys), mx(&xs), mx(&ys))
                    }
                    None => (x0, y0, x1, y1),
                },
                None => {
                    // no declared bounds: Python samples the first chunk; the
                    // whole scan's extent answers the same LV95-vs-local question
                    let c = load_e57(p).ok()?;
                    let xs: Vec<f64> = c.xyz.iter().step_by(3).cloned().collect();
                    let ys: Vec<f64> = c.xyz.iter().skip(1).step_by(3).cloned().collect();
                    if xs.is_empty() {
                        continue;
                    }
                    let mn = |v: &[f64]| v.iter().cloned().fold(f64::INFINITY, f64::min);
                    let mx = |v: &[f64]| v.iter().cloned().fold(f64::NEG_INFINITY, f64::max);
                    (mn(&xs), mn(&ys), mx(&xs), mx(&ys))
                }
            };
            acc = Some(match acc {
                None => [bx0, by0, bx1, by1],
                Some(a) => [a[0].min(bx0), a[1].min(by0), a[2].max(bx1), a[3].max(by1)],
            });
        }
        acc
    } else {
        let r = las::Reader::from_path(p).ok()?;
        let b = r.header().bounds();
        Some([b.min.x, b.min.y, b.max.x, b.max.y])
    }
}

/// `_apply_transform` (in place, float64, numpy's separate mul/add).
pub fn apply_transform(xyz: &mut [f64], t: &Transform) {
    if t.is_identity() {
        return;
    }
    let [tx, ty, tz] = t.translate;
    if tx != 0.0 || ty != 0.0 || tz != 0.0 {
        for p in xyz.chunks_exact_mut(3) {
            p[0] += tx;
            p[1] += ty;
            p[2] += tz;
        }
    }
    if t.rotate_ccw_deg != 0.0 {
        let rad = t.rotate_ccw_deg * (std::f64::consts::PI / 180.0);
        let (c, s) = (rad.cos(), rad.sin());
        for p in xyz.chunks_exact_mut(3) {
            let (x, y) = (p[0], p[1]);
            p[0] = c * x - s * y;
            p[1] = s * x + c * y;
        }
    }
}

fn load_cloud(p: &Path) -> Result<Cloud, String> {
    if is_e57(p) { load_e57(p) } else { load_las(p) }
}

struct Resident {
    xyz: Vec<f64>,
    rgb: Option<Vec<u8>>,
    source: Vec<u16>,
    name_to_idx: Vec<(String, u16)>,
}

/// `_load_all_clouds` (+ its echo lines).
fn load_all(clouds: &[CloudDef], t: &Transform, out: &mut dyn FnMut(String)) -> Result<Resident, String> {
    let name_to_idx: Vec<(String, u16)> = clouds.iter().enumerate().map(|(i, c)| (c.name.clone(), i as u16)).collect();
    let mut xyz = Vec::new();
    let mut rgb: Option<Vec<u8>> = None;
    let mut source = Vec::new();
    for (i, cd) in clouds.iter().enumerate() {
        let fname = cd.path.file_name().map(|s| s.to_string_lossy().into_owned()).unwrap_or_default();
        out(format!("  Loading {fname} ..."));
        let mut c = load_cloud(&cd.path)?;
        apply_transform(&mut c.xyz, t);
        let n = c.xyz.len() / 3;
        out(format!("  {} points loaded{}", commas(n as u64), if c.rgb.is_some() { "  (RGB)" } else { "  (no RGB)" }));
        match (&mut rgb, c.rgb) {
            (Some(dst), Some(src)) => dst.extend_from_slice(&src),
            (Some(dst), None) => dst.extend(std::iter::repeat_n(128u8, n * 3)),
            (None, Some(src)) => {
                let mut v = vec![128u8; xyz.len()];
                v.extend_from_slice(&src);
                rgb = Some(v);
            }
            (None, None) => {}
        }
        xyz.extend_from_slice(&c.xyz);
        source.extend(std::iter::repeat_n(i as u16, n));
    }
    Ok(Resident { xyz, rgb, source, name_to_idx })
}

/// What one job renders.
struct Job {
    kind: &'static str,
    name: String,
    cell: Value,
    layers: usize,
    mode: String,
    point_size: usize,
    clouds: Option<Vec<String>>,
    cloud_point_sizes: Option<Vec<(String, i64)>>,
    file_stem: Option<String>,
    vertical: Option<(SectionDef, (f64, J), (f64, J), Option<usize>)>, // sec, w_min, w_max, cut point size
    plan: Option<PlanDef>,
    /// Some = render via streaming from these (all-E57) clouds.
    stream: Option<Vec<CloudDef>>,
}

/// `_vertical_bounds`: (w_min, w_max) as float + the JSON value Python
/// would store (an int stays an int).
fn vertical_bounds(sec: &SectionDef, kind: &str) -> Result<((f64, J), (f64, J)), String> {
    if kind == "facade" {
        return Ok(((-INF_DEPTH, json!(-INF_DEPTH)), (0.0, json!(0.0))));
    }
    let neg = |v: &Value| -> Result<(f64, J), String> {
        Ok(match v {
            Value::Integer(i) => (-(*i as f64), json!(-i)),
            o => {
                let f = py_float(o)?;
                (-f, crate::project::float_json(-f))
            }
        })
    };
    let pos = |v: &Value| -> Result<(f64, J), String> {
        Ok(match v {
            Value::Integer(i) => (*i as f64, json!(i)),
            o => {
                let f = py_float(o)?;
                (f, crate::project::float_json(f))
            }
        })
    };
    let w_front = match &sec.w_front {
        Some(v) => neg(v)?,
        None => (-2.0, json!(-2.0)),
    };
    let w_back = match (&sec.w_back, &sec.slab_depth) {
        (Some(v), _) => pos(v)?,
        (None, Some(v)) => pos(v)?,
        _ => (0.0, json!(0.0)),
    };
    Ok((w_front, w_back))
}

fn or_value(a: &Option<Value>, b: &Value) -> Value {
    match a {
        Some(v) if truthy(v) => v.clone(),
        _ => b.clone(),
    }
}

/// `define_vertical_plane` (numpy: ddot norm, cross product formula).
pub fn vertical_plane(p1: [f64; 2], p2: [f64; 2]) -> Result<([f64; 3], [f64; 3], [f64; 3], [f64; 3]), String> {
    let d = [p2[0] - p1[0], p2[1] - p1[1], 0.0 - 0.0];
    let length = render::dot3(&d, &d).sqrt();
    if length < 1e-6 {
        return Err(format!(
            "Points are too close together: [{}, {}], [{}, {}] (distance {length:.6} m)",
            py_float_repr(p1[0]), py_float_repr(p1[1]), py_float_repr(p2[0]), py_float_repr(p2[1])
        ));
    }
    let u = [d[0] / length, d[1] / length, d[2] / length];
    let v = [0.0, 0.0, 1.0];
    let n = [u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0]];
    Ok(([p1[0], p1[1], 0.0], u, v, n))
}

fn subset<'a>(res: &'a Resident, clouds: &Option<Vec<String>>) -> Result<(std::borrow::Cow<'a, [f64]>, Option<std::borrow::Cow<'a, [u8]>>, std::borrow::Cow<'a, [u16]>), String> {
    use std::borrow::Cow;
    match clouds {
        None => Ok((Cow::Borrowed(&res.xyz[..]), res.rgb.as_deref().map(Cow::Borrowed), Cow::Borrowed(&res.source[..]))),
        Some(names) => {
            let mut ids = Vec::new();
            for n in names {
                ids.push(res.name_to_idx.iter().find(|(k, _)| k == n).map(|(_, i)| *i).ok_or_else(|| format!("'{n}'"))?);
            }
            let (mut x, mut c, mut s) = (Vec::new(), res.rgb.as_ref().map(|_| Vec::new()), Vec::new());
            for (i, &src) in res.source.iter().enumerate() {
                if ids.contains(&src) {
                    x.extend_from_slice(&res.xyz[i * 3..i * 3 + 3]);
                    if let (Some(dst), Some(all)) = (c.as_mut(), res.rgb.as_ref()) {
                        dst.extend_from_slice(&all[i * 3..i * 3 + 3]);
                    }
                    s.push(src);
                }
            }
            Ok((Cow::Owned(x), c.map(Cow::Owned), Cow::Owned(s)))
        }
    }
}

fn overrides(cps: &Option<Vec<(String, i64)>>, res: &Resident) -> Vec<(u16, usize)> {
    cps.iter()
        .flatten()
        .filter_map(|(n, v)| res.name_to_idx.iter().find(|(k, _)| k == n).map(|(_, i)| (*i, *v as usize)))
        .collect()
}

/// `_warn_if_coarsened`.
fn warn_if_coarsened(name: &str, requested: f64, used: f64, w: f64, h: f64) {
    if used <= requested {
        return;
    }
    let nc = ((w / requested).ceil() as i64).max(1) as u64;
    let nr = ((h / requested).ceil() as i64).max(1) as u64;
    if nc * nr <= render::MAX_GRID_CELLS {
        return;
    }
    eprintln!(
        "    [WARNING] {name}: {} x {} m at {} mm/px exceeds the {}M-pixel limit -- auto-coarsened to {} mm/px. Choose a coarser cell size (e.g. 7 or 10 mm) to silence this.",
        py_fixed(w, 1), py_fixed(h, 1), py_fixed(requested * 1000.0, 1), render::MAX_GRID_CELLS / 1_000_000, py_fixed(used * 1000.0, 1)
    );
}

/// The effective cell as Python returns it: the requested value itself
/// (int stays int) unless it was changed.
fn cell_json(requested: &Value, used: f64) -> J {
    match requested {
        Value::Integer(i) if *i as f64 == used => json!(i),
        _ => crate::project::float_json(used),
    }
}

fn png_path(out_dir: &Path, stem: &str) -> PathBuf {
    out_dir.join(format!("{stem}.png"))
}

fn plan_regions(plan: &PlanDef) -> Result<Vec<Region>, String> {
    plan.regions
        .iter()
        .map(|r| {
            let c = |i: usize, k: usize| r.points[i].as_array().and_then(|a| a.get(k)).map(py_float).unwrap_or(Ok(0.0));
            Ok((c(0, 0)?, c(0, 1)?, c(1, 0)?, c(1, 1)?, r.angle_deg, r.z_bottom, r.z_top))
        })
        .collect()
}

/// Thickness of a plan's cut marks in pixels (`cut_point_size`, default 1).
fn plan_cut_px(plan: &PlanDef) -> Result<usize, String> {
    match &plan.cut_point_size {
        Some(v) => Ok(py_int(v)?.max(0) as usize),
        None => Ok(1),
    }
}

/// A plan's cut, if it has one: its own height plus, when the regions are
/// used (xray), each region's. Same band as sections: 5 cm either side.
fn plan_cut_spec(plan: &PlanDef, use_regions: bool) -> Result<Option<render::CutSpec>, String> {
    if plan_cut_px(plan)? == 0 {
        return Ok(None);
    }
    let regions = if use_regions { plan_regions(plan)?.into_iter().zip(plan.regions.iter().map(|r| r.cut_z)).collect() } else { vec![] };
    let pc = render::PlanCut { z: plan.cut_z, regions };
    Ok((!pc.is_empty()).then_some(render::CutSpec { half: 0.05, plan: Some(pc) }))
}

const PLAN_AXES: ([f64; 3], [f64; 3], [f64; 3], [f64; 3]) = ([0.0; 3], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]);

/// The job's plane: (origin, u, v, n, w_min, w_max).
fn job_plane(job: &Job) -> Result<render::Plane, String> {
    if let Some((sec, (w_min, _), (w_max, _), _)) = &job.vertical {
        let (o, u, v, n) = vertical_plane(sec.points[0], sec.points[1])?;
        Ok(render::Plane { o, u, v, n, w_min: *w_min, w_max: *w_max })
    } else {
        let plan = job.plan.as_ref().unwrap();
        let (o, u, v, n) = PLAN_AXES;
        Ok(render::Plane { o, u, v, n, w_min: plan.z_bottom, w_max: plan.z_top })
    }
}

/// Resident (in-memory) render of one job: (image, grid, effective mode).
fn render_resident(job: &Job, res: &Resident, proj: &Project) -> Result<(crate::cadimage::Img, render::Grid, String), String> {
    let (pts, col, src) = subset(res, &job.clouds)?;
    let mut mode = job.mode.clone();
    let requested = py_float(&job.cell)?;
    let ov = overrides(&job.cloud_point_sizes, res);
    let (tr, dk, pad, ps) = (proj.transparent_background, proj.dark_background, proj.padding, job.point_size);
    let pl = job_plane(job)?;
    let (o, u, v, n) = (pl.o, pl.u, pl.v, pl.n);
    if let Some((_, _, _, cut)) = &job.vertical {
        if mode == "surface" && col.is_none() {
            println!("    {}: no RGB data, using xray", job.name);
            mode = "xray".into();
        }
        let Render { mut img, grid } = if mode == "surface" {
            render::generate_surface(&pts, col.as_deref(), &o, &u, &v, &n, requested, pl.w_min, pl.w_max, ps, pad, 0.001, true, Some(&src), &ov, tr, dk, 0)?
        } else {
            render::generate_xray(&pts, &o, &u, &v, &n, requested, pl.w_min, pl.w_max, job.layers, pad, 0.001, None, tr, dk, 0)?
        };
        if let Some(cps) = cut.filter(|c| *c > 0) {
            render::overlay_section_cut(&mut img, &pts, &o, &u, &v, &n, grid.u_min, grid.v_min, grid.cell, 0.05, cps, dk);
        }
        return Ok((img, grid, mode));
    }
    let plan = job.plan.as_ref().unwrap();
    let regions = plan_regions(plan)?;
    let cut = plan_cut_spec(plan, mode != "surface")?;
    let Render { mut img, grid } = if mode == "surface" {
        if !plan.regions.is_empty() {
            eprintln!("    [WARNING] {}: regions are only supported for xray plans, ignored for this surface-mode render", plan.name);
        }
        render::generate_surface(&pts, col.as_deref(), &o, &u, &v, &n, requested, pl.w_min, pl.w_max, ps, pad, 0.001, true, Some(&src), &ov, tr, dk, 0)?
    } else if !regions.is_empty() {
        render::generate_xray_plan_regions(&pts, plan.z_bottom, plan.z_top, &regions, requested, job.layers, pad, 0.001, tr, dk, 0)?
    } else {
        render::generate_xray(&pts, &o, &u, &v, &n, requested, pl.w_min, pl.w_max, job.layers, pad, 0.001, None, tr, dk, 0)?
    };
    if let Some(cs) = &cut {
        render::overlay_plan_cut(&mut img, &pts, cs, &grid, plan_cut_px(plan)?, dk);
    }
    Ok((img, grid, mode))
}

/// A streaming job's state machine (+ its effective mode), printing the
/// same per-job notes as Python's streaming branches.
fn prepare_stream(job: &Job, cds: &[CloudDef], proj: &Project) -> Result<(render::StreamJob, String), String> {
    let mut mode = job.mode.clone();
    let requested = py_float(&job.cell)?;
    let (tr, dk, pad, ps) = (proj.transparent_background, proj.dark_background, proj.padding, job.point_size);
    let pl = job_plane(job)?;
    let has_rgb = || cds.iter().any(|cd| e57_has_rgb(&cd.path));
    let cut_hw = match &job.vertical {
        Some((_, _, _, cut)) => cut.filter(|c| *c > 0).map(|_| render::CutSpec { half: 0.05, plan: None }),
        None => None,
    };
    if job.vertical.is_some() {
        if mode == "surface" && !has_rgb() {
            println!("    {}: no RGB data, using xray", job.name);
            mode = "xray".into();
        }
    } else if mode == "surface" {
        let plan = job.plan.as_ref().unwrap();
        if !plan.regions.is_empty() {
            eprintln!("    [WARNING] {}: regions are only supported for xray plans, ignored for this surface-mode render", plan.name);
        }
        if !has_rgb() {
            println!("    {}: no RGB data, using xray", plan.name);
            mode = "xray".into();
        }
    }
    let cut_hw = match &job.plan {
        Some(plan) => plan_cut_spec(plan, mode != "surface")?,
        None => cut_hw,
    };
    let sj = if mode == "surface" {
        let local: Vec<(u16, usize)> = if ps == 1 {
            job.cloud_point_sizes.iter().flatten().filter_map(|(nm, v)| cds.iter().position(|c| &c.name == nm).map(|i| (i as u16, *v as usize))).collect()
        } else {
            vec![]
        };
        render::StreamJob::surface(pl, requested, ps, pad, true, local, cut_hw, tr, dk)
    } else {
        let regions = match &job.plan {
            Some(plan) => Some(plan_regions(plan)?),
            None => None,
        };
        render::StreamJob::xray(pl, requested, job.layers, pad, regions, cut_hw, tr, dk)
    };
    Ok((sj, mode))
}

/// Save the PNG, print the summary line, build the sections.json entry.
fn emit(job: &Job, img: &crate::cadimage::Img, grid: &render::Grid, mode: &str, proj: &Project) -> Result<J, String> {
    let requested = py_float(&job.cell)?;
    let stem = job.file_stem.clone().unwrap_or_else(|| job.name.clone());
    let png = png_path(&proj.output_dir, &stem);
    write_png(&png, img, None)?;
    let (wm, hm) = (grid.u_max - grid.u_min, grid.v_max - grid.v_min);
    warn_if_coarsened(&job.name, requested, grid.cell, wm, hm);
    let f = crate::project::float_json;
    let mut m = Map::new();
    if let Some((sec, (w_min, w_min_j), (w_max, w_max_j), _)) = &job.vertical {
        let (o, u, _, _) = vertical_plane(sec.points[0], sec.points[1])?;
        let cx = o[0] + (grid.u_min + wm / 2.0) * u[0];
        let cy = o[1] + (grid.u_min + wm / 2.0) * u[1];
        let cz = grid.v_min + hm / 2.0;
        let alpha = u[1].atan2(u[0]) * (180.0 / std::f64::consts::PI);
        let wb = if *w_min > -INF_DEPTH / 2.0 { py_fixed(-w_min, 2) } else { "inf".into() };
        let wf = if *w_max < INF_DEPTH / 2.0 { py_fixed(*w_max, 2) } else { "inf".into() };
        println!(
            "    {}: {} x {} px  |  {} x {} m  |  angle {} deg  |  w = -{wb} to +{wf} m  |  {mode} @ {} mm/px",
            job.name, img.w, img.h, py_fixed(wm, 3), py_fixed(hm, 3), py_fixed(alpha, 1), py_fixed(grid.cell * 1000.0, 1)
        );
        m.insert("type".into(), json!(job.kind));
        m.insert("name".into(), json!(job.name));
        m.insert("filepath".into(), json!(crate::project::py_resolve(&png).to_string_lossy()));
        m.insert("center_mm".into(), json!([f(cx * 1000.0), f(cy * 1000.0), f(cz * 1000.0)]));
        m.insert("xsize_mm".into(), f(wm * 1000.0));
        m.insert("ysize_mm".into(), f(hm * 1000.0));
        m.insert("alpha_deg".into(), f(alpha));
        m.insert("cell_size".into(), cell_json(&job.cell, grid.cell));
        m.insert("w_min_m".into(), w_min_j.clone());
        m.insert("w_max_m".into(), w_max_j.clone());
        m.insert("render_mode".into(), json!(mode));
        m.insert("u_min_m".into(), f(grid.u_min));
        m.insert("u_max_m".into(), f(grid.u_max));
        m.insert("v_min_m".into(), f(grid.v_min));
        m.insert("v_max_m".into(), f(grid.v_max));
        m.insert("p1_xy".into(), json!([f(sec.points[0][0]), f(sec.points[0][1])]));
        m.insert("p2_xy".into(), json!([f(sec.points[1][0]), f(sec.points[1][1])]));
        return Ok(J::Object(m));
    }
    let plan = job.plan.as_ref().unwrap();
    let (cx, cy, cz) = ((grid.u_min + grid.u_max) / 2.0, (grid.v_min + grid.v_max) / 2.0, plan.z_bottom);
    println!(
        "    {}: {} x {} px  |  {} x {} m  |  Z {} to {} m  |  {mode} @ {} mm/px",
        plan.name, img.w, img.h, py_fixed(wm, 3), py_fixed(hm, 3), py_fixed(plan.z_bottom, 3), py_fixed(plan.z_top, 3), py_fixed(grid.cell * 1000.0, 1)
    );
    m.insert("type".into(), json!("plan"));
    m.insert("name".into(), json!(plan.name));
    m.insert("filepath".into(), json!(crate::project::py_resolve(&png).to_string_lossy()));
    m.insert("center_mm".into(), json!([f(cx * 1000.0), f(cy * 1000.0), f(cz * 1000.0)]));
    m.insert("xsize_mm".into(), f(wm * 1000.0));
    m.insert("ysize_mm".into(), f(hm * 1000.0));
    m.insert("alpha_deg".into(), json!(0.0));
    m.insert("cell_size".into(), cell_json(&job.cell, grid.cell));
    m.insert("render_mode".into(), json!(mode));
    m.insert("z_bottom".into(), f(plan.z_bottom));
    m.insert("z_top".into(), f(plan.z_top));
    // only with a cut line, so older sections.json files stay as they were
    if let Some(z) = plan.cut_z.filter(|_| plan_cut_px(plan).is_ok_and(|px| px > 0)) {
        m.insert("cut_z".into(), f(z));
    }
    m.insert("u_min_m".into(), f(grid.u_min));
    m.insert("u_max_m".into(), f(grid.u_max));
    m.insert("v_min_m".into(), f(grid.v_min));
    m.insert("v_max_m".into(), f(grid.v_max));
    Ok(J::Object(m))
}

/// For the desktop app (`C2S_PROGRESS` set): one "finished NAME" or
/// "failed NAME" line per element, so it can count what is done (the
/// "rendering NAME ..." lines of a streaming group all come first).
fn report_done(name: &str, ok: bool) {
    if std::env::var_os("C2S_PROGRESS").is_some() {
        println!("  {} {name}", if ok { "finished" } else { "failed" });
    }
}

/// Pass-2 memory allowed for jobs sharing one read: half the available RAM,
/// but never below 256 MB (so even a starved machine still shares small
/// grids instead of re-reading a huge file per element).
fn shared_pass_budget() -> u64 {
    let avail = available_ram_gb().unwrap_or(4.0) * 1024f64.powi(3);
    ((avail * 0.5) as u64).max(256 << 20)
}

/// Render a group of streaming jobs over the same clouds, sharing reads.
fn render_stream_group(jobs: &[&Job], cds: &[CloudDef], proj: &Project, transform: &Transform) -> Vec<Result<J, String>> {
    let mut states = Vec::new();
    let mut prepared: Vec<Result<String, String>> = Vec::new();
    for j in jobs {
        println!("  rendering {} ...", j.name);
        match prepare_stream(j, cds, proj) {
            Ok((sj, mode)) => {
                states.push(sj);
                prepared.push(Ok(mode));
            }
            Err(e) => prepared.push(Err(e)),
        }
    }
    let feed = E57Feed::new(cds, *transform);
    let label = jobs.iter().zip(&prepared).filter(|(_, p)| p.is_ok()).map(|(j, _)| j.name.as_str()).collect::<Vec<_>>().join(", ");
    let mut prog = progress_echo(&label);
    let dk = proj.dark_background;
    // states hold only the jobs that prepared fine: their places in `jobs`
    let ok: Vec<usize> = prepared.iter().enumerate().filter(|(_, p)| p.is_ok()).map(|(i, _)| i).collect();
    // each image is saved as soon as its batch is done (memory: one batch)
    let save_one = |k: usize, r: Result<render::StreamRender, String>| -> Result<J, String> {
        let (j, mode) = (jobs[ok[k]], prepared[ok[k]].clone()?);
        let r = r?;
        let mut img = r.render.img;
        if let (Some(hit), Some((_, _, _, Some(cps)))) = (r.cut.as_ref(), j.vertical.as_ref()) {
            if *cps > 0 {
                render::paint_cut_pixels(&mut img, hit, *cps, dk);
            }
        }
        if let (Some(hit), Some(plan)) = (r.cut.as_ref(), j.plan.as_ref()) {
            render::paint_cut_pixels(&mut img, hit, plan_cut_px(plan)?, dk);
        }
        emit(j, &img, &r.render.grid, &mode, proj)
    };
    let mut save = |k: usize, r: Result<render::StreamRender, String>| -> Result<J, String> {
        let out = save_one(k, r);
        report_done(&jobs[ok[k]].name, out.is_ok());
        out
    };
    let mut saved = render::run_stream_jobs(&feed, states, shared_pass_budget(), &mut prog, &mut save).into_iter();
    prepared.into_iter().map(|p| match p {
        Ok(_) => saved.next().unwrap(),
        Err(e) => Err(e),
    }).collect()
}

fn read_json(p: &Path) -> Option<J> {
    let mut meta = serde_json::from_str(&std::fs::read_to_string(p).ok()?).ok()?;
    relocate_images(&mut meta, p);
    Some(meta)
}

/// sections.json stores absolute PNG paths. Opened from another computer (the
/// share mounted elsewhere) they point nowhere: then use the same file name
/// beside sections.json, so renders are not redone and exports find them.
pub fn relocate_images(meta: &mut J, meta_path: &Path) {
    let Some(dir) = meta_path.parent() else { return };
    let Some(images) = meta.get_mut("images").and_then(J::as_array_mut) else { return };
    for img in images {
        let Some(fp) = img.get("filepath").and_then(J::as_str).filter(|s| !s.is_empty()) else { continue };
        let old = Path::new(fp);
        if old.is_file() {
            continue;
        }
        let Some(name) = old.file_name() else { continue };
        let here = dir.join(name);
        if here.is_file() {
            img["filepath"] = json!(here.to_string_lossy());
        }
    }
}

/// `_unlink_render_artifacts`.
pub fn unlink_render_artifacts(png: &Path) {
    let stem = png.file_stem().map(|s| s.to_string_lossy().into_owned()).unwrap_or_default();
    let _ = std::fs::remove_file(png);
    for suf in ["_cadview.png", "_fcview.png", "_dxfview.png"] {
        let _ = std::fs::remove_file(png.with_file_name(format!("{stem}{suf}")));
    }
    let prefix = format!("{stem}_cadtile_r");
    if let Ok(rd) = std::fs::read_dir(png.parent().unwrap_or(Path::new("."))) {
        for e in rd.flatten() {
            let n = e.file_name().to_string_lossy().into_owned();
            if n.strip_prefix(&prefix).and_then(|r| r.strip_suffix(".png")).is_some_and(|m| m.contains("_c")) {
                let _ = std::fs::remove_file(e.path());
            }
        }
    }
}

/// `_merge_images` (for `--only`).
fn merge_images(fresh: Vec<J>, meta_path: &Path, proj: &Project) -> Vec<J> {
    let key = |j: &J| (j["type"].as_str().unwrap_or("").to_string(), j["name"].as_str().unwrap_or("").to_string());
    let old: Vec<J> = read_json(meta_path).and_then(|m| m.get("images").and_then(J::as_array).cloned()).unwrap_or_default();
    let mut order: Vec<(String, String)> = Vec::new();
    order.extend(proj.facades.iter().map(|s| ("facade".to_string(), s.name.clone())));
    order.extend(proj.sections.iter().map(|s| ("section".to_string(), s.name.clone())));
    order.extend(proj.plans.iter().map(|p| ("plan".to_string(), p.name.clone())));
    let mut out = Vec::new();
    for k in order {
        // dict(...) keeps the LAST entry for a repeated key
        if let Some(f) = fresh.iter().rev().find(|j| key(j) == k) {
            out.push(f.clone());
        } else if let Some(o) = old.iter().rev().find(|j| key(j) == k) {
            out.push(o.clone());
        }
    }
    out
}

/// `_reconcile_numbered_filenames`.
fn reconcile_numbered(images: &mut [J], proj: &Project) {
    if proj.page_template.is_none() {
        return;
    }
    let numbers = compute_drawing_numbers(proj);
    for img in images.iter_mut() {
        let (t, n) = (img["type"].as_str().unwrap_or("").to_string(), img["name"].as_str().unwrap_or("").to_string());
        let Some(num) = numbers.get(&t).and_then(|m| m.get(&n)).filter(|v| !v.is_null()) else { continue };
        let Some(fp) = img["filepath"].as_str().filter(|s| !s.is_empty()).map(PathBuf::from) else { continue };
        let expected = format!("{num} {n}");
        if fp.file_stem().map(|s| s.to_string_lossy() == expected).unwrap_or(false) {
            continue;
        }
        let ext = fp.extension().map(|e| format!(".{}", e.to_string_lossy())).unwrap_or_default();
        let new = fp.with_file_name(format!("{expected}{ext}"));
        if !fp.is_file() || new.exists() || std::fs::rename(&fp, &new).is_err() {
            continue;
        }
        unlink_render_artifacts(&fp);
        img["filepath"] = json!(new.to_string_lossy());
    }
}

/// `_cleanup_replaced_pngs`.
fn cleanup_replaced(meta_path: &Path, images: &[J], out_dir: &Path) {
    let Some(old) = read_json(meta_path).and_then(|m| m.get("images").and_then(J::as_array).cloned()) else { return };
    let resolve = |s: &str| crate::project::py_resolve(Path::new(s));
    let keep: Vec<PathBuf> = images.iter().filter_map(|i| i["filepath"].as_str().filter(|s| !s.is_empty()).map(resolve)).collect();
    let out_res = crate::project::py_resolve(out_dir);
    for img in old {
        let Some(fp) = img["filepath"].as_str().filter(|s| !s.is_empty()) else { continue };
        let p = resolve(fp);
        let png = p.extension().is_some_and(|e| e.to_string_lossy().eq_ignore_ascii_case("png"));
        if keep.contains(&p) || p.parent() != Some(out_res.as_path()) || !png {
            continue;
        }
        unlink_render_artifacts(&p);
    }
}

/// `cloud2section run`.
pub fn run(toml: &Path, only: &[String], jobs: i64, no_macro: bool, res_dir: &Path) -> R<()> {
    let tname = toml.file_name().map(|s| s.to_string_lossy().into_owned()).unwrap_or_default();
    println!("\nScanArc toolkit :: {tname}");
    println!("{}", "-".repeat(52));
    let proj = load_project(toml).map_err(|e| click_err(e.to_string()))?;
    std::fs::create_dir_all(&proj.output_dir).map_err(|e| click_err(e.to_string()))?;
    let named: Vec<(String, String)> = proj.facades.iter().map(|e| ("facade".to_string(), e.name.clone()))
        .chain(proj.sections.iter().map(|e| ("section".to_string(), e.name.clone())))
        .chain(proj.plans.iter().map(|e| ("plan".to_string(), e.name.clone())))
        .collect();
    for group in crate::project::duplicate_names(&named) {
        let listed: Vec<String> = group.iter().map(|(k, n)| format!("{k} '{n}'")).collect();
        eprintln!(
            "    [WARNING] Duplicate element name: {} -- only one of these will be rendered/imported; rename them to be unique, or give them different `building` values.",
            listed.join(", ")
        );
    }

    // georeference: per-cloud frame check, then the merged bbox
    let bboxes: Vec<(String, Option<[f64; 4]>)> = proj.clouds.iter().map(|c| {
        (c.path.file_name().map(|s| s.to_string_lossy().into_owned()).unwrap_or_default(), cloud_bbox(&c.path))
    }).collect();
    let flags: Vec<(&String, bool, [f64; 4])> = bboxes.iter().filter_map(|(n, b)| b.map(|b| (n, is_georeferenced(Some(b), crate::project::GEO_TOL_M), b))).collect();
    if flags.len() >= 2 {
        let geo = flags.iter().find(|f| f.1);
        let local = flags.iter().find(|f| !f.1);
        if let (Some(a), Some(b)) = (geo, local) {
            let c = |x: &[f64; 4]| ((x[0] + x[2]) / 2.0, (x[1] + x[3]) / 2.0);
            let ((ax, ay), (bx, by)) = (c(&a.2), c(&b.2));
            return Err(click_err(format!(
                "Cloud coordinate mismatch: '{}' looks georeferenced (CH1903+/LV95 -- raw XY centre ({}, {})) but '{}' does not (local centre ({}, {})) -- mixing a georeferenced cloud with a local one in the same project silently skips translation for BOTH (is_georeferenced reads their UNION as not georeferenced), corrupting every render -- remove one of the mismatched [[clouds]] entries from the project TOML before rendering.",
                a.0, commas_f0(ax), commas_f0(ay), b.0, commas_f0(bx), commas_f0(by)
            )));
        }
    }
    let merged = flags.iter().fold(None::<[f64; 4]>, |acc, f| Some(match acc {
        None => f.2,
        Some(a) => [a[0].min(f.2[0]), a[1].min(f.2[1]), a[2].max(f.2[2]), a[3].max(f.2[3])],
    }));
    let georef = is_georeferenced(merged, crate::project::GEO_TOL_M);
    if georef && (proj.origin_e.is_none() || proj.origin_n.is_none()) {
        return Err(click_err("This project's point cloud(s) look georeferenced (CH1903+/LV95 -- their bounding box is nowhere near the origin), but no local zero is set. Set origin_e/origin_n (and usually origin_elevation) under [project] before rendering."));
    }
    let transform = resolve_world_transform(&proj, georef);
    if let Some(m) = crate::project::far_zero(merged, &transform).filter(|_| georef) {
        return Err(click_err(m));
    }

    // --only
    let mut filter: Option<Vec<String>> = (!only.is_empty()).then(|| only.to_vec());
    if let Some(f) = filter.as_mut() {
        let all: Vec<(&String, &String)> = proj.facades.iter().map(|e| (&e.name, &e.title))
            .chain(proj.sections.iter().map(|e| (&e.name, &e.title)))
            .chain(proj.plans.iter().map(|e| (&e.name, &e.title)))
            .collect();
        let extra: Vec<String> = f.iter().filter(|n| !all.iter().any(|(id, _)| id == n))
            .flat_map(|n| all.iter().filter(move |(_, t)| *t == n).map(|(id, _)| (*id).clone()))
            .collect();
        f.extend(extra);
    }
    let should = |n: &str| filter.as_ref().is_none_or(|f| f.iter().any(|x| x == n));
    let numbers = proj.page_template.as_ref().map(|_| compute_drawing_numbers(&proj));
    let stem = |kind: &str, name: &str| -> Option<String> {
        numbers.as_ref()?.get(kind)?.get(name).filter(|v| !v.is_null()).map(|n| format!("{n} {name}"))
    };
    let pint = |v: &Value| py_int(v).map_err(click_err);

    let mut jobs_list: Vec<Job> = Vec::new();
    for (kind, secs) in [("facade", &proj.facades), ("section", &proj.sections)] {
        for sec in secs.iter().filter(|s| should(&s.name)) {
            let (w_min, w_max) = vertical_bounds(sec, kind).map_err(click_err)?;
            let cut = (kind == "section").then(|| sec.cut_point_size.as_ref().map(|v| pint(v).map(|x| x.max(0) as usize)).transpose()).transpose()?;
            let cut = if kind == "section" { Some(cut.flatten().unwrap_or(1)) } else { None };
            jobs_list.push(Job {
                kind: if kind == "facade" { "facade" } else { "section" },
                name: sec.name.clone(),
                cell: or_value(&sec.cell_size, &Value::Float(proj.cell_size)),
                layers: pint(&or_value(&sec.n_voxel_layers, &Value::Integer(proj.n_voxel_layers)))? as usize,
                mode: py_str(&or_value(&sec.render_mode, &proj.render_mode)),
                point_size: pint(&or_value(&sec.point_size, &Value::Integer(proj.point_size)))?.max(0) as usize,
                clouds: sec.clouds.clone(),
                cloud_point_sizes: sec.cloud_point_sizes.clone(),
                file_stem: stem(kind, &sec.name),
                vertical: Some((sec.clone(), w_min, w_max, cut)),
                plan: None,
                stream: None,
            });
        }
    }
    for plan in proj.plans.iter().filter(|p| should(&p.name)) {
        jobs_list.push(Job {
            kind: "plan",
            name: plan.name.clone(),
            cell: or_value(&plan.cell_size, &Value::Float(proj.cell_size)),
            layers: pint(&or_value(&plan.n_voxel_layers, &Value::Integer(proj.n_voxel_layers)))? as usize,
            mode: py_str(&or_value(&plan.render_mode, &proj.render_mode)),
            point_size: pint(&or_value(&plan.point_size, &Value::Integer(proj.point_size)))?.max(0) as usize,
            clouds: plan.clouds.clone(),
            cloud_point_sizes: plan.cloud_point_sizes.clone(),
            file_stem: stem("plan", &plan.name),
            vertical: None,
            plan: Some(plan.clone()),
            stream: None,
        });
    }

    // ── per-job streaming decision (same estimate as Python) ──
    let avail = available_ram_gb();
    let job_clouds = |j: &Job| -> Vec<CloudDef> {
        match &j.clouds {
            None => proj.clouds.clone(),
            Some(n) => proj.clouds.iter().filter(|c| n.contains(&c.name)).cloned().collect(),
        }
    };
    for j in jobs_list.iter_mut() {
        let cds = job_clouds(j);
        let counts: Option<Vec<u64>> = cds.iter().map(|c| cloud_point_count(&c.path)).collect();
        let (Some(counts), Some(avail)) = (counts, avail) else { continue };
        let n: u64 = counts.iter().sum();
        let bpp = if j.mode == "surface" { 72.0 } else { 24.0 };
        let est = n as f64 * BYTES_PER_POINT_ESTIMATE / 1024f64.powi(3) + n as f64 * bpp / 1024f64.powi(3);
        if est <= STREAM_RAM_FRACTION * avail {
            continue;
        }
        let can = matches!(j.mode.as_str(), "xray" | "surface") && !cds.is_empty() && cds.iter().all(|c| is_e57(&c.path));
        if can {
            println!("  {}: streaming ({} GB > {} GB available RAM)", j.name, py_fixed(est, 1), py_fixed(avail, 1));
            j.stream = Some(cds);
        } else {
            println!(
                "  [WARNING] {}: {} GB ~= its clouds vs {} GB available RAM -- a non-E57 cloud can't stream yet, loading may swap heavily or be killed by the OOM manager. Consider decimating the cloud or freeing RAM before continuing.",
                j.name, py_fixed(est, 1), py_fixed(avail, 1)
            );
        }
    }

    // resident clouds
    let resident_jobs: Vec<&Job> = jobs_list.iter().filter(|j| j.stream.is_none()).collect();
    let resident_clouds: Vec<CloudDef> = if resident_jobs.iter().any(|j| j.clouds.is_none()) {
        proj.clouds.clone()
    } else {
        let wanted: Vec<&String> = resident_jobs.iter().flat_map(|j| j.clouds.iter().flatten()).collect();
        proj.clouds.iter().filter(|c| wanted.contains(&&c.name)).cloned().collect()
    };
    let res = if resident_jobs.is_empty() {
        for cd in &proj.clouds {
            match cloud_point_count(&cd.path) {
                Some(n) => println!("  {}: {} points (streaming)", cd.name, commas(n)),
                None => println!("  {}: streaming", cd.name),
            }
        }
        Resident { xyz: vec![], rgb: None, source: vec![], name_to_idx: vec![] }
    } else {
        let r = load_all(&resident_clouds, &transform, &mut |l| println!("{l}")).map_err(click_err)?;
        for (name, idx) in &r.name_to_idx {
            println!("  {name}: {} points", commas(r.source.iter().filter(|s| *s == idx).count() as u64));
        }
        if resident_clouds.len() > 1 {
            println!("  total: {} points{}", commas((r.xyz.len() / 3) as u64), if r.rgb.is_some() { "  (RGB)" } else { "  (no RGB)" });
        }
        r
    };
    println!();
    if jobs_list.iter().any(|j| j.stream.is_some()) && jobs != 1 {
        println!("  [note] streaming render(s) in this batch -- forcing sequential execution (ignoring --jobs)");
    }
    println!("Generating {} image(s) (sequential):", jobs_list.len());
    // Streaming jobs over the same clouds render together (one shared read
    // per pass -- Python re-reads the file twice per element); each group
    // runs when its first member comes up, results keep job order.
    let mut results: Vec<Option<Result<J, String>>> = (0..jobs_list.len()).map(|_| None).collect();
    for k in 0..jobs_list.len() {
        if results[k].is_some() {
            continue;
        }
        let j = &jobs_list[k];
        match &j.stream {
            None => {
                println!("  rendering {} ...", j.name);
                let r = render_resident(j, &res, &proj).and_then(|(img, grid, mode)| emit(j, &img, &grid, &mode, &proj));
                if let Err(e) = &r {
                    eprintln!("    [WARNING] {}: {e}", j.name);
                }
                report_done(&j.name, r.is_ok());
                results[k] = Some(r);
            }
            Some(cds) => {
                let names: Vec<&String> = cds.iter().map(|c| &c.name).collect();
                let members: Vec<usize> = (k..jobs_list.len())
                    .filter(|&m| results[m].is_none() && jobs_list[m].stream.as_ref().is_some_and(|c| c.iter().map(|x| &x.name).collect::<Vec<_>>() == names))
                    .collect();
                let refs: Vec<&Job> = members.iter().map(|&m| &jobs_list[m]).collect();
                for (m, r) in members.iter().zip(render_stream_group(&refs, cds, &proj, &transform)) {
                    if let Err(e) = &r {
                        eprintln!("    [WARNING] {}: {e}", jobs_list[*m].name);
                    }
                    results[*m] = Some(r);
                }
            }
        }
    }
    let mut images: Vec<J> = results.into_iter().flatten().filter_map(Result::ok).collect();
    println!();

    let meta_path = proj.output_dir.join("sections.json");
    let macro_name = py_str(&proj.name).replace(' ', "_");
    let cad = crate::folders::cad_dir(toml, proj.files_dir.as_deref());
    let _ = std::fs::create_dir_all(&cad);
    let macro_path = cad.join(format!("{macro_name}.FCMacro"));
    let n_fresh = images.len();
    if filter.is_some() {
        images = merge_images(images, &meta_path, &proj);
        reconcile_numbered(&mut images, &proj);
    }
    cleanup_replaced(&meta_path, &images, &proj.output_dir);
    let mut meta = Map::new();
    meta.insert("project".into(), crate::project::to_json(&proj.name));
    meta.insert("images".into(), J::Array(images));
    if let Some(prev) = read_json(&meta_path).and_then(|m| m.get("layout").cloned()).filter(J::is_object) {
        meta.insert("layout".into(), prev);
    }
    std::fs::write(&meta_path, dumps_indent2(&J::Object(meta.clone()))).map_err(|e| click_err(e.to_string()))?;
    if !no_macro {
        for w in generate_macro(&proj, &meta_path, &macro_path, res_dir)? {
            eprintln!("  [WARNING] {w}");
        }
    }
    let n = meta["images"].as_array().map(Vec::len).unwrap_or(0);
    let od = proj.output_dir.file_name().map(|s| s.to_string_lossy().into_owned()).unwrap_or_default();
    if filter.is_some() {
        println!("Done: {n_fresh} image(s) re-rendered, {n} total in macro, in {od}/");
    } else {
        println!("Done: {n} image(s) in {od}/");
    }
    if !no_macro {
        let mn = macro_path.file_name().map(|s| s.to_string_lossy().into_owned()).unwrap_or_default();
        println!("Done: FreeCAD macro {mn}  (project root)");
        println!();
        println!("Next step in FreeCAD:");
        println!("  Macro > Macros... > {mn} > Execute");
    }
    println!();
    Ok(())
}

/// `cloud2section probe`: where the cloud sits relative to one
/// facade/section plane (histogram of signed distances).
pub fn probe(toml: &Path, section: &str) -> R<()> {
    use crate::pyval::py_repr_str;
    let proj = load_project(toml).map_err(|e| click_err(e.to_string()))?;
    let all: Vec<(&SectionDef, &str)> = proj.facades.iter().map(|s| (s, "facade")).chain(proj.sections.iter().map(|s| (s, "section"))).collect();
    let Some(&(sec, kind)) = all.iter().find(|(s, _)| s.name == section).or_else(|| all.iter().find(|(s, _)| s.title == section)) else {
        let names: Vec<String> = all.iter().map(|(s, _)| py_repr_str(&s.name)).collect();
        return Err(click_err(format!("No facade or section named '{section}'. Available: [{}]", names.join(", "))));
    };
    let bboxes: Vec<(String, Option<[f64; 4]>)> = proj.clouds.iter().map(|c| {
        (c.path.file_name().map(|s| s.to_string_lossy().into_owned()).unwrap_or_default(), cloud_bbox(&c.path))
    }).collect();
    let flags: Vec<(&String, bool, [f64; 4])> = bboxes.iter().filter_map(|(n, b)| b.map(|b| (n, is_georeferenced(Some(b), crate::project::GEO_TOL_M), b))).collect();
    if let (true, Some(a), Some(b)) = (flags.len() >= 2, flags.iter().find(|f| f.1), flags.iter().find(|f| !f.1)) {
        let c = |x: &[f64; 4]| ((x[0] + x[2]) / 2.0, (x[1] + x[3]) / 2.0);
        let ((ax, ay), (bx, by)) = (c(&a.2), c(&b.2));
        return Err(click_err(format!(
            "Cloud coordinate mismatch: '{}' looks georeferenced (CH1903+/LV95 -- raw XY centre ({}, {})) but '{}' does not (local centre ({}, {})) -- mixing a georeferenced cloud with a local one in the same project silently skips translation for BOTH (is_georeferenced reads their UNION as not georeferenced), corrupting every render -- remove one of the mismatched [[clouds]] entries from the project TOML before probing.",
            a.0, commas_f0(ax), commas_f0(ay), b.0, commas_f0(bx), commas_f0(by)
        )));
    }
    let merged = flags.iter().fold(None::<[f64; 4]>, |acc, f| Some(match acc {
        None => f.2,
        Some(a) => [a[0].min(f.2[0]), a[1].min(f.2[1]), a[2].max(f.2[2]), a[3].max(f.2[3])],
    }));
    let georef = is_georeferenced(merged, crate::project::GEO_TOL_M);
    if georef && (proj.origin_e.is_none() || proj.origin_n.is_none()) {
        return Err(click_err("This project's point cloud(s) look georeferenced (CH1903+/LV95 -- their bounding box is nowhere near the origin), but no local zero is set. Set origin_e/origin_n (and usually origin_elevation) under [project] before probing."));
    }
    let transform = resolve_world_transform(&proj, georef);
    if let Some(m) = crate::project::far_zero(merged, &transform).filter(|_| georef) {
        return Err(click_err(m));
    }
    if !transform.is_identity() {
        println!("  [NOTE] project origin/rotation set -- coordinates below are in the LOCAL frame (post-transform), not raw LV95/scanner coordinates (see CLAUDE.md's Georeference section).");
    }
    let res = load_all(&proj.clouds, &transform, &mut |l| println!("{l}")).map_err(click_err)?;
    let (cloud, _, _) = subset(&res, &sec.clouds).map_err(click_err)?;
    if let Some(c) = sec.clouds.as_ref().filter(|c| !c.is_empty()) {
        println!("  (clouds: {})", c.join(", "));
    }
    let (o, u, v, n) = vertical_plane(sec.points[0], sec.points[1]).map_err(click_err)?;
    let _ = v;
    let n_pts = cloud.len() / 3;
    let ow = render::dot3(&o, &n);
    let single = n_pts == 1;
    let w: Vec<f64> = cloud.chunks_exact(3).map(|p| {
        (if single { n[2].mul_add(p[2], n[1].mul_add(p[1], n[0] * p[0])) } else { n[2].mul_add(p[2], n[0].mul_add(p[0], n[1] * p[1])) }) - ow
    }).collect();
    let ((w_min, _), (w_max, _)) = vertical_bounds(sec, kind).map_err(click_err)?;
    let wb = if w_min > -INF_DEPTH / 2.0 { format!("{} m", py_fixed(-w_min, 2)) } else { "inf".into() };
    let wf = if w_max < INF_DEPTH / 2.0 { format!("{} m", py_fixed(w_max, 2)) } else { "inf".into() };
    println!("\nProbe: {kind} '{section}'");
    println!("  P1 = ({}, {})", py_fixed(sec.points[0][0], 4), py_fixed(sec.points[0][1], 4));
    println!("  P2 = ({}, {})", py_fixed(sec.points[1][0], 4), py_fixed(sec.points[1][1], 4));
    println!("  u_hat (along facade) : ({}, {})", py_fixed(u[0], 3), py_fixed(u[1], 3));
    println!("  n_hat (outward normal): ({}, {})", py_fixed(n[0], 3), py_fixed(n[1], 3));
    println!("  slab: +{wf} in front (camera side) / {wb} behind");
    println!("  w range: [{}, {}] m", py_fixed(w_min, 3), py_fixed(w_max, 3));
    let axis = |k: usize| {
        let it = cloud.iter().skip(k).step_by(3);
        (it.clone().cloned().fold(f64::INFINITY, f64::min), it.cloned().fold(f64::NEG_INFINITY, f64::max))
    };
    for (k, l) in ["X", "Y", "Z"].iter().enumerate() {
        let (a, b) = axis(k);
        println!("  Cloud {l} : {} to {} m", py_fixed(a, 3), py_fixed(b, 3));
    }
    let in_slab = w.iter().filter(|&&x| x >= w_min && x <= w_max).count();
    println!("  Points in slab : {} / {}", commas(in_slab as u64), commas(w.len() as u64));
    println!("\nSigned distance from plane (w), 0.25 m bins:");
    println!("  (+) = camera side / outward      (-) = into building");
    let edges: Vec<f64> = (0..121).map(|i| -15.0 + i as f64 * 0.25).collect();
    let mut counts = [0u64; 120];
    for &x in &w {
        let x = x.clamp(-15.0, 15.0);
        if x.is_nan() {
            continue;
        }
        let i = (edges.partition_point(|&e| e <= x)).saturating_sub(1).min(119);
        counts[i] += 1;
    }
    let max_count = counts.iter().cloned().max().filter(|&m| m > 0).unwrap_or(1);
    for (i, &c) in counts.iter().enumerate() {
        if c == 0 {
            continue;
        }
        let (lo, hi) = (edges[i], edges[i + 1]);
        let mid = (lo + hi) / 2.0;
        let bar = "#".repeat(((c as f64 / max_count as f64 * 36.0) as usize).max(1));
        let tag = if w_min <= mid && mid <= w_max { "<- IN SLAB" } else { "" };
        println!("  {:+6.2} to {:+6.2} m  {bar:<38} {tag}", lo, hi);
    }
    println!();
    println!("If all bars are far from 0, the plane normal points the wrong way");
    println!("or the picks are not on the facade surface.");
    println!("Tip: positive w = outward (camera/scanner side of the plane).");
    println!();
    Ok(())
}
