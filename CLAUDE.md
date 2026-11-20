# cloud2section

X-ray orthographic section generator from LiDAR point clouds, designed for
architectural survey workflows on Fedora Linux with FreeCAD output.

## What it does

Reads one or more aligned point clouds (LAS, LAZ, or E57 — e.g. a LiDAR scan plus
a photogrammetry mesh) and produces PNG X-ray images of
facades, cut sections, and floor plans — positioned in 3D space. Generates a
FreeCAD Python macro (`.FCMacro`) that loads all images as `Image::ImagePlane`
objects at correct coordinates inside organised group folders, ready for tracing
in the Draft workbench. The same flat layout can also be exported as a **DXF**
(for any other CAD) or an **IFC4** file — see @docs/exports.md.

X-ray algorithm: voxel accumulation (count occupied depth layers per pixel
column, not raw point count) + sqrt tone mapping. Matches PointCab output.
Full algorithm/rasterizer detail: @docs/xray-algorithm.md.

## Environment

- **Python**: 3.14 in `.venv/`, built on a **uv-managed standalone
  CPython** (`~/.local/share/uv/python/cpython-3.14-*/`), deliberately NOT
  the system Python: a Fedora release upgrade replaces `/usr/bin/python3.X`
  and silently breaks any venv built on it (happened on the Fedora 45
  upgrade, 3.14 -> 3.15), and `pye57` has no wheel for the newest Python
  for a while after each release (it would need `gcc-c++` to compile).
- **Rebuild the venv** (if it ever breaks, or on a new machine — `uv` is
  installed inside the venv itself, so bootstrap it with any Python first):
  ```bash
  python3 -m venv /tmp/boot && /tmp/boot/bin/pip install uv
  /tmp/boot/bin/uv python install 3.14
  rm -rf .venv && ~/.local/share/uv/python/cpython-3.14-*/bin/python3.14 -m venv .venv
  .venv/bin/python -m pip install -e ".[gui,dev]"
  ```
- **Run the GUI from source** (no Flatpak build needed — seconds instead of
  minutes): `.venv/bin/python -m cloud2section.gui`
- **Run CLI**: `.venv/bin/python -m cloud2section`
- **Sync the venv to the pinned libraries**:
  `.venv/bin/python -m pip install --require-hashes -r requirements.lock &&
  .venv/bin/python -m pip install --no-deps -e . && .venv/bin/python -m pip install pytest uv`
  (editable: code edits are live; `tools/update.sh` does this for you when
  it refreshes the pins)
- **Run tests**: `QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest tests/`
  (~10 s without the Rust CLI built; ~70 s with it -- its oracle tests
  render real TestProject clouds both ways; run it before every Flatpak
  build / commit)
- **Optional Rust core** (`rust/`, module `c2s_core`, stage 1 of
  @docs/rust-migration.md): a bit-identical native replacement for hot
  numpy paths, used automatically when built into the venv, numpy fallback
  otherwise. The Flatpak compiles and ships it (v0.68.0+, rust-stable SDK
  extension, `cargo --locked`). Build/rebuild into the venv:
  `VIRTUAL_ENV=$PWD/.venv PATH=$HOME/.cargo/bin:$PATH .venv/bin/maturin develop --release -m rust/Cargo.toml`.
  `CLOUD2SECTION_NO_RUST=1` forces numpy; run the suite both ways.
- **Rust CLI `c2s`** (`rust-cli/`, stage 2; shipped in the Flatpak since
  v0.69.0 as `/app/bin/c2s`): the GUI runs `run` and `export
  macro|dxf|images` through it (`gui_common._cli_command`), falling back
  to `python -m cloud2section` when the binary isn't found; IFC always
  stays Python. Kill switch: `CLOUD2SECTION_NO_RUST_CLI=1`. Its
  oracle tests `tests/test_rust_cli_*.py` run the Rust port against the
  Python code and skip when it isn't built. **Coupling**: a change to
  `project.py` / `layout.py` / `freecad_macro.py` / `template_svg.py` /
  `projection.py` / `dxf_export.py` / `cli.py` (run, probe, info, init,
  export macro|images|dxf,
  the LAS/E57 readers) must be mirrored in `rust-cli/src/` or those tests
  fail -- and `build-flatpak.sh` rebuilds `c2s` and refuses to build on a
  failure. Shared text resources (`resources/freecad_macro_{header,footer}.txt`,
  `resources/init_template.toml.txt`, `resources/dxf_template_r2010.dxf`)
  are read by both, so no mirroring. Build:
  `PATH=$HOME/.cargo/bin:$PATH cargo build --release --manifest-path rust-cli/Cargo.toml`.
