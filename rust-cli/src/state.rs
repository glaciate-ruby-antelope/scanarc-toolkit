//! The GUI's editable project: TOML in, TOML out, defaults, small text rules.
//! (Port of `gui_toml.py` and the parsing helpers of `gui_common.py`.)
//!
//! Unlike `project::load_project` -- which resolves and validates a project
//! for rendering -- this keeps what the user typed (relative paths, blank
//! overrides) so that saving changes nothing they didn't touch.

use crate::pyval::py_float_repr;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};
use toml::{Table, Value};

pub const PLAN_TYPES: [&str; 6] =
    ["Gebäudeaufnahme", "Vorstudien", "Projektierung", "Ausschreibung", "Realisierung", "Bewirtschaftung"];
pub const SCALE_OPTIONS: [&str; 2] = ["1:100", "1:50"];
pub const OWNER_LABEL_OPTIONS: [&str; 5] =
    ["Bauherr", "Bauherrschaft", "Auftraggeber", "Eigentümer", "Grundeigentümer"];
pub const PAPER_SIZE_OPTIONS: [&str; 2] = ["A3", "A1"];
pub const CELL_SIZE_OPTIONS_MM: [u32; 6] = [2, 3, 4, 5, 7, 10];
pub const BUILTIN_TEMPLATE: &str = "<built-in>";
pub const CLOUD_SUFFIXES: [&str; 3] = ["las", "laz", "e57"];

#[derive(Clone, Copy, PartialEq, Eq, Hash, Debug, PartialOrd, Ord)]
pub enum Kind {
    Facade,
    Section,
    Plan,
}

impl Kind {
    pub const ALL: [Kind; 3] = [Kind::Facade, Kind::Section, Kind::Plan];
    /// The `type` written in sections.json.
    pub fn key(self) -> &'static str {
        match self {
            Kind::Facade => "facade",
            Kind::Section => "section",
            Kind::Plan => "plan",
        }
    }
    pub fn from_key(s: &str) -> Option<Kind> {
        Kind::ALL.into_iter().find(|k| k.key() == s)
    }
}

#[derive(Clone, PartialEq, Debug)]
pub struct CloudRef {
    pub name: String,
    pub path: String,
}

#[derive(Clone, PartialEq, Debug)]
pub struct Region {
    pub name: String,
    pub p1: [f64; 2],
    pub p2: [f64; 2],
    pub z_bottom: f64,
    pub z_top: f64,
    pub angle_deg: f64,
    /// Height of the cut line inside this rectangle; None = the plan's.
    pub cut_z: Option<f64>,
}

/// A facade, section or plan. `p1`/`p2`/`w_*` only mean something for
/// verticals, `z_*`/`cut_z`/`regions` only for plans. `cut_point_size`:
/// sections and plans.
#[derive(Clone, PartialEq, Debug)]
pub struct Element {
    /// Stable for this session, so an element can be followed through edits,
    /// reorders and deletes of its neighbours. Never saved.
    pub uid: u64,
    pub name: String,
    pub building: String,
    pub p1: [f64; 2],
    pub p2: [f64; 2],
    pub w_front: Option<f64>,
    pub w_back: Option<f64>,
    pub slab_depth: Option<f64>,
    pub cell_size: Option<f64>,
    pub n_voxel_layers: Option<i64>,
    pub render_mode: Option<String>,
    pub point_size: Option<i64>,
    pub cut_point_size: Option<i64>,
    pub clouds: Option<Vec<String>>,
    pub cloud_point_sizes: Vec<(String, i64)>,
    pub include_layout: bool,
    pub drawing_number: Option<i64>,
    pub z_bottom: f64,
    pub z_top: f64,
    /// Plans: height of the cut line; None = no cut line.
    pub cut_z: Option<f64>,
    pub regions: Vec<Region>,
}

fn next_uid() -> u64 {
    static N: AtomicU64 = AtomicU64::new(1);
    N.fetch_add(1, Ordering::Relaxed)
}

