//! Behaviour of the desktop app: project files, preview loading, the render
//! queue, exports, undo. Drawing is in `ui`.
//!
//! Nothing here blocks: renders and exports are subprocesses, previews and
//! file dialogs run on threads, questions are in-app dialogs that carry the
//! next step ([`Act`]) with them.

use crate::canvas::{Canvas, Draw, Ev, Key, View};
use crate::config::Config;
use crate::loader::{Counts, Loader, Msg};
use crate::proc::{last_percent, rendering_names, Cli, Proc};
use crate::theme::SystemTheme;
use c2s::session::Session;
use c2s::state::{self, CloudRef, Element, Kind, ProjectFields, Region, State};
use eframe::egui;
use serde_json::{json, Value as J};
use std::collections::{BTreeSet, HashMap, HashSet, VecDeque};
use std::path::{Path, PathBuf};
use std::sync::mpsc::{channel, Receiver};
use std::time::{Duration, Instant};

const QUEUE_DELAY: Duration = Duration::from_secs(3);
const UNDO_DELAY: Duration = Duration::from_millis(500);
const UNDO_MAX: usize = 50;

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Export {
    Dxf,
    Ifc,
    Macro,
    Images,
}

impl Export {
    fn arg(self) -> &'static str {
        match self {
            Export::Dxf => "dxf",
            Export::Ifc => "ifc",
            Export::Macro => "macro",
            Export::Images => "images",
        }
    }
    pub fn label(self) -> &'static str {
        match self {
            Export::Dxf => "DXF",
            Export::Ifc => "IFC",
            Export::Macro => "FreeCAD macro",
            Export::Images => "Images",
        }
    }
    fn suffix(self) -> &'static str {
        match self {
            Export::Dxf => ".dxf",
            Export::Ifc => ".ifc",
            Export::Macro => ".FCMacro",
            Export::Images => "_images",
        }
    }
}

/// A step that may have to wait for the user first.
#[derive(Clone, PartialEq, Debug)]
pub enum Act {
    New,
    Open,
    OpenPath(PathBuf),
    /// Save (asking where, for a new project), then go on.
    Save(Option<Box<Act>>),
    SaveAs,
    /// Go on without saving.
    Discard(Box<Act>),
    Close,
    Quit,
    QuitUnsaved,
    QuitNow,
    AddClouds,
    AddPaths(Vec<PathBuf>),
    RemoveClouds(Vec<usize>),
    Relink(Vec<usize>),
    RelinkMissing(Box<Act>),
    Regenerate,
    /// Process: only these identities, or everything.
    Generate(Vec<String>),
    Export(Export),
    /// Export after the "render first?" / overwrite questions.
    ExportChecked(Export),
    ExportRun(Export),
    EnableTiles(Box<Act>),
    DeclineTiles(Vec<String>, Option<Box<Act>>),
    /// Ask about tiles if needed, then export.
    ExportTiled(Export),
    Delete,
    /// Stop sharing the images folder with another project.
    OwnFolder,
    SiteSettings,
    CancelJob,
    CancelLoad,
    /// 360 jpgs (their folder) as a new project of their own: asks about
    /// unsaved changes, then where to save it.
    PanoProject(PathBuf),
    PanoProjectNow(PathBuf),
    /// Add clouds to a 360-jpg project: the jpgs leave the project.
    AddPathsNoPanos(Vec<PathBuf>),
    /// Process > Pause / Resume Background Work
    TogglePause,
    /// Process > Cancel Running Task: whatever runs now stops
    CancelRunning,
    /// Process > Convert Panoramas Again
    ConvertAgain,
    /// File > Update FreeCAD Tools, after the user said yes
    UpdateTools(Vec<PathBuf>, Vec<PathBuf>),
}

pub struct Dialog {
    pub title: String,
    pub text: String,
    /// (label, what happens); the last button is also Escape.
    pub buttons: Vec<(String, Option<Act>)>,
}

#[derive(Clone, PartialEq, Debug)]
pub enum FileAct {
    New,
    Open,
    Save(Option<Box<Act>>),
    SaveAs,
    AddClouds,
    Relink(Vec<usize>, Option<Box<Act>>),
    /// panoramas for the Panorama tab (an .e57, or a jpg inside a folder of them)
    Panoramas,
    /// where to save the new project for this folder of 360 jpgs
    NewPano(PathBuf),
    /// Project settings > Office: an own title block for this paper size
    OfficeTemplate(&'static str),
    OfficeImport,
    OfficeExport,
}

/// Which files a file dialog offers.
#[derive(Clone, Copy, PartialEq, Debug)]
pub enum Pick {
    Toml,
    Clouds,
    Panoramas,
    Svg,
}

/// What a file dialog should ask for.
pub struct FileReq {
    pub title: String,
    pub dir: PathBuf,
    pub kind: Pick,
    pub save: bool,
    pub multi: bool,
}

pub type FileDialog = Box<dyn Fn(FileReq) -> Receiver<Option<Vec<PathBuf>>>>;

/// The main window, as the file chooser's parent: the desktop then keeps the
/// chooser above it (on Wayland through xdg-foreign) instead of letting it
/// fall behind.
#[derive(Clone, Copy)]
pub struct ParentWindow {
    window: raw_window_handle::RawWindowHandle,
    display: raw_window_handle::RawDisplayHandle,
}

impl ParentWindow {
    pub fn of(w: &(impl raw_window_handle::HasWindowHandle + raw_window_handle::HasDisplayHandle)) -> Option<Self> {
        Some(ParentWindow { window: w.window_handle().ok()?.as_raw(), display: w.display_handle().ok()?.as_raw() })
    }
}

impl raw_window_handle::HasWindowHandle for ParentWindow {
    fn window_handle(&self) -> Result<raw_window_handle::WindowHandle<'_>, raw_window_handle::HandleError> {
        // SAFETY: the main window lives as long as the app, and so does this
        Ok(unsafe { raw_window_handle::WindowHandle::borrow_raw(self.window) })
    }
}

impl raw_window_handle::HasDisplayHandle for ParentWindow {
    fn display_handle(&self) -> Result<raw_window_handle::DisplayHandle<'_>, raw_window_handle::HandleError> {
        // SAFETY: as above
        Ok(unsafe { raw_window_handle::DisplayHandle::borrow_raw(self.display) })
    }
}

/// The desktop's own file chooser, on a thread.
pub fn system_file_dialog(ctx: &egui::Context, parent: Option<ParentWindow>) -> FileDialog {
    let ctx = ctx.clone();
    Box::new(move |r: FileReq| {
        let (tx, rx) = channel();
        let ctx = ctx.clone();
        // built here, on the window's thread; the handles never leave it
        let mut d = rfd::FileDialog::new().set_title(&r.title).set_directory(&r.dir);
        if let Some(p) = &parent {
            d = d.set_parent(p);
        }
        std::thread::spawn(move || {
            d = match r.kind {
                Pick::Clouds => d.add_filter("Point clouds", &["laz", "las", "e57", "LAZ", "LAS", "E57"]),
                Pick::Panoramas => d.add_filter("Panoramas (.e57 or 360 jpg)", &["e57", "E57", "jpg", "JPG", "jpeg", "JPEG"]),
                Pick::Toml => d.add_filter("TOML files", &["toml"]),
                Pick::Svg => d.add_filter("SVG title block", &["svg", "SVG"]),
            };
            if !r.save {
                d = d.add_filter("All files", &["*"]);
            }
            let got = match (r.save, r.multi) {
                (true, _) => d.save_file().map(|p| vec![p]),
                (false, true) => d.pick_files(),
                (false, false) => d.pick_file().map(|p| vec![p]),
            };
            let _ = tx.send(got);
            ctx.request_repaint();
        });
        rx
    })
}

#[derive(Clone, PartialEq, Debug)]
pub enum JobKind {
    Generate(Vec<String>),
    Background,
    Export(Export),
}

impl JobKind {
    fn what(&self) -> &'static str {
        match self {
            JobKind::Generate(_) => "generate",
            JobKind::Background => "background render",
            JobKind::Export(_) => "export",
        }
    }
}

pub struct Job {
    pub kind: JobKind,
    proc: Proc,
    /// 0..1 while a streaming render reports progress (the current pass)
    pub progress: Option<f32>,
    /// renders: which elements, and how far (exports: None)
    pub run: Option<crate::activity::RenderRun>,
    /// everything it printed so far (lines may arrive in pieces)
    text: String,
    pub since: Instant,
}

#[derive(Default)]
pub struct Log {
    pub text: String,
    starts: HashMap<&'static str, Instant>,
}

pub fn fmt_elapsed(d: Duration) -> String {
    let t = d.as_secs();
    match (t / 3600, t / 60 % 60, t % 60) {
        (0, 0, s) => format!("{s}s"),
        (0, m, s) => format!("{m}m {s:02}s"),
        (h, m, _) => format!("{h}h {m:02}m"),
    }
}

impl Log {
    fn start(&mut self, key: &'static str, text: &str) {
        self.starts.insert(key, Instant::now());
        self.text += &format!("\n[{}] {text}\n", now("%H:%M:%S"));
    }
    fn end(&mut self, key: &'static str, text: &str) {
        let took = self.starts.remove(key).map(|t| format!(" ({})", fmt_elapsed(t.elapsed()))).unwrap_or_default();
        self.text += &format!("\n[{}] {text}{took}\n", now("%H:%M:%S"));
    }
}

pub fn now(fmt: &str) -> String {
    jiff::Zoned::now().strftime(fmt).to_string()
}

pub fn today() -> String {
    now("%d/%m/%Y")
}

pub fn valid_date(s: &str) -> bool {
    jiff::civil::Date::strptime("%d/%m/%Y", s.trim()).is_ok()
}

/// The Project settings window's unsaved edits.
pub struct Settings {
    pub p: ProjectFields,
    pub origin: [String; 3],
    pub tab: usize,
    /// middle of a georeferenced scan (E, N)
    pub scan: Option<[f64; 2]>,
    /// the saved office profiles (Office tab)
    pub profiles: Vec<c2s::office::Office>,
}

