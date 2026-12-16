//! Port of `cloud2section/layout.py`: the flat sheet layout every exporter
//! shares (`compute_layout`, incl. the sticky anchors) and the CAD tile-grid
//! geometry of `compute_image_tiles`. Same floating-point operations in the
//! same order as Python, so the same IEEE results; proven by
//! `tests/test_rust_cli_layout.py` (tag `last-python`) (`c2s dump-layout`, `c2s tile-geometry`).

use serde_json::{json, Map, Value as J};

use crate::project::py_resolve;

pub const Z_FLAT_MM: f64 = -100.0;
pub const Z_LINE_LIFT_MM: f64 = 1.0;
const CROSS_OFFSET_MM: f64 = 800.0;
const GAP_BETWEEN_MM: f64 = 1000.0;
const GAP_PLAN_MM: f64 = 3000.0;
const DATUM_ARM_MM: f64 = 2000.0;
const REF_SIZE_MM: f64 = 30000.0;
const MIN_SCALE: f64 = 0.15;
/// Facades and sections whose images all lie further than this (m) from
/// height 0 (absolute altitudes: a georeferenced cloud with no local zero
/// altitude) get a raised zero line, or they would sit hundreds of metres
/// above the plans.
const FAR_HEIGHT_M: f64 = 100.0;

pub const CAD_DECODE_BUDGET: u64 = 96 * 1024 * 1024;
pub const CAD_TEXTURE_PIXEL_BUDGET: u64 = 8000 * 8000;
/// Longest side FreeCAD's GPU texture takes (GL_MAX_TEXTURE_SIZE on common
/// cards); a long thin section under the area budget still showed white.
pub const CAD_TEXTURE_MAX_SIDE: u64 = 16384;
pub const CAD_TILE_SIZE_MM: f64 = 5000.0;

/// `layout._ident` (same rule as `project.name_key`).
pub fn ident(name: &str) -> String {
    crate::project::name_key(name)
}

/// Python `isinstance(v, (int, float))` for a JSON value (bool counts: it
/// is an int subclass in Python).
fn py_num(v: Option<&J>) -> Option<f64> {
    match v? {
        J::Number(n) => n.as_f64(),
        J::Bool(b) => Some(*b as i64 as f64),
        _ => None,
    }
}

fn num(v: &J) -> f64 {
    py_num(Some(v)).unwrap_or(f64::NAN)
}

fn at(v: &J, i: usize) -> &J {
    v.get(i).unwrap_or(&J::Null)
}

/// Python's `min`/`max` over floats (first wins on ties; NaN never wins
/// once something else is held, matching `x < cur` comparisons).
fn pymin(it: impl IntoIterator<Item = f64>) -> f64 {
    let mut it = it.into_iter();
    let mut m = it.next().expect("min() arg is an empty sequence");
    for x in it {
        if x < m {
            m = x;
        }
    }
    m
}

fn pymax(it: impl IntoIterator<Item = f64>) -> f64 {
    let mut it = it.into_iter();
    let mut m = it.next().expect("max() arg is an empty sequence");
    for x in it {
        if x > m {
            m = x;
        }
    }
    m
}

/// Python `math.hypot(x, y)`: CPython computes it with extra precision so
/// it is (essentially always) correctly rounded; so is this (exact
/// products via FMA, then one correctly-rounded sqrt of a double-double).
pub fn py_hypot(x: f64, y: f64) -> f64 {
    let (x, y) = (x.abs(), y.abs());
    if x.is_infinite() || y.is_infinite() {
        return f64::INFINITY;
    }
    if x.is_nan() || y.is_nan() {
        return f64::NAN;
    }
    let (big, small) = if x >= y { (x, y) } else { (y, x) };
    if big == 0.0 {
        return 0.0;
    }
    // Scale to avoid over/underflow (power of two: exact).
    let e = big.log2().floor() as i32;
    let s = 2f64.powi(-e);
    let (a, b) = (big * s, small * s);
    // a^2 + b^2 as a double-double (hi, lo), exactly representable parts.
    let a2 = a * a;
    let a2e = a.mul_add(a, -a2);
    let b2 = b * b;
    let b2e = b.mul_add(b, -b2);
    let sum = a2 + b2;
    let t = sum - a2;
    let sum_err = (a2 - (sum - t)) + (b2 - t);
    let lo = sum_err + a2e + b2e;
    let h = sum.sqrt();
    // One Newton correction on the double-double: h + (sum + lo - h^2) / (2h).
    let h2e = h.mul_add(-h, sum) + lo;
    let r = h + h2e / (2.0 * h);
    r * 2f64.powi(e)
}

