use c2s_gui::app::App;
use c2s_gui::config::Config;
use c2s_gui::proc::CLI_FLAG;
use c2s_gui::theme::SystemTheme;
use eframe::egui;
use std::process::ExitCode;

/// `cloud2section-ui [project.toml]`; with `--cli` first, the command line
/// (how the app starts its own renders and exports).
fn main() -> ExitCode {
    let args: Vec<String> = std::env::args().skip(1).collect();
    if args.first().is_some_and(|a| a == CLI_FLAG) {
        return c2s::cli::run(&args[1..]);
    }
    let cfg = Config::load();
    let options = eframe::NativeOptions {
        viewport: egui::ViewportBuilder::default()
            .with_title("ScanArc toolkit")
            .with_app_id("com.scanarc.Cloud2Section")
            .with_inner_size(cfg.window)
            .with_min_inner_size([800.0, 500.0])
            .with_drag_and_drop(true),
        // OpenGL always: the Panorama tab draws with it. (A test build also
        // compiles wgpu in, which eframe would otherwise prefer.)
        renderer: eframe::Renderer::Glow,
        ..Default::default()
    };
    let project = args.first().map(std::path::PathBuf::from).filter(|p| p.extension().is_some_and(|e| e == "toml") && p.is_file());
    let run = eframe::run_native("ScanArc toolkit", options, Box::new(move |cc| {
        // Ctrl+plus/minus must not rescale the whole window
        cc.egui_ctx.options_mut(|o| o.zoom_with_keyboard = false);
        let ctx = cc.egui_ctx.clone();
        let theme = SystemTheme::watch(move || ctx.request_repaint());
        let mut app = App::new(&cc.egui_ctx, cfg, theme);
        app.extras = c2s_gui::wayland::Extras::start(cc);
        // file choosers stay above the main window
        app.file_dialog = c2s_gui::app::system_file_dialog(&cc.egui_ctx, c2s_gui::app::ParentWindow::of(cc));
        if let Some(p) = project {
            app.load_project(&p);
        }
        Ok(Box::new(app))
    }));
    match run {
        Ok(()) => ExitCode::SUCCESS,
        Err(e) => {
            eprintln!("ScanArc toolkit could not start: {e}");
            ExitCode::FAILURE
        }
    }
}
