//! The engine's edge cases (NaN, signed zero, exact ties, huge and
//! out-of-int-range values, zero and negative depth ranges, chunking,
//! footprints larger than the grid). `engine_cases.json` was recorded while
//! numpy, the reference, confirmed every result bit for bit; only the inputs'
//! recipe and the result's sha256 are stored. The recipe (splitmix64) must
//! stay exactly as it is, or every case changes.

use c2s_core::engine::{dilate_points, rasterize_depth_rgb, Depth, Xray};
use serde_json::Value as J;
use sha2::{Digest, Sha256};

struct Rng(u64);

impl Rng {
    fn next(&mut self) -> u64 {
        self.0 = self.0.wrapping_add(0x9E3779B97F4A7C15);
        let mut z = self.0;
        z = (z ^ (z >> 30)).wrapping_mul(0xBF58476D1CE4E5B9);
        z = (z ^ (z >> 27)).wrapping_mul(0x94D049BB133111EB);
        z ^ (z >> 31)
    }
}

fn val(x: &J) -> f64 {
    match x.as_str() {
        Some("nan") => f64::NAN,
        Some("inf") => f64::INFINITY,
        Some("-inf") => f64::NEG_INFINITY,
        Some("-0") => -0.0,
        Some(s) => panic!("unknown value {s}"),
        None => x.as_f64().unwrap(),
    }
}

fn u(x: &J) -> u64 {
    x.as_u64().unwrap()
}

fn gen(spec: &J) -> Vec<f32> {
    let mut out: Vec<f32> = if let Some(a) = spec.get("uniform") {
        let (mut r, n, lo, hi) = (Rng(u(&a[0])), u(&a[1]), val(&a[2]), val(&a[3]));
        (0..n).map(|_| (lo + (hi - lo) * ((r.next() >> 11) as f64 * 2f64.powi(-53))) as f32).collect()
    } else {
        let a = &spec["choice"];
        let (mut r, n) = (Rng(u(&a[0])), u(&a[1]));
        let vs: Vec<f32> = a[2].as_array().unwrap().iter().map(|x| val(x) as f32).collect();
        (0..n).map(|_| vs[(r.next() % vs.len() as u64) as usize]).collect()
    };
    for s in spec.get("set").and_then(J::as_array).into_iter().flatten() {
        let (start, step, x) = (u(&s[0]) as usize, u(&s[1]) as usize, val(&s[2]) as f32);
        for i in (start..out.len()).step_by(step) {
            out[i] = x;
        }
    }
    out.extend(spec.get("append").and_then(J::as_array).into_iter().flatten().map(|x| val(x) as f32));
    out
}

fn bytes(spec: &J) -> Option<Vec<u8>> {
    let a = spec.get("bytes")?;
    let mut r = Rng(u(&a[0]));
    Some((0..u(&a[1])).map(|_| (r.next() & 0xFF) as u8).collect())
}

fn sha(f: &[f32], b: &[u8]) -> String {
    let mut h = Sha256::new();
    for x in f {
        h.update(x.to_le_bytes());
    }
    h.update(b);
    format!("{:x}", h.finalize())
}

fn f(c: &J, k: &str) -> f64 {
    c[k].as_f64().unwrap()
}

fn n(c: &J, k: &str) -> usize {
    c[k].as_u64().unwrap() as usize
}

fn max(v: &[f32]) -> f64 {
    v.iter().fold(f32::NEG_INFINITY, |m, &x| m.max(x)) as f64
}

