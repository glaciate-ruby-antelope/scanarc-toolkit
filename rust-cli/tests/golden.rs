//! Replays recorded `c2s` commands and compares everything they produce: exit
//! code, output, files (PNGs by pixels, IFC without its random ids). The cases
//! were recorded from the Python comparison tests while Python confirmed every
//! result, so they keep that proof without Python.
//!
//! After a DELIBERATE change of results: `C2S_BLESS=1 cargo test --release
//! --test golden`, then review which cases changed in `git diff`.
//! Cases that need TestProject/ are skipped without it.

use serde_json::{json, Map, Value as J};
use sha2::{Digest, Sha256};
use std::collections::BTreeMap;
use std::io::Write;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::Mutex;

const DIR: &str = concat!(env!("CARGO_MANIFEST_DIR"), "/tests/golden");

fn is_text(p: &str) -> bool {
    [".toml", ".json", ".svg", ".txt", ".FCMacro", ".dxf", ".ifc"].iter().any(|e| p.ends_with(e))
}

fn sha(b: &[u8]) -> String {
    format!("{:x}", Sha256::digest(b))[..24].to_string()
}

fn tree(d: &Path, out: &mut BTreeMap<PathBuf, Vec<u8>>) {
    for e in std::fs::read_dir(d).into_iter().flatten().flatten() {
        let p = e.path();
        if p.is_symlink() {
            continue;
        }
        if p.is_dir() {
            tree(&p, out);
        } else if let Ok(b) = std::fs::read(&p) {
            out.insert(p, b);
        }
    }
}

/// Pixels, size and kind: a different compressor must not matter.
fn png_digest(b: &[u8]) -> Option<String> {
    let mut r = png::Decoder::new(std::io::Cursor::new(b)).read_info().ok()?;
    let mut buf = vec![0; r.output_buffer_size()?];
    let i = r.next_frame(&mut buf).ok()?;
    let pal = r.info().palette.as_deref().map(sha);
    Some(format!("{}x{} {:?} {:?} {} {}", i.width, i.height, i.color_type, i.bit_depth, pal.unwrap_or_default(), sha(&buf[..i.buffer_size()])))
}

struct Case {
    group: String,
    j: Map<String, J>,
}

impl Case {
    /// Named in the command, or in one of its input files.
    fn needs_test_project(&self) -> bool {
        let names_it = |s: &str| s.contains("{ROOT}/TestProject");
        names_it(&serde_json::to_string(&self.j).unwrap())
            || self.j["files"].as_object().unwrap().values().filter_map(J::as_str).filter(|h| is_text(h)).any(|h| {
                std::fs::read_to_string(Path::new(DIR).join("in").join(h)).is_ok_and(|s| names_it(&s))
            })
    }
}

