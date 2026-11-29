//! The desktop Panorama View's geometry, without any GUI: camera, where a
//! world direction lands in a panorama's image(s), markers, measuring.
//!
//! Everything is in the scan's own frame (Z up). The camera looks along
//! `yaw` (0 = +Y, north; growing toward +X, east) and `pitch` (up), always
//! level, so stepping between stations keeps the real-world view direction.
//!
//! These mappings replace three.js's chain in `resources/web/viewer.js`
//! (worldToThree, the mirrored sphere, flipY, the flipped tile texture, the
//! yaw calibration). The test `matches_viewer_js` rebuilds that chain step by
//! step and checks both give the same pixel, so the web export and the
//! desktop show the same thing. Do not change one without the other.

use crate::pano::e57_import::quat_to_r;
use crate::pano::measure::U0;
use crate::pano::panorama::{Panorama, Quat, TileRef, Vec3};

/// Equirect (jpg/txt) yaw calibration, locked in viewer.js (`calib.yawDeg`,
/// with `inverse = true`, `azSign = 1`).
pub const EQUIRECT_YAW_DEG: f64 = 90.0;
/// Zoom limits (vertical field of view, degrees), as in viewer.js.
pub const FOV_MIN: f64 = 25.0;
pub const FOV_MAX: f64 = 100.0;
pub const FOV_DEFAULT: f64 = 75.0;
/// Markers: angular size from viewer.js's sprites (radius at display distance 80).
const MARKER_DISPLAY_DIST: f64 = 80.0;
const MARKER_REF_DIST: f64 = 4.0;
const MARKER_BASE_RADIUS: f64 = 2.6;
const MARKER_MIN_RADIUS: f64 = 0.8;
const MARKER_MAX_RADIUS: f64 = 6.0;

fn dot(a: Vec3, b: Vec3) -> f64 {
    a[0] * b[0] + a[1] * b[1] + a[2] * b[2]
}

fn norm(a: Vec3) -> Vec3 {
    let l = dot(a, a).sqrt();
    if l > 0.0 { [a[0] / l, a[1] / l, a[2] / l] } else { a }
}

/// `R^T v`: world -> local for a local -> world rotation `r`.
fn apply_t(r: &[[f64; 3]; 3], v: Vec3) -> Vec3 {
    [
        r[0][0] * v[0] + r[1][0] * v[1] + r[2][0] * v[2],
        r[0][1] * v[0] + r[1][1] * v[1] + r[2][1] * v[2],
        r[0][2] * v[0] + r[1][2] * v[1] + r[2][2] * v[2],
    ]
}

#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Camera {
    pub yaw: f64,
    pub pitch: f64,
    /// Vertical field of view, degrees.
    pub fov: f64,
}

impl Default for Camera {
    fn default() -> Self {
        Camera { yaw: 0.0, pitch: 0.0, fov: FOV_DEFAULT }
    }
}

impl Camera {
    pub fn forward(&self) -> Vec3 {
        let cp = self.pitch.cos();
        [self.yaw.sin() * cp, self.yaw.cos() * cp, self.pitch.sin()]
    }
    pub fn right(&self) -> Vec3 {
        [self.yaw.cos(), -self.yaw.sin(), 0.0]
    }
    pub fn up(&self) -> Vec3 {
        let (sy, cy, sp, cp) = (self.yaw.sin(), self.yaw.cos(), self.pitch.sin(), self.pitch.cos());
        [-sy * sp, -cy * sp, cp]
    }
    /// tan(fov / 2).
    pub fn tan_half(&self) -> f64 {
        (self.fov.to_radians() / 2.0).tan()
    }
    /// Pixels per unit of tangent for a view `h` pixels high.
    pub fn focal(&self, h: f64) -> f64 {
        h / 2.0 / self.tan_half()
    }

    /// The world direction through screen point (x, y) of a w x h view.
    pub fn ray(&self, x: f64, y: f64, w: f64, h: f64) -> Vec3 {
        let f = self.focal(h);
        let (a, b) = ((x - w / 2.0) / f, (h / 2.0 - y) / f);
        let (fw, r, u) = (self.forward(), self.right(), self.up());
        norm([fw[0] + a * r[0] + b * u[0], fw[1] + a * r[1] + b * u[1], fw[2] + a * r[2] + b * u[2]])
    }

