//! Port of `dxf_export.py` (`write_dxf` sheet + `write_dxf_split`
//! per-element files). Bar (user decision 2026-11-20): the same drawing
//! content when read back, not byte-identical files. The boilerplate (header,
//! tables, blocks, root objects) is the R2010 skeleton ezdxf writes,
//! shipped as `resources/dxf_template_r2010.dxf` (tools/gen_dxf_template.py);
//! this fills in layers, entities, image definitions + their reactors and
//! the handle seed exactly the way ezdxf does. Proven by
//! `tests/test_rust_cli_dxf.py` (tag `last-python`) (ezdxf reads both, compares every entity,
//! and audits the Rust file).

use crate::project::{origin_text_lines, z0_altitude_text, Project};
use crate::pyval::{py_float_repr, py_str};
use serde_json::Value as J;
use std::path::{Component, Path, PathBuf};

const TEXT_EM_PRINT_MM: f64 = 1.75;
const ORIGIN_TEXT_X_MM: f64 = 400.0;
const ORIGIN_TEXT_Y_MM: f64 = 250.0;
const Z0_TEXT_LIFT_MM: f64 = 150.0;
const DXF_BAD: &str = "<>/\\\":;?*|=`";

fn scale_denom(proj: Option<&Project>) -> i64 {
    proj.map(|p| py_str(&p.scale))
        .and_then(|s| s.split(':').nth(1).and_then(|d| d.trim().parse::<i64>().ok()))
        .unwrap_or(100)
}

fn sanitize_layer(name: &str) -> String {
    let s: String = name.chars().map(|c| if DXF_BAD.contains(c) { '_' } else { c }).collect();
    let s = s.trim().to_string();
    if s.is_empty() { "Layer".into() } else { s }
}

/// `_layer_names`: element name -> unique (case-insensitive) layer name.
fn layer_names(elements: &[J]) -> Vec<(String, String)> {
    let mut used: Vec<String> = vec!["z0".into()];
    let mut out = Vec::new();
    for el in elements {
        let name = el["name"].as_str().unwrap_or("");
        let base = sanitize_layer(name);
        let (mut cand, mut i) = (base.clone(), 1);
        while used.contains(&cand.to_lowercase()) {
            i += 1;
            cand = format!("{base}_{i}");
        }
        used.push(cand.to_lowercase());
        // Python dict: a repeated element name keeps its first position but
        // takes the latest layer name
        match out.iter_mut().find(|(n, _): &&mut (String, String)| n == name) {
            Some(e) => e.1 = cand,
            None => out.push((name.to_string(), cand)),
        }
    }
    out
}

/// `os.path.relpath(path, start)` (lexical, on absolute paths).
pub fn py_relpath(path: &Path, start: &Path) -> PathBuf {
    let abs = |p: &Path| -> Vec<String> {
        let p = if p.is_absolute() { p.to_path_buf() } else { std::env::current_dir().unwrap_or_default().join(p) };
        let mut v: Vec<String> = Vec::new();
        for c in p.components() {
            match c {
                Component::ParentDir => { v.pop(); }
                Component::Normal(s) => v.push(s.to_string_lossy().into_owned()),
                _ => {}
            }
        }
        v
    };
    let (a, b) = (abs(path), abs(start));
    let common = a.iter().zip(&b).take_while(|(x, y)| x == y).count();
    let mut out = PathBuf::new();
    for _ in common..b.len() {
        out.push("..");
    }
    for s in &a[common..] {
        out.push(s);
    }
    if out.as_os_str().is_empty() { PathBuf::from(".") } else { out }
}

type Pairs = Vec<(u16, String)>;

/// A DXF document being filled: the skeleton's group-code pairs.
struct Doc {
    p: Pairs,
    seed: u64,
    layers: Vec<Pairs>,
    entities: Vec<Pairs>,
    objects: Vec<Pairs>,
    root_entries: Pairs,
    image_dict: Option<(String, Pairs)>, // handle, entries
    msp: String,
    layer_owner: String,
    plotstyle: String,
    material: String,
}

