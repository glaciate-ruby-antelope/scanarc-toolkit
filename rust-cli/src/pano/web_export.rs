//! File > Export > Web: a static bundle of the open project for an Apache
//! host (scan-arc.com).
//!
//! Layout: `index.html` (the shared page with `window.__PANOS__` and optional
//! `window.__LOCAL_ZERO__` injected),
//! `viewer.js`, `three.js`, `panos.json`, `images/`, `tiles/`, `range/*.png`,
//! `robots.txt`, and with a password `.htpasswd` + `.htaccess` (Basic Auth;
//! the only access control that works for static files). Must be served
//! over HTTP(S); see CLAUDE.md "Export to Web".
//!
//! Copies run in parallel; names are still assigned in order, so the result
//! is deterministic.

use std::collections::HashSet;
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::LazyLock;

use base64::Engine;
use rayon::prelude::*;
use regex::Regex;
use serde_json::{json, Value};
use sha1::{Digest, Sha1};
use unicode_normalization::UnicodeNormalization;

use crate::pano::e57_import::{Cancel, Progress};
use crate::pano::measure::RangeImage;
use crate::pano::panorama::Panorama;

pub const HTPASSWD_USER: &str = "scanarc";
/// Server-side base path exports are uploaded under (scan-arc.com hosting);
/// `AuthUserFile` must be absolute. Update both if the hosting changes.
pub const SERVER_BASE_PATH: &str =
    "/var/www/panoviewer";
pub const SERVER_BASE_URL: &str = "https://scan-arc.com/panoviewer";

/// The shared web page, passed in so the app can use its compile-time copy.
pub struct WebAssets<'a> {
    pub index_html: &'a str,
    pub viewer_js: &'a [u8],
    pub three_js: &'a [u8],
}

static NON_SLUG: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"[^A-Za-z0-9.-]+").unwrap());

/// ASCII-only, space-free filename (accents transliterated via NFKD).
pub fn slugify(name: &str) -> String {
    let ascii: String = name.nfkd().filter(char::is_ascii).collect();
    let slug = NON_SLUG.replace_all(&ascii, "_");
    let slug = slug.trim_matches('_');
    if slug.is_empty() { "file".into() } else { slug.into() }
}

/// `filename`, or `stem_<n>.ext` if taken. Splits at the *last* dot.
pub fn dedupe_filename(filename: &str, used: &mut HashSet<String>) -> String {
    let p = Path::new(filename);
    let stem = p.file_stem().unwrap_or_default().to_string_lossy();
    let suffix = p.extension().map(|e| format!(".{}", e.to_string_lossy())).unwrap_or_default();
    let mut candidate = filename.to_string();
    let mut n = 1;
    while used.contains(&candidate) {
        candidate = format!("{stem}_{n}{suffix}");
        n += 1;
    }
    used.insert(candidate.clone());
    candidate
}

/// One `{SHA}` htpasswd line (supported by Apache mod_authn_file since 2.0).
pub fn htpasswd_line(password: &str) -> String {
    let digest = Sha1::digest(password.as_bytes());
    format!("{HTPASSWD_USER}:{{SHA}}{}\n", base64::engine::general_purpose::STANDARD.encode(digest))
}

/// Range image as 8-bit RGBA PNG: R = high byte, G = low byte, B = 0, A = 255.
/// Browsers' canvas `getImageData` is 8-bit per channel, so a 16-bit PNG would
/// lose precision; this split is exact (viewer.js `decodeRangePNG`).
pub fn range_png(img: &RangeImage) -> Result<Vec<u8>, String> {
    let mut rgba = Vec::with_capacity(img.data.len() * 4);
    for &v in &img.data {
        rgba.extend_from_slice(&[(v >> 8) as u8, (v & 0xFF) as u8, 0, 255]);
    }
    let mut out = Vec::new();
    {
        let mut enc = png::Encoder::new(&mut out, img.width as u32, img.height as u32);
        enc.set_color(png::ColorType::Rgba);
        enc.set_depth(png::BitDepth::Eight);
        let mut w = enc.write_header().map_err(|e| e.to_string())?;
        w.write_image_data(&rgba).map_err(|e| e.to_string())?;
    }
    Ok(out)
}

