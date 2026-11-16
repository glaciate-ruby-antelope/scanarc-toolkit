# cloud2section

Generate X-ray orthographic sections from LiDAR point clouds, with automatic
FreeCAD import at correct 3D positions.

Replaces the PointCab X-ray workflow with open-source tools: Cyclone Register 360
for scanning and registration, CloudCompare for point picking, cloud2section for
image generation, FreeCAD Draft workbench for tracing.

---

## Algorithm

Each section is an orthographic projection of all point cloud points within a
thin slab. Instead of counting raw points per pixel (which gives noisy results
due to scanner distance variation), the slab is divided into N voxel layers.
Each pixel counts how many distinct layers contain at least one point. This
evens out density variation and gives a smooth, PointCab-like X-ray look.

Tone mapping: square-root scale, inverted (dense = dark, empty = white).

---

## Installation (Fedora / Linux)

### As a Flatpak (recommended)

Build a single self-contained bundle that runs on any Linux distro (Fedora,
Ubuntu/Debian, Arch, …) with no dependency on the target's system Python:

```bash
sudo dnf install -y flatpak-builder        # once, on the build machine
bash packaging/flatpak/build-flatpak.sh
```

This produces `cloud2section-<version>.flatpak` in the repo root. Copy that one
file to any machine and install it:

```bash
flatpak install --user cloud2section-<version>.flatpak
```

The app appears in the GNOME menu. The terminal CLI is available through Flatpak:

```bash
flatpak run --command=cloud2section com.scanarc.Cloud2Section run project.toml
# optional convenience alias:
alias cloud2section='flatpak run --command=cloud2section com.scanarc.Cloud2Section'
```

### For development

```bash
cd /path/to/cloud2section
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[gui]"
```

The `[gui]` extra pulls in PyQt6 for the visual editor.

---

## Point cloud formats

| Format | Support | Notes |
|--------|---------|-------|
| `.laz` | Full | Recommended — smaller, faster to load |
| `.las` | Full | Uncompressed, large files |
| `.e57` | Full | Native Leica format; all scans merged with pose applied |

Export from Cyclone Register 360 as **LAZ** for best performance.
E57 is also supported if that is more convenient.

---

## Recommended project layout

```
MyProject/
├── MyProject.toml          ← project definition (edit this)
├── MyProject.FCMacro       ← generated — run in FreeCAD
├── MyProject.FCStd         ← your FreeCAD file (save here)
├── cloud/
│   └── scan.e57            ← point cloud (reference as cloud/scan.e57 in TOML)
└── sections/               ← generated images + sections.json
    ├── EG.png
    ├── sud.png
    └── sections.json
```

The macro embeds **absolute image paths** resolved at generation time.
Moving the project folder requires re-running `cloud2section run` to
regenerate the macro with updated paths.

---

## Quick start

### 1. Create a project

```bash
mkdir MyProject && cd MyProject
cloud2section init "My House" cloud/scan.e57
```

This creates `My_House.toml`. Edit it to add your picks.

### 2. Pick points in CloudCompare

For each **facade or section**:

1. Open the point cloud in CloudCompare.
2. Press **Shift+P** to activate the Point Picking tool.
3. Click a point on the **left edge** of the facade (when standing outside).
4. Read X, Y from the CloudCompare console — copy into the TOML.
5. Repeat for the right edge.

For **plans**:

- Pick a point near the floor → `z_bottom` (minus ~5 cm).
- Pick a point at window-sill height → `z_top`.

### 3. Generate sections

```bash
cloud2section run My_House.toml
```

Output:
- `sections/EG.png`, `sections/sud.png`, ... — X-ray images
- `sections/sections.json` — geometry metadata
- `My_House.FCMacro` — FreeCAD macro (at project root)

### 4. Import into FreeCAD