impl Element {
    pub fn new(name: &str) -> Self {
        Element {
            uid: next_uid(), name: name.into(), building: String::new(), p1: [0.0; 2], p2: [0.0; 2], w_front: None, w_back: None,
            slab_depth: None, cell_size: None, n_voxel_layers: None, render_mode: None, point_size: None, cut_point_size: None,
            clouds: None, cloud_point_sizes: Vec::new(), include_layout: false, drawing_number: None, z_bottom: 0.0, z_top: 1.0,
            cut_z: None, regions: Vec::new(),
        }
    }

    /// The same element as a new one (its own identity this session).
    pub fn copy(&self) -> Self {
        Element { uid: next_uid(), ..self.clone() }
    }
}

#[derive(Clone, PartialEq, Debug)]
pub struct ProjectFields {
    pub name: String,
    pub output_dir: String,
    pub cell_size: f64,
    pub slab_depth: f64,
    pub n_voxel_layers: i64,
    pub render_mode: String,
    pub point_size: i64,
    pub padding: f64,
    pub transparent_background: bool,
    pub dark_background: bool,
    pub tile_big_png: bool,
    pub page_template: String,
    pub paper_size: String,
    pub project_code: String,
    pub project_title: String,
    pub project_street: String,
    pub project_town: String,
    pub owner_name: String,
    pub owner_address1: String,
    pub owner_address2: String,
    pub owner_label: String,
    pub plan_type: String,
    pub drawn_by: String,
    pub drawn_date: String,
    pub scale: String,
    pub origin_e: Option<f64>,
    pub origin_n: Option<f64>,
    pub origin_elevation: Option<f64>,
    pub north_deg: f64,
    /// Panorama source (a folder of jpg/txt, a converted folder or an .e57),
    /// stored like a cloud path; empty = none.
    pub panoramas: String,
    /// The project's own folder ("<toml stem> ScanArc toolkit", relative to the
    /// TOML); empty = the old layout (renders in `sections`, exports beside
    /// the TOML). See `folders`.
    pub files: String,
    /// The office making the drawings (`[office]`); title block paths
    /// relative to the TOML. Empty = none.
    pub office: crate::office::Office,
}

#[derive(Clone, PartialEq, Debug)]
pub struct State {
    pub project: ProjectFields,
    pub clouds: Vec<CloudRef>,
    pub facades: Vec<Element>,
    pub sections: Vec<Element>,
    pub plans: Vec<Element>,
}

impl State {
    /// A brand-new GUI project: transparent white-ink PNGs and print pages on.
    pub fn new(today: &str) -> Self {
        State {
            project: ProjectFields {
                name: String::new(), output_dir: "sections".into(), cell_size: 0.005, slab_depth: 0.30, n_voxel_layers: 64,
                render_mode: "xray".into(), point_size: 1, padding: 0.0, transparent_background: true, dark_background: true,
                tile_big_png: false, page_template: BUILTIN_TEMPLATE.into(), paper_size: PAPER_SIZE_OPTIONS[0].into(),
                project_code: String::new(), project_title: String::new(), project_street: String::new(),
                project_town: String::new(), owner_name: String::new(), owner_address1: String::new(),
                owner_address2: String::new(), owner_label: OWNER_LABEL_OPTIONS[0].into(), plan_type: PLAN_TYPES[0].into(),
                drawn_by: String::new(), drawn_date: today.into(), scale: SCALE_OPTIONS[0].into(),
                origin_e: None, origin_n: None, origin_elevation: None, north_deg: 0.0,
                panoramas: String::new(),
                files: String::new(),
                office: Default::default(),
            },
            clouds: vec![], facades: vec![], sections: vec![], plans: vec![],
        }
    }

    pub fn items(&self, k: Kind) -> &Vec<Element> {
        match k {
            Kind::Facade => &self.facades,
            Kind::Section => &self.sections,
            Kind::Plan => &self.plans,
        }
    }

    pub fn items_mut(&mut self, k: Kind) -> &mut Vec<Element> {
        match k {
            Kind::Facade => &mut self.facades,
            Kind::Section => &mut self.sections,
            Kind::Plan => &mut self.plans,
        }
    }

    /// Every element in facade, section, plan order.
    pub fn elements(&self) -> impl Iterator<Item = (Kind, &Element)> {
        Kind::ALL.into_iter().flat_map(|k| self.items(k).iter().map(move |e| (k, e)))
    }
}

