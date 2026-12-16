//! The command line, shared by the `c2s` binary and the desktop app (which
//! starts itself as a subprocess to render and export).
//!
//! The everyday commands are in `HELP`. The others are for tests and the
//! desktop app (their output was proven identical to the old Python app,
//! see tests/golden.rs):
//!
//!   c2s dump-project <toml>        load the project, print it + derived rules as JSON
//!   c2s dump-layout <sections.json> the flat sheet layout (layout.compute_layout)
//!   c2s tile-geometry              stdin JSON {image,w,h,mode,tile} -> CAD tile grid
//!   c2s dump-cloud <file> [--raw OUT] point count + sha256 of xyz (f64 LE) and rgb (u8)
//!                                  (.las/.laz/.e57; --raw also writes those bytes)
//!   c2s render-macro <sections.json> [--toml P] [--resources DIR] [--variants PLAN OTHER]
//!                                  the .FCMacro text (freecad_macro.render_macro) on stdout
//!   c2s info <toml>                project summary (cloud2section info)
//!   c2s export macro|images|dxf|ifc <toml> [-o OUT] [--no-split]   (cloud2section export ...)
//!   c2s derive-templates <svg> <out_dir> <scale> <north_deg>
//!                                  per-kind title-block variants (template_svg)

use std::io::Read;

const HELP: &str = "\
ScanArc toolkit (command cloud2section): orthographic images of facades, sections
and plans from point clouds, and their 360 degree panoramas

Usage:
  cloud2section init  \"Name\" scan.e57          new project file from a template
  cloud2section run   project.toml             render everything, one at a time
  cloud2section run   project.toml --only nord one element (repeat --only for more)
  cloud2section run   project.toml --jobs 0    in parallel, sized from the memory
  cloud2section run   project.toml --no-macro  without writing the FreeCAD macro
  cloud2section probe project.toml <name>      why is this element empty?
  cloud2section info  project.toml             what the project contains
  cloud2section export macro|dxf|ifc|images project.toml [-o OUT] [--no-split]
                                               export without rendering
  cloud2section export web project.toml --code 001 [-o FOLDER]
                                               panoramas as a password-protected website
  cloud2section pano import scan.e57 [-o FOLDER]
                                               convert an .e57's photos for the Panorama tab
  cloud2section --version
";
use std::path::PathBuf;
use std::process::ExitCode;

/// Print a command's result like click: warnings on stderr as
/// "  [WARNING] ...", then stdout; an error as "Error: ..." on stderr.
fn finish(r: Result<(String, Vec<String>), crate::commands::CmdError>) -> ExitCode {
    match r {
        Ok((out, warnings)) => {
            for w in warnings {
                eprintln!("  [WARNING] {w}");
            }
            print!("{out}");
            ExitCode::SUCCESS
        }
        Err(crate::commands::CmdError(msg, code)) => {
            eprintln!("Error: {msg}");
            ExitCode::from(code)
        }
    }
}

unsafe extern "C" {
    fn setsid() -> i32;
}