1. Open FreeCAD (any document, or let the macro create one).
2. **Macro > Macros... > My_House.FCMacro > Execute**.
3. All images appear **flat on the XY plane at Z=−10 cm** in a 2D drafting layout
   of three bands (bottom → top, viewed from Top):
   - **Floor plans** at their real-world XY centre (cloud origin = FreeCAD origin;
     stacked — toggle visibility), each with its corner datums.
   - **Section datums + section lines** — one column per facade/section: its two
     datum crosses and its section line (the picked cut line), spaced so the
     crosses never overlap.
   - **Facades and sections** images, directly above their datum column, floor
     (Z=0) at the bottom (width along X, height = real-world Z along Y).
4. A **black horizontal "Z0 Level" line** marks Z=0 (world floor level) across the
   image row.
5. Use the **Draft workbench** to trace over the images.

### 5. Draw over a facade or section in FreeCAD

1. **Switch to Top view** — View > Standard Views > Top (or Numpad 2).
2. **Double-click the group folder** in the model tree — activates it (shown bold).
3. **Draw** with Draft tools — lines land inside the group at Z=0.
4. **Double-click the document root** when done to deactivate the group.

The image plane is click-through (`Selectable = False`).
Toggle visibility with Space after selecting it in the model tree.

Heights align across all facades and sections: the Y coordinate in the flat
layout equals real-world Z (plus a constant offset). A horizontal line at any
window or slab height crosses all elements at the correct elevation.

### 6. Aligning a plan to a facade or section

Every group carries a matching **Datum A** / **Datum B** pair — black circles
with a snappable centre vertex. The plan's pair and each facade's pair span the
**same distance**, so a copy of the plan can be snapped onto any facade:

1. Select the plan group → **Duplicate** (Ctrl+D).
2. **Draft Move** — snap the copy's *Datum A* onto the facade's *Datum A*.
3. **Draft Rotate** around Datum A — bring the copy's *Datum B* onto the facade's
   *Datum B*.
4. The plan copy lands correctly oriented next to that facade.

### 7. Adding a section later

1. Add an entry to the TOML.
2. Re-run `cloud2section run My_House.toml`.
3. Re-execute the macro in FreeCAD — existing planes update, new ones are added,
   no duplicates, traced geometry is not affected.

To regenerate only one section (faster — cloud stays loaded once):

```bash
cloud2section run My_House.toml --only nord
```

---

## Project TOML reference

```toml
[project]
name           = "My House"
las_file       = "cloud/scan.e57"  # relative to this TOML; .laz also works
output_dir     = "sections"
cell_size      = 0.005             # metres per pixel (5 mm = 1:50 detail)
slab_depth     = 0.30              # legacy default slab thickness (sections only; facades ignore it)
n_voxel_layers = 64                # depth voxel resolution
render_mode    = "xray"            # "xray" (default) or "surface"
point_size     = 1                 # pixels per point for surface mode

# Facades — pick left-to-right when standing outside facing the facade.
# Depth is fixed and non-configurable: always the section-line plane to full
# depth behind it. w_front/w_back/slab_depth have no effect on a facade.
[[facades]]
name        = "nord"
points      = [[x1, y1], [x2, y2]]
cell_size   = 0.005  # optional override
render_mode = "surface" # optional: show outermost surface in RGB instead of X-ray

# Use surface mode to capture a pitched roof without interior bleed.
[[facades]]
name        = "sud_roof"
points      = [[x1, y1], [x2, y2]]
render_mode = "surface"
point_size  = 2         # optional: expand sparse points to 2×2 px

# Cut sections — default slab is 2 m in FRONT of the cut plane, 0 m behind.
[[sections]]
name       = "schnitt_AA"
points     = [[x1, y1], [x2, y2]]
# w_front  = 2.0   # default: 2 m in front of the cut
# w_back   = 0.10  # optional: also render this far behind the cut

# Horizontal plans — defined by Z range. 0.00 = main door threshold.
[[plans]]
name           = "EG"
z_bottom       = -0.10
z_top          =  1.20
cell_size      = 0.010   # 10 mm is enough for plans
n_voxel_layers = 128
```

### Render mode guide