// ── reading ─────────────────────────────────────────────────────────────

type R<T> = Result<T, String>;

fn num(v: &Value, what: &str) -> R<f64> {
    match v {
        Value::Float(f) => Ok(*f),
        Value::Integer(i) => Ok(*i as f64),
        _ => Err(format!("{what} must be a number")),
    }
}

fn opt_num(t: &Table, k: &str) -> R<Option<f64>> {
    t.get(k).map(|v| num(v, k)).transpose()
}

fn opt_int(t: &Table, k: &str) -> R<Option<i64>> {
    Ok(opt_num(t, k)?.map(|f| f as i64))
}

fn req_num(t: &Table, k: &str) -> R<f64> {
    num(t.get(k).ok_or_else(|| format!("missing '{k}'"))?, k)
}

fn text(v: &Value) -> String {
    match v {
        Value::String(s) => s.clone(),
        Value::Float(f) => py_float_repr(*f),
        other => other.to_string(),
    }
}

fn req_text(t: &Table, k: &str) -> R<String> {
    t.get(k).map(text).ok_or_else(|| format!("missing '{k}'"))
}

fn text_or(t: &Table, k: &str, d: &str) -> String {
    t.get(k).map(text).unwrap_or_else(|| d.into())
}

fn flag(t: &Table, k: &str, d: bool) -> bool {
    t.get(k).map(crate::pyval::truthy).unwrap_or(d)
}

fn points(t: &Table) -> R<([f64; 2], [f64; 2])> {
    let bad = || "points must be [[x1, y1], [x2, y2]]".to_string();
    let a = t.get("points").and_then(Value::as_array).filter(|a| a.len() >= 2).ok_or_else(bad)?;
    let p = |v: &Value| -> R<[f64; 2]> {
        let c = v.as_array().filter(|c| c.len() >= 2).ok_or_else(bad)?;
        Ok([num(&c[0], "points")?, num(&c[1], "points")?])
    };
    Ok((p(&a[0])?, p(&a[1])?))
}

fn tables<'a>(t: &'a Table, k: &str) -> R<Vec<&'a Table>> {
    match t.get(k) {
        None => Ok(vec![]),
        Some(Value::Array(a)) => a.iter().map(|v| v.as_table().ok_or_else(|| format!("[[{k}]] must be a table"))).collect(),
        Some(_) => Err(format!("'{k}' must be a list of [[{k}]] tables")),
    }
}

fn element(t: &Table, k: Kind) -> R<Element> {
    let mut e = Element::new(&req_text(t, "name")?);
    if k == Kind::Plan {
        e.z_bottom = req_num(t, "z_bottom")?;
        e.z_top = req_num(t, "z_top")?;
        e.cut_z = opt_num(t, "cut_z")?;
        e.cut_point_size = opt_int(t, "cut_point_size")?;
        for r in tables(t, "regions")? {
            let (p1, p2) = points(r)?;
            e.regions.push(Region {
                name: req_text(r, "name")?, p1, p2, z_bottom: req_num(r, "z_bottom")?, z_top: req_num(r, "z_top")?,
                angle_deg: opt_num(r, "angle_deg")?.unwrap_or(0.0), cut_z: opt_num(r, "cut_z")?,
            });
        }
    } else {
        (e.p1, e.p2) = points(t)?;
        e.w_front = opt_num(t, "w_front")?;
        // old versions wrote w_back on facades by accident; it has no effect
        e.w_back = if k == Kind::Facade { None } else { opt_num(t, "w_back")? };
        e.slab_depth = opt_num(t, "slab_depth")?;
        e.cut_point_size = opt_int(t, "cut_point_size")?;
    }
    e.cell_size = opt_num(t, "cell_size")?;
    e.n_voxel_layers = opt_int(t, "n_voxel_layers")?;
    e.render_mode = t.get("render_mode").map(text);
    e.point_size = opt_int(t, "point_size")?;
    e.clouds = t.get("clouds").and_then(Value::as_array).filter(|a| !a.is_empty()).map(|a| a.iter().map(text).collect());
    if let Some(m) = t.get("cloud_point_sizes").and_then(Value::as_table) {
        for (name, v) in m {
            e.cloud_point_sizes.push((name.clone(), num(v, "cloud_point_sizes")? as i64));
        }
    }
    e.include_layout = flag(t, "include_layout", false);
    e.drawing_number = opt_int(t, "drawing_number")?;
    e.building = text_or(t, "building", "");
    Ok(e)
}

