//! A Cyclone `.e57` -> a PanoViewer project folder
//! (`<stem> (converted)/`) of native tile manifests plus range images.
//!
//! **Do not re-derive any rotation convention here.** Every constant below has
//! a documented history of wrong attempts (CLAUDE.md "E57 import"). Check any change
//! by converting a real file and diffing against a known-good `(converted)`
//! folder (the `e57compare` example), never by reasoning about what "should"
//! be right. If a change is *meant* to alter the output, bump
//! `project::IMPORTER_VERSION` so old caches re-convert.
//!
//! Two phases (the app opens the project after phase 1):
//! 1. [`import_tiles`]: copy each station's 6 tile images byte-for-byte and
//!    write `<label>.cubemap.json` with corrected poses. Fast; the project
//!    is navigable as soon as this returns. A NavVis file (one spherical
//!    panorama per station, tilted) instead gets each panorama resampled
//!    into a level, world-aligned `<label>.jpg` + `<label>.txt`
//!    ([`straighten_equirect`]).
//! 2. [`import_range`]: stream the point cloud once, splat every point into
//!    every station within 30 m (min range wins per pixel), write
//!    `_range/<label>.range.npy`, then the completion fingerprint.

use std::collections::HashMap;
use std::fs::{self, File};
use std::io::{BufReader, Write};
use std::path::Path;
use std::time::UNIX_EPOCH;

use e57::{CartesianCoordinate, E57Reader, ImageFormat, Projection};
use rayon::prelude::*;
use serde_json::json;

use crate::pano::measure::{RANGE_HEIGHT, RANGE_WIDTH, U0};
use crate::pano::panorama::{natural_cmp, Quat, Vec3};
use crate::pano::project::IMPORTER_VERSION;

pub type Mat3 = [[f64; 3]; 3];

/// Called with `(done, total, label)`.
pub type Progress<'a> = &'a (dyn Fn(usize, usize, &str) + Sync);
pub type Cancel<'a> = &'a (dyn Fn() -> bool + Sync);

/// Unit quaternion `(w, x, y, z)` -> local->world matrix.
pub fn quat_to_r(q: Quat) -> Mat3 {
    let [w, x, y, z] = q;
    let n = w * w + x * x + y * y + z * z;
    let s = if n > 0.0 { 2.0 / n } else { 0.0 };
    let (wx, wy, wz) = (s * w * x, s * w * y, s * w * z);
    let (xx, xy, xz) = (s * x * x, s * x * y, s * x * z);
    let (yy, yz, zz) = (s * y * y, s * y * z, s * z * z);
    [
        [1.0 - (yy + zz), xy - wz, xz + wy],
        [xy + wz, 1.0 - (xx + zz), yz - wx],
        [xz - wy, yz + wx, 1.0 - (xx + yy)],
    ]
}

/// Rotation matrix -> quaternion (Shepperd). Only valid for a proper rotation (det = +1).
pub fn r_to_quat(m: &Mat3) -> Quat {
    let tr = m[0][0] + m[1][1] + m[2][2];
    if tr > 0.0 {
        let s = 0.5 / (tr + 1.0).sqrt();
        [0.25 / s, (m[2][1] - m[1][2]) * s, (m[0][2] - m[2][0]) * s, (m[1][0] - m[0][1]) * s]
    } else if m[0][0] > m[1][1] && m[0][0] > m[2][2] {
        let s = 2.0 * (1.0 + m[0][0] - m[1][1] - m[2][2]).sqrt();
        [(m[2][1] - m[1][2]) / s, 0.25 * s, (m[0][1] + m[1][0]) / s, (m[0][2] + m[2][0]) / s]
    } else if m[1][1] > m[2][2] {
        let s = 2.0 * (1.0 + m[1][1] - m[0][0] - m[2][2]).sqrt();
        [(m[0][2] - m[2][0]) / s, (m[0][1] + m[1][0]) / s, 0.25 * s, (m[1][2] + m[2][1]) / s]
    } else {
        let s = 2.0 * (1.0 + m[2][2] - m[0][0] - m[1][1]).sqrt();
        [(m[1][0] - m[0][1]) / s, (m[0][2] + m[2][0]) / s, (m[1][2] + m[2][1]) / s, 0.25 * s]
    }
}

/// Global yaw correction `diag(-1, -1, 1)` on every tile, then for the two vertical tiles (`|R[2][2]| > 0.9`) negate columns 1
/// and 2 together (a pair, so det stays +1). See CLAUDE.md "E57 import".
pub fn correct_tile_rotation(r: &Mat3) -> Mat3 {
    let mut m = [
        [-r[0][0], -r[0][1], -r[0][2]],
        [-r[1][0], -r[1][1], -r[1][2]],
        r[2],
    ];
    if m[2][2].abs() > 0.9 {
        for row in &mut m {
            row[1] = -row[1];
            row[2] = -row[2];
        }
    }
    m
}

