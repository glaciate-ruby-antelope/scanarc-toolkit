//! The office that makes the drawings: letterhead, panorama web hosting and
//! its own title blocks. Saved in each project (`[office]`, so the project
//! exports the same on any computer) and as reusable profiles in the app's
//! settings folder (`offices/<name>.office.toml`, desktop app only). Both
//! use the same table:
//!
//! ```toml
//! [office]
//! name = "Muster" ; company = "..." ; contact = "..." ; address1 = "..."
//! address2 = "..." ; phone = "..." ; email = "..." ; website = "https://..."
//! language = "de"            # login PDF: en, de, fr, it
//! [office.web]               # where panorama websites are uploaded
//! url = "https://.../panoviewer" ; server_path = "/srv/.../panoviewer" ; user = "client"
//! [office.templates]         # own title blocks, relative to the file
//! A3 = "Office/Title_A3.svg" ; A1 = "Office/Title_A1.svg"
//! ```
//!
//! Empty values are left out; an empty office is not written at all.

use std::path::{Path, PathBuf};
use toml::{Table, Value};

pub const LANGUAGES: [(&str, &str); 4] = [("en", "English"), ("de", "Deutsch"), ("fr", "Français"), ("it", "Italiano")];
pub const DEFAULT_LANGUAGE: &str = "en";
pub const DEFAULT_WEB_USER: &str = "client";
const PROFILE_SUFFIX: &str = ".office.toml";

#[derive(Clone, Debug, Default, PartialEq)]
pub struct Office {
    pub name: String,
    pub company: String,
    pub contact: String,
    pub address1: String,
    pub address2: String,
    pub phone: String,
    pub email: String,
    pub website: String,
    pub language: String,
    pub web_url: String,
    pub web_server_path: String,
    pub web_user: String,
    /// title block SVGs, as written (relative to the file that holds them)
    pub template_a3: String,
    pub template_a1: String,
}

fn text(t: &Table, k: &str) -> String {
    t.get(k).and_then(Value::as_str).map(|s| s.trim().to_string()).unwrap_or_default()
}

fn quote(s: &str) -> String {
    Value::String(s.to_string()).to_string()
}

impl Office {
    /// From an `[office]` table (missing keys stay empty).
    pub fn from_table(t: &Table) -> Office {
        let sub = |k: &str| t.get(k).and_then(Value::as_table).cloned().unwrap_or_default();
        let (web, tpl) = (sub("web"), sub("templates"));
        Office {
            name: text(t, "name"),
            company: text(t, "company"),
            contact: text(t, "contact"),
            address1: text(t, "address1"),
            address2: text(t, "address2"),
            phone: text(t, "phone"),
            email: text(t, "email"),
            website: text(t, "website"),
            language: text(t, "language"),
            web_url: text(&web, "url"),
            web_server_path: text(&web, "server_path"),
            web_user: text(&web, "user"),
            template_a3: text(&tpl, "A3"),
            template_a1: text(&tpl, "A1"),
        }
    }

    /// The `[office]` table of a parsed TOML file (empty office when absent).
    pub fn from_document(doc: &Table) -> Office {
        doc.get("office").and_then(Value::as_table).map(Office::from_table).unwrap_or_default()
    }

    pub fn is_empty(&self) -> bool {
        *self == Office::default()
    }

    /// The `[office]` block as TOML lines (none when empty).
    pub fn toml_lines(&self) -> Vec<String> {
        if self.is_empty() {
            return vec![];
        }
        let block = |head: &str, pairs: &[(&str, &str)]| -> Vec<String> {
            let set: Vec<String> = pairs.iter().filter(|(_, v)| !v.is_empty()).map(|(k, v)| format!("{k:11} = {}", quote(v))).collect();
            if set.is_empty() && head != "[office]" {
                return vec![];
            }
            std::iter::once(head.to_string()).chain(set).chain(std::iter::once(String::new())).collect()
        };
        let mut l = block("[office]", &[
            ("name", &self.name), ("company", &self.company), ("contact", &self.contact),
            ("address1", &self.address1), ("address2", &self.address2), ("phone", &self.phone),
            ("email", &self.email), ("website", &self.website), ("language", &self.language),
        ]);
        l.extend(block("[office.web]", &[("url", &self.web_url), ("server_path", &self.web_server_path), ("user", &self.web_user)]));
        l.extend(block("[office.templates]", &[("A3", &self.template_a3), ("A1", &self.template_a1)]));
        l
    }

