//! The two preview canvases: X-ray image, elements on it, zoom/pan, dragging
//! and drawing. A canvas never changes the project: it returns [`Ev`]s.

use crate::geometry::{self as g, Xf, P};
use c2s::cadimage::{resize, Filter, Img};
use c2s::state::{effective_slab, Kind, State};
use eframe::egui::{
    self, pos2, vec2, Align2, Color32, ColorImage, CursorIcon, Event, FontId, Mesh, MouseWheelUnit, Painter, PointerButton, Pos2, Rect, Sense,
    Shape, Stroke, TextureHandle, TextureOptions, Vec2,
};

const MAX_PREVIEW_PX: usize = 8000;
const ZOOM_MIN: f32 = 0.15;
const ZOOM_MAX: f32 = 40.0;
const HANDLE: f32 = 10.0;
const GRAB: f32 = 9.0;
const PAN_START: f32 = 8.0;
const ALIGN_R: f64 = 280.0;
/// North sign on the Plan View: radius and margin from the corner (px).
const NORTH_R: f32 = 18.0;
const NORTH_MARGIN: f32 = 16.0;

#[derive(Clone, Copy, PartialEq, Eq, Hash, Debug, PartialOrd, Ord)]
pub enum Key {
    Item(Kind, usize),
    /// (plan, region)
    Region(usize, usize),
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum View {
    Top,
    Side,
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Draw {
    Facade,
    Section,
    Plan,
    Region,
}

#[derive(Clone, PartialEq, Debug)]
pub enum Ev {
    Select(Key),
    Vertical { kind: Kind, index: usize, p1: P, p2: P, front: f64, back: f64 },
    PlanZ { index: usize, z_bottom: f64, z_top: f64 },
    Region { plan: usize, index: usize, p1: P, p2: P, angle: f64 },
    RegionZ { plan: usize, index: usize, z_bottom: f64, z_top: f64 },
    PlanCut { index: usize, z: f64 },
    RegionCut { plan: usize, index: usize, z: f64 },
    Reverse(Kind, usize),
    Drawn { what: Draw, p1: P, p2: P },
    DrawnPlan { z_bottom: f64, z_top: f64 },
    Align(f64),
}

#[derive(Clone, Copy, PartialEq, Debug)]
enum Part {
    Body,
    P1,
    P2,
    Front,
    Back,
    Top,
    Bottom,
    Rotate,
    Align,
    /// a plan's or region's cut line (side view)
    Cut,
}

struct Drag {
    key: Key,
    part: Part,
    /// pointer minus handle position (scene), so a handle doesn't jump
    grab: P,
    start_world: P,
    start: (P, P),
    /// rotate: centre + half extents when the drag began
    rect: (P, f64, f64),
}

pub struct Canvas {
    view: View,
    img: Option<Img>,
    xf: Option<Xf>,
    tex: Option<(TextureHandle, bool)>,
    zoom: f32,
    fit_zoom: Option<f32>,
    cam: P,
    fit: bool,
    size: Vec2,
    pub draw: Option<Draw>,
    draw_from: Option<P>,
    drag: Option<Drag>,
    /// left press on empty canvas, waiting to see whether it becomes a pan
    left_from: Option<Pos2>,
    panning: bool,
    /// align tool: handle angle and how far the preview is turned (degrees),
    /// about `pivot`
    pub align: Option<f64>,
    pub rotation: f64,
    /// the compositor says a trackpad (true) or wheel (false) is scrolling
    pub trackpad: Option<bool>,
}

pub struct Scene<'a> {
    pub state: &'a State,
    pub selected: Option<Key>,
    /// plan whose regions are shown
    pub regions_of: Option<usize>,
    pub dark: bool,
    /// true north, degrees clockwise from project +Y (the plan's north sign)
    pub north_deg: f64,
    /// the preview is being read: say so instead of "Add a point cloud"
    pub loading: bool,
}

fn rgba(r: u8, g: u8, b: u8, a: u8) -> Color32 {
    Color32::from_rgba_unmultiplied(r, g, b, a)
}

/// (fill, selected fill, line)
fn colours(key: Key) -> (Color32, Color32, Color32) {
    match key {
        Key::Item(Kind::Facade, _) => (Color32::TRANSPARENT, rgba(100, 180, 255, 255), rgba(60, 140, 255, 230)),
        Key::Item(Kind::Section, _) => (rgba(220, 80, 30, 50), rgba(220, 80, 30, 110), rgba(220, 80, 30, 230)),
        Key::Item(Kind::Plan, _) => (rgba(30, 180, 80, 45), rgba(30, 180, 80, 100), rgba(30, 180, 80, 220)),
        Key::Region(..) => (rgba(190, 70, 220, 60), rgba(190, 70, 220, 130), rgba(190, 70, 220, 230)),
    }
}

impl Canvas {
    pub fn new(view: View) -> Self {
        Canvas {
            view, img: None, xf: None, tex: None, zoom: 1.0, fit_zoom: None, cam: [0.0; 2], fit: true, size: Vec2::ZERO, draw: None,
            draw_from: None, drag: None, left_from: None, panning: false, align: None, rotation: 0.0,
            trackpad: None,
        }
    }

    pub fn set_image(&mut self, img: Img, bounds: [f64; 4]) {
        let img = c2s::preview::light_ink(img);
        self.xf = Some(Xf::new(bounds, img.w, img.h));
        self.img = Some(img);
        self.tex = None;
        self.rotation = 0.0;
        self.fit = true;
    }

