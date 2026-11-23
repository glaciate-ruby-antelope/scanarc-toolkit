//! Drawing the window: menus, side panels, canvases, dialogs.

use crate::app::{Act, App, Export};
use crate::canvas::{Draw, Key, Scene, View};
use crate::config::Appearance;
use c2s::state::{self, Kind};
use eframe::egui::{
    self, Align, Button, Color32, ComboBox, DragValue, Frame, Id, Key as K, KeyboardShortcut, Layout, MenuBar, Modal, Modifiers, Panel, ProgressBar,
    RichText, ScrollArea, Sense, TextEdit, Theme, Ui, Window,
};

const CTRL: Modifiers = Modifiers::COMMAND;
const CTRL_SHIFT: Modifiers = Modifiers::COMMAND.plus(Modifiers::SHIFT);
const RED: Color32 = Color32::from_rgb(211, 47, 47);

impl eframe::App for App {
    fn ui(&mut self, ui: &mut Ui, _frame: &mut eframe::Frame) {
        let ctx = ui.ctx().clone();
        let theme = if self.dark() { Theme::Dark } else { Theme::Light };
        if ctx.theme() != theme {
            ctx.set_theme(theme);
        }
        self.tick();
        if ctx.input(|i| i.viewport().close_requested()) {
            self.close_requested();
        }
        if let Some(r) = ctx.input(|i| i.viewport().inner_rect) {
            if r.width() > 300.0 && r.height() > 200.0 {
                self.cfg.window = [r.width(), r.height()];
            }
        }
        let dropped: Vec<_> = ctx.input(|i| i.raw.dropped_files.iter().filter_map(crate::ui::dropped_path).collect());
        if !dropped.is_empty() && !self.dialog_open() {
            self.dropped(dropped);
        }
        // a question must be answered before anything else
        let locked = self.dialog_open();
        if !locked {
            self.shortcuts(&ctx);
        }
        Panel::top("menu").show(ui, |ui| {
            ui.add_enabled_ui(!locked, |ui| self.menus(ui));
        });
        Panel::bottom("status").show(ui, |ui| self.status_bar(ui));
        let side = Panel::left("side").resizable(true).default_size(self.cfg.side_width).min_size(320.0).show(ui, |ui| {
            ui.add_enabled_ui(!locked, |ui| self.side_panel(ui));
        });
        self.cfg.side_width = side.response.rect.width();
        egui::CentralPanel::default().frame(Frame::NONE).show(ui, |ui| self.canvases(ui, locked));
        self.windows(&ctx);
        self.modal(&ctx);
    }

    fn clear_color(&self, v: &egui::Visuals) -> [f32; 4] {
        v.panel_fill.to_normalized_gamma_f32()
    }

    fn persist_egui_memory(&self) -> bool {
        false
    }

    fn raw_input_hook(&mut self, _ctx: &egui::Context, raw: &mut egui::RawInput) {
        while let Some(e) = self.extras.as_ref().and_then(|x| x.rx.try_recv().ok()) {
            match e {
                crate::wayland::Ev::Pinch(f) => raw.events.push(egui::Event::Zoom(f)),
                crate::wayland::Ev::Dropped(files) => {
                    if !self.dialog_open() {
                        self.dropped(files);
                    }
                }
            }
        }
    }

    fn on_exit(&mut self, _gl: Option<&eframe::glow::Context>) {
        if let Some(x) = &mut self.extras {
            x.stop();
        }
        self.cfg.save();
    }
}

fn dropped_path(f: &egui::DroppedFileHandle) -> Option<std::path::PathBuf> {
    let p = f.path();
    (!p.as_os_str().is_empty()).then(|| p.to_path_buf())
}

fn combo(ui: &mut Ui, id: &str, value: &mut String, options: &[&str]) -> bool {
    let before = value.clone();
    ComboBox::from_id_salt(id).selected_text(value.as_str()).width(ui.available_width().min(180.0)).show_ui(ui, |ui| {
        for o in options {
            ui.selectable_value(value, o.to_string(), *o);
        }
    });
    *value != before
}

fn number<'a>(v: &'a mut f64, suffix: &'a str, decimals: usize, range: std::ops::RangeInclusive<f64>) -> DragValue<'a> {
    DragValue::new(v).speed(0.02).suffix(suffix).fixed_decimals(decimals).range(range)
}

/// A value with a default: shown grey until set, ✕ goes back to the default.
fn optional(ui: &mut Ui, v: &mut Option<f64>, default: f64, suffix: &str, decimals: usize, range: std::ops::RangeInclusive<f64>, tip: &str) {
    ui.horizontal(|ui| {
        let mut x = v.unwrap_or(default);
        let blank = v.is_none();
        if blank {
            let weak = ui.visuals().weak_text_color();
            ui.visuals_mut().override_text_color = Some(weak);
        }
        let speed = if decimals == 0 { 0.1 } else { 0.02 };
        let r = ui.add(DragValue::new(&mut x).speed(speed).suffix(suffix).fixed_decimals(decimals).range(range)).on_hover_text(tip);
        if r.changed() {
            *v = Some(x);
        }
        if !blank && ui.small_button("✕").on_hover_text("Use the default").clicked() {
            *v = None;
        }
    });
}

