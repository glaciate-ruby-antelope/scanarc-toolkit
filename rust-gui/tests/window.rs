//! The whole window, driven headless with simulated input. Set
//! C2S_SHOTS=<folder> to also save screenshots (needs a graphics driver).

use c2s::state::Kind;
use c2s_gui::app::{Act, App};
use c2s_gui::canvas::{Key, View};
use c2s_gui::config::Config;
use c2s_gui::proc::Cli;
use c2s_gui::theme::SystemTheme;
use eframe::egui;
use egui_kittest::kittest::Queryable;
use egui_kittest::Harness;
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant};

const ROOT: &str = concat!(env!("CARGO_MANIFEST_DIR"), "/..");

fn harness<'a>() -> Harness<'a, App> {
    let b = Harness::<App>::builder().with_size([1300.0, 840.0]).with_max_steps(200);
    let b = if std::env::var_os("C2S_SHOTS").is_some() { b.wgpu() } else { b };
    b.build_eframe(|cc| {
        cc.egui_ctx.add_font_provider(std::sync::Arc::new(egui_system_font_provider::SystemFontProvider::new()));
        let mut app = App::new(&cc.egui_ctx, Config::in_memory(), SystemTheme::fixed(false));
        app.cli = Cli(PathBuf::from(ROOT).join("rust-cli/target/release/c2s"), vec![]);
        app
    })
}

fn shot(h: &mut Harness<App>, name: &str) {
    if let Some(d) = std::env::var_os("C2S_SHOTS") {
        h.run_steps(3);
        h.render().expect("render").save(PathBuf::from(d).join(format!("{name}.png"))).expect("save");
    }
}

fn until(h: &mut Harness<App>, secs: u64, what: &str, f: impl Fn(&App) -> bool) {
    let end = Instant::now() + Duration::from_secs(secs);
    while !f(h.state()) {
        assert!(Instant::now() < end, "timed out: {what}\n{}", h.state().log.text);
        std::thread::sleep(Duration::from_millis(30));
        h.run_steps(1);
    }
    h.run_steps(2);
}

fn roof() -> Option<PathBuf> {
    let p = PathBuf::from(ROOT).join("TestProject/Roof - Photogrammetry.laz").canonicalize().ok()?;
    Some(p)
}

fn project(dir: &Path, extra: &str) -> PathBuf {
    let cloud = roof().expect("TestProject");
    let p = dir.join("House.toml");
    let text = format!(
        "[project]\nname = 'House'\noutput_dir = 'sections'\ncell_size = 0.02\ntransparent_background = true\npage_template = '<built-in>'\n\n\
         [[clouds]]\nname = 'roof'\npath = '{}'\n\n{extra}",
        cloud.display()
    );
    std::fs::write(&p, text).unwrap();
    p
}

const ELEMENTS: &str = "[[facades]]\nname = 'Nord'\npoints = [[10.0, 14.0], [-10.0, 14.0]]\nrender_mode = 'surface'\ninclude_layout = true\n\n\
    [[sections]]\nname = 'A - A'\npoints = [[0.0, -9.0], [0.0, 13.0]]\ninclude_layout = true\n\n\
    [[plans]]\nname = 'Dach'\nz_bottom = 5.0\nz_top = 10.0\ncut_z = 7.0\ninclude_layout = true\nbuilding = 'Haupthaus'\n\n\
    [[plans.regions]]\nname = 'Anbau'\npoints = [[-4.0, -4.0], [4.0, 5.0]]\nz_bottom = 6.0\nz_top = 8.0\nangle_deg = 20.0\ncut_z = 7.5\n";

#[test]
fn empty_window() {
    let mut h = harness();
    h.run_steps(5);
    h.get_by_label("Add point cloud");
    h.get_by_label("Elevation");
    shot(&mut h, "1_empty");
}

#[test]
fn open_render_and_export() {
    if roof().is_none() {
        eprintln!("TestProject not present -- skipped");
        return;
    }
    let dir = tempfile::tempdir().unwrap();
    let toml = project(dir.path(), ELEMENTS);
    let mut h = harness();
    h.state_mut().load_project(&toml);
    until(&mut h, 60, "preview", |a| a.loader.is_none() && a.top.has_image());
    shot(&mut h, "2_loaded");
    h.state_mut().select(Key::Item(Kind::Section, 0), false);
    h.run_steps(3);
    assert_eq!(h.state().tab, View::Top);
    shot(&mut h, "3_section");
    h.state_mut().select(Key::Item(Kind::Plan, 0), false);
    h.run_steps(3);
    shot(&mut h, "3a_plan_cut");
    h.state_mut().select(Key::Region(0, 0), false);
    h.run_steps(3);
    shot(&mut h, "4_region_side");
    h.state_mut().show_tab(View::Top);
    h.run_steps(3);
    shot(&mut h, "5_region_top");

    // the queue renders everything by itself
    until(&mut h, 60, "background render", |a| a.job.is_none() && a.s.dirty.is_empty() && a.s.inflight.is_empty());
    assert!(h.state().s.stale_names().is_empty(), "{}", h.state().log.text);
    for f in ["200 Nord.png", "300 A - A.png", "100 Dach.png", "preview_top.png", "preview_meta.json"] {
        assert!(dir.path().join("sections").join(f).is_file(), "{f}");
    }
    use c2s_gui::app::Export;
    for (k, f) in [(Export::Macro, "House.FCMacro"), (Export::Dxf, "House.dxf"), (Export::Ifc, "House.ifc"), (Export::Images, "House_images")] {
        h.state_mut().act(Act::Export(k));
        until(&mut h, 30, f, |a| a.job.is_none());
        assert!(h.state().dialogs.is_empty(), "{}", h.state().dialogs[0].text);
        assert!(dir.path().join(f).exists(), "{f}\n{}", h.state().log.text);
    }
    h.state_mut().show_log = true;
    shot(&mut h, "6_log");
    h.state_mut().show_log = false;
    h.state_mut().open_settings();
    h.state_mut().settings.as_mut().unwrap().tab = 3;
    shot(&mut h, "7_settings");
    h.state_mut().settings = None;

    // reopening uses the cached preview: no loading, nothing to render
    h.state_mut().load_project(&toml);
    assert!(h.state().loader.is_none() && h.state().top.has_image() && h.state().s.dirty.is_empty());
    h.state_mut().cfg.appearance = c2s_gui::config::Appearance::Dark;
    h.state_mut().show_tab(View::Top);
    shot(&mut h, "8_dark");
    h.state_mut().toggle_align();
    h.state_mut().align_to(15.0);
    shot(&mut h, "9_align");
}