pub struct App {
    pub ctx: egui::Context,
    pub s: Session,
    pub unsaved: bool,
    undo: Vec<State>,
    redo: Vec<State>,
    committed: State,
    commit_at: Option<Instant>,
    pub sel: Vec<Key>,
    pub cloud_sel: BTreeSet<usize>,
    pub tab: View,
    pub top: Canvas,
    pub side: Canvas,
    pub counts: Counts,
    pub loader: Option<Loader>,
    pub job: Option<Job>,
    queue_at: Option<Instant>,
    shadow: Option<PathBuf>,
    run_launch_dirty: BTreeSet<String>,
    pub pending_export: Option<Export>,
    tiling_declined: HashSet<(PathBuf, String)>,
    pub log: Log,
    /// Process was asked while the preview or panoramas worked: starts after them
    pub pending_generate: Option<Vec<String>>,
    /// finished background work since the last quiet moment, newest first
    /// (status bar, Activity panel summary)
    pub finished: VecDeque<crate::activity::Done>,
    /// nothing running or queued since then (None: busy)
    idle_since: Option<Instant>,
    /// a failure the user has not seen in the Activity panel yet
    pub unseen_failure: bool,
    pub show_activity: bool,
    /// Pause: running work is frozen where it is, nothing new starts
    pub paused: bool,
    load_since: Instant,
    pub import_since: Instant,
    pub status: Option<(String, Instant)>,
    pub dialogs: VecDeque<Dialog>,
    /// the open file dialog: its answer, what to do with it, since when
    file_rx: Option<(Receiver<Option<Vec<PathBuf>>>, FileAct, Instant)>,
    pub file_dialog: FileDialog,
    pub cli: Cli,
    pub cfg: Config,
    pub system_theme: SystemTheme,
    pub show_log: bool,
    pub show_info: bool,
    pub show_about: bool,
    pub show_licences: bool,
    pub settings: Option<Settings>,
    align_start: f64,
    /// middle of the clouds' raw bounds when they are georeferenced
    scan_centre: Option<[f64; 2]>,
    pub font_applied: Option<Option<(String, f32)>>,
    /// Theme last given to the window's title bar (drawn by winit on Wayland).
    pub frame_theme: Option<egui::Theme>,
    /// tree rename in progress: what, text
    pub renaming: Option<(Key, String)>,
    /// last duplicate-name warning shown (one per name)
    dup_warned: Option<(Key, String)>,
    pub tree_drag: Option<(Kind, usize)>,
    /// elements copied with Ctrl+C, as they were then
    pub clipboard: Vec<(Kind, Element)>,
    /// element list filter text
    pub filter: String,
    /// the local zero is far from the scan: rendering makes no sense
    bad_zero: bool,
    pub quitting: bool,
    /// pinch + file drop on Wayland
    pub extras: Option<crate::wayland::Extras>,
    title: String,
    /// the Panorama View tab is shown (instead of `tab`)
    pub pano_tab: bool,
    pub pano: crate::pano::PanoView,
    pub web: Option<crate::pano_app::WebExport>,
}

impl App {
    pub fn new(ctx: &egui::Context, cfg: Config, system_theme: SystemTheme) -> Self {
        let st = State::new(&today());
        App {
            ctx: ctx.clone(), s: Session::new(st.clone(), None), unsaved: false, undo: vec![], redo: vec![], committed: st, commit_at: None,
            sel: vec![], cloud_sel: BTreeSet::new(), tab: View::Side, top: Canvas::new(View::Top), side: Canvas::new(View::Side),
            counts: Counts::default(), loader: None, job: None, queue_at: None, shadow: None, run_launch_dirty: BTreeSet::new(),
            pending_export: None, tiling_declined: HashSet::new(), log: Log::default(), pending_generate: None, finished: VecDeque::new(), idle_since: Some(Instant::now()), unseen_failure: false, show_activity: false, paused: false, load_since: Instant::now(), import_since: Instant::now(), status: None, dialogs: VecDeque::new(), file_rx: None,
            file_dialog: system_file_dialog(ctx, None), cli: Cli::this_program(), cfg, system_theme, show_log: false, show_info: false,
            show_about: false, show_licences: false, settings: None, align_start: 0.0, scan_centre: None, font_applied: None, frame_theme: None, renaming: None, dup_warned: None, tree_drag: None, clipboard: Vec::new(), filter: String::new(),
            bad_zero: false, quitting: false, extras: None, title: String::new(),
            pano_tab: false, pano: Default::default(), web: None,
        }
    }

    // ── messages ────────────────────────────────────────────────────────

    pub fn say(&mut self, text: impl Into<String>, secs: u64) {
        self.status = Some((text.into(), Instant::now() + Duration::from_secs(secs)));
    }

    /// Pause or resume everything that runs (renders, panorama conversion,
    /// web export, preview); while paused nothing new starts.
    pub fn set_paused(&mut self, on: bool) {
        self.paused = on;
        if let Some(j) = &self.job {
            j.proc.pause(on);
        }
        if let Some(l) = &self.loader {
            l.pause(on);
        }
        self.pano.pause_import(on);
        if let Some(p) = self.web.as_ref().and_then(|w| w.proc.as_ref()) {
            p.pause(on);
        }
        if !on {
            self.kick_queue();
        }
    }

    /// Stop whatever runs now. What was out of date stays so (the next change
    /// or Render starts it again); a cancelled conversion waits for Convert
    /// Panoramas Again.
    pub fn cancel_running(&mut self) {
        if self.loader.is_some() {
            self.act(Act::CancelLoad);
        }
        if self.job.is_some() {
            self.cancel_job();
        }
        if self.pano.importing() {
            self.pano.cancel_import();
            self.finish_note("Panoramas cancelled", true);
        }
        if self.web.as_ref().is_some_and(|w| w.proc.is_some()) {
            self.web = None; // dropping the process stops it
            self.finish_note("Web export cancelled", true);
        }
        self.pending_generate = None;
        self.pending_export = None;
    }

    /// A piece of background work ended ("Rendering done"): shown on the
    /// right of the status bar until the next task, and in the Activity
    /// panel's summary once all work is done. A failure stays flagged until seen.
    pub fn finish_note(&mut self, text: impl Into<String>, ok: bool) {
        self.finish_at(text, ok, None);
    }

    /// The same, for a file written: `place` says where (relative to the
    /// project's .toml), shown in the Activity panel.
    pub fn finish_at(&mut self, text: impl Into<String>, ok: bool, place: Option<String>) {
        if !ok {
            self.unseen_failure = true;
        }
        let text = text.into();
        // the same export twice: once, the latest
        self.finished.retain(|d| d.text != text || d.place.is_none());
        self.finished.push_front(crate::activity::Done { text, ok, place });
        self.finished.truncate(12);
    }

    /// `p` relative to the project's folder (where the .toml is), for messages.
    pub fn near_toml(&self, p: &Path) -> String {
        let base = self.s.toml_path.as_deref().and_then(Path::parent);
        base.and_then(|b| p.strip_prefix(b).ok()).unwrap_or(p).display().to_string()
    }

    pub fn warn(&mut self, title: &str, text: impl Into<String>) {
        self.ask(title, text, vec![("OK", None)]);
    }

    pub fn ask(&mut self, title: &str, text: impl Into<String>, buttons: Vec<(&str, Option<Act>)>) {
        self.dialogs.push_back(Dialog {
            title: title.into(), text: text.into(), buttons: buttons.into_iter().map(|(l, a)| (l.to_string(), a)).collect(),
        });
    }

    pub fn answer(&mut self, button: usize) {
        if let Some(d) = self.dialogs.pop_front() {
            if let Some((_, Some(act))) = d.buttons.into_iter().nth(button) {
                self.act(act);
            }
        }
    }

    pub fn pick(&mut self, title: &str, dir: PathBuf, kind: Pick, save: bool, multi: bool, then: FileAct) {
        if self.file_rx.is_none() {
            self.file_rx = Some(((self.file_dialog)(FileReq { title: title.into(), dir, kind, save, multi }), then, Instant::now()));
        }
    }

    /// A file dialog was asked for this long ago and has not answered.
    pub fn file_dialog_waiting(&self) -> Option<std::time::Duration> {
        self.file_rx.as_ref().map(|f| f.2.elapsed())
    }

    /// Stop waiting for a file dialog that never showed up.
    pub fn cancel_file_dialog(&mut self) {
        self.file_rx = None;
    }

    pub fn dialog_open(&self) -> bool {
        self.file_rx.is_some() || !self.dialogs.is_empty()
    }

    // ── state changes ───────────────────────────────────────────────────

    pub fn mark_dirty(&mut self) {
        self.unsaved = true;
        self.commit_at = Some(Instant::now() + UNDO_DELAY);
    }

    fn commit_undo(&mut self) {
        self.commit_at = None;
        if self.s.state == self.committed {
            return;
        }
        let old = std::mem::replace(&mut self.committed, self.s.state.clone());
        self.undo.push(old);
        if self.undo.len() > UNDO_MAX {
            self.undo.remove(0);
        }
        self.redo.clear();
    }

    pub fn can_undo(&self) -> bool {
        !self.undo.is_empty() || self.s.state != self.committed
    }

    pub fn can_redo(&self) -> bool {
        !self.redo.is_empty()
    }

    pub fn undo(&mut self) {
        self.commit_undo();
        if let Some(st) = self.undo.pop() {
            self.redo.push(self.s.state.clone());
            self.restore(st);
        }
    }

    pub fn redo(&mut self) {
        self.commit_undo();
        if let Some(st) = self.redo.pop() {
            self.undo.push(self.s.state.clone());
            self.restore(st);
        }
    }

    fn restore(&mut self, st: State) {
        self.committed = st.clone();
        self.s.state = st;
        self.clear_selection();
        self.cloud_sel.clear();
        self.unsaved = true;
    }

    fn reset_view(&mut self) {
        self.clear_selection();
        self.cloud_sel.clear();
        self.top.clear();
        self.side.clear();
        self.undo.clear();
        self.redo.clear();
        self.committed = self.s.state.clone();
        self.commit_at = None;
        self.settings = None;
        self.status = None;
        self.scan_centre = None;
        self.bad_zero = false;
    }

    /// The one selected thing, if exactly one is selected.
    pub fn primary(&self) -> Option<Key> {
        (self.sel.len() == 1).then(|| self.sel[0]).filter(|k| self.exists(*k))
    }

    fn exists(&self, k: Key) -> bool {
        match k {
            Key::Item(kind, i) => i < self.s.state.items(kind).len(),
            Key::Region(p, r) => self.s.state.plans.get(p).is_some_and(|pl| r < pl.regions.len()),
        }
    }

    pub fn selected_plan(&self) -> Option<usize> {
        match self.primary()? {
            Key::Item(Kind::Plan, i) => Some(i),
            Key::Region(p, _) => Some(p),
            _ => None,
        }
    }

    pub fn clear_selection(&mut self) {
        self.sel.clear();
        self.renaming = None;
    }

    pub fn show_tab(&mut self, v: View) {
        self.pano_tab = false;
        if self.tab != v {
            self.tab = v;
            match v {
                View::Top => self.top.fit_view(),
                View::Side => self.side.fit_view(),
            }
        }
    }

    /// Select one element; from the list this also shows the right view.
    pub fn select(&mut self, k: Key, from_canvas: bool) {
        self.sel = vec![k];
        if !from_canvas {
            self.show_tab(match k {
                Key::Item(Kind::Plan, _) | Key::Region(..) => View::Side,
                _ => View::Top,
            });
        }
    }

