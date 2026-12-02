//! The Panorama View inside the window: keeping it in step with the
//! project, the left tools panel, and File > Export > Web.

use std::path::PathBuf;

use crate::app::App;
use crate::pano::PanoEv;
use crate::style::{primary, ROW};
use eframe::egui::{self, Align, Button, Layout, Modal, Ui};

/// Export > Web: asking for the project code, then running (into the
/// project's Web folder).
pub struct WebExport {
    pub code: String,
    pub asking: bool,
    start: bool,
    pub proc: Option<crate::proc::Proc>,
    text: String,
    pub since: std::time::Instant,
    /// the last "<step> NN%" line: (step, 0..1)
    pub progress: Option<(String, f32)>,
}

impl App {
    fn origin(&self) -> [Option<f64>; 3] {
        let p = &self.s.state.project;
        [p.origin_e, p.origin_n, p.origin_elevation]
    }

    /// What the Panorama tab shows (`source::project_panoramas`): an .e57
    /// (named, or the first cloud with photos), or 360 jpgs without clouds.
    pub fn project_panoramas(&mut self) -> Option<PathBuf> {
        let clouds = self.s.cloud_paths();
        let photos = &mut self.pano.photos;
        let mut has = |p: &std::path::Path| *photos.entry(p.to_path_buf()).or_insert_with(|| c2s::pano::source::e57_has_photos(p));
        c2s::pano::source::project_panoramas(self.s.panorama_path(), &clouds, &mut has)
    }

    /// Every frame, before drawing.
    pub fn pano_frame(&mut self, gl: Option<&std::sync::Arc<eframe::glow::Context>>) {
        let ctx = self.ctx.clone();
        let (origin, north) = (self.origin(), self.s.state.project.north_deg);
        let src = self.project_panoramas();
        let dirs = self.s.files_sub(c2s::folders::PANORAMAS).zip(self.s.files_sub(c2s::folders::SCREENSHOTS));
        // the conversion comes after the preview and before renders; a
        // background render gives way (its elements go back in the queue)
        use crate::activity::{may_start, Heavy, Work};
        let preview = if self.loader.is_some() { Work::Running } else { Work::Idle };
        let foreground = self.busy_foreground();
        let render = if foreground { Work::Running } else { Work::Idle };
        let may_import = !self.paused && may_start(Heavy::Panoramas, preview, Work::Waiting, render);
        let was_importing = self.pano.importing();
        self.pano.set_source(src, dirs, origin, north, &self.cli, &ctx, may_import);
        if self.pano.importing() && !was_importing {
            self.cancel_background();
            self.import_since = std::time::Instant::now();
        }
        self.pano.trackpad = self.extras.as_ref().and_then(|x| x.trackpad());
        let was_importing = self.pano.importing();
        let evs = self.pano.poll(gl, &ctx, origin, north);
        if was_importing && !self.pano.importing() {
            let ok = self.pano.error.is_none();
            self.finish_note(if ok { "Panoramas done" } else { "Panoramas failed" }, ok);
        }
        self.pano_events(evs);
        self.check_pano_frame();
        self.pano_selftest();
        self.poll_web();
    }

    /// The stations must land on the clouds in project coordinates (each
    /// side through its own georeference: LV95 panoramas with clouds already
    /// shifted to the local zero are fine). Otherwise the dots and
    /// measurements would not match the drawings.
    fn check_pano_frame(&mut self) {
        if self.pano.frame_checked || self.pano.opened.is_none() || self.s.state.clouds.is_empty() {
            return;
        }
        self.pano.frame_checked = true;
        let boxes = c2s::preview::cloud_boxes(&self.s.cloud_paths());
        let Some(b) = c2s::preview::merged(&boxes) else { return };
        let clouds = c2s::pano::source::Frame { georeferenced: c2s::preview::georeferenced(&boxes), ..self.pano.frame };
        let corners: Vec<[f64; 3]> = [[b[0], b[1]], [b[2], b[1]], [b[2], b[3]], [b[0], b[3]]].iter().map(|c| clouds.to_project([c[0], c[1], 0.0])).collect();
        let lo = |k: usize| corners.iter().map(|c| c[k]).fold(f64::INFINITY, f64::min) - 50.0;
        let hi = |k: usize| corners.iter().map(|c| c[k]).fold(f64::NEG_INFINITY, f64::max) + 50.0;
        let st = self.pano.stations_xy();
        let inside = st.iter().filter(|p| (lo(0)..=hi(0)).contains(&p[0]) && (lo(1)..=hi(1)).contains(&p[1])).count();
        if !st.is_empty() && inside * 2 < st.len() {
            self.warn("Panoramas and clouds do not match", format!(
                "Only {inside} of {} panorama stations lie on the point clouds. The panoramas probably come from another registration or \
                 coordinate system, so the dots on the Plan tab and the measurements would not match the drawings.",
                st.len()
            ));
        }
    }