fn drag(h: &mut Harness<App>, a: egui::Pos2, b: egui::Pos2) {
    h.hover_at(a);
    h.run_steps(1);
    h.drag_at(a);
    h.run_steps(1);
    for i in 1..=5 {
        h.hover_at(a + (b - a) * (i as f32 / 5.0));
        h.run_steps(1);
    }
    h.drop_at(b);
    h.run_steps(2);
}

#[test]
fn draw_drag_undo_with_the_mouse() {
    if roof().is_none() {
        return;
    }
    let dir = tempfile::tempdir().unwrap();
    let toml = project(dir.path(), "");
    let mut h = harness();
    h.state_mut().load_project(&toml);
    until(&mut h, 60, "preview", |a| a.loader.is_none() && a.top.has_image());

    h.get_by_label("Plan").click();
    h.run_steps(3);
    h.get_by_label("Add facade").click();
    h.run_steps(3);
    drag(&mut h, egui::pos2(450.0, 300.0), egui::pos2(850.0, 300.0));
    assert_eq!(h.state().s.state.facades.len(), 1);
    let f = h.state().s.state.facades[0].clone();
    assert!(f.p2[0] > f.p1[0] + 1.0 && (f.p1[1] - f.p2[1]).abs() < 0.2, "{:?} {:?}", f.p1, f.p2);
    assert_eq!((f.render_mode.as_deref(), f.include_layout), (Some("surface"), true));
    assert_eq!(h.state().primary(), Some(Key::Item(Kind::Facade, 0)));
    assert!(h.state().s.dirty.contains("new_facade") && h.state().unsaved);

    // drag the right end point upwards (screen) = +Y (world)
    drag(&mut h, egui::pos2(850.0, 300.0), egui::pos2(850.0, 200.0));
    let g = h.state().s.state.facades[0].clone();
    assert!(g.p2[1] > f.p2[1] + 0.5 && (g.p1[0] - f.p1[0]).abs() < 1e-9, "{:?} {:?}", g.p1, g.p2);

    // undo waits for the edits to settle, then steps back one at a time
    std::thread::sleep(Duration::from_millis(600));
    h.run_steps(2);
    h.state_mut().undo();
    assert!(h.state().s.state.facades.is_empty());
    h.state_mut().redo();
    assert_eq!(h.state().s.state.facades.len(), 1);

    // a plan band in the elevation view
    h.get_by_label("Elevation").click();
    h.run_steps(3);
    h.get_by_label("Add plan").click();
    h.run_steps(3);
    drag(&mut h, egui::pos2(800.0, 350.0), egui::pos2(820.0, 450.0));
    assert_eq!(h.state().s.state.plans.len(), 1);
    let p = h.state().s.state.plans[0].clone();
    assert!(p.z_top > p.z_bottom + 0.05);
    // a new plan's cut line starts halfway; drag it up (screen) = higher
    assert_eq!(p.cut_z, Some((p.z_bottom + p.z_top) / 2.0));
    drag(&mut h, egui::pos2(600.0, 400.0), egui::pos2(600.0, 385.0));
    let q = h.state().s.state.plans[0].clone();
    let c = q.cut_z.unwrap();
    assert!(c > p.cut_z.unwrap() + 0.05 && c <= q.z_top && (q.z_bottom, q.z_top) == (p.z_bottom, p.z_top), "{q:?}");
    // never above the ceiling
    drag(&mut h, egui::pos2(600.0, 385.0), egui::pos2(600.0, 150.0));
    assert_eq!(h.state().s.state.plans[0].cut_z, Some(q.z_top));
    shot(&mut h, "10a_cut_line");
    h.get_by_label("Add region").click();
    h.run_steps(3);
    assert_eq!(h.state().tab, View::Top);
    drag(&mut h, egui::pos2(700.0, 300.0), egui::pos2(850.0, 400.0));
    assert_eq!(h.state().s.state.plans[0].regions.len(), 1);
    assert_eq!(h.state().primary(), Some(Key::Region(0, 0)));
    shot(&mut h, "10_drawn");

    // Delete asks first
    h.key_press(egui::Key::Delete);
    h.run_steps(3);
    assert_eq!(h.state().dialogs.len(), 1);
    shot(&mut h, "11_delete");
    h.get_by_label("Cancel").click();
    h.run_steps(3);
    assert!(h.state().dialogs.is_empty() && h.state().s.state.plans[0].regions.len() == 1);
    h.key_press(egui::Key::Delete);
    h.run_steps(3);
    h.get_by_role_and_label(egui::accesskit::Role::Button, "Delete").click();
    h.run_steps(3);
    assert!(h.state().s.state.plans[0].regions.is_empty());
}

