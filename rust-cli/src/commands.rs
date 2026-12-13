//! End-to-end commands built from the ported pieces -- ports of cli.py's
//! `info`, `export macro` and `export images`. Same stdout/stderr text and
//! files as the Python CLI (`tests/test_rust_cli_commands.py`, tag `last-python`).

use crate::project::{bundled_template_file, load_project, Project};
use crate::pyjson::{dumps_indent2, py_eq};
use crate::pyval::{py_fixed, py_str, truthy};
use serde_json::Value as J;
use std::path::{Path, PathBuf};

/// A failed command: message for stderr + exit code (click's
/// `ClickException` prints "Error: <msg>" and exits 1).
pub struct CmdError(pub String, pub u8);

type R<T> = Result<T, CmdError>;

fn err(msg: impl Into<String>) -> CmdError {
    CmdError(msg.into(), 1)
}

/// Where the bundled resources (title-block SVGs, macro header/footer) are:
/// `C2S_RESOURCES`, else the first `resources` folder above
/// the executable (dev checkout: rust-cli/target/release/c2s).
pub fn resources_dir() -> PathBuf {
    if let Some(p) = std::env::var_os("C2S_RESOURCES") {
        return PathBuf::from(p);
    }
    if let Ok(exe) = std::env::current_exe() {
        for dir in exe.ancestors().skip(1) {
            // installed (<prefix>/share/cloud2section/resources) or a checkout
            for rel in ["share/cloud2section/resources", "resources"] {
                let cand = dir.join(rel);
                if cand.join("freecad_macro_header.txt").is_file() {
                    return cand;
                }
            }
        }
    }
    PathBuf::from("resources")
}

fn load(toml: &Path) -> R<Project> {
    load_project(toml).map_err(|e| err(e.to_string()))
}

/// `_export_paths`: (proj, sections.json path, base output name).
fn export_paths(toml: &Path) -> R<(Project, PathBuf, String)> {
    let proj = load(toml)?;
    let meta = proj.output_dir.join("sections.json");
    if !meta.is_file() {
        let dir = proj.output_dir.file_name().map(|s| s.to_string_lossy().into_owned()).unwrap_or_default();
        let tf = toml.file_name().map(|s| s.to_string_lossy().into_owned()).unwrap_or_default();
        return Err(err(format!(
            "no sections.json in {dir}/, render the images first:  cloud2section run {tf}"
        )));
    }
    let base = py_str(&proj.name).replace(' ', "_");
    Ok((proj, meta, base))
}

/// `layout.load_layout(path, persist=True)`: compute the layout and pin its
/// anchors back into sections.json (best effort, like Python).
pub fn load_layout_persist(meta_path: &Path) -> R<J> {
    let text = std::fs::read_to_string(meta_path).map_err(|e| err(e.to_string()))?;
    let mut meta: J = serde_json::from_str(&text).map_err(|e| err(e.to_string()))?;
    crate::run::relocate_images(&mut meta, meta_path);
    let layout = crate::layout::compute_layout(&meta);
    let anchors = &layout["anchors"];
    let same = meta.get("layout").is_some_and(|l| py_eq(l, anchors));
    if !same {
        if let Some(o) = meta.as_object_mut() {
            o.insert("layout".into(), anchors.clone());
            let _ = std::fs::write(meta_path, dumps_indent2(&meta));
        }
    }
    Ok(layout)
}

/// `name` in the folder for CAD exports (made if needed).
fn cad_join(toml: &Path, proj: &Project, name: &str) -> PathBuf {
    let dir = crate::folders::cad_dir(toml, proj.files_dir.as_deref());
    let _ = std::fs::create_dir_all(&dir);
    dir.join(name)
}

