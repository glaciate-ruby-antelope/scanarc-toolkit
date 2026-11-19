//! Port of `cloud2section/freecad_macro.py`'s `render_macro`: the .FCMacro
//! text for a computed layout (`layout::compute_layout` JSON) + optional
//! project. Byte-identical target: the golden files in tests/data and
//! `tests/test_rust_cli_macro.py`, which renders the same inputs both ways.
//!
//! The fixed preamble/epilogue (helper code that runs inside FreeCAD) is the
//! SAME resource file the Python app reads, so it cannot drift.
//!
//! Not ported yet: writing CAD tile / `_cadview` sidecar PNGs. An image that
//! needs them is refused (`MacroError::NeedsTiling`) rather than emitted
//! differently from Python.

use std::path::Path;

use serde_json::Value as J;
use toml::Value;

use crate::layout::{fits_cad_budget, ident, py_hypot, Z_FLAT_MM, Z_LINE_LIFT_MM};
use crate::project::{compute_drawing_numbers, origin_text_lines, z0_altitude_text, Project};
use crate::pyval::{py_fixed, py_float_repr, py_repr, py_repr_str, py_str, truthy};

const HEADER: &str = include_str!("../../cloud2section/resources/freecad_macro_header.txt");
const FOOTER: &str = include_str!("../../cloud2section/resources/freecad_macro_footer.txt");

const DEFAULT_SCALE: &str = "1:100";
const DRAFT_FONT_SIZE: f64 = 5.0;
const DRAFT_LINE_SPACING: f64 = 3.0;
const SECTION_TICK_LEN_MM: f64 = 1000.0;
const SECTION_TAG_PERP_MM: f64 = 160.0;
const SECTION_TAG_INWARD_MM: f64 = 170.0;
const SECTION_TAG_HALFWIDTH_MM: f64 = 185.0;
const SECTION_TAG_DROP_MM: f64 = 250.0;
const SECTION_TAG_FONT_MM: f64 = 3.5;
const ORIGIN_TEXT_X_MM: f64 = 400.0;
const ORIGIN_TEXT_Y_MM: f64 = 250.0;
const Z0_TEXT_LIFT_MM: f64 = 150.0;
const ANNOTATION_FONT_MM: f64 = SECTION_TAG_FONT_MM / 2.0;

#[derive(Debug)]
pub enum MacroError {
    NeedsTiling(String),
}

impl std::fmt::Display for MacroError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            MacroError::NeedsTiling(l) => write!(f, "{l}: oversized for CAD -- tile/cadview sidecars not ported to Rust yet"),
        }
    }
}

fn f3(v: f64) -> String {
    py_fixed(v, 3)
}
fn f1(v: f64) -> String {
    py_fixed(v, 1)
}
fn rs(s: &str) -> String {
    py_repr_str(s)
}
fn num(v: &J) -> f64 {
    match v {
        J::Number(n) => n.as_f64().unwrap_or(f64::NAN),
        J::Bool(b) => *b as i64 as f64,
        _ => f64::NAN,
    }
}
fn s<'a>(v: &'a J, k: &str) -> &'a str {
    v[k].as_str().unwrap_or("")
}

/// Python `repr(dict)` of str keys -> already-repr'd values.
fn dict_repr(items: &[(&str, String)]) -> String {
    format!("{{{}}}", items.iter().map(|(k, v)| format!("{}: {v}", rs(k))).collect::<Vec<_>>().join(", "))
}

fn list_repr(items: &[String]) -> String {
    format!("[{}]", items.iter().map(|x| rs(x)).collect::<Vec<_>>().join(", "))
}

/// `_section_letter`: trailing "X - X" (same letter twice, ASCII), else None.
fn section_letter(name: &str) -> Option<char> {
    let t: Vec<char> = name.trim().chars().collect();
    // pattern ([A-Za-z])\s*-\s*\1\s*$ searched anywhere: walk back from end.
    let mut i = t.len();
    while i > 0 && t[i - 1].is_whitespace() {
        i -= 1;
    }
    if i == 0 || !t[i - 1].is_ascii_alphabetic() {
        return None;
    }
    let letter = t[i - 1];
    i -= 1;
    while i > 0 && t[i - 1].is_whitespace() {
        i -= 1;
    }
    if i == 0 || t[i - 1] != '-' {
        return None;
    }
    i -= 1;
    while i > 0 && t[i - 1].is_whitespace() {
        i -= 1;
    }
    if i == 0 || t[i - 1] != letter {
        return None;
    }
    Some(letter)
}

