//! Port of `cloud2section/project.py`: TOML loader + project rules
//! (identities, drawing numbers, georeference transform, annotation texts).
//!
//! Bit-for-bit target: `tests/test_rust_cli_project.py` (tag `last-python`) dumps the same
//! project from both implementations (`c2s dump-project`) and compares,
//! including the exact first error for broken files. Values Python passes
//! through untouched (`s.get("cell_size")` ...) stay raw TOML values here so
//! int-vs-float and odd types survive exactly as Python keeps them.

use std::collections::HashMap;
use std::path::{Component, Path, PathBuf};

use serde_json::{json, Map, Value as J};
use toml::Value;

use crate::pyval::{py_fixed, py_float, py_int, py_repr, py_repr_str, py_str, truthy};

pub const PLAN_TYPES: [&str; 6] = [
    "Gebäudeaufnahme", "Vorstudien", "Projektierung", "Ausschreibung", "Realisierung", "Bewirtschaftung",
];
pub const SCALE_OPTIONS: [&str; 2] = ["1:100", "1:50"];
pub const OWNER_LABEL_OPTIONS: [&str; 5] =
    ["Bauherr", "Bauherrschaft", "Auftraggeber", "Eigentümer", "Grundeigentümer"];
pub const PAPER_SIZE_OPTIONS: [&str; 2] = ["A3", "A1"];
pub const BUILTIN_TEMPLATE_SENTINEL: &str = "<built-in>";
pub const CELL_SIZE_OPTIONS_MM: [u32; 6] = [2, 3, 4, 5, 7, 10];

/// A Python exception: its type name and `str(e)`.
#[derive(Debug, Clone, PartialEq)]
pub struct PyError {
    pub kind: &'static str,
    pub msg: String,
}

impl PyError {
    fn value(msg: impl Into<String>) -> Self {
        Self { kind: "ValueError", msg: msg.into() }
    }
    fn key(k: &str) -> Self {
        Self { kind: "KeyError", msg: py_repr_str(k) }
    }
    fn type_(msg: impl Into<String>) -> Self {
        Self { kind: "TypeError", msg: msg.into() }
    }
    fn index() -> Self {
        Self { kind: "IndexError", msg: "list index out of range".into() }
    }
}

impl std::fmt::Display for PyError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "{}: {}", self.kind, self.msg)
    }
}

type R<T> = Result<T, PyError>;

fn conv<T>(r: Result<T, String>) -> R<T> {
    // float()/int() failures: ValueError for a bad literal, TypeError for a bad type.
    r.map_err(|m| {
        if m.contains("argument must be") {
            PyError::type_(m)
        } else {
            PyError::value(m)
        }
    })
}

fn get<'a>(t: &'a toml::Table, k: &str) -> R<&'a Value> {
    t.get(k).ok_or_else(|| PyError::key(k))
}

fn as_table<'a>(v: &'a Value, what: &str) -> R<&'a toml::Table> {
    v.as_table().ok_or_else(|| PyError::type_(format!("{what}: expected a table")))
}

fn py_len(v: &Value) -> R<usize> {
    match v {
        Value::Array(a) => Ok(a.len()),
        Value::Table(t) => Ok(t.len()),
        Value::String(s) => Ok(s.chars().count()),
        other => Err(PyError::type_(format!(
            "object of type '{}' has no len()",
            crate::pyval::py_type_name(other)
        ))),
    }
}

/// Python `a >= b` for the values TOML gives (numbers, strings, bools).
fn py_ge(a: &Value, b: &Value) -> R<bool> {
    let num = |v: &Value| match v {
        Value::Integer(i) => Some(*i as f64),
        Value::Float(f) => Some(*f),
        Value::Boolean(x) => Some(*x as i64 as f64),
        _ => None,
    };
    match (a, b) {
        (Value::Integer(x), Value::Integer(y)) => Ok(x >= y),
        (Value::String(x), Value::String(y)) => Ok(x >= y),
        _ => match (num(a), num(b)) {
            (Some(x), Some(y)) => Ok(x >= y),
            _ => Err(PyError::type_(format!(
                "'>=' not supported between instances of '{}' and '{}'",
                crate::pyval::py_type_name(a),
                crate::pyval::py_type_name(b)
            ))),
        },
    }
}

/// A raw TOML value as the JSON Python's `json.dumps` would write for the
/// same Python object (non-finite floats as strings, both sides).
pub fn to_json(v: &Value) -> J {
    match v {
        Value::String(s) => J::String(s.clone()),
        Value::Integer(i) => json!(i),
        Value::Float(f) => float_json(*f),
        Value::Boolean(b) => J::Bool(*b),
        Value::Datetime(d) => J::String(d.to_string()),
        Value::Array(a) => J::Array(a.iter().map(to_json).collect()),
        Value::Table(t) => J::Object(t.iter().map(|(k, v)| (k.clone(), to_json(v))).collect()),
    }
}

pub fn float_json(f: f64) -> J {
    if f.is_finite() {
        json!(f)
    } else {
        J::String(crate::pyval::py_float_repr(f))
    }
}

fn opt_json(v: Option<&Value>) -> J {
    v.map(to_json).unwrap_or(J::Null)
}

// ── Data model ──────────────────────────────────────────────────────────

#[derive(Debug, Clone)]
pub struct CloudDef {
    pub name: String,
    pub path: PathBuf,
}