pub struct Tile {
    pub r: Mat3,
    pub t: Vec3,
    pub focal_length: f64,
    pub width: u32,
    pub height: u32,
    pub ppx: f64,
    pub ppy: f64,
    pub pixel_width: f64,
    pub pixel_height: f64,
    pub bytes: Vec<u8>,
    /// ".jpg" or ".png", matching `bytes`.
    pub ext: &'static str,
}

pub struct Station {
    pub name: String,
    pub position: Vec3,
    pub tiles: Vec<Tile>,
}

const FACE_NAMES: [&str; 6] = ["right", "left", "front", "back", "top", "bottom"];

/// Cyclone FIELD 360 names tiles by cube face (6 consecutive
/// entries per station); Cyclone BLK360 gives every tile of a station one name.
fn station_groups(names: &[String]) -> Result<Vec<(String, Vec<usize>)>, String> {
    let n = names.len();
    let is_face = |s: &String| FACE_NAMES.contains(&s.to_lowercase().as_str());
    if n > 0 && n % 6 == 0 && names.iter().all(is_face) {
        return (0..n)
            .step_by(6)
            .map(|start| {
                let block = &names[start..start + 6];
                let mut faces: Vec<String> = block.iter().map(|s| s.to_lowercase()).collect();
                faces.sort();
                faces.dedup();
                if faces.len() != 6 {
                    return Err(format!(
                        "images2D {start}-{} is not one station's six faces: {block:?}",
                        start + 5
                    ));
                }
                Ok((format!("Station {:03}", start / 6 + 1), (start..start + 6).collect()))
            })
            .collect();
    }
    let mut order: Vec<String> = Vec::new();
    let mut by_name: HashMap<&str, Vec<usize>> = HashMap::new();
    for (i, name) in names.iter().enumerate() {
        by_name
            .entry(name.as_str())
            .or_insert_with(|| {
                order.push(name.clone());
                Vec::new()
            })
            .push(i);
    }
    Ok(order.into_iter().map(|n| {
        let idx = by_name.remove(n.as_str()).unwrap();
        (n, idx)
    }).collect())
}

fn open(path: &Path) -> Result<E57Reader<BufReader<File>>, String> {
    E57Reader::from_file(path).map_err(|e| format!("{}: {e}", path.display()))
}

/// Group `images2D` into stations, reading each tile's blob.
pub fn read_stations(path: &Path) -> Result<Vec<Station>, String> {
    let mut e57 = open(path)?;
    let images = e57.images();
    let names: Vec<String> = images.iter().map(|im| im.name.clone().unwrap_or_default()).collect();
    let mut stations = Vec::new();
    for (name, indices) in station_groups(&names)? {
        let mut tiles = Vec::with_capacity(indices.len());
        for &i in &indices {
            let im = &images[i];
            let Some(Projection::Pinhole(ph)) = &im.projection else {
                return Err(format!("images2D[{i}] is not a pinhole image"));
            };
            let pose = im.transform.clone().unwrap_or_default();
            let q = pose.rotation;
            let tr = pose.translation;
            let mut bytes = Vec::with_capacity(ph.blob.data.length as usize);
            e57.blob(&ph.blob.data, &mut bytes).map_err(|e| format!("images2D[{i}] blob: {e}"))?;
            let p = &ph.properties;
            tiles.push(Tile {
                r: quat_to_r([q.w, q.x, q.y, q.z]),
                t: [tr.x, tr.y, tr.z],
                focal_length: p.focal_length,
                width: p.width,
                height: p.height,
                ppx: p.principal_x,
                ppy: p.principal_y,
                pixel_width: p.pixel_width,
                pixel_height: p.pixel_height,
                bytes,
                ext: match ph.blob.format {
                    ImageFormat::Jpeg => ".jpg",
                    ImageFormat::Png => ".png",
                },
            });
        }
        if tiles.len() == 6
            && !tiles.iter().all(|t| (0..3).all(|k| (t.t[k] - tiles[0].t[k]).abs() <= 0.5))
        {
            return Err(format!("{name}: its six tiles do not share one position"));
        }
        // Average all tiles' centres: each camera sits on a small lever arm
        // around the scanner axis (CLAUDE.md "E57 import").
        let mut pos = [0.0; 3];
        for t in &tiles {
            for k in 0..3 {
                pos[k] += t.t[k];
            }
        }
        let n = tiles.len().max(1) as f64;
        stations.push(Station { name, position: pos.map(|c| c / n), tiles });
    }
    Ok(stations)
}