#[test]
fn wheel_zooms_trackpad_pans() {
    if roof().is_none() {
        return;
    }
    let dir = tempfile::tempdir().unwrap();
    let toml = project(dir.path(), ELEMENTS);
    let mut h = harness();
    h.state_mut().load_project(&toml);
    until(&mut h, 60, "preview", |a| a.loader.is_none() && a.top.has_image());
    h.state_mut().show_tab(View::Top);
    h.run_steps(3);
    let at = egui::pos2(900.0, 400.0);
    let wheel = |unit, delta, m| egui::Event::MouseWheel {
        unit, delta, modifiers: m, phase: egui::TouchPhase::Move, source: egui::MouseWheelSource::Unknown,
    };
    h.hover_at(at);
    h.run_steps(1);
    let (z0, c0) = h.state().top.view();
    h.event(wheel(egui::MouseWheelUnit::Line, egui::vec2(0.0, 1.0), egui::Modifiers::NONE));
    h.run_steps(2);
    let (z1, _) = h.state().top.view();
    assert!((z1 / z0 - 1.15).abs() < 0.01, "{z0} {z1}");
    h.event(wheel(egui::MouseWheelUnit::Point, egui::vec2(30.0, 20.0), egui::Modifiers::NONE));
    h.run_steps(2);
    let (z2, c2) = h.state().top.view();
    assert!(z2 == z1 && c2 != c0);
    for _ in 0..100 {
        h.event(wheel(egui::MouseWheelUnit::Line, egui::vec2(0.0, -5.0), egui::Modifiers::NONE));
    }
    h.run_steps(2);
    assert!((h.state().top.view().0 / z0 - 0.15).abs() < 0.01, "zoom-out is clamped");
}

#[test]
fn unsaved_changes_are_never_lost_silently() {
    let dir = tempfile::tempdir().unwrap();
    let (a, b) = (dir.path().join("a.toml"), dir.path().join("b.toml"));
    for p in [&a, &b] {
        std::fs::write(p, "[project]\nname = 'x'\n").unwrap();
    }
    let mut h = harness();
    h.state_mut().load_project(&a);
    h.state_mut().s.state.project.project_title = "edited".into();
    h.state_mut().mark_dirty();
    h.state_mut().act(Act::OpenPath(b.clone()));
    h.run_steps(3);
    assert_eq!(h.state().s.toml_path.as_ref(), Some(&a), "nothing happens before the answer");
    h.get_by_label("Cancel").click();
    h.run_steps(3);
    assert!(h.state().unsaved && h.state().s.toml_path.as_ref() == Some(&a));
    h.state_mut().act(Act::OpenPath(b.clone()));
    h.run_steps(3);
    h.get_by_label("Save").click();
    h.run_steps(3);
    assert_eq!(h.state().s.toml_path.as_ref(), Some(&b));
    assert!(std::fs::read_to_string(&a).unwrap().contains("edited"));

    // quitting too
    h.state_mut().mark_dirty();
    h.state_mut().act(Act::Quit);
    h.run_steps(3);
    assert!(!h.state().quitting);
    h.get_by_label("Discard").click();
    h.run_steps(3);
    assert!(h.state().quitting);
}

/// Looking at something must never change it (the panel once clamped every
/// coordinate beyond ±99999 and saved that).
#[test]
fn showing_values_never_changes_them() {
    let dir = tempfile::tempdir().unwrap();
    let p = dir.path().join("x.toml");
    std::fs::write(&p, "[project]\nname = 'x'\ndrawn_date = '01/01/2026'\nnorth_deg = 725.123\norigin_e = 2730552.123\norigin_n = 1182468.456\n\n\
        [[facades]]\nname = 'N'\npoints = [[389321.12345, -48776.98765], [389328.0, 1234567.8912]]\n\n\
        [[sections]]\nname = 'A - A'\npoints = [[-3000000.5, 0.123456], [1.0, 2.0]]\nw_front = 123456.789\nw_back = -5.4321\ncut_point_size = 20000\n\n\
        [[plans]]\nname = 'EG'\nz_bottom = 1523.4567\nz_top = 98765.4321\n\n\
        [[plans.regions]]\nname = 'r'\npoints = [[389316.96471, -48776.18312], [389328.5, -48765.5]]\nz_bottom = -4000.123\nz_top = 5000.9876\nangle_deg = 400.12345\n").unwrap();
    let mut h = harness();
    h.state_mut().load_project(&p);
    h.run_steps(3);
    h.state_mut().s.dirty.clear();
    h.state_mut().unsaved = false;
    let before = h.state().s.state.clone();
    for k in [Key::Item(Kind::Facade, 0), Key::Item(Kind::Section, 0), Key::Item(Kind::Plan, 0), Key::Region(0, 0)] {
        for tab in [View::Top, View::Side] {
            h.state_mut().select(k, true);
            h.state_mut().show_tab(tab);
            h.run_steps(4);
        }
        // click into the first number and out again
        let fields: Vec<_> = h.query_all_by_role(egui::accesskit::Role::SpinButton).map(|n| n.rect().center()).collect();
        assert!(!fields.is_empty());
        for c in fields {
            h.drag_at(c);
            h.drop_at(c);
            h.run_steps(3);
            h.key_press(egui::Key::Tab);
            h.run_steps(3);
        }
        assert_eq!(h.state().s.state, before, "{k:?}");
    }
    h.state_mut().open_settings();
    for t in 0..5 {
        h.state_mut().settings.as_mut().unwrap().tab = t;
        h.run_steps(3);
    }
    h.state_mut().save_settings();
    h.run_steps(3);
    let a = h.state();
    assert_eq!(a.s.state.project.north_deg, 725.123);
    assert_eq!((&a.s.state.facades, &a.s.state.sections, &a.s.state.plans), (&before.facades, &before.sections, &before.plans));
}