    /// The letterhead lines, empty ones left out.
    pub fn letterhead(&self) -> Vec<&str> {
        [&self.company, &self.contact, &self.address1, &self.address2, &self.phone, &self.email]
            .into_iter().map(String::as_str).filter(|s| !s.is_empty()).collect()
    }

    pub fn language(&self) -> &str {
        LANGUAGES.iter().map(|l| l.0).find(|l| *l == self.language).unwrap_or(DEFAULT_LANGUAGE)
    }

    pub fn web_user(&self) -> &str {
        if self.web_user.is_empty() { DEFAULT_WEB_USER } else { &self.web_user }
    }

    /// What is missing before a panorama website can be exported.
    pub fn web_missing(&self) -> Vec<&'static str> {
        let mut m = vec![];
        if self.web_url.is_empty() {
            m.push("website address");
        }
        if self.web_server_path.is_empty() {
            m.push("server folder");
        }
        m
    }

    /// The own title block for a paper size, resolved against `base` (the
    /// folder of the file holding this office), if one is set.
    pub fn template_for(&self, paper_size: &str, base: &Path) -> Option<PathBuf> {
        let t = if paper_size == "A1" { &self.template_a1 } else { &self.template_a3 };
        (!t.is_empty()).then(|| base.join(t))
    }

    /// Title block fields this office fills (`freecad:editable` ids).
    pub fn template_texts(&self) -> [(&'static str, &str); 5] {
        [
            ("OfficeName", &self.company),
            ("OfficeAddress1", &self.address1),
            ("OfficeAddress2", &self.address2),
            ("OfficePhone", &self.phone),
            ("OfficeEmail", &self.email),
        ]
    }

    /// Same values, templates aside (those are copied files, compared apart).
    pub fn same_details(&self, other: &Office) -> bool {
        let strip = |o: &Office| Office { template_a3: String::new(), template_a1: String::new(), ..o.clone() };
        strip(self) == strip(other)
    }
}

// ── profiles (desktop app) ──────────────────────────────────────────────

/// `$XDG_CONFIG_HOME/cloud2section/offices` (inside the Flatpak, its own config folder).
pub fn profiles_dir() -> Option<PathBuf> {
    let base = std::env::var_os("XDG_CONFIG_HOME").filter(|s| !s.is_empty()).map(PathBuf::from)
        .or_else(|| std::env::var_os("HOME").map(|h| PathBuf::from(h).join(".config")))?;
    Some(base.join("cloud2section").join("offices"))
}

/// A file-name-safe form of an office name.
pub fn file_stem(name: &str) -> String {
    let s: String = name.chars().map(|c| if c.is_alphanumeric() || c == '-' || c == '_' { c } else { '_' }).collect();
    if s.trim_matches('_').is_empty() { "office".into() } else { s }
}

/// Read an office file (a profile or an exported one). Template paths come
/// back absolute, so the office can be applied anywhere.
pub fn read_file(path: &Path) -> Result<Office, String> {
    let src = std::fs::read_to_string(path).map_err(|e| format!("{}: {e}", path.display()))?;
    let doc: Table = src.parse().map_err(|e: toml::de::Error| format!("{}: {e}", path.display()))?;
    let mut o = Office::from_document(&doc);
    if o.is_empty() {
        return Err(format!("{}: no [office] table in this file", path.display()));
    }
    let dir = path.parent().unwrap_or(Path::new("."));
    for t in [&mut o.template_a3, &mut o.template_a1] {
        if !t.is_empty() {
            *t = dir.join(&*t).to_string_lossy().into_owned();
        }
    }
    Ok(o)
}

/// The file name a profile is saved under.
pub fn profile_file_name(name: &str) -> String {
    format!("{}{PROFILE_SUFFIX}", file_stem(name))
}

/// Write `office` to `file`, copying its title blocks into `<name>/` beside
/// it and naming them relative to the file.
pub fn write_file(office: &Office, file: &Path) -> Result<(), String> {
    let stem = file_stem(&office.name);
    let dir = file.parent().unwrap_or(Path::new("."));
    let mut o = office.clone();
    for (t, paper) in [(&mut o.template_a3, "A3"), (&mut o.template_a1, "A1")] {
        if t.is_empty() {
            continue;
        }
        let src = PathBuf::from(&*t);
        let rel = PathBuf::from(&stem).join(format!("Title_{paper}.svg"));
        let dst = dir.join(&rel);
        if std::fs::canonicalize(&src).ok() != std::fs::canonicalize(&dst).ok() {
            std::fs::create_dir_all(dst.parent().unwrap()).map_err(|e| e.to_string())?;
            std::fs::copy(&src, &dst).map_err(|e| format!("{}: {e}", src.display()))?;
        }
        *t = rel.to_string_lossy().into_owned();
    }
    std::fs::create_dir_all(dir).map_err(|e| format!("{}: {e}", dir.display()))?;
    let head = "# ScanArc toolkit office profile: letterhead, panorama web hosting, title blocks.\n";
    std::fs::write(file, format!("{head}{}", o.toml_lines().join("\n"))).map_err(|e| format!("{}: {e}", file.display()))
}

