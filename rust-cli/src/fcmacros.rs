//! File > Update FreeCAD Tools: copies the bundled ScanArc*.FCMacro tools
//! into FreeCAD's macro folders, and installs the ScanArc button bar (the
//! add-on in resources/freecad-addon, with the macros inside) as Mod/ScanArc
//! in each FreeCAD version's data folder. Macro folders come from FreeCAD's
//! own setting (`MacroPath` in each user.cfg) plus its default folders.
//! Every path is built from $HOME: inside the Flatpak the XDG variables point
//! at ScanArc toolkit's own sandbox, not at FreeCAD's folders.

use std::collections::BTreeSet;
use std::fs;
use std::path::{Path, PathBuf};

/// FreeCAD's data and config roots: native, Flatpak (current and old ID), legacy.
const DATA_ROOTS: [&str; 4] = [
    ".local/share/FreeCAD",
    ".var/app/org.freecad.FreeCAD/data/FreeCAD",
    ".var/app/org.freecadweb.FreeCAD/data/FreeCAD",
    ".FreeCAD",
];
const CONFIG_ROOTS: [&str; 4] = [
    ".config/FreeCAD",
    ".var/app/org.freecad.FreeCAD/config/FreeCAD",
    ".var/app/org.freecadweb.FreeCAD/config/FreeCAD",
    ".FreeCAD",
];

/// The bundled tools in `resources`: (file name, contents), sorted by name.
pub fn bundled(resources: &Path) -> Vec<(String, Vec<u8>)> {
    let mut v: Vec<(String, Vec<u8>)> = fs::read_dir(resources)
        .into_iter()
        .flatten()
        .flatten()
        .filter_map(|e| {
            let name = e.file_name().to_string_lossy().into_owned();
            (name.starts_with("ScanArc") && name.ends_with(".FCMacro")).then(|| fs::read(e.path()).ok().map(|b| (name, b))).flatten()
        })
        .collect();
    v.sort();
    v
}

fn subdirs(dir: &Path) -> Vec<PathBuf> {
    let mut v: Vec<PathBuf> = fs::read_dir(dir).into_iter().flatten().flatten().map(|e| e.path()).filter(|p| p.is_dir()).collect();
    v.sort();
    v
}

fn xml_unescape(s: &str) -> String {
    s.replace("&lt;", "<").replace("&gt;", ">").replace("&quot;", "\"").replace("&apos;", "'").replace("&amp;", "&")
}

/// Every `MacroPath` value in one user.cfg.
fn macro_paths(cfg: &str) -> Vec<PathBuf> {
    const TAG: &str = "<FCText Name=\"MacroPath\">";
    cfg.match_indices(TAG)
        .filter_map(|(i, _)| {
            let rest = &cfg[i + TAG.len()..];
            let v = xml_unescape(rest[..rest.find("</FCText>")?].trim());
            (!v.is_empty()).then(|| PathBuf::from(v))
        })
        .collect()
}

/// FreeCAD's macro folders under `home` that exist: the ones its settings name
/// first, then the default ones. Each folder once.
pub fn macro_dirs(home: &Path) -> Vec<PathBuf> {
    let mut cands = vec![];
    for root in CONFIG_ROOTS.iter().map(|r| home.join(r)) {
        // user.cfg in each version folder (v1-1, v26-3) or, for old FreeCAD, the root
        for dir in std::iter::once(root.clone()).chain(subdirs(&root)) {
            if let Ok(text) = fs::read_to_string(dir.join("user.cfg")) {
                cands.extend(macro_paths(&text));
            }
        }
    }
    for root in DATA_ROOTS.iter().map(|r| home.join(r)) {
        cands.push(root.join("Macro"));
        cands.extend(subdirs(&root).into_iter().map(|d| d.join("Macro")));
    }
    let mut seen = BTreeSet::new();
    cands.into_iter().filter(|d| d.is_dir()).filter(|d| seen.insert(fs::canonicalize(d).unwrap_or_else(|_| d.clone()))).collect()
}

/// The add-on's folder name inside FreeCAD's Mod folder.
pub const ADDON: &str = "ScanArc";

/// FreeCAD's add-on folders under `home`: `<data root>/<version>/Mod` for each
/// version folder FreeCAD made (v1-1, v26-3), or `<data root>/Mod` for an old
/// FreeCAD without version folders. Each folder once.
pub fn mod_dirs(home: &Path) -> Vec<PathBuf> {
    let mut v = vec![];
    for root in DATA_ROOTS.iter().map(|r| home.join(r)) {
        let versions: Vec<PathBuf> = subdirs(&root)
            .into_iter()
            .filter(|d| d.file_name().and_then(|n| n.to_str()).is_some_and(|n| n.starts_with('v') && n[1..].starts_with(|c: char| c.is_ascii_digit())))
            .collect();
        if versions.is_empty() {
            if root.join("Mod").is_dir() {
                v.push(root.join("Mod"));
            }
        } else {
            v.extend(versions.into_iter().map(|d| d.join("Mod")));
        }
    }
    let mut seen = BTreeSet::new();
    v.into_iter().filter(|d| seen.insert(fs::canonicalize(d).unwrap_or_else(|_| d.clone()))).collect()
}

