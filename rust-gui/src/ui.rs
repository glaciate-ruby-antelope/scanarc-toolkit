//! Drawing the window: menus, side panels, canvases, dialogs.

use crate::app::{Act, App, Export};
use crate::canvas::{Draw, Key, Scene, View};
use crate::config::Appearance;
use crate::style::{self, card, primary, title, RED, ROW};
use c2s::state::{self, Kind};
use eframe::egui::{
    self, Align, Button, ComboBox, DragValue, Frame, Id, Key as K, KeyboardShortcut, Layout, MenuBar, Modal, Modifiers, Panel,
    RichText, ScrollArea, Sense, TextEdit, Theme, Ui, Window,
};

const CTRL: Modifiers = Modifiers::COMMAND;
const CTRL_SHIFT: Modifiers = Modifiers::COMMAND.plus(Modifiers::SHIFT);
const LABEL_W: f32 = 128.0;

impl eframe::App for App {
    fn ui(&mut self, ui: &mut Ui, frame: &mut eframe::Frame) {
        let ctx = ui.ctx().clone();
        let theme = if self.dark() { Theme::Dark } else { Theme::Light };
        if ctx.theme() != theme {
            ctx.set_theme(theme);
        }
        if self.frame_theme != Some(theme) {
            let sys = if theme == Theme::Dark { egui::SystemTheme::Dark } else { egui::SystemTheme::Light };
            ctx.send_viewport_cmd(egui::ViewportCommand::SetTheme(sys));
            self.frame_theme = Some(theme);
        }
        if ctx.zoom_factor() != self.cfg.ui_scale {
            ctx.set_zoom_factor(self.cfg.ui_scale);
        }
        let font = self.system_theme.font();
        if self.font_applied != Some(font.clone()) {
            style::apply(&ctx, font.clone());
            self.font_applied = Some(font);
        }
        self.tick();
        self.pano_frame(frame.gl());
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
        let side = Panel::left("side").resizable(true).default_size(self.cfg.side_width).min_size(340.0).show(ui, |ui| {
            ui.add_enabled_ui(!locked, |ui| {
                if self.pano_tab {
                    let pad = Frame::NONE.inner_margin(egui::Margin::symmetric(4, 6));
                    pad.show(ui, |ui| self.pano_panel(ui));
                } else {
                    self.side_panel(ui);
                }
            });
        });
        self.cfg.side_width = side.response.rect.width();
        // the Panorama tab folds the Parameters panel away, and so does an
        // empty selection (more room for the drawing; it returns on select)
        if !self.pano_tab && self.primary().is_some() {
            let pad = Frame::NONE.fill(ui.visuals().panel_fill).inner_margin(egui::Margin::symmetric(4, 6));
            let r = Panel::right("inspector").frame(pad).resizable(true).default_size(self.cfg.inspector_width).min_size(280.0).show(ui, |ui| {
                ui.add_enabled_ui(!locked, |ui| self.inspector(ui));
            });
            self.cfg.inspector_width = r.response.rect.width();
        }
        egui::CentralPanel::default().frame(Frame::NONE).show(ui, |ui| self.canvases(ui, locked));
        self.windows(&ctx);
        self.web_dialog(&ctx);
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

/// Ctrl+1/2/3 (the tabs), by the key's place on the keyboard: on a French
/// keyboard the top row types & é " without Shift, so the typed key is no digit.
fn tab_key(ctx: &egui::Context) -> Option<u8> {
    ctx.input_mut(|i| {
        let at = i.events.iter().position(|e| match e {
            egui::Event::Key { key, physical_key, pressed: true, modifiers, .. } if modifiers.command_only() => {
                [Some(*key), *physical_key].iter().flatten().any(|k| matches!(k, K::Num1 | K::Num2 | K::Num3))
            }
            _ => false,
        })?;
        let egui::Event::Key { key, physical_key, .. } = i.events.remove(at) else { return None };
        [physical_key, Some(key)].into_iter().flatten().find_map(|k| match k {
            K::Num1 => Some(1),
            K::Num2 => Some(2),
            K::Num3 => Some(3),
            _ => None,
        })
    })
}

fn dropped_path(f: &egui::DroppedFileHandle) -> Option<std::path::PathBuf> {
    let p = f.path();
    (!p.as_os_str().is_empty()).then(|| p.to_path_buf())
}

fn combo(ui: &mut Ui, id: &str, value: &mut String, options: &[&str]) -> bool {
    let before = value.clone();
    ComboBox::from_id_salt(id).selected_text(value.as_str()).width(ui.available_width()).show_ui(ui, |ui| {
        for o in options {
            ui.selectable_value(value, o.to_string(), *o);
        }
    });
    *value != before
}

/// A number field. Showing a value must never change it: existing values are
/// not clamped, and clicking in and out doesn't round them to what is shown.
fn number<'a>(v: &'a mut f64, suffix: &'a str, decimals: usize) -> DragValue<'a> {
    let shown = move |x: f64| format!("{x:.decimals$}");
    DragValue::from_get_set(move |new| {
        if let Some(n) = new.filter(|n| n.is_finite() && shown(*n) != shown(*v)) {
            *v = n;
        }
        *v
    })
    .clamp_existing_to_range(false)
    .speed(if decimals == 0 { 0.1 } else { 0.02 })
    .suffix(suffix)
    .fixed_decimals(decimals)
}

/// A label column and a field that fills the rest of the line.
fn row<R>(ui: &mut Ui, label: &str, tip: &str, add: impl FnOnce(&mut Ui) -> R) -> R {
    ui.horizontal(|ui| {
        ui.allocate_ui_with_layout(egui::vec2(LABEL_W, ROW), Layout::left_to_right(Align::Center), |ui| {
            ui.set_min_width(LABEL_W);
            let r = ui.label(label);
            if !tip.is_empty() {
                r.on_hover_text(tip);
            }
        });
        add(ui)
    }).inner
}

/// Lists are tighter than the fields: long ones must fit.
fn list_height(ui: &Ui) -> f32 {
    ui.text_style_height(&egui::TextStyle::Body) + 4.0
}

/// One line of a list: name on the left, a note on the right.
fn list_row(ui: &mut Ui, on: bool, text: &str, note: &str, bad: bool) -> egui::Response {
    let h = list_height(ui);
    let (rect, r) = ui.allocate_exact_size(egui::vec2(ui.available_width(), h), Sense::click_and_drag());
    let v = ui.visuals();
    if on || r.hovered() {
        ui.painter().rect_filled(rect, 0.0, if on { v.selection.bg_fill } else { v.faint_bg_color });
    }
    let colour = if bad { RED } else if on { v.selection.stroke.color } else { v.text_color() };
    let weak = if bad { RED } else { v.weak_text_color() };
    let font = egui::TextStyle::Body.resolve(ui.style());
    let note = ui.painter().layout_no_wrap(note.to_string(), egui::TextStyle::Small.resolve(ui.style()), weak);
    let room = rect.width() - 20.0 - if note.size().x > 0.0 { note.size().x + 10.0 } else { 0.0 };
    let mut job = egui::text::LayoutJob::single_section(text.to_string(), egui::TextFormat::simple(font, colour));
    job.wrap = egui::text::TextWrapping::truncate_at_width(room.max(20.0));
    let name = ui.painter().layout_job(job);
    ui.painter().galley(egui::pos2(rect.left() + 10.0, rect.center().y - name.size().y / 2.0), name, colour);
    ui.painter().galley(egui::pos2(rect.right() - 10.0 - note.size().x, rect.center().y - note.size().y / 2.0), note, weak);
    r.widget_info(|| egui::WidgetInfo::selected(egui::Role::Button, true, on, text));
    r
}

fn fill(ui: &mut Ui, w: impl egui::Widget) -> egui::Response {
    ui.add_sized([ui.available_width(), ROW], w)
}

fn text_field<'a>(s: &'a mut String) -> TextEdit<'a> {
    TextEdit::singleline(s).margin(egui::Margin::symmetric(10, 6)).align(egui::Align2::LEFT_CENTER)
}

