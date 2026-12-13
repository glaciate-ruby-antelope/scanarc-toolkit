//! The file side of `layout.compute_image_tiles`: lossless CAD tile crops
//! (`<stem>_cadtile_r*_c*.png`) and the lossy `<stem>_cadview.png`
//! downsample, with the same mtime cache, method stamp and stale-sidecar
//! sweeps as Python. The resize is a port of Pillow 13's `Resample.c`
//! (fixed-point BOX / LANCZOS, pass order) and its premultiplied-alpha
//! `LA -> La` / `RGBA -> RGBa` round trip, so pixels match PIL exactly
//! (PNG bytes differ: zlib encoders differ). `tests/test_rust_cli_cadimage.py` (tag `last-python`).

use crate::layout::tile_geometry;
use serde_json::{json, Value as J};
use std::path::{Path, PathBuf};

/// Decoded 8-bit image in PIL terms: `mode` "L" | "LA" | "RGB" | "RGBA",
/// interleaved `ch` bytes per pixel.
#[derive(Clone)]
pub struct Img {
    pub w: usize,
    pub h: usize,
    pub mode: &'static str,
    pub data: Vec<u8>,
}

impl Img {
    pub fn ch(&self) -> usize {
        match self.mode {
            "L" => 1,
            "LA" => 2,
            "RGB" => 3,
            _ => 4,
        }
    }
}

pub fn read_png(path: &Path) -> Result<(Img, Vec<(String, String)>), String> {
    let f = std::fs::File::open(path).map_err(|e| e.to_string())?;
    let dec = png::Decoder::new(std::io::BufReader::new(f));
    let mut r = dec.read_info().map_err(|e| e.to_string())?;
    let info = r.info();
    let mode = match (info.color_type, info.bit_depth) {
        (png::ColorType::Grayscale, png::BitDepth::Eight) => "L",
        (png::ColorType::GrayscaleAlpha, png::BitDepth::Eight) => "LA",
        (png::ColorType::Rgb, png::BitDepth::Eight) => "RGB",
        (png::ColorType::Rgba, png::BitDepth::Eight) => "RGBA",
        (c, d) => return Err(format!("unsupported PNG {c:?}/{d:?}")),
    };
    let mut buf = vec![0u8; r.output_buffer_size().ok_or("PNG too large")?];
    let fi = r.next_frame(&mut buf).map_err(|e| e.to_string())?;
    buf.truncate(fi.buffer_size());
    let info = r.info();
    let mut text: Vec<(String, String)> = info.uncompressed_latin1_text.iter().map(|t| (t.keyword.clone(), t.text.clone())).collect();
    for t in &info.compressed_latin1_text {
        if let Ok(s) = t.get_text() {
            text.push((t.keyword.clone(), s));
        }
    }
    for t in &info.utf8_text {
        if let Ok(s) = t.get_text() {
            text.push((t.keyword.clone(), s));
        }
    }
    Ok((Img { w: fi.width as usize, h: fi.height as usize, mode, data: buf }, text))
}

/// (width, height, PIL mode) from the PNG header only.
pub fn png_size(path: &Path) -> Option<(u64, u64, &'static str)> {
    let f = std::fs::File::open(path).ok()?;
    let r = png::Decoder::new(std::io::BufReader::new(f)).read_info().ok()?;
    let i = r.info();
    let mode = match i.color_type {
        png::ColorType::Grayscale => "L",
        png::ColorType::GrayscaleAlpha => "LA",
        png::ColorType::Rgb => "RGB",
        _ => "RGBA",
    };
    Some((i.width as u64, i.height as u64, mode))
}

