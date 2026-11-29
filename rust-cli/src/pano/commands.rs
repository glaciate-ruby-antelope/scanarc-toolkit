//! `cloud2section pano import <file.e57>` and `cloud2section export web`.
//! Plain-text output: progress lines, then "Done: ..." (the desktop app runs
//! these as subprocesses and reads the lines).

use std::path::{Path, PathBuf};
use std::sync::Mutex;
use std::time::{Duration, Instant};

use crate::commands::CmdError;
use crate::pano::{login_pdf, project::ScreenshotNamer, source, web_export};

type R<T> = Result<T, CmdError>;

fn err(msg: impl Into<String>) -> CmdError {
    CmdError(msg.into(), 1)
}

/// Prints "<label> NN%" at most 5 times a second (and always the last step).
fn printer() -> impl Fn(usize, usize, &str) + Sync {
    let last = Mutex::new(Instant::now() - Duration::from_secs(1));
    move |done, total, label| {
        let mut l = last.lock().unwrap();
        if l.elapsed() < Duration::from_millis(200) && done < total {
            return;
        }
        *l = Instant::now();
        println!("{label} {}%", done * 100 / total.max(1));
    }
}

/// `pano import <e57> [-o FOLDER]`: converts into `FOLDER/<stem> (converted)`
/// (the project's Panoramas folder), else next to the .e57. Prints
/// "Tiles ready: <folder>" once the panoramas can be viewed, then
/// "Done: <folder>" once the elevation data is written too.
pub fn import(e57: &Path, root: Option<&Path>) -> R<String> {
    if !source::is_e57(e57) {
        return Err(err(format!("{}: not an .e57 file", e57.display())));
    }
    if !source::needs_import(e57, root) {
        return Ok(format!("Done: {}\n", source::folder_of(e57, root).display()));
    }
    let dest = source::import(e57, root, &printer(), &|d| println!("Tiles ready: {}", d.display())).map_err(err)?;
    Ok(format!("Done: {}\n", dest.display()))
}

/// The project's panoramas (`source::project_panoramas`), its state and its
/// own folder (`files`, when it has one).
pub fn project_source(toml: &Path) -> R<(PathBuf, crate::state::State, Option<PathBuf>)> {
    let st = crate::state::load(toml, "").map_err(err)?;
    let base = toml.parent().unwrap_or(Path::new(""));
    let key = (!st.project.panoramas.is_empty()).then(|| base.join(&st.project.panoramas));
    let clouds: Vec<PathBuf> = st.clouds.iter().map(|c| base.join(&c.path)).collect();
    let files = (!st.project.files.is_empty()).then(|| base.join(&st.project.files));
    match source::project_panoramas(key, &clouds, &mut |p| source::e57_has_photos(p)) {
        Some(src) => Ok((src, st, files)),
        None => Err(err("The project has no panoramas (an .e57 with photos, or 360 jpgs without point clouds).")),
    }
}