- **Platform**: Fedora Linux
- The day-to-day install the user actually runs is the **Flatpak**
  (`bash packaging/flatpak/build-flatpak.sh`, see Packaging) — the venv is
  for tests and quick from-source runs.

## Repository layout

```
cloud2section/          ← repo root (also used as a project here for testing)
├── README.md
├── CLAUDE.md
├── docs/                ← detail docs linked from this file (@docs/*.md)
├── cloud2section/      ← Python package
│   ├── cli.py           entry point: cloud loading, section dispatch, probe/init/run/info/export
│   ├── geometry.py      vertical plane from 2 XY picks, projection math
│   ├── projection.py    vectorised voxel X-ray + surface render (numpy only)
│   ├── project.py       TOML loader + dataclasses (Project, SectionDef, PlanDef)
│   ├── layout.py        sections.json → flat-layout primitives shared by every exporter
│   ├── freecad_macro.py .FCMacro emitter (consumes layout.py's Layout; optional TechDraw print pages)
│   ├── template_svg.py  per-page-kind SVG template variants (north sign / scale bars)
│   ├── dxf_export.py    DXF emitter (ezdxf; combined sheet + per-element split)
│   ├── ifc_export.py    IFC4 emitter (ifcopenshell; storey per element)
│   ├── gui.py           PyQt6 MainWindow (menus, tree, canvas wiring, undo) + main()
│   ├── gui_clouds.py    MainWindow mixin: clouds panel, preview cache, cloud loading
│   ├── gui_render.py    MainWindow mixin: Process, background render queue, exports
│   ├── gui_props.py     Parameters-panel forms (facade/section/plan/region)
│   ├── gui_dialogs.py   Log window, About, Project info/settings dialogs
│   ├── gui_toml.py      GUI state <-> TOML (write/load/default state)
│   ├── gui_loader.py    cloud preview loader + point-count threads
│   ├── gui_widgets.py   small input widgets (optional spin boxes, combos)
│   ├── gui_common.py    settings/path/subprocess/parsing helpers
│   ├── theme.py         light/dark UI palette following the system scheme
│   ├── canvas.py        QGraphicsView canvases + interactive items
│   └── resources/       bundled title-block SVG + utility .FCMacro files (package data)
├── requirements.lock   ← every shipped library, exact version + sha256 (generated)
├── rust/               ← optional Rust core crate (c2s_core, PyO3/maturin)
├── tools/              ← check_updates.py (read-only report), update.sh (safe
│                         library update with test gate + rollback), gen_licenses.py
├── tests/              ← pytest suite
│   └── data/           ← layout fixtures + golden .FCMacro files
├── example/
│   └── example_project.toml
└── TestProject/        ← live test project (not committed)
```

## Key dependencies

| Package | Role |
|---------|------|
| `laspy[lazrs]` | Read LAS/LAZ |
| `pye57` | Read E57 (applies per-scan pose via `transform=True` default — do NOT re-apply manually) |
| `numpy` | Vectorised projection |
| `Pillow` | PNG output |
| `click` | CLI |
| `ezdxf` | DXF export (IMAGE/IMAGEDEF entities) |
| `ifcopenshell` | IFC4 export (Site/Building/Storey hierarchy + textured quads) |

## Point cloud formats

- **LAZ**: recommended — smaller, faster, best tooling
- **LAS**: works, large files
- **E57**: supported; `pye57.read_scan(i)` already applies the scan pose; do not re-apply rotation/translation manually

Workflow: scans are always pre-merged into a single .e57 or .las before
being brought into a project — cloud2section does not manage a batch of
individual per-scan-position files as one unit. A single merged file can
still be very large (hundreds of millions of points); that case is handled
by the streaming/chunked-read path (see @docs/concurrency-memory.md), not
by any per-file grouping feature.

## Coordinate system