    fn pano_events(&mut self, evs: Vec<PanoEv>) {
        for e in evs {
            match e {
                PanoEv::Warn(t, x) => self.warn(&t, x),
                PanoEv::Status(t) => self.say(t, 5),
                PanoEv::Pick => {
                    let dir = self.pano.source.as_deref().and_then(|s| s.parent()).map(PathBuf::from).unwrap_or(self.cfg.last_dir.clone());
                    self.pick("Open panoramas", dir, crate::app::Pick::Panoramas, false, false, crate::app::FileAct::Panoramas);
                }
            }
        }
    }

    /// Test hook: `C2S_SELFTEST_PANO=<file.png>` shows the Panorama View
    /// (`C2S_SELFTEST_PANO_LOOK=yaw,pitch,fov,station` in degrees), saves the
    /// window once the station is drawn, and quits.
    fn pano_selftest(&mut self) {
        let Some(out) = std::env::var_os("C2S_SELFTEST_PANO") else { return };
        // C2S_SELFTEST_ACTIVITY=1: with the Activity panel open
        if std::env::var_os("C2S_SELFTEST_ACTIVITY").is_some() {
            self.show_activity = true;
        }
        // C2S_SELFTEST_PLAN=1: show the Plan View (station dots) instead
        if std::env::var_os("C2S_SELFTEST_PLAN").is_some() {
            if self.tab != crate::canvas::View::Top {
                self.show_tab(crate::canvas::View::Top);
            }
        } else {
            self.pano_tab = true;
        }
        static STAGE: std::sync::atomic::AtomicUsize = std::sync::atomic::AtomicUsize::new(0);
        use std::sync::atomic::Ordering::SeqCst;
        let look: Vec<f64> = std::env::var("C2S_SELFTEST_PANO_LOOK").unwrap_or_default().split(',').filter_map(|v| v.parse().ok()).collect();
        if STAGE.load(SeqCst) == 0 {
            if let Some(&st) = look.get(3) {
                if self.pano.opened.is_some() {
                    self.pano.go(st as usize);
                    STAGE.store(1, SeqCst);
                }
            } else if self.pano.opened.is_some() {
                STAGE.store(1, SeqCst);
            }
        }
        if let [y, p, f, ..] = look[..] {
            self.pano.cam = c2s::pano::view::Camera { yaw: y.to_radians(), pitch: p.to_radians(), fov: f };
        }
        let ready = self.pano.current.is_some() && self.pano.wanted.is_none();
        // C2S_SELFTEST_MEASURE=1: a horizontal measurement next to the station (the panel's result layout)
        if ready && std::env::var_os("C2S_SELFTEST_MEASURE").is_some() && self.pano.points.is_empty() {
            if let Some(p) = self.pano.current.and_then(|i| self.pano.opened.as_ref()?.panos.get(i)?.position) {
                self.pano.tool = Some(crate::pano::Tool::Horizontal);
                self.pano.points = vec![[p[0] + 1.0, p[1] + 2.0, p[2] - 1.5], [p[0] + 4.25, p[1] + 5.5, p[2] - 1.2]];
            }
        }
        if std::env::var_os("C2S_SELFTEST_VERBOSE").is_some() {
            eprintln!("selftest: stage {} opened {} current {:?} wanted {:?} error {:?} import {}", STAGE.load(SeqCst), self.pano.opened.is_some(), self.pano.current, self.pano.wanted, self.pano.error, self.pano.importing());
        }
        // a picture of the window even when the panoramas never open (after ~10 s)
        static FRAMES: std::sync::atomic::AtomicUsize = std::sync::atomic::AtomicUsize::new(0);
        let timed_out = FRAMES.fetch_add(1, SeqCst) == 600;
        if timed_out {
            eprintln!("selftest: timeout, saving the window as it is");
        }
        let n = if ready && STAGE.load(SeqCst) >= 1 { STAGE.fetch_add(1, SeqCst) } else { 0 };
        if n == 5 || timed_out {
            let ctx = self.ctx.clone();
            self.ctx.send_viewport_cmd(egui::ViewportCommand::Screenshot(egui::ScreenshotCallback::new(move |img| {
                let (w, h) = (img.size[0], img.size[1]);
                let rgba: Vec<u8> = img.pixels.iter().flat_map(|c| c.to_array()).collect();
                match c2s::pano::e57_import::write_rgba_png(std::path::Path::new(&out), w, h, &rgba) {
                    Ok(()) => eprintln!("selftest: saved"),
                    Err(e) => eprintln!("selftest: {e}"),
                }
                ctx.send_viewport_cmd(egui::ViewportCommand::Close);
            })));
        }
        self.ctx.request_repaint();
    }