    pub fn edit(&mut self, kind: Kind, index: usize, f: impl FnOnce(&mut Element)) {
        let f = |e: &mut Element| {
            f(e);
            state::keep_cuts_inside(e);
        };
        if self.s.edit(kind, index, f) {
            self.mark_dirty();
        }
    }

    pub fn edit_region(&mut self, plan: usize, index: usize, f: impl FnOnce(&mut Region)) {
        self.edit(Kind::Plan, plan, |e| {
            if let Some(r) = e.regions.get_mut(index) {
                f(r);
            }
        });
    }

    pub fn set_building(&mut self, kind: Kind, index: usize, text: &str) {
        let old = self.s.state.items(kind)[index].building.clone();
        self.s.set_building(kind, index, text);
        if old != self.s.state.items(kind)[index].building {
            self.mark_dirty();
        }
    }

    /// After a name was typed: warn once if it is taken.
    pub fn name_committed(&mut self, kind: Kind, index: usize) {
        let name = self.s.state.items(kind)[index].name.clone();
        let others = self.s.name_conflicts(kind, index, &name);
        let tag = (Key::Item(kind, index), name.clone());
        if !others.is_empty() && self.dup_warned.as_ref() != Some(&tag) {
            self.dup_warned = Some(tag);
            self.warn_duplicate(&name, &others, false);
        }
    }

    fn warn_duplicate(&mut self, name: &str, others: &[String], refused: bool) {
        let end = if refused { "The element was not renamed." } else { "Please give this element a unique name or its own Building." };
        self.warn("Duplicate name", format!(
            "The name '{name}' is already used by {}.\n\nFacades, sections and plans share their image files and FreeCAD objects, so only one of \
             them would be rendered and imported.\nThe same name is fine on different buildings: fill in a different \"Building\" for each.\n\n{end}",
            others.join(", ")
        ));
    }

    /// Double click in the tree.
    pub fn start_rename(&mut self, k: Key) {
        match k {
            Key::Item(Kind::Section, _) => {
                self.say("Section names follow their order in the list (A - A, B - B, ...). Drag a section to change its letter.", 5)
            }
            Key::Item(kind, i) => self.renaming = Some((k, self.s.state.items(kind)[i].name.clone())),
            Key::Region(p, r) => self.renaming = Some((k, self.s.state.plans[p].regions[r].name.clone())),
        }
    }

    pub fn finish_rename(&mut self) {
        let Some((k, text)) = self.renaming.take() else { return };
        let text = text.trim().to_string();
        if text.is_empty() || !self.exists(k) {
            return;
        }
        match k {
            Key::Region(p, r) => self.edit_region(p, r, |reg| reg.name = text),
            Key::Item(kind, i) => {
                let others = self.s.name_conflicts(kind, i, &text);
                if !others.is_empty() {
                    self.warn_duplicate(&text, &others, true);
                } else if self.s.state.items(kind)[i].name != text {
                    self.s.rename(kind, i, &text);
                    self.mark_dirty();
                }
            }
        }
    }

    /// Copies of the selected elements (regions are copied with their plan).
    pub fn duplicate_selected(&mut self) {
        let mut items: Vec<(Kind, usize)> = self.sel.iter().filter_map(|k| if let Key::Item(k, i) = k { Some((*k, *i)) } else { None }).collect();
        items.sort();
        items.dedup();
        let copies: Vec<Key> = items.into_iter().filter_map(|(k, i)| self.s.duplicate(k, i).map(|j| Key::Item(k, j))).collect();
        if let Some(&first) = copies.first() {
            self.mark_dirty();
            self.select(first, false);
            self.sel = copies;
        }
    }

    /// Ctrl+C: remember the selected elements as they are now. The system
    /// clipboard gets their names, so Ctrl+V pastes them only while nothing
    /// else has been copied since.
    pub fn copy_selected(&mut self) {
        let mut items: Vec<(Kind, usize)> = self.sel.iter().filter_map(|k| if let Key::Item(k, i) = k { Some((*k, *i)) } else { None }).collect();
        items.sort();
        items.dedup();
        self.clipboard = items.into_iter().filter_map(|(k, i)| Some((k, self.s.state.items(k).get(i)?.clone()))).collect();
        if !self.clipboard.is_empty() {
            self.ctx.copy_text(self.clipboard_text());
            let n = self.clipboard.len();
            self.say(format!("Copied {n} element{}. Ctrl+V pastes a copy.", if n == 1 { "" } else { "s" }), 3);
        }
    }

    /// Does the system clipboard still hold what Ctrl+C put there?
    pub fn clipboard_is(&self, text: &str) -> bool {
        !self.clipboard.is_empty() && text.trim() == self.clipboard_text()
    }

    fn clipboard_text(&self) -> String {
        let names: Vec<&str> = self.clipboard.iter().map(|(_, e)| e.name.as_str()).collect();
        format!("ScanArc toolkit elements: {}", names.join(", "))
    }

    /// Ctrl+V: add copies of the copied elements, named as Duplicate names them.
    pub fn paste(&mut self) {
        let copies: Vec<Key> = self.clipboard.clone().iter().map(|(k, e)| Key::Item(*k, self.s.paste(*k, e))).collect();
        if let Some(&first) = copies.first() {
            self.mark_dirty();
            self.select(first, false);
            self.sel = copies;
        }
    }

    pub fn reorder(&mut self, kind: Kind, from: usize, to: usize) {
        if to == from || to == from + 1 {
            return;
        }
        if let Some(i) = self.s.reorder(kind, from, to) {
            self.mark_dirty();
            self.select(Key::Item(kind, i), false);
        }
    }

    fn delete_selected(&mut self) {
        let items: Vec<(Kind, usize)> = self.sel.iter().filter_map(|k| if let Key::Item(k, i) = k { Some((*k, *i)) } else { None }).collect();
        let regions: Vec<(usize, usize)> = self.sel.iter().filter_map(|k| if let Key::Region(p, r) = k { Some((*p, *r)) } else { None }).collect();
        self.s.delete(&items, &regions);
        self.clear_selection();
        self.mark_dirty();
    }

    pub fn ask_delete(&mut self) {
        self.sel = std::mem::take(&mut self.sel).into_iter().filter(|k| self.exists(*k)).collect();
        let text = match self.sel.as_slice() {
            [] => return,
            [Key::Item(k, i)] => format!("Delete '{}'?", self.s.state.items(*k)[*i].name),
            [Key::Region(p, r)] => format!("Delete '{}'?", self.s.state.plans[*p].regions[*r].name),
            v => format!("Delete {} selected items?", v.len()),
        };
        self.ask("Delete", text, vec![("Delete", Some(Act::Delete)), ("Cancel", None)]);
    }

    // ── canvas ──────────────────────────────────────────────────────────

    pub fn start_draw(&mut self, what: Draw) {
        self.top.cancel_draw();
        self.side.cancel_draw();
        if what == Draw::Plan {
            self.show_tab(View::Side);
            self.side.start_draw(what);
            self.say("Drag in the elevation view to define a plan band.", 4);
        } else {
            self.show_tab(View::Top);
            self.top.start_draw(what);
            let n = match what {
                Draw::Facade => "facade",
                Draw::Section => "section",
                _ => "region",
            };
            self.say(format!("Drag in the plan view to draw a new {n}."), 4);
        }
    }

    pub fn canvas_event(&mut self, ev: Ev) {
        match ev {
            Ev::Select(k) => self.select(k, true),
            Ev::Vertical { kind, index, p1, p2, front, back } => self.edit(kind, index, |e| {
                (e.p1, e.p2) = (p1, p2);
                if kind == Kind::Section {
                    (e.w_front, e.w_back) = (Some(front), Some(back));
                }
            }),
            Ev::PlanZ { index, z_bottom, z_top } => self.edit(Kind::Plan, index, |e| (e.z_bottom, e.z_top) = (z_bottom, z_top)),
            Ev::Region { plan, index, p1, p2, angle } => {
                self.edit_region(plan, index, |r| (r.p1, r.p2, r.angle_deg) = (p1, p2, angle))
            }
            Ev::RegionZ { plan, index, z_bottom, z_top } => {
                self.edit_region(plan, index, |r| (r.z_bottom, r.z_top) = (z_bottom, z_top))
            }
            Ev::PlanCut { index, z } => self.edit(Kind::Plan, index, |e| e.cut_z = Some(z)),
            Ev::RegionCut { plan, index, z } => self.edit_region(plan, index, |r| r.cut_z = Some(z)),
            Ev::Reverse(kind, index) => {
                self.edit(kind, index, |e| std::mem::swap(&mut e.p1, &mut e.p2));
                self.select(Key::Item(kind, index), true);
            }
            Ev::Drawn { what: Draw::Region, p1, p2 } => self.region_drawn(p1, p2),
            Ev::Drawn { what, p1, p2 } => {
                let kind = if what == Draw::Section { Kind::Section } else { Kind::Facade };
                let items = self.s.state.items(kind);
                let name = if kind == Kind::Section {
                    state::section_letter_name(items.len())
                } else {
                    state::unique_name(items.iter().map(|e| e.name.as_str()), "new_facade")
                };
                let mut e = Element::new(&name);
                (e.p1, e.p2, e.include_layout) = (p1, p2, true);
                if kind == Kind::Section {
                    (e.w_front, e.w_back) = (Some(2.0), Some(0.0));
                    e.render_mode = Some("xray".into());
                } else {
                    e.w_front = Some(1.0);
                    e.render_mode = Some("surface".into());
                }
                self.add(kind, e);
            }
            Ev::DrawnPlan { z_bottom, z_top } => {
                let mut e = Element::new(&state::unique_name(self.s.state.plans.iter().map(|e| e.name.as_str()), "new_plan"));
                (e.z_bottom, e.z_top, e.include_layout) = (z_bottom, z_top, true);
                e.render_mode = Some("xray".into());
                state::add_cut_lines(&mut e);
                self.add(Kind::Plan, e);
            }
            Ev::Align(a) => self.align_to(a),
        }
    }

    fn add(&mut self, kind: Kind, e: Element) {
        let i = self.s.add(kind, e);
        self.mark_dirty();
        self.select(Key::Item(kind, i), true);
    }

    fn region_drawn(&mut self, p1: [f64; 2], p2: [f64; 2]) {
        let Some(plan) = self.selected_plan() else {
            self.say("Select a plan first, then Add region.", 4);
            return;
        };
        let pl = &self.s.state.plans[plan];
        let name = state::unique_name(pl.regions.iter().map(|r| r.name.as_str()), "new_region");
        let (z_bottom, z_top) = (pl.z_bottom, pl.z_top);
        let r = Region { name, p1, p2, z_bottom, z_top, angle_deg: 0.0, cut_z: Some((z_bottom + z_top) / 2.0) };
        self.edit(Kind::Plan, plan, |e| e.regions.push(r));
        let last = self.s.state.plans[plan].regions.len() - 1;
        self.select(Key::Region(plan, last), true);
    }

    // ── align to building axes ──────────────────────────────────────────