#[derive(Debug, Clone)]
pub struct SectionDef {
    pub name: String,  // identity (see qualified_names)
    pub title: String, // name as written in the TOML
    pub points: [[f64; 2]; 2],
    pub slab_depth: Option<Value>,
    pub cell_size: Option<Value>,
    pub n_voxel_layers: Option<Value>,
    pub render_mode: Option<Value>,
    pub point_size: Option<Value>,
    pub cut_point_size: Option<Value>,
    pub w_front: Option<Value>,
    pub w_back: Option<Value>,
    pub clouds: Option<Vec<String>>,
    pub cloud_point_sizes: Option<Vec<(String, i64)>>,
    pub include_layout: bool,
    pub drawing_number: Option<i64>,
    pub building: String,
}

#[derive(Debug, Clone)]
pub struct PlanRegionDef {
    pub name: Value,
    pub points: [Value; 2], // `list(r["points"][i])`: raw, like Python
    pub z_bottom: f64,
    pub z_top: f64,
    pub angle_deg: f64,
    /// cut line height inside the rectangle; None = the plan's
    pub cut_z: Option<f64>,
}

#[derive(Debug, Clone)]
pub struct PlanDef {
    pub name: String,
    pub title: String,
    pub z_bottom: f64,
    pub z_top: f64,
    /// cut line height; None = no cut line (unless a region has one)
    pub cut_z: Option<f64>,
    pub cut_point_size: Option<Value>,
    pub cell_size: Option<Value>,
    pub n_voxel_layers: Option<Value>,
    pub render_mode: Option<Value>,
    pub point_size: Option<Value>,
    pub clouds: Option<Vec<String>>,
    pub cloud_point_sizes: Option<Vec<(String, i64)>>,
    pub include_layout: bool,
    pub drawing_number: Option<i64>,
    pub building: String,
    pub regions: Vec<PlanRegionDef>,
}

#[derive(Debug, Clone)]
pub struct Project {
    pub name: Value,
    pub clouds: Vec<CloudDef>,
    pub output_dir: PathBuf,
    pub cell_size: f64,
    pub slab_depth: f64,
    pub n_voxel_layers: i64,
    pub facades: Vec<SectionDef>,
    pub sections: Vec<SectionDef>,
    pub plans: Vec<PlanDef>,
    pub render_mode: Value,
    pub point_size: i64,
    pub padding: f64,
    pub transparent_background: bool,
    pub dark_background: bool,
    pub tile_big_png: bool,
    /// `Some(paper_size)` = pages on, bundled template for that paper size.
    pub page_template: Option<Value>,
    pub project_code: Value,
    pub project_street: Value,
    pub project_town: Value,
    pub owner_name: Value,
    pub owner_address1: Value,
    pub owner_address2: Value,
    pub owner_label: Value,
    pub project_title: Value,
    pub plan_type: Value,
    pub drawn_by: Value,
    pub drawn_date: Value,
    pub scale: Value,
    pub paper_size: Value,
    pub origin_e: Option<f64>,
    pub origin_n: Option<f64>,
    pub origin_elevation: Option<f64>,
    pub north_deg: f64,
    /// The project's own folder ("<toml stem> ScanArc toolkit"), when the TOML
    /// names one (`files = ...`): exports and panoramas go there.
    pub files_dir: Option<PathBuf>,
    /// The office making the drawings (`[office]`; empty when absent).
    pub office: crate::office::Office,
    /// The TOML's folder: the office's title block paths are relative to it.
    pub base_dir: PathBuf,
}

// ── Name rules ──────────────────────────────────────────────────────────

/// `project.name_key`: alphanumerics only (FreeCAD object-name rule), or
/// "Item". (`char::is_alphanumeric` ~ Python `str.isalnum`; they differ only
/// on a few combining marks.)
pub fn name_key(name: &str) -> String {
    let k: String = name.chars().filter(|c| c.is_alphanumeric()).collect();
    if k.is_empty() {
        "Item".into()
    } else {
        k
    }
}

/// `project.duplicate_names`: groups (2+) of colliding `(kind, name)`.
pub fn duplicate_names(named: &[(String, String)]) -> Vec<Vec<(String, String)>> {
    let mut order: Vec<String> = Vec::new();
    let mut groups: HashMap<String, Vec<(String, String)>> = HashMap::new();
    for (kind, name) in named {
        let k = name_key(name);
        if !groups.contains_key(&k) {
            order.push(k.clone());
        }
        groups.entry(k).or_default().push((kind.clone(), name.clone()));
    }
    order.into_iter().filter_map(|k| groups.remove(&k)).filter(|g| g.len() > 1).collect()
}

/// `project.qualified_names`.
pub fn qualified_names(elems: &[(String, String)]) -> Vec<String> {
    let mut counts: HashMap<String, usize> = HashMap::new();
    for (name, _) in elems {
        *counts.entry(name_key(name)).or_default() += 1;
    }
    elems
        .iter()
        .map(|(name, building)| {
            let b = building.trim();
            if !b.is_empty() && !name.is_empty() && counts[&name_key(name)] > 1 {
                format!("{b} {name}")
            } else {
                name.clone()
            }
        })
        .collect()
}

pub type Numbers = Map<String, J>; // {"plan": {name: n}, "facade": {...}, "section": {...}}

