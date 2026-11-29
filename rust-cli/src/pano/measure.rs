//! Per-station range images (`_range/<name>.range.npy`,
//! uint16 millimetres, written by `e57_import::build_range_images`) and the
//! point-and-click lookup.
//!
//! `measure_pixel` must stay identical to `viewer.js`'s `measurePixelLocal`: 5x5 median of non-zero cells, column
//! index wraps (azimuth seam), row index does not (poles). Even-count medians
//! average the two middle values.

use std::collections::VecDeque;
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::Arc;

use serde::Serialize;

use crate::pano::panorama::Vec3;

/// Equirect u of azimuth 0 (`e57_import._U0`).
pub const U0: f64 = 0.75;
pub const RANGE_WIDTH: usize = 1024;
pub const RANGE_HEIGHT: usize = 512;
const WINDOW: usize = 5;

#[derive(Debug, Clone, PartialEq)]
pub struct RangeImage {
    pub width: usize,
    pub height: usize,
    /// Row-major, `height * width`, millimetres; 0 = no data.
    pub data: Vec<u16>,
}

impl RangeImage {
    /// Minimal `.npy` reader for exactly what `e57_import::npy_bytes` writes:
    /// little-endian `<u2`, C order, 2-D.
    pub fn from_npy(bytes: &[u8]) -> Result<Self, String> {
        if bytes.len() < 10 || &bytes[..6] != b"\x93NUMPY" {
            return Err("not a .npy file".into());
        }
        let (hlen, hstart) = match bytes[6] {
            1 => (u16::from_le_bytes([bytes[8], bytes[9]]) as usize, 10),
            2 | 3 => {
                if bytes.len() < 12 {
                    return Err("truncated .npy header".into());
                }
                (u32::from_le_bytes(bytes[8..12].try_into().unwrap()) as usize, 12)
            }
            v => return Err(format!("unsupported .npy version {v}")),
        };
        let header = bytes
            .get(hstart..hstart + hlen)
            .ok_or("truncated .npy header")?;
        let header = std::str::from_utf8(header).map_err(|_| "bad .npy header")?;
        let compact: String = header.chars().filter(|c| !c.is_whitespace()).collect();
        if !compact.contains("'descr':'<u2'") {
            return Err(format!("expected uint16 little-endian, header: {header}"));
        }
        if !compact.contains("'fortran_order':False") {
            return Err("fortran-order .npy not supported".into());
        }
        let shape = compact
            .split("'shape':(")
            .nth(1)
            .and_then(|s| s.split(')').next())
            .ok_or("no shape in .npy header")?;
        let dims: Vec<usize> = shape
            .split(',')
            .filter(|s| !s.is_empty())
            .map(|s| s.parse().map_err(|_| format!("bad shape {shape}")))
            .collect::<Result<_, _>>()?;
        let [height, width] = dims[..] else {
            return Err(format!("expected 2-D array, shape ({shape})"));
        };
        let body = &bytes[hstart + hlen..];
        if body.len() < width * height * 2 {
            return Err("truncated .npy data".into());
        }
        let data = body[..width * height * 2]
            .chunks_exact(2)
            .map(|c| u16::from_le_bytes([c[0], c[1]]))
            .collect();
        Ok(Self { width, height, data })
    }

    pub fn load(path: &Path) -> Result<Self, String> {
        let bytes = fs::read(path).map_err(|e| format!("{}: {e}", path.display()))?;
        Self::from_npy(&bytes)
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Serialize)]
pub struct Point {
    pub x: f64,
    pub y: f64,
    pub z: f64,
}

