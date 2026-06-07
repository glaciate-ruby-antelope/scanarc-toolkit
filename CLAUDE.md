# cloud2section

X-ray orthographic section generator from LiDAR point clouds, designed for architectural survey workflows on Fedora Linux with FreeCAD output.

## What it does

Reads a LiDAR point cloud (LAS, LAZ, or E57) and produces PNG X-ray images of facades, cut sections, and floor plans — positioned in 3D space. Generates a FreeCAD Python macro (`.FCMacro`) that loads all images as `Image::ImagePlane` objects at their correct coordinates, ready for tracing in the Draft workbench.

The X-ray algorithm matches PointCab: voxel accumulation (count occupied depth layers per pixel column, not raw point count) + sqrt tone mapping. This evens out scanner density variation.

## Environment

- **Python**: 3.14 in `.venv/`
- **Activate**: `source .venv/bin/activate`
- **Run CLI**: `.venv/bin/cloud2section` (or activate venv first)
- **Install/update**: `.venv/bin/pip install -e .`
- **Platform**: Fedora Linux

## Project layout

```
cloud2section/
├── pyproject.toml
├── CLAUDE.md
├── cloud2section/
│   ├── cli.py           — entry point, point cloud loading, section dispatch
│   ├── geometry.py      — vertical plane from 2 XY picks, projection math
│   ├── projection.py    — vectorised voxel X-ray accumulation (numpy only)
│   ├── project.py       — TOML loader + dataclasses (Project, SectionDef, PlanDef)
│   └── freecad_macro.py — .FCMacro generator
└── example/
    └── example_project.toml
```

## Key dependencies

| Package | Role |
|---------|------|
| `laspy[lazrs]` | Read LAS/LAZ files (Cyclone Register 360 export) |
| `pye57` | Read E57 files (native Leica format) |
| `numpy` | Vectorised voxel accumulation |
| `Pillow` | PNG output |
| `click` | CLI |
| `tqdm` | Progress bar |

## Point cloud formats

**Recommended: export as LAZ from Cyclone Register 360.**
- LAZ (compressed LAS) is smaller than E57, faster to load, and has the most mature tooling (`laspy` + `lazrs`).
- E57 is also supported — the loader reads all scans, applies each scan's stored rigid-body pose (rotation + translation from the E57 header), and concatenates into a single array.
- LAS (uncompressed) works but files are large.

Both formats carry the local coordinate system you set up in Cyclone Register 360 (0.00 = main door threshold, Z up, roughly north-aligned).

## Coordinate system convention

- Origin (0, 0, 0): main door threshold
- Z+: up
- Roughly north-aligned (main facade aligned if not orthogonal)
- All picks and outputs in **metres**
- FreeCAD macro uses **millimetres** (multiplied ×1000 internally)

## CLI commands

```bash
# Create project template
cloud2section init "House Name" scan.laz

# Process all sections → PNG images + FreeCAD macro
cloud2section run myproject.toml

# Process only specific sections (fast re-run after adding one section)
cloud2section run myproject.toml --only nord --only EG

# Show project summary without processing
cloud2section info myproject.toml
```

## Project TOML schema

```toml
[project]
name           = "My House"
las_file       = "cloud.laz"    # relative to this TOML; .e57 also accepted
output_dir     = "output"
cell_size      = 0.005          # metres/pixel (5 mm = 1:50 detail)
slab_depth     = 0.30           # slab thickness for facades/sections (metres)
n_voxel_layers = 64             # depth resolution for accumulation

[[facades]]
name   = "nord"
points = [[x1, y1], [x2, y2]]  # 2 XY picks; pick left-to-right facing the facade
# slab_depth / cell_size / n_voxel_layers can override project defaults

[[sections]]
name       = "schnitt_AA"
points     = [[x1, y1], [x2, y2]]
slab_depth = 0.10               # thin for a crisp cut line

[[plans]]
name     = "EG"
z_bottom = -0.10
z_top    =  1.20
cell_size = 0.010               # 10 mm is enough for plans
```

## Picking coordinates

**In CloudCompare** (recommended for LAS/LAZ):
1. Open your `.laz` file
2. Select the point cloud object
3. Press `Shift+P` (Point Picking tool)
4. Click a point on the facade
5. Read X, Y from the CloudCompare console (Z is ignored for facades/sections)

**In CloudCompare for E57**: same workflow — open the `.e57`, all scans are merged automatically.

Convention for facades: pick **left-to-right when standing outside facing the facade**. This determines the "front" normal direction for slab filtering.

## FreeCAD workflow

1. Run `cloud2section run myproject.toml` → generates `output/*.png` + `output/MyHouse.FCMacro`
2. Open FreeCAD → **Draft workbench**
3. `Macro > Macros... > MyHouse.FCMacro > Execute`
4. All image planes appear at correct 3D positions (facades vertical, plans horizontal)
5. Trace over the images using Draft tools

**Adding a section later:**
1. Add `[[facades]]` / `[[sections]]` / `[[plans]]` entry to the TOML
2. Re-run `cloud2section run myproject.toml --only <new_name>`
3. Re-execute the macro in FreeCAD — existing planes are updated, new ones added, no duplicates

## Algorithm detail (projection.py)

1. Project all cloud points onto the section plane → local (u, v, w) coordinates
2. Filter: keep points where `w_min ≤ w ≤ w_max` (slab)
3. Assign each filtered point to a 3D voxel: `(row, col, layer)`
4. `np.unique()` deduplicates — each voxel counts once regardless of scanner density
5. `np.bincount()` counts occupied layers per 2D pixel cell
6. Sqrt tone mapping, invert (dense=dark), flip vertically (row 0 = top)
7. Output: 8-bit greyscale PNG

All steps are vectorised numpy — no Python loop over points or layers.

## Geometry (geometry.py)

Facades and sections are always **vertical** planes. Given two XY picks P1, P2:
- `u_hat` = unit vector from P1 → P2 (horizontal, along facade)
- `v_hat` = (0, 0, 1) always (vertical, up)
- `n_hat` = cross(u_hat, v_hat) = plane normal (depth direction)

Plans use world axes: u=X (Easting), v=Y (Northing), n=Z (vertical).

## E57 loading detail (cli.py `_load_e57`)

- Opens the file with `pye57.E57`
- Iterates all scans (`scan_count`)
- For each scan: reads `cartesianX/Y/Z`, applies stored pose (`rotation_matrix` + `translation` from the E57 scan header) to transform from scanner-local to project coordinates
- Concatenates all scans into one (N, 3) float64 array

## Known issues / next features

- If facades appear upside-down in FreeCAD, add `flip_y = true` option (not yet implemented)
- `--only` flag works for fast re-runs but the full cloud is still loaded; a bounding-box pre-filter would speed this up for large clouds
- Intensity channel not yet used as an alternative to voxel count for X-ray accumulation
- Point colours (RGB from E57) not yet supported