/// Load a project TOML for editing. `today` (dd/MM/yyyy) fills a missing date.
pub fn load(path: &Path, today: &str) -> R<State> {
    let src = std::fs::read_to_string(path).map_err(|e| format!("{}: {e}", path.display()))?;
    let data: Table = src.parse().map_err(|e: toml::de::Error| e.to_string())?;
    let p = data.get("project").and_then(Value::as_table).ok_or("missing [project] section")?;
    let transparent = flag(p, "transparent_background", false);
    let raw_clouds = tables(&data, "clouds")?;
    let clouds = if !raw_clouds.is_empty() {
        raw_clouds.iter().map(|c| Ok(CloudRef { name: req_text(c, "name")?, path: req_text(c, "path")? })).collect::<R<Vec<_>>>()?
    } else {
        // legacy single-cloud projects
        match p.get("las_file").map(text).filter(|s| !s.is_empty()) {
            Some(las) => vec![CloudRef { name: file_name(Path::new(&las)), path: las }],
            None => vec![],
        }
    };
    let all = |key: &str, k: Kind| tables(&data, key)?.into_iter().map(|t| element(t, k)).collect::<R<Vec<_>>>();
    Ok(State {
        project: ProjectFields {
            name: text_or(p, "name", ""),
            output_dir: text_or(p, "output_dir", "sections"),
            cell_size: opt_num(p, "cell_size")?.unwrap_or(0.005),
            slab_depth: opt_num(p, "slab_depth")?.unwrap_or(0.30),
            n_voxel_layers: opt_int(p, "n_voxel_layers")?.unwrap_or(64),
            render_mode: text_or(p, "render_mode", "xray"),
            point_size: opt_int(p, "point_size")?.unwrap_or(1),
            padding: opt_num(p, "padding")?.unwrap_or(0.0),
            transparent_background: transparent,
            // only a transparent render's ink can be re-tinted in FreeCAD,
            // so its default ink is white
            dark_background: flag(p, "dark_background", transparent),
            tile_big_png: flag(p, "tile_big_png", false),
            page_template: text_or(p, "page_template", ""),
            paper_size: text_or(p, "paper_size", PAPER_SIZE_OPTIONS[0]),
            project_code: text_or(p, "project_code", ""),
            project_title: text_or(p, "project_title", ""),
            project_street: text_or(p, "project_street", ""),
            project_town: text_or(p, "project_town", ""),
            owner_name: text_or(p, "owner_name", ""),
            owner_address1: text_or(p, "owner_address1", ""),
            owner_address2: text_or(p, "owner_address2", ""),
            owner_label: text_or(p, "owner_label", OWNER_LABEL_OPTIONS[0]),
            plan_type: text_or(p, "plan_type", PLAN_TYPES[0]),
            drawn_by: text_or(p, "drawn_by", ""),
            drawn_date: p.get("drawn_date").map(text).filter(|s| !s.is_empty()).unwrap_or_else(|| today.into()),
            scale: text_or(p, "scale", SCALE_OPTIONS[0]),
            origin_e: opt_num(p, "origin_e")?,
            origin_n: opt_num(p, "origin_n")?,
            origin_elevation: opt_num(p, "origin_elevation")?,
            north_deg: opt_num(p, "north_deg")?.unwrap_or(0.0),
            panoramas: text_or(p, "panoramas", ""),
            files: text_or(p, "files", ""),
            office: crate::office::Office::from_document(&data),
        },
        clouds,
        facades: all("facades", Kind::Facade)?,
        sections: all("sections", Kind::Section)?,
        plans: all("plans", Kind::Plan)?,
    })
}

pub fn file_name(p: &Path) -> String {
    p.file_name().map(|s| s.to_string_lossy().into_owned()).unwrap_or_default()
}

