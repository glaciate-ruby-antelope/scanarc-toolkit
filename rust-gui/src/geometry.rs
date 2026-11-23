//! Screen/world mapping and rectangle maths for the canvases.

pub type P = [f64; 2];

/// World metres (u right, v up) <-> scene pixels of the preview image (y down).
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Xf {
    pub u_min: f64,
    pub v_min: f64,
    pub px_u: f64,
    pub px_v: f64,
    pub w: f64,
    pub h: f64,
}

impl Xf {
    pub fn new(b: [f64; 4], w: usize, h: usize) -> Self {
        let (ru, rv) = ((b[1] - b[0]).max(1e-9), (b[3] - b[2]).max(1e-9));
        Xf { u_min: b[0], v_min: b[2], px_u: w as f64 / ru, px_v: h as f64 / rv, w: w as f64, h: h as f64 }
    }
    pub fn to_scene(&self, p: P) -> P {
        [(p[0] - self.u_min) * self.px_u, self.h - (p[1] - self.v_min) * self.px_v]
    }
    pub fn to_world(&self, s: P) -> P {
        [self.u_min + s[0] / self.px_u, self.v_min + (self.h - s[1]) / self.px_v]
    }
}

/// Normal of the line p1 -> p2 = (uy, -ux). It must equal the side the renderer
/// calls +w (the camera side); do not flip it.
pub fn normal(p1: P, p2: P) -> P {
    let (dx, dy) = (p2[0] - p1[0], p2[1] - p1[1]);
    let l = dx.hypot(dy).max(1e-9);
    [dy / l, -dx / l]
}

pub fn mid(a: P, b: P) -> P {
    [(a[0] + b[0]) / 2.0, (a[1] + b[1]) / 2.0]
}

pub fn offset(p: P, n: P, d: f64) -> P {
    [p[0] + n[0] * d, p[1] + n[1] * d]
}

/// Section rectangle: front p1, front p2, back p2, back p1. Front = cut
/// direction = -n.
pub fn section_corners(p1: P, p2: P, front: f64, back: f64) -> [P; 4] {
    let n = normal(p1, p2);
    [offset(p1, n, -front), offset(p2, n, -front), offset(p2, n, back), offset(p1, n, back)]
}

fn axes(angle_deg: f64) -> (P, P) {
    let (s, c) = angle_deg.to_radians().sin_cos();
    ([c, s], [-s, c])
}

/// Centre and half extents of the rectangle whose opposite corners are p1, p2.
pub fn rect_center(p1: P, p2: P, angle: f64) -> (P, f64, f64) {
    let (e1, e2) = axes(angle);
    let d = [p2[0] - p1[0], p2[1] - p1[1]];
    (mid(p1, p2), (d[0] * e1[0] + d[1] * e1[1]).abs() / 2.0, (d[0] * e2[0] + d[1] * e2[1]).abs() / 2.0)
}

pub fn rect_corners(p1: P, p2: P, angle: f64) -> [P; 4] {
    let (c, hw, hh) = rect_center(p1, p2, angle);
    let (e1, e2) = axes(angle);
    let k = |a: f64, b: f64| [c[0] + a * hw * e1[0] + b * hh * e2[0], c[1] + a * hw * e1[1] + b * hh * e2[1]];
    [k(-1.0, -1.0), k(1.0, -1.0), k(1.0, 1.0), k(-1.0, 1.0)]
}

/// World X range of the rotated rectangle.
pub fn rect_x_range(p1: P, p2: P, angle: f64) -> (f64, f64) {
    let c = rect_corners(p1, p2, angle);
    (c.iter().map(|p| p[0]).fold(f64::INFINITY, f64::min), c.iter().map(|p| p[0]).fold(f64::NEG_INFINITY, f64::max))
}

/// Opposite corners for a new angle, keeping centre and size. Keeping p1/p2
/// and only changing the angle would shear the rectangle instead.
pub fn rect_for_angle(c: P, hw: f64, hh: f64, angle: f64) -> (P, P) {
    let (e1, e2) = axes(angle);
    let k = |s: f64| [c[0] + s * (hw * e1[0] + hh * e2[0]), c[1] + s * (hw * e1[1] + hh * e2[1])];
    (k(-1.0), k(1.0))
}

pub fn rotate_handle(p1: P, p2: P, angle: f64) -> P {
    let (c, _, hh) = rect_center(p1, p2, angle);
    offset(c, axes(angle).1, hh.max(0.2) * 1.25)
}

/// Middle of the rectangle's top edge (where the rotate handle's stem starts).
pub fn rotate_stem(p1: P, p2: P, angle: f64) -> P {
    let (c, _, hh) = rect_center(p1, p2, angle);
    offset(c, axes(angle).1, hh)
}

/// The rectangle's angle when its rotate handle is at `m` (world).
pub fn angle_from_handle(c: P, m: P) -> f64 {
    (m[1] - c[1]).atan2(m[0] - c[0]).to_degrees() - 90.0
}

