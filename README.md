# cloud2section

Generate X-ray orthographic sections from LiDAR point clouds, with automatic
FreeCAD import at correct 3D positions.

Replaces the PointCab X-ray workflow with open-source tools: CloudCompare for
point picking, cloud2section for image generation, FreeCAD Draft workbench for
tracing.

---

## Algorithm

Each section is an orthographic projection of all point cloud points within a
thin slab. Instead of counting raw points per pixel (which gives noisy results
due to scanner distance variation), the slab is divided into N voxel layers.
Each pixel counts how many distinct layers contain at least one point. This
evens out density variation and gives a smooth, PointCab-like X-ray look.

---

## Installation (Fedora)

```bash
pip install --user laspy[lazrs] numpy Pillow click tqdm
pip install --user -e /path/to/cloud2section
```

Or with pipx for isolation:

```bash
pipx install /path/to/cloud2section
```

---

## Quick start

### 1. Create a project file

```bash
cloud2section init "Haus Müller" scan.laz
```

This creates `Haus_Müller.toml`. Edit it to add your picks.

### 2. Pick points in CloudCompare

For each facade or section:

1. Open your point cloud in CloudCompare.
2. Press **Shift+P** to activate the Point Picking tool.
3. Click a point on the left edge of the facade (when standing outside).
4. Read X, Y from the CloudCompare console. Copy them into the TOML.
5. Repeat for the right edge.

For plans:

- Pick a point near the floor to read Z → use as `z_bottom` (minus ~5 cm).
- Pick a point at window-sill height → use as `z_top`.

### 3. Generate sections

```bash
cloud2section run Haus_Müller.toml
```

Output in `output/`:
- `nord.png`, `EG.png`, ... — the X-ray section images
- `sections.json` — geometry metadata
- `Haus_Müller.FCMacro` — FreeCAD import macro

### 4. Import into FreeCAD

1. Open FreeCAD (any existing document, or let the macro create one).
2. **Macro > Macros... > Browse** to `Haus_Müller.FCMacro` > **Execute**.
3. All image planes appear at their correct 3D positions.
4. Switch to **Isometric** view to see all planes in space.
5. Use the **Draft workbench** to trace over the image planes.

### 5. Adding a section later

1. Add the new entry to your TOML.
2. Re-run `cloud2section run Haus_Müller.toml`.
3. Re-run the macro in FreeCAD.

Existing image planes are updated in place. New ones are created. No
duplicates. Your traced geometry is not affected.

---

## Project TOML reference

```toml
[project]
name           = "Haus Müller"
las_file       = "scan.laz"      # relative to this TOML file
output_dir     = "output"        # relative to this TOML file
cell_size      = 0.005           # metres per pixel (5 mm default)
slab_depth     = 0.30            # metres, for facades/sections (30 cm default)
n_voxel_layers = 64              # voxel depth resolution

# Facades: 2 XY picks. Always vertical.
# Pick left-to-right when standing outside facing the facade.
[[facades]]
name        = "nord"
points      = [[0.0, 12.0], [10.0, 12.0]]
slab_depth  = 0.20   # optional, overrides project default
cell_size   = 0.005  # optional, overrides project default

# Sections: same geometry as facades.
[[sections]]
name       = "schnitt_AA"
points     = [[0.0, 6.0], [10.0, 6.0]]
slab_depth = 0.10

# Plans: horizontal sections, defined by Z range.
# 0.00 = your local origin (main door threshold).
[[plans]]
name           = "EG"
z_bottom       = -0.10
z_top          =  1.20
cell_size      = 0.010   # 10 mm is usually enough for plans
n_voxel_layers = 128     # optional, overrides project default
```

### Facade point order and orientation

The two points define the section plane. In the generated image and in FreeCAD:
- Left edge of image = P1
- Right edge of image = P2

Convention: pick P1 on the left, P2 on the right, when standing **outside**
facing the facade. This gives the correct "facade elevation" orientation.

For the **opposite** facade, reverse the points (P1 right, P2 left as seen from
outside) so the image still reads left-to-right from outside.

### Plan orientation

Plans are projected onto the world XY plane:
- Image horizontal = world X (Easting)
- Image top = world Y max (North, assuming your local coordinate system is
  roughly north-aligned as set up in Cyclone Register 360)

### Cell size recommendations

| Use case              | cell_size |
|-----------------------|-----------|
| Detailed facade 1:50  | 0.005 m   |
| Overview facade 1:100 | 0.010 m   |
| Floor plan 1:50       | 0.010 m   |
| Floor plan 1:100      | 0.020 m   |

### Slab depth recommendations

| Use case                        | slab_depth |
|---------------------------------|------------|
| Exterior facade                 | 0.20–0.40 m |
| Interior cut (show wall faces)  | 0.10 m      |
| Interior cut (show both sides)  | 1.00+ m     |
| Plan (controlled by z range)    | — (use z_bottom/z_top) |

---

## FreeCAD workflow notes

### Image planes appear upside-down or mirrored

FreeCAD's Image::ImagePlane convention:
- `XSize` is the image width, along the plane's local X axis.
- `YSize` is the image height, along the plane's local Y axis.
- Pixel (0, 0) = top-left of image = local (-XSize/2, +YSize/2).

This should match cloud2section's output (row 0 = top = max height/northing).
If facades appear upside-down, the FreeCAD version you have may use a different
convention. In that case, open the image in an editor and flip it vertically,
or wait for a `--flip-y` option in a future release.

### Draft workbench tracing

1. Set the **Working plane** to match the image plane (use the 3-point picker
   or select the image plane and use Draft > Set Working Plane).
2. Enable **Snap to grid** with grid size matching your cell_size.
3. Trace with **Draft Line**, **Draft Arc**, **Draft Rectangle**.
4. Export to DXF: File > Export > DXF.

### Snap to image plane surface

Enable **Snap > On faces** in the Draft toolbar so your cursor snaps to the
surface of the image plane rather than floating in space.

---

## CLI reference

```
cloud2section init  <name> <las_file>   Create project TOML template
cloud2section run   <project.toml>      Process all sections, generate macro
cloud2section run   <project.toml> --only nord --only EG   Process subset
cloud2section info  <project.toml>      Print project summary
```

---

## Memory notes

The full point cloud is loaded into RAM once and reused for all sections.
A 100 M point cloud uses approximately 2.4 GB (3 × float64 × 100 M).

For very large clouds, you can reduce RAM usage by:
- Exporting a spatial subset from CloudCompare (Extract > Crop) before running.
- A chunked loading mode may be added in a future release.

---

## Dependencies

| Package        | Purpose                |
|----------------|------------------------|
| laspy[lazrs]   | Read LAS/LAZ files     |
| numpy          | Array math             |
| Pillow         | PNG output             |
| click          | CLI                    |
| tqdm           | Progress bars          |

No GDAL, no rasterio, no heavy system dependencies.

---

## Licence

MIT