fn walk(dir: &Path, rel: &Path, out: &mut Vec<(PathBuf, Vec<u8>)>) {
    for e in fs::read_dir(dir).into_iter().flatten().flatten() {
        let name = e.file_name();
        if name == "__pycache__" {
            continue;
        }
        let p = e.path();
        if p.is_dir() {
            walk(&p, &rel.join(&name), out);
        } else if let Ok(b) = fs::read(&p) {
            out.push((rel.join(&name), b));
        }
    }
}

/// The add-on's files (path inside Mod/ScanArc, contents): resources/freecad-addon
/// plus the tools under macros/. Empty when the add-on is not bundled.
pub fn addon_files(resources: &Path, tools: &[(String, Vec<u8>)]) -> Vec<(PathBuf, Vec<u8>)> {
    let mut v = vec![];
    walk(&resources.join("freecad-addon"), Path::new(""), &mut v);
    if v.is_empty() {
        return v;
    }
    v.extend(tools.iter().map(|(n, b)| (Path::new("macros").join(n), b.clone())));
    v.sort();
    v
}

/// Put the add-on into each Mod folder (made if missing) as Mod/ScanArc,
/// replacing the whole folder: it is all ours, FreeCAD only adds __pycache__.
/// A folder that already holds every file unchanged is left alone.
pub fn install_addon(files: &[(PathBuf, Vec<u8>)], mods: &[PathBuf]) -> Report {
    let mut r = Report::default();
    for m in mods {
        let dest = m.join(ADDON);
        if files.iter().all(|(rel, b)| fs::read(dest.join(rel)).is_ok_and(|old| &old == b)) {
            r.current.push(dest);
            continue;
        }
        let new = m.join(format!(".{ADDON}.c2s-new"));
        let old = m.join(format!(".{ADDON}.c2s-old"));
        let res = (|| {
            let _ = fs::remove_dir_all(&new);
            let _ = fs::remove_dir_all(&old);
            for (rel, b) in files {
                let p = new.join(rel);
                fs::create_dir_all(p.parent().unwrap_or(&new))?;
                fs::write(p, b)?;
            }
            // the working add-on stays until the new one is complete
            if dest.exists() {
                fs::rename(&dest, &old)?;
            }
            fs::rename(&new, &dest).inspect_err(|_| {
                let _ = fs::rename(&old, &dest);
            })?;
            let _ = fs::remove_dir_all(&old);
            Ok::<(), std::io::Error>(())
        })();
        match res {
            Ok(()) => r.updated.push((dest, vec!["ScanArc button bar".into()])),
            Err(e) => {
                let _ = fs::remove_dir_all(&new);
                r.failed.push((m.clone(), e.to_string()))
            }
        }
    }
    r
}

#[derive(Debug, Default)]
pub struct Report {
    /// (folder, files written there)
    pub updated: Vec<(PathBuf, Vec<String>)>,
    /// folders that already held every tool unchanged
    pub current: Vec<PathBuf>,
    /// (folder, what went wrong)
    pub failed: Vec<(PathBuf, String)>,
}

/// Write every tool into every folder, skipping files already identical.
/// Other files in the folders (older ScanArc names included) are left alone.
pub fn install(tools: &[(String, Vec<u8>)], dirs: &[PathBuf]) -> Report {
    let mut r = Report::default();
    for dir in dirs {
        let mut written = vec![];
        let res = tools.iter().try_for_each(|(name, bytes)| {
            let dest = dir.join(name);
            if fs::read(&dest).is_ok_and(|old| &old == bytes) {
                return Ok(());
            }
            // a half-written macro never replaces a working one
            let tmp = dir.join(format!(".{name}.c2s-tmp"));
            fs::write(&tmp, bytes).and_then(|_| fs::rename(&tmp, &dest)).inspect_err(|_| {
                let _ = fs::remove_file(&tmp);
            })?;
            written.push(name.clone());
            Ok::<(), std::io::Error>(())
        });
        match res {
            Err(e) => r.failed.push((dir.clone(), e.to_string())),
            Ok(()) if written.is_empty() => r.current.push(dir.clone()),
            Ok(()) => r.updated.push((dir.clone(), written)),
        }
    }
    r
}

#[cfg(test)]
mod tests {
    use super::*;