/// Write one station's `.cubemap.json` and copy its tile images.
pub fn write_tile_manifest(station: &Station, dest: &Path, label: &str) -> Result<(), String> {
    let tiles_dir = dest.join("_tiles");
    fs::create_dir_all(&tiles_dir).map_err(|e| format!("{}: {e}", tiles_dir.display()))?;
    let mut tiles = Vec::new();
    for (i, tile) in station.tiles.iter().enumerate() {
        let filename = format!("{label}_{i}{}", tile.ext);
        let p = tiles_dir.join(&filename);
        fs::write(&p, &tile.bytes).map_err(|e| format!("{}: {e}", p.display()))?;
        let r = correct_tile_rotation(&tile.r);
        tiles.push(json!({
            "file": format!("_tiles/{filename}"),
            "rotation": r_to_quat(&r),
            "focalLength": tile.focal_length,
            "pixelWidth": tile.pixel_width,
            "pixelHeight": tile.pixel_height,
            "principalPointX": tile.ppx,
            "principalPointY": tile.ppy,
            "imageWidth": tile.width,
            "imageHeight": tile.height,
        }));
    }
    let manifest = json!({ "position": station.position, "tiles": tiles });
    let p = dest.join(format!("{label}.cubemap.json"));
    fs::write(&p, manifest.to_string()).map_err(|e| format!("{}: {e}", p.display()))
}

/// What phase 2 needs from phase 1.
#[derive(Clone, Debug)]
pub struct TileImport {
    pub positions: Vec<Vec3>,
    pub labels: Vec<String>,
}

/// Phase 1. Returns `None` if cancelled.
pub fn import_tiles(
    source: &Path,
    dest: &Path,
    progress: Progress,
    cancel: Cancel,
) -> Result<Option<TileImport>, String> {
    fs::create_dir_all(dest).map_err(|e| format!("{}: {e}", dest.display()))?;
    {
        let images = open(source)?.images();
        if !images.is_empty()
            && images.iter().all(|im| matches!(im.projection, Some(Projection::Spherical(_))))
        {
            return import_spherical(source, dest, progress, cancel);
        }
    }
    let stations = read_stations(source)?;
    let n = stations.len();
    let width = n.max(1).to_string().len();
    let labels: Vec<String> = (0..n).map(|i| format!("Station {:0width$}", i + 1)).collect();
    for (i, (station, label)) in stations.iter().zip(&labels).enumerate() {
        if cancel() {
            return Ok(None);
        }
        progress(i, n, &format!("Exporting {label}"));
        write_tile_manifest(station, dest, label)?;
    }
    progress(n, n, "Done");
    Ok(Some(TileImport { positions: stations.iter().map(|s| s.position).collect(), labels }))
}

/// Spherical (equirect) `images2D` source pixel of a camera-local direction:
/// `u = 0.5 - az / 2pi`, `v = 0.5 - el / pi`, az from local +X toward +Y, el
/// toward local +Z, with the image pose `R` local->world. Verified on a real
/// NavVis CLX file by projecting the coloured point cloud into 8 stations'
/// panoramas: every station correlates best at exactly this mapping (0 deg
/// azimuth / elevation offset); the inverse pose and all other 47 signed axis
/// permutations score far lower. See CLAUDE.md "NavVis".
#[inline]
fn spherical_src_uv(local: Vec3) -> (f64, f64) {
    let az = local[1].atan2(local[0]);
    let el = local[2].clamp(-1.0, 1.0).asin();
    ((0.5 - az / std::f64::consts::TAU).rem_euclid(1.0), 0.5 - el / std::f64::consts::PI)
}