/// `_scale_denominator`: int(scale.split(":")[1]), else 100.
fn scale_denominator(scale: &str) -> i64 {
    scale
        .split(':')
        .nth(1)
        .and_then(|p| p.trim().replace('_', "").parse::<i64>().ok())
        .unwrap_or(100)
}

/// `_split_postal_city`.
fn split_postal_city(town: &str) -> (String, String) {
    let t = town.trim();
    let mut parts = t.splitn(2, char::is_whitespace);
    let first = parts.next().unwrap_or("");
    if let Some(rest) = parts.next() {
        let rest = rest.trim_start();
        if !rest.is_empty() && first.chars().any(|c| c.is_numeric()) {
            return (first.to_string(), rest.to_string());
        }
    }
    (String::new(), t.to_string())
}

/// PIL `(size, mode)` from a PNG header, or None if missing/unreadable.
pub fn png_size_mode(path: &Path) -> Option<(u64, u64, &'static str)> {
    use std::io::Read;
    let mut f = std::fs::File::open(path).ok()?;
    let mut h = [0u8; 29];
    f.read_exact(&mut h).ok()?;
    if &h[..8] != b"\x89PNG\r\n\x1a\n" || &h[12..16] != b"IHDR" {
        return None;
    }
    let w = u32::from_be_bytes(h[16..20].try_into().unwrap()) as u64;
    let hh = u32::from_be_bytes(h[20..24].try_into().unwrap()) as u64;
    let (depth, ctype) = (h[24], h[25]);
    let mode = match (ctype, depth) {
        (0, 1) => "1",
        (0, 16) => "I;16",
        (0, _) => "L",
        (2, _) => "RGB",
        (3, _) => "P",
        (4, _) => "LA",
        (6, _) => "RGBA",
        _ => "RGBA",
    };
    Some((w, hh, mode))
}

struct Tile {
    name: String,
    label: String,
    filepath: String,
    cx: f64,
    cy: f64,
    cz: f64,
    xsize: f64,
    ysize: f64,
}

/// `compute_image_tiles` for the cases that need no sidecar files: missing
/// file, or an image that fits both CAD budgets.
fn image_tiles(img: &J) -> Result<Vec<Tile>, MacroError> {
    let fp = s(img, "filepath");
    let whole = || Tile {
        name: s(img, "name").into(),
        label: s(img, "label").into(),
        filepath: fp.into(),
        cx: num(&img["cx"]),
        cy: num(&img["cy"]),
        cz: num(&img["cz"]),
        xsize: num(&img["xsize"]),
        ysize: num(&img["ysize"]),
    };
    match png_size_mode(Path::new(fp)) {
        None => Ok(vec![whole()]),
        Some((w, h, mode)) if fits_cad_budget(w, h, mode) => Ok(vec![whole()]),
        Some(_) => Err(MacroError::NeedsTiling(s(img, "label").into())),
    }
}

const LAYER_LINES: [&str; 6] = [
    "_layer_datum = _upsert_layer('Datum', (0.0, 0.0, 0.0), 2.0, 'Solid')",
    "_layer_dashed = _upsert_layer('Line-dashed', (0.0, 0.0, 0.0), 2.0, 'Dashed')",
    "_layer_thin = _upsert_layer('Line-thin', (0.0, 0.0, 0.0), 2.0, 'Solid')",
    "_layer_thick = _upsert_layer('Line-thick', (0.0, 0.0, 0.0), 6.0, 'Solid')",
    "_layer_grey = _upsert_layer('Line-grey', (0.752941, 0.752941, 0.752941), 2.0, 'Solid')",
    "_layer_annotations = _upsert_layer('Annotations', (0.0, 0.0, 0.0), 2.0, 'Solid')",
];

