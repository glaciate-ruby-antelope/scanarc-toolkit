//! Port of `template_svg.py`: per-page-kind variants of the TechDraw
//! title-block SVG (north sign only on plan pages, rotated by `north_deg`;
//! only the scale bar matching the project scale).
//!
//! Bar (user decision 2026-11-20): the same *parsed* SVG content as Python,
//! not byte-identical XML -- FreeCAD only reads the content. So instead of
//! re-serialising a tree (Python's ElementTree), this edits the source text
//! in place: a removed element's byte range is cut, the north sign's
//! `transform` attribute is rewritten. Everything else stays byte-for-byte
//! as in the template (comments included, which ElementTree drops).
//! Proven by `tests/test_rust_cli_template_svg.py` (tag `last-python`), which parses both
//! outputs with ElementTree and compares the trees.

use crate::pyval::{py_fixed, py_g};
use regex::Regex;
use std::path::{Path, PathBuf};
use std::sync::LazyLock;

const NORTH_SIGN_ID: &str = "NorthSign";
const NEEDLE_IDS: [&str; 2] = ["Wire001", "Wire002"];
const SCALE_BAR_IDS: [(&str, &str); 2] = [("1:50", "Block_Scale_bar_50"), ("1:100", "Block_Scale_bar_100")];

const NUM: &str = r"[-+]?[0-9]*\.?[0-9]+(?:[eE][-+]?[0-9]+)?";
static TRANSFORM_RE: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"(matrix|translate|scale|rotate)\s*\(([^)]*)\)").unwrap());
static NUM_RE: LazyLock<Regex> = LazyLock::new(|| Regex::new(NUM).unwrap());
static PATH_RE: LazyLock<Regex> = LazyLock::new(|| Regex::new(&format!("[MmLlHhVvZz]|{NUM}")).unwrap());

type M = (f64, f64, f64, f64, f64, f64);
const IDENT: M = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0);

fn compose(m1: M, m2: M) -> M {
    let (a1, b1, c1, d1, e1, f1) = m1;
    let (a2, b2, c2, d2, e2, f2) = m2;
    (
        a1 * a2 + c1 * b2, b1 * a2 + d1 * b2,
        a1 * c2 + c1 * d2, b1 * c2 + d1 * d2,
        a1 * e2 + c1 * f2 + e1, b1 * e2 + d1 * f2 + f1,
    )
}

fn parse_transform(text: &str) -> Result<M, String> {
    let mut m = IDENT;
    for cap in TRANSFORM_RE.captures_iter(text) {
        let (func, args) = (&cap[1], &cap[2]);
        let vals: Vec<f64> = NUM_RE.find_iter(args).map(|t| t.as_str().parse::<f64>().unwrap()).collect();
        let n = match func {
            "matrix" if vals.len() == 6 => (vals[0], vals[1], vals[2], vals[3], vals[4], vals[5]),
            "translate" => (1.0, 0.0, 0.0, 1.0, *vals.first().ok_or("translate()")?, *vals.get(1).unwrap_or(&0.0)),
            "scale" => {
                let sx = *vals.first().ok_or("scale()")?;
                (sx, 0.0, 0.0, *vals.get(1).unwrap_or(&sx), 0.0, 0.0)
            }
            "rotate" => {
                let ang = *vals.first().ok_or("rotate()")? * (std::f64::consts::PI / 180.0);
                let (ca, sa) = (ang.cos(), ang.sin());
                if vals.len() == 3 {
                    let (cx, cy) = (vals[1], vals[2]);
                    (ca, sa, -sa, ca, cx - ca * cx + sa * cy, cy - sa * cx - ca * cy)
                } else {
                    (ca, sa, -sa, ca, 0.0, 0.0)
                }
            }
            _ => return Err(format!("unsupported transform: {func}({args})")),
        };
        m = compose(m, n);
    }
    Ok(m)
}