/// Resample a tilted spherical panorama (RGB, `sw x sh`, pose `r`
/// local->world) into a level equirect in the `equirect_uv` world convention
/// (`U0`), the one `viewer.js` shows correctly for an identity pose. Bilinear,
/// column wraps (azimuth seam), row clamps (poles).
pub fn straighten_equirect(src: &[u8], sw: usize, sh: usize, r: &Mat3, ow: usize, oh: usize) -> Vec<u8> {
    let mut out = vec![0u8; ow * oh * 3];
    out.par_chunks_mut(ow * 3).enumerate().for_each(|(row, line)| {
        let el = (0.5 - (row as f64 + 0.5) / oh as f64) * std::f64::consts::PI;
        let (se, ce) = el.sin_cos();
        for col in 0..ow {
            let u = (col as f64 + 0.5) / ow as f64;
            let az = (U0 - u) * std::f64::consts::TAU;
            let (sa, ca) = az.sin_cos();
            let d = [ce * ca, ce * sa, se];
            // local = R^T * d
            let l = [0, 1, 2].map(|k| r[0][k] * d[0] + r[1][k] * d[1] + r[2][k] * d[2]);
            let (su, sv) = spherical_src_uv(l);
            let x = su * sw as f64 - 0.5;
            let y = (sv * sh as f64 - 0.5).clamp(0.0, (sh - 1) as f64);
            let (x0, y0) = (x.floor(), y.floor());
            let (fx, fy) = (x - x0, y - y0);
            let c0 = (x0 as i64).rem_euclid(sw as i64) as usize;
            let c1 = (c0 + 1) % sw;
            let r0 = y0 as usize;
            let r1 = (r0 + 1).min(sh - 1);
            for ch in 0..3 {
                let p = |rr: usize, cc: usize| src[(rr * sw + cc) * 3 + ch] as f64;
                let top = p(r0, c0) * (1.0 - fx) + p(r0, c1) * fx;
                let bot = p(r1, c0) * (1.0 - fx) + p(r1, c1) * fx;
                line[col * 3 + ch] = (top * (1.0 - fy) + bot * fy).round().clamp(0.0, 255.0) as u8;
            }
        }
    });
    out
}

pub fn decode_jpeg_rgb(bytes: &[u8]) -> Result<(Vec<u8>, usize, usize), String> {
    use zune_core::{bytestream::ZCursor, colorspace::ColorSpace, options::DecoderOptions};
    let opts = DecoderOptions::default()
        .jpeg_set_out_colorspace(ColorSpace::RGB)
        .set_max_width(1 << 16)
        .set_max_height(1 << 16);
    let mut d = zune_jpeg::JpegDecoder::new_with_options(ZCursor::new(bytes), opts);
    let px = d.decode().map_err(|e| format!("{e:?}"))?;
    let info = d.info().ok_or("no image info")?;
    Ok((px, info.width as usize, info.height as usize))
}

/// RGB pixels of a JPEG or PNG file's bytes (cube tiles may be either).
pub fn decode_image_rgb(bytes: &[u8]) -> Result<(Vec<u8>, usize, usize), String> {
    if !bytes.starts_with(b"\x89PNG") {
        return decode_jpeg_rgb(bytes);
    }
    let mut dec = png::Decoder::new(std::io::Cursor::new(bytes));
    dec.set_transformations(png::Transformations::EXPAND | png::Transformations::STRIP_16);
    let mut r = dec.read_info().map_err(|e| e.to_string())?;
    let mut buf = vec![0; r.output_buffer_size().unwrap_or(0)];
    let info = r.next_frame(&mut buf).map_err(|e| e.to_string())?;
    let (w, h) = (info.width as usize, info.height as usize);
    let rgb = match info.color_type.samples() {
        3 => buf[..w * h * 3].to_vec(),
        4 => buf[..w * h * 4].chunks_exact(4).flat_map(|p| [p[0], p[1], p[2]]).collect(),
        2 => buf[..w * h * 2].chunks_exact(2).flat_map(|p| [p[0], p[0], p[0]]).collect(),
        _ => buf[..w * h].iter().flat_map(|&g| [g, g, g]).collect(),
    };
    Ok((rgb, w, h))
}

/// Write RGBA pixels as a PNG (the window's self-test screenshots).
pub fn write_rgba_png(path: &Path, w: usize, h: usize, rgba: &[u8]) -> Result<(), String> {
    let f = fs::File::create(path).map_err(|e| format!("{}: {e}", path.display()))?;
    let mut e = png::Encoder::new(std::io::BufWriter::new(f), w as u32, h as u32);
    e.set_color(png::ColorType::Rgba);
    e.write_header().and_then(|mut wr| wr.write_image_data(rgba)).map_err(|e| e.to_string())
}

pub fn encode_jpeg_rgb(px: &[u8], w: usize, h: usize) -> Result<Vec<u8>, String> {
    let mut out = Vec::new();
    jpeg_encoder::Encoder::new(&mut out, 92)
        .encode(px, w as u16, h as u16, jpeg_encoder::ColorType::Rgb)
        .map_err(|e| e.to_string())?;
    Ok(out)
}