pub fn write_png(path: &Path, img: &Img, text: Option<(&str, &str)>) -> Result<(), String> {
    let f = std::fs::File::create(path).map_err(|e| e.to_string())?;
    let mut enc = png::Encoder::new(std::io::BufWriter::new(f), img.w as u32, img.h as u32);
    enc.set_color(match img.mode {
        "L" => png::ColorType::Grayscale,
        "LA" => png::ColorType::GrayscaleAlpha,
        "RGB" => png::ColorType::Rgb,
        _ => png::ColorType::Rgba,
    });
    enc.set_depth(png::BitDepth::Eight);
    if let Some((k, v)) = text {
        enc.add_text_chunk(k.into(), v.into()).map_err(|e| e.to_string())?;
    }
    let mut w = enc.write_header().map_err(|e| e.to_string())?;
    w.write_image_data(&img.data).map_err(|e| e.to_string())?;
    w.finish().map_err(|e| e.to_string())
}

pub fn crop(img: &Img, l: usize, t: usize, r: usize, b: usize) -> Img {
    let ch = img.ch();
    let mut data = Vec::with_capacity((r - l) * (b - t) * ch);
    for y in t..b {
        let row = &img.data[(y * img.w + l) * ch..(y * img.w + r) * ch];
        data.extend_from_slice(row);
    }
    Img { w: r - l, h: b - t, mode: img.mode, data }
}

// ── Pillow Resample.c ───────────────────────────────────────────────────

#[derive(Clone, Copy, PartialEq)]
pub enum Filter {
    Box,
    Lanczos,
}

const PRECISION_BITS: u32 = 32 - 8 - 2;

fn sinc(x: f64) -> f64 {
    if x == 0.0 {
        return 1.0;
    }
    let x = x * std::f64::consts::PI;
    x.sin() / x
}

fn filter_fn(f: Filter, x: f64) -> f64 {
    match f {
        Filter::Box => if x > -0.5 && x <= 0.5 { 1.0 } else { 0.0 },
        Filter::Lanczos => if (-3.0..3.0).contains(&x) { sinc(x) * sinc(x / 3.0) } else { 0.0 },
    }
}

fn support(f: Filter) -> f64 {
    match f {
        Filter::Box => 0.5,
        Filter::Lanczos => 3.0,
    }
}

/// `precompute_coeffs` + `normalize_coeffs_8bpc`: (ksize, bounds, kk).
fn coeffs(in_size: usize, out_size: usize, f: Filter) -> (usize, Vec<(usize, usize)>, Vec<i32>) {
    let (in0, in1) = (0f32, in_size as f32);
    let scale = (in1 - in0) as f64 / out_size as f64;
    let filterscale = if scale < 1.0 { 1.0 } else { scale };
    let sup = support(f) * filterscale;
    let ksize = sup.ceil() as usize * 2 + 1;
    let inv = 1.0 / filterscale;
    let mut bounds = Vec::with_capacity(out_size);
    let mut kk = vec![0i32; out_size * ksize];
    let mut k = vec![0f64; ksize];
    for xx in 0..out_size {
        let center = in0 as f64 + (xx as f64 + 0.5) * scale;
        let mut ww = 0.0;
        let xmin = ((center - sup + 0.5) as i32).max(0);
        let xmax = ((center + sup + 0.5) as i32).min(in_size as i32) - xmin;
        k.iter_mut().for_each(|v| *v = 0.0);
        for x in 0..xmax.max(0) {
            let w = filter_fn(f, (((x + xmin) as f64 - center) + 0.5) * inv);
            k[x as usize] = w;
            ww += w;
        }
        if ww != 0.0 {
            for x in 0..xmax.max(0) as usize {
                k[x] /= ww;
            }
        }
        for (i, &v) in k.iter().enumerate() {
            kk[xx * ksize + i] = if v < 0.0 {
                (-0.5 + v * (1i64 << PRECISION_BITS) as f64) as i32
            } else {
                (0.5 + v * (1i64 << PRECISION_BITS) as f64) as i32
            };
        }
        bounds.push((xmin as usize, xmax.max(0) as usize));
    }
    (ksize, bounds, kk)
}

fn clip8(v: i32) -> u8 {
    (v >> PRECISION_BITS).clamp(0, 255) as u8
}