    fn tmp_home(tag: &str) -> PathBuf {
        let d = std::env::temp_dir().join(format!("c2s-fcmacros-{tag}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&d);
        fs::create_dir_all(&d).unwrap();
        d
    }

    #[test]
    fn finds_setting_and_default_folders_once() {
        let home = tmp_home("dirs");
        let native = home.join(".local/share/FreeCAD/v1-1/Macro");
        let flat = home.join(".var/app/org.freecad.FreeCAD/data/FreeCAD/v1-1/Macro");
        let custom = home.join("My Macros & more");
        for d in [&native, &flat, &custom] {
            fs::create_dir_all(d).unwrap();
        }
        let cfg = home.join(".config/FreeCAD/v1-1");
        fs::create_dir_all(&cfg).unwrap();
        let xml = |p: &Path| format!("<FCText Name=\"MacroPath\">{}</FCText>", p.display().to_string().replace('&', "&amp;"));
        fs::write(cfg.join("user.cfg"), format!("<a>{}{}</a>", xml(&custom), xml(&flat))).unwrap();
        // a backup copy of the settings is not read
        fs::write(cfg.join("user.cfg.bak-1"), xml(&home.join("gone"))).unwrap();
        assert_eq!(macro_dirs(&home), vec![custom, flat, native]);
        let _ = fs::remove_dir_all(&home);
    }

    #[test]
    fn writes_only_what_changed() {
        let home = tmp_home("install");
        let a = home.join("a");
        let b = home.join("b");
        fs::create_dir_all(&a).unwrap();
        fs::create_dir_all(&b).unwrap();
        fs::write(a.join("ScanArcOld.FCMacro"), "keep").unwrap();
        let tools = vec![("ScanArcX.FCMacro".to_string(), b"new".to_vec()), ("ScanArcY.FCMacro".to_string(), b"y".to_vec())];
        fs::write(b.join("ScanArcX.FCMacro"), "new").unwrap();
        fs::write(b.join("ScanArcY.FCMacro"), "y").unwrap();
        fs::write(a.join("ScanArcX.FCMacro"), "old").unwrap();
        let missing = home.join("missing");
        let r = install(&tools, &[a.clone(), b.clone(), missing.clone()]);
        assert_eq!(r.updated, vec![(a.clone(), vec!["ScanArcX.FCMacro".to_string(), "ScanArcY.FCMacro".to_string()])]);
        assert_eq!(r.current, vec![b]);
        assert_eq!(r.failed.len(), 1);
        assert_eq!(fs::read_to_string(a.join("ScanArcX.FCMacro")).unwrap(), "new");
        assert_eq!(fs::read_to_string(a.join("ScanArcOld.FCMacro")).unwrap(), "keep");
        let _ = fs::remove_dir_all(&home);
    }

    #[test]
    fn addon_replaces_its_whole_folder() {
        let home = tmp_home("addon");
        let v = home.join(".var/app/org.freecad.FreeCAD/data/FreeCAD/v26-3");
        fs::create_dir_all(v.join("Mod/Other")).unwrap();
        fs::create_dir_all(home.join(".local/share/FreeCAD/Macro")).unwrap();
        fs::create_dir_all(home.join(".local/share/FreeCAD/Mod")).unwrap();
        // version folders win over an old root Mod folder; not-yet-made Mod folders count
        fs::create_dir_all(home.join(".local/share/FreeCAD/v1-1")).unwrap();
        let mods = mod_dirs(&home);
        assert_eq!(mods, vec![home.join(".local/share/FreeCAD/v1-1/Mod"), v.join("Mod")]);
        fs::create_dir_all(v.join("Mod/ScanArc/__pycache__")).unwrap();
        fs::write(v.join("Mod/ScanArc/gone.py"), "x").unwrap();
        let files = vec![(PathBuf::from("InitGui.py"), b"a".to_vec()), (PathBuf::from("macros/ScanArcX.FCMacro"), b"m".to_vec())];
        let r = install_addon(&files, &mods);
        assert_eq!(r.updated.len(), 2, "{r:?}");
        assert_eq!(fs::read_to_string(v.join("Mod/ScanArc/macros/ScanArcX.FCMacro")).unwrap(), "m");
        assert!(!v.join("Mod/ScanArc/gone.py").exists());
        assert!(v.join("Mod/Other").is_dir());
        assert!(fs::read_dir(v.join("Mod")).unwrap().all(|e| !e.unwrap().file_name().to_string_lossy().contains("c2s")));
        let r = install_addon(&files, &mods);
        assert_eq!(r.current.len(), 2);
        let _ = fs::remove_dir_all(&home);
    }

    #[test]
    fn bundled_tools_are_found() {
        let res = Path::new(env!("CARGO_MANIFEST_DIR")).join("../resources");
        let names: Vec<String> = bundled(&res).into_iter().map(|t| t.0).collect();
        assert!(names.contains(&"ScanArcTrim.FCMacro".to_string()), "{names:?}");
        let tools = bundled(&res);
        let files: Vec<PathBuf> = addon_files(&res, &tools).into_iter().map(|f| f.0).collect();
        assert!(files.contains(&PathBuf::from("InitGui.py")) && files.contains(&PathBuf::from("macros/ScanArcTrim.FCMacro")), "{files:?}");
        // every tool the bar names is bundled, with its icon
        let code = fs::read_to_string(res.join("freecad-addon/ScanArcTools.py")).unwrap();
        for (name, _) in &tools {
            assert!(code.contains(&format!("\"{name}\"")), "{name} has no button");
        }
        for icon in code.split('"').filter(|s| s.ends_with(".svg")) {
            assert!(res.join("freecad-addon/icons").join(icon).is_file(), "{icon}");
        }
    }
}