/// An element without points doesn't hold up the exports, and nothing is
/// rendered again when nothing changed.
#[test]
fn exports_one_after_another() {
    if roof().is_none() {
        return;
    }
    use c2s_gui::app::Export;
    let dir = tempfile::tempdir().unwrap();
    let toml = project(dir.path(), &format!("{ELEMENTS}\n[[facades]]\nname = 'Nowhere'\npoints = [[900.0, 900.0], [950.0, 900.0]]\n"));
    let mut h = harness();
    h.state_mut().load_project(&toml);
    until(&mut h, 60, "preview", |a| a.loader.is_none() && a.top.has_image());
    // the first export renders by itself, without a question
    h.state_mut().act(Act::Export(Export::Macro));
    assert!(h.state().dialogs.is_empty());
    until(&mut h, 60, "macro", |a| a.job.is_none() && a.s.inflight.is_empty() && a.log.text.contains("Export done"));
    let runs = |a: &App| a.log.text.matches("cloud2section run").count();
    let n = runs(h.state());
    for (k, f) in [(Export::Ifc, "House.ifc"), (Export::Dxf, "House.dxf"), (Export::Macro, "House.FCMacro")] {
        h.state_mut().act(Act::Export(k));
        until(&mut h, 30, f, |a| a.job.is_none());
        assert!(dir.path().join(f).exists() && h.state().dialogs.is_empty());
    }
    assert_eq!(runs(h.state()), n, "nothing changed, so nothing may render again\n{}", h.state().log.text);
    // all done: the Activity panel says what was exported and where
    let placed: Vec<String> = h.state().finished.iter().filter_map(|d| d.place.clone()).collect();
    assert!(["House.ifc", "House.dxf", "House.FCMacro"].iter().all(|f| placed.iter().any(|p| p == f)), "{placed:?}");
    h.state_mut().show_activity = true;
    shot(&mut h, "12a_activity_done");
    h.state_mut().show_activity = false;
    let a = h.state();
    assert!(a.s.is_empty_element(&a.s.state.facades[1]) && a.log.text.contains("No scan points at Nowhere"));
    shot(&mut h, "12_no_points");
    // moving it onto the scan gives it a new chance
    h.state_mut().edit(Kind::Facade, 1, |e| (e.p1, e.p2) = ([10.0, -9.0], [-10.0, -9.0]));
    assert!(h.state().s.stale_names().contains("Nowhere"));
}

fn lv95_cloud(dir: &Path) -> PathBuf {
    let p = dir.join("lv95.las");
    let mut b = las::Builder::from((1, 2));
    b.transforms = las::Vector {
        x: las::Transform { scale: 0.001, offset: 2730000.0 },
        y: las::Transform { scale: 0.001, offset: 1182000.0 },
        z: las::Transform { scale: 0.001, offset: 0.0 },
    };
    let mut w = las::Writer::from_path(&p, b.into_header().unwrap()).unwrap();
    for i in 0..40_000 {
        let (a, c) = ((i % 200) as f64 * 0.1, (i / 200) as f64 * 0.15);
        w.write_point(las::Point { x: 2730542.0 + a, y: 1182453.0 + c, z: 800.0 + (i % 7) as f64, ..Default::default() }).unwrap();
    }
    w.close().unwrap();
    p
}

/// The user's case: a local zero 390 km from the scan.
#[test]
fn a_far_local_zero_is_explained_and_fixed() {
    let dir = tempfile::tempdir().unwrap();
    lv95_cloud(dir.path());
    let p = dir.path().join("p.toml");
    std::fs::write(&p, "[project]\nname = 'p'\norigin_e = 2341231.0\norigin_n = 1231231.0\norigin_elevation = 800.0\n\n\
        [[clouds]]\nname = 'c'\npath = 'lv95.las'\n\n[[plans]]\nname = 'EG'\nz_bottom = 0.0\nz_top = 5.0\n").unwrap();
    let mut h = harness();
    h.state_mut().load_project(&p);
    h.run_steps(3);
    assert!(h.state().loader.is_none() && !h.state().top.has_image());
    let text = h.state().dialogs[0].text.clone();
    assert!(text.contains("km away") && text.contains("E 2730552"), "{text}");
    // the command line refuses too
    let o = std::process::Command::new(&h.state().cli.0).args(["run", p.to_str().unwrap()]).output().unwrap();
    assert!(!o.status.success() && String::from_utf8_lossy(&o.stderr).contains("km away"));
    shot(&mut h, "13_far_zero");
    h.get_by_label("Open Site settings").click();
    h.run_steps(4);
    shot(&mut h, "14_site");
    h.get_by_label("Use the middle of the scan").click();
    h.run_steps(3);
    h.get_by_label("Save").click();
    h.run_steps(2);
    until(&mut h, 30, "preview", |a| a.loader.is_none() && a.top.has_image());
    assert_eq!(h.state().s.state.project.origin_e, Some(2730552.0));
    until(&mut h, 30, "render", |a| a.job.is_none() && a.s.dirty.is_empty() && a.s.inflight.is_empty());
    assert!(dir.path().join("sections/900 EG.png").is_file(), "{}", h.state().log.text);
    // the align handle is on the building and turns the preview in place
    h.state_mut().toggle_align();
    h.state_mut().align_to(20.0);
    h.run_steps(3);
    shot(&mut h, "15_align_lv95");
}

