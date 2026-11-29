//! Project-level helpers that don't need a GUI: the e57 conversion-cache check and screenshot naming.

use std::fs;
use std::path::{Path, PathBuf};
use std::time::UNIX_EPOCH;

/// Bump whenever an importer change would make an existing `(converted)`
/// cache wrong (not merely improvable): `e57_cache_is_fresh` then rejects old
/// caches and they re-convert.
pub const IMPORTER_VERSION: i64 = 14;

/// `<stem> (converted)` next to the source `.e57`.
pub fn e57_cache_dir(source: &Path) -> PathBuf {
    let stem = source.file_stem().unwrap_or_default().to_string_lossy();
    source.with_file_name(format!("{stem} (converted)"))
}

/// `sec + nsec * 1e-9` as a double: the fingerprint's `mtime`. Changing the
/// formula would make every existing cache look stale.
fn mtime_seconds(meta: &fs::Metadata) -> Option<f64> {
    let d = meta.modified().ok()?.duration_since(UNIX_EPOCH).ok()?;
    Some(d.as_secs() as f64 + d.subsec_nanos() as f64 * 1e-9)
}

/// The fingerprint written after *both*
/// import phases matches the source's size, mtime and importer version.
pub fn e57_cache_is_fresh(source: &Path, dest: &Path) -> bool {
    let check = || -> Option<bool> {
        let fp: serde_json::Value =
            serde_json::from_str(&fs::read_to_string(dest.join("e57_source.json")).ok()?).ok()?;
        let meta = fs::metadata(source).ok()?;
        let mtime = mtime_seconds(&meta)?;
        Some(
            fp.get("size")?.as_u64()? == meta.len()
                // Allow float noise from JSON formatting.
                && (fp.get("mtime")?.as_f64()? - mtime).abs() < 1e-6
                && fp.get("importer_version")?.as_i64()? == IMPORTER_VERSION,
        )
    };
    check().unwrap_or(false)
}

/// Sibling `<name> (screenshots)` folder for a project, with any
/// ` (converted)` suffix dropped (next to the project, not inside it).
pub fn screenshot_dir(project: &Path) -> PathBuf {
    let name = project.file_name().unwrap_or_default().to_string_lossy();
    let name = name.strip_suffix(" (converted)").unwrap_or(&name);
    project.with_file_name(format!("{name} (screenshots)"))
}

/// Hands out `YYYY-MM-DD NNN.jpg` names: the next number after the highest
/// already on disk for `date`, never reusing one handed out earlier in this
/// session (two quick clicks could otherwise collide before the first file lands).
#[derive(Default)]
pub struct ScreenshotNamer {
    last: Option<(PathBuf, String, u32)>,
}

impl ScreenshotNamer {
    pub fn next(&mut self, dir: &Path, date: &str) -> String {
        let mut seq = 0;
        if let Ok(rd) = fs::read_dir(dir) {
            for e in rd.flatten() {
                let n = e.file_name().to_string_lossy().into_owned();
                if let Some(rest) = n.strip_prefix(date).and_then(|r| r.strip_prefix(' ')) {
                    if let Some(num) = rest.strip_suffix(".jpg") {
                        if num.len() == 3 && num.bytes().all(|b| b.is_ascii_digit()) {
                            seq = seq.max(num.parse().unwrap_or(0));
                        }
                    }
                }
            }
        }
        if let Some((d, dt, s)) = &self.last {
            if d == dir && dt == date {
                seq = seq.max(*s);
            }
        }
        seq += 1;
        self.last = Some((dir.to_path_buf(), date.to_string(), seq));
        format!("{date} {seq:03}.jpg")
    }

    pub fn today() -> String {
        chrono::Local::now().format("%Y-%m-%d").to_string()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn names_and_dirs() {
        assert_eq!(
            screenshot_dir(Path::new("/a/Scan 1 (converted)")),
            Path::new("/a/Scan 1 (screenshots)")
        );
        assert_eq!(screenshot_dir(Path::new("/a/proj")), Path::new("/a/proj (screenshots)"));
        assert_eq!(e57_cache_dir(Path::new("/a/Scan 1.e57")), Path::new("/a/Scan 1 (converted)"));

        let d = tempfile::tempdir().unwrap();
        fs::write(d.path().join("2026-11-20 007.jpg"), b"").unwrap();
        fs::write(d.path().join("2026-11-19 050.jpg"), b"").unwrap();
        let mut n = ScreenshotNamer::default();
        assert_eq!(n.next(d.path(), "2026-11-20"), "2026-11-20 008.jpg");
        assert_eq!(n.next(d.path(), "2026-11-20"), "2026-11-20 009.jpg"); // not yet on disk
        assert_eq!(n.next(d.path(), "2026-11-21"), "2026-11-21 001.jpg");
    }
}
