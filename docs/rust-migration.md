# Rust migration — plan and status

**Goal: the whole app in Rust, then drop Python.** Three stages, each leaving a
working app. Until a part is ported, Python is the reference: Rust must match
its output, and tests run both.

## Decisions (don't reopen without the user)

- **GUI: egui/eframe**; file dialogs via `rfd` + xdg portal. Qt-from-Rust is
  rejected, GTK4 is the fallback.
- **No FreeCAD workbench.** The `.FCMacro` + `path_remap.json` handoff stays. The
  macro and `ScanArc*.FCMacro` stay Python because they run inside FreeCAD.
- **IFC** is written by hand in `rust-cli/src/ifc.rs`. The bar used: same content
  when read back with ifcopenshell, and its validator finds nothing.
- Python falls back to numpy/Python when Rust isn't built
  (`CLOUD2SECTION_NO_RUST=1`, `CLOUD2SECTION_NO_RUST_CLI=1`).
- **How equal is equal** (user): DXF — same content when read back; E57 —
  identical renders; `template_svg` — same parsed SVG; rendered PNGs and tiles —
  same pixels; `.FCMacro` and `sections.json` — identical bytes.
- AGPL-3.0-or-later; open-source crates only. Parallel worker processes are
  deliberately not ported (every Rust job uses all cores).

## Status

**Stage 1 — Rust engine inside the Python app: done and shipped (v0.68.0).**
X-ray, plan regions, streaming, surface rasterize, depth accumulation, dilation,
preview. The arithmetic is in `rust/src/engine.rs`; `lib.rs` is the Python layer.
Optional leftovers:
- [ ] `_project_filter` (low priority: little time left there, risk to identity)
- [ ] Section cut overlay in the Python-side core
- [ ] Re-measure the memory budgets (`cli._job_render_gb`, `_RAM_BYTES_PER_PT_*`,
      streaming threshold) on a real 200M+ point project

**Stage 2 — CLI `c2s`: done. Shipped without IFC in v0.69.0.** Done: cloud readers,
project, layout, tiles/`_cadview`, macro, `run` (in memory and streaming,
georeference, `--only`), `init`, `probe`, `info`, `export macro|dxf|ifc|images`.
- [x] IFC4 export
- [ ] AppImage / .deb / .rpm
- [ ] Open a Rust-made DXF in QCAD/LibreCAD by hand

**Stage 3 — GUI in egui: written, waiting for the user's try-out (branch
`rust-only`).** The UI-free core (`rust-cli/src/{state,session,preview}.rs`) is
proven against the Python GUI by `tests/test_rust_gui_core.py` (TOML, 300 random
edit sequences, preview pixels). `rust-gui/tests/window.rs` drives the real window
headless: drawing, dragging, undo, zoom, queue, all exports, save prompts.
- [x] First try by the user: scroll, pinch, drag, dark mode, macro/DXF/IFC work
- [x] Second try: facades, sections, plans, regions, align, macro import; look is good
- [ ] File drop and the Open/Save dialogs
- [x] E57 decode: 245M points render in 19 s (Python 22 s): hardware checksums,
  and the next chunk is decoded while the current one is drawn
- [ ] Every rule in docs/gui-behavior.md re-checked
- [x] Licence list and update tools cover `rust-gui/`
- [x] Shipped in the Flatpak (v0.70.0); Python window kept as `cloud2section-ui-python`
- [ ] Check in the Flatpak that the symbols ▸ ✓ ✗ ⚠ show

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
- egui's `default_fonts` stays off: its Ubuntu font's licence is disputed as free.
  Hack (`rust-gui/assets/`) is the fixed-width font and the last resort.
- winit 0.30 has no pinch and no file drop on Wayland: `wayland.rs` adds both.
- The Wayland title bar is winit's `wayland-csd-adwaita` (cross, thin icons,
  double-click maximises); without it winit draws a bare frame. It gets the app's
  light/dark via `ViewportCommand::SetTheme`. KDE and X11 draw their own title bar (winit asks the
  desktop first); this one is only used where the desktop refuses (GNOME).

**Then: remove Python** (package, venv, Python in the Flatpak, oracle tests).
Before that, freeze what the tests compare against, or the safety net goes with it:
- [x] `c2s`: 903 recorded commands, replayed without Python by
  `rust-cli/tests/golden.rs` (recorded while Python confirmed each; bless with
  `C2S_BLESS=1` only for a deliberate change)
- [ ] `tests/test_rust_core.py` (engine functions called directly)
- [ ] What only the Python tests check (GUI rules, ScanArc macros, licences, ...)

## What we learned (needed for any further port)

- numpy 2: `float32_array - python_float` stays float32. Do pixel/layer maths in
  `f32`, casting Python floats to `f32` first.
- numpy `astype(int)` on x86 truncates but turns NaN/out-of-range into the MIN
  value; Rust `as` saturates. The Rust code imitates numpy.
- Facade `w_min` is `-10000.0` (finite), not `-inf`.
- BLAS uses FMA in a fixed order, and 1-row chunks take another path (dgemv).
  Exact-pixel tests skip on a CPU whose numpy/BLAS rounds differently
  (`tests/_blas_guard.py`); posed/spherical E57 is tested to ≤ 1 ulp plus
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
- `c2s` finds resources via `C2S_RESOURCES` or the `cloud2section/resources`
  folder above the binary. Regenerate the DXF skeleton with
  `tools/gen_dxf_template.py`.
- Don't load the 1 GB House LAZ in `bench_rust.py`: it loads the whole file and
  probably crashed a session on the 32 GB laptop.

Speed-up measured on synthetic clouds: 40M-point surface facade 15.8 s → 2.35 s;
60M-point X-ray accumulation 78.9 s → 0.31 s.

## Building

Toolchain (once, run by the user):
`curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y --profile minimal`
Build commands: CLAUDE.md, Environment. Always `--release` (debug is ~20×
slower). Check the core is active:
`.venv/bin/python -c "from cloud2section import projection; print(projection._rust)"`