/// `project.compute_drawing_numbers_from_lists` (dict insertion order kept:
/// re-assigning an existing name keeps its first position, like Python).
pub fn compute_drawing_numbers_from_lists(
    plans: &[(String, bool, Option<i64>)],
    facades: &[(String, bool, Option<i64>)],
    sections: &[(String, bool, Option<i64>)],
) -> Numbers {
    let kinds: [(&str, &[(String, bool, Option<i64>)], i64); 3] =
        [("plan", plans, 100), ("facade", facades, 200), ("section", sections, 300)];
    let mut numbers: HashMap<&str, Map<String, J>> = HashMap::new();
    for (kind, items, base) in kinds {
        let m = numbers.entry(kind).or_default();
        let mut n = base;
        for (name, include, ov) in items {
            if *include {
                match ov {
                    Some(o) => m.insert(name.clone(), json!(o)),
                    None => {
                        let r = m.insert(name.clone(), json!(n));
                        n += 1;
                        r
                    }
                };
            }
        }
    }
    let mut shelf = 900;
    for kind in ["facade", "section", "plan"] {
        let items = kinds.iter().find(|k| k.0 == kind).unwrap().1;
        let m = numbers.get_mut(kind).unwrap();
        for (name, include, ov) in items {
            if !*include {
                match ov {
                    Some(o) => {
                        m.insert(name.clone(), json!(o));
                    }
                    None => {
                        m.insert(name.clone(), json!(shelf));
                        shelf += 1;
                    }
                }
            }
        }
    }
    let mut out = Map::new();
    for kind in ["plan", "facade", "section"] {
        out.insert(kind.into(), J::Object(numbers.remove(kind).unwrap()));
    }
    out
}

pub fn compute_drawing_numbers(p: &Project) -> Numbers {
    let s = |v: &[SectionDef]| v.iter().map(|e| (e.name.clone(), e.include_layout, e.drawing_number)).collect::<Vec<_>>();
    let plans: Vec<_> = p.plans.iter().map(|e| (e.name.clone(), e.include_layout, e.drawing_number)).collect();
    compute_drawing_numbers_from_lists(&plans, &s(&p.facades), &s(&p.sections))
}

// ── Georeference ────────────────────────────────────────────────────────

#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Transform {
    pub translate: [f64; 3],
    pub rotate_ccw_deg: f64,
}

impl Transform {
    pub fn is_identity(&self) -> bool {
        self.translate == [0.0, 0.0, 0.0] && self.rotate_ccw_deg == 0.0
    }
}

/// `project.is_georeferenced`.
pub fn is_georeferenced(bbox_xy: Option<[f64; 4]>, tol_m: f64) -> bool {
    match bbox_xy {
        None => false,
        Some([x0, y0, x1, y1]) => !(x0 - tol_m <= 0.0 && 0.0 <= x1 + tol_m && y0 - tol_m <= 0.0 && 0.0 <= y1 + tol_m),
    }
}

/// How far (m) a cloud's bounds may miss the origin and still count as local.
pub const GEO_TOL_M: f64 = 1000.0;

/// World -> local: the origin is subtracted only for a georeferenced cloud,
/// the alignment rotation always applies.
pub fn world_transform(origin: [Option<f64>; 3], north_deg: f64, georeferenced: bool) -> Transform {
    let translate = if georeferenced { origin.map(|v| -(v.unwrap_or(0.0))) } else { [0.0, 0.0, 0.0] };
    Transform { translate, rotate_ccw_deg: -north_deg }
}

/// A georeferenced cloud further than this (m) from its local zero is refused:
/// single-precision coordinates would be coarser than a pixel (stripes), and
/// everything lands far from the CAD origin.
pub const FAR_ZERO_M: f64 = 10_000.0;

/// Why the local zero can't be right for clouds with these raw XY bounds, or
/// None if it is near enough.
pub fn far_zero(bbox: Option<[f64; 4]>, t: &Transform) -> Option<String> {
    let b = bbox?;
    let [tx, ty, _] = t.translate;
    let gap = |lo: f64, hi: f64| if lo > 0.0 { lo } else if hi < 0.0 { -hi } else { 0.0 };
    let d = gap(b[0] + tx, b[2] + tx).hypot(gap(b[1] + ty, b[3] + ty));
    if d <= FAR_ZERO_M {
        return None;
    }
    Some(format!(
        "The local zero (E {:.0}, N {:.0}) is {:.0} km away from the point cloud, which lies around E {:.0}, N {:.0}. Set the local zero to a point \
         at the building (Project settings > Site, or origin_e/origin_n in the project file).",
        -tx, -ty, d / 1000.0, (b[0] + b[2]) / 2.0, (b[1] + b[3]) / 2.0
    ))
}

/// `project.resolve_world_transform`.
pub fn resolve_world_transform(p: &Project, georeferenced: bool) -> Transform {
    world_transform([p.origin_e, p.origin_n, p.origin_elevation], p.north_deg, georeferenced)
}

/// `project.lv95_to_wgs84` -- same operation order as Python, so the same
/// IEEE results (`y ** 3` is libm `pow`, like Python's float power).
pub fn lv95_to_wgs84(e: f64, n: f64) -> (f64, f64) {
    let y = (e - 2_600_000.0) / 1_000_000.0;
    let x = (n - 1_200_000.0) / 1_000_000.0;
    let lon = 2.6779094 + 4.728982 * y + 0.791484 * y * x + 0.1306 * y * x * x - 0.0436 * y.powf(3.0);
    let lat = 16.9023892 + 3.238272 * x - 0.270978 * y * y - 0.002528 * x * x - 0.0447 * y * y * x
        - 0.0140 * x.powf(3.0);
    (lat * 100.0 / 36.0, lon * 100.0 / 36.0)
}

