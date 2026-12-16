//! ScanArc toolkit desktop app. `app` holds the behaviour, `ui` draws it; the
//! project logic itself lives in the `c2s` crate (state, session, preview).

pub mod app;
pub mod canvas;
pub mod config;
pub mod geometry;
pub mod loader;
pub mod activity;
pub mod activity_ui;
pub mod pano;
pub mod pano_app;
pub mod proc;
pub mod style;
pub mod theme;
pub mod ui;
pub mod wayland;