    pub fn clear(&mut self) {
        *self = Canvas::new(self.view);
    }

    pub fn has_image(&self) -> bool {
        self.img.is_some()
    }

    /// (zoom, centre in image pixels)
    pub fn view(&self) -> (f32, P) {
        (self.zoom, self.cam)
    }

    /// Show the whole image at the next frame.
    pub fn fit_view(&mut self) {
        self.fit = true;
    }

    pub fn start_draw(&mut self, what: Draw) {
        self.draw = Some(what);
        self.draw_from = None;
    }

    pub fn cancel_draw(&mut self) {
        self.draw = None;
        self.draw_from = None;
    }

    fn screen(&self, rect: Rect, s: P) -> Pos2 {
        rect.center() + vec2((s[0] - self.cam[0]) as f32, (s[1] - self.cam[1]) as f32) * self.zoom
    }

    fn scene(&self, rect: Rect, p: Pos2) -> P {
        let d = (p - rect.center()) / self.zoom;
        [self.cam[0] + d.x as f64, self.cam[1] + d.y as f64]
    }

    /// Where the align handle sits and the preview turns (scene): the local
    /// zero, or the middle of the image when the zero lies outside it. Only
    /// the display turns here, so the choice doesn't change the result.
    fn pivot(&self, xf: &Xf) -> P {
        let z = xf.to_scene([0.0, 0.0]);
        if z[0] >= 0.0 && z[1] >= 0.0 && z[0] <= xf.w && z[1] <= xf.h { z } else { [xf.w / 2.0, xf.h / 2.0] }
    }

    fn zoom_by(&mut self, rect: Rect, at: Pos2, factor: f32) {
        if !(factor.is_finite() && factor > 0.0) {
            return;
        }
        let before = self.scene(rect, at);
        let mut z = self.zoom * factor;
        if let Some(f) = self.fit_zoom {
            z = z.clamp(f * ZOOM_MIN, f * ZOOM_MAX);
        }
        self.zoom = z;
        let after = self.scene(rect, at);
        self.cam = [self.cam[0] + before[0] - after[0], self.cam[1] + before[1] - after[1]];
        self.clamp_cam();
    }

    fn pan_by(&mut self, d: Vec2) {
        self.cam = [self.cam[0] - (d.x / self.zoom) as f64, self.cam[1] - (d.y / self.zoom) as f64];
        self.clamp_cam();
    }

    /// Keep some of the image in view.
    fn clamp_cam(&mut self) {
        if let Some(x) = self.xf {
            self.cam = [self.cam[0].clamp(0.0, x.w), self.cam[1].clamp(0.0, x.h)];
        }
    }

    fn texture(&mut self, ctx: &egui::Context, dark: bool) -> Option<egui::TextureId> {
        let img = self.img.as_ref()?;
        if self.tex.as_ref().is_none_or(|(_, d)| *d != dark) {
            let max = MAX_PREVIEW_PX.min(ctx.input(|i| i.max_texture_side));
            let mut grey = Img { w: img.w, h: img.h, mode: "L", data: c2s::preview::tint(img, dark) };
            let longest = grey.w.max(grey.h);
            if longest > max {
                let f = max as f64 / longest as f64;
                let side = |n: usize| ((n as f64 * f).round() as usize).clamp(1, max);
                grey = resize(&grey, side(img.w), side(img.h), Filter::Lanczos);
            }
            let ci = ColorImage::from_gray([grey.w, grey.h], &grey.data);
            self.tex = Some((ctx.load_texture(format!("preview {:?}", self.view), ci, TextureOptions::LINEAR), dark));
        }
        self.tex.as_ref().map(|t| t.0.id())
    }

    // ── interaction ─────────────────────────────────────────────────────

    /// Items of this view, bottom to top.
    fn keys(&self, sc: &Scene) -> Vec<Key> {
        let mut v = Vec::new();
        match self.view {
            View::Top => {
                v.extend((0..sc.state.facades.len()).map(|i| Key::Item(Kind::Facade, i)));
                v.extend((0..sc.state.sections.len()).map(|i| Key::Item(Kind::Section, i)));
            }
            View::Side => v.extend((0..sc.state.plans.len()).map(|i| Key::Item(Kind::Plan, i))),
        }
        if let Some(plan) = sc.regions_of.and_then(|p| sc.state.plans.get(p).map(|pl| (p, pl))) {
            v.extend((0..plan.1.regions.len()).map(|r| Key::Region(plan.0, r)));
        }
        if let Some(s) = sc.selected {
            if let Some(i) = v.iter().position(|k| *k == s) {
                v.remove(i);
                v.push(s);
            }
        }
        v
    }