/// `f"{v:,.2f}".replace(",", "'")`.
pub fn fmt_lv95(v: f64) -> String {
    let s = py_fixed(v, 2);
    let (sign, rest) = s.strip_prefix('-').map(|r| ("-", r)).unwrap_or(("", s.as_str()));
    let (int, frac) = rest.split_once('.').unwrap_or((rest, ""));
    if !int.chars().all(|c| c.is_ascii_digit()) {
        return s; // inf / nan
    }
    let mut grouped = String::new();
    for (i, ch) in int.chars().enumerate() {
        if i > 0 && (int.len() - i) % 3 == 0 {
            grouped.push('\'');
        }
        grouped.push(ch);
    }
    if frac.is_empty() {
        format!("{sign}{grouped}")
    } else {
        format!("{sign}{grouped}.{frac}")
    }
}

/// `f"{v:.3f}".rstrip("0").rstrip(".")`.
pub fn fmt_elevation(v: f64) -> String {
    py_fixed(v, 3).trim_end_matches('0').trim_end_matches('.').to_string()
}

pub fn origin_text_lines(p: &Project) -> Vec<String> {
    let mut lines = Vec::new();
    if let Some(e) = p.origin_e {
        lines.push(format!("E {}", fmt_lv95(e)));
    }
    if let Some(n) = p.origin_n {
        lines.push(format!("N {}", fmt_lv95(n)));
    }
    if let Some(a) = p.origin_elevation {
        lines.push(format!("+/- 0.00 = {} m ü. M.", fmt_elevation(a)));
    }
    lines
}

/// The Z0 line's text. `zero_z`: the height (m) the line stands for
/// (`layout`'s `zero_z_m`, 0 unless the heights are absolute altitudes).
pub fn z0_altitude_text(p: &Project, zero_z: f64) -> Option<String> {
    if zero_z == 0.0 {
        return p.origin_elevation.map(|a| format!("+/- 0.00 = {} m ü. M.", fmt_elevation(a)));
    }
    let level = format!("{:+.2}", zero_z);
    Some(match p.origin_elevation {
        Some(a) => format!("{level} = {} m ü. M.", fmt_elevation(a + zero_z)),
        None => format!("{level} m"),
    })
}

/// Which bundled template `bundled_template_path(paper_size)` picks.
pub fn bundled_template_file(paper_size: &Value) -> &'static str {
    match paper_size.as_str() {
        Some("A1") => "Title_Block_A1.svg",
        _ => "Title_Block_A3.svg",
    }
}

/// The title block a project's pages use: the office's own for this paper
/// size when it has one, else the bundled one (`res` = resources folder).
pub fn template_path(p: &Project, paper_size: &Value, res: &Path) -> PathBuf {
    p.office.template_for(paper_size.as_str().unwrap_or(""), &p.base_dir)
        .unwrap_or_else(|| res.join(bundled_template_file(paper_size)))
}

// ── Paths: Python `Path.resolve()` (strict=False) ───────────────────────

fn lexical_push(out: &mut PathBuf, comp: Component<'_>) {
    match comp {
        Component::ParentDir => {
            out.pop();
        }
        Component::CurDir => {}
        other => out.push(other.as_os_str()),
    }
}

/// Longest existing prefix canonicalised (symlinks resolved), the rest
/// appended lexically -- what `os.path.realpath(strict=False)` does.
pub fn py_resolve(p: &Path) -> PathBuf {
    let abs = if p.is_absolute() {
        p.to_path_buf()
    } else {
        std::env::current_dir().unwrap_or_default().join(p)
    };
    let comps: Vec<Component<'_>> = abs.components().collect();
    for i in (1..=comps.len()).rev() {
        let prefix: PathBuf = comps[..i].iter().collect();
        if let Ok(mut real) = std::fs::canonicalize(&prefix) {
            for c in &comps[i..] {
                lexical_push(&mut real, *c);
            }
            return real;
        }
    }
    let mut out = PathBuf::new();
    for c in comps {
        lexical_push(&mut out, c);
    }
    out
}

/// Python `Path.suffix`.
pub fn py_suffix(p: &Path) -> String {
    let name = p.file_name().map(|n| n.to_string_lossy().into_owned()).unwrap_or_default();
    match name.rfind('.') {
        Some(i) if i > 0 && i < name.len() - 1 => name[i..].to_string(),
        _ => String::new(),
    }
}

// ── Loader ──────────────────────────────────────────────────────────────

fn name_str(v: &Value) -> R<String> {
    match v {
        Value::String(s) => Ok(s.clone()),
        other => Err(PyError::type_(format!("'{}' object is not iterable", crate::pyval::py_type_name(other)))),
    }
}

fn parse_clouds_field(d: &toml::Table, label: &str) -> R<Option<Vec<String>>> {
    match d.get("clouds") {
        None => Ok(None),
        Some(Value::Array(a)) if !a.is_empty() => Ok(Some(a.iter().map(py_str).collect())),
        Some(_) => Err(PyError::value(format!(
            "{label}: 'clouds' must be a non-empty list of cloud names (omit it entirely to render from all clouds)."
        ))),
    }
}

fn parse_cloud_point_sizes(d: &toml::Table, label: &str) -> R<Option<Vec<(String, i64)>>> {
    match d.get("cloud_point_sizes") {
        None => Ok(None),
        Some(Value::Table(t)) if !t.is_empty() => {
            let mut out = Vec::new();
            for (k, v) in t {
                out.push((k.clone(), conv(py_int(v))?));
            }
            let bad: Vec<_> = out.iter().filter(|(_, v)| *v < 1).collect();
            if !bad.is_empty() {
                let repr = bad.iter().map(|(k, v)| format!("{}: {v}", py_repr_str(k))).collect::<Vec<_>>().join(", ");
                return Err(PyError::value(format!("{label}: cloud_point_sizes values must be >= 1 px, got {{{repr}}}")));
            }
            Ok(Some(out))
        }
        Some(_) => Err(PyError::value(format!(
            "{label}: 'cloud_point_sizes' must be a non-empty table of {{cloud_name = pixels}} (omit it entirely for no overrides)."
        ))),
    }
}

