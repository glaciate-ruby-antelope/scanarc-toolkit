//! The Panorama View tab: 360 degree photos of the scan stations (from
//! panoViewer). The geometry lives in `c2s::pano::view` (tested against the
//! web viewer); this file loads images, draws them with OpenGL, and draws the
//! station markers, measurements and compass on top with egui.

use std::collections::{HashMap, HashSet};
use std::path::{Path, PathBuf};
use std::sync::mpsc::{channel, Receiver, Sender};
use std::sync::{Arc, Mutex};

use c2s::pano::measure::RangeStore;
use c2s::pano::panorama::{Panorama, Vec3};
use c2s::pano::source::{self, Frame, Opened};
use c2s::pano::view::{self, Camera};
use eframe::egui::{self, vec2, Color32, Event, MouseWheelUnit, Pos2, Rect, Sense, Stroke};
use eframe::glow::{self, HasContext};

const MARKER: Color32 = Color32::from_rgba_premultiplied(25, 85, 128, 128); // #33aaff at 50%
const MARKER_HOVER: Color32 = Color32::from_rgba_premultiplied(225, 235, 245, 230); // near-white: yellow is for measurements
const MARK: Color32 = crate::style::SURVEY;
/// Station visibility slider: this value means "no limit".
pub const VISIBILITY_MAX: f64 = 30.0;
/// Decoded stations kept on the graphics card (current + both neighbours + one).
const GPU_KEEP: usize = 4;

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Tool {
    Point,
    Height,
    Horizontal,
}

/// What the window must do for the view.
pub enum PanoEv {
    Warn(String, String),
    /// "Open panoramas ..." was clicked: the app shows its file chooser.
    Pick,
    Status(String),
}

/// One decoded image, RGB.
struct Img {
    w: usize,
    h: usize,
    rgb: Vec<u8>,
}

struct Decoded {
    index: usize,
    images: Result<Vec<Img>, String>,
}

struct GpuPano {
    textures: Vec<glow::Texture>,
    used: u64,
}

/// OpenGL objects, shared with the paint callback.
#[derive(Default)]
struct Gpu {
    program: Option<glow::Program>,
    vao: Option<glow::VertexArray>,
    panos: HashMap<usize, GpuPano>,
    max_size: usize,
    clock: u64,
    failed: Option<String>,
    /// textures of a closed source, deleted at the next chance
    stale: Vec<glow::Texture>,
}

/// Everything the shader needs for one frame.
#[derive(Clone)]
struct Uniforms {
    index: usize,
    fwd: [f32; 3],
    right: [f32; 3],
    up: [f32; 3],
    tan: [f32; 2],
    /// 0 = equirect, 1 = tiles
    mode: i32,
    /// column-major 3x3 per texture (equirect: one), world -> image
    rot: Vec<f32>,
    /// per tile: fx/W, fy/H, (ppx+.5)/W, (ppy+.5)/H
    intr: Vec<f32>,
}

const VS: &str = r#"
const vec2 P[3] = vec2[3](vec2(-1.0, -1.0), vec2(3.0, -1.0), vec2(-1.0, 3.0));
out vec2 ndc;
void main() {
    ndc = P[gl_VertexID];
    gl_Position = vec4(ndc, 0.0, 1.0);
}
"#;

const FS: &str = r#"
in vec2 ndc;
out vec4 colour;
uniform vec3 u_fwd;
uniform vec3 u_right;
uniform vec3 u_up;
uniform vec2 u_tan;
uniform int u_mode;
uniform int u_n;
uniform mat3 u_rot[6];
uniform vec4 u_intr[6];
uniform sampler2D t0;
uniform sampler2D t1;
uniform sampler2D t2;
uniform sampler2D t3;
uniform sampler2D t4;
uniform sampler2D t5;
const float PI = 3.14159265358979;
vec4 pick(int i, vec2 st) {
    if (i == 0) return texture(t0, st);
    if (i == 1) return texture(t1, st);
    if (i == 2) return texture(t2, st);
    if (i == 3) return texture(t3, st);
    if (i == 4) return texture(t4, st);
    return texture(t5, st);
}
void main() {
    vec3 d = normalize(u_fwd + ndc.x * u_tan.x * u_right + ndc.y * u_tan.y * u_up);
    if (u_mode == 0) {
        vec3 l = normalize(u_rot[0] * d);
        float c = fract(0.75 - atan(l.y, l.x) / (2.0 * PI));
        float r = acos(clamp(l.z, -1.0, 1.0)) / PI;
        colour = vec4(texture(t0, vec2(c, r)).rgb, 1.0);
        return;
    }
    int best = -1;
    float bestz = 0.0;
    vec2 bst = vec2(0.0);
    for (int i = 0; i < 6; i++) {
        if (i >= u_n) break;
        vec3 l = u_rot[i] * d;
        if (l.z <= bestz) continue;
        vec2 st = vec2(u_intr[i].z - l.x / l.z * u_intr[i].x, u_intr[i].w - l.y / l.z * u_intr[i].y);
        if (st.x < 0.0 || st.x > 1.0 || st.y < 0.0 || st.y > 1.0) continue;
        best = i; bestz = l.z; bst = st;
    }
    colour = best < 0 ? vec4(0.0, 0.0, 0.0, 1.0) : vec4(pick(best, bst).rgb, 1.0);
}
"#;

impl Gpu {
    unsafe fn init(&mut self, gl: &glow::Context) {
        if self.program.is_some() || self.failed.is_some() {
            return;
        }
        let version = if gl.version().is_embedded { "#version 300 es\nprecision highp float;\n" } else { "#version 330\n" };
        let compile = |kind, src: &str| -> Result<glow::Shader, String> {
            let s = gl.create_shader(kind)?;
            gl.shader_source(s, &format!("{version}{src}"));
            gl.compile_shader(s);
            if gl.get_shader_compile_status(s) { Ok(s) } else { Err(gl.get_shader_info_log(s)) }
        };
        let made = (|| -> Result<(glow::Program, glow::VertexArray), String> {
            let p = gl.create_program()?;
            let (v, f) = (compile(glow::VERTEX_SHADER, VS)?, compile(glow::FRAGMENT_SHADER, FS)?);
            gl.attach_shader(p, v);
            gl.attach_shader(p, f);
            gl.link_program(p);
            if !gl.get_program_link_status(p) {
                return Err(gl.get_program_info_log(p));
            }
            gl.detach_shader(p, v);
            gl.detach_shader(p, f);
            gl.delete_shader(v);
            gl.delete_shader(f);
            Ok((p, gl.create_vertex_array()?))
        })();
        match made {
            Ok((p, vao)) => {
                self.program = Some(p);
                self.vao = Some(vao);
                self.max_size = gl.get_parameter_i32(glow::MAX_TEXTURE_SIZE).max(1024) as usize;
            }
            Err(e) => self.failed = Some(format!("Panorama drawing is not available: {e}")),
        }
    }