/// `freecad_macro.generate_macro(meta_path, macro_path, proj, persist_anchors=True)`:
/// returns the warnings.
pub fn generate_macro(proj: &Project, meta_path: &Path, macro_path: &Path, res: &Path) -> R<Vec<String>> {
    let layout = load_layout_persist(meta_path)?;
    let mut warnings = Vec::new();
    let mut variants: Option<(String, String)> = None;
    if let Some(ps) = &proj.page_template {
        let tpl = res.join(bundled_template_file(ps));
        let scale = if truthy(&proj.scale) { py_str(&proj.scale) } else { "1:100".into() };
        let out_dir = meta_path.parent().unwrap_or(Path::new(""));
        let ((plan, other), w) = crate::template_svg::derive_page_templates(&tpl, out_dir, &scale, proj.north_deg);
        warnings.extend(w);
        variants = Some((plan.to_string_lossy().into_owned(), other.to_string_lossy().into_owned()));
    }
    let tv = variants.as_ref().map(|(a, b)| (a.as_str(), b.as_str()));
    let text = crate::freecad_macro::render_macro(&layout, &mut warnings, Some(proj), tv, res)
        .map_err(|e| err(e.to_string()))?;
    std::fs::write(macro_path, text).map_err(|e| err(e.to_string()))?;
    Ok(warnings)
}

/// `cloud2section export macro`. Returns stdout text.
pub fn export_macro(toml: &Path, output: Option<&Path>, res: &Path) -> R<(String, Vec<String>)> {
    let (proj, meta_path, base) = export_paths(toml)?;
    let macro_path = output.map(Path::to_path_buf).unwrap_or_else(|| cad_join(toml, &proj, &format!("{base}.FCMacro")));
    let warnings = generate_macro(&proj, &meta_path, &macro_path, res)?;
    Ok((format!("Done: FreeCAD macro {}\n", macro_path.display()), warnings))
}

/// `cloud2section export dxf [-o OUT] [--split/--no-split]`.
pub fn export_dxf(toml: &Path, output: Option<&Path>, split: bool, res: &Path) -> R<(String, Vec<String>)> {
    let (proj, meta_path, base) = export_paths(toml)?;
    let dxf_path = output.map(Path::to_path_buf).unwrap_or_else(|| cad_join(toml, &proj, &format!("{base}.dxf")));
    let layout = load_layout_persist(&meta_path)?;
    let mut warnings = crate::dxf::write_dxf(&layout, &dxf_path, Some(&proj), res).map_err(err)?;
    let mut out = format!("Done: DXF sheet {}\n", dxf_path.display());
    if split {
        let (written, w2) = crate::dxf::write_dxf_split(&layout, &proj.output_dir, Some(&proj), res).map_err(err)?;
        for w in w2 {
            if !warnings.contains(&w) {
                warnings.push(w);
            }
        }
        let od = proj.output_dir.file_name().map(|s| s.to_string_lossy().into_owned()).unwrap_or_default();
        out += &format!("Done: {} per-element DXF(s) in {od}/\n", written.len());
    }
    Ok((out, warnings))
}

/// `cloud2section export ifc [-o OUT]`.
pub fn export_ifc(toml: &Path, output: Option<&Path>) -> R<(String, Vec<String>)> {
    let (proj, meta_path, base) = export_paths(toml)?;
    let ifc_path = output.map(Path::to_path_buf).unwrap_or_else(|| cad_join(toml, &proj, &format!("{base}.ifc")));
    let layout = load_layout_persist(&meta_path)?;
    let warnings = crate::ifc::write_ifc(&layout, &ifc_path, Some(&proj)).map_err(err)?;
    Ok((format!("Done: IFC {}\n", ifc_path.display()), warnings))
}