fn choose(h: &mut Harness<App>, p: &Path) {
    let p = p.to_path_buf();
    h.state_mut().file_dialog = Box::new(move |_| {
        let (tx, rx) = std::sync::mpsc::channel();
        tx.send(Some(vec![p.clone()])).unwrap();
        rx
    });
}

fn files(d: &Path) -> Vec<(String, Vec<u8>)> {
    let mut v: Vec<_> = std::fs::read_dir(d).unwrap().flatten().filter(|e| e.path().is_file())
        .map(|e| (e.file_name().to_string_lossy().into_owned(), std::fs::read(e.path()).unwrap())).collect();
    v.sort();
    v
}

/// A copy in the same folder once rendered into the original's images.
#[test]
fn save_as_never_touches_the_original() {
    if roof().is_none() {
        eprintln!("TestProject not present -- skipped");
        return;
    }
    let idle = |a: &App| a.loader.is_none() && a.job.is_none() && a.s.dirty.is_empty() && a.s.inflight.is_empty();
    let dir = tempfile::tempdir().unwrap();
    let toml = project(dir.path(), ELEMENTS);
    let mut h = harness();
    h.state_mut().load_project(&toml);
    until(&mut h, 60, "original", idle);
    h.state_mut().export(c2s_gui::app::Export::Macro);
    until(&mut h, 60, "macro", |a| idle(a) && dir.path().join("House.FCMacro").is_file());
    let original = (files(&dir.path().join("sections")), std::fs::read(&toml).unwrap(), std::fs::read(dir.path().join("House.FCMacro")).unwrap());

    h.state_mut().edit(Kind::Plan, 0, |e| e.z_bottom = 5.5);
    choose(&mut h, &dir.path().join("Copy"));
    h.state_mut().act(Act::SaveAs);
    h.run_steps(3);
    assert_eq!(h.state().s.toml_path, Some(dir.path().join("Copy.toml")));
    assert_eq!(h.state().s.state.project.output_dir, "Copy ScanArc toolkit/Renders");
    assert_eq!(h.state().s.state.project.files, "Copy ScanArc toolkit");
    assert_eq!(h.state().s.state.project.name, "Copy");
    until(&mut h, 60, "copy", idle);
    assert!(h.state().s.stale_names().is_empty());
    h.state_mut().export(c2s_gui::app::Export::Macro);
    until(&mut h, 60, "macro", |a| idle(a) && dir.path().join("Copy ScanArc toolkit/CAD/Copy.FCMacro").is_file());
    // undo takes back the edit, not the new folder
    h.state_mut().undo();
    assert_eq!(h.state().s.state.plans[0].z_bottom, 5.0);
    assert_eq!(h.state().s.state.project.output_dir, "Copy ScanArc toolkit/Renders");
    assert_eq!(h.state().s.state.project.files, "Copy ScanArc toolkit");
    h.state_mut().act(Act::Save(None));
    until(&mut h, 60, "undone", idle);
    let now = (files(&dir.path().join("sections")), std::fs::read(&toml).unwrap(), std::fs::read(dir.path().join("House.FCMacro")).unwrap());
    assert!(now == original, "the original changed");

    // saving under its own name changes nothing
    choose(&mut h, &dir.path().join("Copy.toml"));
    h.state_mut().act(Act::SaveAs);
    h.run_steps(3);
    assert_eq!(h.state().s.state.project.output_dir, "Copy ScanArc toolkit/Renders");

    // a copy in another folder finds its clouds
    let other = dir.path().join("other");
    std::fs::create_dir(&other).unwrap();
    choose(&mut h, &other.join("Copy.toml"));
    h.state_mut().act(Act::SaveAs);
    h.run_steps(3);
    assert!(h.state().s.missing_clouds().is_empty());
    assert_eq!(h.state().s.output_dir(), Some(other.join("Copy ScanArc toolkit/Renders")));

    // a new project beside them
    choose(&mut h, &dir.path().join("New.toml"));
    h.state_mut().act(Act::New);
    h.run_steps(3);
    assert_eq!(h.state().s.state.project.output_dir, "New ScanArc toolkit/Renders");
}

/// Two project files that already share a folder: the second is asked first.
#[test]
fn a_shared_images_folder_is_noticed() {
    let dir = tempfile::tempdir().unwrap();
    let (a, b) = (dir.path().join("a.toml"), dir.path().join("b.toml"));
    for p in [&a, &b] {
        std::fs::write(p, "[project]\nname = 'x'\noutput_dir = 'sections'\n").unwrap();
    }
    let mut h = harness();
    h.state_mut().load_project(&b);
    h.run_steps(3);
    assert!(h.state().dialogs.is_empty(), "no images yet");
    std::fs::create_dir(dir.path().join("sections")).unwrap();
    std::fs::write(dir.path().join("sections/sections.json"), "{\"images\": []}").unwrap();
    h.state_mut().load_project(&b);
    h.run_steps(3);
    assert!(h.state().dialogs[0].text.contains("a.toml"));
    h.get_by_label("Own folder").click();
    h.run_steps(3);
    let p = &h.state().s.state.project;
    assert_eq!((p.output_dir.as_str(), p.name.as_str()), ("b ScanArc toolkit/Renders", "b"));
    assert!(std::fs::read_to_string(&b).unwrap().contains("b ScanArc toolkit/Renders"));
    h.state_mut().load_project(&b);
    h.run_steps(3);
    assert!(h.state().dialogs.is_empty());
}