    unsafe fn upload(&mut self, gl: &glow::Context, index: usize, images: Vec<Img>, equirect: bool) {
        self.init(gl);
        let mut textures = Vec::new();
        for img in images {
            let Ok(t) = gl.create_texture() else { continue };
            gl.bind_texture(glow::TEXTURE_2D, Some(t));
            let wrap = if equirect { glow::REPEAT } else { glow::CLAMP_TO_EDGE };
            gl.tex_parameter_i32(glow::TEXTURE_2D, glow::TEXTURE_WRAP_S, wrap as i32);
            gl.tex_parameter_i32(glow::TEXTURE_2D, glow::TEXTURE_WRAP_T, glow::CLAMP_TO_EDGE as i32);
            gl.tex_parameter_i32(glow::TEXTURE_2D, glow::TEXTURE_MIN_FILTER, glow::LINEAR as i32);
            gl.tex_parameter_i32(glow::TEXTURE_2D, glow::TEXTURE_MAG_FILTER, glow::LINEAR as i32);
            gl.pixel_store_i32(glow::UNPACK_ALIGNMENT, 1);
            gl.tex_image_2d(
                glow::TEXTURE_2D, 0, glow::RGB8 as i32, img.w as i32, img.h as i32, 0, glow::RGB, glow::UNSIGNED_BYTE,
                glow::PixelUnpackData::Slice(Some(&img.rgb)),
            );
            textures.push(t);
        }
        gl.bind_texture(glow::TEXTURE_2D, None);
        self.clock += 1;
        if let Some(old) = self.panos.insert(index, GpuPano { textures, used: self.clock }) {
            for t in old.textures {
                gl.delete_texture(t);
            }
        }
    }

    /// Keep the most recently used stations and `keep`.
    unsafe fn trim(&mut self, gl: &glow::Context, keep: &HashSet<usize>) {
        while self.panos.len() > GPU_KEEP {
            let Some(&oldest) = self.panos.iter().filter(|(i, _)| !keep.contains(i)).min_by_key(|(_, p)| p.used).map(|(i, _)| i) else { break };
            if let Some(p) = self.panos.remove(&oldest) {
                for t in p.textures {
                    gl.delete_texture(t);
                }
            }
        }
    }

    unsafe fn draw(&mut self, gl: &glow::Context, u: &Uniforms) {
        let (Some(p), Some(vao)) = (self.program, self.vao) else { return };
        self.clock += 1;
        let clock = self.clock;
        let Some(pano) = self.panos.get_mut(&u.index) else { return };
        pano.used = clock;
        gl.use_program(Some(p));
        let loc = |n: &str| gl.get_uniform_location(p, n);
        gl.uniform_3_f32_slice(loc("u_fwd").as_ref(), &u.fwd);
        gl.uniform_3_f32_slice(loc("u_right").as_ref(), &u.right);
        gl.uniform_3_f32_slice(loc("u_up").as_ref(), &u.up);
        gl.uniform_2_f32_slice(loc("u_tan").as_ref(), &u.tan);
        gl.uniform_1_i32(loc("u_mode").as_ref(), u.mode);
        gl.uniform_1_i32(loc("u_n").as_ref(), pano.textures.len() as i32);
        gl.uniform_matrix_3_f32_slice(loc("u_rot").as_ref(), false, &u.rot);
        if !u.intr.is_empty() {
            gl.uniform_4_f32_slice(loc("u_intr").as_ref(), &u.intr);
        }
        for i in 0..6 {
            gl.active_texture(glow::TEXTURE0 + i as u32);
            gl.bind_texture(glow::TEXTURE_2D, pano.textures.get(i).or(pano.textures.first()).copied());
            gl.uniform_1_i32(loc(&format!("t{i}")).as_ref(), i as i32);
        }
        gl.bind_vertex_array(Some(vao));
        gl.draw_arrays(glow::TRIANGLES, 0, 3);
        gl.bind_vertex_array(None);
        for i in (0..6).rev() {
            gl.active_texture(glow::TEXTURE0 + i as u32);
            gl.bind_texture(glow::TEXTURE_2D, None);
        }
    }
}

fn decode(path: &Path) -> Result<Img, String> {
    let bytes = std::fs::read(path).map_err(|e| format!("{}: {e}", path.display()))?;
    let (rgb, w, h) = c2s::pano::e57_import::decode_image_rgb(&bytes).map_err(|e| format!("{}: {e}", path.display()))?;
    Ok(Img { w, h, rgb })
}

/// Halve until it fits the graphics card's limit (box filter).
fn fit(mut img: Img, max: usize) -> Img {
    while img.w > max || img.h > max {
        let (w, h) = (img.w / 2, img.h / 2);
        let mut out = vec![0u8; w * h * 3];
        for y in 0..h {
            for x in 0..w {
                for c in 0..3 {
                    let at = |xx: usize, yy: usize| img.rgb[(yy * img.w + xx) * 3 + c] as u32;
                    let s = at(2 * x, 2 * y) + at(2 * x + 1, 2 * y) + at(2 * x, 2 * y + 1) + at(2 * x + 1, 2 * y + 1);
                    out[(y * w + x) * 3 + c] = ((s + 2) / 4) as u8;
                }
            }
        }
        img = Img { w, h, rgb: out };
    }
    img
}

/// Decodes on its own thread, newest request first.
struct Loader {
    tx: Sender<(usize, Panorama, usize)>,
    rx: Receiver<Decoded>,
}

impl Loader {
    fn new(ctx: egui::Context) -> Loader {
        let (tx, jobs) = channel::<(usize, Panorama, usize)>();
        let (done, rx) = channel();
        std::thread::spawn(move || {
            while let Ok(mut job) = jobs.recv() {
                // a newer request wins over older queued ones
                let mut later = Vec::new();
                while let Ok(j) = jobs.try_recv() {
                    later.push(j);
                }
                if let Some(last) = later.pop() {
                    later.insert(0, job);
                    job = last;
                }
                for (index, pano, max) in std::iter::once(job).chain(later) {
                    let files: Vec<PathBuf> = pano.files().into_iter().map(Path::to_path_buf).collect();
                    let images = std::thread::scope(|s| {
                        let hs: Vec<_> = files.iter().map(|f| s.spawn(move || decode(f).map(|i| fit(i, max)))).collect();
                        hs.into_iter().map(|h| h.join().unwrap_or_else(|_| Err("decoding crashed".into()))).collect::<Result<Vec<_>, _>>()
                    });
                    if done.send(Decoded { index, images }).is_err() {
                        return;
                    }
                    ctx.request_repaint();
                }
            }
        });
        Loader { tx, rx }
    }
}