fn parse(text: &str) -> Pairs {
    let lines: Vec<&str> = text.lines().collect();
    lines.chunks(2).filter(|c| c.len() == 2).map(|c| (c[0].trim().parse().unwrap_or(999), c[1].to_string())).collect()
}

fn f(v: f64) -> String {
    py_float_repr(v)
}

impl Doc {
    fn new(res: &Path) -> Result<Self, String> {
        let text = std::fs::read_to_string(res.join("dxf_template_r2010.dxf")).map_err(|e| e.to_string())?;
        let p = parse(&text);
        let find = |code: u16, val: &str, from: usize| p.iter().skip(from).position(|(c, v)| *c == code && v == val).map(|i| i + from);
        let hs = find(9, "$HANDSEED", 0).ok_or("no $HANDSEED")?;
        let seed = u64::from_str_radix(&p[hs + 1].1, 16).map_err(|e| e.to_string())?;
        // *Model_Space block record handle
        let br = find(2, "BLOCK_RECORD", 0).ok_or("no BLOCK_RECORD table")?;
        let mut msp = String::new();
        let mut i = br;
        while i < p.len() && !(p[i].0 == 0 && p[i].1 == "ENDTAB") {
            if p[i].0 == 0 && p[i].1 == "BLOCK_RECORD" {
                let mut j = i + 1;
                let mut h = String::new();
                while j < p.len() && p[j].0 != 0 {
                    if p[j].0 == 5 { h = p[j].1.clone(); }
                    if p[j].0 == 2 && p[j].1 == "*Model_Space" { msp = h.clone(); }
                    j += 1;
                }
                i = j;
            } else {
                i += 1;
            }
        }
        // layer "0": its owner, plot style and material handles
        let lt = find(2, "LAYER", 0).ok_or("no LAYER table")?;
        let l0 = find(0, "LAYER", lt + 1).ok_or("no layer 0")?;
        let mut j = l0 + 1;
        let (mut owner, mut ps, mut mat) = (String::new(), String::new(), String::new());
        while p[j].0 != 0 {
            match p[j].0 {
                330 => owner = p[j].1.clone(),
                390 => ps = p[j].1.clone(),
                347 => mat = p[j].1.clone(),
                _ => {}
            }
            j += 1;
        }
        Ok(Doc { p, seed, layers: vec![], entities: vec![], objects: vec![], root_entries: vec![], image_dict: None,
                 msp, layer_owner: owner, plotstyle: ps, material: mat })
    }

    fn handle(&mut self) -> String {
        let h = format!("{:X}", self.seed);
        self.seed += 1;
        h
    }

    fn add_layer(&mut self, name: &str) {
        let h = self.handle();
        let s = |c: u16, v: &str| (c, v.to_string());
        self.layers.push(vec![
            s(0, "LAYER"), s(5, &h), s(330, &self.layer_owner.clone()), s(100, "AcDbSymbolTableRecord"),
            s(100, "AcDbLayerTableRecord"), s(2, name), s(70, "0"), s(62, "7"), s(6, "Continuous"),
            s(370, "-3"), s(390, &self.plotstyle.clone()), s(347, &self.material.clone()),
        ]);
    }

    fn entity_head(&mut self, kind: &str, layer: &str) -> (String, Pairs) {
        let h = self.handle();
        let v = vec![(0, kind.to_string()), (5, h.clone()), (330, self.msp.clone()), (100, "AcDbEntity".into()), (8, layer.to_string())];
        (h, v)
    }

