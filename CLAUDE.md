# cloud2section

Turns aligned point clouds (LAS, LAZ, E57) into orthographic X-ray or
surface PNGs of facades, cut sections and floor plans, for architectural
survey on Fedora Linux. A generated FreeCAD macro (`.FCMacro`) places every
image at its correct coordinates, ready for tracing. The same layout also
exports as DXF or IFC4.

**Direction: the app is moving to Rust and Python will be dropped** (engine,
then CLI, then GUI). Until a part is ported, Python is the reference that
Rust must match. Tracker: docs/rust-migration.md.

## Read the matching note before changing something

These files are NOT loaded automatically. Open the matching one before
touching that area: they hold rules that came from real bugs.

| Working on | Read |
|---|---|
| Anything in Rust, or porting Python to Rust | docs/rust-migration.md |
| GUI: canvases, tree, dialogs, render queue, preview, log | docs/gui-behavior.md |
| Rendering: X-ray, surface, regions, slabs, ink/paper | docs/xray-algorithm.md |
| Memory, `--jobs`, streaming of big clouds | docs/concurrency-memory.md |
| The FreeCAD macro and bundled `ScanArc*.FCMacro` tools | docs/freecad-macro.md |
| Print pages, title block, drawing numbers, georeference | docs/print-pages.md |
| DXF / IFC / images export, CAD tiling, sticky layout | docs/exports.md |
| Flatpak, pinned libraries, licences | docs/packaging.md |
| Known gaps and future work | docs/known-issues.md |

When adding to these notes, keep it short and plain: the rule, and one line
on why. No change history (git has it).

## Environment

- **Python 3.14 in `.venv/`**, built on a uv-managed standalone CPython, not
  the system Python: a Fedora upgrade replaces the system one and breaks the
  venv, and `pye57` lags behind new Python versions.
- **Rebuild the venv** (new machine, or broken):
  ```bash
  python3 -m venv /tmp/boot && /tmp/boot/bin/pip install uv
  /tmp/boot/bin/uv python install 3.14
  rm -rf .venv && ~/.local/share/uv/python/cpython-3.14-*/bin/python3.14 -m venv .venv
  .venv/bin/python -m pip install --require-hashes -r requirements.lock
  .venv/bin/python -m pip install --no-deps -e .
  .venv/bin/python -m pip install pytest uv maturin
  ```
  The last three lines also sync an existing venv to the pinned versions.
- **Run from source**: GUI `.venv/bin/python -m cloud2section.gui`,
  CLI `.venv/bin/python -m cloud2section`.
- **Rust core** (`rust/`, module `c2s_core`; numpy is the fallback):
  `VIRTUAL_ENV=$PWD/.venv PATH=$HOME/.cargo/bin:$PATH .venv/bin/maturin develop --release --locked -m rust/Cargo.toml`
- **Rust CLI `c2s`** (`rust-cli/`):
  `PATH=$HOME/.cargo/bin:$PATH cargo build --release --locked --manifest-path rust-cli/Cargo.toml`
- **Rust GUI** (`rust-gui/`, not shipped yet): run it with
  `PATH=$HOME/.cargo/bin:$PATH cargo run --release --manifest-path rust-gui/Cargo.toml -- [project.toml]`;
  test it with `cargo test --release` there (`C2S_SHOTS=<folder>` also saves
  screenshots). It starts itself with `--cli` for renders and exports.
- **Golden replay** (no Python): `cargo test --release --test golden` in
  `rust-cli/`; `C2S_BLESS=1` rewrites the expected results, only for a deliberate,
  reviewed change. Run it with the pytest suite before every commit.
- **Reference exports** over TestProject: `tools/reference.py make python|rust`,
  then `compare python rust`. The git tag `python-reference` is the last state
  with the full Python app.
- **Tests**: `QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest tests/`
  (~80 s with `c2s` built and `TestProject/` present; without them the
  comparison tests skip). Run before every commit and Flatpak build, also
  once with `CLOUD2SECTION_NO_RUST=1`.
- **Switches**: `CLOUD2SECTION_NO_RUST=1` forces numpy;
  `CLOUD2SECTION_NO_RUST_CLI=1` makes the GUI use the Python CLI.
- The user's everyday install is the **Flatpak**
  (`bash packaging/flatpak/build-flatpak.sh`).

