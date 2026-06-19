# cloud2section

X-ray orthographic section generator from LiDAR point clouds, designed for
architectural survey workflows on Fedora Linux with FreeCAD output.

## What it does

Reads a LiDAR point cloud (LAS, LAZ, or E57) and produces PNG X-ray images of
facades, cut sections, and floor plans — positioned in 3D space. Generates a
FreeCAD Python macro (`.FCMacro`) that loads all images as `Image::ImagePlane`
objects at correct coordinates inside organised group folders, ready for tracing
in the Draft workbench.

X-ray algorithm: voxel accumulation (count occupied depth layers per pixel
column, not raw point count) + sqrt tone mapping. Matches PointCab output.

## Environment

- **Python**: 3.14 in `.venv/`
- **Activate**: `source .venv/bin/activate`
- **Run CLI**: `.venv/bin/cloud2section` (or activate venv / use alias)
- **Install/update**: `.venv/bin/pip install -e .`
- **Platform**: Fedora Linux

## Repository layout

```
cloud2section/          ← repo root (also used as a project here for testing)
├── README.md
├── CLAUDE.md
├── cloud2section/      ← Python package
│   ├── cli.py           entry point: cloud loading, section dispatch, probe/init/run/info
│   ├── geometry.py      vertical plane from 2 XY picks, projection math
│   ├── projection.py    vectorised voxel X-ray + surface render (numpy only)
│   ├── project.py       TOML loader + dataclasses (Project, SectionDef, PlanDef)
│   ├── freecad_macro.py .FCMacro generator (groups, image planes, alignment faces)
│   ├── gui.py           PyQt6 main window, TOML I/O, cloud loader thread
│   └── canvas.py        QGraphicsView canvases + interactive items
├── example/
│   └── example_project.toml
└── TestProject/        ← live test project (not committed)
```

## Key dependencies

| Package | Role |
|---------|------|
| `laspy[lazrs]` | Read LAS/LAZ |
| `pye57` | Read E57 (pye57 applies per-scan pose via `transform=True` default — do NOT re-apply manually) |
| `numpy` | Vectorised projection |
| `Pillow` | PNG output |
| `click` | CLI |

## Point cloud formats

- **LAZ**: recommended — smaller, faster, best tooling
- **LAS**: works, large files
- **E57**: supported; `pye57.read_scan(i)` already applies the scan pose; do not re-apply rotation/translation manually (was a bug, now fixed)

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
cloud2section run   project.toml --jobs 1  # sequential (debug); 0=auto (cap 4)
cloud2section probe project.toml <name>    # diagnose slab placement
cloud2section info  project.toml           # print summary
```

## Project TOML schema

```toml
[project]
name           = "My House"
las_file       = "cloud/scan.e57"   # .laz also accepted; relative to TOML
output_dir     = "sections"
cell_size      = 0.005
slab_depth     = 0.30
n_voxel_layers = 64

[[facades]]
name   = "nord"
points = [[x1, y1], [x2, y2]]      # XY only; pick left-to-right facing facade
# w_front = 1.0   # metres in front of plane toward camera (default: 1.0)
# w_back  = 20.0  # metres behind plane into building (default: all / ∞)
# cell_size / n_voxel_layers / render_mode / point_size override project defaults

[[sections]]
name       = "schnitt_AA"
points     = [[x1, y1], [x2, y2]]
# default slab: 2 m in front of the cut plane, 0 m behind
# w_back = 0.10     # optional: also render this much behind the cut
# w_front = 1.0     # optional: override the 2 m in front

[[plans]]
name     = "EG"
z_bottom = -0.10
z_top    =  1.20
cell_size = 0.010
```

### Facade slab model

The section **plane** is placed at the wall surface (at the picks). The rendered
volume is asymmetric:

```
camera  →  [w_front cap]  →  facade plane  →  [w_back depth]  →  ...
                1.0 m (default)                   ∞ (default)
