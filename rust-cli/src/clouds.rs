//! Point-cloud readers (port of cli.py's `_load_las` / `_load_e57`).
//!
//! Output contract, same as Python: `xyz` float64 (N, 3) row-major, `rgb`
//! uint8 (N, 3) or None when the file has no colour / it is all near-zero
//! (`max < 5`: a scanner without a camera). Proven bit-identical by
//! `tests/test_rust_cli_clouds.py` (tag `last-python`) via `c2s dump-cloud` hashes.

use std::path::Path;

pub struct Cloud {
    pub xyz: Vec<f64>,
    pub rgb: Option<Vec<u8>>,
}

/// `cli._load_las`: laspy's `X * scale + offset` (float64) and
/// `uint8(float32(c16) / 256)` (= `c16 >> 8`) colour.
pub fn load_las(path: &Path) -> Result<Cloud, String> {
    use las::Reader;
    let mut reader = Reader::from_path(path).map_err(|e| e.to_string())?;
    let has_color = reader.header().point_format().has_color;
    let n = reader.header().number_of_points() as usize;
    let mut xyz = Vec::with_capacity(n * 3);
    let mut rgb: Vec<u8> = if has_color { Vec::with_capacity(n * 3) } else { Vec::new() };
    loop {
        let chunk = reader.read_points(1 << 20).map_err(|e| e.to_string())?;
        if chunk.is_empty() {
            break;
        }
        for p in chunk.points() {
            let p = p.map_err(|e| e.to_string())?;
            xyz.extend_from_slice(&[p.x, p.y, p.z]);
            if has_color {
                let c = p.color.unwrap_or_default();
                rgb.extend_from_slice(&[(c.red >> 8) as u8, (c.green >> 8) as u8, (c.blue >> 8) as u8]);
            }
        }
    }
    let rgb = if has_color && rgb.iter().copied().max().unwrap_or(0) >= 5 { Some(rgb) } else { None };
    Ok(Cloud { xyz, rgb })
}

/// Records per read, `cli._E57_READ_CHUNK_PTS`. Not just a memory knob: the
/// "colour stored as 0-1" test (`cr.max() <= 1.0`) runs once per chunk of
/// this many records, so the chunk boundaries must match Python's.
pub const E57_READ_CHUNK_PTS: usize = 8_000_000;

/// One scan's pose exactly as pye57 reads it: the `pose/rotation` and
/// `pose/translation` children's values **in XML document order** (pye57
/// does `[e.value() for e in node]`, not a by-name lookup).
struct Pose {
    q: Vec<f64>,
    t: Vec<f64>,
}

fn xml_poses(xml: &str) -> Result<Vec<Option<Pose>>, String> {
    let doc = roxmltree::Document::parse(xml).map_err(|e| e.to_string())?;
    let root = doc.root_element();
    let data3d = root.children().find(|n| n.has_tag_name("data3D")).ok_or("no data3D")?;
    // An empty element (`<x type="Float"/>`, written by NavVis) is 0, as in
    // the E57 standard and libE57Format/pye57.
    let vals = |n: roxmltree::Node| -> Result<Vec<f64>, String> {
        n.children()
            .filter(|c| c.is_element())
            .map(|c| match c.text().unwrap_or("").trim() {
                "" => Ok(0.0),
                s => s.parse::<f64>().map_err(|e| format!("pose value '{s}': {e}")),
            })
            .collect()
    };
    let mut out = Vec::new();
    for scan in data3d.children().filter(|n| n.is_element()) {
        out.push(match scan.children().find(|n| n.has_tag_name("pose")) {
            None => None,
            Some(pose) => {
                let q = match pose.children().find(|n| n.has_tag_name("rotation")) {
                    Some(r) => vals(r)?,
                    None => vec![1.0, 0.0, 0.0, 0.0],
                };
                let t = match pose.children().find(|n| n.has_tag_name("translation")) {
                    Some(r) => vals(r)?,
                    None => vec![0.0; 3],
                };
                if q.len() != 4 || t.len() != 3 {
                    return Err("malformed pose".into());
                }
                Some(Pose { q, t })
            }
        });
    }
    Ok(out)
}

/// Per scan: Some((rotation matrix, translation)) for a posed scan.
pub fn xml_pose_matrices(xml: &str) -> Result<Vec<Option<([[f64; 3]; 3], [f64; 3])>>, String> {
    Ok(xml_poses(xml)?
        .into_iter()
        .map(|p| p.map(|p| (rotation_matrix(&p.q), [p.t[0], p.t[1], p.t[2]])))
        .collect())
}