/// A running `pano import` subprocess.
struct Import {
    proc: crate::proc::Proc,
    source: PathBuf,
    text: String,
    progress: Option<(String, f32)>,
}

pub struct PanoView {
    /// What the project's `panoramas` points at (resolved), and what is open.
    pub source: Option<PathBuf>,
    pub opened: Option<Opened>,
    pub error: Option<String>,
    /// The station on screen (its images are on the graphics card).
    pub current: Option<usize>,
    /// The station asked for (shown once loaded).
    pub wanted: Option<usize>,
    pub cam: Camera,
    pub visibility: f64,
    pub tool: Option<Tool>,
    /// Measured points (scan frame), the latest one or pair.
    pub points: Vec<Vec3>,
    pub message: String,
    /// elevation data still being written (import phase 2)
    pub tools_waiting: bool,
    pub frame: Frame,
    hover: Option<usize>,
    gpu: Arc<Mutex<Gpu>>,
    loader: Option<Loader>,
    requested: HashSet<usize>,
    /// stations whose images could not be read: never asked for again
    failed: HashSet<usize>,
    pending: Vec<Decoded>,
    range: RangeStore,
    import: Option<Import>,
    /// a screenshot was asked for: the view rect in points
    shot: Option<Rect>,
    /// File > Export > View as JPG was chosen: shoot on the next frame, once
    /// the menu is gone from the screen
    shot_next: bool,
    namer: c2s::pano::project::ScreenshotNamer,
    pub trackpad: Option<bool>,
    view_rect: Rect,
    /// the source needs importing; waiting until the tab is shown
    deferred: bool,
    /// the stations' frame was compared with the clouds'
    pub frame_checked: bool,
    shot_rx: Option<(Receiver<Arc<egui::ColorImage>>, f32)>,
    /// the project's Panoramas and Screenshots folders (`set_source`)
    dirs: Option<(PathBuf, PathBuf)>,
    /// the conversion was cancelled: no automatic restart
    held: bool,
    /// which .e57 clouds hold photos (read once per file)
    pub photos: std::collections::HashMap<PathBuf, bool>,
}

impl Default for PanoView {
    fn default() -> Self {
        PanoView {
            source: None, opened: None, error: None, current: None, wanted: None, cam: Camera::default(), visibility: 10.0, tool: None,
            points: vec![], message: String::new(), tools_waiting: false, frame: Frame::new([None; 3], 0.0, None), hover: None,
            gpu: Arc::new(Mutex::new(Gpu::default())), loader: None, requested: HashSet::new(), failed: HashSet::new(), pending: vec![], range: RangeStore::new(None),
            import: None, shot: None, shot_next: false, namer: Default::default(), trackpad: None, view_rect: Rect::NOTHING, deferred: false, frame_checked: false, shot_rx: None, dirs: None, photos: Default::default(), held: false,
        }
    }
}

fn sub(a: Vec3, b: Vec3) -> Vec3 {
    [a[0] - b[0], a[1] - b[1], a[2] - b[2]]
}

fn f3(v: Vec3) -> [f32; 3] {
    [v[0] as f32, v[1] as f32, v[2] as f32]
}

impl PanoView {
    pub fn panos(&self) -> &[Panorama] {
        self.opened.as_ref().map_or(&[], |o| &o.panos)
    }

    pub fn importing(&self) -> bool {
        self.import.is_some()
    }

    /// An .e57 waits to be converted (until the preview is done: `set_source`).
    /// Not after Cancel: then it waits for Convert Panoramas Again.
    pub fn waiting_import(&self) -> bool {
        self.deferred && !self.held
    }

    /// The conversion was cancelled: it does not start again by itself.
    pub fn import_held(&self) -> bool {
        self.held
    }

    pub fn pause_import(&self, on: bool) {
        if let Some(i) = &self.import {
            i.proc.pause(on);
        }
    }

    /// Cancel: stop the conversion (the next one starts over).
    pub fn cancel_import(&mut self) {
        if let Some(mut i) = self.import.take() {
            i.proc.kill();
            self.held = true;
            self.deferred = true;
            self.opened = None;
            self.current = None;
            self.wanted = None;
        }
    }

    /// Convert Panoramas Again: remove the converted folder of an .e57 and
    /// convert anew (also after a Cancel).
    pub fn convert_again(&mut self) -> Result<(), String> {
        let Some(src) = self.source.clone().filter(|s| source::is_e57(s)) else {
            return Err("Only panoramas from an .e57 are converted.".into());
        };
        let root = self.dirs.as_ref().map(|d| d.0.clone());
        self.close();
        let dir = source::folder_of(&src, root.as_deref());
        if dir.is_dir() {
            std::fs::remove_dir_all(&dir).map_err(|e| format!("{}: {e}", dir.display()))?;
        }
        // source None: the next set_source opens it anew and converts
        Ok(())
    }

    /// The running conversion: what it does now, and how far (0..1).
    pub fn import_progress(&self) -> Option<(String, f32)> {
        self.import.as_ref().map(|i| i.progress.clone().unwrap_or(("Starting".into(), 0.0)))
    }

    /// Open (or re-open) the project's source. `origin`/`north`: the
    /// project's georeference. An .e57 that still needs importing is only
    /// imported when `may_import` (after the preview, before renders:
    /// `activity::may_start`); until then it waits (`waiting_import`).
    /// `dirs`: the project's Panoramas folder (where an .e57 is converted) and
    /// Screenshots folder, or None (next to the panoramas, the old layout).
    #[allow(clippy::too_many_arguments)]
    pub fn set_source(&mut self, src: Option<PathBuf>, dirs: Option<(PathBuf, PathBuf)>, origin: [Option<f64>; 3], north: f64, cli: &crate::proc::Cli, ctx: &egui::Context, may_import: bool) {
        if dirs != self.dirs {
            // moved into the project's folder: open again from there
            self.close();
            self.source = None;
            self.dirs = dirs;
        }
        self.frame = Frame::new(origin, north, self.opened.as_ref().and_then(|o| source::station_bounds(&o.panos)));
        let same = src == self.source;
        if same && (self.opened.is_some() || self.import.is_some() || self.error.is_some() || (self.deferred && !may_import)) {
            return;
        }
        if !same {
            self.close();
            self.source = src.clone();
        }
        self.deferred = false;
        let Some(src) = src else { return };
        let root = self.dirs.as_ref().map(|d| d.0.clone());
        if source::needs_import(&src, root.as_deref()) {
            if !may_import || self.held {
                self.deferred = true;
                return;
            }
            let mut args = vec!["pano".to_string(), "import".to_string(), src.display().to_string()];
            if let Some(r) = &root {
                args.extend(["-o".to_string(), r.display().to_string()]);
            }
            let wake = { let c = ctx.clone(); move || c.request_repaint() };
            match crate::proc::Proc::spawn(cli, &args, wake) {
                Ok(proc) => self.import = Some(Import { proc, source: src, text: String::new(), progress: None }),
                Err(e) => self.error = Some(format!("Could not start the import: {e}")),
            }
            return;
        }
        self.open_now(&src, false, origin, north);
    }