/// Shift while dragging an end point: keep the line's direction.
pub fn lock_to_line(mouse: P, anchor: P, moving: P) -> P {
    let (dx, dy) = (moving[0] - anchor[0], moving[1] - anchor[1]);
    let l = dx.hypot(dy);
    if l < 1e-9 {
        return mouse;
    }
    let (ux, uy) = (dx / l, dy / l);
    let t = (mouse[0] - anchor[0]) * ux + (mouse[1] - anchor[1]) * uy;
    [anchor[0] + ux * t, anchor[1] + uy * t]
}

/// Shift while drawing: horizontal or vertical, whichever is longer.
pub fn snap_end(start: P, end: P) -> P {
    if (end[0] - start[0]).abs() >= (end[1] - start[1]).abs() { [end[0], start[1]] } else { [start[0], end[1]] }
}

/// Align handle: screen offset (y down) <-> angle. 0° points up; dragging
/// clockwise increases the angle, so the preview turns with the handle.
pub fn align_angle(dx: f64, dy: f64) -> f64 {
    dx.atan2(-dy).to_degrees()
}

pub fn align_offset(angle: f64, r: f64) -> P {
    let a = angle.to_radians();
    [r * a.sin(), -r * a.cos()]
}

pub fn dist_to_segment(p: P, a: P, b: P) -> f64 {
    let (dx, dy) = (b[0] - a[0], b[1] - a[1]);
    let l2 = dx * dx + dy * dy;
    let t = if l2 < 1e-12 { 0.0 } else { (((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / l2).clamp(0.0, 1.0) };
    (p[0] - a[0] - t * dx).hypot(p[1] - a[1] - t * dy)
}

pub fn in_polygon(p: P, poly: &[P]) -> bool {
    let mut inside = false;
    let mut j = poly.len() - 1;
    for i in 0..poly.len() {
        let (a, b) = (poly[i], poly[j]);
        if (a[1] > p[1]) != (b[1] > p[1]) && p[0] < (b[0] - a[0]) * (p[1] - a[1]) / (b[1] - a[1]) + a[0] {
            inside = !inside;
        }
        j = i;
    }
    inside
}

#[cfg(test)]
mod tests {
    use super::*;

    fn close(a: P, b: P) {
        assert!((a[0] - b[0]).abs() < 1e-9 && (a[1] - b[1]).abs() < 1e-9, "{a:?} {b:?}");
    }

    #[test]
    fn world_scene_round_trip_and_y_flip() {
        let x = Xf::new([-10.0, 10.0, 0.0, 5.0], 2000, 500);
        close(x.to_scene([-10.0, 5.0]), [0.0, 0.0]);
        close(x.to_scene([10.0, 0.0]), [2000.0, 500.0]);
        close(x.to_world(x.to_scene([1.25, 3.5])), [1.25, 3.5]);
    }

    #[test]
    fn normal_matches_the_renderer() {
        let (p1, p2) = ([1.0, 2.0], [4.0, 6.0]);
        let (_, _, _, n) = c2s::run::vertical_plane(p1, p2).unwrap();
        close(normal(p1, p2), [n[0], n[1]]);
    }

    #[test]
    fn section_front_is_the_cut_direction() {
        let c = section_corners([0.0, 0.0], [10.0, 0.0], 2.0, 0.5);
        close(c[0], [0.0, 2.0]); // n = (0,-1), front = -n
        close(c[3], [0.0, -0.5]);
    }

    #[test]
    fn rotating_a_rectangle_keeps_its_size() {
        let (p1, p2) = ([0.0, 0.0], [2.0, 2.0]);
        let (c, hw, hh) = rect_center(p1, p2, 0.0);
        for a in [10.0, 45.0, 90.0, -33.0, 200.0] {
            let (q1, q2) = rect_for_angle(c, hw, hh, a);
            let (c2, hw2, hh2) = rect_center(q1, q2, a);
            close(c2, c);
            close([hw2, hh2], [hw, hh]);
        }
    }

    #[test]
    fn rotate_handle_angle_is_in_world_space() {
        let c = [5.0, 5.0];
        for (m, want) in [([5.0, 9.0], 0.0), ([1.0, 5.0], 90.0), ([9.0, 5.0], -90.0)] {
            assert!((angle_from_handle(c, m) - want).abs() < 1e-9);
        }
        let (p1, p2) = rect_for_angle(c, 2.0, 1.0, 30.0);
        assert!((angle_from_handle(c, rotate_handle(p1, p2, 30.0)) - 30.0).abs() < 1e-9);
    }

    #[test]
    fn align_handle_is_clockwise_and_invertible() {
        assert!(align_angle(1.0, 0.0) > 0.0);
        for a in [-170.0, -30.0, 0.0, 12.5, 179.0] {
            let o = align_offset(a, 280.0);
            assert!((align_angle(o[0], o[1]) - a).abs() < 1e-9);
        }
    }
}