- Origin (0, 0, 0): main door threshold (set in Cyclone Register 360)
- Z+: up
- Roughly north-aligned
- All picks and outputs in **metres**; FreeCAD macro uses **millimetres** (×1000)

## CLI commands

```bash
cloud2section init  "Name" scan.e57        # create TOML template
cloud2section run   project.toml           # process all sections (parallel)
cloud2section run   project.toml --only nord  # process one section
cloud2section run   project.toml           # sequential by default (1 image at a time)
cloud2section run   project.toml --jobs 0  # opt-in parallel: auto, capped at 4 (more RAM)
cloud2section run   project.toml --no-macro  # skip the .FCMacro (GUI background queue)
cloud2section probe project.toml <name>    # diagnose slab placement
cloud2section info  project.toml           # print summary
cloud2section export dxf     project.toml  # DXF sheet + per-element DXFs (--no-split for sheet only)
cloud2section export ifc     project.toml  # IFC4 (Site > Building > Storey per element)
cloud2section export macro   project.toml  # regenerate .FCMacro only (no rendering)
cloud2section export images  project.toml  # copy the raw rendered PNGs as-is
```

## Project TOML schema

```toml
[project]
name           = "My House"
output_dir     = "sections"
cell_size      = 0.005
slab_depth     = 0.30
n_voxel_layers = 64

# Optional print-page / title-block fields (opt-in per element via include_layout,
# see @docs/print-pages.md): page_template, project_code, project_street,
# project_town, owner_name, owner_address1/2, owner_label (one of
# project.OWNER_LABEL_OPTIONS, default "Bauherr" -- the caption printed above
# the owner name/address, since the party who ordered the plans isn't always
# the plot/building owner), scale ("1:100" or "1:50"), paper_size ("A3" or "A1")
# page_template   = "<built-in>"   # any truthy value = pages on; always the bundled
                                    # ScanArc template for `paper_size` -- no custom path

# Optional georeference of the project origin (see @docs/print-pages.md#georeference).
# origin_e / origin_n (CH1903+/LV95, m), origin_elevation (m ü. M.),
# north_deg (true north, degrees CLOCKWISE from project +Y, GUI-derived only
# via the "Align to Building Axes…" tool (Process menu) -- a drag handle on
# the top-view preview that rotates the preview live (same on-screen
# direction the handle sweeps), plus a numeric angle field for typing an
# exact value, applied on "Align"; see
# @docs/print-pages.md#georeference -- no TOML author should normally
# hand-type this).
#
# A cloud is auto-detected as georeferenced when its own raw XY bounding box
# does NOT contain the origin (LV95 magnitudes are always in the millions, so
# this is unambiguous) -- ONLY then do origin_e/n/elevation become an actual
# translation applied to the raw cloud at load time (in float64, before any
# float32 cast); a door-threshold-origin cloud (bbox contains the origin)
# keeps these three fields pure annotation, exactly as before this existed.
# north_deg's rotation is baked into the cloud in BOTH cases, whenever set.
# `cloud2section run`/`probe` refuse to render a georeferenced cloud with no
# origin_e/origin_n set, rather than silently corrupt every render. They
# (and the GUI, on cloud add/preview load) also refuse a project mixing a
# georeferenced cloud with a non-georeferenced one -- decided per-cloud, so
# it can never confuse "different coordinate frames" with "same frame, far
# apart" (see @docs/print-pages.md#georeference).
# For a POSED e57 scan (essentially every real Cyclone Register 360 export)
# `_cloud_bbox` runs the header's declared bounds through the scan's own
# pose before this decision -- a posed scan's cartesianBounds is declared
# in its LOCAL sensor frame, not the global one, and trusting it as-is used
# to make a real LV95 "geo" export look local-scale (see @docs/print-pages.md#georeference).

# One or more aligned clouds. Every render uses ALL clouds merged unless it names
# a subset with `clouds = [...]`. Legacy single `las_file = "cloud/scan.e57"` under
# [project] is still accepted and becomes one cloud named after its filename
# (including extension). Auto-derived cloud names use the filename incl. extension,
# not the stem — this identifier is used everywhere (GUI panel, `clouds = [...]`).
[[clouds]]
name = "lidar"
path = "cloud/scan.laz"

[[clouds]]
name = "photo"
path = "cloud/photogrammetry.e57"

[[facades]]
name   = "nord"
points = [[x1, y1], [x2, y2]]      # XY only; pick left-to-right facing facade
# w_front / w_back are accepted but INERT for facades — always full depth behind
# the plane (w=0 to -inf). See @docs/xray-algorithm.md#facade-slab-model.
# cell_size / n_voxel_layers / render_mode / point_size override project defaults
# clouds = ["lidar"]   # optional: render this facade from a subset of clouds
# include_layout = true   # optional: give this facade a numbered TechDraw print page
# drawing_number = 210    # optional: override the auto-assigned drawing number
# building = "Haus A"     # optional: title-block "Building" field on this element's
                          # print page (facades/sections/plans); absent/"" = blank

[[sections]]
name       = "schnitt_AA"
points     = [[x1, y1], [x2, y2]]
# default slab: 2 m in front of the cut plane, 0 m behind
# w_back = 0.10     # optional: also render this much behind the cut
# w_front = 1.0     # optional: override the 2 m in front

[[plans]]
name     = "roof"
z_bottom = 3.00
z_top    = 6.00
render_mode = "surface"
clouds   = ["photo"]   # disable the dense lidar → sparse roof renders solid

# Optional: rectangular XY sub-areas with their OWN Z range, overriding this
# plan's global range just within that rectangle — for a floor plan spanning
# mixed ceiling/floor heights. xray-only. See "Plan regions" below.
# [[plans.regions]]
# name      = "wing_a"
# points    = [[1.0, 2.0], [5.0, 8.0]]   # 2 opposite corners, world XY
# z_bottom  = 0.00
# z_top     = 3.50
# angle_deg = 0.0   # optional: rotate the rectangle (degrees CCW from
                     # world +X) about its own center; omit/0.0 = axis-aligned
```