| Mode      | Output  | Best for |
|-----------|---------|----------|
| `"xray"`  | Greyscale, all points accumulated | Standard facades, sections, plans |
| `"surface"` | RGB colour, outermost point only | Thick slabs (pitched roofs) where interior bleed is a problem |

Surface mode falls back to mid-grey if the point cloud has no RGB colour channels.
Use `point_size = 2` or `3` to grow sparse points and fill pixel gaps -- this is a
simple, non-depth-aware enlarge (no automatic gap-filling safety net), so a
coverage gap still shows through unless `point_size` or a coarser `cell_size`
compensates for it.

### Cell size guide

| Use case              | cell_size |
|-----------------------|-----------|
| Detailed facade 1:50  | 0.005 m   |
| Overview facade 1:100 | 0.010 m   |
| Floor plan 1:50       | 0.010 m   |
| Floor plan 1:100      | 0.020 m   |

### Slab depth guide

**Facades** have a fixed, non-configurable depth: always the section-line
plane to full depth behind it. `w_front`/`w_back`/`slab_depth` have no effect.

**Sections** default to `w_front = 2.0` m (in front of the cut) and `w_back = 0.0`:

| Use case                       | w_front | w_back |
|--------------------------------|---------|--------|
| Look forward from the cut (default) | 2.0 m | 0.0 m |
| Crisp cut line only            | 0.10 m  | 0.0 m |
| Show depth behind the cut too  | 2.0 m   | wall thickness + margin |

(Legacy `slab_depth` is still accepted and maps to depth behind the cut.)

**Plans** use `z_bottom` / `z_top` (absolute Z in metres).

### Image margin

Each image gets a **10% proportional margin** on every side (so the crop is never
tight). The project-level `padding` (metres, default `0`) adds extra absolute
margin on top of that.

---

## FreeCAD macro — what it creates

All images are placed **flat on the XY plane at Z=−10 cm**. Work in Top view.
Image planes are fully opaque and click-through (`Selectable = False`) — toggle
visibility from the model tree with Space.

Plan groups hold **one image and two datums**; facade/section groups hold **one
image, two datums and one section line**. A datum is a black cross with a single
snappable centre vertex. Object labels use spaces, not underscores. The macro
lays everything out in three bands (bottom → top, viewed from Top).

**Floor plans** (Band 1) — at their real-world XY centre, stacked (toggle
visibility), so the cloud origin maps to the FreeCAD origin:
- `<name>` — the image plane.
- `<name> Datum A` — cross at the plan bounding-box bottom-left.
- `<name> Datum B` — cross at the plan bounding-box top-right.

**Section datums + section lines** (Band 2) — one column per facade/section,
spaced so the datum crosses never overlap:
- `<name> Datum A` / `<name> Datum B` — the plan's Datum A/B world points rigidly
  mapped into this elevation. They keep the **same separation** as the plan pair,
  so the two can be overlaid by rotation (see *Aligning a plan to a facade*).
- `<name> Section Line` — the picked cut line (P1→P2) laid horizontal on the
  band's shared centreline.

**Facades and sections** images (Band 3) — directly above their Band-2 column,
floor (Z=0) at the bottom:
- `<name>` — the image plane.

**Z0 Level line** — a black horizontal reference at floor level (Z=0) across the
whole image row.

The macro is idempotent: re-running updates existing objects in place, adds new
ones, never duplicates, and leaves traced geometry untouched. Objects removed
from the TOML must be deleted manually. (Re-running does not reorder objects
already present in an open document — the new order shows in a fresh document.)

---

## Diagnosing a "No points found in slab" warning

```bash
cloud2section probe My_House.toml <section_name>
```

Prints the cloud bounding box and a histogram of signed distances from the
plane, showing exactly where the walls are and whether the slab is in the
right place.

---

## Standalone GUI

A PyQt6 visual editor renders the cloud as interactive X-ray views where you
draw and adjust section lines directly on the point cloud image.

```bash
cloud2section ui [project.toml]
```

Install the optional dependency first:

```bash
pip install 'cloud2section[gui]'
```

### GUI layout

