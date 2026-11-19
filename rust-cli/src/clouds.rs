//! Point-cloud readers (port of cli.py's `_load_las` / `_load_e57`).
//!
//! Output contract, same as Python: `xyz` float64 (N, 3) row-major, `rgb`
//! uint8 (N, 3) or None when the file has no colour / it is all near-zero
//! (`max < 5`: a scanner without a camera). Proven bit-identical by
//! `tests/test_rust_cli_clouds.py` via `c2s dump-cloud` hashes.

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