/// An old project (renders in `sections`, macro beside the TOML) moves into
/// "<stem> ScanArc toolkit" on its next save; the .FCStd stays.
#[test]
fn an_old_project_moves_into_its_folder_on_save() {
    let dir = tempfile::tempdir().unwrap();
    let toml = dir.path().join("Haus.toml");
    std::fs::write(&toml, "[project]\nname = 'Haus'\noutput_dir = 'sections'\n").unwrap();
    std::fs::create_dir(dir.path().join("sections")).unwrap();
    std::fs::write(dir.path().join("sections/200 Nord.png"), "png").unwrap();
    std::fs::write(dir.path().join("Haus.FCMacro"), "m").unwrap();
    std::fs::write(dir.path().join("Haus.FCStd"), "traced").unwrap();
    let mut h = harness();
    h.state_mut().load_project(&toml);
    h.run_steps(3);
    h.state_mut().act(Act::Save(None));
    h.run_steps(3);
    let root = dir.path().join("Haus ScanArc toolkit");
    assert!(root.join("Renders/200 Nord.png").is_file());
    assert!(root.join("CAD/Haus.FCMacro").is_file());
    assert!(dir.path().join("Haus.FCStd").is_file(), "the traced drawing stays");
    let text = std::fs::read_to_string(&toml).unwrap();
    assert!(text.contains("Haus ScanArc toolkit/Renders") && text.contains("files"), "{text}");
    assert_eq!(h.state().dialogs.front().map(|d| d.title.as_str()), Some("Project files moved"));
}

/// Projects from before the rename keep their "<stem> Cloud Viewer" folder:
/// the TOML stores its name, nothing moves on save.
#[test]
fn a_folder_from_before_the_rename_stays() {
    let dir = tempfile::tempdir().unwrap();
    let toml = dir.path().join("Haus.toml");
    std::fs::write(&toml, "[project]\nname = 'Haus'\nfiles = 'Haus Cloud Viewer'\noutput_dir = 'Haus Cloud Viewer/Renders'\n").unwrap();
    let old = dir.path().join("Haus Cloud Viewer");
    std::fs::create_dir_all(old.join("Renders")).unwrap();
    std::fs::write(old.join("Renders/200 Nord.png"), "png").unwrap();
    let mut h = harness();
    h.state_mut().load_project(&toml);
    h.run_steps(3);
    h.state_mut().s.state.project.drawn_by = "LC".into();
    h.state_mut().act(Act::Save(None));
    h.run_steps(3);
    assert!(old.join("Renders/200 Nord.png").is_file());
    assert!(!dir.path().join("Haus ScanArc toolkit").exists());
    let text = std::fs::read_to_string(&toml).unwrap();
    assert!(text.contains("'Haus Cloud Viewer'") && text.contains("Haus Cloud Viewer/Renders"), "{text}");
    assert!(h.state().dialogs.is_empty());
}

/// One indicator, the same words however a render started; Process asked
/// while the preview loads waits for it (no warning dialog).
#[test]
fn background_work_reads_the_same_everywhere() {
    if roof().is_none() {
        eprintln!("TestProject not present -- skipped");
        return;
    }
    let dir = tempfile::tempdir().unwrap();
    let toml = project(dir.path(), ELEMENTS);
    let mut h = harness();
    h.state_mut().load_project(&toml);
    h.run_steps(1);
    let text = |h: &Harness<App>| h.state().activity_text().map(|t| t.0).unwrap_or_default();
    // Process while the preview loads: queued, no dialog
    if h.state().loader.is_some() {
        assert!(text(&h).starts_with("Preview"), "{}", text(&h));
        h.state_mut().act(Act::Generate(vec![]));
        assert!(h.state().dialogs.is_empty());
        assert!(h.state().pending_generate.is_some());
    }
    // that render (or the background one) reads "Rendering <element>"
    // (plain "Rendering" while the cloud is read, then the element's name)
    until(&mut h, 60, "a render", |a| a.job.as_ref().is_some_and(|j| j.run.as_ref().is_some_and(|r| !r.running().is_empty())));
    assert!(text(&h).starts_with("Rendering "), "{}", text(&h));
    let idle = |a: &App| a.loader.is_none() && a.job.is_none() && a.s.dirty.is_empty() && a.s.inflight.is_empty() && a.pending_generate.is_none();
    until(&mut h, 120, "idle", idle);
    // (this old-layout project moved into its folder on that save: a message)
    h.state_mut().dialogs.clear();
    // a background render after an edit: the same words
    h.state_mut().edit(Kind::Plan, 0, |e| e.z_bottom = 5.5);
    until(&mut h, 60, "background render", |a| a.job.as_ref().is_some_and(|j| j.run.is_some()));
    assert!(text(&h).starts_with("Rendering"), "{}", text(&h));
    assert!(!text(&h).contains(" of "), "no counter: {}", text(&h));
    // Pause freezes it where it is; Resume lets it finish
    h.state_mut().act(Act::TogglePause);
    assert!(text(&h).starts_with("Paused: Rendering"), "{}", text(&h));
    std::thread::sleep(Duration::from_millis(1500));
    h.run_steps(3);
    assert!(h.state().job.is_some(), "a paused render does not end");
    h.state_mut().act(Act::TogglePause);
    until(&mut h, 120, "idle again", idle);
    // the result stays on the right until the next task
    assert_eq!(text(&h), "Rendering done");
}