impl App {
    fn shortcuts(&mut self, ctx: &egui::Context) {
        let hit = |m: Modifiers, k: K| ctx.input_mut(|i| i.consume_shortcut(&KeyboardShortcut::new(m, k)));
        // the longer combination first: Ctrl+S would also match Ctrl+Shift+S
        if hit(CTRL_SHIFT, K::S) {
            self.act(Act::SaveAs);
        }
        if hit(CTRL_SHIFT, K::O) {
            self.act(Act::AddClouds);
        }
        if hit(CTRL_SHIFT, K::R) {
            self.process_selected();
        }
        if hit(CTRL, K::N) {
            self.act(Act::New);
        }
        if hit(CTRL, K::O) {
            self.act(Act::Open);
        }
        if hit(CTRL, K::S) {
            self.act(Act::Save(None));
        }
        if hit(CTRL, K::W) {
            self.act(Act::Close);
        }
        if hit(CTRL, K::Q) {
            self.act(Act::Quit);
        }
        if hit(CTRL, K::R) {
            self.act(Act::Generate(vec![]));
        }
        if hit(CTRL, K::E) {
            self.act(Act::Export(Export::Macro));
        }
        if hit(CTRL, K::L) {
            self.show_log = !self.show_log;
        }
        if hit(CTRL, K::I) {
            self.open_settings();
        }
        // inside a text field these keys belong to the text
        if !ctx.text_edit_focused() {
            if hit(CTRL_SHIFT, K::Z) {
                self.redo();
            }
            if hit(CTRL, K::Z) {
                self.undo();
            }
            if hit(Modifiers::NONE, K::Delete) {
                self.ask_delete();
            }
            if hit(Modifiers::NONE, K::Escape) {
                self.top.cancel_draw();
                self.side.cancel_draw();
            }
        }
    }

    fn selected_id(&self) -> Option<(String, String)> {
        let (kind, i) = match self.primary()? {
            Key::Item(k, i) => (k, i),
            Key::Region(p, _) => (Kind::Plan, p),
        };
        Some((self.s.id_of(kind, i), self.s.state.items(kind)[i].name.clone()))
    }

    fn process_selected(&mut self) {
        if let Some((id, _)) = self.selected_id().filter(|s| !s.0.is_empty()) {
            self.act(Act::Generate(vec![id]));
        }
    }

    fn menus(&mut self, ui: &mut Ui) {
        MenuBar::new().ui(ui, |ui| {
            let item = |ui: &mut Ui, on: bool, text: &str, key: &str| ui.add_enabled(on, Button::new(text).shortcut_text(key)).clicked();
            let fg = self.busy_foreground();
            let clouds = !self.s.state.clouds.is_empty();
            ui.menu_button("File", |ui| {
                ui.set_min_width(220.0);
                for (text, key, act) in [
                    ("New project…", "Ctrl+N", Act::New), ("Open project…", "Ctrl+O", Act::Open), ("Save", "Ctrl+S", Act::Save(None)),
                    ("Save As…", "Ctrl+Shift+S", Act::SaveAs), ("Close Project", "Ctrl+W", Act::Close),
                ] {
                    if item(ui, true, text, key) {
                        self.act(act);
                    }
                }
                ui.separator();
                if item(ui, true, "Add Cloud…", "Ctrl+Shift+O") {
                    self.act(Act::AddClouds);
                }
                ui.separator();
                if item(ui, true, "Project settings…", "Ctrl+I") {
                    self.open_settings();
                }
                ui.separator();
                ui.menu_button("Export", |ui| {
                    ui.set_min_width(220.0);
                    for (text, key, k, tip) in [
                        ("Export DXF…", "", Export::Dxf, "Save the drawings as a DXF file for other CAD programs."),
                        ("Export IFC…", "", Export::Ifc, "Save the drawings as an IFC file for BIM programs."),
                        ("Export FreeCAD Macro", "Ctrl+E", Export::Macro, "Write the FreeCAD macro. Re-running it updates an open document in place."),
                        ("Export Images…", "", Export::Images, "Copy the rendered images, unchanged, into a folder."),
                    ] {
                        if ui.add_enabled(!fg, Button::new(text).shortcut_text(key)).on_hover_text(tip).clicked() {
                            self.act(Act::Export(k));
                        }
                    }
                });
                ui.separator();
                if item(ui, true, "Quit", "Ctrl+Q") {
                    self.act(Act::Quit);
                }
            });
            ui.menu_button("Edit", |ui| {
                ui.set_min_width(180.0);
                if item(ui, self.can_undo(), "Undo", "Ctrl+Z") {
                    self.undo();
                }
                if item(ui, self.can_redo(), "Redo", "Ctrl+Shift+Z") {
                    self.redo();
                }
            });
            ui.menu_button("Process", |ui| {
                ui.set_min_width(240.0);
                if item(ui, !fg, "Process all", "Ctrl+R") {
                    self.act(Act::Generate(vec![]));
                }
                let sel = self.selected_id();
                let text = sel.as_ref().map(|s| format!("Process {}", s.1)).unwrap_or_else(|| "Process selected".into());
                if item(ui, !fg && sel.is_some(), &text, "Ctrl+Shift+R") {
                    self.process_selected();
                }
                ui.separator();
                if ui.add_enabled(!fg && clouds, Button::new("Regenerate Preview"))
                    .on_hover_text("Re-read the point clouds and rebuild both previews.").clicked()
                {
                    self.act(Act::Regenerate);
                }
                let text = if self.top.align.is_some() { "Cancel Alignment" } else { "Align to Building Axes…" };
                if ui.add_enabled(!fg && clouds, Button::new(text))
                    .on_hover_text("Rotate the project so the building lines up with the axes.\nThe north arrow follows automatically.").clicked()
                {
                    self.toggle_align();
                }
            });
            ui.menu_button("Window", |ui| {
                ui.set_min_width(200.0);
                if item(ui, true, "Show Log", "Ctrl+L") {
                    self.show_log = true;
                }
                if item(ui, true, "Project Information", "") {
                    self.show_info = true;
                }
                ui.menu_button("Appearance", |ui| {
                    for (a, _, label) in Appearance::ALL {
                        if ui.radio(self.cfg.appearance == a, label).clicked() {
                            self.cfg.appearance = a;
                            self.cfg.save();
                        }
                    }
                });
                ui.separator();
                if item(ui, true, "About cloud2section", "") {
                    self.show_about = true;
                }
            });
        });
    }