```

- `w_front` (default `1.0` m): thin slice toward the camera — captures scanner
  noise and any elements in front of the wall. Keeps the image clean.
- `w_back` (default: all): everything behind the plane — the full wall, floors,
  roof structure. Set an explicit value to exclude distant noise.

For **cut sections** the slab sits in front of the cut plane by default:
`w_front = 2.0` m (default), `w_back = 0.0` m. Set `w_back` (or legacy
`slab_depth`) to also render behind the cut.

Legacy: setting `slab_depth` on a `[[facades]]` entry is still accepted and
maps to `w_back` (old symmetric behaviour no longer applies).

### render_mode and point_size

`render_mode` can be set at project level (default `"xray"`) and overridden per section:

- `"xray"` — voxel accumulation + sqrt tone mapping (default for plans and sections)
- `"surface"` — depth-buffer: only the outermost point per pixel is rendered in its
  RGB colour. Default for facades (set in the GUI on draw). **Auto-falls back to xray
  if the cloud has no usable RGB data** (all-zero channels, common for scanners without
  a camera — detected at load time via `rgb.max() < 5`).

Three effective modes in practice:
1. **Xray** — plans and sections (greyscale, shows full depth)
2. **Surface RGB** — facades with colour scan (shows real wall colours)
3. **Xray + cut overlay** — sections: xray base + black thick points at the cut plane

`point_size` (default `1`) sets the square footprint in pixels per point for surface
mode. Use `2` or `3` to fill gaps in sparse clouds.

```toml
[project]
render_mode = "xray"   # project default
point_size  = 1

[[facades]]
name        = "sud_roof"
slab_depth  = 50.00
render_mode = "surface"   # override for this facade
point_size  = 2           # optional: fill gaps in sparse clouds
```

## Recommended project folder layout

```
MyProject/
├── MyProject.toml
├── MyProject.FCMacro       ← at project root (not inside sections/)
├── MyProject.FCStd
├── cloud/
│   └── scan.e57
└── sections/               ← output_dir
    ├── EG.png
    ├── sud.png
    └── sections.json