/// pyquaternion's `rotation_matrix`: normalise unless |1 - q.q| < 1e-14,
/// then `(Q @ Qbar^T)[1:, 1:]`. Every numpy dot here goes through BLAS,
/// which (measured, x86-64 OpenBLAS) is a forward fused-multiply-add chain:
/// `fma(x3,y3, fma(x2,y2, fma(x1,y1, x0*y0)))` -- 0 mismatches over 20k
/// random quaternions, where plain `a*b + c*d + ...` misses ~25%.
pub fn rotation_matrix(q: &[f64]) -> [[f64; 3]; 3] {
    let dot4 = |x: &[f64], y: &[f64]| x[3].mul_add(y[3], x[2].mul_add(y[2], x[1].mul_add(y[1], x[0] * y[0])));
    let ss = dot4(q, q);
    let q: Vec<f64> = if (1.0 - ss).abs() < 1e-14 {
        q.to_vec()
    } else {
        let n = ss.sqrt();
        if n > 0.0 { q.iter().map(|v| v / n).collect() } else { q.to_vec() }
    };
    let (a, b, c, d) = (q[0], q[1], q[2], q[3]);
    let qm = [[a, -b, -c, -d], [b, a, -d, c], [c, d, a, -b], [d, -c, b, a]];
    let qb = [[a, -b, -c, -d], [b, a, d, -c], [c, -d, a, b], [d, c, -b, a]];
    let mut r = [[0.0; 3]; 3];
    for i in 0..3 {
        for j in 0..3 {
            let (qi, qj) = (&qm[i + 1], &qb[j + 1]);
            r[i][j] = dot4(qi, qj);
        }
    }
    r
}

/// libE57's conversion of a stored value into pye57's numpy buffer dtype:
/// floats are truncated (`static_cast`), scaled integers are
/// `raw * scale + offset` and then rounded; out of range is an error.
#[allow(dead_code)]
fn rv_f64(v: &e57::RecordValue, dt: &e57::RecordDataType) -> Result<f64, String> {
    v.to_f64(dt).map_err(|e| e.to_string())
}

/// One field's conversion, resolved once per scan (the per-record hot path
/// then only matches the value).
#[derive(Clone, Copy)]
enum Conv {
    Plain,
    Scaled(f64, f64),
}

fn conv_of(dt: &e57::RecordDataType) -> Conv {
    match dt {
        e57::RecordDataType::ScaledInteger { scale, offset, .. } => Conv::Scaled(*scale, *offset),
        _ => Conv::Plain,
    }
}

/// `rv_f64` without the per-call data-type lookup.
#[inline(always)]
fn fast_f64(v: &e57::RecordValue, c: Conv) -> f64 {
    match (v, c) {
        (e57::RecordValue::Double(d), _) => *d,
        (e57::RecordValue::Single(s), _) => *s as f64,
        (e57::RecordValue::ScaledInteger(i), Conv::Scaled(sc, off)) => *i as f64 * sc + off,
        (e57::RecordValue::ScaledInteger(i), Conv::Plain) => *i as f64,
        (e57::RecordValue::Integer(i), _) => *i as f64,
    }
}

/// `to_int_dtype` without the per-call data-type lookup.
#[inline(always)]
fn fast_int(v: &e57::RecordValue, c: Conv, lo: f64, hi: f64) -> Result<i64, String> {
    let x = match v {
        e57::RecordValue::Integer(i) => {
            if *i >= lo as i64 && *i <= hi as i64 {
                return Ok(*i);
            }
            *i as f64
        }
        e57::RecordValue::ScaledInteger(_) => (fast_f64(v, c) + 0.5).floor(),
        _ => fast_f64(v, c).trunc(),
    };
    if !(x >= lo && x <= hi) {
        return Err(format!("E57 value {x} not representable in buffer"));
    }
    Ok(x as i64)
}

#[allow(dead_code)]
fn to_int_dtype(v: &e57::RecordValue, dt: &e57::RecordDataType, lo: f64, hi: f64) -> Result<i64, String> {
    let x = match v {
        e57::RecordValue::Integer(i) => *i as f64,
        // scaled -> integer buffer: libE57 rounds (measured: 144.5 -> 145)
        e57::RecordValue::ScaledInteger(_) => (rv_f64(v, dt)? + 0.5).floor(),
        _ => rv_f64(v, dt)?.trunc(),
    };
    if !(x >= lo && x <= hi) {
        return Err(format!("E57 value {x} not representable in buffer"));
    }
    Ok(x as i64)
}