/// Horizontal pass over source rows `y0..y0+out_h`.
fn pass_h(src: &Img, ch: usize, out_w: usize, y0: usize, out_h: usize, ks: usize, b: &[(usize, usize)], kk: &[i32]) -> Img {
    let mut data = vec![0u8; out_w * out_h * ch];
    for yy in 0..out_h {
        let line = &src.data[(yy + y0) * src.w * ch..(yy + y0 + 1) * src.w * ch];
        for xx in 0..out_w {
            let (xmin, xmax) = b[xx];
            let k = &kk[xx * ks..];
            for c in 0..ch {
                let mut ss: i32 = 1 << (PRECISION_BITS - 1);
                for x in 0..xmax {
                    ss = ss.wrapping_add(line[(x + xmin) * ch + c] as i32 * k[x]);
                }
                data[(yy * out_w + xx) * ch + c] = clip8(ss);
            }
        }
    }
    Img { w: out_w, h: out_h, mode: src.mode, data }
}

fn pass_v(src: &Img, ch: usize, out_h: usize, ks: usize, b: &[(usize, usize)], kk: &[i32]) -> Img {
    let w = src.w;
    let mut data = vec![0u8; w * out_h * ch];
    for yy in 0..out_h {
        let (ymin, ymax) = b[yy];
        let k = &kk[yy * ks..];
        for xx in 0..w {
            for c in 0..ch {
                let mut ss: i32 = 1 << (PRECISION_BITS - 1);
                for y in 0..ymax {
                    ss = ss.wrapping_add(src.data[((y + ymin) * w + xx) * ch + c] as i32 * k[y]);
                }
                data[(yy * w + xx) * ch + c] = clip8(ss);
            }
        }
    }
    Img { w, h: out_h, mode: src.mode, data }
}

/// `ImagingResampleInner` (no box: the whole image).
fn resample(src: &Img, out_w: usize, out_h: usize, f: Filter) -> Img {
    let ch = src.ch();
    let (in_w, in_h) = (src.w, src.h);
    let need_h = out_w != in_w;
    let need_v = out_h != in_h;
    let hfirst = !(in_h > out_h && (in_h as i64 - out_h as i64) > (in_w as i64 - out_w as i64) * 2);
    let vert = if (need_h && hfirst) || need_v { Some(coeffs(in_h, out_h, f)) } else { None };
    let mut cur = src.clone();
    if hfirst {
        let (mut y0, mut rows) = (0, in_h);
        let mut vb = vert.clone();
        if need_h {
            let (_, b, _) = vert.as_ref().unwrap();
            y0 = b[0].0;
            let last = b[out_h - 1];
            rows = last.0 + last.1 - y0;
            if let Some((_, b2, _)) = vb.as_mut() {
                for e in b2.iter_mut() {
                    e.0 -= y0;
                }
            }
            let (ks, b, kk) = coeffs(in_w, out_w, f);
            cur = pass_h(&cur, ch, out_w, y0, rows, ks, &b, &kk);
        }
        if need_v {
            let (ks, b, kk) = vb.unwrap();
            cur = pass_v(&cur, ch, out_h, ks, &b, &kk);
        }
        let _ = (y0, rows);
    } else {
        if need_v {
            let (ks, b, kk) = vert.unwrap();
            cur = pass_v(&cur, ch, out_h, ks, &b, &kk);
        }
        if need_h {
            let (ks, b, kk) = coeffs(in_w, out_w, f);
            let h = cur.h;
            cur = pass_h(&cur, ch, out_w, 0, h, ks, &b, &kk);
        }
    }
    cur
}

fn muldiv255(a: u32, b: u32) -> u8 {
    let t = a * b + 128;
    (((t >> 8) + t) >> 8) as u8
}