    fn add_line(&mut self, a: (f64, f64), b: (f64, f64), layer: &str, lineweight: Option<i32>) {
        let (_, mut e) = self.entity_head("LINE", layer);
        if let Some(lw) = lineweight {
            e.push((370, lw.to_string()));
        }
        e.extend([(100, "AcDbLine".into()), (10, f(a.0)), (20, f(a.1)), (30, f(0.0)), (11, f(b.0)), (21, f(b.1)), (31, f(0.0))]);
        self.entities.push(e);
    }

    fn add_point(&mut self, a: (f64, f64), layer: &str) {
        let (_, mut e) = self.entity_head("POINT", layer);
        e.extend([(100, "AcDbPoint".into()), (10, f(a.0)), (20, f(a.1)), (30, f(0.0))]);
        self.entities.push(e);
    }

    fn add_mtext(&mut self, text: &str, x: f64, y: f64, height: f64, layer: &str) {
        let (_, mut e) = self.entity_head("MTEXT", layer);
        e.extend([(100, "AcDbMText".into()), (10, f(x)), (20, f(y)), (30, f(0.0)), (40, f(height)), (71, "1".into())]);
        // text longer than 250 chars goes in 3-chunks first (DXF rule)
        let chars: Vec<char> = text.chars().collect();
        let mut rest: &[char] = &chars;
        while rest.len() > 250 {
            e.push((3, rest[..250].iter().collect()));
            rest = &rest[250..];
        }
        e.push((1, rest.iter().collect()));
        self.entities.push(e);
    }

    fn image_dict_handle(&mut self) -> String {
        if let Some((h, _)) = &self.image_dict {
            return h.clone();
        }
        let vars = self.handle();
        let dict = self.handle();
        let root = self.root_handle();
        self.root_entries.extend([(3, "ACAD_IMAGE_VARS".into()), (350, vars.clone()), (3, "ACAD_IMAGE_DICT".into()), (350, dict.clone())]);
        self.objects.push(vec![
            (0, "RASTERVARIABLES".into()), (5, vars), (102, "{ACAD_REACTORS".into()), (330, root.clone()), (102, "}".into()),
            (330, root.clone()), (100, "AcDbRasterVariables".into()), (90, "0".into()), (70, "0".into()), (71, "1".into()), (72, "3".into()),
        ]);
        self.image_dict = Some((dict.clone(), vec![]));
        dict
    }

    fn root_handle(&self) -> String {
        let objs = self.p.iter().position(|(c, v)| *c == 2 && v == "OBJECTS").unwrap();
        let d = self.p.iter().skip(objs).position(|(c, v)| *c == 0 && v == "DICTIONARY").unwrap() + objs;
        self.p[d + 1].1.clone()
    }

    #[allow(clippy::too_many_arguments)]
    fn add_image(&mut self, filename: &str, px: (u64, u64), insert: (f64, f64), size: (f64, f64), layer: &str) {
        let dict = self.image_dict_handle();
        let def = self.handle();
        let (img, mut e) = self.entity_head("IMAGE", layer);
        let reactor = self.handle();
        // ezdxf: u = (size_x / px_w, 0), v = from_deg_angle(90) * (size_y / px_h)
        let (ul, vl) = (size.0 / px.0 as f64, size.1 / px.1 as f64);
        let rad = 90f64.to_radians();
        e.extend([
            (100, "AcDbRasterImage".into()), (90, "0".into()),
            (10, f(insert.0)), (20, f(insert.1)), (30, f(0.0)),
            (11, f(ul)), (21, f(0.0)), (31, f(0.0)),
            (12, f(rad.cos() * vl)), (22, f(rad.sin() * vl)), (32, f(0.0)),
            (13, f(px.0 as f64)), (23, f(px.1 as f64)),
            (340, def.clone()), (70, "3".into()), (280, "0".into()), (281, "50".into()), (282, "50".into()), (283, "0".into()),
            (360, reactor.clone()), (71, "1".into()), (91, "2".into()),
            (14, f(-0.5)), (24, f(-0.5)), (14, f(px.0 as f64 - 0.5)), (24, f(px.1 as f64 - 0.5)), (290, "0".into()),
        ]);
        self.entities.push(e);
        if let Some((_, entries)) = self.image_dict.as_mut() {
            entries.extend([(3, filename.to_string()), (350, def.clone())]);
        }
        self.objects.push(vec![
            (0, "IMAGEDEF".into()), (5, def), (102, "{ACAD_REACTORS".into()), (330, dict.clone()), (330, reactor.clone()),
            (102, "}".into()), (330, dict), (100, "AcDbRasterImageDef".into()), (90, "0".into()), (1, filename.to_string()),
            (10, f(px.0 as f64)), (20, f(px.1 as f64)), (11, f(0.01)), (21, f(0.01)), (280, "1".into()), (281, "0".into()),
        ]);
        self.objects.push(vec![
            (0, "IMAGEDEF_REACTOR".into()), (5, reactor), (330, img.clone()), (100, "AcDbRasterImageDefReactor".into()),
            (90, "2".into()), (330, img),
        ]);
    }