/// One read of up to `cap` records: valid points' coordinates (not yet posed)
/// and raw colour values. `got` counts the records, valid or not.
struct RawChunk {
    xyz: Vec<f64>,
    col: Vec<f32>,
    got: usize,
}

#[allow(clippy::too_many_arguments)]
fn decode_chunk<T: std::io::Read + std::io::Seek>(
    it: &mut e57::PointCloudReaderRaw<'_, T>,
    cap: usize,
    cv: &[Conv],
    coords: [usize; 3],
    spherical: bool,
    valid_i: Option<usize>,
    colour: Option<[usize; 3]>,
) -> Result<RawChunk, String> {
    let mut xyz: Vec<f64> = Vec::with_capacity(cap * 3);
    let mut col: Vec<f32> = Vec::with_capacity(if colour.is_some() { cap * 3 } else { 0 });
    let mut got = 0usize;
    while got < cap {
        let Some(p) = it.next() else { break };
        let p = p.map_err(|e| e.to_string())?;
        got += 1;
        // Colour is converted for every record (libE57 fills the buffer
        // before Python filters), so an unrepresentable value on an invalid
        // point still errors, like pye57.
        let c = match colour {
            Some(ci) => {
                let mut c = [0f32; 3];
                for k in 0..3 {
                    c[k] = fast_int(&p[ci[k]], cv[ci[k]], 0.0, 255.0)? as f32;
                }
                Some(c)
            }
            None => None,
        };
        if let Some(vi) = valid_i {
            if fast_int(&p[vi], cv[vi], -128.0, 127.0)? != 0 {
                continue;
            }
        }
        let a = fast_f64(&p[coords[0]], cv[coords[0]]);
        let b = fast_f64(&p[coords[1]], cv[coords[1]]);
        let e = fast_f64(&p[coords[2]], cv[coords[2]]);
        let v = if spherical {
            let rcp = a * e.cos();
            [rcp * b.cos(), rcp * b.sin(), a * e.sin()]
        } else {
            [a, b, e]
        };
        xyz.extend_from_slice(&v);
        if let Some(c) = c {
            col.extend_from_slice(&c);
        }
    }
    Ok(RawChunk { xyz, col, got })
}