// ── writing ─────────────────────────────────────────────────────────────

/// A TOML string: 'literal' where that is exact, else an escaped "basic" one.
/// (The Python GUI wrote Python literals, which broke on a quote + backslash.)
fn quote(s: &str) -> String {
    if !s.contains(['\'', '\\']) && !s.chars().any(char::is_control) {
        return format!("'{s}'");
    }
    let mut o = String::from("\"");
    for c in s.chars() {
        match c {
            '"' => o += "\\\"",
            '\\' => o += "\\\\",
            '\n' => o += "\\n",
            '\t' => o += "\\t",
            c if c.is_control() => o += &format!("\\u{:04X}", c as u32),
            c => o.push(c),
        }
    }
    o.push('"');
    o
}

fn push_common(l: &mut Vec<String>, e: &Element) {
    if e.include_layout {
        l.push("include_layout = true".into());
    }
    if let Some(n) = e.drawing_number {
        l.push(format!("drawing_number = {n}"));
    }
    if !e.building.is_empty() {
        l.push(format!("building       = {}", quote(&e.building)));
    }
    if let Some(c) = e.clouds.as_ref().filter(|c| !c.is_empty()) {
        l.push(format!("clouds         = [{}]", c.iter().map(|s| quote(s)).collect::<Vec<_>>().join(", ")));
    }
    if !e.cloud_point_sizes.is_empty() {
        let body: Vec<String> = e.cloud_point_sizes.iter().map(|(k, v)| format!("{} = {v}", quote(k))).collect();
        l.push(format!("cloud_point_sizes = {{ {} }}", body.join(", ")));
    }
    l.push(String::new());
}

fn push_vertical(l: &mut Vec<String>, e: &Element, table: &str) {
    l.push(format!("[[{table}]]"));
    l.push(format!("name   = {}", quote(&e.name)));
    l.push(format!("points = [[{:.4}, {:.4}], [{:.4}, {:.4}]]", e.p1[0], e.p1[1], e.p2[0], e.p2[1]));
    for (k, v) in [("w_front", e.w_front), ("w_back", e.w_back), ("slab_depth", e.slab_depth), ("cell_size", e.cell_size)] {
        if let Some(v) = v {
            l.push(format!("{k:14} = {v:.4}"));
        }
    }
    if let Some(v) = e.n_voxel_layers {
        l.push(format!("{:14} = {v}", "n_voxel_layers"));
    }
    if let Some(v) = &e.render_mode {
        l.push(format!("{:14} = {}", "render_mode", quote(v)));
    }
    for (k, v) in [("point_size", e.point_size), ("cut_point_size", e.cut_point_size)] {
        if let Some(v) = v {
            l.push(format!("{k:14} = {v}"));
        }
    }
    push_common(l, e);
}