    fn status_bar(&mut self, ui: &mut Ui) {
        ui.horizontal(|ui| {
            ui.set_min_height(24.0);
            let text = self.status.as_ref().map(|s| s.0.clone()).unwrap_or_default();
            ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                if let Some(a) = self.top.align {
                    if ui.button("Align").clicked() {
                        self.commit_align(a, false);
                    }
                    if ui.button("Reset").on_hover_text("Back to north-up.").clicked() {
                        self.commit_align(0.0, true);
                    }
                    let mut v = a;
                    let r = ui.add(DragValue::new(&mut v).speed(0.1).fixed_decimals(1).suffix(" °").range(-360.0..=360.0))
                        .on_hover_text("Alignment angle. Drag the handle or type an exact value.");
                    if r.changed() && self.top.align.is_some() {
                        self.align_to(v);
                    }
                } else if let Some(l) = &self.loader {
                    let p = l.progress;
                    if ui.button("Cancel").clicked() {
                        self.ask("Cancel", "Cancel the current load?", vec![("Yes", Some(Act::CancelLoad)), ("No", None)]);
                    }
                    ui.add(ProgressBar::new(p).desired_width(140.0).show_percentage());
                } else if let Some(j) = &self.job {
                    let p = j.progress;
                    if ui.button("Cancel").clicked() {
                        self.ask_cancel_job();
                    }
                    match p {
                        Some(p) => ui.add(ProgressBar::new(p).desired_width(140.0).show_percentage()),
                        None => ui.spinner(),
                    };
                }
                ui.with_layout(Layout::left_to_right(Align::Center), |ui| ui.add(egui::Label::new(text).truncate()));
            });
        });
    }

    // ── side panel ──────────────────────────────────────────────────────

    fn side_panel(&mut self, ui: &mut Ui) {
        Panel::top("clouds").resizable(true).default_size(170.0).min_size(110.0).show(ui, |ui| self.clouds_panel(ui));
        Panel::bottom("params").resizable(true).default_size(330.0).min_size(120.0).show(ui, |ui| {
            ui.strong("Parameters");
            ScrollArea::vertical().auto_shrink(false).show(ui, |ui| self.params(ui));
        });
        egui::CentralPanel::default().frame(Frame::NONE.inner_margin(6)).show(ui, |ui| self.sections_panel(ui));
    }

    fn clouds_panel(&mut self, ui: &mut Ui) {
        ui.strong("Clouds");
        Panel::bottom("add cloud").show_separator_line(false).show(ui, |ui| {
            if ui.button("Add point cloud").clicked() {
                self.act(Act::AddClouds);
            }
        });
        ScrollArea::vertical().auto_shrink(false).show(ui, |ui| {
            for i in 0..self.s.state.clouds.len() {
                let path = self.s.resolve_cloud(&self.s.state.clouds[i].path);
                let name = self.s.state.clouds[i].name.clone();
                let missing = !path.exists();
                let count = if missing { "missing".into() } else { self.counts.label(&path) };
                let on = self.cloud_sel.contains(&i);
                let r = ui.horizontal(|ui| {
                    ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                        ui.label(RichText::new(count).color(if missing { RED } else { ui.visuals().weak_text_color() }));
                        ui.with_layout(Layout::left_to_right(Align::Center), |ui| {
                            let mut t = RichText::new(name);
                            if missing {
                                t = t.color(RED);
                            }
                            ui.with_layout(Layout::top_down_justified(Align::LEFT), |ui| ui.add(Button::selectable(on, t).truncate())).inner
                        }).inner
                    }).inner
                }).inner;
                if r.clicked() {
                    let (ctrl, shift) = ui.input(|i| (i.modifiers.command, i.modifiers.shift));
                    if shift {
                        let from = self.cloud_sel.first().copied().unwrap_or(i);
                        self.cloud_sel = (from.min(i)..=from.max(i)).collect();
                    } else if ctrl {
                        if !self.cloud_sel.remove(&i) {
                            self.cloud_sel.insert(i);
                        }
                    } else {
                        self.cloud_sel = [i].into();
                    }
                }
                if r.secondary_clicked() && !on {
                    self.cloud_sel = [i].into();
                }
                r.context_menu(|ui| {
                    if ui.button("Re-link…").clicked() {
                        let v = self.cloud_sel.iter().copied().collect();
                        self.act(Act::Relink(v));
                    }
                    ui.separator();
                    if ui.button("Remove").clicked() {
                        self.ask_remove_clouds();
                    }
                });
                if missing {
                    r.on_hover_text(format!("File not found:\n{}", path.display()));
                }
            }
        });
    }

    fn sections_panel(&mut self, ui: &mut Ui) {
        ui.strong("Sections");
        Panel::bottom("add element").show_separator_line(false).show(ui, |ui| {
            ui.horizontal(|ui| {
                if self.tab == View::Side {
                    if ui.button("Add plan").clicked() {
                        self.start_draw(Draw::Plan);
                    }
                    let r = ui.add_enabled(self.selected_plan().is_some(), Button::new("Add region"));
                    if r.on_hover_text("Draw an area of the plan with its own heights, e.g. a split-level wing.").clicked() {
                        self.start_draw(Draw::Region);
                    }
                } else {
                    if ui.button("Add facade").clicked() {
                        self.start_draw(Draw::Facade);
                    }
                    if ui.button("Add section").clicked() {
                        self.start_draw(Draw::Section);
                    }
                    if self.selected_plan().is_some() && ui.button("Add region").clicked() {
                        self.start_draw(Draw::Region);
                    }
                }
            });
        });
        ScrollArea::vertical().auto_shrink(false).show(ui, |ui| {
            let mut order: Vec<Key> = Vec::new();
            for (kind, title) in [(Kind::Plan, "Plans"), (Kind::Facade, "Facades"), (Kind::Section, "Sections")] {
                let n = self.s.state.items(kind).len();
                egui::CollapsingHeader::new(format!("{title} ({n})")).id_salt(title).default_open(true).show(ui, |ui| {
                    for i in 0..n {
                        order.push(Key::Item(kind, i));
                        self.tree_row(ui, Key::Item(kind, i), &order);
                        if kind == Kind::Plan {
                            for r in 0..self.s.state.plans.get(i).map_or(0, |p| p.regions.len()) {
                                order.push(Key::Region(i, r));
                                ui.indent(("region", i, r), |ui| self.tree_row(ui, Key::Region(i, r), &order));
                            }
                        }
                    }
                });
            }
            if ui.input(|i| i.pointer.any_released()) {
                self.tree_drag = None;
            }
        });
    }

    fn tree_row(&mut self, ui: &mut Ui, key: Key, order: &[Key]) {
        if let Some((k, text)) = &mut self.renaming {
            if *k == key {
                let r = ui.add(TextEdit::singleline(text).desired_width(f32::INFINITY).id(Id::unique("rename")));
                if !r.has_focus() && !r.lost_focus() {
                    r.request_focus();
                }
                if ui.input(|i| i.key_pressed(K::Escape)) {
                    self.renaming = None;
                } else if r.lost_focus() {
                    self.finish_rename();
                }
                return;
            }
        }
        let text = match key {
            Key::Item(kind, i) => {
                let Some(e) = self.s.state.items(kind).get(i) else { return };
                let name = if e.name.is_empty() { format!("{}_{}", kind.key(), i + 1) } else { e.name.clone() };
                let b = e.building.trim();
                if b.is_empty() { name } else { format!("{b} {name}") }
            }
            Key::Region(p, r) => match self.s.state.plans.get(p).and_then(|pl| pl.regions.get(r)) {
                Some(reg) if !reg.name.is_empty() => reg.name.clone(),
                Some(_) => format!("region_{}", r + 1),
                None => return,
            },
        };
        let on = self.sel.contains(&key);
        let r = ui.add(Button::selectable(on, text).truncate().sense(Sense::click_and_drag()).min_size(egui::vec2(ui.available_width(), 0.0)));
        if r.double_clicked() {
            self.start_rename(key);
        } else if r.clicked() {
            let (ctrl, shift) = ui.input(|i| (i.modifiers.command, i.modifiers.shift));
            match (shift, self.sel.first().and_then(|f| order.iter().position(|k| k == f)), order.iter().position(|k| *k == key)) {
                (true, Some(a), Some(b)) => self.sel = order[a.min(b)..=a.max(b)].to_vec(),
                _ if ctrl => match self.sel.iter().position(|k| *k == key) {
                    Some(i) => drop(self.sel.remove(i)),
                    None => self.sel.push(key),
                },
                _ => self.select(key, false),
            }
        }
        if r.secondary_clicked() && !on {
            self.select(key, false);
        }
        // reorder by dragging, within one list (regions can't be dragged)
        if let Key::Item(kind, i) = key {
            if r.drag_started() {
                self.tree_drag = Some((kind, i));
            }
            if let Some((k, from)) = self.tree_drag.filter(|d| d.0 == kind) {
                if let Some(p) = ui.input(|i| i.pointer.latest_pos()).filter(|p| r.rect.y_range().contains(p.y) && r.rect.x_range().contains(p.x)) {
                    let below = p.y > r.rect.center().y;
                    let y = if below { r.rect.bottom() } else { r.rect.top() };
                    ui.painter().hline(r.rect.x_range(), y, ui.visuals().selection.stroke);
                    if ui.input(|i| i.pointer.any_released()) {
                        self.tree_drag = None;
                        self.reorder(k, from, if below { i + 1 } else { i });
                    }
                }
            }
        }
        r.context_menu(|ui| {
            if ui.button("Rename").clicked() {
                self.start_rename(key);
            }
            if ui.button("Remove").clicked() {
                self.ask_delete();
            }
        });
    }

    // ── parameters ──────────────────────────────────────────────────────

    fn params(&mut self, ui: &mut Ui) {
        match self.primary() {
            None => {
                ui.add_space(20.0);
                ui.vertical_centered(|ui| ui.weak("Select a section\nor draw one on the canvas."));
            }
            Some(Key::Region(p, r)) => self.region_params(ui, p, r),
            Some(Key::Item(k, i)) => self.item_params(ui, k, i),
        }
    }

    fn region_params(&mut self, ui: &mut Ui, p: usize, r: usize) {
        let old = self.s.state.plans[p].regions[r].clone();
        let mut reg = old.clone();
        egui::Grid::new(("region", p, r)).num_columns(2).spacing([8.0, 6.0]).show(ui, |ui| {
            ui.label("Name:");
            ui.add(TextEdit::singleline(&mut reg.name).desired_width(f32::INFINITY));
            ui.end_row();
            ui.label("Floor Z:");
            ui.add(number(&mut reg.z_bottom, " m", 2, -999.0..=999.0)).on_hover_text("Bottom height inside this rectangle, replacing the plan's own.");
            ui.end_row();
            ui.label("Ceiling Z:");
            ui.add(number(&mut reg.z_top, " m", 2, -999.0..=999.0)).on_hover_text("Top height inside this rectangle, replacing the plan's own.");
            ui.end_row();
            ui.label("Angle:");
            ui.add(number(&mut reg.angle_deg, " °", 1, -360.0..=360.0).speed(0.2))
                .on_hover_text("Rotation of the rectangle, counter-clockwise. You can also drag its round handle.");
            ui.end_row();
        });
        if reg.angle_deg != old.angle_deg {
            let (c, hw, hh) = crate::geometry::rect_center(old.p1, old.p2, old.angle_deg);
            (reg.p1, reg.p2) = crate::geometry::rect_for_angle(c, hw, hh, reg.angle_deg);
        }
        if reg != old {
            self.edit_region(p, r, |x| *x = reg);
        }
    }

    fn item_params(&mut self, ui: &mut Ui, kind: Kind, i: usize) {
        let old = self.s.state.items(kind)[i].clone();
        let mut e = old.clone();
        let mut building = e.building.clone();
        let conflicts = self.s.name_conflicts(kind, i, &e.name);
        let mut committed = false;
        // the id follows the element, so a field keeps its own focus and undo
        egui::Grid::new(("item", e.uid)).num_columns(2).spacing([8.0, 6.0]).show(ui, |ui| {
            ui.label("Building:");
            ui.add(TextEdit::singleline(&mut building).hint_text("(blank on print page)").desired_width(f32::INFINITY)).on_hover_text(
                "Building name printed in this element's title block; leave empty for none.\nTwo elements may share a name if their buildings differ.",
            );
            ui.end_row();
            ui.label("Name:");
            let r = ui.add(TextEdit::singleline(&mut e.name).desired_width(f32::INFINITY).id(Id::unique(("name", e.uid))));
            committed = r.lost_focus();
            ui.end_row();
            if kind == Kind::Plan {
                ui.label("Floor Z:");
                ui.add(number(&mut e.z_bottom, " m", 2, -999.0..=999.0)).on_hover_text("Bottom height of the plan slice.");
                ui.end_row();
                ui.label("Ceiling Z:");
                ui.add(number(&mut e.z_top, " m", 2, -999.0..=999.0)).on_hover_text("Top height of the plan slice.");
                ui.end_row();
            } else {
                for (label, p) in [("P1:", &mut e.p1), ("P2:", &mut e.p2)] {
                    ui.label(label);
                    ui.horizontal(|ui| {
                        ui.add(number(&mut p[0], "", 2, -99999.0..=99999.0).prefix("X "));
                        ui.add(number(&mut p[1], "", 2, -99999.0..=99999.0).prefix("Y "));
                    });
                    ui.end_row();
                }
            }
            if kind == Kind::Section {
                ui.label("Depth in front:");
                optional(ui, &mut e.w_front, 2.0, " m", 2, -99999.0..=99999.0, "How far to look past the cut, in the direction of the arrow.");
                ui.end_row();
                ui.label("Depth behind:");
                // an old slab_depth acts as the depth behind
                let mut back = e.w_back.or(e.slab_depth);
                optional(ui, &mut back, 0.0, " m", 2, -99999.0..=99999.0, "How much to include behind the cut, against the arrow.");
                if back != e.w_back.or(e.slab_depth) {
                    (e.w_back, e.slab_depth) = (back, None);
                }
                ui.end_row();
            }
            ui.label("Render mode:");
            let mut mode = e.render_mode.clone().unwrap_or_else(|| self.s.state.project.render_mode.clone());
            if combo(ui, "mode", &mut mode, &["xray", "surface"]) {
                e.render_mode = Some(mode);
            }
            ui.end_row();
            if kind == Kind::Section {
                ui.label("Point size cut:");
                let mut c = e.cut_point_size.map(|v| v as f64);
                optional(ui, &mut c, 1.0, " px", 0, 0.0..=9999.0, "Thickness of the bold cut line in pixels; 0 hides it.");
                e.cut_point_size = c.map(|v| v as i64);
                ui.end_row();
            }
            ui.label("Include layout:");
            ui.checkbox(&mut e.include_layout, "").on_hover_text("Give this element its own numbered print page.");
            ui.end_row();
        });
        if !conflicts.is_empty() {
            ui.colored_label(RED, format!(
                "⚠ Name already used by {} — only one of them will be rendered and imported. Rename it, or give each its own Building.",
                conflicts.join(", ")
            ));
        }
        self.render_from(ui, &mut e);
        if e != old {
            self.edit(kind, i, |x| *x = e);
        }
        if building != old.building {
            self.set_building(kind, i, &building);
        }
        if committed {
            self.name_committed(kind, i);
        }
    }

    /// Which clouds this element is rendered from, and (surface) dot sizes.
    fn render_from(&mut self, ui: &mut Ui, e: &mut state::Element) {
        const DEFAULT: i64 = c2s::render::DEFAULT_SURFACE_POINT_SIZE as i64;
        let names: Vec<String> = self.s.state.clouds.iter().map(|c| c.name.clone()).collect();
        let surface = e.render_mode.as_deref().unwrap_or(&self.s.state.project.render_mode) == "surface";
        if names.is_empty() || (names.len() == 1 && !surface) {
            return;
        }
        ui.add_space(6.0);
        ui.group(|ui| {
            ui.label("Render from");
            let mut on: Vec<bool> = names.iter().map(|n| e.clouds.as_ref().is_none_or(|c| c.contains(n))).collect();
            let mut changed = false;
            for (j, n) in names.iter().enumerate() {
                ui.horizontal(|ui| {
                    changed |= ui.add_enabled(names.len() > 1, egui::Checkbox::without_text(&mut on[j])).changed();
                    ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                        if surface {
                            let mut v = e.cloud_point_sizes.iter().find(|s| &s.0 == n).map_or(DEFAULT, |s| s.1);
                            let r = ui.add_enabled(on[j], DragValue::new(&mut v).speed(0.1).suffix(" px").range(1..=9999)).on_hover_text(
                                "Dot size for this cloud in colour renders.\nRaise it if the image looks sparse or see-through.",
                            );
                            if r.changed() {
                                e.cloud_point_sizes.retain(|s| &s.0 != n);
                                if v != DEFAULT {
                                    e.cloud_point_sizes.push((n.clone(), v));
                                }
                            }
                        }
                        ui.with_layout(Layout::left_to_right(Align::Center), |ui| ui.add(egui::Label::new(n).truncate()).on_hover_text(n));
                    });
                });
            }
            // at least one cloud stays on
            if changed && on.iter().any(|b| *b) {
                e.clouds = if on.iter().all(|b| *b) { None } else { Some(names.iter().zip(&on).filter(|(_, b)| **b).map(|(n, _)| n.clone()).collect()) };
            }
        });
    }

    // ── canvases ────────────────────────────────────────────────────────

    fn canvases(&mut self, ui: &mut Ui, locked: bool) {
        Panel::bottom("tabs").show(ui, |ui| {
            ui.horizontal(|ui| {
                for (v, label) in [(View::Side, "Elevation View"), (View::Top, "Plan View")] {
                    if ui.selectable_label(self.tab == v, label).clicked() {
                        self.show_tab(v);
                    }
                }
            });
        });
        egui::CentralPanel::default().frame(Frame::NONE).show(ui, |ui| {
            let scene = Scene { state: &self.s.state, selected: self.primary(), regions_of: self.selected_plan(), dark: self.dark() };
            if locked {
                ui.disable();
            }
            let trackpad = self.extras.as_ref().and_then(|x| x.trackpad());
            (self.top.trackpad, self.side.trackpad) = (trackpad, trackpad);
            let events = if self.tab == View::Top { self.top.ui(ui, &scene) } else { self.side.ui(ui, &scene) };
            for e in events {
                self.canvas_event(e);
            }
        });
    }

    // ── windows ─────────────────────────────────────────────────────────

    fn windows(&mut self, ctx: &egui::Context) {
        let mut open = self.show_log;
        let centre = |w: f32, h: f32| ctx.content_rect().center() - egui::vec2(w, h) / 2.0;
        Window::new("Log").open(&mut open).default_size([640.0, 320.0]).default_pos(centre(640.0, 320.0)).show(ctx, |ui| {
            ScrollArea::both().auto_shrink(false).stick_to_bottom(true).show(ui, |ui| {
                ui.add(egui::Label::new(RichText::new(&self.log.text).monospace()).extend());
            });
        });
        self.show_log = open;

        let mut open = self.show_info;
        Window::new("Project Information").open(&mut open).default_size([520.0, 300.0]).default_pos(centre(520.0, 300.0)).show(ctx, |ui| {
            let (p, st) = (&self.s.state.project, &self.s.state);
            egui::Grid::new("info").num_columns(2).show(ui, |ui| {
                let toml = self.s.toml_path.as_ref().map(|t| t.display().to_string()).unwrap_or_else(|| "(not saved yet)".into());
                let out = self.s.output_dir().map(|t| t.display().to_string()).unwrap_or_else(|| "—".into());
                for (a, b) in [
                    ("File name:", if p.name.is_empty() { "(untitled)".into() } else { p.name.clone() }),
                    ("Project file:", toml),
                    ("Output folder:", out),
                    ("Cell size:", format!("{:.2} mm", p.cell_size * 1000.0)),
                    ("Render mode:", p.render_mode.clone()),
                    ("Elements:", format!("{} facade(s), {} section(s), {} plan(s)", st.facades.len(), st.sections.len(), st.plans.len())),
                ] {
                    ui.label(a);
                    ui.label(b);
                    ui.end_row();
                }
            });
            ui.separator();
            ui.label("Clouds:");
            ScrollArea::vertical().show(ui, |ui| {
                for c in &st.clouds {
                    ui.label(format!("{}  —  {}", c.name, c.path));
                }
            });
        });
        self.show_info = open;

        let mut open = self.show_about;
        Window::new("About cloud2section").open(&mut open).default_pos(centre(340.0, 260.0)).resizable(false).collapsible(false).show(ctx, |ui| {
            ui.vertical_centered(|ui| {
                ui.heading("cloud2section");
                ui.label(format!("Version {}", env!("CARGO_PKG_VERSION")));
                ui.add_space(8.0);
                ui.label("X-ray orthographic section generator\nfrom LiDAR point clouds, for FreeCAD.\n\nCoordinate system: metres, Z-up.");
                ui.add_space(8.0);
                ui.label("Free software, licensed under the\nGNU Affero General Public License v3.0 or later.\nBuilt on open-source libraries.");
                ui.add_space(8.0);
                if ui.button("Third-party licences…").clicked() {
                    self.show_licences = true;
                }
            });
        });
        self.show_about = open;

        let mut open = self.show_licences;
        Window::new("Third-party licences").open(&mut open).default_size([760.0, 520.0]).default_pos(centre(760.0, 520.0)).show(ctx, |ui| {
            let file = c2s::commands::resources_dir().join("THIRD_PARTY_LICENSES.md");
            let text = std::fs::read_to_string(file).unwrap_or_else(|_| "The third-party licence list is missing from this install.".into());
            ScrollArea::both().auto_shrink(false).show(ui, |ui| ui.add(egui::Label::new(RichText::new(text).monospace()).extend()));
        });
        self.show_licences = open;
        self.settings_window(ctx);
    }

    fn settings_window(&mut self, ctx: &egui::Context) {
        let Some(mut st) = self.settings.take() else { return };
        let (mut open, mut save, mut cancel) = (true, false, false);
        let pos = ctx.content_rect().center() - egui::vec2(280.0, 170.0);
        Window::new("Project Settings").open(&mut open).default_size([560.0, 340.0]).default_pos(pos).collapsible(false).show(ctx, |ui| {
            ui.horizontal(|ui| {
                for (i, t) in ["Project", "Owner", "Site", "Drawing", "Settings"].iter().enumerate() {
                    ui.selectable_value(&mut st.tab, i, *t);
                }
            });
            ui.separator();
            let p = &mut st.p;
            egui::Grid::new(("settings", st.tab)).num_columns(2).min_row_height(26.0).spacing([10.0, 4.0]).show(ui, |ui| {
                let field = |ui: &mut Ui, label: &str, v: &mut String| {
                    ui.label(label);
                    ui.add(TextEdit::singleline(v).desired_width(320.0));
                    ui.end_row();
                };
                match st.tab {
                    0 => {
                        ui.label("Project code:");
                        ui.add(TextEdit::singleline(&mut p.project_code).char_limit(3).desired_width(60.0));
                        ui.end_row();
                        field(ui, "Project title:", &mut p.project_title);
                        field(ui, "Project street:", &mut p.project_street);
                        field(ui, "Project town:", &mut p.project_town);
                    }
                    1 => {
                        ui.label("Caption:").on_hover_text("Printed above the owner's name and address in the title block.");
                        combo(ui, "caption", &mut p.owner_label, &state::OWNER_LABEL_OPTIONS);
                        ui.end_row();
                        field(ui, "Owner name:", &mut p.owner_name);
                        field(ui, "Owner address 1:", &mut p.owner_address1);
                        field(ui, "Owner address 2:", &mut p.owner_address2);
                    }
                    2 => {
                        for (i, label) in ["E (LV95):", "N (LV95):", "Elevation (m ü. M.):"].iter().enumerate() {
                            ui.label(*label);
                            let hint = if i == 0 { "not set — paste \"E N alt\" here" } else { "not set" };
                            let r = ui.add(TextEdit::singleline(&mut st.origin[i]).hint_text(hint).desired_width(320.0));
                            if r.lost_focus() {
                                let mut o = [p.origin_e, p.origin_n, p.origin_elevation];
                                state::apply_origin_text(&mut o, i, &st.origin[i]);
                                [p.origin_e, p.origin_n, p.origin_elevation] = o;
                                st.origin = o.map(state::fmt_origin);
                            }
                            ui.end_row();
                        }
                    }
                    3 => {
                        field(ui, "Drawn by:", &mut p.drawn_by);
                        ui.label("Date:");
                        let bad = (!crate::app::valid_date(&p.drawn_date)).then_some(RED);
                        ui.add(TextEdit::singleline(&mut p.drawn_date).hint_text("dd/mm/yyyy").desired_width(100.0).text_color_opt(bad));
                        ui.end_row();
                        ui.label("Type of plan:");
                        combo(ui, "type", &mut p.plan_type, &state::PLAN_TYPES);
                        ui.end_row();
                        ui.label("Scale:");
                        combo(ui, "scale", &mut p.scale, &state::SCALE_OPTIONS);
                        ui.end_row();
                        ui.label("Paper size:").on_hover_text("Takes effect at the next macro export.");
                        combo(ui, "paper", &mut p.paper_size, &state::PAPER_SIZE_OPTIONS);
                        ui.end_row();
                    }
                    _ => {
                        ui.label("Cell size:").on_hover_text("Size of one pixel in every rendered image. Smaller is sharper but slower and gives bigger files.");
                        // shows the closest preset; an unusual value stays until changed
                        let mm = p.cell_size * 1000.0;
                        let near = state::CELL_SIZE_OPTIONS_MM.iter().min_by(|a, b| (**a as f64 - mm).abs().total_cmp(&(**b as f64 - mm).abs()));
                        let mut text = format!("{} mm", near.copied().unwrap_or(5));
                        let options: Vec<String> = state::CELL_SIZE_OPTIONS_MM.iter().map(|m| format!("{m} mm")).collect();
                        if combo(ui, "cell", &mut text, &options.iter().map(String::as_str).collect::<Vec<_>>()) {
                            p.cell_size = text.trim_end_matches(" mm").parse::<f64>().unwrap_or(5.0) / 1000.0;
                        }
                        ui.end_row();
                        for (v, label, tip) in [
                            (&mut p.transparent_background, "Generate transparent PNG", "Render images with a see-through background instead of a solid one."),
                            (&mut p.dark_background, "Generate PNG for dark background",
                                "Checked: white lines for a dark CAD background (FreeCAD default). Unchecked: black lines for a light background."),
                            (&mut p.tile_big_png, "Create tiles for PNG",
                                "Split images too big for CAD into 5 x 5 m tiles at full resolution, instead of shrinking them into one blurrier copy."),
                        ] {
                            ui.label("");
                            ui.checkbox(v, label).on_hover_text(tip);
                            ui.end_row();
                        }
                    }
                }
            });
            ui.separator();
            ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                cancel = ui.button("Cancel").clicked();
                save = ui.button("Save").clicked();
            });
        });
        if open && !cancel {
            self.settings = Some(st);
        }
        if save {
            self.save_settings();
        }
    }

    fn modal(&mut self, ctx: &egui::Context) {
        let Some(d) = self.dialogs.front() else { return };
        let mut chosen = None;
        let r = Modal::new(Id::unique("question")).show(ctx, |ui| {
            ui.set_max_width(520.0);
            ui.heading(&d.title);
            ui.add_space(6.0);
            ScrollArea::vertical().max_height(400.0).show(ui, |ui| ui.label(&d.text));
            ui.add_space(10.0);
            ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                for (i, (label, _)) in d.buttons.iter().enumerate().rev() {
                    if ui.button(label).clicked() {
                        chosen = Some(i);
                    }
                }
            });
        });
        let last = d.buttons.len().saturating_sub(1);
        if chosen.is_none() && r.should_close() {
            chosen = Some(last);
        }
        if let Some(i) = chosen {
            self.answer(i);
        }
    }
}