#[derive(Debug, Clone)]
struct Vert {
    name: String,
    kind: String,
    pick_l: f64,
    u_min: f64,
    u_max: f64,
    v_min: f64,
    cz: J,
    ua: f64,
    pa: f64,
    ub: f64,
    pb: f64,
    left_rel: f64,
    right_rel: f64,
    v_lo: f64,
    v_hi: f64,
    fp1_x: f64,
}

fn image_json(name: &str, label: &str, fp: &str, cx: J, cy: J, cz: f64, xs: J, ys: J) -> J {
    json!({"name": name, "label": label, "filepath": fp, "cx": cx, "cy": cy, "cz": cz, "xsize": xs, "ysize": ys})
}

fn cross_json(name: String, label: String, cx: f64, cy: f64) -> J {
    json!({"name": name, "label": label, "cx": cx, "cy": cy, "cz": Z_FLAT_MM})
}

#[allow(clippy::too_many_arguments)]
fn line_json(name: &str, label: &str, x1: f64, y1: f64, x2: f64, y2: f64, z: f64, width: f64) -> J {
    json!({"name": name, "label": label, "x1": x1, "y1": y1, "x2": x2, "y2": y2, "z": z,
           "color": [0.0, 0.0, 0.0], "width": width})
}

/// Python `a + b` keeping the int type when both are ints (raw JSON passthrough).
fn add_raw(a: f64, b: &J) -> J {
    json!(a + num(b))
}

