//! The project's own folder: "<toml stem> ScanArc toolkit" next to the .toml,
//! one subfolder per kind of output. Only the .toml (and the app's hidden
//! autosave) stay beside it.
//!
//! The layout is used when the TOML names the folder (`files = ...`); the
//! desktop app writes that key and moves an old project's files on save
//! (`migrate`). A TOML without the key keeps the old layout (renders in
//! `sections`, exports beside the TOML), so old command-line projects and
//! the recorded tests behave as before.

use crate::pyjson::dumps_indent2;
use crate::state::State;
use serde_json::Value as J;
use std::path::{Path, PathBuf};

pub const RENDERS: &str = "Renders";
pub const CAD: &str = "CAD";
pub const IMAGES: &str = "Images";
pub const PANORAMAS: &str = "Panoramas";
pub const SCREENSHOTS: &str = "Screenshots";
pub const WEB: &str = "Web";

/// "<toml stem> ScanArc toolkit".
pub fn folder_name(toml: &Path) -> String {
    format!("{} ScanArc toolkit", toml.file_stem().unwrap_or_default().to_string_lossy())
}

/// `files/<sub>`, or None in the old layout.
pub fn sub(files: Option<&Path>, sub: &str) -> Option<PathBuf> {
    files.map(|f| f.join(sub))
}

/// Where the FreeCAD macro, DXF and IFC go: `files/CAD`, else beside the TOML.
pub fn cad_dir(toml: &Path, files: Option<&Path>) -> PathBuf {
    sub(files, CAD).unwrap_or_else(|| toml.parent().unwrap_or(Path::new("")).to_path_buf())
}

/// Where `export images` copies the renders: `files/Images`, else `<base>_images`.
pub fn images_dir(toml: &Path, files: Option<&Path>, base: &str) -> PathBuf {
    sub(files, IMAGES).unwrap_or_else(|| toml.parent().unwrap_or(Path::new("")).join(format!("{base}_images")))
}

/// The new layout for a project that has no files of its own yet (new
/// project, first save, Save As).
pub fn adopt(st: &mut State, toml: &Path) {
    let f = folder_name(toml);
    st.project.output_dir = format!("{f}/{RENDERS}");
    st.project.files = f;
}

/// Rename `from` to `to` unless `to` exists. A line for the log either way.
fn move_one(from: &Path, to: &Path, log: &mut Vec<String>) -> bool {
    if !from.exists() {
        return false;
    }
    if to.exists() {
        log.push(format!("Not moved, {} already exists: {}", to.display(), from.display()));
        return false;
    }
    if let Some(p) = to.parent() {
        let _ = std::fs::create_dir_all(p);
    }
    match std::fs::rename(from, to) {
        Ok(()) => {
            log.push(format!("Moved {} -> {}", from.display(), to.display()));
            true
        }
        Err(e) => {
            log.push(format!("Could not move {}: {e}", from.display()));
            false
        }
    }
}

/// sections.json keeps absolute image paths: point them into the new folder.
fn repoint_meta(meta: &Path, old: &Path, new: &Path) -> Result<(), String> {
    let text = std::fs::read_to_string(meta).map_err(|e| e.to_string())?;
    let mut data: J = serde_json::from_str(&text).map_err(|e| e.to_string())?;
    for img in data.get_mut("images").and_then(J::as_array_mut).into_iter().flatten() {
        if let Some(J::String(fp)) = img.get_mut("filepath") {
            if let Ok(rest) = Path::new(fp.as_str()).strip_prefix(old) {
                *fp = new.join(rest).to_string_lossy().into_owned();
            }
        }
    }
    std::fs::write(meta, dumps_indent2(&data)).map_err(|e| e.to_string())
}