/// `Image.resize(size, filter)`: LA/RGBA go through premultiplied La/RGBa.
pub fn resize(src: &Img, out_w: usize, out_h: usize, f: Filter) -> Img {
    if src.w == out_w && src.h == out_h {
        return src.clone();
    }
    let ch = src.ch();
    if !matches!(src.mode, "LA" | "RGBA") {
        return resample(src, out_w, out_h, f);
    }
    let colour = ch - 1;
    let mut pre = src.clone();
    for px in pre.data.chunks_exact_mut(ch) {
        let a = px[colour] as u32;
        for c in 0..colour {
            px[c] = muldiv255(px[c] as u32, a);
        }
    }
    let mut out = resample(&pre, out_w, out_h, f);
    for px in out.data.chunks_exact_mut(ch) {
        let a = px[colour] as u32;
        if a != 255 && a != 0 {
            for c in 0..colour {
                px[c] = ((255 * px[c] as u32) / a).min(255) as u8;
            }
        }
    }
    out
}

/// `layout._snap_to_levels`: each value -> nearest level present in `src`
/// (per channel; ties go to the lower level).
pub fn snap_to_levels(resized: &mut Img, src: &Img) {
    let ch = src.ch();
    for c in 0..ch {
        let mut seen = [false; 256];
        for px in src.data.chunks_exact(ch) {
            seen[px[c] as usize] = true;
        }
        let levels: Vec<i16> = (0..256).filter(|&v| seen[v]).map(|v| v as i16).collect();
        let mut map = [0u8; 256];
        for v in 0..256i16 {
            map[v as usize] = if levels.len() == 1 {
                levels[0] as u8
            } else {
                let idx = levels.partition_point(|&l| l < v).clamp(1, levels.len() - 1);
                let (lo, hi) = (levels[idx - 1], levels[idx]);
                (if v - lo <= hi - v { lo } else { hi }) as u8
            };
        }
        for px in resized.data.chunks_exact_mut(ch) {
            px[c] = map[px[c] as usize];
        }
    }
}

/// `layout._downsample`.
pub fn downsample(im: &Img, w: usize, h: usize) -> Img {
    if !matches!(im.mode, "L" | "LA") {
        return resize(im, w, h, Filter::Lanczos);
    }
    let mut small = resize(im, w, h, Filter::Box);
    snap_to_levels(&mut small, im);
    small
}

// ── compute_image_tiles (file side) ─────────────────────────────────────

pub const CADVIEW_METHOD: &str = "box-snap-1";

fn mtime(p: &Path) -> Option<std::time::SystemTime> {
    std::fs::metadata(p).and_then(|m| m.modified()).ok()
}

fn stale(sidecar: &Path, src: &Path) -> bool {
    !sidecar.is_file() || mtime(sidecar) < mtime(src)
}

fn stem(src: &Path) -> String {
    src.file_stem().map(|s| s.to_string_lossy().into_owned()).unwrap_or_default()
}

fn sweep_stale_tiles(src: &Path, keep: &[String]) {
    let st = stem(src);
    let prefix = format!("{st}_cadtile_r");
    let dir = src.parent().unwrap_or(Path::new("."));
    let Ok(rd) = std::fs::read_dir(if dir.as_os_str().is_empty() { Path::new(".") } else { dir }) else { return };
    for e in rd.flatten() {
        let name = e.file_name().to_string_lossy().into_owned();
        let matches = name.strip_prefix(&prefix).and_then(|r| r.strip_suffix(".png")).is_some_and(|mid| mid.contains("_c"));
        if matches && !keep.contains(&name) {
            let _ = std::fs::remove_file(e.path());
        }
    }
}

fn sweep_stale_cadview(src: &Path) {
    let _ = std::fs::remove_file(src.with_file_name(format!("{}_cadview.png", stem(src))));
}

fn tile_json(t: &J, filepath: &str) -> J {
    json!({"name": t["name"], "label": t["label"], "filepath": filepath, "cx": t["cx"], "cy": t["cy"],
           "cz": t["cz"], "xsize": t["xsize"], "ysize": t["ysize"], "px_w": t["px_w"], "px_h": t["px_h"]})
}