```

Macro embeds absolute image paths (resolved at generation time). Moving the
project folder requires re-running `cloud2section run` to regenerate the macro.
(Relative-path + `__file__` approach was abandoned: FreeCAD Flatpak resolves
`__file__` to its sandbox Macro dir, not the actual project folder.)

## FreeCAD macro — what it generates

All images are imported **flat on the XY plane at Z = -10 cm** (Z = -100 mm).
The macro finishes by calling `viewTop()` + ViewFit so FreeCAD opens in top view.

**Layout in the flat plane:**
- **Floor plans**: placed at their real-world XY centre. Multiple floors stacked (toggle visibility).
- **Facades and sections**: row ABOVE the plans. Floor (Z=0) at the bottom, ceiling at the top.
  Same Y coordinate = same real-world elevation across every image.
  A blue reference line marks y_zero (Z=0) across the full row.

Every group contains exactly **1 image + 2 datums**. A datum is a black circle
with a single centre vertex — one clear, unambiguous snap point (no crossing
lines whose midpoint also reads as an intersection). Plans and facades/sections
use the identical datum representation.

**Naming** (no underscores anywhere — labels use spaces):
- Group label = image name (e.g. `FW`, `Slab OG`); no "Plan/Section/Facade" prefix
- Image (`Image::ImagePlane`) label = image name
- Datum labels = `<name> Datum A`, `<name> Datum B`
- Internal object Names are alphanumeric, no spaces/underscores
  (`FWGroup`, `FWImage`, `FWDatumA`, `FWDatumB`); the Z=0 line is `Z0Line` /
  label `Z0 Floor Line`

*Plan groups:*
- `Image::ImagePlane` — fully opaque, non-selectable in viewport
- `<name> Datum A` — circle at plan bbox bottom-left outset
- `<name> Datum B` — circle at plan bbox top-right outset

*Facade/section groups:*
- `Image::ImagePlane` — fully opaque, non-selectable in viewport
- `<name> Datum A` — the plan's Datum A world point, rigidly mapped into this
  section's elevation frame
- `<name> Datum B` — the plan's Datum B world point, same mapping

The mapping is the rigid transform that lays the section line horizontal at the
Z=0 floor line (`u_hat` → +X). Being rigid, `|A−B|` is identical on the plan and
on the section, so the two datum pairs have the **same separation** and can be
overlaid by rotation. The section datums spread diagonally (one above the image,
one below the floor line), mirroring the plan's bbox diagonal.

**Geometric guarantee:** `|plan.A − plan.B| = |section.A − section.B|`, and the
rotation that maps `A→A, B→B` is exactly the angle that levels this section's
`u_hat`. So snap-move + snap-rotate aligns the plan copy precisely.

**Workflow — align plan to a facade/section:**
1. Copy the plan group (Ctrl+D → Duplicate).
2. Draft Move: snap plan-copy Datum A onto the section's Datum A.
3. Draft Rotate around A: align plan-copy Datum B to the section's Datum B.
4. The plan copy lands exactly aligned to that section's plane.

The macro is idempotent: re-running updates existing objects in place, adds new
ones, never duplicates. Objects removed from TOML must be deleted manually.

### Macro structure (freecad_macro.py)

Helpers in the generated macro:
- `_upsert_group(name, label)` — document object group
- `_upsert_plane(name, label, filepath, cx, cy, cz, xsize, ysize)` — image plane (flat, no rotation)
- `_upsert_datum(name, label, cx, cy, cz, r_mm)` — black circle + centre vertex (single snap point)
- `_upsert_line(name, label, x1, y1, x2, y2, cz, color, width)` — coloured line (Z=0 reference)
- `_add_to_group(group, *objs)` — adds objects to their group

`_ident(name)` (generator side) strips a name to alphanumerics for FreeCAD-safe
internal object Names.

Layout constants in `freecad_macro.py` (generator side, not in generated code):
- `_Z_FLAT_MM = -100.0` — Z elevation of all images
- `_CROSS_OFFSET_MM = 800.0` — gap from plan bbox edge to datum centre
- `_GAP_BETWEEN_MM = 1000.0` — horizontal gap between adjacent facade/section images
- `_GAP_PLAN_MM = 3000.0` — vertical gap: plan top → bottom of facade row
- `_DATUM_RADIUS_MM = 400.0` — radius of the datum circle

## FreeCAD drawing workflow

1. **Run macro** — all images appear flat in top view at Z=-10cm
2. **Work in Top view** (View → Standard Views → Top, or numpad 2)
3. **Double-click the group folder** in model tree (activates it — shown bold)
4. Draw with Draft tools → objects go into the group at Z=0 (or set WP manually)
5. **Double-click document root** when done (deactivates group)

The ImagePlane has `Selectable = False` — it is click-through in the viewport.
Use the model tree to hide/show it (Space key).

Heights align across all facades and sections: the Y coordinate in the flat layout
equals real-world Z (plus a constant offset common to all elements). Draw a
horizontal reference line at any window/slab height and it will cross all facades
and sections at the correct elevation.

## `probe` command

Used to diagnose "No points found in slab" warnings:

```bash
cloud2section probe project.toml <section_name>
```

Prints:
- Cloud bounding box (reveals coordinate system mismatches)
- Plane geometry (origin, u_hat, n_hat)
- Histogram of signed distances (w) from plane in 0.25 m bins
- Bars marked "◄ IN SLAB" show where the slab currently sits

Common causes of empty slabs:
- E57 double-transform bug (fixed: pye57 applies pose automatically)
- Picks made in a different coordinate system than the cloud
- Exterior wall not scanned (interior-only scan)
- Picks at wrong XY (use probe to find correct offset)

## Algorithm detail

### projection.py — generate_xray()

1. Project all cloud points onto section plane → local (u, v, w)
2. Filter: `w_min ≤ w ≤ w_max` (slab)
3. Assign each point to 3D voxel index `(row, col, layer)`
4. `np.unique(vox_3d)` — deduplicate (each voxel counts once)
5. `np.bincount(unique_2d)` — count occupied layers per 2D cell
6. Sqrt tone mapping, invert (dense=dark), `np.flipud` (row 0 = top)
7. Return 8-bit greyscale PIL Image (`mode="L"`)

All numpy, no Python loop over points.

### projection.py — generate_surface()

Depth-buffer render — shows only the outermost surface, not the interior.

1. Project all cloud points onto section plane → local (u, v, w)
2. Filter: `w_min ≤ w ≤ w_max` (slab)
3. Compute pixel indices `(row, col)` (same grid as xray)
4. `np.maximum.at(depth, flat_idx, w_f)` — per-pixel maximum w
5. Winner mask: `w_f == depth[flat_idx]` — one winner per pixel (frontmost point)
6. Paint winner pixels with their RGB colour (or mid-grey if cloud has no RGB)
7. For `point_size > 1`: expand each winner to a square kernel (Python loop, ≤ 9 iters)
8. `np.flipud`, return 24-bit RGB PIL Image (`mode="RGB"`)

RGB loading: LAZ/LAS `las.red/green/blue` (16-bit → /256 → uint8);
E57 `colorRed/Green/Blue` (float 0-1 or 0-255 → normalised to uint8).

### geometry.py — define_vertical_plane()

Facades and sections are always vertical. From two XY picks P1, P2:
- `u_hat` = normalised (P2 - P1) in XY (along facade)
- `v_hat` = (0, 0, 1) always (up)
- `n_hat` = cross(u_hat, v_hat) = (u_hat[1], -u_hat[0], 0) (plane normal)

Plans: u=world X, v=world Y, n=world Z.

### freecad_macro.py — generate_macro()

- Reads `sections.json` for image metadata (center_mm, xsize_mm, ysize_mm, p1_xy, p2_xy …)
- Computes flat layout positions: plans keep real-world XY; facades/sections get
  a sequential X position and use `center_mm[2]` (real-world Z, in mm) as their flat Y
  (all shifted by a common `y_offset` that places them below the plan row)
- All images placed with identity rotation (flat); no `alpha_deg` used by the macro
- Image paths embedded as absolute paths (resolved at generation time); moving the
  project folder requires re-running `cloud2section run` to regenerate the macro

## GUI architecture (gui.py + canvas.py)

### Layout

```
MainWindow:
  MenuBar: File | Process
  QSplitter(Horizontal):
    Left: QTabWidget (tabs at bottom, South position)
      Tab 0 "Facades & Sections": TopViewCanvas (XY top-down X-ray)
      Tab 1 "Plans":              SideViewCanvas (XZ elevation X-ray)
    Right panel (min 320 px):
      cloud name label
      "Parameters" title + QScrollArea(QStackedWidget — props forms)
      "Sections" title + QTreeWidget
      Context buttons: [+Facade][+Section][-]  or  [+Plan][-]
  StatusBar