/// `layout.compute_layout(meta)` -> the Layout as JSON (same shape as the
/// test's Python-side dump).
pub fn compute_layout(meta: &J) -> J {
    let images: Vec<&J> = meta["images"].as_array().map(|a| a.iter().collect()).unwrap_or_default();
    let anchors_in: Map<String, J> = meta.get("layout").and_then(|l| l.as_object()).cloned().unwrap_or_default();
    let proj_name = meta
        .get("project")
        .and_then(|p| p.as_str())
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| "Building".into());
    let kind = |img: &J| img["type"].as_str().unwrap_or("").to_string();
    let plans: Vec<&J> = images.iter().copied().filter(|i| kind(i) == "plan").collect();
    let verticals: Vec<&J> =
        images.iter().copied().filter(|i| matches!(kind(i).as_str(), "facade" | "section")).collect();

    let (all_px_min, all_px_max, all_py_min, all_py_max) = if !plans.is_empty() {
        let cxm = |p: &J| num(at(&p["center_mm"], 0));
        let cym = |p: &J| num(at(&p["center_mm"], 1));
        (
            pymin(plans.iter().map(|p| cxm(p) - num(&p["xsize_mm"]) / 2.0)),
            pymax(plans.iter().map(|p| cxm(p) + num(&p["xsize_mm"]) / 2.0)),
            pymin(plans.iter().map(|p| cym(p) - num(&p["ysize_mm"]) / 2.0)),
            pymax(plans.iter().map(|p| cym(p) + num(&p["ysize_mm"]) / 2.0)),
        )
    } else {
        (0.0, 0.0, 0.0, 0.0)
    };

    let mut extents: Vec<f64> = Vec::new();
    if !plans.is_empty() {
        extents.push(all_px_max - all_px_min);
        extents.push(all_py_max - all_py_min);
    }
    extents.extend(verticals.iter().map(|v| num(&v["xsize_mm"])));
    extents.extend(verticals.iter().map(|v| num(&v["ysize_mm"])));
    let char_size = if extents.is_empty() { REF_SIZE_MM } else { pymax(extents) };
    let scale = match py_num(anchors_in.get("scale")) {
        Some(s) if s > 0.0 => s,
        _ => {
            let s = char_size / REF_SIZE_MM;
            if s > MIN_SCALE { s } else { MIN_SCALE }
        }
    };
    let cross_offset = CROSS_OFFSET_MM * scale;
    let gap_between = GAP_BETWEEN_MM * scale;
    let gap_plan = GAP_PLAN_MM * scale;
    let arm = DATUM_ARM_MM * scale;

    let stored_pd: Option<[f64; 4]> = anchors_in.get("plan_datums").and_then(|v| {
        let a = v.as_array()?;
        if a.len() != 4 {
            return None;
        }
        let vals: Vec<f64> = a.iter().filter_map(|x| py_num(Some(x))).collect();
        (vals.len() == 4).then(|| [vals[0], vals[1], vals[2], vals[3]])
    });
    let (p1x, p1y, p2x, p2y) = match stored_pd {
        Some(pd) => (pd[0], pd[1], pd[2], pd[3]),
        None => (all_px_min - cross_offset, all_py_min - cross_offset, all_px_max + cross_offset, all_py_max + cross_offset),
    };

    let mut verts: Vec<Vert> = Vec::new();
    for v in &verticals {
        let (p1, p2) = (&v["p1_xy"], &v["p2_xy"]);
        let (p1x0, p1y0) = (num(at(p1, 0)), num(at(p1, 1)));
        let dx = num(at(p2, 0)) - p1x0;
        let dy = num(at(p2, 1)) - p1y0;
        let h = py_hypot(dx, dy);
        let pick_l = if h != 0.0 { h } else { 1.0 };
        let (ux, uy) = (dx / pick_l, dy / pick_l);
        let (u_min, u_max) = (num(&v["u_min_m"]), num(&v["u_max_m"]));
        let v_min = num(&v["v_min_m"]);
        let comp = |px_mm: f64, py_mm: f64| {
            let dxx = px_mm / 1000.0 - p1x0;
            let dyy = py_mm / 1000.0 - p1y0;
            (ux * dxx + uy * dyy, -uy * dxx + ux * dyy)
        };
        let (ua, pa) = comp(p1x, p1y);
        let (ub, pb) = comp(p2x, p2y);
        let left_rel = pymin([u_min * 1000.0, 0.0, ua * 1000.0 - arm, ub * 1000.0 - arm]);
        let right_rel = pymax([u_max * 1000.0, pick_l * 1000.0, ua * 1000.0 + arm, ub * 1000.0 + arm]);
        let v_lo = pymin([0.0, pa * 1000.0 - arm, pb * 1000.0 - arm]);
        let v_hi = pymax([0.0, pa * 1000.0 + arm, pb * 1000.0 + arm]);
        verts.push(Vert {
            name: v["name"].as_str().unwrap_or("").to_string(),
            kind: kind(v),
            pick_l,
            u_min,
            u_max,
            v_min,
            cz: at(&v["center_mm"], 2).clone(),
            ua,
            pa,
            ub,
            pb,
            left_rel,
            right_rel,
            v_lo,
            v_hi,
            fp1_x: 0.0,
        });
    }

    // the height (m) the Z0 line stands for: 0, or the lowest whole metre of
    // the images when they are all far from 0; pinned like the other anchors
    let zero_z = match py_num(anchors_in.get("zero_z_m")) {
        Some(z) => z,
        None if !verts.is_empty() => {
            let lowest = pymin(verts.iter().map(|e| e.v_min));
            if lowest.abs() > FAR_HEIGHT_M { lowest.floor() } else { 0.0 }
        }
        None => 0.0,
    };
    let zero_mm = zero_z * 1000.0;
    let (mut datum_zero_y, mut image_zero, mut z0_x1, mut z0_x2, mut z0_y) = (0.0, 0.0, 0.0, 0.0, 0.0);
    let stored_dzy = py_num(anchors_in.get("datum_zero_y"));
    let stored_iz = py_num(anchors_in.get("image_zero"));
    let have_stored_bands = stored_dzy.is_some() && stored_iz.is_some();
    if have_stored_bands {
        datum_zero_y = stored_dzy.unwrap();
        image_zero = stored_iz.unwrap();
    } else if !verts.is_empty() {
        let band1_top = pymax([all_py_max, p2y + arm]);
        let global_v_lo = pymin(verts.iter().map(|e| e.v_lo));
        let global_v_hi = pymax(verts.iter().map(|e| e.v_hi));
        datum_zero_y = band1_top + gap_plan - global_v_lo;
        let band2_top = datum_zero_y + global_v_hi;
        let global_img_lo = pymin([0.0, pymin(verts.iter().map(|e| e.v_min * 1000.0 - zero_mm))]);
        image_zero = band2_top + gap_plan - global_img_lo;
    }

    let col_key = |e: &Vert| format!("{}:{}", e.kind, e.name);
    let stored_cols: Map<String, J> = anchors_in.get("columns").and_then(|c| c.as_object()).cloned().unwrap_or_default();
    if !verts.is_empty() {
        let present: std::collections::HashSet<String> = verts.iter().map(col_key).collect();
        let mut rights: Vec<f64> = stored_cols
            .iter()
            .filter(|(k, c)| !present.contains(*k) && c.is_object())
            .filter_map(|(_, c)| py_num(c.get("right")))
            .collect();
        let mut new_idx = Vec::new();
        for (i, e) in verts.iter_mut().enumerate() {
            let c = stored_cols.get(&col_key(e));
            match c.and_then(|c| if c.is_object() { py_num(c.get("x")) } else { None }) {
                Some(x) => {
                    e.fp1_x = x;
                    rights.push(e.fp1_x + e.right_rel);
                }
                None => new_idx.push(i),
            }
        }
        let mut x_cursor = if rights.is_empty() { all_px_min } else { pymax(rights) + gap_between };
        for i in new_idx {
            let e = &mut verts[i];
            e.fp1_x = x_cursor - e.left_rel;
            x_cursor += (e.right_rel - e.left_rel) + gap_between;
        }
        let img_left = pymin(verts.iter().map(|e| e.fp1_x + e.u_min * 1000.0));
        let img_right = pymax(verts.iter().map(|e| e.fp1_x + e.u_max * 1000.0));
        z0_x1 = img_left - cross_offset;
        z0_x2 = img_right + cross_offset;
        z0_y = image_zero;
    }

    let mut elements = Vec::new();
    let mut vi = verts.iter();
    for item in &images {
        let is_plan = kind(item) == "plan";
        let name = item["name"].as_str().unwrap_or("").to_string();
        let base = ident(&name);
        let fp = py_resolve(std::path::Path::new(item["filepath"].as_str().unwrap_or(""))).to_string_lossy().into_owned();
        let (xs, ys) = (item["xsize_mm"].clone(), item["ysize_mm"].clone());
        let (cx, cy, da, db, section_line, anchor, p1mm, p2mm);
        if is_plan {
            cx = at(&item["center_mm"], 0).clone();
            cy = at(&item["center_mm"], 1).clone();
            da = (p1x, p1y);
            db = (p2x, p2y);
            section_line = J::Null;
            anchor = (0.0, 0.0);
            p1mm = J::Null;
            p2mm = J::Null;
        } else {
            let e = vi.next().unwrap();
            let fp1_x = e.fp1_x;
            cx = json!(fp1_x + (e.u_min + e.u_max) / 2.0 * 1000.0);
            cy = if zero_mm == 0.0 { add_raw(image_zero, &e.cz) } else { json!(image_zero - zero_mm + num(&e.cz)) };
            da = (fp1_x + e.ua * 1000.0, datum_zero_y + e.pa * 1000.0);
            db = (fp1_x + e.ub * 1000.0, datum_zero_y + e.pb * 1000.0);
            section_line = line_json(
                &format!("{base}SectionLine"),
                &format!("{name} Section Line"),
                fp1_x,
                datum_zero_y,
                fp1_x + e.pick_l * 1000.0,
                datum_zero_y,
                Z_FLAT_MM,
                3.0,
            );
            anchor = (fp1_x, image_zero);
            let (p1, p2) = (&item["p1_xy"], &item["p2_xy"]);
            p1mm = json!([num(at(p1, 0)) * 1000.0, num(at(p1, 1)) * 1000.0]);
            p2mm = json!([num(at(p2, 0)) * 1000.0, num(at(p2, 1)) * 1000.0]);
        }
        elements.push(json!({
            "name": name, "kind": kind(item),
            "image": image_json(&format!("{base}Image"), &format!("{name} Image"), &fp, cx, cy, Z_FLAT_MM, xs, ys),
            "datum_a": cross_json(format!("{base}DatumA"), format!("{name} Datum A"), da.0, da.1),
            "datum_b": cross_json(format!("{base}DatumB"), format!("{name} Datum B"), db.0, db.1),
            "section_line": section_line,
            "anchor_x": anchor.0, "anchor_y": anchor.1,
            "p1_xy_mm": p1mm, "p2_xy_mm": p2mm,
        }));
    }

    let z0_line = if verticals.is_empty() {
        J::Null
    } else {
        line_json("Z0Line", "Z0 Level", z0_x1, z0_y, z0_x2, z0_y, Z_FLAT_MM + Z_LINE_LIFT_MM, 2.0)
    };

    let mut anchors_out = Map::new();
    anchors_out.insert("scale".into(), json!(scale));
    if stored_pd.is_some() || !plans.is_empty() {
        anchors_out.insert("plan_datums".into(), json!([p1x, p1y, p2x, p2y]));
    }
    if have_stored_bands || !verts.is_empty() {
        anchors_out.insert("datum_zero_y".into(), json!(datum_zero_y));
        anchors_out.insert("image_zero".into(), json!(image_zero));
    }
    if zero_z != 0.0 {
        anchors_out.insert("zero_z_m".into(), json!(zero_z));
    }
    let present: std::collections::HashSet<String> = verts.iter().map(col_key).collect();
    let mut cols_out: Map<String, J> = stored_cols
        .iter()
        .filter(|(k, v)| !present.contains(*k) && v.is_object())
        .map(|(k, v)| (k.clone(), v.clone()))
        .collect();
    for e in &verts {
        cols_out.insert(col_key(e), json!({"x": e.fp1_x, "right": e.fp1_x + e.right_rel}));
    }
    if !cols_out.is_empty() {
        anchors_out.insert("columns".into(), J::Object(cols_out));
    }

    let mut out = json!({
        "project": proj_name, "elements": elements, "z0_line": z0_line,
        "arm": arm, "cross_offset": cross_offset, "anchors": anchors_out,
    });
    if zero_z != 0.0 {
        out["zero_z_m"] = json!(zero_z);
    }
    out
}