    pub fn show_pano_tab(&mut self) {
        self.pano_tab = true;
    }

    /// The left panel on the Panorama View tab.
    /// The file chooser answered "Open panoramas": an .e57 joins the project
    /// (it may sit with clouds); 360 jpgs are a project of their own.
    pub fn panoramas_chosen(&mut self, file: &std::path::Path) {
        use c2s::pano::source;
        let set = |app: &mut App, p: &std::path::Path| {
            let stored = app.s.store_cloud_path(p);
            if stored != app.s.state.project.panoramas {
                app.s.state.project.panoramas = stored;
                app.mark_dirty();
            }
            app.pano_tab = true;
        };
        if source::is_e57(file) {
            if !source::e57_has_photos(file) {
                return self.warn("No photos", format!("{} holds no photos.", c2s::state::file_name(file)));
            }
            return set(self, file);
        }
        let dir = if file.is_dir() { file.to_path_buf() } else { file.parent().map(PathBuf::from).unwrap_or_default() };
        let st = &self.s.state;
        if st.clouds.is_empty() && st.facades.is_empty() && st.sections.is_empty() && st.plans.is_empty() {
            return set(self, &dir);
        }
        let text = "Point clouds and 360 jpg photos are not loaded together.\n\nThe photos open as a new project of their own; \
                    this project stays as it is.";
        self.ask("Open 360 photos", text, vec![("New project", Some(crate::app::Act::PanoProject(dir))), ("Cancel", None)]);
    }

    pub fn pano_panel(&mut self, ui: &mut Ui) {
        // not while importing: the export would start a second import into the same folder
        let can_export = self.web.is_none() && self.pano.opened.is_some() && !self.pano.importing();
        let (evs, export) = crate::style::card(ui).show(ui, |ui| {
            ui.set_width(ui.available_width());
            ui.set_min_height(ui.available_height());
            self.pano.panel(ui, can_export)
        }).inner;
        self.pano_events(evs);
        if export {
            self.ask_web_export();
        }
    }

    pub fn pano_view(&mut self, ui: &mut Ui) {
        let evs = self.pano.view(ui);
        self.pano_events(evs);
    }

    // ── File > Export > Web ─────────────────────────────────────────────

    pub fn ask_web_export(&mut self) {
        if self.web.is_some() {
            return;
        }
        if self.pano.opened.is_none() {
            return self.warn("No panoramas", "This project has no panoramas to export.");
        }
        if self.pano.importing() {
            return self.warn("Import still running", "Wait until the panorama import has finished.");
        }
        if self.s.toml_path.is_none() {
            return self.warn("Save the project first", "The web export is made from the saved project file.");
        }
        let code = self.s.state.project.project_code.chars().filter(|c| c.is_ascii_alphanumeric() || *c == '-' || *c == '_').collect();
        self.web = Some(WebExport { code, asking: true, start: false, proc: None, text: String::new(), since: std::time::Instant::now(), progress: None });
    }