    /// Station positions in project coordinates (XY), for the Plan View.
    pub fn stations_xy(&self) -> Vec<[f64; 2]> {
        self.panos().iter().filter_map(|p| p.position).map(|q| { let v = self.frame.to_project(q); [v[0], v[1]] }).collect()
    }

    fn open_now(&mut self, src: &Path, waiting: bool, origin: [Option<f64>; 3], north: f64) {
        match source::open(src, self.dirs.as_ref().map(|d| d.0.as_path())) {
            Ok(o) => {
                self.frame = Frame::new(origin, north, source::station_bounds(&o.panos));
                self.range = RangeStore::new(o.range_dir.clone());
                self.opened = Some(o);
                self.error = None;
                self.tools_waiting = waiting;
                self.current = None;
                self.requested.clear();
                self.go(0);
            }
            Err(e) => self.error = Some(e),
        }
    }

    pub fn close(&mut self) {
        if let Some(mut i) = self.import.take() {
            i.proc.kill();
        }
        *self = PanoView { gpu: self.gpu.clone(), loader: self.loader.take(), visibility: self.visibility, trackpad: self.trackpad, dirs: self.dirs.take(), photos: std::mem::take(&mut self.photos), ..Default::default() };
        // textures of the old source are useless now
        let mut gpu = self.gpu.lock().unwrap();
        let old: Vec<glow::Texture> = gpu.panos.drain().flat_map(|(_, p)| p.textures).collect();
        gpu.stale.extend(old);
    }

    /// Show station `i` (once its images are decoded).
    pub fn go(&mut self, i: usize) {
        if i < self.panos().len() {
            self.wanted = Some(i);
        }
    }

    pub fn step(&mut self, delta: isize) {
        let n = self.panos().len() as isize;
        if n == 0 {
            return;
        }
        let at = self.wanted.or(self.current).unwrap_or(0) as isize;
        self.go((at + delta).rem_euclid(n) as usize);
    }

    /// Station closest to a scan-frame point (XY).
    pub fn nearest(&self, p: [f64; 2]) -> Option<usize> {
        self.panos().iter().enumerate().filter_map(|(i, s)| s.position.map(|q| (i, (q[0] - p[0]).hypot(q[1] - p[1])))).min_by(|a, b| a.1.total_cmp(&b.1)).map(|t| t.0)
    }

    fn request(&mut self, i: usize, ctx: &egui::Context) {
        if self.requested.contains(&i) || self.failed.contains(&i) || self.gpu.lock().unwrap().panos.contains_key(&i) {
            return;
        }
        let Some(p) = self.panos().get(i).cloned() else { return };
        // 0 = not known yet (no drawing so far): assume a common limit
        let max = match self.gpu.lock().unwrap().max_size { 0 => 4096, m => m };
        let loader = self.loader.get_or_insert_with(|| Loader::new(ctx.clone()));
        if loader.tx.send((i, p, max)).is_ok() {
            self.requested.insert(i);
        }
    }

    /// Per frame: import progress, decoded images to the graphics card, switching stations.
    pub fn poll(&mut self, gl: Option<&Arc<glow::Context>>, ctx: &egui::Context, origin: [Option<f64>; 3], north: f64) -> Vec<PanoEv> {
        let mut out = vec![];
        if let Some((rx, ppp)) = &self.shot_rx {
            if let Ok(img) = rx.try_recv() {
                let ppp = *ppp;
                self.shot_rx = None;
                out.extend(self.screenshot(&img, ppp));
            }
        }
        if let Some(imp) = &mut self.import {
            imp.text += &imp.proc.output();
            for line in imp.text.lines() {
                if let Some((label, pct)) = line.rsplit_once(' ').and_then(|(l, p)| Some((l, p.strip_suffix('%')?.parse::<f32>().ok()?))) {
                    imp.progress = Some((label.to_string(), pct / 100.0));
                }
            }
            let tiles = imp.text.lines().find_map(|l| l.strip_prefix("Tiles ready: ").map(PathBuf::from));
            let code = imp.proc.finished();
            let src = imp.source.clone();
            if let Some(_dir) = tiles.filter(|_| self.opened.is_none()) {
                self.open_now(&src, true, origin, north);
            }
            if let Some(code) = code {
                let text = std::mem::take(&mut self.import.as_mut().unwrap().text);
                self.import = None;
                if code == 0 {
                    if self.opened.is_none() {
                        self.open_now(&src, false, origin, north);
                    } else if let Some(o) = &self.opened {
                        self.range = RangeStore::new(o.dir.join("_range").is_dir().then(|| o.dir.join("_range")));
                        self.tools_waiting = false;
                    }
                    out.push(PanoEv::Status("Panoramas imported".into()));
                } else {
                    let why = text.lines().filter(|l| l.starts_with("Error")).collect::<Vec<_>>().join("\n");
                    self.error = Some(if why.is_empty() { "The import failed.".into() } else { why.trim_start_matches("Error: ").to_string() });
                    out.push(PanoEv::Warn("Panorama import failed".into(), self.error.clone().unwrap()));
                }
            } else {
                ctx.request_repaint_after(std::time::Duration::from_millis(200));
            }
        }
        if std::env::var_os("C2S_SELFTEST_VERBOSE").is_some() {
            eprintln!("pano: failed {:?} requested {:?} pending {} loader {} gl {} gpu {:?}", self.failed, self.requested, self.pending.len(), self.loader.is_some(), gl.is_some(), self.gpu.lock().unwrap().panos.keys().collect::<Vec<_>>());
        }
        if let Some(l) = &self.loader {
            while let Ok(d) = l.rx.try_recv() {
                self.requested.remove(&d.index);
                self.pending.push(d);
            }
        }
        if let Some(gl) = gl {
            let mut gpu = self.gpu.lock().unwrap();
            unsafe {
                gpu.init(gl);
                for t in std::mem::take(&mut gpu.stale) {
                    gl.delete_texture(t);
                }
            }
            if let Some(e) = gpu.failed.clone() {
                self.error.get_or_insert(e);
            }
            for d in std::mem::take(&mut self.pending) {
                match d.images {
                    Ok(imgs) => {
                        let equirect = self.panos().get(d.index).is_some_and(|p| p.tiles.is_none());
                        unsafe { gpu.upload(gl, d.index, imgs, equirect) };
                    }
                    Err(e) => {
                        self.failed.insert(d.index);
                        if self.wanted == Some(d.index) {
                            self.wanted = None;
                            out.push(PanoEv::Warn("Could not load the panorama".into(), e));
                        }
                    }
                }
            }
            let keep: HashSet<usize> = [self.current, self.wanted].into_iter().flatten().collect();
            unsafe { gpu.trim(gl, &keep) };
        }
        if let Some(w) = self.wanted {
            if self.gpu.lock().unwrap().panos.contains_key(&w) {
                self.current = Some(w);
                self.wanted = None;
                self.hover = None;
            } else {
                self.request(w, ctx);
            }
        }
        if let Some(c) = self.current.filter(|_| self.wanted.is_none()) {
            let n = self.panos().len();
            for j in [(c + 1) % n.max(1), (c + n - 1) % n.max(1)] {
                self.request(j, ctx);
            }
        }
        out
    }