```

### Menus

- **File**: New project / Open project / Save / Open Cloud (Ctrl+Shift+O) / Quit
- **Edit**: Undo (Ctrl+Z) / Redo (Ctrl+Shift+Z)
- **Process**: Generate All (Ctrl+R) / Generate Selected (Ctrl+Shift+R)
- **Window**: Show Log (Ctrl+L) / About cloud2section

### Undo/redo (v0.4.1)

Snapshot-based on `self._state` (deep copies). Every mutation funnels through
`_mark_dirty()`, which restarts a 500 ms settle timer (`_commit_timer`); when it
fires, `_commit_undo_state()` pushes the previous `_committed_state` if the state
changed — so a burst of edits (typing, dragging) collapses into one undo step.
`_undo`/`_redo` swap between undo/redo stacks and call `_apply_state()` (rebuilds
canvas + tree). `_restoring` guards against re-entrant snapshots. History resets
on open/new (`_reset_undo`). Stack capped at 50.

### Props panel formatting (v0.4.1)

`_PropsBase` gives every row a fixed-width right-aligned label (`_mk_label` +
`_finalize_labels`) and `_std_field()` makes inputs expand uniformly, so all
fields align on both sides across the main form and the Overrides group. Spin
boxes show 2 decimals (`_SPIN_DECIMALS`) except pixel size (`cell_size`, 3 dp so
0.005 works). `QLocale.setDefault(QLocale.c())` forces "." as the decimal
separator regardless of system locale. Override spins have an inline "X" clear
button (`_add_clear_button`) that resets them to blank (= project default).

### Canvas items

**`FacadeItem`** (in `TopViewCanvas`):
- `sec_type="facade"`: line only (thick) + direction triangle + P1/P2 handles
- `sec_type="section"`: rectangle with fill + all 4 handles (P1, P2, front, back)
- Body drag (click+drag on item body, NOT a handle) translates P1+P2 together
- Direction triangle (orange, z=12): click reverses P1/P2 → flips n_hat
- On `set_selected(True)`: `setZValue(20)` to bring selected item on top of stack
- Default render_mode: "surface" for facades, "xray" for sections
- New sections default to `w_back=1.0` m so the back handle is immediately reachable

**Shift+snap** (draw mode, `TopViewCanvas`):
- Hold **Shift** while drawing a facade or section to constrain the line to horizontal
  or vertical axis. Snaps to horizontal if `|dx| ≥ |dy|`, vertical otherwise.
- Implemented in `_snap_end()` module-level helper (called from both `_finish_draw`
  and `_update_draw_preview`); uses `QApplication.keyboardModifiers()`.

**Shift+lock on resize** (editing, `FacadeItem._move_p1`/`_move_p2`):
- Hold **Shift** while dragging an existing endpoint handle to keep the line's
  *current* angle (any angle) — only the length changes. Without Shift the line
  re-orients freely (mouse position). Implemented via `_lock_to_line()` which
  projects the dragged point onto the line through the opposite endpoint.
- Note the difference from drawing: drawing snaps to 90°; editing locks the
  existing angle.

**Delete key** (`MainWindow.keyPressEvent`):
- Pressing **Delete** with a section selected calls `_delete_selected_item()` (same as
  the "−" button), which shows a confirmation dialog before removing the item.

**`PlanBandItem`** (in `SideViewCanvas`):
- Horizontal band spanning full canvas width
- Top/bottom handles; `set_selected` bumps to z=20

**`DirectionTriangle`** (_SIZE=22 px):
- Child of FacadeItem at z=12 (above handles at z=10)
- Always clickable even when handles overlap it

### Middle-mouse pan

`_CloudCanvas` manually tracks `_pan_last: QPoint`. On middle-press/move/release,
adjusts scroll bars directly. Does NOT use Qt's `ScrollHandDrag` mode (which only
works with left button).

### Progress dialog

`ProgressDialog(QDialog)` is a shared modal dialog used for both cloud loading
and CLI generation. It shows a status label, a progress bar (deterministic for
loading, indeterminate for generation), and a "Cancel" button. Cancel opens a
confirmation dialog before emitting `cancel_requested`. The dialog is shown via
`self._progress_dlg`; `cancel_requested` is dynamically connected to
`_cancel_load` or `_cancel_generate` depending on context.

### Freeze during generate

`_set_generating(True/False)` disables tabs, props form, tree, and add buttons.

### Generate fix

Uses `Path(sys.executable).parent / "cloud2section"` (the venv entry-point script),
NOT `-m cloud2section` (no `__main__.py` exists).

### FCMacro naming fix

`_save()` sets `project["name"] = toml_path.stem` if name is empty, preventing the
macro from being written as `.FCMacro` (hidden file).

### Auto-load cloud on project open

`_load_file()` resolves `las_file` relative to the TOML, checks existence, shows an
error dialog if not found, starts `CloudLoader` automatically if file exists.

## Packaging

Distribution is via **Flatpak** — `packaging/flatpak/`. App ID
`com.scanarc.Cloud2Section`. `build-flatpak.sh` builds against the
`org.freedesktop.Platform//24.08` runtime (Python 3.12) and emits a single
`cloud2section-<version>.flatpak` bundle that installs on any distro. Deps are
pip-installed from PyPI manylinux wheels at build time (`--share=network` build
arg; no runtime network). Sandbox uses `--filesystem=host` because the generated
`.FCMacro` embeds absolute image paths and the app reads/writes clouds anywhere.
GUI is the `command` (`cloud2section-ui`); CLI via
`flatpak run --command=cloud2section …`. The desktop/icon/metainfo basenames must
equal the app ID. `build-flatpak.sh` reads the version from `__init__.py`.