    /// The project-code question.
    pub fn web_dialog(&mut self, ctx: &egui::Context) {
        let Some(w) = &mut self.web else { return };
        if !w.asking {
            return;
        }
        let mut go = false;
        let mut cancel = false;
        // only its buttons (or Enter) close it, never a click beside it
        Modal::new(egui::Id::unique("web-export")).show(ctx, |ui| {
            ui.set_max_width(520.0);
            ui.heading("Export to web");
            ui.add_space(6.0);
            ui.label("Project code (letters, digits, - and _). The export folder is named YYYY-MM-DD_<code>, which is also its folder name on the server. \
                      It is written into the project's Web folder, with the login PDF beside it.");
            ui.add_space(6.0);
            let t = ui.add(egui::TextEdit::singleline(&mut w.code).desired_width(f32::INFINITY));
            t.request_focus();
            let ok = !w.code.is_empty() && w.code.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'-' || b == b'_');
            if ok && t.lost_focus() && ui.input(|i| i.key_pressed(egui::Key::Enter)) {
                go = true;
            }
            ui.add_space(10.0);
            ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                if ui.add(Button::new("Cancel").min_size(egui::vec2(84.0, ROW))).clicked() {
                    cancel = true;
                }
                if ui.add_enabled(ok, primary("Export").min_size(egui::vec2(84.0, ROW))).clicked() {
                    go = true;
                }
            });
        });
        if cancel {
            self.web = None;
        } else if go {
            w.asking = false;
            w.start = true;
        }
    }

    fn poll_web(&mut self) {
        let Some(w) = &mut self.web else { return };
        if w.start {
            w.start = false;
            let code = w.code.clone();
            // the export reads the saved file: save pending edits first (this
            // also gives an old project its own folder)
            if self.unsaved && !self.write_project() {
                self.web = None;
                return;
            }
            let Some(toml) = self.s.toml_path.clone() else { return };
            let args: Vec<String> = ["export", "web"].map(String::from).into_iter()
                .chain([toml.display().to_string(), "--code".into(), code]).collect();
            let ctx = self.ctx.clone();
            self.log.text += "\nExport to web\n";
            match crate::proc::Proc::spawn(&self.cli, &args, move || ctx.request_repaint()) {
                Ok(p) => {
                    if let Some(w) = &mut self.web {
                        w.proc = Some(p);
                        w.since = std::time::Instant::now();
                    }
                }
                Err(e) => {
                    self.web = None;
                    self.warn("Export failed", e.to_string());
                }
            }
            return;
        }
        let Some(p) = &mut w.proc else { return };
        w.text += &p.output();
        let complete = &w.text[..w.text.rfind('\n').map_or(0, |i| i + 1)];
        w.progress = complete.lines().rev().find_map(|l| {
            let (step, pct) = l.trim().rsplit_once(' ')?;
            Some((step.to_string(), pct.strip_suffix('%')?.parse::<f32>().ok()? / 100.0))
        });
        let Some(code) = p.finished() else {
            self.ctx.request_repaint_after(std::time::Duration::from_millis(200));
            return;
        };
        std::thread::sleep(std::time::Duration::from_millis(50));
        w.text += &p.output();
        let text = std::mem::take(&mut w.text);
        self.web = None;
        self.log.text += &text;
        // keep the result, not the progress lines
        let lines: Vec<&str> = text.lines().filter(|l| !l.trim_end().ends_with('%')).map(|l| l.trim_start_matches("  [WARNING] ")).collect();
        if code == 0 {
            let site = lines.iter().find_map(|l| l.strip_prefix("Done:")).map(|d| self.near_toml(std::path::Path::new(d.trim())));
            self.finish_at("Exported the website", true, site);
        } else {
            self.finish_note("Web export failed, see Log (Ctrl+L)", false);
        }
        if code == 0 {
            // a short summary of fixed shape: names, not long absolute paths
            // (they made the box very wide and wrapped at odd places)
            let field = |key: &str| lines.iter().find_map(|l| l.strip_prefix(key)).map(|s| s.trim().to_string());
            let name = |p: String| std::path::Path::new(&p).file_name().map_or(p.clone(), |n| n.to_string_lossy().into_owned());
            let mut t = String::from("The website and its login PDF are in the project's Web folder.\n");
            if let Some(d) = field("Done:") {
                t += &format!("\nWebsite: {}", name(d));
            }
            if let Some(s) = field("Size:") {
                t += &format!(" ({s})");
            }
            match field("Login PDF:") {
                Some(p) => t += &format!("\nLogin PDF: {}\n", name(p)),
                None => t += "\n",
            }
            t += "\nUpload the whole website folder, including its hidden .htaccess and .htpasswd files.";
            // anything else the export said (e.g. the PDF could not be written)
            for l in lines.iter().filter(|l| !l.starts_with("Done:") && !l.starts_with("Size:") && !l.starts_with("Login PDF:") && !l.contains(".htaccess") && !l.trim().is_empty()) {
                t += &format!("\n\n{l}");
            }
            self.warn("Web export done", t);
        } else {
            self.warn("Export failed", lines.join("\n").replace("Error: ", ""));
        }
    }
}