fn parse_section(v: &Value) -> R<SectionDef> {
    let s = as_table(v, "section")?;
    let pts = get(s, "points")?;
    let bad_shape = py_len(pts)? != 2 || {
        let mut any_short = false;
        if let Value::Array(a) = pts {
            for p in a {
                if py_len(p)? < 2 {
                    any_short = true;
                    break;
                }
            }
        }
        any_short
    };
    if bad_shape {
        return Err(PyError::value(format!(
            "Section '{}' must have exactly 2 points, each with at least [x, y]. Got: {}",
            py_str(get(s, "name")?),
            py_repr(pts)
        )));
    }
    let name = name_str(get(s, "name")?)?;
    let a = pts.as_array().ok_or_else(|| PyError::type_("points must be a list"))?;
    let coord = |p: &Value, i: usize| -> R<f64> {
        let item = match p {
            Value::Array(x) => x.get(i).ok_or_else(PyError::index)?,
            _ => return Err(PyError::type_("point must be a list")),
        };
        conv(py_float(item))
    };
    let points = [[coord(&a[0], 0)?, coord(&a[0], 1)?], [coord(&a[1], 0)?, coord(&a[1], 1)?]];
    let label = format!("Section '{name}'");
    Ok(SectionDef {
        title: String::new(),
        points,
        slab_depth: s.get("slab_depth").cloned(),
        cell_size: s.get("cell_size").cloned(),
        n_voxel_layers: s.get("n_voxel_layers").cloned(),
        render_mode: s.get("render_mode").cloned(),
        point_size: s.get("point_size").cloned(),
        cut_point_size: s.get("cut_point_size").cloned(),
        w_front: s.get("w_front").cloned(),
        w_back: s.get("w_back").cloned(),
        clouds: parse_clouds_field(s, &label)?,
        cloud_point_sizes: parse_cloud_point_sizes(s, &label)?,
        include_layout: s.get("include_layout").map(truthy).unwrap_or(false),
        drawing_number: match s.get("drawing_number") {
            Some(v) => Some(conv(py_int(v))?),
            None => None,
        },
        building: s.get("building").map(py_str).unwrap_or_default(),
        name,
    })
}

fn parse_plan_region(v: &Value, plan_name: &str) -> R<PlanRegionDef> {
    let r = as_table(v, "region")?;
    let (zb, zt) = (get(r, "z_bottom")?, get(r, "z_top")?);
    if py_ge(zb, zt)? {
        return Err(PyError::value(format!(
            "Plan '{plan_name}' region '{}': z_bottom ({}) must be less than z_top ({})",
            py_str(get(r, "name")?),
            py_str(zb),
            py_str(zt)
        )));
    }
    let name = get(r, "name")?.clone();
    let pts = get(r, "points")?;
    let idx = |i: usize| -> R<Value> {
        match pts {
            Value::Array(a) => {
                let p = a.get(i).ok_or_else(PyError::index)?;
                match p {
                    Value::Array(_) => Ok(p.clone()),
                    Value::String(s) => Ok(Value::Array(s.chars().map(|c| Value::String(c.to_string())).collect())),
                    Value::Table(t) => Ok(Value::Array(t.keys().map(|k| Value::String(k.clone())).collect())),
                    other => Err(PyError::type_(format!(
                        "'{}' object is not iterable",
                        crate::pyval::py_type_name(other)
                    ))),
                }
            }
            Value::Table(_) => Err(PyError::key("0")),
            other => Err(PyError::type_(format!(
                "'{}' object is not subscriptable",
                crate::pyval::py_type_name(other)
            ))),
        }
    };
    let points = [idx(0)?, idx(1)?];
    let (z_bottom, z_top) = (conv(py_float(zb))?, conv(py_float(zt))?);
    let cut_z = parse_cut_z(r, z_bottom, z_top, &format!("Plan '{plan_name}' region '{}'", py_str(&name)))?;
    Ok(PlanRegionDef {
        name,
        points,
        z_bottom,
        z_top,
        angle_deg: match r.get("angle_deg") {
            Some(v) => conv(py_float(v))?,
            None => 0.0,
        },
        cut_z,
    })
}

/// Optional `cut_z`, which must lie between the floor and the ceiling.
fn parse_cut_z(t: &toml::Table, z_bottom: f64, z_top: f64, label: &str) -> R<Option<f64>> {
    let Some(v) = t.get("cut_z") else { return Ok(None) };
    let z = conv(py_float(v))?;
    if !(z_bottom..=z_top).contains(&z) {
        return Err(PyError::value(format!("{label}: cut_z ({}) must lie between z_bottom ({}) and z_top ({})", py_str(v), z_bottom, z_top)));
    }
    Ok(Some(z))
}