    fn here(&self) -> Option<(&Panorama, Vec3)> {
        let p = self.panos().get(self.current?)?;
        Some((p, p.position?))
    }

    /// Other stations: (index, direction, distance, within visibility).
    fn markers(&self) -> Vec<(usize, Vec3, f64)> {
        let Some((_, me)) = self.here() else { return vec![] };
        self.panos()
            .iter()
            .enumerate()
            .filter(|(i, _)| Some(*i) != self.current)
            .filter_map(|(i, p)| {
                let d = sub(p.position?, me);
                let dist = (d[0] * d[0] + d[1] * d[1] + d[2] * d[2]).sqrt();
                (dist > 1e-3 && (self.visibility >= VISIBILITY_MAX || dist <= self.visibility)).then_some((i, d, dist))
            })
            .collect()
    }

    fn uniforms(&self, w: f64, h: f64) -> Option<Uniforms> {
        let i = self.current?;
        let p = self.panos().get(i)?;
        let tan = self.cam.tan_half();
        let mut u = Uniforms {
            index: i, fwd: f3(self.cam.forward()), right: f3(self.cam.right()), up: f3(self.cam.up()),
            tan: [(tan * w / h) as f32, tan as f32], mode: 0, rot: vec![], intr: vec![],
        };
        // column-major R^T (world -> image) = row-major R
        let push = |rot: &mut Vec<f32>, r: [[f64; 3]; 3]| rot.extend(r.iter().flatten().map(|v| *v as f32));
        match view::source_of(p)? {
            view::Source::Equirect(m) => {
                // m = R^T by rows; the shader wants R^T column-major, i.e. R by rows
                let t = [[m[0][0], m[1][0], m[2][0]], [m[0][1], m[1][1], m[2][1]], [m[0][2], m[1][2], m[2][2]]];
                push(&mut u.rot, t);
            }
            view::Source::Tiles(ts) => {
                u.mode = 1;
                for t in ts.iter().take(6) {
                    push(&mut u.rot, c2s::pano::e57_import::quat_to_r(t.rotation));
                    let (iw, ih) = (t.image_width as f64, t.image_height as f64);
                    u.intr.extend([
                        (t.focal_length / t.pixel_width / iw) as f32, (t.focal_length / t.pixel_height / ih) as f32,
                        ((t.principal_point_x + 0.5) / iw) as f32, ((t.principal_point_y + 0.5) / ih) as f32,
                    ]);
                }
            }
        }
        Some(u)
    }

    /// The viewer itself (central area).
    pub fn view(&mut self, ui: &mut egui::Ui) -> Vec<PanoEv> {
        let mut out = vec![];
        let (rect, resp) = ui.allocate_exact_size(ui.available_size(), Sense::click_and_drag());
        self.view_rect = rect;
        if self.shot_next {
            self.shoot_now(ui.ctx());
        }
        let painter = ui.painter_at(rect);
        painter.rect_filled(rect, 0.0, Color32::BLACK);
        let (w, h) = (rect.width() as f64, rect.height() as f64);
        if w < 2.0 || h < 2.0 {
            return out;
        }
        self.navigate(ui, &resp, rect);
        if let Some(u) = self.uniforms(w, h) {
            let gpu = self.gpu.clone();
            let cb = eframe::egui_glow::CallbackFn::new(move |_info, painter| unsafe {
                gpu.lock().unwrap().draw(painter.gl(), &u);
            });
            painter.add(egui::PaintCallback { rect, callback: Arc::new(cb) });
        }
        let at = |d: Vec3| self.cam.project(d, w, h).map(|(x, y)| rect.min + vec2(x as f32, y as f32));
        let focal = self.cam.focal(h);
        let hiding = self.shot.is_some();

        // markers: other stations
        let pointer = resp.hover_pos();
        let mut hover = None;
        let mut drawn = vec![];
        for (i, d, dist) in self.markers() {
            let Some(c) = at(d) else { continue };
            let r = (view::marker_angle(dist).tan() * focal) as f32;
            if pointer.is_some_and(|p| p.distance(c) <= r) && self.tool.is_none() {
                hover = Some(i);
            }
            drawn.push((i, c, r));
        }
        if !hiding {
            for (i, c, r) in &drawn {
                painter.circle_filled(*c, *r, if Some(*i) == hover { MARKER_HOVER } else { MARKER });
            }
        }
        self.hover = hover;
        if let Some(i) = hover {
            ui.ctx().set_cursor_icon(egui::CursorIcon::PointingHand);
            resp.clone().on_hover_text(self.panos()[i].name.clone());
        } else if self.tool.is_some() && resp.hovered() {
            ui.ctx().set_cursor_icon(egui::CursorIcon::Crosshair);
        }

        // measured points and the L between two of them
        self.draw_measure(&painter, &at);

        if !hiding {
            self.draw_compass(&painter, rect);
            if let Some((p, _)) = self.here() {
                let text = format!("{}   ({}/{})", p.name, self.current.unwrap_or(0) + 1, self.panos().len());
                let g = painter.layout_no_wrap(text, egui::FontId::proportional(14.0), Color32::WHITE);
                let at = rect.left_top() + vec2(10.0, 10.0);
                painter.rect_filled(Rect::from_min_size(at - vec2(6.0, 4.0), g.size() + vec2(12.0, 8.0)), 0.0, Color32::from_black_alpha(140));
                painter.galley(at, g, Color32::WHITE);
            }
            if self.wanted.is_some() {
                let name = self.wanted.and_then(|i| self.panos().get(i)).map(|p| p.name.clone()).unwrap_or_default();
                let g = painter.layout_no_wrap(format!("Loading {name} ..."), egui::FontId::proportional(14.0), Color32::WHITE);
                let at = rect.center_bottom() - vec2(g.size().x / 2.0, 20.0 + g.size().y);
                painter.rect_filled(Rect::from_min_size(at - vec2(6.0, 4.0), g.size() + vec2(12.0, 8.0)), 0.0, Color32::from_black_alpha(140));
                painter.galley(at, g, Color32::WHITE);
            }
        }

        if resp.clicked() {
            if let (Some(t), Some(pos)) = (self.tool, resp.interact_pointer_pos()) {
                let d = self.cam.ray((pos.x - rect.min.x) as f64, (pos.y - rect.min.y) as f64, w, h);
                self.measure_click(t, d);
            } else if let Some(i) = hover {
                self.go(i);
            }
        }
        if resp.hovered() || resp.has_focus() {
            self.keys(ui);
        }
        let _ = &mut out;
        out
    }

