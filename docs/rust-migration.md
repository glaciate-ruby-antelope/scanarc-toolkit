# Rust migration: done

**The whole app is Rust; Python was removed in v0.71.0.** The last commit
with the full Python app is tagged `last-python`; Python names in the notes
(e.g. `projection._xray_accumulate_numpy`) refer to that code. The `.FCMacro`
bridge and the `ScanArc*.FCMacro` tools stay Python because they run inside
FreeCAD.

## Decisions (don't reopen without the user)

- **GUI: egui/eframe**; file dialogs via `rfd` + xdg portal. Qt-from-Rust is
  rejected, GTK4 is the fallback.
- The `.FCMacro` + `path_remap.json` handoff stays. The macro, the
  `ScanArc*.FCMacro` tools and the ScanArc bar add-on stay Python because they
  run inside FreeCAD.
- **IFC** is written by hand in `rust-cli/src/ifc.rs`. The bar used: same content
  when read back with ifcopenshell, and its validator finds nothing.
- **How equal is equal** (user): DXF — same content when read back; E57 —
  identical renders; `template_svg` — same parsed SVG; rendered PNGs and tiles —
  same pixels; `.FCMacro` and `sections.json` — identical bytes.
- AGPL-3.0-or-later; open-source crates only. Parallel worker processes are
  deliberately not ported (every Rust job uses all cores).

## What keeps the Python proof

Python confirmed every one of these while it still existed; they now run
without it (`cargo test --release` in each crate, also the Flatpak gate):
- `rust-cli/tests/golden.rs`: 903 recorded `c2s` commands (renders, E57,
  layout, macro, DXF, IFC, project loading, the GUI core with 300 random edit
  sequences). Re-record with `C2S_BLESS=1` only for a deliberate, reviewed
  change, then check `git diff` shows only that change.
- `rust/tests/engine.rs`: the engine's edge cases (NaN, signed zero, ties,
  huge values, chunking), inputs from a fixed recipe, results by sha256.
- `rust-gui/tests/window.rs`: the real window, headless.

## Open

- [ ] Every rule in docs/gui-behavior.md re-checked against the Rust app
- [ ] AppImage / .deb / .rpm
- [ ] Open a Rust-made DXF in QCAD/LibreCAD by hand
- [ ] Re-measure the memory budgets on a real 200M+ point project

Deliberate differences from the Python GUI:
- Editing one field no longer rounds the others (Python rounded the picks to cm).
- A name with both quote kinds is saved correctly (Python wrote an unreadable file).
- Saving goes through a temporary file. LAS/LAZ previews are read in chunks.
- Region rows can be renamed from the menu; a section's arrow sits beside its
  handles instead of under them; Escape cancels drawing.
- Wheel vs trackpad: the compositor's own `axis_source`; only without it, the
  scroll unit (lines = wheel, points = trackpad).
- A local zero more than 10 km from a georeferenced scan is refused (GUI and
  `c2s run`/`probe`), with the scan's position: float32 is too coarse there, which
  gives stripes. Python renders the stripes.
- Save As gives the copy its own images folder (`sections_<file>`) and name, as do
  New and a first Save beside another project; macro, DXF, IFC and image exports
  are named after the project. Opening a project that shares its folder offers to
  separate it. (Python kept rendering into the original's images.)
- An element without scan points is remembered as such and no longer counts as
  out of date; exports render what they need and go on without asking.
- Showing a number never changes it (`number()` in `ui.rs`; a test checks it: the
  first version clamped coordinates to ±99999 and saved that).
- The align handle sits in the middle of the image when the zero lies outside it.
- All output is plain text, no symbols (user): "rendering NAME ...", "Done: ...",
  "Failed: ...". The window finds what is rendering by that line (`proc.rs`).
- egui's `default_fonts` stays off: its Ubuntu font's licence is disputed as free.
  Hack (`rust-gui/assets/`) is the fixed-width font and the last resort.
- winit 0.30 has no pinch and no file drop on Wayland: `wayland.rs` adds both.
- The Wayland title bar is winit's `wayland-csd-adwaita` (cross, thin icons,
  double-click maximises); without it winit draws a bare frame. It gets the app's
  light/dark via `ViewportCommand::SetTheme`. KDE and X11 draw their own title bar (winit asks the
  desktop first); this one is only used where the desktop refuses (GNOME).

## What we learned (needed for any further port)

- numpy 2: `float32_array - python_float` stays float32. Do pixel/layer maths in
  `f32`, casting Python floats to `f32` first.
- numpy `astype(int)` on x86 truncates but turns NaN/out-of-range into the MIN
  value; Rust `as` saturates. The Rust code imitates numpy.
- Facade `w_min` is `-10000.0` (finite), not `-inf`.
- BLAS uses FMA in a fixed order, and 1-row chunks take another path (dgemv).
  Exact-pixel tests skipped on a CPU whose numpy/BLAS rounded differently
  (`tests/_blas_guard.py`, tag `last-python`); posed/spherical E57 was tested to ≤ 1 ulp plus
  identical renders. The Flatpak test gate must never fail because of the CPU.
- Rust `hypot` differs from Python's in ~0.4% of cases (`py_hypot`). serde_json
  needs `float_roundtrip`. Float printing must match Python's half-even `repr`.
- Surface rasterize, accumulate and dilate keep numpy's tie rules (earlier point
  wins, NaN never wins, strict `>`). Dilation must stay depth-aware and run once,
  after the last chunk.
- numpy's dilation mis-slices when the grid is smaller than the footprint (never
  for a real render); Rust is right there.
- Pillow's resize is ported exactly (fixed-point, vertical pass first,
  premultiplied alpha); compare pixels, not PNG bytes.
- E57: pose from the XML in document order; colour rules per chunk and cloud as
  in Python; some float invalid states are untested. Read-ahead (`e57_scan_chunks`)
  keeps at most one extra chunk in memory (+0.3 GB when streaming).
- TOML: `char::is_alphanumeric` differs from `str.isalnum` on some combining
  marks; TOML 1.1 accepts slightly more than tomllib.
- Streaming: elements over the same clouds share the file reads
  (`render::run_stream_jobs`), faster than Python; only the order of progress
  lines differs. Test hooks: `C2S_AVAILABLE_RAM_GB`, `C2S_STREAM_CHUNK_PTS`.
- `c2s` finds resources via `C2S_RESOURCES`, else `share/cloud2section/resources`
  or `resources/` above the binary. The DXF skeleton
  (`resources/dxf_template_r2010.dxf`) was made with ezdxf; edit it by hand now.
- The Python GUI (Qt) and its tests are gone; the GUI rules they checked live
  in docs/gui-behavior.md (still to re-check against the Rust app).

Speed-up measured on synthetic clouds: 40M-point surface facade 15.8 s → 2.35 s;
60M-point X-ray accumulation 78.9 s → 0.31 s.

## Building

Toolchain (once, run by the user):
`curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y --profile minimal`
Build commands: CLAUDE.md, Environment. Always `--release` (debug is ~20x
slower).