/// The project TOML text.
pub fn to_toml(s: &State) -> String {
    let p = &s.project;
    let mut l = vec![
        "[project]".to_string(),
        format!("name           = {}", quote(&p.name)),
        format!("output_dir     = {}", quote(&p.output_dir)),
        format!("cell_size      = {:.4}", p.cell_size),
        format!("slab_depth     = {:.4}", p.slab_depth),
        format!("n_voxel_layers = {}", p.n_voxel_layers),
        format!("render_mode    = {}", quote(&p.render_mode)),
        format!("point_size     = {}", p.point_size),
    ];
    if p.padding != 0.0 {
        l.push(format!("padding        = {:.4}", p.padding));
    }
    if p.transparent_background {
        l.push("transparent_background = true".into());
    }
    if p.dark_background != p.transparent_background {
        l.push(format!("dark_background = {}", p.dark_background));
    }
    if p.tile_big_png {
        l.push("tile_big_png = true".into());
    }
    for (k, v) in [
        ("page_template", &p.page_template), ("paper_size", &p.paper_size), ("project_code", &p.project_code),
        ("project_title", &p.project_title), ("project_street", &p.project_street), ("project_town", &p.project_town),
        ("owner_name", &p.owner_name), ("owner_address1", &p.owner_address1), ("owner_address2", &p.owner_address2),
        ("owner_label", &p.owner_label), ("plan_type", &p.plan_type), ("drawn_by", &p.drawn_by),
        ("drawn_date", &p.drawn_date), ("scale", &p.scale),
    ] {
        if !v.is_empty() {
            l.push(format!("{k:14} = {}", quote(v)));
        }
    }
    if let Some(v) = p.origin_e {
        l.push(format!("origin_e       = {v:.3}"));
    }
    if let Some(v) = p.origin_n {
        l.push(format!("origin_n       = {v:.3}"));
    }
    if let Some(v) = p.origin_elevation {
        l.push(format!("origin_elevation = {v:.3}"));
    }
    if p.north_deg != 0.0 {
        l.push(format!("north_deg      = {:.2}", p.north_deg));
    }
    if !p.panoramas.is_empty() {
        l.push(format!("panoramas      = {}", quote(&p.panoramas)));
    }
    if !p.files.is_empty() {
        l.push(format!("files          = {}", quote(&p.files)));
    }
    l.push(String::new());
    l.extend(p.office.toml_lines());
    for c in &s.clouds {
        l.push("[[clouds]]".into());
        l.push(format!("name = {}", quote(&c.name)));
        l.push(format!("path = {}", quote(&c.path)));
        l.push(String::new());
    }
    for e in &s.facades {
        push_vertical(&mut l, e, "facades");
    }
    for e in &s.sections {
        push_vertical(&mut l, e, "sections");
    }
    for e in &s.plans {
        l.push("[[plans]]".into());
        l.push(format!("name     = {}", quote(&e.name)));
        l.push(format!("z_bottom = {:.4}", e.z_bottom));
        l.push(format!("z_top    = {:.4}", e.z_top));
        if let Some(v) = e.cut_z {
            l.push(format!("cut_z    = {v:.4}"));
        }
        if let Some(v) = e.cell_size {
            l.push(format!("{:14} = {}", "cell_size", py_float_repr(v)));
        }
        if let Some(v) = e.n_voxel_layers {
            l.push(format!("{:14} = {v}", "n_voxel_layers"));
        }
        if let Some(v) = &e.render_mode {
            l.push(format!("{:14} = {}", "render_mode", quote(v)));
        }
        for (k, v) in [("point_size", e.point_size), ("cut_point_size", e.cut_point_size)] {
            if let Some(v) = v {
                l.push(format!("{k:14} = {v}"));
            }
        }
        push_common(&mut l, e);
        for r in &e.regions {
            l.push("[[plans.regions]]".into());
            l.push(format!("name     = {}", quote(&r.name)));
            l.push(format!("points   = [[{:.4}, {:.4}], [{:.4}, {:.4}]]", r.p1[0], r.p1[1], r.p2[0], r.p2[1]));
            l.push(format!("z_bottom = {:.4}", r.z_bottom));
            l.push(format!("z_top    = {:.4}", r.z_top));
            if r.angle_deg != 0.0 {
                l.push(format!("angle_deg = {:.4}", r.angle_deg));
            }
            if let Some(v) = r.cut_z {
                l.push(format!("cut_z    = {v:.4}"));
            }
            l.push(String::new());
        }
    }
    l.join("\n")
}

/// Write through a temporary file, so an interrupted save can't leave a
/// half-written project behind.
pub fn save(s: &State, path: &Path) -> std::io::Result<()> {
    let tmp = path.with_file_name(format!(".{}.tmp", file_name(path)));
    std::fs::write(&tmp, to_toml(s))?;
    std::fs::rename(&tmp, path).inspect_err(|_| {
        let _ = std::fs::remove_file(&tmp);
    })
}

// ── small rules ─────────────────────────────────────────────────────────

/// 0 -> "A - A", 25 -> "Z - Z", 26 -> "AA - AA" (spreadsheet columns).
pub fn section_letter_name(index: usize) -> String {
    let mut letters = String::new();
    let mut n = index;
    loop {
        letters.insert(0, (b'A' + (n % 26) as u8) as char);
        n /= 26;
        if n == 0 {
            break;
        }
        n -= 1;
    }
    format!("{letters} - {letters}")
}