// ── CAD tile grid (geometry of compute_image_tiles; no file I/O) ─────────

pub fn decoded_bytes(w: u64, h: u64, mode: &str) -> u64 {
    let bpp = match mode {
        "L" | "1" => 1,
        "LA" => 2,
        _ => 4,
    };
    w * h * bpp
}

pub fn fits_cad_budget(w: u64, h: u64, mode: &str) -> bool {
    if w == 0 || h == 0 {
        return true;
    }
    decoded_bytes(w, h, mode) <= CAD_DECODE_BUDGET && w * h <= CAD_TEXTURE_PIXEL_BUDGET && w.max(h) <= CAD_TEXTURE_MAX_SIDE
}

/// Python `round(x)` (ties to even) as int.
fn py_round(x: f64) -> i64 {
    x.round_ties_even() as i64
}

/// `f"{v:.0f}"` of `_CAD_TILE_SIZE_MM / 1000` is always "5".
fn tile_m() -> String {
    crate::pyval::py_fixed(CAD_TILE_SIZE_MM / 1000.0, 0)
}

/// What `compute_image_tiles` decides for an image placement `img` (JSON,
/// as in compute_layout's "image") whose PNG is `w`x`h` px in PIL `mode`:
/// `{"mode": "whole"|"tiles"|"downsample", "tiles": [...], "warnings": [...]}`.
/// Each tile carries its pixel crop box `[left, top, right, bottom]`.
pub fn tile_geometry(img: &J, w: u64, h: u64, mode: &str, tile: bool) -> J {
    let (name, label) = (img["name"].as_str().unwrap_or(""), img["label"].as_str().unwrap_or(""));
    let (cx, cy) = (num(&img["cx"]), num(&img["cy"]));
    let (xsize, ysize) = (num(&img["xsize"]), num(&img["ysize"]));
    let whole = |warnings: Vec<String>, m: &str| {
        json!({"mode": m, "warnings": warnings, "tiles": [{
            "name": name, "label": label, "cx": img["cx"], "cy": img["cy"], "cz": img["cz"],
            "xsize": img["xsize"], "ysize": img["ysize"], "px_w": w, "px_h": h, "crop": null}]})
    };
    if fits_cad_budget(w, h, mode) {
        return whole(vec![], "whole");
    }
    if !tile {
        let byte_scale = (CAD_DECODE_BUDGET as f64 / decoded_bytes(w, h, mode) as f64).powf(0.5).min(1.0);
        let px_scale = (CAD_TEXTURE_PIXEL_BUDGET as f64 / (w * h) as f64).powf(0.5).min(1.0);
        let side_scale = (CAD_TEXTURE_MAX_SIDE as f64 / w.max(h) as f64).min(1.0);
        let s = if px_scale < byte_scale { px_scale } else { byte_scale };
        let s = s.min(side_scale);
        let nw = ((w as f64 * s) as u64).max(1);
        let nh = ((h as f64 * s) as u64).max(1);
        return json!({"mode": "downsample", "new_size": [nw, nh], "warnings": [], "tiles": []});
    }
    if xsize <= CAD_TILE_SIZE_MM && ysize <= CAD_TILE_SIZE_MM {
        return whole(
            vec![format!(
                "{label}: {w}x{h} exceeds what most CADs/FreeCAD can reliably display, and is already smaller than one {} m tile -- consider a coarser cell_size for this element.",
                tile_m()
            )],
            "whole",
        );
    }
    let mm_x = if w != 0 { xsize / w as f64 } else { 1.0 };
    let mm_y = if h != 0 { ysize / h as f64 } else { 1.0 };
    let world_left = cx - xsize / 2.0;
    let world_right = cx + xsize / 2.0;
    let world_top = cy + ysize / 2.0;
    let world_bottom = cy - ysize / 2.0;
    let col_lo = (world_left / CAD_TILE_SIZE_MM).floor() as i64;
    let col_hi = (world_right / CAD_TILE_SIZE_MM).ceil() as i64;
    let row_lo = (world_bottom / CAD_TILE_SIZE_MM).floor() as i64;
    let row_hi = (world_top / CAD_TILE_SIZE_MM).ceil() as i64;
    let clampi = |v: i64, hi: u64| v.clamp(0, hi as i64);
    let mut tiles = Vec::new();
    let mut warnings = Vec::new();
    let mut row_lattice = row_hi - 1;
    while row_lattice > row_lo - 1 {
        let row = row_hi - 1 - row_lattice;
        let crop_top_w = world_top.min((row_lattice + 1) as f64 * CAD_TILE_SIZE_MM);
        let crop_bottom_w = world_bottom.max(row_lattice as f64 * CAD_TILE_SIZE_MM);
        let top_px = clampi(py_round((world_top - crop_top_w) / mm_y), h);
        let bottom_px = clampi(py_round((world_top - crop_bottom_w) / mm_y), h);
        let crop_h = bottom_px - top_px;
        if crop_h > 0 {
            for col_lattice in col_lo..col_hi {
                let col = col_lattice - col_lo;
                let crop_left_w = world_left.max(col_lattice as f64 * CAD_TILE_SIZE_MM);
                let crop_right_w = world_right.min((col_lattice + 1) as f64 * CAD_TILE_SIZE_MM);
                let left_px = clampi(py_round((crop_left_w - world_left) / mm_x), w);
                let right_px = clampi(py_round((crop_right_w - world_left) / mm_x), w);
                let crop_w = right_px - left_px;
                if crop_w <= 0 {
                    continue;
                }
                if !fits_cad_budget(crop_w as u64, crop_h as u64, mode) {
                    warnings.push(format!(
                        "{label}: tile r{row_lattice}c{col_lattice} ({crop_w}x{crop_h}) still exceeds what most CADs/FreeCAD can reliably display even at the fixed {} m tile size -- consider a coarser cell_size for this element.",
                        tile_m()
                    ));
                }
                tiles.push(json!({
                    "name": format!("{name}R{row_lattice}C{col_lattice}"),
                    "label": format!("{label} ({row},{col})"),
                    "file_suffix": format!("_cadtile_r{row_lattice}_c{col_lattice}.png"),
                    "cx": world_left + (left_px + right_px) as f64 / 2.0 * mm_x,
                    "cy": world_top - (top_px + bottom_px) as f64 / 2.0 * mm_y,
                    "cz": img["cz"],
                    "xsize": crop_w as f64 * mm_x, "ysize": crop_h as f64 * mm_y,
                    "px_w": crop_w, "px_h": crop_h,
                    "crop": [left_px, top_px, right_px, bottom_px],
                }));
            }
        }
        row_lattice -= 1;
    }
    warnings.push(format!(
        "{label}: {w}x{h} exceeds what most CADs/FreeCAD can reliably display -- split into {}x{} lossless {} m tile(s) (<name>_cadtile_rX_cY.png); the full-resolution PNG is unchanged.",
        row_hi - row_lo,
        col_hi - col_lo,
        tile_m()
    ));
    json!({"mode": "tiles", "warnings": warnings, "tiles": tiles})
}