fn run(c: &Case, base: &Path, root: &str) -> Map<String, J> {
    let j = &c.j;
    let list = |k: &str| j[k].as_array().unwrap().iter().map(|v| v.as_str().unwrap().to_string()).collect::<Vec<_>>();
    // same folder names as recorded: they can show up in the output
    let dirs: Vec<String> = list("roots").iter().enumerate().map(|(i, n)| base.join(i.to_string()).join(n).to_string_lossy().into_owned()).collect();
    for d in &dirs {
        std::fs::create_dir_all(d).unwrap();
    }
    let fill = |s: &str| {
        let mut s = s.replace("{ROOT}", root);
        for (i, d) in dirs.iter().enumerate() {
            s = s.replace(&format!("{{D{i}}}"), d);
        }
        s
    };
    // "../../../home/x" is "/home/x": how far up depends on where this runs
    let up = regex::Regex::new(r"(\.\./){3,}").unwrap();
    let blank = |s: &str| {
        let mut s = up.replace_all(s, "/").into_owned();
        for (i, d) in dirs.iter().enumerate() {
            s = s.replace(d.as_str(), &format!("{{D{i}}}"));
        }
        // recorded from the project's folder, where none was given
        s.replace(&*base.to_string_lossy(), "{ROOT}").replace(root, "{ROOT}")
    };
    for (p, h) in j["files"].as_object().unwrap() {
        let p = PathBuf::from(fill(p));
        std::fs::create_dir_all(p.parent().unwrap()).unwrap();
        let b = std::fs::read(Path::new(DIR).join("in").join(h.as_str().unwrap())).unwrap();
        let b = match String::from_utf8(b) {
            Ok(s) if is_text(h.as_str().unwrap()) => fill(&s).into_bytes(),
            Ok(s) => s.into_bytes(),
            Err(e) => e.into_bytes(),
        };
        std::fs::write(p, b).unwrap();
    }
    for (p, t) in j.get("links").and_then(J::as_object).into_iter().flatten() {
        let p = PathBuf::from(fill(p));
        std::fs::create_dir_all(p.parent().unwrap()).unwrap();
        std::os::unix::fs::symlink(fill(t.as_str().unwrap()), p).unwrap();
    }
    let args: Vec<String> = list("args").iter().map(|a| fill(a)).collect();
    for a in args.iter().filter(|a| dirs.iter().any(|d| a.starts_with(d.as_str()))) {
        std::fs::create_dir_all(Path::new(a).parent().unwrap()).unwrap();
    }
    let cwd = j["cwd"].as_str().map(fill).unwrap_or_else(|| base.to_string_lossy().into_owned());
    std::fs::create_dir_all(&cwd).unwrap();
    let mut before = BTreeMap::new();
    tree(base, &mut before);

    let mut cmd = Command::new(env!("CARGO_BIN_EXE_c2s"));
    cmd.args(&args).current_dir(&cwd).stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(Stdio::piped());
    for (k, v) in j["env"].as_object().unwrap() {
        cmd.env(k, v.as_str().unwrap());
    }
    cmd.env("C2S_RESOURCES", format!("{root}/resources"));
    let mut child = cmd.spawn().unwrap();
    let mut pipe = child.stdin.take().unwrap();
    let input = fill(j["stdin"].as_str().unwrap_or(""));
    let t = std::thread::spawn(move || drop(pipe.write_all(input.as_bytes())));
    let o = child.wait_with_output().unwrap();
    let _ = t.join();

    let mut after = BTreeMap::new();
    tree(base, &mut after);
    let guid = regex::Regex::new(r"'[0-3][0-9A-Za-z_$]{21}'").unwrap();
    let stamp = regex::Regex::new(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d").unwrap();
    let mut files = Map::new();
    for (p, b) in &after {
        if before.get(p) == Some(b) {
            continue;
        }
        let name = blank(&p.to_string_lossy());
        let d = if let Some(d) = png_digest(b).filter(|_| name.ends_with(".png")) {
            d
        } else if is_text(&name) {
            let s = blank(&String::from_utf8_lossy(b));
            // the IFC names the app's version: a version bump must not count
            let s = if name.ends_with(".ifc") {
                stamp.replace_all(&guid.replace_all(&s, "'guid'"), "time").replace(concat!("ScanArc toolkit ", env!("CARGO_PKG_VERSION")), "ScanArc toolkit VERSION")
            } else {
                s
            };
            sha(s.as_bytes())
        } else {
            sha(b)
        };
        files.insert(name, J::String(d));
    }
    let text = |b: &[u8]| {
        let s = blank(&String::from_utf8_lossy(b));
        if s.len() > 600 { format!("sha {}", sha(s.as_bytes())) } else { s }
    };
    let gone: Vec<String> = before.keys().filter(|p| !after.contains_key(*p)).map(|p| blank(&p.to_string_lossy())).collect();
    let mut out = Map::new();
    out.insert("code".into(), json!(o.status.code()));
    out.insert("stdout".into(), J::String(text(&o.stdout)));
    out.insert("stderr".into(), J::String(text(&o.stderr)));
    out.insert("written".into(), J::Object(files));
    out.insert("removed".into(), json!(gone));
    out
}

#[test]
fn golden() {
    let root = Path::new(env!("CARGO_MANIFEST_DIR")).parent().unwrap().to_string_lossy().into_owned();
    let bless = std::env::var_os("C2S_BLESS").is_some();
    let keep = std::env::var_os("C2S_GOLDEN_KEEP").map(PathBuf::from);
    let have_tp = Path::new(&root).join("TestProject/Roof - Photogrammetry.laz").exists();
    let mut cases = Vec::new();
    let mut groups: Vec<PathBuf> = std::fs::read_dir(DIR).unwrap().flatten().map(|e| e.path()).filter(|p| p.extension().is_some_and(|x| x == "jsonl")).collect();
    groups.sort();
    for g in &groups {
        for l in std::fs::read_to_string(g).unwrap().lines() {
            let J::Object(j) = serde_json::from_str(l).unwrap() else { panic!("{l}") };
            cases.push(Case { group: g.file_stem().unwrap().to_string_lossy().into_owned(), j });
        }
    }
    assert!(cases.len() > 800, "only {} cases", cases.len());
    let base = keep.clone().unwrap_or_else(|| std::env::temp_dir().join(format!("c2s-golden-{}", std::process::id())));
    let next = AtomicUsize::new(0);
    let (results, skipped) = (Mutex::new(BTreeMap::new()), AtomicUsize::new(0));
    std::thread::scope(|s| {
        for _ in 0..4 {
            s.spawn(|| loop {
                let i = next.fetch_add(1, Ordering::Relaxed);
                let Some(c) = cases.get(i) else { break };
                if !have_tp && c.needs_test_project() {
                    skipped.fetch_add(1, Ordering::Relaxed);
                    continue;
                }
                let d = base.join(format!("{}-{i}", c.group));
                let r = run(c, &d, &root);
                if keep.is_none() {
                    let _ = std::fs::remove_dir_all(&d);
                }
                results.lock().unwrap().insert(i, r);
            });
        }
    });
    let _ = keep.is_none().then(|| std::fs::remove_dir_all(&base));
    let results = results.into_inner().unwrap();
    if bless {
        for g in &groups {
            let name = g.file_stem().unwrap().to_string_lossy();
            let mut text = String::new();
            for (i, c) in cases.iter().enumerate().filter(|(_, c)| c.group == name) {
                let mut j = c.j.clone();
                if let Some(r) = results.get(&i) {
                    j.insert("expect".into(), J::Object(r.clone()));
                }
                text += &serde_json::to_string(&J::Object(j)).unwrap();
                text.push('\n');
            }
            std::fs::write(g, text).unwrap();
        }
        return;
    }
    let mut bad = Vec::new();
    for (i, r) in &results {
        let c = &cases[*i];
        let want = &c.j["expect"];
        if *want != J::Object(r.clone()) {
            let what: Vec<String> = r.iter().filter(|(k, v)| want[k.as_str()] != **v).map(|(k, v)| format!("  {k}: expected {}\n  {k}: got      {v}", want[k.as_str()])).collect();
            bad.push(format!("{} {} {:?}\n{}", c.group, c.j["name"], c.j["args"], what.join("\n")));
        }
    }
    eprintln!("{} cases, {} skipped", results.len(), skipped.into_inner());
    assert!(bad.is_empty(), "{} of {} cases differ:\n{}", bad.len(), results.len(), bad.iter().take(10).cloned().collect::<Vec<_>>().join("\n\n"));
}
