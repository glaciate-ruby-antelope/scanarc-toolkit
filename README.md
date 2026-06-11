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

## Installation (Fedora)

```bash
cd /path/to/cloud2section
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
```

Add a permanent alias so the command works from any directory:

```bash
echo 'alias cloud2section="/path/to/cloud2section/.venv/bin/cloud2section"' >> ~/.bashrc
source ~/.bashrc
```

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
3. All images appear **flat on the XY plane at Z=−10 cm** in a 2D drafting layout:
   - **Floor plans** at their real-world XY centre (stacked — toggle visibility).
   - **Facades and sections** in a horizontal row below the plans, placed upright
     (width along X, height along Y), all Z=0-aligned.
4. A **blue horizontal line** marks Z=0 (world floor level) across the row.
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

### 6. Folding a facade back to its plan position

Each facade/section group contains two extra crosses for plan comparison:

- **`fp1` / `fp2`** (orange, inside group) — the P1/P2 pick positions within
  the row image, at floor level. These move with the group.
- **`sp1` / `sp2`** (orange, standalone) — fixed markers at the real-world
  P1/P2 XY positions, sitting on the building outline in the floor plan.

To check alignment between a facade and the plan:
1. Select the facade group.
2. **Draft Move** — pick `fp1` as reference, pick `sp1` as destination.
3. The group translates: the image moves near its wall on the plan (upright).
4. Optionally rotate the group by `alpha_deg` around `sp1` for exact unfolded
   alignment.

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
slab_depth     = 0.30              # slab thickness for facades/sections
n_voxel_layers = 64                # depth voxel resolution
render_mode    = "xray"            # "xray" (default) or "surface"
point_size     = 1                 # pixels per point for surface mode

# Facades — pick left-to-right when standing outside facing the facade.
# Slab: w_front (toward camera, default 1 m) + w_back (into building, default all).
[[facades]]
name        = "nord"
points      = [[x1, y1], [x2, y2]]
# w_front   = 1.0    # default: 1 m cap toward camera
# w_back    = 20.0   # default: all — explicit value to exclude distant noise
cell_size   = 0.005  # optional override
render_mode = "surface" # optional: show outermost surface in RGB instead of X-ray

# Use surface mode to capture a pitched roof without interior bleed.
[[facades]]
name        = "sud_roof"
points      = [[x1, y1], [x2, y2]]
render_mode = "surface"
point_size  = 2         # optional: expand sparse points to 2×2 px

# Cut sections — slab is measured from the plane going back (not symmetric).
[[sections]]
name       = "schnitt_AA"
points     = [[x1, y1], [x2, y2]]
slab_depth = 0.10   # depth behind the cut plane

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
Use `point_size = 2` or `3` to fill pixel gaps in sparse scans.

### Cell size guide

| Use case              | cell_size |
|-----------------------|-----------|
| Detailed facade 1:50  | 0.005 m   |
| Overview facade 1:100 | 0.010 m   |
| Floor plan 1:50       | 0.010 m   |
| Floor plan 1:100      | 0.020 m   |

### Slab depth guide

**Facades** use `w_front` / `w_back`:

| Use case               | w_front | w_back |
|------------------------|---------|--------|
| Standard exterior view | 1.0 m (default) | omit (all) |
| Limit to building only | 1.0 m   | building depth (e.g. 15 m) |
| Surface only (thin)    | 0.05 m  | 0.05 m |

**Sections** use `slab_depth` (measured behind the cut plane):

| Use case                   | slab_depth |
|----------------------------|------------|
| Crisp cut line             | 0.05–0.10 m |
| Show both wall faces       | wall thickness + margin |

**Plans** use `z_bottom` / `z_top` (absolute Z in metres).

---

## FreeCAD macro — what it creates

All images are placed **flat on the XY plane at Z=−10 cm**. Work in Top view.

**Floor plans** — at their real-world XY centre, stacked on top of each other.
Each plan group contains:
- **ImagePlane** (`c2s_<name>`) — 20% transparent, click-through.
- **Cross p1** (`c2s_<name>_p1`) — orange cross at the plan bbox bottom-left.
- **Cross p2** (`c2s_<name>_p2`) — orange cross at the plan bbox top-right.

**Facades and sections** — in a row below the plans, placed upright.
Each group contains:
- **ImagePlane** (`c2s_<name>`) — 20% transparent, click-through.
- **Cross p1 / p2** — shared registration marks at the plan bounding-box corners
  (identical across all plans and facades — global reference).
- **Cross fp1 / fp2** — pick positions within the row image at floor level (Z=0).
  Move with the group; use as fold-back handles (see workflow above).

**Standalone (not in any group):**
- **Cross sp1 / sp2** (`c2s_<name>_sp1/sp2`) — fixed markers at the real-world
  P1/P2 XY positions for each facade/section, visible on the floor plan.
- **Blue line** (`c2s__z0`) — horizontal reference at Z=0 across the full row.

The macro is idempotent: re-running updates existing objects in place, adds new
ones, never duplicates. Objects removed from the TOML must be deleted manually.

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
   A progress dialog appears while loading; click **Cancel** to abort.
2. **File → Open Cloud** — load a different or new point cloud.
3. **+ Facade / + Section / + Plan** — drag in the canvas to define.
4. Click to select → adjust handles or edit parameters on the right.
5. **Middle-mouse drag** to pan; **scroll wheel** to zoom.
6. **Process → Generate All** (Ctrl+R) — saves TOML and runs the CLI.
   A progress dialog appears; click **Cancel** to stop generation.
7. The FCMacro is written to the project folder; run it in FreeCAD.
8. **Window → Show Log** (Ctrl+L) — view CLI output from the last run.

### Key interactions

| Action | Effect |
|--------|--------|
| Click item | Select (brings to front, shows handles) |
| Drag body | Move item (translate P1+P2) |
| Drag handle | Move individual endpoint or depth edge |
| Click orange triangle | Reverse facade direction (flip n_hat) |
| Double-click tree item | Rename |
| Middle-mouse drag | Pan viewport |
| Scroll wheel | Zoom |

---

## CLI reference

```
cloud2section init  <name> <las_file>            Create project TOML template
cloud2section run   <project.toml>               Process all sections + generate macro
cloud2section run   <project.toml> --only <name> Process a single section
cloud2section probe <project.toml> <name>        Diagnose a failing section
cloud2section info  <project.toml>               Print project summary
cloud2section ui    [project.toml]               Open standalone GUI editor
```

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
| tqdm         | Progress bar                |
| PyQt6        | Standalone GUI (optional)   |

No GDAL, no rasterio, no heavy system dependencies.

---

## Licence

MIT