/// Phase 1 for a file whose `images2D` are spherical panoramas (NavVis):
/// one station per image, sorted by image name, each straightened into a
/// level `<label>.jpg` with an identity-orientation `<label>.txt` pose.
fn import_spherical(
    source: &Path,
    dest: &Path,
    progress: Progress,
    cancel: Cancel,
) -> Result<Option<TileImport>, String> {
    let mut e57 = open(source)?;
    let mut images = e57.images();
    images.sort_by(|a, b| {
        natural_cmp(a.name.as_deref().unwrap_or(""), b.name.as_deref().unwrap_or(""))
    });
    let n = images.len();
    let width = n.max(1).to_string().len();
    let labels: Vec<String> = (0..n).map(|i| format!("Station {:0width$}", i + 1)).collect();
    let mut positions = Vec::with_capacity(n);
    // A few stations at a time: each holds two ~100 MB RGB buffers, and the
    // per-pixel remap inside is already parallel.
    const BATCH: usize = 4;
    let mut done = 0;
    for batch in images.chunks(BATCH) {
        if cancel() {
            return Ok(None);
        }
        progress(done, n, &format!("Straightening {}", labels[done]));
        let mut jobs = Vec::with_capacity(batch.len());
        for im in batch {
            let what = im.name.clone().unwrap_or_default();
            let Some(Projection::Spherical(sp)) = &im.projection else { unreachable!() };
            if !matches!(sp.blob.format, ImageFormat::Jpeg) {
                return Err(format!("{what}: only JPEG spherical images are supported"));
            }
            let mut bytes = Vec::with_capacity(sp.blob.data.length as usize);
            e57.blob(&sp.blob.data, &mut bytes).map_err(|e| format!("{what} blob: {e}"))?;
            let pose = im.transform.clone().unwrap_or_default();
            let q = pose.rotation;
            let t = pose.translation;
            positions.push([t.x, t.y, t.z]);
            jobs.push((what, bytes, quat_to_r([q.w, q.x, q.y, q.z]), [t.x, t.y, t.z]));
        }
        let start = done;
        jobs.into_par_iter().enumerate().try_for_each(|(k, (what, bytes, r, pos))| {
            let label = &labels[start + k];
            let (px, w, h) = decode_jpeg_rgb(&bytes).map_err(|e| format!("{what}: {e}"))?;
            let level = straighten_equirect(&px, w, h, &r, w, h);
            drop(px);
            let jpg = encode_jpeg_rgb(&level, w, h).map_err(|e| format!("{what}: {e}"))?;
            let p = dest.join(format!("{label}.jpg"));
            fs::write(&p, jpg).map_err(|e| format!("{}: {e}", p.display()))?;
            let p = dest.join(format!("{label}.txt"));
            let txt = format!(
                "Ldr Image:\nposition = [{}, {}, {}];\norientation = [1, 0, 0, 0];\n",
                pos[0], pos[1], pos[2]
            );
            fs::write(&p, txt).map_err(|e| format!("{}: {e}", p.display()))
        })?;
        done += batch.len();
    }
    progress(n, n, "Done");
    Ok(Some(TileImport { positions, labels }))
}

const RANGE_MAX_DIST_M: f64 = 30.0;
/// Near-field mount artefact, not real geometry (CLAUDE.md "Points closer than...").
const RANGE_MIN_DIST_M: f64 = 0.3;
const SENTINEL: u16 = u16::MAX;
const CHUNK_PTS: usize = 1 << 20;

/// `(u, v, dist)` of one world-frame offset. Keep the operation order: it makes
/// the output bit-identical to existing caches.
#[inline]
fn equirect_uv(rel: Vec3) -> (f64, f64, f64) {
    let dist = (rel[0] * rel[0] + rel[1] * rel[1] + rel[2] * rel[2]).sqrt();
    let az = rel[1].atan2(rel[0]);
    let el = (rel[2] / dist.max(1e-9)).clamp(-1.0, 1.0).asin();
    let u = (U0 - az / (2.0 * std::f64::consts::PI)).rem_euclid(1.0);
    let v = 0.5 - el / std::f64::consts::PI;
    (u, v, dist)
}

/// Splat one chunk of world-frame points into one station's buffer.
fn splat(buf: &mut [u16], station: Vec3, pts: &[Vec3]) {
    let (r2_max, r2_min) = (RANGE_MAX_DIST_M * RANGE_MAX_DIST_M, RANGE_MIN_DIST_M * RANGE_MIN_DIST_M);
    for p in pts {
        let rel = [p[0] - station[0], p[1] - station[1], p[2] - station[2]];
        let d2 = rel[0] * rel[0] + rel[1] * rel[1] + rel[2] * rel[2];
        if !(d2 <= r2_max && d2 >= r2_min) {
            continue;
        }
        let (u, v, dist) = equirect_uv(rel);
        let col = ((u * RANGE_WIDTH as f64) as i64).clamp(0, RANGE_WIDTH as i64 - 1) as usize;
        let row = ((v * RANGE_HEIGHT as f64) as i64).clamp(0, RANGE_HEIGHT as i64 - 1) as usize;
        let mm = (dist * 1000.0).clamp(0.0, 65534.0) as u16;
        let cell = &mut buf[row * RANGE_WIDTH + col];
        if mm < *cell {
            *cell = mm;
        }
    }
}