    pub fn toggle_align(&mut self) {
        if self.top.align.is_some() {
            self.end_align();
            self.say("Alignment cancelled.", 3);
            return;
        }
        if !self.top.has_image() {
            self.say("Load a point cloud preview first (Add point cloud).", 4);
            return;
        }
        self.align_start = self.s.state.project.north_deg;
        self.show_tab(View::Top);
        self.top.cancel_draw();
        self.top.align = Some(self.align_start);
        self.say("Drag the round handle (or type an angle) to turn the preview, then click Align, or Reset for north-up.", 6);
    }

    pub fn align_to(&mut self, angle: f64) {
        self.top.align = Some(angle);
        self.top.rotation = angle - self.align_start;
    }

    fn end_align(&mut self) {
        self.top.align = None;
        self.top.rotation = 0.0;
    }

    /// Commit an orientation and re-render the preview.
    pub fn commit_align(&mut self, angle: f64, reset: bool) {
        self.top.align = None; // the preview stays turned until the new one is ready
        self.s.state.project.north_deg = angle;
        self.mark_dirty();
        self.s.enqueue_all();
        if self.s.element_ids().is_empty() {
            let v = if reset { "Reset to north-up" } else { "Aligned" };
            self.say(format!("{v} (north = {angle:.2} deg)."), 5);
        } else {
            let v = if reset { "Orientation reset to north-up" } else { "Project aligned" };
            self.say(format!("{v}. Existing facades, sections and plans may no longer be in the right place. Re-pick as needed."), 8);
        }
        self.loader = None;
        self.reload_preview();
    }

    fn reload_preview(&mut self) {
        if !self.s.state.clouds.is_empty() && self.s.missing_clouds().is_empty() {
            self.start_load();
        } else {
            self.top.rotation = 0.0;
        }
    }

    // ── project files ───────────────────────────────────────────────────

    /// Run `then` now, or after asking about unsaved changes.
    fn guard_unsaved(&mut self, question: &str, then: Act) {
        if !self.unsaved {
            self.act(Act::Discard(Box::new(then)));
            return;
        }
        self.ask("Unsaved changes", question, vec![
            ("Save", Some(Act::Save(Some(Box::new(Act::Discard(Box::new(then.clone()))))))),
            ("Discard", Some(Act::Discard(Box::new(then)))),
            ("Cancel", None),
        ]);
    }

    pub fn act(&mut self, a: Act) {
        match a {
            Act::New => {
                let dir = self.cfg.last_dir.clone();
                self.pick("New project", dir, Pick::Toml, true, false, FileAct::New);
            }
            Act::Open => self.guard_unsaved("Save before opening?", Act::Open),
            Act::OpenPath(p) => self.guard_unsaved("Save before opening?", Act::OpenPath(p)),
            Act::Close => self.guard_unsaved("Save before closing?", Act::Close),
            Act::Discard(then) => self.discard(*then),
            Act::Save(then) => {
                if self.s.toml_path.is_none() {
                    let dir = self.cfg.last_dir.clone();
                    self.pick("Save project", dir, Pick::Toml, true, false, FileAct::Save(then));
                } else if self.write_project() {
                    if let Some(t) = then {
                        self.act(*t);
                    }
                }
            }
            Act::SaveAs => {
                let dir = self.s.toml_path.as_deref().and_then(Path::parent).map(Path::to_path_buf).unwrap_or(self.cfg.last_dir.clone());
                self.pick("Save project as", dir, Pick::Toml, true, false, FileAct::SaveAs);
            }
            // a running render is simply stopped: only unsaved edits ask
            Act::Quit => self.act(Act::QuitUnsaved),
            Act::QuitUnsaved => self.guard_unsaved("Save before closing?", Act::QuitNow),
            Act::QuitNow => self.quit(),
            Act::AddClouds => {
                let dir = self.s.toml_path.as_deref().and_then(Path::parent).map(Path::to_path_buf).unwrap_or(self.cfg.last_dir.clone());
                self.pick("Add point cloud", dir, Pick::Clouds, false, true, FileAct::AddClouds);
            }
            Act::AddPaths(p) => self.add_clouds(p),
            Act::AddPathsNoPanos(p) => {
                self.s.state.project.panoramas.clear();
                self.mark_dirty();
                self.add_clouds(p);
            }
            Act::PanoProject(dir) => self.guard_unsaved("Save before opening the panoramas?", Act::PanoProjectNow(dir)),
            Act::PanoProjectNow(dir) => {
                let at = dir.parent().map(Path::to_path_buf).unwrap_or(self.cfg.last_dir.clone());
                self.pick("New project for the panoramas", at, Pick::Toml, true, false, FileAct::NewPano(dir));
            }
            Act::RemoveClouds(v) => self.remove_clouds(&v),
            Act::Relink(v) => self.ask_relink(v, None),
            Act::RelinkMissing(then) => {
                if let Some(&i) = self.s.missing_clouds().first() {
                    self.ask_relink(vec![i], Some(then));
                } else {
                    self.act(*then);
                }
            }
            Act::Regenerate => self.regenerate(),
            Act::Generate(only) => self.generate(only),
            Act::Export(k) => self.export(k),
            Act::ExportChecked(k) => self.export_checked(k),
            Act::ExportRun(k) => self.export_run(k),
            Act::ExportTiled(k) => self.offer_tiling(Act::ExportRun(k), Some(Act::ExportRun(k))),
            Act::EnableTiles(then) => {
                self.s.state.project.tile_big_png = true;
                if let Some(st) = &mut self.settings {
                    st.p.tile_big_png = true;
                }
                self.mark_dirty();
                if self.write_project() {
                    self.say("\"Create tiles for PNG\" enabled: oversized images are exported as lossless 5 x 5 m tiles.", 6);
                    self.act(*then);
                }
            }
            Act::DeclineTiles(names, then) => {
                if let Some(p) = self.s.toml_path.clone() {
                    self.tiling_declined.extend(names.into_iter().map(|n| (p.clone(), n)));
                }
                if let Some(t) = then {
                    self.act(*t);
                }
            }
            Act::Delete => self.delete_selected(),
            Act::OwnFolder => {
                self.cancel_background();
                let old = self.s.output_dir();
                self.s.claim_own_files(old.as_deref());
                if self.write_project() {
                    let (out, name) = (self.s.state.project.output_dir.clone(), self.s.state.project.name.clone());
                    for st in self.undo.iter_mut().chain(self.redo.iter_mut()) {
                        st.project.output_dir = out.clone();
                        st.project.name = name.clone();
                    }
                    self.after_new_folder();
                }
            }
            Act::SiteSettings => {
                self.open_settings();
                if let Some(s) = &mut self.settings {
                    s.tab = 2;
                }
            }
            Act::CancelJob => self.cancel_job(),
            Act::TogglePause => self.set_paused(!self.paused),
            Act::CancelRunning => self.cancel_running(),
            Act::UpdateTools(dirs, mods) => self.update_tools(&dirs, &mods),
            Act::ConvertAgain => match self.pano.convert_again() {
                Ok(()) => self.pano_tab = true,
                Err(e) => self.warn("Convert panoramas again", e),
            },
            Act::CancelLoad => {
                self.loader = None;
                self.top.rotation = 0.0;
                self.finish_note("Preview cancelled", true);
                self.kick_queue();
            }
        }
    }

    /// Unsaved changes are dealt with: really do it.
    fn discard(&mut self, a: Act) {
        match a {
            Act::Open => {
                let dir = self.cfg.last_dir.clone();
                self.pick("Open project", dir, Pick::Toml, false, false, FileAct::Open);
            }
            Act::OpenPath(p) => self.load_project(&p),
            Act::Close => {
                self.shutdown_work();
                self.s = Session::new(State::new(&today()), None);
                self.counts.clear();
                self.unsaved = false;
                self.reset_view();
                self.say("Project closed", 3);
            }
            other => self.act(other),
        }
    }

    fn remember_dir(&mut self, file: &Path) {
        if let Some(d) = file.parent().filter(|d| !d.as_os_str().is_empty()) {
            self.cfg.last_dir = d.to_path_buf();
        }
    }

    fn file_chosen(&mut self, then: FileAct, got: Vec<PathBuf>) {
        let Some(first) = got.first().cloned() else { return };
        self.remember_dir(&first);
        match then {
            FileAct::New => {
                let p = state::ensure_toml_suffix(&first);
                self.shutdown_work();
                let mut st = State::new(&today());
                st.project.name = stem(&p);
                self.s = Session::new(st, Some(p));
                self.s.claim_own_files(None);
                self.reset_view();
                self.unsaved = true;
                self.default_office();
            }
            FileAct::Open => self.load_project(&first),
            FileAct::Save(next) => {
                self.s.toml_path = Some(state::ensure_toml_suffix(&first));
                self.s.claim_own_files(None);
                if self.write_project() {
                    if let Some(n) = next {
                        self.act(*n);
                    }
                }
            }
            FileAct::SaveAs => self.save_as(&state::ensure_toml_suffix(&first)),
            FileAct::AddClouds => self.add_clouds(got),
            FileAct::Relink(which, next) => self.relink(&which, &first, next),
            FileAct::Panoramas => self.panoramas_chosen(&first),
            FileAct::NewPano(dir) => {
                self.file_chosen(FileAct::New, got);
                self.s.state.project.panoramas = self.s.store_cloud_path(&dir);
                self.write_project();
                self.pano_tab = true;
            }
            FileAct::OfficeTemplate(paper) => {
                if let Some(st) = self.settings.as_mut() {
                    let t = if paper == "A1" { &mut st.p.office.template_a1 } else { &mut st.p.office.template_a3 };
                    *t = first.to_string_lossy().into_owned();
                }
            }
            FileAct::OfficeImport => match c2s::office::read_file(&first).and_then(|o| c2s::office::save_profile(&o).map(|_| o)) {
                Ok(o) => {
                    if let Some(st) = self.settings.as_mut() {
                        st.profiles = c2s::office::list_profiles();
                        st.p.office = o.clone();
                    }
                    self.say(format!("Imported the office \"{}\": it is now in your saved offices.", o.name), 6);
                }
                Err(e) => self.warn("Could not import the office", e),
            },
            FileAct::OfficeExport => {
                let Some(st) = self.settings.as_ref() else { return };
                let mut o = st.p.office.clone();
                if let Some(base) = self.s.toml_path.as_deref().and_then(Path::parent) {
                    for t in [&mut o.template_a3, &mut o.template_a1] {
                        if !t.is_empty() {
                            *t = base.join(&*t).to_string_lossy().into_owned();
                        }
                    }
                }
                let file = if first.to_string_lossy().ends_with(".toml") { first.clone() } else { first.with_file_name(c2s::office::profile_file_name(&o.name)) };
                match c2s::office::write_file(&o, &file) {
                    Ok(()) => self.say(format!("Exported the office to {}", file.display()), 6),
                    Err(e) => self.warn("Could not export the office", e),
                }
            }
        }
    }