    fn navigate(&mut self, ui: &egui::Ui, resp: &egui::Response, _rect: Rect) {
        if resp.dragged_by(egui::PointerButton::Primary) || resp.dragged_by(egui::PointerButton::Secondary) || resp.dragged_by(egui::PointerButton::Middle) {
            let d = resp.drag_delta();
            self.cam.drag(d.x as f64, d.y as f64);
        }
        if !resp.hovered() {
            return;
        }
        let events = ui.input(|i| i.events.clone());
        for e in events {
            match e {
                Event::Zoom(f) => {
                    self.cam.fov /= f.clamp(0.5, 1.5) as f64;
                    self.cam.clamp();
                }
                Event::MouseWheel { unit, delta, modifiers, .. } => {
                    // Same rule as the canvases: the compositor knows what
                    // scrolled; without it a wheel turns in lines.
                    if self.trackpad.unwrap_or(unit == MouseWheelUnit::Point) && !modifiers.ctrl {
                        // two-finger drag looks around; the content follows
                        // the fingers, as the canvases pan with the same delta
                        self.cam.drag(delta.x as f64, delta.y as f64);
                    } else if delta.y != 0.0 {
                        self.cam.fov -= delta.y.signum() as f64 * 3.0;
                        self.cam.clamp();
                    }
                }
                _ => {}
            }
        }
    }

    fn keys(&mut self, ui: &egui::Ui) {
        if ui.ctx().text_edit_focused() {
            return;
        }
        let step = 0.05;
        ui.input_mut(|i| {
            if i.consume_key(egui::Modifiers::COMMAND, egui::Key::Space) {
                self.step(-1);
            } else if i.consume_key(egui::Modifiers::NONE, egui::Key::Space) {
                self.step(1);
            }
            if i.key_down(egui::Key::ArrowLeft) { self.cam.yaw -= step; }
            if i.key_down(egui::Key::ArrowRight) { self.cam.yaw += step; }
            if i.key_down(egui::Key::ArrowUp) { self.cam.pitch += step; }
            if i.key_down(egui::Key::ArrowDown) { self.cam.pitch -= step; }
        });
        self.cam.clamp();
    }

    fn measure_click(&mut self, tool: Tool, d: Vec3) {
        if self.tools_waiting {
            return;
        }
        let Some((p, me)) = self.here() else { return };
        let name = p.name.clone();
        let (u, v) = view::world_uv(d);
        let hit = self.range.get(&name).and_then(|img| c2s::pano::measure::measure_pixel(&img, u, v, me));
        let Some(pt) = hit else {
            self.message = "No elevation data at that point.".into();
            return;
        };
        let pt = [pt.x, pt.y, pt.z];
        match tool {
            Tool::Point => self.points = vec![pt],
            Tool::Height | Tool::Horizontal => {
                if self.points.len() != 1 {
                    self.points = vec![pt];
                } else {
                    self.points.push(pt);
                }
            }
        }
        self.message.clear();
    }

    fn draw_measure(&self, painter: &egui::Painter, at: &dyn Fn(Vec3) -> Option<Pos2>) {
        let Some((_, me)) = self.here() else { return };
        let rel = |p: Vec3| sub(p, me);
        let halo = Stroke::new(3.0, Color32::from_black_alpha(200));
        let line = Stroke::new(1.4, MARK);
        // a straight 3D segment stays straight on screen; clip at the camera
        let segment = |a: Vec3, b: Vec3, dashed: bool| {
            let n = 64;
            let pts: Vec<Pos2> = (0..=n).filter_map(|k| {
                let t = k as f64 / n as f64;
                at(rel([a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t]))
            }).collect();
            if pts.len() < 2 {
                return;
            }
            if dashed {
                painter.extend(egui::Shape::dashed_line(&pts, halo, 10.0, 6.0));
                painter.extend(egui::Shape::dashed_line(&pts, line, 10.0, 6.0));
            } else {
                painter.add(egui::Shape::line(pts.clone(), halo));
                painter.add(egui::Shape::line(pts, line));
            }
        };
        if let [a, b] = self.points[..] {
            let (lo, hi) = if a[2] <= b[2] { (a, b) } else { (b, a) };
            let corner = [hi[0], hi[1], lo[2]];
            let height = self.tool != Some(Tool::Horizontal);
            segment(lo, corner, height);
            segment(corner, hi, !height);
        }
        for p in &self.points {
            if let Some(c) = at(rel(*p)) {
                for (s, w) in [(halo, 4.0), (line, 2.0)] {
                    let s = Stroke::new(w, s.color);
                    painter.circle_stroke(c, 9.0, s);
                    for (dx, dy) in [(1.0, 0.0), (-1.0, 0.0), (0.0, 1.0), (0.0, -1.0)] {
                        let v = vec2(dx, dy);
                        painter.line_segment([c + v * 4.0, c + v * 14.0], s);
                    }
                }
                painter.circle_filled(c, 1.5, MARK);
            }
        }
    }