/// `cloud2section export images`.
pub fn export_images(toml: &Path, output: Option<&Path>) -> R<(String, Vec<String>)> {
    let (proj, meta_path, base) = export_paths(toml)?;
    let text = std::fs::read_to_string(&meta_path).map_err(|e| err(e.to_string()))?;
    let mut meta: J = serde_json::from_str(&text).map_err(|e| err(e.to_string()))?;
    crate::run::relocate_images(&mut meta, &meta_path);
    let out_dir = output.map(Path::to_path_buf).unwrap_or_else(|| crate::folders::images_dir(toml, proj.files_dir.as_deref(), &base));
    std::fs::create_dir_all(&out_dir).map_err(|e| err(e.to_string()))?;
    let (mut written, mut warnings) = (0, Vec::new());
    for img in meta.get("images").and_then(J::as_array).into_iter().flatten() {
        let src = PathBuf::from(img.get("filepath").and_then(J::as_str).unwrap_or(""));
        if !src.is_file() {
            let name = img.get("name").and_then(J::as_str).unwrap_or("?");
            warnings.push(format!("{name}: image not found, skipped: {}", src.display()));
            continue;
        }
        let dst = out_dir.join(src.file_name().unwrap());
        std::fs::copy(&src, &dst).map_err(|e| err(e.to_string()))?;
        // shutil.copy2 also keeps the modification time
        if let Ok(m) = std::fs::metadata(&src).and_then(|m| m.modified()) {
            if let Ok(f) = std::fs::File::options().write(true).open(&dst) {
                let _ = f.set_modified(m);
            }
        }
        written += 1;
    }
    Ok((format!("Done: {written} image(s) in {}/\n", out_dir.display()), warnings))
}

/// `cloud2section info`.
pub fn info(toml: &Path) -> R<String> {
    let p = load(toml)?;
    let mut o = String::new();
    o += &format!("\nProject : {}\n", py_str(&p.name));
    o += &format!("Clouds  ({}):\n", p.clouds.len());
    for c in &p.clouds {
        o += &format!("  {}: {}\n", c.name, c.path.display());
    }
    o += &format!("Output  : {}\n", p.output_dir.display());
    o += &format!(
        "Defaults: cell_size={} mm, slab_depth={} m, n_voxel_layers={}\n",
        py_fixed(p.cell_size * 1000.0, 0), py_fixed(p.slab_depth, 2), p.n_voxel_layers
    );
    o += &format!("\nSections: {} total\n", p.facades.len() + p.sections.len() + p.plans.len());
    let names = |v: Vec<&str>| v.join(", ");
    if !p.facades.is_empty() {
        o += &format!("  Facades  ({}): {}\n", p.facades.len(), names(p.facades.iter().map(|f| f.name.as_str()).collect()));
    }
    if !p.sections.is_empty() {
        o += &format!("  Sections ({}): {}\n", p.sections.len(), names(p.sections.iter().map(|f| f.name.as_str()).collect()));
    }
    if !p.plans.is_empty() {
        let v: Vec<String> = p.plans.iter()
            .map(|q| format!("{} (Z {} to {})", q.name, py_fixed(q.z_bottom, 2), py_fixed(q.z_top, 2)))
            .collect();
        o += &format!("  Plans    ({}): {}\n", p.plans.len(), v.join(", "));
    }
    o += "\n";
    Ok(o)
}

/// `cloud2section init` (template text shared: resources/init_template.toml.txt).
pub fn init(name: &str, las_file: &str, output: Option<&str>, res: &Path) -> R<(String, Vec<String>)> {
    use crate::pyval::py_repr_str;
    let stem = name.replace(' ', "_");
    let out = PathBuf::from(output.map(str::to_string).unwrap_or_else(|| format!("{stem}.toml")));
    let tpl = std::fs::read_to_string(res.join("init_template.toml.txt")).map_err(|e| err(e.to_string()))?;
    let cloud_name = Path::new(las_file).file_name().map(|s| s.to_string_lossy().into_owned()).unwrap_or_default();
    let out_name = out.file_name().map(|s| s.to_string_lossy().into_owned()).unwrap_or_default();
    let content = tpl
        .replace("{stem}", &stem)
        .replace("{out_name}", &out_name)
        .replace("{name_repr}", &py_repr_str(name))
        .replace("{cloud_name_repr}", &py_repr_str(&cloud_name))
        .replace("{las_repr}", &py_repr_str(las_file));
    std::fs::write(&out, content).map_err(|e| err(e.to_string()))?;
    let o = out.display();
    Ok((format!(
        "Project template created: {o}\n\nNext steps:\n  1. Edit {o} -- replace placeholder points with your CloudCompare picks\n  2. Run: cloud2section run {o}\n"
    ), vec![]))
}