For local dev use an editable venv install (`pip install -e ".[gui]"`); the old
`packaging/install.sh` was removed in favour of the Flatpak.

## Versioning

`__version__` is set in `cloud2section/__init__.py`.
Current: **0.4.1**

## Image margin (v0.4.0)

Images get a proportional margin of **10%** of each axis extent on every side
(`_MARGIN_FRAC` in `projection.py`, applied in `_compute_grid_bounds`). The
project-level `padding` (metres) is now an *extra* absolute margin on top of that
and defaults to `0.0`. Shared helpers `_compute_grid_bounds()` /
`_project_to_pixels()` are used by both `generate_xray()` and `generate_surface()`.

## Parallel generation (v0.4.0)

`cloud2section run` generates images in parallel with a `ProcessPoolExecutor`.
On Linux the pool uses the **fork** start method, so workers inherit the loaded
cloud copy-on-write via module globals (`_WORKER_CLOUD` / `_WORKER_COLORS`) — no
pickling of the multi-GB arrays. `--jobs 0` = auto (capped at 4), `--jobs 1` =
sequential, `--jobs N` = N workers. Each worker writes its own PNG and returns a
metadata dict; results are reassembled in definition order. Lower `--jobs` if
memory-constrained (each worker allocates per-section intermediate arrays).