    fn draw_compass(&self, painter: &egui::Painter, rect: Rect) {
        if self.here().is_none() {
            return;
        }
        // scan +Y is north (LV95 grid north for a georeferenced scan); the
        // drawings are turned from it by north_deg, the compass is not
        let bearing = -self.cam.yaw;
        crate::style::north_sign(painter, rect, vec2(bearing.sin() as f32, -bearing.cos() as f32));
    }

    // ── the tools panel (left) ─────────────────────────────────────────

    /// Coordinates of a measured (scan-frame) point: project, then LV95 if known.
    pub fn coords(&self, p: Vec3) -> (Vec3, Option<Vec3>) {
        (self.frame.to_project(p), self.frame.to_lv95(p))
    }

    /// The left panel.
    pub fn panel(&mut self, ui: &mut egui::Ui) -> Vec<PanoEv> {
        let mut out = vec![];
        let row = crate::style::ROW;
        ui.add_space(6.0);
        ui.strong("Panoramas");
        ui.add_space(4.0);
        if let Some(src) = &self.source {
            ui.add(egui::Label::new(c2s::state::file_name(src)).truncate()).on_hover_text(src.display().to_string());
        } else {
            ui.weak("This project has no panoramas.");
        }
        if self.source.is_none() {
            // Changing the source is in the menu; the button only helps an empty tab.
            let tip = "An .e57 with photos, or one 360 .jpg of a folder of them (.jpg + .txt).\n360 jpgs are a project of their own: point clouds are not loaded with them.";
            if ui.add(egui::Button::new("Open panoramas ...").min_size(vec2(0.0, row))).on_hover_text(tip).clicked() {
                out.push(PanoEv::Pick);
            }
        }
        if let Some(imp) = &self.import {
            ui.add_space(6.0);
            let (label, f) = imp.progress.clone().unwrap_or(("Importing".into(), 0.0));
            ui.add(egui::ProgressBar::new(f).text(label));
        }
        if let Some(e) = &self.error {
            ui.add_space(6.0);
            ui.colored_label(crate::style::RED, e);
        }
        if self.opened.is_none() {
            return out;
        }

        ui.add_space(10.0);
        ui.separator();
        ui.strong("Station");
        ui.add_space(4.0);
        ui.label("Visibility");
        let mut v = self.visibility;
        ui.add(egui::Slider::new(&mut v, 0.0..=VISIBILITY_MAX).custom_formatter(|v, _| if v >= VISIBILITY_MAX { "all".into() } else { format!("{v:.0} m") }));
        self.visibility = v;

        ui.add_space(10.0);
        ui.separator();
        ui.strong("Measure");
        let can_measure = self.opened.as_ref().is_some_and(|o| o.range_dir.is_some()) && !self.tools_waiting;
        if self.tools_waiting {
            ui.weak("Elevation data is still being processed.");
        }
        ui.horizontal_wrapped(|ui| {
            for (t, label, tip) in [
                (Tool::Point, "Point", "Click a point: its elevation and coordinates"),
                (Tool::Height, "Height", "Two clicks: the height difference"),
                (Tool::Horizontal, "Horizontal", "Two clicks: the horizontal distance"),
            ] {
                let on = self.tool == Some(t);
                if icon_button(ui, can_measure, on, Some(t), label).on_hover_text(tip).clicked() {
                    self.tool = if on { None } else { Some(t) };
                    self.points.clear();
                    self.message.clear();
                }
            }
            if icon_button(ui, self.tool.is_some() || !self.points.is_empty(), false, None, "Clear").on_hover_text("Clear the measurement and put the tool away").clicked() {
                self.tool = None;
                self.points.clear();
                self.message.clear();
            }
        });
        if !self.message.is_empty() {
            ui.label(&self.message);
        }
        self.results(ui);
        out
    }

    /// File > Export > View as JPG (Ctrl+J): only with a station on screen.
    pub fn can_shoot(&self) -> bool {
        self.here().is_some() && self.shot.is_none() && !self.shot_next && self.view_rect.is_positive()
    }

    /// Save what is on screen, without the station circles (see `screenshot`),
    /// on the next frame.
    pub fn take_shot(&mut self, ctx: &egui::Context) {
        if self.can_shoot() {
            self.shot_next = true;
            ctx.request_repaint();
        }
    }

    fn shoot_now(&mut self, ctx: &egui::Context) {
        self.shot_next = false;
        self.shot = Some(self.view_rect);
        let (tx, rx) = channel();
        let c = ctx.clone();
        self.shot_rx = Some((rx, ctx.pixels_per_point()));
        ctx.send_viewport_cmd(egui::ViewportCommand::Screenshot(egui::ScreenshotCallback::new(move |img| {
            let _ = tx.send(img);
            c.request_repaint();
        })));
    }

    /// The measured distance (or a point's elevation) first, then the
    /// coordinates folded away (Project, LV95) so the panel stays quiet.
    fn results(&self, ui: &mut egui::Ui) {
        if self.points.is_empty() {
            return;
        }
        let headline = |ui: &mut egui::Ui, what: &str, value: String| {
            ui.add_space(6.0);
            ui.weak(what);
            ui.horizontal(|ui| {
                // the measurement's colour next to its value
                let (r, _) = ui.allocate_exact_size(vec2(6.0, 22.0), egui::Sense::hover());
                ui.painter().rect_filled(r, 2.0, crate::style::SURVEY);
                ui.label(egui::RichText::new(format!("{value} m")).heading().strong());
            });
        };
        if let ([p], Some(Tool::Point)) = (&self.points[..], self.tool) {
            // the altitude when known, and always the height from the local zero
            let (local, lv95) = self.coords(*p);
            if let Some(alt) = lv95.and_then(|q| self.frame.altitude(q)) {
                headline(ui, "Altitude", format!("{alt:.2}"));
            }
            headline(ui, "From local zero", signed(local[2]));
        }
        if let [a, b] = self.points[..] {
            let (what, d) = if self.tool == Some(Tool::Horizontal) {
                ("Horizontal distance", (b[0] - a[0]).hypot(b[1] - a[1]))
            } else {
                ("Height difference", (b[2] - a[2]).abs())
            };
            headline(ui, what, format!("{d:.2}"));
        }
        let both = self.points.len() == 2;
        let names = ["Point A", "Point B"];
        let show = |ui: &mut egui::Ui, title: &str, f: &dyn Fn(Vec3) -> Option<Vec3>| {
            let pts: Vec<Option<Vec3>> = self.points.iter().map(|p| f(*p)).collect();
            if pts.iter().any(Option::is_none) {
                return;
            }
            ui.add_space(4.0);
            egui::CollapsingHeader::new(egui::RichText::new(title).strong()).id_salt(("pano-coords", title)).default_open(false).show(ui, |ui| {
                for (k, p) in pts.into_iter().flatten().enumerate() {
                    if both {
                        ui.weak(names[k]);
                    }
                    for (axis, v) in ["E", "N", "Z"].iter().zip(p) {
                        ui.monospace(format!("{axis}: {}", fmt3(v)));
                    }
                }
            });
        };
        show(ui, "Project", &|p| Some(self.coords(p).0));
        show(ui, "LV95", &|p| self.coords(p).1);
    }