    /// A project without an office gets the default one (Project settings >
    /// Office), as an unsaved change: the file is only written on Save.
    fn default_office(&mut self) {
        if !self.s.state.project.office.is_empty() || self.cfg.default_office.is_empty() {
            return;
        }
        let Some(o) = c2s::office::find_profile(&self.cfg.default_office) else { return };
        match self.s.apply_office(&o) {
            Ok(()) => {
                self.mark_dirty();
                self.say(format!("Office \"{}\" added to this project (your default office). Save to keep it.", o.name), 8);
            }
            Err(e) => self.warn("Could not add the default office", e),
        }
    }

    /// Save a copy and go on in it, with its own images and exports.
    fn save_as(&mut self, toml: &Path) {
        let same = self.s.toml_path.as_deref().is_some_and(|p| c2s::project::py_resolve(p) == c2s::project::py_resolve(toml));
        if same {
            self.write_project();
            return;
        }
        if self.busy_foreground() {
            self.say("Wait for the running job to finish before saving a copy.", 6);
            return;
        }
        self.shutdown_work(); // a running batch belongs to the old project
        self.s.rendering = false;
        let back = std::mem::take(&mut self.s.inflight);
        self.s.dirty.extend(back);
        self.commit_undo();
        let (old_state, old_path) = (self.s.state.clone(), self.s.toml_path.clone());
        self.s.move_to(toml);
        if !self.write_project() {
            self.s.state = old_state;
            self.s.toml_path = old_path;
            return;
        }
        // undo must not bring back the old project's folder
        let mut history = std::mem::take(&mut self.undo);
        let mut redo = std::mem::take(&mut self.redo);
        for st in history.iter_mut().chain(redo.iter_mut()) {
            let mut old = Session::new(std::mem::replace(st, State::new(&today())), old_path.clone());
            let clouds = old.cloud_paths();
            old.state.project.output_dir = self.s.state.project.output_dir.clone();
            old.state.project.files = self.s.state.project.files.clone();
            old.state.project.name = self.s.state.project.name.clone();
            for (c, p) in old.state.clouds.iter_mut().zip(clouds) {
                c.path = self.s.store_cloud_path(&p);
            }
            *st = old.state;
        }
        (self.undo, self.redo) = (history, redo);
        self.after_new_folder();
    }

    /// The images folder changed: the state is the new starting point, every
    /// image is missing, and so is the stored preview.
    fn after_new_folder(&mut self) {
        self.committed = self.s.state.clone();
        for id in self.s.stale_names() {
            self.s.enqueue(&id);
        }
        if !self.s.state.clouds.is_empty() {
            self.regenerate();
        }
    }

    /// Write the TOML. False (with a message) if that failed.
    pub fn write_project(&mut self) -> bool {
        let Some(p) = self.s.toml_path.clone() else { return false };
        if self.s.state.project.name.is_empty() {
            self.s.state.project.name = stem(&p);
        }
        if let Err(e) = state::save(&self.s.state, &p) {
            self.warn("Could not save", format!("{}\n\n{e}", p.display()));
            return false;
        }
        self.unsaved = false;
        self.say(format!("Saved {}", state::file_name(&p)), 3);
        self.migrate_folders();
        self.kick_queue();
        true
    }

    /// An old project (renders in `sections`, exports beside the TOML, converted
    /// panoramas beside the .e57) moves into "<stem> ScanArc toolkit" once, on
    /// save, while nothing is writing into those folders.
    fn migrate_folders(&mut self) {
        let Some(toml) = self.s.toml_path.clone() else { return };
        if !self.s.state.project.files.is_empty() || self.job.is_some() || self.loader.is_some() || self.s.rendering || !self.s.inflight.is_empty()
            || self.pano.importing() || self.web.is_some()
        {
            return;
        }
        let panos = self.project_panoramas();
        let keep = self.s.shares_images_with().is_some();
        let had_meta = self.s.output_dir().is_some_and(|d| d.join("sections.json").is_file());
        let log = c2s::folders::migrate(&mut self.s.state, &toml, panos.as_deref(), keep);
        if let Err(e) = state::save(&self.s.state, &toml) {
            self.warn("Could not save", format!("{}\n\n{e}", toml.display()));
            return;
        }
        let (files, out) = (self.s.state.project.files.clone(), self.s.state.project.output_dir.clone());
        for st in self.undo.iter_mut().chain(self.redo.iter_mut()).chain(std::iter::once(&mut self.committed)) {
            st.project.files = files.clone();
            st.project.output_dir = out.clone();
        }
        self.log.text += &format!("\nProject files moved into {files}:\n{}\n", log.join("\n"));
        if log.is_empty() {
            return;
        }
        if had_meta {
            // the macro holds the images' absolute paths
            self.act(Act::ExportRun(Export::Macro));
        }
        self.warn("Project files moved", format!(
            "Renders, exports and converted panoramas of this project now live in the folder \"{files}\" next to {} \
             (CAD, Renders, Panoramas, Screenshots, Web).\n\nThe FreeCAD macro was written again into {files}/CAD: run it once in \
             FreeCAD so your drawing finds the images at their new place. Your .FCStd files were not moved.",
            state::file_name(&toml)
        ));
    }

    pub fn load_project(&mut self, path: &Path) {
        // absolute, so renders don't depend on the working folder
        let path = std::path::absolute(path).unwrap_or_else(|_| path.to_path_buf());
        let st = match state::load(&path, &today()) {
            Ok(s) => s,
            Err(e) => {
                self.warn("Error loading project", format!("{}\n\n{e}", path.display()));
                return;
            }
        };
        self.shutdown_work();
        self.s = Session::new(st, Some(path.clone()));
        self.reset_view();
        self.unsaved = false;
        self.remember_dir(&path);
        if self.s.renumber() {
            self.mark_dirty();
        }
        for id in self.s.stale_names() {
            self.s.enqueue(&id);
        }
        if let Some(other) = self.s.shares_images_with() {
            let text = format!(
                "{} keeps its images in the same folder as {other}, so each project overwrites the other's images.\n\nGive this project a folder of its own? \
                 Its images are then rendered again; {other} stays as it is.",
                state::file_name(&path)
            );
            self.ask("Shared images folder", text, vec![("Own folder", Some(Act::OwnFolder)), ("Keep sharing", None)]);
        }
        self.default_office();
        if self.s.state.clouds.is_empty() {
            return;
        }
        let label = self.cloud_label();
        if self.load_cached_preview() {
            self.say(format!("Loaded cached preview for {label}"), 4);
            return;
        }
        let missing = self.s.missing_clouds();
        if missing.is_empty() {
            self.start_load();
        } else {
            let list: Vec<String> = missing.iter().map(|&i| self.s.resolve_cloud(&self.s.state.clouds[i].path).display().to_string()).collect();
            self.warn("Cloud not found", format!(
                "These project clouds were not found:\n  {}\n\nRight-click a cloud in the Clouds panel and choose Re-link... to locate them.",
                list.join("\n  ")
            ));
        }
    }

    fn shutdown_work(&mut self) {
        self.job = None; // kills the whole process group
        self.loader = None;
        self.queue_at = None;
        self.pending_export = None;
        self.end_align();
        if let Some(p) = self.shadow.take() {
            let _ = std::fs::remove_file(p);
        }
    }

    fn quit(&mut self) {
        self.shutdown_work();
        self.cfg.save();
        self.quitting = true;
        self.ctx.send_viewport_cmd(egui::ViewportCommand::Close);
    }

    /// The window's close button: take over unless already cleared to quit.
    pub fn close_requested(&mut self) {
        if !self.quitting {
            self.ctx.send_viewport_cmd(egui::ViewportCommand::CancelClose);
            if self.dialogs.is_empty() {
                self.act(Act::Quit);
            }
        }
    }

    pub fn dropped(&mut self, files: Vec<PathBuf>) {
        let ext = |p: &Path| p.extension().map(|e| e.to_string_lossy().to_lowercase()).unwrap_or_default();
        if let Some(t) = files.iter().find(|p| ext(p) == "toml") {
            self.act(Act::OpenPath(t.clone()));
            return;
        }
        let clouds: Vec<PathBuf> = files.into_iter().filter(|p| state::CLOUD_SUFFIXES.contains(&ext(p).as_str())).collect();
        if !clouds.is_empty() {
            self.act(Act::AddPaths(clouds));
        }
    }

    // ── clouds ──────────────────────────────────────────────────────────

    fn cloud_label(&self) -> String {
        match self.s.state.clouds.as_slice() {
            [c] => state::file_name(Path::new(&c.path)),
            v => format!("{} clouds", v.len()),
        }
    }

    fn add_clouds(&mut self, paths: Vec<PathBuf>) {
        let Some(first) = paths.first().cloned() else { return };
        self.remember_dir(&first);
        // 360 jpgs are a project of their own, never mixed with clouds
        if self.s.panorama_path().is_some_and(|p| !c2s::pano::source::is_e57(&p)) {
            let text = "This project shows 360 jpg photos. Point clouds and 360 jpgs are not loaded together.\n\n\
                        Adding the point cloud removes the 360 photos from this project (the files themselves are untouched).";
            self.ask("Add point cloud", text, vec![("Add cloud", Some(Act::AddPathsNoPanos(paths))), ("Cancel", None)]);
            return;
        }
        if self.s.toml_path.is_none() {
            self.act(Act::Save(Some(Box::new(Act::AddPaths(paths)))));
            return;
        }
        // before anything is added or saved, so a refused cloud leaves no trace
        let mut all = self.s.cloud_paths();
        all.extend(paths.iter().cloned());
        if let Some(m) = c2s::preview::frame_mismatch(&c2s::preview::cloud_boxes(&all)) {
            self.warn("Cloud coordinate mismatch", format!("{m}. This cloud was NOT added."));
            return;
        }
        let mut added = 0;
        for p in paths {
            let stored = self.s.store_cloud_path(&p);
            if self.s.state.clouds.iter().any(|c| c.path == stored) {
                continue;
            }
            let name = state::unique_name(self.s.state.clouds.iter().map(|c| c.name.as_str()), &state::file_name(&p));
            self.s.state.clouds.push(CloudRef { name, path: stored });
            added += 1;
        }
        if added > 0 {
            self.clouds_changed();
        }
    }

    /// The set of clouds or their files changed.
    fn clouds_changed(&mut self) {
        self.cancel_background();
        self.mark_dirty();
        if self.write_project() {
            self.loader = None;
            self.regenerate();
        }
    }

    pub fn ask_remove_clouds(&mut self) {
        let v: Vec<usize> = self.cloud_sel.iter().copied().filter(|&i| i < self.s.state.clouds.len()).collect();
        if !v.is_empty() {
            let text = format!("Remove {} cloud(s)?\n\nThis only removes them from the project; the files themselves are untouched.", v.len());
            self.ask("Remove", text, vec![("Remove", Some(Act::RemoveClouds(v))), ("Cancel", None)]);
        }
    }