/// (front, behind) depth drawn on the canvas. Facades have no depth box.
/// Cut lines stay between their floor and ceiling: they move with them.
pub fn keep_cuts_inside(e: &mut Element) {
    // max/min, not clamp: a floor briefly above the ceiling must not panic
    if let Some(z) = &mut e.cut_z {
        *z = z.max(e.z_bottom).min(e.z_top);
    }
    for r in &mut e.regions {
        if let Some(z) = &mut r.cut_z {
            *z = z.max(r.z_bottom).min(r.z_top);
        }
    }
}

/// Give a plan a cut line halfway up, and each region its own.
pub fn add_cut_lines(e: &mut Element) {
    e.cut_z.get_or_insert((e.z_bottom + e.z_top) / 2.0);
    for r in &mut e.regions {
        r.cut_z.get_or_insert((r.z_bottom + r.z_top) / 2.0);
    }
}

pub fn effective_slab(e: &Element, k: Kind) -> (f64, f64) {
    if k == Kind::Facade {
        return (0.0, 0.0);
    }
    (e.w_front.unwrap_or(2.0), e.w_back.or(e.slab_depth).unwrap_or(0.0))
}

pub fn ensure_toml_suffix(p: &Path) -> PathBuf {
    if crate::project::py_suffix(p).eq_ignore_ascii_case(".toml") {
        p.to_path_buf()
    } else {
        p.with_file_name(format!("{}.toml", file_name(p)))
    }
}

/// `name`, or `name_2`, `name_3`… if taken.
pub fn unique_name<'a>(existing: impl Iterator<Item = &'a str>, base: &str) -> String {
    let taken: Vec<&str> = existing.collect();
    if !taken.contains(&base) {
        return base.into();
    }
    (2..).map(|i| format!("{base}_{i}")).find(|c| !taken.contains(&c.as_str())).unwrap()
}

/// The numbers in a text; apostrophe thousands separators are ignored.
fn numbers(text: &str) -> Vec<f64> {
    let t: Vec<char> = text.chars().filter(|c| !matches!(c, '\'' | '’' | '`')).collect();
    let digit = |i: usize| t.get(i).is_some_and(|c| c.is_ascii_digit());
    let (mut out, mut i) = (Vec::new(), 0);
    while i < t.len() {
        let start = i;
        let mut j = i + usize::from(matches!(t[i], '+' | '-'));
        if !digit(j) {
            i += 1;
            continue;
        }
        while digit(j) {
            j += 1;
        }
        if t.get(j) == Some(&'.') && digit(j + 1) {
            j += 1;
            while digit(j) {
                j += 1;
            }
        }
        let s: String = t[start..j].iter().collect();
        out.extend(s.parse::<f64>());
        i = j;
    }
    out
}

/// (E, N, altitude) from text pasted into a Site field. Told apart by LV95
/// size when possible, else taken in that order.
pub fn parse_lv95(text: &str) -> (Option<f64>, Option<f64>, Option<f64>) {
    let v = numbers(text);
    if v.len() <= 1 {
        return (v.first().copied(), None, None);
    }
    let (mut e, mut n, mut rest) = (None, None, Vec::new());
    for &x in v.iter().take(3) {
        if e.is_none() && (2_400_000.0..=2_900_000.0).contains(&x) {
            e = Some(x);
        } else if n.is_none() && (1_000_000.0..=1_400_000.0).contains(&x) {
            n = Some(x);
        } else {
            rest.push(x);
        }
    }
    if e.is_none() && n.is_none() {
        return (Some(v[0]), Some(v[1]), v.get(2).copied());
    }
    (e, n, rest.first().copied())
}

/// "593.4 m ü. M." -> 593.4
pub fn parse_meters(text: &str) -> Option<f64> {
    numbers(text).first().copied()
}

/// What a Site field shows: up to three decimals, trailing zeros dropped.
pub fn fmt_origin(v: Option<f64>) -> String {
    v.map(|v| format!("{v:.3}").trim_end_matches('0').trim_end_matches('.').to_string()).unwrap_or_default()
}