    fn finish(mut self) -> String {
        let mut p = std::mem::take(&mut self.p);
        let pos = |p: &Pairs, code: u16, val: &str, from: usize| p.iter().skip(from).position(|(c, v)| *c == code && v == val).map(|i| i + from).unwrap();
        // objects: image dictionary, then append everything before OBJECTS' ENDSEC
        let mut objs: Vec<Pairs> = Vec::new();
        if let Some((h, entries)) = self.image_dict.take() {
            let root = {
                let o = pos(&p, 2, "OBJECTS", 0);
                p[pos(&p, 0, "DICTIONARY", o) + 1].1.clone()
            };
            let mut d: Pairs = vec![(0, "DICTIONARY".into()), (5, h), (330, root), (100, "AcDbDictionary".into()), (281, "1".into())];
            d.extend(entries);
            objs.push(d);
        }
        objs.extend(std::mem::take(&mut self.objects));
        let o = pos(&p, 2, "OBJECTS", 0);
        let end_o = pos(&p, 0, "ENDSEC", o);
        p.splice(end_o..end_o, objs.into_iter().flatten());
        // root dictionary entries
        if !self.root_entries.is_empty() {
            let d = pos(&p, 0, "DICTIONARY", o);
            let next = p.iter().skip(d + 1).position(|(c, _)| *c == 0).unwrap() + d + 1;
            p.splice(next..next, std::mem::take(&mut self.root_entries));
        }
        // entities
        let e = pos(&p, 2, "ENTITIES", 0);
        let end_e = pos(&p, 0, "ENDSEC", e);
        p.splice(end_e..end_e, std::mem::take(&mut self.entities).into_iter().flatten());
        // layers + count
        let lt = pos(&p, 2, "LAYER", 0);
        let cnt = p.iter().skip(lt).position(|(c, _)| *c == 70).unwrap() + lt;
        let n: i64 = p[cnt].1.trim().parse().unwrap_or(0);
        p[cnt].1 = (n + self.layers.len() as i64).to_string();
        let end_t = pos(&p, 0, "ENDTAB", lt);
        p.splice(end_t..end_t, std::mem::take(&mut self.layers).into_iter().flatten());
        // image classes (ezdxf adds them with the first image def)
        if p.iter().any(|(c, v)| *c == 0 && v == "IMAGE") && !p.iter().any(|(c, v)| *c == 1 && v == "IMAGEDEF") {
            let cl = pos(&p, 2, "CLASSES", 0);
            let end_c = pos(&p, 0, "ENDSEC", cl);
            let class = |name: &str, cpp: &str, f90: &str, f281: &str| -> Pairs {
                vec![(0, "CLASS".into()), (1, name.into()), (2, cpp.into()), (3, "ISM".into()), (90, f90.into()), (91, "0".into()), (280, "0".into()), (281, f281.into())]
            };
            let c: Vec<Pairs> = vec![
                class("IMAGE", "AcDbRasterImage", "2175", "1"),
                class("IMAGEDEF", "AcDbRasterImageDef", "0", "0"),
                class("IMAGEDEF_REACTOR", "AcDbRasterImageDefReactor", "1", "0"),
            ];
            p.splice(end_c..end_c, c.into_iter().flatten());
        }
        let hs = pos(&p, 9, "$HANDSEED", 0);
        p[hs + 1].1 = format!("{:X}", self.seed);
        let mut out = String::new();
        for (c, v) in p {
            out.push_str(&format!("{c:>3}\n{v}\n"));
        }
        out
    }
}