    /// Handles of the selected item: (part, scene position).
    fn handles(&self, sc: &Scene, key: Key, xf: &Xf) -> Vec<(Part, P)> {
        let mut h = Vec::new();
        match key {
            Key::Item(Kind::Plan, i) => {
                let e = &sc.state.plans[i];
                let x = xf.w / 2.0;
                h.push((Part::Top, [x, xf.to_scene([0.0, e.z_top])[1]]));
                h.push((Part::Bottom, [x, xf.to_scene([0.0, e.z_bottom])[1]]));
            }
            Key::Item(k, i) => {
                let e = &sc.state.items(k)[i];
                if k == Kind::Section {
                    let (f, b) = effective_slab(e, k);
                    let (n, m) = (g::normal(e.p1, e.p2), g::mid(e.p1, e.p2));
                    h.push((Part::Front, xf.to_scene(g::offset(m, n, -f))));
                    h.push((Part::Back, xf.to_scene(g::offset(m, n, b))));
                }
                h.push((Part::P1, xf.to_scene(e.p1)));
                h.push((Part::P2, xf.to_scene(e.p2)));
            }
            Key::Region(p, r) => {
                let reg = &sc.state.plans[p].regions[r];
                if self.view == View::Top {
                    h.push((Part::P1, xf.to_scene(reg.p1)));
                    h.push((Part::P2, xf.to_scene(reg.p2)));
                    h.push((Part::Rotate, xf.to_scene(g::rotate_handle(reg.p1, reg.p2, reg.angle_deg))));
                } else {
                    let (a, b) = g::rect_x_range(reg.p1, reg.p2, reg.angle_deg);
                    let x = (xf.to_scene([a, 0.0])[0] + xf.to_scene([b, 0.0])[0]) / 2.0;
                    h.push((Part::Top, [x, xf.to_scene([0.0, reg.z_top])[1]]));
                    h.push((Part::Bottom, [x, xf.to_scene([0.0, reg.z_bottom])[1]]));
                }
            }
        }
        h
    }

    /// Side view: the band's rectangle in scene pixels.
    fn band(&self, sc: &Scene, key: Key, xf: &Xf) -> Option<[f64; 4]> {
        let (x0, x1, zb, zt) = match key {
            Key::Item(Kind::Plan, i) => (0.0, xf.w, sc.state.plans[i].z_bottom, sc.state.plans[i].z_top),
            Key::Region(p, r) => {
                let reg = &sc.state.plans[p].regions[r];
                let (a, b) = g::rect_x_range(reg.p1, reg.p2, reg.angle_deg);
                (xf.to_scene([a, 0.0])[0], xf.to_scene([b, 0.0])[0], reg.z_bottom, reg.z_top)
            }
            _ => return None,
        };
        let (ya, yb) = (xf.to_scene([0.0, zt])[1], xf.to_scene([0.0, zb])[1]);
        Some([x0.min(x1), ya.min(yb), x0.max(x1), ya.max(yb)])
    }

    /// Side view: the selected plan's or region's cut line, (x0, x1, y) in
    /// scene pixels. A region without its own cut shows the plan's.
    fn cut_line(&self, sc: &Scene, key: Key, xf: &Xf) -> Option<(f64, f64, f64)> {
        if self.view != View::Side {
            return None;
        }
        let z = match key {
            Key::Item(Kind::Plan, i) => sc.state.plans.get(i)?.cut_z?,
            Key::Region(p, r) => {
                let (pl, reg) = (sc.state.plans.get(p)?, sc.state.plans.get(p)?.regions.get(r)?);
                reg.cut_z.or(pl.cut_z.filter(|z| (reg.z_bottom..=reg.z_top).contains(z)))?
            }
            _ => return None,
        };
        let b = self.band(sc, key, xf)?;
        Some((b[0], b[2], xf.to_scene([0.0, z])[1]))
    }

    fn body_hit(&self, sc: &Scene, key: Key, xf: &Xf, rect: Rect, at: Pos2) -> bool {
        let to = |p: P| {
            let s = self.screen(rect, xf.to_scene(p));
            [s.x as f64, s.y as f64]
        };
        let m = [at.x as f64, at.y as f64];
        match (self.view, key) {
            (View::Top, Key::Item(k, i)) => {
                let e = &sc.state.items(k)[i];
                if g::dist_to_segment(m, to(e.p1), to(e.p2)) <= GRAB as f64 {
                    return true;
                }
                let (f, b) = effective_slab(e, k);
                k == Kind::Section && g::in_polygon(m, &g::section_corners(e.p1, e.p2, f, b).map(to))
            }
            (View::Top, Key::Region(p, r)) => {
                let reg = &sc.state.plans[p].regions[r];
                g::in_polygon(m, &g::rect_corners(reg.p1, reg.p2, reg.angle_deg).map(to))
            }
            (View::Side, _) => self.band(sc, key, xf).is_some_and(|b| {
                let r = Rect::from_min_max(self.screen(rect, [b[0], b[1]]), self.screen(rect, [b[2], b[3]]));
                r.expand(4.0).contains(at)
            }),
        }
    }

    fn triangle(&self, sc: &Scene, kind: Kind, i: usize, xf: &Xf, rect: Rect) -> [Pos2; 3] {
        let e = &sc.state.items(kind)[i];
        // a section's handles sit in the middle of its line: keep clear of them
        let t = if kind == Kind::Section { 0.35 } else { 0.5 };
        let (n, m) = (g::normal(e.p1, e.p2), [e.p1[0] + (e.p2[0] - e.p1[0]) * t, e.p1[1] + (e.p2[1] - e.p1[1]) * t]);
        let c = self.screen(rect, xf.to_scene(m));
        // points into the view/cut (-n): display only
        let t = self.screen(rect, xf.to_scene(g::offset(m, n, -1.0)));
        let d = (t - c).normalized();
        let d = if d.length() < 0.5 { vec2(1.0, 0.0) } else { d };
        let side = d.rot90();
        const S: f32 = 11.0;
        [c + d * S, c - d * S * 0.6 + side * S * 0.7, c - d * S * 0.6 - side * S * 0.7]
    }