    fn remove_clouds(&mut self, which: &[usize]) {
        let gone: Vec<String> = which.iter().filter_map(|&i| self.s.state.clouds.get(i)).map(|c| c.name.clone()).collect();
        self.cloud_sel.clear();
        self.s.state.clouds.retain(|c| !gone.contains(&c.name));
        for k in Kind::ALL {
            for e in self.s.state.items_mut(k) {
                if let Some(c) = &mut e.clouds {
                    c.retain(|n| !gone.contains(n));
                    if c.is_empty() {
                        e.clouds = None;
                    }
                }
            }
        }
        if self.s.state.clouds.is_empty() {
            self.cancel_background();
            self.loader = None;
            self.mark_dirty();
            self.top.clear();
            self.side.clear();
            self.say("No clouds", 3);
        } else {
            self.clouds_changed();
        }
    }

    fn ask_relink(&mut self, which: Vec<usize>, then: Option<Box<Act>>) {
        let Some(c) = which.first().and_then(|&i| self.s.state.clouds.get(i)) else { return };
        let cur = self.s.resolve_cloud(&c.path);
        let dir = cur.parent().filter(|d| d.exists()).map(Path::to_path_buf)
            .or_else(|| self.s.toml_path.as_deref().and_then(Path::parent).map(Path::to_path_buf)).unwrap_or(self.cfg.last_dir.clone());
        let title = if which.len() > 1 {
            format!("Re-link '{}': the chosen folder is reused for the rest", c.name)
        } else {
            format!("Re-link cloud '{}'", c.name)
        };
        self.pick(&title, dir, Pick::Clouds, false, false, FileAct::Relink(which, then));
    }

    /// The first cloud gets `file`; the others the file of their own name in
    /// the same folder, where there is one.
    fn relink(&mut self, which: &[usize], file: &Path, then: Option<Box<Act>>) {
        self.cancel_background();
        let mut missing = Vec::new();
        for (n, &i) in which.iter().enumerate() {
            let Some(c) = self.s.state.clouds.get(i) else { continue };
            let old = self.s.resolve_cloud(&c.path);
            let new = if n == 0 { file.to_path_buf() } else { file.with_file_name(state::file_name(&old)) };
            if new.exists() {
                self.counts.forget(&old);
                self.counts.forget(&new);
                self.s.state.clouds[i].path = self.s.store_cloud_path(&new);
            } else {
                missing.push(c.name.clone());
            }
        }
        self.mark_dirty();
        if !missing.is_empty() {
            let shown: Vec<String> = missing.iter().take(20).map(|n| format!("- {n}")).collect();
            let more = if missing.len() > 20 { format!("\n... and {} more", missing.len() - 20) } else { String::new() };
            self.warn("Some files not found", format!("No matching file found in that folder for:\n{}{more}", shown.join("\n")));
        }
        self.say(format!("Re-linked {} of {} cloud(s)", which.len() - missing.len(), which.len()), 5);
        match then {
            Some(t) => self.act(*t),
            None => self.clouds_changed(),
        }
    }

    /// True if every cloud file exists; otherwise offers to re-link, after
    /// which `then` runs again.
    fn clouds_present(&mut self, then: Act) -> bool {
        let missing = self.s.missing_clouds();
        if missing.is_empty() {
            return true;
        }
        let list: Vec<String> = missing.iter().map(|&i| {
            let c = &self.s.state.clouds[i];
            format!("- {}: {}", c.name, self.s.resolve_cloud(&c.path).display())
        }).collect();
        self.ask("Point cloud(s) not found", format!(
            "These point cloud files could not be found:\n\n{}\n\nWould you like to re-link them now?", list.join("\n")
        ), vec![("Re-link...", Some(Act::RelinkMissing(Box::new(then)))), ("Cancel", None)]);
        false
    }

    // ── preview ─────────────────────────────────────────────────────────

    fn regenerate(&mut self) {
        if self.s.state.clouds.is_empty() {
            self.warn("No cloud", "Add a point cloud first.");
        } else if self.s.toml_path.is_none() {
            self.act(Act::Save(Some(Box::new(Act::Regenerate))));
        } else if self.clouds_present(Act::Regenerate) && self.write_project() {
            self.start_load();
        }
    }

    fn start_load(&mut self) {
        if self.loader.is_some() {
            self.say("A preview is already loading...", 3);
            return;
        }
        let paths = self.s.cloud_paths();
        let boxes = c2s::preview::cloud_boxes(&paths);
        if let Some(m) = c2s::preview::frame_mismatch(&boxes) {
            self.top.rotation = 0.0;
            self.warn("Cloud coordinate mismatch", format!(
                "{m}. In the Clouds panel, right-click whichever of the two doesn't belong in this project and choose Remove."
            ));
            return;
        }
        let geo = c2s::preview::georeferenced(&boxes);
        let merged = c2s::preview::merged(&boxes);
        self.scan_centre = merged.filter(|_| geo).map(|b| [(b[0] + b[2]) / 2.0, (b[1] + b[3]) / 2.0]);
        let p = &self.s.state.project;
        if geo && (p.origin_e.is_none() || p.origin_n.is_none()) {
            self.top.rotation = 0.0;
            self.ask_zero("This point cloud is georeferenced (CH1903+/LV95). Choose the local zero of the project, such as the main door threshold: it \
                becomes 0 / 0 in the drawings.".into());
            return;
        }
        let t = c2s::project::world_transform([p.origin_e, p.origin_n, p.origin_elevation], p.north_deg, geo);
        if let Some(m) = c2s::project::far_zero(merged, &t).filter(|_| geo) {
            self.top.rotation = 0.0;
            self.bad_zero = true;
            self.ask_zero(m);
            return;
        }
        self.bad_zero = false;
        self.s.forget_empty();
        // a running batch renders the old state anyway
        self.cancel_background();
        let label = self.cloud_label();
        self.load_since = Instant::now();
        let ctx = self.ctx.clone();
        self.loader = Some(Loader::start(paths, t, label, move || ctx.request_repaint()));
    }

    /// The local zero is missing or can't be right.
    fn ask_zero(&mut self, text: String) {
        self.ask("Local zero", text, vec![("Open Site settings", Some(Act::SiteSettings)), ("Later", None)]);
    }

    fn poll_loader(&mut self) {
        while let Some(l) = &mut self.loader {
            let Ok(m) = l.rx.try_recv() else { return };
            match m {
                Msg::Progress(f) => l.progress = f,
                Msg::Ready(p) => {
                    self.loader = None;
                    self.finish_note("Preview done", true);
                    self.save_preview(&p);
                    let p = *p;
                    self.top.set_image(p.top, p.top_bounds);
                    self.side.set_image(p.side, p.side_bounds);
                    self.kick_queue();
                }
                Msg::Error(e) => {
                    self.loader = None;
                    self.top.rotation = 0.0;
                    self.finish_note("Preview failed", false);
                    self.warn("Cloud load error", e);
                    self.kick_queue();
                }
            }
        }
    }

    fn preview_files(&self) -> Option<[PathBuf; 3]> {
        let d = self.s.output_dir()?;
        Some([d.join("preview_top.png"), d.join("preview_side.png"), d.join("preview_meta.json")])
    }

    fn origin_key(&self) -> J {
        let p = &self.s.state.project;
        json!([p.origin_e, p.origin_n, p.origin_elevation, p.north_deg])
    }

    fn save_preview(&mut self, p: &c2s::preview::Preview) {
        let Some([top, side, meta]) = self.preview_files() else { return };
        let clouds: Vec<&str> = self.s.state.clouds.iter().map(|c| c.path.as_str()).collect();
        let m = json!({"clouds": clouds, "origin": self.origin_key(), "top_bounds": p.top_bounds, "side_bounds": p.side_bounds});
        let write = || -> Result<(), String> {
            std::fs::create_dir_all(meta.parent().unwrap_or(Path::new("."))).map_err(|e| e.to_string())?;
            // a half-written cache must not look valid
            let _ = std::fs::remove_file(&meta);
            c2s::cadimage::write_png(&top, &p.top, None)?;
            c2s::cadimage::write_png(&side, &p.side, None)?;
            std::fs::write(&meta, c2s::pyjson::dumps_indent2(&m)).map_err(|e| e.to_string())
        };
        if let Err(e) = write() {
            self.say(format!("Could not cache preview: {e}"), 5);
        }
    }

    fn load_cached_preview(&mut self) -> bool {
        let Some([top, side, meta]) = self.preview_files() else { return false };
        let Some(m) = std::fs::read_to_string(meta).ok().and_then(|s| serde_json::from_str::<J>(&s).ok()) else { return false };
        // same files (wherever the project folder now is), same orientation
        let resolve = |s: &str| c2s::project::py_resolve(&self.s.resolve_cloud(s));
        if let Some(cached) = m["clouds"].as_array() {
            let cached: Vec<PathBuf> = cached.iter().filter_map(J::as_str).map(resolve).collect();
            let now: Vec<PathBuf> = self.s.state.clouds.iter().map(|c| resolve(&c.path)).collect();
            if cached != now {
                return false;
            }
        }
        if !m["origin"].is_null() && !c2s::pyjson::py_eq(&m["origin"], &self.origin_key()) {
            return false;
        }
        let bounds = |v: &J| -> Option<[f64; 4]> { Some([v[0].as_f64()?, v[1].as_f64()?, v[2].as_f64()?, v[3].as_f64()?]) };
        let (Some(tb), Some(sb)) = (bounds(&m["top_bounds"]), bounds(&m["side_bounds"])) else { return false };
        let (Ok(t), Ok(s)) = (c2s::cadimage::read_png(&top), c2s::cadimage::read_png(&side)) else { return false };
        self.top.set_image(t.0, tb);
        self.side.set_image(s.0, sb);
        true
    }

    // ── jobs ────────────────────────────────────────────────────────────

    fn spawn(&mut self, kind: JobKind, args: Vec<String>, names: Option<Vec<String>>) -> bool {
        let ctx = self.ctx.clone();
        match Proc::spawn(&self.cli, &args, move || ctx.request_repaint()) {
            Ok(proc) => {
                self.s.rendering = !matches!(kind, JobKind::Export(_));
                let run = names.map(crate::activity::RenderRun::new);
                self.job = Some(Job { kind, proc, progress: None, run, text: String::new(), since: Instant::now() });
                true
            }
            Err(e) => {
                let key = kind.what();
                self.log.end(key, "Failed: could not start the command line.");
                if kind != JobKind::Background {
                    self.warn("Could not start", format!("The command line could not be started.\n\n{}: {e}", self.cli.0.display()));
                }
                false
            }
        }
    }