fn num(v: &J) -> f64 {
    v.as_f64().unwrap_or(0.0)
}

fn layer_of<'a>(layers: &'a [(String, String)], name: &str) -> &'a str {
    layers.iter().rev().find(|(n, _)| n == name).map(|(_, l)| l.as_str()).unwrap_or("0")
}

/// `_add_element`.
#[allow(clippy::too_many_arguments)]
fn add_element(doc: &mut Doc, el: &J, layer: &str, arm: f64, dxf_dir: &Path, warnings: &mut Vec<String>, dx: f64, dy: f64, tile: bool) -> Result<(), String> {
    let name = el["name"].as_str().unwrap_or("");
    for t in crate::cadimage::compute_image_tiles(&el["image"], warnings, tile)? {
        let fp = t["filepath"].as_str().unwrap_or("");
        if !Path::new(fp).is_file() {
            warnings.push(format!("{name}: image not found or unreadable: {fp} (reference written anyway; regenerate with 'cloud2section run')"));
        }
        let rel = py_relpath(Path::new(fp), dxf_dir);
        let rel = rel.to_string_lossy().replace('\\', "/");
        let (cx, cy, xs, ys) = (num(&t["cx"]), num(&t["cy"]), num(&t["xsize"]), num(&t["ysize"]));
        let px = (t["px_w"].as_u64().unwrap_or(1), t["px_h"].as_u64().unwrap_or(1));
        doc.add_image(&rel, px, (cx - xs / 2.0 + dx, cy - ys / 2.0 + dy), (xs, ys), layer);
    }
    for d in [&el["datum_a"], &el["datum_b"]] {
        let (cx, cy) = (num(&d["cx"]) + dx, num(&d["cy"]) + dy);
        doc.add_line((cx - arm, cy), (cx + arm, cy), layer, None);
        doc.add_line((cx, cy - arm), (cx, cy + arm), layer, None);
        doc.add_point((cx, cy), layer);
    }
    let sl = &el["section_line"];
    if !sl.is_null() {
        doc.add_line((num(&sl["x1"]) + dx, num(&sl["y1"]) + dy), (num(&sl["x2"]) + dx, num(&sl["y2"]) + dy), layer, Some(35));
    }
    Ok(())
}

