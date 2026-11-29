//! cloud2section in Rust -- stage 2 of docs/rust-migration.md (the CLI).
//!
//! Not shipped yet: the Python app stays the product and the reference
//! oracle. Each module here is proven against its Python counterpart by a
//! test under `tests/` that runs both (see tests/test_rust_cli_*.py).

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