/// A value with a default: shown grey until set, ✕ goes back to the default.
fn optional(ui: &mut Ui, v: &mut Option<f64>, default: f64, suffix: &str, decimals: usize, tip: &str) {
    let mut x = v.unwrap_or(default);
    let blank = v.is_none();
    ui.scope(|ui| {
        if blank {
            let weak = ui.visuals().weak_text_color();
            ui.visuals_mut().override_text_color = Some(weak);
        }
        let w = ui.available_width() - if blank { 0.0 } else { 44.0 };
        ui.add_sized([w, ROW], number(&mut x, suffix, decimals)).on_hover_text(tip);
    });
    if x != v.unwrap_or(default) {
        *v = Some(x);
    }
    if !blank && ui.add_sized([36.0, ROW], Button::new("x")).on_hover_text("Use the default").clicked() {
        *v = None;
    }
}

/// A foldable group of fields; true when its header was clicked.
fn group(ui: &mut Ui, name: &str, open: bool, add: impl FnOnce(&mut Ui)) -> bool {
    let head = RichText::new(name).strong();
    let r = egui::CollapsingHeader::new(head).id_salt(("group", name)).open(Some(open)).show(ui, |ui| {
        add(ui);
        ui.add_space(4.0);
    });
    r.header_response.clicked()
}

/// Cut height of a plan: a number with "x" to remove it, or a button to add it.
fn cut_height(ui: &mut Ui, z: &mut Option<f64>, add: impl FnOnce(&mut Option<f64>), tip: &str) {
    match *z {
        None => {
            if fill(ui, Button::new("Add cut line")).on_hover_text(tip).clicked() {
                add(z);
            }
        }
        Some(mut v) => {
            let w = ui.available_width() - 44.0;
            ui.add_sized([w, ROW], number(&mut v, " m", 2)).on_hover_text(tip);
            *z = Some(v);
            if ui.add_sized([36.0, ROW], Button::new("x")).on_hover_text("Remove the cut line").clicked() {
                *z = None;
            }
        }
    }
}

impl App {
    fn unfolded(&self, name: &str) -> bool {
        !self.cfg.folded.iter().any(|f| f == name)
    }