    fn hit(&self, sc: &Scene, rect: Rect, at: Pos2) -> Option<(Key, Option<Part>)> {
        let xf = self.xf.as_ref()?;
        let near = |p: P| (self.screen(rect, p) - at).length() <= GRAB;
        if let Some(s) = sc.selected.filter(|s| self.keys(sc).contains(s)) {
            for (part, p) in self.handles(sc, s, xf) {
                if near(p) {
                    return Some((s, Some(part)));
                }
            }
            if let Some((x0, x1, y)) = self.cut_line(sc, s, xf) {
                let (a, b) = (self.screen(rect, [x0, y]), self.screen(rect, [x1, y]));
                if (at.y - a.y).abs() <= GRAB * 0.7 && at.x >= a.x.min(b.x) - GRAB && at.x <= a.x.max(b.x) + GRAB {
                    return Some((s, Some(Part::Cut)));
                }
            }
        }
        for key in self.keys(sc).into_iter().rev() {
            if let (View::Top, Key::Item(k, i)) = (self.view, key) {
                let t = self.triangle(sc, k, i, xf, rect).map(|p| [p.x as f64, p.y as f64]);
                if g::in_polygon([at.x as f64, at.y as f64], &t) {
                    return Some((key, None)); // flip direction
                }
            }
            if self.body_hit(sc, key, xf, rect, at) {
                return Some((key, Some(Part::Body)));
            }
        }
        None
    }

    fn begin_drag(&mut self, sc: &Scene, rect: Rect, at: Pos2, key: Key, part: Part) {
        let Some(xf) = self.xf else { return };
        let s = self.scene(rect, at);
        let handle = match (part, self.cut_line(sc, key, &xf)) {
            (Part::Cut, Some((_, _, y))) => [s[0], y],
            _ => self.handles(sc, key, &xf).into_iter().find(|h| h.0 == part).map(|h| h.1).unwrap_or(s),
        };
        let (start, rect0) = match key {
            Key::Item(k, i) => ((sc.state.items(k)[i].p1, sc.state.items(k)[i].p2), ([0.0; 2], 0.0, 0.0)),
            Key::Region(p, r) => {
                let reg = &sc.state.plans[p].regions[r];
                ((reg.p1, reg.p2), g::rect_center(reg.p1, reg.p2, reg.angle_deg))
            }
        };
        self.drag = Some(Drag { key, part, grab: [s[0] - handle[0], s[1] - handle[1]], start_world: xf.to_world(s), start, rect: rect0 });
    }

    fn drag_event(&self, sc: &Scene, rect: Rect, at: Pos2, shift: bool) -> Option<Ev> {
        let (d, xf) = (self.drag.as_ref()?, self.xf.as_ref()?);
        let s = self.scene(rect, at);
        let w = xf.to_world([s[0] - d.grab[0], s[1] - d.grab[1]]);
        let moved = |p: P| {
            let m = xf.to_world(s);
            [p[0] + m[0] - d.start_world[0], p[1] + m[1] - d.start_world[1]]
        };
        match d.key {
            Key::Item(Kind::Plan, index) => {
                let e = sc.state.plans.get(index)?;
                let (zb, zt) = match d.part {
                    Part::Top => (e.z_bottom, w[1].max(e.z_bottom + 0.01)),
                    Part::Bottom => (w[1].min(e.z_top - 0.01), e.z_top),
                    Part::Cut => return Some(Ev::PlanCut { index, z: w[1].max(e.z_bottom).min(e.z_top) }),
                    _ => return None,
                };
                Some(Ev::PlanZ { index, z_bottom: zb, z_top: zt })
            }
            Key::Item(kind, index) => {
                let e = sc.state.items(kind).get(index)?;
                let (mut p1, mut p2) = (e.p1, e.p2);
                let (mut front, mut back) = effective_slab(e, kind);
                let lock = |m: P, anchor: P, moving: P| if shift { g::lock_to_line(m, anchor, moving) } else { m };
                let (n, m) = (g::normal(p1, p2), g::mid(p1, p2));
                let along = (w[0] - m[0]) * n[0] + (w[1] - m[1]) * n[1];
                match d.part {
                    Part::P1 => p1 = lock(w, p2, p1),
                    Part::P2 => p2 = lock(w, p1, p2),
                    Part::Front => front = (-along).max(0.01),
                    Part::Back => back = along.max(0.01),
                    Part::Body => (p1, p2) = (moved(d.start.0), moved(d.start.1)),
                    _ => return None,
                }
                Some(Ev::Vertical { kind, index, p1, p2, front, back })
            }
            Key::Region(plan, index) => {
                let r = sc.state.plans.get(plan)?.regions.get(index)?;
                if self.view == View::Side {
                    let (zb, zt) = match d.part {
                        Part::Top => (r.z_bottom, w[1].max(r.z_bottom + 0.01)),
                        Part::Bottom => (w[1].min(r.z_top - 0.01), r.z_top),
                        Part::Cut => return Some(Ev::RegionCut { plan, index, z: w[1].max(r.z_bottom).min(r.z_top) }),
                        _ => return None,
                    };
                    return Some(Ev::RegionZ { plan, index, z_bottom: zb, z_top: zt });
                }
                let (p1, p2, angle) = match d.part {
                    Part::P1 => (w, r.p2, r.angle_deg),
                    Part::P2 => (r.p1, w, r.angle_deg),
                    Part::Body => (moved(d.start.0), moved(d.start.1), r.angle_deg),
                    Part::Rotate => {
                        let (c, hw, hh) = d.rect;
                        let a = g::angle_from_handle(c, w);
                        let (p1, p2) = g::rect_for_angle(c, hw, hh, a);
                        (p1, p2, a)
                    }
                    _ => return None,
                };
                Some(Ev::Region { plan, index, p1, p2, angle })
            }
        }
    }