/// 360 jpgs and point clouds are never loaded together: each way asks first.
#[test]
fn jpgs_and_clouds_do_not_mix() {
    let dir = tempfile::tempdir().unwrap();
    let toml = dir.path().join("Haus.toml");
    std::fs::write(&toml, "[project]\nname = 'Haus'\n\n[[clouds]]\nname = 'scan'\npath = 'scan.laz'\n").unwrap();
    std::fs::create_dir(dir.path().join("photos")).unwrap();
    std::fs::write(dir.path().join("photos/Setup 001.jpg"), "jpg").unwrap();
    let mut h = harness();
    h.state_mut().load_project(&toml);
    h.run_steps(2);
    h.state_mut().dialogs.clear();
    h.state_mut().panoramas_chosen(&dir.path().join("photos/Setup 001.jpg"));
    assert_eq!(h.state().dialogs.front().map(|d| d.title.as_str()), Some("Open 360 photos"));
    assert!(h.state().s.state.project.panoramas.is_empty(), "nothing changes before the answer");

    // a jpg-only project: adding a cloud asks too
    let pano = dir.path().join("Photos.toml");
    std::fs::write(&pano, "[project]\nname = 'Photos'\npanoramas = 'photos'\n").unwrap();
    h.state_mut().dialogs.clear();
    h.state_mut().load_project(&pano);
    h.run_steps(2);
    h.state_mut().dialogs.clear();
    h.state_mut().act(Act::AddPaths(vec![dir.path().join("scan.laz")]));
    assert_eq!(h.state().dialogs.front().map(|d| d.title.as_str()), Some("Add point cloud"));
    assert_eq!(h.state().s.state.project.panoramas, "photos");
}

/// A file chooser that never shows up must not leave the window greyed out.
#[test]
fn a_lost_file_chooser_can_be_cancelled() {
    let mut h = harness();
    h.run_steps(2);
    let keep = std::sync::Arc::new(std::sync::Mutex::new(vec![]));
    let k = keep.clone();
    h.state_mut().file_dialog = Box::new(move |_| {
        let (tx, rx) = std::sync::mpsc::channel();
        k.lock().unwrap().push(tx); // never answers
        rx
    });
    h.state_mut().act(Act::Open);
    h.run_steps(2);
    assert!(h.state().dialog_open());
    std::thread::sleep(std::time::Duration::from_millis(2100));
    h.run_steps(3);
    h.get_by_label("Cancel").click();
    h.run_steps(2);
    assert!(!h.state().dialog_open());
}

#[test]
fn duplicate_from_the_right_click_menu() {
    let mut h = harness();
    h.run_steps(2);
    let mut e = c2s::state::Element::new("Nord");
    (e.p1, e.p2, e.include_layout) = ([0.0, 0.0], [5.0, 0.0], true);
    h.state_mut().s.add(Kind::Facade, e);
    h.run_steps(3);
    h.get_by_label("Nord").click_secondary();
    h.run_steps(3);
    shot(&mut h, "16_row_menu");
    h.get_by_label("Duplicate").click();
    h.run_steps(3);
    let f = &h.state().s.state.facades;
    assert_eq!(f.iter().map(|e| e.name.as_str()).collect::<Vec<_>>(), ["Nord", "Nord copy"]);
    assert_eq!((f[1].p2, f[1].include_layout), ([5.0, 0.0], true));
    assert_eq!(h.state().primary(), Some(Key::Item(Kind::Facade, 1)));
    assert!(h.state().s.dirty.contains("Nord copy") && h.state().unsaved);
}

#[test]
fn copy_and_paste_with_the_keyboard() {
    let mut h = harness();
    h.run_steps(2);
    let mut e = c2s::state::Element::new("Nord");
    (e.p1, e.p2) = ([0.0, 0.0], [5.0, 0.0]);
    h.state_mut().s.add(Kind::Facade, e);
    h.state_mut().select(Key::Item(Kind::Facade, 0), false);
    h.run_steps(3);
    h.event(egui::Event::Copy);
    h.run_steps(3);
    // copied as it was: a later change is not pasted
    h.state_mut().s.state.facades[0].p2 = [9.0, 0.0];
    // something else copied since: nothing is pasted
    h.event(egui::Event::Paste("other text".into()));
    h.run_steps(3);
    assert_eq!(h.state().s.state.facades.len(), 1);
    h.event(egui::Event::Paste("ScanArc toolkit elements: Nord".into()));
    h.run_steps(3);
    let f = &h.state().s.state.facades;
    assert_eq!(f.iter().map(|e| e.name.as_str()).collect::<Vec<_>>(), ["Nord", "Nord copy"]);
    assert_eq!(f[1].p2, [5.0, 0.0]);
    assert_eq!(h.state().primary(), Some(Key::Item(Kind::Facade, 1)));
    assert!(h.state().s.dirty.contains("Nord copy") && h.state().unsaved);
    // pasting again makes another copy
    h.event(egui::Event::Paste("ScanArc toolkit elements: Nord".into()));
    h.run_steps(3);
    assert_eq!(h.state().s.state.facades[2].name, "Nord copy 2");
}

#[test]
fn include_layout_alone_does_not_render_again() {
    let mut h = harness();
    h.run_steps(2);
    let mut e = c2s::state::Element::new("Nord");
    (e.p1, e.p2) = ([0.0, 0.0], [5.0, 0.0]);
    h.state_mut().s.add(Kind::Facade, e);
    h.state_mut().s.dirty.clear();
    h.state_mut().select(Key::Item(Kind::Facade, 0), false);
    h.run_steps(3);
    h.state_mut().s.edit(Kind::Facade, 0, |e| e.include_layout = true);
    assert!(h.state().s.dirty.is_empty());
    h.state_mut().s.edit(Kind::Facade, 0, |e| e.p2 = [6.0, 0.0]);
    assert!(h.state().s.dirty.contains("Nord"));
}