/// `_path_points`: vertices of the M/L/H/V commands (abs + rel).
fn path_points(d: &str) -> Result<Vec<(f64, f64)>, String> {
    let toks: Vec<&str> = PATH_RE.find_iter(d).map(|m| m.as_str()).collect();
    let (mut pts, mut x, mut y, mut cmd, mut i) = (Vec::new(), 0.0f64, 0.0f64, None::<char>, 0usize);
    let num = |t: &str| t.parse::<f64>().map_err(|e| e.to_string());
    while i < toks.len() {
        let t = toks[i];
        let c0 = t.chars().next().unwrap();
        if t.len() == 1 && c0.is_ascii_alphabetic() {
            if c0 != 'Z' && c0 != 'z' {
                cmd = Some(c0);
            }
            i += 1;
            continue;
        }
        let c = cmd.ok_or("path data does not start with a command")?;
        match c {
            'M' | 'm' | 'L' | 'l' => {
                let (mut nx, mut ny) = (num(t)?, num(toks.get(i + 1).ok_or("odd path")?)?);
                i += 2;
                if c.is_ascii_lowercase() {
                    nx += x;
                    ny += y;
                }
                (x, y) = (nx, ny);
                cmd = Some(match c { 'M' => 'L', 'm' => 'l', o => o });
            }
            'H' | 'h' => {
                let nx = num(t)?;
                i += 1;
                x = if c == 'h' { x + nx } else { nx };
            }
            _ => {
                let ny = num(t)?;
                i += 1;
                y = if c == 'v' { y + ny } else { ny };
            }
        }
        pts.push((x, y));
    }
    Ok(pts)
}

/// `_find_by_id`: the root itself, else the first parent (document order)
/// with a direct child carrying that id.
fn find_by_id<'a, 'i>(doc: &'a roxmltree::Document<'i>, id: &str) -> Option<roxmltree::Node<'a, 'i>> {
    let root = doc.root_element();
    if root.attribute("id") == Some(id) {
        return Some(root);
    }
    for parent in root.descendants().filter(|n| n.is_element()) {
        for child in parent.children().filter(|n| n.is_element()) {
            if child.attribute("id") == Some(id) {
                return Some(child);
            }
        }
    }
    None
}

fn needle_center(north: roxmltree::Node) -> Result<(f64, f64), String> {
    let (mut xs, mut ys) = (Vec::new(), Vec::new());
    fn walk(el: roxmltree::Node, m: M, xs: &mut Vec<f64>, ys: &mut Vec<f64>) -> Result<(), String> {
        let m = match el.attribute("transform") {
            Some(tf) if !tf.is_empty() => compose(m, parse_transform(tf)?),
            _ => m,
        };
        if el.tag_name().name() == "path" {
            for (px, py) in path_points(el.attribute("d").unwrap_or(""))? {
                let (a, b, c, d, e, f) = m;
                xs.push(a * px + c * py + e);
                ys.push(b * px + d * py + f);
            }
        }
        for child in el.children().filter(|n| n.is_element()) {
            walk(child, m, xs, ys)?;
        }
        Ok(())
    }
    let mut found = false;
    for child in north.descendants().filter(|n| n.is_element()) {
        if child.attribute("id").is_some_and(|i| NEEDLE_IDS.contains(&i)) {
            found = true;
            walk(child, IDENT, &mut xs, &mut ys)?;
        }
    }
    if !found || xs.is_empty() {
        return Err(format!("no needle wires ('Wire001', 'Wire002') under '{NORTH_SIGN_ID}'"));
    }
    let mm = |v: &[f64]| (v.iter().cloned().fold(f64::INFINITY, f64::min), v.iter().cloned().fold(f64::NEG_INFINITY, f64::max));
    let ((x0, x1), (y0, y1)) = (mm(&xs), mm(&ys));
    Ok(((x0 + x1) / 2.0, (y0 + y1) / 2.0))
}

/// Apply byte-range edits (start, end, replacement) to `src`.
fn apply_edits(src: &str, mut edits: Vec<(usize, usize, String)>) -> String {
    edits.sort_by(|a, b| b.0.cmp(&a.0));
    let mut out = src.to_string();
    for (s, e, r) in edits {
        out.replace_range(s..e, &r);
    }
    out
}