/// Edge of the cubes a chunk's points are binned into, so a station can skip
/// whole cells beyond the max range instead of testing every point.
const CELL_M: f64 = 8.0;

/// A chunk's points sorted by cell, with each non-empty cell's bounds.
struct BinnedChunk {
    pts: Vec<Vec3>,
    /// (lo, hi, start, end) into `pts`.
    cells: Vec<(Vec3, Vec3, usize, usize)>,
}

fn bin_chunk(pts: Vec<Vec3>) -> BinnedChunk {
    let mut lo = [f64::INFINITY; 3];
    for p in &pts {
        for k in 0..3 {
            lo[k] = lo[k].min(p[k]);
        }
    }
    let key = |p: &Vec3| -> [i64; 3] { [0, 1, 2].map(|k| ((p[k] - lo[k]) / CELL_M) as i64) };
    let mut keyed: Vec<([i64; 3], Vec3)> = pts.into_iter().map(|p| (key(&p), p)).collect();
    keyed.par_sort_unstable_by_key(|(k, _)| *k);
    let mut cells = Vec::new();
    let mut i = 0;
    while i < keyed.len() {
        let k = keyed[i].0;
        let mut j = i;
        let (mut clo, mut chi) = ([f64::INFINITY; 3], [f64::NEG_INFINITY; 3]);
        while j < keyed.len() && keyed[j].0 == k {
            for d in 0..3 {
                clo[d] = clo[d].min(keyed[j].1[d]);
                chi[d] = chi[d].max(keyed[j].1[d]);
            }
            j += 1;
        }
        cells.push((clo, chi, i, j));
        i = j;
    }
    BinnedChunk { pts: keyed.into_iter().map(|(_, p)| p).collect(), cells }
}

/// Squared distance from `s` to the box `[lo, hi]` (0 inside).
fn box_dist2(s: Vec3, lo: Vec3, hi: Vec3) -> f64 {
    (0..3)
        .map(|k| {
            let d = (lo[k] - s[k]).max(0.0).max(s[k] - hi[k]);
            d * d
        })
        .sum()
}

/// Splat a chunk into every station, in parallel over stations (each worker
/// owns its station's buffer, so no locking). Cells farther than the max
/// range from a station are skipped without touching their points; the
/// per-point test in `splat` still decides exactly as before, so the
/// output is unchanged.
fn splat_chunk(buffers: &mut [Vec<u16>], positions: &[Vec3], chunk: &BinnedChunk) {
    // Small slack so float error in the box test can never drop a point
    // that the exact per-point test would keep.
    let reach2 = RANGE_MAX_DIST_M * RANGE_MAX_DIST_M * 1.0001;
    buffers.par_iter_mut().zip(positions.par_iter()).for_each(|(buf, &s)| {
        for &(lo, hi, a, b) in &chunk.cells {
            if box_dist2(s, lo, hi) <= reach2 {
                splat(buf, s, &chunk.pts[a..b]);
            }
        }
    });
}

/// `.npy` format 1.0 (C-order `(h, w)` uint16): the on-disk format of `_range/`.
pub fn npy_bytes(height: usize, width: usize, data: &[u16]) -> Vec<u8> {
    let mut header =
        format!("{{'descr': '<u2', 'fortran_order': False, 'shape': ({height}, {width}), }}");
    let total = 10 + header.len() + 1;
    header.push_str(&" ".repeat((64 - total % 64) % 64));
    header.push('\n');
    let mut out = Vec::with_capacity(10 + header.len() + data.len() * 2);
    out.extend_from_slice(b"\x93NUMPY\x01\x00");
    out.extend_from_slice(&(header.len() as u16).to_le_bytes());
    out.extend_from_slice(header.as_bytes());
    for v in data {
        out.extend_from_slice(&v.to_le_bytes());
    }
    out
}