/// `compute_image_tiles(img, warnings, tile)`: the tiles to place (JSON:
/// name, label, filepath, cx, cy, cz, xsize, ysize, px_w, px_h), writing /
/// sweeping the sidecars on disk like Python.
pub fn compute_image_tiles(img: &J, warnings: &mut Vec<String>, tile: bool) -> Result<Vec<J>, String> {
    let fp = img["filepath"].as_str().unwrap_or("");
    let src = PathBuf::from(fp);
    let num = |k: &str| img[k].as_f64().unwrap_or(0.0);
    let Some((w, h, mode)) = crate::freecad_macro::png_size_mode(&src) else {
        let mut t = img.clone();
        t["px_w"] = json!((num("xsize") as i64).max(1));
        t["px_h"] = json!((num("ysize") as i64).max(1));
        return Ok(vec![tile_json(&t, fp)]);
    };
    let geo = tile_geometry(img, w, h, mode, tile);
    let gw: Vec<String> = geo["warnings"].as_array().unwrap().iter().map(|v| v.as_str().unwrap().to_string()).collect();
    match geo["mode"].as_str().unwrap() {
        "whole" => {
            sweep_stale_tiles(&src, &[]);
            sweep_stale_cadview(&src);
            warnings.extend(gw);
            Ok(vec![tile_json(&geo["tiles"][0], fp)])
        }
        "downsample" => {
            sweep_stale_tiles(&src, &[]);
            let (nw, nh) = (geo["new_size"][0].as_u64().unwrap() as usize, geo["new_size"][1].as_u64().unwrap() as usize);
            let sidecar = src.with_file_name(format!("{}_cadview.png", stem(&src)));
            let method_ok = || read_png(&sidecar).ok().is_some_and(|(_, t)| t.iter().any(|(k, v)| k == "c2s-cadview" && v == CADVIEW_METHOD));
            // a sidecar made under an older size limit is redone even if newer than its source
            let size_ok = || crate::freecad_macro::png_size_mode(&sidecar).is_some_and(|(sw, sh, _)| (sw as usize, sh as usize) == (nw, nh));
            if stale(&sidecar, &src) || !size_ok() || !method_ok() {
                let (im, _) = read_png(&src)?;
                write_png(&sidecar, &downsample(&im, nw, nh), Some(("c2s-cadview", CADVIEW_METHOD)))?;
            }
            let sname = sidecar.file_name().unwrap().to_string_lossy().into_owned();
            warnings.push(format!(
                "{}: {w}x{h} exceeds what most CADs/FreeCAD can reliably display; references a downsampled copy {sname} ({nw}x{nh}); the full-resolution PNG is unchanged.",
                img["label"].as_str().unwrap_or("")
            ));
            let mut t = img.clone();
            t["px_w"] = json!(nw);
            t["px_h"] = json!(nh);
            Ok(vec![tile_json(&t, &sidecar.to_string_lossy())])
        }
        _ => {
            let mut out = Vec::new();
            let mut keep = Vec::new();
            let mut loaded: Option<Img> = None;
            for t in geo["tiles"].as_array().unwrap() {
                let sidecar = src.with_file_name(format!("{}{}", stem(&src), t["file_suffix"].as_str().unwrap()));
                if stale(&sidecar, &src) {
                    if loaded.is_none() {
                        loaded = Some(read_png(&src)?.0);
                    }
                    let c: Vec<usize> = t["crop"].as_array().unwrap().iter().map(|v| v.as_u64().unwrap() as usize).collect();
                    write_png(&sidecar, &crop(loaded.as_ref().unwrap(), c[0], c[1], c[2], c[3]), None)?;
                }
                keep.push(sidecar.file_name().unwrap().to_string_lossy().into_owned());
                out.push(tile_json(t, &sidecar.to_string_lossy()));
            }
            warnings.extend(gw);
            sweep_stale_tiles(&src, &keep);
            sweep_stale_cadview(&src);
            Ok(out)
        }
    }
}
