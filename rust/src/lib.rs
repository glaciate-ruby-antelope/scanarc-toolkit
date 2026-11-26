//! c2s_core: the render engine of cloud2section (X-ray voxel counts, surface
//! depth buffer, depth-aware dilation), used by the command line `c2s`
//! (`rust-cli/`) and through it by the desktop app. Its results reproduce the
//! numpy code the app started from bit for bit; `tests/engine.rs` holds that
//! proof.

pub mod engine;