    /// A screenshot arrived: crop the view and save it as JPG next to the panoramas.
    pub fn screenshot(&mut self, img: &egui::ColorImage, ppp: f32) -> Option<PanoEv> {
        let rect = self.shot.take()?;
        let dir = match &self.dirs {
            Some(d) => d.1.clone(),
            None => self.opened.as_ref().map(|o| c2s::pano::project::screenshot_dir(&o.dir))?,
        };
        let (x0, y0) = ((rect.min.x * ppp).round().max(0.0) as usize, (rect.min.y * ppp).round().max(0.0) as usize);
        let (x1, y1) = (((rect.max.x * ppp).round() as usize).min(img.size[0]), ((rect.max.y * ppp).round() as usize).min(img.size[1]));
        if x1 <= x0 || y1 <= y0 {
            return None;
        }
        let mut rgb = Vec::with_capacity((x1 - x0) * (y1 - y0) * 3);
        for y in y0..y1 {
            for x in x0..x1 {
                let c = img.pixels[y * img.size[0] + x];
                rgb.extend([c.r(), c.g(), c.b()]);
            }
        }
        let result = (|| -> Result<PathBuf, String> {
            std::fs::create_dir_all(&dir).map_err(|e| format!("{}: {e}", dir.display()))?;
            let name = self.namer.next(&dir, &c2s::pano::project::ScreenshotNamer::today());
            let path = dir.join(name);
            let jpg = c2s::pano::e57_import::encode_jpeg_rgb(&rgb, x1 - x0, y1 - y0)?;
            std::fs::write(&path, jpg).map_err(|e| format!("{}: {e}", path.display()))?;
            Ok(path)
        })();
        Some(match result {
            Ok(p) => PanoEv::Status(format!("Saved {}", p.display())),
            Err(e) => PanoEv::Warn("Could not save the view".into(), e),
        })
    }

    pub fn wants_screenshot(&self) -> bool {
        self.shot.is_some()
    }
}

/// A square button with the drawing of a measure tool (None: the bin that
/// clears), the same drawings as the web page's (index.html, a 20 x 20 box).
/// `name` is what a screen reader says.
fn icon_button(ui: &mut egui::Ui, enabled: bool, on: bool, tool: Option<Tool>, name: &str) -> egui::Response {
    let lines: &[&[(f32, f32)]] = match tool {
        Some(Tool::Point) => &[&[(10.0, 1.5), (10.0, 6.0)], &[(10.0, 14.0), (10.0, 18.5)], &[(1.5, 10.0), (6.0, 10.0)], &[(14.0, 10.0), (18.5, 10.0)]],
        Some(Tool::Height) => &[&[(5.0, 2.5), (15.0, 2.5)], &[(5.0, 17.5), (15.0, 17.5)], &[(10.0, 3.0), (10.0, 17.0)],
                                &[(7.5, 6.0), (10.0, 3.0), (12.5, 6.0)], &[(7.5, 14.0), (10.0, 17.0), (12.5, 14.0)]],
        Some(Tool::Horizontal) => &[&[(2.5, 5.0), (2.5, 15.0)], &[(17.5, 5.0), (17.5, 15.0)], &[(3.0, 10.0), (17.0, 10.0)],
                                    &[(6.0, 7.5), (3.0, 10.0), (6.0, 12.5)], &[(14.0, 7.5), (17.0, 10.0), (14.0, 12.5)]],
        None => &[&[(3.5, 5.5), (16.5, 5.5)], &[(7.5, 5.5), (7.5, 2.5), (12.5, 2.5), (12.5, 5.5)], &[(5.0, 5.5), (6.0, 17.5), (14.0, 17.5), (15.0, 5.5)],
                  &[(8.5, 8.5), (8.5, 14.5)], &[(11.5, 8.5), (11.5, 14.5)]],
    };
    let resp = ui.add_enabled(enabled, egui::Button::new("").selected(on).min_size(vec2(44.0, crate::style::ROW)));
    resp.widget_info(|| egui::WidgetInfo::selected(egui::Role::Button, enabled, on, name));
    let mut ink = ui.style().interact_selectable(&resp, on).fg_stroke.color;
    if !enabled {
        ink = ink.gamma_multiply(0.4);
    }
    let stroke = Stroke::new(1.5, ink);
    let at = |(x, y): (f32, f32)| resp.rect.center() + vec2(x - 10.0, y - 10.0);
    for l in lines {
        ui.painter().add(egui::Shape::line(l.iter().copied().map(at).collect(), stroke));
    }
    if tool == Some(Tool::Point) {
        ui.painter().circle_stroke(resp.rect.center(), 3.2, stroke);
    }
    resp
}

/// "+1.25", "-0.30", or 0.00 with a plus-minus sign: a height above or below the local zero.
fn signed(v: f64) -> String {
    let s = format!("{:.2}", v.abs());
    let sign = if s == "0.00" { "\u{b1}" } else if v < 0.0 { "-" } else { "+" };
    format!("{sign}{s}")
}

fn fmt3(v: f64) -> String {
    let s = format!("{v:.3}");
    let (int, frac) = s.split_once('.').unwrap_or((&s, ""));
    let (sign, digits) = int.strip_prefix('-').map_or(("", int), |d| ("-", d));
    let mut g = String::new();
    for (i, ch) in digits.chars().enumerate() {
        if i > 0 && (digits.len() - i) % 3 == 0 {
            g.push('\'');
        }
        g.push(ch);
    }
    format!("{sign}{g}.{frac}")
}

#[cfg(test)]
mod tests {
    #[test]
    fn swiss_thousands() {
        assert_eq!(super::fmt3(2730560.017), "2'730'560.017");
        assert_eq!(super::fmt3(-1.5), "-1.500");
        assert_eq!(super::fmt3(812.0), "812.000");
    }

    #[test]
    fn signed_heights() {
        assert_eq!(super::signed(1.25), "+1.25");
        assert_eq!(super::signed(-0.3), "-0.30");
        assert_eq!(super::signed(-0.001), "\u{b1}0.00");
    }
}