/// Move an old project's generated files into "<stem> ScanArc toolkit" and set
/// `files` / `output_dir`. Only files the app made are moved, by rename,
/// never overwriting: renders (`output_dir`), the macro, DXF, IFC, image
/// exports, the converted .e57 panoramas and their screenshots. Never the
/// clouds, jpg panoramas or the .FCStd (the user's traced work).
/// `panoramas`: the project's panorama source (`source::project_panoramas`).
/// `keep_renders`: another project shares the renders folder, leave it.
/// Returns the log lines. The macro must be written again afterwards (it
/// holds absolute image paths).
pub fn migrate(st: &mut State, toml: &Path, panoramas: Option<&Path>, keep_renders: bool) -> Vec<String> {
    let mut log = vec![];
    let base = toml.parent().unwrap_or(Path::new("")).to_path_buf();
    let rel = folder_name(toml);
    let root = base.join(&rel);
    let _ = std::fs::create_dir_all(&root);

    // renders, sections.json, preview, per-element DXFs, page templates
    let out_rel = if st.project.output_dir.is_empty() { "sections".to_string() } else { st.project.output_dir.clone() };
    let old_out = crate::project::py_resolve(&base.join(&out_rel));
    let new_out = root.join(RENDERS);
    if !keep_renders && old_out != crate::project::py_resolve(&new_out) {
        if move_one(&old_out, &new_out, &mut log) {
            let meta = new_out.join("sections.json");
            if meta.is_file() {
                if let Err(e) = repoint_meta(&meta, &old_out, &crate::project::py_resolve(&new_out)) {
                    log.push(format!("Could not update {}: {e}", meta.display()));
                }
            }
        }
        if !old_out.exists() {
            st.project.output_dir = format!("{rel}/{RENDERS}");
        }
    }

    // exports named after the project
    let name = if st.project.name.is_empty() { toml.file_stem().unwrap_or_default().to_string_lossy().into_owned() } else { st.project.name.clone() };
    let stem = name.replace(' ', "_");
    for ext in ["FCMacro", "dxf", "ifc"] {
        let f = format!("{stem}.{ext}");
        move_one(&base.join(&f), &root.join(CAD).join(&f), &mut log);
    }
    move_one(&base.join(format!("{stem}_images")), &root.join(IMAGES), &mut log);

    // converted .e57 panoramas and their screenshots
    if let Some(src) = panoramas {
        let pano_root = root.join(PANORAMAS);
        if crate::pano::source::is_e57(src) {
            let old = crate::pano::source::folder_of(src, None);
            let new = crate::pano::source::folder_of(src, Some(&pano_root));
            if !new.exists() {
                move_one(&old, &new, &mut log);
            }
            move_one(&crate::pano::project::screenshot_dir(&old), &root.join(SCREENSHOTS), &mut log);
        } else {
            move_one(&crate::pano::project::screenshot_dir(src), &root.join(SCREENSHOTS), &mut log);
        }
    }
    st.project.files = rel;
    log
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn migrate_moves_generated_files_only() {
        let d = tempfile::tempdir().unwrap();
        let base = d.path();
        let toml = base.join("My House.toml");
        std::fs::write(&toml, "").unwrap();
        std::fs::create_dir_all(base.join("sections")).unwrap();
        std::fs::write(base.join("sections/200 Nord.png"), "png").unwrap();
        let meta = format!(r#"{{"images": [{{"filepath": "{}"}}]}}"#, base.join("sections/200 Nord.png").display());
        std::fs::write(base.join("sections/sections.json"), meta).unwrap();
        std::fs::write(base.join("My_House.FCMacro"), "m").unwrap();
        std::fs::write(base.join("My_House.FCStd"), "traced").unwrap();
        std::fs::write(base.join("scan.e57"), "e57").unwrap();
        std::fs::create_dir_all(base.join("scan (converted)")).unwrap();
        std::fs::create_dir_all(base.join("scan (screenshots)")).unwrap();

        let mut st = State::new("2026-01-01");
        st.project.name = "My House".into();
        st.project.output_dir = "sections".into();
        let log = migrate(&mut st, &toml, Some(&base.join("scan.e57")), false);
        let root = base.join("My House ScanArc toolkit");
        assert!(root.join("Renders/200 Nord.png").is_file(), "{log:?}");
        assert!(root.join("CAD/My_House.FCMacro").is_file());
        assert!(root.join("Panoramas/scan (converted)").is_dir());
        assert!(root.join("Screenshots").is_dir());
        // never the user's work or sources
        assert!(base.join("My_House.FCStd").is_file());
        assert!(base.join("scan.e57").is_file());
        assert_eq!(st.project.files, "My House ScanArc toolkit");
        assert_eq!(st.project.output_dir, "My House ScanArc toolkit/Renders");
        let m = std::fs::read_to_string(root.join("Renders/sections.json")).unwrap();
        assert!(m.contains(&root.join("Renders/200 Nord.png").display().to_string()), "{m}");
        // a second run finds nothing more to do
        assert!(migrate(&mut st, &toml, Some(&base.join("scan.e57")), false).is_empty());
    }
}