/// `export web <toml> --code CODE [-o LOCATION]`: the password-protected web
/// bundle `<location>/YYYY-MM-DD_<code>/` and the client's login PDF next to
/// it (never inside: the folder is what gets uploaded).
pub fn export_web(toml: &Path, code: &str, location: Option<&Path>) -> R<(String, Vec<String>)> {
    let code = code.trim();
    // The code ends up in a path, an Apache AuthUserFile path and a URL.
    if code.is_empty() || !code.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'-' || b == b'_') {
        return Err(err("The project code may only use letters, digits, - and _."));
    }
    let (src, st, files) = project_source(toml)?;
    let root = crate::folders::sub(files.as_deref(), crate::folders::PANORAMAS);
    if source::needs_import(&src, root.as_deref()) {
        source::import(&src, root.as_deref(), &printer(), &|_| {}).map_err(err)?;
    }
    let opened = source::open(&src, root.as_deref()).map_err(err)?;
    let p = &st.project;
    let frame = source::Frame::new([p.origin_e, p.origin_n, p.origin_elevation], p.north_deg, source::station_bounds(&opened.panos));

    // The page shows LV95 ("Global") and project coordinates ("Local", from
    // the fixed local zero). Station positions are shifted to LV95 when the
    // georeference is known; the measured points follow them.
    let mut panos = opened.panos.clone();
    let local_zero = match frame.to_lv95_shift() {
        Some(shift) => {
            for pano in &mut panos {
                if let Some(pos) = &mut pano.position {
                    *pos = [pos[0] + shift[0], pos[1] + shift[1], pos[2] + shift[2]];
                }
            }
            let zero = frame.to_lv95(frame.from_project([0.0; 3])).unwrap();
            Some(serde_json::json!({ "e": zero[0], "n": zero[1], "alt": zero[2], "north": p.north_deg }))
        }
        None if p.north_deg != 0.0 => Some(serde_json::json!({ "e": 0.0, "n": 0.0, "alt": 0.0, "north": p.north_deg })),
        None => None,
    };

    // default: the project's Web folder, else next to the TOML
    let location = match (location, crate::folders::sub(files.as_deref(), crate::folders::WEB)) {
        (Some(l), _) => l.to_path_buf(),
        (None, Some(w)) => w,
        (None, None) => toml.parent().unwrap_or(Path::new("")).to_path_buf(),
    };
    std::fs::create_dir_all(&location).map_err(|e| err(format!("{}: {e}", location.display())))?;
    let location = std::path::absolute(&location).unwrap_or(location);
    let today = ScreenshotNamer::today(); // YYYY-MM-DD
    let folder_name = format!("{today}_{code}");
    let dest = location.join(&folder_name);
    if dest.exists() {
        return Err(err(format!("{} already exists: remove it or use another code.", dest.display())));
    }
    let web = crate::commands::resources_dir().join("web");
    let read = |f: &str| std::fs::read(web.join(f)).map_err(|e| err(format!("{}: {e}", web.join(f).display())));
    let (index, viewer, three) = (read("index.html")?, read("viewer.js")?, read("three.js")?);
    let index = String::from_utf8(index).map_err(|_| err("index.html is not UTF-8"))?;
    // the browser tab tells the client's projects apart ("RUE - Pano Viewer");
    // the code is letters, digits, - and _ only (checked above)
    let index = index.replacen("<title>Pano Viewer</title>", &format!("<title>{code} - Pano Viewer</title>"), 1);
    let assets = web_export::WebAssets { index_html: &index, viewer_js: &viewer, three_js: &three };
    let password = login_pdf::generate_password();
    let auth_user_file = format!("{}/{folder_name}/.htpasswd", web_export::SERVER_BASE_PATH);
    let url = format!("{}/{folder_name}/", web_export::SERVER_BASE_URL);
    let opts = web_export::ExportOptions {
        range_dir: opened.range_dir.as_deref(),
        local_zero,
        password: Some(&password),
        auth_user_file: Some(&auth_user_file),
    };
    web_export::export_web(&panos, &dest, &assets, &opts, &printer(), &|| false).map_err(err)?;

    let size = web_export::dir_size(&dest) as f64 / (1024.0 * 1024.0);
    let size_text = if size >= 1024.0 { format!("{:.2} GB", size / 1024.0) } else { format!("{size:.0} MB") };
    let mut out = format!("Done: {}\nSize: {size_text}\n", dest.display());
    let mut warnings = vec![
        "The folder is password-protected by its hidden .htaccess and .htpasswd files: upload those too.".to_string(),
    ];
    // .htpasswd already holds this password: never lose the only record of it.
    let pdf_path = location.join(format!("{folder_name} Pano Viewer.pdf"));
    let dmy = { let t: Vec<&str> = today.split('-').collect(); format!("{}.{}.{}", t[2], t[1], t[0]) };
    let client = [p.owner_name.as_str(), p.owner_address1.as_str(), p.owner_address2.as_str()];
    let pdf = login_pdf::login_pdf(&client, &dmy, code, &url, web_export::HTPASSWD_USER, &password);
    match std::fs::write(&pdf_path, pdf) {
        Ok(()) => {
            use std::os::unix::fs::PermissionsExt;
            let _ = std::fs::set_permissions(&pdf_path, std::fs::Permissions::from_mode(0o600));
            out += &format!("Login PDF: {}\n", pdf_path.display());
        }
        Err(e) => {
            warnings.push(format!(
                "Could not write the login PDF ({e}). Write these down, they are saved nowhere else: URL {url}, user {}, password {password}",
                web_export::HTPASSWD_USER
            ));
        }
    }
    Ok((out, warnings))
}
