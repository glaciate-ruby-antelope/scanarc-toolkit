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
cloud2section run   project.toml           # process all sections
cloud2section run   project.toml --only nord  # process one section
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
slab_depth = 0.10   # depth behind the cut plane (measured from plane, not symmetric)
# w_front = 0.02  # optional: thin layer in front of cut too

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

For **cut sections** the slab starts at the plane and goes back only:
`w_front = 0.0` (default), `w_back = slab_depth`.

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

Per section (facade, section cut, or plan):
- `App::DocumentObjectGroup` (`c2s_<name>_grp`, label "Facade: nord" etc.)
  - `Image::ImagePlane` (`c2s_<name>`) — 20% transparent, non-selectable in viewport
  - `Draft::WorkingPlaneProxy` (`c2s_<name>_wp`) — double-click to set working plane + camera:
    - Facades/sections: proxy 500 mm in front of facade, camera faces facade orthographically
    - Plans: proxy at plan elevation with identity rotation, camera looks straight down

The macro is idempotent: re-running updates existing objects in place, adds new
ones, never duplicates. Objects removed from TOML must be deleted manually.

### Macro structure (freecad_macro.py)

Three helpers in the generated macro:
- `_upsert_plane(name, filepath, cx, cy, cz, xsize, ysize, alpha, is_vertical)` — image plane
- `_wp_proxy_facade(name, cx, cy, cz, alpha, xsize, ysize)` — vertical WP proxy + camera
- `_wp_proxy_plan(name, cx, cy, cz, xsize, ysize)` — horizontal WP proxy + top-down camera
- `_add_to_group(group, *objs)` — adds image + proxy to their group

Both proxy helpers call `_upsert_wp_proxy(name, placement, view_data)` which handles the
`App::FeaturePython` + `WorkingPlaneProxy` creation. ViewData is pre-computed:
- Facade: quaternion from rot_z(alpha)·rot_x(90), camera on outward-normal axis
- Plan: identity quaternion (Coin3D top-down = looking in -Z with +Y up)

## FreeCAD drawing workflow

1. **Double-click the working plane proxy** (`c2s_<name>_wp`) in model tree or
   viewport → sets Draft working plane and camera perpendicular in one action
2. **Double-click the group folder** in model tree (activates it — shown bold)
3. Draw with Draft tools → objects go into the group, 500 mm in front of the image
4. **Double-click document root** when done (deactivates group)

The ImagePlane has `Selectable = False` — it is click-through in the viewport.
Use the model tree to hide/show it (Space key).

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

- Resolves `macro_path` to absolute before computing relative image paths
  (mac_dir = macro_path.resolve().parent) to avoid relative-vs-absolute mismatch
- Image paths in macro: `os.path.normpath(os.path.join(_BASE, 'sections/EG.png'))`
- Rotation for vertical planes: rot_z(alpha).multiply(rot_x(90))
  — tilts local Y from world Y to world Z, then spins to face correct direction

**`_PROXY_OFFSET_MM = 500.0`** — constant: working plane proxy is placed this far
(500 mm) in front of the image centre. Used in `_wp_proxy_facade`.

**`focalDistance` fix (v0.3.3)** — `_wp_proxy_facade` sets `focal_d = cam_d - _PROXY_OFFSET_MM`
(camera-to-working-plane distance) rather than `cam_d` (camera-to-image distance).
FreeCAD Draft's `getPoint()` returns the cursor position at `focalDistance` depth; if
`focalDistance` points past the working plane the tiny quaternion imprecision is
lever-arm magnified into a visible horizontal cursor offset. Setting it to the exact
proxy depth eliminates this.

**Visibility loop** — after all section items are created, the macro iterates every
proxy, hides all other groups, calls `writeState()` to bake group visibility per proxy,
then immediately restores `ViewData` (because `writeState()` may overwrite it). Finally
all groups are made visible again. This lets double-clicking a proxy reveal only its
own group.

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
- **Process**: Generate All (Ctrl+R) / Generate Selected (Ctrl+Shift+R)
- **Window**: Show Log (Ctrl+L) / About cloud2section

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

## Versioning

`__version__` is set in `cloud2section/__init__.py`.
Current: **0.3.3**

## Known issues / future work

- **FreeCAD polyline horizontal cursor offset** (v0.3.3 fix, test needed): after
  using a proxy to set the working plane, the Draft polyline cursor was offset
  horizontally. Root cause: `focalDistance` in ViewData pointed to the image centre
  rather than the working plane, causing a lever-arm magnification of quaternion
  rounding errors. Fixed in v0.3.3 by setting `focalDistance = cam_d - _PROXY_OFFSET_MM`
  (camera-to-proxy distance). If the offset persists, manually reset the WP via
  Draft menu or double-click the world XY proxy before drawing.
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
