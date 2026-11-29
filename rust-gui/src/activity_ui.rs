//! The status bar's one activity indicator and the Activity panel it opens
//! (see `activity`). Same words whatever started the work.

use crate::activity::{took, RenderRun};
use crate::app::{Act, App, JobKind};
use crate::style::{ACCENT, RED, ROW};
use eframe::egui::{self, Align, Align2, Button, Layout, ProgressBar, RichText, ScrollArea, Ui, Window};
use std::time::Instant;

enum Stop {
    Preview,
    Job,
    Panoramas,
    Web,
}

/// Something running now.
struct Now {
    title: String,
    detail: String,
    /// None: no measure yet (a spinner)
    progress: Option<f32>,
    stop: Option<Stop>,
    run: Option<RenderRun>,
}

/// A long, thin bar (the bar alone tells how far: no percentage).
fn bar(ui: &mut Ui, f: f32, width: f32) {
    ui.add(ProgressBar::new(f).desired_width(width).desired_height(6.0).corner_radius(3.0));
}

fn ago(at: Instant) -> String {
    let s = at.elapsed().as_secs();
    match s {
        0..=59 => "just now".into(),
        60..=3599 => format!("{} min ago", s / 60),
        _ => format!("{} h ago", s / 3600),
    }
}

impl App {
    fn activity_now(&self) -> Vec<Now> {
        let mut v = vec![];
        if let Some(l) = &self.loader {
            v.push(Now { title: "Preview".into(), detail: l.label.clone(), progress: Some(l.progress), stop: Some(Stop::Preview), run: None });
        }
        if let Some((step, f)) = self.pano.import_progress() {
            v.push(Now { title: "Panoramas".into(), detail: format!("Converting the .e57 photos: {step}"), progress: Some(f), stop: Some(Stop::Panoramas), run: None });
        }
        if let Some(j) = &self.job {
            match (&j.kind, &j.run) {
                (JobKind::Export(k), _) => v.push(Now { title: format!("Export {}", k.label()), detail: String::new(), progress: None, stop: Some(Stop::Job), run: None }),
                (_, Some(run)) => {
                    let running = run.running();
                    let detail = match running.len() {
                        0 => "Reading the point cloud".to_string(),
                        1 => running[0].clone(),
                        n => format!("{n} elements in one pass"),
                    };
                    let n = run.names.len();
                    let at = (run.n_done() + 1).min(n);
                    v.push(Now {
                        title: format!("Rendering {at} of {n}"),
                        detail,
                        progress: Some(run.fraction(j.progress)),
                        stop: Some(Stop::Job),
                        run: Some(run.clone()),
                    });
                }
                _ => {}
            }
        }
        if let Some(w) = self.web.as_ref().filter(|w| w.proc.is_some()) {
            let (step, f) = w.progress.clone().map_or((String::new(), None), |(s, f)| (s, Some(f)));
            v.push(Now { title: "Web export".into(), detail: step, progress: f, stop: Some(Stop::Web), run: None });
        }
        v
    }

    fn activity_waiting(&self) -> Vec<String> {
        let mut v = vec![];
        if self.pano.waiting_import() {
            v.push("Panoramas: convert the .e57 photos (after the preview)".to_string());
        }
        if self.pano.import_held() {
            v.push("Panoramas: cancelled (Process > Convert Panoramas Again)".to_string());
        }
        if let Some(only) = &self.pending_generate {
            let what = if only.is_empty() { "all elements".to_string() } else { only.join(", ") };
            v.push(format!("Rendering {what} (after the preview and panoramas)"));
        }
        let queued: Vec<&String> = self.s.dirty.iter().filter(|n| !self.s.inflight.contains(*n)).collect();
        if !queued.is_empty() && self.pending_generate.is_none() {
            let names: Vec<&str> = queued.iter().map(|s| s.as_str()).collect();
            v.push(format!("Rendering {} changed element{}: {}", names.len(), if names.len() == 1 { "" } else { "s" }, names.join(", ")));
        }
        if let Some(k) = self.pending_export {
            v.push(format!("Export {} (after rendering)", k.label()));
        }
        v
    }

    /// The indicator's words: (text, progress: None = no bar, Some(None) =
    /// spinner, failed). None when there is nothing to tell.
    pub fn activity_text(&self) -> Option<(String, Option<Option<f32>>, bool)> {
        let now = self.activity_now();
        let waiting = self.activity_waiting();
        let paused = if self.paused { "Paused: " } else { "" };
        Some(if let Some(n) = now.first() {
            let more = if now.len() > 1 { format!(" (+{} more)", now.len() - 1) } else { String::new() };
            (format!("{paused}{}{more}", n.title), Some(n.progress), false)
        } else if !waiting.is_empty() {
            (format!("{paused}{} waiting", if waiting.len() == 1 { "1 task".to_string() } else { format!("{} tasks", waiting.len()) }), None, false)
        } else if let Some(d) = self.finished.front() {
            // the last task's result stays until the next one
            (d.text.clone(), None, !d.ok)
        } else {
            return None;
        })
    }