**Python/Rust coupling**: the GUI runs `run` and `export macro|dxf|images`
through `c2s`, `export ifc` too. A change to `project.py`, `layout.py`,
`freecad_macro.py`, `template_svg.py`, `projection.py`, `dxf_export.py`,
`ifc_export.py` or
`cli.py` (run, probe, info, init, export macro|images|dxf|ifc, cloud readers)
must be mirrored in `rust-cli/src/`, or the `tests/test_rust_cli_*.py`
comparisons fail. Shared text files in `resources/` (macro header/footer,
init template, DXF template) are read by both and need no mirroring.

## Repository layout

```
cloud2section/          Python package
  cli.py                commands, cloud loading, georeference transform
  geometry.py           section planes, projection, rotated rectangles
  projection.py         X-ray + surface rendering, streaming
  project.py            TOML loader, dataclasses, naming, numbering
  layout.py             sections.json -> sheet layout shared by all exporters
  freecad_macro.py      .FCMacro writer       template_svg.py  page templates
  dxf_export.py         DXF                   ifc_export.py    IFC4
  gui.py                main window (re-exports names moved to gui_*.py)
  gui_*.py              clouds, render queue, props, dialogs, toml, loader, ...
  canvas.py             canvases and draggable items     theme.py  light/dark
  resources/            templates, ScanArc*.FCMacro, licence lists
rust/                   c2s_core: shared render engine + Python bindings
rust-cli/               c2s: command line + the GUI's UI-free core
rust-gui/               desktop app in egui, replaces gui*.py and canvas.py
tools/                  check_updates.py, update.sh, gen_licenses.py, benchmarks
tests/                  pytest suite; tests/data holds golden macros
docs/                   the notes listed above
TestProject/            real sample clouds (not committed)
```

A test that patches a GUI helper must patch it in the module that uses it,
e.g. `cloud2section.gui_render.QProcess`.

## Clouds and coordinates

- Origin (0,0,0) is the main door threshold (set in Cyclone Register 360);
  Z up. Picks and outputs in metres; the FreeCAD macro uses millimetres.
- Scans are always pre-merged into one .e57/.las. No per-scan grouping
  feature; very large files are handled by streaming.
- `pye57.read_scan` already applies the scan pose: never apply it again.

## Commands

```bash
cloud2section init  "Name" scan.e57          # new TOML from a template
cloud2section run   project.toml             # render all, one at a time
cloud2section run   project.toml --only nord # one element, merged into sections.json
cloud2section run   project.toml --jobs 0    # parallel, sized from RAM (max 8)
cloud2section run   project.toml --no-macro  # skip the .FCMacro
cloud2section probe project.toml <name>      # why is this slab empty?
cloud2section info  project.toml
cloud2section export dxf|ifc|macro|images project.toml   # no rendering
```

`probe` prints the cloud's bounds, the plane and a histogram of distances,
marking what is "IN SLAB". Empty slab: usually wrong picks, picks from another
coordinate system, or an unscanned wall.

## Project TOML

```toml
[project]
name           = "My House"
output_dir     = "sections"
cell_size      = 0.005      # GUI presets 2/3/4/5/7/10 mm
slab_depth     = 0.30
n_voxel_layers = 64
# transparent_background / dark_background / tile_big_png   (booleans)
# Print pages (docs/print-pages.md): page_template, paper_size (A3|A1),
#   scale (1:100|1:50), project_code/_title/_street/_town, owner_name,
#   owner_address1/2, owner_label, plan_type, drawn_by, drawn_date
# Georeference (docs/print-pages.md): origin_e, origin_n, origin_elevation;
#   north_deg is set by the GUI's align tool, not by hand

[[clouds]]                  # every render uses ALL clouds unless it lists some
name = "lidar"              # auto names are the filename incl. extension
path = "cloud/scan.laz"     # (old `las_file` under [project] still accepted)

[[facades]]                 # always rendered from the plane to full depth behind
name   = "nord"
points = [[x1, y1], [x2, y2]]   # left to right when facing the facade
# w_front / w_back are accepted but have no effect on facades
# Optional on facades, sections and plans:
#   cell_size, n_voxel_layers, render_mode, point_size, cloud_point_sizes,
#   clouds = ["lidar"], include_layout = true (own print page),
#   drawing_number = 210, building = "Haus A"

[[sections]]                # default: 2 m in front of the cut, 0 m behind
name   = "schnitt_AA"
points = [[x1, y1], [x2, y2]]
# w_front = 1.0 ; w_back = 0.10 ; cut_point_size (default 1, 0 = no cut line)

[[plans]]
name     = "roof"
z_bottom = 3.00
z_top    = 6.00
render_mode = "surface"

# [[plans.regions]]         # rectangle with its own Z range; xray only
# name = "wing_a" ; points = [[1.0, 2.0], [5.0, 8.0]]   # opposite corners
# z_bottom = 0.00 ; z_top = 3.50
# angle_deg = 0.0           # degrees CCW from +X about its own centre
```