#[test]
fn an_old_plan_gets_its_cut_line_from_one_click() {
    if roof().is_none() {
        return;
    }
    let dir = tempfile::tempdir().unwrap();
    let old = "[[plans]]\nname = 'EG'\nz_bottom = 0.0\nz_top = 3.0\n\n\
        [[plans.regions]]\nname = 'Wing'\npoints = [[-4.0, -4.0], [4.0, 5.0]]\nz_bottom = 1.0\nz_top = 2.0\n";
    let toml = project(dir.path(), old);
    let mut h = harness();
    h.state_mut().load_project(&toml);
    h.run_steps(3);
    h.state_mut().select(Key::Item(Kind::Plan, 0), false);
    h.run_steps(3);
    assert_eq!(h.state().s.state.plans[0].cut_z, None);
    h.get_by_label("Add cut line").click();
    h.run_steps(3);
    let p = &h.state().s.state.plans[0];
    assert_eq!((p.cut_z, p.regions[0].cut_z), (Some(1.5), Some(1.5)));
    assert!(h.state().unsaved);
}

#[test]
fn the_cloud_list_folds_but_never_hides_a_missing_cloud() {
    if roof().is_none() {
        return;
    }
    let dir = tempfile::tempdir().unwrap();
    let toml = project(dir.path(), "");
    let mut h = harness();
    h.state_mut().load_project(&toml);
    h.run_steps(3);
    assert!(h.query_by_label("roof").is_none(), "folded by default");
    h.get_by_label("Clouds (1)").click();
    h.run_steps(3);
    h.get_by_label("roof");
    h.get_by_label("Clouds (1)").click();
    h.run_steps(3);
    assert!(h.query_by_label("roof").is_none());

    // a missing cloud opens the list and says so in the header
    let text = std::fs::read_to_string(&toml).unwrap();
    let gone = text.replace(&roof().unwrap().display().to_string(), "/nowhere/gone.laz");
    std::fs::write(&toml, gone).unwrap();
    let mut h = harness();
    h.state_mut().load_project(&toml);
    h.run_steps(3);
    h.state_mut().dialogs.clear();
    h.run_steps(3);
    h.get_by_label("1 missing");
    h.get_by_label("roof");
}

#[test]
fn the_filter_field_never_widens_the_side_panel() {
    let mut h = harness();
    h.run_steps(5);
    let before = h.state().cfg.side_width;
    h.state_mut().filter = "a long name nobody has".into();
    h.run_steps(30);
    assert!((h.state().cfg.side_width - before).abs() < 1.0, "{before} -> {}", h.state().cfg.side_width);
}

#[test]
fn closing_during_a_render_only_asks_about_unsaved_edits() {
    if roof().is_none() {
        return;
    }
    let dir = tempfile::tempdir().unwrap();
    let toml = project(dir.path(), ELEMENTS);
    let mut h = harness();
    h.state_mut().load_project(&toml);
    until(&mut h, 60, "a render starts", |a| a.job.is_some());
    h.state_mut().unsaved = true;
    h.state_mut().act(Act::Close);
    h.run_steps(3);
    assert_eq!(h.state().dialogs.iter().map(|d| d.title.as_str()).collect::<Vec<_>>(), ["Unsaved changes"]);
    h.get_by_label("Discard").click();
    h.run_steps(3);
    assert!(h.state().s.toml_path.is_none() && h.state().job.is_none());
}

/// When all is done the Activity panel only says what came out; a click
/// beside a question never answers it; Ctrl+1/2/3 switch tabs.
#[test]
fn activity_summary_questions_and_tab_keys() {
    let mut h = harness();
    h.state_mut().finish_note("Rendering done", true);
    h.state_mut().finish_at("Exported FreeCAD macro", true, Some("PLO ScanArc toolkit/CAD/PLO.FCMacro".into()));
    h.state_mut().finish_at("Exported the website", true, Some("PLO ScanArc toolkit/Web/2026-12-02_PLO".into()));
    h.state_mut().show_activity = true;
    h.run_steps(3);
    assert_eq!(h.state().activity_text().map(|t| t.0).as_deref(), Some("Exported the website"));
    h.get_by_label("All done.");
    h.get_by_label("PLO ScanArc toolkit/CAD/PLO.FCMacro");
    shot(&mut h, "14_activity_done");
    h.state_mut().show_activity = false;
    // a click beside the question leaves it open
    h.state_mut().ask("Question", "Keep this?", vec![("Yes", None), ("No", None)]);
    h.run_steps(2);
    h.hover_at(egui::pos2(20.0, 400.0));
    h.event(egui::Event::PointerButton { pos: egui::pos2(20.0, 400.0), button: egui::PointerButton::Primary, pressed: true, modifiers: Default::default() });
    h.event(egui::Event::PointerButton { pos: egui::pos2(20.0, 400.0), button: egui::PointerButton::Primary, pressed: false, modifiers: Default::default() });
    h.key_press(egui::Key::Escape);
    h.run_steps(3);
    assert_eq!(h.state().dialogs.len(), 1, "only a button closes it");
    h.get_by_label("No").click();
    h.run_steps(2);
    assert!(h.state().dialogs.is_empty());
    // Ctrl+1/2/3
    for (k, pano, top) in [(egui::Key::Num3, true, None), (egui::Key::Num1, false, Some(true)), (egui::Key::Num2, false, Some(false))] {
        h.key_press_modifiers(egui::Modifiers::COMMAND, k);
        h.run_steps(2);
        assert_eq!(h.state().pano_tab, pano, "{k:?}");
        if let Some(t) = top {
            assert_eq!(h.state().tab == View::Top, t, "{k:?}");
        }
    }
}