/// `write_dxf`: the combined sheet. Returns warnings.
pub fn write_dxf(layout: &J, dxf_path: &Path, proj: Option<&Project>, res: &Path) -> Result<Vec<String>, String> {
    let mut warnings = Vec::new();
    let mut doc = Doc::new(res)?;
    let origin_lines = proj.map(origin_text_lines).unwrap_or_default();
    let z0_text = proj.and_then(|p| z0_altitude_text(p, layout["zero_z_m"].as_f64().unwrap_or(0.0)));
    let text_h = TEXT_EM_PRINT_MM * scale_denom(proj) as f64;
    let tile = proj.map(|p| p.tile_big_png).unwrap_or(false);
    let elements: Vec<J> = layout["elements"].as_array().cloned().unwrap_or_default();
    let layers = layer_names(&elements);
    for (_, l) in &layers {
        doc.add_layer(l);
    }
    if !layout["z0_line"].is_null() {
        doc.add_layer("Z0");
    }
    let dir = dxf_path.parent().unwrap_or(Path::new(""));
    let arm = num(&layout["arm"]);
    for el in &elements {
        let layer = layer_of(&layers, el["name"].as_str().unwrap_or("")).to_string();
        add_element(&mut doc, el, &layer, arm, dir, &mut warnings, 0.0, 0.0, tile)?;
        if el["kind"] == "plan" && !origin_lines.is_empty() {
            doc.add_mtext(&origin_lines.join("\\P"), ORIGIN_TEXT_X_MM, ORIGIN_TEXT_Y_MM + text_h, text_h, &layer);
        }
    }
    let z0 = &layout["z0_line"];
    if !z0.is_null() {
        doc.add_line((num(&z0["x1"]), num(&z0["y1"])), (num(&z0["x2"]), num(&z0["y2"])), "Z0", Some(25));
        if let Some(t) = &z0_text {
            doc.add_mtext(t, num(&z0["x1"]), num(&z0["y1"]) + Z0_TEXT_LIFT_MM + text_h, text_h, "Z0");
        }
    }
    std::fs::write(dxf_path, doc.finish()).map_err(|e| e.to_string())?;
    Ok(warnings)
}

/// `write_dxf_split`: one DXF per element in `out_dir`.
pub fn write_dxf_split(layout: &J, out_dir: &Path, proj: Option<&Project>, res: &Path) -> Result<(Vec<PathBuf>, Vec<String>), String> {
    let mut warnings = Vec::new();
    let mut written = Vec::new();
    let elements: Vec<J> = layout["elements"].as_array().cloned().unwrap_or_default();
    let layers = layer_names(&elements);
    let origin_lines = proj.map(origin_text_lines).unwrap_or_default();
    let z0_text = proj.and_then(|p| z0_altitude_text(p, layout["zero_z_m"].as_f64().unwrap_or(0.0)));
    let text_h = TEXT_EM_PRINT_MM * scale_denom(proj) as f64;
    let tile = proj.map(|p| p.tile_big_png).unwrap_or(false);
    let (arm, cross) = (num(&layout["arm"]), num(&layout["cross_offset"]));
    for el in &elements {
        let mut doc = Doc::new(res)?;
        let layer = layer_of(&layers, el["name"].as_str().unwrap_or("")).to_string();
        doc.add_layer(&layer);
        let (dx, dy) = (-num(&el["anchor_x"]), -num(&el["anchor_y"]));
        add_element(&mut doc, el, &layer, arm, out_dir, &mut warnings, dx, dy, tile)?;
        if el["kind"] == "plan" {
            if !origin_lines.is_empty() {
                doc.add_mtext(&origin_lines.join("\\P"), ORIGIN_TEXT_X_MM, ORIGIN_TEXT_Y_MM + text_h, text_h, &layer);
            }
        } else {
            doc.add_layer("Z0");
            let img = &el["image"];
            let x1 = num(&img["cx"]) - num(&img["xsize"]) / 2.0 + dx - cross;
            let x2 = num(&img["cx"]) + num(&img["xsize"]) / 2.0 + dx + cross;
            doc.add_line((x1, 0.0), (x2, 0.0), "Z0", Some(25));
            if let Some(t) = &z0_text {
                doc.add_mtext(t, x1, Z0_TEXT_LIFT_MM + text_h, text_h, "Z0");
            }
        }
        let stem = Path::new(img_fp(el)).file_stem().map(|s| s.to_string_lossy().into_owned()).unwrap_or_default();
        let s = sanitize_layer(&stem);
        let path = out_dir.join(format!("{}.dxf", if s.is_empty() { layer.clone() } else { s }));
        std::fs::write(&path, doc.finish()).map_err(|e| e.to_string())?;
        written.push(path);
    }
    Ok((written, warnings))
}

fn img_fp(el: &J) -> &str {
    el["image"]["filepath"].as_str().unwrap_or("")
}