    /// The status bar's indicator: one line for all background work. A
    /// click opens the Activity panel.
    pub fn activity_indicator(&mut self, ui: &mut Ui) {
        let now = self.activity_now();
        let Some((text, progress, red)) = self.activity_text() else { return };
        let r = ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
            // right to left: the bar sits at the far right, its words before it
            match progress {
                Some(Some(f)) => bar(ui, f, 240.0),
                Some(None) => {
                    ui.spinner();
                }
                None => {}
            }
            let label = if red { RichText::new(&text).color(RED) } else if progress.is_none() { RichText::new(&text).weak() } else { RichText::new(&text) };
            ui.add(Button::new(label).frame(false)).on_hover_text("Background work: click for details").clicked()
        });
        if r.inner {
            self.show_activity = !self.show_activity;
        }
        if !now.is_empty() {
            ui.ctx().request_repaint_after(std::time::Duration::from_millis(250));
        }
    }

    /// The Activity panel: now, waiting, finished.
    pub fn activity_window(&mut self, ctx: &egui::Context) {
        if !self.show_activity {
            return;
        }
        self.unseen_failure = false;
        let now = self.activity_now();
        let waiting = self.activity_waiting();
        let mut open = true;
        let mut stop = None;
        let mut pause = false;
        Window::new("Activity")
            .open(&mut open)
            .anchor(Align2::RIGHT_BOTTOM, [-10.0, -44.0])
            .collapsible(false)
            .resizable(false)
            .default_width(420.0)
            .show(ctx, |ui| {
                ui.set_width(420.0);
                ui.horizontal(|ui| {
                    ui.strong("Now");
                    ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                        let t = if self.paused { "Resume" } else { "Pause" };
                        if ui.button(t).on_hover_text("Pause or resume all background work").clicked() {
                            pause = true;
                        }
                    });
                });
                if now.is_empty() {
                    ui.weak("Nothing is running.");
                }
                for (i, n) in now.iter().enumerate() {
                    ui.add_space(4.0);
                    ui.horizontal(|ui| {
                        ui.label(RichText::new(&n.title).strong());
                        ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                            if n.stop.is_some() && ui.add(Button::new("Cancel").min_size(egui::vec2(0.0, ROW - 6.0))).clicked() {
                                stop = Some(i);
                            }
                        });
                    });
                    if !n.detail.is_empty() {
                        ui.add(egui::Label::new(RichText::new(&n.detail).weak()).truncate());
                    }
                    match n.progress {
                        Some(f) => bar(ui, f, ui.available_width()),
                        None => {
                            ui.spinner();
                        }
                    }
                    if let Some(run) = &n.run {
                        elements(ui, run);
                    }
                }
                ui.add_space(8.0);
                ui.separator();
                ui.strong("Waiting");
                if waiting.is_empty() {
                    ui.weak("Nothing is waiting.");
                }
                for w in &waiting {
                    ui.label(w);
                }
                ui.add_space(8.0);
                ui.separator();
                ui.strong("Finished");
                if self.finished.is_empty() {
                    ui.weak("Nothing yet.");
                }
                for d in &self.finished {
                    ui.horizontal(|ui| {
                        let t = RichText::new(&d.text);
                        ui.label(if d.ok { t } else { t.color(RED) });
                        ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                            let when = if d.took.as_secs() > 0 { format!("{}, {}", took(d.took), ago(d.at)) } else { ago(d.at) };
                            ui.weak(when);
                        });
                    });
                }
            });
        if !open {
            self.show_activity = false;
        }
        if pause {
            self.set_paused(!self.paused);
        }
        match stop.and_then(|i| now.into_iter().nth(i)).and_then(|n| n.stop) {
            Some(Stop::Preview) => self.ask("Cancel", "Cancel loading the preview?", vec![("Yes", Some(Act::CancelLoad)), ("No", None)]),
            Some(Stop::Job) => self.ask_cancel_job(),
            Some(Stop::Panoramas) | Some(Stop::Web) => {
                self.ask("Cancel", "Cancel the running task?", vec![("Yes", Some(Act::CancelRunning)), ("No", None)])
            }
            None => {}
        }
    }
}

/// Every element of a render run and where it stands.
fn elements(ui: &mut Ui, run: &RenderRun) {
    egui::CollapsingHeader::new(format!("Elements ({} of {} done)", run.n_done(), run.names.len()))
        .id_salt("activity-elements")
        .default_open(run.names.len() <= 8)
        .show(ui, |ui| {
            ScrollArea::vertical().max_height(200.0).show(ui, |ui| {
                egui::Grid::new("activity-grid").num_columns(2).spacing([16.0, 2.0]).show(ui, |ui| {
                    for n in &run.names {
                        ui.label(n);
                        let s = run.state(n);
                        let t = RichText::new(s);
                        ui.label(match s {
                            "now" => t.color(ACCENT).strong(),
                            "failed" => t.color(RED),
                            "done" => t,
                            _ => t.weak(),
                        });
                        ui.end_row();
                    }
                });
            });
        });
}