/// `derive_page_templates`: returns ((plan, other) paths, warnings).
pub fn derive_page_templates(
    template: &Path,
    out_dir: &Path,
    scale: &str,
    north_deg: f64,
) -> ((PathBuf, PathBuf), Vec<String>) {
    let passthrough = (template.to_path_buf(), template.to_path_buf());
    let mut warnings = Vec::new();
    let show = template.display();
    if !template.is_file() {
        warnings.push(format!("template not found, page variants skipped: {show}"));
        return (passthrough, warnings);
    }
    let src = match std::fs::read_to_string(template) {
        Ok(s) => s,
        Err(e) => {
            warnings.push(format!("template not parseable as SVG ({e}), page variants skipped: {show}"));
            return (passthrough, warnings);
        }
    };
    let opts = roxmltree::ParsingOptions { allow_dtd: true, ..Default::default() };
    let doc = match roxmltree::Document::parse_with_options(&src, opts) {
        Ok(d) => d,
        Err(e) => {
            warnings.push(format!("template not parseable as SVG ({e}), page variants skipped: {show}"));
            return (passthrough, warnings);
        }
    };
    let keep_bar = SCALE_BAR_IDS.iter().find(|(s, _)| *s == scale).map(|(_, id)| *id);
    if keep_bar.is_none() {
        warnings.push(format!("no scale bar known for scale '{scale}'; all bars removed"));
    }
    let root_id = doc.root_element().id();
    let cut = |n: roxmltree::Node| (n.range().start, n.range().end, String::new());
    let mut common = Vec::new();
    for (bar_scale, bar_id) in SCALE_BAR_IDS {
        let hit = find_by_id(&doc, bar_id);
        if Some(bar_id) == keep_bar {
            if hit.is_none() {
                warnings.push(format!("template has no '{bar_id}' group; no scale bar will show at {bar_scale}"));
            }
            continue;
        }
        if let Some(n) = hit.filter(|n| n.id() != root_id) {
            common.push(cut(n));
        }
    }
    let north = find_by_id(&doc, NORTH_SIGN_ID);
    if north.is_none() {
        warnings.push(format!("template has no '{NORTH_SIGN_ID}' group; north sign unavailable on plan pages"));
    }
    // A bar nested inside the north sign is already gone with it on the
    // elevation variant; never emit overlapping cuts.
    let inside = |e: &(usize, usize, String), n: roxmltree::Node| e.0 >= n.range().start && e.1 <= n.range().end;

    let stem = template.file_stem().map(|s| s.to_string_lossy().into_owned()).unwrap_or_default();
    let (plan_p, other_p) = (out_dir.join(format!("{stem}_plan.svg")), out_dir.join(format!("{stem}_elev.svg")));
    if let Err(e) = std::fs::create_dir_all(out_dir) {
        warnings.push(format!("cannot create {}: {e}", out_dir.display()));
        return (passthrough, warnings);
    }

    // plan variant
    let mut plan_edits = common.clone();
    if let Some(n) = north {
        if north_deg % 360.0 != 0.0 {
            match needle_center(n) {
                Err(e) => warnings.push(format!("north sign not rotated ({e})")),
                Ok((cx, cy)) => {
                    let rot = format!("rotate({},{},{})", py_g(north_deg), py_fixed(cx, 4), py_fixed(cy, 4));
                    match n.attribute_node("transform") {
                        Some(a) if !a.value().is_empty() => {
                            let r = a.range_value();
                            plan_edits.push((r.start, r.end, format!("{} {rot}", &src[r.clone()])));
                        }
                        Some(a) => {
                            let r = a.range_value();
                            plan_edits.push((r.start, r.end, rot));
                        }
                        None => {
                            // after "<qname"
                            let s = n.range().start + 1;
                            let qlen = src[s..].find(|c: char| c.is_whitespace() || c == '>' || c == '/').unwrap();
                            plan_edits.push((s + qlen, s + qlen, format!(" transform=\"{rot}\"")));
                        }
                    }
                }
            }
        }
    }
    // elevation variant
    let mut other_edits: Vec<_> = match north.filter(|n| n.id() != root_id) {
        Some(n) => common.iter().filter(|e| !inside(e, n)).cloned().chain([cut(n)]).collect(),
        None => common.clone(),
    };
    other_edits.retain(|e| e.0 != e.1 || !e.2.is_empty());
    for (p, edits) in [(&plan_p, plan_edits), (&other_p, other_edits)] {
        if let Err(e) = std::fs::write(p, apply_edits(&src, edits)) {
            warnings.push(format!("cannot write {}: {e}", p.display()));
        }
    }
    ((plan_p, other_p), warnings)
}