```
┌─────────────────────────────────────┬──────────────────────────────┐
│  Top-down X-ray (Facades & Sections)│  Parameters                  │
│  or XZ elevation (Plans)            │  (props form for selection)   │
│                                     │                               │
│  Draw section lines here,           │  Sections                     │
│  drag to reposition                 │  (tree: Facades/Sections/     │
│                                     │   Plans)                      │
│                                     │  [+Facade][+Section][-]       │
├─────────────────────────────────────┴──────────────────────────────┤
└─────────────────────────────────────────────────────────────────────┘
  [Facades & Sections] [Plans]   ← tabs at bottom
```

### Workflow

1. **File → Open project** — opens a TOML; the linked cloud loads automatically.
   A progress dialog appears while loading; click **Cancel** to abort. The file
   dialogs use the native GNOME chooser and remember the last folder; `.toml` is
   added automatically on save.
2. **File → Open Cloud** — load a different or new point cloud.
3. **+ Facade / + Section / + Plan** — drag in the canvas to define.
4. Click to select → adjust handles or edit parameters on the right. Blank an
   override field with its inline **✕** to fall back to the project default.
5. **Edit → Undo / Redo** (Ctrl+Z / Ctrl+Shift+Z) — step through changes.
6. **Middle-mouse drag** to pan; **scroll wheel** to zoom.
7. **Process → Generate All** (Ctrl+R) — saves TOML and runs the CLI (image
   generation runs in parallel). A progress dialog appears; **Cancel** stops it.
8. The FCMacro is written to the project folder; run it in FreeCAD.
9. **Window → Show Log** (Ctrl+L) — view CLI output from the last run.

### Key interactions

| Action | Effect |
|--------|--------|
| Click item | Select (brings to front, shows handles) |
| Drag body | Move item (translate P1+P2) |
| Drag handle | Resize — re-orients the line; hold **Shift** to keep its angle |
| **Shift** while drawing | Snap the new line to horizontal / vertical |
| Click orange triangle | Reverse facade direction (flip n_hat) |
| Drag tree item | Reorder within its category (Facades / Sections / Plans) |
| Double-click tree item | Rename |
| **Delete** | Remove the selected item (with confirmation) |
| Middle-mouse drag | Pan viewport |
| Scroll wheel | Zoom |

---

## CLI reference

```
cloud2section init  <name> <las_file>            Create project TOML template
cloud2section run   <project.toml>               Process all sections + generate macro
cloud2section run   <project.toml> --only <name> Process a single section
cloud2section run   <project.toml> --jobs <N>    Parallel workers (0=auto, 1=sequential)
cloud2section probe <project.toml> <name>        Diagnose a failing section
cloud2section info  <project.toml>               Print project summary
cloud2section ui    [project.toml]               Open standalone GUI editor
```

Image generation runs in parallel by default (auto-capped at 4 workers). The
cloud is loaded once and shared with workers via `fork` — no copying. Lower
`--jobs` if memory is tight (each worker allocates per-section arrays).

---

## Memory

The full cloud loads into RAM once and is reused for all sections.
100 M points ≈ 2.4 GB RAM. For very large clouds, crop a spatial subset in
CloudCompare first (Edit > Crop).

---

## Dependencies

| Package      | Purpose                     |
|--------------|-----------------------------|
| laspy[lazrs] | Read LAS/LAZ files          |
| pye57        | Read E57 files              |
| numpy        | Vectorised voxel projection |
| Pillow       | PNG output                  |
| click        | CLI                         |
| PyQt6        | Standalone GUI (optional)   |

No GDAL, no rasterio, no heavy system dependencies.

---

## Licence

[GNU AGPL v3.0 or later](LICENSE)

## Credits

cloud2section stands on open-source work by others — laspy, pye57
(libE57Format), NumPy, Pillow, click, ezdxf, IfcOpenShell, PyQt6 / Qt, and
their dependencies. The full list with versions, licences and links is in
[THIRD_PARTY_LICENSES.md](cloud2section/resources/THIRD_PARTY_LICENSES.md)
(also in the app: Window → About cloud2section → Third-party licences).