/// `cli._iter_e57_scan_chunks` over every scan of a file, in order: calls
/// `f(scan_index, xyz, rgb)` once per read of `chunk_pts` records (posed,
/// invalid points dropped; `rgb` = Some only when `colors(scan)` is true at
/// the scan's start and the scan declares colour). Like pye57, a chunk whose
/// records are all invalid still yields (with empty arrays).
pub fn e57_scan_chunks(
    path: &Path,
    chunk_pts: usize,
    colors: &dyn Fn() -> bool,
    f: &mut dyn FnMut(usize, Vec<f64>, Option<Vec<u8>>) -> Result<(), String>,
) -> Result<(), String> {
    use e57::RecordName as N;
    let mut reader = e57::E57Reader::from_file(path).map_err(|e| e.to_string())?;
    let poses = xml_poses(reader.xml())?;
    let pcs = reader.pointclouds();
    for (si, pc) in pcs.iter().enumerate() {
        if pc.records == 0 {
            continue;
        }
        let idx = |name: N| pc.prototype.iter().position(|r| r.name == name);
        let cart = [idx(N::CartesianX), idx(N::CartesianY), idx(N::CartesianZ)];
        let sph = [idx(N::SphericalRange), idx(N::SphericalAzimuth), idx(N::SphericalElevation)];
        let (coords, spherical, valid_i) = if cart.iter().all(Option::is_some) {
            (cart.map(Option::unwrap), false, idx(N::CartesianInvalidState))
        } else if sph.iter().all(Option::is_some) {
            (sph.map(Option::unwrap), true, idx(N::SphericalInvalidState))
        } else {
            return Err("Scans coordinate system not supported".into());
        };
        let colour = if colors() {
            match (idx(N::ColorRed), idx(N::ColorGreen), idx(N::ColorBlue)) {
                (Some(r), Some(g), Some(b)) => Some([r, g, b]),
                (None, _, _) => None,
                _ => return Err("colorRed present without colorGreen/colorBlue".into()),
            }
        } else {
            None
        };
        let rot = poses.get(si).and_then(Option::as_ref).map(|p| (rotation_matrix(&p.q), [p.t[0], p.t[1], p.t[2]]));
        let proto = pc.prototype.clone();
        let cv: Vec<Conv> = proto.iter().map(|r| conv_of(&r.data_type)).collect();
        let cap = chunk_pts.min(pc.records as usize);
        let mut it = reader.pointcloud_raw(pc).map_err(|e| e.to_string())?;
        // The next chunk is decoded on its own thread while `f` uses the
        // current one: decoding is the slow half. The channel holds nothing
        // (one finished chunk waits in the sender), so at most one extra
        // chunk is in memory. `colors()` is asked on this thread, per scan.
        std::thread::scope(|s| -> Result<(), String> {
            let (tx, rx) = std::sync::mpsc::sync_channel::<Result<RawChunk, String>>(0);
            let cv = &cv;
            s.spawn(move || {
                loop {
                    let c = decode_chunk(&mut it, cap, cv, coords, spherical, valid_i, colour);
                    let last = !matches!(&c, Ok(c) if c.got == cap);
                    // nobody listening any more: `f` failed or cancelled
                    if matches!(&c, Ok(c) if c.got == 0) || tx.send(c).is_err() || last {
                        break;
                    }
                }
            });
            // an early return drops `rx`, which ends the decoding thread
            for c in rx.iter() {
                let RawChunk { mut xyz, col, .. } = c?;
                let n = xyz.len() / 3;
                if let Some((r, t)) = &rot {
                    // pye57 `to_global`: `np.dot(R, P.T) + t`, per chunk. BLAS
                    // (x86-64 OpenBLAS, measured) sums as a forward FMA chain
                    // for a matrix (dgemm), but a 1-point chunk goes through
                    // dgemv, whose order is fma(r2,z, fma(r0,x, r1*y)).
                    for v in xyz.chunks_exact_mut(3) {
                        let (x, y, z) = (v[0], v[1], v[2]);
                        for i in 0..3 {
                            let ri = &r[i];
                            v[i] = if n == 1 {
                                ri[2].mul_add(z, ri[0].mul_add(x, ri[1] * y))
                            } else {
                                ri[2].mul_add(z, ri[1].mul_add(y, ri[0] * x))
                            } + t[i];
                        }
                    }
                }
                let rgb = colour.map(|_| {
                    // `if cr.max() <= 1.0: cr, cg, cb = cr*255, ...` (red only,
                    // this chunk's valid points), then float32 -> uint8 (x86:
                    // cvttss2si to int32, low byte).
                    let scale = n > 0 && col.iter().step_by(3).fold(f32::NEG_INFINITY, |m, &v| m.max(v)) <= 1.0;
                    col.iter().map(|&v| (if scale { v * 255.0 } else { v }) as i32 as u8).collect::<Vec<u8>>()
                });
                drop(col);
                f(si, xyz, rgb)?;
            }
            Ok(())
        })?;
    }
    Ok(())
}

/// `cli._load_e57`: every scan's points, colour rules per chunk and per
/// cloud exactly as Python (a scan without colour drops colour for the
/// whole cloud and later scans are read without it; all-near-zero colour
/// = no camera).
pub fn load_e57(path: &Path) -> Result<Cloud, String> {
    let chunk = std::env::var("C2S_E57_CHUNK_PTS").ok().and_then(|v| v.parse().ok()).unwrap_or(E57_READ_CHUNK_PTS);
    let has_rgb = std::cell::Cell::new(true);
    let mut xyz: Vec<f64> = Vec::new();
    let mut rgb: Option<Vec<u8>> = None;
    e57_scan_chunks(path, chunk, &|| has_rgb.get(), &mut |_si, cxyz, crgb| {
        if cxyz.is_empty() {
            return Ok(());
        }
        if has_rgb.get() {
            match crgb {
                Some(c) => rgb.get_or_insert_with(Vec::new).extend_from_slice(&c),
                None => {
                    has_rgb.set(false);
                    rgb = None;
                }
            }
        }
        xyz.extend_from_slice(&cxyz);
        Ok(())
    })?;
    let rgb = rgb.filter(|r| r.is_empty() || r.iter().copied().max().unwrap_or(0) >= 5);
    Ok(Cloud { xyz, rgb })
}