    fn toggle_fold(&mut self, name: &str, clicked: bool) {
        if !clicked {
            return;
        }
        if self.unfolded(name) {
            self.cfg.folded.push(name.into());
        } else {
            self.cfg.folded.retain(|f| f != name);
        }
    }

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
        if hit(CTRL, K::J) && self.pano_tab {
            self.pano.take_shot(ctx);
        }
        if hit(CTRL, K::L) {
            self.show_log = !self.show_log;
        }
        if hit(CTRL, K::I) {
            self.open_settings();
        }
        match tab_key(ctx) {
            Some(1) => self.show_tab(View::Top),
            Some(2) => self.show_tab(View::Side),
            Some(3) => self.show_pano_tab(),
            _ => {}
        }
        // inside a text field these keys belong to the text
        if !ctx.text_edit_focused() {
            if hit(CTRL_SHIFT, K::Z) {
                self.redo();
            }
            if hit(CTRL, K::Z) {
                self.undo();
            }
            if !self.pano_tab && hit(Modifiers::NONE, K::Delete) {
                self.ask_delete();
            }
            // Ctrl+C / Ctrl+V reach egui as clipboard events, not keys
            if !self.pano_tab {
                let (copy, paste) = ctx.input(|i| {
                    let copy = i.events.iter().any(|e| matches!(e, egui::Event::Copy));
                    let paste = i.events.iter().find_map(|e| if let egui::Event::Paste(t) = e { Some(t.clone()) } else { None });
                    (copy, paste)
                });
                if copy {
                    self.copy_selected();
                }
                if paste.is_some_and(|t| self.clipboard_is(&t)) {
                    self.paste();
                }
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
                    ("New project...", "Ctrl+N", Act::New), ("Open project...", "Ctrl+O", Act::Open), ("Save", "Ctrl+S", Act::Save(None)),
                    ("Save As...", "Ctrl+Shift+S", Act::SaveAs), ("Close Project", "Ctrl+W", Act::Close),
                ] {
                    if item(ui, true, text, key) {
                        self.act(act);
                    }
                }
                ui.separator();
                if item(ui, true, "Add Cloud...", "Ctrl+Shift+O") {
                    self.act(Act::AddClouds);
                }
                ui.separator();
                if item(ui, true, "Project settings...", "Ctrl+I") {
                    self.open_settings();
                }
                ui.separator();
                ui.menu_button("Export", |ui| {
                    ui.set_min_width(220.0);
                    for (text, key, k, tip) in [
                        ("Export DXF...", "", Export::Dxf, "Save the drawings as a DXF file for other CAD programs."),
                        ("Export IFC...", "", Export::Ifc, "Save the drawings as an IFC file for BIM programs."),
                        ("Export FreeCAD Macro", "Ctrl+E", Export::Macro, "Write the FreeCAD macro. Re-running it updates an open document in place."),
                        ("Export Images...", "", Export::Images, "Copy the rendered images, unchanged, into a folder."),
                    ] {
                        if ui.add_enabled(!fg, Button::new(text).shortcut_text(key)).on_hover_text(tip).clicked() {
                            self.act(Act::Export(k));
                        }
                    }
                    let web = self.pano.opened.is_some() && self.web.is_none() && !self.pano.importing();
                    if ui.add_enabled(web, Button::new("Export Web...")).on_hover_text("The panoramas as a password-protected website.").clicked() {
                        self.ask_web_export();
                    }
                    let shot = self.pano_tab && self.pano.can_shoot();
                    if ui.add_enabled(shot, Button::new("Export View as JPG").shortcut_text("Ctrl+J"))
                        .on_hover_text("Save the panorama on screen, without the station circles,\ninto the project's Screenshots folder.").clicked()
                    {
                        self.pano.take_shot(ui.ctx());
                    }
                });
                if ui.button("Update FreeCAD Tools...")
                    .on_hover_text("Install the ScanArc button bar in FreeCAD (Trim, To Draft Lines, Surface to Space,\nLight/Dark, Export PDF, Export DXF) and copy the same tools into its macro folders.").clicked()
                {
                    self.ask_update_tools();
                }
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
                ui.separator();
                let has_item = self.sel.iter().any(|k| matches!(k, Key::Item(..)));
                if item(ui, has_item, "Copy", "Ctrl+C") {
                    self.copy_selected();
                }
                if item(ui, !self.clipboard.is_empty(), "Paste", "Ctrl+V") {
                    self.paste();
                }
                if item(ui, has_item, "Duplicate", "") {
                    self.duplicate_selected();
                }
            });
            ui.menu_button("Process", |ui| {
                ui.set_min_width(240.0);
                // one verb per kind of work: Render (images), Rebuild (preview),
                // Convert (panoramas); Pause/Resume and Cancel act on all of them
                if ui.add_enabled(!fg, Button::new("Render All Images Again").shortcut_text("Ctrl+R"))
                    .on_hover_text("Render every facade, section and plan again, also those that are up to date.").clicked()
                {
                    self.act(Act::Generate(vec![]));
                }
                let sel = self.selected_id();
                let text = sel.as_ref().map(|s| format!("Render {} Again", s.1)).unwrap_or_else(|| "Render Selected Again".into());
                if item(ui, !fg && sel.is_some(), &text, "Ctrl+Shift+R") {
                    self.process_selected();
                }
                if ui.add_enabled(!fg && clouds, Button::new("Rebuild Preview"))
                    .on_hover_text("Read the point clouds again and rebuild both previews.").clicked()
                {
                    self.act(Act::Regenerate);
                }
                let e57 = self.pano.source.as_deref().is_some_and(c2s::pano::source::is_e57) && !self.pano.importing();
                if ui.add_enabled(e57, Button::new("Convert Panoramas Again"))
                    .on_hover_text("Convert the .e57's 360 photos again from the start.").clicked()
                {
                    self.act(Act::ConvertAgain);
                }
                ui.separator();
                let busy = self.loader.is_some() || self.job.is_some() || self.pano.importing() || self.web.as_ref().is_some_and(|w| w.proc.is_some());
                let pause = if self.paused { "Resume Background Work" } else { "Pause Background Work" };
                if ui.add(Button::new(pause)).on_hover_text("Pause: what runs waits where it is and nothing new starts. Resume goes on.").clicked() {
                    self.act(Act::TogglePause);
                }
                if ui.add_enabled(busy, Button::new("Cancel Running Task"))
                    .on_hover_text("Stop what runs now. Out-of-date images wait for the next change or Render.").clicked()
                {
                    self.act(Act::CancelRunning);
                }
                if item(ui, true, "Show Activity", "") {
                    self.show_activity = true;
                }
                let text = if self.top.align.is_some() { "Cancel Alignment" } else { "Align to Building Axes..." };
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
                ui.menu_button("Text size", |ui| {
                    for pct in [85u32, 100, 115, 130, 150] {
                        let s = pct as f32 / 100.0;
                        if ui.radio((self.cfg.ui_scale - s).abs() < 0.01, format!("{pct} %")).clicked() {
                            self.cfg.ui_scale = s;
                            self.cfg.save();
                        }
                    }
                });
                ui.separator();
                if item(ui, true, "About ScanArc toolkit", "") {
                    self.show_about = true;
                }
            });
        });
    }

    fn status_bar(&mut self, ui: &mut Ui) {
        ui.horizontal(|ui| {
            ui.set_min_height(ROW + 4.0);
            let text = self.status.as_ref().map(|s| s.0.clone()).unwrap_or_default();
            ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                if let Some(a) = self.top.align {
                    if ui.add(primary("Align")).clicked() {
                        self.commit_align(a, false);
                    }
                    if ui.button("Reset").on_hover_text("Back to north-up.").clicked() {
                        self.commit_align(0.0, true);
                    }
                    let mut v = a;
                    let r = ui.add(number(&mut v, " °", 1).speed(0.1))
                        .on_hover_text("Alignment angle. Drag the handle or type an exact value.");
                    if r.changed() && self.top.align.is_some() {
                        self.align_to(v);
                    }
                } else {
                    // all background work, one indicator (activity_ui.rs)
                    self.activity_indicator(ui);
                }
                ui.with_layout(Layout::left_to_right(Align::Center), |ui| ui.add(egui::Label::new(text).truncate()));
            });
        });
    }

    // ── side panel ──────────────────────────────────────────────────────

    fn side_panel(&mut self, ui: &mut Ui) {
        let pad = Frame::NONE.inner_margin(egui::Margin::symmetric(4, 6));
        Panel::top("clouds").frame(pad).resizable(false).show_separator_line(false).show(ui, |ui| {
            card(ui).show(ui, |ui| self.clouds_panel(ui));
        });
        egui::CentralPanel::default().frame(pad).show(ui, |ui| {
            card(ui).show(ui, |ui| self.sections_panel(ui));
        });
    }

    /// Parameters of the selected element, in foldable groups.
    fn inspector(&mut self, ui: &mut Ui) {
        card(ui).show(ui, |ui| {
            ui.set_min_height(ui.available_height());
            ui.horizontal(|ui| {
                ui.label(title("Parameters"));
                let what = match self.primary() {
                    Some(Key::Item(k, _)) => match k {
                        Kind::Plan => "Plan",
                        Kind::Facade => "Facade",
                        Kind::Section => "Section",
                    },
                    Some(Key::Region(..)) => "Region",
                    None => "",
                };
                ui.with_layout(Layout::right_to_left(Align::Center), |ui| ui.weak(what));
            });
            ui.add_space(4.0);
            ScrollArea::vertical().auto_shrink(false).show(ui, |ui| {
                self.params(ui)
            });
        });
    }

    /// One header line; the list unfolds on demand, and always while a
    /// cloud is missing (that warning must never hide).
    fn clouds_panel(&mut self, ui: &mut Ui) {
        let n = self.s.state.clouds.len();
        let missing = (0..n).filter(|&i| !self.s.resolve_cloud(&self.s.state.clouds[i].path).exists()).count();
        let forced = n == 0 || missing > 0;
        let id = ui.make_persistent_id("clouds list");
        let mut st = egui::collapsing_header::CollapsingState::load_with_default_open(ui.ctx(), id, self.cfg.clouds_open);
        if forced {
            st.set_open(true);
        } else if st.is_open() != self.cfg.clouds_open {
            st.set_open(self.cfg.clouds_open);
        }
        let open = st.is_open();
        let mut toggled = false;
        st.show_header(ui, |ui| {
            let r = ui.add(egui::Label::new(title(&format!("Clouds ({n})"))).sense(Sense::click()));
            toggled = r.clicked();
            if missing > 0 {
                ui.colored_label(RED, format!("{missing} missing"));
            }
            ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                if ui.button("Add point cloud").clicked() {
                    self.act(Act::AddClouds);
                }
            });
        })
        .body(|ui| {
            ScrollArea::vertical().max_height(list_height(ui) * 6.5).auto_shrink([false, true]).show(ui, |ui| self.cloud_rows(ui));
        });
        let now = egui::collapsing_header::CollapsingState::load(ui.ctx(), id).is_some_and(|s| s.is_open());
        if !forced {
            // the arrow toggles egui's state; a click on the title toggles here
            self.cfg.clouds_open = if toggled { !open } else { now };
        }
    }

    fn cloud_rows(&mut self, ui: &mut Ui) {
        for i in 0..self.s.state.clouds.len() {
            let path = self.s.resolve_cloud(&self.s.state.clouds[i].path);
            let name = self.s.state.clouds[i].name.clone();
            let missing = !path.exists();
            let count = if missing { "missing".into() } else { self.counts.label(&path) };
            let on = self.cloud_sel.contains(&i);
            let r = list_row(ui, on, &name, &count, missing);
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
                if ui.button("Re-link...").clicked() {
                    let v = self.cloud_sel.iter().copied().collect();
                    self.act(Act::Relink(v));
                }
                if ui.button("Remove").clicked() {
                    self.ask_remove_clouds();
                }
            });
            let place = if missing { "File not found:\n" } else { "" };
            r.on_hover_text(format!("{place}{}", path.display()));
        }
    }

    fn sections_panel(&mut self, ui: &mut Ui) {
        ui.horizontal(|ui| {
            ui.label(title("Elements"));
            ui.add_space(8.0);
            // right to left: the x first, then the field takes exactly what is
            // left, so the row never asks for more than the panel (it grew)
            ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                if !self.filter.is_empty() && ui.add_sized([30.0, ROW], Button::new("x")).on_hover_text("Show all").clicked() {
                    self.filter.clear();
                }
                let w = ui.available_width().floor();
                ui.add_sized([w, ROW], text_field(&mut self.filter).hint_text("Filter by name"));
            });
        });
        ui.add_space(4.0);
        Panel::bottom("add element").frame(Frame::NONE.inner_margin(egui::Margin { top: 8, ..Default::default() })).show_separator_line(false).show(ui, |ui| {
            let plan = self.selected_plan().is_some();
            let mut buttons: Vec<(&str, Draw, bool)> = if self.tab == View::Side {
                vec![("Add plan", Draw::Plan, true), ("Add region", Draw::Region, plan)]
            } else {
                vec![("Add facade", Draw::Facade, true), ("Add section", Draw::Section, true)]
            };
            if self.tab == View::Top && plan {
                buttons.push(("Add region", Draw::Region, true));
            }
            ui.spacing_mut().button_padding.x = 4.0; // three of them fit on one line
            ui.columns(buttons.len(), |cols| {
                for (ui, (text, what, on)) in cols.iter_mut().zip(buttons) {
                    let b = ui.add_enabled_ui(on, |ui| fill(ui, Button::new(text))).inner;
                    let b = if what == Draw::Region {
                        b.on_hover_text("Draw an area of the plan with its own heights, e.g. a split-level wing.")
                    } else {
                        b
                    };
                    if b.clicked() {
                        self.start_draw(what);
                    }
                }
            });
        });
        ScrollArea::vertical().auto_shrink(false).show(ui, |ui| {
            let mut order: Vec<Key> = Vec::new();
            ui.spacing_mut().item_spacing.y = 2.0;
            ui.spacing_mut().interact_size.y = list_height(ui);
            ui.spacing_mut().button_padding.y = 1.0;
            let needle = self.filter.trim().to_lowercase();
            for (kind, title) in [(Kind::Plan, "Plans"), (Kind::Facade, "Facades"), (Kind::Section, "Sections")] {
                let n = self.s.state.items(kind).len();
                // filtering: an element shows when it or one of its regions matches
                let shown: Vec<(usize, Vec<usize>)> = (0..n)
                    .filter_map(|i| {
                        let all: Vec<usize> = (0..if kind == Kind::Plan { self.s.state.plans[i].regions.len() } else { 0 }).collect();
                        if needle.is_empty() || self.key_text(Key::Item(kind, i)).to_lowercase().contains(&needle) {
                            return Some((i, all));
                        }
                        let hits: Vec<usize> = all.into_iter().filter(|&r| self.key_text(Key::Region(i, r)).to_lowercase().contains(&needle)).collect();
                        (!hits.is_empty()).then_some((i, hits))
                    })
                    .collect();
                if !needle.is_empty() && shown.is_empty() {
                    continue;
                }
                let count = if needle.is_empty() { format!("{n}") } else { format!("{} of {n}", shown.len()) };
                let head = RichText::new(format!("{title} ({count})")).color(ui.visuals().weak_text_color());
                let mut h = egui::CollapsingHeader::new(head).id_salt(title).default_open(true);
                if !needle.is_empty() {
                    h = h.open(Some(true));
                }
                h.show(ui, |ui| {
                    ui.spacing_mut().item_spacing.y = 0.0;
                    for (i, regions) in shown {
                        order.push(Key::Item(kind, i));
                        self.tree_row(ui, Key::Item(kind, i), &order);
                        for r in regions {
                            order.push(Key::Region(i, r));
                            ui.indent(("region", i, r), |ui| self.tree_row(ui, Key::Region(i, r), &order));
                        }
                    }
                });
            }
            if !needle.is_empty() && order.is_empty() {
                ui.weak("No element matches.");
            }
            if ui.input(|i| i.pointer.any_released()) {
                self.tree_drag = None;
            }
        });
    }

    /// The tree's text for an element ("<building> <name>") or region.
    fn key_text(&self, key: Key) -> String {
        match key {
            Key::Item(kind, i) => {
                let Some(e) = self.s.state.items(kind).get(i) else { return String::new() };
                let name = if e.name.is_empty() { format!("{}_{}", kind.key(), i + 1) } else { e.name.clone() };
                let b = e.building.trim();
                if b.is_empty() { name } else { format!("{b} {name}") }
            }
            Key::Region(p, r) => match self.s.state.plans.get(p).and_then(|pl| pl.regions.get(r)) {
                Some(reg) if !reg.name.is_empty() => reg.name.clone(),
                Some(_) => format!("region_{}", r + 1),
                None => String::new(),
            },
        }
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
        let text = self.key_text(key);
        if text.is_empty() {
            return;
        }
        let on = self.sel.contains(&key);
        let empty = matches!(key, Key::Item(k, i) if self.s.is_empty_element(&self.s.state.items(k)[i]));
        let mut r = list_row(ui, on, &text, if empty { "no points" } else { "" }, false);
        if empty {
            r = r.on_hover_text("There are no scan points here, so there is no image. Move it onto the scan.");
        }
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
        if let (Key::Item(kind, i), true) = (key, self.filter.trim().is_empty()) {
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
            if matches!(key, Key::Item(..)) && ui.button("Duplicate").clicked() {
                self.duplicate_selected();
            }
            if matches!(key, Key::Item(..)) && ui.add(Button::new("Copy").shortcut_text("Ctrl+C")).clicked() {
                self.copy_selected();
            }
            if !self.clipboard.is_empty() && ui.add(Button::new("Paste").shortcut_text("Ctrl+V")).clicked() {
                self.paste();
            }
            if ui.button("Remove").clicked() {
                self.ask_delete();
            }
        });
    }

    // ── parameters ──────────────────────────────────────────────────────

    fn params(&mut self, ui: &mut Ui) {
        match self.primary() {
            None => {}
            Some(Key::Region(p, r)) => self.region_params(ui, p, r),
            Some(Key::Item(k, i)) => self.item_params(ui, k, i),
        }
    }

    fn region_params(&mut self, ui: &mut Ui, p: usize, r: usize) {
        let old = self.s.state.plans[p].regions[r].clone();
        let plan_cut = self.s.state.plans[p].cut_z;
        let mut reg = old.clone();
        let (g, h) = (self.unfolded("General"), self.unfolded("Geometry"));
        let mut clicked = [false; 2];
        clicked[0] = group(ui, "General", g, |ui| {
            row(ui, "Name", "", |ui| fill(ui, text_field(&mut reg.name)));
        });
        clicked[1] = group(ui, "Geometry", h, |ui| {
            row(ui, "Floor Z", "Bottom height inside this rectangle, replacing the plan's own.", |ui| fill(ui, number(&mut reg.z_bottom, " m", 2)));
            row(ui, "Ceiling Z", "Top height inside this rectangle, replacing the plan's own.", |ui| fill(ui, number(&mut reg.z_top, " m", 2)));
            let tip = "Height of this rectangle's cut line (bold marks). You can also drag the line in the Elevation tab.";
            let mid = (reg.z_bottom + reg.z_top) / 2.0;
            let inherited = plan_cut.filter(|z| (reg.z_bottom..=reg.z_top).contains(z));
            row(ui, "Cut height", tip, |ui| match inherited {
                // without its own, the region follows the plan's (shown grey)
                Some(pz) => optional(ui, &mut reg.cut_z, pz, " m", 2, tip),
                None => cut_height(ui, &mut reg.cut_z, |z| *z = Some(mid), tip),
            });
            let tip = "Rotation of the rectangle, counter-clockwise. You can also drag its round handle.";
            row(ui, "Angle", tip, |ui| fill(ui, number(&mut reg.angle_deg, " °", 1).speed(0.2)));
        });
        self.toggle_fold("General", clicked[0]);
        self.toggle_fold("Geometry", clicked[1]);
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
        let open = [self.unfolded("General"), self.unfolded("Geometry"), self.unfolded("Render")];
        let mut clicked = [false; 3];
        let project_mode = self.s.state.project.render_mode.clone();
        // the ids follow the element, so a field keeps its own focus and undo
        ui.push_id(e.uid, |ui| {
            clicked[0] = group(ui, "General", open[0], |ui| {
                let tip = "Building name printed in this element's title block; leave empty for none.\nTwo elements may share a name if their buildings differ.";
                row(ui, "Building", tip, |ui| fill(ui, text_field(&mut building).hint_text("blank on print page")));
                let r = row(ui, "Name", "", |ui| fill(ui, text_field(&mut e.name)));
                committed = r.lost_focus();
                if !conflicts.is_empty() {
                    ui.colored_label(RED, format!(
                        "Warning: name already used by {}. Only one of them will be rendered and imported. Rename it, or give each its own Building.",
                        conflicts.join(", ")
                    ));
                }
                row(ui, "Include layout", "Give this element its own numbered print page.", |ui| ui.checkbox(&mut e.include_layout, ""));
            });
            clicked[1] = group(ui, "Geometry", open[1], |ui| {
                if kind == Kind::Plan {
                    row(ui, "Floor Z", "Bottom height of the plan slice.", |ui| fill(ui, number(&mut e.z_bottom, " m", 2)));
                    row(ui, "Ceiling Z", "Top height of the plan slice.", |ui| fill(ui, number(&mut e.z_top, " m", 2)));
                    let tip = "Height of the cut line: walls cut there are drawn with bold marks.\nYou can also drag the line in the Elevation tab.";
                    let mut cut = e.cut_z;
                    row(ui, "Cut height", tip, |ui| cut_height(ui, &mut cut, |z| *z = Some(f64::NAN), tip));
                    if cut.is_some() && e.cut_z.is_none() {
                        state::add_cut_lines(&mut e);
                    } else {
                        e.cut_z = cut;
                    }
                } else {
                    for (label, p) in [("Point 1", &mut e.p1), ("Point 2", &mut e.p2)] {
                        row(ui, label, "", |ui| {
                            let w = (ui.available_width() - 8.0) / 2.0;
                            ui.add_sized([w, ROW], number(&mut p[0], "", 2).prefix("X  "));
                            ui.add_sized([w, ROW], number(&mut p[1], "", 2).prefix("Y  "));
                        });
                    }
                }
                if kind == Kind::Section {
                    let tip = "How far to look past the cut, in the direction of the arrow.";
                    row(ui, "Depth in front", tip, |ui| optional(ui, &mut e.w_front, 2.0, " m", 2, tip));
                    // an old slab_depth acts as the depth behind
                    let mut back = e.w_back.or(e.slab_depth);
                    let tip = "How much to include behind the cut, against the arrow.";
                    row(ui, "Depth behind", tip, |ui| optional(ui, &mut back, 0.0, " m", 2, tip));
                    if back != e.w_back.or(e.slab_depth) {
                        (e.w_back, e.slab_depth) = (back, None);
                    }
                }
            });
            clicked[2] = group(ui, "Render", open[2], |ui| {
                let mut mode = e.render_mode.clone().unwrap_or_else(|| project_mode.clone());
                let tip = "xray: grey see-through drawing. surface: colour photo of the outer surface.";
                if row(ui, "Render mode", tip, |ui| combo(ui, "mode", &mut mode, &["xray", "surface"])) {
                    e.render_mode = Some(mode);
                }
                let has_cut = kind == Kind::Section || e.cut_z.is_some() || e.regions.iter().any(|r| r.cut_z.is_some());
                if has_cut {
                    let mut c = e.cut_point_size.map(|v| v as f64);
                    let tip = "Thickness of the bold cut line in pixels; 0 hides it.";
                    row(ui, "Cut line", tip, |ui| optional(ui, &mut c, 1.0, " px", 0, tip));
                    e.cut_point_size = c.map(|v| (v as i64).max(0));
                }
                self.render_from(ui, &mut e);
            });
        });
        for (k, name) in ["General", "Geometry", "Render"].iter().enumerate() {
            self.toggle_fold(name, clicked[k]);
        }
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
        ui.weak("Render from");
        ui.scope(|ui| {
            let mut on: Vec<bool> = names.iter().map(|n| e.clouds.as_ref().is_none_or(|c| c.contains(n))).collect();
            let mut changed = false;
            for (j, n) in names.iter().enumerate() {
                ui.horizontal(|ui| {
                    changed |= ui.add_enabled(names.len() > 1, egui::Checkbox::without_text(&mut on[j])).changed();
                    ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                        if surface {
                            let mut v = e.cloud_point_sizes.iter().find(|s| &s.0 == n).map_or(DEFAULT, |s| s.1);
                            let r = ui.add_enabled(on[j], DragValue::new(&mut v).speed(0.1).suffix(" px").range(1..=9999).clamp_existing_to_range(false)).on_hover_text(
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
        let bar = Frame::NONE.fill(ui.visuals().panel_fill).inner_margin(egui::Margin::symmetric(10, 8));
        Panel::top("tabs").frame(bar).show_separator_line(false).show(ui, |ui| {
            ui.horizontal(|ui| {
                for (v, label, key) in [(View::Top, "Plan", "Ctrl+1"), (View::Side, "Elevation", "Ctrl+2")] {
                    let on = self.tab == v && !self.pano_tab;
                    if ui.add(Button::selectable(on, label).min_size(egui::vec2(130.0, ROW))).on_hover_text(key).clicked() {
                        self.show_tab(v);
                    }
                }
                if ui.add(Button::selectable(self.pano_tab, "Panorama").min_size(egui::vec2(130.0, ROW))).on_hover_text("Ctrl+3").clicked() {
                    self.show_pano_tab();
                }
                if self.pano_tab {
                    return;
                }
                ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                    if ui.button("Fit").on_hover_text("Show the whole scan.").clicked() {
                        if self.tab == View::Top { self.top.fit_view() } else { self.side.fit_view() }
                    }
                });
            });
        });
        if self.pano_tab {
            egui::CentralPanel::default().frame(Frame::NONE).show(ui, |ui| {
                if locked {
                    ui.disable();
                }
                self.pano_view(ui);
            });
            return;
        }
        egui::CentralPanel::default().frame(Frame::NONE).show(ui, |ui| {
            let scene = Scene { state: &self.s.state, selected: self.primary(), regions_of: self.selected_plan(), dark: self.dark(),
                north_deg: self.s.state.project.north_deg, loading: self.loader.is_some() };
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
        self.activity_window(ctx);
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
                let out = self.s.output_dir().map(|t| t.display().to_string()).unwrap_or_else(|| "(none)".into());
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
                    ui.label(format!("{}  -  {}", c.name, c.path));
                }
            });
        });
        self.show_info = open;

        let mut open = self.show_about;
        Window::new("About ScanArc toolkit").open(&mut open).default_pos(centre(340.0, 260.0)).resizable(false).collapsible(false).show(ctx, |ui| {
            ui.vertical_centered(|ui| {
                ui.heading("ScanArc toolkit");
                ui.label(format!("Version {}", env!("CARGO_PKG_VERSION")));
                ui.add_space(8.0);
                ui.label("Orthographic sections, plans and\n360 degree panoramas from LiDAR scans, for FreeCAD.\n\nCoordinate system: metres, Z-up.");
                ui.add_space(8.0);
                ui.label("Free software, licensed under the\nGNU Affero General Public License v3.0 or later.\nBuilt on open-source libraries.");
                ui.add_space(8.0);
                if ui.button("Third-party licences...").clicked() {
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
        let mut default_office = self.cfg.default_office.clone();
        let mut office_act = None;
        let base = self.s.toml_path.as_deref().and_then(std::path::Path::parent).map(std::path::Path::to_path_buf);
        let pos = ctx.content_rect().center() - egui::vec2(300.0, 220.0);
        Window::new("Project Settings").open(&mut open).default_size([600.0, 420.0]).default_pos(pos).collapsible(false).show(ctx, |ui| {
            ui.horizontal(|ui| {
                for (i, t) in ["Project", "Owner", "Site", "Drawing", "Settings", "Office"].iter().enumerate() {
                    if ui.add(Button::selectable(st.tab == i, *t).min_size(egui::vec2(96.0, ROW))).clicked() {
                        st.tab = i;
                    }
                }
            });
            ui.add_space(8.0);
            let p = &mut st.p;
            match st.tab {
                0 => {
                    row(ui, "Project code", "", |ui| fill(ui, text_field(&mut p.project_code).char_limit(3)));
                    for (l, v) in [("Project title", &mut p.project_title), ("Project street", &mut p.project_street), ("Project town", &mut p.project_town)] {
                        row(ui, l, "", |ui| fill(ui, text_field(v)));
                    }
                }
                1 => {
                    let tip = "Printed above the owner's name and address in the title block.";
                    row(ui, "Caption", tip, |ui| combo(ui, "caption", &mut p.owner_label, &state::OWNER_LABEL_OPTIONS));
                    for (l, v) in [("Owner name", &mut p.owner_name), ("Owner address 1", &mut p.owner_address1), ("Owner address 2", &mut p.owner_address2)] {
                        row(ui, l, "", |ui| fill(ui, text_field(v)));
                    }
                }
                2 => {
                    for (i, label) in ["E (LV95)", "N (LV95)", "Elevation"].iter().enumerate() {
                        let hint = if i == 0 { "not set, paste \"E N alt\" here" } else { "not set" };
                        let r = row(ui, label, "", |ui| fill(ui, text_field(&mut st.origin[i]).hint_text(hint)));
                        if r.lost_focus() {
                            let mut o = [p.origin_e, p.origin_n, p.origin_elevation];
                            state::apply_origin_text(&mut o, i, &st.origin[i]);
                            [p.origin_e, p.origin_n, p.origin_elevation] = o;
                            st.origin = o.map(state::fmt_origin);
                        }
                    }
                    ui.weak("The point of the building that becomes 0 / 0 in the drawings, such as the main door threshold.");
                    if let Some(c) = st.scan {
                        ui.label(format!("The scan lies around E {:.0}, N {:.0}.", c[0], c[1]));
                        if ui.button("Use the middle of the scan").clicked() {
                            (p.origin_e, p.origin_n) = (Some(c[0].round()), Some(c[1].round()));
                            st.origin = [p.origin_e, p.origin_n, p.origin_elevation].map(state::fmt_origin);
                        }
                    }
                }
                3 => {
                    row(ui, "Drawn by", "", |ui| fill(ui, text_field(&mut p.drawn_by)));
                    let bad = (!crate::app::valid_date(&p.drawn_date)).then_some(RED);
                    row(ui, "Date", "", |ui| fill(ui, text_field(&mut p.drawn_date).hint_text("dd/mm/yyyy").text_color_opt(bad)));
                    row(ui, "Type of plan", "", |ui| combo(ui, "type", &mut p.plan_type, &state::PLAN_TYPES));
                    row(ui, "Scale", "", |ui| combo(ui, "scale", &mut p.scale, &state::SCALE_OPTIONS));
                    row(ui, "Paper size", "Takes effect at the next macro export.", |ui| combo(ui, "paper", &mut p.paper_size, &state::PAPER_SIZE_OPTIONS));
                }
                5 => office_act = office_tab(ui, &mut st.p.office, &st.profiles, &mut default_office, base.as_deref()),
                _ => {
                    // shows the closest preset; an unusual value stays until changed
                    let mm = p.cell_size * 1000.0;
                    let near = state::CELL_SIZE_OPTIONS_MM.iter().min_by(|a, b| (**a as f64 - mm).abs().total_cmp(&(**b as f64 - mm).abs()));
                    let mut text = format!("{} mm", near.copied().unwrap_or(5));
                    let options: Vec<String> = state::CELL_SIZE_OPTIONS_MM.iter().map(|m| format!("{m} mm")).collect();
                    let options: Vec<&str> = options.iter().map(String::as_str).collect();
                    let tip = "Size of one pixel in every rendered image. Smaller is sharper but slower and gives bigger files.";
                    if row(ui, "Cell size", tip, |ui| combo(ui, "cell", &mut text, &options)) {
                        p.cell_size = text.trim_end_matches(" mm").parse::<f64>().unwrap_or(5.0) / 1000.0;
                    }
                    for (v, label, tip) in [
                        (&mut p.transparent_background, "Generate transparent PNG", "Render images with a see-through background instead of a solid one."),
                        (&mut p.dark_background, "Generate PNG for dark background",
                            "Checked: white lines for a dark CAD background (FreeCAD default). Unchecked: black lines for a light background."),
                        (&mut p.tile_big_png, "Create tiles for PNG",
                            "Split images too big for CAD into 5 x 5 m tiles at full resolution, instead of shrinking them into one blurrier copy."),
                    ] {
                        ui.checkbox(v, label).on_hover_text(tip);
                    }
                }
            }
            ui.add_space(12.0);
            ui.with_layout(Layout::right_to_left(Align::Min), |ui| {
                save = ui.add(primary("Save")).clicked();
                cancel = ui.button("Cancel").clicked();
            });
        });
        if open && !cancel {
            self.settings = Some(st);
        }
        if default_office != self.cfg.default_office {
            self.cfg.default_office = default_office;
            self.cfg.save();
        }
        match office_act {
            Some(OfficeAct::Template(paper)) => {
                let dir = self.cfg.last_dir.clone();
                self.pick(&format!("Title block for {paper}"), dir, crate::app::Pick::Svg, false, false, crate::app::FileAct::OfficeTemplate(paper));
            }
            Some(OfficeAct::Import) => {
                let dir = self.cfg.last_dir.clone();
                self.pick("Import an office", dir, crate::app::Pick::Toml, false, false, crate::app::FileAct::OfficeImport);
            }
            Some(OfficeAct::Export) => {
                let dir = self.cfg.last_dir.clone();
                self.pick("Export the office", dir, crate::app::Pick::Toml, true, false, crate::app::FileAct::OfficeExport);
            }
            Some(OfficeAct::SaveProfile) => {
                if let Some(st) = self.settings.as_mut() {
                    let mut o = st.p.office.clone();
                    if let Some(b) = &base {
                        for t in [&mut o.template_a3, &mut o.template_a1] {
                            if !t.is_empty() {
                                *t = b.join(&*t).to_string_lossy().into_owned();
                            }
                        }
                    }
                    match c2s::office::save_profile(&o) {
                        Ok(_) => {
                            st.profiles = c2s::office::list_profiles();
                            let n = o.name.clone();
                            self.say(format!("Saved the office \"{n}\": other projects can now choose it."), 6);
                        }
                        Err(e) => self.warn("Could not save the office", e),
                    }
                }
            }
            None => {}
        }
        if save {
            self.save_settings();
        }
    }

    /// The file chooser runs in its own window. Should it never show up
    /// (behind this window, or the desktop's file chooser service hangs),
    /// the greyed-out app must not be stuck: say so, offer Cancel.
    fn file_dialog_note(&mut self, ctx: &egui::Context) {
        let Some(t) = self.file_dialog_waiting() else { return };
        let after = std::time::Duration::from_secs(2);
        if t < after {
            ctx.request_repaint_after(after - t);
            return;
        }
        let mut cancel = false;
        Modal::new(Id::unique("file-dialog-wait")).show(ctx, |ui| {
            ui.set_max_width(460.0);
            ui.heading("Waiting for the file chooser");
            ui.add_space(6.0);
            ui.label("A file chooser window was opened. If you cannot see it, it may be behind this window.");
            ui.add_space(10.0);
            ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                cancel = ui.add(Button::new("Cancel").min_size(egui::vec2(84.0, ROW))).clicked();
            });
        });
        if cancel {
            self.cancel_file_dialog();
        }
        ctx.request_repaint_after(std::time::Duration::from_millis(500));
    }

    fn modal(&mut self, ctx: &egui::Context) {
        if self.dialogs.is_empty() {
            return self.file_dialog_note(ctx);
        }
        let Some(d) = self.dialogs.front() else { return };
        let mut chosen = None;
        // only a button closes it: a click beside it or a key does not (a
        // stray click once answered "No" to a question during a render)
        Modal::new(Id::unique("question")).show(ctx, |ui| {
            // one width for every message box: long words (paths) wrap
            // inside it instead of stretching it
            ui.set_width(460.0);
            ui.heading(&d.title);
            ui.add_space(6.0);
            ScrollArea::vertical().max_height(400.0).show(ui, |ui| ui.label(&d.text));
            ui.add_space(10.0);
            ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                for (i, (label, _)) in d.buttons.iter().enumerate().rev() {
                    let b = if i == 0 { primary(label) } else { Button::new(label.as_str()) };
                    if ui.add(b.min_size(egui::vec2(84.0, ROW))).clicked() {
                        chosen = Some(i);
                    }
                }
            });
        });
        if let Some(i) = chosen {
            self.answer(i);
        }
    }
}

enum OfficeAct {
    Template(&'static str),
    Import,
    Export,
    SaveProfile,
}

/// Project settings > Office: who makes the drawings. A saved office is
/// chosen from the list (and copied into the project); edits stay in this
/// project until "Save as office" stores them for other projects too.
fn office_tab(
    ui: &mut Ui,
    o: &mut c2s::office::Office,
    profiles: &[c2s::office::Office],
    default_office: &mut String,
    base: Option<&std::path::Path>,
) -> Option<OfficeAct> {
    let mut act = None;
    const NONE: &str = "None";
    let mut pick = if o.is_empty() { NONE.to_string() } else { o.name.clone() };
    let mut names: Vec<&str> = profiles.iter().map(|p| p.name.as_str()).collect();
    if !o.is_empty() && !names.contains(&o.name.as_str()) {
        names.push(&o.name);
    }
    names.push(NONE);
    let tip = "Your saved offices. Choosing one copies its details into this project.";
    if row(ui, "Office", tip, |ui| combo(ui, "office", &mut pick, &names)) {
        *o = if pick == NONE { Default::default() } else { profiles.iter().find(|p| p.name == pick).cloned().unwrap_or_else(|| o.clone()) };
    }
    if let Some(saved) = profiles.iter().find(|p| p.name == o.name && !o.name.is_empty()) {
        if !saved.same_details(o) {
            ui.horizontal(|ui| {
                ui.weak(format!("This project's copy differs from your saved office \"{}\".", saved.name));
                if ui.button("Use the saved one").clicked() {
                    *o = saved.clone();
                }
            });
        }
    }
    ScrollArea::vertical().max_height(330.0).show(ui, |ui| {
        for (l, v, hint) in [
            ("Name", &mut o.name, "short name, e.g. the company's"),
            ("Company", &mut o.company, ""),
            ("Contact person", &mut o.contact, "login PDF only"),
            ("Address 1", &mut o.address1, "street"),
            ("Address 2", &mut o.address2, "postcode and town"),
            ("Phone", &mut o.phone, ""),
            ("Email", &mut o.email, ""),
            ("Website", &mut o.website, "https://... (link on panorama websites)"),
        ] {
            row(ui, l, "", |ui| fill(ui, text_field(v).hint_text(hint)));
        }
        let mut lang = c2s::office::LANGUAGES.iter().find(|l| l.0 == o.language()).map(|l| l.1).unwrap_or("English").to_string();
        let langs: Vec<&str> = c2s::office::LANGUAGES.iter().map(|l| l.1).collect();
        if row(ui, "Language", "Language of the clients' login PDF.", |ui| combo(ui, "office-lang", &mut lang, &langs)) {
            o.language = c2s::office::LANGUAGES.iter().find(|l| l.1 == lang).map(|l| l.0.to_string()).unwrap_or_default();
        }
        ui.add_space(6.0);
        ui.label(RichText::new("Panorama website hosting").strong());
        row(ui, "Web address", "Where the panorama websites are reachable; each export gets its own folder below it.",
            |ui| fill(ui, text_field(&mut o.web_url).hint_text("https://example.com/panoramas")));
        row(ui, "Server folder", "The same place as a folder on the web server (absolute), for the password file.",
            |ui| fill(ui, text_field(&mut o.web_server_path).hint_text("/var/www/panoramas")));
        row(ui, "Login name", "The user name clients log in with.",
            |ui| fill(ui, text_field(&mut o.web_user).hint_text(c2s::office::DEFAULT_WEB_USER)));
        ui.add_space(6.0);
        ui.label(RichText::new("Title blocks").strong());
        for (paper, t) in [("A3", &mut o.template_a3), ("A1", &mut o.template_a1)] {
            let shown = if t.is_empty() {
                "Built-in (filled with the details above)".to_string()
            } else {
                let p = base.map(|b| b.join(&*t)).unwrap_or_else(|| std::path::PathBuf::from(t.as_str()));
                p.file_name().map(|n| n.to_string_lossy().into_owned()).unwrap_or_else(|| t.clone())
            };
            row(ui, paper, "An own SVG title block for this paper size; used at the next macro export.", |ui| {
                ui.horizontal(|ui| {
                    if ui.button("Choose...").clicked() {
                        act = Some(OfficeAct::Template(paper));
                    }
                    if !t.is_empty() && ui.button("Built-in").clicked() {
                        t.clear();
                    }
                    ui.label(shown);
                });
            });
        }
    });
    ui.add_space(6.0);
    ui.horizontal(|ui| {
        if ui.add_enabled(!o.name.is_empty(), Button::new("Save as office")).on_hover_text("Keep these details for other projects.").clicked() {
            act = Some(OfficeAct::SaveProfile);
        }
        if ui.button("Import...").on_hover_text("Add an office from a file, e.g. from a colleague.").clicked() {
            act = Some(OfficeAct::Import);
        }
        if ui.add_enabled(!o.is_empty(), Button::new("Export...")).on_hover_text("Save this office as a file to share.").clicked() {
            act = Some(OfficeAct::Export);
        }
        let mut is_default = !o.name.is_empty() && *default_office == o.name;
        let saved = profiles.iter().any(|p| p.name == o.name);
        if ui.add_enabled(saved, egui::Checkbox::new(&mut is_default, "Default for new projects"))
            .on_hover_text("New projects, and projects without an office, start with this one. Save the office first.")
            .changed()
        {
            *default_office = if is_default { o.name.clone() } else { String::new() };
        }
    });
    act
}