`render_mode` ("xray" default for plans/sections, "surface" default for
facades, auto-falls-back to xray if no RGB) and `point_size`/
`cloud_point_sizes` (surface-mode footprint, default 2px, per-cloud manual
override) plus the project-level `transparent_background`/`dark_background`
ink/paper booleans are documented in full, with constants and rationale, in
@docs/xray-algorithm.md.

`cell_size` GUI presets: 2/3/4/5/7/10 mm (`project.CELL_SIZE_OPTIONS_MM`).
An element whose image would exceed the 400M-pixel grid guard at its
`cell_size` (e.g. a whole street-scan floor plan at 5 mm) is **auto-
coarsened** to the smallest 0.1 mm step that fits (`projection.
fit_cell_size`) instead of being skipped, with a `[WARNING]` in the log and
the effective value recorded in sections.json; only an absurd extent (needs
> max(10x the cell, 50 mm) — almost always a coordinate-frame mixup) still
fails with "Grid too large". See @docs/xray-algorithm.md.

## Plan regions

A plan can carry one or more rectangular XY **regions**
(`[[plans.regions]]`), each with its own `z_bottom`/`z_top` overriding the
parent plan's global range just within that rectangle — one floor plan
spanning mixed ceiling/floor heights (a split-level, or two wings at
different storey heights) as a single image. A region can be rotated to
any angle about its own center (`angle_deg`, degrees CCW from world +X;
0.0/omitted = axis-aligned, matching every pre-rotation project exactly).
**xray only** (surface-mode plans with regions render with just the global
range + a `[WARNING]`). GUI: select a plan → "+ Region" → drag a rectangle
in the top view; it nests under the plan in the tree and gets its own
draggable Z-band in the side view, plus (while selected) a circular handle
above its top edge to rotate it, and a numeric angle field in its props
panel for an exact value the drag can't easily hit. Rendering + full GUI
mechanics: @docs/xray-algorithm.md, @docs/gui-behavior.md.

## Recommended project folder layout

```
MyProject/
├── MyProject.toml
├── MyProject.FCMacro       ← at project root (not inside sections/)
├── MyProject.FCStd         ← your own FreeCAD file (Save As from the opened macro)
├── MyProject.dxf           ← Export → DXF output
├── cloud/
│   └── scan.e57
└── sections/               ← output_dir
    ├── EG.png
    ├── sud.png
    └── sections.json
```

