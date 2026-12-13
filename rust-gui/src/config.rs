//! Machine-local settings (last folder, appearance, window layout).

use serde_json::{json, Value as J};
use std::path::PathBuf;

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Appearance {
    Auto,
    Light,
    Dark,
}

impl Appearance {
    pub const ALL: [(Appearance, &'static str, &'static str); 3] =
        [(Appearance::Auto, "auto", "Follow System"), (Appearance::Light, "light", "Light"), (Appearance::Dark, "dark", "Dark")];
}

pub struct Config {
    file: Option<PathBuf>,
    pub last_dir: PathBuf,
    pub appearance: Appearance,
    pub window: [f32; 2],
    pub side_width: f32,
    /// Parameters panel on the right: width, folded groups
    pub inspector_width: f32,
    pub folded: Vec<String>,
    /// cloud list unfolded (it always opens while a cloud is missing)
    pub clouds_open: bool,
    /// text and control size, 1 = the desktop's own
    pub ui_scale: f32,
    /// office profile new projects (and projects without one) start with
    pub default_office: String,
}

fn dir() -> Option<PathBuf> {
    let base = std::env::var_os("XDG_CONFIG_HOME").filter(|s| !s.is_empty()).map(PathBuf::from)
        .or_else(|| std::env::var_os("HOME").map(|h| PathBuf::from(h).join(".config")))?;
    Some(base.join("cloud2section"))
}

impl Config {
    /// Settings that are never saved (tests).
    pub fn in_memory() -> Self {
        let home = std::env::var_os("HOME").map(PathBuf::from).unwrap_or_else(|| "/".into());
        Config { file: None, last_dir: home, appearance: Appearance::Auto, window: [1400.0, 860.0], side_width: 340.0, inspector_width: 360.0, folded: vec![], clouds_open: false, ui_scale: 1.0, default_office: String::new() }
    }

    pub fn load() -> Self {
        let mut c = Config { file: dir().map(|d| d.join("gui.json")), ..Config::in_memory() };
        let v: J = c.file.as_ref().and_then(|f| std::fs::read_to_string(f).ok()).and_then(|s| serde_json::from_str(&s).ok()).unwrap_or(J::Null);
        if let Some(d) = v["last_dir"].as_str().map(PathBuf::from).filter(|d| d.is_dir()) {
            c.last_dir = d;
        }
        if let Some(a) = Appearance::ALL.iter().find(|a| v["appearance"] == a.1) {
            c.appearance = a.0;
        }
        let num = |k: &J, lo: f32, hi: f32| k.as_f64().map(|x| (x as f32).clamp(lo, hi));
        if let (Some(w), Some(h)) = (num(&v["window"][0], 640.0, 16000.0), num(&v["window"][1], 400.0, 16000.0)) {
            c.window = [w, h];
        }
        if let Some(w) = num(&v["side_width"], 320.0, 2000.0) {
            c.side_width = w;
        }
        if let Some(s) = num(&v["ui_scale"], 0.5, 3.0) {
            c.ui_scale = s;
        }
        if let Some(w) = num(&v["inspector_width"], 280.0, 2000.0) {
            c.inspector_width = w;
        }
        c.clouds_open = v["clouds_open"].as_bool().unwrap_or(false);
        c.default_office = v["default_office"].as_str().unwrap_or("").to_string();
        c.folded = v["folded"].as_array().map(|a| a.iter().filter_map(|s| s.as_str().map(String::from)).collect()).unwrap_or_default();
        c
    }

    pub fn save(&self) {
        let Some(f) = &self.file else { return };
        let a = Appearance::ALL.iter().find(|a| a.0 == self.appearance).map(|a| a.1).unwrap_or("auto");
        let v = json!({"last_dir": self.last_dir, "appearance": a, "window": self.window, "side_width": self.side_width, "ui_scale": self.ui_scale,
            "inspector_width": self.inspector_width, "folded": self.folded, "clouds_open": self.clouds_open,
            "default_office": self.default_office});
        if let Some(d) = f.parent() {
            let _ = std::fs::create_dir_all(d);
        }
        let _ = std::fs::write(f, format!("{v:#}\n"));
    }
}
