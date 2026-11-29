//! Pose parsing, jpg+txt pairing, native
//! cubemap manifests and natural sort.
//!
//! **`SetupInfo.csv` is the trusted pose source, not the per-image `.txt`.**
//! Cyclone 2026.1.1 silently reordered the `.txt` `orientation` bracket from
//! `[w, x, y, z]` to `[x, y, z, w]` with no version marker. The CSV's columns
//! are labelled by name, so it is immune. The `.txt` is only a fallback (still
//! read as `w, x, y, z`) when no CSV sits next to the image. Do not "fix" the
//! `.txt` order -- that just breaks older exports in reverse. See CLAUDE.md
//! "Data format".
//!
//! A [`Panorama`] holds real paths, not URLs: the Tauri host decides how files are served to the page and builds
//! URLs in [`Panorama::to_js`].

use std::cmp::Ordering;
use std::collections::HashMap;
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::LazyLock;

use regex::Regex;
use serde::Deserialize;
use serde_json::{json, Value};

pub type Vec3 = [f64; 3];
/// Quaternion as `[w, x, y, z]`.
pub type Quat = [f64; 4];

const NUM: &str = r"[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?";

static POSITION_RE: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(&format!(
        r"position\s*=\s*\[\s*({NUM})\s*,\s*({NUM})\s*,\s*({NUM})\s*\]"
    ))
    .unwrap()
});
static ORIENTATION_RE: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(&format!(
        r"orientation\s*=\s*\[\s*({NUM})\s*,\s*({NUM})\s*,\s*({NUM})\s*,\s*({NUM})\s*\]"
    ))
    .unwrap()
});
/// Some Cyclone versions suffix `SetupName` with `-<n>`; the image stem never has it.
static SETUP_SUFFIX_RE: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"-\d+$").unwrap());

pub const CUBEMAP_SUFFIX: &str = ".cubemap.json";

/// One native cubemap tile (e57 import): a pinhole photo plus its
/// already-corrected pose/intrinsics, written by `e57_import::write_tile_manifest`.
#[derive(Debug, Clone, PartialEq)]
pub struct TileRef {
    pub path: PathBuf,
    /// `w, x, y, z`, local -> world.
    pub rotation: Quat,
    pub focal_length: f64,
    pub pixel_width: f64,
    pub pixel_height: f64,
    pub principal_point_x: f64,
    pub principal_point_y: f64,
    pub image_width: u32,
    pub image_height: u32,
}

/// One setup: either an equirectangular `image` or 6 native `tiles`.
#[derive(Debug, Clone, PartialEq)]
pub struct Panorama {
    pub name: String,
    pub image: Option<PathBuf>,
    pub position: Option<Vec3>,
    pub quat: Option<Quat>,
    pub tiles: Option<Vec<TileRef>>,
}

impl Panorama {
    /// The JSON shape `viewer.js`'s `setPanos` expects. `url_for` turns a real path into a URL the page can load.
    pub fn to_js(&self, url_for: &dyn Fn(&Path) -> String) -> Value {
        let tiles = self.tiles.as_ref().map(|ts| {
            ts.iter()
                .map(|t| {
                    json!({
                        "url": url_for(&t.path),
                        "rotation": t.rotation,
                        "focalLength": t.focal_length,
                        "pixelWidth": t.pixel_width,
                        "pixelHeight": t.pixel_height,
                        "principalPointX": t.principal_point_x,
                        "principalPointY": t.principal_point_y,
                        "imageWidth": t.image_width,
                        "imageHeight": t.image_height,
                    })
                })
                .collect::<Vec<_>>()
        });
        json!({
            "name": self.name,
            "pos": self.position,
            "quat": self.quat,
            "url": if tiles.is_some() { None } else { self.image.as_deref().map(url_for) },
            "tiles": tiles,
        })
    }

    /// Every file the page may request for this panorama.
    pub fn files(&self) -> Vec<&Path> {
        match &self.tiles {
            Some(ts) => ts.iter().map(|t| t.path.as_path()).collect(),
            None => self.image.as_deref().into_iter().collect(),
        }
    }
}

fn parse_num(s: &str) -> Option<f64> {
    s.trim().parse::<f64>().ok()
}

/// `(position, quat)` from a setup `.txt`; `None` if either field is missing.
pub fn parse_txt(path: &Path) -> Option<(Vec3, Quat)> {
    let bytes = fs::read(path).ok()?;
    let text = String::from_utf8_lossy(&bytes);
    let p = POSITION_RE.captures(&text)?;
    let o = ORIENTATION_RE.captures(&text)?;
    let g = |c: &regex::Captures, i| parse_num(&c[i]);
    Some((
        [g(&p, 1)?, g(&p, 2)?, g(&p, 3)?],
        [g(&o, 1)?, g(&o, 2)?, g(&o, 3)?, g(&o, 4)?],
    ))
}

fn normalize_setup_name(name: &str) -> String {
    SETUP_SUFFIX_RE.replace(name.trim(), "").into_owned()
}