    fn finish_draw(&mut self, what: Draw, a: P, b: P, shift: bool) -> Option<Ev> {
        let xf = self.xf.as_ref()?;
        match what {
            Draw::Plan => {
                let (z1, z2) = (xf.to_world(a)[1], xf.to_world(b)[1]);
                (((z1 - z2).abs()) >= 0.05).then(|| Ev::DrawnPlan { z_bottom: z1.min(z2), z_top: z1.max(z2) })
            }
            Draw::Region => {
                let (p1, p2) = (xf.to_world(a), xf.to_world(b));
                ((p2[0] - p1[0]).abs() >= 0.1 && (p2[1] - p1[1]).abs() >= 0.1).then_some(Ev::Drawn { what, p1, p2 })
            }
            _ => {
                let b = if shift { g::snap_end(a, b) } else { b };
                let (p1, p2) = (xf.to_world(a), xf.to_world(b));
                ((p2[0] - p1[0]).hypot(p2[1] - p1[1]) >= 0.1).then_some(Ev::Drawn { what, p1, p2 })
            }
        }
    }

    fn navigate(&mut self, ui: &egui::Ui, resp: &egui::Response, rect: Rect) {
        for b in [PointerButton::Secondary, PointerButton::Middle] {
            if resp.dragged_by(b) {
                self.pan_by(resp.drag_delta());
            }
        }
        let Some(at) = resp.hover_pos().filter(|_| resp.hovered()) else { return };
        let events = ui.input(|i| i.events.clone());
        for e in events {
            match e {
                Event::Zoom(f) => self.zoom_by(rect, at, f.clamp(0.5, 1.5)),
                Event::MouseWheel { unit, delta, modifiers, source, phase } => {
                    if std::env::var_os("CLOUD2SECTION_DEBUG_INPUT").is_some() {
                        eprintln!("[input] wheel {unit:?} {delta:?} {source:?} {phase:?} {modifiers:?} trackpad={:?}", self.trackpad);
                    }
                    // The compositor knows what scrolled. Without it: a wheel
                    // turns in steps ("lines"), a trackpad scrolls in points.
                    // The device name says nothing useful.
                    if self.trackpad.unwrap_or(unit == MouseWheelUnit::Point) {
                        if modifiers.ctrl {
                            self.zoom_by(rect, at, 1.0 + (delta.y * 0.002).clamp(-0.5, 0.5));
                        } else {
                            self.pan_by(delta);
                        }
                    } else if delta.y != 0.0 {
                        // a high-resolution wheel reports points, 15 a notch
                        let notches = if unit == MouseWheelUnit::Point { delta.y / 15.0 } else { delta.y };
                        self.zoom_by(rect, at, 1.15f32.powf(notches));
                    }
                }
                _ => {}
            }
        }
    }

    pub fn ui(&mut self, ui: &mut egui::Ui, sc: &Scene) -> Vec<Ev> {
        let mut out = Vec::new();
        let (rect, resp) = ui.allocate_exact_size(ui.available_size(), Sense::click_and_drag());
        // A size change (the Parameters panel opening on select, a window
        // resize) keeps the drawing where it is on screen, anchored top left:
        // the canvas grows or shrinks at its right and bottom edges instead of
        // the view jumping under the mouse.
        let old = self.size;
        if !self.fit && old != Vec2::ZERO && old != rect.size() && self.zoom > 0.0 {
            let d = rect.size() - old;
            self.cam = [self.cam[0] + (d.x / (2.0 * self.zoom)) as f64, self.cam[1] + (d.y / (2.0 * self.zoom)) as f64];
        }
        self.size = rect.size();
        let painter = ui.painter_at(rect);
        let paper = if sc.dark { Color32::from_gray(30) } else { Color32::WHITE };
        painter.rect_filled(rect, 0.0, paper);
        let Some(xf) = self.xf else {
            let c = if sc.dark { Color32::GRAY } else { Color32::DARK_GRAY };
            let text = if sc.loading { "Reading the point cloud ..." } else { "Add a point cloud to see it here." };
            painter.text(rect.center(), Align2::CENTER_CENTER, text, FontId::proportional(18.0), c);
            return out;
        };
        if self.fit {
            let z = (rect.width() / xf.w as f32).min(rect.height() / xf.h as f32);
            if z.is_finite() && z > 0.0 {
                self.zoom = z;
                self.fit_zoom = Some(z);
                self.cam = [xf.w / 2.0, xf.h / 2.0];
                self.fit = false;
            }
        }
        self.navigate(ui, &resp, rect);

        let (pressed, down, released, shift, pos) = ui.input(|i| {
            (i.pointer.primary_pressed(), i.pointer.primary_down(), i.pointer.primary_released(), i.modifiers.shift, i.pointer.latest_pos())
        });
        if let Some(at) = pos {
            let mine = resp.is_pointer_button_down_on();
            if pressed && mine {
                self.press(sc, rect, at, shift, &mut out);
            }
            if down && !pressed {
                self.moving(sc, rect, at, shift, resp.drag_delta(), &mut out);
            }
            if released {
                if let (Some(what), Some(from)) = (self.draw, self.draw_from.take()) {
                    let to = self.scene(rect, at);
                    out.extend(self.finish_draw(what, from, to, shift));
                    self.draw = None;
                }
                self.drag = None;
                self.left_from = None;
                self.panning = false;
            }
            self.cursor(ui, sc, rect, at, &resp);
        }
        self.paint(ui.ctx(), &painter, rect, sc, &xf);
        if let (Some(what), Some(from), Some(at)) = (self.draw, self.draw_from, pos) {
            self.paint_drawing(&painter, rect, what, from, self.scene(rect, at), shift);
        }
        out
    }