    fn generate(&mut self, only: Vec<String>) {
        if self.s.toml_path.is_none() {
            self.pending_export = None;
            self.warn("No project", "Save the project first.");
            return;
        }
        // the preview and the panoramas go first: this render waits for them
        if self.loader.is_some() || self.pano.importing() || self.pano.waiting_import() {
            self.pending_generate = Some(only);
            self.say("Rendering starts after the preview and panoramas (see Activity).", 5);
            return;
        }
        if self.busy_foreground() || !self.clouds_present(Act::Generate(only.clone())) {
            return;
        }
        self.cancel_background();
        if !self.write_project() {
            return;
        }
        // Only what is out of date NOW can be brought up to date by this run;
        // an edit made while it renders must stay queued.
        self.run_launch_dirty = self.s.dirty.clone();
        let toml = self.s.toml_path.clone().unwrap_or_default();
        let mut args = vec!["run".to_string(), toml.to_string_lossy().into_owned(), "--no-macro".into()];
        for n in &only {
            args.extend(["--only".to_string(), n.clone()]);
        }
        if only.is_empty() {
            args.extend(["--jobs".to_string(), "0".into()]);
        }
        let shown: Vec<String> = args[2..].to_vec();
        self.log.start("generate", &format!("Start: cloud2section run {} {}", state::file_name(&toml), shown.join(" ")));
        let names = if only.is_empty() { self.s.element_ids() } else { only.clone() };
        self.spawn(JobKind::Generate(only), args, Some(names));
    }

    pub fn busy_foreground(&self) -> bool {
        self.job.as_ref().is_some_and(|j| j.kind != JobKind::Background)
    }

    /// Restart the queue's delay.
    fn kick_queue(&mut self) {
        if !self.s.dirty.is_empty() {
            self.queue_at = Some(Instant::now());
        }
    }

    fn start_background(&mut self) {
        // a question on screen may decide where images go
        // renders come after the preview and the panoramas (activity::may_start)
        if self.paused || self.job.is_some() || self.loader.is_some() || self.pano.importing() || self.pano.waiting_import() || !self.dialogs.is_empty() {
            if !self.s.dirty.is_empty() {
                self.queue_at = Some(Instant::now() + QUEUE_DELAY);
            }
            return;
        }
        let Some(toml) = self.s.toml_path.clone() else { return };
        if self.s.state.clouds.is_empty() || self.bad_zero || !self.s.missing_clouds().is_empty() {
            return;
        }
        let names = self.s.batch();
        if names.is_empty() {
            return;
        }
        // the user's own file is only written on an explicit save
        let shadow = toml.with_file_name(format!(".{}.autogen.toml", stem(&toml)));
        if std::fs::write(&shadow, state::to_toml(&self.s.state)).is_err() {
            return;
        }
        let mut args = vec!["run".to_string(), shadow.to_string_lossy().into_owned(), "--no-macro".into()];
        for n in &names {
            args.extend(["--only".to_string(), n.clone()]);
        }
        self.shadow = Some(shadow);
        self.log.start("background", &format!("Start: (background) cloud2section run --no-macro --only {}", names.join(" --only ")));
        if self.spawn(JobKind::Background, args, Some(names.clone())) {
            for n in &names {
                self.s.dirty.remove(n);
            }
            self.s.inflight = names.into_iter().collect();
        } else {
            self.s.failed.extend(names);
            self.say("Background render could not start, see Log (Ctrl+L)", 8);
        }
    }

    /// Stop a running background batch; its elements go back in the queue.
    pub(crate) fn cancel_background(&mut self) {
        if self.job.as_ref().is_some_and(|j| j.kind == JobKind::Background) {
            self.job = None;
            self.s.rendering = false;
            let back = std::mem::take(&mut self.s.inflight);
            self.s.dirty.extend(back);
            self.log.end("background", "Cancelled");
            self.queue_at = Some(Instant::now() + QUEUE_DELAY);
        }
    }

    /// File > Update FreeCAD Tools: which folders, then ask before writing.
    pub fn ask_update_tools(&mut self) {
        let home = std::env::var_os("HOME").map(PathBuf::from).unwrap_or_default();
        let (dirs, mods) = (c2s::fcmacros::macro_dirs(&home), c2s::fcmacros::mod_dirs(&home));
        let names: Vec<String> = c2s::fcmacros::bundled(&c2s::commands::resources_dir()).into_iter().map(|t| t.0).collect();
        if names.is_empty() {
            return self.warn("Update FreeCAD Tools", "The ScanArc tools were not found inside the ScanArc toolkit. Please reinstall it.");
        }
        if dirs.is_empty() && mods.is_empty() {
            return self.warn("Update FreeCAD Tools", "FreeCAD was not found.\n\nStart FreeCAD once so it makes its folders, then try again.");
        }
        let list = |v: &[PathBuf]| v.iter().map(|d| format!("  {}", d.display())).collect::<Vec<_>>().join("\n");
        let mut text = format!(
            "Copy the current ScanArc tools into FreeCAD?\n\nTools:\n{}",
            names.iter().map(|s| format!("  {s}")).collect::<Vec<_>>().join("\n")
        );
        if !mods.is_empty() {
            text += &format!("\n\nScanArc button bar (shows in every workbench), into:\n{}", list(&mods));
        }
        if !dirs.is_empty() {
            text += &format!("\n\nMacro folders (Macro > Macros...):\n{}", list(&dirs));
        }
        text += "\n\nTools of the same name there are replaced. Restart FreeCAD afterwards.";
        self.ask("Update FreeCAD Tools", text, vec![("Update", Some(Act::UpdateTools(dirs, mods))), ("Cancel", None)]);
    }

    fn update_tools(&mut self, dirs: &[PathBuf], mods: &[PathBuf]) {
        let res = c2s::commands::resources_dir();
        let tools = c2s::fcmacros::bundled(&res);
        let files = c2s::fcmacros::addon_files(&res, &tools);
        let mut r = c2s::fcmacros::install(&tools, dirs);
        if !files.is_empty() {
            let a = c2s::fcmacros::install_addon(&files, mods);
            r.updated.extend(a.updated);
            r.current.extend(a.current);
            r.failed.extend(a.failed);
        }
        let mut text = vec![];
        for (d, files) in &r.updated {
            text.push(format!("Updated in {}:\n{}", d.display(), files.iter().map(|f| format!("  {f}")).collect::<Vec<_>>().join("\n")));
        }
        for d in &r.current {
            text.push(format!("Already up to date: {}", d.display()));
        }
        for (d, e) in &r.failed {
            text.push(format!("Could not write to {}: {e}", d.display()));
        }
        if !r.updated.is_empty() {
            text.push("Restart FreeCAD to use the new versions. The ScanArc bar shows in every workbench; \
                       View > Toolbars > ScanArc hides or shows it.".into());
        }
        let msg = text.join("\n\n");
        self.log.text += &format!("\n[{}] Update FreeCAD Tools\n{}\n", now("%H:%M:%S"), msg.replace("\n\n", "\n"));
        self.warn("Update FreeCAD Tools", msg);
    }

    pub fn ask_cancel_job(&mut self) {
        if let Some(j) = &self.job {
            let text = format!("Cancel the current {}?", j.kind.what());
            self.ask("Cancel", text, vec![("Yes", Some(Act::CancelJob)), ("No", None)]);
        }
    }

    fn cancel_job(&mut self) {
        let Some(j) = &self.job else { return };
        let key = match &j.kind {
            JobKind::Background => {
                self.cancel_background();
                self.pending_export = None;
                self.queue_at = None; // stopped on purpose: wait for the next edit
                self.finish_note("Rendering cancelled", true);
                return;
            }
            JobKind::Generate(_) => "generate",
            JobKind::Export(_) => "export",
        };
        self.job = None;
        self.s.rendering = false;
        self.s.inflight.clear();
        self.pending_export = None;
        self.log.end(key, "Cancelled");
        let what = if key == "export" { "Export cancelled" } else { "Rendering cancelled" };
        self.finish_note(what, true);
    }

    fn poll_job(&mut self) {
        let Some(j) = &mut self.job else { return };
        let done = j.proc.finished();
        let out = j.proc.output();
        self.log.text += &out;
        j.text += &out;
        if let Some(run) = &mut j.run {
            // whole lines only: a chunk may end mid-line
            let complete = &j.text[..j.text.rfind('\n').map_or(0, |i| i + 1)];
            let started: Vec<String> = rendering_names(complete).into_iter().map(String::from).collect();
            if started.len() != run.started.len() {
                j.progress = None; // a new pass
            }
            run.started = started;
            (run.finished, run.failed) = (vec![], vec![]);
            for (n, ok) in crate::proc::finished_names(complete) {
                if ok { run.finished.push(n.into()) } else { run.failed.push(n.into()) }
            }
        }
        if let Some(p) = last_percent(&out) {
            j.progress = Some(p as f32 / 100.0);
        }
        let Some(code) = done else { return };
        // the process has ended; the last bytes may still be in the pipe
        std::thread::sleep(Duration::from_millis(20));
        let Some(mut j) = self.job.take() else { return };
        self.log.text += &j.proc.output();
        self.s.rendering = false;
        // one wording for every render, however it was started
        if j.run.is_some() {
            if code == 0 {
                self.finish_note("Rendering done", true);
            } else {
                self.finish_note("Rendering failed", false);
            }
        }
        match j.kind {
            JobKind::Background => self.background_done(code),
            JobKind::Generate(only) => self.generate_done(code, &only),
            JobKind::Export(k) => self.export_done(code, k),
        }
    }

    fn background_done(&mut self, code: i32) {
        let names = std::mem::take(&mut self.s.inflight);
        if code == 0 {
            self.log.end("background", "Background render done");
            self.renumber();
            self.note_rendered(&names);
            if let Some(k) = self.pending_export.take() {
                self.export(k);
            }
            self.kick_queue();
        } else {
            self.s.failed.extend(names);
            self.pending_export = None;
            self.log.end("background", &format!("Failed: background render exited {code}"));
        }
    }

    /// Say which elements had nothing to show (once, until they change).
    fn note_rendered(&mut self, names: &BTreeSet<String>) {
        let empty = self.s.note_rendered(names);
        if !empty.is_empty() {
            let text = format!("No scan points at {}, so no image. Move it onto the scan.", empty.join(", "));
            self.log.text += &format!("{text}\n");
            self.say(text, 10);
        }
    }

    /// Reorders made while a render ran were put off until now.
    fn renumber(&mut self) {
        if self.s.renumber() {
            self.mark_dirty();
        }
    }

    fn generate_done(&mut self, code: i32, only: &[String]) {
        self.log.end("generate", &if code == 0 { "Done".to_string() } else { format!("Failed: exited {code}") });
        let pending = self.pending_export.take();
        if code == 0 {
            let covered: Vec<String> = self.run_launch_dirty.iter().filter(|n| only.is_empty() || only.contains(n)).cloned().collect();
            for n in covered {
                self.s.discard(&n);
            }
            self.renumber();
            let names: BTreeSet<String> = if only.is_empty() { self.s.element_ids().into_iter().collect() } else { only.iter().cloned().collect() };
            self.note_rendered(&names);
            match pending {
                Some(k) => self.export_checked(k),
                // tiling turned on: the macro must be rewritten with tiles
                None => self.offer_tiling(Act::ExportRun(Export::Macro), None),
            }
        }
        self.kick_queue();
    }