Macro embeds absolute image paths (resolved at generation time, with a
per-machine `path_remap.json` fallback — see @docs/freecad-macro.md).
Moving the project folder requires re-running `cloud2section run` to
regenerate the macro.

## FreeCAD macro

All images import flat on the XY plane at Z = -100 mm, laid out in three
bands (top view, bottom→top in Y): **Plans** at real-world XY, **datums +
section lines**, then **section/facade images** stacked above their datum
column, with a shared black `Z0 Level` line. The macro builds a full Arch
(BIM) tree — `Site > Building > 10 Plans/20 Facades/30 Sections > one Level
(BuildingPart) per element` — and is idempotent (re-running upserts objects
in place by a hidden `C2SKey` property; a renamed/removed element's
now-stale Datum cross is pruned automatically, though its Level is
deliberately left in the tree since it may hold traced work — see
@docs/known-issues.md). Unchecking a section's "Include layout" also
removes its tick/letter marks from every plan's "To print" content, not
just skips adding new ones. Layout is "sticky": once exported,
sections.json pins each element's sheet position so a later re-render
never moves already-traced content (escape hatch: delete the `"layout"`
key). Full macro internals — object naming,
datum-cross merging, standard `Draft::Layer` set, bundled utility macros
(`ScanArcExportPDF`/`ScanArcExportDXF`/`ScanArcLightDark`/
`ScanArcSurfaceToSpace`/`ScanArcTrim`), per-machine path remap:
@docs/freecad-macro.md. `ScanArcTrim` is a Sketcher-style "trim edge" click tool for Draft
linework (removes the clicked piece between its nearest crossings with any
visible object); it must never run a whole-document recompute -- that
re-ran every TechDraw page per click and crashed FreeCAD on a real drawing.

Element names must be unique across facades, sections and plans (they
share PNG filenames and FreeCAD object names — compared alphanumerics-only,
so "EG 1" = "EG_1"); the GUI warns/refuses and `run` prints a `[WARNING]`
on a duplicate (see @docs/gui-behavior.md#duplicate-element-names).
**Exception: the same name on different buildings is allowed** — when a
name repeats, each element with a `building` set gets the identity
"<building> <name>" (`project.qualified_names`: "house North" /
"barn North" — PNG, sections.json, `--only`, FreeCAD objects and Level
label), while its print page still shows the plain name. A name used only
once keeps its plain identity regardless of `building`. The GUI's Sections
list is display-only and ALWAYS shows "<building> <name>" when a Building
is set (shared name or not) — do not confuse that label with the identity.

**Workflow**: run the macro → work in Top view (numpad 2) → double-click an
element's Level in the tree to activate it (draws file into it
automatically) → double-click the document root when done. The
`Image::ImagePlane` is `Selectable = False` (click-through); toggle
visibility from the tree (Space key).

## Exports

`cloud2section export dxf|ifc|macro|images <toml>` — all are pure transforms
of the existing `sections.json` (no cloud access). DXF/IFC emitters, CAD
tiling (for oversized renders), and the `export images` raw-PNG dump are
documented in @docs/exports.md. While tiling (`tile_big_png`) is off, the
GUI detects renders too big for CAD after Process / before an export,
explains the lossy-downsample problem, and asks whether to enable "Create
tiles for PNG" (see @docs/gui-behavior.md). That untiled `_cadview.png`
downsample (`layout._downsample`) uses **BOX + snap back to the source's
own grey levels for X-ray (`L`/`LA`) renders** — do not switch it back to
LANCZOS: an X-ray uses only ~33 greys in big flat areas, and LANCZOS's
in-between greys made the smaller copy bigger on disk than the original
(12 MB render → 17 MB cadview; box-snap gives 5.5 MB). Colour renders keep
LANCZOS. Sidecars carry a `c2s-cadview` PNG text stamp
(`_CADVIEW_METHOD`); bump it when the method changes so existing copies
regenerate. Max PNG compression on full renders was measured and rejected
(1–4% smaller, ~5x slower save). TechDraw print pages (opt-in per element via
`page_template` + `include_layout`), the title-block SVG, georeference, and
plan numbering are documented in @docs/print-pages.md.

## `probe` command

Used to diagnose "No points found in slab" warnings:

```bash
cloud2section probe project.toml <section_name>
```