/// Run one command line (without the program name).
pub fn run(args: &[String]) -> ExitCode {
    // When the desktop app spawned us (as the old `python -m cloud2section` did),
    // lead a new process group so its Cancel (killpg) reaches everything.
    if std::env::var_os("CLOUD2SECTION_GUI_SUBPROCESS").is_some() {
        unsafe {
            setsid();
        }
    }
    let args = args.to_vec();
    match args.first().map(String::as_str) {
        Some("dump-project") if args.len() == 2 => match crate::project::load_project(&PathBuf::from(&args[1])) {
            Ok(p) => {
                println!("{}", serde_json::to_string_pretty(&crate::project::dump(&p)).unwrap());
                ExitCode::SUCCESS
            }
            Err(e) => {
                println!("{}", serde_json::json!({"error": e.to_string()}));
                ExitCode::from(1)
            }
        },
        Some("dump-layout") if args.len() == 2 => {
            let text = std::fs::read_to_string(&args[1]).expect("read sections.json");
            let meta: serde_json::Value = serde_json::from_str(&text).expect("parse sections.json");
            println!("{}", serde_json::to_string(&crate::layout::compute_layout(&meta)).unwrap());
            ExitCode::SUCCESS
        }
        Some("render-macro") if args.len() >= 2 => {
            let text = std::fs::read_to_string(&args[1]).expect("read sections.json");
            let meta: serde_json::Value = serde_json::from_str(&text).expect("parse sections.json");
            let layout = crate::layout::compute_layout(&meta);
            let opt = |flag: &str, n: usize| args.iter().position(|a| a == flag).map(|i| args[i + 1..i + 1 + n].to_vec());
            let proj = match opt("--toml", 1) {
                Some(v) => match crate::project::load_project(&PathBuf::from(&v[0])) {
                    Ok(p) => Some(p),
                    Err(e) => {
                        eprintln!("{e}");
                        return ExitCode::from(1);
                    }
                },
                None => None,
            };
            let res = opt("--resources", 1).map(|v| PathBuf::from(&v[0])).unwrap_or_default();
            let variants = opt("--variants", 2);
            let tv = variants.as_ref().map(|v| (v[0].as_str(), v[1].as_str()));
            let mut warnings = Vec::new();
            match crate::freecad_macro::render_macro(&layout, &mut warnings, proj.as_ref(), tv, &res) {
                Ok(t) => {
                    for w in warnings {
                        eprintln!("  [WARNING] {w}");
                    }
                    print!("{t}");
                    ExitCode::SUCCESS
                }
                Err(e) => {
                    eprintln!("{e}");
                    ExitCode::from(3)
                }
            }
        }
        Some("dump-cloud") if args.len() == 2 || (args.len() == 4 && args[2] == "--raw") => {
            use sha2::{Digest, Sha256};
            let p = PathBuf::from(&args[1]);
            let ext = p.extension().map(|e| e.to_string_lossy().to_lowercase()).unwrap_or_default();
            let cloud = match ext.as_str() {
                "las" | "laz" => crate::clouds::load_las(&p),
                "e57" => crate::clouds::load_e57(&p),
                _ => Err(format!("unsupported: {ext}")),
            };
            match cloud {
                Ok(c) => {
                    if args.len() == 4 {
                        // test hook: raw f64 LE xyz, then u8 rgb (if any)
                        let mut buf: Vec<u8> = Vec::with_capacity(c.xyz.len() * 8);
                        for v in &c.xyz {
                            buf.extend_from_slice(&v.to_le_bytes());
                        }
                        if let Some(r) = &c.rgb {
                            buf.extend_from_slice(r);
                        }
                        std::fs::write(&args[3], buf).expect("write raw");
                    }
                    let mut h = Sha256::new();
                    for v in &c.xyz {
                        h.update(v.to_le_bytes());
                    }
                    let rgb = c.rgb.as_ref().map(|r| format!("{:x}", Sha256::digest(r)));
                    println!("{}", serde_json::json!({"n": c.xyz.len() / 3, "xyz": format!("{:x}", h.finalize()), "rgb": rgb}));
                    ExitCode::SUCCESS
                }
                Err(e) => {
                    eprintln!("{e}");
                    ExitCode::from(1)
                }
            }
        }
        Some("tile-geometry") => {
            let mut text = String::new();
            std::io::stdin().read_to_string(&mut text).unwrap();
            let q: serde_json::Value = serde_json::from_str(&text).unwrap();
            let out = crate::layout::tile_geometry(
                &q["image"], q["w"].as_u64().unwrap(), q["h"].as_u64().unwrap(),
                q["mode"].as_str().unwrap(), q["tile"].as_bool().unwrap(),
            );
            println!("{}", serde_json::to_string(&out).unwrap());
            ExitCode::SUCCESS
        }
        Some("_write-e57") if args.len() == 2 => {
            // test hook: stdin JSON spec -> synthetic E57 (any prototype)
            let mut text = String::new();
            std::io::stdin().read_to_string(&mut text).unwrap();
            let spec: serde_json::Value = serde_json::from_str(&text).unwrap();
            match crate::clouds::write_test_e57(&spec, &PathBuf::from(&args[1])) {
                Ok(()) => ExitCode::SUCCESS,
                Err(e) => {
                    eprintln!("{e}");
                    ExitCode::from(1)
                }
            }
        }
        Some("run") if args.len() >= 2 => {
            // c2s run <toml> [--only NAME]... [--jobs N] [--no-macro]
            let mut only = Vec::new();
            let mut jobs = 1i64;
            let mut i = 2;
            while i < args.len() {
                match args[i].as_str() {
                    "--only" | "-o" => { only.push(args[i + 1].clone()); i += 2; }
                    "--jobs" | "-j" => { jobs = args[i + 1].parse().unwrap_or(1); i += 2; }
                    "--no-macro" => { i += 1; }
                    _ => { i += 1; }
                }
            }
            let no_macro = args.iter().any(|a| a == "--no-macro");
            let res = crate::commands::resources_dir();
            match crate::run::run(&PathBuf::from(&args[1]), &only, jobs, no_macro, &res) {
                Ok(()) => ExitCode::SUCCESS,
                Err(crate::commands::CmdError(msg, code)) => {
                    eprintln!("Error: {msg}");
                    ExitCode::from(code)
                }
            }
        }
        Some("init") if args.len() >= 3 => {
            let out = args.iter().position(|a| a == "-o" || a == "--output").map(|i| args[i + 1].as_str());
            finish(crate::commands::init(&args[1], &args[2], out, &crate::commands::resources_dir()))
        }
        Some("probe") if args.len() == 3 => match crate::run::probe(&PathBuf::from(&args[1]), &args[2]) {
            Ok(()) => ExitCode::SUCCESS,
            Err(crate::commands::CmdError(msg, code)) => {
                eprintln!("Error: {msg}");
                ExitCode::from(code)
            }
        },
        Some("info") if args.len() == 2 => finish(crate::commands::info(&PathBuf::from(&args[1])).map(|o| (o, vec![]))),
        // Test hooks for the GUI's UI-free core (proven by `tests/test_rust_gui_core.py`, tag `last-python`).
        Some("_session") if args.len() == 2 => {
            let mut src = String::new();
            let r = std::io::stdin().read_to_string(&mut src).map_err(|e| e.to_string())
                .and_then(|_| serde_json::from_str(&src).map_err(|e| e.to_string()))
                .and_then(|ops| crate::session::run_script(&PathBuf::from(&args[1]), &ops));
            match r {
                Ok(v) => {
                    println!("{v}");
                    ExitCode::SUCCESS
                }
                Err(e) => {
                    eprintln!("Error: {e}");
                    ExitCode::FAILURE
                }
            }
        }
        Some("_preview") if args.len() >= 3 => {
            let paths: Vec<PathBuf> = args[2..].iter().map(PathBuf::from).collect();
            let t = crate::project::world_transform([None; 3], 0.0, false);
            match crate::preview::render(&paths, &t, &mut |_, _| {}, &|| false) {
                Ok(crate::preview::Outcome::Ready(p)) => {
                    let out = PathBuf::from(&args[1]);
                    for (n, i) in [("top.png", &p.top), ("side.png", &p.side)] {
                        crate::cadimage::write_png(&out.join(n), i, None).expect("write preview");
                    }
                    println!("{}", serde_json::json!({"top": p.top_bounds, "side": p.side_bounds}));
                    ExitCode::SUCCESS
                }
                Ok(_) => ExitCode::FAILURE,
                Err(e) => {
                    eprintln!("Error: {e}");
                    ExitCode::FAILURE
                }
            }
        }
        Some("export") if args.len() >= 3 && matches!(args[1].as_str(), "macro" | "images" | "dxf" | "ifc") => {
            let toml = PathBuf::from(&args[2]);
            let out = args.iter().position(|a| a == "-o" || a == "--output").map(|i| PathBuf::from(&args[i + 1]));
            if args[1] == "dxf" {
                let split = !args.iter().any(|a| a == "--no-split");
                finish(crate::commands::export_dxf(&toml, out.as_deref(), split, &crate::commands::resources_dir()))
            } else if args[1] == "ifc" {
                finish(crate::commands::export_ifc(&toml, out.as_deref()))
            } else if args[1] == "macro" {
                let res = crate::commands::resources_dir();
                finish(crate::commands::export_macro(&toml, out.as_deref(), &res))
            } else {
                finish(crate::commands::export_images(&toml, out.as_deref()))
            }
        }
        Some("export") if args.len() >= 3 && args[1] == "web" => {
            let toml = PathBuf::from(&args[2]);
            let opt = |names: &[&str]| args.iter().position(|a| names.contains(&a.as_str())).and_then(|i| args.get(i + 1));
            let out = opt(&["-o", "--output"]).map(PathBuf::from);
            match opt(&["--code"]) {
                Some(code) => finish(crate::pano::commands::export_web(&toml, code, out.as_deref())),
                None => {
                    eprintln!("Error: --code is required (the export folder is named YYYY-MM-DD_<code>)");
                    ExitCode::from(2)
                }
            }
        }
        Some("pano") if (args.len() == 3 || (args.len() == 5 && matches!(args[3].as_str(), "-o" | "--output"))) && args[1] == "import" => {
            let root = args.get(4).map(PathBuf::from);
            finish(crate::pano::commands::import(&PathBuf::from(&args[2]), root.as_deref()).map(|o| (o, vec![])))
        }
        Some("derive-templates") if args.len() == 5 => {
            let nd: f64 = args[4].parse().expect("north_deg");
            let ((plan, other), warnings) = crate::template_svg::derive_page_templates(
                &PathBuf::from(&args[1]), &PathBuf::from(&args[2]), &args[3], nd);
            println!("{}", serde_json::json!({"plan": plan, "other": other, "warnings": warnings}));
            ExitCode::SUCCESS
        }
        Some("_resize") if args.len() == 6 => {
            // test hook: <in.png> <out.png> <w> <h> box|lanczos|downsample
            let (im, _) = crate::cadimage::read_png(&PathBuf::from(&args[1])).expect("read");
            let (w, h): (usize, usize) = (args[3].parse().unwrap(), args[4].parse().unwrap());
            let out = match args[5].as_str() {
                "box" => crate::cadimage::resize(&im, w, h, crate::cadimage::Filter::Box),
                "lanczos" => crate::cadimage::resize(&im, w, h, crate::cadimage::Filter::Lanczos),
                _ => crate::cadimage::downsample(&im, w, h),
            };
            crate::cadimage::write_png(&PathBuf::from(&args[2]), &out, None).expect("write");
            ExitCode::SUCCESS
        }
        Some("_cad-tiles") => {
            // test hook: stdin {"img": placement, "tile": bool} -> {"tiles", "warnings"}
            let mut text = String::new();
            std::io::stdin().read_to_string(&mut text).unwrap();
            let q: serde_json::Value = serde_json::from_str(&text).unwrap();
            let mut warnings = Vec::new();
            match crate::cadimage::compute_image_tiles(&q["img"], &mut warnings, q["tile"].as_bool().unwrap()) {
                Ok(t) => {
                    println!("{}", serde_json::json!({"tiles": t, "warnings": warnings}));
                    ExitCode::SUCCESS
                }
                Err(e) => {
                    eprintln!("{e}");
                    ExitCode::from(1)
                }
            }
        }
        Some("_render-xray") => {
            // test hook: stdin spec JSON -> PNG + bounds JSON (projection.generate_xray)
            let mut text = String::new();
            std::io::stdin().read_to_string(&mut text).unwrap();
            let q: serde_json::Value = serde_json::from_str(&text).unwrap();
            let p = PathBuf::from(q["cloud"].as_str().unwrap());
            let cloud = match p.extension().and_then(|e| e.to_str()).map(str::to_lowercase).as_deref() {
                Some("e57") => crate::clouds::load_e57(&p),
                _ => crate::clouds::load_las(&p),
            }
            .expect("load cloud");
            let v3 = |k: &str| -> [f64; 3] {
                let a = q[k].as_array().unwrap();
                [a[0].as_f64().unwrap(), a[1].as_f64().unwrap(), a[2].as_f64().unwrap()]
            };
            let f = |k: &str| q[k].as_f64().unwrap();
            let v_clip = q["v_clip"].as_array().map(|a| (a[0].as_f64().unwrap(), a[1].as_f64().unwrap()));
            let (tr, dk) = (q["transparent"].as_bool().unwrap(), q["dark"].as_bool().unwrap());
            let res = if q["mode"].as_str() == Some("surface") {
                // optional per-point source tags: split the cloud in two halves
                let n = cloud.xyz.len() / 3;
                let src: Option<Vec<u16>> = q["split_sources"].as_bool().unwrap_or(false).then(|| (0..n).map(|i| (i * 2 / n.max(1)) as u16).collect());
                let ov: Vec<(u16, usize)> = q["overrides"].as_array().map(|a| a.iter().map(|p| (p[0].as_u64().unwrap() as u16, p[1].as_u64().unwrap() as usize)).collect()).unwrap_or_default();
                let colours = if q["no_colour"].as_bool().unwrap_or(false) { None } else { cloud.rgb.as_deref() };
                crate::render::generate_surface(
                    &cloud.xyz, colours, &v3("origin"), &v3("u"), &v3("v"), &v3("n"), f("cell"), f("w_min"), f("w_max"),
                    q["point_size"].as_u64().unwrap() as usize, f("padding"), f("clip"), q["auto_cell"].as_bool().unwrap(),
                    src.as_deref(), &ov, tr, dk, 0,
                )
            } else if let Some(rs) = q["regions"].as_array() {
                let regions: Vec<crate::render::Region> = rs.iter().map(|r| {
                    let g = |i: usize| r[i].as_f64().unwrap();
                    (g(0), g(1), g(2), g(3), g(4), g(5), g(6))
                }).collect();
                crate::render::generate_xray_plan_regions(
                    &cloud.xyz, f("w_min"), f("w_max"), &regions, f("cell"),
                    q["layers"].as_u64().unwrap() as usize, f("padding"), f("clip"), tr, dk, 0,
                )
            } else {
                crate::render::generate_xray(
                    &cloud.xyz, &v3("origin"), &v3("u"), &v3("v"), &v3("n"), f("cell"), f("w_min"), f("w_max"),
                    q["layers"].as_u64().unwrap() as usize, f("padding"), f("clip"), v_clip, tr, dk, 0,
                )
            };
            let res = res.map(|mut r| {
                if let Some(cut) = q["cut"].as_array() {
                    let (hw, ps) = (cut[0].as_f64().unwrap(), cut[1].as_u64().unwrap() as usize);
                    let g = &r.grid;
                    let (um, vm, cs) = (g.u_min, g.v_min, g.cell);
                    crate::render::overlay_section_cut(&mut r.img, &cloud.xyz, &v3("origin"), &v3("u"), &v3("v"), &v3("n"), um, vm, cs, hw, ps, dk);
                }
                r
            });
            match res {
                Ok(r) => {
                    crate::cadimage::write_png(&PathBuf::from(q["out"].as_str().unwrap()), &r.img, None).unwrap();
                    let g = r.grid;
                    println!("{}", serde_json::json!([g.u_min, g.u_max, g.v_min, g.v_max, g.cell, g.n_cols, g.n_rows]));
                    ExitCode::SUCCESS
                }
                Err(e) => {
                    eprintln!("{e}");
                    ExitCode::from(1)
                }
            }
        }
        Some("_repr") => {
            // test hook: f64 bit patterns (hex) per line -> Python repr()
            let mut text = String::new();
            std::io::stdin().read_to_string(&mut text).unwrap();
            for line in text.lines() {
                let f = f64::from_bits(u64::from_str_radix(line.trim(), 16).unwrap());
                println!("{}", crate::pyval::py_float_repr(f));
            }
            ExitCode::SUCCESS
        }
        Some("_hypot") => {
            // test hook: "x y" per line -> "<py_hypot bits> <libm hypot bits>"
            let mut text = String::new();
            std::io::stdin().read_to_string(&mut text).unwrap();
            for line in text.lines() {
                let mut it = line.split_whitespace().map(|t| f64::from_bits(u64::from_str_radix(t, 16).unwrap()));
                let (x, y) = (it.next().unwrap(), it.next().unwrap());
                println!("{:016x} {:016x}", crate::layout::py_hypot(x, y).to_bits(), x.hypot(y).to_bits());
            }
            ExitCode::SUCCESS
        }
        None | Some("--help" | "-h" | "help") => {
            print!("{HELP}");
            ExitCode::SUCCESS
        }
        Some("--version" | "-V") => {
            println!("ScanArc toolkit {}", env!("CARGO_PKG_VERSION"));
            ExitCode::SUCCESS
        }
        _ => {
            eprintln!("usage: c2s dump-project <project.toml> | dump-layout <sections.json> | tile-geometry");
            eprintln!("(cloud2section --help lists the everyday commands)");
            ExitCode::from(2)
        }
    }
}