    /// Screen point of a world direction, or None when it is behind the camera.
    pub fn project(&self, d: Vec3, w: f64, h: f64) -> Option<(f64, f64)> {
        let z = dot(d, self.forward());
        if z <= 1e-6 {
            return None;
        }
        let f = self.focal(h);
        Some((w / 2.0 + f * dot(d, self.right()) / z, h / 2.0 - f * dot(d, self.up()) / z))
    }

    /// Drag by (dx, dy) screen pixels: grab the world, drag down looks up.
    pub fn drag(&mut self, dx: f64, dy: f64) {
        let speed = 0.0025 * (self.fov / 75.0);
        self.yaw -= dx * speed;
        self.pitch += dy * speed;
        self.clamp();
    }

    pub fn clamp(&mut self) {
        let lim = std::f64::consts::FRAC_PI_2 - 0.01;
        self.pitch = self.pitch.clamp(-lim, lim);
        self.fov = self.fov.clamp(FOV_MIN, FOV_MAX);
        self.yaw = self.yaw.rem_euclid(std::f64::consts::TAU);
    }

    /// Look straight at a world direction.
    pub fn look_at(&mut self, d: Vec3) {
        let d = norm(d);
        self.yaw = d[0].atan2(d[1]);
        self.pitch = d[2].clamp(-1.0, 1.0).asin();
        self.clamp();
    }
}

/// World -> image-local rotation of an equirect panorama, as a 3x3 matrix
/// (rows): `local = conj(q) d`, then the locked viewer.js calibration.
/// Texture coordinates of `d` are then `equirect_tex(m * d)`.
pub fn equirect_matrix(q: Quat) -> [[f64; 3]; 3] {
    let r = quat_to_r(q);
    // rows of R^T
    [[r[0][0], r[1][0], r[2][0]], [r[0][1], r[1][1], r[2][1]], [r[0][2], r[1][2], r[2][2]]]
}

/// (column, row) fractions in [0, 1) of an image-local direction in an
/// equirect panorama: the same convention as `e57_import::equirect_uv`.
pub fn equirect_tex(local: Vec3) -> (f64, f64) {
    let l = norm(local);
    // with the locked 90 deg yaw calibration this is exactly the range
    // images' convention (U0); the test checks it against viewer.js
    let az = l[1].atan2(l[0]);
    let c = (U0 - az / std::f64::consts::TAU).rem_euclid(1.0);
    let r = l[2].clamp(-1.0, 1.0).acos() / std::f64::consts::PI;
    (c, r)
}

/// Texture coordinates of a world direction on one cube tile:
/// (s, t, depth), s/t in [0,1] inside the tile, depth = how frontal (> 0).
pub fn tile_tex(t: &TileRef, d: Vec3) -> (f64, f64, f64) {
    let l = apply_t(&quat_to_r(t.rotation), d);
    if l[2] <= 0.0 {
        return (-1.0, -1.0, l[2]);
    }
    let (fx, fy) = (t.focal_length / t.pixel_width, t.focal_length / t.pixel_height);
    let col = t.principal_point_x + 0.5 - l[0] / l[2] * fx;
    let row = t.principal_point_y + 0.5 - l[1] / l[2] * fy;
    (col / t.image_width as f64, row / t.image_height as f64, l[2])
}

/// Which tile shows world direction `d` (the most frontal one) and where.
pub fn tile_pixel(tiles: &[TileRef], d: Vec3) -> Option<(usize, f64, f64)> {
    let d = norm(d);
    tiles
        .iter()
        .enumerate()
        .map(|(i, t)| (i, tile_tex(t, d)))
        .filter(|(_, (s, t, z))| *z > 0.0 && (0.0..=1.0).contains(s) && (0.0..=1.0).contains(t))
        .max_by(|a, b| a.1 .2.total_cmp(&b.1 .2))
        .map(|(i, (s, t, _))| (i, s, t))
}

/// Range-image (u, v) of a world direction (`e57_import::equirect_uv`).
pub fn world_uv(d: Vec3) -> (f64, f64) {
    let d = norm(d);
    let az = d[1].atan2(d[0]);
    let el = d[2].clamp(-1.0, 1.0).asin();
    ((U0 - az / std::f64::consts::TAU).rem_euclid(1.0), 0.5 - el / std::f64::consts::PI)
}

/// A marker's angular radius (radians) for a station `dist` metres away:
/// nearer = larger, as viewer.js's sprites.
pub fn marker_angle(dist: f64) -> f64 {
    let r = (MARKER_BASE_RADIUS * MARKER_REF_DIST / dist).clamp(MARKER_MIN_RADIUS, MARKER_MAX_RADIUS);
    (r / MARKER_DISPLAY_DIST).atan()
}