fn parse_plan(v: &Value) -> R<PlanDef> {
    let p = as_table(v, "plan")?;
    let (zb, zt) = (get(p, "z_bottom")?, get(p, "z_top")?);
    if py_ge(zb, zt)? {
        return Err(PyError::value(format!(
            "Plan '{}': z_bottom ({}) must be less than z_top ({})",
            py_str(get(p, "name")?),
            py_str(zb),
            py_str(zt)
        )));
    }
    let name = name_str(get(p, "name")?)?;
    let label = format!("Plan '{name}'");
    let z_bottom = conv(py_float(zb))?;
    let z_top = conv(py_float(zt))?;
    let clouds = parse_clouds_field(p, &label)?;
    let cloud_point_sizes = parse_cloud_point_sizes(p, &label)?;
    let include_layout = p.get("include_layout").map(truthy).unwrap_or(false);
    let drawing_number = match p.get("drawing_number") {
        Some(v) => Some(conv(py_int(v))?),
        None => None,
    };
    let building = p.get("building").map(py_str).unwrap_or_default();
    let cut_z = parse_cut_z(p, z_bottom, z_top, &label)?;
    let mut regions = Vec::new();
    if let Some(rs) = p.get("regions") {
        let items = rs.as_array().ok_or_else(|| PyError::type_("regions must be a list"))?;
        for r in items {
            regions.push(parse_plan_region(r, &name)?);
        }
    }
    Ok(PlanDef {
        title: String::new(),
        z_bottom,
        z_top,
        cut_z,
        cut_point_size: p.get("cut_point_size").cloned(),
        cell_size: p.get("cell_size").cloned(),
        n_voxel_layers: p.get("n_voxel_layers").cloned(),
        render_mode: p.get("render_mode").cloned(),
        point_size: p.get("point_size").cloned(),
        clouds,
        cloud_point_sizes,
        include_layout,
        drawing_number,
        building,
        regions,
        name,
    })
}

fn resolve_cloud(base: &Path, raw: &Value, label: &str) -> R<PathBuf> {
    let raw = match raw {
        Value::String(s) => s,
        other => {
            return Err(PyError::type_(format!(
                "argument should be a str or an os.PathLike object where __fspath__ returns a str, not '{}'",
                crate::pyval::py_type_name(other)
            )))
        }
    };
    let p = py_resolve(&base.join(raw));
    let suf = py_suffix(&p);
    if !matches!(suf.to_lowercase().as_str(), ".las" | ".laz" | ".e57") {
        return Err(PyError::value(format!(
            "{label}: unsupported point cloud format '{suf}'. Use .laz, .las, or .e57."
        )));
    }
    Ok(p)
}

fn list_repr(items: &[String]) -> String {
    format!("[{}]", items.iter().map(|s| py_repr_str(s)).collect::<Vec<_>>().join(", "))
}