Prints: cloud bounding box, plane geometry (origin, u_hat, n_hat), and a
histogram of signed distances (w) from the plane in 0.25 m bins, with bars
marked "◄ IN SLAB" for the current slab range.

Common causes of empty slabs: E57 double-transform bug (already fixed —
pye57 applies pose automatically), picks made in a different coordinate
system, an unscanned exterior wall, or wrong XY picks.

## GUI

PyQt6 (`gui.py` + its `gui_*.py` modules + `canvas.py` — `gui.py` was
split in v0.65.0; it re-exports every moved name, so "`gui.X`" references
in the docs still resolve, but the code lives in the module listed under
Repository layout, and a test that monkeypatches a moved helper must patch
it in the module that USES it, e.g. `cloud2section.gui_render.QProcess`):
left sidebar (Clouds panel / Sections tree /
Parameters props panel), right side a tabbed Elevation View (side/XZ) and
Plan View (top/XY) X-ray canvas. A background render queue debounce-renders
dirty elements ~3s after an edit so images stay (mostly) ready at export
time; cloud preview loading is non-modal and streams per-file to bound
memory. Every background activity's progress (cloud loading, the render
queue, export, and "Process all/selected") shows as a non-blocking
status-bar indicator — nothing in the app locks the window while rendering.
**Preview navigation** (both canvases): mouse wheel zooms (delta as Qt
delivers it, no natural-scrolling correction -- user's choice, matches
panoViewer), trackpad pinch zooms, two-finger trackpad scroll pans; pan
with right-, middle- or left-drag on empty canvas (Shift+left too).
Wheel vs trackpad is told apart by scroll PHASE only -- on the user's
Wayland laptop Qt tags every wheel event, the mouse's too, as the
`TouchPad` device, so never key on the device (or on pixelDelta).
`CLOUD2SECTION_DEBUG_INPUT=1` logs each wheel event for diagnosis.
The UI follows the system light/dark setting live (GNOME and KDE, via
the xdg-desktop-portal colour-scheme key), with a Window > Appearance
override (`theme.py`); the X-ray preview is kept as white ink (for a dark
backdrop) and tinted black on white for the light theme at display time,
like `ScanArcLightDark`. The Log window (Ctrl+L) timestamps every render/export/background-batch
start and finish line and reports elapsed time on the finish line (e.g.
`✓ Done (2m 14s)`).
Full GUI architecture, canvas item behavior, undo/redo, the background
queue, preview caching, and the Log window: @docs/gui-behavior.md.

## Generation concurrency & memory

`cloud2section run` defaults to **sequential** (`--jobs 1`) — one image at a
time, since each section's projection allocates several GB of transient
per-section arrays. `--jobs 0` auto-sizes worker count from available RAM
and job mix, budgeting **3 GB/worker for xray, 10 GB/worker for surface**
mode (surface's sort-based rasterize is far more memory-hungry — do not
flatten this split into one number, it caused a real OOM crash on a 20-core
desktop). Those flat figures are only **floors**: each job's
budget scales with its cloud's point count (`cli._job_render_gb`, 72 B/pt
surface, 24 B/pt xray -- a flat budget OOM-killed a 246M-point project on
the 64 GB desktop), and the same estimate decides when a job streams from
disk instead (resident cloud + render cost vs. RAM), which is what keeps a
32 GB laptop alive on such a cloud. GUI "Process all" uses `--jobs 0`; "Process selected" and the
background queue stay sequential. Tuning constants and the RAM-bounded
chunked-projection internals: @docs/concurrency-memory.md.

## Packaging

Distribution is via **Flatpak** (`packaging/flatpak/`), App ID
`com.scanarc.Cloud2Section`, built against `org.freedesktop.Platform//26.08`
(Python comes from that runtime) with every library pinned by exact
version + sha256 in `requirements.lock`, via `build-flatpak.sh` — which
runs the test suite first and refuses to build on a failure (also syncs AppStream release metadata — see
@docs/packaging.md). For local dev use an editable venv install
(`pip install -e ".[gui]"`).