/// Apply text typed into a Site field to (E, N, elevation); a pasted pair or
/// triple fills every field it carries. `field`: 0 = E, 1 = N, 2 = elevation.
pub fn apply_origin_text(origin: &mut [Option<f64>; 3], field: usize, typed: &str) {
    let typed = typed.trim();
    if typed.is_empty() {
        origin[field] = None;
        return;
    }
    let (mut e, mut n, alt) = parse_lv95(typed);
    if field == 2 && (e.is_none() || n.is_none()) {
        origin[2] = parse_meters(typed);
        return;
    }
    if field == 1 && n.is_none() && alt.is_none() {
        (e, n) = (None, e);
    }
    if e.is_none() && n.is_none() && alt.is_none() {
        origin[field] = None;
        return;
    }
    for (slot, v) in origin.iter_mut().zip([e, n, alt]) {
        if v.is_some() {
            *slot = v;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn letters_never_run_out() {
        let got: Vec<String> = [0, 1, 25, 26, 27, 701, 702].map(section_letter_name).to_vec();
        assert_eq!(got, ["A - A", "B - B", "Z - Z", "AA - AA", "AB - AB", "ZZ - ZZ", "AAA - AAA"]);
    }

    #[test]
    fn pasted_coordinates() {
        assert_eq!(parse_lv95("2'759'473.91, 1'190'848.12"), (Some(2759473.91), Some(1190848.12), None));
        assert_eq!(parse_lv95("2753295.017,1179893.654,797.223"), (Some(2753295.017), Some(1179893.654), Some(797.223)));
        assert_eq!(parse_lv95("1190848 2759473"), (Some(2759473.0), Some(1190848.0), None));
        assert_eq!(parse_meters("593.4 m ü. M."), Some(593.4));
        let mut o = [None; 3];
        apply_origin_text(&mut o, 2, "2759473.91 1190848.12 600");
        assert_eq!(o, [Some(2759473.91), Some(1190848.12), Some(600.0)]);
        apply_origin_text(&mut o, 1, "1200000");
        assert_eq!(o[1], Some(1200000.0));
        apply_origin_text(&mut o, 0, "");
        assert_eq!(o, [None, Some(1200000.0), Some(600.0)]);
    }

    fn tempfile_dir() -> PathBuf {
        let d = std::env::temp_dir().join(format!("c2s-state-{}-{}", std::process::id(), next_uid()));
        std::fs::create_dir_all(&d).unwrap();
        d
    }

    #[test]
    fn plan_cuts_survive_a_save() {
        let mut st = State::new("01/01/2026");
        let mut e = Element::new("EG");
        (e.z_bottom, e.z_top, e.cut_z, e.cut_point_size) = (0.0, 3.0, Some(1.2), Some(2));
        e.regions.push(Region { name: "r".into(), p1: [0.0; 2], p2: [1.0; 2], z_bottom: 1.0, z_top: 2.0, angle_deg: 0.0, cut_z: Some(1.5) });
        e.regions.push(Region { name: "s".into(), p1: [0.0; 2], p2: [1.0; 2], z_bottom: 1.0, z_top: 2.0, angle_deg: 0.0, cut_z: None });
        st.plans.push(e);
        let d = tempfile_dir();
        let f = d.join("p.toml");
        std::fs::write(&f, to_toml(&st)).unwrap();
        let back = load(&f, "01/01/2026").unwrap();
        let _ = std::fs::remove_dir_all(&d);
        assert_eq!((back.plans[0].cut_z, back.plans[0].cut_point_size), (Some(1.2), Some(2)));
        assert_eq!((back.plans[0].regions[0].cut_z, back.plans[0].regions[1].cut_z), (Some(1.5), None));
    }

    #[test]
    fn strings_survive_a_save() {
        for s in ["it's", "a\\b", "both ' and \\ and \"", "Süd", "tab\there", ""] {
            let mut st = State::new("01/01/2026");
            st.project.name = s.into();
            st.clouds.push(CloudRef { name: s.into(), path: s.into() });
            let t: Table = to_toml(&st).parse().unwrap();
            assert_eq!(t["project"]["name"].as_str(), Some(s));
            assert_eq!(t["clouds"][0]["path"].as_str(), Some(s));
        }
    }
}