/// `project.load_project`. Errors are Python's exception type + message.
pub fn load_project(toml_path: &Path) -> R<Project> {
    let text = std::fs::read_to_string(toml_path).map_err(|e| PyError {
        kind: "FileNotFoundError",
        msg: e.to_string(),
    })?;
    let data: toml::Table = text.parse().map_err(|e: toml::de::Error| PyError {
        kind: "TOMLDecodeError",
        msg: e.message().to_string(),
    })?;
    let proj = as_table(get(&data, "project")?, "project")?;
    let base = toml_path.parent().unwrap_or(Path::new("")).to_path_buf();

    // Clouds: [[clouds]] or legacy las_file.
    let raw_clouds = data.get("clouds");
    let clouds: Vec<CloudDef> = if raw_clouds.map(truthy).unwrap_or(false) {
        let arr = raw_clouds.unwrap().as_array().ok_or_else(|| PyError::type_("clouds must be a list"))?;
        let mut out = Vec::new();
        for c in arr {
            let c = as_table(c, "cloud")?;
            let name = py_str(get(c, "name")?);
            let label = format!("Cloud '{}'", c.get("name").map(py_str).unwrap_or_else(|| "None".into()));
            let path = resolve_cloud(&base, get(c, "path")?, &label)?;
            out.push(CloudDef { name, path });
        }
        out
    } else if let Some(lf) = proj.get("las_file") {
        let p = resolve_cloud(&base, lf, "Project las_file")?;
        let name = p.file_name().map(|n| n.to_string_lossy().into_owned()).unwrap_or_default();
        vec![CloudDef { name, path: p }]
    } else {
        return Err(PyError::value(
            "Project has no point clouds. Add one or more [[clouds]] tables (name + path), or a legacy 'las_file' under [project].",
        ));
    };

    let names: Vec<String> = clouds.iter().map(|c| c.name.clone()).collect();
    let mut uniq = names.clone();
    uniq.sort();
    uniq.dedup();
    if uniq.len() != names.len() {
        return Err(PyError::value(format!(
            "Duplicate cloud names: {}. Cloud names must be unique.",
            list_repr(&names)
        )));
    }

    let arr = |k: &str| -> R<Vec<Value>> {
        match data.get(k) {
            None => Ok(vec![]),
            Some(Value::Array(a)) => Ok(a.clone()),
            Some(_) => Err(PyError::type_(format!("{k} must be a list"))),
        }
    };
    let mut facades = arr("facades")?.iter().map(parse_section).collect::<R<Vec<_>>>()?;
    let mut sections = arr("sections")?.iter().map(parse_section).collect::<R<Vec<_>>>()?;
    let mut plans = arr("plans")?.iter().map(parse_plan).collect::<R<Vec<_>>>()?;

    // Identity pass (qualified_names over facades + sections + plans).
    let mut elems: Vec<(String, String)> = Vec::new();
    elems.extend(facades.iter().map(|e| (e.name.clone(), e.building.clone())));
    elems.extend(sections.iter().map(|e| (e.name.clone(), e.building.clone())));
    elems.extend(plans.iter().map(|e| (e.name.clone(), e.building.clone())));
    let mut ids = qualified_names(&elems).into_iter();
    for e in facades.iter_mut().chain(sections.iter_mut()) {
        e.title = std::mem::replace(&mut e.name, ids.next().unwrap());
    }
    for e in plans.iter_mut() {
        e.title = std::mem::replace(&mut e.name, ids.next().unwrap());
    }

    let mut known_sorted = names.clone();
    known_sorted.sort();
    let check = |name: &str, clouds: &Option<Vec<String>>, sizes: &Option<Vec<(String, i64)>>| -> R<()> {
        if let Some(cl) = clouds {
            let unknown: Vec<String> = cl.iter().filter(|n| !names.contains(n)).cloned().collect();
            if !unknown.is_empty() {
                return Err(PyError::value(format!(
                    "'{name}' references unknown cloud(s) {}. Known clouds: {}",
                    list_repr(&unknown),
                    list_repr(&known_sorted)
                )));
            }
        }
        if let Some(sz) = sizes {
            let unknown: Vec<String> = sz.iter().map(|(n, _)| n).filter(|n| !names.contains(n)).cloned().collect();
            if !unknown.is_empty() {
                return Err(PyError::value(format!(
                    "'{name}' cloud_point_sizes references unknown cloud(s) {}. Known clouds: {}",
                    list_repr(&unknown),
                    list_repr(&known_sorted)
                )));
            }
        }
        Ok(())
    };
    for e in facades.iter().chain(sections.iter()) {
        check(&e.name, &e.clouds, &e.cloud_point_sizes)?;
    }
    for e in &plans {
        check(&e.name, &e.clouds, &e.cloud_point_sizes)?;
    }

    let transparent_background = proj.get("transparent_background").map(truthy).unwrap_or(false);
    let dark_background = proj.get("dark_background").map(truthy).unwrap_or(transparent_background);
    let s = |k: &str, d: &str| proj.get(k).cloned().unwrap_or(Value::String(d.into()));
    let fl = |k: &str, d: f64| -> R<f64> {
        match proj.get(k) {
            Some(v) => conv(py_float(v)),
            None => Ok(d),
        }
    };
    let it = |k: &str, d: i64| -> R<i64> {
        match proj.get(k) {
            Some(v) => conv(py_int(v)),
            None => Ok(d),
        }
    };
    let opt_f = |k: &str| -> R<Option<f64>> {
        match proj.get(k) {
            Some(v) => Ok(Some(conv(py_float(v))?)),
            None => Ok(None),
        }
    };

    // Same evaluation order as Python's Project(...) keyword arguments.
    let name = get(proj, "name")?.clone();
    let out_rel = match proj.get("output_dir") {
        None => "output".to_string(),
        Some(Value::String(x)) => x.clone(),
        Some(other) => {
            return Err(PyError::type_(format!(
                "unsupported operand type(s) for /: 'PosixPath' and '{}'",
                crate::pyval::py_type_name(other)
            )))
        }
    };
    let output_dir = py_resolve(&base.join(out_rel));
    let cell_size = fl("cell_size", 0.005)?;
    let slab_depth = fl("slab_depth", 0.30)?;
    let n_voxel_layers = it("n_voxel_layers", 64)?;
    let render_mode = s("render_mode", "xray");
    let point_size = it("point_size", 1)?;
    let padding = fl("padding", 0.0)?;
    let tile_big_png = proj.get("tile_big_png").map(truthy).unwrap_or(false);
    let paper_size = s("paper_size", PAPER_SIZE_OPTIONS[0]);
    let page_template = if proj.get("page_template").map(truthy).unwrap_or(false) {
        Some(paper_size.clone())
    } else {
        None
    };
    Ok(Project {
        name,
        clouds,
        output_dir,
        cell_size,
        slab_depth,
        n_voxel_layers,
        facades,
        sections,
        plans,
        render_mode,
        point_size,
        padding,
        transparent_background,
        dark_background,
        tile_big_png,
        page_template,
        project_code: s("project_code", ""),
        project_street: s("project_street", ""),
        project_town: s("project_town", ""),
        owner_name: s("owner_name", ""),
        owner_address1: s("owner_address1", ""),
        owner_address2: s("owner_address2", ""),
        owner_label: s("owner_label", OWNER_LABEL_OPTIONS[0]),
        project_title: s("project_title", ""),
        plan_type: s("plan_type", PLAN_TYPES[0]),
        drawn_by: s("drawn_by", ""),
        drawn_date: s("drawn_date", ""),
        scale: s("scale", SCALE_OPTIONS[0]),
        paper_size,
        origin_e: opt_f("origin_e")?,
        origin_n: opt_f("origin_n")?,
        origin_elevation: opt_f("origin_elevation")?,
        north_deg: fl("north_deg", 0.0)?,
        files_dir: proj.get("files").and_then(Value::as_str).filter(|f| !f.is_empty()).map(|f| py_resolve(&base.join(f))),
        office: crate::office::Office::from_document(&data),
        base_dir: base,
    })
}

// ── Canonical dump (compared against Python by the tests) ───────────────

fn sizes_json(v: &Option<Vec<(String, i64)>>) -> J {
    match v {
        None => J::Null,
        Some(items) => J::Object(items.iter().map(|(k, n)| (k.clone(), json!(n))).collect()),
    }
}

