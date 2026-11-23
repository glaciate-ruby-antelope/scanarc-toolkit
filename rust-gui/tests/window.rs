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
    [[plans]]\nname = 'Dach'\nz_bottom = 5.0\nz_top = 10.0\ninclude_layout = true\nbuilding = 'Haupthaus'\n\n\
    [[plans.regions]]\nname = 'Anbau'\npoints = [[-4.0, -4.0], [4.0, 5.0]]\nz_bottom = 6.0\nz_top = 8.0\nangle_deg = 20.0\n";

#[test]
fn empty_window() {
    let mut h = harness();
    h.run_steps(5);
    h.get_by_label("Add point cloud");
    h.get_by_label("Elevation View");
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

    h.get_by_label("Plan View").click();
    h.run_steps(3);
    h.get_by_label("Add facade").click();
    h.run_steps(3);
    drag(&mut h, egui::pos2(600.0, 300.0), egui::pos2(1000.0, 300.0));
    assert_eq!(h.state().s.state.facades.len(), 1);
    let f = h.state().s.state.facades[0].clone();
    assert!(f.p2[0] > f.p1[0] + 1.0 && (f.p1[1] - f.p2[1]).abs() < 0.2, "{:?} {:?}", f.p1, f.p2);
    assert_eq!((f.render_mode.as_deref(), f.include_layout), (Some("surface"), true));
    assert_eq!(h.state().primary(), Some(Key::Item(Kind::Facade, 0)));
    assert!(h.state().s.dirty.contains("new_facade") && h.state().unsaved);

    // drag the right end point upwards (screen) = +Y (world)
    drag(&mut h, egui::pos2(1000.0, 300.0), egui::pos2(1000.0, 200.0));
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
    h.get_by_label("Elevation View").click();
    h.run_steps(3);
    h.get_by_label("Add plan").click();
    h.run_steps(3);
    drag(&mut h, egui::pos2(800.0, 350.0), egui::pos2(820.0, 450.0));
    assert_eq!(h.state().s.state.plans.len(), 1);
    let p = &h.state().s.state.plans[0];
    assert!(p.z_top > p.z_bottom + 0.05);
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