#[cfg(test)]
mod far_heights {
    use super::*;

    fn meta(z: f64, layout: Option<J>) -> J {
        let facade = json!({"type": "facade", "name": "Nord", "filepath": "/x/Nord.png", "p1_xy": [0.0, 0.0], "p2_xy": [10.0, 0.0],
            "u_min_m": 0.0, "u_max_m": 10.0, "v_min_m": z, "center_mm": [5000.0, 0.0, (z + 4.0) * 1000.0], "xsize_mm": 10000.0, "ysize_mm": 8000.0});
        let plan = json!({"type": "plan", "name": "EG", "filepath": "/x/EG.png", "center_mm": [5000.0, 5000.0, (z + 1.0) * 1000.0],
            "xsize_mm": 10000.0, "ysize_mm": 10000.0});
        let mut m = json!({"images": [plan, facade]});
        if let Some(l) = layout {
            m["layout"] = l;
        }
        m
    }

    fn facade_y(l: &J) -> f64 {
        num(&l["elements"][1]["image"]["cy"])
    }

    /// Absolute altitudes (no local zero altitude): the facade sits just
    /// above its zero line, as with local heights, not 694 m above it.
    #[test]
    fn facades_at_absolute_altitudes_sit_by_the_plans() {
        let local = compute_layout(&meta(0.0, None));
        let high = compute_layout(&meta(694.3, None));
        assert!(local.get("zero_z_m").is_none());
        assert_eq!(high["zero_z_m"], json!(694.0));
        assert_eq!(high["anchors"]["zero_z_m"], json!(694.0));
        let z0 = num(&high["z0_line"]["y1"]);
        assert!((facade_y(&high) - z0 - 4300.0).abs() < 1e-6, "{} {z0}", facade_y(&high));
        assert!((facade_y(&local) - num(&local["z0_line"]["y1"]) - 4000.0).abs() < 1e-6);
        // pinned: a later render lower down does not move the zero line
        let again = compute_layout(&meta(690.0, Some(high["anchors"].clone())));
        assert_eq!(again["zero_z_m"], json!(694.0));
    }
}