/// The saved profiles, by name.
pub fn list_profiles() -> Vec<Office> {
    let Some(dir) = profiles_dir() else { return vec![] };
    let Ok(rd) = std::fs::read_dir(&dir) else { return vec![] };
    let mut v: Vec<Office> = rd.flatten().map(|e| e.path())
        .filter(|p| p.to_string_lossy().ends_with(PROFILE_SUFFIX))
        .filter_map(|p| read_file(&p).ok())
        .collect();
    v.sort_by_key(|o| o.name.to_lowercase());
    v
}

pub fn save_profile(office: &Office) -> Result<PathBuf, String> {
    if office.name.is_empty() {
        return Err("Give the office a name first.".into());
    }
    let file = profiles_dir().ok_or("no settings folder")?.join(profile_file_name(&office.name));
    write_file(office, &file)?;
    Ok(file)
}

pub fn find_profile(name: &str) -> Option<Office> {
    list_profiles().into_iter().find(|o| o.name == name)
}

/// Copy an office's title blocks into `<project folder>/Office/` and name
/// them relative to the TOML, so the project carries its own copy.
pub fn localize_templates(office: &mut Office, toml_dir: &Path, folder: &Path) -> Result<(), String> {
    for (t, paper) in [(&mut office.template_a3, "A3"), (&mut office.template_a1, "A1")] {
        if t.is_empty() {
            continue;
        }
        let src = toml_dir.join(&*t);
        let dst = folder.join("Office").join(format!("Title_{paper}.svg"));
        if std::fs::canonicalize(&src).ok() != std::fs::canonicalize(&dst).ok() {
            std::fs::create_dir_all(dst.parent().unwrap()).map_err(|e| e.to_string())?;
            std::fs::copy(&src, &dst).map_err(|e| format!("{}: {e}", src.display()))?;
        }
        *t = crate::dxf::py_relpath(&dst, toml_dir).to_string_lossy().into_owned();
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn sample() -> Office {
        Office {
            name: "Muster AG".into(), company: "Muster Vermessung AG".into(), address1: "Musterweg 1".into(),
            address2: "8000 Zürich".into(), email: "info@example.com".into(), language: "de".into(),
            web_url: "https://example.com/pano".into(), web_server_path: "/srv/www/pano".into(), ..Default::default()
        }
    }

    #[test]
    fn round_trip_and_empty() {
        let o = sample();
        let doc: Table = o.toml_lines().join("\n").parse().unwrap();
        assert_eq!(Office::from_document(&doc), o);
        assert!(Office::default().toml_lines().is_empty());
        assert_eq!(o.letterhead(), ["Muster Vermessung AG", "Musterweg 1", "8000 Zürich", "info@example.com"]);
        assert_eq!((o.language(), o.web_user()), ("de", DEFAULT_WEB_USER));
        assert!(o.web_missing().is_empty());
        assert_eq!(Office::default().web_missing(), ["website address", "server folder"]);
    }

    #[test]
    fn files_carry_their_title_blocks() {
        let root = std::env::temp_dir().join(format!("c2s_office_{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        std::fs::create_dir_all(&root).unwrap();
        std::fs::write(root.join("mine.svg"), "<svg/>").unwrap();
        let mut o = sample();
        o.template_a3 = root.join("mine.svg").to_string_lossy().into_owned();
        let file = root.join("profiles").join(profile_file_name(&o.name));
        write_file(&o, &file).unwrap();
        let back = read_file(&file).unwrap();
        assert_eq!(std::fs::read_to_string(&back.template_a3).unwrap(), "<svg/>");
        let proj = root.join("proj");
        let mut p = back.clone();
        localize_templates(&mut p, &proj, &proj.join("P ScanArc toolkit")).unwrap();
        assert_eq!(p.template_a3, "P ScanArc toolkit/Office/Title_A3.svg");
        assert!(proj.join(&p.template_a3).is_file());
        assert!(back.same_details(&p));
        let _ = std::fs::remove_dir_all(&root);
    }
}
