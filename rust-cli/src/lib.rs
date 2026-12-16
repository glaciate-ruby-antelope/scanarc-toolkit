//! c2s: the command line of ScanArc toolkit (cloud2section) and the desktop
//! app's UI-free core. Each module was proven against the old Python app
//! (tag `last-python`, tests/test_rust_cli_*.py); the recorded cases in
//! `tests/golden.rs` now keep it that way.

pub mod cadimage;
pub mod cli;
pub mod clouds;
pub mod freecad_macro;
pub mod ifc;
pub mod layout;
pub mod commands;
pub mod dxf;
pub mod preview;
pub mod project;
pub mod pyjson;
pub mod render;
pub mod run;
pub mod session;
pub mod state;
pub mod pano;
pub mod folders;
pub mod pyval;
pub mod template_svg;
pub mod office;
pub mod fcmacros;