    fn press(&mut self, sc: &Scene, rect: Rect, at: Pos2, shift: bool, out: &mut Vec<Ev>) {
        if self.draw.is_some() {
            self.draw_from = Some(self.scene(rect, at));
            return;
        }
        if let (Some(a), Some(xf)) = (self.align, self.xf) {
            let o = g::align_offset(a, ALIGN_R);
            let c = self.screen(rect, self.pivot(&xf));
            if (c + vec2(o[0] as f32, o[1] as f32) - at).length() <= 14.0 {
                self.drag = Some(Drag {
                    key: Key::Region(0, 0), part: Part::Align, grab: [0.0; 2], start_world: [0.0; 2], start: ([0.0; 2], [0.0; 2]),
                    rect: ([0.0; 2], 0.0, 0.0),
                });
                return;
            }
        }
        match self.hit(sc, rect, at) {
            Some((Key::Item(k, i), None)) => out.push(Ev::Reverse(k, i)),
            Some((key, part)) => {
                out.push(Ev::Select(key));
                self.begin_drag(sc, rect, at, key, part.unwrap_or(Part::Body));
            }
            None => {
                self.left_from = Some(at);
                self.panning = shift;
            }
        }
    }

    fn moving(&mut self, sc: &Scene, rect: Rect, at: Pos2, shift: bool, delta: Vec2, out: &mut Vec<Ev>) {
        if self.drag.as_ref().is_some_and(|d| d.part == Part::Align) {
            if let Some(xf) = self.xf {
                let d = at - self.screen(rect, self.pivot(&xf));
                let a = g::align_angle(d.x as f64, d.y as f64);
                self.align = Some(a);
                out.push(Ev::Align(a));
            }
        } else if self.drag.is_some() {
            if delta != Vec2::ZERO {
                out.extend(self.drag_event(sc, rect, at, shift));
            }
        } else if let Some(from) = self.left_from {
            if !self.panning && (at - from).length() >= PAN_START {
                self.panning = true;
            }
            if self.panning {
                self.pan_by(delta);
            }
        }
    }

    fn cursor(&mut self, ui: &egui::Ui, sc: &Scene, rect: Rect, at: Pos2, resp: &egui::Response) {
        let icon = if resp.dragged_by(PointerButton::Secondary) || resp.dragged_by(PointerButton::Middle) || self.panning {
            CursorIcon::Grabbing
        } else if !resp.hovered() {
            return;
        } else if self.draw.is_some() || self.align.is_some() {
            CursorIcon::Crosshair
        } else {
            match self.hit(sc, rect, at) {
                Some((_, None)) | Some((_, Some(Part::Rotate))) => CursorIcon::PointingHand,
                Some((_, Some(Part::Body))) => CursorIcon::Default,
                None => CursorIcon::Default,
                Some((_, Some(Part::Cut))) => CursorIcon::ResizeVertical,
                Some(_) => CursorIcon::AllScroll,
            }
        };
        ui.ctx().set_cursor_icon(icon);
    }

    // ── painting ────────────────────────────────────────────────────────

    fn paint(&mut self, ctx: &egui::Context, painter: &Painter, rect: Rect, sc: &Scene, xf: &Xf) {
        if let Some(id) = self.texture(ctx, sc.dark) {
            let pivot = self.pivot(xf);
            let (s, c) = self.rotation.to_radians().sin_cos();
            let mut mesh = Mesh::with_texture(id);
            for (p, uv) in [([0.0, 0.0], (0.0, 0.0)), ([xf.w, 0.0], (1.0, 0.0)), ([xf.w, xf.h], (1.0, 1.0)), ([0.0, xf.h], (0.0, 1.0))] {
                let d = [p[0] - pivot[0], p[1] - pivot[1]];
                // y points down, so this turns clockwise on screen
                let q = [pivot[0] + d[0] * c - d[1] * s, pivot[1] + d[0] * s + d[1] * c];
                mesh.vertices.push(egui::epaint::Vertex { pos: self.screen(rect, q), uv: pos2(uv.0, uv.1), color: Color32::WHITE });
            }
            mesh.indices = vec![0, 1, 2, 0, 2, 3];
            painter.add(Shape::mesh(mesh));
        }
        for key in self.keys(sc) {
            self.paint_item(painter, rect, sc, xf, key);
        }
        if self.view == View::Top {
            // while aligning, north turns with the preview
            self.paint_north(painter, rect, sc.dark, self.align.unwrap_or(sc.north_deg));
        }
        if let Some(a) = self.align {
            self.paint_align(painter, rect, xf, a);
        }
    }