/// `SetupInfo.csv` -> `{normalized setup name: (position, quat)}`. Columns are
/// matched by header name; malformed rows are skipped, not fatal.
pub fn parse_setup_info_csv(path: &Path) -> HashMap<String, (Vec3, Quat)> {
    let mut poses = HashMap::new();
    let Ok(bytes) = fs::read(path) else { return poses };
    let data = bytes.strip_prefix(b"\xEF\xBB\xBF").unwrap_or(&bytes); // utf-8-sig
    let mut rdr = csv::ReaderBuilder::new().flexible(true).from_reader(data);
    let Ok(headers) = rdr.headers().cloned() else { return poses };
    let col = |name: &str| headers.iter().position(|h| h == name);
    let cols = [
        "SetupName",
        "Position(X)",
        "Position(Y)",
        "Position(Z)",
        "Orientation(W)",
        "Orientation(X)",
        "Orientation(Y)",
        "Orientation(Z)",
    ]
    .map(col);
    let Some(idx) = cols.iter().copied().collect::<Option<Vec<_>>>() else { return poses };
    for rec in rdr.records().flatten() {
        let f = |i: usize| rec.get(idx[i]).and_then(parse_num);
        let (Some(name), Some(px), Some(py), Some(pz), Some(qw), Some(qx), Some(qy), Some(qz)) =
            (rec.get(idx[0]), f(1), f(2), f(3), f(4), f(5), f(6), f(7))
        else {
            continue;
        };
        poses.insert(normalize_setup_name(name), ([px, py, pz], [qw, qx, qy, qz]));
    }
    poses
}

#[derive(Debug, PartialEq, Eq)]
enum Tok {
    Text(String),
    /// Digits with leading zeros stripped, so "007" == "7".
    Num(String),
}

impl PartialOrd for Tok {
    fn partial_cmp(&self, other: &Self) -> Option<Ordering> {
        Some(self.cmp(other))
    }
}
impl Ord for Tok {
    fn cmp(&self, other: &Self) -> Ordering {
        match (self, other) {
            (Tok::Num(a), Tok::Num(b)) => a.len().cmp(&b.len()).then_with(|| a.cmp(b)),
            (Tok::Text(a), Tok::Text(b)) => a.cmp(b),
            // `natural_key` alternates text/number at the same
            // positions, so mixed comparisons don't occur; order them anyway.
            (Tok::Text(_), Tok::Num(_)) => Ordering::Greater,
            (Tok::Num(_), Tok::Text(_)) => Ordering::Less,
        }
    }
}

/// Sort key so "Setup 002" precedes "Setup 010".
fn natural_key(name: &str) -> Vec<Tok> {
    let mut out = Vec::new();
    let mut text = String::new();
    let mut chars = name.chars().peekable();
    while let Some(&c) = chars.peek() {
        if c.is_ascii_digit() {
            out.push(Tok::Text(std::mem::take(&mut text).to_lowercase()));
            let mut digits = String::new();
            while let Some(&d) = chars.peek() {
                if !d.is_ascii_digit() {
                    break;
                }
                digits.push(d);
                chars.next();
            }
            let stripped = digits.trim_start_matches('0');
            out.push(Tok::Num(if stripped.is_empty() { "0".into() } else { stripped.into() }));
        } else {
            text.push(c);
            chars.next();
        }
    }
    out.push(Tok::Text(text.to_lowercase()));
    out
}

pub fn natural_cmp(a: &str, b: &str) -> Ordering {
    natural_key(a).cmp(&natural_key(b))
}

fn sort_panos(panos: &mut [Panorama]) {
    panos.sort_by(|a, b| natural_cmp(&a.name, &b.name)); // stable
}

fn stem(p: &Path) -> String {
    p.file_stem().map(|s| s.to_string_lossy().into_owned()).unwrap_or_default()
}