## Reordering elements (v0.4.0)

The Sections tree (`_SectionTree` in `gui.py`) supports drag-drop reordering
**within a category** (facades among facades, etc.; cross-category drops are
rejected). A drop emits `reordered(sec_type, from, to)`; the owner moves the
state list, rebuilds canvas items + tree, and marks dirty. Re-running `run`
emits `sections.json` / the macro in the new order. **Caveat:** the macro is
idempotent by object name, so re-running it does NOT reorder objects already in
an open FreeCAD document — the new order appears in a fresh document.

## File dialogs (v0.4.0)

`main()` sets `QT_QPA_PLATFORMTHEME=xdgdesktopportal` (via `setdefault`) before
`QApplication` so file dialogs use the modern GNOME (GTK4) chooser. Save dialogs
auto-append `.toml` (`_ensure_toml_suffix`). The last-used folder is remembered
across sessions via `QSettings` (`_last_dir` / `_remember_dir`).

## Known issues / future work

- **FreeCAD cursor offset (resolved by design)**: the WorkingPlaneProxy approach was
  abandoned in v0.3.4. All images are now flat on the XY plane; the top working plane
  is always active. No per-section proxy, no cursor offset issue.
- `--only` flag re-loads the full cloud; a bounding-box pre-filter would speed
  this up for large clouds with many spatially separated sections
- Intensity channel not yet used as alternative X-ray accumulation source
- `flip_y` option not yet implemented (may be needed for some FreeCAD versions)

## Facade depth (w_back) migration note

Old GUI versions (before 0.3.0) incorrectly wrote `w_back` for facades when
the user body-dragged them on the canvas. This limited render depth to a small
value instead of the intended ∞. The GUI now strips `w_back` from facades when
loading TOML (`_load_state_from_toml`, `strip_w_back=True`), so re-saving the
project removes the stale values. Explicit `w_back` for facades can still be set
via the props form — it will be written to TOML and honoured by the CLI.