fn section_marker_lines(plan: &J, elements: &[J], toprint: &str, include_section: &[(String, bool)]) -> Vec<String> {
    let mut out = Vec::new();
    let plan_base = ident(s(plan, "name"));
    let z = Z_FLAT_MM + Z_LINE_LIFT_MM;
    for el in elements {
        if s(el, "kind") != "section" || el["p1_xy_mm"].is_null() {
            continue;
        }
        let name = s(el, "name");
        let sec_base = ident(name);
        let key = |suffix: &str| rs(&format!("{plan_base}{sec_base}{suffix}"));
        let included = include_section.iter().rev().find(|(n, _)| n == name).map(|x| x.1).unwrap_or(false);
        if !included {
            out.push(format!("_remove_obj({})", key("TickP1")));
            out.push(format!("_remove_obj({})", key("TickP2")));
            out.push(format!("_remove_by_key({})", key("LabelP1")));
            out.push(format!("_remove_by_key({})", key("LabelP2")));
            continue;
        }
        let (x1, y1) = (num(&el["p1_xy_mm"][0]), num(&el["p1_xy_mm"][1]));
        let (x2, y2) = (num(&el["p2_xy_mm"][0]), num(&el["p2_xy_mm"][1]));
        let (dx, dy) = (x2 - x1, y2 - y1);
        let h = py_hypot(dx, dy);
        let length = if h != 0.0 { h } else { 1.0 };
        let (ux, uy) = (dx / length, dy / length);
        let (fx, fy) = (-uy, ux);
        let t1x = x1 + ux * SECTION_TICK_LEN_MM;
        let t1y = y1 + uy * SECTION_TICK_LEN_MM;
        let t2x = x2 - ux * SECTION_TICK_LEN_MM;
        let t2y = y2 - uy * SECTION_TICK_LEN_MM;
        out.push(format!(
            "_nest({toprint}, _upsert_line({}, {}, {}, {}, {}, {}, {}))",
            key("TickP1"),
            rs(&format!("{name} Section Tick P1")),
            f3(x1),
            f3(y1),
            f3(t1x),
            f3(t1y),
            f1(z)
        ));
        out.push(format!("_assign_layer(_layer_datum, _get_obj({}))", key("TickP1")));
        out.push(format!(
            "_nest({toprint}, _upsert_line({}, {}, {}, {}, {}, {}, {}))",
            key("TickP2"),
            rs(&format!("{name} Section Tick P2")),
            f3(x2),
            f3(y2),
            f3(t2x),
            f3(t2y),
            f1(z)
        ));
        out.push(format!("_assign_layer(_layer_datum, _get_obj({}))", key("TickP2")));
        if let Some(letter) = section_letter(name) {
            let mut l1x = x1 + ux * SECTION_TAG_INWARD_MM + fx * SECTION_TAG_PERP_MM;
            let mut l1y = y1 + uy * SECTION_TAG_INWARD_MM + fy * SECTION_TAG_PERP_MM;
            let mut l2x = x2 - ux * SECTION_TAG_INWARD_MM + fx * SECTION_TAG_PERP_MM;
            let mut l2y = y2 - uy * SECTION_TAG_INWARD_MM + fy * SECTION_TAG_PERP_MM;
            if fx < 0.0 {
                l1x -= SECTION_TAG_HALFWIDTH_MM;
                l2x -= SECTION_TAG_HALFWIDTH_MM;
            }
            if fy < 0.0 {
                l1y -= SECTION_TAG_DROP_MM;
                l2y -= SECTION_TAG_DROP_MM;
            }
            let lr = rs(&letter.to_string());
            out.push(format!(
                "_nest({toprint}, _upsert_text({}, {}, {lr}, {}, {}, {}))",
                key("LabelP1"),
                rs(&format!("{name} Label P1")),
                f3(l1x),
                f3(l1y),
                f1(z)
            ));
            out.push(format!("_assign_layer(_layer_datum, _find_by_key_any({}))", key("LabelP1")));
            out.push(format!(
                "_nest({toprint}, _upsert_text({}, {}, {lr}, {}, {}, {}))",
                key("LabelP2"),
                rs(&format!("{name} Label P2")),
                f3(l2x),
                f3(l2y),
                f1(z)
            ));
            out.push(format!("_assign_layer(_layer_datum, _find_by_key_any({}))", key("LabelP2")));
        }
    }
    out
}

/// Last-wins name lookup (Python dict built from a list comprehension).
fn lookup<'a, T>(items: &'a [(String, T)], name: &str) -> Option<&'a T> {
    items.iter().rev().find(|(n, _)| n == name).map(|(_, v)| v)
}