/// One streaming pass over every scan in the file
/// (pose applied: raw coordinates are scan-local). Returns `false` if
/// cancelled, in which case nothing is written.
pub fn build_range_images(
    source: &Path,
    dest_range_dir: &Path,
    positions: &[Vec3],
    labels: &[String],
    progress: Progress,
    cancel: Cancel,
) -> Result<bool, String> {
    let mut e57 = open(source)?;
    let clouds = e57.pointclouds();
    let total: u64 = clouds.iter().map(|pc| pc.records).sum();
    let mut buffers = vec![vec![SENTINEL; RANGE_WIDTH * RANGE_HEIGHT]; positions.len()];
    // Reading is single-threaded in the e57 crate, so a reader thread feeds
    // binned chunks through a small queue while this thread splats the
    // previous one. Dropping the receiver (cancel) stops the reader.
    let (tx, rx) = std::sync::mpsc::sync_channel::<(BinnedChunk, u64)>(2);
    let finished = std::thread::scope(|scope| -> Result<bool, String> {
        let reader = scope.spawn(move || -> Result<(), String> {
            let mut seen: u64 = 0;
            for pc in &clouds {
                let mut reader = e57.pointcloud_simple(pc).map_err(|e| e.to_string())?;
                reader.apply_pose(true);
                reader.spherical_to_cartesian(true);
                reader.intensity_to_color(false);
                let mut chunk: Vec<Vec3> = Vec::with_capacity(CHUNK_PTS);
                for p in reader {
                    let p = p.map_err(|e| e.to_string())?;
                    seen += 1;
                    if let CartesianCoordinate::Valid { x, y, z } = p.cartesian {
                        chunk.push([x, y, z]);
                    }
                    if chunk.len() == CHUNK_PTS {
                        let full = std::mem::replace(&mut chunk, Vec::with_capacity(CHUNK_PTS));
                        if tx.send((bin_chunk(full), seen)).is_err() {
                            return Ok(()); // cancelled
                        }
                    }
                }
                if !chunk.is_empty() && tx.send((bin_chunk(chunk), seen)).is_err() {
                    return Ok(());
                }
            }
            Ok(())
        });
        let mut cancelled = false;
        while let Ok((chunk, seen)) = rx.recv() {
            if cancel() {
                cancelled = true;
                break;
            }
            splat_chunk(&mut buffers, positions, &chunk);
            progress(seen.min(total) as usize, total.max(1) as usize, "Scanning point cloud");
        }
        // Unblocks a reader waiting in send(), which then sees the error and stops.
        drop(rx);
        reader.join().map_err(|_| "point reader panicked")??;
        Ok(!cancelled)
    })?;
    if !finished {
        return Ok(false);
    }
    fs::create_dir_all(dest_range_dir).map_err(|e| format!("{}: {e}", dest_range_dir.display()))?;
    for (buf, label) in buffers.iter_mut().zip(labels) {
        for c in buf.iter_mut() {
            if *c == SENTINEL {
                *c = 0;
            }
        }
        let p = dest_range_dir.join(format!("{label}.range.npy"));
        let mut f = File::create(&p).map_err(|e| format!("{}: {e}", p.display()))?;
        f.write_all(&npy_bytes(RANGE_HEIGHT, RANGE_WIDTH, buf))
            .map_err(|e| format!("{}: {e}", p.display()))?;
    }
    Ok(true)
}