/// `(u, v)` in [0,1) equirect coords -> absolute point, or `None` if the 5x5
/// window around the pixel has no range data.
pub fn measure_pixel(img: &RangeImage, u: f64, v: f64, station: Vec3) -> Option<Point> {
    let (w, h) = (img.width, img.height);
    let col = (u.clamp(0.0, 0.999999) * w as f64) as isize;
    let row = (v.clamp(0.0, 0.999999) * h as f64) as isize;
    let half = (WINDOW / 2) as isize;
    let row_lo = (row - half).max(0) as usize;
    let row_hi = ((row + half + 1) as usize).min(h);
    let mut valid: Vec<u16> = Vec::with_capacity(WINDOW * WINDOW);
    for r in row_lo..row_hi {
        for dc in -half..=half {
            let c = (col + dc).rem_euclid(w as isize) as usize;
            let val = img.data[r * w + c];
            if val > 0 {
                valid.push(val);
            }
        }
    }
    if valid.is_empty() {
        return None;
    }
    valid.sort_unstable();
    let n = valid.len();
    let median = if n % 2 == 1 {
        valid[n / 2] as f64
    } else {
        (valid[n / 2 - 1] as f64 + valid[n / 2] as f64) / 2.0
    };
    let range_m = median / 1000.0;

    let az = (U0 - u) * 2.0 * std::f64::consts::PI;
    let el = (0.5 - v) * std::f64::consts::PI;
    let cos_el = el.cos();
    let dir = [cos_el * az.cos(), cos_el * az.sin(), el.sin()];
    Some(Point {
        x: station[0] + dir[0] * range_m,
        y: station[1] + dir[1] * range_m,
        z: station[2] + dir[2] * range_m,
    })
}

/// Lazily loads `<label>.range.npy` from a project's `_range` folder, keeping a
/// small LRU so switching stations doesn't re-read from disk every click.
pub struct RangeStore {
    dir: Option<PathBuf>,
    max_cached: usize,
    cache: VecDeque<(String, Arc<RangeImage>)>,
}

impl RangeStore {
    pub fn new(dir: Option<PathBuf>) -> Self {
        Self { dir, max_cached: 6, cache: VecDeque::new() }
    }

    pub fn get(&mut self, label: &str) -> Option<Arc<RangeImage>> {
        if let Some(i) = self.cache.iter().position(|(l, _)| l == label) {
            let entry = self.cache.remove(i).unwrap();
            let img = entry.1.clone();
            self.cache.push_back(entry);
            return Some(img);
        }
        let path = self.dir.as_ref()?.join(format!("{label}.range.npy"));
        let img = Arc::new(RangeImage::load(&path).ok()?);
        self.cache.push_back((label.to_string(), img.clone()));
        if self.cache.len() > self.max_cached {
            self.cache.pop_front();
        }
        Some(img)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn npy(h: usize, w: usize, data: &[u16]) -> Vec<u8> {
        let mut header = format!("{{'descr': '<u2', 'fortran_order': False, 'shape': ({h}, {w}), }}");
        while (10 + header.len() + 1) % 64 != 0 {
            header.push(' ');
        }
        header.push('\n');
        let mut out = b"\x93NUMPY\x01\x00".to_vec();
        out.extend((header.len() as u16).to_le_bytes());
        out.extend(header.as_bytes());
        for v in data {
            out.extend(v.to_le_bytes());
        }
        out
    }

    #[test]
    fn npy_roundtrip_and_median() {
        let (h, w) = (8, 16);
        let mut data = vec![0u16; h * w];
        // Window around (row 4, col 0) wraps to cols 14,15,0,1,2.
        data[4 * w + 15] = 1000;
        data[4 * w + 1] = 3000;
        let img = RangeImage::from_npy(&npy(h, w, &data)).unwrap();
        assert_eq!(img.data, data);
        // u at col 0, v at row 4 (middle -> el = 0 when v=0.5).
        let p = measure_pixel(&img, 0.0, 0.5, [1.0, 2.0, 3.0]).unwrap();
        // median of {1000, 3000} = 2000 mm; az = 0.75*2pi -> dir (0,-1,0)
        assert!((p.x - 1.0).abs() < 1e-9 && (p.y - 0.0).abs() < 1e-9 && (p.z - 3.0).abs() < 1e-9);
        assert!(measure_pixel(&img, 0.5, 0.0, [0.0; 3]).is_none());
    }
}