fn section_json(e: &SectionDef) -> J {
    json!({
        "name": e.name, "title": e.title,
        "points": [[float_json(e.points[0][0]), float_json(e.points[0][1])],
                   [float_json(e.points[1][0]), float_json(e.points[1][1])]],
        "slab_depth": opt_json(e.slab_depth.as_ref()), "cell_size": opt_json(e.cell_size.as_ref()),
        "n_voxel_layers": opt_json(e.n_voxel_layers.as_ref()), "render_mode": opt_json(e.render_mode.as_ref()),
        "point_size": opt_json(e.point_size.as_ref()), "cut_point_size": opt_json(e.cut_point_size.as_ref()),
        "w_front": opt_json(e.w_front.as_ref()), "w_back": opt_json(e.w_back.as_ref()),
        "clouds": e.clouds, "cloud_point_sizes": sizes_json(&e.cloud_point_sizes),
        "include_layout": e.include_layout, "drawing_number": e.drawing_number, "building": e.building,
    })
}

fn plan_json(e: &PlanDef) -> J {
    let mut j = json!({
        "name": e.name, "title": e.title,
        "z_bottom": float_json(e.z_bottom), "z_top": float_json(e.z_top),
        "cell_size": opt_json(e.cell_size.as_ref()), "n_voxel_layers": opt_json(e.n_voxel_layers.as_ref()),
        "render_mode": opt_json(e.render_mode.as_ref()), "point_size": opt_json(e.point_size.as_ref()),
        "clouds": e.clouds, "cloud_point_sizes": sizes_json(&e.cloud_point_sizes),
        "include_layout": e.include_layout, "drawing_number": e.drawing_number, "building": e.building,
        "regions": e.regions.iter().map(|r| json!({
            "name": to_json(&r.name), "points": [to_json(&r.points[0]), to_json(&r.points[1])],
            "z_bottom": float_json(r.z_bottom), "z_top": float_json(r.z_top),
            "angle_deg": float_json(r.angle_deg),
        })).collect::<Vec<_>>(),
    });
    // the cut keys only when used, so older projects print as before
    if let Some(z) = e.cut_z {
        j["cut_z"] = float_json(z);
    }
    if let Some(v) = &e.cut_point_size {
        j["cut_point_size"] = to_json(v);
    }
    for (r, rj) in e.regions.iter().zip(j["regions"].as_array_mut().unwrap()) {
        if let Some(z) = r.cut_z {
            rj["cut_z"] = float_json(z);
        }
    }
    j
}

fn opt_float_json(v: Option<f64>) -> J {
    v.map(float_json).unwrap_or(J::Null)
}

/// Everything `load_project` produces plus the derived rules, as JSON.
pub fn dump(p: &Project) -> J {
    let named: Vec<(String, String)> = p
        .facades
        .iter()
        .map(|e| ("facade".to_string(), e.name.clone()))
        .chain(p.sections.iter().map(|e| ("section".to_string(), e.name.clone())))
        .chain(p.plans.iter().map(|e| ("plan".to_string(), e.name.clone())))
        .collect();
    let t = |g: bool| {
        let t = resolve_world_transform(p, g);
        json!({"translate": t.translate.iter().map(|v| float_json(*v)).collect::<Vec<_>>(),
               "rotate_ccw_deg": float_json(t.rotate_ccw_deg)})
    };
    let wgs = match (p.origin_e, p.origin_n) {
        (Some(e), Some(n)) => {
            let (la, lo) = lv95_to_wgs84(e, n);
            json!([float_json(la), float_json(lo)])
        }
        _ => J::Null,
    };
    json!({
        "name": to_json(&p.name),
        "clouds": p.clouds.iter().map(|c| json!({"name": c.name, "path": c.path.to_string_lossy()})).collect::<Vec<_>>(),
        "output_dir": p.output_dir.to_string_lossy(),
        "cell_size": float_json(p.cell_size), "slab_depth": float_json(p.slab_depth),
        "n_voxel_layers": p.n_voxel_layers,
        "facades": p.facades.iter().map(section_json).collect::<Vec<_>>(),
        "sections": p.sections.iter().map(section_json).collect::<Vec<_>>(),
        "plans": p.plans.iter().map(plan_json).collect::<Vec<_>>(),
        "render_mode": to_json(&p.render_mode), "point_size": p.point_size, "padding": float_json(p.padding),
        "transparent_background": p.transparent_background, "dark_background": p.dark_background,
        "tile_big_png": p.tile_big_png,
        "page_template": p.page_template.as_ref().map(|ps| bundled_template_file(ps)),
        "project_code": to_json(&p.project_code), "project_street": to_json(&p.project_street),
        "project_town": to_json(&p.project_town), "owner_name": to_json(&p.owner_name),
        "owner_address1": to_json(&p.owner_address1), "owner_address2": to_json(&p.owner_address2),
        "owner_label": to_json(&p.owner_label), "project_title": to_json(&p.project_title),
        "plan_type": to_json(&p.plan_type), "drawn_by": to_json(&p.drawn_by),
        "drawn_date": to_json(&p.drawn_date), "scale": to_json(&p.scale), "paper_size": to_json(&p.paper_size),
        "origin_e": opt_float_json(p.origin_e), "origin_n": opt_float_json(p.origin_n),
        "origin_elevation": opt_float_json(p.origin_elevation), "north_deg": float_json(p.north_deg),
        // derived rules
        "drawing_numbers": J::Object(compute_drawing_numbers(p)),
        "duplicate_names": duplicate_names(&named),
        "origin_text_lines": origin_text_lines(p),
        "z0_altitude_text": z0_altitude_text(p, 0.0),
        "transform_georef": t(true), "transform_local": t(false),
        "wgs84": wgs,
    })
}