pub struct ExportOptions<'a> {
    pub range_dir: Option<&'a Path>,
    /// `{"e":..,"n":..,"alt":..}` from the desktop page, baked in read-only.
    pub local_zero: Option<Value>,
    pub password: Option<&'a str>,
    /// Absolute server path for `AuthUserFile` (Apache requires absolute).
    pub auth_user_file: Option<&'a str>,
}

enum Job {
    Copy(PathBuf, PathBuf),
    Range(PathBuf, PathBuf),
}

fn ctx<E: std::fmt::Display>(p: &Path) -> impl FnOnce(E) -> String + '_ {
    move |e| format!("{}: {e}", p.display())
}

/// Writes the bundle into `dest`. Returns `Ok(false)` if cancelled, in which
/// case `panos.json`/`index.html` are not written (dest may hold partial copies).
pub fn export_web(
    panos: &[Panorama],
    dest: &Path,
    assets: &WebAssets,
    opts: &ExportOptions,
    progress: Progress,
    cancel: Cancel,
) -> Result<bool, String> {
    let (images_dir, tiles_dir, range_out) = (dest.join("images"), dest.join("tiles"), dest.join("range"));
    fs::create_dir_all(&images_dir).map_err(ctx(&images_dir))?;

    // 1. Plan: names and manifest, in order (deterministic de-duplication).
    let (mut used_img, mut used_tile, mut used_range) = (HashSet::new(), HashSet::new(), HashSet::new());
    let mut manifest = Vec::with_capacity(panos.len());
    let mut jobs: Vec<Vec<Job>> = Vec::with_capacity(panos.len());
    for p in panos {
        let mut pjobs = Vec::new();
        let mut d = json!({ "name": p.name, "pos": p.position, "quat": p.quat });
        if let Some(tiles) = &p.tiles {
            fs::create_dir_all(&tiles_dir).map_err(ctx(&tiles_dir))?;
            let list: Vec<Value> = tiles
                .iter()
                .enumerate()
                .map(|(i, t)| {
                    let ext = t.path.extension().map(|e| e.to_string_lossy().to_lowercase()).unwrap_or_default();
                    let name = dedupe_filename(&format!("{}.{ext}", slugify(&format!("{}_{i}", p.name))), &mut used_tile);
                    pjobs.push(Job::Copy(t.path.clone(), tiles_dir.join(&name)));
                    json!({
                        "url": format!("tiles/{name}"),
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
                .collect();
            d["url"] = Value::Null;
            d["tiles"] = list.into();
        } else if let Some(img) = &p.image {
            let stem = img.file_stem().unwrap_or_default().to_string_lossy();
            let ext = img.extension().map(|e| e.to_string_lossy().to_lowercase()).unwrap_or_default();
            let name = dedupe_filename(&format!("{}.{ext}", slugify(&stem)), &mut used_img);
            pjobs.push(Job::Copy(img.clone(), images_dir.join(&name)));
            d["url"] = format!("images/{name}").into();
            d["tiles"] = Value::Null;
        }
        let mut range_url = Value::Null;
        if let (Some(rd), Some(_)) = (opts.range_dir, p.position) {
            let src = rd.join(format!("{}.range.npy", p.name));
            if src.is_file() {
                fs::create_dir_all(&range_out).map_err(ctx(&range_out))?;
                let name = dedupe_filename(&format!("{}.png", slugify(&p.name)), &mut used_range);
                pjobs.push(Job::Range(src, range_out.join(&name)));
                range_url = format!("range/{name}").into();
            }
        }
        d["range"] = range_url;
        manifest.push(d);
        jobs.push(pjobs);
    }

    // 2. Copy/encode in parallel, one task per panorama.
    let done = AtomicUsize::new(0);
    let total = panos.len();
    jobs.par_iter().zip(panos.par_iter()).try_for_each(|(pjobs, p)| -> Result<(), String> {
        if cancel() {
            return Ok(());
        }
        for job in pjobs {
            match job {
                Job::Copy(src, dst) => {
                    fs::copy(src, dst).map_err(ctx(src))?;
                }
                Job::Range(src, dst) => {
                    let png = range_png(&RangeImage::load(src)?)?;
                    fs::write(dst, png).map_err(ctx(dst))?;
                }
            }
        }
        progress(done.fetch_add(1, Ordering::SeqCst) + 1, total, &p.name);
        Ok(())
    })?;
    if cancel() {
        return Ok(false);
    }

    // 3. Manifest + page.
    let manifest_json = serde_json::to_string(&manifest).unwrap();
    let p = dest.join("panos.json");
    fs::write(&p, &manifest_json).map_err(ctx(&p))?;
    if !assets.index_html.contains("</head>") {
        return Err("index.html has no </head> to inject the manifest before".into());
    }
    let mut injected = format!("<script>window.__PANOS__ = {};</script>\n", manifest_json.replace("</", "<\\/"));
    if let Some(z) = &opts.local_zero {
        injected += &format!("<script>window.__LOCAL_ZERO__ = {};</script>\n", z.to_string().replace("</", "<\\/"));
    }
    let html = assets.index_html.replacen("</head>", &(injected + "</head>"), 1);
    for (name, bytes) in [
        ("index.html", html.as_bytes()),
        ("viewer.js", assets.viewer_js),
        ("three.js", assets.three_js),
        ("robots.txt", b"User-agent: *\nDisallow: /\n".as_slice()),
    ] {
        let p = dest.join(name);
        fs::write(&p, bytes).map_err(ctx(&p))?;
    }

    if let Some(password) = opts.password {
        let p = dest.join(".htpasswd");
        fs::write(&p, htpasswd_line(password)).map_err(ctx(&p))?;
        let auth_path = opts.auth_user_file.unwrap_or("/CHANGE/ME/to/the/absolute/server/path/of/this/folder/.htpasswd");
        let mut htaccess = format!(
            "AuthType Basic\nAuthName \"Password required\"\nAuthBasicProvider file\nAuthUserFile \"{auth_path}\"\nRequire valid-user\n"
        );
        if opts.auth_user_file.is_none() {
            htaccess = "# EDIT AuthUserFile below to the absolute path of THIS folder on the\n\
                        # server (Apache requires an absolute path, not a relative one), e.g.\n\
                        # /home/<user>/public_html/panoviewer/<this-folder>/.htpasswd\n"
                .to_string()
                + &htaccess;
        }
        let p = dest.join(".htaccess");
        fs::write(&p, htaccess).map_err(ctx(&p))?;
    }
    Ok(true)
}

/// Total size of the bundle (for the completion message).
pub fn dir_size(dir: &Path) -> u64 {
    fs::read_dir(dir)
        .into_iter()
        .flatten()
        .flatten()
        .map(|e| match e.file_type() {
            Ok(t) if t.is_dir() => dir_size(&e.path()),
            Ok(_) => e.metadata().map(|m| m.len()).unwrap_or(0),
            Err(_) => 0,
        })
        .sum()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn slugs() {
        assert_eq!(slugify("Gebäudeaufnahme Setup 001"), "Gebaudeaufnahme_Setup_001");
        assert_eq!(slugify("  é  "), "e");
        assert_eq!(slugify("___"), "file");
        let mut used = HashSet::new();
        assert_eq!(dedupe_filename("a.b.jpg", &mut used), "a.b.jpg");
        assert_eq!(dedupe_filename("a.b.jpg", &mut used), "a.b_1.jpg");
    }

    #[test]
    fn htpasswd() {
        // base64(sha1("secret"))
        assert_eq!(htpasswd_line("secret"), "scanarc:{SHA}5en6G6MezRroT3XKqkdPOmY/BfQ=\n");
    }
}