- `render_mode`: the project default is `xray`; the GUI writes `surface`
  explicitly for new facades. Surface falls back to xray without colour.
- An image over 400M pixels is coarsened automatically, with a `[WARNING]`.
  "Grid too large" still fails on purpose: it means mixed coordinate frames.
- A project mixing a georeferenced (LV95) cloud with a local one is refused,
  and so is a georeferenced cloud without `origin_e`/`origin_n`.

**Project folder**: `MyProject.toml`, `.FCMacro`, `.FCStd` and `.dxf` at the
root, clouds in `cloud/`, renders and `sections.json` in `sections/`. The
macro embeds absolute image paths: regenerate it after moving the folder.

## Element names

Names must be unique across facades, sections and plans, compared on letters
and digits only ("EG 1" = "EG_1"), because they share PNG and FreeCAD names.
Exception: a name used on several buildings is allowed. Then each element with
a `building` gets the identity "<building> <name>" (`project.qualified_names`)
for files, `--only` and FreeCAD, while its print page shows the plain name.
The GUI tree always shows "<building> <name>": that is display only, not the
identity.

**In FreeCAD**: run the macro, work in Top view (numpad 2), double-click an
element's Level to draw into it, double-click the document root when done. Image
planes are click-through (`Selectable = False`); toggle them with Space.

## Rules that are easy to break

- The FreeCAD macro must stay safe to re-run: objects are found by the hidden
  `C2SKey` and updated in place. Never delete a Level (it may hold traced work).
- Sheet positions are pinned in sections.json's `"layout"` key, so traced work
  never moves.
- `ScanArcTrim` must never recompute the whole document (it crashed FreeCAD).
- `_cadview` copies of X-ray renders use BOX plus snapping to the source greys,
  never LANCZOS (larger files); bump `_CADVIEW_METHOD` if the method changes.
- Wheel vs trackpad is decided by scroll phase only, never by device or
  `pixelDelta`.
- Golden macro files change only for a deliberate, reviewed layout change.

## Keeping everything up to date (Claude: do this unprompted)

The user is not a programmer and relies on Claude to keep things current, safe
and credited. Explain in plain language.

- **Start of each session, before the first code change**: run
  `.venv/bin/python tools/check_updates.py` (read-only). On `UPDATES AVAILABLE`,
  say in one or two sentences what is outdated and offer to update; on
  `UP TO DATE`, say nothing.
- **Libraries**: `bash tools/update.sh` updates the Python and Rust locks,
  rebuilds, tests, and rolls back by itself on failure. Then: Flatpak build,
  smoke test by the user, patch version bump, commit.
- **Flatpak runtime**: change `runtime-version` in the manifest AND
  `RUNTIME_VERSION` in `build-flatpak.sh` together; full build; user
  smoke-test. Never ship on an end-of-life runtime.
- **Dev Python** stays one version behind until `pye57` has a wheel.
- Only open-source dependencies. Never hand-edit `requirements.lock` or
  `THIRD_PARTY_LICENSES*` (generated; a test checks them).
- **Licence** is AGPL-3.0-or-later and must stay GPL-3-compatible (PyQt6 is
  GPL-3.0-only): never relicense to something permissive.
- **Version**: `__version__` in `cloud2section/__init__.py`, currently
  **0.69.4**; keep `pyproject.toml`,
  `rust-cli/Cargo.toml` and `rust-gui/Cargo.toml` in sync (then build once without
  `--locked`).

## Roadmap (decided, not built)

1. Rust rewrite (docs/rust-migration.md). The `.FCMacro` bridge and the
   `ScanArc*.FCMacro` tools stay Python because they run inside FreeCAD. No
   FreeCAD workbench.
2. Open-source on GitHub.
3. AppImage, .deb, .rpm. A hosted Flatpak repository would also enable
   self-updates.

panoViewer (separate repo) follows 2 and 3; a Rust rewrite is not decided there.