/// Phase 2: range images, then the completion
/// fingerprint `cache_is_fresh` checks -- only once both phases are done.
pub fn import_range(
    source: &Path,
    dest: &Path,
    tiles: &TileImport,
    progress: Progress,
    cancel: Cancel,
) -> Result<bool, String> {
    if !build_range_images(source, &dest.join("_range"), &tiles.positions, &tiles.labels, progress, cancel)? {
        return Ok(false);
    }
    let meta = fs::metadata(source).map_err(|e| e.to_string())?;
    let d = meta.modified().map_err(|e| e.to_string())?.duration_since(UNIX_EPOCH).unwrap_or_default();
    // Same formula as `project::mtime_seconds`, which checks this value.
    let mtime = d.as_secs() as f64 + d.subsec_nanos() as f64 * 1e-9;
    let fp = json!({
        "source": source.to_string_lossy(),
        "size": meta.len(),
        "mtime": mtime,
        "importer_version": IMPORTER_VERSION,
    });
    let p = dest.join("e57_source.json");
    fs::write(&p, serde_json::to_string_pretty(&fp).unwrap()).map_err(|e| format!("{}: {e}", p.display()))?;
    Ok(true)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn det(m: &Mat3) -> f64 {
        m[0][0] * (m[1][1] * m[2][2] - m[1][2] * m[2][1])
            - m[0][1] * (m[1][0] * m[2][2] - m[1][2] * m[2][0])
            + m[0][2] * (m[1][0] * m[2][1] - m[1][1] * m[2][0])
    }

    /// The check CLAUDE.md says to trust: every corrected rotation stays proper
    /// and round-trips through a unit quaternion.
    #[test]
    fn corrected_rotations_are_proper() {
        let mut seed = 12345u64;
        let mut rnd = || {
            seed = seed.wrapping_mul(6364136223846793005).wrapping_add(1442695040888963407);
            (seed >> 11) as f64 / (1u64 << 53) as f64 * 2.0 - 1.0
        };
        for i in 0..4000 {
            let mut q = [rnd(), rnd(), rnd(), rnd()];
            if i % 4 == 0 {
                // vertical-like, looking up: mostly a yaw (R[2][2] ~ +1)
                q = [rnd(), 0.05 * rnd(), 0.05 * rnd(), rnd()];
            } else if i % 4 == 1 {
                // vertical-like, looking down: ~180° about a horizontal axis (R[2][2] ~ -1)
                q = [0.05 * rnd(), rnd(), rnd(), 0.05 * rnd()];
            }
            let n = q.iter().map(|c| c * c).sum::<f64>().sqrt();
            let q = q.map(|c| c / n);
            let r = correct_tile_rotation(&quat_to_r(q));
            assert!((det(&r) - 1.0).abs() < 1e-9);
            let back = r_to_quat(&r);
            let norm2: f64 = back.iter().map(|c| c * c).sum();
            assert!((norm2 - 1.0).abs() < 1e-9, "{norm2}");
            let r2 = quat_to_r(back);
            for a in 0..3 {
                for b in 0..3 {
                    assert!((r[a][b] - r2[a][b]).abs() < 1e-9);
                }
            }
        }
    }

    /// With the pose a +90 deg yaw, the straightened image is the source
    /// itself (`U0 = 0.75` vs the source's 0.5), pixel for pixel.
    #[test]
    fn straighten_yaw90_is_identity() {
        let (w, h) = (64, 32);
        let src: Vec<u8> = (0..w * h * 3).map(|i| (i * 7 % 251) as u8).collect();
        let r = quat_to_r([0.5f64.sqrt(), 0.0, 0.0, 0.5f64.sqrt()]);
        assert_eq!(straighten_equirect(&src, w, h, &r, w, h), src);
    }

    /// A world direction lands where the tilted source shows it.
    #[test]
    fn straighten_follows_pose() {
        let (w, h) = (360, 180);
        let q = [0.6337292343642976, 0.19320015006586716, 0.1643372660396568, -0.7307901357552514];
        let r = quat_to_r(q);
        // a bright dot at one world direction in the source
        let d = [0.3f64, -0.8, 0.52];
        let n = (d[0] * d[0] + d[1] * d[1] + d[2] * d[2]).sqrt();
        let d = d.map(|c| c / n);
        let l = [0, 1, 2].map(|k| r[0][k] * d[0] + r[1][k] * d[1] + r[2][k] * d[2]);
        let (su, sv) = spherical_src_uv(l);
        let mut src = vec![0u8; w * h * 3];
        let (sc, sr) = ((su * w as f64) as usize, (sv * h as f64) as usize);
        for dr in 0..2 { for dc in 0..2 { for ch in 0..3 {
            src[((sr + dr).min(h - 1) * w + (sc + dc) % w) * 3 + ch] = 255;
        }}}
        let out = straighten_equirect(&src, w, h, &r, w, h);
        let (u, v, _) = equirect_uv(d);
        let (oc, or) = ((u * w as f64) as usize, (v * h as f64) as usize);
        let mut best = 0;
        for dr in 0..3 { for dc in 0..3 {
            let rr = (or + dr).saturating_sub(1).min(h - 1);
            let cc = (oc + w + dc - 1) % w;
            best = best.max(out[(rr * w + cc) * 3]);
        }}
        assert!(best > 100, "{best}");
    }

    #[test]
    fn npy_header_is_valid() {
        let b = npy_bytes(512, 1024, &[0; 4]);
        assert_eq!(&b[..10], b"\x93NUMPY\x01\x00v\x00");
        let hlen = u16::from_le_bytes([b[8], b[9]]) as usize;
        assert_eq!((10 + hlen) % 64, 0);
    }

    #[test]
    fn groups() {
        let n = |v: &[&str]| v.iter().map(|s| s.to_string()).collect::<Vec<_>>();
        let g = station_groups(&n(&["a", "a", "b", "a"])).unwrap();
        assert_eq!(g, vec![("a".into(), vec![0, 1, 3]), ("b".into(), vec![2])]);
        let faces = n(&["right", "left", "front", "back", "top", "bottom", "Right", "left", "front", "back", "top", "bottom"]);
        let g = station_groups(&faces).unwrap();
        assert_eq!(g[1], ("Station 002".into(), (6..12).collect()));
    }
}