/// What one direction in the current panorama shows, for the renderer.
pub enum Source<'a> {
    Equirect([[f64; 3]; 3]),
    Tiles(&'a [TileRef]),
}

pub fn source_of(p: &Panorama) -> Option<Source<'_>> {
    match (&p.tiles, &p.image) {
        (Some(t), _) => Some(Source::Tiles(t)),
        (None, Some(_)) => Some(Source::Equirect(equirect_matrix(p.quat.unwrap_or([1.0, 0.0, 0.0, 0.0])))),
        _ => None,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    // --- viewer.js / three.js, step by step ------------------------------
    // three's frame is Y up: worldToThree(x, y, z) = (x, z, -y).
    fn world_to_three(v: Vec3) -> Vec3 {
        [v[0], v[2], -v[1]]
    }
    // THREE.Vector3.applyQuaternion with q = (x, y, z, w)
    fn apply_q(v: Vec3, q: [f64; 4]) -> Vec3 {
        let [qx, qy, qz, qw] = q;
        let (ix, iy, iz, iw) = (
            qw * v[0] + qy * v[2] - qz * v[1],
            qw * v[1] + qz * v[0] - qx * v[2],
            qw * v[2] + qx * v[1] - qy * v[0],
            -qx * v[0] - qy * v[1] - qz * v[2],
        );
        [
            ix * qw + iw * -qx + iy * -qz - iz * -qy,
            iy * qw + iw * -qy + iz * -qx - ix * -qz,
            iz * qw + iw * -qz + ix * -qy - iy * -qx,
        ]
    }
    fn cross(a: Vec3, b: Vec3) -> Vec3 {
        [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]
    }

    /// viewer.js equirect path: the marker transform puts world offset `rel`
    /// at scene direction `t`; the photo shown there comes from the mirrored
    /// sphere (`geo.scale(-1,1,1)`) through flipY. Returns (column, row).
    fn js_equirect(q: Quat, rel: Vec3) -> (f64, f64) {
        let [w, x, y, z] = q;
        let local = apply_q(rel, [-x, -y, -z, w]); // toLocalFrame, calib.inverse
        let t = world_to_three([local[0], local[1], local[2]]); // azSign = 1
        let half = EQUIRECT_YAW_DEG.to_radians() / 2.0;
        let t = norm(apply_q(t, [0.0, half.sin(), 0.0, half.cos()]));
        // SphereGeometry vertex for (u, v): (-cos(u 2pi) sin(v pi), cos(v pi),
        // sin(u 2pi) sin(v pi)), uv = (u, 1 - v); scale(-1,1,1) negates x.
        let theta = t[1].clamp(-1.0, 1.0).acos();
        let phi = t[2].atan2(t[0]).rem_euclid(std::f64::consts::TAU);
        let (u, uv_y) = (phi / std::f64::consts::TAU, 1.0 - theta / std::f64::consts::PI);
        (u, 1.0 - uv_y) // flipY: image row = 1 - uv.y
    }

    /// viewer.js native path: tile plane with basis worldToThree(R axes) at
    /// distance d, PlaneGeometry uv, texture repeat.x = -1 / offset.x = 1, flipY.
    fn js_tile(t: &TileRef, rel: Vec3) -> Option<(f64, f64)> {
        let [w, x, y, z] = t.rotation;
        let wq = [x, y, z, w];
        let ax = world_to_three(apply_q([1.0, 0.0, 0.0], wq));
        let ay = world_to_three(apply_q([0.0, 1.0, 0.0], wq));
        let az = world_to_three(apply_q([0.0, 0.0, 1.0], wq));
        let d = 200.0;
        let half_w = t.image_width as f64 / 2.0 * t.pixel_width / t.focal_length * d;
        let half_h = t.image_height as f64 / 2.0 * t.pixel_height / t.focal_length * d;
        let ray = norm(world_to_three(rel));
        let along = dot(ray, az);
        if along <= 0.0 {
            return None;
        }
        let k = d / along;
        let hit = [ray[0] * k - az[0] * d, ray[1] * k - az[1] * d, ray[2] * k - az[2] * d];
        let (px, py) = (dot(hit, ax), dot(hit, ay));
        let (u, v) = (px / half_w / 2.0 + 0.5, py / half_h / 2.0 + 0.5);
        if !(0.0..=1.0).contains(&u) || !(0.0..=1.0).contains(&v) {
            return None;
        }
        Some((1.0 - u, 1.0 - v))
    }

    fn rng(seed: &mut u64) -> f64 {
        *seed ^= *seed << 13;
        *seed ^= *seed >> 7;
        *seed ^= *seed << 17;
        (*seed >> 11) as f64 / (1u64 << 53) as f64
    }
    fn rand_dir(s: &mut u64) -> Vec3 {
        loop {
            let v = [rng(s) * 2.0 - 1.0, rng(s) * 2.0 - 1.0, rng(s) * 2.0 - 1.0];
            if dot(v, v) > 0.01 && dot(v, v) < 1.0 {
                return norm(v);
            }
        }
    }
    fn rand_quat(s: &mut u64) -> Quat {
        let v = [rng(s) - 0.5, rng(s) - 0.5, rng(s) - 0.5, rng(s) - 0.5];
        let l = (v.iter().map(|x| x * x).sum::<f64>()).sqrt();
        [v[0] / l, v[1] / l, v[2] / l, v[3] / l]
    }
    fn wrap_diff(a: f64, b: f64) -> f64 {
        let d = (a - b).rem_euclid(1.0);
        d.min(1.0 - d)
    }

    #[test]
    fn matches_viewer_js() {
        let mut s = 0x9e3779b97f4a7c15u64;
        for _ in 0..5000 {
            let (q, d) = (rand_quat(&mut s), rand_dir(&mut s));
            let (jc, jr) = js_equirect(q, d);
            let (c, r) = equirect_tex(mat_mul(&equirect_matrix(q), d));
            if jr > 0.001 && jr < 0.999 {
                assert!(wrap_diff(c, jc) < 1e-9, "column {c} vs {jc}");
            }
            assert!((r - jr).abs() < 1e-9, "row {r} vs {jr}");
        }
        for _ in 0..5000 {
            let q = rand_quat(&mut s);
            let t = TileRef {
                path: "x".into(), rotation: q, focal_length: 0.006141, pixel_width: 6e-6, pixel_height: 6e-6,
                principal_point_x: 1023.5, principal_point_y: 1023.5, image_width: 2048, image_height: 2048,
            };
            let d = rand_dir(&mut s);
            let (a, b, z) = tile_tex(&t, d);
            match js_tile(&t, d) {
                Some((ja, jb)) => {
                    assert!(z > 0.0);
                    assert!((a - ja).abs() < 1e-9 && (b - jb).abs() < 1e-9, "{a},{b} vs {ja},{jb}");
                }
                None => assert!(z <= 0.0 || !(0.0..=1.0).contains(&a) || !(0.0..=1.0).contains(&b)),
            }
        }
    }

    fn mat_mul(m: &[[f64; 3]; 3], v: Vec3) -> Vec3 {
        [dot(m[0], v), dot(m[1], v), dot(m[2], v)]
    }

    #[test]
    fn identity_equirect_is_world_uv() {
        // A straightened (identity) panorama and its range image agree.
        let mut s = 7u64;
        for _ in 0..1000 {
            let d = rand_dir(&mut s);
            let (c, r) = equirect_tex(mat_mul(&equirect_matrix([1.0, 0.0, 0.0, 0.0]), d));
            let (u, v) = world_uv(d);
            assert!(wrap_diff(c, u) < 1e-9 && (r - v).abs() < 1e-9);
        }
    }

    #[test]
    fn camera_ray_and_project_agree() {
        let cam = Camera { yaw: 0.7, pitch: -0.3, fov: 60.0 };
        for (x, y) in [(10.0, 20.0), (400.0, 300.0), (799.0, 1.0)] {
            let d = cam.ray(x, y, 800.0, 600.0);
            let (px, py) = cam.project(d, 800.0, 600.0).unwrap();
            assert!((px - x).abs() < 1e-6 && (py - y).abs() < 1e-6);
        }
        // yaw 0 looks north (+Y), east is to the right, up is +Z
        let c = Camera::default();
        assert_eq!(c.forward(), [0.0, 1.0, 0.0]);
        assert_eq!(c.right(), [1.0, 0.0, 0.0]);
        assert!(cross(c.right(), c.forward())[2] > 0.99);
        let mut l = Camera::default();
        l.look_at([1.0, 0.0, 1.0]);
        assert!((l.yaw - std::f64::consts::FRAC_PI_2).abs() < 1e-12 && (l.pitch - std::f64::consts::FRAC_PI_4).abs() < 1e-12);
    }
}
