//! The Panorama View inside the window: keeping it in step with the
//! project, the left tools panel, and File > Export > Web.

use std::path::PathBuf;
use std::sync::mpsc::{channel, Receiver};

use crate::app::App;
use crate::pano::PanoEv;
use crate::style::{primary, ROW};
use eframe::egui::{self, Align, Button, Layout, Modal, Ui};

/// Export > Web: asking for the project code, then the folder, then running.
pub struct WebExport {
    pub code: String,
    pub asking: bool,
    pick: Option<Receiver<Option<PathBuf>>>,
    proc: Option<crate::proc::Proc>,
    text: String,
}

impl App {
    fn origin(&self) -> [Option<f64>; 3] {
        let p = &self.s.state.project;
        [p.origin_e, p.origin_n, p.origin_elevation]
    }

    /// Every frame, before drawing.
    pub fn pano_frame(&mut self, gl: Option<&std::sync::Arc<eframe::glow::Context>>) {
        let ctx = self.ctx.clone();
        let (origin, north) = (self.origin(), self.s.state.project.north_deg);
        let src = self.s.panorama_path();
        // an .e57 still to import waits until the tab is shown
        self.pano.set_source(src, origin, north, &self.cli, &ctx, self.pano_tab);
        self.pano.trackpad = self.extras.as_ref().and_then(|x| x.trackpad());
        let evs = self.pano.poll(gl, &ctx, origin, north);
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
                 coordinate system, so the dots on the Plan View and the measurements would not match the drawings.",
                st.len()
            ));
        }
    }

    fn pano_events(&mut self, evs: Vec<PanoEv>) {
        for e in evs {
            match e {
                PanoEv::Warn(t, x) => self.warn(&t, x),
                PanoEv::Status(t) => self.say(t, 5),
                PanoEv::Chosen(p) => {
                    let stored = self.s.store_cloud_path(&p);
                    if stored != self.s.state.project.panoramas {
                        self.s.state.project.panoramas = stored;
                        self.mark_dirty();
                    }
                    self.pano_tab = true;
                }
            }
        }
    }

    /// Test hook: `C2S_SELFTEST_PANO=<file.png>` shows the Panorama View
    /// (`C2S_SELFTEST_PANO_LOOK=yaw,pitch,fov,station` in degrees), saves the
    /// window once the station is drawn, and quits.
    fn pano_selftest(&mut self) {
        let Some(out) = std::env::var_os("C2S_SELFTEST_PANO") else { return };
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
        if std::env::var_os("C2S_SELFTEST_VERBOSE").is_some() {
            eprintln!("selftest: stage {} opened {} current {:?} wanted {:?} error {:?} import {}", STAGE.load(SeqCst), self.pano.opened.is_some(), self.pano.current, self.pano.wanted, self.pano.error, self.pano.importing());
        }
        let n = if ready && STAGE.load(SeqCst) >= 1 { STAGE.fetch_add(1, SeqCst) } else { 0 };
        if n == 5 {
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
    pub fn pano_panel(&mut self, ui: &mut Ui) {
        let e57s: Vec<(String, PathBuf)> = self.s.state.clouds.iter().map(|c| (c.name.clone(), self.s.resolve_cloud(&c.path)))
            .filter(|(_, p)| c2s::pano::source::is_e57(p) && p.exists()).collect();
        // not while importing: the export would start a second import into the same folder
        let can_export = self.web.is_none() && self.pano.opened.is_some() && !self.pano.importing();
        let (evs, export) = crate::style::card(ui).show(ui, |ui| {
            ui.set_width(ui.available_width());
            ui.set_min_height(ui.available_height());
            self.pano.panel(ui, &e57s, can_export)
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
        if self.s.state.project.panoramas.is_empty() {
            return self.warn("No panoramas", "Open the panoramas in the Panorama View first.");
        }
        if self.pano.importing() {
            return self.warn("Import still running", "Wait until the panorama import has finished.");
        }
        if self.s.toml_path.is_none() {
            return self.warn("Save the project first", "The web export is made from the saved project file.");
        }
        let code = self.s.state.project.project_code.chars().filter(|c| c.is_ascii_alphanumeric() || *c == '-' || *c == '_').collect();
        self.web = Some(WebExport { code, asking: true, pick: None, proc: None, text: String::new() });
    }

    /// The project-code question.
    pub fn web_dialog(&mut self, ctx: &egui::Context) {
        let Some(w) = &mut self.web else { return };
        if !w.asking {
            return;
        }
        let mut go = false;
        let mut cancel = false;
        let r = Modal::new(egui::Id::unique("web-export")).show(ctx, |ui| {
            ui.set_max_width(520.0);
            ui.heading("Export to web");
            ui.add_space(6.0);
            ui.label("Project code (letters, digits, - and _). The export folder is named YYYY-MM-DD_<code>, which is also its folder name on the server.");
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
                if ui.add_enabled(ok, primary("Choose folder ...").min_size(egui::vec2(84.0, ROW))).clicked() {
                    go = true;
                }
            });
        });
        if r.should_close() {
            cancel = true;
        }
        if cancel {
            self.web = None;
        } else if go {
            w.asking = false;
            let (tx, rx) = channel();
            let (ctx2, dir) = (ctx.clone(), self.s.toml_path.as_ref().and_then(|t| t.parent()).map(|b| b.to_path_buf()).unwrap_or_default());
            std::thread::spawn(move || {
                let _ = tx.send(rfd::FileDialog::new().set_title("Folder for the web export").set_directory(dir).pick_folder());
                ctx2.request_repaint();
            });
            w.pick = Some(rx);
        }
    }

    fn poll_web(&mut self) {
        let Some(w) = &mut self.web else { return };
        if let Some(rx) = &w.pick {
            match rx.try_recv() {
                Ok(Some(folder)) => {
                    w.pick = None;
                    let code = w.code.clone();
                    // the export reads the saved file: save pending edits first
                    if self.unsaved && !self.write_project() {
                        self.web = None;
                        return;
                    }
                    let Some(toml) = self.s.toml_path.clone() else { return };
                    let args: Vec<String> = ["export", "web"].map(String::from).into_iter()
                        .chain([toml.display().to_string(), "--code".into(), code, "-o".into(), folder.display().to_string()]).collect();
                    let ctx = self.ctx.clone();
                    self.log.text += &format!("\nExport to web: {}\n", folder.display());
                    match crate::proc::Proc::spawn(&self.cli, &args, move || ctx.request_repaint()) {
                        Ok(p) => {
                            if let Some(w) = &mut self.web {
                                w.proc = Some(p);
                            }
                            self.say("Exporting to web ...", 3600);
                        }
                        Err(e) => {
                            self.web = None;
                            self.warn("Export failed", e.to_string());
                        }
                    }
                }
                Ok(None) | Err(std::sync::mpsc::TryRecvError::Disconnected) => self.web = None,
                Err(_) => {}
            }
            return;
        }
        let Some(p) = &mut w.proc else { return };
        w.text += &p.output();
        let Some(code) = p.finished() else {
            self.ctx.request_repaint_after(std::time::Duration::from_millis(200));
            return;
        };
        std::thread::sleep(std::time::Duration::from_millis(50));
        w.text += &p.output();
        let text = std::mem::take(&mut w.text);
        self.web = None;
        self.status = None;
        self.log.text += &text;
        // keep the result, not the progress lines
        let lines: Vec<&str> = text.lines().filter(|l| !l.trim_end().ends_with('%')).map(|l| l.trim_start_matches("  [WARNING] ")).collect();
        if code == 0 {
            self.warn("Export complete", lines.join("\n"));
        } else {
            self.warn("Export failed", lines.join("\n").replace("Error: ", ""));
        }
    }
}