    fn paint_item(&self, painter: &Painter, rect: Rect, sc: &Scene, xf: &Xf, key: Key) {
        let sel = sc.selected == Some(key);
        let (fill, fill_sel, line) = colours(key);
        let to = |p: P| self.screen(rect, xf.to_scene(p));
        let label = |pos: Pos2, name: &str| {
            let c = if sc.dark { Color32::from_gray(235) } else { Color32::from_gray(10) };
            painter.text(pos, Align2::LEFT_TOP, name, FontId::new(15.0, egui::FontFamily::Name("bold".into())), c);
        };
        let wide = if sel { 3.5 } else { 2.5 };
        match (self.view, key) {
            (View::Top, Key::Item(k, i)) => {
                let e = &sc.state.items(k)[i];
                let (f, b) = effective_slab(e, k);
                let n = g::normal(e.p1, e.p2);
                if k == Kind::Section {
                    let mut c: Vec<Pos2> = g::section_corners(e.p1, e.p2, f, b).map(to).to_vec();
                    painter.add(Shape::convex_polygon(c.clone(), if sel { fill_sel } else { fill }, Stroke::NONE));
                    c.push(c[0]);
                    painter.extend(Shape::dashed_line(&c, Stroke::new(1.8, line), 6.0, 4.0));
                }
                let colour = if k == Kind::Facade && sel { fill_sel } else { line };
                painter.line_segment([to(e.p1), to(e.p2)], Stroke::new(wide, colour));
                let hover = painter.ctx().input(|i| i.pointer.latest_pos()).is_some_and(|p| {
                    g::in_polygon([p.x as f64, p.y as f64], &self.triangle(sc, k, i, xf, rect).map(|q| [q.x as f64, q.y as f64]))
                });
                let tri = if hover { rgba(255, 220, 0, 255) } else { rgba(255, 165, 0, 210) };
                painter.add(Shape::convex_polygon(self.triangle(sc, k, i, xf, rect).to_vec(), tri, Stroke::new(1.5, rgba(180, 80, 0, 200))));
                let off = if k == Kind::Section { -(f * 0.3).max(0.2) } else { 0.5 };
                label(to(g::offset(e.p1, n, off)), &e.name);
            }
            (View::Top, Key::Region(p, r)) => {
                let reg = &sc.state.plans[p].regions[r];
                let c: Vec<Pos2> = g::rect_corners(reg.p1, reg.p2, reg.angle_deg).map(to).to_vec();
                let left = c.iter().map(|p| p.x).fold(f32::INFINITY, f32::min);
                let top = c.iter().map(|p| p.y).fold(f32::INFINITY, f32::min);
                painter.add(Shape::convex_polygon(c, if sel { fill_sel } else { fill }, Stroke::new(if sel { 2.5 } else { 1.8 }, line)));
                if sel {
                    let (a, b) = (g::rotate_stem(reg.p1, reg.p2, reg.angle_deg), g::rotate_handle(reg.p1, reg.p2, reg.angle_deg));
                    painter.extend(Shape::dashed_line(&[to(a), to(b)], Stroke::new(1.2, line), 4.0, 3.0));
                }
                label(pos2(left + 4.0, top - 20.0), &reg.name);
            }
            (View::Side, _) => {
                let Some(b) = self.band(sc, key, xf) else { return };
                let r = Rect::from_min_max(self.screen(rect, [b[0], b[1]]), self.screen(rect, [b[2], b[3]]));
                painter.rect_filled(r, 0.0, if sel { fill_sel } else { fill });
                let st = Stroke::new(if sel { 2.5 } else { 1.8 }, line);
                painter.hline(r.x_range(), r.top(), st);
                painter.hline(r.x_range(), r.bottom(), st);
                let name = match key {
                    Key::Region(p, i) => {
                        painter.vline(r.left(), r.y_range(), st);
                        painter.vline(r.right(), r.y_range(), st);
                        &sc.state.plans[p].regions[i].name
                    }
                    Key::Item(k, i) => &sc.state.items(k)[i].name,
                };
                // near the top, clear of the cut line, which starts halfway
                let y = if r.height() > 60.0 { r.top() + 8.0 } else { r.center().y - 8.0 };
                label(pos2(r.left().max(rect.left()) + 8.0, y), name);
                if sel {
                    self.paint_cut(painter, rect, sc, xf, key);
                }
            }
        }
        if sel {
            let border = Stroke::new(1.5, rgba(50, 50, 50, 220));
            for (part, p) in self.handles(sc, key, xf) {
                let c = self.screen(rect, p);
                let white = rgba(255, 255, 255, 230);
                if part == Part::Rotate {
                    painter.circle(c, HANDLE / 2.0, white, border);
                } else {
                    painter.rect(Rect::from_center_size(c, Vec2::splat(HANDLE)), 0.0, white, border, egui::StrokeKind::Middle);
                }
            }
        }
    }