/// `render_macro(layout, warnings, proj, template_variants)`.
/// `resources_dir` is where the bundled title-block SVGs live (Python:
/// the installed package's resources/ folder) -- only used when pages are
/// on and no variant is given.
pub fn render_macro(
    layout: &J,
    proj: Option<&Project>,
    template_variants: Option<(&str, &str)>, // (plan, other)
    resources_dir: &Path,
) -> Result<String, MacroError> {
    let elements: Vec<J> = layout["elements"].as_array().cloned().unwrap_or_default();
    let project_label = s(layout, "project");
    let page_template: Option<String> = proj.and_then(|p| {
        p.page_template.as_ref().map(|ps| {
            resources_dir.join(crate::project::bundled_template_file(ps)).to_string_lossy().into_owned()
        })
    });
    let tile_big_png = proj.map(|p| p.tile_big_png).unwrap_or(false);
    let _ = tile_big_png; // only matters once sidecar writing is ported

    type Kinded<T> = [(&'static str, Vec<(String, T)>); 3];
    let empty = || -> Kinded<bool> { [("plan", vec![]), ("facade", vec![]), ("section", vec![])] };
    let (numbers, include_by, building_by, title_by, scale): (J, Kinded<bool>, Kinded<String>, Kinded<String>, String);
    match (&page_template, proj) {
        (Some(_), Some(p)) => {
            numbers = J::Object(compute_drawing_numbers(p));
            let sec = |v: &[crate::project::SectionDef], f: &dyn Fn(&crate::project::SectionDef) -> (String, bool)| v.iter().map(f).collect::<Vec<_>>();
            include_by = [
                ("plan", p.plans.iter().map(|e| (e.name.clone(), e.include_layout)).collect()),
                ("facade", sec(&p.facades, &|e| (e.name.clone(), e.include_layout))),
                ("section", sec(&p.sections, &|e| (e.name.clone(), e.include_layout))),
            ];
            building_by = [
                ("plan", p.plans.iter().map(|e| (e.name.clone(), e.building.clone())).collect()),
                ("facade", p.facades.iter().map(|e| (e.name.clone(), e.building.clone())).collect()),
                ("section", p.sections.iter().map(|e| (e.name.clone(), e.building.clone())).collect()),
            ];
            title_by = [
                ("plan", p.plans.iter().map(|e| (e.name.clone(), e.title.clone())).collect()),
                ("facade", p.facades.iter().map(|e| (e.name.clone(), e.title.clone())).collect()),
                ("section", p.sections.iter().map(|e| (e.name.clone(), e.title.clone())).collect()),
            ];
            scale = if truthy(&p.scale) { py_str(&p.scale) } else { DEFAULT_SCALE.into() };
        }
        _ => {
            numbers = serde_json::json!({"plan": {}, "facade": {}, "section": {}});
            include_by = empty();
            building_by = [("plan", vec![]), ("facade", vec![]), ("section", vec![])];
            title_by = [("plan", vec![]), ("facade", vec![]), ("section", vec![])];
            scale = DEFAULT_SCALE.into();
        }
    }
    let kind_of = |k: &str| match k {
        "plan" => 0,
        "facade" => 1,
        _ => 2,
    };
    let scale_denom = scale_denominator(&scale);
    let line_width = match scale.as_str() {
        "1:50" => 0.1,
        _ => 0.05,
    };
    let paper_size = match proj {
        Some(p) if truthy(&p.paper_size) => py_str(&p.paper_size),
        _ => "A3".into(),
    };
    let (dvx, dvy) = if paper_size == "A1" { (390.5, 297.0) } else { (180.0, 150.0) };
    let origin_lines = proj.map(origin_text_lines).unwrap_or_default();
    let z0_text = proj.and_then(z0_altitude_text);

    let header = HEADER
        .replace("{datum_r}", &f1(num(&layout["arm"])))
        .replace("{tag_h}", &f1(SECTION_TAG_FONT_MM))
        .replace("{tag_mult}", &scale_denom.to_string())
        .replace("{font_size}", &py_fixed(DRAFT_FONT_SIZE, 2))
        .replace("{line_spacing}", &py_fixed(DRAFT_LINE_SPACING, 2))
        .replace("{z_lift}", &f1(Z_LINE_LIFT_MM))
        .replace("{draft_view_x}", &f1(dvx))
        .replace("{draft_view_y}", &f1(dvy));
    let n_el = elements.len();
    let mut lines: Vec<String> = vec![header];
    lines.push(format!("_progress = _Progress({})", n_el + 2));
    lines.push("_progress.step('Site / Building / layers…')".into());
    lines.push(String::new());

    let town = proj.map(|p| py_str(&p.project_town)).unwrap_or_default();
    let (postal, city) = split_postal_city(&town);
    let mut site: Vec<(&str, String)> = vec![
        ("Address", proj.map(|p| py_repr(&p.project_street)).unwrap_or_else(|| rs(""))),
        ("PostalCode", rs(&postal)),
        ("City", rs(&city)),
    ];
    let (oe, on) = (proj.and_then(|p| p.origin_e), proj.and_then(|p| p.origin_n));
    if let Some(e) = oe {
        site.push(("OriginE", rs(&f3(e))));
    }
    if let Some(n) = on {
        site.push(("OriginN", rs(&f3(n))));
    }
    lines.push("# ── Site > Building".into());
    lines.push(format!("_site = _upsert_site('Site', {})", dict_repr(&site)));
    if let Some(el) = proj.and_then(|p| p.origin_elevation) {
        lines.push("try:".into());
        lines.push(format!("    _site.Elevation = {}  # mm", py_float_repr(el * 1000.0)));
        lines.push("except Exception:".into());
        lines.push("    pass".into());
    }
    if let (Some(e), Some(n)) = (oe, on) {
        let (lat, lon) = crate::project::lv95_to_wgs84(e, n);
        lines.push("try:".into());
        lines.push(format!("    _site.Latitude = {}", py_fixed(lat, 6)));
        lines.push(format!("    _site.Longitude = {}", py_fixed(lon, 6)));
        lines.push("except Exception:".into());
        lines.push("    pass".into());
    }
    let north_deg = proj.map(|p| p.north_deg).unwrap_or(0.0);
    if north_deg % 360.0 != 0.0 {
        lines.push("try:".into());
        lines.push(format!("    _site.Declination = {}", py_float_repr(north_deg)));
        lines.push("except Exception:".into());
        lines.push("    pass".into());
    }
    let building_label = match proj {
        Some(p) if truthy(&p.project_code) => py_repr(&p.project_code),
        _ => rs(project_label),
    };
    let pv = |f: fn(&Project) -> &Value| proj.map(|p| py_repr(f(p))).unwrap_or_else(|| rs(""));
    let binfo = vec![
        ("ProjectCode", pv(|p| &p.project_code)),
        ("ProjectTitle", pv(|p| &p.project_title)),
        ("BuildingName", rs("")),
        ("OwnerLabel", pv(|p| &p.owner_label)),
        ("OwnerName", pv(|p| &p.owner_name)),
        ("OwnerAddress1", pv(|p| &p.owner_address1)),
        ("OwnerAddress2", pv(|p| &p.owner_address2)),
        ("PlanType", pv(|p| &p.plan_type)),
        ("DrawnBy", pv(|p| &p.drawn_by)),
        ("DrawnDate", pv(|p| &p.drawn_date)),
    ];
    lines.push(format!("_building = _upsert_building({building_label}, {}, {})", rs(project_label), dict_repr(&binfo)));
    lines.push("_nest(_site, _building)".into());
    lines.push(String::new());

    lines.push("# ── Standard drawing layers (ready to file traced content into)".into());
    lines.extend(LAYER_LINES.iter().map(|l| l.to_string()));
    lines.push(String::new());

    let folders = [
        ("plan", "FolderPlans", "10 Plans", "_folder_plans"),
        ("facade", "FolderFacades", "20 Facades", "_folder_facades"),
        ("section", "FolderSections", "30 Sections", "_folder_sections"),
    ];
    lines.push("# ── Type groups under the Building (Plans / Facades / Sections)".into());
    for (t, gname, glabel, gvar) in folders {
        if elements.iter().any(|e| s(e, "kind") == t) {
            lines.push(format!("{gvar} = _upsert_group({}, {})", rs(gname), rs(glabel)));
            lines.push(format!("_nest(_building, {gvar})"));
        }
    }
    lines.push(String::new());
    if page_template.is_some() {
        lines.push("_layout = _upsert_group('Layout', 'Layout')".into());
        lines.push(String::new());
    }

    for (i, el) in elements.iter().enumerate() {
        let (name, kind) = (s(el, "name"), s(el, "kind"));
        let k = kind_of(kind);
        let (img, da, db, sl) = (&el["image"], &el["datum_a"], &el["datum_b"], &el["section_line"]);
        let base = ident(name);
        let include_layout = *lookup(&include_by[k].1, name).unwrap_or(&false);
        let number: Option<i64> = if include_layout { numbers[kind][name].as_i64() } else { None };
        let level_label = match number {
            Some(n) => format!("{n} {name}"),
            None => name.to_string(),
        };
        let title = lookup(&title_by[k].1, name).filter(|t| !t.is_empty()).cloned().unwrap_or_else(|| name.into());
        let number_repr = number.map(|n| n.to_string()).unwrap_or_else(|| "None".into());

        lines.push(format!("# ── {name}"));
        lines.push(format!("_progress.step({})", rs(&format!("{name} ({}/{n_el})…", i + 1))));
        lines.push(format!(
            "_level, _level_created = _upsert_level({}, {}, {}, storey={}, plan_number={number_repr}, plan_name={})",
            rs(&base),
            rs(&level_label),
            rs(name),
            if kind == "plan" { "True" } else { "False" },
            rs(&title)
        ));
        let tiles = image_tiles(img)?;
        let tiles_lit = tiles
            .iter()
            .map(|t| {
                format!(
                    "({}, {}, {}, {}, {}, {}, {}, {})",
                    rs(&t.name),
                    rs(&t.label),
                    rs(&t.filepath),
                    f3(t.cx),
                    f3(t.cy),
                    f1(t.cz),
                    f3(t.xsize),
                    f3(t.ysize)
                )
            })
            .collect::<Vec<_>>()
            .join(", ");
        lines.push(format!("_img = _upsert_image_tiles({}, {}, [{tiles_lit}])", rs(s(img, "name")), rs(s(img, "label"))));
        let north_arg = if kind == "plan" { format!(", north_deg={}", py_float_repr(north_deg)) } else { String::new() };
        let sl_arg = if sl.is_null() {
            String::new()
        } else {
            format!(", section_line=({}, {}, {}, {})", f3(num(&sl["x1"])), f3(num(&sl["y1"])), f3(num(&sl["x2"])), f3(num(&sl["y2"])))
        };
        lines.push(format!(
            "_datum = _upsert_datum_pair({}, {}, {}, {}, {}, {}, {}{north_arg}{sl_arg})",
            rs(&format!("{base}Datum")),
            rs(&format!("{name} Datum")),
            f3(num(&da["cx"])),
            f3(num(&da["cy"])),
            f3(num(&db["cx"])),
            f3(num(&db["cy"])),
            f1(num(&da["cz"]))
        ));
        lines.push("_assign_layer(_layer_datum, _datum)".into());
        lines.push("_nest(_level, _img, _datum)".into());
        if !sl.is_null() {
            lines.push(format!("_remove_obj({})", rs(s(sl, "name"))));
        }
        if kind == "plan" {
            let origin_key = format!("{base}OriginText");
            if !origin_lines.is_empty() {
                lines.push(format!(
                    "_origin_txt = _upsert_text({}, {}, {}, {}, {}, {}, tag_h={})",
                    rs(&origin_key),
                    rs(&format!("{name} Origin")),
                    list_repr(&origin_lines),
                    f3(ORIGIN_TEXT_X_MM),
                    f3(ORIGIN_TEXT_Y_MM),
                    f1(Z_FLAT_MM + Z_LINE_LIFT_MM),
                    py_float_repr(ANNOTATION_FONT_MM)
                ));
                lines.push("_assign_layer(_layer_datum, _origin_txt)".into());
                lines.push("_nest(_level, _origin_txt)".into());
            } else {
                lines.push(format!("_remove_by_key({})", rs(&origin_key)));
            }
        }
        if let (Some(tpl), Some(p), true) = (&page_template, proj, include_layout) {
            let n = number_repr.clone();
            let plan_nr = format!("{} {n} {name} {paper_size} {scale}", py_str(&p.project_code)).trim().replace(':', "-");
            let building = lookup(&building_by[k].1, name).cloned().unwrap_or_default();
            let texts = vec![
                ("ProjectName", py_repr(&p.project_title)),
                ("ProjectStreet", py_repr(&p.project_street)),
                ("ProjectTown", py_repr(&p.project_town)),
                ("OwnerLabel", py_repr(&p.owner_label)),
                ("OwnerName", py_repr(&p.owner_name)),
                ("OwnerAddress1", py_repr(&p.owner_address1)),
                ("OwnerAddress2", py_repr(&p.owner_address2)),
                ("BuildingName", rs(&building)),
                ("PlanName", rs(&title)),
                ("PlanType", py_repr(&p.plan_type)),
                (
                    "DrawnInfo",
                    rs(format!("Gezeichnet von {} {}", py_str(&p.drawn_by), py_str(&p.drawn_date)).trim()),
                ),
                ("Scale", rs(&scale)),
                ("PlanNr", rs(&plan_nr)),
            ];
            lines.push(format!("_toprint = _upsert_group({}, {})", rs(&format!("{base}ToPrint")), rs(&format!("{n} to print"))));
            lines.push("_nest(_level, _toprint)".into());
            if kind == "plan" {
                lines.extend(section_marker_lines(el, &elements, "_toprint", &include_by[2].1));
            }
            let page_tpl = match template_variants {
                Some((plan, other)) => {
                    let v = if kind == "plan" { plan } else { other };
                    if v.is_empty() { tpl.clone() } else { v.to_string() }
                }
                None => tpl.clone(),
            };
            lines.push(format!(
                "_page = _upsert_page({}, {}, {}, {})",
                rs(&format!("{base}Page")),
                rs(&plan_nr),
                rs(&page_tpl),
                dict_repr(&texts)
            ));
            lines.push("_nest(_layout, _page)".into());
            lines.push(format!(
                "_upsert_draft_view({}, _page, _toprint, {}, {})",
                rs(&format!("{base}DraftView")),
                py_float_repr(1.0 / scale_denom as f64),
                py_float_repr(line_width)
            ));
            lines.push(format!("_remove_obj({})", rs(&format!("{base}PageImage"))));
            lines.push(format!("_remove_obj({})", rs(&format!("{base}PrintFrame"))));
        }
        lines.push(format!("_nest({}, _level)", folders[k].3));
        lines.push(String::new());
    }

    let mut keys: Vec<String> = elements.iter().map(|e| format!("{}Datum", ident(s(e, "name")))).collect();
    keys.sort();
    keys.dedup();
    lines.push("# ── Prune Datum objects for elements no longer in the project".into());
    lines.push(format!("_prune_stale_datums({})", list_repr(&keys)));
    lines.push(String::new());

    let z0 = &layout["z0_line"];
    if !z0.is_null() {
        let (x1, y1, x2, y2, z) = (num(&z0["x1"]), num(&z0["y1"]), num(&z0["x2"]), num(&z0["y2"]), num(&z0["z"]));
        lines.push("# ── Z0 Level: global Z=0 reference line (runs across the image band)".into());
        lines.push(format!("_z0 = _upsert_line('Z0Line', 'Z0 Level', {}, {}, {}, {}, {})", f3(x1), f3(y1), f3(x2), f3(y2), f1(z)));
        lines.push("_assign_layer(_layer_datum, _z0)".into());
        lines.push("_nest(_building, _z0)".into());
        match &z0_text {
            Some(t) => {
                lines.push(format!(
                    "_z0txt = _upsert_text('Z0Text', 'Z0 Altitude', {}, {}, {}, {}, tag_h={})",
                    rs(t),
                    f3(x1),
                    f3(y1 + Z0_TEXT_LIFT_MM),
                    f1(z),
                    py_float_repr(ANNOTATION_FONT_MM)
                ));
                lines.push("_assign_layer(_layer_datum, _z0txt)".into());
                lines.push("_nest(_building, _z0txt)".into());
            }
            None => lines.push("_remove_by_key('Z0Text')".into()),
        }
        lines.push(String::new());
    }
    if page_template.is_some() {
        lines.push("_nest(_building, _layout)".into());
        lines.push(String::new());
    }
    lines.push(FOOTER.replace("{n}", &n_el.to_string()));
    Ok(lines.join("\n"))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn section_letters() {
        assert_eq!(section_letter("Schnitt A - A"), Some('A'));
        assert_eq!(section_letter("B-B "), Some('B'));
        assert_eq!(section_letter("A - B"), None);
        assert_eq!(section_letter("AA"), None);
        assert_eq!(section_letter("x a  -  a"), Some('a'));
    }

    #[test]
    fn postal_city() {
        assert_eq!(split_postal_city(" 8000 Zürich "), ("8000".into(), "Zürich".into()));
        assert_eq!(split_postal_city("Beta town"), ("".into(), "Beta town".into()));
        assert_eq!(split_postal_city("Zürich"), ("".into(), "Zürich".into()));
    }
}