    // ── exports ─────────────────────────────────────────────────────────

    pub fn export(&mut self, k: Export) {
        if self.busy_foreground() {
            return;
        }
        if self.s.element_ids().is_empty() {
            self.warn("Nothing to export", "Draw at least one facade, section or plan first.");
            return;
        }
        if self.s.toml_path.is_none() {
            self.act(Act::Save(Some(Box::new(Act::Export(k)))));
            return;
        }
        if self.unsaved && !self.write_project() {
            return;
        }
        let stale = self.s.stale_names();
        if stale.is_empty() {
            self.export_checked(k);
            return;
        }
        // Images are out of date: render them and go on by itself. A batch
        // already rendering them is left to finish.
        self.pending_export = Some(k); // shown under Waiting in Activity
        if stale.is_subset(&self.s.inflight) {
            return;
        }
        let all: BTreeSet<String> = self.s.element_ids().into_iter().collect();
        self.generate(if stale == all { vec![] } else { stale.into_iter().collect() });
    }

    /// Offer tiles if some image is too big for CAD, then go on with `yes`
    /// (tiles on) or `no`.
    fn offer_tiling(&mut self, yes: Act, no: Option<Act>) {
        let go = |app: &mut App, a: Option<Act>| {
            if let Some(a) = a {
                app.act(a);
            }
        };
        let Some(path) = self.s.toml_path.clone().filter(|_| !self.s.state.project.tile_big_png) else { return go(self, no) };
        let big: Vec<String> = self.s.images_needing_tiles().into_iter().filter(|n| !self.tiling_declined.contains(&(path.clone(), n.clone()))).collect();
        if big.is_empty() {
            return go(self, no);
        }
        let mut list: Vec<String> = big.iter().take(8).map(|n| format!("  - {n}")).collect();
        if big.len() > 8 {
            list.push(format!("  ... and {} more", big.len() - 8));
        }
        let text = format!(
            "{} rendered image(s) are too large for FreeCAD and most CAD programs to display reliably:\n\n{}\n\nWith \"Create tiles for PNG\" off, \
             each is exported as one shrunken copy, which loses detail. With it on, they are split into lossless 5 x 5 m tiles instead.\n\nEnable \
             \"Create tiles for PNG\" for this project? (You can change it later in Project settings > Settings.)",
            big.len(), list.join("\n")
        );
        let decline = Act::DeclineTiles(big, no.map(Box::new));
        self.ask("Images too big for CAD", text, vec![("Enable tiles", Some(Act::EnableTiles(Box::new(yes)))), ("No", Some(decline))]);
    }

    fn target(&self, k: Export) -> Option<PathBuf> {
        let toml = self.s.toml_path.as_ref()?;
        let name = if self.s.state.project.name.is_empty() { stem(toml) } else { self.s.state.project.name.clone() };
        let files = self.s.files_dir();
        Some(match k {
            Export::Images => c2s::folders::images_dir(toml, files.as_deref(), &name.replace(' ', "_")),
            _ => c2s::folders::cad_dir(toml, files.as_deref()).join(format!("{}{}", name.replace(' ', "_"), k.suffix())),
        })
    }

    fn export_checked(&mut self, k: Export) {
        let Some(t) = self.target(k) else { return };
        // DXF and IFC may have been worked on; macro and images are safe
        if matches!(k, Export::Dxf | Export::Ifc) && t.exists() {
            let text = format!("{} already exists.\nOverwrite?", state::file_name(&t));
            self.ask("Overwrite?", text, vec![("Overwrite", Some(Act::ExportTiled(k))), ("Cancel", None)]);
        } else if k == Export::Images {
            self.act(Act::ExportRun(k));
        } else {
            self.act(Act::ExportTiled(k));
        }
    }

    fn export_run(&mut self, k: Export) {
        let Some(toml) = self.s.toml_path.clone() else { return };
        if self.busy_foreground() {
            return;
        }
        self.cancel_background();
        self.log.start("export", &format!("Start: cloud2section export {} {}", k.arg(), state::file_name(&toml)));
        let args = vec!["export".to_string(), k.arg().into(), toml.to_string_lossy().into_owned()];
        self.spawn(JobKind::Export(k), args, None);
    }

    fn export_done(&mut self, code: i32, k: Export) {
        if code == 0 {
            self.log.end("export", "Export done");
            let place = self.target(k).map(|t| self.near_toml(&t));
            self.finish_at(format!("Exported {}", k.label()), true, place);
        } else {
            self.log.end("export", &format!("Failed: export exited {code}"));
            self.finish_note(format!("Export {} failed, see Log (Ctrl+L)", k.label()), false);
        }
        self.kick_queue();
    }

    // ── settings window ─────────────────────────────────────────────────

    pub fn open_settings(&mut self) {
        let p = self.s.state.project.clone();
        let origin = [p.origin_e, p.origin_n, p.origin_elevation].map(state::fmt_origin);
        let scan = self.scan_centre;
        self.settings = Some(Settings { p, origin, tab: 0, scan, profiles: c2s::office::list_profiles() });
    }

    pub fn save_settings(&mut self) {
        let Some(mut st) = self.settings.take() else { return };
        let old = self.s.state.project.clone();
        let old_origin = self.origin_key();
        let mut o = [st.p.origin_e, st.p.origin_n, st.p.origin_elevation];
        for f in 0..3 {
            if st.origin[f] != state::fmt_origin(o[f]) {
                state::apply_origin_text(&mut o, f, &st.origin[f]); // a field still being typed in
            }
        }
        [st.p.origin_e, st.p.origin_n, st.p.origin_elevation] = o;
        st.p.project_code = st.p.project_code.trim().to_uppercase().chars().take(3).collect();
        for t in [&mut st.p.project_title, &mut st.p.project_street, &mut st.p.project_town, &mut st.p.owner_name, &mut st.p.owner_address1,
            &mut st.p.owner_address2, &mut st.p.drawn_by, &mut st.p.drawn_date]
        {
            *t = t.trim().to_string();
        }
        if !valid_date(&st.p.drawn_date) {
            st.p.drawn_date = today();
        }
        if st.p.page_template.is_empty() {
            st.p.page_template = state::BUILTIN_TEMPLATE.into();
            self.say("Print pages enabled: images get their drawing numbers in the file name at the next render.", 6);
        }
        // not edited here, and may have changed meanwhile (align tool)
        st.p.north_deg = old.north_deg;
        st.p.name = old.name.clone();
        st.p.output_dir = old.output_dir.clone();
        if st.p.office != old.office {
            // the project keeps its own copy of the office's title blocks
            let office = std::mem::take(&mut st.p.office);
            let keep = std::mem::replace(&mut self.s.state.project.office, old.office.clone());
            match self.s.apply_office(&office) {
                Ok(()) => st.p.office = std::mem::replace(&mut self.s.state.project.office, keep),
                Err(e) => {
                    self.s.state.project.office = keep;
                    st.p.office = office;
                    self.warn("Could not copy the title block", e);
                }
            }
        }
        if st.p == old {
            return;
        }
        self.s.state.project = st.p;
        self.mark_dirty();
        let p = &self.s.state.project;
        let origin_changed = old_origin != self.origin_key();
        if (p.cell_size - old.cell_size).abs() > 1e-9 || p.transparent_background != old.transparent_background
            || p.dark_background != old.dark_background || origin_changed
        {
            self.s.enqueue_all();
        }
        if origin_changed {
            if !self.s.element_ids().is_empty() {
                self.say("Local origin changed. Existing facades, sections and plans may no longer be in the right place. Re-pick as needed.", 8);
            }
            self.loader = None;
            self.reload_preview();
        }
    }

    // ── per frame ───────────────────────────────────────────────────────

    pub fn tick(&mut self) {
        let now = Instant::now();
        // new work after a quiet moment starts a new summary (a render that
        // follows an export at once keeps the export in it)
        match (self.activity_busy(), self.idle_since) {
            (true, Some(t)) => {
                if now.duration_since(t) > Duration::from_secs(2) {
                    self.finished.clear();
                }
                self.idle_since = None;
            }
            (false, None) => self.idle_since = Some(now),
            _ => {}
        }
        if let Some((rx, _, _)) = &self.file_rx {
            match rx.try_recv() {
                Ok(got) => {
                    let (_, then, _) = self.file_rx.take().unwrap();
                    if let Some(g) = got {
                        self.file_chosen(then, g);
                    }
                }
                Err(std::sync::mpsc::TryRecvError::Disconnected) => self.file_rx = None,
                Err(_) => {}
            }
        }
        self.poll_loader();
        self.poll_job();
        let ctx = self.ctx.clone();
        self.counts.poll(move || ctx.request_repaint());
        if self.commit_at.is_some_and(|t| t <= now) {
            self.commit_undo();
        }
        if std::mem::take(&mut self.s.enqueued) {
            self.queue_at = Some(now + QUEUE_DELAY);
        }
        // a Process asked for while the preview or panoramas worked
        if !self.paused && self.pending_generate.is_some() && self.job.is_none() && self.loader.is_none() && !self.pano.importing() && !self.pano.waiting_import() {
            let only = self.pending_generate.take().unwrap_or_default();
            self.generate(only);
        }
        if self.queue_at.is_some_and(|t| t <= now) {
            self.queue_at = None;
            self.start_background();
        }
        if self.status.as_ref().is_some_and(|s| s.1 <= now) {
            self.status = None;
        }
        if self.job.is_some() {
            self.ctx.request_repaint_after(Duration::from_millis(100));
        }
        let status_end = self.status.as_ref().map(|s| s.1).filter(|t| *t < now + Duration::from_secs(3600));
        for t in [self.commit_at, self.queue_at, status_end].into_iter().flatten() {
            self.ctx.request_repaint_after(t.saturating_duration_since(now));
        }
        let title = match &self.s.toml_path {
            Some(p) => format!("ScanArc toolkit - {}", state::file_name(p)),
            None => "ScanArc toolkit".into(),
        };
        if title != self.title {
            self.ctx.send_viewport_cmd(egui::ViewportCommand::Title(title.clone()));
            self.title = title;
        }
    }

    pub fn dark(&self) -> bool {
        match self.cfg.appearance {
            crate::config::Appearance::Auto => self.system_theme.dark(),
            crate::config::Appearance::Light => false,
            crate::config::Appearance::Dark => true,
        }
    }
}

fn stem(p: &Path) -> String {
    p.file_stem().map(|s| s.to_string_lossy().into_owned()).unwrap_or_default()
}