**Distribution/open-source roadmap (decided direction, not yet built):**
1. **Rewrite in Rust (engine, CLI, then GUI)** — staged, tracked in
   @docs/rust-migration.md (read it before any Rust work; tick its boxes
   as steps land). The FreeCAD bridge stays exactly as today: the
   generated `.FCMacro` + `path_remap.json` handoff (@docs/freecad-macro.md)
   and the bundled `ScanArc*.FCMacro` utilities, which remain Python since
   they run inside FreeCAD. *(A FreeCAD Addon-Manager workbench was
   considered and dropped, 2026-11-19.)*
2. **Open-source the code on GitHub** — license is already
   AGPL-3.0-or-later (see License section below) specifically to make this
   viable.
3. **More Linux packaging formats** beyond Flatpak — AppImage, `.deb`,
   `.rpm` — so people can try the standalone GUI/CLI without Flatpak, and
   so reinstalling on a new machine is easy. Becomes much simpler once the
   Rust rewrite yields a single native binary.

panoViewer (separate repo — 360° panorama viewer/publisher, reads JPGs or
extracts them from E57, publishes online for client viewing) follows the
open-source + packaging parts of this plan in parallel; the Rust rewrite
is not decided for panoViewer.

## Keeping everything up to date (Claude: do this unprompted)

The user is not a programmer and relies on Claude to keep the stack recent,
safe and properly credited. They don't care which library/version is used
as long as it is current, open source, and everything works.

- **At the start of every working session on this repo** (before the first
  code change), run `.venv/bin/python tools/check_updates.py` (read-only,
  ~10 s, needs network). If its last line says `UPDATES AVAILABLE`, tell the
  user in one or two plain sentences what is outdated and offer to update;
  if `UP TO DATE`, say nothing.
- **Libraries**: `bash tools/update.sh` — re-resolves `requirements.lock`
  (and `rust/Cargo.lock`, the native core's crates) to the newest releases
  (with hashes), installs them into the venv / rebuilds the core,
  regenerates the licence list, runs all tests, and **rolls everything back
  automatically if a test fails or a licence isn't a recognised open-source
  one**. After a successful run: Flatpak build, quick manual smoke test by
  the user, bump the patch version, commit.
- **Flatpak runtime** (brings Python + system libraries; a new one appears
  each August, the old one goes end-of-life about two years later): change
  `runtime-version` in the manifest AND `RUNTIME_VERSION` in
  `build-flatpak.sh` together, run a full build, have the user smoke-test.
  Never leave the app on an end-of-life runtime.
- **Dev-venv Python**: stay one version behind the newest until `pye57`
  ships a wheel for it (see Environment); the check reports it as
  informational only.
- **Never** add a dependency that isn't open source, and never hand-edit
  `requirements.lock` or `THIRD_PARTY_LICENSES.md` (generated).
- **Attribution**: `cloud2section/resources/THIRD_PARTY_LICENSES.md`
  (generated by `tools/gen_licenses.py`, shipped in the app, shown from
  Window > About cloud2section > "Third-party licences…") credits every shipped package
  with version, licence and project link; `tests/test_licenses.py` fails if
  it drifts from the lock. PyQt6 is GPL-3.0-only, which is why this app
  must stay (A)GPL-3-compatible — do not relicense to anything permissive.
- **Self-updating installs are not possible yet**: the app is distributed
  as a single `.flatpak` file, which Flatpak cannot auto-update. That needs
  a hosted Flatpak repository (e.g. GitHub Pages, or Flathub) — part of the
  open-source roadmap above; once it exists, `flatpak update` / GNOME
  Software update the app like any other.

## Versioning

`__version__` is set in `cloud2section/__init__.py`.
Current: **0.69.3** (pyproject.toml carries the same version — keep in sync)

## License

AGPL-3.0-or-later (`LICENSE` at repo root). Chosen over plain GPL-3.0 to
close the SaaS loophole — AGPL requires source to be offered to users
interacting with a modified version over a network, where GPL's copyleft
only triggers on distribution.

## Known issues / future work

See @docs/known-issues.md for the full list (open items: streaming render
for LAS/LAZ clouds — xray- and surface-mode E57 clouds both already stream,
see @docs/concurrency-memory.md's "Streaming render" section; `--only`
re-loads the full cloud with no bbox pre-filter for a job that can't
stream; intensity channel unused as an alternative X-ray source;
per-element absolute-height annotation).