/// Test hook (`c2s _write-e57`): write a synthetic E57 with an arbitrary
/// prototype, so the oracle tests can probe libE57/pye57 conversions
/// (scaled-integer / float colours, float invalid states, poses) that
/// pye57's own writer can't produce. Spec:
/// `{"scans": [{"prototype": [{"name", "type": "single"|"double"|"integer"|
/// "scaled", "min", "max", "scale", "offset"}], "pose": {"q": [w,x,y,z],
/// "t": [x,y,z]} | null, "points": [[v, ...], ...]}]}`.
pub fn write_test_e57(spec: &serde_json::Value, out: &Path) -> Result<(), String> {
    use e57::{Quaternion, Record, RecordDataType as T, RecordName as N, RecordValue as V, Transform, Translation};
    let err = |e: e57::Error| e.to_string();
    let mut w = e57::E57Writer::from_file(out, "c2s-test").map_err(err)?;
    for (si, scan) in spec["scans"].as_array().ok_or("scans")?.iter().enumerate() {
        let mut proto = Vec::new();
        for r in scan["prototype"].as_array().ok_or("prototype")? {
            let name = match r["name"].as_str().ok_or("name")? {
                "cartesianX" => N::CartesianX,
                "cartesianY" => N::CartesianY,
                "cartesianZ" => N::CartesianZ,
                "cartesianInvalidState" => N::CartesianInvalidState,
                "sphericalRange" => N::SphericalRange,
                "sphericalAzimuth" => N::SphericalAzimuth,
                "sphericalElevation" => N::SphericalElevation,
                "sphericalInvalidState" => N::SphericalInvalidState,
                "colorRed" => N::ColorRed,
                "colorGreen" => N::ColorGreen,
                "colorBlue" => N::ColorBlue,
                "intensity" => N::Intensity,
                o => return Err(format!("unknown field {o}")),
            };
            let f = |k: &str| r[k].as_f64();
            let i = |k: &str| r[k].as_i64().unwrap_or(0);
            let data_type = match r["type"].as_str().ok_or("type")? {
                "single" => T::Single { min: f("min").map(|v| v as f32), max: f("max").map(|v| v as f32) },
                "double" => T::Double { min: f("min"), max: f("max") },
                "integer" => T::Integer { min: i("min"), max: i("max") },
                "scaled" => T::ScaledInteger {
                    min: i("min"), max: i("max"),
                    scale: f("scale").unwrap_or(1.0), offset: f("offset").unwrap_or(0.0),
                },
                o => return Err(format!("unknown type {o}")),
            };
            proto.push(Record { name, data_type });
        }
        let mut pc = w.add_pointcloud(&format!("scan-{si}"), proto.clone()).map_err(err)?;
        if let Some(p) = scan["pose"].as_object() {
            let q: Vec<f64> = p["q"].as_array().unwrap().iter().map(|v| v.as_f64().unwrap()).collect();
            let t: Vec<f64> = p["t"].as_array().unwrap().iter().map(|v| v.as_f64().unwrap()).collect();
            pc.set_transform(Some(Transform {
                rotation: Quaternion { w: q[0], x: q[1], y: q[2], z: q[3] },
                translation: Translation { x: t[0], y: t[1], z: t[2] },
            }));
        }
        for pt in scan["points"].as_array().ok_or("points")? {
            let vals = pt
                .as_array()
                .ok_or("point")?
                .iter()
                .zip(&proto)
                .map(|(v, r)| match r.data_type {
                    T::Single { .. } => V::Single(v.as_f64().unwrap() as f32),
                    T::Double { .. } => V::Double(v.as_f64().unwrap()),
                    T::Integer { .. } => V::Integer(v.as_i64().unwrap()),
                    T::ScaledInteger { .. } => V::ScaledInteger(v.as_i64().unwrap()),
                })
                .collect();
            pc.add_point(vals).map_err(err)?;
        }
        pc.finalize().map_err(err)?;
    }
    w.finalize().map_err(err)
}

#[cfg(test)]
mod tests {
    /// NavVis writes zero pose values as empty elements: they read as 0.
    #[test]
    fn empty_pose_values_are_zero() {
        let xml = r#"<e57Root><data3D><vectorChild><pose>
            <rotation><w type="Float">1.0</w><x type="Float"/><y type="Float"/><z type="Float"/></rotation>
            <translation><x type="Float"/><y type="Float">2.5</y><z type="Float"/></translation>
            </pose></vectorChild></data3D></e57Root>"#;
        let p = super::xml_poses(xml).unwrap().remove(0).unwrap();
        assert_eq!(p.q, vec![1.0, 0.0, 0.0, 0.0]);
        assert_eq!(p.t, vec![0.0, 2.5, 0.0]);
    }
}