    /// The cut line: ink colour like the cut marks it makes, with a grip
    /// at the right end and its height.
    fn paint_cut(&self, painter: &Painter, rect: Rect, sc: &Scene, xf: &Xf, key: Key) {
        let Some((x0, x1, y)) = self.cut_line(sc, key, xf) else { return };
        let (a, b) = (self.screen(rect, [x0, y]), self.screen(rect, [x1, y]));
        let (l, r) = (a.x.min(b.x).max(rect.left()), a.x.max(b.x).min(rect.right()));
        if l >= r {
            return;
        }
        let ink = if sc.dark { Color32::WHITE } else { Color32::BLACK };
        let hover = painter.ctx().input(|i| i.pointer.latest_pos()).is_some_and(|p| (p.y - a.y).abs() <= GRAB * 0.7 && p.x >= l && p.x <= r);
        let shadow = if sc.dark { rgba(0, 0, 0, 160) } else { rgba(255, 255, 255, 180) };
        painter.hline(l..=r, a.y, Stroke::new(if hover { 5.0 } else { 4.0 }, shadow));
        painter.hline(l..=r, a.y, Stroke::new(if hover { 2.5 } else { 1.8 }, ink));
        let grip = Rect::from_center_size(pos2(r - 22.0, a.y), vec2(26.0, 10.0));
        painter.rect(grip, 0.0, ink, Stroke::new(1.0, shadow), egui::StrokeKind::Middle);
        for dx in [-5.0, 0.0, 5.0] {
            painter.vline(grip.center().x + dx, grip.y_range().shrink(2.0), Stroke::new(1.0, shadow));
        }
        let z = xf.to_world([0.0, y])[1];
        let font = FontId::new(13.0, egui::FontFamily::Name("bold".into()));
        painter.text(pos2(r - 40.0, a.y - 3.0), Align2::RIGHT_BOTTOM, format!("cut {z:.2} m"), font, ink);
    }

    fn paint_drawing(&self, painter: &Painter, rect: Rect, what: Draw, a: P, b: P, shift: bool) {
        let (pa, pb) = (self.screen(rect, a), self.screen(rect, b));
        match what {
            Draw::Plan => {
                let r = Rect::from_x_y_ranges(rect.x_range(), pa.y.min(pb.y)..=pa.y.max(pb.y));
                painter.rect(r, 0.0, rgba(100, 255, 100, 40), Stroke::new(1.5, rgba(60, 200, 60, 200)), egui::StrokeKind::Middle);
            }
            Draw::Region => {
                let (fill, _, line) = colours(Key::Region(0, 0));
                painter.rect(Rect::from_two_pos(pa, pb), 0.0, fill, Stroke::new(1.8, line), egui::StrokeKind::Middle);
            }
            _ => {
                let end = if shift { g::snap_end(a, b) } else { b };
                let (_, _, line) = colours(Key::Item(if what == Draw::Section { Kind::Section } else { Kind::Facade }, 0));
                painter.line_segment([pa, self.screen(rect, end)], Stroke::new(2.5, line));
            }
        }
    }

    /// A fixed 1 m grid to judge the rotation against, and the handle.
    /// A north sign in the top right corner, fixed on screen: a circle, an
    /// arrow towards true north and an "N" at its tip.
    fn paint_north(&self, painter: &Painter, rect: Rect, dark: bool, north_deg: f64) {
        let ink = if dark { Color32::from_gray(235) } else { Color32::from_gray(10) };
        let c = pos2(rect.right() - NORTH_MARGIN - NORTH_R, rect.top() + NORTH_MARGIN + NORTH_R + 14.0);
        let o = g::align_offset(north_deg, 1.0);
        let up = vec2(o[0] as f32, o[1] as f32);
        let side = vec2(-up.y, up.x);
        painter.circle(c, NORTH_R, Color32::TRANSPARENT, Stroke::new(1.0, ink));
        let tip = c + up * NORTH_R;
        let tail = c - up * NORTH_R;
        painter.add(Shape::convex_polygon(vec![tip, c - up * (NORTH_R * 0.45) + side * (NORTH_R * 0.42), c - up * (NORTH_R * 0.45) - side * (NORTH_R * 0.42)], ink, Stroke::NONE));
        painter.line_segment([c, tail], Stroke::new(1.0, ink));
        painter.text(c + up * (NORTH_R + 9.0), Align2::CENTER_CENTER, "N", FontId::new(13.0, egui::FontFamily::Name("bold".into())), ink);
    }

    fn paint_align(&self, painter: &Painter, rect: Rect, xf: &Xf, angle: f64) {
        let (a, b) = (xf.to_world(self.scene(rect, rect.left_top())), xf.to_world(self.scene(rect, rect.right_bottom())));
        let grid = Stroke::new(1.0, rgba(0, 160, 255, 90));
        if (b[0] - a[0]).abs().max((a[1] - b[1]).abs()) < 1500.0 {
            let mut u = a[0].min(b[0]).floor();
            while u <= a[0].max(b[0]) {
                painter.vline(self.screen(rect, xf.to_scene([u, 0.0])).x, rect.y_range(), grid);
                u += 1.0;
            }
            let mut v = a[1].min(b[1]).floor();
            while v <= a[1].max(b[1]) {
                painter.hline(rect.x_range(), self.screen(rect, xf.to_scene([0.0, v])).y, grid);
                v += 1.0;
            }
        }
        let c = self.screen(rect, self.pivot(xf));
        let o = g::align_offset(angle, ALIGN_R);
        let h = c + vec2(o[0] as f32, o[1] as f32);
        let orange = rgba(255, 140, 0, 240);
        let st = Stroke::new(2.0, orange);
        painter.line_segment([c - vec2(9.0, 0.0), c + vec2(9.0, 0.0)], st);
        painter.line_segment([c - vec2(0.0, 9.0), c + vec2(0.0, 9.0)], st);
        painter.line_segment([c, h], st);
        painter.circle(h, 7.0, rgba(255, 255, 255, 230), Stroke::new(1.5, orange));
    }
}