/// Panoramas from `.jpg` paths; pose from a sibling `SetupInfo.csv`, else a
/// sibling `.txt`, else none (still viewable, no marker).
pub fn load_pairs(jpgs: &[PathBuf]) -> Vec<Panorama> {
    let mut csv_cache: HashMap<PathBuf, HashMap<String, (Vec3, Quat)>> = HashMap::new();
    let mut panos: Vec<Panorama> = jpgs
        .iter()
        .map(|jpg| {
            let parent = jpg.parent().unwrap_or(Path::new("")).to_path_buf();
            let poses = csv_cache.entry(parent.clone()).or_insert_with(|| {
                let csv_path = parent.join("SetupInfo.csv");
                if csv_path.is_file() { parse_setup_info_csv(&csv_path) } else { HashMap::new() }
            });
            let pose = poses.get(&normalize_setup_name(&stem(jpg))).copied().or_else(|| {
                let txt = jpg.with_extension("txt");
                if txt.is_file() { parse_txt(&txt) } else { None }
            });
            Panorama {
                name: stem(jpg),
                image: Some(fs::canonicalize(jpg).unwrap_or_else(|_| jpg.clone())),
                position: pose.map(|p| p.0),
                quat: pose.map(|p| p.1),
                tiles: None,
            }
        })
        .collect();
    sort_panos(&mut panos);
    panos
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct ManifestTile {
    file: String,
    rotation: Quat,
    focal_length: f64,
    pixel_width: f64,
    pixel_height: f64,
    principal_point_x: f64,
    principal_point_y: f64,
    image_width: u32,
    image_height: u32,
}

#[derive(Deserialize)]
struct Manifest {
    #[serde(default)]
    position: Option<Vec3>,
    tiles: Vec<ManifestTile>,
}

/// One `<name>.cubemap.json`. Tile paths are relative to the manifest's folder.
/// `quat` is identity: each tile carries its own real orientation (CLAUDE.md
/// "`Panorama.quat` is always identity for an e57 station").
pub fn load_cubemap_manifest(path: &Path) -> Result<Panorama, String> {
    let text = fs::read_to_string(path).map_err(|e| format!("{}: {e}", path.display()))?;
    let m: Manifest =
        serde_json::from_str(&text).map_err(|e| format!("{}: {e}", path.display()))?;
    let fname = path.file_name().unwrap_or_default().to_string_lossy();
    let name = fname[..fname.len().saturating_sub(CUBEMAP_SUFFIX.len())].to_string();
    let dir = path.parent().unwrap_or(Path::new(""));
    let tiles = m
        .tiles
        .into_iter()
        .map(|t| {
            let p = dir.join(&t.file);
            TileRef {
                path: fs::canonicalize(&p).unwrap_or(p),
                rotation: t.rotation,
                focal_length: t.focal_length,
                pixel_width: t.pixel_width,
                pixel_height: t.pixel_height,
                principal_point_x: t.principal_point_x,
                principal_point_y: t.principal_point_y,
                image_width: t.image_width,
                image_height: t.image_height,
            }
        })
        .collect();
    Ok(Panorama {
        name,
        image: None,
        position: m.position,
        quat: Some([1.0, 0.0, 0.0, 0.0]),
        tiles: Some(tiles),
    })
}

/// Every `.jpg` and `.cubemap.json` directly inside `dir` (no subfolders --
/// a manifest's tiles live in `_tiles/` so they are never mistaken for panoramas).
pub fn load_folder(dir: &Path) -> Result<Vec<Panorama>, String> {
    let mut jpgs = Vec::new();
    let mut manifests = Vec::new();
    for entry in fs::read_dir(dir).map_err(|e| format!("{}: {e}", dir.display()))? {
        let p = entry.map_err(|e| e.to_string())?.path();
        if !p.is_file() {
            continue;
        }
        let lower = p.file_name().unwrap_or_default().to_string_lossy().to_lowercase();
        if p.extension().is_some_and(|e| e.to_string_lossy().to_lowercase() == "jpg") {
            jpgs.push(p);
        } else if lower.ends_with(CUBEMAP_SUFFIX) {
            manifests.push(p);
        }
    }
    jpgs.sort();
    manifests.sort();
    let mut panos = load_pairs(&jpgs);
    for m in &manifests {
        panos.push(load_cubemap_manifest(m)?);
    }
    sort_panos(&mut panos);
    Ok(panos)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn natural_order() {
        let mut v = vec!["Setup 010", "setup 2", "Setup 002b", "Setup 001", "Station 007"];
        v.sort_by(|a, b| natural_cmp(a, b));
        assert_eq!(v, ["Setup 001", "setup 2", "Setup 002b", "Setup 010", "Station 007"]);
    }

    #[test]
    fn txt_and_csv() {
        let d = tempfile::tempdir().unwrap();
        fs::write(
            d.path().join("A.txt"),
            "Ldr Image:\nposition = [10.78916, 9.20205, 4.13318];\norientation = [-0.51245, -2.9461e-06, -9.9286e-05, -0.85871];\n",
        )
        .unwrap();
        let (p, q) = parse_txt(&d.path().join("A.txt")).unwrap();
        assert_eq!(p, [10.78916, 9.20205, 4.13318]);
        assert_eq!(q, [-0.51245, -2.9461e-06, -9.9286e-05, -0.85871]);

        fs::write(
            d.path().join("SetupInfo.csv"),
            "\u{feff}SetupName,Orientation(X),Orientation(W),Orientation(Y),Orientation(Z),Position(X),Position(Y),Position(Z)\nA-0,0.1,0.9,0.2,0.3,1,2,3\nbad,x,1,1,1,1,1,1\n",
        )
        .unwrap();
        fs::write(d.path().join("A.jpg"), b"").unwrap();
        fs::write(d.path().join("B.jpg"), b"").unwrap();
        let panos = load_folder(d.path()).unwrap();
        assert_eq!(panos.len(), 2);
        assert_eq!(panos[0].position, Some([1.0, 2.0, 3.0]));
        assert_eq!(panos[0].quat, Some([0.9, 0.1, 0.2, 0.3]));
        assert_eq!(panos[1].position, None);
    }
}