fn run(c: &J) -> String {
    match c["kind"].as_str().unwrap() {
        "xray" | "ranges" => {
            let (cols, rows) = (n(c, "n_cols"), n(c, "n_rows"));
            let acc = Xray::new(cols, rows, n(c, "layers"), 0).unwrap();
            let (uu, vv, ww) = (gen(&c["u"]), gen(&c["v"]), gen(&c["w"]));
            let chunk = n(c, "chunk");
            let ranges = c["kind"] == "ranges";
            let (lo, hi) = if ranges { (gen(&c["lo"]), gen(&c["hi"])) } else { (vec![], vec![]) };
            for s in (0..uu.len()).step_by(chunk) {
                let e = (s + chunk).min(uu.len());
                if ranges {
                    acc.add_chunk_ranges(&uu[s..e], &vv[s..e], &ww[s..e], &lo[s..e], &hi[s..e], f(c, "u_min"), f(c, "v_min"), f(c, "cell"))
                } else {
                    let depth = f(c, "depth");
                    let w = (depth >= 1e-9).then(|| &ww[s..e]);
                    acc.add_chunk(&uu[s..e], &vv[s..e], w, f(c, "u_min"), f(c, "v_min"), f(c, "cell"), f(c, "w_min"), depth)
                }
                .unwrap();
            }
            let mut acc = acc;
            let img = acc.finish().unwrap();
            assert_eq!(img.len(), cols * rows);
            assert_eq!(max(&img), f(c, "max"), "{}: brightest cell", c["name"]);
            sha(&img, &[])
        }
        "raster" => {
            let rgb = bytes(&c["c"]);
            let (d, rgb) = rasterize_depth_rgb(
                &gen(&c["u"]), &gen(&c["v"]), &gen(&c["w"]), rgb.as_deref(),
                f(c, "u_min"), f(c, "v_min"), f(c, "cell"), n(c, "n_cols"), n(c, "n_rows"), 0,
            )
            .unwrap();
            assert_eq!(d.iter().filter(|x| x.is_finite()).count(), n(c, "finite"), "{}: painted pixels", c["name"]);
            sha(&d, &rgb)
        }
        "depth" => {
            let mut acc = Depth::new(n(c, "n_cols"), n(c, "n_rows"), 0).unwrap();
            for ch in c["chunks"].as_array().unwrap() {
                let rgb = bytes(&ch["c"]);
                acc.add_chunk(&gen(&ch["u"]), &gen(&ch["v"]), &gen(&ch["w"]), rgb.as_deref(), f(c, "u_min"), f(c, "v_min"), f(c, "cell"))
                    .unwrap();
            }
            let (d, rgb) = acc.finish().unwrap();
            sha(&d, &rgb)
        }
        "dilate" => {
            let half = n(c, "point_size") - 1;
            let (d, rgb) = dilate_points(&gen(&c["d"]), &bytes(&c["c"]).unwrap(), n(c, "n_rows"), n(c, "n_cols"), half, half > 2, 0).unwrap();
            sha(&d, &rgb)
        }
        k => panic!("unknown kind {k}"),
    }
}

#[test]
fn recorded_cases_match() {
    let cases: Vec<J> = serde_json::from_str(include_str!("engine_cases.json")).unwrap();
    assert_eq!(cases.len(), 40);
    let bad: Vec<String> = cases
        .iter()
        .filter(|c| run(c) != c["sha"].as_str().unwrap())
        .map(|c| c["name"].as_str().unwrap().to_string())
        .collect();
    assert!(bad.is_empty(), "differ from the numpy reference: {bad:?}");
}

#[test]
fn bad_arguments_are_refused() {
    assert!(Xray::new(0, 10, 64, 0).is_err());
    let acc = Xray::new(10, 10, 64, 0).unwrap();
    assert!(acc.add_chunk(&[0.0; 5], &[0.0; 4], None, 0.0, 0.0, 0.1, 0.0, 1.0).is_err());
    assert!(rasterize_depth_rgb(&[0.0; 2], &[0.0; 2], &[0.0; 2], Some(&[0; 3]), 0.0, 0.0, 1.0, 2, 2, 0).is_err());
    let mut d = Depth::new(2, 2, 0).unwrap();
    assert!(d.add_chunk(&[0.0; 2], &[0.0; 2], &[0.0; 2], Some(&[0; 5]), 0.0, 0.0, 1.0).is_err());
}

#[test]
fn depth_index_rebase_keeps_earlier_winner() {
    // Force the 32-bit global index to wrap: earlier winners must still beat
    // later exact-depth ties after the rebase.
    let mut acc = Depth::new(4, 1, 0).unwrap();
    let add = |acc: &mut Depth, x: f32, col: u8| acc.add_chunk(&[x], &[0.0], &[0.5], Some(&[col; 3]), 0.0, 0.0, 1.0).unwrap();
    add(&mut acc, 0.5, 10);
    acc.next_index = (1u64 << 32) - 3;
    for (x, col) in [(0.5, 20), (1.5, 30), (1.5, 40)] {
        add(&mut acc, x, col);
    }
    let (_, rgb) = acc.finish().unwrap();
    assert_eq!(rgb.chunks(3).map(|p| p[0]).collect::<Vec<_>>(), [10, 30, 0, 0]);
}

#[test]
fn depth_finish_twice_is_refused() {
    let mut acc = Depth::new(2, 2, 0).unwrap();
    acc.finish().unwrap();
    assert!(acc.finish().is_err());
}

#[test]
fn dilate_stays_depth_aware() {
    // A near point must win over a far one wherever their footprints meet.
    let mut d = vec![f32::NEG_INFINITY; 7];
    let mut c = vec![0u8; 21];
    (d[1], d[5]) = (-5.0, -1.0);
    c[3..6].fill(200);
    c[15..18].fill(50);
    let (gd, gc) = dilate_points(&d, &c, 1, 7, 3, true, 0).unwrap();
    assert_eq!((gc[9], gd[3]), (50, -1.0));
}
